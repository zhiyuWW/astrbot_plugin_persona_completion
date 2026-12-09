# -*- coding: utf-8 -*-
"""素材导入登记表与条目溯源（v26）：迁移幂等、sha256 去重、改动后旧条目失效、dry-run 零写入。"""
from __future__ import annotations

import os
from dataclasses import asdict

from core import constants as C
from core import import_registry as R
from core import tidy as T
from core.importer import Importer, _file_entries
from core.models import Entry, content_hash, now_iso
from core.store import LibraryStore
from core.type_resolve import read_materials

OLD = "# 教材\n\n## 第一章\n\n### 开场\n旧内容：第一次见面时先打招呼，再慢慢聊天，不要急着给建议。\n"
NEW = "# 教材\n\n## 第一章\n\n### 开场\n新内容：第二次改写的正文，段落完全不同，信息也不一样，语气更自然。\n"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _root(tmp_path):
    return tmp_path / "素材"


def _rows(store, limit=200):
    return {row["realpath"]: row for row in R.list_sources(store, limit)}


def _legacy_entry(store):
    data = dict(entry_id="intimate-a0-0001", type_id=C.TYPE_INTIMATE,
                chapter_id="intimate-a0", title="旧条目", text="历史条目正文。",
                content_hash=content_hash("历史条目正文。"), created_at=now_iso(),
                updated_at=now_iso())
    store.create_entry(Entry(**data))


def test_migration_idempotent_on_old_db_without_table(tmp_path):
    """① 旧库无登记表：连续两次 init 不崩，表与列、索引齐全。"""
    db_path = str(tmp_path / "old.db")
    db = LibraryStore(db_path)
    db._conn.execute("DROP TABLE IF EXISTS import_sources")
    db._conn.commit()
    db.close()
    for _ in range(2):
        LibraryStore(db_path).close()
    db = LibraryStore(db_path)
    cols = {row[1] for row in db._rows("PRAGMA table_info(import_sources)")}
    assert set(R._SOURCE_COLUMNS) <= cols
    assert "idx_import_sources_sha" in {row[1] for row in db._rows("PRAGMA index_list(import_sources)")}
    db.close()


def test_migration_adds_columns_to_partial_table(tmp_path):
    """① 半旧表（只有 realpath）：先补列再建索引，不报 no such column。"""
    db_path = str(tmp_path / "part.db")
    db = LibraryStore(db_path)
    db._conn.execute("DROP TABLE IF EXISTS import_sources")
    db._conn.execute("CREATE TABLE import_sources (realpath TEXT PRIMARY KEY)")
    db._conn.commit()
    db.close()
    db = LibraryStore(db_path)
    cols = {row[1] for row in db._rows("PRAGMA table_info(import_sources)")}
    assert set(R._SOURCE_COLUMNS) <= cols
    db.close()


def test_first_import_writes_registry(store, tmp_path):
    """② 首次导入写登记表 status=imported 且 entry_count>0，条目带溯源。"""
    _write(_root(tmp_path) / "情感" / "a.md", OLD)
    result = Importer(store, {}).scan([str(_root(tmp_path))])
    rows = _rows(store)
    assert len(rows) == 1 and result.added >= 1
    row = next(iter(rows.values()))
    assert row["last_status"] == "imported" and row["entry_count"] > 0
    assert row["sha256"] == R.sha256_text(OLD) and row["chars"] == len(OLD)
    assert row["type_name"] == "情感" and row["rel"].endswith("a.md")
    entries = store.list_entries()
    assert entries and {e.source_realpath for e in entries} == {row["realpath"]}
    assert {e.source_sha256 for e in entries} == {row["sha256"]}


def test_same_content_two_paths_one_entry_duplicate(store, tmp_path):
    """③ 同内容不同路径：只 1 条条目，重复项记 skipped_duplicate + same_as。"""
    root = _root(tmp_path)
    _write(root / "甲" / "a.md", OLD)
    _write(root / "乙" / "b.md", OLD)
    result = Importer(store, {}).scan([str(root)])
    rows = _rows(store)
    assert len(rows) == 2 and len(store.list_entries()) == 1
    dup = next(row for row in rows.values() if row["last_status"] == "skipped_duplicate")
    first = next(row for row in rows.values() if row["last_status"] == "imported")
    assert dup["same_as"] == first["rel"] and dup["entry_count"] == 0
    assert result.report["skipped_duplicate_content"][0]["same_as"].endswith(".md")


def test_second_import_unchanged_not_rewritten(store, tmp_path):
    """④ 同路径同内容二次导入：skipped_unchanged，条目数不变、条目不重写。"""
    _write(_root(tmp_path) / "情感" / "a.md", OLD)
    first = Importer(store, {}).scan([str(_root(tmp_path))])
    before = {e.entry_id: (e.updated_at, e.source_sha256) for e in store.list_entries()}
    second = Importer(store, {}).scan([str(_root(tmp_path))])
    assert first.added >= 1 and second.added == 0
    after = {e.entry_id: (e.updated_at, e.source_sha256) for e in store.list_entries()}
    assert after == before
    assert next(iter(_rows(store).values()))["last_status"] == "skipped_unchanged"
    assert second.report["sources_summary"]["unchanged"] == 1


