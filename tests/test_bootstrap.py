# -*- coding: utf-8 -*-
"""随包初始库引导测试：首次播种、版本升级时备份重播、用户改库时绝不覆盖。

回归背景：devdata/library.db 换成新的四层库后，运行库仍是旧 v3 库——旧逻辑只在「空库」
时播种，已有库永远不升级。新逻辑改用「随包库内容指纹」判断，版本变了先备份再重播。
"""
import os

from core import bootstrap
from core.models import Entry, content_hash, now_iso
from core.store import LibraryStore

BUNDLE_NAME = "library.db"


def _make_library(path, entries=0):
    """造一个真实的 sqlite 随包库：建 2 个内置类型，可选写入 entries 条条目。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = LibraryStore(str(path))
    db.ensure_type("intimate", "亲密", "测试类型", 0)
    db.ensure_type("language", "语言", "测试类型", 1)
    db.create_chapter("intimate", "测试章", order=0, chapter_id="intimate-a0")
    for index in range(entries):
        text = "测试正文第 %d 条。" % index
        db.create_entry(Entry(entry_id="intimate-a0-%04d" % index, type_id="intimate",
                              chapter_id="intimate-a0", title="测试", text=text,
                              summary=text[:20], content_hash=content_hash(text),
                              created_at=now_iso(), updated_at=now_iso()))
    db.close()
    return path


def _stage(tmp_path, entries=1):
    """准备一份已播种好的运行库：返回 (store, db_path, bundle_path, version)。"""
    bundle = _make_library(tmp_path / BUNDLE_NAME, entries)
    db_path = tmp_path / "runtime" / BUNDLE_NAME
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = LibraryStore(str(db_path))
    version = bootstrap.bundle_version(str(bundle))
    bootstrap.seed(store, str(bundle), str(db_path))
    store = LibraryStore(str(db_path))
    bootstrap.mark_seeded(store, version)
    return store, db_path, bundle, version


def test_bundle_version_tracks_content(tmp_path):
    one = tmp_path / "one.db"
    two = tmp_path / "two.db"
    one.write_bytes(b"bundle-v1")
    two.write_bytes(b"bundle-v2")
    assert len(bootstrap.bundle_version(str(one))) == 16
    assert bootstrap.bundle_version(str(one)) != bootstrap.bundle_version(str(two))
    assert bootstrap.bundle_version(str(tmp_path / "missing.db")) == ""


def test_first_run_seeds_empty_store(tmp_path):
    bundle = _make_library(tmp_path / "bundle" / BUNDLE_NAME, 2)
    db_path = tmp_path / "runtime" / BUNDLE_NAME
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = LibraryStore(str(db_path))
    decision = bootstrap.plan(store, str(bundle))
    assert decision["action"] == "seed", decision
    backup = bootstrap.seed(store, str(bundle), str(db_path))
    assert backup == "" or ".bak-" in os.path.basename(backup)
    store = LibraryStore(str(db_path))
    bootstrap.mark_seeded(store, decision["version"])
    assert store.stats()["entries"] == 2
    assert bootstrap.plan(store, str(bundle))["action"] == "none"


def test_version_change_reseeds_after_backup(tmp_path):
    store, db_path, _bundle, version = _stage(tmp_path, 1)
    assert store.stats()["entries"] == 1
    newer = _make_library(tmp_path / "new" / BUNDLE_NAME, 3)
    assert bootstrap.bundle_version(str(newer)) != version
    decision = bootstrap.plan(store, str(newer))
    assert decision["action"] == "reseed", decision
    backup = bootstrap.seed(store, str(newer), str(db_path))
    assert ".bak-" in os.path.basename(backup), backup
    assert os.path.isfile(backup), "旧库必须先备份再重播"
    store = LibraryStore(str(db_path))
    bootstrap.mark_seeded(store, decision["version"])
    assert store.stats()["entries"] == 3
    assert bootstrap.plan(store, str(newer))["action"] == "none"


def test_legacy_marker_without_version_is_upgraded(tmp_path):
    """旧安装只有 devdata_seeded 布尔标记、没有版本；随包库换版本时必须走备份重播。"""
    old = _make_library(tmp_path / "bundle" / BUNDLE_NAME, 1)
    db_path = tmp_path / "runtime" / BUNDLE_NAME
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = LibraryStore(str(db_path))
    bootstrap.seed(store, str(old), str(db_path))
    store = LibraryStore(str(db_path))
    store.set_kv(bootstrap.MARKER_KEY, True)  # 旧版标记，没有 STATE_KEY
    newer = _make_library(tmp_path / "new" / BUNDLE_NAME, 2)
    decision = bootstrap.plan(store, str(newer))
    assert decision["action"] == "reseed", decision


def test_user_import_blocks_overwrite(tmp_path):
    store, _db_path, _bundle, _version = _stage(tmp_path, 1)
    store.record_import_run({"started_at": now_iso(), "parsed_entries": 5, "added": 5})
    newer = _make_library(tmp_path / "new" / BUNDLE_NAME, 3)
    decision = bootstrap.plan(store, str(newer))
    assert decision["action"] == "skip", decision
    bootstrap.mark_skipped(store, decision["version"])
    assert bootstrap.plan(store, str(newer))["action"] == "none"


def test_entry_count_drift_blocks_overwrite(tmp_path):
    """播种后条目数变了（用户自己增删），说明库已不是随包内容：不得覆盖。"""
    store, _db_path, _bundle, _version = _stage(tmp_path, 1)
    text = "用户后来自己加的一条。"
    store.create_entry(Entry(entry_id="intimate-a0-9999", type_id="intimate",
                             chapter_id="intimate-a0", title="用户新增", text=text,
                             summary=text[:20], content_hash=content_hash(text),
                             created_at=now_iso(), updated_at=now_iso()))
    newer = _make_library(tmp_path / "new" / BUNDLE_NAME, 3)
    assert bootstrap.plan(store, str(newer))["action"] == "skip"


def test_rebuild_after_seed_blocks_overwrite(tmp_path):
    store, _db_path, _bundle, _version = _stage(tmp_path, 1)
    store.set_kv("pre_full_rebuild_archive", {"entries": 1, "at": "2999-01-01T00:00:00Z"})
    newer = _make_library(tmp_path / "new" / BUNDLE_NAME, 3)
    assert bootstrap.plan(store, str(newer))["action"] == "skip"


def test_apply_seeds_then_reseeds_with_backup(tmp_path):
    """apply() 是 main.py 的入口：首次播种，随包库换版本时备份重播并换用新 store。"""
    bundle = _make_library(tmp_path / "bundle" / BUNDLE_NAME, 1)
    db_path = tmp_path / "runtime" / BUNDLE_NAME
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = LibraryStore(str(db_path))
    reopen = lambda: LibraryStore(str(db_path))  # noqa: E731 - 模拟 main.py 重开 store
    first = bootstrap.apply(store, str(bundle), str(db_path), reopen)
    assert first["action"] == "seed" and first["logs"], first
    assert first["store"].stats()["entries"] == 1
    newer = _make_library(tmp_path / "new" / BUNDLE_NAME, 2)
    second = bootstrap.apply(first["store"], str(newer), str(db_path), reopen)
    assert second["action"] == "reseed" and ".bak-" in second["backup"], second
    assert second["store"].stats()["entries"] == 2


def test_bundle_report_older_than_seed_is_not_user_action(tmp_path):
    """随包库自带的旧 rebuild 报告（时间早于播种）不能误判成用户操作。"""
    store, _db_path, _bundle, _version = _stage(tmp_path, 1)
    store.set_kv("pre_full_rebuild_archive", {"entries": 0, "at": "2000-01-01T00:00:00Z"})
    newer = _make_library(tmp_path / "new" / BUNDLE_NAME, 3)
    assert bootstrap.plan(store, str(newer))["action"] == "reseed"
