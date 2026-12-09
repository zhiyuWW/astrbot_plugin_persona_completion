# -*- coding: utf-8 -*-
"""四层结构（类型→章→节→条目）的节存储 + 老库幂等迁移。

section 行为独立模块：core/store.py 只保留基类骨架，避免单文件超 400 行。
老库迁移规则：按章分组，用条目的 source_heading 分节——同章 heading 不足 2 种时
只建一个默认节（标题取章名，缺失用「常规条目」）；多种 heading 时每 heading 一节，
顺序按首次出现，无 heading 的条目归入末尾「常规条目」节。
整个迁移只处理 section_id 为空的条目，重复执行不会重复建节、不删条目。
"""
from __future__ import annotations

import json
import sqlite3

from .models import Section, now_iso

_DEFAULT_SECTION_TITLE = "常规条目"


class SectionsMixin:
    """提供节 CRUD、条目移节与老库迁移；由 LibraryStore 混入（依赖其事务与查询方法）。"""

    # 节 CRUD --------------------------------------------------------------
    def list_sections(self, type_id=None, chapter_id=None):
        """按章/类型列节（带 entry_count）；type_id 通过 chapters 关联过滤。"""
        froms = ("sections s LEFT JOIN entries e ON e.section_id=s.section_id "
                 "AND e.status='active'")
        where, args = [], []
        if type_id:
            froms += " LEFT JOIN chapters c ON c.chapter_id=s.chapter_id"
            where.append("c.type_id=?")
            args.append(type_id)
        if chapter_id:
            where.append("s.chapter_id=?")
            args.append(chapter_id)
        sql = "SELECT s.*, COUNT(e.entry_id) AS entry_count FROM " + froms + " "
        if where:
            sql += "WHERE " + " AND ".join(where) + " "
        sql += "GROUP BY s.section_id ORDER BY s.chapter_id, s.sort_order, s.section_id"
        return [Section(section_id=r["section_id"], chapter_id=r["chapter_id"],
                        title=r["title"], summary=r["summary"],
                        sort_order=int(r["sort_order"] or 0), entry_count=int(r["entry_count"] or 0),
                        created_at=r["created_at"], updated_at=r["updated_at"])
                for r in self._rows(sql, tuple(args))]

    def get_section(self, section_id: str):
        for item in self.list_sections():
            if item.section_id == section_id:
                return item
        return None

    def upsert_section(self, section: Section):
        """新增或更新节（按 section_id）；返回落库后的节。"""
        item = Section(**section.__dict__) if isinstance(section, Section) else section
        item.section_id = str(item.section_id or "")
        if not item.section_id:
            raise ValueError("section_id 不能为空")
        now = now_iso()
        with self.transaction():
            if self._one("SELECT 1 FROM sections WHERE section_id=?", (item.section_id,)):
                self._conn.execute(
                    "UPDATE sections SET chapter_id=?, title=?, summary=?, sort_order=?, "
                    "updated_at=? WHERE section_id=?",
                    (item.chapter_id, item.title, item.summary, int(item.sort_order or 0),
                     now, item.section_id))
            else:
                self._conn.execute(
                    "INSERT INTO sections(section_id, chapter_id, title, summary, sort_order, "
                    "created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                    (item.section_id, item.chapter_id, item.title, item.summary,
                     int(item.sort_order or 0), now, now))
        return self.get_section(item.section_id)

    def delete_section(self, section_id: str, move_to: str = "") -> bool:
        """删节：节内条目 section_id 置空或迁到 move_to；返回是否存在被删节。"""
        if self._one("SELECT 1 FROM sections WHERE section_id=?", (section_id,)) is None:
            return False
        with self.transaction():
            self._conn.execute("UPDATE entries SET section_id=? WHERE section_id=?",
                               (str(move_to or ""), section_id))
            self._conn.execute("DELETE FROM sections WHERE section_id=?", (section_id,))
        return True

    def move_entry_to_section(self, entry_ids, section_id: str) -> int:
        """把条目移到指定节；section_id 为空 = 移出节（不属于任何节）。"""
        ids = [str(i) for i in (entry_ids or []) if i]
        if not ids:
            return 0
        section_id = str(section_id or "")
        if section_id and self.get_section(section_id) is None:
            raise ValueError("目标节不存在: %s" % section_id)
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE entries SET section_id=?, updated_at=? WHERE entry_id IN (%s)"
                % ",".join("?" * len(ids)), (section_id, now_iso(), *ids))
        return cur.rowcount or 0

    # 老库迁移 ------------------------------------------------------------
    _ENTRY_COLUMNS = {"section_id": "TEXT NOT NULL DEFAULT ''",
                      "content_hash": "TEXT NOT NULL DEFAULT ''",
                      "status": "TEXT NOT NULL DEFAULT 'active'",
                      "role": "TEXT NOT NULL DEFAULT 'body'",
                      "source_realpath": "TEXT NOT NULL DEFAULT ''",
                      "source_sha256": "TEXT NOT NULL DEFAULT ''"}

    def migrate_schema_columns(self) -> bool:
        """老库按需补列（entries 四列 + targets.allowed_type_names，幂等）；失败不阻止启动。"""
        changed = False
        try:
            cols = {row[1] for row in self._rows("PRAGMA table_info(entries)")}
            for column, ddl in self._ENTRY_COLUMNS.items():
                if cols and column in cols:
                    continue
                with self.transaction():
                    self._conn.execute("ALTER TABLE entries ADD COLUMN %s %s" % (column, ddl))
                changed = True
            cols = {row[1] for row in self._rows("PRAGMA table_info(window_digests)")}
            for column in ("intent", "approach"):  # v57/v58：老库补第三/四段列（幂等，不重建表）
                if not cols or column in cols:
                    continue
                with self.transaction():
                    self._conn.execute("ALTER TABLE window_digests ADD COLUMN %s TEXT NOT NULL "
                                       "DEFAULT ''" % column)
                changed = True
            with self.transaction():
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_section "
                                   "ON entries(section_id, status)")
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_source "
                                   "ON entries(source_realpath, source_sha256)")
            changed = self.migrate_grant_columns() or changed
            changed = self.migrate_import_sources() or changed
            changed = self.migrate_turn_columns() or changed  # v66 P1-3
        except sqlite3.Error:
            return changed
        return changed

    # v66 P1-3：turn_logs 诊断列（TABLE_DDL 仍保留历史八列，这八列一律由本迁移补齐，老库/新库同一路径）
    _TURN_COLUMNS = {"status": "TEXT NOT NULL DEFAULT ''",
                     "candidate_ids": "TEXT NOT NULL DEFAULT '[]'",
                     "recall_source": "TEXT NOT NULL DEFAULT ''",
                     "should_inject": "INTEGER NOT NULL DEFAULT 0",
                     "overall": "REAL NOT NULL DEFAULT 0",
                     "confidences": "TEXT NOT NULL DEFAULT '{}'",
                     "selected": "TEXT NOT NULL DEFAULT '[]'",
                     "block_chars": "INTEGER NOT NULL DEFAULT 0"}

    def migrate_turn_columns(self) -> bool:
        """turn_logs 幂等补列：PRAGMA table_info → ALTER … DEFAULT，老库不重建、不丢数据。"""
        changed = False
        try:
            cols = {row[1] for row in self._rows("PRAGMA table_info(turn_logs)")}
            for column, ddl in self._TURN_COLUMNS.items():
                if not cols or column in cols:
                    continue
                with self.transaction():
                    self._conn.execute("ALTER TABLE turn_logs ADD COLUMN %s %s" % (column, ddl))
                changed = True
        except sqlite3.Error:
            return changed
        return changed

    def has_active_entries(self) -> bool:
        """库内是否至少有一条 active 条目（v66 P1-2：只发 1 条 LIMIT 1，替代 stats 的 4 条聚合）。"""
        try:
            return self._one("SELECT 1 FROM entries WHERE status='active' LIMIT 1") is not None
        except sqlite3.Error:
            return False

    _GRANT_COLUMN = ("allowed_type_names", "TEXT NOT NULL DEFAULT '[]'")

    def migrate_grant_columns(self) -> bool:
        """targets.allowed_type_names 幂等补列：**先加列、再建索引**（历史 bug：先建索引 ⇒ no such column）。"""
        changed = False
        try:
            cols = {row[1] for row in self._rows("PRAGMA table_info(targets)")}
            if cols and self._GRANT_COLUMN[0] not in cols:
                with self.transaction():
                    self._conn.execute("ALTER TABLE targets ADD COLUMN %s %s" % self._GRANT_COLUMN)
                changed = True
            with self.transaction():
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_targets_mode ON targets(enabled, mode)")
        except sqlite3.Error:
            return changed
        return changed

    def snap_grant_names(self, allowed_ids) -> list:
        """按**当前** types 表为每个授权 id 快照名称（服务端锚）："*" 原样；未知 id 记空名（判定即失效）。"""
        ids = [str(item) for item in (allowed_ids or []) if str(item)]
        if "*" in ids:
            return ["*"]
        names = []
        for type_id in ids:
            row = self._one("SELECT name FROM types WHERE type_id=?", (type_id,))
            names.append(str(row["name"]) if row else "")
        return names

    def resolve_grant(self, binding) -> dict:
        """按名称解析当前生效授权（fail-closed）：名称已改名/删除 ⇒ 该授予失效并给出 stale_names。

        allowed_type_names 为 None 表示「未记录快照」的旧内存对象（兼容按 id）；空列表表示
        「已记录但无名称」⇒ 旧授权一律失效，必须用户重新授予（默认零注入）。
        """
        ids = [str(item) for item in (getattr(binding, "allowed_types", []) or []) if str(item)]
        names = getattr(binding, "allowed_type_names", None)
        if names is None:
            return {"type_ids": ids, "stale_names": [], "wildcard": "*" in ids, "recorded": False}
        names = [str(item) for item in (names or []) if str(item)]
        if "*" in ids or "*" in names:
            return {"type_ids": ["*"], "stale_names": [], "wildcard": True, "recorded": True}
        try:
            by_name = {str(item.name): str(item.type_id) for item in self.list_types()}
        except Exception:
            by_name = {}
        type_ids, stale = [], []
        for name in names:
            type_id = by_name.get(name)
            if type_id:
                type_ids.append(type_id)
            else:
                stale.append(name)
        return {"type_ids": type_ids, "stale_names": stale, "wildcard": False, "recorded": True}

    def migrate_sections(self) -> int:
        """把尚未分节的存量条目按章/heading 迁入节；返回本次新建的节数（幂等）。"""
        try:
            rows = self._rows(
                "SELECT entry_id, chapter_id, source_heading FROM entries "
                "WHERE COALESCE(section_id,'')='' ORDER BY chapter_id, source_start, entry_id")
        except sqlite3.Error:
            return 0
        if not rows:
            return 0
        chapters = {c.chapter_id: c for c in self.list_chapters()}
        made = 0
        for chapter_id, items in self._group_by(rows, "chapter_id").items():
            made += self._migrate_chapter(chapter_id, items, chapters.get(chapter_id))
        return made

    @staticmethod
    def _group_by(rows, key):
        groups = {}
        for row in rows:
            groups.setdefault(str(row[key] or ""), []).append(row)
        return groups

    def _migrate_chapter(self, chapter_id: str, items, chapter) -> int:
        """为单章建节并回填条目 section_id；返回新建节数。"""
        heads, empty_head = [], []
        for item in items:
            head = str(item["source_heading"] or "").strip()
            if head and head not in heads:
                heads.append(head)
            elif not head:
                empty_head.append(str(item["entry_id"]))
        if len(heads) <= 1:
            title = (getattr(chapter, "title", "") or heads[0] or _DEFAULT_SECTION_TITLE).strip()
            specs = [("", title, [str(row["entry_id"]) for row in items])]
        else:
            specs = [(head, head, [str(i["entry_id"]) for i in items
                                   if str(i["source_heading"] or "").strip() == head])
                     for head in heads]
            if empty_head:
                specs.append(("", _DEFAULT_SECTION_TITLE, empty_head))
        made = 0
        for order, (head, title, subset) in enumerate(specs):
            section_id = self._section_id(chapter_id, order, head)
            created = self._one("SELECT 1 FROM sections WHERE section_id=?", (section_id,)) is None
            self.upsert_section(Section(section_id=section_id, chapter_id=chapter_id,
                                        title=title, sort_order=order))
            if created:
                made += 1
            entry_ids = list(subset)
            if entry_ids:
                with self.transaction():
                    self._conn.execute(
                        "UPDATE entries SET section_id=? WHERE entry_id IN (%s)"
                        % ",".join("?" * len(entry_ids)), (section_id, *entry_ids))
        return made

    def _section_id(self, chapter_id: str, order: int, heading: str) -> str:
        slug = self._slug(heading or "default") if hasattr(self, "_slug") else "default"
        return "%s-s%02d-%s" % (chapter_id, order + 1, slug)

    # 素材导入登记表 --------------------------------------------------------
    _IMPORT_SOURCE_DDL = (
        "CREATE TABLE IF NOT EXISTS import_sources (realpath TEXT PRIMARY KEY, "
        "rel TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL DEFAULT '', "
        "size INTEGER NOT NULL DEFAULT 0, chars INTEGER NOT NULL DEFAULT 0, "
        "type_name TEXT NOT NULL DEFAULT '', type_id TEXT NOT NULL DEFAULT '', "
        "first_imported_at TEXT NOT NULL DEFAULT '', last_seen_at TEXT NOT NULL DEFAULT '', "
        "last_status TEXT NOT NULL DEFAULT '', batch_id TEXT NOT NULL DEFAULT '', "
        "entry_count INTEGER NOT NULL DEFAULT 0, same_as TEXT NOT NULL DEFAULT '')")
    _IMPORT_SOURCE_COLUMNS = {
        "realpath": "TEXT", "rel": "TEXT NOT NULL DEFAULT ''",
        "sha256": "TEXT NOT NULL DEFAULT ''", "size": "INTEGER NOT NULL DEFAULT 0",
        "chars": "INTEGER NOT NULL DEFAULT 0", "type_name": "TEXT NOT NULL DEFAULT ''",
        "type_id": "TEXT NOT NULL DEFAULT ''",
        "first_imported_at": "TEXT NOT NULL DEFAULT ''",
        "last_seen_at": "TEXT NOT NULL DEFAULT ''",
        "last_status": "TEXT NOT NULL DEFAULT ''", "batch_id": "TEXT NOT NULL DEFAULT ''",
        "entry_count": "INTEGER NOT NULL DEFAULT 0",
        "same_as": "TEXT NOT NULL DEFAULT ''"}

    def migrate_import_sources(self) -> bool:
        """素材登记表幂等迁移：建表 -> 按需补列 -> 最后建索引（先加列再建索引，老库不崩）。"""
        changed = False
        try:
            with self.transaction():
                self._conn.execute(self._IMPORT_SOURCE_DDL)
            cols = {row[1] for row in self._rows("PRAGMA table_info(import_sources)")}
            for column, ddl in self._IMPORT_SOURCE_COLUMNS.items():
                if not cols or column in cols:
                    continue
                with self.transaction():
                    self._conn.execute("ALTER TABLE import_sources ADD COLUMN %s %s"
                                       % (column, ddl))
                changed = True
            with self.transaction():
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_import_sources_sha "
                                   "ON import_sources(sha256)")
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_import_sources_status "
                                   "ON import_sources(last_status, last_seen_at)")
        except sqlite3.Error:
            return changed
        return changed

    # 触发词（四层）--------------------------------------------------------
    _TRIGGER_TABLES = {"types": "type_id", "chapters": "chapter_id",
                       "sections": "section_id", "entries": "entry_id"}

    def migrate_trigger_columns(self) -> bool:
        """老库为四层补 triggers 列（幂等）；必须在建索引之前调用。"""
        changed = False
        for table in self._TRIGGER_TABLES:
            try:
                cols = {row[1] for row in self._rows("PRAGMA table_info(%s)" % table)}
                if not cols or "triggers" in cols:
                    continue
                with self.transaction():
                    self._conn.execute("ALTER TABLE %s ADD COLUMN triggers TEXT NOT NULL "
                                       "DEFAULT '[]'" % table)
                changed = True
            except sqlite3.Error:
                return changed
        return changed

    @staticmethod
    def _load_triggers(raw) -> list:
        from .triggers import normalize
        if not raw:
            return []
        try:
            return normalize(json.loads(raw))
        except (ValueError, TypeError):
            return normalize(raw)

    def get_triggers(self, layer: str) -> dict:
        """读某层全部触发词：{row_id: [..]}；旧库 NULL/坏 JSON 一律空列表，不抛。"""
        table = str(layer)
        col = self._TRIGGER_TABLES.get(table)
        if col is None:
            return {}
        out = {}
        try:
            for row in self._rows("SELECT %s AS id, triggers FROM %s"
                                  % (col, table)):
                out[str(row["id"])] = self._load_triggers(row["triggers"])
        except sqlite3.Error:
            return {}
        return out

    def trigger_maps(self) -> dict:
        return {layer: self.get_triggers(layer) for layer in self._TRIGGER_TABLES}

    def set_triggers(self, layer: str, row_id: str, items) -> list:
        """写某层触发词（规范化后 JSON 数组）：types/chapters/sections/entries。"""
        from .triggers import normalize
        table = str(layer)
        if table not in self._TRIGGER_TABLES:
            raise ValueError("未知层级：%s" % layer)
        payload = json.dumps(normalize(items), ensure_ascii=False)
        with self.transaction():
            self._conn.execute("UPDATE %s SET triggers=? WHERE %s=?"
                               % (table, self._TRIGGER_TABLES[str(layer)]),
                               (payload, str(row_id)))
        return json.loads(payload)

    def merge_triggers(self, layer: str, row_id: str, items) -> list:
        """把新触发词并入既有行（去重、保持顺序）；已有内容不丢。"""
        current = self.get_triggers(layer).get(str(row_id), [])
        return self.set_triggers(layer, row_id, list(current) + list(items or []))
