# -*- coding: utf-8 -*-
"""注入库备份引擎（v33）单测：快照/去重/manifest/保留/回滚/自动触发。

全部使用 tmp_path 临时库，不触碰 ~/.astrbot 真实运行库。
"""
import json
import os

import pytest

from core import backup as B
from core import import_registry, tidy_apply
from core.models import Entry, content_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cfg(**kw):
    data = {"enabled": True, "keep_auto": 10, "dir": ""}
    data.update(kw)
    return {"backup": data}


def _bkdir(store):
    return os.path.join(os.path.dirname(store.db_path), "backups")


def _manifest(store):
    with open(os.path.join(_bkdir(store), "manifest.json"), encoding="utf-8") as handle:
        return json.load(handle)


def _entry(store, entry_id, text="备份测试正文：一句用于测试的中文内容。"):
    store.create_entry(Entry(entry_id=entry_id, type_id="intimate",
                             chapter_id="intimate-inbox", title="测试", text=text,
                             content_hash=content_hash(text)))


@pytest.fixture(autouse=True)
def clean_context():
    B.reset_context()
    yield
    B.reset_context()


@pytest.fixture()
def cfg():
    return _cfg()


@pytest.fixture()
def configured(store, cfg):
    B.configure(cfg, str(store.db_path), os.path.dirname(store.db_path))
    return cfg


# ------------------------------------------------------------------ 创建 / manifest
def test_create_manual_snapshot_and_manifest(store, cfg):
    result = B.create_backup("manual", label="首次", store=store, config=cfg)
    assert result["ok"] is True and result["status"] == "created"
    assert result["file"].startswith("library-")
    assert result["file"].endswith("-manual.db")
    path = os.path.join(_bkdir(store), result["file"])
    assert os.path.isfile(path) and result["size"] == os.path.getsize(path)
    row = _manifest(store)["backups"][0]
    for key in ("id", "file", "created_at", "reason", "size", "sha256", "counts", "source"):
        assert key in row
    assert row["counts"]["types"] == 2 and row["sha256"] == result["sha256"]
    assert row["created_at"].endswith("Z")


def test_dedupe_skips_same_content(store, cfg):
    first = B.create_backup("manual", store=store, config=cfg)
    second = B.create_backup("manual", store=store, config=cfg)
    assert first["status"] == "created"
    assert second["status"] == "skipped" and second["skipped"] is True
    assert second["id"] == first["id"]
    files = [name for name in os.listdir(_bkdir(store)) if name.endswith(".db")]
    assert files == [first["file"]]
    assert len(_manifest(store)["backups"]) == 1


def test_list_backups_desc_and_missing(store, cfg):
    ids = []
    for index in range(3):
        _entry(store, "e-list-%d" % index)
        ids.append(B.create_backup("manual", label=str(index), store=store,
                                   config=cfg)["id"])
    rows = B.list_backups(store=store, config=cfg, verify_sha=True)
    assert [row["id"] for row in rows] == list(reversed(ids))
    assert all(row["present"] and row["sha256_ok"] for row in rows)
    os.remove(os.path.join(_bkdir(store), rows[0]["file"]))
    refreshed = B.list_backups(store=store, config=cfg)
    assert refreshed[0]["missing"] is True and refreshed[0]["present"] is False


def test_delete_backup_updates_manifest(store, cfg):
    result = B.create_backup("auto_import", store=store, config=cfg)
    path = os.path.join(_bkdir(store), result["file"])
    deleted = B.delete_backup(result["id"], store=store, config=cfg)
    assert deleted["ok"] is True and deleted["file_removed"] is True
    assert not os.path.isfile(path)
    assert _manifest(store)["backups"] == []
    assert B.delete_backup("not-exist", store=store, config=cfg)["ok"] is False


def test_prune_auto_never_deletes_manual(store, cfg):
    manual = B.create_backup("manual", store=store, config=cfg)["id"]
    for index in range(5):
        _entry(store, "e-auto-%d" % index)
        B.create_backup("auto_adopt", store=store, config=cfg)
    result = B.prune_auto(keep_auto=2, store=store, config=cfg)
    assert len(result["removed"]) == 3
    reasons = [row["reason"] for row in B.list_backups(store=store, config=cfg)]
    assert reasons.count("auto_adopt") == 2 and reasons.count("manual") == 1
    assert manual in [row["id"] for row in B.list_backups(store=store, config=cfg)]


def test_create_backup_auto_prunes_by_keep(store):
    cfg = _cfg(keep_auto=2)
    for index in range(4):
        _entry(store, "e-keep-%d" % index)
        B.create_backup("auto_import", store=store, config=cfg)
    rows = B.list_backups(store=store, config=cfg)
    assert len([row for row in rows if row["reason"] == "auto_import"]) == 2


# ------------------------------------------------------------------ 配置 / 校验
def test_enabled_false_skips_everything(store):
    result = B.create_backup("manual", store=store, config=_cfg(enabled=False))
    assert result["status"] == "disabled" and result["ok"] is True
    assert not os.path.isdir(_bkdir(store))
    assert B.list_backups(store=store, config=_cfg(enabled=False)) == []


