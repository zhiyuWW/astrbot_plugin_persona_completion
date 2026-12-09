# -*- coding: utf-8 -*-
"""注入流水线单测：门禁、query 组装、权限复核、block 拼接、超时与异常降级。"""
import asyncio
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.constants import (  # noqa: E402
    BLOCK_FOOTER,
    BLOCK_HEADER,
    BLOCK_HINT,
    MARKER,
)
from core.models import Entry, JudgeDecision, RecallCandidate, TargetBinding  # noqa: E402
from core.pipeline import InjectionPipeline  # noqa: E402

UMO = "umo://window-1"


def run(coro):
    return asyncio.run(coro)


def make_entry(entry_id, text, title="标题", type_id="intimate"):
    return Entry(entry_id=entry_id, type_id=type_id, title=title, text=text, chapter_id=type_id + "-ch")


def candidate(entry_id, type_id="intimate", source="vector", score=0.9):
    return RecallCandidate(entry_id=entry_id, score=score, source=source, title="标题" + entry_id,
                           summary="摘要" + entry_id,
                           type_id=type_id, chapter_id=type_id + "-ch")


def make_config(**overrides):
    config = {
        "injection": {"enabled": True, "timeout_seconds": 2.5, "require_binding": True,
                      "allow_unknown_kind": True},
        "retrieval": {"recall_top_k": 8, "recall_pool": 24},
        "judge": {"max_chars": 2000, "max_entries": 2},
    }
    for section, values in overrides.items():
        config.setdefault(section, {}).update(values)
    return config


class FakeStore:
    def __init__(self, binding=None, entries=None):
        self.binding = binding
        self.entries = {entry.entry_id: entry for entry in (entries or [])}
        self.turns = []

    def get_target(self, umo):
        return self.binding

    def get_entry(self, entry_id):
        return self.entries.get(entry_id)

    def record_turn(self, record):
        self.turns.append(record)


class FakeRecall:
    def __init__(self, candidates=None, delay=0.0, error=None):
        self.candidates = list(candidates or [])
        self.delay = delay
        self.error = error
        self.calls = []

    async def recall(self, query, ctx, limit=8, pool=24):
        self.calls.append({"query": query, "ctx": ctx, "limit": limit, "pool": pool})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return list(self.candidates)


class FakeJudge:
    def __init__(self, decision=None):
        self.decision = decision or JudgeDecision()
        self.calls = []

    async def decide(self, candidates, ctx):
        self.calls.append({"candidates": list(candidates), "ctx": ctx})
        return self.decision


def make_event(umo=UMO):
    return SimpleNamespace(unified_msg_origin=umo, get_message_str=lambda: "消息")


def make_req(prompt="他说今天有点累", contexts=None):
    return SimpleNamespace(prompt=prompt, contexts=list(contexts or []))


def binding(mode="inject", allowed_types=None):
    return TargetBinding(umo=UMO, enabled=True, mode=mode,
                         allowed_types=list(allowed_types if allowed_types is not None else ["intimate"]))


def decision(selected, should_inject=True, degraded=False, reason="ok"):
    return JudgeDecision(should_inject=should_inject, selected=list(selected),
                         confidences={eid: 0.9 for eid in selected}, overall=0.9,
                         reason=reason, degraded=degraded, provider="fake")


def test_inject_ok_builds_block_and_logs():
    entries = [make_entry("e1", "先安抚情绪，再推进话题。"), make_entry("e2", "语气放软一点。")]
    store = FakeStore(binding("inject"), entries)
    recall = FakeRecall([candidate("e1"), candidate("e2")])
    judge = FakeJudge(decision(["e1", "e2"]))
    pipeline = InjectionPipeline(store, recall, judge, make_config())
    result = run(pipeline.run(make_event(), make_req()))
    assert result.injected == ["e1", "e2"]
    assert result.recall_source == "vector"
    assert result.degraded is False
    assert MARKER in result.block and BLOCK_HEADER in result.block
    assert BLOCK_FOOTER in result.block and BLOCK_HINT in result.block
    assert "先安抚情绪" in result.block and "语气放软" in result.block
    assert result.block.startswith("\n" + MARKER)
    assert store.turns and store.turns[0]["status"] == "ok"
    assert store.turns[0]["injected"] == ["e1", "e2"]
    assert recall.calls[0]["ctx"]["allowed_types"] == ["intimate"]


