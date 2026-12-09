# -*- coding: utf-8 -*-
"""装填前的「相关性约束发散」排序（v73）。

诉求（2026-12-08）：注入长期集中在同几条，需要一点随机发散，但必须朝**相关**处发散。
本模块只改**排序**，不改概率语义：

* 概率带：每步只在「与当前最高概率相差 ≤ band」的候选里挑，带外候选不参与随机；
* 只发散自己已过 entry_threshold 的候选；低于阈值的保持原序（forced_top1 等降级路径不被随机化）；
* 章节去重：已入选章节的候选吃惩罚，优先换章节（换章节=换情景，但每条仍须自己过阈值）；
* Gumbel 噪声：带内按 temperature 加噪制造逐轮变化；temperature=0 退化为确定性排序。

阈值（judge.entry_threshold）、条数（judge.max_entries）、字数预算仍由
core.judge_choice.fill_by_budget 施加 —— 本模块不放松任何闸门，也不判断「是否注入」。
"""
from __future__ import annotations

import math
import random

from .constants import get_cfg

DEFAULT_TEMPERATURE = 0.12
DEFAULT_BAND = 0.12
DEFAULT_CHAPTER_PENALTY = 0.20


def _attr(obj, name: str, default: str = "") -> str:
    """候选既可能是对象也可能是 dict，统一取值。"""
    if isinstance(obj, dict):
        return str(obj.get(name, default) or "")
    return str(getattr(obj, name, default) or "")


def _number(config, key: str, default: float, low: float, high: float) -> float:
    try:
        value = float(get_cfg(config, key, default))
    except (TypeError, ValueError):
        return float(default)
    return max(low, min(high, value))


def _gumbel(engine) -> float:
    """标准 Gumbel(0,1) 噪声（标准差约 1.28），由调用方按 temperature 缩放。"""
    unit = min(max(engine.random(), 1e-9), 1.0 - 1e-9)
    return -math.log(-math.log(unit))


def settings(config) -> tuple:
    """读取发散参数 → (temperature, band, chapter_penalty, seed)。seed=0 表示每轮重新随机。"""
    temperature = _number(config, "judge.diversity.temperature", DEFAULT_TEMPERATURE, 0.0, 1.0)
    band = _number(config, "judge.diversity.band", DEFAULT_BAND, 0.0, 1.0)
    penalty = _number(config, "judge.diversity.chapter_penalty",
                      DEFAULT_CHAPTER_PENALTY, 0.0, 1.0)
    try:
        seed = int(get_cfg(config, "judge.diversity.seed", 0) or 0)
    except (TypeError, ValueError):
        seed = 0
    return temperature, band, penalty, seed


def chapter_map(candidates) -> dict:
    """entry_id → chapter_id；缺 chapter 的候选视为独立章节，避免被同章惩罚误伤。"""
    mapping = {}
    for item in candidates or ():
        entry_id = _attr(item, "entry_id")
        if entry_id:
            mapping[entry_id] = _attr(item, "chapter_id") or ("?" + entry_id)
    return mapping


def diversify(ranked, candidates, config, rng=None) -> list:
    """按「概率带 + 章节去重 + Gumbel 噪声」重排 ranked，返回同形状的 (entry_id, probability)。"""
    items = [(str(entry_id), float(probability)) for entry_id, probability in (ranked or ())]
    temperature, band, penalty, seed = settings(config)
    gate = _number(config, "judge.entry_threshold", 0.45, 0.0, 1.0)
    # 只发散「自己已过阈值」的候选；低于阈值的保持原序，免得 forced_top1 这类降级路径被随机化
    viable = [pair for pair in items if pair[1] >= gate]
    capped = [pair for pair in items if pair[1] < gate]
    if len(viable) < 2 or temperature <= 0.0:
        return viable + capped
    engine = rng or random.Random(seed if seed else None)
    chapters = chapter_map(candidates)
    remaining, order = list(viable), []
    used = set()

    def score(pair) -> tuple:
        chapter = chapters.get(pair[0], pair[0])
        noisy = pair[1] + temperature * _gumbel(engine)
        return (noisy - (penalty if chapter in used else 0.0), pair[1], pair[0])

    while remaining:
        best = max(probability for _entry_id, probability in remaining)
        eligible = [pair for pair in remaining if pair[1] >= best - band]
        pick = eligible[0] if len(eligible) < 2 else max(eligible, key=score)
        order.append(pick)
        remaining = [pair for pair in remaining if pair[0] != pick[0]]
        used.add(chapters.get(pick[0], pick[0]))
    return order + capped
