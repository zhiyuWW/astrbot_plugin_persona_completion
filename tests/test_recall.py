# -*- coding: utf-8 -*-
"""召回引擎单测：向量召回、bigram 降级、rerank、能力探测、权限过滤。"""
import asyncio
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.models import Entry  # noqa: E402
from core.recall import Embedder, RecallEngine, char_bigrams  # noqa: E402


def run(coro):
    """同步跑协程，免装 pytest-asyncio。"""
    return asyncio.run(coro)


def make_entry(entry_id, text, title="", summary="", type_id="intimate",
               role="body", status="active", updated_at="2026-01-01T00:00:00Z"):
    return Entry(
        entry_id=entry_id, type_id=type_id, chapter_id=type_id + "-ch", title=title or text[:8],
        text=text, summary=summary, role=role, status=status,
        updated_at=updated_at,
    )


class FakeStore:
    """只实现召回用到的 store 契约方法。"""

    def __init__(self, entries, vectors=None):
        self.entries = list(entries)
        self.vectors = dict(vectors or {})
        self.list_calls = 0
        self.set_calls = []
        self.triggers = {}  # trigger_maps() 返回的四层触发词（默认空 = 不加权）

    def trigger_maps(self):
        return self.triggers

    def list_entries(self, type_id=None, chapter_id=None, keyword=None, status="active",
                     limit=None, offset=0):
        self.list_calls += 1
        result = []
        for entry in self.entries:
            if type_id is not None and entry.type_id != type_id:
                continue
            if status is not None and entry.status != status:
                continue
            result.append(entry)
        return result

    def get_entry_embeddings(self, model):
        return dict(self.vectors)

    def set_entry_embedding(self, entry_id, model, vector):
        self.set_calls.append((entry_id, model))
        self.vectors[entry_id] = list(vector)


class FakeEmbedder:
    """按文本函数返回向量；fail=True 时模拟 provider 失败。"""

    def __init__(self, fn=None, fail=False, model="fake-model"):
        self.fn = fn or (lambda text: [1.0, 0.0, 0.0])
        self.fail = fail
        self.model_name = model
        self.calls = []

    @property
    def available(self):
        return True

    def model_key(self):
        return self.model_name

    async def embed(self, texts):
        self.calls.append(list(texts))
        if self.fail:
            return None
        return [self.fn(text) for text in texts]


class FakeReranker:
    def __init__(self, order, scores=None):
        self.order = order
        self.scores = scores or {}
        self.calls = []

    async def rerank(self, query, documents, top_n=None):
        self.calls.append((query, list(documents), top_n))
        return [SimpleNamespace(index=index, relevance_score=self.scores.get(index, 0.9 - 0.1 * pos))
                for pos, index in enumerate(self.order)]


CTX = {"umo": "umo://x", "allowed_types": ["intimate"]}


def test_char_bigrams_chinese():
    assert char_bigrams("我很累") == frozenset({"我很", "很累"})
    assert char_bigrams("") == frozenset()


def test_vector_recall_and_permission_filter():
    entries = [
        make_entry("e1", "今天很累想早点休息", summary="累"),
        make_entry("e2", "旧的对话技巧", status="archived"),
        make_entry("e3", "教材外壳说明", role="shell"),
        make_entry("e5", "语气自然化", type_id="language"),
    ]
    vectors = {"e1": [1.0, 0.0, 0.0], "e2": [1.0, 0.0, 0.0], "e3": [1.0, 0.0, 0.0],
               "e5": [1.0, 0.0, 0.0]}
    embedder = FakeEmbedder(lambda text: [1.0, 0.0, 0.0] if "累" in text else [0.0, 1.0, 0.0])
    engine = RecallEngine(FakeStore(entries, vectors), embedder,
                          config={"retrieval": {"min_vector_score": 0.25}})
    result = run(engine.recall("我很累", CTX, limit=5, pool=10))
    assert [cand.entry_id for cand in result] == ["e1"]
    assert result[0].source == "vector"
    assert result[0].score > 0.99
    assert len(embedder.calls) == 1  # 向量齐全，只嵌入 query


