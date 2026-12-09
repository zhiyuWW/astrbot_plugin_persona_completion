# -*- coding: utf-8 -*-
"""入库质量（生成侧）闸门测试：元话语、章级过滤、人称规则改写校验、提示词时间戳同步。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from core import entry_filter as F
from core import prompt_store as S
from core import tidy as T
from core import tidy_blueprint as B


def _entry(eid, text, type_id="intimate", chapter_id="intimate-a0"):
    return SimpleNamespace(entry_id=eid, type_id=type_id, chapter_id=chapter_id,
                           section_id="intimate-a0-s01", title="标题" + eid[-2:], text=text,
                           summary="", role="body", source_file="a.md", source_heading="章>节",
                           source_start=0, source_end=1, content_hash="h" + eid[-2:])


def _docs(texts):
    entries = [_entry("intimate-x-%04d" % (index + 1), text) for index, text in enumerate(texts)]
    return [{"source_file": "a.md", "type_id": "intimate", "entries": entries,
             "chapters": [{"chapter_id": "intimate-a0", "title": "素材章", "order": 1,
                           "sections": []}]}]


class FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    async def text_chat(self, prompt=None, system_prompt=None, model=None):
        self.prompts.append(str(prompt or ""))
        return SimpleNamespace(completion_text=self.replies.pop(0), result_chain=[])


class FakeDecision:
    async def ask(self, questions, state=None):
        return {key: SimpleNamespace(probability=0.9) for key in questions}


def _run(coro):
    return asyncio.run(coro)


def _blueprint(chapters, rewrites=None):
    return ('{"chapters":%s,"rewrites":%s}'
            % (chapters, rewrites or "[]"))


def _section(title, ids):
    return '{"title":"%s","entry_ids":%s}' % (title, ids)


# ---------------------------------------------------------------- 元话语闸门
def test_meta_discourse_hit_is_rejected():
    ok, code = F.screen("本节你将学到",
                        "本节你将学到如何回应对方，练习三次即可掌握这套沟通技巧。")
    assert ok is False and code == "meta_discourse"


def test_meta_discourse_miss_allows_normal_guidance():
    text = "亲密互动时先确认对方状态，语气自然，不催促；对方犹豫时放慢节奏，等回应再继续。"
    assert F.screen("确认状态", text) == (True, "")


def test_meta_discourse_words_are_configurable():
    before = F.words()
    try:
        F.configure(meta_words=("开篇导语",))
        assert F.meta_discourse_hit("开篇导语：先写一段过程") == "开篇导语"
        ok, code = F.screen("开篇导语", "开篇导语里写的是完整过程，正文足够长，可以被读取和判断。")
        assert ok is False and code == "meta_discourse"
    finally:
        F.configure(meta_words=before["meta"], chapter_words=before["chapter"])


# ---------------------------------------------------------------- 章级过滤
def test_chapter_words_block_curriculum_chapters():
    for title in ("沟通训练总纲", "总纲", "前言", "目录", "使用边界", "训练总纲", "概述", "序章"):
        assert F.chapter_blocked(title), title
    for title in ("亲密回应", "秩序", "沟通场景", "确认状态"):
        assert F.chapter_blocked(title) == "", title


def test_chapter_words_are_configurable():
    before = F.words()
    try:
        F.configure(chapter_words=("附录",))
        assert F.chapter_blocked("附录：延伸阅读") == "附录"
        assert F.chapter_blocked("总纲") == ""  # 词表被整体替换后不再命中
    finally:
        F.configure(meta_words=before["meta"], chapter_words=before["chapter"])


def test_blueprint_drops_blocked_chapter_and_counts_it():
    docs = _docs(["亲密互动时我要先确认对方状态，语气自然，不催促对方。",
                  "靠近之前先观察对方的表情，确认放松后再继续互动。"])
    ids = [entry.entry_id for entry in docs[0]["entries"]]
    raw = _blueprint("[{\"type_id\":\"intimate\",\"title\":\"沟通训练总纲\","
                     "\"sections\":[%s]}, {\"type_id\":\"intimate\","
                     "\"title\":\"亲密回应\",\"sections\":[%s]}]"
                     % (_section("训练目标", '[\"%s\"]' % ids[0]),
                        _section("开场", '[\"%s\"]' % ids[1])))
    plan = _run(B.blueprint_plan(FakeChat([raw]), FakeDecision(), docs))
    assert plan["mode"] == "blueprint", plan["diagnostics"]
    titles = [op["title"] for op in plan["ops"] if op["kind"] == "create_chapter"]
    assert titles == ["亲密回应"]
    diagnostics = plan["diagnostics"]
    assert diagnostics["chapters_rejected"] == 1
    assert diagnostics["rejected_chapter_titles"] == ["沟通训练总纲"]


def test_adopt_skips_whole_blocked_chapter(store):
    ops = [
        {"kind": "create_chapter", "chapter_id": "intimate-b01", "type_id": "intimate",
         "title": "沟通训练总纲", "order": 1, "triggers": []},
        {"kind": "create_section", "section_id": "intimate-b01-s01",
         "chapter_id": "intimate-b01", "title": "训练目标", "order": 1, "triggers": []},
        {"kind": "create", "entry": {"entry_id": "intimate-b01-0001", "type_id": "intimate",
                                     "chapter_id": "intimate-b01",
                                     "section_id": "intimate-b01-s01", "title": "确认状态",
                                     "text": "亲密互动时我要先确认对方状态，语气自然，不催促对方。",
                                     "triggers": ["确认", "状态", "语气"]}},
    ]
    proposal = T.save_proposal(store, "b-chap", {"ops": ops, "mode": "blueprint"}, {})
    result = T.adopt(store, {"proposal_id": proposal["proposal_id"], "ops": ops})
    assert result["applied"] == 0
    assert result["diagnostics"]["chapters_rejected"] == 1
    assert result["diagnostics"]["rejected_chapter_titles"] == ["沟通训练总纲"]
    assert store.get_entry("intimate-b01-0001") is None
    assert store.get_chapter("intimate-b01") is None


def test_adopt_counts_meta_discourse_rejection(store):
    ops = [{"kind": "create", "entry": {
        "entry_id": "intimate-b02-0001", "type_id": "intimate", "chapter_id": "intimate-b02",
        "title": "学习目标",
        "text": "学习目标：掌握回应技巧，练习三次即可熟练使用这套沟通方法。",
        "triggers": ["学习", "目标", "练习"]}}]
    proposal = T.save_proposal(store, "b-meta", {"ops": ops, "mode": "blueprint"}, {})
    result = T.adopt(store, {"proposal_id": proposal["proposal_id"], "ops": ops})
    reasons = result["diagnostics"]["entry_filter"]["reasons"]
    assert reasons.get("meta_discourse") == 1
    assert store.get_entry("intimate-b02-0001") is None


# ---------------------------------------------------------------- 人称改写校验
def test_person_rewrite_normalizes_woman_and_man():
    source = "女方先靠近，她会先看他的反应，再放慢动作，等他习惯。"
    rewrite = "我先靠近，我会先看你的反应，再放慢动作，等你习惯。"
    docs = _docs([source])
    eid = docs[0]["entries"][0].entry_id
    raw = _blueprint("[{\"type_id\":\"intimate\",\"title\":\"亲密回应\","
                     "\"sections\":[%s]}]" % _section("开场", '[\"%s\"]' % eid),
                     rewrites='[{"entry_id":"%s","text":"%s","reason":"人称归一"}]' % (eid, rewrite))
    chat = FakeChat([raw, '{"rewrites":[]}'])
    plan = _run(B.blueprint_plan(chat, FakeDecision(), docs))
    rewrites = [op for op in plan["ops"] if op["kind"] == "rewrite"]
    assert rewrites and rewrites[0]["text"] == rewrite
    assert "女方" not in rewrites[0]["text"] and "她" not in rewrites[0]["text"]
    assert "你" in rewrites[0]["text"]
    assert plan["diagnostics"]["person_rejected"] == 0
    passed, _reasons = F.person_ok("我先靠近，我会先看你的反应。",
                                   "男方先靠近，他会看她的反应。")
    assert passed is True


def test_person_rewrite_with_residue_is_rejected():
    source = "女方先靠近，她会先看他的反应，再放慢动作，等他习惯。"
    rewrite = "我先靠近，我会先看他的反应，再放慢动作，女方也要被照顾。"
    docs = _docs([source])
    eid = docs[0]["entries"][0].entry_id
    raw = _blueprint("[{\"type_id\":\"intimate\",\"title\":\"亲密回应\","
                     "\"sections\":[%s]}]" % _section("开场", '[\"%s\"]' % eid),
                     rewrites='[{"entry_id":"%s","text":"%s","reason":"润色"}]' % (eid, rewrite))
    plan = _run(B.blueprint_plan(FakeChat([raw, '{"rewrites":[]}']), FakeDecision(), docs))
    assert not [op for op in plan["ops"] if op["kind"] == "rewrite"]
    assert plan["diagnostics"]["person_rejected"] == 1
    assert plan["diagnostics"]["person_reasons"].get("person_residue") == 1


def test_person_ok_rejects_ai_self_reference():
    passed, reasons = F.person_ok("我会先确认状态，本助手会放慢动作。", "她先靠近，再放慢动作。")
    assert passed is False and "ai_subject_left" in reasons


# ---------------------------------------------------------------- 提示词
def test_blueprint_prompt_carries_person_and_gate_rules(tmp_path, store):
    info = S.load(store, "tidy", tmp_path)
    docs = _docs(["亲密互动时我要先确认对方状态，语气自然，不催促对方。"])
    eid = docs[0]["entries"][0].entry_id
    raw = _blueprint("[{\"type_id\":\"intimate\",\"title\":\"亲密回应\","
                     "\"sections\":[%s]}]" % _section("开场", '[\"%s\"]' % eid))
    chat = FakeChat([raw])
    _run(B.blueprint_plan(chat, FakeDecision(), docs, prompt_info=info))
    prompt = chat.prompts[0]
    for word in ("女方", "男方", "元话语", "总纲", "AI"):
        assert word in prompt, word


def test_content_norms_defaults_carry_person_and_gate_rules():
    text = S.default_text("norms")
    for word in ("女方", "男方", "AI", "元话语", "总纲", "我", "你"):
        assert word in text, word


def test_plugin_default_update_wins_when_never_edited(tmp_path, store, monkeypatch):
    S.seed(store, "norms", tmp_path)
    original = S.default_text
    monkeypatch.setattr(S, "default_text",
                        lambda name: original(name) + "\n新增规则：女方一律写作我。")
    info = S.load(store, "norms", tmp_path)
    assert "新增规则" in info["text"]
    assert info["source"] == "default"


def test_panel_edit_survives_plugin_default_update(tmp_path, store, monkeypatch):
    S.seed(store, "norms", tmp_path)
    current = S.load(store, "norms", tmp_path)
    S.save(store, "norms", tmp_path, current["text"] + "\n用户自定义：称呼用宝贝。",
           base_updated_at=current["updated_at"])
    original = S.default_text
    monkeypatch.setattr(S, "default_text",
                        lambda name: original(name) + "\n新增规则：女方一律写作我。")
    info = S.load(store, "norms", tmp_path)
    assert "用户自定义" in info["text"]
    assert "新增规则" not in info["text"]
