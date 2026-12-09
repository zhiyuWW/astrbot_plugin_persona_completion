# -*- coding: utf-8 -*-
"""注入库备份引擎（v33）：手动/自动快照 + 一键回滚 + 保留策略。

对外 API：configure / create_backup / safe_create / list_backups / delete_backup /
prune_auto / restore_backup / backup_dir。底层实现（快照/替换/还原）在 backup_store.py。
"""
from __future__ import annotations

import logging
import os
import threading
from contextlib import suppress

from . import constants as C
from .backup_store import (AUTO_REASONS, BackupRestoreError, _create_locked, _entry_path,
                           _live_store, _load_manifest, _prune_locked, _reopen,
                           _replace_file, _rollback, _save_manifest, _sha256_file,
                           _stage_copy, _verify_restored)

LOGGER = logging.getLogger(__name__)

REASONS = ("manual", "auto_import", "auto_adopt", "before_rebuild", "before_restore",
           "before_library_import")
_CONTEXT = {"config": None, "db_path": "", "data_dir": ""}
_LOCK = threading.RLock()

def configure(config=None, db_path="", data_dir=""):
    """插件启动时登记运行库与配置；此后 create/list/delete 无需再传。"""
    _CONTEXT["config"] = config
    _CONTEXT["db_path"] = str(db_path or "")
    _CONTEXT["data_dir"] = str(data_dir or "")


def reset_context():
    """清空运行上下文（离线测试专用）。"""
    _CONTEXT.update(config=None, db_path="", data_dir="")


def _settings(config=None) -> dict:
    cfg = config if config is not None else _CONTEXT["config"]
    enabled = bool(C.get_cfg(cfg, "backup.enabled", True))
    try:
        keep = int(C.get_cfg(cfg, "backup.keep_auto", 10))
    except (TypeError, ValueError):
        keep = 10
    raw = str(C.get_cfg(cfg, "backup.dir", "") or "").strip()
    return {"enabled": enabled, "keep_auto": max(1, min(100, keep)),
            "dir": os.path.expanduser(raw) if raw else ""}


def _db_path(store=None, db_path=None) -> str:
    owner = getattr(store, "db_path", "") if store is not None else ""
    return str(db_path or owner or _CONTEXT["db_path"] or "")


def _base_dir(db: str, configured: str) -> str:
    if configured:
        return configured
    if db and _CONTEXT["db_path"] == db and _CONTEXT["data_dir"]:
        return _CONTEXT["data_dir"]
    return os.path.dirname(os.path.abspath(db)) if db else os.path.expanduser("~")


def backup_dir(config=None, store=None, db_path=None) -> str:
    """备份目录：配置了 backup.dir 优先，否则运行库同级的 backups/。"""
    settings = _settings(config)
    db = _db_path(store, db_path)
    if not settings["dir"]:
        return os.path.join(_base_dir(db, ""), "backups")
    if os.path.isabs(settings["dir"]):
        return settings["dir"]
    return os.path.join(_base_dir(db, ""), settings["dir"])


def _create(reason: str, label: str, store, config, db_path, forced: bool = False) -> dict:
    settings = _settings(config)
    if not forced and not settings["enabled"]:
        return {"ok": True, "status": "disabled", "skipped": True, "reason": reason,
                "id": "", "file": "", "label": str(label or "")}
    db = _db_path(store, db_path)
    if not db or db == ":memory:":
        raise BackupRestoreError("运行库路径不可用，无法创建备份")
    if not os.path.isfile(db):
        raise BackupRestoreError("运行库文件不存在：%s" % db)
    directory = backup_dir(config, store, db)
    os.makedirs(directory, exist_ok=True)
    live, owned = _live_store(store, db)
    try:
        with _LOCK:
            return _create_locked(reason, label, live, db, directory, settings)
    finally:
        if owned:
            live.close()


def safe_create(reason, label="", store=None, config=None, db_path=None) -> dict:
    """自动触发点专用：任何失败都返回诊断 dict，绝不抛出（不阻断主流程）。"""
    try:
        return create_backup(reason, label=label, store=store, config=config, db_path=db_path)
    except Exception as exc:  # noqa: BLE001 - 备份失败不得中断采纳/导入
        LOGGER.warning("我来教你怎样开口：自动备份失败（%s）：%s", reason, exc)
        return {"ok": False, "status": "error", "reason": str(reason), "id": "",
                "file": "", "message": str(exc)}


