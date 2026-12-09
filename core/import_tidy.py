# -*- coding: utf-8 -*-
"""增量导入的语义整理通道：解析 -> 增量候选 -> Jev 判定 + LLM 蓝图 -> 整理方案（不落库）。

用户裁决：导入不得机械落库。本模块把「解析产物」先做增量选择（只取库内没有的新条目，
近重复但含新增段落的条目改为对既有条目的追加式 rewrite），再复用 tidy.semantic_plan 与
tidy_blueprint.blueprint_plan 生成操作集，存 tidy_proposals 等用户审阅后采纳
（tidy_apply.adopt 单事务 + 可回滚）。机械路径只在无可用 provider 时作为显式降级，
并写入 degrade_code 与诊断，绝不静默当成功。
"""
from __future__ import annotations

import time

from . import constants as C
from . import prompt_store
from . import import_registry
from .importer import DUP_JACCARD, MERGE_JACCARD, _Pool, _new_paragraphs
from .models import now_iso
from .rebuild_full import _candidate_lines, _read_docs
from .tidy import _MAX_OPS, _log, mechanical_plan, preview, save_proposal, semantic_plan
from .tidy_blueprint import blueprint_plan


def resolve_chat_provider(context, config=None) -> tuple:
    """解析改写 provider：配置命中 -> config；否则静默回落第一个可用项（来源写进诊断）。"""
    from .recall import provider_pid
    try:
        items = list(context.get_all_providers() or []) if context is not None else []
    except Exception:  # noqa: BLE001 - 枚举失败按无 provider 显式降级
        items = []
    items = [item for item in items if callable(getattr(item, "text_chat", None))]
    configured = str(C.get_cfg(config, "tidy.chat_provider_id", "") or "").strip()
    if not items:
        return None, "none", "宿主没有可用的文本生成 provider"
    if not configured:
        return items[0], "fallback", "未配置改写 provider，自动使用第一个可用文本 provider"
    for item in items:
        if provider_pid(item) == configured:
            return item, "config", "使用配置指定的改写 provider"
    return items[0], "fallback", "配置的改写 provider 不存在或缺少文本生成能力，已静默回落第一个可用项"


def _refine_op(similar: str, old, entry, extra) -> dict:
    """近重复条目的新增段落追加到既有条目：文本全部来自原文，改写只此一处。"""
    text = str(old.text or "").rstrip("\n") + "\n\n" + "\n\n".join(extra)
    return {"kind": "rewrite", "entry_ids": [similar], "text": text,
            "before": str(old.text or ""),
            "reason": "增量导入：素材新增段落并入既有条目（%s）" % entry.source_file}


def _incremental(docs, store, stale_keys=None) -> tuple:
    """增量选择集：只保留库内没有的新条目；近重复返回 refine op，纯重复跳过。

    stale_keys = {(realpath, 旧 sha)}：内容已变更素材的旧条目先排除出匹配池，否则新内容
    会被旧条目判成重复而丢掉（采纳时旧条目会被删除，不参与去重）。
    """
    stale = set(stale_keys or ())
    pool = _Pool()
    for entry in store.list_entries():
        key = (str(getattr(entry, "source_realpath", "") or ""),
               str(getattr(entry, "source_sha256", "") or ""))
        if key in stale:
            continue
        pool.add(entry)
    kept_docs, refine = [], []
    stats = {"parsed": 0, "new": 0, "changed": 0, "skipped_dup": 0}
    for doc in docs:
        kept = []
        for entry in doc.get("entries") or []:
            stats["parsed"] += 1
            similar, score = pool.match(entry)
            if similar and score >= DUP_JACCARD:
                stats["skipped_dup"] += 1
                continue
            if similar and score >= MERGE_JACCARD:
                extra = _new_paragraphs(pool.items[similar].text, entry.text)
                if not extra:
                    stats["skipped_dup"] += 1
                    continue
                stats["changed"] += 1
                refine.append(_refine_op(similar, pool.items[similar], entry, extra))
                continue
            stats["new"] += 1
            kept.append(entry)
            pool.add(entry)
        if kept:
            kept_doc = dict(doc)
            kept_doc["entries"] = kept
            kept_docs.append(kept_doc)
    return kept_docs, refine, stats


