# -*- coding: utf-8 -*-
"""语义整理方案的预览 / 落盘 / 回滚（从 core/tidy.py 拆出，保持单文件 ≤400 行）。

对外仍是 core.tidy 的同名函数（tidy.py 末尾重新导出），调用方无需改动。
落盘纪律：每个 op 先校验引用的条目/章/节是否真实存在；不通过记 rejected 跳过、不计 applied；
未知操作类型同样进 rejected，绝不静默成功。
"""
from __future__ import annotations

import hashlib
import json
import time

from . import backup, entry_filter, entry_normalize, import_registry
from .models import Entry, Section, entry_from_dict, now_iso

_ROLLBACK_KEY = "tidy_rollback:"
_SUPPORTED = ("create_type", "create_chapter", "create_section", "create", "rewrite",
              "merge", "move", "assign", "move_entry", "move_section")
class _SkipOp(Exception):
    """可拒绝的 op：校验不通过或类型未知；不写库、不计 applied。"""
def _pid() -> str:
    return "tidy-" + hashlib.md5((now_iso() + str(time.time())).encode()).hexdigest()[:12]

def _section_title(entry: dict) -> str:
    """从 source_heading（章 > 节 > 条目）还原节标题，避免把条目标题当节名。"""
    parts = [part.strip() for part in str(entry.get("source_heading") or "").split(">")]
    return (parts[1] if len(parts) > 1 and parts[1] else "正文")[:120]
def _require_entries(store, entry_ids) -> list:
    """校验 entry_ids 全部存在于库内；缺失则拒绝该 op（P0：空 id/幽灵 id 不得空转计成功）。"""
    ids = [str(item) for item in (entry_ids or []) if str(item or "").strip()]
    if not ids:
        raise _SkipOp("缺少 entry_ids")
    missing = [item for item in ids if store.get_entry(item) is None]
    if missing:
        raise _SkipOp("条目不存在：%s" % "、".join(missing[:5]))
    return ids
# ----------------------------------------------------------------- 预览
def _preview_merge(row: dict, op: dict) -> None:
    """merge 预览：并列两条原文 + 保留结果 + 即将丢弃的正文，并标注可回滚。"""
    ids = [str(item) for item in op.get("entry_ids") or []]
    dropped = op.get("drop_entries") or []
    drop_texts = [str(item.get("text") or "") for item in dropped]
    row.update({
        "keep": {"entry_id": ids[0] if ids else "", "text": str(op.get("text") or "")},
        "keep_text": str(op.get("text") or ""),
        "dropped": [{"entry_id": item.get("entry_id", ""), "title": item.get("title", ""),
                     "text": item.get("text", "")} for item in dropped],
        "drop_texts": drop_texts,
        "drop_chars": sum(len(text) for text in drop_texts),
        "warning": "合并将删除 %d 条正文（%d 字）；删除前写入 entry_revisions，可回滚"
                   % (len(dropped), sum(len(text) for text in drop_texts)),
    })

def preview(plan: dict, max_rows: int = 500) -> dict:
    """整批方案的差异预览：每条 op 标动作、可展开全文、默认勾选。"""
    rows = []
    for index, op in enumerate(plan.get("ops") or []):
        kind = str(op.get("kind", ""))
        row = {"index": index, "kind": kind,
               "checked": kind in ("create_chapter", "create_section"),
               "chapter_id": op.get("chapter_id", ""), "section_id": op.get("section_id", ""),
               "rationale": op.get("rationale", ""), "action": kind,
               "new": kind in ("create", "create_chapter", "create_section", "create_type"),
               "rewritten": kind in ("rewrite", "split"), "merged": kind == "merge",
               "moved": kind in ("move", "assign")}
        entry = op.get("entry") or {}
        row["title"] = entry.get("title") or op.get("title", "")
        row["text"] = entry.get("text") if entry else op.get("text", "")
        row["entry_ids"] = [entry["entry_id"]] if entry.get("entry_id") else list(
            op.get("entry_ids") or [])
        if kind in ("rewrite", "split"):
            row["before"] = str(entry.get("text") or "")
            row["after"] = str(op.get("text") or "")
        if kind == "merge":
            _preview_merge(row, op)
        elif kind not in _SUPPORTED:
            row["checked"] = False
            row["invalid"] = "未知或未实现的操作：%s（落盘时被拒绝）" % kind
        rows.append(row)
    return {"rows": rows[:max_rows], "total": len(rows), "mode": plan.get("mode", ""),
            "rationale": plan.get("rationale", ""), "rejected": plan.get("rejected") or [],
            "blueprint": plan.get("blueprint") or []}

