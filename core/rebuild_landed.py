# -*- coding: utf-8 -*-
"""落库状态校正（v46）：GET 进度时用真实 tidy_proposals + 真实四层计数校正文案。

缺陷（真机）：rebuild_full 收尾把「重建方案已生成（未落库）」写死进 kv last_tidy_progress，
用户在「整理审阅」里采纳落库后该 kv 不会重写，全量重建页就一直显示「未落库」；
且收尾 progress.detail 停在「组装落库 0/634」而 done=634，两处自相矛盾。

本模块只读（不新增路由、不写库）：面板每次 GET 调 landed() 重新判定 ——
accepted 报真实计数、pending 明确待审阅、被更新方案取代时报新方案 id。
"""
from __future__ import annotations

_MSG_LANDED = "已落库：%d 章 / %d 节 / %d 条"
_MSG_PENDING = "方案已生成，待审阅（尚未落库）"
_MSG_SUPERSEDED = "已被新方案 %s 取代"
_MSG_MISSING = "方案记录不存在（已被清理），未落库"
_SQL_ROW = "SELECT proposal_id,status,decided_at FROM tidy_proposals WHERE proposal_id=?"
_SQL_LATEST = ("SELECT proposal_id,decided_at FROM tidy_proposals WHERE status='accepted' "
               "ORDER BY decided_at DESC, rowid DESC LIMIT 1")
_VOID = {"discarded": "已丢弃", "rolled_back": "已回滚"}


def _row(store, sql, args=()) -> dict:
    """只读查询；替身 store 无 _one / 表不存在时按无记录处理（进度读取绝不 500）。"""
    try:
        row = store._one(sql, args)
    except Exception:  # noqa: BLE001 - 读不到方案表不能拖垮进度接口
        return {}
    return dict(row) if row is not None else {}


def _counts(store) -> dict:
    """真实四层计数（只走 store 公开只读接口）。"""
    try:
        return {"chapters": len(store.list_chapters()),
                "sections": len(store.list_sections()),
                "entries": len(store.list_entries())}
    except Exception:  # noqa: BLE001 - 计数读不到按 0，文案仍不得回退成「未落库」
        return {"chapters": 0, "sections": 0, "entries": 0}


def _item(status, proposal_id, decided_at, counts, message, superseded_by=None) -> dict:
    return {"status": status, "proposal_id": proposal_id, "decided_at": decided_at,
            "chapters": counts["chapters"], "sections": counts["sections"],
            "entries": counts["entries"], "superseded_by": superseded_by,
            "message": message}


def landed(store, proposal_id=None):
    """progress.landed：{status, proposal_id, chapters, sections, entries, decided_at, message}。

    判定顺序（多方案并存）：progress 指向的方案 > 库里最新被采纳的方案。
    status ∈ accepted / pending / superseded（discarded / rolled_back 归 superseded 并在文案里写明）。
    """
    if store is None:
        return None
    counts = _counts(store)
    pid = str(proposal_id or "")
    row = _row(store, _SQL_ROW, (pid,)) if pid else {}
    latest = _row(store, _SQL_LATEST)
    current = str(latest.get("proposal_id") or "")
    status = str(row.get("status") or "")
    decided = str(row.get("decided_at") or "")
    if status == "accepted" and current in ("", pid):
        return _item("accepted", pid, decided, counts,
                     _MSG_LANDED % (counts["chapters"], counts["sections"], counts["entries"]))
    if status == "accepted":
        return _item("superseded", pid, decided, counts,
                     _MSG_SUPERSEDED % current, superseded_by=current)
    if status == "pending":
        return _item("pending", pid, "", counts, _MSG_PENDING)
    if status in _VOID:
        return _item("superseded", pid, decided, counts, "方案%s，未落库" % _VOID[status])
    if current:  # 旧 kv 没带 proposal_id / 记录已被清理：以库里最新被采纳方案为准
        return _item("accepted", current, str(latest.get("decided_at") or ""), counts,
                     _MSG_LANDED % (counts["chapters"], counts["sections"], counts["entries"]))
    if pid:
        return _item("superseded", pid, "", counts, _MSG_MISSING)
    return None
