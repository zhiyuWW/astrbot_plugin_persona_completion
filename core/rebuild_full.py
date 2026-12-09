# -*- coding: utf-8 -*-
"""全量重建：扫描素材原目录 -> 结构解析 -> 语义整理（可降级机械）-> 预览提议 -> 确认落库 -> 报告。

入口 run_full(store, dirs, config, decision_service, apply=False, ...)：
  apply=False 只解析 + 生成操作集 + 存 tidy_proposals（pending），不写注入库；
  apply=True  先归档再清空现有注入库，单事务采纳全部 op（危险操作，调用方必须二次确认）。
旧库 297 条作废，不迁移、不兼容：新库完全由素材原文按四层规则重建。
"""
from __future__ import annotations

import asyncio
import time

from . import constants as C
from . import prompt_store
from . import tidy_prompt
from . import import_registry
from .importer import _file_entries
from .type_resolve import read_materials
from .models import now_iso
from .tidy import _MAX_OPS, adopt, mechanical_plan, preview, save_proposal, semantic_plan
from .tidy_blueprint import blueprint_plan
from . import tidy_progress as TP

_CLEAR_SQL = ("DELETE FROM entries_fts", "DELETE FROM entry_vectors", "DELETE FROM sections",
              "DELETE FROM chapters")
_ARCHIVE_CHUNK = 200
_STALL_SECONDS = 420.0        # v34：看门狗按「连续无进度」判定（蓝图历史 485~547s；单批实测约 45s，420s=≈9 批余量）
_REBUILD_MAX_SECONDS = 3600.0  # 总硬顶：只防真死循环，不是正常重建时限
_HEALTH_KEY = "last_tidy_health"
_ADVICE_TIMEOUT = ("语义整理（chat provider）仍在生成中但长时间无进展，已中止；"
                   "可重跑全量重建，若反复出现请到诊断页看上次失败详情。")
_ADVICE_DECISION = ("Jev（decision provider）调用失败会触发降级：仅影响候选合并判定，"
                    "不影响出方案（蓝图与落库继续）；可到诊断页看上次失败详情。")
_ADVICE_CHAT = ("到「设置 · 整理」把 tidy.chat_provider_id 指向可用的文本生成模型，"
                "或调小 tidy.blueprint_batch / tidy.llm_timeout_seconds 后重试。")


def _read_docs(dirs, default_type: str, store=None, dry_run: bool = False,
               progress=None) -> tuple:
    """读取全部素材并解析成结构；返回 (docs, files报告, errors, 种类/跳过诊断)。

    与 core/importer.py::scan 共用 read_materials：目录名定种类、散文件跳过、文件 sha256 去重
    只有一套口径；store=None 时只推导不落库。
    """
    if progress is not None:
        progress.begin("parse", 0, "扫描素材目录并读取原文")
    items, type_diag, _registry = read_materials(dirs, default_type, store, dry_run=dry_run,
                                                batch_id=now_iso())
    if progress is not None:
        progress.set_total(len(items), "解析素材文件（%d 个）" % len(items))
    errors = list(type_diag.pop("read_errors", []))
    docs, files = [], []
    for index, item in enumerate(items):
        rel, text, type_id, source_meta = item
        name = str(rel).replace("\\", "/").rsplit("/", 1)[-1]
        if progress is not None:
            progress.update(index + 1, message="已解析 %d/%d 个文件" % (index + 1, len(items)),
                            detail="解析 %s（%d/%d）" % (name, index + 1, len(items)))
        entries, coverage, chapters = _file_entries(rel, text, type_id, default_type,
                                                    source_meta)
        if not coverage["lossless"]:
            errors.append("%s: 无损校验失败（%s）" % (rel, "；".join(coverage.get("problems") or [])[:200]))
            continue
        docs.append({"source_file": rel, "type_id": type_id, "entries": entries,
                     "chapters": chapters})
        files.append({"file": rel, "type_id": type_id, "entries": len(entries),
                      "chapters": coverage["chapters"], "sections": coverage["sections"],
                      "chars": coverage["content_chars"], "lossless": True,
                      "stripping_ratio": coverage["stripping_ratio"],
                      "toc_lines": coverage.get("toc_lines", 0),
                      "toc_chars": coverage.get("toc_chars", 0),
                      "toc_blocks": coverage.get("toc_blocks") or [],
                      "residue_rewrites": coverage.get("residue_rewrite_count", 0),
                      "sample_checked": coverage.get("sample_checked", 0)})
    return docs, files, errors, type_diag


