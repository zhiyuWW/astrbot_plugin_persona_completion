# -*- coding: utf-8 -*-
"""面板导入路由（mixin）：目录预览与语义整理方案生成；路由注册仍由 PanelApi 统一完成。

放在独立模块是为了让 core/panel_api.py 保持 <400 行（与 core/panel_tidy.py 同一做法）。
导入不落库：dry_run=false 走语义整理通道（Jev 判定 + LLM 蓝图）只产 proposal，
用户采纳后才写注入库；无 provider 时由 import_tidy 显式降级并写 degrade_code。
"""
from __future__ import annotations

import inspect
import os

from . import constants as C
from . import panel_guard as G
from .panel_guard import PanelError, ok as _ok, safe as _safe, write as _write


def _plain_sources(store) -> dict:
    """已导入素材面板视图（截断 100 行）；store 不可用时返回空结构。"""
    from . import import_registry
    try:
        return import_registry.panel_view(store, 100)
    except Exception:  # noqa: BLE001 - 面板只读视图不得 500
        return {"items": [], "total": 0, "missing": 0, "preview": {}, "limit": 100}


def _plain(obj):
    """面板信封用的递归序列化：dataclass/对象转 dict，其余原样。"""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_plain(v) for v in obj]
    for name in ("to_dict", "as_dict"):
        fn = getattr(obj, name, None)
        if callable(fn):
            try:
                return _plain(fn())
            except Exception:  # noqa: BLE001
                break
    raw = getattr(obj, "__dict__", None)
    if isinstance(raw, dict):
        return _plain({k: v for k, v in raw.items() if not k.startswith("_")})
    return str(obj)


class PanelImportMixin:
    """导入相关路由：历史、预览、语义方案（handler 由 PanelApi.routes 反射取用）。"""

    def _sources_payload(self, summary=None, items=None) -> dict:
        """既有导入路由的素材登记字段：「将跳过」预览计数 + 已导入素材列表（截断）。"""
        from . import import_registry
        store = getattr(self.plugin, "store", None)
        return {"summary": dict(summary or {}),
                "items": list(items or [])[:50],
                "registry": _plain_sources(store)}

    @_safe
    async def api_import_history(self, req=None):
        limit = self._limit(req)
        return _ok({"limit": limit, "items": _plain(self._s("list_import_runs", limit, default=[]) or [])})

    @_write
    async def api_import(self, req=None):
        body = await self._body(req)
        raw = body.get("dirs") or []
        dirs = raw if isinstance(raw, (list, tuple)) else str(raw).splitlines()
        dirs = [str(item).strip() for item in dirs if str(item).strip()] or G.allowed_import_dirs(self.plugin)
        if not dirs:
            raise PanelError("未配置可导入目录：请在插件设置的 source.import_dirs 里配置，"
                             "或在请求里传入允许的目录")
        allowed, denied = G.denied_dirs(self.plugin, dirs)
        if denied:
            raise PanelError(G.import_denied_message(denied, allowed))
        missing = [item for item in dirs if not os.path.isdir(os.path.expanduser(item))]
        if missing:
            raise PanelError("目录不存在：" + "；".join(missing))
        raw_default = body.get("default_type", None)
        if raw_default is None:
            raw_default = C.get_cfg(getattr(self.plugin, "config", None), "source.default_type", "")
        default_type = G.normalize_default_type(self.plugin, raw_default)
        if bool(body.get("dry_run", True)):
            importer = self._p("make_importer", default=None)
            if importer is None:
                raise PanelError("导入模块不可用（core/importer.py 未就绪）", 503)
            result = importer.scan(dirs, dry_run=True, default_type=default_type)
            if inspect.isawaitable(result):
                result = await result
            report = getattr(result, "report", {}) or {}
            return _ok({"dry_run": True, "mode": "preview", "result": _plain(result),
                        "sources": self._sources_payload(report.get("sources_summary"),
                                                         report.get("materials")),
                        "note": "本次只做解析预览（不调模型、不写库）；传 dry_run=false 生成语义整理方案（只产方案，不落库）"})
        report = self._import_semantic(dirs, default_type)
        if inspect.isawaitable(report):
            report = await report
        summary = (report.get("summary") or {}) if isinstance(report, dict) else {}
        return _ok({"dry_run": False, "mode": "proposal", "applied": False,
                    "sources": self._sources_payload(summary.get("sources"),
                                                     summary.get("materials")),
                    "report": _plain(report),
                    "note": "本次导入只生成整理方案，未写入注入库；请在「语义整理」审阅并采纳"})
