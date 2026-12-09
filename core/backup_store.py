# -*- coding: utf-8 -*-
"""注入库备份底层（v33）：一致性快照 / manifest / 原子替换 / 回滚还原。

存储层纪律：本模块不新建 sqlite 连接（gate 只允许 store/identity 直连 sqlite）；
快照复用运行库连接的 VACUUM INTO；只读探测用临时 LibraryStore(auto_init=False)。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import threading
import time
import uuid
from contextlib import suppress

from . import constants as C  # noqa: F401 - 配置口径由上层传入，这里保留常量依赖

LOGGER = logging.getLogger(__name__)

AUTO_REASONS = ("auto_import", "auto_adopt")


MANIFEST_NAME = "manifest.json"


_COUNT_KEYS = ("types", "chapters", "sections", "entries", "targets")


class BackupRestoreError(RuntimeError):
    """回滚失败（已尽力自动还原到操作前状态）。"""


def _now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _manifest_path(directory: str) -> str:
    return os.path.join(directory, MANIFEST_NAME)


def _load_manifest(directory: str) -> dict:
    try:
        with open(_manifest_path(directory), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {"version": 1, "backups": []}
    rows = data.get("backups") if isinstance(data, dict) else None
    clean = [dict(row) for row in (rows or [])
             if isinstance(row, dict) and row.get("id") and row.get("file")]
    return {"version": 1, "backups": clean}


def _save_manifest(directory: str, data: dict) -> None:
    os.makedirs(directory, exist_ok=True)
    path = _manifest_path(directory)
    staged = path + ".swap"
    with open(staged, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(staged, path)


def _entry_path(directory: str, entry: dict) -> str:
    return os.path.join(directory, str(entry.get("file") or ""))


def _table_count(conn, table: str) -> int:
    try:
        return int(conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0])
    except Exception:  # noqa: BLE001 - 旧库缺表/缺列按 0 计
        return 0


def _counts(store) -> dict:
    return {table: _table_count(store._conn, table) for table in _COUNT_KEYS}


def _snapshot_counts(store, path: str) -> dict:
    """挂载快照文件只读计数（ATTACH 不改写快照文件内容）。"""
    conn = store._conn
    conn.execute("ATTACH DATABASE ? AS backup_probe", (path,))
    try:
        return {table: _table_count(conn, "backup_probe." + table) for table in _COUNT_KEYS}
    finally:
        with suppress(Exception):
            conn.execute("DETACH DATABASE backup_probe")


def _live_store(store, db: str):
    """没有传入运行库连接时临时开一个不建表的连接；返回 (store, 是否自建)。"""
    if store is not None:
        return store, False
    from .store import LibraryStore
    return LibraryStore(db, auto_init=False), True


def _vacuum_into(store, target: str) -> None:
    with suppress(OSError):
        os.remove(target)
    store._conn.execute("VACUUM INTO ?", (target,))


def _allocate(directory: str, stamp: str, reason: str):
    stem = "library-%s-%s" % (stamp, reason)
    name, order = stem + ".db", 1
    while os.path.exists(os.path.join(directory, name)):
        name = "%s-%d.db" % (stem, order)
        order += 1
    return {"id": name[:-3], "file": name}, os.path.join(directory, name)


def _last_existing(manifest: dict, directory: str):
    for entry in reversed(manifest["backups"]):
        if os.path.isfile(_entry_path(directory, entry)):
            return entry
    return None


def _prune_locked(manifest: dict, directory: str, keep_auto: int) -> list:
    """只裁自动备份：保留最新 keep_auto 份，缺失文件的自动项一并清理。"""
    auto = [entry for entry in manifest["backups"] if entry.get("reason") in AUTO_REASONS]
    present = [entry for entry in auto if os.path.isfile(_entry_path(directory, entry))]
    missing = [entry for entry in auto if not os.path.isfile(_entry_path(directory, entry))]
    drop = (present[:-keep_auto] if keep_auto else present) + missing
    drop_ids = {str(entry.get("id")) for entry in drop}
    for entry in drop:
        with suppress(OSError):
            os.remove(_entry_path(directory, entry))
    manifest["backups"] = [entry for entry in manifest["backups"]
                           if str(entry.get("id")) not in drop_ids]
    return [str(entry.get("id")) for entry in drop]


def _create_locked(reason: str, label: str, live, db: str, directory: str,
                   settings: dict) -> dict:
    manifest = _load_manifest(directory)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    entry, target = _allocate(directory, stamp, reason)
    _vacuum_into(live, target)
    try:
        digest = _sha256_file(target)
        previous = _last_existing(manifest, directory)
        if previous and str(previous.get("sha256") or "") == digest:
            os.remove(target)
            return dict(previous, ok=True, status="skipped", skipped=True,
                        file_abs=_entry_path(directory, previous),
                        message="内容与上一份备份一致，已跳过")
        entry.update(created_at=_now_utc(), reason=reason, label=str(label or "")[:120],
                     size=os.path.getsize(target), sha256=digest,
                     counts=_snapshot_counts(live, target), source=str(db))
        manifest["backups"].append(entry)
        if reason in AUTO_REASONS:
            _prune_locked(manifest, directory, int(settings.get("keep_auto") or 10))
        _save_manifest(directory, manifest)
    except BaseException:
        with suppress(OSError):
            os.remove(target)
        raise
    return dict(entry, ok=True, status="created", skipped=False,
                file_abs=_entry_path(directory, entry))


def _stage_copy(source: str, db: str) -> str:
    staged = db + ".restore-" + uuid.uuid4().hex[:8]
    shutil.copyfile(source, staged)
    with open(staged, "r+b") as handle:
        handle.flush()
        os.fsync(handle.fileno())
    return staged


def _fsync_dir(path: str) -> None:
    try:
        handle = os.open(path, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)
    except OSError:
        pass


def _replace_file(store, db: str, staged: str) -> None:
    """关连接 -> 清旧 wal/shm -> 原子替换运行库（临时文件与库同目录）。"""
    with suppress(Exception):
        store.close()
    for suffix in ("-wal", "-shm"):
        with suppress(OSError):
            os.remove(db + suffix)
    os.replace(staged, db)
    _fsync_dir(os.path.dirname(os.path.abspath(db)))


def _open_probe(db: str):
    from .store import LibraryStore
    try:
        return LibraryStore(db, auto_init=False)
    except TypeError:  # pragma: no cover - 兼容无 auto_init 参数的子类
        return LibraryStore(db)


def _reopen(store, db: str) -> None:
    """把新连接换回原 store 对象，保持所有持有者引用有效。

    回滚源是同版本运行库快照，表结构已就绪，不再跑 init_schema 的整库迁移
    （迁移在历史脏数据上可能抛错，会把回滚后的库留在半初始化状态）；只补 FTS 探测。
    """
    from .store import LibraryStore
    fresh = LibraryStore(db, auto_init=False)
    with suppress(Exception):
        fresh._init_fts()
    store.__dict__.update(fresh.__dict__)


def _verify_restored(store, db: str, expected: dict) -> dict:
    probe = _open_probe(db)
    try:
        integrity = str(probe._conn.execute("PRAGMA integrity_check").fetchone()[0])
        counts = _counts(probe)
    finally:
        with suppress(Exception):
            probe.close()
    if integrity.lower() != "ok":
        raise BackupRestoreError("回滚后完整性校验失败：%s" % integrity)
    mismatch = [key for key, value in (expected or {}).items()
                if key in counts and int(value or 0) != int(counts[key])]
    if mismatch:
        detail = "、".join("%s 期望 %s 实际 %s" % (key, expected[key], counts[key])
                          for key in mismatch)
        raise BackupRestoreError("回滚后四层计数校验失败：%s" % detail)
    return {"integrity": integrity, "counts": counts}


def _rollback(store, db: str, snapshot: str) -> None:
    """用操作前快照覆盖运行库并重开；二次失败抛明确错误交给人工。"""
    staged = _stage_copy(snapshot, db)
    try:
        _replace_file(store, db, staged)
        probe = _open_probe(db)
        try:
            integrity = str(probe._conn.execute("PRAGMA integrity_check").fetchone()[0])
        finally:
            with suppress(Exception):
                probe.close()
        if integrity.lower() != "ok":
            raise BackupRestoreError("还原后完整性校验失败：%s" % integrity)
        _reopen(store, db)
    except Exception as exc:  # noqa: BLE001
        with suppress(OSError):
            os.remove(staged)
        raise BackupRestoreError(
            "自动还原失败，需人工用 %s 覆盖运行库：%s" % (snapshot, exc)) from exc
