# -*- coding: utf-8 -*-
"""拆分提议面板后端（SPEC §8）：列出 pending 提议、触发生成、人工决定采纳/忽略。

采纳是唯一会改库的动作，且必须在用户明确点「创建新类型并迁移」之后发生：
事务内创建新类型 → 建一个迁移章节 → 把用户勾选的条目搬过去 → 提议置 accepted。
插件自身绝不自动采纳（DEFAULT_NO_AUTO 语义在本模块靠「只有 decide 才写」保证）。
"""
from __future__ import annotations

import dataclasses

from . import panel_actions as A
from . import proposals_store as PS
from . import rebuild_split as R
from .panel_guard import PanelError, as_int

MAX_MOVE = 500           # 一次迁移条目上限（与其它批量接口同量级）
DETAIL_LIMIT = 200       # 列提议时返回的条目明细上限（超出只给计数，避免响应过大）
MIN_ENTRIES_FLOOR = 2    # 生成接口允许的最小条目门槛（便于小库/测试）


def _plain(obj):
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    return obj


def _ids(raw):
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise PanelError("entry_ids 必须是字符串列表")
    out = []
    for item in raw:
        entry_id = str(item or "").strip()
        if entry_id and entry_id not in out:
            out.append(entry_id)
    return out


def _enrich(store, row, chapters=None) -> dict:
    """提议 + 来源类型名 + 条目明细（前端抽屉据此展示与勾选）。"""
    data = dict(row)
    type_row = store.get_type(row["source_type_id"])
    data["source_type_name"] = getattr(type_row, "name", "") or row["source_type_id"]
    source_entries = store.list_entries(type_id=row["source_type_id"]) or []
    data["source_entry_count"] = len(source_entries)
    chapters = chapters if chapters is not None else {
        chapter.chapter_id: chapter for chapter in (store.list_chapters() or [])}
    items = []
    for entry_id in (row.get("entry_ids") or [])[:DETAIL_LIMIT]:
        entry = store.get_entry(entry_id)
        if entry is None:
            items.append({"entry_id": entry_id, "title": "（已不存在）", "missing": True,
                          "chapter_title": "", "chars": 0})
            continue
        chapter = chapters.get(entry.chapter_id)
        items.append({"entry_id": entry_id, "title": entry.title or entry.entry_id,
                      "chapter_title": getattr(chapter, "title", "") or "",
                      "chars": len(entry.text or ""), "missing": False})
    data["entries"] = items
    data["entry_count"] = len(row.get("entry_ids") or [])
    data["truncated"] = data["entry_count"] > len(items)
    return data


def proposals_payload(api) -> dict:
    """GET /panel/proposals：列出 pending 提议（含来源类型名与条目明细）。"""
    store = A._store(api)
    rows = PS.list_proposals(store, "pending")
    chapters = {chapter.chapter_id: chapter for chapter in (store.list_chapters() or [])}
    items = [_enrich(store, row, chapters) for row in rows]
    in_sim_min, _note = R.resolve_in_sim_min(getattr(api.plugin, "config", None))
    return {"items": items, "total": len(items), "in_sim_min": round(in_sim_min, 4),
            "in_sim_min_default": R.IN_SIM_MIN}


def generate(api, body) -> dict:
    """POST /panel/proposals/generate：跑一次拆分算法并保存 pending 提议（不迁移任何条目）。"""
    store = A._store(api)
    min_entries = as_int(body.get("min_entries", 24), 24, MIN_ENTRIES_FLOOR, 500)
    in_sim_min, in_sim_note = R.resolve_in_sim_min(getattr(api.plugin, "config", None),
                                                   body.get("in_sim_min"))
    proposals = R.propose_splits(store, min_entries=min_entries, in_sim_min=in_sim_min)
    saved = [PS.save_proposal(store, proposal) for proposal in proposals]
    chapters = {chapter.chapter_id: chapter for chapter in (store.list_chapters() or [])}
    items = [_enrich(store, row, chapters) for row in saved if row]
    return {"created": len(items), "min_entries": min_entries,
            "in_sim_min": round(in_sim_min, 4), "in_sim_min_default": R.IN_SIM_MIN,
            "in_sim_min_note": in_sim_note, "items": items,
            "note": "提议不会自动生效，必须由你审阅采纳；默认没有任何指南被注入。"}


def decide(api, body) -> dict:
    """POST /panel/proposals/decide：reject 只改状态；accept 由用户确认后建类型并迁移条目。"""
    store = A._store(api)
    proposal_id = str(body.get("proposal_id", "") or "").strip()
    if not proposal_id:
        raise PanelError("缺少 proposal_id")
    action = str(body.get("action", "") or "").strip()
    proposal = PS.get_proposal(store, proposal_id)
    if proposal is None:
        raise PanelError("提议不存在：" + proposal_id, 404)
    if proposal.get("status") != "pending":
        raise PanelError("该提议已处理过（%s），请刷新列表" % proposal.get("status"), 409)
    if action == "reject":
        PS.decide_proposal(store, proposal_id, "rejected")
        return {"proposal_id": proposal_id, "status": "rejected", "moved": 0}
    if action != "accept":
        raise PanelError("action 只能是 accept / reject")
    return _accept(store, proposal, body)


def _unique_type_id(store, base: str) -> str:
    candidate, seq = base, 2
    while store.get_type(candidate) is not None:
        candidate = "%s-%d" % (base, seq)
        seq += 1
        if seq > 99:
            raise PanelError("无法生成唯一类型 ID", 500)
    return candidate


def _next_order(store) -> int:
    values = [int(getattr(row, "order", 0) or 0) for row in (store.list_types() or [])]
    return (max(values) if values else 0) + 10


def _accept(store, proposal, body) -> dict:
    name = str(body.get("name") or proposal.get("suggested_name") or "").strip()
    if not name:
        raise PanelError("新类型名称不能为空")
    description = str(body.get("description") or proposal.get("suggested_description") or "").strip()
    if not description:
        raise PanelError("类型必须填写一句边界说明")
    raw = body.get("entry_ids")
    entry_ids = _ids(proposal.get("entry_ids") or [] if raw is None else raw)
    if not entry_ids:
        raise PanelError("至少勾选一条要迁移的条目")
    if len(entry_ids) > MAX_MOVE:
        raise PanelError("一次最多迁移 %d 条条目" % MAX_MOVE)
    source_type_id = proposal["source_type_id"]
    bad = []
    for entry_id in entry_ids:
        entry = store.get_entry(entry_id)
        if entry is None or entry.type_id != source_type_id:
            bad.append(entry_id)
    if bad:
        raise PanelError("以下条目不属于原类型或已不存在：" + "、".join(bad[:5])
                         + ("等 %d 条" % len(bad) if len(bad) > 5 else ""))
    new_type_id = _unique_type_id(store, A._new_type_id(name))
    with store.transaction():
        store.ensure_type(new_type_id, name, description, _next_order(store))
        chapter = store.create_chapter(new_type_id, "迁移条目", order=10)
        moved = PS.move_entries(store, entry_ids, new_type_id, chapter.chapter_id)
        PS.decide_proposal(store, proposal["proposal_id"], "accepted")
    return {"proposal_id": proposal["proposal_id"], "status": "accepted",
            "type": _plain(store.get_type(new_type_id)), "chapter_id": chapter.chapter_id,
            "moved": int(moved), "entry_ids": entry_ids,
            "source_remaining": len(store.list_entries(type_id=source_type_id) or [])}