def save_proposal(store, batch_id: str, plan: dict, report: dict = None) -> dict:
    """把整批方案存 tidy_proposals（pending）；面板预览读它，采纳/丢弃改状态。"""
    proposal = {"proposal_id": _pid(), "batch_id": batch_id or "", "status": "pending",
                "ops": json.dumps(plan.get("ops") or [], ensure_ascii=False),
                "preview": json.dumps(preview(plan), ensure_ascii=False),
                "report": json.dumps(report or {}, ensure_ascii=False),
                "source": str(plan.get("mode", "")), "created_at": now_iso(), "decided_at": ""}
    rowid = store._insert("tidy_proposals", proposal) if hasattr(store, "_insert") else ""
    return {"proposal_id": proposal["proposal_id"], "batch_id": proposal["batch_id"],
            "mode": plan.get("mode", ""), "ops": len(plan.get("ops") or []), "_rowid": rowid}

def list_proposals(store, status: str = "pending", limit: int = 20) -> list:
    rows = store._rows("SELECT proposal_id,batch_id,status,source,report,created_at,decided_at "
                       "FROM tidy_proposals" + (" WHERE status=?" if status else "") +
                       " ORDER BY created_at DESC LIMIT ?",
                       ((status,) if status else ()) + (int(limit),))
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["report"] = json.loads(item.get("report") or "{}")
        except (ValueError, TypeError):
            item["report"] = {}
        out.append(item)
    return out

def get_proposal(store, proposal_id: str):
    row = store._one("SELECT * FROM tidy_proposals WHERE proposal_id=?", (proposal_id,))
    if row is None:
        return None
    data = dict(row)
    for key, fallback in (("ops", []), ("preview", {}), ("report", {})):
        try:
            data[key] = json.loads(data.get(key) or json.dumps(fallback))
        except (ValueError, TypeError):
            data[key] = fallback
    return data

# ----------------------------------------------------------------- 落盘
def _mark(stats: dict, key: str, count: int = 1) -> None:
    """落盘诊断计数（触发词降级/补写）。"""
    stats[key] = stats.get(key, 0) + count

def _trigger_items(layer, raw, texts, stats) -> list:
    """缺 triggers 时用机械 fallback 降级补足，并计入诊断（不静默丢）。"""
    from . import triggers
    items, degraded = triggers.ensure_layer(raw, *[text for text in texts if text])
    if degraded:
        _mark(stats, "triggers_fallback_" + str(layer))
    return items

def _screen_op(op: dict, stats: dict) -> tuple:
    """落库前唯一收口：先 v37 人称/素材硬闸门，再 A1~A8+元话语；拒收按原因码计数。"""
    kind = str(op.get("kind") or "")
    entry = op.get("entry") or {}
    if kind not in ("create", "rewrite"):
        return True, ""
    passed, code = entry_normalize.gate_entry(op, stats)
    if not passed:
        return False, code
    title = str(entry.get("title") or "") if kind == "create" else ""
    text = str(entry.get("text") if kind == "create" else op.get("text") or "")
    passed, code = entry_filter.screen(title, text)
    bucket = stats["filter"]
    if passed:
        bucket["passed"] += 1
        return True, ""
    bucket["rejected"] += 1
    bucket["reasons"][code] = bucket["reasons"].get(code, 0) + 1
    return False, code

