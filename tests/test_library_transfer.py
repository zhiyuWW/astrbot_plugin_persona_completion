# -*- coding: utf-8 -*-
"""库导出/导入（分享库）单测：counts/sha256、篡改拒绝、试运行判重、幂等、落库前快照。

全部使用 tmp_path 临时库与临时备份目录，不触碰 ~/.astrbot 真实运行库。
"""
import copy
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from core import backup as B
from core import library_transfer as L
from core.models import Entry, content_hash
from core.store import LibraryStore

TEXTS = ("分享库第一条正文：用于测试的导出内容。", "分享库第二条正文：另一段测试内容。")


def _cfg():
    return {"backup": {"enabled": True, "keep_auto": 10, "dir": ""}}


@pytest.fixture(autouse=True)
def clean_context():
    B.reset_context()
    yield
    B.reset_context()


def _seed(store):
    store.ensure_type("share", "分享测试", "导出导入测试用类型", 30)
    store.create_chapter("share", "分享章节", "测试用章节摘要", 1, chapter_id="share-demo")
    for index, text in enumerate(TEXTS):
        store.create_entry(Entry(entry_id="share-demo-%04d" % index, type_id="share",
                                 chapter_id="share-demo", title="标题 %d" % index, text=text,
                                 content_hash=content_hash(text)))


def _second_store(tmp_path, name="library-b.db"):
    return LibraryStore(str(tmp_path / name))