def test_modified_replaces_old_entries_on_adopt(store, tmp_path):
    """⑤ 核心：同路径内容变化 + 采纳 ⇒ 旧 sha 条目删净、新条目写入（同一事务）。"""
    root = _root(tmp_path)
    file_path = root / "情感" / "a.md"
    _write(file_path, OLD)
    Importer(store, {}).scan([str(root)])
    before = store.list_entries()
    old_ids = {entry.entry_id for entry in before}
    old_sha = before[0].source_sha256
    _write(file_path, NEW)
    items, diag, _registry = read_materials([str(root)], "", store, dry_run=True)
    sources = diag["sources"]
    assert len(sources["modified"]) == 1 and sources["modified"][0]["old_sha256"] == old_sha
    assert R.count_sources(store) == 1  # dry-run 不写登记表
    assert {entry.entry_id for entry in store.list_entries()} == old_ids
    R.save_plan(store, "proposal-test", sources)
    new_ids, ops = set(), []
    for rel, text, type_id, meta in items:
        entries, _coverage, _chapters = _file_entries(rel, text, type_id, "", meta)
        new_ids |= {entry.entry_id for entry in entries}
        ops += [{"kind": "create", "entry": asdict(entry)} for entry in entries]
    result = T.adopt(store, {"proposal_id": "proposal-test", "batch_id": "b1",
                             "status": "pending", "ops": ops})
    assert result["applied"] >= 1 and not result["rejected"]
    assert result["deleted_entries"] == sorted(old_ids)
    entries = store.list_entries()
    assert {entry.entry_id for entry in entries} == new_ids
    assert [entry for entry in entries if entry.source_sha256 == old_sha] == []
    assert {entry.source_sha256 for entry in entries} == {R.sha256_text(NEW)}
    assert next(iter(_rows(store).values()))["last_status"] == "modified"


def test_legacy_entry_without_source_is_not_deleted(store, tmp_path):
    """⑥ source_realpath 为空的历史条目不属于任何素材，改动替换时不得误删。"""
    root = _root(tmp_path)
    file_path = root / "情感" / "a.md"
    _write(file_path, OLD)
    _legacy_entry(store)
    Importer(store, {}).scan([str(root)])
    _write(file_path, NEW)
    Importer(store, {}).scan([str(root)])
    legacy = store.get_entry("intimate-a0-0001")
    assert legacy is not None and legacy.source_realpath == ""
    entries = store.list_entries()
    assert legacy.entry_id in {entry.entry_id for entry in entries}
    assert [entry for entry in entries
            if entry.source_sha256 not in ("", R.sha256_text(NEW))] == []


def test_scattered_root_file_rejected_even_with_default_type(store, tmp_path):
    """⑦ 散文件在「指定类型」下也被拒；只导入子文件夹内文件。"""
    root = _root(tmp_path)
    _write(root / "散落.md", OLD)
    _write(root / "子目录" / "a.md", NEW)
    result = Importer(store, {}).scan([str(root)], default_type="示例种类 A")
    assert result.report["skipped_root_files"] == ["散落.md"]
    assert {row["rel"] for row in _rows(store).values()} == {os.path.join("子目录", "a.md")}
    assert {entry.type_id for entry in store.list_entries()} == {C.TYPE_INTIMATE}


def test_dry_run_preview_writes_nothing(store, tmp_path):
    """⑧ dry-run 预览零写入：种类数、条目数、登记表行数均不变。"""
    root = _root(tmp_path)
    _write(root / "情感" / "a.md", OLD)
    Importer(store, {}).scan([str(root)])
    _write(root / "情感" / "a.md", NEW)
    before = (len(store.list_types()), len(store.list_entries()), R.count_sources(store))
    preview = Importer(store, {}).scan([str(root)], dry_run=True)
    after = (len(store.list_types()), len(store.list_entries()), R.count_sources(store))
    assert before == after
    assert preview.report["sources_summary"]["modified"] == 1


def test_missing_material_reported_not_deleted(store, tmp_path):
    """⑨ 磁盘已无但台账有：标 missing，默认只报告、不删条目。"""
    root = _root(tmp_path)
    file_path = root / "情感" / "a.md"
    _write(file_path, OLD)
    Importer(store, {}).scan([str(root)])
    entries_before = len(store.list_entries())
    os.unlink(file_path)
    result = Importer(store, {}).scan([str(root)])
    row = next(iter(_rows(store).values()))
    assert row["last_status"] == "missing" and row["entry_count"] >= 0
    assert len(store.list_entries()) == entries_before and result.errors == []
    assert result.report["sources_summary"]["missing"] == 1
