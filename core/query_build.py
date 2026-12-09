# -*- coding: utf-8 -*-
"""召回查询组装（v75 自 core/pipeline.py 拆出）：用户原话 + 近轮尾部 + 场景/推理扩展段。

v74 把 150 字场景摘要扩展换成了 reasoning 后缀；reasoning.enabled=false（默认）时后缀恒空，
候选池（几乎全靠扩展段供给四层触发词扩散）从 24 塌到 0/1。v75 恢复扩展段并与 scene.enabled
解耦：reasoning.enabled=true 且后缀非空时优先 reasoning 后缀，否则读 window_digests 的只读
扩展（core/scene_digest.stored_extension：不看 scene.enabled、不写库、不产 marker）；扩展段
整体 <=150 字，两者都空时 query 逐字不变（fail-open）。
"""
from __future__ import annotations

import logging

from . import reasoning_ctx, scene_digest

logger = logging.getLogger("astrbot.plugin.persona_completion")

QUERY_MAX_CHARS = 2000
QUERY_EXTEND_CHARS = 150  # 与 scene_digest.QUERY_EXTEND_CHARS 同口径
RECENT_QUERY_TURNS = 3
RECENT_TAIL_CHARS = 200
CONTEXT_STATE_TURNS = 6


def current_text(req, event) -> str:
    """本轮用户文本：优先 req.prompt，缺失时退回 event.get_message_str()。"""
    text = getattr(req, "prompt", "") or ""
    if not text:
        getter = getattr(event, "get_message_str", None)
        if callable(getter):
            try:
                text = getter() or ""
            except Exception:
                text = ""
    return str(text or "").strip()


def recent_dialog(req) -> list:
    """req.contexts 的历史文本（空白折叠、去空）；兼容 str/dict/分段 list 元素。"""
    from .pipeline import _context_text  # 延迟导入：pipeline 依赖本模块，避免循环加载
    texts = [" ".join(_context_text(item).split()) for item in list(getattr(req, "contexts", None) or [])]
    return [text for text in texts if text]


def build_query(req, event) -> str:
    """query = 本轮用户文本 + 近 3 轮 contexts 文本尾部，总长截断 2000 字。"""
    parts = [current_text(req, event)]
    parts.extend(text[-RECENT_TAIL_CHARS:] for text in recent_dialog(req)[-RECENT_QUERY_TURNS:])
    return "\n".join(part for part in parts if part)[:QUERY_MAX_CHARS]


def compose_extension(store, config, umo, last_injected="") -> tuple:
    """扩展段与诊断：(extension, diag)；总长 <=150 字，两者都空时为空串。

    显式 fail-open：任何异常一律返回空串（query 退回只用用户原文），WARN 只带异常、绝不打 query 正文。
    """
    try:
        suffix = reasoning_ctx.query_suffix(umo, last_injected, config)
        if suffix:
            extension = suffix[:QUERY_EXTEND_CHARS]
            return extension, {"scene_source": "reasoning", "extension_source": "reasoning",
                               "digest_age_turns": 0, "extension_chars": len(extension)}
        if store is None:
            return "", {"scene_source": "none", "extension_source": "none",
                        "digest_age_turns": 0, "extension_chars": 0}
        extension, diag = scene_digest.stored_extension(store, config, umo)
        extension = str(extension or "")[:QUERY_EXTEND_CHARS]
        diag = dict(diag or {})
        diag["extension_source"] = "digest" if extension else "none"
        diag["extension_chars"] = len(extension)
        return extension, diag
    except Exception as exc:  # noqa: BLE001 - 扩展段组装失败绝不影响召回
        logger.warning("[persona_completion] 召回扩展段组装失败（已忽略，query 回退用户原文）：%s", exc)
        return "", {"scene_source": "none", "extension_source": "none",
                    "digest_age_turns": 0, "extension_chars": 0}


def decorate_query(query, store, config, umo, last_injected="") -> str:
    """把扩展段换行追加到 query（总长 <=2000）；扩展为空时 query 逐字不变。"""
    base = str(query or "")
    extension, _diag = compose_extension(store, config, umo, last_injected)
    if not extension:
        return base
    return (base + "\n" + extension if base else extension)[:QUERY_MAX_CHARS]


def build_ctx(store, config, event, req, window: dict, binding, umo: str) -> tuple:
    """组装召回/裁决共用上下文；返回 (ctx, scene_diag)。"""
    resolver = getattr(store, "resolve_grant", None)
    ids = [str(item) for item in (getattr(binding, "allowed_types", []) or [])]
    grant = resolver(binding) if callable(resolver) else {"type_ids": ids}
    last_injected = scene_digest.last_injected(umo)
    query, diag = build_query(req, event), {}
    extension, diag = compose_extension(store, config, umo, last_injected)
    if extension:
        query = (query + "\n" + extension if query else extension)[:QUERY_MAX_CHARS]
    ctx = {"umo": umo, "kind": str((window or {}).get("kind", "") or ""),
           "persona_id": str((window or {}).get("persona_id", "") or ""), "window": window or {},
           "allowed_types": [str(item) for item in (grant.get("type_ids") or [])],
           "grant_stale": list(grant.get("stale_names") or []),
           "user_text": current_text(req, event), "query": query,
           "recent": recent_dialog(req)[-CONTEXT_STATE_TURNS:], "scene_state": "",
           "her_state": reasoning_ctx.her_state(umo, last_injected, config)}
    return ctx, diag