def _clear(store) -> int:
    """归档后清空注入库：逐条 delete_entries（正文进 entry_revisions），再删章/节。"""
    ids = [entry.entry_id for entry in store.list_entries()]
    for start in range(0, len(ids), _ARCHIVE_CHUNK):
        store.delete_entries(ids[start:start + _ARCHIVE_CHUNK])
    with store.transaction():
        for sql in _CLEAR_SQL:
            try:
                store._conn.execute(sql)
            except Exception:  # noqa: BLE001 - FTS 表可能不存在
                continue
        store.set_kv("pre_full_rebuild_archive", {"entries": len(ids), "at": now_iso()})
    return len(ids)


def _snapshot(store) -> dict:
    """落库前把四层结构读进内存（只走 store 公开接口，不直连 sqlite）。"""
    return {"chapters": [dict(chapter.__dict__) for chapter in store.list_chapters()],
            "sections": [dict(section.__dict__) for section in store.list_sections()],
            "entries": [dict(entry.__dict__) for entry in store.list_entries()]}


def _restore(store, snap: dict) -> bool:
    """失败回滚：按内存快照重建四层结构（清空已发生，故直接重建）。"""
    from .models import Entry, Section
    try:
        for row in snap.get("chapters") or []:
            store.create_chapter(row["type_id"], row["title"], row.get("summary", ""),
                                 int(row.get("order") or 0), chapter_id=row["chapter_id"])
        for row in snap.get("sections") or []:
            store.upsert_section(Section(
                section_id=row["section_id"], chapter_id=row["chapter_id"],
                title=row["title"], sort_order=int(row.get("sort_order") or 0)))
        for row in snap.get("entries") or []:
            store.create_entry(Entry(**{key: value for key, value in row.items()
                                        if key in Entry.__dataclass_fields__}))
    except Exception:  # noqa: BLE001 - 回滚失败需由调用方报错，不能静默
        return False
    return True


def _distribution(store) -> dict:
    types, chapters = {}, {}
    for chapter in store.list_chapters():
        chapters[chapter.chapter_id] = chapter.entry_count
        types[chapter.type_id] = types.get(chapter.type_id, 0) + chapter.entry_count
    sections = {section.section_id: section.entry_count for section in store.list_sections()}
    return {"types": types, "chapters": len(chapters), "sections": len(sections),
            "entries": len(store.list_entries())}


def _summary(files, docs) -> dict:
    total_chars = sum(item["chars"] for item in files)
    stripped = sum(item["chars"] * item["stripping_ratio"] for item in files)
    return {
        "files": len(files), "parsed": sum(item["entries"] for item in files),
        "content_chars": total_chars,
        "toc_lines": sum(item.get("toc_lines", 0) for item in files),
        "toc_chars": sum(item.get("toc_chars", 0) for item in files),
        "residue_rewrites": sum(item.get("residue_rewrites", 0) for item in files),
        "stripping_ratio": round(stripped / total_chars, 4) if total_chars else 0.0,
        "coverage": 1.0 if files and all(item["lossless"] for item in files) else 0.0,
        "sample_checked": sum(item["sample_checked"] for item in files),
        "chapters": sum(len(doc["chapters"]) for doc in docs),
        "sections": sum(len(chapter["sections"]) for doc in docs for chapter in doc["chapters"]),
    }


def _first_person_summary(diag) -> dict:
    """从整理诊断里抽出第一人称过滤摘要：改写/拒收/原因分布/字符增减/样例/是否降级。"""
    return {"rewritten": int(diag.get("first_person_rewritten") or 0),
            "rejected": int(diag.get("first_person_rejected") or 0),
            "reasons": dict(diag.get("first_person_reasons") or {}),
            "char_delta": int(diag.get("first_person_char_delta") or 0),
            "samples": list(diag.get("first_person_samples") or [])[:5],
            "degraded": bool(diag.get("first_person_degraded")),
            "note": str(diag.get("first_person_note") or "")}


