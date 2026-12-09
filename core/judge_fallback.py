# -*- coding: utf-8 -*-
"""judge 阶段降级直选与召回来源多标签（v69）。

约定：
- judge 阶段超时/异常时，pipeline 用本模块的 judge_fallback 直接按召回分档分数取 top-k，
  **不新增任何 LLM 请求**；语义与 core/judge.py 的启发式降级完全一致。
- recall_source 输出多标签字符串（如 `layer+vector`），字段仍是 str 以保持 turn_logs 兼容。
"""
from __future__ import annotations

from .judge import judge_timeout_prefix, heuristic_decision

RECALL_SOURCE_ORDER = ("rerank", "layer", "vector", "fts")


def recall_source(candidates) -> str:
    """召回来源多标签：按 rerank/layer/vector/fts 顺序去重后以 + 连接；无来源为 none。"""
    sources = {str(getattr(candidate, "source", "")) for candidate in candidates or []}
    labels = [source for source in RECALL_SOURCE_ORDER if source in sources]
    return "+".join(labels) if labels else "none"


def judge_fallback(candidates, judge, config, budget, status: str):
    """judge 阶段超时/异常：按同一分档规则直选 top-k；返回 JudgeDecision。"""
    prefix = judge_timeout_prefix(status, float(getattr(budget, "bounds", {}).get("judge", 0.0) or 0.0))
    picker = getattr(judge, "heuristic_pick", None)
    if callable(picker):
        try:
            return picker(candidates, prefix)
        except Exception:  # noqa: BLE001 - 降级本身失败也由调用方回落模块级实现
            pass
    return heuristic_decision(candidates, config, prefix)
