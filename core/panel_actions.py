# -*- coding: utf-8 -*-
"""面板动作后端（类型管理 + 注入对象批量设置），供 core/panel_api.py 的薄处理函数调用。

类型是数据驱动的：前端只消费 `GET /panel/types` 返回的清单与统计，不硬编码任何 type_id；
新增/更新走 `ensure_type/update_type`，删除要求类型下没有条目（有内容一律 409 拒绝）。
"""
from __future__ import annotations

import dataclasses

from . import backup as B, constants as C, models as M, tidy_progress as TP
from .modes import VALID_MODES as _BATCH_MODES
from .panel_guard import PanelError, as_int

_BATCH_ACTIONS = ("mode", "types")


def _plain(obj):
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, dict):
        return {str(key): value for key, value in obj.items()}
    return obj


def _store(api):
    store = getattr(api.plugin, "store", None)
    if store is None:
        raise PanelError("注入库未初始化（存储模块不可用）", 503)
    return store


def types_payload(api):
    """全部类型 + 每个类型的章数/条数（前端据此自适应展示，类型增减无需改代码）。"""
    store = getattr(api.plugin, "store", None)
    raw = api._call(store, "list_types", default=None) or []
    items = []
    for item in raw:
        row = _plain(item)
        if not isinstance(row, dict):
            continue
        stats = api._call(store, "stats", row.get("type_id"), default={}) or {}
        row["stats"] = {key: stats.get(key) for key in ("chapters", "entries", "chars", "inbox_entries")}
        items.append(row)
    return {"items": items, "total": len(items)}


def _new_type_id(name):
    base = "".join(ch for ch in name.lower() if ch.isalnum() or ch in "-_")[:24]
    return "type-" + (base or M.content_hash(name)[:8])


def type_save(api, body):
    """新增或更新类型；未传 type_id 时按名称生成稳定 ID。"""
    store = _store(api)
    name = str(body.get("name", "") or "").strip()
    if not name:
        raise PanelError("类型名称不能为空")
    type_id = str(body.get("type_id", "") or "").strip() or _new_type_id(name)
    description = str(body.get("description", "") or "")
    order = as_int(body.get("order", 0), 0, 0, 9999)
    existing = api._call(store, "get_type", type_id, default=None)
    if existing is None:
        if not description.strip():
            raise PanelError("类型必须填写一句边界说明")
        api._need(store, "ensure_type", "存储不支持新增类型")(
            type_id, name, description, order)
    else:
        api._need(store, "update_type", "存储不支持更新类型")(
            type_id, name=name, description=description, order=order,
            enabled=bool(body.get("enabled", True)))
    return {"type": _plain(api._call(store, "get_type", type_id, default=None)),
            "created": existing is None}


def type_delete(api, body):
    """删除类型：类型下有条目一律 409；只有章节时需 force=true 二次确认。"""
    store = _store(api)
    type_id = str(body.get("type_id", "") or "").strip()
    if not type_id:
        raise PanelError("缺少 type_id")
    stats = api._call(store, "stats", type_id, default={}) or {}
    entries = int(stats.get("entries", 0) or 0)
    if entries > 0:
        raise PanelError("类型下还有 %d 条条目，请先删除或移动条目后再删类型" % entries, 409)
    chapters = int(stats.get("chapters", 0) or 0)
    if chapters > 0 and not bool(body.get("force")):
        raise PanelError("类型下还有 %d 个空章节，确认删除请发送 force=true" % chapters, 409)
    drop = getattr(store, "delete_type", None)
    if not callable(drop):
        raise PanelError("存储不支持删除类型", 503)
    drop(type_id)
    return {"type_id": type_id, "deleted": True}


def _set_mode(binding, mode):
    """写注入状态并同步 enabled（off ⇒ enabled=false）；非法状态 400。"""
    if mode not in _BATCH_MODES:
        raise PanelError("注入状态只能是 off / inject")
    binding.mode, binding.enabled = mode, mode != "off"


def _apply_batch(binding, action, value):
    if action == "mode":
        _set_mode(binding, str(value or "").strip())
    elif action == "types":
        raw = value if isinstance(value, (list, tuple)) else str(value or "").replace("，", ",").split(",")
        picked = [str(item).strip() for item in raw if str(item).strip()]
        # 空列表 = 显式撤销该批窗口的全部种类授权（fail-closed：零候选、不注入），不再是 400；
        # 名称快照仍由 store.upsert_target 按 allowed_types 重算（空列表 ⇒ allowed_type_names=[]）。
        if not picked:
            binding.allowed_types, binding.allowed_type_names = [], []
        else:
            binding.allowed_types = ["*"] if "*" in picked else picked
    else:
        raise PanelError("批量动作只能是 mode / types")
    return binding


def targets_batch(api, body):
    """批量设置注入对象：允许类型与注入状态可在同一次请求里一并写库（每窗口一次 upsert）。"""
    umos = [str(item).strip() for item in (body.get("umos") or []) if str(item).strip()]
    if not umos:
        raise PanelError("缺少要批量设置的 umo")
    if len(umos) > 200:
        raise PanelError("一次最多批量设置 200 个窗口")
    action, value = str(body.get("action", "") or "").strip(), body.get("value")
    # also_mode：可选，动作执行后再统一写注入状态（「应用允许类型并注入」= inject；
    # 「取消允许类型并不注入」= off）。先校验再写库，避免一半窗口成功一半失败；缺省与旧版一致。
    also_mode = str(body.get("also_mode", "") or "").strip()
    if also_mode and also_mode not in _BATCH_MODES:
        raise PanelError("also_mode 只能是 off / inject")
    store = _store(api)
    upsert = api._need(store, "upsert_target", "存储不支持注入对象配置")
    for umo in umos:
        binding = api._call(store, "get_target", umo, default=None) or M.TargetBinding(umo=umo, mode="off")
        _apply_batch(binding, action, value)
        if also_mode:
            _set_mode(binding, also_mode)
        upsert(binding)
    return {"umos": umos, "updated": len(umos), "action": action,
            "value": _plain(value), "also_mode": also_mode or None}

