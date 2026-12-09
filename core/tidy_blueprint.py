# -*- coding: utf-8 -*-
"""语义整理·两步互补：Jev 判定（decision 通道）+ LLM 生成（chat 通道）。

职责分工（用户硬要求）：Jev 只回答「是/否」；LLM 只做生成（结构蓝图 + 润色改写）；
章/节数量与名称由蓝图决定，素材标题只作候选线索；条目正文唯一来源是素材原文。
落库前另有确定性闸门：章名过滤（整章不建）+ 人称改写校验（core/entry_filter.py）。
无 chat provider 时返回 mode=none（调用方降级为「只判定不改写」的既有路径）。
"""
from __future__ import annotations

import json
import re
import time

from . import blueprint_send as BS
from . import entry_filter, entry_normalize
from . import tidy as T
from . import tidy_prompt
from . import tidy_names as TN
from . import triggers as TR
from .tidy_watch import ASSEMBLY_STEPS
from .models import Entry, Section
from .tidy_first_person import (accepted_rewrite_ops, chat_meta as _chat_meta, chat_text,
                                extract_json, fact_grounded, first_person_ok,
                                rewrite_ops as fp_rewrite_ops)

_chat_text, _extract_json = chat_text, extract_json  # 兼容既有测试/调用方的旧私有名


def _log(logger, **fields) -> None:
    """结构化诊断日志：一行 [tidy] key=value，不外传原文。"""
    if logger is None:
        return
    try:
        logger.info("[tidy] %s", " ".join("%s=%s" % item for item in fields.items()))
    except Exception:  # noqa: BLE001 - 日志失败不影响整理
        pass


def _num(config, dotted: str, default, cast):
    from .constants import get_cfg
    try:
        return cast(get_cfg(config, dotted, default))
    except (TypeError, ValueError):
        return default


def _entry_line(row: dict, limit: int = 200) -> str:
    text = str(row.get("text") or "").replace("\n", " ")
    return "- id=%s 种类=%s 原标题=%s 素材章=%s 正文=%s" % (
        row["entry_id"], row.get("type_id", ""), row.get("title", ""),
        row.get("chapter_id", ""), text[:limit])


def _build_prompt(rows, base: str, allowed_types, stats: str) -> str:
    """生成段提示词：把一批候选条目交给 LLM，要求输出严格 JSON 蓝图。"""
    head = ("请为下面这批素材条目设计「种类→章→节→条目」结构。只输出一个 JSON 对象，不要解释。\n"
            "格式：{\"chapters\":[{\"type_id\":\"种类\",\"title\":\"章名\",\"summary\":\"一句话\","
            "\"triggers\":[\"触发词\"],\"sections\":[{\"title\":\"节名\",\"triggers\":[\"触发词\"],"
            "\"entry_ids\":[\"条目id\"]}]}],"
            "\"entry_triggers\":[{\"entry_id\":\"条目id\",\"triggers\":[\"触发词\"]}],"
            "\"rewrites\":[{\"entry_id\":\"条目id\",\"text\":\"润色后正文\",\"reason\":\"改动原因\"}]}\n"
            "硬性规则：① 章与节的数量、名称由你规划，不要照抄素材章名；② 每个条目 id 必须且只能出现一次；"
            "③ 允许的种类仅限：%s；④ rewrites 只做润色，不得新增事实；没有改写就给空数组；"
            "⑤ 四层触发词都要给：章 triggers、节 triggers、entry_triggers 每条 3~8 个、单个 2~6 字/词、"
            "不是句子、去重小写。\n%s\n"
            % ("、".join(allowed_types), stats))
    return base + "\n\n" + head + "\n".join(_entry_line(row) for row in rows)


def _norm_title(text: str) -> str:
    return re.sub(r"[\s　]+", "", str(text or "")).strip()[:60]