def _candidate_lines(plan) -> list:
    """整理/重建后只产出「候选经验/技巧」文本，等用户在面板采纳后才写入提示词。"""
    diag = plan.get("diagnostics") or {}
    lines = []
    if diag.get("first_person_rejected"):
        reasons = "、".join("%s=%s" % item for item in
                           sorted((diag.get("first_person_reasons") or {}).items()))
        lines.append({"kind": "经验", "text": "第一人称过滤拒收 %d 条（原因：%s）："
                      "改写必须同时过事实校验与视角校验才落库，拒收时保留原文。" %
                      (diag.get("first_person_rejected"), reasons)})
    if diag.get("first_person_rewritten"):
        lines.append({"kind": "技巧", "text": "第一人称过滤本轮改写 %d 条（字符增减 %+d）："
                      "先处理主语/领属（他→我、他的→我的），再处理「用户/本人/该角色」类指代。"
                      % (diag.get("first_person_rewritten"),
                         int(diag.get("first_person_char_delta") or 0))})
    if diag.get("rewrites_rejected"):
        lines.append({"kind": "经验", "text": "润色改写被拒 %d 条（事实可溯源或第一人称校验未过）："
                      "宁可少改保留原文，不要整段重写。" % diag.get("rewrites_rejected")})
    return lines[:3]


def _prompt_base(config, prompt_base_dir):
    """数据目录：优先调用方传入（插件 data_dir），否则取配置 tidy.prompt_dir。"""
    if prompt_base_dir:
        return prompt_base_dir
    return C.get_cfg(config, "tidy.prompt_dir", "") or ""


def failure_info(exc, stage: str = "pipeline", extra=None) -> dict:
    """把一次异常转成面板可读的失败诊断（纯函数，不写库）。"""
    message = str(exc) or type(exc).__name__
    detail = {}
    for key in ("error_type", "status_code", "body_head"):
        value = getattr(exc, key, "")
        if value:
            detail[key] = str(value)[:200]
    status = detail.get("status_code", "")
    if not status:
        for token in message.replace("HTTP", "HTTP ").split():
            if token.isdigit() and len(token) == 3:
                status = token
                break
    advice = _ADVICE_DECISION if status else _ADVICE_TIMEOUT
    info = {"ts": now_iso(), "ok": False, "degraded": True, "mode": "none",
            "stage": stage, "reason": message[:300], "provider": "", "model": "",
            "batches": 0, "pairs": 0, "candidates": 0,
            "error_type": detail.get("error_type") or type(exc).__name__,
            "status_code": status, "body_head": detail.get("body_head", ""),
            "advice": advice}
    info.update(extra or {})
    return info


def record_diag(store, info: dict) -> dict:
    """把失败/降级诊断写进 kv（existing 表，不新增路由）；写失败不影响主流程。"""
    try:
        store.set_kv(_HEALTH_KEY, dict(info))
    except Exception:  # noqa: BLE001 - 诊断落盘失败不能掩盖原错误
        pass
    return info


def load_health(store) -> dict:
    """读上次整理健康状态：失败/降级/成功都记，面板诊断栏据此显示。"""
    try:
        return dict(store.get_kv(_HEALTH_KEY, {}) or {})
    except Exception:  # noqa: BLE001 - 读不到按无历史处理
        return {}


def visibility(summary) -> dict:
    """从 last_tidy_report 摘要抽出「是否降级/原因/provider/model/建议」给面板渲染。"""
    summary = summary or {}
    tidy = summary.get("tidy") or {}
    semantic = str(summary.get("semantic") or "")
    degraded = semantic in ("", "none")
    reason = str(tidy.get("degrade_reason") or summary.get("degrade_reason")
                 or summary.get("note") or "")
    code = str(tidy.get("degrade_code") or "")
    return {"ts": now_iso(), "ok": not degraded, "degraded": degraded, "stage": "done",
            "mode": semantic or "none", "provider": str(tidy.get("provider") or ""),
            "model": str(tidy.get("model") or ""), "degrade_code": code,
            "reason": reason, "batches": int(tidy.get("batches") or 0),
            "pairs": int(tidy.get("pairs") or 0),
            "candidates": int(tidy.get("candidates_unique") or 0),
            "questions": int(tidy.get("questions") or 0),
            "prompt_chars": int(tidy.get("prompt_chars") or 0),
            "prompt_bytes": int(tidy.get("prompt_bytes") or 0), "est_tokens": int(tidy.get("est_tokens") or 0), "max_batch_tokens": int(tidy.get("max_batch_tokens") or 0), "attempts": int(tidy.get("attempts") or 0), "shrunk": bool(tidy.get("shrunk")), "rejected_person": int(tidy.get("rejected_person") or 0), "rejected_material": int(tidy.get("rejected_material") or 0), "chapters_deduped": int(tidy.get("chapters_deduped") or 0), "name_review_questions": int(tidy.get("name_review_questions") or 0), "name_review_attempts": int(tidy.get("name_review_attempts") or 0), "name_review_failed": int(tidy.get("name_review_failed") or 0),
            "errors_detail": list(tidy.get("errors_detail") or [])[:5],
            "advice": _ADVICE_CHAT if code == "no_chat_provider" else _ADVICE_DECISION}


