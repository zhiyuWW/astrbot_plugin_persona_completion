# -*- coding: utf-8 -*-
"""素材导入登记表（import_sources）：sha256 去重、条目来源溯源、素材改动后旧内容失效。

职责（用户口径）：
- 登记表按 realpath 记每个素材的 sha256/size/chars/种类/批次/状态，重复导入幂等；
- 条目落库时写入 source_realpath/source_sha256（溯源锚）；
- 素材内容变化（modified）在采纳/落库的**同一事务**内先删除该 realpath + 旧 sha 的条目
  （连同向量与 FTS），再写入新条目，保证旧内容不残留污染注入库；
- 台账写入全部经 LibraryStore 的事务/查询接口（本模块不直连 sqlite，gate 要求直连仅限
  store 层）；迁移见 core/store_sections.migrate_import_sources。

last_status 取值：imported / skipped_unchanged / skipped_duplicate / modified / missing / failed。
"""
from __future__ import annotations

import hashlib

from . import backup
from .models import now_iso

STATUSES = ("imported", "skipped_unchanged", "skipped_duplicate", "modified", "missing", "failed")
PLAN_PREFIX = "import_sources_plan:"
_SOURCE_COLUMNS = ("realpath", "rel", "sha256", "size", "chars", "type_name", "type_id",
                   "first_imported_at", "last_seen_at", "last_status", "batch_id", "entry_count",
                   "same_as")


def sha256_text(text) -> str:
    """正文内容的 sha256（按 UTF-8 原文，不做规范化，改动一个字符即变）。"""
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


# ----------------------------------------------------------------- 读
def list_sources(store, limit: int = 200, offset: int = 0) -> list[dict]:
    """已导入素材列表（最近出现优先）；上限默认 200，面板按需截断。"""
    rows = store._rows("SELECT * FROM import_sources ORDER BY last_seen_at DESC, rel "
                       "LIMIT ? OFFSET ?", (int(limit), int(offset)))
    return [dict(row) for row in rows]


def count_sources(store, status: str = "") -> int:
    sql = "SELECT COUNT(*) AS n FROM import_sources"
    args = ()
    if status:
        sql, args = sql + " WHERE last_status=?", (status,)
    row = store._one(sql, args)
    return int(row["n"] if row is not None else 0)


def rows_by_realpath(store) -> dict:
    """realpath -> 登记行（旧库无表/无列时返回空 dict，不抛）。"""
    try:
        rows = store._rows("SELECT * FROM import_sources")
    except Exception:  # noqa: BLE001 - 迁移未完成时读路径必须可用
        return {}
    return {str(row["realpath"]): dict(row) for row in rows}


def rows_by_sha(store) -> dict:
    """sha256 -> 登记行（同内容去重跨路径判定的数据源；同 sha 取最近出现的一条）。"""
    try:
        rows = store._rows("SELECT * FROM import_sources WHERE sha256<>'' "
                           "ORDER BY last_seen_at DESC")
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for row in rows:
        out.setdefault(str(row["sha256"]), dict(row))
    return out


# ----------------------------------------------------------------- 计划
def summary_of(sources) -> dict:
    """计划汇总（面板「将跳过」预览与诊断用；只读计数，不落库）。"""
    data = dict(sources or {})

    def count(key):
        return len(data.get(key) or [])

    imported, modified = count("imported"), count("modified")
    unchanged, duplicate = count("unchanged"), count("duplicates")
    roots, missing, errors = count("root_files"), count("missing"), count("errors")
    return {"total": len(data.get("materials") or []) or
            imported + modified + unchanged + duplicate + roots + errors,
            "imported": imported, "modified": modified, "unchanged": unchanged,
            "duplicate": duplicate, "root_files": roots, "missing": missing,
            "read_errors": errors}


def save_plan(store, proposal_id: str, sources) -> None:
    """把本批素材计划存 kv（按 proposal_id），供采纳时在同一事务里删旧/写台账。"""
    pid = str(proposal_id or "").strip()
    if not pid or not sources:
        return
    store.set_kv(PLAN_PREFIX + pid, sources)


def load_plan(store, proposal_id: str) -> dict:
    pid = str(proposal_id or "").strip()
    if not pid:
        return {}
    return store.get_kv(PLAN_PREFIX + pid, {}) or {}


# ----------------------------------------------------------------- 落库（调用方事务内）
def _stale_items(sources) -> list:
    """需要删除旧条目的素材项：modified 与「内容已由他人代表」的重复项（带 old_sha256）。"""
    out = []
    for key in ("modified", "duplicates"):
        for item in sources.get(key) or []:
            if str(item.get("realpath") or "") and str(item.get("old_sha256") or ""):
                out.append(item)
    return out


def _auto_backup(store) -> dict:
    """导入写库前快照（每个导入批只在此入口触发一次）；adopt 事务内已有 auto_adopt，跳过。"""
    if int(getattr(store, "_depth", 0) or 0) > 0:
        return {"ok": True, "status": "skipped", "reason": "auto_import", "id": "", "file": ""}
    return backup.safe_create("auto_import", store=store)


