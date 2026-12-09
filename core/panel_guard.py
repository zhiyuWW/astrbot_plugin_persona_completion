# -*- coding: utf-8 -*-
"""面板 Web API 公共工具（SPEC §8）：统一信封、异常兜底、写权限门禁与导入目录白名单。

写权限采用 fail-closed：未配置 advanced.panel_user_ids 时一律拒绝写操作；只读接口放行但
在响应 _meta.weak_auth 标记弱鉴权。导入只允许 source.import_dirs 及其子目录。
"""
from __future__ import annotations
import dataclasses
import logging
import os
import uuid

from . import constants as C

LOG = logging.getLogger("astrbot.plugin.persona_completion.panel")
INTERNAL_ERROR = "内部错误（详见服务端日志）"
WEAK_AUTH_HINT = ("面板写操作已禁用：未配置允许写面板的仪表盘用户名，"
                  "请在插件设置的 advanced.panel_user_ids 里配置")
NO_PERMISSION = "当前仪表盘账号不在 advanced.panel_user_ids 名单内，无法写面板"


class PanelError(Exception):
    """面板业务错误：由 _safe 兜底转成 {ok:false,data:null,error,status} 信封。"""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def ok(data=None):
    return {"ok": True, "data": data, "error": None, "status": 200}


def plain(obj):
    """递归转成 JSON 可序列化结构（面板响应统一用；dataclass / to_dict / __dict__ 均可）。"""
    if obj is None or isinstance(obj, (str, int, float, bool)): return obj
    if isinstance(obj, dict):
        return {str(key): plain(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple, set)): return [plain(item) for item in obj]
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type): return plain(dataclasses.asdict(obj))
    for name in ("to_dict", "as_dict"):
        fn = getattr(obj, name, None)
        if callable(fn):
            try:
                return plain(fn())
            except Exception:  # noqa: BLE001
                break
    raw = getattr(obj, "__dict__", None)
    return plain({k: v for k, v in raw.items() if not k.startswith("_")}) if isinstance(raw, dict) else str(obj)


def err(message, status_code=400):
    return {"ok": False, "data": None, "error": str(message), "status": int(status_code)}


def as_int(value, default=0, low=0, high=None):
    try:
        num = max(low, int(float(value)))
    except (TypeError, ValueError):
        num = max(low, default)
    return min(high, num) if high is not None else num


def _logger(api):
    return getattr(api, "logger", None) or LOG


def _plugin(api):
    return getattr(api, "plugin", None)


def _tag(result, api):
    """成功信封统一带 _meta；只读接口未配置名单时标 weak_auth=true。"""
    if isinstance(result, dict) and result.get("ok") is True:
        meta = dict(result.get("_meta") or {})
        meta["weak_auth"] = weak_auth(_plugin(api))
        result["_meta"] = meta
    return result


def safe(handler):
    """异常不外抛；500 回固定文案 + 异常类型/首行消息 + trace_id（正文与堆栈只进日志）。"""

    async def wrapper(self, req=None):
        try:
            fix = getattr(self, "_req", None)
            return _tag(await handler(self, fix(req) if callable(fix) else req), self)
        except PanelError as exc:
            return err(str(exc), exc.status_code)
        except Exception as exc:  # noqa: BLE001 - 兜底：任何异常都不外抛
            trace_id = uuid.uuid4().hex[:8]
            _logger(self).warning("面板接口 %s 失败 trace_id=%s: %s", handler.__name__,
                                  trace_id, exc, exc_info=True)
            first = str(exc).splitlines()[0][:200] if str(exc) else ""
            detail = "%s（%s: %s）" % (INTERNAL_ERROR, type(exc).__name__, first)
            return err(detail + "，trace_id=" + trace_id, 500)

    return wrapper


def write(handler):
    """写路由统一门禁：未登录 401、名单为空或不在名单 403，通过后标记 weak_auth=False。"""

    @safe
    async def wrapper(self, req=None):
        denial = admin_denial(_plugin(self), req)
        if denial:
            return err(*denial)
        payload = await handler(self, req)
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict):
            data["weak_auth"] = False
        return payload

    return wrapper


