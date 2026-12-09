# -*- coding: utf-8 -*-
"""v74 推理增强（core/reasoning_ctx）单测：无标记、被动、单轮内存、fail-open。"""
from types import SimpleNamespace

import pytest

from core import judge_choice
from core import reasoning_ctx as R
from core.pipeline import InjectionPipeline

UMO = "webchat:FriendMessage:abc"
ON = {"reasoning": {"enabled": True}}
OFF = {"reasoning": {"enabled": False}}


def _resp(text=None):
    return SimpleNamespace(reasoning_content=text)


class _Broken:
    @property
    def reasoning_content(self):
        raise RuntimeError("boom")


@pytest.fixture(autouse=True)
def _reset():
    R.reset_state()
    R.configure(ON)
    yield
    R.reset_state()


def _collect(config, texts):
    """模拟一轮：begin_turn -> 多次 on_llm_response；再 begin_turn 冻结为「上一轮」。"""
    R.configure(config)
    R.begin_turn(UMO)
    for text in texts:
        R.capture(UMO, _resp(text))
    R.begin_turn(UMO)


def test_disabled_short_circuit():
    assert R.capture(UMO, _resp("她打算先安抚再追问"), OFF) == ""
    R.begin_turn(UMO, OFF)
    assert R.query_suffix(UMO, "", OFF) == ""
    assert R.her_state(UMO, "", OFF) == ""


def test_empty_reasoning_empty_output():
    _collect(ON, [None, "", "   \n\t  "])
    assert R.query_suffix(UMO, "") == ""
    assert R.her_state(UMO, "") == ""


def test_longest_reasoning_wins_within_turn():
    _collect(ON, ["短", "这是本轮较长的一段内部推理，先说结论再安抚。" * 4, "最终轮很短"])
    suffix = R.query_suffix(UMO, "")
    assert "先说结论再安抚" in suffix
    assert "最终轮很短" not in suffix
    assert R.her_state(UMO, "")


def test_truncation_caps():
    _collect(ON, ["她" * 500])
    assert len(R.query_suffix(UMO, "")) == R.QUERY_SUFFIX_CHARS == 200
    assert len(R.her_state(UMO, "")) == R.HER_STATE_CHARS == 120
    assert R._base(UMO) == "她" * R.BASE_MAX_CHARS  # 两个 getter 之前先截到 240


def test_echo_overlap_dropped():
    text = "上一轮注入的条目正文：用手指刺激，然后观察她的反应。"
    _collect(ON, [text])
    assert R.query_suffix(UMO, text) == ""
    assert R.her_state(UMO, text) == ""
    assert R.query_suffix(UMO, "完全无关的另一段注入正文")  # 不重合时照常返回


def test_exception_fail_open(monkeypatch):
    R.configure(ON)
    R.begin_turn(UMO)
    assert R.capture(UMO, _Broken()) == ""  # 读字段抛错
    _collect(ON, ["她打算先安抚再追问"])
    monkeypatch.setattr(R.scene_digest, "echo_overlap", lambda *_a: 1 / 0)
    assert R.query_suffix(UMO, "") == ""  # 比对抛错也不外抛
    assert R.her_state(UMO, "") == ""


def test_build_state_her_state():
    state = judge_choice.build_state({"umo": UMO, "user_text": "你怎么了",
                                      "her_state": "她" * 300})
    assert 0 < len(state["her_state"]) <= 120
    assert judge_choice.build_state({"user_text": "x"})["her_state"] == ""
    assert judge_choice.build_state({"user_text": "x"})["scene"] == ""


def test_query_unchanged_when_off():
    pipeline = object.__new__(InjectionPipeline)
    pipeline.config = OFF
    query = "本轮用户原话"
    assert pipeline._decorate_query(query, UMO) == query
    pipeline.config = ON
    assert pipeline._decorate_query(query, UMO) == query  # 开关开但无推理内容


def test_query_within_cap_when_on():
    _collect(ON, ["她打算先用撒娇化解，再轻轻追问。"])
    pipeline = object.__new__(InjectionPipeline)
    pipeline.config = ON
    out = pipeline._decorate_query("本轮用户原话", UMO)
    assert out.startswith("本轮用户原话\n")
    assert "撒娇化解" in out
    assert len(out) <= 2000
    long_query = "原" * 1998
    assert len(pipeline._decorate_query(long_query, UMO)) <= 2000


def test_single_turn_ttl():
    _collect(ON, ["她打算先安抚再追问"])
    assert R.query_suffix(UMO, "")
    R.begin_turn(UMO)  # 再过一轮：上一轮已过期，单轮 TTL 清空
    assert R.query_suffix(UMO, "") == ""
    assert R.her_state(UMO, "") == ""