def test_vector_cold_degrades_without_inline_backfill():
    """P2：注入热路径零补算——库内无向量时降级 bigram 召回，不写 entry_vectors。"""
    entries = [make_entry("e1", "今天很累想早点休息"), make_entry("e2", "完全无关的条目")]
    store = FakeStore(entries, {})
    embedder = FakeEmbedder(lambda text: [1.0, 0.0] if "累" in text else [0.0, 1.0])
    engine = RecallEngine(store, embedder, config={"retrieval": {"min_vector_score": 0.25}})
    first = run(engine.recall("我很累", CTX))
    assert [cand.entry_id for cand in first] == ["e1"]
    assert first[0].source == "fts"
    assert store.set_calls == [] and embedder.calls == []  # 纯读，无补算、无查询嵌入
    assert engine.vector_cold is True and engine.vector_state == "cold"
    run(engine.recall("我很累", CTX))


def test_bigram_fallback_recall_and_cache():
    entries = [
        make_entry("e1", "对方说很累的时候，先安抚情绪再推进话题"),
        make_entry("e2", "主动发起邀请的节奏"),
        make_entry("e3", "与主题完全无关的内容"),
    ]
    store = FakeStore(entries, {})
    engine = RecallEngine(store, None, config={"retrieval": {}})
    first = run(engine.recall("他说很累", CTX))
    assert first and first[0].entry_id == "e1"
    assert first[0].source == "fts"
    assert 0.0 < first[0].score <= 1.0
    run(engine.recall("他说很累", CTX))
    assert store.list_calls == 2  # 索引缓存只省索引构建，条目列表每次都要读


def test_rerank_overrides_order():
    entries = [
        make_entry("e1", "很累的时候先安抚情绪"),
        make_entry("e2", "其实很累，但更多在讲别的"),
    ]
    engine = RecallEngine(FakeStore(entries, {}), None, reranker=FakeReranker([1, 0]),
                          config={"retrieval": {"use_rerank": True}})
    result = run(engine.recall("很累", CTX))
    assert [cand.entry_id for cand in result] == ["e2", "e1"]
    assert result[0].source == "rerank"


def test_embedder_capability_detection():
    class BatchProvider:
        async def get_embeddings_batch(self, texts):
            return [[float(len(text)), 1.0] for text in texts]

    class SingleProvider:
        async def get_embedding(self, text):
            return [1.0, 2.0]

    class BrokenProvider:
        async def get_embeddings(self, texts):
            raise RuntimeError("boom")

    assert run(Embedder(BatchProvider(), "m").embed(["a", "bb"])) == [[1.0, 1.0], [2.0, 1.0]]
    assert run(Embedder(SingleProvider(), "m").embed(["a"])) == [[1.0, 2.0]]
    assert run(Embedder(BrokenProvider(), "m").embed(["a"])) is None
    assert run(Embedder(None).embed(["a"])) is None


def test_min_vector_score_filters_weak_hits():
    entries = [make_entry("e1", "今天心情不错")]
    store = FakeStore(entries, {"e1": [0.1, 1.0]})
    embedder = FakeEmbedder(lambda text: [1.0, 0.0])
    engine = RecallEngine(store, embedder, config={"retrieval": {"min_vector_score": 0.25}})
    assert run(engine.recall("我很累", CTX)) == []


def test_no_eligible_entries_returns_empty():
    engine = RecallEngine(FakeStore([], {}), None, config={})
    assert run(engine.recall("随便", CTX)) == []

def test_trigger_boost_raises_lexical_score():
    """召回加权真正接线：同一查询下，条目触发词命中者的词法分数高于未命中者。"""
    entries = [make_entry("e1", "共同内容基础"), make_entry("e2", "共同内容基础")]
    store = FakeStore(entries, {})
    store.triggers = {"entries": {"e1": ["关键词"], "e2": []}}
    engine = RecallEngine(store, None, config={})
    scores = {cand.entry_id: cand.score
              for cand in run(engine.recall("共同内容关键词", CTX, limit=5, pool=10))}
    assert set(scores) == {"e1", "e2"}, scores
    assert scores["e1"] > scores["e2"] > 0, scores


def test_trigger_boost_does_not_widen_window_pool():
    """跨窗口隔离不被加权削弱：未授权种类即便触发词命中（条目/种类两层）也不进候选。"""
    entries = [make_entry("e1", "共同内容基础"),
               make_entry("e5", "共同内容基础", type_id="language")]
    store = FakeStore(entries, {})
    store.triggers = {"entries": {"e5": ["关键词"]}, "types": {"language": ["关键词"]}}
    engine = RecallEngine(store, None, config={})
    ids = [cand.entry_id for cand in run(engine.recall("共同内容关键词", CTX, limit=5, pool=10))]
    assert "e1" in ids and "e5" not in ids, ids