def error_envelope(info) -> dict:
    """统一错误信封（ok:false，非 200+空 data）：error 文案含 provider/model/时间/建议。"""
    info = dict(info or {})
    parts = ["全量重建失败（%s）" % (info.get("ts") or "时间未知")]
    if info.get("stage"):
        parts.append("阶段=%s" % info["stage"])
    if info.get("status_code"):
        parts.append("HTTP=%s" % info["status_code"])
    if info.get("provider") or info.get("model"):
        parts.append("provider=%s model=%s" % (info.get("provider") or "—",
                                              info.get("model") or "—"))
    parts.append("原因=%s" % (info.get("reason") or "未知异常"))
    parts.append("建议=%s" % (info.get("advice") or "查看诊断页"))
    return {"ok": False, "data": info, "error": "；".join(parts), "status": 500}


async def _pipeline(store, dirs, config=None, decision_service=None, apply: bool = False,
                    default_type: str = "", batch_id: str = "", logger=None,
                    prompt_base_dir="", chat_provider=None, progress=None) -> dict:
    """全量重建主流程；apply=False 只产方案（存 tidy_proposals）并返回预览。"""
    started = time.time()
    base = _prompt_base(config, prompt_base_dir)
    if base:
        prompt_store.seed_all(store, base)
    prompt_info = prompt_store.load(store, "maintain", base) if base else None
    docs, files, errors, type_diag = _read_docs(dirs, default_type, store, dry_run=not apply,
                                                progress=progress)
    sources = type_diag.pop("sources", {}) or {}
    type_diag.pop("materials", None)
    if progress is not None:
        progress.begin("judge", 0, "语义裁决（Jev）：预筛候选对并分批裁决")
    semantic = await semantic_plan(decision_service, docs, config, logger=logger,
                                   prompt_info=prompt_info,
                                   on_batch=TP.batch_hook(progress))
    if progress is not None:
        progress.update(max(1, progress.total), max(1, progress.total), force=True,
                        message="语义裁决完成（%s）" % (semantic.get("mode") or "none"))
    merger_ops = list(semantic.get("ops") or [])
    TP.begin_blueprint(progress, docs, config)
    blueprint = await blueprint_plan(chat_provider, decision_service, docs, config,
                                     logger=logger, prompt_info=prompt_info,
                                     merge_ops=merger_ops, on_batch=TP.blueprint_hook(progress), on_stage=TP.persist_hook(progress))
    if progress is not None: progress.update(progress.total, message="蓝图已生成（%s）" % (blueprint.get("mode") or "none"))
    mechanical = mechanical_plan(docs)
    bp_ops = list(blueprint.get("ops") or [])
    sem_ops = bp_ops if blueprint.get("mode") == "blueprint" else merger_ops
    all_ops = ([] if bp_ops else mechanical["ops"]) + sem_ops
    truncated = max(0, len(all_ops) - _MAX_OPS) + int(mechanical.get("truncated") or 0) \
        + int(semantic.get("truncated") or 0)
    diagnostics = dict(blueprint.get("diagnostics") if bp_ops
                       else semantic.get("diagnostics") or {})
    if not bp_ops:  # 机械 ops 参与落库时才带上跨文档去重计数
        diagnostics.update(mechanical.get("diagnostics") or {})
    diagnostics.update(type_diag)
    plan = {"mode": ("blueprint" if bp_ops else "semantic" if sem_ops else "mechanical"),
            "ops": all_ops[:_MAX_OPS], "truncated": truncated,
            "rationale": (blueprint.get("rationale") if bp_ops else
                          semantic.get("rationale") if sem_ops else "")
            or mechanical["rationale"],
            "dropped": mechanical["dropped"],
            "blueprint": blueprint.get("blueprint") or [],
            "diagnostics": diagnostics}
    semantic_applied = bool(sem_ops)
    summary = _summary(files, docs)
    prompt_meta = {"path": (prompt_info or {}).get("path", ""),
                   "name": "maintain", "label": "维护重建",
                   "source": (prompt_info or {}).get("source", ""),
                   "source_label": (prompt_info or {}).get("source_label", ""),
                   "updated_at": (prompt_info or {}).get("updated_at", ""),
                   "sha256": (prompt_info or {}).get("sha256", "") or
                   tidy_prompt.digest(tidy_prompt.default_text()),
                   "norms_sha256": (prompt_info or {}).get("norms_sha256", ""),
                   "edited": bool((prompt_info or {}).get("edited"))}
    summary.update(type_diag)
    summary["sources"] = import_registry.summary_of(sources)
    summary.update(truncated_ops=truncated,
                   errors=errors, duration_ms=int((time.time() - started) * 1000),
                   semantic="blueprint" if bp_ops else ("applied" if semantic_applied else "none"),
                   prompt=prompt_meta, blueprint=plan.get("blueprint") or [],
                   tidy=plan.get("diagnostics") or {},
                   first_person=_first_person_summary(plan.get("diagnostics") or {}),
                   note="" if semantic_applied else "本次未做语义整理（%s），"
                   "已降级为机械路径：结构分节 + 去重" % (
                       (summary.get("tidy") or {}).get("degrade_reason")
                       or "无可用 decision provider"))
    view = visibility(summary)
    summary.update(degraded=view["degraded"], mode=view["mode"],
                   degrade_reason=view["reason"], provider=view["provider"],
                   model=view["model"], timings=view.get("timings"))
    store.set_kv("last_tidy_report", summary)
    record_diag(store, dict(view, stage="done"))
    prompt_store.record_candidates(store, "maintain", _candidate_lines(plan), prompt_info)
    if progress is not None: TP.begin_persist(progress, len(plan["ops"]))
    proposal = save_proposal(store, batch_id or now_iso(), plan, summary)
    import_registry.save_plan(store, proposal["proposal_id"], sources)
    store.set_kv("import_registry_preview", import_registry.summary_of(sources))
    report = {"summary": summary, "files": files, "skipped": [{"file": item.split(":")[0],
                                                               "reason": item} for item in errors],
              "proposal": proposal}
    if not apply:
        if progress is not None:
            TP.finish_persist(progress, len(plan["ops"]), landed=False)
        report["preview"] = preview(plan)
        return report
    snapshot = _snapshot(store)
    try:
        archived = _clear(store)
        result = adopt(store, {"proposal_id": proposal["proposal_id"], "ops": plan["ops"]},
                       progress=progress)
        if progress is not None:
            TP.finish_persist(progress, len(plan["ops"]), landed=True,
                              applied=result.get("applied"),
                              rejected=len(result.get("rejected") or []))
    except Exception as exc:  # noqa: BLE001 - 重建失败必须整体回滚旧库
        rolled = _restore(store, snapshot)
        raise RuntimeError("全量重建失败，已%s旧库快照：%s"
                           % ("回滚到" if rolled else "未能回滚（内存快照不可用）",
                              type(exc).__name__)) from exc
    store.set_kv("rebuild_full_report", summary)
    store.record_rebuild({}, {"type_id": "*", "reason": "full", "result": summary})
    report.update(applied=result, archived=archived, distribution=_distribution(store),
                  elapsed_ms=int((time.time() - started) * 1000))
    return report


