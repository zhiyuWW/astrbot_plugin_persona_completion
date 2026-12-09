# -*- coding: utf-8 -*-
"""注入判定可见性：注入/不注入都留事件与 INFO 行，原因码正确，环形缓冲 50，窗口不串。"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

from core import injection_log as L
from core.models import RecallCandidate
from core.pipeline import InjectionPipeline

TEXT = "亲密互动时我要先确认对方状态。语气自然一点。不要夸张。"
CFG = {
    "injection": {"enabled": True, "timeout_seconds": 2.5, "require_binding": True,
                  "allow_unknown_kind": True, "log_turns": True},
    "retrieval": {"recall_top_k": 8, "recall_pool": 24},
    "judge": {"max_chars": 2000, "max_entries": 2, "enabled": True},
}


class FakeStore:
    def __init__(self, binding, entry=True):
        self.binding = binding
        self.entry = entry
        self.turns = []

    def get_target(self, umo):
        return self.binding

    def get_entry(self, entry_id):
        if not self.entry:
            return None
        return SimpleNamespace(entry_id=entry_id, title="标题" + entry_id, text=TEXT)

    def record_turn(self, record):
        self.turns.append(record)


class FakeRecall:
    def __init__(self, candidates):
        self.candidates = candidates

    async def recall(self, query, ctx, limit=8, pool=24):
        return list(self.candidates)


class FakeJudge:
    def __init__(self, selected, relevant=True, overall=0.9):
        self.selected = list(selected)
        self.relevant = relevant
        self.overall = overall

    async def decide(self, candidates, ctx):
        return SimpleNamespace(selected=self.selected, should_inject=self.relevant,
                               overall=self.overall, degraded=False,
                               reason="相关" if self.relevant else "无关", confidences={})


def cand(entry_id, type_id="intimate"):
    return RecallCandidate(entry_id=entry_id, score=0.9, source="vector", title="标题",
                           summary="", type_id=type_id, chapter_id="intimate-a0")


def binding(umo, types=("intimate",), enabled=True, mode="inject"):
    return SimpleNamespace(umo=umo, enabled=enabled, mode=mode,
                           allowed_types=list(types), note="")


def _pipeline(store, candidates, selected, relevant=True):
    return InjectionPipeline(store, FakeRecall(candidates),
                             FakeJudge(selected, relevant), dict(CFG))


def _req():
    return SimpleNamespace(prompt="你好", contexts=[])


def _event(umo):
    return SimpleNamespace(unified_msg_origin=umo, get_message_str=lambda: "你好")


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _run(pipeline, umo):
    return asyncio.run(pipeline.run(_event(umo), _req()))


def test_injected_branch_records_event_and_info_line():
    L.reset()
    store = FakeStore(binding("private:a:1"))
    handler = _Collect()
    L._logger.addHandler(handler)
    try:
        result = _run(_pipeline(store, [cand("e1")], ["e1"]), "private:a:1")
    finally:
        L._logger.removeHandler(handler)
    assert result.injected == ["e1"]
    event = L.recent()[-1]
    assert event["injected"] is True and event["reason"] == "injected"
    assert event["entries"] == 1 and event["chars"] > 0
    assert event["window"] == "private:a:1" and event["types"] == 1
    assert event["cot"] is True and event["cot_steps"] >= 1
    line = [item for item in handler.lines if item.startswith("[persona_completion]")][-1]
    assert "inject=1" in line and "reason=injected" in line and "injected=1" in line
    assert "chars=" in line and "candidates=1" in line and "ms=" in line


def test_no_grant_branch_reason_and_log():
    L.reset()
    handler = _Collect()
    L._logger.addHandler(handler)
    try:
        result = _run(_pipeline(FakeStore(None), [], []), "private:a:2")
    finally:
        L._logger.removeHandler(handler)
    assert result.injected == []
    event = L.recent()[-1]
    assert event["injected"] is False and event["reason"] == "no_grant"
    assert any("inject=0 reason=no_grant" in item for item in handler.lines)


def test_judged_irrelevant_branch_reason_and_log():
    L.reset()
    handler = _Collect()
    L._logger.addHandler(handler)
    try:
        result = _run(_pipeline(FakeStore(binding("private:a:3")), [cand("e1")], [], False),
                      "private:a:3")
    finally:
        L._logger.removeHandler(handler)
    assert result.injected == []
    assert L.recent()[-1]["reason"] == "judged_irrelevant"
    assert any("inject=0 reason=judged_irrelevant" in item for item in handler.lines)


def test_no_hit_branch_reason():
    L.reset()
    _run(_pipeline(FakeStore(binding("private:a:4")), [], []), "private:a:4")
    assert L.recent()[-1]["reason"] == "no_hit"


def test_windows_do_not_mix_and_buffer_caps_at_50():
    L.reset()
    store_a = FakeStore(binding("private:a:5"))
    _run(_pipeline(store_a, [cand("e1")], ["e1"]), "private:a:5")
    _run(_pipeline(FakeStore(binding("private:b:5")), [cand("e2")], []), "private:b:5")
    events = L.recent()
    assert [item["window"] for item in events[-2:]] == ["private:a:5", "private:b:5"]
    for index in range(60):
        result = SimpleNamespace(injected=[], block="", reason="", latency_ms=1,
                                 judge=SimpleNamespace(selected=[], should_inject=False,
                                                       overall=0.0))
        L.record_decision("win-%02d" % index, [], result, "skip")
    capped = L.recent()
    assert len(capped) == 50
    assert capped[-1]["window"] == "win-59" and capped[0]["window"] == "win-10"

def test_legacy_recall_only_binding_maps_to_existing_reason_code():
    """历史 recall_only 归一 off ⇒ 走 skip 门禁，原因码是既有 no_grant，模块不再产出 recall_only。"""
    import inspect
    L.reset()
    result = _run(_pipeline(FakeStore(binding("private:a:6", mode="recall_only")), [cand("e1")],
                            ["e1"]), "private:a:6")
    assert result.injected == [] and result.block == ""
    assert L.recent()[-1]["reason"] == "no_grant"
    assert "recall_only" not in inspect.getsource(L._reason_code)
