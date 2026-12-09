# -*- coding: utf-8 -*-
"""库导出/导入路由（mixin）：导出分享包、试运行计划、确认落库。

路由注册仍由 PanelApi 统一完成（_ROUTE_SPEC）；放在独立模块是为了让
core/panel_api.py 保持 <400 行（与 panel_import / panel_tidy 同一做法）。
导出只读业务数据；落库走 @_write 门禁（fail-closed），且 apply 前必建快照。
"""
from __future__ import annotations

from . import library_transfer as L
from .panel_guard import PanelError, ok as _ok, safe as _safe, write as _write


def _bundle_of(api, body):
    """请求体取分享包：接受对象或 JSON 字符串；缺 key 给明确提示。"""
    if not isinstance(body, dict) or "bundle" not in body or body.get("bundle") in (None, ""):
        raise PanelError("缺少 bundle：请先选择导出的 library-*.json 分享包")
    try:
        return L.validate_bundle(body["bundle"])
    except L.BundleError as exc:
        raise PanelError(str(exc), exc.status_code) from exc


class PanelLibraryMixin:
    """分享库路由：GET 导出 / POST 试运行 / POST 落库（handler 由 routes 反射取用）。"""

    @_safe
    async def api_library_export(self, req=None):
        bundle = L.export_bundle(self._store())
        return _ok({"bundle": bundle, "summary": L.bundle_summary(bundle),
                    "filename": "library-%s.json" % str(bundle.get("exported_at") or "")
                    .replace("-", "").replace(":", "")})

    @_safe
    async def api_library_import_preview(self, req=None):
        bundle = _bundle_of(self, await self._body(req))
        plan = L.plan_import(self._store(), bundle)
        return _ok({"bundle": L.bundle_summary(bundle), "plan": L.plan_view(plan),
                    "plan_sha256": L.plan_fingerprint(plan),
                    "note": "本次只是试运行：未写库；确认后点「确认落库」才写入 new 部分"})

    @_write
    async def api_library_import_apply(self, req=None):
        body = await self._body(req)
        bundle = _bundle_of(self, body)
        expected = str(body.get("plan_sha256") or "").strip()
        if not expected:
            raise PanelError("缺少 plan_sha256：请先「试运行」再确认落库")
        try:
            result = L.apply_import(self.plugin, self._store(), bundle,
                                    expected_plan_sha256=expected)
        except L.BundleError as exc:
            raise PanelError(str(exc), exc.status_code) from exc
        return _ok(result)