def _sanitize(raw, rows, allowed_types, diag=None) -> list:
    """把模型 JSON 收敛成合法蓝图：类型白名单、条目只出现一次、章/节名非空、四层触发词。"""
    by_id = {row["entry_id"]: row for row in rows}
    seen, chapters = set(), []
    for item in (raw or {}).get("chapters") or []:
        if not isinstance(item, dict):
            continue
        sections = []
        for sec in item.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            ids = [str(eid) for eid in sec.get("entry_ids") or []
                   if str(eid) in by_id and str(eid) not in seen]
            for eid in ids:
                seen.add(eid)
            if ids:
                sections.append({"title": _norm_title(sec.get("title")) or "正文",
                                 "entry_ids": ids,
                                 "triggers": TR.layer_triggers(sec, diag, "sections"),
                                 "entry_triggers": TR.entry_trigger_map(raw, ids, by_id, diag)})
        if not sections:
            continue
        blocked = entry_filter.chapter_blocked(_norm_title(item.get("title")))
        if blocked:
            diag["chapters_rejected"] = diag.get("chapters_rejected", 0) + 1
            diag["rejected_chapter_titles"].append(_norm_title(item.get("title")))
            continue
        type_id = str(item.get("type_id") or "")
        majority = by_id[sections[0]["entry_ids"][0]].get("type_id", "")
        if type_id not in allowed_types:
            type_id = majority
        chapters.append({"type_id": type_id, "title": _norm_title(item.get("title")) or "未命名章",
                         "summary": str(item.get("summary") or "")[:120],
                         "triggers": TR.layer_triggers(item, diag, "chapters"),
                         "sections": sections})
    return chapters


def _merge_tree(tree: list, chapters: list) -> list:
    """跨批次合并蓝图：同（种类,章名）合并、同（章,节名）合并，保持首次出现顺序。"""
    index = {(item["type_id"], item["title"]): item for item in tree}
    for chapter in chapters:
        key = (chapter["type_id"], chapter["title"])
        target = index.get(key)
        if target is None:
            index[key] = chapter
            tree.append(chapter)
            continue
        if not target.get("triggers"):
            target["triggers"] = list(chapter.get("triggers") or [])
        pos = {sec["title"]: sec for sec in target["sections"]}
        for sec in chapter["sections"]:
            if sec["title"] in pos:
                merged = pos[sec["title"]]
                merged["entry_ids"].extend(sec["entry_ids"])
                merged.setdefault("entry_triggers", {}).update(sec.get("entry_triggers") or {})
                if not merged.get("triggers"):
                    merged["triggers"] = list(sec.get("triggers") or [])
            else:
                target["sections"].append(sec)
                pos[sec["title"]] = sec
    return tree


def _apply_names(chapters, name_rejected, diag) -> None:
    """Jev 否决的名称改为确定性编号名；章名/节名都由整理决定，不回落素材标题。"""
    for c_index, chapter in enumerate(chapters):
        if chapter["title"] in name_rejected:
            chapter["title"] = "第%d章" % (c_index + 1)
            diag["rejected_chapter_names"] = diag.get("rejected_chapter_names", 0) + 1
        for s_index, sec in enumerate(chapter["sections"]):
            if sec["title"] in name_rejected:
                sec["title"] = "第%d节" % (s_index + 1)
                diag["rejected_section_names"] = diag.get("rejected_section_names", 0) + 1