def _create(store, entry: dict, touched: set, stats: dict) -> None:
    """create op：章/节缺失时按结构元数据补建（节标题取源节名，不用条目标题）。"""
    if not entry or not entry.get("entry_id"):
        raise _SkipOp("create 缺少 entry")
    cid = str(entry["chapter_id"])
    if store.get_chapter(cid) is None:
        blocked = entry_filter.chapter_blocked(str(entry.get("title") or ""))
        if blocked:
            raise _SkipOp("chapter_rejected:" + blocked)
        store.create_chapter(str(entry.get("type_id") or ""),
                             str(entry.get("title") or "")[:120], chapter_id=cid)
    sid = str(entry.get("section_id") or "")
    if sid and store.get_section(sid) is None:
        store.upsert_section(Section(section_id=sid, chapter_id=cid,
                                     title=_section_title(entry)))
    keys = ("entry_id", "type_id", "chapter_id", "section_id", "title", "text", "summary",
            "role", "source_file", "source_heading", "source_start", "source_end",
            "content_hash", "source_realpath", "source_sha256")
    store.create_entry(Entry(**{key: entry.get(key) for key in keys if key in entry}))
    items = _trigger_items("entries", entry.get("triggers"),
                           (str(entry.get("title") or ""), str(entry.get("text") or "")), stats)
    store.set_triggers("entries", str(entry["entry_id"]), items)
    _mark(stats, "triggers_set_entries")
    touched.add(entry["type_id"])

def _create_chapter(store, op: dict, stats: dict) -> None:
    cid = str(op.get("chapter_id") or "").strip()
    if not cid:
        raise _SkipOp("create_chapter 缺少 chapter_id")
    title = str(op.get("title") or "")[:120]
    created = store.get_chapter(cid) is None
    if created:
        store.create_chapter(str(op.get("type_id") or cid.split("-")[0]), title,
                             order=int(op.get("order") or 0), chapter_id=cid)
    if op.get("triggers") or created:
        store.set_triggers("chapters", cid,
                           _trigger_items("chapters", op.get("triggers"), (title,), stats))
        _mark(stats, "triggers_set_chapters")

def _create_section(store, op: dict, stats: dict) -> None:
    sid = str(op.get("section_id") or "").strip()
    if not sid:
        raise _SkipOp("create_section 缺少 section_id")
    cid = str(op.get("chapter_id") or "")
    if not cid or store.get_chapter(cid) is None:
        raise _SkipOp("create_section 的章不存在：%s" % cid)
    title = str(op.get("title") or "").strip() or "正文"
    created = store.get_section(sid) is None
    store.upsert_section(Section(section_id=sid, chapter_id=cid, title=title[:120],
                                 sort_order=int(op.get("order") or 0)))
    if op.get("triggers") or created:
        store.set_triggers("sections", sid,
                           _trigger_items("sections", op.get("triggers"), (title,), stats))
        _mark(stats, "triggers_set_sections")

def _apply_move(store, op: dict, touched: set):
    """move_entry / move_section：条目移节或跨章移动（entry_id 不变），返回回滚快照。"""
    ids = _require_entries(store, op.get("entry_ids"))
    section_id = str(op.get("section_id") or "")
    chapter_id = str(op.get("chapter_id") or "")
    if not section_id and not chapter_id:
        raise _SkipOp("%s 未指定目标节/章" % op.get("kind"))
    if section_id and store.get_section(section_id) is None:
        raise _SkipOp("目标节不存在：%s" % section_id)
    if chapter_id and store.get_chapter(chapter_id) is None:
        raise _SkipOp("目标章不存在：%s" % chapter_id)
    struct = []
    for entry_id in ids:
        entry = store.get_entry(entry_id)
        struct.append({"entry_id": entry_id, "prev_section": entry.section_id,
                       "prev_chapter": entry.chapter_id})
    if section_id:
        store.move_entry_to_section(ids, section_id)
    if chapter_id:
        store.bulk_update_chapter(ids, chapter_id)
    touched.add(store.get_entry(ids[0]).type_id)
    return {"struct": struct}

