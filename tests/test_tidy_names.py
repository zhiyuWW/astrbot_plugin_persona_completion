# -*- coding: utf-8 -*-
"""名称复核 / 长节拆分：state 不传提示词、分批正确、422 缩批重试、失败可见。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from core import tidy_blueprint as B
from core import tidy_names as TN


class Fake422(Exception):
    status_code = 422


class RecordingDecision:
    """记录每次 ask 的 (题数, state)；按 handler 返回答案或抛 422 类异常。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def ask(self, questions, state=None):
        self.calls.append({"n": len(questions), "state": state,
                           "instructions": [q.instructions for q in questions.values()]})
        return self.handler(questions)


def _answers(questions, probability=0.9, veto=()):
    return {key: SimpleNamespace(probability=0.1 if any(word in str(q.instructions)
                                                        for word in veto) else probability)
            for key, q in questions.items()}


def _run(coro):
    return asyncio.run(coro)


def test_review_names_batches_by_eight_and_sends_no_prompt_state():
    names = ["第%d章" % index for index in range(20)]
    service = RecordingDecision(lambda questions: _answers(questions))
    diag = {}
    rejected = _run(TN.review_names(service, names, "章/节", 5, diag))
    assert rejected == []
    assert diag["name_review_questions"] == 20
    assert diag["name_review_attempts"] == 3 and diag["name_review_failed"] == 0
    assert [call["n"] for call in service.calls] == [8, 8, 4]
    # state 只能是 None/字典，绝不能再是渲染后的提示词字符串（真机 422 根因）
    assert all(not isinstance(call["state"], str) for call in service.calls)


def test_review_names_shrinks_on_422_and_keeps_rejected():
    names = ["章%d" % index for index in range(8)]
    names[1], names[6] = "否决章", "否决节"

    def handler(questions):
        if len(questions) > 2:
            raise Fake422("System One endpoint returned HTTP 422")
        return _answers(questions, veto=("否决",))

    service = RecordingDecision(handler)
    diag = {}
    rejected = _run(TN.review_names(service, names, "章/节", 5, diag))
    assert sorted(rejected) == ["否决章", "否决节"]  # 缩批恢复后结果不丢
    assert [call["n"] for call in service.calls] == [8, 4, 2, 2, 4, 2, 2]
    assert diag["name_review_attempts"] == 7 and diag["name_review_failed"] == 0
    assert all(not isinstance(call["state"], str) for call in service.calls)


def test_review_names_all_fail_counts_and_does_not_raise():
    service = RecordingDecision(lambda questions: (_ for _ in ()).throw(Fake422("HTTP 422")))
    diag = {}
    rejected = _run(TN.review_names(service, ["章%d" % index for index in range(8)],
                                    "章/节", 5, diag))
    assert rejected == []
    assert diag["name_review_attempts"] == 7  # 8→4+4→2+2+2+2
    assert diag["name_review_failed"] == 8    # 只有最小批仍失败的 8 个名称计入
    assert service.calls and all(call["n"] <= 8 for call in service.calls)


def test_split_long_uses_small_state_and_splits_chosen_sections():
    services = RecordingDecision(lambda questions: _answers(questions))
    tree = [{"type_id": "intimate", "title": "章", "sections": [
        {"title": "长节", "entry_ids": ["e%d" % i for i in range(70)],
         "triggers": [], "entry_triggers": {}},
        {"title": "短节", "entry_ids": ["s1"], "triggers": [], "entry_triggers": {}}]}]
    diag = {}
    _run(TN.split_long(services, tree, {"tidy": {"section_max_entries": 40,
                                                "section_split_entries": 30}}, 5, diag))
    assert diag["split_review_questions"] == 1
    assert diag["split_review_attempts"] == 1 and diag["split_review_failed"] == 0
    sections = tree[0]["sections"]
    assert [len(sec["entry_ids"]) for sec in sections] == [30, 30, 10, 1]
    assert diag["splits"] == 2
    assert all(not isinstance(call["state"], str) for call in services.calls)


def test_blueprint_plan_name_review_diag_visible_and_state_small():
    entries = [SimpleNamespace(entry_id="intimate-a0-%04d" % (index + 1), type_id="intimate",
                               chapter_id="intimate-a0", section_id="intimate-a0-s01",
                               title="标题%d" % index,
                               text="第%d条正文：亲密互动时我要先确认对方状态，语气自然，不要夸张。" % index,
                               summary="", role="body", source_file="a.md",
                               source_heading="章>节", source_start=0, source_end=1,
                               content_hash="h%d" % index) for index in range(4)]
    docs = [{"source_file": "a.md", "type_id": "intimate", "entries": entries,
             "chapters": [{"chapter_id": "intimate-a0", "title": "素材章名", "order": 1,
                           "sections": []}]}]
    ids = [entry.entry_id for entry in entries]
    raw = json.dumps({"chapters": [{"type_id": "intimate", "title": "亲密回应", "summary": "场景",
                                    "sections": [{"title": "开场", "entry_ids": ids[:2]},
                                                 {"title": "推进", "entry_ids": ids[2:]}]}],
                      "rewrites": []}, ensure_ascii=False)

    class FakeChat:
        async def text_chat(self, prompt=None, system_prompt=None, model=None):
            return SimpleNamespace(completion_text=raw, result_chain=[])

    service = RecordingDecision(lambda questions: _answers(questions))
    plan = _run(B.blueprint_plan(FakeChat(), service, docs, {"tidy": {"blueprint_batch": 40}}))
    diag = plan["diagnostics"]
    assert plan["mode"] == "blueprint"
    assert diag["name_review_questions"] == 3  # 1 章 + 2 节
    assert diag["name_review_attempts"] >= 1 and diag["name_review_failed"] == 0
    assert all(not isinstance(call["state"], str) for call in service.calls)