async def run_full(store, dirs, config=None, decision_service=None, apply: bool = False,
                   default_type: str = "", batch_id: str = "", logger=None,
                   prompt_base_dir="", chat_provider=None, progress=None) -> dict:
    """全量重建入口：停滞看门狗 + 失败诊断落 kv 后再抛出（面板据此回统一错误信封）。

    看门狗按「进度是否推进」判定（v34）：连续 _STALL_SECONDS 无进度才中止，
    正常但慢的蓝图（历史 485~547s）不再被总时长误杀；_REBUILD_MAX_SECONDS 只防死循环。
    """
    try:
        report = await TP.guard(
            _pipeline(store, dirs, config=config, decision_service=decision_service,
                      apply=apply, default_type=default_type, batch_id=batch_id,
                      logger=logger, prompt_base_dir=prompt_base_dir,
                      chat_provider=chat_provider, progress=progress),
            progress, stall_seconds=_STALL_SECONDS, max_seconds=_REBUILD_MAX_SECONDS)
    except Exception as exc:  # noqa: BLE001 - 失败诊断必须先落库再抛给面板
        info = failure_info(exc, stage=getattr(exc, "stage", "pipeline"))
        record_diag(store, info)
        TP.fail_pending(progress, info.get("reason") or str(exc))
        try:
            exc.diag = info  # 面板优先用结构化诊断渲染错误横幅
        except (AttributeError, TypeError):
            pass
        raise
    TP.finalize(progress, report, apply)
    return report
