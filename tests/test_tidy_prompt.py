# -*- coding: utf-8 -*-
"""整理提示词资源与两段式语义整理的测试（追加需求：独立可编辑提示词 + 分批 + 诊断）。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import tidy as T  # noqa: E402
from core import tidy_prompt as P  # noqa: E402
from core.panel_api import PanelApi  # noqa: E402
from conftest import make_entry  # noqa: E402


def _docs(count=5):
    entries = [make_entry(entry_id="intimate-a0-%04d" % (i + 1),
                          text="第%d条正文：这是用于整理测试的中文内容，长度足够进入候选。" % i)
               for i in range(count)]
    return [{"source_file": "a.md", "type_id": "intimate", "entries": entries,
             "chapters": [{"chapter_id": "intimate-a0", "title": "测试章", "order": 1,
                           "sections": [{"section_id": "intimate-a0-s1", "title": "测试节",
                                         "sort_order": 1}]}]}]


def test_default_prompt_has_three_sections_and_slots():
    text = P.default_text()
    assert text.strip()
    for name in ("## 规范与边界", "## 经验与踩坑", "## 技巧"):
        assert name in text
    for slot in P.SLOTS:
        assert slot in text
    assert not P.warnings(text), P.warnings(text)


def test_seed_once_and_never_overwrite_user_edit(tmp_path, store):
    # 只读加载：不播种、不落盘（播种是 seed 的职责，GET 路由不得产生写副作用）
    loaded = P.load(store, tmp_path)
    assert loaded["text"].strip() and loaded["source"] == "default"
    assert not Path(loaded["path"]).is_file()
    seeded = P.seed(store, tmp_path)
    assert seeded["seeded"] is True and Path(seeded["path"]).is_file()
    first = P.load(store, tmp_path)
    assert first["source"] == "file"
    edited = first["text"] + "\n\n## 技巧\n- 用户自己加的技巧。\n"
    saved = P.save(store, tmp_path, edited)
    assert saved["edited"] is True
    assert "用户自己加的技巧" in P.load(store, tmp_path)["text"]
    Path(saved["path"]).unlink()
    reseeded = P.load(store, tmp_path)
    assert "用户自己加的技巧" not in reseeded["text"]


def test_edited_uses_seeded_baseline(tmp_path, store):
    """edited 以播种基线为准：随包默认升级不会把用户未改的副本误判为已编辑。"""
    P.seed(store, tmp_path)
    assert P.load(store, tmp_path)["edited"] is False
    store.set_kv(P.BASELINE_KEY, {"sha256": "deadbeefdeadbeef"})
    assert P.load(store, tmp_path)["edited"] is True


def test_save_warns_but_still_saves_when_sections_missing(tmp_path, store):
    info = P.save(store, tmp_path, "# 只有标题\n\n随便写点。")
    assert info["saved"] is True
    assert info["warning_count"] >= 3
    assert any("缺少必需章节" in item for item in info["warnings"])
    assert P.load(store, tmp_path)["text"].startswith("# 只有标题")


def test_reset_restores_default(tmp_path, store):
    P.save(store, tmp_path, "自定义内容")
    info = P.reset(store, tmp_path)
    assert info["restored"] is True
    assert info["sha256"] == P.digest(P.default_text())


def test_render_fills_slots():
    out = P.render("A {{TYPES}} B {{CHAPTERS}} C {{CANDIDATES}} D {{SOURCE_STATS}}",
                   types="t", chapters="c", candidates="e", stats="s")
    assert out == "A t B c C e D s"


class FakeDecision:
    """假的 decision provider：对每个布尔问题都回答「应合并」。"""

    def __init__(self):
        self.calls = []

    async def ask(self, questions, state=None):
        self.calls.append((questions, state))
        return {key: SimpleNamespace(probability=0.9) for key in questions}


def _pair_docs():
    long_text = "条目正文：亲密互动时要先确认对方状态，语气自然，不要夸张，也不要照搬套话。"
    short_text = "条目正文：亲密互动时要先确认对方状态，语气自然，不要过于夸张。"
    entries = [make_entry(entry_id="intimate-a0-0001", text=long_text),
               make_entry(entry_id="intimate-a0-0002", text=short_text)]
    entries.append(make_entry(entry_id="intimate-a0-0003",
                              text="完全不同的主题：如何用短句回答一句日常问候，避免书面腔。"))
    return [{"source_file": "a.md", "type_id": "intimate", "entries": entries,
             "chapters": [{"chapter_id": "intimate-a0", "title": "测试章", "order": 1,
                           "sections": []}]}]


def test_semantic_plan_uses_edited_prompt_and_boolean_adjudication():
    service = FakeDecision()
    prompt_info = {"text": "自定义提示词标记-MARK-XYZ {{CANDIDATES}}", "sha256": "abc123",
                   "edited": True, "sections": {}, "warnings": []}
    plan = asyncio.run(T.semantic_plan(service, _pair_docs(), {"tidy": {"batch_size": 10}},
                                       prompt_info=prompt_info))
    assert plan["mode"] == "semantic"
    assert len(service.calls) == 1
    assert "MARK-XYZ" in (service.calls[0][1] or "")
    assert plan["diagnostics"]["prompt_sha256"] == "abc123"
    assert plan["diagnostics"]["prompt_edited"] is True
    assert plan["diagnostics"]["pairs"] == 1
    assert plan["diagnostics"]["ops"] == 1
    op = plan["ops"][0]
    assert op["kind"] == "merge" and len(op["entry_ids"]) == 2
    assert "provider 判定" in op["rationale"]


def test_semantic_plan_degrades_without_provider():
    plan = asyncio.run(T.semantic_plan(None, _docs(2), None))
    assert plan["mode"] == "none"
    assert "decision provider" in plan["diagnostics"]["degrade_reason"]


def test_panel_route_spec_has_prompt_routes():
    names = [item.split()[2] for item in PanelApi._ROUTE_SPEC.split("|")]
    for name in ("api_tidy_prompt", "api_tidy_prompt_save", "api_tidy_prompt_reset",
                 "api_tidy_diagnostics"):
        assert name in names
