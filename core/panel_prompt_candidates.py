# -*- coding: utf-8 -*-
"""面板「提示词候选经验/技巧」路由处理器（mixin，由 TidyRoutesMixin 继承）。

拆到独立模块是因为 core/panel_tidy.py 已到 400 行上限。路由仍登记在
TidyRoutesMixin.EXTRA_ROUTES，不新增路由（总数仍 36）。候选正文只存在于
JSON 文本字段与前端 textarea.value，不拼进 data-* 或 HTML。
"""
from __future__ import annotations

from . import prompt_store as S
from .panel_guard import PanelError, ok as _ok, plain as _plain, safe as _safe, write as _write


class PromptCandidateRoutesMixin:
    """提供候选读取与采纳：采纳可选 text 覆盖候选原文（面板编辑后保存）。"""

    @_safe
    async def api_tidy_prompt_candidates(self, req=None):
        store = self._store_or_503()
        name = self._prompt_name(self._query(req, "name", "tidy"))
        info = self._load_prompt(store, name, self._prompt_base())
        return _ok({"name": name, "updated_at": info.get("updated_at", ""),
                    "sha256": info.get("sha256", ""),
                    "items": _plain(S.list_candidates(store, name))})

    @_write
    async def api_tidy_prompt_adopt(self, req=None):
        body = await self._body(req)
        store, base = self._store_or_503(), self._prompt_base()
        name = self._prompt_name(body.get("name"))
        cid = str(body.get("candidate_id") or "").strip()
        if not cid:
            raise PanelError("缺少 candidate_id")
        text = body.get("text")
        adopted = S.adopt_candidate(store, name, base, cid,
                                    base_updated_at=str(body.get("base_updated_at") or ""),
                                    text=text if isinstance(text, str) else "")
        if adopted.get("conflict"):
            raise PanelError(adopted.get("message") or "提示词已被更新，请先重新加载", 409)
        if not adopted.get("adopted"):
            raise PanelError(adopted.get("reason") or "候选不存在或已被处理", 404)
        info = self._load_prompt(store, name, base)
        return _ok({"prompt": _plain(info), "name": name, "adopted": True,
                    "section": adopted.get("section", ""), "applies": "已写入提示词，下一次整理生效"})
