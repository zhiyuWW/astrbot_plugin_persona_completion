# -*- coding: utf-8 -*-
"""四层触发词分层评分（v30）：逐层独立、无深度衰减、泛词抑制、上行命中扩散、召回融合。"""
from __future__ import annotations

import asyncio

from core import recall_layers as RL
from core import triggers as TR
from core.recall import RecallEngine
from conftest import make_entry


def _run(coro):
    return asyncio.run(coro)


def _intimate(store, entry_id="intimate-a0-0001", text="普通正文。", **kw):
    kw.setdefault("type_id", "intimate")
    kw.setdefault("chapter_id", "intimate-a0")
    entry = make_entry(entry_id=entry_id, text=text, **kw)
    store.create_entry(entry)
    return entry


def _eligible(store, type_id="intimate"):
    return store.list_entries(type_id=type_id)


def _row(layers, layer, row_id):
    return [row for row in layers[layer] if row["id"] == row_id][0]


def test_score_layers_shape_and_layer_independence(store):
    """返回四层结构（id/name/score/hits/depth）；每层分数只由本层触发器决定。"""
    store.set_triggers("types", "intimate", ["亲密", "陪伴", "安抚"])
    entry = _intimate(store, text="睡前要轻声说话，晚安。")
    store.set_triggers("entries", entry.entry_id, ["睡前", "晚安", "安抚"])
    layers = TR.score_layers(store, "今天想要一点亲密", entries=_eligible(store))
    assert set(layers) == {"types", "chapters", "sections", "entries"}
    type_row = _row(layers, "types", "intimate")
    assert type_row["score"] == 1.0 and type_row["hits"] and type_row["depth"] == 0
    entry_row = _row(layers, "entries", entry.entry_id)
    assert entry_row["score"] == 0.0 and entry_row["depth"] == 3  # 仅看条目自身触发器
    assert entry_row["name"] == "测试标题"


def test_same_trigger_equal_score_across_layers(store):
    """同一触发词在种类层与条目层得分相同：不乘深度衰减系数。"""
    store.set_triggers("types", "intimate", ["睡前", "晚安", "轻声"])
    entry = _intimate(store, text="睡前轻声说话。")
    store.set_triggers("entries", entry.entry_id, ["睡前", "晚安", "轻声"])
    layers = TR.score_layers(store, "今晚睡前", entries=_eligible(store))
    assert _row(layers, "types", "intimate")["score"] == 1.0
    assert _row(layers, "entries", entry.entry_id)["score"] == 1.0


def test_generic_words_do_not_trigger(store):
    """泛词（每轮/决策/对话/聊天/用户/内容）单独出现不误触发。"""
    store.set_triggers("types", "intimate", ["每轮", "决策", "对话"])
    entry = _intimate(store, text="每轮决策都要和用户对话聊天内容。")
    store.set_triggers("entries", entry.entry_id, ["聊天", "用户", "内容"])
    query = "每轮决策都要和用户对话聊天内容"
    layers = TR.score_layers(store, query, entries=_eligible(store))
    assert all(row["score"] < 0.5 for rows in layers.values() for row in rows)
    assert TR.boost_scores(store, query, _eligible(store))[entry.entry_id] == 0.0


def test_specific_words_trigger(store):
    """具体词（她害羞/冷场）能触发对应条目层，且不误伤种类层。"""
    store.set_triggers("types", "intimate", ["睡前", "晚安", "安抚"])
    entry = _intimate(store, text="她害羞时不敢看我，气氛容易冷场。")
    store.set_triggers("entries", entry.entry_id, ["她害羞", "冷场", "脸红"])
    for query in ("她害羞得不敢看我", "刚才突然冷场了"):
        layers = TR.score_layers(store, query, entries=_eligible(store))
        assert _row(layers, "entries", entry.entry_id)["score"] >= 0.9, query
        assert _row(layers, "types", "intimate")["score"] == 0.0, query


def test_type_hit_expands_all_entries_in_type(store):
    """种类命中（≥0.5）⇒ 该种类下全部条目进候选；章/节/条目分数只影响排序。"""
    store.set_triggers("types", "intimate", ["亲密", "陪伴", "安抚"])
    ids = []
    for index in range(3):
        entry = _intimate(store, entry_id="intimate-a0-000%d" % (index + 1),
                          text="普通正文第%d条。" % index)
        ids.append(entry.entry_id)
    bundle = RL.build_layer_bundle(store, "想被安抚", _eligible(store), config={})
    assert bundle["hit"] is True
    assert set(bundle["expanded"]) == set(ids)
    assert all(bundle["by_entry"][eid]["layer_scores"]["entry_score"] == 0.0 for eid in ids)


