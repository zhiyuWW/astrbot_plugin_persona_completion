# -*- coding: utf-8 -*-
"""注入流水线：binding 门禁 → query 组装 → 召回 → 裁决 → 权限过滤 → 拼 block → turn_logs。

契约（docs/SPEC.md §6）：总耗时受 injection.timeout_seconds 约束；v48 起总预算切成
per-stage 上限（core/injection_budget.py），任一阶段超预算带着已有中间结果降级，不再
整体超时；超时/异常一律降级返回，绝不向调用方抛错。block 只由 core/constants.py 的
MARKER/HEADER/FOOTER/HINT 拼接。
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import time

from .constants import (
    BLOCK_FOOTER,
    BLOCK_HEADER,
    BLOCK_HINT,
    MARKER,
    get_cfg,
)
from . import injection_log, judge_choice, query_build, scene_digest
from .injection_budget import DEFAULT_QUERY_EMBED_SECONDS, StageBudget
from .judge_fallback import judge_fallback, recall_source
from .models import PipelineResult

try:
    from astrbot.api import logger
except Exception:  # 离线测试 / 非插件环境
    logger = logging.getLogger(__name__)

_WINDOW_FIELDS = ("umo", "platform", "kind", "native_id", "label", "nick", "persona_id", "source")
_QUERY_LOG_MAX_CHARS = 120  # turn_logs.query 只存摘要，诊断页不展开长文本
# 外部插件（如 memory_companion 的关系吸收）会扫描全部 extra_user_content_parts；
# 注入正文里出现这些标签会被按「人」收录，造成间接跨窗口污染，一律转义。
_ABSORB_TAGS = ("relation", "system_notice")
# 阶段超时文案：对用户可读，不得出现「机械整理」这类内部词。
_STAGE_SKIP_TEXT = {
    "window": "窗口信息读取超时，本轮无法判定窗口类型，跳过注入",
    "judge": "裁决阶段超预算，本轮不注入",
}


def escape_absorb_tags(text: str) -> str:
    """把会被外部插件识别的标签转义（可逆、不改其余字符），阻断越窗吸收。"""
    out = str(text or "")
    for tag in _ABSORB_TAGS:
        out = out.replace("<%s>" % tag, "&lt;%s&gt;" % tag)
        out = out.replace("</%s>" % tag, "&lt;/%s&gt;" % tag)
    return out


def type_allowed(allowed, type_id) -> bool:
    """种类授权判定（fail-closed）：空/NULL/缺键 ⇒ 一律不放行；"*" 表示全部种类。"""
    items = [str(item) for item in (allowed or []) if str(item)]
    if not items:
        return False
    return "*" in items or str(type_id) in items


def _context_text(item) -> str:
    """从 ProviderRequest.contexts 的元素里抽出文本（兼容 str/dict/分段 list）。"""
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return str(item or "")
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                chunks.append(part["text"])
            elif isinstance(part, str):
                chunks.append(part)
        return "\n".join(chunks)
    return str(item.get("text") or "")


class InjectionPipeline:
    """把召回与裁决串成一次可超时、可降级的注入决策。"""

    def __init__(self, store, recall, judge, config=None, window_resolver=None):
        self.store, self.recall, self.judge = store, recall, judge
        self.config = config
        self.window_resolver = window_resolver  # 可选：umo -> WindowInfo/dict
        self._partial = {}  # 本轮已算出的中间态（分阶段降级时保留计数，不清零）
        self._budget = StageBudget(0.0, config)
        self.scene_diagnostics = {}  # 最近一次读侧场景摘要诊断（面板只读展示）

    async def run(self, event, req) -> PipelineResult:
        """执行一次注入决策；任何失败都返回降级 PipelineResult。"""
        started = time.monotonic()
        self._partial = {}  # 每次请求重置，绝不把上一轮中间态当本轮（v48）
        timeout = float(get_cfg(self.config, "injection.timeout_seconds", 2.5) or 0)
        self._budget = StageBudget(timeout, self.config)
        try:
            if timeout > 0:
                return await asyncio.wait_for(self._run(event, req, started), timeout)
            return await self._run(event, req, started)
        except asyncio.TimeoutError:
            logger.warning("[persona_completion] 注入流水线超时（%.2fs）stages=%s stage=%s",
                           timeout, self._budget.stages_text(), self._budget.culprit())
            return self._fallback(started, self._timeout_reason(timeout), "timeout", self._extract_umo(event))
        except Exception as exc:  # 兜底：绝不打断主回复
            logger.warning("[persona_completion] 注入流水线异常：%s", exc)
            return self._fallback(started, "error：注入异常（%s），已保留已算出的计数" % type(exc).__name__,
                                  "error", self._extract_umo(event))

    async def _run(self, event, req, started: float) -> PipelineResult:
        umo, budget = self._extract_umo(event), self._budget
        window, _ = await budget.run("window", lambda: self._resolve_window(umo), default={"umo": umo})
        window = window if isinstance(window, dict) else {"umo": umo}
        binding = budget.time_sync("grant", lambda: self._get_binding(umo))
        skip_reason = self._gate_reason(binding)
        if skip_reason:
            return self._skip(umo, {}, None, started, skip_reason)
        kind = str((window or {}).get("kind", "") or "").strip().lower()
        kind_reason = self._window_kind_reason(kind)
        if kind_reason:  # 窗口类型门禁：只在 binding 已放行后判断
            if "window" in budget.timeouts:
                kind_reason = "stage_timeout:window：%s" % _STAGE_SKIP_TEXT["window"]
            return self._skip(umo, {"kind": kind}, None, started, kind_reason)
        if not bool(get_cfg(self.config, "judge.enabled", True)):
            return self._skip(umo, {"kind": kind}, None, started, "judge_disabled")
        ctx, scene_diag = budget.time_sync(
            "grant", lambda: query_build.build_ctx(self.store, self.config, event, req,
                                                    window, binding, umo))
        self.scene_diagnostics = dict(scene_diag or {})
        ctx.update(budget.time_sync("grant", lambda: judge_choice.build_catalog(self.store)))
        ctx["entry_lookup"], self._last_ctx = self._get_entry, ctx
        self._partial = {"ctx": ctx, "umo": umo, "allowed_types": list(ctx.get("allowed_types") or []),
                         "candidates": [], "decision": None, "recall_source": "none"}
        skip_reason = self._early_skip(ctx)
        if skip_reason:
            return self._skip(umo, ctx, None, started, skip_reason)
        reserve = float(budget.bounds.get("judge") or 0) + float(budget.bounds.get("render") or 0)
        candidates, recall_status = await budget.run(
            "recall", lambda: self.recall.recall(
                ctx["query"], ctx, limit=int(get_cfg(self.config, "retrieval.recall_top_k", 8) or 8),
                pool=int(get_cfg(self.config, "retrieval.recall_pool", 16) or 16)),
            default=None, reserve=reserve)
        if recall_status != "ok" or candidates is None:  # v48：召回超预算时用已拿到的候选继续
            candidates = list(getattr(self.recall, "partial_candidates", None) or [])
        if recall_status == "error" and not candidates:  # 召回真异常：走统一降级（status=error）
            raise budget.last_error or RuntimeError("召回阶段异常")
        if recall_status in ("timeout", "skipped") and not candidates:  # 预算已耗尽：走统一超时降级
            raise asyncio.TimeoutError()
        self._partial.update(candidates=list(candidates), recall_source=recall_source(candidates),
                             vector_cold=bool(getattr(self.recall, "vector_cold", False)),
                             vector_state=str(getattr(self.recall, "vector_state", "") or ""),
                             rerank_state=str(getattr(self.recall, "rerank_state", "") or ""),
                             vector_missing=int(getattr(self.recall, "vector_missing", 0) or 0),
                             vector_total=int(getattr(self.recall, "vector_total", 0) or 0),
                             vector_skip=str(getattr(self.recall, "vector_skip", "") or ""),
                             vector_dim_mismatch=int(getattr(self.recall, "vector_dim_mismatch", 0) or 0),
                             embed_cache_hit=bool(getattr(self.recall, "embed_cache_hit", False)))
        decision, judge_status = await budget.run(
            "judge", lambda: self.judge.decide(candidates, ctx), default=None,
            reserve=float(budget.bounds.get("render") or 0))
        if decision is None:  # v69：judge 超时/异常不再整轮作废，用已召回候选按分档直选 top-k
            decision = judge_fallback(candidates, self.judge, self.config, budget, judge_status)
        self._partial["decision"] = decision
        selected = self._apply_permission(decision.selected, candidates, binding, ctx)
        injected, block, cot_diag = [], "", {"enabled": False}
        if selected:
            injected, block, build_diag = budget.time_sync("render", lambda: judge_choice.build_block(
                selected, candidates, self._get_entry, ctx, self.config, judge_choice.budget_chars(self.config)))
            cot_diag = {"enabled": True, "mode": "mechanical", "formatted": len(injected),
                        "steps": len(injected), "ms": int(build_diag.get("ms", 0)), "fallback": 0,
                        "reasons": {}, "llm_calls": 0}
        reason = self._final_reason(decision, ctx, cot_diag, budget)
        result = budget.attach(self._result(injected, block, recall_source(candidates), decision,
                                           started, bool(getattr(decision, "degraded", False)), reason))
        self._record_turn(umo, ctx, candidates, result, "ok", cot_diag)
        scene_digest.remember_injection(self.store, umo, result.injected)
        return result

    def _final_reason(self, decision, ctx, cot_diag, budget) -> str:
        """拼本轮 reason：召回降级说明 + 阶段超时 + 授权失效 + 裁决原因 + CoT。"""
        notes = [self._recall_note(), budget.stage_note(), str(decision.reason or "")]
        if ctx.get("grant_stale"):
            notes.append("授权名称失效：%s" % ",".join(ctx["grant_stale"]))
        if cot_diag.get("enabled") and cot_diag.get("formatted"):
            notes.append("思维链 %d 条/%d 步 %dms" % (cot_diag["formatted"], cot_diag["steps"], cot_diag["ms"]))
        return self._join_reason(notes)

    @staticmethod
    def _join_reason(parts) -> str:
        return "；".join(str(part) for part in parts if str(part or "").strip()).strip("；")

    def _skip(self, umo, ctx, candidates, started, reason) -> PipelineResult:
        result = self._budget.attach(self._result([], "", "none", None, started, False, reason))
        self._record_turn(umo, ctx, candidates, result, "skip")
        return result

    def _gate_reason(self, binding):
        """binding 门禁（与场景摘要采集共用同一实现）。"""
        return scene_digest.binding_gate_reason(self.config, binding)

    def _window_kind_reason(self, kind: str) -> str:
        """窗口类型门禁（与场景摘要采集共用同一实现）。"""
        return scene_digest.window_kind_reason(self.config, kind)

    def _decorate_query(self, query, umo) -> str:
        """v75：扩展段（reasoning 后缀优先，否则 digest 只读扩展）追加到查询；为空时逐字不变。"""
        last_injected = scene_digest.last_injected(umo)
        return query_build.decorate_query(query, getattr(self, "store", None), self.config,
                                          umo, last_injected)

    async def _resolve_window(self, umo: str) -> dict:
        """窗口信息由外部 resolver 提供（陪伴插件桥）；失败退化为最小窗口。"""
        resolver = self.window_resolver
        if resolver is None:
            return {"umo": umo}
        try:
            value = resolver(umo)
            if inspect.isawaitable(value):
                value = await value
        except Exception as exc:
            logger.warning("[persona_completion] 窗口解析失败，降级为最小窗口：%s", exc)
            return {"umo": umo}
        if value is None:
            return {"umo": umo}
        window = dict(value) if isinstance(value, dict) else {
            field: getattr(value, field, "") for field in _WINDOW_FIELDS}
        window.setdefault("umo", umo)
        return window

    def _get_binding(self, umo: str):
        if not umo:
            return None
        try:
            return self.store.get_target(umo)
        except Exception as exc:
            logger.warning("[persona_completion] 读取注入对象失败：%s", exc)
            return None

    @staticmethod
    def _extract_umo(event) -> str:
        for attr in ("unified_msg_origin", "umo"):
            value = getattr(event, attr, None)
            if value:
                return str(value)
        return ""

    def _apply_permission(self, selected, candidates, binding, ctx: dict):
        """按 allowed_types 复核裁决结果，返回保序去重的 entry_id。"""
        by_id = {str(candidate.entry_id): candidate for candidate in candidates}
        allowed = [str(item) for item in (ctx.get("allowed_types") or [])]
        picked = []
        for entry_id in selected or []:
            entry_id = str(entry_id)
            candidate = by_id.get(entry_id)
            if candidate is None or entry_id in picked:
                continue
            if type_allowed(allowed, candidate.type_id):
                picked.append(entry_id)
        return picked

    def _get_entry(self, entry_id):
        try:
            return self.store.get_entry(str(entry_id))
        except Exception as exc:
            logger.warning("[persona_completion] 读取条目失败 %s：%s", entry_id, exc)
            return None


    @staticmethod
    def _result(injected, block, recall_source, decision, started, degraded, reason):
        return PipelineResult(injected=list(injected), block=str(block), recall_source=str(recall_source),
                              judge=decision, latency_ms=int((time.monotonic() - started) * 1000),
                              degraded=bool(degraded), reason=str(reason))

    def _fallback(self, started: float, reason: str, status: str, umo: str = "") -> PipelineResult:
        """降级返回：不清零已算出的类型/候选/裁决计数（reason 与本轮日志如实保留）。"""
        partial = self._partial or {}
        ctx = partial.get("ctx") if isinstance(partial.get("ctx"), dict) else {}
        result = self._budget.attach(self._result([], "", str(partial.get("recall_source") or "none"),
                                                  partial.get("decision"), started, True, reason))
        self._record_turn(umo or str((ctx or {}).get("umo") or ""), ctx or {},
                          list(partial.get("candidates") or []), result, status)
        return result

    def _early_skip(self, ctx) -> str:
        if ctx.get("grant_stale") and not ctx.get("allowed_types"):
            return "grant_stale_name:" + ",".join(ctx["grant_stale"]) + "（stale_grant：授权名称已失效，或方案已被新方案取代）"
        if not ctx.get("allowed_types"):
            return "no_grant：注入对象未授权任何类型（targets 有行但无生效类型）"
        if self._library_empty():
            return "empty_library：注入库还没有条目，跳过召回（不做超时空转）"
        return ""

    def _timeout_reason(self, timeout: float) -> str:
        p = self._partial or {}
        return self._join_reason([
            self._budget.stage_note(),
            "timeout：注入超时（%.2fs），降级为不注入；已召回 %d 条候选/授权类型 %d 种"
            % (timeout, len(p.get("candidates") or []), len(p.get("allowed_types") or []))])

    def _recall_note(self) -> str:
        """召回降级说明（原因码：recall_skip / vector_slow / vector_cold / rerank_timeout）。"""
        p = self._partial or {}
        notes = []
        skip = str(p.get("vector_skip") or "")
        if skip == "no_embedder":
            notes.append("recall_skip:no_embedder：无 embedding provider，本轮跳过向量召回")
        elif skip == "dim_mismatch":
            notes.append("recall_skip:dim_mismatch：%d 条向量维度与查询不一致，已跳过"
                         % int(p.get("vector_dim_mismatch") or 0))
        state = str(p.get("vector_state") or "")
        cap = float(get_cfg(self.config, "retrieval.query_embed_timeout_seconds",
                            DEFAULT_QUERY_EMBED_SECONDS) or DEFAULT_QUERY_EMBED_SECONDS)
        if p.get("embed_cache_hit") or state == "cache_hit":
            notes.append("embed_cache_hit：查询向量命中 45s 缓存，本轮跳过 embedding 请求")
        elif state == "embed_timeout":
            notes.append("vector_slow：查询向量超时（%.2fs 上限），本轮已改用关键词召回" % cap)
        elif state == "embed_failed":
            notes.append("vector_slow：查询向量失败，本轮已改用关键词召回")
        if p.get("vector_cold"):
            notes.append("vector_cold：向量未预热完成（%d/%d 条缺向量），已降级关键词召回" % (
                int(p.get("vector_missing") or 0), int(p.get("vector_total") or 0)))
        if str(p.get("rerank_state") or "") == "timeout":
            notes.append("rerank_timeout：重排序超时（重排在后台冷却，本轮按召回顺序）")
        return "；".join(notes)

    def _library_empty(self) -> bool:
        """库内是否没有任何 active 条目（v66：1 条 LIMIT 1 存在性判断；假 store 回落 stats）。"""
        probe = getattr(self.store, "has_active_entries", None)
        if callable(probe):
            return not probe()
        stats = getattr(self.store, "stats", None)
        if not callable(stats):
            return False
        try:
            return int((stats() or {}).get("entries", 0) or 0) == 0
        except Exception:
            return False

    def _record_turn(self, umo, ctx, candidates, result, status, cot_diag=None):
        """写 turn_logs（store.record_turn）并记录注入判定事件；失败只告警，不影响注入结果。"""
        try:
            allowed = list((ctx or {}).get("allowed_types") or []) if isinstance(ctx, dict) else []
            injection_log.record_decision(umo, candidates, result, status, allowed, cot_diag)
        except Exception as exc:  # noqa: BLE001 - 事件记录失败不影响注入
            logger.warning("[persona_completion] 注入事件记录失败：%s", exc)
        if not bool(get_cfg(self.config, "injection.log_turns", True)):
            return
        decision = result.judge
        query = str((ctx or {}).get("query", ""))
        reason = result.reason[:500]
        if len(query) > _QUERY_LOG_MAX_CHARS:  # 完整长度进 reason，query 列只存摘要
            reason = (reason + "；query_len=%d" % len(query))[:500]
        try:
            self.store.record_turn({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "umo": umo,
                "kind": str((ctx or {}).get("kind", "") or ""), "status": status,
                "query": query[:_QUERY_LOG_MAX_CHARS],
                "candidate_ids": [str(getattr(c, "entry_id", "")) for c in (candidates or [])],
                "recall_source": result.recall_source,
                "should_inject": bool(getattr(decision, "should_inject", False)),
                "overall": float(getattr(decision, "overall", 0.0) or 0.0),
                "confidences": dict(getattr(decision, "confidences", {}) or {}),
                "selected": list(getattr(decision, "selected", []) or []),
                "injected": list(result.injected), "degraded": bool(result.degraded),
                "latency_ms": result.latency_ms, "reason": reason,
                "block_chars": len(result.block or ""),
            })
        except Exception as exc:
            logger.warning("[persona_completion] turn_logs 写入失败：%s", exc)