def test_missing_binding_skips_recall():
    store = FakeStore(None, [])
    recall = FakeRecall([candidate("e1")])
    pipeline = InjectionPipeline(store, recall, FakeJudge(decision(["e1"])), make_config())
    result = run(pipeline.run(make_event(), make_req()))
    assert result.injected == [] and result.block == ""
    assert result.reason.startswith("skip")
    assert recall.calls == []
    assert store.turns[0]["status"] == "skip"


def test_mode_off_and_disabled_skip():
    store = FakeStore(binding("off"), [])
    pipeline = InjectionPipeline(store, FakeRecall([]), FakeJudge(), make_config())
    assert run(pipeline.run(make_event(), make_req())).reason.startswith("skip")
    store.binding = binding("inject")
    store.binding.enabled = False
    assert run(pipeline.run(make_event(), make_req())).reason.startswith("skip")


def test_legacy_recall_only_normalizes_to_off_and_never_injects():
    """历史 mode=recall_only 读时归一为 off（fail-closed）：门禁直接 skip，零召回零注入。"""
    store = FakeStore(binding("recall_only"), [make_entry("e1", "正文")])
    recall, judge = FakeRecall([candidate("e1")]), FakeJudge(decision(["e1"]))
    pipeline = InjectionPipeline(store, recall, judge, make_config())
    result = run(pipeline.run(make_event(), make_req()))
    assert result.injected == [] and result.block == ""
    assert result.reason.startswith("skip") and "off" in result.reason
    assert recall.calls == [] and judge.calls == []  # 归一 off 后连召回/裁决都不跑
    assert store.turns[0]["status"] == "skip" and "recall_only" not in str(store.turns[0])


def test_permission_filter_applied():
    entries = [make_entry("e1", "亲密内容", type_id="intimate"),
               make_entry("e2", "语言内容", type_id="language")]
    store = FakeStore(binding("inject", allowed_types=["language"]), entries)
    judge = FakeJudge(decision(["e1", "e2"]))
    pipeline = InjectionPipeline(store, FakeRecall([candidate("e1", "intimate", 3),
                                                    candidate("e2", "language", 0)]), judge,
                                 make_config())
    result = run(pipeline.run(make_event(), make_req()))
    assert result.injected == ["e2"]


def test_block_respects_max_chars():
    entries = [make_entry("e1", "长文本" * 200), make_entry("e2", "第二段" * 100)]
    store = FakeStore(binding("inject"), entries)
    judge = FakeJudge(decision(["e1", "e2"]))
    pipeline = InjectionPipeline(store, FakeRecall([candidate("e1"), candidate("e2")]), judge,
                                 make_config(judge={"max_chars": 260}))
    result = run(pipeline.run(make_event(), make_req()))
    assert len(result.block) <= 260
    assert result.block.endswith(BLOCK_FOOTER)
    assert result.injected  # 至少仍有一条


def test_timeout_degrades_without_raise():
    store = FakeStore(binding("inject"), [make_entry("e1", "正文")])
    recall = FakeRecall([candidate("e1")], delay=0.3)
    pipeline = InjectionPipeline(store, recall, FakeJudge(decision(["e1"])),
                                 make_config(injection={"timeout_seconds": 0.05}))
    result = run(pipeline.run(make_event(), make_req()))
    assert result.degraded is True
    assert "超时" in result.reason
    assert result.injected == [] and result.block == ""
    assert store.turns[0]["status"] == "timeout"


def test_recall_exception_degrades():
    store = FakeStore(binding("inject"), [])
    pipeline = InjectionPipeline(store, FakeRecall(error=RuntimeError("db down")), FakeJudge(),
                                 make_config())
    result = run(pipeline.run(make_event(), make_req()))
    assert result.degraded is True
    assert "异常" in result.reason
    assert store.turns[0]["status"] == "error"


def test_judge_degraded_propagates():
    store = FakeStore(binding("inject"), [make_entry("e1", "正文")])
    pipeline = InjectionPipeline(store, FakeRecall([candidate("e1")]),
                                 FakeJudge(decision(["e1"], degraded=True)), make_config())
    result = run(pipeline.run(make_event(), make_req()))
    assert result.degraded is True
    assert result.injected == ["e1"]


def test_query_assembly_uses_recent_context_tails():
    contexts = [
        {"role": "user", "content": "第0轮不用的历史" + "甲" * 50},
        {"role": "assistant", "content": "第1轮" + "乙" * 50},
        {"role": "user", "content": "第2轮" + "丙" * 50},
        {"role": "assistant", "content": "第3轮" + "丁" * 50},
        {"role": "user", "content": "第4轮" + "戊" * 50},
    ]
    recall = FakeRecall([])
    pipeline = InjectionPipeline(FakeStore(binding("inject"), []), recall, FakeJudge(), make_config())
    run(pipeline.run(make_event(), make_req(prompt="本轮用户原话", contexts=contexts)))
    query = recall.calls[0]["query"]
    assert query.startswith("本轮用户原话")
    assert "戊" * 10 in query and "丙" * 10 in query
    assert "甲" * 10 not in query
    assert len(query) <= 2000
    assert recall.calls[0]["ctx"]["user_text"] == "本轮用户原话"


