# -*- coding: utf-8 -*-
"""provider 用户可选配（改写/重排序/嵌入/裁决）单测。

覆盖：配置 id 命中→用之；配置 id 失效→静默回落（不崩、不刷 warning）；无配置→回落；
chat_model 覆盖透传；面板 _brief 含 model；rerank 真接线与无效回落。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import tidy_blueprint as B  # noqa: E402
from core.panel_api import PanelApi, _brief  # noqa: E402
from core.recall import (  # noqa: E402
    RecallEngine,
    Reranker,
    make_reranker,
    provider_pid,
    resolve_rerank_provider,
)


class FakeLogger:
    """记录 warning 调用，用来断言 provider 回落不刷日志。"""

    def __init__(self):
        self.warnings = []

    def warning(self, *args, **kwargs):
        self.warnings.append(args[0] % args[1:] if len(args) > 1 else str(args))

    def info(self, *args, **kwargs):
        return None


class FakeMeta:
    def __init__(self, pid, model="", name=""):
        self.id = pid
        self.model = model
        self.name = name
        self.type = "fake"


class FakeChatProvider:
    def __init__(self, pid, model="model-a"):
        self.provider_id = pid
        self.model = model
        self.name = pid
        self.calls = []

    def meta(self):
        return FakeMeta(self.provider_id, self.model)

    async def text_chat(self, **kwargs):
        self.calls.append(kwargs)

        class _Resp:
            completion_text = "改写结果"

        return _Resp()


class FakeRerankProvider:
    def __init__(self, pid):
        self.provider_id = pid
        self.name = pid
        self.calls = []

    def meta(self):
        return FakeMeta(self.provider_id, "rerank-model")

    async def rerank(self, query, documents, top_n=None):
        self.calls.append({"query": query, "docs": list(documents), "top_n": top_n})
        return [FakeRerankResult(1, 0.9), FakeRerankResult(0, 0.2)]


class FakeRerankResult:
    def __init__(self, index, relevance_score):
        self.index = index
        self.relevance_score = relevance_score


class FakeManager:
    def __init__(self, chat=None, rerank=None):
        self.provider_insts = list(chat or [])
        self.rerank_provider_insts = list(rerank or [])


class FakeCtx:
    def __init__(self, chat=None, rerank=None):
        self.provider_manager = FakeManager(chat, rerank)
        self._chat = list(chat or [])

    def get_all_providers(self):
        return list(self._chat)

    def get_all_embedding_providers(self):
        return []


class FakePlugin:
    def __init__(self, ctx, config=None):
        self.context = ctx
        self.config = config or {}
        self.logger = FakeLogger()


def api_for(chat=None, config_raw=None, rerank=None):
    plugin = FakePlugin(FakeCtx(chat, rerank), config_raw or {})
    return PanelApi(plugin), plugin


def run(coro):
    return asyncio.run(coro)


def test_chat_provider_uses_configured_id():
    first, second = FakeChatProvider("p1"), FakeChatProvider("p2", "model-b")
    api, _ = api_for([first, second], {"tidy": {"chat_provider_id": "p2"}})
    assert api._chat_provider() is second
    diag = api._provider_diag()
    assert diag["chat_provider_source"] == "config"
    assert diag["chat_provider_id"] == "p2"


def test_chat_provider_stale_id_falls_back_silently():
    first, second = FakeChatProvider("p1"), FakeChatProvider("p2")
    api, plugin = api_for([first, second], {"tidy": {"chat_provider_id": "ghost"}})
    assert api._chat_provider() is first
    diag = api._provider_diag()
    assert diag["chat_provider_source"] == "fallback"
    assert "ghost" not in diag["chat_provider_id"]
    assert plugin.logger.warnings == []  # 回落不得刷 warning


def test_chat_provider_without_config_falls_back():
    first = FakeChatProvider("p1")
    api, plugin = api_for([first], {})
    assert api._chat_provider() is first
    assert api._provider_diag()["chat_provider_source"] == "fallback"
    assert plugin.logger.warnings == []


def test_chat_provider_none_when_host_has_no_provider():
    api, plugin = api_for([], {"tidy": {"chat_provider_id": "p1"}})
    assert api._chat_provider() is None
    assert api._provider_diag()["chat_provider_source"] == "none"
    assert plugin.logger.warnings == []


def test_chat_model_override_is_passed_to_text_chat():
    provider = FakeChatProvider("p1", "default-model")
    api, _ = api_for([provider], {"tidy": {"chat_provider_id": "p1", "chat_model": "my-model"}})
    wrapped = api._chat_provider()
    assert wrapped is not provider and wrapped.model == "my-model"
    run(B._chat_text(wrapped, "提示", "系统", 0))
    assert provider.calls[0]["model"] == "my-model"
    # tidy_blueprint 仍需能读到 provider id/model（诊断不丢）
    pid, model = B._chat_meta(wrapped)
    assert pid == "p1" and model == "my-model"


def test_chat_model_empty_keeps_provider_default():
    provider = FakeChatProvider("p1", "default-model")
    api, _ = api_for([provider], {"tidy": {"chat_model": ""}})
    assert api._chat_provider() is provider
    run(B._chat_text(api._chat_provider(), "提示", "系统", 0))
    assert provider.calls[0]["model"] is None


def test_provider_brief_contains_model():
    brief = _brief(FakeChatProvider("p1", "model-a"))
    assert brief == {"id": "p1", "name": "p1", "model": "model-a"}


def test_bootstrap_providers_list_chat_with_model():
    chat = FakeChatProvider("p1", "model-a")
    api, _ = api_for([chat], {})
    data = api._providers()
    assert data["chat"] == [{"id": "p1", "name": "p1", "model": "model-a"}]
    assert set(("embedding", "rerank", "decision")) <= set(data)


def test_rerank_provider_configured_hit():
    first, second = FakeRerankProvider("r1"), FakeRerankProvider("r2")
    ctx = FakeCtx(rerank=[first, second])
    provider, source, _reason = resolve_rerank_provider(
        ctx, {"retrieval": {"rerank_provider_id": "r2"}})
    assert provider is second and source == "config"


def test_rerank_provider_stale_id_falls_back():
    first, second = FakeRerankProvider("r1"), FakeRerankProvider("r2")
    ctx = FakeCtx(rerank=[first, second])
    provider, source, reason = resolve_rerank_provider(
        ctx, {"retrieval": {"rerank_provider_id": "ghost"}})
    assert provider is first and source == "fallback" and "回落" in reason


def test_rerank_provider_absent_returns_none():
    ctx = FakeCtx(rerank=[])
    assert make_reranker(ctx, {}) is None


def test_rerank_wired_into_recall_engine():
    provider = FakeRerankProvider("r1")
    config = {"retrieval": {"use_rerank": True}}
    reranker = make_reranker(FakeCtx(rerank=[provider]), config)
    assert isinstance(reranker, Reranker) and reranker.provider is provider
    assert provider_pid(provider) == "r1"

    class _Entry:
        entry_id = "e1"
        title = "甲"
        summary = "摘要"
        section_id = "s1"
        type_id = "t1"
        chapter_id = "c1"

    candidates = [RecallEngine._make_candidate(_Entry(), 0.9, "fts"),
                  RecallEngine._make_candidate(_Entry(), 0.8, "fts")]
    engine = RecallEngine(None, None, reranker=reranker, config=config)
    out = run(engine._maybe_rerank("查询", candidates, 1))
    assert out[0].source == "rerank" and out[0].score == 0.9
    assert len(provider.calls) == 1 and provider.calls[0]["top_n"] == 1


def test_schema_declares_tidy_provider_and_model():
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    tidy = schema.get("tidy") or {}
    items = tidy.get("items") or {}
    assert items["chat_provider_id"]["default"] == ""
    assert items["chat_provider_id"]["_special"] == "select_provider"
    assert "Provider" in items["chat_provider_id"]["description"]
    assert items["chat_model"]["default"] == ""


def test_schema_selected_provider_kinds_are_supported():
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert schema["retrieval"]["items"]["embedding_provider_id"]["default"] == ""
    assert schema["retrieval"]["items"]["rerank_provider_id"]["default"] == ""
    assert schema["judge"]["items"]["decision_provider_id"]["default"] == ""
