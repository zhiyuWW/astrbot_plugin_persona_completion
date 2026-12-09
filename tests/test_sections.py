# -*- coding: utf-8 -*-
"""四层结构（章→节→条目）与边界等级维度删除的回归测试。"""
import sqlite3

from core import models as M
from core.store import LibraryStore
from core.store_sections import SectionsMixin  # noqa: F401  （确认混入类可导入）
from core.text_normalize import normalize_heading, strip_structure_markers


def _store(tmp_path):
    return LibraryStore(str(tmp_path / "lib.db"))


def _entry(entry_id, chapter_id, type_id="intimate", heading="", text="正文"):
    return M.Entry(entry_id=entry_id, type_id=type_id, chapter_id=chapter_id,
                   title="标题" + entry_id, text=text, source_heading=heading)


def test_sections_crud_and_entry_section_id(tmp_path):
    store = _store(tmp_path)
    store.create_chapter("intimate", "测试章", chapter_id="intimate-ch")
    store.upsert_section(M.Section(section_id="intimate-ch-s01-a", chapter_id="intimate-ch",
                                   title="一节", sort_order=0))
    store.create_entry(_entry("intimate-ch-0001", "intimate-ch"))
    assert store.move_entry_to_section(["intimate-ch-0001"], "intimate-ch-s01-a") == 1
    assert store.get_entry("intimate-ch-0001").section_id == "intimate-ch-s01-a"
    assert store.list_sections(chapter_id="intimate-ch")[0].entry_count == 1
    updated = store.upsert_section(M.Section(section_id="intimate-ch-s01-a",
                                             chapter_id="intimate-ch", title="改名节"))
    assert updated.title == "改名节"
    assert store.list_entries(section_id="intimate-ch-s01-a")[0].entry_id == "intimate-ch-0001"
    assert store.delete_section("intimate-ch-s01-a") is True
    assert store.get_entry("intimate-ch-0001").section_id == ""


def test_migration_creates_sections_by_heading_and_is_idempotent(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE chapters (chapter_id TEXT PRIMARY KEY, type_id TEXT, title TEXT, "
                 "summary TEXT, sort_order INTEGER, created_at TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE entries (entry_id TEXT PRIMARY KEY, type_id TEXT, chapter_id TEXT, "
                 "title TEXT, text TEXT, summary TEXT, tags TEXT, boundary_level INTEGER, role TEXT, "
                 "source_file TEXT, source_heading TEXT, source_start INTEGER, source_end INTEGER, "
                 "content_hash TEXT, status TEXT, canonical_of TEXT, created_at TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO chapters VALUES('intimate-a1','intimate','开场','',0,'','')")
    rows = [("intimate-a1-0001", "使用边界"), ("intimate-a1-0002", "使用边界"),
            ("intimate-a1-0003", "第一章"), ("intimate-a1-0004", "")]
    for entry_id, heading in rows:
        conn.execute("INSERT INTO entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (entry_id, "intimate", "intimate-a1", "t", "正文", "", "[]", 0, "body",
                      "", heading, 0, 1, "", "active", "", "", ""))
    conn.commit()
    conn.close()
    store = LibraryStore(path)
    before = len(store.list_entries(status=None))
    sections = store.list_sections(chapter_id="intimate-a1")
    assert before == 4 and len(sections) == 3  # 两个 heading + 无 heading 的「常规条目」节
    assert {s.title for s in sections} == {"使用边界", "第一章", "常规条目"}
    assert len([e for e in store.list_entries(status=None) if e.section_id]) == 4
    assert store.migrate_sections() == 0  # 幂等：第二次启动不新建节
    assert len(store.list_entries(status=None)) == before  # 不丢条目
    store.close()
    assert len(LibraryStore(path).list_sections(chapter_id="intimate-a1")) == 3


def test_boundary_dimension_is_gone():
    assert "boundary_level" not in M.Entry().__dict__
    assert "max_boundary_level" not in M.TargetBinding().__dict__
    assert "boundary_level" not in M.RecallCandidate().__dict__
    from core import panel_actions
    assert "boundary" not in panel_actions._BATCH_ACTIONS


def test_text_normalize_strips_markers_without_touching_body():
    raw = "第一章 开场\n正文内容不能丢。\n第二节\n更多正文。"
    cleaned = strip_structure_markers(raw)
    assert "第一章" not in cleaned and "第二节" not in cleaned
    assert "正文内容不能丢。" in cleaned and "更多正文。" in cleaned
    assert normalize_heading("  第3章  测试 ") == "测试"
