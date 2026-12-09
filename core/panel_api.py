# -*- coding: utf-8 -*-
"""面板 Web API（SPEC §8，27 条路由）：统一信封 {ok,data,error,status}，异常不外抛。
只依赖 core.constants / core.models 与插件对象暴露的工厂与读接口；核心模块缺失或异常时
返回错误信封（status 即 HTTP 码）；成功信封另带 _meta.weak_auth。写操作统一走
core/panel_guard.write 门禁（fail-closed，未配置 advanced.panel_user_ids 一律 403）。
"""
from __future__ import annotations
import dataclasses, inspect, os
try:
    from astrbot.api.web import json_response, request as _PROXY
except Exception:  # noqa: BLE001 - 离线测试 / 旧宿主
    json_response = _PROXY = None
from . import constants as C, models as M
from . import panel_actions as A, panel_proposals as P
from .panel_tidy import TidyRoutesMixin  # 全量重建/语义整理审阅路由（独立模块控行数）
from .panel_import import _plain_sources, PanelImportMixin  # 导入/预览路由（独立模块控行数）
from .panel_library import PanelLibraryMixin  # 库导出/导入（分享库）路由（独立模块控行数）
from .panel_settings import PanelSettingsMixin  # 设置读写 + 场景提示词默认值（独立模块控行数）
from .embed_sync import rebuild_run as _rebuild_run  # async 入口：先 await 真实向量再同步重建
from . import injection_log as ILOG, scene_probe
from . import panel_guard as G
from .modes import VALID_MODES as _MODES
from .panel_guard import PanelError, as_int as _as_int, err as _err, ok as _ok, plain as _plain
from .panel_guard import safe as _safe, write as _write
ROUTE_PREFIX = "/" + C.PLUGIN_NAME + "/panel"
_MAX_BATCH, _MAX_CHARS = 500, 20000
def _brief(provider):
    meta = None
    fn = getattr(provider, "meta", None)
    if callable(fn):
        try:
            meta = fn()
        except Exception:  # noqa: BLE001
            meta = None
    pid = getattr(meta, "id", "") or getattr(provider, "provider_id", "") or getattr(provider, "id", "")
    name = getattr(meta, "name", "") or getattr(provider, "name", "") or pid
    model = getattr(meta, "model", "") or getattr(provider, "model", "") or ""
    return {"id": str(pid or ""), "name": str(name or provider.__class__.__name__), "model": str(model)}
