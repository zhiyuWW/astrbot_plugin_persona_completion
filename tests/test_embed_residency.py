# -*- coding: utf-8 -*-
"""v47：向量预热与生活插件「模型驻留」的联动兼容。

覆盖：只读探测驻留切换窗口 / 窗口内让出并暂停 / 失败指数退避重试 /
连续失败暂停并写 kv embed_warm_paused / 每批刷新 provider（模型不同不混写）。
"""
from __future__ import annotations

import asyncio
import sys
import types

from core import embed_residency, embed_warm
from core.embed_warm import PAUSED_KEY, WARM_KEY
from core.models import Entry

CONTRACT_NAME = "astrbot_plugin_better_life.runtime.contracts.model_residency"


class FakeEmbedder:
    """最小 embedding provider：可按次数失败，记录调用次数。"""

    def __init__(self, model="fake-model", fail_times=0):
        self.model = model
        self.fail_times = fail_times
        self.calls = 0

    @property
    def available(self):
        return True

    def model_key(self):
        return self.model

    async def embed(self, texts):
        self.calls += 1
        if self.calls <= self.fail_times:
            return None
        return [[float(len(t)), 1.0, 0.5] for t in texts]


def add_entries(store, ids):
    if store.get_chapter("intimate-a0") is None:
        store.create_chapter("intimate", "章一", chapter_id="intimate-a0")
    for entry_id in ids:
        store.create_entry(Entry(entry_id=entry_id, type_id="intimate", chapter_id="intimate-a0",
                                 title="标题" + entry_id, text="正文内容" + entry_id * 2))


def install_contract(monkeypatch, state, active=0):
    """往 sys.modules 塞一个假契约模块（不 import 对方代码）。"""
    mod = types.ModuleType(CONTRACT_NAME)
    mod.available = lambda: True
    mod.snapshot = lambda: [{"name": "ollama-embed", "state": state, "active": active,
                             "ttl": 300, "kind": "owned", "models": []}]
    monkeypatch.setitem(sys.modules, CONTRACT_NAME, mod)
    return mod


def test_probe_reads_residency_state(monkeypatch):
    install_contract(monkeypatch, "unloading")
    assert embed_residency.find_contract() is not None
    assert embed_residency.switching() is True
    assert "卸载" in embed_residency.pause_reason()
    install_contract(monkeypatch, "ready")
    assert embed_residency.switching() is False
    assert embed_residency.pause_reason() == ""


def test_probe_missing_contract_degrades_silently():
    assert embed_residency.snapshot() == []
    assert embed_residency.switching() is False
    assert embed_residency.pause_reason() == ""


def test_warm_pauses_in_residency_switch_window(store, monkeypatch):
    add_entries(store, ["e1"])
    install_contract(monkeypatch, "starting")
    monkeypatch.setattr(embed_warm, "SWITCH_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(embed_warm, "SWITCH_POLL_SECONDS", 0.05)
    embedder = FakeEmbedder()

    async def scenario():
        task = embed_warm.start(store, embedder, {}, reason="test")
        await asyncio.wait_for(task, timeout=3.0)

    asyncio.run(scenario())
    paused = store.get_kv(PAUSED_KEY)
    assert paused["paused"] is True and "模型驻留" in paused["reason"]
    assert embedder.calls == 0                      # 切换窗口内不硬打 provider
    progress = store.get_kv(WARM_KEY)
    assert progress["running"] is False and progress["done"] == 0
    assert "暂停" in progress["message"]


def test_warm_retries_with_backoff_then_succeeds(store):
    add_entries(store, ["e1"])
    embedder = FakeEmbedder(fail_times=2)           # 前两次失败（模拟驻留重载抖动）
    warmer = embed_warm.EmbedWarmer(store, embedder, {}, retry_base=0.0)

    asyncio.run(warmer.run("test"))
    assert embedder.calls == 3
    assert list(store.get_entry_embeddings("fake-model")) == ["e1"]
    assert store.get_kv(PAUSED_KEY)["paused"] is False


def test_warm_pauses_after_consecutive_batch_failures(store):
    add_entries(store, ["e1", "e2", "e3"])
    embedder = FakeEmbedder(fail_times=99)
    warmer = embed_warm.EmbedWarmer(store, embedder, {}, batch_size=1,
                                    retry_attempts=2, retry_base=0.0)

    asyncio.run(warmer.run("test"))
    paused = store.get_kv(PAUSED_KEY)
    assert paused["paused"] is True and "连续失败" in paused["reason"]
    assert store.get_kv(WARM_KEY)["running"] is False


def test_resolver_switches_only_on_same_model(store):
    add_entries(store, ["e1"])
    first = FakeEmbedder()
    same = FakeEmbedder()
    other = FakeEmbedder(model="other-model")
    queue = [same]
    warmer = embed_warm.EmbedWarmer(store, first, {}, resolver=lambda: queue[0])

    asyncio.run(warmer.run("test"))
    assert warmer.embedder is same and same.calls == 1 and first.calls == 0

    add_entries(store, ["e2"])
    queue[0] = other
    warmer2 = embed_warm.EmbedWarmer(store, FakeEmbedder(), {}, resolver=lambda: queue[0])
    asyncio.run(warmer2.run("test"))
    assert warmer2.embedder is not other and other.calls == 0
    assert set(store.get_entry_embeddings("fake-model")) == {"e1", "e2"}


def test_start_for_plugin_falls_back_without_context(store):
    add_entries(store, ["e1"])
    plugin = types.SimpleNamespace(store=store, config={},
                                   _make_embedder=lambda: FakeEmbedder())

    async def scenario():
        task = embed_warm.start_for_plugin(plugin, "startup_resume")
        if task is not None:
            await asyncio.wait_for(task, timeout=3.0)

    asyncio.run(scenario())
    assert list(store.get_entry_embeddings("fake-model")) == ["e1"]
