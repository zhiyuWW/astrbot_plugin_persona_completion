# -*- coding: utf-8 -*-
"""裁决引擎：两步 choice（种类→条目）+ 预算装填；provider 不可用时启发式降级。

契约（docs/SPEC.md §6.3）：
- 优先两步 choice：第一步选已授权且启用的种类，第二步选该种类下的候选条目；
- 请求 state 只含窗口/原话/近 6 轮摘要/候选索引（id/标题/触发词/字数），**绝不含条目正文**；
- 未配置 provider、DecisionError、答案结构非法、judge 阶段超时时启发式降级：按候选来源
  分档阈值过滤后按分数直取至多 judge.max_entries 条，degraded=True，绝不向上抛错。
"""
from __future__ import annotations

import logging

from . import judge_choice
from .constants import get_cfg
from .models import JudgeDecision

try:
    from astrbot.api import logger
except Exception:  # 离线测试 / 非插件环境
    logger = logging.getLogger(__name__)

# 启发式降级阈值：按候选来源（RecallCandidate.source）分档，互不借用。
# layer 的 score 是「召回分 + 四层触发词归一分数之和」，量纲与 fts/vector 不同，
# 沿用 fts 的 0.6 会把绝大多数 layer 候选挡掉（真机只剩 1 条过阈 ⇒ 反复 top1）。
# v69 复审修复：四层扩散保证每个 layer 候选至少有一层命中（可能是种类级），故单靠 0.30
# 分数阈值恒真；除分数外还要求**节/条目级**命中 ≥ retrieval.trigger_threshold 才允许直选，
# 避免把只由类型级触发词扩散来的弱条目在降级时注入。
SOURCE_THRESHOLDS = {
    "layer": 0.30,   # 四层触发词 boost 融合分（另需 layer_direct_allowed 的节/条目级命中）
    "vector": 0.55,  # 向量余弦
    "rerank": 0.55,  # rerank relevance
    "fts": 0.60,     # 字符 bigram 覆盖率 / BM25
}
DEFAULT_SOURCE_THRESHOLD = 0.60  # 未知来源（scene 等）保守回落 fts 口径
#: layer 直选必须命中的层：种类/章级扩散太弱，只有节/条目自身命中才算「这条被触发词命中」。
LAYER_DIRECT_SCORE_KEYS = ("section_score", "entry_score")
MAX_ENTRIES_DEFAULT = 3  # v69：2 → 3，降级直选真正能多选
TIMEOUT_REASON_PREFIX = "judge_timeout_fallback：裁决阶段超预算，按召回分档分数直选"


def judge_timeout_prefix(status: str, cap: float) -> str:
    """judge 阶段降级说明：超时/跳过与异常分别给可判读的原因码。"""
    if status in ("timeout", "skipped"):
        return "judge_timeout_fallback：裁决超出本阶段预算（%.2fs），按召回分档分数直选" % cap
    return "judge_error_fallback：裁决阶段异常，按召回分档分数直选"


