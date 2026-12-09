# -*- coding: utf-8 -*-
"""语义整理两步互补（Jev 判定 + LLM 蓝图/改写）与结构 op 落库测试。"""
from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

from core import tidy as T
from core import tidy_blueprint as B


def _entry(eid, text, type_id="intimate", chapter_id="intimate-a0"):
    return SimpleNamespace(entry_id=eid, type_id=type_id, chapter_id=chapter_id,
                           section_id="intimate-a0-s01", title="标题" + eid[-2:], text=text,
                           summary="", role="body", source_file="a.md", source_heading="章>节",
                           source_start=0, source_end=1, content_hash="h" + eid[-2:])


def _docs(count=4, chapter="intimate-a0"):
    entries = [_entry("intimate-%s-%04d" % (chapter.split("-")[-1], i + 1),
                      "第%d条正文：亲密互动时我要先确认对方状态，语气自然，不要夸张。" % i)
               for i in range(count)]
    return [{"source_file": "a.md", "type_id": "intimate", "entries": entries,
             "chapters": [{"chapter_id": chapter, "title": "素材章名", "order": 1, "sections": []}]}]


def _blueprint_json(ids, chapter="亲密回应"):
    return """{"chapters":[{"type_id":"intimate","title":"%s","summary":"场景",
    "sections":[{"title":"开场","entry_ids":["%s","%s"]},{"title":"推进","entry_ids":["%s","%s"]}]}],
    "rewrites":[]}""" % (chapter, ids[0], ids[1], ids[2], ids[3])


class FakeChat:
    def __init__(self, replies, fail_at=()):
        self.replies = list(replies)
        self.calls = 0
        self.fail_at = set(fail_at)

    async def text_chat(self, prompt=None, system_prompt=None, model=None):
        self.calls += 1
        if self.calls in self.fail_at:
            raise asyncio.TimeoutError()
        return SimpleNamespace(completion_text=self.replies.pop(0), result_chain=[])


class FakeDecision:
    def __init__(self, probability=0.9):
        self.probability = probability
        self.calls = []

    async def ask(self, questions, state=None):
        self.calls.append(questions)
        if self.probability == "by_name":
            return {key: SimpleNamespace(probability=0.0 if "素材" in str(q.instructions) else 0.9)
                    for key, q in questions.items()}
        return {key: SimpleNamespace(probability=self.probability) for key in questions}


def _run(coro):
    return asyncio.run(coro)


def test_blanket_blueprint_decides_chapters_and_sections():
    docs = _docs(4)
    ids = [item.entry_id for item in docs[0]["entries"]]
    chat = FakeChat([_blueprint_json(ids)])
    plan = _run(B.blueprint_plan(chat, FakeDecision(), docs, {"tidy": {"blueprint_batch": 40}}))
    assert plan["mode"] == "blueprint", plan["diagnostics"]
    kinds = [op["kind"] for op in plan["ops"]]
    assert kinds.count("create_chapter") == 1 and kinds.count("create_section") == 2
    assert kinds.count("create") == 4
    assert plan["blueprint"][0]["title"] == "亲密回应"
    assert plan["diagnostics"]["blueprint_sections"] == 2
    assert plan["diagnostics"]["prompt_sha256_8"]


def test_name_review_rejects_and_offsets_name():
    docs = _docs(4)
    ids = [item.entry_id for item in docs[0]["entries"]]
    chat = FakeChat([_blueprint_json(ids, chapter="素材章名")])
    plan = _run(B.blueprint_plan(chat, FakeDecision("by_name"), docs))
    titles = [op["title"] for op in plan["ops"] if op["kind"] == "create_chapter"]
    assert titles and titles[0] != "素材章名"
    assert plan["diagnostics"]["rejected_chapter_names"] == 1