def _apply_merge(store, op: dict, touched: set):
    """merge op：保留一条完整正文、删除其余；返回回滚记录（原文 + 被删行快照）。"""
    ids = _require_entries(store, op.get("entry_ids"))
    text = str(op.get("text") or "")
    if not text.strip():
        raise _SkipOp("merge 缺少保留正文")
    keep, drops = ids[0], ids[1:]
    prev = store.get_entry(keep)
    dropped = [dict(store.get_entry(item).__dict__) for item in drops]
    store.update_entry(keep, text=text, reason="tidy:merge")
    if drops:
        store.delete_entries(drops)
    touched.add(prev.type_id)
    return {"keep_id": keep, "prev_text": prev.text, "dropped": dropped}

def _apply_one(store, op: dict, touched: set, stats: dict):
    """应用单个 op；不合法/未实现 -> _SkipOp。返回回滚记录或 None。"""
    kind = op.get("kind")
    if kind == "create":
        _create(store, op.get("entry") or {}, touched, stats)
        return None
    if kind == "create_type":
        tid = str(op.get("type_id") or "").strip()
        if not tid:
            raise _SkipOp("create_type 缺少 type_id")
        if store.get_type(tid) is None:
            store.ensure_type(tid, str(op.get("name") or tid), order=int(op.get("order") or 0))
        return None
    if kind == "create_chapter":
        _create_chapter(store, op, stats)
        return None
    if kind == "create_section":
        _create_section(store, op, stats)
        return None
    if kind == "rewrite":
        ids = _require_entries(store, op.get("entry_ids"))
        if not str(op.get("text") or "").strip():
            raise _SkipOp("rewrite 缺少正文")
        store.update_entry(ids[0], text=str(op["text"]), reason="tidy:rewrite")
        return None
    if kind == "merge":
        return _apply_merge(store, op, touched)
    if kind in ("move", "assign", "move_entry", "move_section"):
        return _apply_move(store, op, touched)
    raise _SkipOp("未知或未实现的操作类型：%s" % kind)

def adopt(store, proposal: dict, selected=None, progress=None) -> dict:
    """用户确认后落盘：单事务内应用勾选的 op；rejected 不计 applied；merge 可回滚。"""
    ops = list(proposal.get("ops") or [])
    if selected is not None:
        ops = [op for index, op in enumerate(ops) if index in selected]
    proposal_id = str(proposal.get("proposal_id") or "")
    status = str(proposal.get("status") or "")
    if not status and proposal_id:
        record = get_proposal(store, proposal_id) or {}
        status = str(record.get("status") or "")
    status = status or "pending"
    if status != "pending":
        raise ValueError("整理方案状态为 %s，不能重复采纳" % status)
    sources = import_registry.load_plan(store, proposal_id)
    blocked = {str(op.get("chapter_id")): str(op.get("title") or "")
               for op in ops if str(op.get("kind")) == "create_chapter"
               and entry_filter.chapter_blocked(str(op.get("title") or ""))}
    chapter_hits = set(blocked.values())
    touched, applied, rejected, merges, structs = set(), 0, [], [], []
    stats = {"filter": {"passed": 0, "rejected": 0, "reasons": {}}}
    backup_info = backup.safe_create("auto_adopt", store=store)  # 落库前快照；失败不阻断
    with store.transaction():
        source_result = import_registry.apply_sources(store, sources) if sources else {
            "deleted": [], "count": 0}
        for index, op in enumerate(ops):
            if progress is not None:
                progress.update(index + 1, len(ops), detail="组装落库 %d/%d：写入条目" % (index + 1, len(ops)))
            cid = str((op.get("entry") or {}).get("chapter_id") or op.get("chapter_id") or "")
            if cid and cid in blocked:
                rejected.append({"index": index, "kind": str(op.get("kind", "")),
                                 "reason": "chapter_rejected:" + blocked[cid]})
                continue
            passed, code = _screen_op(op, stats)
            if not passed:
                rejected.append({"index": index, "kind": str(op.get("kind", "")),
                                 "reason": "entry_filter:" + code})
                continue
            try:
                record = _apply_one(store, op, touched, stats)
            except _SkipOp as exc:
                reason = str(exc)
                rejected.append({"index": index, "kind": str(op.get("kind", "")), "reason": reason})
                if reason.startswith("chapter_rejected:"):
                    chapter_hits.add(reason.split(":", 1)[1])
                continue
            if record and record.get("keep_id"):
                merges.append(record)
            elif record and record.get("struct"):
                structs.extend(record["struct"])
            applied += 1
        source_commit = (import_registry.commit_sources(
            store, sources, batch_id=str(proposal.get("batch_id") or ""))
            if sources else {})
        if (merges or structs) and proposal_id:
            store.set_kv(_ROLLBACK_KEY + proposal_id,
                         {"proposal_id": proposal_id, "merges": merges, "structs": structs})
        store._conn.execute("UPDATE tidy_proposals SET status='accepted', decided_at=? "
                            "WHERE proposal_id=?", (now_iso(), proposal_id))
    trigger_stats = {key: value for key, value in stats.items() if key.startswith("triggers_")}
    return {"proposal_id": proposal_id, "applied": applied, "rejected": rejected,
            "failed": [], "types": sorted(touched),
            "deleted_entries": list(source_result.get("deleted") or []),
            "sources": import_registry.summary_of(sources) if sources else {},
            "registry": source_commit,
            "diagnostics": {"chapters_rejected": len(chapter_hits),
                            "rejected_chapter_titles": sorted(chapter_hits),
                            "rejected_person": int(stats.get("rejected_person") or 0),
                            "rejected_material": int(stats.get("rejected_material") or 0),
                            "rejected_reasons": dict(stats.get("rejected_reasons") or {}),
                            "entry_filter": dict(stats["filter"]["reasons"]) and
                            {"rejected": stats["filter"]["rejected"],
                             "passed": stats["filter"]["passed"],
                             "reasons": dict(stats["filter"]["reasons"])} or
                            {"rejected": 0, "passed": stats["filter"]["passed"], "reasons": {}},
                            "triggers": trigger_stats, "backup": backup_info},
            "rollback_key": (_ROLLBACK_KEY + proposal_id) if (merges or structs) else ""}

