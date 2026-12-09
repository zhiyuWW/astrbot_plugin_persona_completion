# -*- coding: utf-8 -*-
"""随包初始库引导：首次播种 + 随包库换版本时备份后重播。

安装脚本与安装包都会带上 devdata/library.db，它只在两种时机被使用：
1. 空库且从未引导过：直接播种（旧行为，保证刚装好时注入库不是空的）；
2. 已引导过、但随包库内容指纹变了：先把现有库备份为 library.db.bak-<时间戳>，再重新播种。

若检测到用户自己改过库（新增/删除过条目、跑过导入、或跑过全量重建），只跳过并写日志，
绝不静默覆盖用户数据；跳过会记下该版本号，避免每次启动重复判断。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import time

MARKER_KEY = "devdata_seeded"          # 旧版标记：只写布尔值，表示「播种过」，没有版本
STATE_KEY = "devdata_bundle"           # 新版标记：{version: 指纹, entries: 播种条数, seeded_at}
SKIP_KEY = "devdata_skipped_version"   # 因用户改库而跳过的随包库版本


def bundle_version(bundle_path):
    """随包库内容指纹（sha256 前 16 位）；文件不存在时返回空串。"""
    if not os.path.isfile(bundle_path):
        return ""
    digest = hashlib.sha256()
    with open(bundle_path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()[:16]


def _entries(store):
    stats = (store.stats() if store is not None else None) or {}
    return int(stats.get("entries", 0) or 0)


def _state(store):
    value = store.get_kv(STATE_KEY, {}) if store is not None else {}
    return value if isinstance(value, dict) else {}


def _has_import_history(store):
    if store is None or not hasattr(store, "list_import_runs"):
        return False
    try:
        return bool(store.list_import_runs(1))
    except Exception:  # noqa: BLE001 - 旧库缺表时按未导入处理
        return False


def _rebuilt_since_seed(store, state):
    """播种之后跑过全量重建吗？随包库自带的旧报告时间早于播种时间，不算用户操作。"""
    seeded_at = str(state.get("seeded_at") or "")
    if store is None or not seeded_at:
        return False
    for key in ("rebuild_full_report", "pre_full_rebuild_archive"):
        report = store.get_kv(key)
        if not isinstance(report, dict):
            continue
        stamp = str(report.get("at") or report.get("finished_at") or "")
        if stamp and stamp > seeded_at:
            return True
    return False


def _user_modified(store, state):
    """用户是否自己改过库：跑过导入、播种后跑过全量重建，或条目数与播种时不一致。"""
    if store is None:
        return False
    if _has_import_history(store) or _rebuilt_since_seed(store, state):
        return True
    seeded_entries = state.get("entries")
    if seeded_entries is None:
        return False
    return _entries(store) != int(seeded_entries)


def should_seed(store, bundle_path):
    """空库 + 未引导过 + 自带库存在 -> 需要首次播种；任一条件不满足返回 False。"""
    if store is None or not os.path.isfile(bundle_path):
        return False
    if store.get_kv(MARKER_KEY) or _state(store):
        return False
    return _entries(store) == 0


def plan(store, bundle_path):
    """决定本次启动该做什么，返回 {action, version, reason}；action 取值见下方说明。

    seed=空库首次播种；reseed=随包库换版本，备份后重播；skip=用户改过库，保留不覆盖；
    none=无需动作。
    """
    version = bundle_version(bundle_path)
    if not version:
        return {"action": "none", "version": "", "reason": "随包初始库不存在"}
    if should_seed(store, bundle_path):
        return {"action": "seed", "version": version, "reason": "空库首次播种"}
    state = _state(store)
    if state.get("version") == version:
        return {"action": "none", "version": version, "reason": "随包库版本未变"}
    if store.get_kv(SKIP_KEY) == version:
        return {"action": "none", "version": version, "reason": "该版本此前已因用户改库跳过"}
    if _user_modified(store, state):
        return {"action": "skip", "version": version, "reason": "用户自己改过库，保留当前库"}
    return {"action": "reseed", "version": version, "reason": "随包库版本变化，备份旧库后重新播种"}


def _backup(db_path):
    """把现有库复制为 library.db.bak-<时间戳>；没有旧库时返回空串。"""
    if not os.path.isfile(db_path):
        return ""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = db_path + ".bak-" + stamp
    counter = 1
    while os.path.exists(target):
        target = db_path + ".bak-" + stamp + "-" + str(counter)
        counter += 1
    shutil.copyfile(db_path, target)
    return target


def seed(store, bundle_path, db_path):
    """关闭 store，备份旧库后用自带库替换；调用方负责重新打开 store。返回备份路径。"""
    if not os.path.isfile(bundle_path):
        return ""
    if store is not None:
        store.close()
    backup = _backup(db_path)
    for path in (db_path, db_path + "-wal", db_path + "-shm"):
        if os.path.isfile(path):
            os.remove(path)
    shutil.copyfile(bundle_path, db_path)
    return backup


def mark_seeded(store, version):
    """写播种标记：记录随包库版本与播种时的条目数，供下次判断是否需要升级。"""
    if store is None:
        return
    store.set_kv(STATE_KEY, {"version": str(version or ""), "entries": _entries(store),
                             "seeded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    store.set_kv(MARKER_KEY, True)


def apply(store, bundle_path, db_path, opener):
    """按 plan 执行播种/升级；返回 {store, action, backup, logs}，调用方改用返回的 store。"""
    decision = plan(store, bundle_path)
    action = str(decision.get("action") or "none")
    logs, backup = [], ""
    if action == "skip":
        mark_skipped(store, decision.get("version", ""))
        logs.append("随包初始库版本变化但用户自己改过库，保留当前库（%s）"
                    % decision.get("reason", ""))
    elif action in ("seed", "reseed"):
        backup = seed(store, bundle_path, db_path)
        store = opener()
        mark_seeded(store, decision.get("version", ""))
        logs.append(("随包初始库版本变化，旧库已备份到 %s 后重新播种" % backup) if backup
                    else "已用自带初始库初始化注入库")
    return {"store": store, "action": action, "backup": backup, "logs": logs}


def mark_skipped(store, version):
    """记下「该随包库版本因用户改库而跳过」，避免每次启动重复判断与刷日志。"""
    if store is not None:
        store.set_kv(SKIP_KEY, str(version or ""))


def resolve_data_dir(plugin_name: str, base):
    """解析可写数据目录：宿主插件数据目录优先，退回随包 data/（失败不抛出）。"""
    from pathlib import Path
    candidates = []
    try:
        from astrbot.core.star.star_tools import StarTools
        candidates.append(Path(StarTools.get_data_dir(plugin_name)))
    except Exception:  # noqa: BLE001 - 非宿主环境
        pass
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path
        candidates.append(Path(get_astrbot_plugin_data_path()) / plugin_name)
    except Exception:  # noqa: BLE001 - 非宿主环境
        pass
    candidates.append(Path(base) / "data")
    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            if os.access(str(path), os.W_OK):
                return path
        except OSError:
            continue
    return Path(base) / "data"


def pick_embedding_provider(context, configured):
    """嵌入 provider：配置 id 与活体列表比对命中才用，否则静默回落第一个可用项。"""
    try:
        getter = getattr(context, "get_all_embedding_providers", None)
        items = list(getter() or []) if callable(getter) else []
    except Exception:  # noqa: BLE001 - 枚举失败按无嵌入降级
        items = []
    try:
        from .recall import provider_pid
    except Exception:  # noqa: BLE001 - 离线单测
        provider_pid = None
    for item in items:
        if configured and callable(provider_pid) and provider_pid(item) == configured:
            return item
    return items[0] if items else None
