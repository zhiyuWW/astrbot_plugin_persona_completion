# -*- coding: utf-8 -*-
"""语义整理引擎（tidy）：纯读 -> 严格 JSON 操作集 -> 预览 -> 用户确认后单事务落盘。

模型来源只用 AstrBot 已启用的 decision provider（不新建模型、不联网造模型）。
无 provider / 解析失败 / 超时 -> 不落盘，降级机械路径（只做去重 + 结构分节），报告写明
「本次未做语义整理」。默认零注入语义不变：这里只改库内容，不碰注入门禁。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time

from . import tidy_payload as _payload
from .models import Section, make_entry_id, chapter_slug, content_hash, now_iso

_OP_KINDS = ("create_type", "create_chapter", "create_section", "create", "assign",
             "merge", "split", "rewrite", "move")
_MAX_OPS = 2000


def _pid() -> str:
    return "tidy-" + hashlib.md5((now_iso() + str(time.time())).encode()).hexdigest()[:12]


def dedupe_ops(entries) -> tuple:
    """机械去重：content_hash 相同的后到条目丢弃（保留最早一条）。返回 (保留 ops, 丢弃数)。"""
    seen, kept, dropped = set(), [], 0
    for item in entries:
        text = item.get("text", "") if isinstance(item, dict) else item.text
        key = content_hash(text)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        kept.append(item)
    return kept, dropped


def mechanical_plan(doc_files, existing_entries=None) -> dict:
    """机械路径：结构分节 + 去重，生成 create 操作集（不调用任何模型）。

    去重是**跨文档全局**的（按 content_hash 保留 docs 顺序首份）：无蓝图/降级时
    多个 doc 里内容相同的条目只产一条，丢弃数写进诊断 mechanical_skipped_duplicate。
    """
    ops, seq, seen, dropped = [], {}, set(), 0
    for doc in doc_files:
        for chapter in doc["chapters"]:
            cid = chapter["chapter_id"]
            ops.append({"kind": "create_chapter", "chapter_id": cid, "type_id": doc["type_id"],
                        "title": chapter["title"], "order": chapter["order"]})
            for section in chapter["sections"]:
                ops.append({"kind": "create_section", "section_id": section["section_id"],
                            "chapter_id": cid, "title": section["title"],
                            "order": section["sort_order"]})
        for entry in doc["entries"]:
            key = content_hash(entry.text)
            if key in seen:
                dropped += 1
                continue
            seen.add(key)
            seq[entry.chapter_id] = seq.get(entry.chapter_id, 0) + 1
            entry_id = entry.entry_id or make_entry_id(
                entry.type_id, chapter_slug(entry.chapter_id, entry.type_id),
                seq[entry.chapter_id])
            ops.append({"kind": "create", "entry": {
                "entry_id": entry_id,
                "type_id": entry.type_id, "chapter_id": entry.chapter_id,
                "section_id": entry.section_id, "title": entry.title, "text": entry.text,
                "summary": entry.summary, "role": entry.role, "source_file": entry.source_file,
                "source_heading": entry.source_heading, "source_start": entry.source_start,
                "source_end": entry.source_end, "content_hash": entry.content_hash}})
    truncated = max(0, len(ops) - _MAX_OPS)
    rationale = "机械路径：按原文结构建章/节/条目并跨文档去重，未做语义改写"
    if truncated:
        rationale += "；操作集超过上限 %d 条，已截断 %d 条" % (_MAX_OPS, truncated)
    return {"mode": "mechanical", "ops": ops[:_MAX_OPS], "dropped": dropped,
            "truncated": truncated, "rationale": rationale,
            "diagnostics": {"mechanical_skipped_duplicate": dropped,
                            "mechanical_truncated": truncated}}


_TIDY_TAG = "[tidy]"
_QUESTION_LIMIT, _PAIR_LIMIT = 20, 40


def _log(logger, **fields) -> None:
    """结构化诊断日志：一行 [tidy] key=value，便于面板/日志排查。"""
    if logger is None:
        return
    parts = ["%s=%s" % (key, value) for key, value in fields.items()]
    try:
        logger.info("%s %s", _TIDY_TAG, " ".join(parts))
    except Exception:  # noqa: BLE001 - 日志失败不影响整理
        pass


def _cfg_num(config, dotted: str, default, cast):
    from .constants import get_cfg
    try:
        return cast(get_cfg(config, dotted, default))
    except (TypeError, ValueError):
        return default


def _types_text(doc_files) -> str:
    seen = {}
    for doc in doc_files:
        key = doc.get("type_id", "")
        seen[key] = seen.get(key, 0) + len(doc.get("entries") or [])
    return "；".join("%s（%d 条）" % (key or "未分类", value) for key, value in seen.items())


def _chapters_text(doc_files, limit: int = 60) -> str:
    lines = []
    for doc in doc_files:
        for chapter in doc.get("chapters") or []:
            names = "、".join(section.get("title", "") for section in chapter.get("sections") or [])
            lines.append("- %s / %s（节：%s）" % (doc.get("type_id", ""), chapter.get("title", ""),
                                                names or "无"))
            if len(lines) >= limit:
                return "\n".join(lines)
    return "\n".join(lines)


def _source_stats(doc_files) -> str:
    entries = sum(len(doc.get("entries") or []) for doc in doc_files)
    chapters = sum(len(doc.get("chapters") or []) for doc in doc_files)
    sections = sum(len(chapter.get("sections") or []) for doc in doc_files
                   for chapter in doc.get("chapters") or [])
    return "文件 %d，条目 %d，章 %d，节 %d" % (len(doc_files), entries, chapters, sections)


def candidates(doc_files, limit: int = 400) -> tuple:
    """第一段·确定性预筛：按 content_hash 去重、跳过过短正文，得到候选条目。"""
    seen, rows, dropped = set(), [], 0
    for doc in doc_files:
        for entry in doc.get("entries") or []:
            text = (entry.text or "").strip()
            if len(text) < 20:
                dropped += 1
                continue
            key = content_hash(text)
            if key in seen:
                dropped += 1
                continue
            seen.add(key)
            rows.append({"entry_id": entry.entry_id, "type_id": entry.type_id,
                         "chapter_id": entry.chapter_id, "section_id": entry.section_id,
                         "title": entry.title or "", "text": text})
            if len(rows) >= limit:
                return rows, dropped
    return rows, dropped


def _bigrams(text: str) -> set:
    body = "".join(char for char in str(text or "") if char.isalnum())
    return {body[index:index + 2] for index in range(max(0, len(body) - 1))}


def _jaccard(left: set, right: set) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / float(len(left | right))


def _pairs(rows, limit: int = _PAIR_LIMIT) -> list:
    """第一段·确定性预筛：同章内文本相似度高的条目对，作为「是否合并」候选。"""
    by_chapter, grams = {}, {}
    for row in rows:
        by_chapter.setdefault(row["chapter_id"], []).append(row)
        grams[row["entry_id"]] = _bigrams(row["title"] + row["text"])
    scored = []
    for group in by_chapter.values():
        for index, left in enumerate(group):
            for right in group[index + 1:]:
                score = _jaccard(grams[left["entry_id"]], grams[right["entry_id"]])
                if score >= 0.5:
                    scored.append((round(score, 3), left, right))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [{"score": score, "left": left, "right": right}
            for score, left, right in scored[:limit]]


def _candidate_text(rows, text_limit: int = 220) -> str:
    lines = []
    for row in rows:
        lines.append("- id=%s 种类=%s 章=%s 节=%s 标题=%s 正文=%s" % (
            row["entry_id"], row["type_id"], row["chapter_id"], row["section_id"], row["title"],
            row["text"][:text_limit].replace("\n", " ")))
    return "\n".join(lines)


def _batch(items, size: int) -> list:
    size = max(1, int(size or 1))
    return [items[index:index + size] for index in range(0, len(items), size)]


def _prompt_meta(prompt_info) -> dict:
    from . import tidy_prompt
    info = dict(prompt_info or {})
    if not info.get("text"):
        text = tidy_prompt.default_text()
        info = {"text": text, "sha256": tidy_prompt.digest(text), "edited": False,
                "sections": tidy_prompt.section_sizes(text),
                "warnings": tidy_prompt.warnings(text)}
    if "norms" not in info:
        from . import prompt_store
        info["norms"] = prompt_store.default_text("norms")
    return info


def _degrade(diag: dict, code: str, reason: str, logger=None) -> dict:
    """降级返回：写明原因码与中文原因，绝不落盘任何操作。"""
    diag["degrade_code"] = code
    diag["degrade_reason"] = reason
    diag["degraded"] = True
    _log(logger, mode="none", degrade=code, reason=reason,
         prompt_sha256=diag.get("prompt_sha256", ""))
    return {"mode": "none", "ops": [], "rationale": reason, "truncated": 0,
            "diagnostics": diag}


async def _provider_meta(decision_service) -> tuple:
    """读取 decision provider 的真实名称与模型，供诊断栏显示（读不到时留空，不伪造）。"""
    try:
        from astrbot.core.provider.entities import ProviderType
        manager = getattr(decision_service, "provider_manager", None)
        if manager is None:
            return "decision", ""
        provider = await manager.get_using_provider_async(ProviderType.DECISION)
    except Exception:  # noqa: BLE001 - 诊断信息缺失不影响整理
        return "decision", ""
    meta = getattr(provider, "meta", None)
    pid = getattr(provider, "provider_id", "") or getattr(meta, "id", "") or "decision"
    model = getattr(provider, "model", "") or getattr(meta, "model", "") or ""
    return str(pid), str(model)


async def semantic_plan(decision_service, doc_files, config=None, logger=None,
                        prompt_info=None, on_batch=None) -> dict:
    """两段式语义整理：确定性预筛候选对 -> decision provider 分批裁决 -> 生成合并操作集。

    说明：AstrBot decision provider 只支持 选择/布尔/打分 三类问题（无自由文本生成），
    因此本引擎的语义部分是「结构裁决」：合并重复、不改写措辞；改写/拆分留待文本生成能力。
    """
    from . import tidy_prompt
    meta = _prompt_meta(prompt_info)
    diag = {"mode": "none", "provider": "decision", "model": "",
            "prompt_sha256": meta.get("sha256", ""), "prompt_edited": bool(meta.get("edited")),
            "prompt_sections": meta.get("sections") or {},
            "prompt_warnings": len(meta.get("warnings") or []),
            "candidates_total": sum(len(doc.get("entries") or []) for doc in doc_files),
            "candidates_unique": 0, "pairs": 0, "questions": 0, "batches": 0,
            "token_estimate": 0, "ops": 0, "rejected_ops": 0, "truncated_ops": 0,
            "degrade_code": "", "degrade_reason": ""}
    if decision_service is None:
        return _degrade(diag, "no_provider", "未启用 decision provider，本次未做语义整理", logger)
    diag["provider"], diag["model"] = await _provider_meta(decision_service)
    rows, dropped = candidates(doc_files)
    pairs = _pairs(rows)
    diag.update(candidates_unique=len(rows), pairs=len(pairs), unique_dropped=dropped)
    if not pairs:
        return _degrade(diag, "no_pairs", "预筛未发现可合并候选（无高度重复条目）", logger)
    threshold = _cfg_num(config, "tidy.merge_threshold", 0.6, float)
    size = max(1, min(_QUESTION_LIMIT, int(_cfg_num(config, "tidy.batch_size", 10, int))))
    timeout = max(1.0, _cfg_num(config, "tidy.timeout_seconds", 30.0, float))
    max_tokens = max(500, int(_cfg_num(config, "tidy.decision_max_tokens", 6000, int)))
    state = _payload.build_state(
        meta.get("text", ""), meta.get("norms", ""), _types_text(doc_files),
        _chapters_text(doc_files), _source_stats(doc_files),
        rows=len(rows), pairs=len(pairs), size=size, threshold=threshold)
    ops, rejected, tokens, errors, code, details, pstats = await _payload.verdicts(
        decision_service, pairs, state, size, threshold, timeout, on_batch=on_batch,
        max_tokens=max_tokens)
    diag.update(batches=pstats["batches"], questions=len(pairs), ops=len(ops),
                rejected_ops=rejected, token_estimate=tokens, errors=errors,
                errors_detail=details, failed_batches=len(errors), timeout_seconds=timeout,
                prompt_chars=len(state), prompt_bytes=len(state.encode("utf-8")),
                state_chars=pstats["state_chars"], payload_bytes=pstats["payload_bytes"],
                payload_cap=pstats["payload_cap"], est_tokens=pstats["est_tokens"],
                max_batch_tokens=pstats["max_batch_tokens"],
                attempts=pstats["attempts"], shrunk=pstats["shrunk"])
    _log(logger, mode="semantic" if ops else "none", provider=diag["provider"],
         model=diag["model"], prompt_sha256=diag["prompt_sha256"],
         prompt_edited=diag["prompt_edited"], candidates=len(rows), pairs=len(pairs),
         batches=pstats["batches"], tokens=tokens, ops=len(ops), rejected=rejected,
         payload_bytes=pstats["payload_bytes"], timeout=timeout,
         est_tokens=pstats["est_tokens"], max_batch_tokens=pstats["max_batch_tokens"],
         attempts=pstats["attempts"], shrunk=pstats["shrunk"])
    if errors:
        diag["degrade_code"] = code
        diag["degrade_reason"] = "decision provider 部分批次%s（%d 批），已跳过" % (
            "超时" if code == "timeout" else "调用失败", len(errors))
    if not ops:
        return _degrade(diag, code or "below_threshold",
                        diag["degrade_reason"] or
                        "候选对均未达到合并阈值 %.2f，本次未做语义合并" % threshold, logger)
    diag["mode"] = "semantic"
    diag["truncated_ops"] = max(0, len(ops) - _MAX_OPS)
    return {"mode": "semantic", "ops": ops[:_MAX_OPS], "truncated": diag["truncated_ops"],
            "rationale": "语义整理（decision provider 布尔裁决：合并重复条目）",
            "diagnostics": diag}

# 预览 / 落盘实现拆在 core/tidy_apply.py；这里重新导出，调用方仍 from core.tidy import ...
from .tidy_apply import (adopt, discard, get_proposal, list_proposals,  # noqa: E402,F401
                         preview, rollback_proposal, save_proposal)