def apply_sources(store, sources) -> dict:
    """采纳/落库第一步：删除该 realpath + 旧 sha 的条目（含向量/FTS），返回删除清单。

    必须在调用方的写事务内执行，且只按 (source_realpath, source_sha256) 精确匹配：
    source_realpath 为空的历史条目不属于任何素材，永远不会被这里误删。
    """
    backup_info = _auto_backup(store)  # 同批导入只备一次（写库入口只有这一处）
    deleted = []
    with store.transaction():
        for item in _stale_items(sources or {}):
            rows = store._rows("SELECT entry_id FROM entries WHERE source_realpath=? AND "
                               "source_sha256=?",
                               (str(item["realpath"]), str(item["old_sha256"])))
            ids = [str(row["entry_id"]) for row in rows]
            if ids:
                deleted.extend(ids)
                store.delete_entries(ids)
    return {"deleted": deleted, "count": len(deleted), "backup": backup_info}


def _attribute(store, item) -> None:
    """按 source_file 兜底补齐溯源（LLM 蓝图重建 entry dict 可能丢字段）：只补空串，不覆盖。"""
    real, sha = str(item.get("realpath") or ""), str(item.get("sha256") or "")
    rel = str(item.get("rel") or "")
    if not real or not sha or not rel:
        return
    store._conn.execute("UPDATE entries SET source_realpath=?, source_sha256=? "
                        "WHERE source_file=? AND COALESCE(source_realpath,'')=''",
                        (real, sha, rel))


def _ensure_type(store, item, created: list) -> None:
    """采纳时补建种类（预览期不建，零写入）；不改既有种类名称/排序，也不写授权。"""
    type_id = str(item.get("type_id") or "").strip()
    name = str(item.get("type_name") or "").strip()
    if not type_id or store.get_type(type_id) is not None:
        return
    values = [int(getattr(row, "order", 0) or 0) for row in (store.list_types() or [])]
    store.ensure_type(type_id, name or type_id, "", order=(max(values) if values else 0) + 10)
    created.append(name or type_id)


def _entry_count(store, realpath: str, sha: str) -> int:
    row = store._one("SELECT COUNT(*) AS n FROM entries WHERE source_realpath=? AND "
                     "source_sha256=?", (realpath, sha))
    return int(row["n"] if row is not None else 0)


def _upsert(store, item, status: str, now: str, batch_id: str) -> None:
    real = str(item.get("realpath") or "")
    if not real:
        return
    sha = str(item.get("sha256") or "")
    prev = store._one("SELECT first_imported_at FROM import_sources WHERE realpath=?", (real,))
    first = str(prev["first_imported_at"] if prev is not None else "") or now
    store._conn.execute(
        "INSERT INTO import_sources(realpath,rel,sha256,size,chars,type_name,type_id,"
        "first_imported_at,last_seen_at,last_status,batch_id,entry_count,same_as) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(realpath) DO UPDATE SET "
        "rel=excluded.rel, sha256=excluded.sha256, size=excluded.size, chars=excluded.chars, "
        "type_name=excluded.type_name, type_id=excluded.type_id, "
        "last_seen_at=excluded.last_seen_at, last_status=excluded.last_status, "
        "batch_id=excluded.batch_id, entry_count=excluded.entry_count, "
        "same_as=excluded.same_as",
        (real, str(item.get("rel") or ""), sha, int(item.get("size") or 0),
         int(item.get("chars") or 0), str(item.get("type_name") or ""),
         str(item.get("type_id") or ""), first, now, status, str(batch_id or ""),
         _entry_count(store, real, sha) if sha else 0,
         str(item.get("same_as") or "")))


def commit_sources(store, sources, batch_id: str = "") -> dict:
    """采纳/落库第二步：补溯源、补种类、写登记表状态，并把未再出现的来源标 missing。

    missing 只改状态、不删条目（避免误删）；source_realpath 为空的历史条目不受影响。
    """
    data = dict(sources or {})
    now = now_iso()
    created = []
    with store.transaction():
        return _commit_inner(store, data, now, batch_id, created)


def _commit_inner(store, data, now, batch_id, created) -> dict:
    for item in (data.get("imported") or []) + (data.get("modified") or []):
        _attribute(store, item)
        _ensure_type(store, item, created)
    for key, status in (("imported", "imported"), ("modified", "modified"),
                        ("duplicates", "skipped_duplicate"),
                        ("unchanged", "skipped_unchanged")):
        for item in data.get(key) or []:
            _upsert(store, item, status, now, batch_id)
    for item in data.get("errors") or []:
        if isinstance(item, dict):
            _upsert(store, item, "failed", now, batch_id)
    for real in data.get("missing") or []:
        store._conn.execute("UPDATE import_sources SET last_status='missing', last_seen_at=? "
                            "WHERE realpath=?", (now, str(real)))
    return {"rows": count_sources(store), "types_created": created,
            "summary": summary_of(data)}


# ----------------------------------------------------------------- 面板视图
def panel_view(store, limit: int = 100) -> dict:
    """面板载荷：已导入素材列表（截断）+ 缺失计数 + 上次预览汇总。"""
    empty = {"items": [], "total": 0, "missing": 0, "preview": {}, "limit": int(limit)}
    if store is None:
        return empty
    try:
        rows = list_sources(store, limit)
        total = count_sources(store)
        missing = count_sources(store, "missing")
        preview = store.get_kv("import_registry_preview", {}) or {}
    except Exception:  # noqa: BLE001 - 面板只读视图不得因迁移问题 500
        return empty
    items = [{"rel": row.get("rel", ""), "type_name": row.get("type_name", ""),
              "chars": int(row.get("chars") or 0), "status": row.get("last_status", ""),
              "last_imported_at": row.get("last_seen_at", ""),
              "entry_count": int(row.get("entry_count") or 0)} for row in rows]
    return {"items": items, "total": total, "missing": missing,
            "preview": dict(preview) if isinstance(preview, dict) else {},
            "limit": int(limit)}
