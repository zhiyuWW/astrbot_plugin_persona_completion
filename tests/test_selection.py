# -*- coding: utf-8 -*-
"""core/selection.py 的「相关性约束发散」单测（v73）。

覆盖三条规则与两条保护：概率带、章节去重、Gumbel 噪声；只发散过阈值候选、
temperature=0 退化确定性。
"""
from __future__ import annotations

from core import selection


def cfg(**overrides):
    diversity = {"temperature": 0.12, "band": 0.12, "chapter_penalty": 0.2, "seed": 7}
    diversity.update(overrides)
    return {"judge": {"entry_threshold": 0.55, "diversity": diversity}}


def cand(entry_id, chapter_id):
    return {"entry_id": entry_id, "chapter_id": chapter_id}


def test_temperature_zero_keeps_order():
    ranked = [("e1", 0.9), ("e2", 0.6), ("e3", 0.2)]
    assert selection.diversify(ranked, [], cfg(temperature=0)) == ranked


def test_below_threshold_tail_stays_deterministic():
    """低于 entry_threshold 的候选保持原序 ⇒ forced_top1 这类降级路径不被随机化。"""
    ranked = [("e1", 0.2), ("e2", 0.1), ("e3", 0.05)]
    assert selection.diversify(ranked, [], cfg(temperature=1.0)) == ranked


def test_band_keeps_clearly_better_candidate_first():
    """概率差超过 band 时，噪声再大也不能把弱候选顶到第一位。"""
    ranked = [("e1", 0.9), ("e2", 0.6)]
    cands = [cand("e1", "c1"), cand("e2", "c2")]
    for seed in range(1, 21):
        out = selection.diversify(ranked, cands, cfg(seed=seed, temperature=1.0, band=0.12))
        assert out[0][0] == "e1"


def test_chapter_penalty_spreads_across_chapters():
    ranked = [("a1", 0.9), ("a2", 0.88), ("b1", 0.86), ("b2", 0.84)]
    cands = [cand("a1", "ca"), cand("a2", "ca"), cand("b1", "cb"), cand("b2", "cb")]
    for seed in range(1, 21):
        out = selection.diversify(ranked, cands, cfg(seed=seed, chapter_penalty=1.0))
        chapters = {("ca" if entry_id.startswith("a") else "cb") for entry_id, _p in out[:2]}
        assert chapters == {"ca", "cb"}


def test_noise_makes_order_vary_across_seeds():
    ranked = [("e%d" % index, 0.8) for index in range(1, 6)]
    cands = [cand("e%d" % index, "c%d" % index) for index in range(1, 6)]
    orders = {tuple(entry_id for entry_id, _p in
                    selection.diversify(ranked, cands, cfg(seed=seed)))
              for seed in range(1, 30)}
    assert len(orders) > 1
