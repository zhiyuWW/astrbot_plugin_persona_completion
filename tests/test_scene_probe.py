# -*- coding: utf-8 -*-
"""场景探针缺段显性化（v62）：只写两段时 missing_segments 可见，但摘要照旧落库（不 fail-closed）。"""
from types import SimpleNamespace

from core import scene_digest as SD
from core import scene_probe as SP
from core.models import TargetBinding

UMO = "webchat:FriendMessage:v62-probe"


def _config():
    return {
        "injection": {"enabled": True, "require_binding": True, "allowed_window_kinds": ["private"]},
        "scene": {"enabled": True, "strip_body": False},
    }


def _collect(store, reasoning):
    store.upsert_target(TargetBinding(umo=UMO, enabled=True, mode="inject", allowed_types=["intimate"]))
    resp = SimpleNamespace(reasoning_content=reasoning, result_chain=None)
    return SD.collect(store, _config(), UMO, "private", resp, store.get_target(UMO))


def test_two_segments_mark_missing_intent_and_approach(store):
    """v62：只写【场景】【预想】时探针报缺意愿/做法，摘要仍成功落库（不 fail-closed）。"""
    SD.reset_state()
    _collect(store, "【场景】她在厨房煮面【预想】她会端来一碗热汤")
    probe = SP.load(store)
    assert probe["missing_segments"] == "意愿,做法"
    assert probe["turns_missing_intent"] == 1 and probe["turns_missing_approach"] == 1
    assert (probe["scene_len"], probe["forecast_len"]) == (len("她在厨房煮面"), len("她会端来一碗热汤"))
    assert probe["stored"] is True and probe["discard"] == "none"


def test_four_segments_clear_missing_and_keep_counters(store):
    """四段齐全后 missing_segments 归空串，累计计数只增不减（跨轮累加）。"""
    SD.reset_state()
    _collect(store, "【场景】她在厨房煮面【预想】她会端来一碗热汤")
    _collect(store, "【场景】她在厨房煮面【意愿】主动一点【做法】先问她饿不饿【预想】她会端来一碗热汤")
    probe = SP.load(store)
    assert probe["missing_segments"] == ""
    assert probe["turns_missing_intent"] == 1 and probe["turns_missing_approach"] == 1
    assert probe["marker_intent"] is True and probe["marker_approach"] is True


def test_probe_judges_markers_on_full_reasoning_beyond_sample(store):
    """v63：reasoning 超过 2000 字采样上限时，marker_*/missing_segments 仍基于完整原文判定。"""
    SD.reset_state()
    _collect(store, "无关思考。" * 500 + "【场景】她在厨房煮面【意愿】主动一点【做法】先问她饿不饿【预想】她会端来一碗热汤")
    probe = SP.load(store)
    assert probe["reasoning_full_len"] > 2000
    assert len(probe["reasoning_sample"]) <= 2000
    assert (probe["marker_scene"], probe["marker_intent"], probe["marker_approach"],
            probe["marker_forecast"]) == (True, True, True, True)
    assert probe["missing_segments"] == "" and probe["stored"] is True
