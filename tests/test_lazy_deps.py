# -*- coding: utf-8 -*-
"""依赖懒补齐（v77）：provider 晚于插件加载时，首次请求补齐 embedder/reranker。

背景：宿主先加载插件、后加载 provider，initialize() 里 _build_runtime() 拿到的活体
provider 列表为空，embedder 与 reranker 一起被固化为 None 且永不重建。本文件锁定
_ensure_live_deps() 的补齐、幂等与 turn_logs 行为。
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import constants as C  # noqa: E402
from core.models import Entry, TargetBinding, content_hash, now_iso  # noqa: E402

# sys.path 首位是 AstrBot app 目录，也有 main.py —— 按路径加载本插件入口
_SPEC = importlib.util.spec_from_file_location("persona_completion_entry_lazy", ROOT / "main.py")
_ENTRY = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_ENTRY)
PersonaCompletionPlugin = _ENTRY.PersonaCompletionPlugin

UMO = "webchat:FriendMessage:lazy-deps"


class FakeEmbeddingProvider:
    """假 embedding provider：提供 meta().id 与批量向量接口。"""

    def __init__(self, provider_id="fake-embedding"):
        self._pid = provider_id

    def meta(self):
        return SimpleNamespace(id=self._pid)

    async def get_embeddings_batch(self, texts):
        return [[0.5, 0.25, 0.125] for _ in texts]


class FakeRerankProvider:
    """假 rerank provider：meta().id + rerank 可调用，供 make_reranker 命中。"""

    def __init__(self, provider_id="fake-rerank"):
        self._pid = provider_id

    def meta(self):
        return SimpleNamespace(id=self._pid)

    async def rerank(self, query, documents, top_n=None):
        return []


class LazyContext:
    """模拟宿主：provider 在插件加载后才注册（initialize 期枚举为空）。"""

    def __init__(self):
        self.web_apis = []
        self.decision = None
        self.provider_manager = None
        self.embedding_calls = 0
        self.embedding_provider_insts = []
        self.rerank_provider_insts = []

    def register_web_api(self, route, handler, methods, desc):
        self.web_apis.append((route, tuple(methods), desc, handler))

    def get_all_embedding_providers(self):
        self.embedding_calls += 1
        return list(self.embedding_provider_insts)


@pytest.fixture()
def plugin(tmp_path, monkeypatch):
    """fake context + 临时数据目录下实例化插件（不触碰 ~/.astrbot）。"""
    import astrbot.core.star.star_tools as star_tools
    import astrbot.core.utils.astrbot_path as astrbot_path
    data = tmp_path / "plugin_data"
    monkeypatch.setattr(astrbot_path, "get_astrbot_plugin_data_path", lambda: str(data))
    monkeypatch.setattr(star_tools.StarTools, "get_data_dir",
                        classmethod(lambda cls, name=None: tmp_path / "star_data"))
    context = LazyContext()
    config = {"advanced": {"panel_user_ids": ["alice"]},
              "injection": {"allow_unknown_kind": True}}
    instance = PersonaCompletionPlugin(context, config)
    yield instance
    if instance.store is not None:
        instance.store.close()


def _seed_entry(store):
    text = "今晚一起吃饭的时候，先问对方今天过得怎么样，慢慢聊，不要急着给建议。"
    store.create_entry(Entry(
        entry_id="intimate-lazy-0001", type_id=C.TYPE_INTIMATE,
        chapter_id=store.create_chapter(C.TYPE_INTIMATE, "懒补齐").chapter_id,
        title="晚餐相处", text=text, summary=text[:20], role="body",
        content_hash=content_hash(text), created_at=now_iso(), updated_at=now_iso()))


# ---------------------------------------------------------------- a) 启动期缺依赖
def test_embedder_missing_when_provider_registers_after_plugin(plugin):
    """模拟宿主时序：建 runtime 时枚举为空 ⇒ recall.embedder 为 None。"""
    assert plugin.context.get_all_embedding_providers() == []
    plugin._build_runtime()
    assert plugin.pipeline is not None
    assert plugin.pipeline.recall.embedder is None
    assert plugin._embedder is None


# ----------------------------------------------------------- b) 补齐 embedder
def test_ensure_live_deps_binds_late_embedding_provider(plugin):
    plugin._build_runtime()
    assert plugin.pipeline.recall.embedder is None
    provider = FakeEmbeddingProvider()
    plugin.context.embedding_provider_insts.append(provider)
    plugin._ensure_live_deps()
    embedder = plugin.pipeline.recall.embedder
    assert embedder is not None
    assert embedder.available is True
    assert embedder.provider is provider  # 命中的就是晚注册的那个实例
    assert plugin._embedder is embedder


# -------------------------------------------------------------- c) 幂等性
def test_ensure_live_deps_enumerates_only_while_missing(plugin):
    """成功后不再枚举 provider：连续调用两次，getter 计数只增 1。"""
    plugin._build_runtime()
    plugin.context.embedding_provider_insts.append(FakeEmbeddingProvider())
    before = plugin.context.embedding_calls
    plugin._ensure_live_deps()
    after_first = plugin.context.embedding_calls
    assert after_first == before + 1
    plugin._ensure_live_deps()
    plugin._ensure_live_deps()
    assert plugin.context.embedding_calls == after_first  # 已补齐：热路径零枚举


# -------------------------------------------------------------- d) 补齐 reranker
def test_ensure_live_deps_binds_late_rerank_provider(plugin):
    plugin._build_runtime()
    assert plugin.pipeline.recall.reranker is None
    plugin.context.rerank_provider_insts.append(FakeRerankProvider())
    plugin._ensure_live_deps()
    reranker = plugin.pipeline.recall.reranker
    assert reranker is not None
    assert reranker.provider is not None
    assert reranker.provider_id == "fake-rerank"


# ----------------------------------------------------- e) 端到端：turn_logs 无跳过
def test_turn_logs_have_no_no_embedder_after_late_binding(plugin):
    """补齐后真实走一轮 on_llm_request，turn_logs.reason 不含 recall_skip:no_embedder。"""
    store = plugin.store
    _seed_entry(store)
    store.upsert_target(TargetBinding(umo=UMO, enabled=True, mode="inject",
                                      allowed_types=[C.TYPE_INTIMATE], note="",
                                      updated_at=now_iso()))
    plugin._build_runtime()
    assert plugin.pipeline.recall.embedder is None
    plugin.context.embedding_provider_insts.append(FakeEmbeddingProvider())
    event = SimpleNamespace(unified_msg_origin=UMO, message_str="今晚一起吃饭",
                            get_message_str=lambda: "今晚一起吃饭")
    request = SimpleNamespace(prompt="今晚一起吃饭", contexts=[], system_prompt="原有系统提示",
                              extra_user_content_parts=[])
    asyncio.run(plugin.on_llm_request(event, request))
    assert plugin.pipeline.recall.embedder is not None
    turns = store.list_turns(limit=1)
    assert turns, "应写入一条 turn_logs"
    assert "recall_skip:no_embedder" not in (turns[0].get("reason") or "")
