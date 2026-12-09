# -*- coding: utf-8 -*-
"""PersonaInjector 单元测试：fake req/pipeline，验证幂等、只删自己的块、异常不抛。"""
from __future__ import annotations

import asyncio
import os
import sys
import types

import pytest

_APP_PATH = os.path.expanduser(os.environ.get("ASTRBOT_APP", ""))
if _APP_PATH and _APP_PATH not in sys.path:
    sys.path.insert(0, _APP_PATH)
try:
    from astrbot.core.agent.message import TextPart
except Exception:  # noqa: BLE001
    pytest.skip("AstrBot 运行环境不可用，跳过注入测试", allow_module_level=True)

from core.constants import BLOCK_FOOTER, BLOCK_HEADER, BLOCK_HINT, MARKER  # noqa: E402
from core.injection import PersonaInjector, format_block  # noqa: E402
from core.models import TargetBinding  # noqa: E402


class FakeEvent:
    def __init__(self, umo="aiocqhttp:FriendMessage:1001"):
        self.unified_msg_origin = umo


class FakeReq:
    def __init__(self, parts=None):
        self.prompt = "用户本轮原话"
        self.system_prompt = "原始系统提示"
        self.contexts = ["历史1", "历史2"]
        self.extra_user_content_parts = list(parts or [])


def _result(block="条目正文", injected=("intimate-x-0001",), degraded=False, reason=""):
    return types.SimpleNamespace(block=block, injected=list(injected),
                                 degraded=degraded, reason=reason, latency_ms=1)


class FakePipeline:
    def __init__(self, block="条目正文", raise_exc=None, delay=0.0):
        self.block = block
        self.raise_exc = raise_exc
        self.delay = delay
        self.calls = 0

    async def run(self, event, req):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raise_exc is not None:
            raise self.raise_exc
        return _result(block=self.block)


def _run(coro):
    return asyncio.run(coro)


def test_injects_marked_temp_block_once():
    req, event = FakeReq(), FakeEvent()
    injector = PersonaInjector(FakePipeline())
    _run(injector.on_llm_request(event, req))

    assert len(req.extra_user_content_parts) == 1
    part = req.extra_user_content_parts[0]
    assert isinstance(part, TextPart)
    assert part.text.startswith("\n" + MARKER)
    assert BLOCK_HEADER in part.text and BLOCK_FOOTER in part.text
    assert "条目正文" in part.text
    assert part._no_save is True  # mark_as_temp 生效
    assert req.system_prompt == "原始系统提示"  # 未改 system_prompt
    assert req.prompt == "用户本轮原话"  # 未改 prompt


def test_two_calls_leave_single_block():
    req, event = FakeReq(), FakeEvent()
    injector = PersonaInjector(FakePipeline())
    _run(injector.on_llm_request(event, req))
    _run(injector.on_llm_request(event, req))
    assert len(req.extra_user_content_parts) == 1
    assert req.extra_user_content_parts[0].text.count(MARKER) == 1


def test_only_own_block_removed():
    foreign = TextPart(text="别人的上下文")
    stale_own = TextPart(text="\n" + MARKER + "\n旧的块").mark_as_temp()
    req, event = FakeReq([foreign, stale_own]), FakeEvent()
    injector = PersonaInjector(FakePipeline())
    _run(injector.on_llm_request(event, req))
    assert len(req.extra_user_content_parts) == 2
    assert req.extra_user_content_parts[0] is foreign
    assert "旧的块" not in req.extra_user_content_parts[1].text
    assert MARKER in req.extra_user_content_parts[1].text


def test_remove_own_parts_returns_count():
    req = FakeReq([TextPart(text="x"), TextPart(text=MARKER + "旧块").mark_as_temp()])
    injector = PersonaInjector(FakePipeline())
    assert injector.remove_own_parts(req) == 1
    assert len(req.extra_user_content_parts) == 1
    assert injector.remove_own_parts(FakeReq()) == 0


def test_pipeline_error_does_not_raise(caplog):
    req, event = FakeReq(), FakeEvent()
    injector = PersonaInjector(FakePipeline(raise_exc=RuntimeError("boom")))
    with caplog.at_level("WARNING"):
        _run(injector.on_llm_request(event, req))
    assert req.extra_user_content_parts == []
    assert injector.debug_stats()["degraded"] is True
    assert "boom" in injector.debug_stats()["reason"]
    assert any("注入失败" in record.getMessage() for record in caplog.records)


