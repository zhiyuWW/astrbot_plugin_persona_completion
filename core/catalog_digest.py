# -*- coding: utf-8 -*-
"""可用素材目录（v61，用户更正版）：每轮把授权种类下的「章 + 节」题目与关键词注入。

范围：该窗口被授权种类（fail-closed：get_target + resolve_grant；星号展开为全部类型）。
内容：章行 `#题目[词,词]` + 节行 `##题目[词]`（节紧跟所属章之后，保留层级；不含条目）。
预算：独立门控与预算 `scene.catalog_enabled`（默认 true，不受 scene.enabled 影响）/
`scene.catalog_max_chars`（默认 4000，不占 injection.max_chars）。装填顺序先章后节，
超预算截断尾部并加「…（目录已截断）」。零 LLM 调用、绝不改 req.system_prompt；
内部任何异常一律返回空串（注入链路不断）。
"""
from __future__ import annotations

import json

from .constants import get_cfg

DEFAULT_ENABLED = True
DEFAULT_MAX_CHARS = 4000
MAX_WORDS = 5
HEADER = "【可用素材目录】"
TRUNCATED = "…（目录已截断）"
_LIMIT_MIN, _LIMIT_MAX = 100, 12000


def enabled(config) -> bool:
    """目录开关（缺键按开启：新装默认注入；显式 false 才关）。"""
    return bool(get_cfg(config, "scene.catalog_enabled", DEFAULT_ENABLED))


def max_chars(config) -> int:
    """目录字上限（缺键/非法值回落 4000，钳制到 100~12000）。"""
    try:
        value = int(get_cfg(config, "scene.catalog_max_chars", DEFAULT_MAX_CHARS))
    except (TypeError, ValueError):
        return DEFAULT_MAX_CHARS
    return max(_LIMIT_MIN, min(_LIMIT_MAX, value))


def keywords(raw) -> list:
    """triggers（JSON 数组字符串）→ 去重后前 5 个词；解析失败/非数组返回空列表。"""
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    words = []
    for item in items:
        word = str(item or "").strip()
        if word and word not in words:
            words.append(word)
        if len(words) >= MAX_WORDS:
            break
    return words


def _line(prefix: str, title, triggers) -> str:
    """单节点一行：前缀 + 题目 + [词,词]（无关键词时只留题目）。"""
    text = str(title or "").strip()
    if not text:
        return ""
    words = keywords(triggers)
    return prefix + text + ("[" + ",".join(words) + "]" if words else "")


def _type_ids(store, umo, types) -> list:
    """fail-closed 授权种类：get_target + resolve_grant；星号展开为全部类型。"""
    getter = getattr(store, "get_target", None)
    binding = getter(umo) if callable(getter) else None
    if binding is None:
        return []
    grant = store.resolve_grant(binding) or {}
    ids = [str(item) for item in (grant.get("type_ids") or []) if str(item)]
    if grant.get("wildcard") or "*" in ids:
        ids = [str(item.type_id) for item in types]
    return [item for item in ids if item and item != "*"]


def _chapters(store, type_ids, order) -> list:
    marks = ",".join("?" * len(type_ids))
    rows = list(store._rows("SELECT chapter_id, type_id, title, sort_order, triggers FROM chapters "
                            "WHERE type_id IN (%s)" % marks, tuple(type_ids)))
    rows.sort(key=lambda row: (order.get(str(row["type_id"]), 99), int(row["sort_order"] or 0),
                               str(row["chapter_id"])))
    return rows


def _sections(store, type_ids, order) -> list:
    marks = ",".join("?" * len(type_ids))
    rows = list(store._rows(
        "SELECT s.section_id, s.chapter_id, s.title, s.sort_order, s.triggers, c.type_id, "
        "c.sort_order AS chapter_sort FROM sections s JOIN chapters c "
        "ON c.chapter_id=s.chapter_id WHERE c.type_id IN (%s)" % marks, tuple(type_ids)))
    rows.sort(key=lambda row: (order.get(str(row["type_id"]), 99), int(row["chapter_sort"] or 0),
                               str(row["chapter_id"]), int(row["sort_order"] or 0),
                               str(row["section_id"])))
    return rows


def _clip(text: str, limit: int) -> str:
    """截断到「上限 - 提示行」并在完整行边界收尾，保证总长 ≤ limit。"""
    room = limit - len(TRUNCATED) - 1
    if room <= 0:
        return TRUNCATED
    if len(text) > room:
        cut = text[:room]
        head = cut.rfind("\n")
        if head > 0:
            cut = cut[:head]
        text = cut
    return text + "\n" + TRUNCATED


def _fill_chapters(rows, body):
    """先装章：返回 ([(chapter_id, line)], 已用字符, 是否截断)。"""
    used, kept = 0, []
    for row in rows:
        line = _line("#", row["title"], row["triggers"])
        if not line:
            continue
        cost = len(line) + 1
        if used + cost > body:
            return kept, used, True
        kept.append((str(row["chapter_id"]), line))
        used += cost
    return kept, used, False


def _fill_sections(rows, kept_ids, room):
    """再装节：只收已装章下的节，按章顺序装填；返回 ({chapter_id: [line]}, 是否截断)。"""
    used, grouped = 0, {}
    for row in rows:
        chapter_id = str(row["chapter_id"])
        if chapter_id not in kept_ids:
            continue
        line = _line("##", row["title"], row["triggers"])
        if not line:
            continue
        cost = len(line) + 1
        if used + cost > room:
            return grouped, True
        grouped.setdefault(chapter_id, []).append(line)
        used += cost
    return grouped, False


def build(store, config, umo) -> str:
    """拼「可用素材目录」（章 + 节）文本；门控关闭/无授权/无清单/任何异常 → 空串。"""
    try:
        if store is None or not umo or not enabled(config):
            return ""
        types = list(store.list_types())
        type_ids = _type_ids(store, umo, types)
        if not type_ids:
            return ""
        order = {str(item.type_id): idx for idx, item in enumerate(types)}
        chapters = _chapters(store, type_ids, order)
        if not chapters:
            return ""
        limit = max_chars(config)
        body = max(1, limit - len(HEADER) - 2)
        kept, used, cut_ch = _fill_chapters(chapters, body)
        if not kept:
            return ""
        grouped, cut_se = _fill_sections(_sections(store, type_ids, order),
                                         {cid for cid, _ in kept}, body - used)
        lines = []
        for chapter_id, line in kept:
            lines.append(line)
            lines.extend(grouped.get(chapter_id, []))
        text = HEADER + "\n" + "\n".join(lines)
        return _clip(text, limit) if (cut_ch or cut_se) else text
    except Exception:  # noqa: BLE001 - 注入链路绝不能因目录报错而断
        return ""