class JudgeEngine:
    """两步流水线第二步：用 choice 题型把召回候选裁决为注入哪些条目。"""

    def __init__(self, decision_service=None, config=None):
        self.decision = decision_service
        self.config = config

    async def decide(self, candidates, ctx: dict = None) -> JudgeDecision:
        """返回 JudgeDecision；任何决策异常都降级为启发式结果。"""
        ctx = dict(ctx or {})
        candidates = list(candidates or [])
        if not candidates:
            return self._result(False, [], {}, 0.0, "无召回候选", False, self._provider_name())
        if self.decision is None:
            return self._heuristic(candidates, "决策 provider 未配置")
        try:
            return await judge_choice.decide_two_step(
                self.decision, candidates, ctx, self.config, self._ask)
        except Exception as exc:  # 含 DecisionError、网络超时、问题类型不可用等
            logger.warning("[persona_completion] 裁决失败，转启发式：%s", exc)
            return self._heuristic(candidates, "决策异常：%s" % type(exc).__name__)

    def heuristic_pick(self, candidates, reason_prefix: str = TIMEOUT_REASON_PREFIX) -> JudgeDecision:
        """供 pipeline 在 judge 阶段超时/异常时调用：同一分档规则直选 top-k，零额外请求。"""
        return heuristic_decision(candidates, self.config, reason_prefix)

    async def _ask(self, questions, state):
        provider_id = str(get_cfg(self.config, "judge.decision_provider_id", "") or "")
        if provider_id:
            return await self.decision.ask(questions, state, provider_id=provider_id)
        return await self.decision.ask(questions, state)

    def _heuristic(self, candidates, reason_prefix: str) -> JudgeDecision:
        """启发式降级（实例入口）；实现见模块级 heuristic_decision。"""
        return heuristic_decision(candidates, self.config, reason_prefix)

    def _provider_name(self) -> str:
        provider_id = str(get_cfg(self.config, "judge.decision_provider_id", "") or "")
        if provider_id:
            return provider_id
        if self.decision is None:
            return "heuristic"
        return type(self.decision).__name__ or "default"

    @staticmethod
    def _result(should_inject, selected, confidences, overall, reason, degraded, provider):
        return JudgeDecision(
            should_inject=bool(should_inject),
            selected=list(selected),
            confidences=dict(confidences),
            overall=float(overall),
            reason=str(reason),
            degraded=bool(degraded),
            provider=str(provider),
        )


def layer_direct_allowed(candidate, trigger_threshold: float) -> bool:
    """layer 候选允许降级直选的附加条件：节级或条目级命中分 ≥ trigger_threshold。

    仅靠种类/章级触发词扩散来的候选没有 layer_scores 或不达标 ⇒ 不直选（仍可能参与
    正常两步裁决，只是不再作为超时/异常降级的直选目标）。
    """
    scores = getattr(candidate, "layer_scores", None)
    if not isinstance(scores, dict):
        return False
    return any(float(scores.get(key, 0.0) or 0.0) >= trigger_threshold
               for key in LAYER_DIRECT_SCORE_KEYS)


def heuristic_decision(candidates, config, reason_prefix: str) -> JudgeDecision:
    """按来源分档阈值直选至多 judge.max_entries 条（分数降序、保序去重）。

    同时供 JudgeEngine 的异常降级与 pipeline 的 judge 阶段超时降级使用；零 LLM 请求。
    layer 候选另需节/条目级命中（见 layer_direct_allowed），否则不参与直选。
    """
    trigger_threshold = float(get_cfg(config, "retrieval.trigger_threshold", 0.5) or 0.5)
    scored = []
    for candidate in candidates or []:
        score = float(getattr(candidate, "score", 0.0) or 0.0)
        source = str(getattr(candidate, "source", ""))
        if source == "layer" and not layer_direct_allowed(candidate, trigger_threshold):
            continue
        threshold = SOURCE_THRESHOLDS.get(source, DEFAULT_SOURCE_THRESHOLD)
        if score >= threshold:
            scored.append((str(candidate.entry_id), score))
    confidences = {
        str(candidate.entry_id): float(getattr(candidate, "score", 0.0) or 0.0)
        for candidate in candidates or []
    }
    max_entries = max(1, int(get_cfg(config, "judge.max_entries", MAX_ENTRIES_DEFAULT)
                             or MAX_ENTRIES_DEFAULT))
    scored.sort(key=lambda item: (-item[1], item[0]))
    selected = []
    for entry_id, _score in scored:
        if entry_id in selected:
            continue
        selected.append(entry_id)
        if len(selected) >= max_entries:
            break
    if not selected:
        return JudgeEngine._result(
            False, [], confidences, 0.0,
            "%s：无候选达到启发式阈值，跳过" % reason_prefix, True, "heuristic")
    best = float(scored[0][1])
    return JudgeEngine._result(
        True, selected, confidences, best,
        "%s：启发式按分数选 %d 条（最高 %.2f）" % (reason_prefix, len(selected), best),
        True, "heuristic")
