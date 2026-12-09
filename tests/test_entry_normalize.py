# -*- coding: utf-8 -*-
"""v37 入库内容质量硬闸门：人称机械归一、素材头/元话语、上游过程章、章级近似去重与落库接线。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from core import entry_normalize as N
from core import tidy as T
from core import tidy_blueprint as B

SOURCE = "女方先靠近，她会先看男方的反应，再放慢动作，等他习惯。"
NORMALIZED = "我先靠近，我会先看你的反应，再放慢动作，等你习惯。"
HEADER = "教材编号 DS-COMM-01 / 版本 v1.0 / 教材性质：理论、示例、练习与验收"


def _entry(entry_id, text, type_id="intimate"):
    return SimpleNamespace(entry_id=entry_id, type_id=type_id, chapter_id=type_id + "-a0",
                           section_id=type_id + "-a0-s01", title="标题" + entry_id[-2:],
                           text=text, summary="", role="body", source_file="a.md",
                           source_heading="章>节", source_start=0, source_end=1,
                           content_hash="h" + entry_id[-2:])


def _docs(texts, type_id="intimate"):
    entries = [_entry("%s-x-%04d" % (type_id, index + 1), text, type_id)
               for index, text in enumerate(texts)]
    return [{"source_file": "a.md", "type_id": type_id, "entries": entries,
             "chapters": [{"chapter_id": type_id + "-a0", "title": "素材章", "order": 1,
                           "sections": []}]}]


class FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)

    async def text_chat(self, prompt=None, system_prompt=None, model=None):
        return SimpleNamespace(completion_text=self.replies.pop(0), result_chain=[])


class FakeDecision:
    async def ask(self, questions, state=None):
        return {key: SimpleNamespace(probability=0.9) for key in questions}


def _run(coro):
    return asyncio.run(coro)


def _adopt(store, ops):
    proposal = T.save_proposal(store, "v37", {"ops": ops, "mode": "blueprint"}, {})
    return T.adopt(store, {"proposal_id": proposal["proposal_id"], "ops": ops})


# ---------------------------------------------------------------- 人称归一
def test_person_normalize_woman_man_to_first_and_second():
    out = N.normalize_person(SOURCE)
    assert out == NORMALIZED
    assert "我我" not in out and "你你" not in out and "女方" not in out and "男方" not in out
    assert N.person_residual(out) == []


def test_person_normalize_keeps_plural_and_other_words():
    text = "她们在聊天，他们没注意，其他人也走了，吉他手在弹，她先靠近。"
    out = N.normalize_person(text)
    assert out == "她们在聊天，他们没注意，其他人也走了，吉他手在弹，我先靠近。"
    assert N.person_residual(out) == []


def test_person_residual_flags_raw_terms():
    assert N.person_residual("女方靠近男方") == ["女方", "男方"]
    assert N.person_residual("她先看他") == ["他", "她"]
    assert N.person_residual("她们和他们都在") == []


def test_quoted_dialogue_is_whitelisted():
    assert N.normalize_person("她轻声说：“她说别急”。") == "我轻声说：“她说别急”。"
    assert N.person_residual("她轻声说：“她说别急”。") == ["她"]


def test_non_intimate_type_is_not_person_normalized():
    assert N.first_person_applies("intimate") is True
    assert N.first_person_applies("language") is False
    body, code = N.review_entry("language", "口语节奏", SOURCE)
    assert body == SOURCE and code == ""
    body2, code2 = N.review_entry("intimate", "亲密节奏", SOURCE)
    assert body2 == NORMALIZED and code2 == ""


# ---------------------------------------------------------------- 素材头/元话语
def test_material_header_blocks_upstream_header_and_meta_words():
    assert N.material_header(HEADER)
    assert N.material_header("学习目标：掌握回应技巧")
    assert N.material_header("内容由 generated 生成")
    assert N.material_header("亲密互动时先确认对方状态，语气自然，不催促。") == ""
    assert N.meta_discourse("本节你将学到三点") == "本节你将学到"
    body, code = N.review_entry("language", "首条", HEADER)
    assert body == HEADER and code.startswith("material_header:")


def test_upstream_process_chapter_rejects_real_titles():
    for title in ("接入、排障与延伸阅读", "对照演练与质量验收", "附录", "使用说明"):
        assert N.upstream_process_chapter(title), title
    for title in ("亲密节奏", "靠近与回应"):
        assert N.upstream_process_chapter(title) == ""


# ---------------------------------------------------------------- 章级近似去重
def test_chapter_dedupe_merges_real_near_duplicate_names():
    first = N.chapter_dedupe(["内射后的腔内感觉", "腔内余韵"])
    assert first["keep"] == ["内射后的腔内感觉"]
    assert first["merged"] == {"腔内余韵": "内射后的腔内感觉"}
    second = N.chapter_dedupe(["正面与骑乘", "正面与侧卧"])
    assert second["keep"] == ["正面与骑乘"]
    assert second["merged"] == {"正面与侧卧": "正面与骑乘"}
    assert N.name_similarity("正面与骑乘", "正面与侧卧") >= 0.8
    assert N.name_similarity("亲密回应", "沟通场景") < 0.8


def test_chapter_dedupe_is_deterministic_and_idempotent():
    titles = ["正面与骑乘", "正面与侧卧", "节奏控制", "内射后的腔内感觉", "腔内余韵"]
    first = N.chapter_dedupe(titles)
    assert N.chapter_dedupe(titles) == first
    assert N.chapter_dedupe(first["keep"]) == {"keep": first["keep"], "merged": {}}


# ---------------------------------------------------------------- 落库/蓝图接线
def test_gate_entry_rejects_residual_when_normalization_fails(monkeypatch):
    monkeypatch.setattr(N, "normalize_person", lambda text: text)
    stats = {}
    op = {"kind": "create", "entry": {"type_id": "intimate", "title": "", "text": SOURCE}}
    passed, code = N.gate_entry(op, stats)
    assert passed is False and code.startswith("person_residual:")
    assert stats["rejected_person"] == 1


def test_adopt_normalizes_person_and_rejects_material(store):
    ops = [
        {"kind": "create_chapter", "chapter_id": "intimate-v37", "type_id": "intimate",
         "title": "亲密回应", "order": 1, "triggers": []},
        {"kind": "create", "entry": {"entry_id": "intimate-v37-0001", "type_id": "intimate",
                                     "chapter_id": "intimate-v37", "section_id": "",
                                     "title": "靠近", "text": SOURCE, "triggers": ["靠近"]}},
        {"kind": "create", "entry": {"entry_id": "intimate-v37-0002", "type_id": "intimate",
                                     "chapter_id": "intimate-v37", "section_id": "",
                                     "title": "素材", "text": HEADER, "triggers": ["素材"]}},
    ]
    result = _adopt(store, ops)
    assert store.get_entry("intimate-v37-0001").text == NORMALIZED
    assert store.get_entry("intimate-v37-0002") is None
    assert result["diagnostics"]["rejected_material"] == 1
    assert result["diagnostics"]["rejected_person"] == 0


def test_blueprint_merges_duplicate_chapters_and_drops_upstream_process_chapter():
    texts = ["内射之后我会先停留片刻，感受身体的反应，等呼吸平稳再回应。",
             "余韵阶段我会放慢节奏，抱着对方不说话，等呼吸自然下来。",
             "正面进入时我会先确认对方状态，语气自然，不催促对方。",
             "侧卧时我会放慢动作，等对方回应再继续，保持呼吸平稳。",
             "接入排障时我会先看提示，再逐条核对，最后给出使用建议。"]
    docs = _docs(texts)
    ids = [entry.entry_id for entry in docs[0]["entries"]]
    chapters = [
        {"type_id": "intimate", "title": "内射后的腔内感觉",
         "sections": [{"title": "节奏", "entry_ids": ids[0:2]}]},
        {"type_id": "intimate", "title": "腔内余韵",
         "sections": [{"title": "余韵", "entry_ids": ids[2:4]}]},
        {"type_id": "intimate", "title": "接入、排障与延伸阅读",
         "sections": [{"title": "排障", "entry_ids": [ids[4]]}]},
    ]
    raw = json.dumps({"chapters": chapters, "rewrites": []}, ensure_ascii=False)
    plan = _run(B.blueprint_plan(FakeChat([raw]), FakeDecision(), docs))
    assert plan["mode"] == "blueprint", plan["diagnostics"]
    titles = [op["title"] for op in plan["ops"] if op["kind"] == "create_chapter"]
    assert titles == ["内射后的腔内感觉"]
    creates = [op for op in plan["ops"] if op["kind"] == "create"]
    assert len(creates) == 4
    assert plan["diagnostics"]["chapters_deduped"] == 1
    assert plan["diagnostics"]["chapters_rejected"] == 1
    assert creates[0]["entry"]["text"].endswith("回应。")
