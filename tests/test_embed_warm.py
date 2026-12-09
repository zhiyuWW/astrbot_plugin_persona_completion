# -*- coding: utf-8 -*-
"""v45 向量预热/召回降级/流水线 reason 单测：P0 落库后预热、P1 超时降级、P2 零补算、P3 原因码。"""
from __future__ import annotations

import asyncio
import inspect
import time
from types import SimpleNamespace

import pytest

from core import embed_warm
from core import injection_log as ILOG
from core import panel_tidy
from core.embed_warm import WARM_KEY
from core.models import Entry, JudgeDecision, RecallCandidate, TargetBinding
from core.pipeline import InjectionPipeline
from core.recall import RecallEngine


def run(coro):
    return asyncio.run(coro)


class FakeEmbedder:
    def __init__(self, delay=0.0, fail=False, model="fake-model"):
        self.delay = delay
        self.fail = fail
        self.model = model
        self.calls = []

    @property
    def available(self):
        return True

    def model_key(self):
        return self.model

    async def embed(self, texts):
        self.calls.append(list(texts))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            return None
        return [[float(len(text)), 1.0, 0.5] for text in texts]


def add_entries(store, ids):
    if store.get_chapter("intimate-a0") is None:
        store.create_chapter("intimate", "章一", chapter_id="intimate-a0")
    for entry_id in ids:
        store.create_entry(Entry(entry_id=entry_id, type_id="intimate", chapter_id="intimate-a0",
                                 title="标题" + entry_id, text="正文内容" + entry_id * 2))


def cold_engine(store, embedder, config=None):
    return RecallEngine(store, embedder, config=config or {"retrieval": {"min_vector_score": 0.25}})


CTX = {"umo": "umo://x", "allowed_types": ["intimate"]}


# ---------------------------------------------------------------- P0 预热
def test_warm_fills_all_missing_vectors(store):
    add_entries(store, ["e1", "e2", "e3"])
    assert store.get_entry_embeddings("fake-model") == {}

    async def scenario():
        task = embed_warm.start(store, FakeEmbedder(), {}, reason="test", batch_size=2)
        assert task is not None
        await task

    run(scenario())
    assert set(store.get_entry_embeddings("fake-model")) == {"e1", "e2", "e3"}
    assert embed_warm.pending_ids(store, "fake-model") == []


def test_warm_progress_is_real_done_over_total(store):
    add_entries(store, ["e1", "e2", "e3"])

    async def scenario():
        task = embed_warm.start(store, FakeEmbedder(), {}, reason="test", batch_size=1)
        await task

    run(scenario())
    progress = store.get_kv(WARM_KEY)
    assert progress["running"] is False and progress["done"] == 3 and progress["total"] == 3
    assert progress["missing"] == 0 and "已预热 3/3" in progress["message"]
    assert progress["updated_at"] and progress["started_at"]


def test_start_does_not_block_caller(store):
    add_entries(store, ["e1", "e2"])
    embedder = FakeEmbedder(delay=0.2)

    async def scenario():
        started = time.monotonic()
        task = embed_warm.start(store, embedder, {}, reason="test", batch_size=1)
        elapsed = time.monotonic() - started
        assert task is not None and elapsed < 0.1  # 只计数 + create_task，不做 embed
        await task

    run(scenario())


def test_single_flight_reuses_running_task(store):
    add_entries(store, ["e1"])

    async def scenario():
        first = embed_warm.start(store, FakeEmbedder(delay=0.1), {}, reason="a")
        second = embed_warm.start(store, FakeEmbedder(delay=0.1), {}, reason="b")
        assert first is second
        await first

    run(scenario())


def test_no_embedder_writes_truthful_progress(store):
    add_entries(store, ["e1"])
    assert embed_warm.start(store, None, {}, reason="test") is None
    progress = store.get_kv(WARM_KEY)
    assert progress["running"] is False and progress["error"] == "no_embedder"
    assert "没有可用的 embedding provider" in progress["message"]