class PanelApi(PanelSettingsMixin, PanelImportMixin, PanelLibraryMixin, TidyRoutesMixin):
    def __init__(self, plugin):
        self.plugin = plugin
        self.logger = getattr(plugin, "logger", None) or G.LOG
        self.registered = 0
    _ROUTE_SPEC = ("/bootstrap GET api_bootstrap 面板启动数据|/windows GET api_windows 注入对象窗口清单|"
                   "/targets POST api_target_upsert 保存注入对象|/targets DELETE api_target_delete 删除注入对象|"
                   "/targets/delete POST api_target_delete 删除注入对象bridge通道|/targets/batch POST api_targets_batch 批量设置注入对象|/types GET api_types_get 类型清单与统计|/types POST api_types_save 新增或更新类型|"
                   "/types/delete POST api_types_delete 删除类型bridge通道|"
                   "/library GET api_library 注入库树|/entry GET api_entry_get 条目全文|/entry POST api_entry_save 新建/更新条目|"
                   "/entries/batch-delete POST api_entries_delete 批量删除条目|/entries/move POST api_entries_move 移动条目到章节|"
                   "/import POST api_import 扫描导入|/import/history GET api_import_history 导入历史|"
                   "/rebuild/score GET api_rebuild_score 重建需求度|/rebuild POST api_rebuild_run 手动重建|"
                   "/rebuild/history GET api_rebuild_history 重建历史|/settings GET api_settings_get 读取配置|"
                   "/settings POST api_settings_save 保存配置|/diagnostics GET api_diagnostics 运行诊断|"
                   "/proposals GET api_proposals_get 待审拆分提议|"
                   "/proposals/generate POST api_proposals_generate 生成拆分提议|"
                   "/proposals/decide POST api_proposals_decide 采纳或忽略提议|"
                   "/library/export GET api_library_export 导出分享库JSON包|"
                   "/library/import/preview POST api_library_import_preview 试运行分享库导入|"
                   "/library/import/apply POST api_library_import_apply 确认落库分享库|"
                   + TidyRoutesMixin.EXTRA_ROUTES)
    def routes(self):
        out = []
        for item in self._ROUTE_SPEC.split("|"):
            path, method, name, desc = item.split()
            out.append((path, [method], getattr(self, name), desc))
        return out
    def register(self):
        reg = getattr(getattr(self.plugin, "context", None), "register_web_api", None)
        if not callable(reg):
            self.logger.warning("宿主缺少 register_web_api，面板 API 跳过注册")
            return 0
        count = 0
        for suffix, methods, handler, desc in self.routes():
            try:
                reg(ROUTE_PREFIX + suffix, self._http(handler), methods, desc)
                count += 1
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("注册面板路由 %s 失败: %s", suffix, exc)
        self.registered = count
        return count
    def _http(self, handler):
        async def wrapped(**kwargs):
            payload = await handler()
            if json_response is None: return payload
            status = int(payload.get("status", 200)) if isinstance(payload, dict) else 200
            try:
                return json_response(payload, status_code=status)
            except Exception:  # noqa: BLE001
                return payload
        return wrapped
    def _req(self, req):
        return req if req is not None else _PROXY
    def _query(self, req, key, default=""):
        raw = getattr(req, "query", None)
        try:
            value = raw.get(key, default) if raw is not None else default
        except Exception:  # noqa: BLE001
            return default
        return default if value is None else value
    def _limit(self, req, default=20, high=200):
        return _as_int(self._query(req, "limit", default), default, 1, high)
    async def _body(self, req):
        try:
            body = await req.json(default={}) if hasattr(req, "json") else {}
        except Exception:  # noqa: BLE001
            return {}
        return body if isinstance(body, dict) else {}
    def _store(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            raise PanelError("注入库未初始化（存储模块不可用）", 503)
        return store
    def _call(self, obj, name, *args, default=None, **kwargs):
        fn = getattr(obj, name, None)
        if not callable(fn): return default
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("%s 调用失败: %s", name, exc)
            return default
    def _need(self, obj, name, message):
        fn = getattr(obj, name, None)
        if not callable(fn):
            raise PanelError(message, 503)
        return fn
    def _s(self, name, *args, default=None, **kwargs):
        return self._call(getattr(self.plugin, "store", None), name, *args, default=default, **kwargs)
    def _p(self, name, *args, default=None, **kwargs):
        return self._call(self.plugin, name, *args, default=default, **kwargs)
    def _rebuild(self):
        engine = self._p("make_rebuild_engine", default=None)
        if engine is None:
            raise PanelError("重建模块不可用（core/rebuild.py 未就绪）", 503)
        return engine
    def _providers(self):
        ctx = getattr(self.plugin, "context", None)
        def pick(attr):
            for source in (getattr(ctx, "provider_manager", None), ctx):
                items = getattr(source, attr, None) if source is not None else None
                if items: return [_brief(item) for item in items]
            return []
        out = {key: pick(attr) for key, attr in (("chat", "provider_insts"), ("embedding", "embedding_provider_insts"), ("rerank", "rerank_provider_insts"), ("decision", "decision_provider_insts"))}
        out["decision_ready"] = getattr(ctx, "decision", None) is not None or bool(out["decision"])
        return out
    def _attach_triggers(self, rows, mapping):
        """把某层触发词挂到每行（键名 triggers，缺省空列表）；四层共用。"""
        mapping = mapping or {}
        out = []
        for row in rows or []:
            if not isinstance(row, dict):
                out.append(row)
                continue
            key = (row.get("entry_id") or row.get("section_id")
                   or row.get("chapter_id") or row.get("type_id") or "")
            out.append(dict(row, triggers=list(mapping.get(str(key)) or [])))
        return out
    def _binding_view(self, binding):
        data, resolved = _plain(binding), self._call(getattr(self.plugin, "store", None), "resolve_grant", binding, default={}) or {}
        if not isinstance(data, dict): return data
        data.update(allowed_types=list(resolved.get("type_ids") or []), allowed_type_names=list(data.get("allowed_type_names") or []), allowed_types_stale=list(resolved.get("stale_names") or []))
        return data

    def _entry_summary(self, entry):
        data = _plain(entry)
        if not isinstance(data, dict): return {}
        summary = {key: data.get(key) for key in ("entry_id", "type_id", "chapter_id", "title", "summary",
                   "section_id", "role", "status", "tags", "updated_at")}
        return dict(summary, chars=len(str(data.get("text", "") or "")))
    def _tags(self, raw):
        if isinstance(raw, str): raw = raw.replace("，", ",").split(",")
        return [str(i).strip() for i in raw if str(i).strip()] if isinstance(raw, (list, tuple)) else []
    def _build_binding(self, body):
        umo = str(body.get("umo", "") or "").strip()
        if not umo: raise PanelError("缺少 umo")
        mode = str(body.get("mode", "off") or "off").strip()
        if mode not in _MODES:
            raise PanelError("注入模式只能是 off / inject")
        raw = body.get("allowed_types", [])
        if isinstance(raw, str): raw = [part.strip() for part in raw.replace("，", ",").split(",") if part.strip()]
        if not isinstance(raw, (list, tuple)):
            raise PanelError("allowed_types 必须是字符串列表")
        return M.TargetBinding(umo=umo, enabled=bool(body.get("enabled", True)), mode=mode,
                               allowed_types=self._tags(raw), note=str(body.get("note", "") or ""),
                               updated_at=M.now_iso())
    def _entry_payload(self, body):
        text = str(body.get("text", "") or "")
        if not text.strip():
            raise PanelError("条目正文不能为空")
        if len(text) > _MAX_CHARS:
            raise PanelError("条目正文超过 %d 字上限" % _MAX_CHARS)
        status = str(body.get("status", "active") or "active")
        if status not in ("active", "archived"):
            raise PanelError("status 只能是 active / archived")
        payload = {"title": str(body.get("title", "") or "").strip(), "text": text,
                   "summary": str(body.get("summary", "") or ""), "tags": self._tags(body.get("tags")),
                   "status": status}
        payload.update({key: str(body.get(key, "") or "").strip() for key in ("type_id", "chapter_id", "section_id")})
        return payload
    def _next_id(self, store, type_id, chapter_id):
        seq = len(self._call(store, "list_entries", type_id=type_id, chapter_id=chapter_id, status=None, default=[]) or []) + 1
        while seq < 10000:
            candidate = M.make_entry_id(type_id, M.chapter_slug(chapter_id, type_id), seq)
            if self._call(store, "get_entry", candidate, default=None) is None: return candidate
            seq += 1
        raise PanelError("无法分配新的 entry_id", 500)
    def _create_entry(self, store, payload):
        for key in ("type_id", "chapter_id", "title"):
            if not payload.get(key):
                raise PanelError("新建条目需要 " + key)
        now = M.now_iso()
        fields = dict(payload, entry_id=self._next_id(store, payload["type_id"], payload["chapter_id"]),
                      role="body", source_file="panel", content_hash=M.content_hash(payload["text"]),
                      created_at=now, updated_at=now)
        try:
            return str(getattr(store.create_entry(M.entry_from_dict(fields)), "entry_id", "") or fields["entry_id"])
        except ValueError as exc:
            raise PanelError(str(exc), 409) from exc
    @_safe
    async def api_bootstrap(self, req=None):
        store = getattr(self.plugin, "store", None)
        types = self._call(store, "list_types", default=None) or [dict(item) for item in C.BUILTIN_TYPES]
        diag = _plain(self._p("diag", default={}))
        degraded = store is None or (bool(diag.get("degraded")) if isinstance(diag, dict) else True)
        return _ok({"types": _plain(types), "chapters": _plain(self._call(store, "list_chapters", default=[]) or []),
                    "sections": _plain(self._call(store, "list_sections", default=[]) or []),
                    "settings": _plain(self._p("get_settings", default={})), "providers": self._providers(),
                    "import_type_names": G.import_type_names(self.plugin),
                    "import_sources": _plain_sources(getattr(self.plugin, "store", None)),
                    "version": C.PLUGIN_VERSION, "degraded": degraded, "diag": diag})
    @_safe
    async def api_windows(self, req=None):
        base = {"items": [], "source": "", "degraded": False, "reason": ""}
        bridge = self._p("get_bridge", default=None)
        if bridge is None:
            base.update(degraded=True, reason="陪伴插件身份桥不可用（见诊断页）")
            return _ok(base)
        try:
            result = bridge.list_windows()
            if inspect.isawaitable(result): result = await result
            windows, meta = result if isinstance(result, tuple) and len(result) == 2 else (result, {})
            meta = meta if isinstance(meta, dict) else {}
            items = []
            for window in windows or []:
                item = _plain(window)
                if isinstance(item, dict):
                    item["binding"] = self._binding_view(self._s("get_target", item.get("umo", ""), default=None))
                    items.append(item)
        except Exception as exc:  # noqa: BLE001
            base.update(degraded=True, reason="读取窗口失败：" + str(exc))
            return _ok(base)
        base.update(items=items, source=str(meta.get("source", "")), reason=str(meta.get("reason", "")),
                    degraded=bool(meta.get("degraded", False)))
        return _ok(base)
    @_safe
    async def api_library(self, req=None):
        type_id = str(self._query(req, "type_id", "") or "") or None
        chapter_id = str(self._query(req, "chapter_id", "") or "") or None
        section_id = str(self._query(req, "section_id", "") or "") or None
        store = getattr(self.plugin, "store", None)
        rows = [self._entry_summary(entry) for entry in (
            self._call(store, "list_entries", type_id=type_id, chapter_id=chapter_id,
                       section_id=section_id, default=[]) or [])]
        chapters = self._call(store, "list_chapters", type_id, default=[]) or []
        sections = self._call(store, "list_sections", type_id, chapter_id, default=[]) or []
        maps = self._call(store, "trigger_maps", default={}) or {}
        rows = self._attach_triggers(rows, maps.get("entries"))
        return _ok({"type_id": type_id, "chapter_id": chapter_id, "section_id": section_id,
                    "chapters": self._attach_triggers(_plain(chapters), maps.get("chapters")),
                    "sections": self._attach_triggers(_plain(sections), maps.get("sections")),
                    "entries": rows, "total": len(rows),
                    "trigger_maps": {"types": maps.get("types") or {}}})
    @_safe
    async def api_entry_get(self, req=None):
        entry_id = str(self._query(req, "id", "") or "").strip()
        if not entry_id:
            raise PanelError("缺少 id 查询参数")
        store = self._store()
        entry = self._call(store, "get_entry", entry_id, default=None)
        if entry is None:
            raise PanelError("条目不存在：" + entry_id, 404)
        revisions = self._call(store, "list_entry_revisions", entry_id, default=[]) or []
        maps = self._call(store, "trigger_maps", default={}) or {}
        data = _plain(entry)
        if isinstance(data, dict):
            data = dict(data, triggers=list((maps.get("entries") or {}).get(entry_id) or []))
        return _ok({"entry": data, "revisions": _plain(revisions)})
    @_safe
    async def api_rebuild_score(self, req=None):
        type_id = str(self._query(req, "type_id", "") or "") or C.TYPE_INTIMATE
        return _ok({"type_id": type_id, "metrics": _plain(self._rebuild().compute_score(type_id))})
    @_safe
    async def api_rebuild_history(self, req=None):
        limit = self._limit(req)
        return _ok({"limit": limit, "items": _plain(self._s("list_rebuilds", limit, default=[]) or [])})
    @_safe
    async def api_diagnostics(self, req=None):
        return _ok({"limit": (lim := self._limit(req, 50)), "turns": _plain(self._s("list_turns", lim, default=[]) or []),
                    "injection_log": _plain(ILOG.recent(50)),
                    "import_history": _plain(self._s("list_import_runs", 5, default=[]) or []),
                    "rebuild_history": _plain(self._s("list_rebuilds", 5, default=[]) or []),
                    "diag": _plain(self._p("diag", default={})), **A.backups_payload(self), "scene": _plain(getattr(getattr(self.plugin, "pipeline", None), "scene_diagnostics", {}) or {}),
                    "scene_diag": _plain(getattr(scene_probe, "load", lambda _s: {})(getattr(self.plugin, "store", None)))})
    @_write
    async def api_target_upsert(self, req=None):
        upsert = self._need(self._store(), "upsert_target", "存储不支持注入对象配置")
        saved = upsert(self._build_binding(await self._body(req)))
        return _ok(self._binding_view(saved))
    @_write
    async def api_target_delete(self, req=None):
        umo = str(self._query(req, "umo", "") or "").strip()
        if not umo:
            umo = str((await self._body(req)).get("umo", "") or "").strip()
        if not umo:
            raise PanelError("缺少 umo（查询参数或请求体）")
        self._need(self._store(), "delete_target", "存储不支持删除注入对象")(umo)
        return _ok({"umo": umo, "deleted": True})
    @_safe
    async def api_types_get(self, req=None):
        payload = A.types_payload(self)
        store = getattr(self.plugin, "store", None)
        maps = self._call(store, "trigger_maps", default={}) or {}
        payload["items"] = self._attach_triggers(payload.get("items") or [],
                                                 maps.get("types"))
        return _ok(payload)
    @_write
    async def api_types_save(self, req=None):
        return _ok(A.type_save(self, await self._body(req)))
    @_write
    async def api_types_delete(self, req=None):
        return _ok(A.type_delete(self, await self._body(req)))
    @_safe
    async def api_proposals_get(self, req=None): return _ok(P.proposals_payload(self))
    @_write
    async def api_proposals_generate(self, req=None): return _ok(P.generate(self, await self._body(req)))
    @_write
    async def api_proposals_decide(self, req=None): return _ok(P.decide(self, await self._body(req)))
    @_write
    async def api_targets_batch(self, req=None):
        return _ok(A.targets_batch(self, await self._body(req)))
    @_write
    async def api_entry_save(self, req=None):
        body = await self._body(req)
        payload = self._entry_payload(body)
        store = self._store()
        entry_id = str(body.get("entry_id") or body.get("id") or "").strip()
        if not entry_id: return _ok({"entry_id": self._create_entry(store, payload), "created": True})
        updated = self._need(store, "update_entry", "存储不支持更新条目")(entry_id, **payload)
        return _ok({"entry_id": entry_id, "updated": True, "entry": _plain(updated)})
    @_write
    async def api_entries_delete(self, req=None):
        body = await self._body(req)
        ids = [str(item).strip() for item in (body.get("ids") or []) if str(item).strip()]
        if not ids:
            raise PanelError("缺少要删除的条目 id")
        if len(ids) > _MAX_BATCH:
            raise PanelError("一次最多删除 %d 条" % _MAX_BATCH)
        deleted = self._need(self._store(), "delete_entries", "存储不支持批量删除")(ids)
        return _ok({"ids": ids, "deleted": _as_int(deleted, 0)})
    @_write
    async def api_entries_move(self, req=None):
        body = await self._body(req)
        ids = [str(item).strip() for item in (body.get("ids") or []) if str(item).strip()]
        chapter_id = str(body.get("chapter_id", "") or "").strip()
        if not ids or not chapter_id:
            raise PanelError("缺少要移动的条目 id 或目标 chapter_id")
        store = self._store()
        if self._call(store, "get_chapter", chapter_id, default=None) is None:
            raise PanelError("目标章节不存在（可能已被重建合并），请刷新后重试")
        try:
            moved = self._need(store, "bulk_update_chapter", "存储不支持章节移动")(ids, chapter_id)
        except ValueError as exc:
            raise PanelError(str(exc)) from exc
        return _ok({"ids": ids, "chapter_id": chapter_id, "moved": _as_int(moved, 0)})
    @_write
    async def api_rebuild_run(self, req=None):
        type_id = str((await self._body(req)).get("type_id", "") or "") or C.TYPE_INTIMATE
        return _ok({"type_id": type_id, "result": _plain(await _rebuild_run(self._rebuild(), type_id))})