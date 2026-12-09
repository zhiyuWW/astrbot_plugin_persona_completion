# -*- coding: utf-8 -*-
"""面板设置路由（v59 从 core/panel_api.py 拆出，控单文件行数）。

路径与信封不变：`/settings GET` 读配置、`/settings POST` 热更新并落盘。v59 增量：
响应新增 `defaults`（全部默认值，前端「恢复默认」直接取用，不硬编码）。v75：场景摘要
整组已从 schema/面板删除，原来的 `effective.scene` 死契约一并移除，响应只留 settings/defaults。
"""
from __future__ import annotations

import inspect

from . import panel_actions as A
from . import panel_guard as G
from .panel_guard import PanelError, ok as _ok, plain as _plain, safe as _safe, write as _write


class PanelSettingsMixin:
    """设置读写混入：PanelApi 继承本类即获得 /settings 两条路由。"""

    def _settings_payload(self):
        """GET/POST 共用响应体：settings=原始值，defaults=默认值。"""
        return {"settings": _plain(self._p("get_settings", default={})),
                "defaults": _plain(self._p("get_setting_defaults", default={}))}

    @_safe
    async def api_settings_get(self, req=None):
        data = self._settings_payload()
        data.update(import_type_names=G.import_type_names(self.plugin),
                    weak_auth=G.weak_auth(self.plugin),
                    backup_dir=A.backup_config(self)["dir_actual"])
        return _ok(data)

    @_write
    async def api_settings_save(self, req=None):
        body = await self._body(req)
        if A.is_backup_action(body): return _ok(A.backup_action(self, body))
        patch = G.normalize_settings(self.plugin, body.get("settings", {}))
        if not isinstance(patch, dict): raise PanelError("settings 必须是对象")
        apply = self._need(self.plugin, "apply_settings", "配置热更新不可用")
        changed = apply(patch)
        if inspect.isawaitable(changed): changed = await changed
        return _ok(dict(changed=_plain(changed), **self._settings_payload()))
