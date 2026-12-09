# -*- coding: utf-8 -*-
"""种类目录读取（第一步选项来源）：从库读种类/章/节目录与触发词。

供 core/judge_choice.py 复用；目录缺失只让裁决退化（返回空目录），不抛错。
"""
from __future__ import annotations

import logging

from .cot_mech import clip, get

try:
    from astrbot.api import logger
except Exception:  # 离线测试 / 非插件环境
    logger = logging.getLogger(__name__)

META_DESC_CHARS = 200


def type_allowed(allowed, type_id) -> bool:
    """种类授权判定（fail-closed）；与 pipeline.type_allowed 同一口径。"""
    items = [str(item) for item in (allowed or []) if str(item)]
    if not items:
        return False
    return "*" in items or str(type_id) in items


def build_catalog(store) -> dict:
    """从库读种类/章/节目录（第一步选项 + 机械 CoT 排序）；异常时返回空目录。"""
    out = {"type_catalog": [], "chapter_meta": {}, "section_meta": {}}
    try:
        types = list(store.list_types() or [])
        chapters = list(store.list_chapters() or [])
        sections = list(store.list_sections() or [])
        triggers = store.trigger_maps() if hasattr(store, "trigger_maps") else {}
    except Exception as exc:  # noqa: BLE001 - 目录缺失只让裁决退化
        logger.warning("[persona_completion] 读取种类目录失败：%s", exc)
        return out
    sections_by_chapter, chapters_by_type = {}, {}
    for section in sections:
        sections_by_chapter.setdefault(str(get(section, "chapter_id", "")), []).append(section)
    for chapter in chapters:
        chapters_by_type.setdefault(str(get(chapter, "type_id", "")), []).append(chapter)
    out["entry_triggers"] = (triggers or {}).get("entries") or {}
    type_triggers = (triggers or {}).get("types") or {}
    for item in types:
        type_id = str(get(item, "type_id", "") or "")
        chapter_list = chapters_by_type.get(type_id, [])
        out["type_catalog"].append({
            "type_id": type_id, "name": str(get(item, "name", "") or type_id),
            "enabled": bool(get(item, "enabled", True)), "chapters": len(chapter_list),
            "sections": sum(len(sections_by_chapter.get(str(get(ch, "chapter_id", "")), []))
                            for ch in chapter_list),
            "entries": sum(int(get(ch, "entry_count", 0) or 0) for ch in chapter_list),
            "triggers": list(type_triggers.get(type_id) or []),
        })
    for chapter in chapters:
        out["chapter_meta"][str(get(chapter, "chapter_id", ""))] = {
            "order": int(get(chapter, "order", 0) or 0),
            "title": str(get(chapter, "title", "") or ""),
            "type_id": str(get(chapter, "type_id", "") or "")}
    for section in sections:
        out["section_meta"][str(get(section, "section_id", ""))] = {
            "order": int(get(section, "sort_order", 0) or 0),
            "title": str(get(section, "title", "") or ""),
            "chapter_id": str(get(section, "chapter_id", "") or "")}
    return out


def type_options(catalog, allowed) -> list:
    """第一步选项：[(type_id, 描述)]，只含已授权且启用的种类。"""
    options = []
    for item in catalog or []:
        type_id = str(item.get("type_id") or "")
        if not type_id or not item.get("enabled", True):
            continue
        if not type_allowed(allowed, type_id):
            continue
        triggers = "、".join(str(x) for x in (item.get("triggers") or [])[:6]) or "无"
        desc = "%s｜章%d/节%d/条目%d｜触发词：%s" % (
            item.get("name") or type_id, int(item.get("chapters") or 0),
            int(item.get("sections") or 0), int(item.get("entries") or 0), triggers)
        options.append((type_id, clip(desc, META_DESC_CHARS)))
    return options
