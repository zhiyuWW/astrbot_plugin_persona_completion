# -*- coding: utf-8 -*-
"""导入目录名 -> 种类名（v25 新规则）。

覆盖：只有子文件夹内的文件才导入（散文件跳过并计数）、默认类型为空时按首层目录名分流、
默认类型指定时整批归该种类、同名复用/缺失自动建（零授权）、内容 sha256 跨目录去重、
两次扫描幂等、机械路径与语义路径同一 type_id，以及设置页下拉数据源与旧 type_id 归一化。
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import constants as C  # noqa: E402
from core import panel_guard as G  # noqa: E402
from core.importer import Importer  # noqa: E402
from core.panel_api import PanelApi  # noqa: E402
from core.rebuild_full import _read_docs  # noqa: E402
from core.type_resolve import TypeRegistry, name_for_file, type_id_for  # noqa: E402


def _write(path, text="正文内容。\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _types(store):
    return {row.name: row.type_id for row in store.list_types()}


def _targets(store):
    fn = getattr(store, "list_targets", None)
    return list(fn() or []) if callable(fn) else []


def _run(coro):
    return asyncio.run(coro)


class FakeRequest:
    def __init__(self, username="alice", body=None):
        self.username = username
        self._body = body or {}
        self.query = {}

    async def json(self, default=None):
        return self._body if self._body is not None else default


class FakePlugin:
    def __init__(self, config, store):
        self.config = config
        self.store = store
        self.logger = None
        self.saved = None

    def get_settings(self):
        return {"source": dict(self.config.get("source") or {})}

    async def apply_settings(self, patch):
        self.saved = patch
        return {"source.default_type": (patch.get("source") or {}).get("default_type")}


def test_name_for_file_requires_subdir():
    """种类名只来自首层目录分量；散文件没有种类名。"""
    assert name_for_file("示例种类 A/a.md") == "示例种类 A"
    assert name_for_file("甲/乙/c.md") == "甲"
    assert name_for_file("a.md") == "" and name_for_file("") == ""
    assert TypeRegistry(None).resolve("") == ""


def test_dir_name_hits_existing_type(store, tmp_path):
    """① 子目录名命中内置种类名：复用不新建。"""
    root = tmp_path / "素材"
    _write(root / "示例种类 A" / "a.md")
    result = Importer(store, {}).scan([str(root)])
    assert result.report["types_resolved"] == {"示例种类 A": C.TYPE_INTIMATE}
    assert result.report["types_created"] == []
    assert result.added >= 1 and not result.errors


def test_root_level_files_are_skipped(store, tmp_path):
    """散文件被拒：直接放在白名单根下的 .md 不导入，诊断计数，且不建种类。"""
    root = tmp_path / "素材"
    _write(root / "散落文件.md")
    _write(root / "示例种类 A" / "a.md")
    result = Importer(store, {}).scan([str(root)])
    assert result.report["skipped_root_files"] == ["散落文件.md"]
    imported = [item["file"] for item in result.report.get("files", [])]
    assert imported and "散落文件.md" not in imported
    assert result.report["types_created"] == []
    assert _types(store).get("示例种类 A") == C.TYPE_INTIMATE


def test_new_dir_creates_type_with_zero_authorization(store, tmp_path):
    """② 新目录自动建种类：enabled=1、description 空、零授权（无 targets）。"""
    root = tmp_path / "素材"
    _write(root / "新种类目录" / "a.md")
    result = Importer(store, {}).scan([str(root)])
    new_id = result.report["types_resolved"]["新种类目录"]
    assert result.report["types_created"] == ["新种类目录"]
    row = store.get_type(new_id)
    assert row is not None and str(row.name) == "新种类目录" and bool(row.enabled) is True
    assert (getattr(row, "description", "") or "") == ""
    assert _targets(store) == []
    assert str(row.type_id) == type_id_for("新种类目录")


def test_default_type_empty_means_per_dir(store, tmp_path):
    """③ 默认类型为空（不指定）：每个文件按所属一级子目录名分流。"""
    root = tmp_path / "素材"
    _write(root / "示例种类 A" / "a.md", "亲密互动的正文。\n")
    _write(root / "示例种类 B" / "b.md", "语言自然化的正文。\n")
    result = Importer(store, {}).scan([str(root)], default_type="")
    assert result.report["types_resolved"] == {"示例种类 A": C.TYPE_INTIMATE,
                                               "示例种类 B": C.TYPE_LANGUAGE}
    assert result.report["types_created"] == []
    assert {entry.type_id for entry in store.list_entries()} == {C.TYPE_INTIMATE, C.TYPE_LANGUAGE}


def test_default_type_name_forces_whole_batch(store, tmp_path):
    """④ 默认类型指定时：整批子文件夹内文件归该种类，但根目录散文件仍然非法不导入（v26）。"""
    root = tmp_path / "素材"
    _write(root / "任意目录" / "a.md", "任意目录正文。\n")
    _write(root / "另一个目录" / "b.md", "另一个目录正文。\n")
    _write(root / "散落.md", "散落文件正文。\n")
    result = Importer(store, {}).scan([str(root)], default_type="示例种类 A")
    assert result.report["types_created"] == []
    assert result.report["types_resolved"] == {"示例种类 A": C.TYPE_INTIMATE}
    assert result.report["skipped_root_files"] == ["散落.md"]
    assert {entry.type_id for entry in store.list_entries()} == {C.TYPE_INTIMATE}
    assert all(not entry.source_file.endswith("散落.md") for entry in store.list_entries())


def test_default_type_new_name_creates_type(store, tmp_path):
    """④ 默认类型是未知名称：按同名新建种类（旧配置里的 type_id 也兼容）。"""
    root = tmp_path / "素材"
    _write(root / "a" / "a.md")
    result = Importer(store, {}).scan([str(root)], default_type="新种类名")
    assert result.report["types_created"] == ["新种类名"]
    assert _types(store).get("新种类名") == type_id_for("新种类名")
    registry = TypeRegistry(store, "language")
    assert registry.forced_type_id() == C.TYPE_LANGUAGE


def test_duplicate_content_imported_once_across_roots(store, tmp_path):
    """⑤ 同一内容（sha256）跨目录/跨 root 只入一份，且诊断计数。"""
    same = "# 同标题\n\n同一段正文内容，跨目录只入一份。\n"
    _write(tmp_path / "根一" / "甲" / "a.md", same)
    _write(tmp_path / "根二" / "乙" / "b.md", same)
    result = Importer(store, {}).scan([str(tmp_path / "根一"), str(tmp_path / "根二")])
    dupes = result.report["skipped_duplicate_content"]
    assert len(dupes) == 1 and dupes[0]["file"].endswith("b.md")
    assert result.report["types_created"] == ["甲"]
    sources = {entry.source_file for entry in store.list_entries()}
    assert len(sources) == 1 and next(iter(sources)).endswith("a.md")


def test_scan_twice_is_idempotent(store, tmp_path):
    """⑥ 两次扫描幂等：第二次不新建种类、不新增条目。"""
    root = tmp_path / "素材"
    _write(root / "新目录" / "a.md")
    first = Importer(store, {}).scan([str(root)])
    second = Importer(store, {}).scan([str(root)])
    assert first.report["types_created"] == ["新目录"]
    assert second.report["types_created"] == [] and second.added == 0
    assert len(store.list_types()) == len(C.BUILTIN_TYPES) + 1


def test_mechanical_and_semantic_paths_share_type_id(store, tmp_path):
    """⑦ 机械路径（scan）与语义路径（_read_docs）对同一目录给出同一 type_id，且共用一套跳过口径。"""
    root = tmp_path / "素材"
    _write(root / "语义目录" / "a.md")
    _write(root / "散落.md")
    scan = Importer(store, {}).scan([str(root)], dry_run=True)
    docs, files, errors, diag = _read_docs([str(root)], "")
    assert diag["types_resolved"] == scan.report["types_resolved"]
    assert docs and docs[0]["type_id"] == type_id_for("语义目录")
    assert diag["skipped_root_files"] == ["散落.md"]


def test_settings_dropdown_sources_first_level_dir_names(store, tmp_path):
    """⑧ 设置页下拉数据源：白名单根的一级子目录名（去重排序）+ 路由载荷。"""
    root = tmp_path / "素材"
    _write(root / "示例种类 A" / "a.md")
    _write(root / "示例种类 B" / "b.md")
    plugin = FakePlugin({"source": {"import_dirs": [str(root)], "default_type": ""}}, store)
    assert G.import_type_names(plugin) == ["示例种类 A", "示例种类 B"]
    data = _run(PanelApi(plugin).api_settings_get())
    assert data["data"]["import_type_names"] == ["示例种类 A", "示例种类 B"]


def test_settings_save_normalizes_type_id_to_name(store, tmp_path):
    """⑨ 保存设置：旧 type_id 归一化成种类名；种类名/空串原样保留。"""
    plugin = FakePlugin({"source": {"import_dirs": [], "default_type": C.TYPE_INTIMATE},
                         "advanced": {"panel_user_ids": ["alice"]}}, store)
    api = PanelApi(plugin)
    _run(api.api_settings_save(FakeRequest(body={"settings": {"source": {"default_type": "language"}}})))
    assert plugin.saved["source"]["default_type"] == "示例种类 B"
    _run(api.api_settings_save(FakeRequest(body={"settings": {"source": {"default_type": "示例种类 A"}}})))
    assert plugin.saved["source"]["default_type"] == "示例种类 A"
    _run(api.api_settings_save(FakeRequest(body={"settings": {"source": {"default_type": ""}}})))
    assert plugin.saved["source"]["default_type"] == ""