def _create_ops(tree, docs, diag) -> list:
    """把蓝图落成 create 操作集：章/节 id 由蓝图顺序生成，entry_id 保持素材侧不变。"""
    by_id = {}
    for doc in docs:
        for entry in doc.get("entries") or []:
            by_id.setdefault(entry.entry_id, entry)
    ops, used = [], set()
    for c_index, chapter in enumerate(tree):
        cid = "%s-b%02d" % (chapter["type_id"][:24], c_index + 1)
        ops.append({"kind": "create_chapter", "chapter_id": cid,
                    "type_id": chapter["type_id"], "title": chapter["title"][:120],
                    "order": c_index + 1, "triggers": list(chapter.get("triggers") or []),
                    "rationale": "蓝图章（LLM 规划 + Jev 复核）"})
        for s_index, sec in enumerate(chapter["sections"]):
            sid = "%s-s%02d" % (cid, s_index + 1)
            ops.append({"kind": "create_section", "section_id": sid, "chapter_id": cid,
                        "title": sec["title"][:120], "order": s_index + 1,
                        "triggers": list(sec.get("triggers") or [])})
            for eid in sec["entry_ids"]:
                entry = by_id.get(eid)
                if entry is None:
                    diag["missing_entries"] = diag.get("missing_entries", 0) + 1
                    continue
                body, code = entry_normalize.review_entry(chapter["type_id"], entry.title, entry.text)
                if code:
                    key = "rejected_person" if code.startswith("person") else "rejected_material"
                    diag[key] = diag.get(key, 0) + 1
                    continue
                final_id = eid if eid not in used else "%s-%d" % (eid, len(used) + 1)
                used.add(final_id)
                if final_id != eid:
                    diag["renamed_entry_ids"] = diag.get("renamed_entry_ids", 0) + 1
                ops.append({"kind": "create", "entry": {
                    "entry_id": final_id, "type_id": chapter["type_id"], "chapter_id": cid,
                    "section_id": sid,
                    "triggers": list((sec.get("entry_triggers") or {}).get(eid) or []),
                    "title": entry.title, "text": body,
                    "summary": getattr(entry, "summary", ""), "role": getattr(entry, "role", "body"),
                    "source_file": getattr(entry, "source_file", ""),
                    "source_heading": getattr(entry, "source_heading", ""),
                    "source_start": getattr(entry, "source_start", 0),
                    "source_end": getattr(entry, "source_end", 0),
                    "content_hash": getattr(entry, "content_hash", "")}})
    return ops


def _degrade(diag, code, reason, logger=None) -> dict:
    diag["degrade_code"], diag["degrade_reason"] = code, reason
    diag["duration_ms"] = int((time.time() - diag.get("_started", time.time())) * 1000)
    _log(logger, mode="none", degrade=code, reason=reason)
    return {"mode": "none", "ops": [], "rationale": reason, "truncated": 0,
            "blueprint": [], "diagnostics": diag}


