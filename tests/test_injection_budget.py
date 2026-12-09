# -*- coding: utf-8 -*-
"""v48 注入预算单测：慢向量、阶段超预算、重排熔断与 stages= 日志。

真因背景：宿主重排序 provider 背后的 llama-server 空闲被卸载，首个 rerank 请求要等
冷启动（实测 2.24s 起），旧实现无上限 await，整个 recall 被外层 2.5s 墙钟砍掉。
"""
import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import injection_log  # noqa: E402
from core.injection_budget import StageBudget  # noqa: E402
from core.judge import JudgeEngine  # noqa: E402
from core.models import RecallCandidate  # noqa: E402
from core.pipeline import InjectionPipeline  # noqa: E402
from core.recall import RecallEngine  # noqa: E402

QUERY = "身体接触推进 轻柔 节奏"


def make_entry(entry_id, text, type_id="language"):
    return SimpleNamespace(entry_id=entry_id, title=text[:8], summary=text, text=text,
                           type_id=type_id, chapter_id="c1", section_id="s1",
                           status="active", role="body", updated_at="")


class FakeStore:
    def __init__(self, entries):
        self.entries = list(entries)
        self.turns = []
        self.binding = SimpleNamespace(enabled=True, mode="inject", allowed_types=["language"])

    def list_entries(self, type_id=None, status=None): return list(self.entries)
    def list_types(self): return []
    def list_chapters(self): return []
    def list_sections(self): return []
    def trigger_maps(self): return {}
    def get_entry_embeddings(self, model): return dict(self.vectors) if hasattr(self, "vectors") else {}
    def get_entry(self, entry_id): return self.entries[int(str(entry_id)[1:])]
    def resolve_grant(self, binding): return {"type_ids": list(self.binding.allowed_types)}
    def get_target(self, umo): return self.binding
    def stats(self): return {"entries": len(self.entries)}
    def record_turn(self, record): self.turns.append(record)


class FakeEmbedder:
    def __init__(self, delay):
        self.delay, self.available, self.calls = delay, True, 0

    def model_key(self): return "default"

    async def embed(self, texts):
        self.calls += 1
        await asyncio.sleep(self.delay)
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]


class SlowRecall:
    """阶段超预算用的假召回：睡很久，但已把中途候选挂在实例上。"""
    vector_cold = False
    vector_state = "embed_timeout"
    rerank_state = ""
    vector_missing = vector_total = 0

    def __init__(self, delay):
        self.delay = delay
        self.partial_candidates = [RecallCandidate(entry_id="e0", score=0.9, source="fts",
                                                   title="t", summary="s")]

    async def recall(self, query, ctx, limit=8, pool=24):
        await asyncio.sleep(self.delay)
        return []


class FixedRecall:
    """固定候选的假召回：用于验证 judge 阶段超时后仍能按候选直选。"""

    vector_cold = False
    vector_state = ""
    rerank_state = ""
    vector_missing = vector_total = 0

    def __init__(self, candidates):
        self._candidates = list(candidates)
        self.partial_candidates = []

    async def recall(self, query, ctx, limit=8, pool=24):
        return list(self._candidates)


class SlowJudge:
    def __init__(self, delay): self.delay = delay

    async def decide(self, candidates, ctx):
        await asyncio.sleep(self.delay)
        return None


class SlowReranker:
    def __init__(self, delay): self.delay = delay

    async def rerank(self, query, documents, top_n=None):
        await asyncio.sleep(self.delay)
        return []


def make_config(**over):
    config = {
        "injection": {"enabled": True, "timeout_seconds": 1.5, "require_binding": True,
                      "allowed_window_kinds": ["private"], "log_turns": True,
                      "allow_unknown_kind": False},
        "retrieval": {"query_embed_timeout_seconds": 0.05, "recall_top_k": 4, "recall_pool": 8,
                      "use_rerank": False, "min_vector_score": 0.25,
                      "rerank_timeout_seconds": 0.05, "rerank_cooldown_seconds": 60},
        "judge": {"enabled": True},
    }
    for key, value in over.items():
        section, name = key.split(".")
        config[section][name] = value
    return config


def make_pipeline(store, recall, judge, config):
    return InjectionPipeline(store, recall, judge, config,
                             window_resolver=lambda umo: {"umo": umo, "kind": "private"})


def make_event_req():
    return SimpleNamespace(umo="webchat:FriendMessage:10001", unified_msg_origin="x"), \
        SimpleNamespace(prompt=QUERY, contexts=[])


def run_one(pipeline):
    event, req = make_event_req()
    started = time.monotonic()
    result = asyncio.run(pipeline.run(event, req))
    return result, time.monotonic() - started