def test_already_warm_returns_none(store):
    add_entries(store, ["e1"])

    async def scenario():
        await embed_warm.start(store, FakeEmbedder(), {}, reason="first")
        assert embed_warm.start(store, FakeEmbedder(), {}, reason="second") is None

    run(scenario())
    assert "向量已齐全" in store.get_kv(WARM_KEY)["message"]


def test_embed_failure_records_error_progress(store):
    add_entries(store, ["e1", "e2"])

    async def scenario():
        task = embed_warm.start(store, FakeEmbedder(fail=True), {}, reason="test")
        await task

    run(scenario())
    progress = store.get_kv(WARM_KEY)
    assert progress["running"] is False and progress["done"] == 0
    assert progress["error"] and "embedding" in progress["error"]


def test_start_for_plugin_resumes_from_plugin(store):
    add_entries(store, ["e1"])
    plugin = SimpleNamespace(store=store, config={}, _make_embedder=lambda: FakeEmbedder())

    async def scenario():
        await embed_warm.start_for_plugin(plugin, "startup_resume")

    run(scenario())
    assert set(store.get_entry_embeddings("fake-model")) == {"e1"}
    assert store.get_kv(WARM_KEY)["reason"] == "startup_resume"


# ---------------------------------------------------------------- P1/P2 召回
def test_recall_cold_uses_lexical_without_embed_call(store):
    add_entries(store, ["e1"])
    embedder = FakeEmbedder()
    engine = cold_engine(store, embedder)
    result = run(engine.recall("正文内容", CTX))
    assert [cand.entry_id for cand in result] == ["e1"]
    assert result[0].source == "fts"
    assert embedder.calls == [] and engine.vector_cold is True
    assert engine.vector_state == "cold" and engine.vector_missing == 1


def test_recall_partial_marks_vector_cold(store):
    add_entries(store, ["e1", "e2"])
    store.set_entry_embedding("e1", "fake-model", [1.0, 0.0])
    engine = cold_engine(store, FakeEmbedder())
    result = run(engine.recall("正文内容", CTX))
    assert result and engine.vector_cold is True and engine.vector_state == "partial"
    assert engine.vector_missing == 1 and engine.vector_total == 2
    assert store.get_entry_embeddings("fake-model").keys() == {"e1"}  # 热路径不补算


def test_query_embed_timeout_degrades(store):
    add_entries(store, ["e1"])
    store.set_entry_embedding("e1", "fake-model", [1.0, 0.0])
    engine = cold_engine(store, FakeEmbedder(delay=5),
                         {"retrieval": {"min_vector_score": 0.25,
                                        "query_embed_timeout_seconds": 0.02}})
    started = time.monotonic()
    result = run(engine.recall("正文内容", CTX))
    assert time.monotonic() - started < 1.0
    assert engine.vector_state == "embed_timeout" and result[0].source == "fts"


# ---------------------------------------------------------------- P3 流水线
class FakeStore:
    def __init__(self, binding=None, entries_count=1):
        self.binding, self.entries_count, self.turns = binding, entries_count, []

    def get_target(self, umo):
        return self.binding

    def get_entry(self, entry_id):
        return None

    def stats(self):
        return {"entries": self.entries_count}

    def record_turn(self, record):
        self.turns.append(record)


class FakeRecall:
    def __init__(self, candidates=(), delay=0.0, cold=False, missing=0, total=0):
        self.candidates = list(candidates)
        self.delay, self.calls = delay, []
        self.vector_cold, self.vector_missing, self.vector_total = cold, missing, total

    async def recall(self, query, ctx, limit=8, pool=24):
        self.calls.append(query)
        if self.delay:
            await asyncio.sleep(self.delay)
        return list(self.candidates)


class FakeJudge:
    def __init__(self, decision=None, delay=0.0):
        self.decision, self.delay, self.calls = decision or JudgeDecision(), delay, []

    async def decide(self, candidates, ctx):
        self.calls.append(list(candidates))
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.decision