class BatchChat:
    """按提示词条目数/毒条标记抛超时；正常时按本批条目 id 生成蓝图（真跑对半重试链路）。"""

    def __init__(self, limit: int = 20, poison: str = ""):
        self.limit, self.poison, self.calls = limit, poison, 0

    async def text_chat(self, prompt=None, system_prompt=None, model=None):
        self.calls += 1
        # 只数「本批条目行」：base 模板里也有候选 id 行，取最后一段连续 "- id=" 行
        raw = (prompt or "").splitlines()
        start = None
        for pos in range(len(raw) - 1, -1, -1):
            if raw[pos].startswith("- id="):
                start = pos
            elif start is not None:
                break
        body = "\n".join(raw[start:] if start is not None else [])
        ids = list(dict.fromkeys(re.findall(r"id=(intimate-[A-Za-z0-9-]+)", body)))
        if len(ids) > self.limit or (self.poison and self.poison in body):
            raise asyncio.TimeoutError()
        sections = [{"title": "节", "entry_ids": ids}] if ids else []
        raw = {"chapters": [{"type_id": "intimate", "title": "章", "sections": sections}],
               "rewrites": []}
        return SimpleNamespace(completion_text=json.dumps(raw, ensure_ascii=False),
                               result_chain=[])


def _docs40(poison_at=None):
    docs = _docs(40)
    if poison_at is not None:
        entry = docs[0]["entries"][poison_at - 1]
        entry.text = "毒" + entry.text
    return docs


def test_llm_timeout_batch_splits_and_recovers_all_candidates():
    """真机第 7 批超时场景：一批超时 → 对半重试后 40 条候选全部进入蓝图。"""
    chat = BatchChat(limit=20)
    plan = _run(B.blueprint_plan(chat, FakeDecision(), _docs40(),
                                 {"tidy": {"blueprint_batch": 40}}))
    diag = plan["diagnostics"]
    assert plan["mode"] == "blueprint"
    assert diag["batches"] == 1 and chat.calls == 3  # 整批超时 1 次 + 两个半批各 1 次
    assert diag["timeout_batches"] == [0] and diag["retried"] == 1
    assert diag["recovered"] == 40 and diag["lost"] == 0
    assert diag["errors"] == [] and diag["degrade_code"] == ""
    assert diag["blueprint_entries"] == 40


def test_half_split_still_timeout_loses_only_that_half():
    """半批仍超时：再拆一层（40→20+20→10+10），只丢仍超时的那半 10 条。"""
    chat = BatchChat(limit=20, poison="毒")
    plan = _run(B.blueprint_plan(chat, FakeDecision(), _docs40(poison_at=25),
                                 {"tidy": {"blueprint_batch": 40}}))
    diag = plan["diagnostics"]
    assert plan["mode"] == "blueprint" and chat.calls == 5
    assert diag["retried"] == 2 and diag["recovered"] == 30 and diag["lost"] == 10
    assert diag["errors"] == ["0:timeout"] and diag["degrade_code"] == "llm_timeout"
    assert diag["blueprint_entries"] == 30
    reason = diag["degrade_reason"]
    assert "第 1/1 批超时（180s）" in reason
    assert "恢复 30 条" in reason and "10 条候选未进入蓝图" in reason
    assert "已按成功批次出蓝图" not in reason


def test_normal_batches_do_not_retry():
    """正常路径：不触发重试，统计全零、无降级码。"""
    plan = _run(B.blueprint_plan(BatchChat(limit=100), FakeDecision(), _docs(4)))
    diag = plan["diagnostics"]
    assert diag["retried"] == 0 and diag["recovered"] == 0 and diag["lost"] == 0
    assert diag["timeout_batches"] == [] and diag["degrade_code"] == ""
    assert diag["batches"] == 1 and diag["blueprint_entries"] == 4