def _kind_resolver(kind):
    return lambda umo: {"umo": umo, "kind": kind}


def test_judge_disabled_skips_before_recall():
    store = FakeStore(binding("inject"), [make_entry("e1", "正文")])
    recall, judge = FakeRecall([candidate("e1")]), FakeJudge(decision(["e1"]))
    pipeline = InjectionPipeline(store, recall, judge, make_config(judge={"enabled": False}))
    result = run(pipeline.run(make_event(), make_req()))
    assert recall.calls == [] and judge.calls == []
    assert result.reason == "judge_disabled"
    assert result.injected == [] and result.block == ""
    assert store.turns[0]["status"] == "skip"


def test_group_window_blocked_by_default():
    store = FakeStore(binding("inject"), [make_entry("e1", "正文")])
    recall, judge = FakeRecall([candidate("e1")]), FakeJudge(decision(["e1"]))
    pipeline = InjectionPipeline(store, recall, judge, make_config(),
                                 window_resolver=_kind_resolver("group"))
    result = run(pipeline.run(make_event(), make_req()))
    assert result.reason == "window_kind_blocked"
    assert recall.calls == [] and judge.calls == []
    assert store.turns[0]["kind"] == "group" and store.turns[0]["status"] == "skip"


def test_private_window_allowed():
    store = FakeStore(binding("inject"), [make_entry("e1", "正文")])
    recall, judge = FakeRecall([candidate("e1")]), FakeJudge(decision(["e1"]))
    pipeline = InjectionPipeline(store, recall, judge, make_config(),
                                 window_resolver=_kind_resolver("private"))
    result = run(pipeline.run(make_event(), make_req()))
    assert result.injected == ["e1"]
    assert judge.calls[0]["ctx"]["kind"] == "private"
    assert store.turns[0]["kind"] == "private"


def test_allowed_window_kinds_config_accepts_group():
    config = make_config(injection={"allowed_window_kinds": ["private", "group"]})
    store = FakeStore(binding("inject"), [make_entry("e1", "正文")])
    recall, judge = FakeRecall([candidate("e1")]), FakeJudge(decision(["e1"]))
    pipeline = InjectionPipeline(store, recall, judge, config,
                                 window_resolver=_kind_resolver("group"))
    result = run(pipeline.run(make_event(), make_req()))
    assert result.injected == ["e1"]
    assert judge.calls[0]["ctx"]["kind"] == "group"


def test_allowed_window_kinds_accepts_comma_string():
    config = make_config(injection={"allowed_window_kinds": " private , group "})
    store = FakeStore(binding("inject"), [make_entry("e1", "正文")])
    pipeline = InjectionPipeline(store, FakeRecall([candidate("e1")]),
                                 FakeJudge(decision(["e1"])), config,
                                 window_resolver=_kind_resolver("group"))
    assert run(pipeline.run(make_event(), make_req())).injected == ["e1"]


def test_window_resolver_none_blocks_by_default():
    store = FakeStore(binding("inject"), [make_entry("e1", "正文")])
    recall, judge = FakeRecall([candidate("e1")]), FakeJudge(decision(["e1"]))
    config = make_config(injection={"allow_unknown_kind": False})
    pipeline = InjectionPipeline(store, recall, judge, config)  # 未传 resolver
    result = run(pipeline.run(make_event(), make_req()))
    assert result.injected == [] and result.block == ""  # kind 未知默认阻断（fail-closed）
    assert result.reason == "window_kind_unknown"
    assert recall.calls == [] and judge.calls == []
    assert store.turns[0]["reason"] == "window_kind_unknown"

def test_unbound_window_defaults_to_no_injection():
    """默认零注入回归：新窗口没有 binding 时 mode 语义为 off，流水线返回 skip。"""
    assert TargetBinding().mode == "off"
    store = FakeStore(None, [])
    pipeline = InjectionPipeline(store, FakeRecall([]), FakeJudge(), make_config())
    result = run(pipeline.run(make_event("webchat:new-window"), make_req()))
    assert result.injected == [] and result.block == ""
    assert result.reason.startswith("skip")
