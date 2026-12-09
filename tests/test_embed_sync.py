# -*- coding: utf-8 -*-
"""embed_sync 桥接单测：真机事实驱动（运行中循环必须安全降级、不建线程）。

回归背景（2026-12-05 真机）：把协程丢进子线程新事件循环会让宿主 provider 的 aiohttp
连接池报 "got Future ... attached to a different loop"，并污染主循环后续 embedding 调用。
因此运行中循环下只允许「close 协程 + 降级 None + 理由 loop_thread_no_embed」，禁止建线程；
async 入口（面板重建）改走 embed_async()/aprecompute_vectors()/rebuild_run() 真取向量。
"""
import asyncio
import threading
import warnings

import core.embed_sync as embed_sync_mod
from core.embed_sync import embed_async, rebuild_run
from core.models import Entry
from core.rebuild import RebuildEngine, _embed_sync
from core.store import LibraryStore


class FakeLogger:
    """捕获降级告警（只关心 reason 文本）。"""

    def __init__(self):
        self.lines = []

    def warning(self, fmt, *args):
        self.lines.append(fmt % args if args else fmt)


class AsyncEmbedder:
    """异步 fake embedder：可注入异常 / 延迟 / 向量。"""

    def __init__(self, vectors=None, error=None, delay=0.0, model_name="fake-embed"):
        self.vectors, self.error = vectors, error
        self.delay, self.model_name = delay, model_name

    async def embed(self, texts):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.vectors if self.vectors is not None else [[1.0, 0.0] for _ in texts]


class SyncEmbedder:
    """同步 fake embedder：直接返回向量，不产生协程。"""

    def embed(self, texts):
        return [[9.0, 9.0] for _ in texts]


def _unawaited(records):
    """筛出 coroutine never awaited 类 RuntimeWarning。"""
    return [str(item.message) for item in records
            if issubclass(item.category, RuntimeWarning) and "never awaited" in str(item.message)]


def _reasons(fake):
    return " ".join(fake.lines)


def test_running_loop_returns_none_without_thread(monkeypatch):
    """运行中循环：返回 None、零 warning、不建线程、协程已 close、理由 loop_thread_no_embed。"""
    fake = FakeLogger()
    monkeypatch.setattr(embed_sync_mod, "logger", fake)
    holder = {}

    class ProbeEmbedder:
        def embed(self, texts):
            async def _inner():
                return [[1.0, 0.0] for _ in texts]
            holder["coro"] = _inner()
            return holder["coro"]

    before = {item.ident for item in threading.enumerate()}
    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")

        async def _case():
            return _embed_sync(ProbeEmbedder(), ["a", "b"])

        result = asyncio.run(_case())
    after = {item.ident for item in threading.enumerate()}
    assert result is None
    assert _unawaited(records) == [], "协程必须 close()，不得产生 never awaited 警告"
    assert after == before, "运行中循环路径禁止创建线程"
    assert holder["coro"].cr_frame is None, "协程应已关闭"
    assert "loop_thread_no_embed" in _reasons(fake), fake.lines


def test_no_running_loop_async_embedder_gets_real_vectors():
    """无运行中循环：asyncio.run 路径拿到真实向量。"""
    assert _embed_sync(AsyncEmbedder(vectors=[[0.25, 0.5]]), ["a"]) == [[0.25, 0.5]]


def test_sync_embedder_returned_as_is():
    """同步 embedder（返回值非 awaitable）原样返回，不进事件循环。"""
    assert _embed_sync(SyncEmbedder(), ["a", "b"]) == [[9.0, 9.0], [9.0, 9.0]]


def test_async_error_returns_none_without_warning(monkeypatch):
    """异步 embedder 抛异常（无循环路径）：返回 None、零 warning、理由可诊断。"""
    fake = FakeLogger()
    monkeypatch.setattr(embed_sync_mod, "logger", fake)
    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")
        result = _embed_sync(AsyncEmbedder(error=RuntimeError("provider 挂了")), ["a"])
    assert result is None
    assert _unawaited(records) == []
    assert "no_running_loop_exec" in _reasons(fake), fake.lines


def test_embed_async_runs_real_provider_in_current_loop(monkeypatch):
    """async 入口在调用方循环里真取向量；异常降级 None 且理由 async_embed_error。"""
    fake = FakeLogger()
    monkeypatch.setattr(embed_sync_mod, "logger", fake)

    async def _case():
        ok = await embed_async(AsyncEmbedder(vectors=[[3.0, 4.0]]), ["a"])
        bad = await embed_async(AsyncEmbedder(error=RuntimeError("坏了")), ["a"])
        return ok, bad

    ok, bad = asyncio.run(_case())
    assert ok == [[3.0, 4.0]] and bad is None
    assert "async_embed_error" in _reasons(fake), fake.lines


def test_rebuild_run_prefetches_real_vectors_into_store():
    """aprecompute_vectors + rebuild_run：异步入口拿到真实向量并落库，重建可复用。"""
    store = LibraryStore(":memory:")
    store.create_chapter("intimate", "章一", chapter_id="intimate-c1")
    store.create_entry(Entry(entry_id="intimate-c1-0001", type_id="intimate",
                             chapter_id="intimate-c1", title="条目", text="正文内容" * 30))
    engine = RebuildEngine(store, embedder=AsyncEmbedder(vectors=[[1.0, 0.0]]))
    result = asyncio.run(rebuild_run(engine, "intimate"))
    assert result["ok"] is True, result
    assert store.get_entry_embeddings("fake-embed"), "真实向量应已落库供同步重建复用"
