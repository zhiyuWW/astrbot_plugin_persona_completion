# -*- coding: utf-8 -*-
"""v69 复审：查询向量缓存的有界性、过期清理与诊断归属；model_key 异常不写缓存。"""
import asyncio
import time
from types import SimpleNamespace

from core.embed_cache import (QUERY_EMBED_CACHE_MAX, QUERY_EMBED_CACHE_SECONDS,
                              query_vector)

VECTOR = [0.1, 0.2, 0.3]


class FakeEmbedder:
    def __init__(self, fail_model=False):
        self.fail_model = fail_model
        self.calls = 0

    def model_key(self):
        if self.fail_model:
            raise RuntimeError("model_key 不可用")
        return "fake-model"

    async def embed(self, texts):
        self.calls += 1
        return [list(VECTOR) for _text in texts]


def engine(embedder=None):
    return SimpleNamespace(embedder=embedder or FakeEmbedder(), config={})


def test_expired_entries_cleared_on_write():
    """写缓存时顺带清理过期项（旧实现过期项永不删除）。"""
    fake = engine()
    stale_key = ("fake-model", "旧查询")
    fake._query_vec_cache = {stale_key: (time.monotonic() - QUERY_EMBED_CACHE_SECONDS - 5, [9.9])}
    value, diag = asyncio.run(query_vector(fake, "新查询"))
    assert value == VECTOR and diag == {"state": "", "cache_hit": False}
    assert stale_key not in fake._query_vec_cache
    assert ("fake-model", "新查询") in fake._query_vec_cache


def test_hard_limit_evicts_oldest():
    """超过硬上限后按最久未使用淘汰，缓存条数封顶 QUERY_EMBED_CACHE_MAX。"""
    fake = engine()
    for index in range(QUERY_EMBED_CACHE_MAX + 5):
        asyncio.run(query_vector(fake, "查询%d" % index))
    cache = fake._query_vec_cache
    assert len(cache) == QUERY_EMBED_CACHE_MAX
    assert ("fake-model", "查询0") not in cache
    assert ("fake-model", "查询%d" % (QUERY_EMBED_CACHE_MAX + 4)) in cache


def test_cache_hit_returns_diagnostics_without_embedding():
    """命中返回 (向量, 诊断)；诊断随调用返回，不写引擎共享属性。"""
    fake = engine()
    first, diag = asyncio.run(query_vector(fake, "同一查询"))
    second, hit = asyncio.run(query_vector(fake, "同一查询"))
    assert first == second == VECTOR
    assert diag == {"state": "", "cache_hit": False}
    assert hit == {"state": "cache_hit", "cache_hit": True}
    assert fake.embedder.calls == 1
    assert not hasattr(fake, "embed_cache_hit") and not hasattr(fake, "vector_state")


def test_model_key_error_skips_cache_but_still_embeds():
    """model_key 抛错：不写缓存、不抛异常，向量照常返回（本条只失去缓存能力）。"""
    fake = engine(FakeEmbedder(fail_model=True))
    value, diag = asyncio.run(query_vector(fake, "查询"))
    assert value == VECTOR and diag["state"] == ""
    assert fake.embedder.calls == 1
    assert getattr(fake, "_query_vec_cache", {}) == {}
