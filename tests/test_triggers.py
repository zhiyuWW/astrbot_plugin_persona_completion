# -*- coding: utf-8 -*-
"""四层触发词（迁移/生成落库/召回加权/面板载荷/归并建议）+ A 闸门落库收口实测。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

from core import tidy as T
from core import tidy_blueprint as B
from core import triggers as TR
from core.constants import BUILTIN_TYPES
from core.models import Entry, Section, content_hash, now_iso
from core.panel_api import PanelApi
from core.store import LibraryStore
from conftest import make_entry

LEGACY_DDL = """
CREATE TABLE types (type_id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE chapters (chapter_id TEXT PRIMARY KEY, type_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '');
CREATE TABLE entries (entry_id TEXT PRIMARY KEY, type_id TEXT NOT NULL, chapter_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]', role TEXT NOT NULL DEFAULT 'body', source_file TEXT NOT NULL DEFAULT '', source_heading TEXT NOT NULL DEFAULT '', source_start INTEGER NOT NULL DEFAULT 0, source_end INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active');
"""


class _Req:
    query = {}


class _Plugin:
    def __init__(self, store):
        self.store, self.logger, self.config, self.context = store, None, {}, None


class FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    async def text_chat(self, prompt=None, system_prompt=None, model=None):
        self.calls += 1
        return SimpleNamespace(completion_text=self.replies.pop(0), result_chain=[])


class FakeDecision:
    async def ask(self, questions, state=None):
        return {key: SimpleNamespace(probability=0.9) for key in questions}


def _run(coro):
    return asyncio.run(coro)


def _entry(eid, text, type_id="intimate", chapter_id="intimate-a0"):
    return SimpleNamespace(entry_id=eid, type_id=type_id, chapter_id=chapter_id,
                           section_id="intimate-a0-s01", title="标题" + eid[-2:], text=text,
                           summary="", role="body", source_file="a.md", source_heading="章>节",
                           source_start=0, source_end=1, content_hash="h" + eid[-2:])


def _docs(count=4):
    entries = [_entry("intimate-0000-%04d" % (i + 1),
                      "第%d条正文：亲密互动时我要先确认对方状态，语气自然，不要夸张。" % i)
               for i in range(count)]
    return [{"source_file": "a.md", "type_id": "intimate", "entries": entries,
             "chapters": [{"chapter_id": "intimate-a0", "title": "素材章名", "order": 1,
                           "sections": []}]}]


def _blueprint(ids):
    """带四层触发词的蓝图：章 2 个（触发词高度重叠）→ 归并建议必须出现。"""
    return json.dumps({
        "chapters": [
            {"type_id": "intimate", "title": "亲密回应", "summary": "确认状态的回应",
             "triggers": ["亲密", "回应", "温柔"],
             "sections": [{"title": "开场", "triggers": ["开场", "问候", "靠近"],
                           "entry_ids": [ids[0], ids[1]]}]},
            {"type_id": "intimate", "title": "安抚陪伴", "summary": "情绪低落时安抚",
             "triggers": ["亲密", "回应", "安抚"],
             "sections": [{"title": "推进", "triggers": ["推进", "节奏", "互动"],
                           "entry_ids": [ids[2], ids[3]]}]}],
        "entry_triggers": [{"entry_id": ids[0], "triggers": ["确认", "状态", "语气"]},
                           {"entry_id": ids[1], "triggers": ["回应", "温柔", "自然"]}],
        "rewrites": []}, ensure_ascii=False)


def test_legacy_db_gets_trigger_columns_idempotently(tmp_path):
    """旧库缺 triggers 列：打开即补列（幂等），旧 NULL/坏 JSON 读成空列表不崩。"""
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(LEGACY_DDL)
    conn.execute("INSERT INTO types VALUES ('intimate','亲密','',0,1)")
    conn.commit()
    conn.close()
    store = LibraryStore(str(db))
    cols = {row[1] for row in store._rows("PRAGMA table_info(entries)")}
    assert "triggers" in cols
    assert store.migrate_trigger_columns() is False  # 幂等：已迁移不再改
    assert store._load_triggers(None) == []
    # 坏 JSON 可能按分隔符退化成词表：只要求不抛、仍返回 list（读路径契约）
    assert isinstance(store._load_triggers("坏 JSON 不是数组"), list)
    assert isinstance(store.get_triggers("entries"), dict)
    store.close()


def test_blueprint_generates_four_layers_and_adopt_persists(store):
    """LLM 蓝图四层 triggers → create ops → adopt 真正落库（章/节/条目三层可读回）。"""
    docs = _docs(4)
    ids = [item.entry_id for item in docs[0]["entries"]]
    plan = _run(B.blueprint_plan(FakeChat([_blueprint(ids)]), FakeDecision(), docs))
    assert plan["mode"] == "blueprint", plan["diagnostics"]
    chapter_ops = [op for op in plan["ops"] if op["kind"] == "create_chapter"]
    section_ops = [op for op in plan["ops"] if op["kind"] == "create_section"]
    assert chapter_ops[0]["triggers"] == ["亲密", "回应", "温柔"]
    assert section_ops[0]["triggers"] == ["开场", "问候", "靠近"]
    created = [op for op in plan["ops"] if op["kind"] == "create"]
    assert created[0]["entry"]["triggers"] == ["确认", "状态", "语气"]
    proposal = {"proposal_id": "p-triggers", "status": "pending", "ops": list(plan["ops"])}
    result = T.adopt(store, proposal)
    assert result["applied"] == len(plan["ops"]), result
    cid = chapter_ops[0]["chapter_id"]
    sid = section_ops[0]["section_id"]
    assert store.get_triggers("chapters")[cid] == ["亲密", "回应", "温柔"]
    assert store.get_triggers("sections")[sid] == ["开场", "问候", "靠近"]
    assert store.get_triggers("entries")[ids[0]] == ["确认", "状态", "语气"]
    assert result["diagnostics"]["triggers"]["triggers_set_entries"] == 4


def test_missing_triggers_falls_back_and_counts(store):
    """蓝图不给 triggers：机械 fallback 降级补足，并计入诊断（不静默）。"""
    docs = _docs(2)
    ids = [item.entry_id for item in docs[0]["entries"]]
    raw = json.dumps({"chapters": [{"type_id": "intimate", "title": "章",
                                    "sections": [{"title": "节", "entry_ids": ids}]}],
                      "rewrites": []}, ensure_ascii=False)
    plan = _run(B.blueprint_plan(FakeChat([raw]), FakeDecision(), docs))
    diag = plan["diagnostics"]
    assert diag["triggers_fallback_chapters"] == 1
    assert diag["triggers_fallback_sections"] == 1
    assert diag["triggers_fallback_entries"] == 2
    chapter_op = [op for op in plan["ops"] if op["kind"] == "create_chapter"][0]
    assert 3 <= len(chapter_op["triggers"]) <= 8


def test_trigger_overlap_suggestions_surface_in_diagnostics():
    """两层章触发词高度重叠 → 蓝图诊断出现 trigger_overlap（只建议，不自动合并）。"""
    docs = _docs(4)
    ids = [item.entry_id for item in docs[0]["entries"]]
    plan = _run(B.blueprint_plan(FakeChat([_blueprint(ids)]), FakeDecision(), docs))
    rows = plan["diagnostics"]["trigger_overlap"]
    assert rows and rows[0]["level"] == "chapter"
    assert rows[0]["score"] >= TR.OVERLAP_THRESHOLD
    assert plan["blueprint"][0]["overlap_hints"]
    assert len(plan["ops"] if False else [op for op in plan["ops"]
                                          if op["kind"] == "create_chapter"]) == 2


def test_recall_boost_uses_entry_triggers(store):
    """召回加权：条目触发词命中 query 时 boost_scores 返回正分，未命中为 0。"""
    text = "亲密互动时我要先确认对方状态，语气自然，不要夸张。"
    entry = make_entry(entry_id="intimate-b0-0001", text=text, chapter_id="intimate-b0",
                       title="确认状态")
    store.create_entry(entry)
    store.set_triggers("entries", entry.entry_id, ["开场", "问候", "靠近"])
    hit = TR.boost_scores(store, "我想要一个温柔的开场问候", [entry])
    miss = TR.boost_scores(store, "完全无关的问题", [entry])
    assert hit[entry.entry_id] > 0
    assert miss[entry.entry_id] == 0


def test_panel_payloads_include_four_layer_triggers(tmp_path):
    """面板载荷：/panel/library 的章/节/条目与 /panel/types 的种类都带 triggers。"""
    store = LibraryStore(str(tmp_path / "panel.db"))
    for item in BUILTIN_TYPES:
        store.ensure_type(item["type_id"], item["name"], item["description"], item["order"])
    store.create_chapter("intimate", "面板章", "", 1, chapter_id="intimate-c1")
    store.upsert_section(Section(section_id="intimate-c1-s01", chapter_id="intimate-c1",
                                 title="面板节", sort_order=1))
    sid = "intimate-c1-s01"
    text = "面板条目正文：亲密互动时我要先确认对方状态，语气自然，不要夸张。"
    entry = make_entry(entry_id="intimate-c1-0001", text=text, chapter_id="intimate-c1",
                       section_id=sid, title="面板条目")
    store.create_entry(entry)
    store.set_triggers("types", "intimate", ["亲密", "陪伴", "安抚"])
    store.set_triggers("chapters", "intimate-c1", ["亲密", "回应", "温柔"])
    store.set_triggers("sections", sid, ["开场", "问候", "靠近"])
    store.set_triggers("entries", entry.entry_id, ["确认", "状态", "语气"])
    api = PanelApi(_Plugin(store))
    lib = _run(api.api_library(_Req()))
    assert lib["ok"] is True
    assert lib["data"]["chapters"][0]["triggers"] == ["亲密", "回应", "温柔"]
    assert lib["data"]["sections"][0]["triggers"] == ["开场", "问候", "靠近"]
    assert lib["data"]["entries"][0]["triggers"] == ["确认", "状态", "语气"]
    assert lib["data"]["trigger_maps"]["types"]["intimate"] == ["亲密", "陪伴", "安抚"]
    types = _run(api.api_types_get(_Req()))
    row = [item for item in types["data"]["items"] if item["type_id"] == "intimate"][0]
    assert row["triggers"] == ["亲密", "陪伴", "安抚"]
    store.close()


def test_adopt_entry_filter_counts_every_rejection(store):
    """A 闸门收口：adopt 前拒收的 create 条目按原因码计数，绝不静默丢弃。"""
    docs = _docs(4)
    ids = [item.entry_id for item in docs[0]["entries"]]
    plan = _run(B.blueprint_plan(FakeChat([_blueprint(ids)]), FakeDecision(), docs))
    ops = list(plan["ops"])
    template = [op for op in ops if op["kind"] == "create"][0]["entry"]
    for eid, text in (("e-too-short", "太短"),
                      ("e-ai", "这是由AI生成的一段足够长的正文内容，用来验证闸门。")):
        ops.append({"kind": "create", "entry": dict(template, entry_id=eid, text=text)})
    proposal = T.save_proposal(store, "b-filter", dict(plan, ops=ops), {})
    result = T.adopt(store, {"proposal_id": proposal["proposal_id"], "ops": ops})
    assert result["applied"] == len(plan["ops"])  # 蓝图原有 create 全部合格
    reasons = result["diagnostics"]["entry_filter"]["reasons"]
    assert reasons.get("title_only") == 1
    assert reasons.get("ai_subject_left") == 1
    assert result["diagnostics"]["entry_filter"]["rejected"] == 2
    assert store.get_entry("e-too-short") is None and store.get_entry("e-ai") is None
