# -*- coding: utf-8 -*-
"""可用素材目录（v61 更正版）测试：假 store 鸭子类型，不建真库、不联网。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from core import catalog_digest as CD


def _trig(words):
    return words if isinstance(words, str) else json.dumps(words or [], ensure_ascii=False)


def chapter(cid, title="章标题", order=0, triggers=None, tid="language"):
    return {"chapter_id": cid, "type_id": tid, "title": title,
            "sort_order": order, "triggers": _trig(triggers)}


def section(sid, cid, title="节标题", order=0, triggers=None, tid="language", chapter_sort=0):
    return {"section_id": sid, "chapter_id": cid, "title": title, "sort_order": order,
            "triggers": _trig(triggers), "type_id": tid, "chapter_sort": chapter_sort}


def entry(eid, cid, sid, title="条目题目", triggers=None, start=0, tid="language"):
    return {"entry_id": eid, "type_id": tid, "chapter_id": cid, "section_id": sid,
            "title": title, "source_start": start, "triggers": _trig(triggers)}


def cfg(**scene):
    conf = {"scene": {"catalog_enabled": True, "catalog_max_chars": 4000}}
    conf["scene"].update(scene)
    return conf


class FakeStore:
    """只实现 catalog_digest 用到的读接口 + 两个 kv 接口（注入探针会写 kv）。"""

    def __init__(self, chapters=(), sections=(), entries=(), types=("language",),
                 grant=None, binding=True, get_target_exc=None):
        self.chapters, self.sections, self.entries = list(chapters), list(sections), list(entries)
        self.types = [SimpleNamespace(type_id=name) for name in types]
        self.grant = ({"type_ids": ["language"], "stale_names": [], "wildcard": False,
                       "recorded": True} if grant is None else grant)
        self.binding = SimpleNamespace(umo="u") if binding else None
        self.get_target_exc = get_target_exc
        self.kv, self.queries = {}, []

    def get_target(self, umo):
        if self.get_target_exc is not None:
            raise self.get_target_exc
        return self.binding

    def resolve_grant(self, binding):
        return self.grant

    def list_types(self):
        return list(self.types)

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)

    def set_kv(self, key, value):
        self.kv[key] = value

    def _rows(self, sql, args=()):
        self.queries.append(sql)
        if "FROM chapters" in sql:
            return [row for row in self.chapters if row["type_id"] in args]
        if "FROM sections" in sql:
            return [row for row in self.sections if row["type_id"] in args]
        if "FROM entries" in sql:
            return [row for row in self.entries if row["type_id"] in args]
        return []


def sample_store():
    return FakeStore(
        chapters=[chapter("language-l1", "日常勾引与开场", 0, ["调情", "开场"]),
                  chapter("language-l2", "自然口语", 1, ["口语"])],
        sections=[section("language-l1-s1", "language-l1", "开场白", 0, ["问候"]),
                  section("language-l2-s1", "language-l2", "话轮", 0, ["节奏"], chapter_sort=1)],
        entries=[entry("language-l1-0001", "language-l1", "language-l1-s1", "不该出现的条目",
                       ["条目词"])],
    )


def test_default_switch_on_and_budget():
    assert CD.enabled({}) is True
    assert CD.enabled(None) is True
    assert CD.max_chars({}) == 4000
    assert CD.max_chars({"scene": {"catalog_max_chars": "bad"}}) == 4000
    assert CD.enabled({"scene": {"catalog_enabled": False}}) is False


def test_disabled_returns_empty():
    assert CD.build(sample_store(), cfg(catalog_enabled=False), "u") == ""


def test_no_target_or_empty_umo_returns_empty():
    assert CD.build(FakeStore(binding=False, chapters=[chapter("language-l1")]), cfg(), "u") == ""
    assert CD.build(sample_store(), cfg(), "") == ""
    assert CD.build(None, cfg(), "u") == ""


def test_no_authorized_type_returns_empty():
    grant = {"type_ids": [], "stale_names": [], "wildcard": False, "recorded": True}
    store = FakeStore(chapters=[chapter("language-l1")], grant=grant)
    assert CD.build(store, cfg(), "u") == ""


def test_chapter_then_its_sections_grouped_with_keywords():
    out = CD.build(sample_store(), cfg(), "u")
    assert out.split("\n") == [CD.HEADER, "#日常勾引与开场[调情,开场]", "##开场白[问候]",
                                "#自然口语[口语]", "##话轮[节奏]"]


def test_entries_never_queried_nor_output():
    store = sample_store()
    out = CD.build(store, cfg(), "u")
    assert "不该出现的条目" not in out and "条目词" not in out and "·" not in out
    assert not any("FROM entries" in sql for sql in store.queries)


def test_keywords_dedup_and_cap():
    raw = json.dumps(["甲", "甲", "乙", "乙", "丙", "丁", "戊", "己"], ensure_ascii=False)
    assert CD.keywords(raw) == ["甲", "乙", "丙", "丁", "戊"]
    assert CD.keywords(None) == [] and CD.keywords("") == []
    assert CD.keywords('["  ", "词"]') == ["词"]


def test_invalid_triggers_json_dropped():
    store = FakeStore(chapters=[chapter("language-l1", "章", 0, "[bad json")])
    out = CD.build(store, cfg(), "u")
    assert "#章" in out and "[" not in out.split("#章")[1]


def test_truncation_within_budget_and_marker():
    chapters = [chapter("language-c%02d" % i, "很长的章标题" * 5, i) for i in range(40)]
    sections = [section("language-c%02d-s1" % i, "language-c%02d" % i, "很长的节标题" * 4,
                        0, chapter_sort=i) for i in range(40)]
    store = FakeStore(chapters=chapters, sections=sections)
    out = CD.build(store, cfg(catalog_max_chars=200), "u")
    assert len(out) <= 200
    assert out.endswith(CD.TRUNCATED)


def test_chapters_fill_before_sections():
    chapters = [chapter("language-c%02d" % i, "章标题" * 6, i) for i in range(6)]
    sections = [section("language-c%02d-s1" % i, "language-c%02d" % i, "节标题" * 6,
                        0, chapter_sort=i) for i in range(6)]
    out = CD.build(FakeStore(chapters=chapters, sections=sections),
                   cfg(catalog_max_chars=150), "u")
    assert out.endswith(CD.TRUNCATED)
    assert "##" not in out  # 章已吃满预算，节被整体截掉


def test_switch_independent_of_scene_enabled():
    out = CD.build(sample_store(), {"scene": {"enabled": False}}, "u")
    assert out.startswith(CD.HEADER)


def test_wildcard_expands_all_types():
    store = FakeStore(
        types=("language", "intimate"),
        chapters=[chapter("language-l1", "语言章", 0, tid="language"),
                  chapter("intimate-a0", "亲密章", 0, tid="intimate")],
        grant={"type_ids": ["*"], "stale_names": [], "wildcard": True, "recorded": True})
    out = CD.build(store, cfg(), "u")
    assert "#语言章" in out and "#亲密章" in out


def test_exception_returns_empty():
    assert CD.build(FakeStore(get_target_exc=RuntimeError("boom")), cfg(), "u") == ""
    assert CD.build(SimpleNamespace(), cfg(), "u") == ""


def test_injector_appends_catalog_without_touching_system_prompt():
    from core.injection import PersonaInjector

    class Pipe:
        store = sample_store()

        async def run(self, event, req):
            return SimpleNamespace(block="", injected=[], degraded=False, reason="")

    req = SimpleNamespace(prompt="原话", system_prompt="原始系统提示", contexts=[],
                          extra_user_content_parts=[])
    event = SimpleNamespace(unified_msg_origin="u")
    injector = PersonaInjector(Pipe(), config=cfg())
    asyncio.run(injector.on_llm_request(event, req))
    texts = [part.text for part in req.extra_user_content_parts]
    assert any(CD.HEADER in text for text in texts)
    stats = injector.debug_stats()
    assert stats["catalog_chars"] > 0 and stats["chars"] == 0
    assert req.system_prompt == "原始系统提示"