def admin_user_ids(plugin):
    """读取 allowed dashboard 用户名；逗号/分号/列表均接受。"""
    raw = C.get_cfg(getattr(plugin, "config", None), "advanced.panel_user_ids", "") or ""
    items = raw if isinstance(raw, (list, tuple)) else str(raw).replace("；", ",").replace(";", ",").split(",")
    return [str(item).strip() for item in items if str(item).strip()]


def weak_auth(plugin):
    return not admin_user_ids(plugin)


def admin_denial(plugin, req):
    """返回 (提示, HTTP 码) 表示拒绝；允许时返回 None。"""
    user = str(getattr(req, "username", "") or "").strip()
    if not user:
        return ("请先登录 AstrBot 仪表盘", 401)
    allow = admin_user_ids(plugin)
    if not allow:
        return (WEAK_AUTH_HINT, 403)
    if user not in allow:
        return (NO_PERMISSION, 403)
    return None


def _realpath(path):
    try:
        return os.path.realpath(os.path.expanduser(str(path).strip()))
    except (OSError, ValueError):
        return ""


def allowed_import_dirs(plugin):
    """source.import_dirs 的 realpath 列表（去空、去重）。"""
    raw = C.get_cfg(getattr(plugin, "config", None), "source.import_dirs", []) or []
    items = raw if isinstance(raw, (list, tuple)) else str(raw).replace("；", ",").replace(";", ",").split(",")
    out = []
    for item in items:
        real = _realpath(item)
        if real and real not in out:
            out.append(real)
    return out


def within(path, base):
    """realpath 前缀比较，按分隔符边界判断，避免 /foo 命中 /foobar。"""
    real, root = _realpath(path), _realpath(base)
    if not real or not root:
        return False
    if real == root:
        return True
    return real.startswith(root.rstrip(os.sep) + os.sep)


def is_allowed_dir(path, allowed):
    return any(within(path, base) for base in (allowed or []))


def denied_dirs(plugin, dirs):
    allowed = allowed_import_dirs(plugin)
    return allowed, [str(item) for item in dirs if not is_allowed_dir(item, allowed)]


def import_denied_message(bad, allowed):
    shown = "、".join(allowed) if allowed else "（未配置 source.import_dirs）"
    return ("目录不在导入白名单：" + "、".join(bad) +
            "；请在插件设置的 source.import_dirs 里配置允许扫描的目录。允许的目录：" + shown)


def import_type_names(plugin):
    """source.import_dirs 各白名单根的一级子目录名（去重、排序）：设置页「默认导入类型」的数据源。"""
    names = set()
    for root in allowed_import_dirs(plugin):
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            if name.startswith("."):
                continue
            if os.path.isdir(os.path.join(root, name)):
                names.add(name)
    return sorted(names)


def normalize_default_type(plugin, value):
    """默认导入类型统一存「种类名」或空串：空=按目录名分流；旧 type_id 换成对应种类名；未知值原样保留。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    store = getattr(plugin, "store", None)
    fn = getattr(store, "list_types", None)
    try:
        rows = list(fn() or []) if callable(fn) else []
    except Exception:  # noqa: BLE001 - 读失败按原名返回，导入期仍会按名称新建
        rows = []
    for row in rows:
        if str(getattr(row, "name", "") or "") == raw:
            return raw
    for row in rows:
        if str(getattr(row, "type_id", "") or "") == raw:
            return str(getattr(row, "name", "") or raw)
    return raw


def normalize_settings(plugin, patch):
    """设置补丁预处理：source.default_type 归一化成种类名/空串（其它组原样返回）。"""
    if not isinstance(patch, dict):
        return patch
    source = patch.get("source")
    if not isinstance(source, dict) or "default_type" not in source:
        return patch
    fixed = dict(source)
    fixed["default_type"] = normalize_default_type(plugin, source.get("default_type"))
    return dict(patch, source=fixed)