def create_backup(reason, label="", store=None, config=None, db_path=None) -> dict:
    """对运行库做一致性快照并登记 manifest；内容与上一份相同则跳过。"""
    code = str(reason or "").strip()
    if code not in REASONS:
        raise ValueError("非法备份原因码：%s（允许：%s）" % (reason, "、".join(REASONS)))
    try:
        return _create(code, label, store, config, db_path)
    except Exception as exc:  # noqa: BLE001 - 手动/自动都返回诊断，不抛
        LOGGER.warning("我来教你怎样开口：创建备份失败（%s）：%s", code, exc)
        return {"ok": False, "status": "error", "reason": code, "id": "",
                "file": "", "label": str(label or ""), "message": str(exc)}


def list_backups(config=None, verify_sha=False, db_path=None, store=None) -> list:
    """按时间倒序返回备份；文件缺失标记 missing，可选校验 sha256。"""
    db = _db_path(store, db_path)
    directory = backup_dir(config, store, db)
    if not os.path.isdir(directory):
        return []
    manifest = _load_manifest(directory)
    rows = []
    for entry in manifest["backups"]:
        path = _entry_path(directory, entry)
        exists = os.path.isfile(path)
        expected = str(entry.get("sha256") or "")
        item = dict(entry, path=path, present=exists, missing=not exists)
        item["sha256_ok"] = (_sha256_file(path) == expected) if (verify_sha and exists and expected) else None
        rows.append(item)
    rows.sort(key=lambda row: (str(row.get("created_at") or ""), str(row.get("id") or "")),
              reverse=True)
    return rows


def delete_backup(backup_id, config=None, db_path=None, store=None) -> dict:
    """删除指定备份（手动/自动均可）并同步更新 manifest。"""
    target = str(backup_id or "").strip()
    if not target:
        return {"ok": False, "deleted": "", "message": "缺少备份 id"}
    directory = backup_dir(config, store, _db_path(store, db_path))
    with _LOCK:
        manifest = _load_manifest(directory)
        found = next((entry for entry in manifest["backups"]
                      if str(entry.get("id")) == target), None)
        if found is None:
            return {"ok": False, "deleted": "", "message": "备份不存在：%s" % target}
        path = _entry_path(directory, found)
        removed = os.path.isfile(path)
        if removed:
            with suppress(OSError):
                os.remove(path)
        manifest["backups"] = [entry for entry in manifest["backups"]
                               if str(entry.get("id")) != target]
        _save_manifest(directory, manifest)
    return {"ok": True, "deleted": target, "file_removed": removed}


def prune_auto(keep_auto=None, config=None, db_path=None, store=None) -> dict:
    """只裁自动备份中超出 keep 的旧份；手动/操作前快照永不自动删除。"""
    settings = _settings(config)
    try:
        keep = int(keep_auto) if keep_auto is not None else int(settings["keep_auto"])
    except (TypeError, ValueError):
        keep = int(settings["keep_auto"])
    keep = max(1, min(100, keep))
    directory = backup_dir(config, store, _db_path(store, db_path))
    with _LOCK:
        manifest = _load_manifest(directory)
        removed = _prune_locked(manifest, directory, keep)
        if removed:
            _save_manifest(directory, manifest)
    return {"ok": True, "removed": removed, "keep_auto": keep}


def restore_backup(backup_id, store=None, config=None) -> dict:
    """一键回滚：① before_restore 快照 ② 关连接 ③ 原子替换 ④ 校验 ⑤ 失败自动还原。"""
    target = str(backup_id or "").strip()
    directory = backup_dir(config, store, _db_path(store))
    manifest = _load_manifest(directory)
    entry = next((row for row in manifest["backups"]
                  if str(row.get("id")) == target), None)
    if entry is None:
        raise BackupRestoreError("备份不存在：%s" % target)
    source = _entry_path(directory, entry)
    if not os.path.isfile(source):
        raise BackupRestoreError("备份文件缺失：%s" % entry.get("file"))
    expected = str(entry.get("sha256") or "")
    if expected and _sha256_file(source) != expected:
        raise BackupRestoreError("备份文件校验失败（sha256 不一致）：%s" % entry.get("file"))
    db = _db_path(store)
    if store is None or not db or db == ":memory:":
        raise BackupRestoreError("缺少运行库连接，无法安全回滚")
    before = _create("before_restore", "回滚 %s 前快照" % target, store, config, db,
                     forced=True)
    before_path = str(before.get("file_abs") or "")
    if not before_path or not os.path.isfile(before_path):
        raise BackupRestoreError("无法创建回滚前快照，已取消回滚")
    staged = _stage_copy(source, db)
    try:
        _replace_file(store, db, staged)
        info = _verify_restored(store, db, entry.get("counts") or {})
        _reopen(store, db)
    except BaseException as exc:
        _rollback(store, db, before_path)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise BackupRestoreError("回滚失败，已自动还原到操作前状态：%s" % exc) from exc
    return {"ok": True, "id": target, "file": entry.get("file", ""),
            "before_restore": str(before.get("id") or ""),
            "integrity": info["integrity"], "counts": info["counts"]}