def test_llm_timeout_second_batch_recovers_after_split():
    """首批成功、次批超时：对半重试后两批候选都进蓝图，errors 不再记超时。"""
    docs = _docs(4)
    ids = [item.entry_id for item in docs[0]["entries"]]

    def one(eid):
        return ('{"chapters":[{"type_id":"intimate","title":"章","sections":[{"title":"节",'
                '"entry_ids":["%s"]}]}],"rewrites":[]}' % eid)

    chat = FakeChat([_blueprint_json(ids), one(ids[2]), one(ids[3])], fail_at=(2,))
    plan = _run(B.blueprint_plan(chat, FakeDecision(), docs, {"tidy": {"blueprint_batch": 2}}))
    diag = plan["diagnostics"]
    assert chat.calls == 4 and diag["batches"] == 2
    assert diag["errors"] == [] and diag["degrade_code"] == ""
    assert diag["retried"] == 1 and diag["recovered"] == 2 and diag["lost"] == 0
    assert diag["blueprint_entries"] == 4


def test_no_chat_provider_degrades_with_reason():
    plan = _run(B.blueprint_plan(None, FakeDecision(), _docs(2)))
    assert plan["mode"] == "none"
    assert plan["diagnostics"]["degrade_code"] == "no_chat_provider"
    assert "文本生成" in plan["diagnostics"]["degrade_reason"]


def test_rewrite_must_not_invent_facts():
    old = "他说明天10点在北门见面，记得带上雨伞。"
    assert B.fact_grounded("他说明天 10 点在北门见面，记得带上雨伞。", old) is True
    assert B.fact_grounded("他说明天10点在北门见面，带上12把雨伞。", old) is False
    docs = _docs(2)
    ids = [item.entry_id for item in docs[0]["entries"]]
    raw = """{"chapters":[{"type_id":"intimate","title":"章","sections":[
    {"title":"节","entry_ids":["%s","%s"]}]}],
    "rewrites":[{"entry_id":"%s","text":"%s（润色）","reason":"语序"},
    {"entry_id":"%s","text":"完全新写的9999条内容","reason":"编造"}]}""" % (
        ids[0], ids[1], ids[0], docs[0]["entries"][0].text, ids[1])
    polished = docs[0]["entries"][0].text + "（润色）"
    assert B.fact_grounded(polished, docs[0]["entries"][0].text) is True
    assert B.first_person_ok(polished)[0] is True  # 合法润色必须通过
    assert B.fact_grounded("完全新写的9999条内容", docs[0]["entries"][1].text) is False  # 编造必须拒绝
    plan = _run(B.blueprint_plan(FakeChat([raw]), FakeDecision(), docs))
    rewrites = [op for op in plan["ops"] if op["kind"] == "rewrite"]
    assert len(rewrites) == 1 and rewrites[0]["entry_ids"] == [ids[0]]
    assert plan["diagnostics"]["rewrites_rejected"] == 1


def test_structural_ops_adopt_and_rollback_keep_entry_id(store):
    docs = _docs(2)
    ids = [item.entry_id for item in docs[0]["entries"]]
    raw = ('{"chapters":[{"type_id":"intimate","title":"章","sections":'
           '[{"title":"甲","entry_ids":["%s"]},{"title":"乙","entry_ids":["%s"]}]}],'
           '"rewrites":[]}' % (ids[0], ids[1]))
    plan = _run(B.blueprint_plan(FakeChat([raw]), FakeDecision(), docs))
    ops = list(plan["ops"])
    section_ids = [op["section_id"] for op in ops if op["kind"] == "create_section"]
    ops.append({"kind": "move_entry", "entry_ids": [ids[0]], "section_id": section_ids[-1]})
    proposal = {"proposal_id": "p-struct", "status": "pending", "ops": ops}
    result = T.adopt(store, proposal)
    assert result["applied"] == len(ops)
    assert not result["rejected"]
    assert store.get_entry(ids[0]).section_id == section_ids[-1]
    assert store.get_entry(ids[0]).entry_id == ids[0]
    rollback = T.rollback_proposal(store, "p-struct")
    assert rollback["restored"] >= 1
    assert store.get_entry(ids[0]).section_id != section_ids[-1]


def test_non_pending_proposal_rejected(store):
    proposal = {"proposal_id": "p2", "status": "accepted", "ops": []}
    try:
        T.adopt(store, proposal)
    except ValueError as exc:
        assert "不能重复采纳" in str(exc)
    else:
        raise AssertionError("非 pending 方案必须拒绝采纳")
