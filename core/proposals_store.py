# -*- coding: utf-8 -*-
"""拆分提议存储（表 type_proposals，SPEC §8）：提议的增删查，不动条目数据本身。

store.py 已到 400 行门禁上限，因此 DAO 独立成模块；这里只通过 LibraryStore 暴露的
连接/事务辅助方法读写，不直接引用 sqlite3 模块（门禁：直连 sqlite 仅限 store.py 与 identity.py）。
"""
from __future__ import annotations

import json

from .models import content_hash, now_iso

STATUSES = ("pending", "accepted", "rejected")
_MAX_ITEMS = 5000


def proposal_id_for(source_type_id, entry_ids) -> str:
    """按「来源类型 + 条目集合」生成稳定 ID：同一拆分候选重复生成不会产生重复行。"""
    raw = json.dumps([str(source_type_id or ""), sorted(str(i) for i in entry_ids)],
                     ensure_ascii=False)
    return "tp-" + content_hash(raw)[:16]


def _decode(row) -> dict:
    data = dict(row)
    try:
        data["entry_ids"] = [str(i) for i in json.loads(data.get("entry_ids") or "[]")]
    except (ValueError, TypeError):
        data["entry_ids"] = []
    return data


def save_proposal(store, proposal: dict) -> dict:
    """写入一条 pending 提议；同 ID 已存在时：pending 原样返回，已决定则重置为新的 pending。"""
    entry_ids = [str(i) for i in (proposal.get("entry_ids") or []) if str(i)][:_MAX_ITEMS]
    if not entry_ids:
        raise ValueError("提议至少需要一条条目")
    pid = str(proposal.get("proposal_id") or "") or proposal_id_for(
        proposal.get("source_type_id", ""), entry_ids)
    existing = get_proposal(store, pid)
    if existing is not None and existing.get("status") == "pending":
        return existing
    values = (str(proposal.get("source_type_id", "") or ""),
              str(proposal.get("suggested_name", "") or ""),
              str(proposal.get("suggested_description", "") or ""),
              json.dumps(entry_ids, ensure_ascii=False),
              str(proposal.get("rationale", "") or ""),
              str(proposal.get("created_at") or now_iso()))
    with store.transaction():
        store._conn.execute("DELETE FROM type_proposals WHERE proposal_id=?", (pid,))
        store._conn.execute(
            "INSERT INTO type_proposals(proposal_id,source_type_id,status,suggested_name,"
            "suggested_description,entry_ids,rationale,created_at,decided_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (pid, values[0], "pending", values[1], values[2], values[3], values[4], values[5], ""))
    return get_proposal(store, pid) or {}


def list_proposals(store, status: str | None = None) -> list[dict]:
    """列出提议（可按状态过滤），新提议在前。"""
    if status is not None and status not in STATUSES:
        raise ValueError("未知提议状态: %s" % status)
    sql = "SELECT * FROM type_proposals"
    args = ()
    if status is not None:
        sql, args = sql + " WHERE status=?", (status,)
    sql += " ORDER BY created_at DESC, proposal_id"
    return [_decode(row) for row in store._rows(sql, args)]


def get_proposal(store, proposal_id: str) -> dict | None:
    row = store._one("SELECT * FROM type_proposals WHERE proposal_id=?", (str(proposal_id),))
    return _decode(row) if row else None


def decide_proposal(store, proposal_id: str, status: str) -> None:
    """只改提议状态（pending -> accepted/rejected），不动条目与类型。"""
    if status not in ("accepted", "rejected"):
        raise ValueError("决定只能是 accepted / rejected")
    store._write("UPDATE type_proposals SET status=?, decided_at=? WHERE proposal_id=?",
                 (status, now_iso(), str(proposal_id)))


def move_entries(store, entry_ids, type_id: str, chapter_id: str) -> int:
    """把条目同时迁移到新类型与新章节（entries.type_id 与 chapter_id 一起改）。"""
    ids = [str(i) for i in (entry_ids or []) if str(i)][:_MAX_ITEMS]
    if not ids:
        return 0
    cur = store._write("UPDATE entries SET type_id=?, chapter_id=?, updated_at=? "
                       "WHERE entry_id IN (%s)" % ",".join("?" * len(ids)),
                       (str(type_id), str(chapter_id), now_iso(), *ids))
    return int(cur.rowcount or 0)
