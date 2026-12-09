# -*- coding: utf-8 -*-
"""v63 场景摘要预算：默认 1000、四段各自独立上限、四段各 200 字完整落库（窗口摘要列无 400 级硬截断）。"""
import json
from pathlib import Path
from types import SimpleNamespace

from core import scene_digest as SD
from core import scene_probe as SP
from core.models import TargetBinding

UMO = "webchat:FriendMessage:v63-budget"
ROOT = Path(__file__).resolve().parents[1]
SEGMENT_KEYS = ("scene", "intent", "approach", "forecast")


def make_config(**scene):
    config = {"injection": {"enabled": True, "require_binding": True,
                            "allowed_window_kinds": ["private"]},
              "scene": {"enabled": True, "strip_body": False}}
    config["scene"].update(scene)
    return config


def four_segments(seg_len):
    return ("【场景】" + "场" * seg_len + "【意愿】" + "愿" * seg_len +
            "【做法】" + "做" * seg_len + "【预想】" + "预" * seg_len)


def test_default_budget_is_1000_and_caps_follow_budget():
    """默认 1000：四段各自上限 250（≥800 按四段均分）；旧 400 预算仍每段 200（向后兼容）。"""
    assert SD.DIGEST_MAX_CHARS == 1000
    parsed = SD.extract_digest(four_segments(200), make_config())
    assert [len(parsed[key]) for key in SEGMENT_KEYS] == [200, 200, 200, 200]
    parsed = SD.extract_digest(four_segments(300), make_config())
    assert [len(parsed[key]) for key in SEGMENT_KEYS] == [250, 250, 250, 250]
    parsed = SD.extract_digest(four_segments(300), make_config(digest_max_chars=400))
    assert [len(parsed[key]) for key in SEGMENT_KEYS] == [200, 200, 200, 200]


def test_four_segments_200_each_store_fully(store):
    """四段各 200 字（合计 800+）完整落库：window_digests 无 400 级硬截断，逐段不被截到 200 以下。"""
    SD.reset_state()
    store.upsert_target(TargetBinding(umo=UMO, enabled=True, mode="inject", allowed_types=["intimate"]))
    diag = SD.collect(store, make_config(), UMO, "private",
                      SimpleNamespace(reasoning_content=four_segments(200), result_chain=None),
                      store.get_target(UMO))
    assert diag["written"] is True and diag["reason"] == "ok"
    row = SD.load_digest(store, UMO)
    lengths = [len(row[key]) for key in SEGMENT_KEYS]
    assert lengths == [200, 200, 200, 200] and sum(lengths) >= 800
    assert (diag["scene_len"], diag["intent_len"], diag["approach_len"],
            diag["forecast_len"]) == (200, 200, 200, 200)
    probe = SP.load(store)
    assert probe["missing_segments"] == "" and len(probe["reasoning_sample"]) >= 800


def test_schema_default_and_range_match_code():
    """v74：scene 组已从 schema 删除；旧模块常量暂留但不接线。"""
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert "scene" not in schema
    assert SD.DIGEST_MAX_CHARS == 1000
