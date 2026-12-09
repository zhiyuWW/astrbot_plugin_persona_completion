# -*- coding: utf-8 -*-
"""SQLite 存储层（LibraryStore）：SPEC §3 —— 连接复用 + 写锁 + 事务 + FTS5/LIKE 兜底。"""
from __future__ import annotations
import json, os, re, sqlite3, struct, threading
from contextlib import contextmanager, suppress
from . import constants as C
from .models import (TABLE_DDL, TABLE_INDEXES, Chapter, Entry, PromptType, TargetBinding,
                     content_hash, entry_from_dict, model_from_dict, now_iso)
from .store_sections import SectionsMixin
from .store_turns import TurnLogsMixin
# 表结构（一个表一段，便于控制文件行数）
_FIELDS = ("type_id", "chapter_id", "section_id", "title", "text", "summary", "tags", "role",            "source_file", "source_heading", "source_start", "source_end", "status",            "canonical_of", "source_realpath", "source_sha256")

class LibraryStore(SectionsMixin, TurnLogsMixin):
    def __init__(self, db_path: str, auto_init: bool = True):
        self.db_path = db_path or ":memory:"
        self._lock, self._depth, self._fts_available = threading.RLock(), 0, False
        if self.db_path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row  # noqa: E701
        for pragma in ("PRAGMA journal_mode=WAL", "PRAGMA synchronous=NORMAL",
                       "PRAGMA foreign_keys=ON", "PRAGMA busy_timeout=15000"):
            try:
                self._conn.execute(pragma)
            except sqlite3.Error:
                pass
        if auto_init:
            self.init_schema()
    def close(self) -> None:
        with self._lock, suppress(sqlite3.Error): self._conn.close()
    @contextmanager
    def transaction(self):
        """写事务（可嵌套，最外层 commit / 异常 rollback）。"""
        with self._lock:
            self._depth += 1
            try:
                if self._depth == 1:
                    self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
                if self._depth == 1:
                    self._conn.commit()
            except BaseException:
                if self._depth == 1:
                    try:
                        self._conn.rollback()
                    except sqlite3.Error:
                        pass
                raise
            finally:
                self._depth -= 1
    def _rows(self, sql, args=()):
        with self._lock: return list(self._conn.execute(sql, args).fetchall())
    def _one(self, sql, args=()):
        with self._lock: return self._conn.execute(sql, args).fetchone()
    def _write(self, sql, args=()):
        with self.transaction():
            return self._conn.execute(sql, args)
    def _insert(self, table, data: dict) -> int:
        cur = self._write("INSERT INTO %s(%s) VALUES(%s)"
                          % (table, ",".join(data), ",".join("?" * len(data))),
                          tuple(data.values()))
        return int(cur.lastrowid or 0)
    def _update(self, table, key_col, key, pairs: dict) -> int:
        if not pairs:
            return 0
        cur = self._write("UPDATE %s SET %s WHERE %s=?"
                          % (table, ",".join("%s=?" % k for k in pairs), key_col),
                          tuple(pairs.values()) + (key,))
        return cur.rowcount or 0
    @staticmethod
    def _decode(rows, json_keys: dict, bool_keys=()) -> list[dict]:
        out = []
        for row in rows:
            data = dict(row)
            for key, fallback in json_keys.items():
                try:
                    data[key] = json.loads(data.get(key) or json.dumps(fallback))
                except (ValueError, TypeError):
                    data[key] = fallback
            for key in bool_keys:
                data[key] = bool(data.get(key))
            out.append(data)
        return out
    def init_schema(self) -> None:
        """建表 + 内置类型 + FTS5 探测（幂等）。"""
        with self._lock:
            with self.transaction():
                for table, cols in TABLE_DDL.items():
                    self._conn.execute("CREATE TABLE IF NOT EXISTS %s (%s)" % (table, cols))
            self.migrate_schema_columns()  # 先补列（含 triggers），老库缺列时索引不会建失败
            self.migrate_trigger_columns()
            with self.transaction(), suppress(sqlite3.Error):
                for sql in TABLE_INDEXES:
                    self._conn.execute(sql)  # 老库仍缺列时整体跳过，读路径继续可用
            for item in C.BUILTIN_TYPES:
                self.ensure_type(item["type_id"], item["name"], item["description"], item["order"])
            self._init_fts()
            self.migrate_sections()
            self.set_kv("schema_version", 1)
    def _init_fts(self) -> None:
        try:
            with self.transaction():
                self._conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5("
                                   "entry_id UNINDEXED, title, text, tokenize='unicode61')")
            self._fts_available = True
        except sqlite3.Error:
            self._fts_available = False
    def list_types(self):
        return [model_from_dict(PromptType, dict(r)) for r in
                self._rows("SELECT * FROM types ORDER BY sort_order, type_id")]
    def get_type(self, type_id: str):
        row = self._one("SELECT * FROM types WHERE type_id=?", (type_id,))
        return model_from_dict(PromptType, dict(row)) if row else None
    def ensure_type(self, type_id, name, description="", order=0) -> PromptType:
        with self.transaction():
            if self._one("SELECT 1 FROM types WHERE type_id=?", (type_id,)):
                self._conn.execute("UPDATE types SET name=?, description=?, sort_order=? "
                                   "WHERE type_id=?", (name, description, int(order), type_id))
            else:
                self._conn.execute("INSERT INTO types(type_id,name,description,sort_order,"
                                   "enabled) VALUES(?,?,?,?,1)",
                                   (type_id, name, description, int(order)))
        return self.get_type(type_id)
    def update_type(self, type_id, **kw):
        pairs = {("sort_order" if k == "order" else k): v for k, v in kw.items()
                 if k in ("name", "description", "order", "enabled")}
        self._update("types", "type_id", type_id, pairs)
        return self.get_type(type_id)
    @staticmethod
    def _slug(text: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
        return slug[:40] if slug else "ch" + __import__("hashlib").md5(
            (text or "x").encode("utf-8")).hexdigest()[:6]
    def list_chapters(self, type_id=None):
        sql = ("SELECT c.*, COUNT(e.entry_id) AS entry_count, COALESCE(SUM(LENGTH(e.text)), 0) "
               "AS char_count FROM chapters c LEFT JOIN entries e ON e.chapter_id=c.chapter_id "
               "AND e.status='active'")
        args = ()
        if type_id:
            sql, args = sql + " WHERE c.type_id=?", (type_id,)
        sql += " GROUP BY c.chapter_id ORDER BY c.type_id, c.sort_order, c.chapter_id"
        return [Chapter(chapter_id=r["chapter_id"], type_id=r["type_id"], title=r["title"],
                        summary=r["summary"], order=r["sort_order"],
                        entry_count=r["entry_count"], char_count=r["char_count"])
                for r in self._rows(sql, args)]
    def get_chapter(self, chapter_id: str):
        return next((c for c in self.list_chapters() if c.chapter_id == chapter_id), None)
    def create_chapter(self, type_id, title, summary="", order=0, chapter_id=None) -> Chapter:
        """新建章节；chapter_id 可显式指定（导入/重建用它保持稳定 ID），已存在则原样返回。"""
        cid = chapter_id or ("%s-%s" % (type_id, self._slug(title)))
        if not self._one("SELECT 1 FROM chapters WHERE chapter_id=?", (cid,)):
            now = now_iso()
            self._insert("chapters", dict(chapter_id=cid, type_id=type_id, title=title,
                                          summary=summary, sort_order=int(order),
                                          created_at=now, updated_at=now))
        return self.get_chapter(cid)
    def update_chapter(self, chapter_id, **kw):
        pairs = {("sort_order" if k == "order" else k): v for k, v in kw.items()
                 if k in ("title", "summary", "order", "type_id")}
        pairs["updated_at"] = now_iso()
        self._update("chapters", "chapter_id", chapter_id, pairs)
        return self.get_chapter(chapter_id)
    def delete_chapter(self, chapter_id: str) -> bool:
        """删章；章内条目先无损迁到 {type}-inbox，inbox 章本身不可删。"""
        chapter = self.get_chapter(chapter_id)
        if chapter is None:
            return False
        if chapter_id.endswith("-" + C.INBOX_SUFFIX):
            raise ValueError("inbox 章不可删除，请先移动或删除其中条目")
        inbox_id = "%s-%s" % (chapter.type_id, C.INBOX_SUFFIX)
        with self.transaction():
            if not self._one("SELECT 1 FROM chapters WHERE chapter_id=?", (inbox_id,)):
                now = now_iso()
                self._insert("chapters", dict(chapter_id=inbox_id, type_id=chapter.type_id,
                                              title="待整理", summary="删章时迁入", sort_order=990,
                                              created_at=now, updated_at=now))
            self._conn.execute("UPDATE entries SET chapter_id=?, section_id='' WHERE chapter_id=?",
                               (inbox_id, chapter_id))
            self._conn.execute("DELETE FROM sections WHERE chapter_id=?", (chapter_id,))
            self._conn.execute("DELETE FROM chapters WHERE chapter_id=?", (chapter_id,))
        return True
    # 条目 ------------------------------------------------------------------
    def list_entries(self, type_id=None, chapter_id=None, keyword=None, status="active",
                     limit=None, offset=0, section_id=None):
        where, args = [], []
        for col, value in (("type_id", type_id), ("chapter_id", chapter_id), ("status", status),
                           ("section_id", section_id)):
            if value:
                where.append("%s=?" % col)
                args.append(value)
        if keyword and keyword.strip():
            ids = self._fts_ids(keyword.strip())
            if ids:
                where.append("entry_id IN (%s)" % ",".join("?" * len(ids)))
                args.extend(ids)
            else:
                where.append("(title LIKE ? OR text LIKE ?)")
                args.extend(["%" + keyword.strip() + "%"] * 2)
        sql = "SELECT * FROM entries" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY chapter_id, source_file, source_start, entry_id"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            args.extend([int(limit), int(offset)])
        return [entry_from_dict(dict(r)) for r in self._rows(sql, tuple(args))]
    def get_entry(self, entry_id: str):
        row = self._one("SELECT * FROM entries WHERE entry_id=?", (entry_id,))
        return entry_from_dict(dict(row)) if row else None
    def _fts_ids(self, keyword: str) -> list[str]:
        if not self._fts_available:
            return []
        try:
            rows = self._rows("SELECT entry_id FROM entries_fts WHERE entries_fts MATCH ? LIMIT 500",
                              ('"' + keyword.replace('"', '""') + '"',))
            return [r["entry_id"] for r in rows]
        except sqlite3.Error:
            return []
    def _fts_refresh(self, entry: Entry) -> None:
        if not self._fts_available:
            return
        try:
            with self.transaction():
                self._conn.execute("DELETE FROM entries_fts WHERE entry_id=?", (entry.entry_id,))
                self._conn.execute("INSERT INTO entries_fts(entry_id,title,text) VALUES(?,?,?)",
                                   (entry.entry_id, entry.title, entry.text))
        except sqlite3.Error:
            pass
    def create_entry(self, entry: Entry) -> Entry:
        item = entry_from_dict(entry.__dict__)
        item.tags = list(item.tags or [])
        item.content_hash = item.content_hash or content_hash(item.text)
        item.role = item.role if item.role in ("body", "shell", "meta") else "body"
        item.status = item.status if item.status in ("active", "archived") else "active"
        item.section_id = str(item.section_id or "")
        item.created_at = item.created_at or now_iso()
        item.updated_at = item.updated_at or item.created_at
        with self.transaction():
            if self._one("SELECT 1 FROM entries WHERE entry_id=?", (item.entry_id,)):
                raise ValueError("entry_id 已存在: %s" % item.entry_id)
            data = dict(entry_id=item.entry_id, **{k: getattr(item, k) for k in _FIELDS})
            data.update(tags=json.dumps(item.tags, ensure_ascii=False),
                        section_id=item.section_id, content_hash=item.content_hash,
                        created_at=item.created_at, updated_at=item.updated_at)
            self._insert("entries", data)
            self._fts_refresh(item)
        return item
    def update_entry(self, entry_id: str, **kw):
        old = self.get_entry(entry_id)
        if old is None:
            return None
        reason = str(kw.pop("reason", "update") or "update")
        pairs = {k: v for k, v in kw.items() if k in _FIELDS}
        if "tags" in pairs:
            pairs["tags"] = json.dumps(list(pairs["tags"] or []), ensure_ascii=False)
        if "text" in pairs and pairs["text"] != old.text:
            pairs["content_hash"] = content_hash(str(pairs["text"]))
            with self.transaction():
                self._conn.execute("INSERT INTO entry_revisions(entry_id,text,reason,created_at) "
                                   "VALUES(?,?,?,?)", (entry_id, old.text, reason, now_iso()))
        pairs["updated_at"] = now_iso()
        self._update("entries", "entry_id", entry_id, pairs)
        if "text" in pairs or "title" in pairs:
            self._fts_refresh(self.get_entry(entry_id))
        return self.get_entry(entry_id)
    def list_entry_revisions(self, entry_id: str, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self._rows(
            "SELECT rev_id, entry_id, text, reason, created_at FROM entry_revisions "
            "WHERE entry_id=? ORDER BY rev_id DESC LIMIT ?", (entry_id, int(limit)))]
    def delete_entries(self, entry_ids) -> int:
        """删前留档：正文写 entry_revisions(reason='delete')，元数据写 kv 归档键，误删可恢复。"""
        ids = [str(i) for i in (entry_ids or []) if i]
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        with self.transaction():
            rows = self._rows("SELECT * FROM entries WHERE entry_id IN (%s)" % marks, tuple(ids))
            now = now_iso()
            for row in rows:
                self._conn.execute("INSERT INTO entry_revisions(entry_id,text,reason,created_at) "
                                   "VALUES(?,?,?,?)", (row["entry_id"], row["text"], "delete", now))
            if rows:
                self.set_kv("batch_delete:" + now, [dict(row) for row in rows])
            for entry_id in ids:
                self._conn.execute("DELETE FROM entries WHERE entry_id=?", (entry_id,))
                self._conn.execute("DELETE FROM entry_vectors WHERE entry_id=?", (entry_id,))
                if self._fts_available:
                    self._conn.execute("DELETE FROM entries_fts WHERE entry_id=?", (entry_id,))
        return len(rows)
    def bulk_update_chapter(self, entry_ids, chapter_id: str) -> int:
        ids = [str(i) for i in (entry_ids or []) if i]
        if not ids:
            return 0
        if self.get_chapter(chapter_id) is None:
            raise ValueError("目标章节不存在: %s" % chapter_id)
        return self._bulk_move(ids, chapter_id)
    def _bulk_move(self, ids: list[str], chapter_id: str) -> int:
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE entries SET chapter_id=?, updated_at=? WHERE entry_id IN (%s)"
                % ",".join("?" * len(ids)), (chapter_id, now_iso(), *ids))
        return cur.rowcount or 0
    # 向量 / 历史 / 绑定 / 日志 / kv ----------------------------------------
    def set_entry_embedding(self, entry_id: str, model: str, vector) -> None:
        values = [float(x) for x in (vector or [])]
        blob = struct.pack("<%df" % len(values), *values) if values else b""
        with self.transaction():
            self._conn.execute("INSERT OR REPLACE INTO entry_vectors(entry_id,model,dim,"
                               "vector_blob,updated_at) VALUES(?,?,?,?,?)",
                               (entry_id, model, len(values), blob, now_iso()))
    def get_entry_embeddings(self, model: str) -> dict:
        out = {}
        for row in self._rows("SELECT entry_id, dim, vector_blob FROM entry_vectors WHERE model=?",
                              (model,)):
            dim, blob = int(row["dim"] or 0), row["vector_blob"] or b""
            if dim > 0 and len(blob) >= dim * 4:
                out[row["entry_id"]] = list(struct.unpack("<%df" % dim, blob[:dim * 4]))
        return out
    def record_import_run(self, run: dict) -> int:
        return self._insert("import_runs", dict(
            started_at=str(run.get("started_at", "")), finished_at=str(run.get("finished_at", "")),
            scanned_files=int(run.get("scanned_files", 0)),
            parsed_entries=int(run.get("parsed_entries", 0)),
            added=int(run.get("added", 0)), merged=int(run.get("merged", 0)),
            skipped_dup=int(run.get("skipped_dup", 0)),
            skipped_shell=int(run.get("skipped_shell", 0)),
            new_chapters=int(run.get("new_chapters", 0)),
            errors=json.dumps(run.get("errors", []), ensure_ascii=False),
            report=json.dumps(run.get("report", {}), ensure_ascii=False)))
    def list_import_runs(self, limit: int = 20) -> list[dict]:
        return self._decode(self._rows("SELECT * FROM import_runs ORDER BY run_id DESC LIMIT ?",
                                       (int(limit),)), {"errors": [], "report": {}})
    def record_rebuild(self, metrics: dict, result: dict) -> int:
        return self._insert("rebuild_history", dict(
            type_id=str(result.get("type_id", "")), reason=str(result.get("reason", "")),
            metrics=json.dumps(metrics or {}, ensure_ascii=False),
            result=json.dumps(result or {}, ensure_ascii=False), created_at=now_iso()))
    def list_rebuilds(self, limit: int = 20) -> list[dict]:
        return self._decode(self._rows("SELECT * FROM rebuild_history ORDER BY rebuild_id "
                                       "DESC LIMIT ?", (int(limit),)), {"metrics": {}, "result": {}})
    def list_targets(self): return [self._target_from(r) for r in self._rows("SELECT * FROM targets ORDER BY umo")]
    def _target_from(self, row) -> TargetBinding: return model_from_dict(TargetBinding, dict(row))
    def get_target(self, umo: str):
        row = self._one("SELECT * FROM targets WHERE umo=?", (umo,))
        return self._target_from(row) if row else None
    def upsert_target(self, target: TargetBinding) -> TargetBinding:
        with self.transaction():
            names = self.snap_grant_names(target.allowed_types)  # 服务端快照名称，不信任前端
            self._conn.execute(
                "INSERT OR REPLACE INTO targets(umo,enabled,mode,allowed_types,"
                "allowed_type_names,note,updated_at) VALUES(?,?,?,?,?,?,?)",
                (target.umo, 1 if target.enabled else 0, target.mode,
                 json.dumps(list(target.allowed_types or []), ensure_ascii=False),
                 json.dumps(list(names or []), ensure_ascii=False),
                 target.note, target.updated_at or now_iso()))
        return self.get_target(target.umo)
    def delete_target(self, umo: str) -> bool: return bool(self._write("DELETE FROM targets WHERE umo=?", (umo,)).rowcount)
    def delete_type(self, type_id: str) -> bool:
        """删除类型及其章节（调用方负责先确认类型下没有条目）。"""
        with self.transaction():
            self._conn.execute("DELETE FROM sections WHERE chapter_id IN "
                               "(SELECT chapter_id FROM chapters WHERE type_id=?)", (type_id,))
            self._conn.execute("DELETE FROM chapters WHERE type_id=?", (type_id,))
            return bool(self._conn.execute("DELETE FROM types WHERE type_id=?", (type_id,)).rowcount)
    def get_kv(self, key: str, default=None):
        row = self._one("SELECT value FROM kv WHERE key=?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except (ValueError, TypeError):
            return default
    def set_kv(self, key: str, value) -> None:
        self._write("INSERT INTO kv(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO "
                    "UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, json.dumps(value, ensure_ascii=False), now_iso()))
    def stats(self, type_id=None) -> dict:
        """类型/章节/条目/字符/待整理数（inbox 条目）。"""
        suffix = " AND type_id=?" if type_id else ""
        args = (type_id,) if type_id else ()
        row = self._one("SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(text)),0) AS c FROM entries "
                        "WHERE status='active'" + suffix, args)
        n_types = self._one("SELECT COUNT(*) AS n FROM types"
                            + (" WHERE type_id=?" if type_id else ""), args)["n"]
        n_chapters = self._one("SELECT COUNT(*) AS n FROM chapters"
                               + (" WHERE type_id=?" if type_id else ""), args)["n"]
        inbox = self._one("SELECT COUNT(*) AS n FROM entries WHERE status='active' "
                          "AND chapter_id LIKE ?" + suffix,
                          ("%" + C.INBOX_SUFFIX,) + args)["n"]
        return {"types": int(n_types), "chapters": int(n_chapters), "entries": int(row["n"]),
                "chars": int(row["c"]), "inbox_entries": int(inbox)}