def rollback_proposal(store, proposal_id: str) -> dict:
    """回滚某次采纳的 merge：正文从 entry_revisions 取原值，被删条目按其快照重建。"""
    data = store.get_kv(_ROLLBACK_KEY + proposal_id) or {}
    merges = data.get("merges") or []
    structs = data.get("structs") or []
    if not merges and not structs:
        return {"proposal_id": proposal_id, "restored": 0,
                "reason": "没有可回滚的结构/合并记录"}
    restored = 0
    with store.transaction():
        for item in structs:
            entry_id = str(item.get("entry_id") or "")
            if store.get_entry(entry_id) is None:
                continue
            prev_section = str(item.get("prev_section") or "")
            prev_chapter = str(item.get("prev_chapter") or "")
            if prev_section and store.get_section(prev_section) is not None:
                store.move_entry_to_section([entry_id], prev_section)
            if prev_chapter and store.get_chapter(prev_chapter) is not None:
                store.bulk_update_chapter([entry_id], prev_chapter)
            restored += 1
        for item in merges:
            keep_id = str(item.get("keep_id") or "")
            prev = str(item.get("prev_text") or "")
            for rev in store.list_entry_revisions(keep_id, limit=20):
                if rev.get("reason") == "tidy:merge":
                    prev = str(rev.get("text") or prev)
                    break
            if prev and store.get_entry(keep_id) is not None:
                store.update_entry(keep_id, text=prev, reason="tidy:rollback")
                restored += 1
            for row in item.get("dropped") or []:
                if store.get_entry(str(row.get("entry_id"))) is None:
                    store.create_entry(entry_from_dict(row))
                    restored += 1
        store._conn.execute("UPDATE tidy_proposals SET status='rolled_back', decided_at=? "
                            "WHERE proposal_id=?", (now_iso(), proposal_id))
    return {"proposal_id": proposal_id, "restored": restored}

def discard(store, proposal_id: str) -> dict:
    with store.transaction():
        store._conn.execute("UPDATE tidy_proposals SET status='discarded', decided_at=? "
                            "WHERE proposal_id=?", (now_iso(), proposal_id))
    return {"proposal_id": proposal_id, "discarded": True}