def cfg(timeout=2.5):
    return {"injection": {"enabled": True, "timeout_seconds": timeout, "require_binding": True,
                          "allow_unknown_kind": True, "allowed_window_kinds": ["private"]},
            "retrieval": {"recall_top_k": 8, "recall_pool": 24},
            "judge": {"enabled": True, "max_chars": 2000, "max_entries": 2}}


def binding(types=("intimate",)):
    return TargetBinding(umo="umo://x", enabled=True, mode="inject", allowed_types=list(types))


def cand(entry_id):
    return RecallCandidate(entry_id=entry_id, score=0.9, source="fts", title="标题" + entry_id,
                           type_id="intimate", chapter_id="intimate-a0")


def event():
    return SimpleNamespace(unified_msg_origin="umo://x", get_message_str=lambda: "你好")


def req():
    return SimpleNamespace(prompt="你好", contexts=[])


def test_timeout_fallback_preserves_candidates_and_types():
    """v69：judge 阶段超时不再整轮作废，用已召回候选按来源分档直选（cand 为 fts 0.9）。"""
    ILOG.reset()
    store = FakeStore(binding())
    decision = JudgeDecision(should_inject=True, selected=["e1"], overall=0.9, reason="ok")
    pipeline = InjectionPipeline(store, FakeRecall([cand("e1")]),
                                 FakeJudge(decision, delay=0.5), cfg(timeout=0.2))
    result = run(pipeline.run(event(), req()))
    assert result.judge is not None and result.judge.selected == ["e1"]
    assert result.degraded is True
    assert "stage_timeout:judge" in result.reason and "judge_timeout_fallback" in result.reason
    turn = store.turns[0]
    assert turn["status"] == "ok" and turn["candidate_ids"] == ["e1"]
    assert ILOG.recent(1)[0]["candidates"] == 1 and ILOG.recent(1)[0]["types"] == 1


def test_empty_library_short_circuits_without_recall():
    ILOG.reset()
    store = FakeStore(binding(), entries_count=0)
    recall = FakeRecall([cand("e1")])
    result = run(InjectionPipeline(store, recall, FakeJudge(), cfg()).run(event(), req()))
    assert result.reason.startswith("empty_library") and recall.calls == []
    assert store.turns[0]["status"] == "skip"
    assert ILOG.recent(1)[0]["reason"] == "empty_library"


def test_no_grant_and_stale_grant_reasons():
    ILOG.reset()
    store = FakeStore(binding(types=()))
    result = run(InjectionPipeline(store, FakeRecall(), FakeJudge(), cfg()).run(event(), req()))
    assert "no_grant" in result.reason and ILOG.recent(1)[0]["reason"] == "no_grant"

    stale_store = FakeStore(binding(types=("旧名",)))
    stale_store.resolve_grant = lambda b: {"type_ids": [], "stale_names": ["旧名"]}
    stale = run(InjectionPipeline(stale_store, FakeRecall(), FakeJudge(), cfg()).run(event(), req()))
    assert "grant_stale_name" in stale.reason and "stale_grant" in stale.reason
    assert ILOG.recent(1)[0]["reason"] == "grant_stale_name"


def test_vector_cold_reason_and_event_code():
    ILOG.reset()
    decision = JudgeDecision(should_inject=False, selected=[], overall=0.0, reason="无关")
    recall = FakeRecall(cold=True, missing=3, total=3)
    result = run(InjectionPipeline(FakeStore(binding()), recall, FakeJudge(decision), cfg()).run(event(), req()))
    assert "vector_cold" in result.reason
    assert ILOG.recent(1)[0]["reason"] == "vector_cold"


def test_adopt_paths_wire_background_warm():
    source = inspect.getsource(panel_tidy)
    assert 'warm(self.plugin, "tidy_adopt")' in source
    assert 'warm(self.plugin, "rebuild_full_adopt")' in source
    assert "_warm_view(self.plugin)" in source  # 诊断页可见真实进度