def test_empty_block_adds_nothing():
    req, event = FakeReq(), FakeEvent()
    injector = PersonaInjector(FakePipeline(block=""))
    _run(injector.on_llm_request(event, req))
    assert req.extra_user_content_parts == []
    assert injector.debug_stats()["chars"] == 0


def test_concurrent_same_event_runs_pipeline_once():
    req, event = FakeReq(), FakeEvent()
    pipeline = FakePipeline(delay=0.02)
    injector = PersonaInjector(pipeline)

    async def both():
        await asyncio.gather(injector.on_llm_request(event, req),
                             injector.on_llm_request(event, req))

    _run(both())
    assert pipeline.calls == 1
    assert len(req.extra_user_content_parts) == 1


def test_disabled_config_skips_pipeline():
    req, event = FakeReq(), FakeEvent()
    pipeline = FakePipeline()
    injector = PersonaInjector(pipeline, config={"injection": {"enabled": False}})
    _run(injector.on_llm_request(event, req))
    assert pipeline.calls == 0
    assert req.extra_user_content_parts == []


def test_debug_stats_reports_last_result():
    req, event = FakeReq(), FakeEvent()
    injector = PersonaInjector(FakePipeline())
    _run(injector.on_llm_request(event, req))
    stats = injector.debug_stats()
    assert stats["injected"] == ["intimate-x-0001"]
    assert stats["chars"] > 0
    assert stats["umo"] == "aiocqhttp:FriendMessage:1001"
    assert stats["degraded"] is False


def test_format_block_does_not_double_wrap():
    once = format_block("正文")
    assert once.count(MARKER) == 1
    assert format_block(once) == once
    assert format_block("") == ""


def test_disabled_config_still_removes_own_block():
    foreign = TextPart(text="别人的上下文")
    stale = TextPart(text="\n" + MARKER + "\n旧的块").mark_as_temp()
    req, event = FakeReq([foreign, stale]), FakeEvent()
    pipeline = FakePipeline()
    injector = PersonaInjector(pipeline, config={"injection": {"enabled": False}})
    _run(injector.on_llm_request(event, req))
    assert pipeline.calls == 0
    assert req.extra_user_content_parts == [foreign]
    stats = injector.debug_stats()
    assert stats["removed"] == 1
    assert stats["reason"] == "注入总开关关闭"


def test_format_block_wraps_when_marker_only_in_body():
    body = "正文里提到 " + MARKER + " 但不在开头"
    out = format_block(body)
    assert out.startswith("\n" + MARKER)
    assert BLOCK_HEADER in out and BLOCK_FOOTER in out and BLOCK_HINT in out
    assert body in out
    assert out.count(MARKER) == 2


def test_scene_and_catalog_parts_not_duplicated(store):
    """v66 P1-5：同一 req 被续轮复用时，裸临时块（scene/catalog）按文本去重，不重复堆叠。"""
    umo = "webchat:FriendMessage:dup"
    store.upsert_target(TargetBinding(umo=umo, enabled=True, mode="inject",
                                      allowed_types=["intimate"]))
    store.create_chapter("intimate", "场景测试章")
    config = {"scene": {"enabled": True, "instruction_every_turns": 1,
                        "instruction_template": "【测试场景指令】请按场景回应"}}
    event, req = FakeEvent(umo), FakeReq()
    pipeline = FakePipeline(block="条目正文")
    pipeline.store = store
    injector = PersonaInjector(pipeline, config)
    _run(injector.on_llm_request(event, req))
    _run(injector.on_llm_request(event, req))

    texts = [part.text for part in req.extra_user_content_parts]
    scene = [text for text in texts if "【测试场景指令】" in text]
    catalog = [text for text in texts if "【可用素材目录】" in text]
    assert len(scene) == 1, scene
    assert len(catalog) == 1, catalog
    assert MARKER not in scene[0] and MARKER not in catalog[0]
    assert len([text for text in texts if MARKER in text]) == 1
