# -*- coding: utf-8 -*-
"""出库思维链渲染：库内正文不动、模板标签/编号、不新增事实、长条目上限、回退原文。"""
from __future__ import annotations

import asyncio

from core import cot_render as R
from core.models import Entry, content_hash, now_iso

TEXT = ("先确认对方今天的状态。然后放慢语速，用温和的语气回应。等3秒再回应。"
        "接着说一句共情的话。不要急着给建议，避免打断。")
CFG = {"injection": {"cot_format": True, "cot_mode": "template"}}


def _entry(text=TEXT):
    return Entry(entry_id="cot-0001", type_id="intimate", chapter_id="c", title="标题",
                 text=text, summary="", tags=[], role="body", source_file="a.md",
                 source_heading="", source_start=0, source_end=len(text),
                 content_hash=content_hash(text), created_at=now_iso(), updated_at=now_iso())


def _run(coro):
    return asyncio.run(coro)


def test_render_adds_labels_and_keeps_facts():
    body, steps, reason = _run(R.render_async(_entry(), TEXT, CFG, None))
    assert steps >= 2 and reason == ""
    assert body.startswith("情境/触发：") and "步骤 1）" in body and "注意：" in body
    assert "不要急着给建议" in body
    assert "等3秒" in body and "9999" not in body


def test_render_does_not_touch_library_text():
    entry = _entry()
    before = entry.content_hash
    _run(R.render_async(entry, entry.text, CFG, None))
    assert entry.text == TEXT and content_hash(entry.text) == before


def test_render_disabled_returns_original():
    body, steps, reason = _run(R.render_async(
        _entry(), TEXT, {"injection": {"cot_format": False}}, None))
    assert body == TEXT and steps == 0 and reason == "disabled"


def test_render_long_entry_capped_but_lossless():
    long_text = "。".join("第%d句动作：先做第%d步再收尾" % (i, i) for i in range(1, 15)) + "。"
    body, steps, _reason = _run(R.render_async(_entry(long_text), long_text, CFG, None))
    assert steps <= R.MAX_STEPS
    for i in range(1, 15):
        assert "第%d句动作" % i in body


def test_render_exception_falls_back(monkeypatch):
    def boom(text):
        raise RuntimeError("炸")
    monkeypatch.setattr(R, "render_template", boom)
    body, steps, reason = _run(R.render_async(_entry(), TEXT, CFG, None))
    assert body == TEXT and steps == 0 and reason == "render_failed"


def test_llm_cache_without_provider_uses_template():
    body, steps, reason = _run(R.render_async(
        _entry(), TEXT, {"injection": {"cot_format": True, "cot_mode": "llm_cache"}}, None))
    assert "步骤 1）" in body and steps >= 2 and reason == "no_provider_template"
