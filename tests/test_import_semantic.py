# -*- coding: utf-8 -*-
"""增量导入语义整理：Jev+LLM 真调用、无 provider 显式降级、未采纳不落库、采纳后结构来自 ops。"""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

from core import import_tidy as I
from core import tidy as T
from core.importer import _file_entries

TEXT = ("# 素材\n\n## 第一章\n\n### 开场\n我提到周末想一起去看新上映的电影，记得要提前买好票。\n\n"
        "### 推进\n她说完就笑了，气氛很自然，我没有刻意去追问什么。\n")
CHAPTER = "亲密回应"
CFG = {"tidy": {"blueprint_batch": 40, "first_person_batch": 20}}


def _write(tmp_path):
    """素材文件必须放在子文件夹里（v25：白名单根下的散文件不导入）。"""
    root = tmp_path / "素材容器"
    (root / "素材").mkdir(parents=True, exist_ok=True)
    (root / "素材" / "素材.md").write_text(TEXT, encoding="utf-8")
    return str(root)


def _entry_ids():
    """条目 id 与扫描同口径：种类名取根目录名「素材」推导出的 type_id。"""
    from core.type_resolve import type_id_for
    entries, _coverage, _chapters = _file_entries("素材/素材.md", TEXT, type_id_for("素材"), "intimate")
    return [entry.entry_id for entry in entries]


def _blueprint(ids):
    return ('{"chapters":[{"type_id":"intimate","title":"%s","summary":"场景","sections":'
            '[{"title":"开场","entry_ids":["%s"]},{"title":"推进","entry_ids":["%s"]}]}],'
            '"rewrites":[]}' % (CHAPTER, ids[0], ids[1] if len(ids) > 1 else ids[0]))


class FakeChat:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0
        self.prompts = []

    async def text_chat(self, prompt=None, system_prompt=None, model=None):
        self.calls += 1
        self.prompts.append(str(prompt or "") + str(system_prompt or ""))
        return SimpleNamespace(completion_text=self.reply, result_chain=[])


class FakeDecision:
    def __init__(self, probability=0.9):
        self.probability = probability
        self.questions = 0

    async def ask(self, questions, state=None):
        self.questions += len(questions)
        return {key: SimpleNamespace(probability=self.probability) for key in questions}


def _run(tmp_path, store, **kwargs):
    return asyncio.run(I.semantic_import(store, [_write(tmp_path)], CFG,
                                         kwargs.pop("decision", None),
                                         prompt_base_dir=str(tmp_path), **kwargs))


def test_import_calls_both_providers_with_tidy_prompt(tmp_path, store):
    ids = _entry_ids()
    chat, decision = FakeChat(_blueprint(ids)), FakeDecision()
    report = _run(tmp_path, store, decision=decision, chat_provider=chat,
                  chat_source="config")
    assert report["mode"] == "blueprint", report["diagnostics"]
    assert chat.calls >= 1 and decision.questions >= 1
    assert report["summary"]["prompt"]["name"] == "tidy"
    assert report["diagnostics"]["path"] == "import"
    assert report["diagnostics"]["chat_provider_source"] == "config"
    assert len(report["diagnostics"]["prompt_sha256_8"]) == 8
    joined = "".join(chat.prompts)
    assert "共享内容规范" in joined and "第一人称" in joined
    assert report["diagnostics"]["ops_by_kind"].get("create", 0) >= 2


def test_import_without_chat_provider_degrades_explicitly(tmp_path, store):
    report = _run(tmp_path, store, decision=FakeDecision())
    assert report["degraded"] is True and report["applied"] is False
    assert report["mode"] == "mechanical"
    assert report["diagnostics"]["degrade_code"] == "no_chat_provider"
    assert "未做语义整理" in report["note"]
    assert report["diagnostics"]["first_person_degraded"] is True


def test_import_does_not_write_library_before_adopt(tmp_path, store):
    ids = _entry_ids()
    report = _run(tmp_path, store, decision=FakeDecision(),
                  chat_provider=FakeChat(_blueprint(ids)))
    assert store.list_entries() == []
    assert store.list_chapters() == []
    pending = [item for item in T.list_proposals(store, "pending", 20)
               if item["proposal_id"] == report["proposal"]["proposal_id"]]
    assert pending and "方案" in report["note"]


def test_adopt_applies_ops_and_keeps_entry_ids_stable(tmp_path, store):
    ids = _entry_ids()
    report = _run(tmp_path, store, decision=FakeDecision(),
                  chat_provider=FakeChat(_blueprint(ids)))
    proposal = T.get_proposal(store, report["proposal"]["proposal_id"])
    result = T.adopt(store, proposal)
    assert result["applied"] >= 4 and not result["rejected"]
    assert {entry.entry_id for entry in store.list_entries()} == set(ids)
    assert [chapter.title for chapter in store.list_chapters()] == [CHAPTER]
    assert {"开场", "推进"} <= {section.title for section in store.list_sections()}


def test_panel_import_route_uses_semantic_channel():
    from core import panel_import
    source = inspect.getsource(panel_import)
    assert "_import_semantic" in source and '"mode": "proposal"' in source