def _attach_existing(store, ops) -> tuple:
    """把蓝图章/节挂到库内同名章/节上：不重排全库，只新增条目；返回 (ops, 复用数)。"""
    chapters = {}
    for chapter in store.list_chapters():
        chapters.setdefault((chapter.type_id, chapter.title), chapter.chapter_id)
    sections = {}
    for section in store.list_sections():
        sections.setdefault((section.chapter_id, section.title), section.section_id)
    cmap, smap = {}, {}
    kept = []
    reused = {"chapters": 0, "sections": 0}
    for op in ops:
        kind = op.get("kind")
        if kind == "create_chapter":
            key = (str(op.get("type_id") or ""), str(op.get("title") or "")[:120])
            hit = chapters.get(key)
            if hit:
                cmap[str(op.get("chapter_id") or "")] = hit
                reused["chapters"] += 1
                continue
        elif kind == "create_section":
            chap = cmap.get(str(op.get("chapter_id") or ""), str(op.get("chapter_id") or ""))
            key = (chap, str(op.get("title") or "")[:120])
            hit = sections.get(key)
            if hit:
                smap[str(op.get("section_id") or "")] = hit
                reused["sections"] += 1
                continue
        kept.append(op)
    for op in kept:
        chapter_id = str(op.get("chapter_id") or "")
        if op.get("kind") == "create_section":
            op["chapter_id"] = cmap.get(chapter_id, chapter_id)
            op["section_id"] = smap.get(str(op.get("section_id") or ""), op.get("section_id"))
        elif op.get("kind") == "create":
            entry = op.get("entry") or {}
            entry["chapter_id"] = cmap.get(str(entry.get("chapter_id") or ""), entry.get("chapter_id"))
            entry["section_id"] = smap.get(str(entry.get("section_id") or ""), entry.get("section_id"))
    return kept, reused


def _prompt_meta(prompt_info) -> dict:
    info = dict(prompt_info or {})
    sha = str(info.get("sha256") or "")
    return {"name": "tidy", "label": "入库整理", "path": info.get("path", ""),
            "source": info.get("source", ""), "source_label": info.get("source_label", ""),
            "updated_at": info.get("updated_at", ""), "sha256": sha,
            "sha256_8": sha[:8], "edited": bool(info.get("edited")),
            "norms_sha256": info.get("norms_sha256", "")}


def _diag(plan, prompt_meta, chat_source, stats, reused, started) -> dict:
    """导入诊断：路径/提供方/提示词版本/候选/批次/ops 分布/降级码/耗时，不记原文。"""
    raw = dict(plan.get("diagnostics") or {})
    ops = list(plan.get("ops") or [])
    kinds = {}
    for op in ops:
        kinds[str(op.get("kind", ""))] = kinds.get(str(op.get("kind", "")), 0) + 1
    out = {"path": "import", "mode": plan.get("mode", ""), "provider": raw.get("provider", ""),
           "model": raw.get("model", ""), "chat_provider_source": chat_source or "none",
           "prompt": prompt_meta, "prompt_sha256_8": prompt_meta["sha256_8"],
           "prompt_source": prompt_meta["source"], "prompt_edited": prompt_meta["edited"],
           "candidates_total": int(raw.get("candidates_total") or 0),
           "candidates_unique": int(raw.get("candidates_unique") or 0),
           "batches": int(raw.get("batches") or 0), "ops": len(ops), "ops_by_kind": kinds,
           "first_person_candidates": int(raw.get("first_person_candidates") or 0),
           "first_person_rewritten": int(raw.get("first_person_rewritten") or 0),
           "first_person_rejected": int(raw.get("first_person_rejected") or 0),
           "first_person_reasons": dict(raw.get("first_person_reasons") or {}),
           "first_person_degraded": bool(raw.get("first_person_degraded")),
           "first_person_note": str(raw.get("first_person_note") or ""),
           "cot_enabled": bool(raw.get("cot_enabled")),
           "cot_rewritten": int(raw.get("cot_rewritten") or 0),
           "cot_rejected": int(raw.get("cot_rejected") or 0),
           "cot_avg_steps": float(raw.get("cot_avg_steps") or 0.0),
           "cot_reject_reasons": dict(raw.get("cot_reject_reasons") or {}),
           "cot_degraded": bool(raw.get("cot_degraded")),
           "rewrites": int(raw.get("rewrites") or 0),
           "rewrites_rejected": int(raw.get("rewrites_rejected") or 0),
           "refine_ops": int(stats.get("refine") or 0),
           "incremental": dict(stats), "reused": dict(reused),
           "degrade_code": str(raw.get("degrade_code") or ""),
           "degrade_reason": str(raw.get("degrade_reason") or ""),
           "duration_ms": int((time.time() - started) * 1000)}
    return out