def test_chapter_hit_expands_only_its_entries(store):
    """章命中只扩散该章条目，不把其他章一起带进候选。"""
    store.create_chapter("intimate", "开场章", "", 1, chapter_id="intimate-a0")
    store.create_chapter("intimate", "安抚章", "", 2, chapter_id="intimate-b0")
    store.set_triggers("chapters", "intimate-a0", ["开场", "问候", "靠近"])
    store.set_triggers("chapters", "intimate-b0", ["安抚", "陪伴", "低落"])
    first = _intimate(store, entry_id="intimate-a0-0001", chapter_id="intimate-a0", text="开场问候正文。")
    _intimate(store, entry_id="intimate-b0-0001", chapter_id="intimate-b0", text="安抚陪伴正文。")
    bundle = RL.build_layer_bundle(store, "需要一个温柔的开场", _eligible(store), config={})
    assert bundle["expanded"] == [first.entry_id]


def test_recall_candidates_carry_layer_scores_and_hits(store):
    """召回候选带 layer_scores 四键与 trigger_hits；融合分 = 原相似度 + 四层和。"""
    store.set_triggers("types", "intimate", ["亲密", "陪伴", "安抚"])
    entry = _intimate(store, text="睡前要轻声说话，晚安。")
    store.set_triggers("entries", entry.entry_id, ["睡前", "晚安", "轻声"])
    engine = RecallEngine(store, None, config={})
    result = _run(engine.recall("今晚睡前想被安抚", {"allowed_types": ["intimate"]}, limit=5, pool=10))
    candidate = [item for item in result if item.entry_id == entry.entry_id][0]
    assert set(candidate.layer_scores) == {"type_score", "chapter_score", "section_score", "entry_score"}
    assert candidate.layer_scores["type_score"] == 1.0
    assert candidate.layer_scores["entry_score"] == 1.0
    assert candidate.layer_scores["chapter_score"] == 0.0
    assert {hit["layer"] for hit in candidate.trigger_hits} == {"types", "entries"}
    assert candidate.score >= 2.0


def test_no_layer_hit_keeps_semantic_recall(store):
    """全部层都未命中 ⇒ 退回既有语义/词法召回，不得让召回变空。"""
    store.set_triggers("types", "intimate", ["睡前", "晚安", "轻声"])
    entry = _intimate(store, text="对方说很累的时候，先安抚情绪再推进话题。")
    bundle = RL.build_layer_bundle(store, "他说很累", _eligible(store), config={})
    assert bundle["hit"] is False and bundle["expanded"] == []
    engine = RecallEngine(store, None, config={})
    result = _run(engine.recall("他说很累", {"allowed_types": ["intimate"]}, limit=5, pool=10))
    assert [item.entry_id for item in result] == [entry.entry_id]
    assert result[0].layer_scores["entry_score"] == 0.0


def test_layer_scoring_does_not_cross_authorized_types(store):
    """跨窗口隔离底线：未授权种类即便触发词命中也不进候选。"""
    store.set_triggers("types", "intimate", ["亲密", "陪伴", "安抚"])
    _intimate(store, text="共同内容基础")
    store.create_entry(make_entry(entry_id="language-a0-0001", type_id="language",
                                  chapter_id="language-a0", text="共同内容基础"))
    engine = RecallEngine(store, None, config={})
    ids = [item.entry_id for item in
           _run(engine.recall("亲密陪伴", {"allowed_types": ["intimate"]}, limit=5, pool=10))]
    assert ids == ["intimate-a0-0001"]


def test_threshold_and_generic_words_configurable(store):
    """命中阈值与静态泛词表都可配置：抬高阈值/把具体词设成泛词即不命中。"""
    store.set_triggers("types", "intimate", ["睡前", "晚安", "轻声"])
    _intimate(store, text="睡前轻声说话。")
    entries = _eligible(store)
    assert RL.build_layer_bundle(store, "睡前", entries, config={})["hit"] is True
    assert RL.build_layer_bundle(store, "睡前", entries,
                                 config={"retrieval": {"trigger_threshold": 1.01}})["hit"] is False
    custom = {"retrieval": {"trigger_generic_words": "睡前,晚安"}}
    layers = TR.score_layers(store, "睡前", entries=entries, config=custom)
    assert _row(layers, "types", "intimate")["score"] == 0.0


def test_type_ids_filter_and_boost_compat(store):
    """type_ids 限定评分范围；boost_scores 兼容层仍返回 0..1 且内部走新实现。"""
    store.set_triggers("types", "intimate", ["亲密", "陪伴", "安抚"])
    entry = _intimate(store, text="普通正文。")
    scored = TR.score_layers(store, "亲密", type_ids=["intimate"])
    assert scored["types"] and all(row["type_id"] == "intimate" for row in scored["types"])
    assert TR.score_layers(store, "亲密", type_ids=["__absent__"])["types"] == []
    boost = TR.boost_scores(store, "亲密想被安抚", _eligible(store))
    assert 0.0 < boost[entry.entry_id] <= 1.0