def test_invalid_reason_rejected(store, cfg):
    with pytest.raises(ValueError):
        B.create_backup("daily", store=store, config=cfg)


def test_default_backup_dir_outside_repo(store, configured):
    result = B.create_backup("manual", store=store, config=configured)
    directory = os.path.abspath(_bkdir(store))
    assert os.path.isfile(os.path.join(directory, result["file"]))
    assert directory.startswith(os.path.abspath(str(store.db_path)).rsplit(os.sep, 1)[0])
    assert not directory.startswith(os.path.abspath(ROOT) + os.sep)


def test_backup_dir_relative_to_data_dir(store):
    cfg = _cfg(dir="my-backups")
    B.configure(cfg, str(store.db_path), os.path.dirname(store.db_path))
    result = B.create_backup("manual", store=store)
    assert os.path.isfile(os.path.join(os.path.dirname(store.db_path), "my-backups",
                                       result["file"]))


# ------------------------------------------------------------------ 回滚
def test_restore_success_restores_counts_and_data(store, cfg):
    _entry(store, "e-before-restore")
    snapshot = B.create_backup("manual", store=store, config=cfg)
    _entry(store, "e-after-snapshot")
    assert store.stats()["entries"] == 2
    result = B.restore_backup(snapshot["id"], store=store, config=cfg)
    assert result["ok"] is True and result["integrity"] == "ok"
    assert result["counts"] == snapshot["counts"]
    assert result["before_restore"]
    assert store.stats()["entries"] == 1
    assert store.get_entry("e-after-snapshot") is None
    assert store.get_entry("e-before-restore") is not None


def test_restore_generates_before_restore_snapshot(store, cfg):
    _entry(store, "e-before-restore")
    snapshot = B.create_backup("manual", store=store, config=cfg)
    _entry(store, "e-after")
    B.restore_backup(snapshot["id"], store=store, config=cfg)
    reasons = [row["reason"] for row in B.list_backups(store=store, config=cfg)]
    assert reasons.count("before_restore") == 1


def test_restore_failure_rolls_back(store, cfg, monkeypatch):
    _entry(store, "e-rollback-target")
    snapshot = B.create_backup("manual", store=store, config=cfg)
    _entry(store, "e-current")
    assert store.stats()["entries"] == 2

    def boom(*_args, **_kwargs):
        raise RuntimeError("注入的校验失败")

    monkeypatch.setattr(B, "_verify_restored", boom)
    with pytest.raises(B.BackupRestoreError) as info:
        B.restore_backup(snapshot["id"], store=store, config=cfg)
    assert "自动还原" in str(info.value)
    # 自动还原到「回滚前」状态：两条条目仍在，store 可继续使用
    assert store.stats()["entries"] == 2
    assert store.get_entry("e-current") is not None
    _entry(store, "e-after-failure")
    assert store.get_entry("e-after-failure") is not None


def test_restore_rejects_tampered_or_missing_file(store, cfg):
    snapshot = B.create_backup("manual", store=store, config=cfg)
    path = os.path.join(_bkdir(store), snapshot["file"])
    with open(path, "ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(B.BackupRestoreError):
        B.restore_backup(snapshot["id"], store=store, config=cfg)
    os.remove(path)
    with pytest.raises(B.BackupRestoreError):
        B.restore_backup(snapshot["id"], store=store, config=cfg)


# ------------------------------------------------------------------ 自动触发
def test_adopt_triggers_auto_adopt_once(store, monkeypatch):
    calls = []

    def fake_create(reason, label="", store=None, config=None, db_path=None):
        calls.append(reason)
        return {"ok": True, "status": "created", "reason": reason, "id": "fake", "file": ""}

    import core.backup as backup_module
    monkeypatch.setattr(backup_module, "create_backup", fake_create)
    result = tidy_apply.adopt(store, {"proposal_id": "p-empty", "ops": []})
    assert calls == ["auto_adopt"]
    assert result["diagnostics"]["backup"]["status"] == "created"


def test_apply_sources_triggers_auto_import_once(store, configured, monkeypatch):
    calls = []
    import core.backup as backup_module
    real = backup_module.create_backup

    def counting(reason, label="", store=None, config=None, db_path=None):
        calls.append(reason)
        return real(reason, label=label, store=store, config=config, db_path=db_path)

    monkeypatch.setattr(backup_module, "create_backup", counting)
    result = import_registry.apply_sources(store, {})
    assert calls == ["auto_import"]
    assert result["backup"]["status"] == "created"


def test_apply_sources_skips_inside_transaction(store, configured, monkeypatch):
    calls = []
    import core.backup as backup_module
    monkeypatch.setattr(backup_module, "create_backup",
                        lambda *args, **kwargs: calls.append(args) or {})
    with store.transaction():
        result = import_registry.apply_sources(store, {})
    assert calls == []
    assert result["backup"]["status"] == "skipped"