async def blueprint_plan(chat_provider, decision_service, doc_files, config=None, logger=None,
                         prompt_info=None, merge_ops=None, on_batch=None, on_stage=None) -> dict:
    """两步互补整理：LLM 产蓝图/改写 → Jev 复核名称与拆节 → 结构 op + 合并/改写 op。"""
    started = time.time()
    meta = T._prompt_meta(prompt_info)
    diag = {"mode": "none", "provider": "chat", "model": "", "prompt_sha256": meta.get("sha256", ""),
            "prompt_sha256_8": str(meta.get("sha256", ""))[:8], "prompt_edited": bool(meta.get("edited")),
            "candidates_total": sum(len(doc.get("entries") or []) for doc in doc_files),
            "candidates_unique": 0, "pairs": 0, "questions": 0, "batches": 0, "batch_size": 0,
            "token_estimate": 0, "ops": 0, "blueprint_chapters": 0, "blueprint_sections": 0,
            "blueprint_entries": 0, "rewrites": 0, "merge_ops": 0, "rejected_ops": 0, "clamped_ops": 0, "applied": 0, "degrade_code": "", "degrade_reason": "", "retried": 0, "recovered": 0, "lost": 0, "timeout_batches": [],
            "duration_ms": 0, "errors": [], "_started": started,
            "first_person_candidates": 0, "first_person_rewritten": 0, "first_person_rejected": 0,
            "first_person_reasons": {}, "first_person_char_delta": 0, "first_person_samples": [], "first_person_degraded": False, "first_person_note": "", "first_person_batches": 0,
            "chapters_rejected": 0, "rejected_chapter_titles": [], "person_rejected": 0,
            "person_reasons": {}}
    if chat_provider is None:
        diag.update(first_person_degraded=True,
                    first_person_note="本次未做第一人称过滤（未启用文本生成 provider）")
        return _degrade(diag, "no_chat_provider", "未启用文本生成 provider，本次只做判定不改写")
    diag["provider"], diag["model"] = _chat_meta(chat_provider)
    rows, dropped = T.candidates(doc_files, limit=_num(config, "tidy.blueprint_max_entries", 600, int))
    diag.update(candidates_unique=len(rows), excluded_short_or_dup=dropped)
    if not rows:
        return _degrade(diag, "no_candidates", "无可用候选条目")
    allowed = list(dict.fromkeys(str(row.get("type_id") or "") for row in rows))
    prompt_text = meta.get("text") or tidy_prompt.default_text()
    base = tidy_prompt.render(prompt_text, types=T._types_text(doc_files),
                              chapters=T._chapters_text(doc_files),
                              candidates=T._candidate_text(rows),
                              stats=T._source_stats(doc_files),
                              norms=meta.get("norms", ""))
    size = max(1, min(200, _num(config, "tidy.blueprint_batch", 40, int)))
    timeout = max(5.0, _num(config, "tidy.llm_timeout_seconds", 180.0, float))
    tree, raw_rewrites = [], []
    chunks = T._batch(rows, size); diag["batches"] = len(chunks)
    stats = T._source_stats(doc_files)  # 提示词统计只算一次（原实现每批重算）
    sent = await BS.send_batches(
        chunks, build=lambda part: _build_prompt(part, base, allowed, stats),
        send=lambda prompt: chat_text(chat_provider, prompt, prompt_text, timeout),
        on_batch=on_batch, total_candidates=len(rows))
    diag.update({key: sent[key] for key in ("retried", "recovered", "lost", "timeout_batches")})
    diag["errors"].extend(sent["errors"]); diag["degrade_code"] = diag["degrade_code"] or sent["degrade_code"]
    for b_index, part, prompt, text, _depth in sent["results"]:
        raw = extract_json(text)
        if raw is None:
            diag["errors"].append("%d:bad_json" % b_index)
            diag["degrade_code"] = diag["degrade_code"] or "bad_json"; continue
        _merge_tree(tree, _sanitize(raw, part, allowed, diag))
        raw_rewrites.extend(raw.get("rewrites") or [])
        diag["token_estimate"] += max(1, (len(prompt) + len(text)) // 3)
    if on_batch is not None: on_batch(len(chunks), len(chunks))
    diag["batch_size"] = size
    stage = on_stage or (lambda *_: None)  # persist 子步回调；None 时全部 no-op
    if not tree:
        return _degrade(diag, diag["degrade_code"] or "no_blueprint",
                        "LLM 未产出可用蓝图（%s）" % (diag["errors"][:3] or "空结果"), logger)
    stage(0); chapters = entry_normalize.merge_duplicate_chapters([c for c in tree if c["sections"]], diag)
    names = [c["title"] for c in chapters] + [s["title"] for c in chapters for s in c["sections"]]
    stage(1)
    try:
        diag["questions"] = len(names)
        rejected = await TN.review_names(decision_service, names, "章/节", timeout, diag)
        _apply_names(chapters, set(rejected), diag)
        if decision_service is not None:
            stage(2); await TN.split_long(decision_service, chapters, config, timeout, diag)
    except Exception:  # noqa: BLE001 - 复核异常按未复核处理
        diag["jev_review_failed"] = diag.get("jev_review_failed", 0) + 1
    stage(3); overlap_rows = TR.attach_overlap(chapters)
    diag["trigger_overlap"] = overlap_rows
    diag["trigger_overlap_count"] = len(overlap_rows)
    stage(4); ops = _create_ops(chapters, doc_files, diag)
    stage(5); rewrite_ops = accepted_rewrite_ops({"rewrites": raw_rewrites}, rows, diag)
    assigned = {eid for chapter in chapters for sec in chapter["sections"]
                for eid in sec["entry_ids"]}
    stage(6)
    fp_ops, fp_diag = await fp_rewrite_ops(
        chat_provider, rows, base, config, timeout,
        skip_ids={op["entry_ids"][0] for op in rewrite_ops}, assigned_ids=assigned)
    diag.update(fp_diag)
    ops += entry_filter.filter_person_ops(rewrite_ops, rows, diag)
    ops += entry_filter.filter_person_ops(fp_ops, rows, diag)
    if merge_ops:
        ops += list(merge_ops)
        diag["merge_ops"] = len(merge_ops)
    stage(7); diag["blueprint_chapters"] = len(chapters)
    diag["blueprint_sections"] = sum(len(c["sections"]) for c in chapters)
    diag["blueprint_entries"] = sum(1 for op in ops if op.get("kind") == "create")
    kinds = {}
    for op in ops:
        kinds[op.get("kind", "")] = kinds.get(op.get("kind", ""), 0) + 1
    diag["ops"], diag["ops_by_kind"], diag["rewrites"] = len(ops), kinds, len(rewrite_ops)
    if len(ops) > T._MAX_OPS:
        diag["clamped_ops"] = len(ops) - T._MAX_OPS
        ops = ops[:T._MAX_OPS]
    stage(len(ASSEMBLY_STEPS))  # 组装完成：done 推到 total
    diag.update(mode="blueprint", applied=0,
                duration_ms=int((time.time() - started) * 1000))
    _log(logger, mode="blueprint", provider=diag["provider"], model=diag["model"],
         prompt_sha256=diag["prompt_sha256_8"], prompt_edited=diag["prompt_edited"],
         candidates=len(rows), batches=diag["batches"], batch_size=size, tokens=diag["token_estimate"],
         chapters=diag["blueprint_chapters"], sections=diag["blueprint_sections"],
         entries=diag["blueprint_entries"], ops=diag["ops"], rewrites=diag["rewrites"],
         rejected=diag.get("rewrites_rejected", 0), unassigned=diag.get("unassigned", 0),
         first_person=diag.get("first_person_rewritten", 0),
         first_person_rejected=diag.get("first_person_rejected", 0),
         first_person_degraded=diag.get("first_person_degraded", False),
         trigger_overlap=diag.get("trigger_overlap_count", 0),
         chapters_rejected=diag.get("chapters_rejected", 0),
         person_rejected=diag.get("person_rejected", 0),
         rejected_person=diag.get("rejected_person", 0),
         rejected_material=diag.get("rejected_material", 0),
         retried=diag.get("retried", 0), recovered=diag.get("recovered", 0),
         lost=diag.get("lost", 0), llm_timeout_seconds=timeout,
         chapters_deduped=diag.get("chapters_deduped", 0),
         name_review_questions=diag.get("name_review_questions", 0),
         name_review_attempts=diag.get("name_review_attempts", 0),
         name_review_failed=diag.get("name_review_failed", 0),
         split_review_questions=diag.get("split_review_questions", 0),
         split_review_attempts=diag.get("split_review_attempts", 0),
         split_review_failed=diag.get("split_review_failed", 0),
         triggers_fallback=sum(value for key, value in diag.items()
                               if key.startswith("triggers_fallback")),
         duration_ms=diag["duration_ms"])
    if diag["degrade_code"]:
        diag["degrade_reason"] = BS.degrade_reason(diag, timeout)
    return {"mode": "blueprint", "ops": ops, "truncated": diag["clamped_ops"],
            "rationale": "语义整理两步互补：Jev 判定（合并/名称/拆节）+ LLM 蓝图/润色/第一人称过滤"
                         "（章/节由蓝图决定；第一人称改写过事实与视角双校验）",
            "blueprint": [{"type_id": c["type_id"], "title": c["title"],
                           "triggers": list(c.get("triggers") or []),
                           "overlap_hints": list(c.get("overlap_hints") or []),
                           "sections": [{"title": s["title"], "entry_ids": s["entry_ids"],
                                         "entries": len(s["entry_ids"]),
                                         "triggers": list(s.get("triggers") or []),
                                         "overlap_hints": list(s.get("overlap_hints") or [])}
                                        for s in c["sections"]]}
                          for c in chapters],
            "diagnostics": diag}