async def semantic_import(store, dirs, config=None, decision_service=None, chat_provider=None,
                          chat_source="none", prompt_base_dir="", default_type="",
                          logger=None, batch_id="") -> dict:
    """导入主流程：解析 -> 增量 -> 语义整理（tidy 提示词）-> 只产方案，不写注入库。"""
    started = time.time()
    base = prompt_base_dir or (C.get_cfg(config, "tidy.prompt_dir", "") or "")
    if base:
        prompt_store.seed_all(store, base)
    prompt_info = prompt_store.load(store, "tidy", base) if base else None
    prompt_meta = _prompt_meta(prompt_info or {})
    docs, files, errors, type_diag = _read_docs(dirs, default_type, store, dry_run=True)
    type_diag.pop("materials", None)
    sources = type_diag.pop("sources", {}) or {}
    stale = {(str(item.get("realpath")), str(item.get("old_sha256")))
             for item in (sources.get("modified") or []) + (sources.get("duplicates") or [])
             if item.get("old_sha256")}
    inc_docs, refine, stats = _incremental(docs, store, stale)
    stats["refine"] = len(refine)
    if not inc_docs and not refine:
        diag = _diag({"mode": "none", "ops": [], "diagnostics": {}}, prompt_meta, chat_source,
                     stats, {}, started)
        diag["degrade_code"] = "nothing_new"
        diag["degrade_reason"] = "没有新增或变更条目，本次未生成整理方案"
        diag.update(type_diag)
        diag["sources"] = import_registry.summary_of(sources)
        store.set_kv("import_registry_preview", diag["sources"])
        return {"mode": "none", "applied": False, "summary": diag, "diagnostics": diag,
                "proposal": None, "preview": None, "files": files, "skipped": [],
                "note": "没有新增或变更条目，本次未生成整理方案（库未改动）"}
    semantic = await semantic_plan(decision_service, inc_docs, config, logger=logger,
                                   prompt_info=prompt_info)
    merger_ops = list(semantic.get("ops") or [])
    blueprint = await blueprint_plan(chat_provider, decision_service, inc_docs, config,
                                     logger=logger, prompt_info=prompt_info,
                                     merge_ops=merger_ops)
    bp_ops = list(blueprint.get("ops") or [])
    if bp_ops:
        bp_ops, reused = _attach_existing(store, bp_ops)
        sem_ops = bp_ops
    else:
        sem_ops, reused = _attach_existing(store, merger_ops)
    mechanical = mechanical_plan(inc_docs)
    all_ops = (sem_ops or mechanical["ops"]) + refine
    mode = "blueprint" if bp_ops else "semantic" if sem_ops else "mechanical"
    degraded = not sem_ops
    reason = ""
    if degraded:
        reason = ((blueprint.get("diagnostics") or {}).get("degrade_reason")
                  or (semantic.get("diagnostics") or {}).get("degrade_reason")
                  or "无可用 provider")
    merged = dict(semantic.get("diagnostics") or {})
    for key, value in (blueprint.get("diagnostics") or {}).items():
        if value not in (None, "", 0, [], {}):
            merged[key] = value
    if not sem_ops:  # 机械 ops 参与方案时才带上跨文档去重计数
        merged.update(mechanical.get("diagnostics") or {})
    plan = {"mode": mode, "ops": all_ops[:_MAX_OPS],
            "truncated": max(0, len(all_ops) - _MAX_OPS),
            "rationale": ((blueprint.get("rationale") if bp_ops else semantic.get("rationale"))
                          or mechanical["rationale"]),
            "dropped": mechanical["dropped"],
            "blueprint": blueprint.get("blueprint") or [],
            "diagnostics": merged}
    diag = _diag(plan, prompt_meta, chat_source, stats, reused, started)
    diag["degraded"] = degraded
    diag.update(type_diag)
    if degraded:
        bp_diag = blueprint.get("diagnostics") or {}
        sem_diag = semantic.get("diagnostics") or {}
        diag["degrade_code"] = (str(bp_diag.get("degrade_code") or "")
                                or str(sem_diag.get("degrade_code") or "")
                                or "no_semantic_provider")
        diag["degrade_reason"] = reason
    summary = {"path": "import", "mode": mode, "files": len(files),
               "sources": import_registry.summary_of(sources),
               "parsed": stats["parsed"], "incremental": dict(stats),
               "ops": diag["ops"], "ops_by_kind": diag["ops_by_kind"],
               "prompt": prompt_meta, "tidy": diag,
               "first_person": {"rewritten": diag["first_person_rewritten"],
                                "rejected": diag["first_person_rejected"],
                                "reasons": diag["first_person_reasons"],
                                "degraded": diag["first_person_degraded"],
                                "note": diag["first_person_note"]},
               "degraded": degraded, "degrade_code": diag.get("degrade_code", ""),
               "errors": errors, "duration_ms": diag["duration_ms"],
               "types_created": type_diag["types_created"],
               "types_resolved": type_diag["types_resolved"],
               "note": "" if not degraded else
                       "本次未做语义整理（%s），机械路径仅作显式降级，方案需人工审阅后才落库" % reason}
    store.set_kv("last_import_report", summary)
    prompt_store.record_candidates(store, "tidy", _candidate_lines(plan), prompt_info)
    proposal = save_proposal(store, batch_id or now_iso(), plan, summary)
    import_registry.save_plan(store, proposal["proposal_id"], sources)
    store.set_kv("import_registry_preview", import_registry.summary_of(sources))
    _log(logger, path="import", mode=mode, provider=diag["provider"], model=diag["model"],
         chat_source=diag["chat_provider_source"], prompt_sha256=diag["prompt_sha256_8"],
         prompt_source=prompt_meta["source"], prompt_edited=prompt_meta["edited"],
         candidates=stats["new"], batches=diag["batches"], ops=diag["ops"],
         rewrites=diag["rewrites"], first_person=diag["first_person_rewritten"],
         first_person_rejected=diag["first_person_rejected"], degraded=degraded,
         degrade_code=diag.get("degrade_code", ""), duration_ms=diag["duration_ms"])
    note = ("本次导入只生成整理方案（%d 个操作），未写入注入库；请在「语义整理」审阅并采纳"
            % diag["ops"])
    if degraded:
        note = "本次未做语义整理（%s），已降级为机械方案且未落库；" % reason + note
    return {"mode": mode, "applied": False, "summary": summary, "diagnostics": diag,
            "proposal": proposal, "preview": preview(plan), "files": files,
            "skipped": [{"file": item.split(":")[0], "reason": item} for item in errors],
            "note": note, "degraded": degraded, "degrade_code": diag.get("degrade_code", "")}