def test_slow_query_embed_falls_back_to_bm25_within_budget():
    injection_log.reset()
    entries = [make_entry("e0", "身体接触推进要轻柔，节奏放慢"), make_entry("e1", "语气自然，别用力")]
    store = FakeStore(entries)
    store.vectors = {"e0": [1.0, 0.0, 0.0, 0.0], "e1": [0.9, 0.4, 0.0, 0.0]}  # 向量已预热
    config = make_config()
    recall = RecallEngine(store, FakeEmbedder(1.0), config=config)
    result, elapsed = run_one(make_pipeline(store, recall, JudgeEngine(None, config), config))
    assert elapsed < 1.5, "慢向量必须在总预算内返回：%.3fs" % elapsed
    assert "vector_slow" in result.reason
    assert "机械整理" not in result.reason
    assert result.stages.startswith("window:") and ",recall:" in result.stages
    assert injection_log.recent()[-1]["reason"] == "vector_slow"
    assert "recall:" in injection_log.recent()[-1]["stages"]


def test_recall_stage_timeout_uses_partial_candidates():
    injection_log.reset()
    store = FakeStore([make_entry("e0", "身体接触推进")])
    config = make_config(**{"injection.recall_timeout_seconds": 0.1})
    pipeline = make_pipeline(store, SlowRecall(1.0), JudgeEngine(None, config), config)
    result, elapsed = run_one(pipeline)
    assert elapsed < 1.5
    assert "stage_timeout:recall" in result.reason
    assert result.stage in ("recall", "judge")
    assert [c.entry_id for c in pipeline._partial["candidates"]] == ["e0"]
    assert "stage_timeout:recall" in injection_log.recent()[-1]["reason"]


def test_judge_stage_timeout_falls_back_to_topk():
    """v69：judge 超时不再整轮作废，用已召回候选按来源分档直选 top-k（不增请求）。"""
    injection_log.reset()
    entries = [make_entry("e0", "身体接触推进要轻柔，节奏放慢"),
               make_entry("e1", "语气自然，别用力")]
    store = FakeStore(entries)
    config = make_config(**{"injection.judge_timeout_seconds": 0.1})
    cands = [RecallCandidate(entry_id="e0", score=0.9, source="layer", title="t0",
                             summary="s0", type_id="language", chapter_id="c1"),
             RecallCandidate(entry_id="e1", score=0.8, source="layer", title="t1",
                             summary="s1", type_id="language", chapter_id="c1")]
    for item in cands:  # v69 复审：layer 直选另需节/条目级命中
        item.layer_scores = {"type_score": 0.2, "chapter_score": 0.0,
                             "section_score": 0.0, "entry_score": 0.9}
    pipeline = make_pipeline(store, FixedRecall(cands), SlowJudge(1.0), config)
    result, elapsed = run_one(pipeline)
    assert elapsed < 1.5
    assert "stage_timeout:judge" in result.reason
    assert "judge_timeout_fallback" in result.reason
    assert result.injected == ["e0", "e1"]
    assert pipeline._partial["candidates"], "裁决超时也必须保留已召回候选"


def test_judge_budget_key_clamps_and_sums_within_margin():
    """A：judge 预算默认 1.2（v78）/ 钳制 0.3~1.2；各阶段上限之和 ≤ 总超时 × 0.9。"""
    assert StageBudget(10.0, None).bounds["judge"] == 1.2
    assert StageBudget(10.0, {"injection": {"judge_timeout_seconds": 99}}).bounds["judge"] == 1.2
    assert StageBudget(10.0, {"injection": {"judge_timeout_seconds": -5}}).bounds["judge"] == 0.3
    budget = StageBudget(2.5, None)
    assert budget.clamped is True and "budget_clamped" in budget.diagnostics
    assert sum(budget.bounds.values()) <= 2.5 * 0.9 + 1e-6
    cap = budget.cap_for("judge", reserve=budget.bounds["render"])
    assert 0.3 <= cap <= 1.2, "judge 动态预算必须落在 [0.3, 1.2]：%.3f" % cap


def test_judge_bound_keeps_full_cap_by_taking_recall_slack():
    """v72/v78：总超时 2.5s 时 judge 上限用满 1.2s（缺口从召回的额度里挪），总和不变。"""
    budget = StageBudget(2.5, None)
    print("total=2.5s bounds=%s" % dict(budget.bounds))
    assert budget.bounds["judge"] == 1.2, budget.bounds
    assert budget.diagnostics.get("budget_priority") == "judge", budget.diagnostics
    assert abs(sum(budget.bounds.values()) - 2.5 * 0.9) < 1e-6
    assert budget.bounds["recall"] < 1.6 * (2.25 / 3.35), "召回让出缺口后应低于等比例额度"
    # 小总预算下退回等比例缩放：不牺牲召回去抬裁决
    assert StageBudget(1.5, None).bounds["judge"] < 1.2


def test_v78_calibration_defaults_single_shard():
    """v78：recall_pool=16（1 个判官分片）/ entry_threshold=0.45 / judge_timeout=1.2，三处默认一致。"""
    with open(os.path.join(ROOT, "_conf_schema.json"), encoding="utf-8") as handle:
        schema = json.load(handle)
    assert schema["retrieval"]["items"]["recall_pool"]["default"] == 16
    assert schema["judge"]["items"]["entry_threshold"]["default"] == 0.45
    judge_timeout = schema["injection"]["items"]["judge_timeout_seconds"]
    assert (judge_timeout["default"], judge_timeout["max"]) == (1.2, 1.2)
    assert StageBudget(10.0, None).bounds["judge"] == 1.2