# ---------------------------------------------------------------- 注入库备份动作（v33b）
# 路由数不变：动作经既有 POST panel/settings 进入（body 带 action 即分发到这里，不带 action 仍是配置保存）。
_BACKUP_ACTIONS = ("backup_create", "backup_restore", "backup_delete")
_BACKUP_REASONS = {"manual": "手动", "auto_import": "导入前自动", "auto_adopt": "采纳前自动",
                   "before_library_import": "分享库导入前",
                   "before_rebuild": "重建前", "before_restore": "回滚前"}


def _backup_cfg(api):
    return getattr(api.plugin, "config", None)


def _backup_store(api):
    return getattr(api.plugin, "store", None)


def backup_config(api):
    """备份配置 + 实际目录（dir 为空时解析为数据目录下 backups/，供 UI 显示提示）。"""
    cfg = _backup_cfg(api)
    raw = str(C.get_cfg(cfg, "backup.dir", "") or "")
    try:
        actual = B.backup_dir(config=cfg, store=_backup_store(api))
    except Exception:  # noqa: BLE001 - 目录解析失败按未报告处理
        actual = ""
    return {"enabled": bool(C.get_cfg(cfg, "backup.enabled", True)),
            "keep_auto": as_int(C.get_cfg(cfg, "backup.keep_auto", 10), 10, 1, 100),
            "dir": raw, "dir_actual": actual}


def _backup_row(item):
    """manifest 行 → 前端载荷：时区交给前端 fmtTime，sha256 只给前缀，缺失文件标 orphan。"""
    data = _plain(item)
    if not isinstance(data, dict):
        return {}
    code = str(data.get("reason") or "")
    return {"id": str(data.get("id") or ""), "file": str(data.get("file") or ""),
            "created_at": str(data.get("created_at") or ""), "reason": code,
            "reason_label": _BACKUP_REASONS.get(code, code or "未知"),
            "label": str(data.get("label") or ""), "size": as_int(data.get("size"), 0),
            "counts": data.get("counts") if isinstance(data.get("counts"), dict) else {},
            "sha256": str(data.get("sha256") or "")[:12],
            "orphan": bool(data.get("missing")) or not bool(data.get("present", True))}


def backups_payload(api):
    """既有 GET 载荷追加用：备份列表（时间倒序）+ 备份配置；读失败不抛（列表为空）。"""
    try:
        rows = B.list_backups(config=_backup_cfg(api), store=_backup_store(api)) or []
    except Exception:  # noqa: BLE001 - 备份目录不可读时前端显示空列表
        rows = []
    return {"backups": [_backup_row(row) for row in rows], "backup_config": backup_config(api)}


def _need_confirm(body, action):
    if not bool(body.get("confirm")):
        raise PanelError("%s 需要二次确认：请求体必须带 confirm=true" % action)


def _backup_id(body):
    target = str(body.get("backup_id") or body.get("id") or "").strip()
    if not target:
        raise PanelError("缺少要操作的备份 id")
    return target


def backup_create(api, body):
    """手动备份（原因码 manual）；内容与上一份相同由引擎返回 skipped，不算失败。"""
    result = B.create_backup("manual", label=str(body.get("label") or ""),
                             config=_backup_cfg(api), store=_backup_store(api))
    if not result.get("ok"):
        raise PanelError("创建备份失败：" + str(result.get("message") or "未知原因"), 500)
    payload = backups_payload(api)
    payload.update(created=result.get("status") == "created", backup=str(result.get("id") or ""),
                   skipped=bool(result.get("skipped")))
    return payload


def backup_delete(api, body):
    """删除指定备份（手动/自动均可），必须 confirm=true。"""
    _need_confirm(body, "删除备份")
    target = _backup_id(body)
    result = B.delete_backup(target, config=_backup_cfg(api), store=_backup_store(api))
    if not result.get("ok"):
        raise PanelError(str(result.get("message") or "删除备份失败"), 404)
    payload = backups_payload(api)
    payload.update(deleted=target)
    return payload


def backup_restore(api, body):
    """一键回滚：必须 confirm=true；重建运行中拒绝（回滚会整体替换运行库）。"""
    _need_confirm(body, "回滚备份")
    target = _backup_id(body)
    store = _backup_store(api)
    if TP.busy(store):
        progress = TP.view(store)
        raise PanelError("全量重建正在运行（%s），回滚会替换运行库，请等重建结束后再试"
                         % (progress.get("message") or "进行中"), 409)
    try:
        result = B.restore_backup(target, config=_backup_cfg(api), store=store)
    except B.BackupRestoreError as exc:
        raise PanelError(str(exc), 409) from exc
    payload = backups_payload(api)
    payload.update(restored=target, counts=result.get("counts") or {},
                   before_restore=str(result.get("before_restore") or ""),
                   integrity=str(result.get("integrity") or ""))
    return payload


def is_backup_action(body):
    return isinstance(body, dict) and str(body.get("action") or "").strip() in _BACKUP_ACTIONS


def backup_action(api, body):
    handlers = {"backup_create": backup_create, "backup_restore": backup_restore,
                "backup_delete": backup_delete}
    return handlers[str(body.get("action") or "").strip()](api, body)