def _digest(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _backups(store):
    directory = os.path.join(os.path.dirname(store.db_path), "backups")
    if not os.path.isdir(directory):
        return []
    return sorted(name for name in os.listdir(directory) if name.endswith(".db"))


def test_export_counts_and_sha256_are_self_consistent(store):
    _seed(store)
    bundle = L.export_bundle(store)
    assert bundle["format"] == "persona-completion-library"
    assert bundle["format_version"] == 1
    assert bundle["counts"] == {"types": 3, "chapters": 1, "entries": 2}
    assert bundle["sha256"] == _digest(bundle["payload"])
    assert len(bundle["payload"]["entries"]) == bundle["counts"]["entries"]
    # 导出内容不得出现本机路径/账号等敏感字段
    text = json.dumps(bundle, ensure_ascii=False)
    for banned in ("/Users/", "umo", "source_realpath", "turn_logs"):
        assert banned not in text, "导出包泄漏了 %s" % banned


def test_validate_rejects_tampered_payload(store):
    _seed(store)
    bundle = L.export_bundle(store)
    tampered = copy.deepcopy(bundle)
    tampered["payload"]["entries"][0]["text"] = "被篡改的正文"
    with pytest.raises(L.BundleError) as info:
        L.validate_bundle(tampered)
    assert "sha256 校验失败" in str(info.value)
    # counts 与 payload 不符也要拒绝
    bad_counts = copy.deepcopy(bundle)
    bad_counts["counts"]["entries"] = 99
    with pytest.raises(L.BundleError) as info2:
        L.validate_bundle(bad_counts)
    assert "counts 与 payload 不符" in str(info2.value)
    assert L.validate_bundle(bundle)["sha256"] == bundle["sha256"]


def test_plan_marks_existing_content_duplicate_and_writes_nothing(store, tmp_path):
    _seed(store)
    bundle = L.export_bundle(store)
    before = store.stats()
    plan = L.plan_import(store, bundle)
    assert store.stats() == before, "试运行不得写库"
    assert plan["counts"]["new"]["entries"] == 0
    assert plan["counts"]["duplicate"]["entries"] == 2
    assert plan["counts"]["duplicate"]["types"] == 3
    assert plan["counts"]["duplicate"]["chapters"] == 1
    assert plan["counts"]["conflict"]["total"] == 0
    target = _second_store(tmp_path)
    try:
        fresh_plan = L.plan_import(target, bundle)
        assert fresh_plan["counts"]["new"] == {"types": 1, "chapters": 1, "entries": 2, "total": 4}
        assert fresh_plan["counts"]["duplicate"]["types"] == 2  # 内置类型已存在
        assert target.stats()["entries"] == 0
    finally:
        target.close()


def test_apply_is_idempotent_and_creates_backup_first(store, tmp_path):
    _seed(store)
    bundle = L.export_bundle(store)
    target = _second_store(tmp_path)
    plugin = SimpleNamespace(config=_cfg(), store=target)
    try:
        assert _backups(target) == []
        plan = L.plan_import(target, bundle)
        fingerprint = L.plan_fingerprint(plan)
        first = L.apply_import(plugin, target, bundle, plan, expected_plan_sha256=fingerprint)
        assert first["written"] == {"types": 1, "chapters": 1, "entries": 2}
        assert first["backup"]["status"] == "created"
        names = _backups(target)
        assert len(names) == 1, "落库前必须新增一份快照：%r" % (names,)
        assert "before_library_import" in names[0]
        with open(os.path.join(os.path.dirname(target.db_path), "backups", "manifest.json"),
                  encoding="utf-8") as handle:
            manifest = json.load(handle)
        assert [row["reason"] for row in manifest["backups"]] == ["before_library_import"]
        assert target.stats()["entries"] == 2
        # 第二次导入：全部 skipped，不写库、不再多建快照
        second_plan = L.plan_import(target, bundle)
        assert second_plan["counts"]["new"]["total"] == 0
        second = L.apply_import(plugin, target, bundle, second_plan,
                                expected_plan_sha256=L.plan_fingerprint(second_plan))
        assert second["written"] == {"types": 0, "chapters": 0, "entries": 0}
        assert second["skipped"]["duplicate"] == 6  # 3 类型 + 1 章节 + 2 条目
        assert len(_backups(target)) == 1, "无新增内容时不应再建快照"
        assert target.stats()["entries"] == 2
    finally:
        target.close()


def test_stale_plan_fingerprint_is_rejected(store, tmp_path):
    _seed(store)
    bundle = L.export_bundle(store)
    target = _second_store(tmp_path)
    plugin = SimpleNamespace(config=_cfg(), store=target)
    try:
        plan = L.plan_import(target, bundle)
        L.apply_import(plugin, target, bundle, plan, expected_plan_sha256=L.plan_fingerprint(plan))
        with pytest.raises(L.BundleError) as info:
            L.apply_import(plugin, target, bundle, plan,
                           expected_plan_sha256=L.plan_fingerprint(plan))
        assert "重新试运行" in str(info.value) and info.value.status_code == 409
    finally:
        target.close()


def test_conflict_is_reported_but_not_overwritten(store, tmp_path):
    _seed(store)
    bundle = L.export_bundle(store)
    target = _second_store(tmp_path)
    try:
        target.ensure_type("share", "分享测试", "", 30)
        target.create_chapter("share", "分享章节", "", 1, chapter_id="share-demo")
        target.create_entry(Entry(entry_id="share-demo-0001", type_id="share",
                                  chapter_id="share-demo", title="标题 0",
                                  text="同一标题但内容不同：不应被覆盖。",
                                  content_hash=content_hash("同一标题但内容不同：不应被覆盖。")))
        plan = L.plan_import(target, bundle)
        assert plan["counts"]["conflict"]["entries"] == 1
        reasons = [row["reason"] for row in plan["conflict"]]
        assert any("同名但内容不同" in reason for reason in reasons)
        plugin = SimpleNamespace(config=_cfg(), store=target)
        result = L.apply_import(plugin, target, bundle, plan,
                                expected_plan_sha256=L.plan_fingerprint(plan))
        assert result["written"]["entries"] == 1
        assert result["skipped"]["conflict"] == 1
        kept = target.get_entry("share-demo-0001")
        assert kept.text.startswith("同一标题但内容不同")
    finally:
        target.close()