def test_budget_bounds_stay_positive_within_total():
    """边界：总预算 2.5→0.1s 时 bounds 和仍 ≤ 总超时，且每个 bound > 0（无 0 预算阶段）。

    复审口径（方案 a）：judge 下限 0.3 仅在剩余墙钟允许时成立；总预算不足时按比例缩放，
    但每个阶段都必须保留非零预算，不能被压成 0 而永久 skipped。
    """
    for total in (2.5, 1.5, 0.8, 0.4, 0.1):
        budget = StageBudget(total, None)
        bounds = dict(budget.bounds)
        print("total=%.1fs bounds=%s sum=%.4f" % (total, bounds, sum(bounds.values())))
        assert bounds["grant"] == 0.0, "grant 走 time_sync 记账，不设墙钟上限（设计值）"
        bounded = {stage: value for stage, value in bounds.items() if stage != "grant"}
        assert all(value > 0 for value in bounded.values()), "阶段预算不得为 0：%s" % bounds
        assert sum(bounds.values()) <= total + 1e-6, "bounds 之和不得超过总超时：%s" % bounds
    fresh = StageBudget(10.0, None)
    assert fresh.cap_for("judge", reserve=fresh.bounds["render"]) == 1.2
    roomy = StageBudget(2.5, None)
    assert roomy.cap_for("judge", reserve=roomy.bounds["render"]) >= 0.3
    tiny = StageBudget(0.1, None)
    assert tiny.cap_for("judge", reserve=tiny.bounds["render"]) > 0


def test_query_embedding_cached_within_ttl():
    """A3：同一 query 45s 内复用查询向量，不重复发 embedding 请求。"""
    store = FakeStore([make_entry("e0", "身体接触推进要轻柔，节奏放慢"),
                       make_entry("e1", "语气自然，别用力")])
    store.vectors = {"e0": [1.0, 0.0, 0.0, 0.0], "e1": [0.9, 0.4, 0.0, 0.0]}
    embedder = FakeEmbedder(0.0)
    recall = RecallEngine(store, embedder, config=make_config())
    ctx = {"allowed_types": ["language"]}
    assert asyncio.run(recall.recall(QUERY, ctx, limit=4, pool=8))
    assert asyncio.run(recall.recall(QUERY, ctx, limit=4, pool=8))
    assert embedder.calls == 1 and recall.embed_cache_hit is True
    asyncio.run(recall.recall("另一个完全不同的查询词", ctx, limit=4, pool=8))
    assert embedder.calls == 2


def test_recall_source_is_multi_label():
    """D：来源不再被单值优先掩盖，多标签按固定顺序去重。"""
    from core.judge_fallback import recall_source
    cands = [RecallCandidate(entry_id="a", score=0.9, source="layer"),
             RecallCandidate(entry_id="b", score=0.9, source="vector"),
             RecallCandidate(entry_id="c", score=0.9, source="fts"),
             RecallCandidate(entry_id="d", score=0.9, source="layer")]
    assert recall_source(cands) == "layer+vector+fts"
    assert recall_source([]) == "none"


def test_rerank_timeout_is_bounded_and_cools_down():
    store = FakeStore([make_entry("e0", "身体接触推进要轻柔，节奏放慢"),
                       make_entry("e1", "语气自然，别用力")])
    store.vectors = {"e0": [1.0, 0.0, 0.0, 0.0], "e1": [0.9, 0.4, 0.0, 0.0]}
    config = make_config(**{"retrieval.use_rerank": True})
    recall = RecallEngine(store, FakeEmbedder(0.0), reranker=SlowReranker(1.0), config=config)
    ctx = {"allowed_types": ["language"]}
    started = time.monotonic()
    candidates = asyncio.run(recall.recall(QUERY, ctx, limit=4, pool=8))
    elapsed = time.monotonic() - started
    assert candidates and elapsed < 0.5, "重排超时不能拖垮召回：%.3fs" % elapsed
    assert recall.rerank_state == "timeout"
    started = time.monotonic()
    asyncio.run(recall.recall(QUERY, ctx, limit=4, pool=8))
    assert time.monotonic() - started < 0.2, "熔断期内不得再次等重排"
    assert recall.rerank_state == "cooldown"


def test_stage_budget_slices_and_formats():
    budget = StageBudget(1.0, make_config())
    assert budget.cap_for("recall", reserve=0.7) <= 0.31
    budget.timings["window"] = 12.0
    budget.timeouts.append("recall")
    assert budget.stages_text() == "window:12,grant:-,recall:-,judge:-,render:-"
    assert budget.culprit() == "recall"
    assert "stage_timeout:recall" in budget.stage_note()
