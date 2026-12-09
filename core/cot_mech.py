# -*- coding: utf-8 -*-
"""机械化思维链拼块：按 章→节→条目 堆积选中条目，注入路径零 LLM。

本模块只做字符串拼接与预算截断；不 import 任何 provider / 网络接口。
预算口径与裁决模块共享 core.judge_choice.budget_chars（injection.max_chars 优先）。
"""
from __future__ import annotations

import time

from .constants import BLOCK_FOOTER, BLOCK_HEADER, BLOCK_HINT, MARKER, get_cfg

TITLE_CHARS = 40
MIN_PIECE_CHARS = 60
_ABSORB_TAGS = ("relation", "system_notice")


def clip(text, limit: int) -> str:
    """压成单行并截断（只用于标题/元数据，不用于正文）。"""
    return " ".join(str(text or "").split())[:limit]


def get(item, key, default=""):
    """dict / dataclass 通用取字段。"""
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def escape_absorb_tags(text: str) -> str:
    """转义会被外部插件识别的标签，阻断越窗吸收（与 pipeline 同口径）。"""
    out = str(text or "")
    for tag in _ABSORB_TAGS:
        out = out.replace("<%s>" % tag, "&lt;%s&gt;" % tag)
        out = out.replace("</%s>" % tag, "&lt;/%s&gt;" % tag)
    return out


def entry_text(entry_id, lookup, ctx) -> str:
    """取条目正文（带 per-turn 缓存）；取不到按空串处理，该条在装填时跳过。"""
    cache = ctx.setdefault("_entry_text", {})
    if entry_id in cache:
        return cache[entry_id]
    text = ""
    if callable(lookup):
        try:
            text = str(getattr(lookup(entry_id), "text", "") or "")
        except Exception:  # noqa: BLE001 - 取不到正文不打断注入
            text = ""
    cache[entry_id] = text
    return text


def block_shell() -> tuple:
    """MARKER 外壳（前后缀）。"""
    prefix = "\n" + MARKER + "\n" + BLOCK_HEADER + "\n" + BLOCK_HINT + "\n"
    return prefix, "\n" + BLOCK_FOOTER


def _render_piece(candidate, text, ctx, hierarchy, current: dict) -> str:
    chapter_id = str(get(candidate, "chapter_id", ""))
    section_id = str(get(candidate, "section_id", ""))
    lead = ""
    chapter_meta = (ctx.get("chapter_meta") or {}).get(chapter_id) or {}
    section_meta = (ctx.get("section_meta") or {}).get(section_id) or {}
    if hierarchy and chapter_id and chapter_id != current.get("chapter"):
        lead += "\n【章：%s】\n" % (chapter_meta.get("title") or chapter_id)
        current["chapter"] = chapter_id
        current["section"] = ""
    if hierarchy and section_id and section_id != current.get("section"):
        lead += "【节：%s】\n" % (section_meta.get("title") or section_id)
        current["section"] = section_id
    title = str(get(candidate, "title", "") or "") or str(get(candidate, "entry_id", ""))
    return lead + "【%s】\n%s\n" % (clip(title, TITLE_CHARS), escape_absorb_tags(text))


def order_rows(selected, candidates, lookup, ctx) -> list:
    """按 章→节→条目 排序（章/节取目录 order，同层保持候选顺序）。"""
    by_id = {str(get(item, "entry_id", "")): item for item in (candidates or [])}
    chapter_meta = ctx.get("chapter_meta") or {}
    section_meta = ctx.get("section_meta") or {}
    rows = []
    for rank, entry_id in enumerate(selected or []):
        entry_id = str(entry_id)
        candidate = by_id.get(entry_id)
        if candidate is None:
            continue
        chapter_id = str(get(candidate, "chapter_id", ""))
        section_id = str(get(candidate, "section_id", ""))
        rows.append(((chapter_meta.get(chapter_id, {}).get("order", 0),
                      section_meta.get(section_id, {}).get("order", 0), rank),
                     entry_id, candidate, entry_text(entry_id, lookup, ctx)))
    rows.sort(key=lambda row: row[0])
    return rows


def build_block(selected, candidates, lookup, ctx, config, budget: int) -> tuple:
    """机械拼注入块；返回 (实际注入 id 列表, block 文本, diag)。不调用任何 LLM。"""
    started = time.monotonic()
    prefix, suffix = block_shell()
    hierarchy = bool(get_cfg(config, "injection.cot_format", True))
    pieces, injected, used, truncated = [], [], 0, 0
    current = {"chapter": "", "section": ""}
    overhead = len(prefix) + len(suffix)
    for _key, entry_id, candidate, text in order_rows(selected, candidates, lookup, ctx):
        if not text:
            continue
        remaining = budget - overhead - used
        if remaining <= MIN_PIECE_CHARS:
            break
        piece = _render_piece(candidate, text, ctx, hierarchy, current)
        if len(piece) > remaining:
            piece = piece[:max(0, remaining - 2)].rstrip() + "…\n"
            truncated += 1
        pieces.append(piece)
        injected.append(entry_id)
        used += len(piece)
    block = (prefix + "".join(pieces) + suffix) if pieces else ""
    diag = {"budget": int(budget), "chars": len(block), "entries": len(injected),
            "truncated": truncated, "hierarchy": hierarchy,
            "ms": int((time.monotonic() - started) * 1000)}
    return injected, block, diag
