# -*- coding: utf-8 -*-
"""导入器单测：结构解析（章/节/条目）、结构字样剥离、无损双口径、去重幂等、真素材全量。"""
import os

import pytest

from core import constants as C
from core.importer import Importer, _file_entries
from core.importer_parse import parse_document, verify_document, verify_mechanical
from core.models import ROLE_SHELL
from core.text_normalize import strip_structure_markers

SRC = os.path.expanduser(os.environ.get("PERSONA_COMPLETION_SRC", ""))


def _write(tmp_path, rel, text):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(tmp_path)


def test_parse_document_three_layers_and_no_structure_in_body():
    text = ("# 总标题\n\n## 第一章 开场\n\n### 1. 第一段\n\n第三章残留在正文里的结构字样：\n"
            "一句正文内容，足够长以便成为条目。\n\n## 第二章 收尾\n\n【备注】正文二。\n")
    doc = parse_document(text, "素材.md", "intimate")
    assert doc["chapters"] and doc["entries"]
    bodies = "".join(e["text"] for e in doc["entries"])
    assert "##" not in bodies and "###" not in bodies
    assert "第三章" not in bodies


def test_strip_structure_markers_removes_only_markers():
    raw = "第三章 标题\n一、正文甲\n1. 正文乙\n【提示】正文丙"
    cleaned = strip_structure_markers(raw)
    assert "第三章" not in cleaned and "一、" not in cleaned and "1." not in cleaned
    assert "正文甲" in cleaned and "正文乙" in cleaned and "正文丙" in cleaned


def test_file_entries_lossless_and_roles(tmp_path):
    text = ("# 第一章\n\n第一段正文，讲述一些基础内容。\n\n第二段正文，继续补充细节。\n\n"
            "## 前言\n\n本教材讲解如何使用这些技巧，内容足够长。\n\n*教材完*\n")
    entries, coverage, chapters = _file_entries("素材.md", text, "", "intimate")
    assert coverage["lossless"] is True and coverage["mode"] == "semantic"
    assert coverage["sample_checked"] >= 1
    assert chapters and entries
    assert any(e.role == ROLE_SHELL for e in entries)
    for entry in entries:
        assert "##" not in entry.text and "#" not in entry.text


def test_verify_dual_criteria():
    text = "# 章\n\n正文甲。\n\n正文乙。\n"
    lines = text.split("\n")
    doc = parse_document(text, "a.md", "intimate")
    assert verify_document(text, doc)["lossless"] is True
    assert verify_document(text, {**doc, "entries": []})["lossless"] is False
    mechanical = verify_mechanical(lines, [])
    assert mechanical["lossless"] is False and mechanical["mode"] == "mechanical"


def test_scan_skips_file_when_verify_fails(tmp_path, store, monkeypatch):
    import core.importer as importer_mod
    from core.models import Entry
    root = _write(tmp_path, "示例种类 A/坏素材.md", "# 章\n\n正文内容。\n")
    bad = Entry(entry_id="intimate-x-0001", type_id="intimate",
                chapter_id="intimate-a0", title="章", text="被改写的正文")
    monkeypatch.setattr(importer_mod, "_file_entries", lambda *a, **k: (
        [bad], {"lossless": False, "mode": "semantic", "problems": ["丢失"], "stripping_ratio": 0,
                "stripped_chars": 0, "content_chars": 9, "chapters": 1, "sections": 1}, []))
    result = importer_mod.Importer(store, {}).scan([root])
    assert result.errors and result.added == 0
    assert store.stats()["entries"] == 0


def test_dry_run_does_not_write(tmp_path, store):
    root = _write(tmp_path, "示例种类 A/小教材.md", "# 章\n\n一些正文内容足够长。\n")
    result = Importer(store, {}).scan([root], dry_run=True)
    assert result.scanned_files == 1 and result.added == result.parsed_entries
    assert result.report["dry_run"] is True
    assert store.stats()["entries"] == 0 and store.list_import_runs(5) == []


def test_dedupe_and_merge_refine(tmp_path, store):
    common = ("共同正文段落甲，描述亲密互动中的节奏、停顿与感受调动等若干细节与要点。" * 4
              + "\n\n"
              + "共同正文段落乙，继续从语言自然化角度描述同一主题的更多细节与示例。" * 4)
    root = _write(tmp_path, "示例种类 A/素材二.md", "# 共同章\n\n" + common + "\n")
    importer = Importer(store, {})
    first = importer.scan([root])
    assert first.added == first.parsed_entries and first.errors == []
    again = importer.scan([root])
    assert again.added == 0 and again.skipped_dup == again.parsed_entries
    _write(tmp_path, "示例种类 A/素材一.md",
           "# 共同章\n\n" + common + "\n\n新增段落丙，补充额外信息与不同角度的说明。\n")
    merged = importer.scan([root])
    assert merged.merged >= 1 and merged.added == 0
    assert any("新增段落丙" in e.text for e in store.list_entries())
    revisions = [r for e in store.list_entries() for r in store.list_entry_revisions(e.entry_id)]
    assert revisions and revisions[0]["reason"].startswith("refine:")


@pytest.mark.skipif(not os.path.isdir(SRC), reason="素材目录不存在")
def test_real_materials_full_import(store):
    """真实素材全量导入：目录/索引块不落库，故条目/章/节数按排除后口径断言。"""
    result = Importer(store, {}).scan([SRC])
    assert result.scanned_files == 12 and result.parsed_entries == 445
    assert result.errors == [] and result.added >= 443
    assert len(result.report["files"]) == 12
    assert all(item["lossless"] for item in result.report["files"])
    assert all(0.0 <= item["stripping_ratio"] < 0.05 for item in result.report["files"])
    assert len(store.list_chapters()) == 145
    assert len(store.list_sections()) == 383
    second = Importer(store, {}).scan([SRC])
    assert second.added == 0 and second.merged == 0
    assert store.stats()["inbox_entries"] == 0


def test_scan_dedupes_overlapping_import_dirs(tmp_path, store):
    """父目录 + 其子目录同时配置：realpath 去重后同一文件只扫一次，rel 取首个 root。"""
    _write(tmp_path, "示例种类 B/子目录/指南.md",
           "# 章\n\n这是足够长的正文内容，用于验证重叠目录不会重复扫描。\n")
    assert len(list(tmp_path.rglob("*.md"))) == 1  # 真实文件只有 1 个
    dirs = [str(tmp_path), str(tmp_path / "示例种类 B"),
            str(tmp_path / "示例种类 B" / "子目录")]
    walked = Importer(store, {})._walk(dirs)
    assert len(walked) == 1 and walked[0][0] == "示例种类 B/子目录/指南.md"
    result = Importer(store, {}).scan(dirs)
    assert result.scanned_files == 1 and len(result.report["files"]) == 1
    assert result.report["files"][0]["file"] == "示例种类 B/子目录/指南.md"
    entries = store.list_entries()
    assert entries and all(entry.type_id == C.TYPE_LANGUAGE for entry in entries)
