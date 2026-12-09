# -*- coding: utf-8 -*-
"""第一人称过滤（需求 A）：检测、双校验、改写采纳/拒收、降级诊断。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from core import tidy_blueprint as B
from core import tidy_first_person as F


def _entry(eid, text):
    return SimpleNamespace(entry_id=eid, type_id="intimate", chapter_id="intimate-a0",
                           section_id="intimate-a0-s01", title="标题" + eid[-2:], text=text,
                           summary="", role="body", source_file="a.md", source_heading="",
                           source_start=0, source_end=1, content_hash="h" + eid[-2:])


def _docs(texts):
    entries = [_entry("intimate-a0-%04d" % (index + 1), text)
               for index, text in enumerate(texts)]
    return [{"source_file": "a.md", "type_id": "intimate", "entries": entries,
             "chapters": [{"chapter_id": "intimate-a0", "title": "素材章", "order": 1,
                           "sections": []}]}]


def _blueprint(ids):
    return '{"chapters":[{"type_id":"intimate","title":"亲近","sections":[' \
           '{"title":"开场","entry_ids":["%s","%s"]}]}],"rewrites":[]}' % (ids[0], ids[1])


def _rewrites(eid, text):
    return '{"rewrites":[{"entry_id":"%s","text":"%s","reason":"视角归一"}]}' % (eid, text)


class FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    async def text_chat(self, prompt=None, system_prompt=None, model=None):
        self.calls += 1
        return SimpleNamespace(completion_text=self.replies.pop(0), result_chain=[])


def test_perspective_subject_user_rules():
    ok, reasons = F.first_person_ok("我说：“她说明天见。”")
    assert ok is True and reasons == []
    ok, reasons = F.first_person_ok("他说今天很忙。")
    assert ok is False and reasons == ["no_first_person"]
    ok, reasons = F.first_person_ok("我注意到他说今天很忙。")
    assert ok is True and reasons == []
    ok, reasons = F.first_person_ok("我了解到用户今天要早点回家。")
    assert ok is False and any("subject_residue" in item for item in reasons)
    ok, reasons = F.first_person_ok("我确认今天要早点回家。", "用户今天要早点回家。")
    assert ok is False and "misaligned_user_as_self" in reasons
    assert F.needs_first_person("用户先确认对方状态") is True
    assert F.needs_first_person("我先确认对方状态") is False


def test_fact_grounded_reexported_from_blueprint():
    old = "他说明天10点在北门见面，记得带上雨伞。"
    assert B.fact_grounded("我说明天10点在北门见面，记得带上雨伞。", old) is True
    assert B.fact_grounded("他说明天10点在北门见面，带上12把雨伞。", old) is False


def test_rewrite_to_first_person_is_accepted_with_before_after():
    source = "他说今天要早点回家，明天10点在北门见面。"
    docs = _docs([source, "他提到周末一起去看新上映的电影，记得提前买好票。"])
    ids = [item.entry_id for item in docs[0]["entries"]]
    combined = ('{"rewrites":[{"entry_id":"%s","text":"%s","reason":"视角归一"},'
                '{"entry_id":"%s","text":"%s","reason":"视角归一"}]}' % (
                    ids[0], "我说今天要早点回家，明天10点在北门见面。",
                    ids[1], "我提到周末一起去看新上映的电影，记得提前买好票。"))
    chat = FakeChat([_blueprint(ids), combined])
    plan = asyncio.run(B.blueprint_plan(chat, None, docs,
                                        {"tidy": {"first_person_batch": 5}}))
    rewrites = [op for op in plan["ops"] if op["kind"] == "rewrite"]
    assert len(rewrites) == 2
    assert rewrites[0]["before"] and "我" in rewrites[0]["text"]
    assert rewrites[0]["reason"].startswith("视角归一")
    diag = plan["diagnostics"]
    assert diag["first_person_rewritten"] == 2
    assert diag["first_person_samples"] == ids
    assert diag["first_person_degraded"] is False


def test_rewrite_with_residue_or_invented_facts_is_rejected():
    docs = _docs(["他说今天要早点回家，明天10点在北门见面。"])
    ids = [item.entry_id for item in docs[0]["entries"]]
    chat = FakeChat([_blueprint([ids[0], ids[0]]),
                     _rewrites(ids[0], "我得知用户说今天要早些回去，明天10点在北门见面。")])
    plan = asyncio.run(B.blueprint_plan(chat, None, docs))
    assert not [op for op in plan["ops"] if op["kind"] == "rewrite"]
    diag = plan["diagnostics"]
    assert diag["first_person_rejected"] >= 1
    assert any("subject_residue" in key for key in diag["first_person_reasons"])
    ops, diag2 = asyncio.run(F.rewrite_ops(
        FakeChat([_rewrites("e1", "我说9999条新内容")]),
        [{"entry_id": "e1", "text": "他说今天要早点回家。"}], "", None, 5.0,
        assigned_ids={"e1"}))
    assert ops == [] and "fact_ungrounded" in diag2["first_person_reasons"]


def test_no_chat_provider_degrades_explicitly():
    ops, diag = asyncio.run(F.rewrite_ops(None, [{"entry_id": "e1", "text": "他说要回家。"}], ""))
    assert ops == [] and diag["first_person_degraded"] is True
    assert "本次未做视角归一" in diag["first_person_note"]
    plan = asyncio.run(B.blueprint_plan(None, None, _docs(["他说要回家。"])))
    assert plan["mode"] == "none"
    assert plan["diagnostics"]["degrade_code"] == "no_chat_provider"
    assert plan["diagnostics"]["first_person_degraded"] is True


def test_disabled_by_config_skips_with_note():
    ops, diag = asyncio.run(F.rewrite_ops(
        FakeChat([]), [{"entry_id": "e1", "text": "他说要回家。"}], "",
        {"tidy": {"first_person_enabled": False}}))
    assert ops == [] and diag["first_person_degraded"] is True
    assert "已关闭" in diag["first_person_note"]
