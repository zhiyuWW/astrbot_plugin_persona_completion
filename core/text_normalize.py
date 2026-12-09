# -*- coding: utf-8 -*-
"""正文结构字样归一化（供导入与后续语义整理复用，纯文本、无数据库依赖）。

剥离对象：行首「第X章/第X节/第X部分」「一、」「1.」「（一）」「【】」等原文结构标记，
以及因此变成空行的标题行；正文内容不删（长度差超过阈值时调用方应回退原文）。
"""
from __future__ import annotations

import re
from collections import Counter

# 行首结构标记：第X章/节/部分/篇/单元/讲；中文序号「一、」；阿拉伯序号「1.」「1、」；【…】前缀
_MARKER_RE = re.compile(
    r"^\s*(?:第[一二三四五六七八九十百零〇0-9]+[章节部分篇单元讲]"
    r"|[(（][一二三四五六七八九十]+[)）]"
    r"|[一二三四五六七八九十]+、"
    r"|\d{1,2}[.、．]\s*"
    r"|【[^】]{1,40}】)"
)
# 落单的「第X章」标题行（剥完标记后只剩结构词）
_HEADING_ONLY_RE = re.compile(
    r"^\s*第[一二三四五六七八九十百零〇0-9]+[章节部分篇单元讲]\s*$")
_EMPTY_LINES_RE = re.compile(r"\n{3,}")


def normalize_heading(text: str) -> str:
    """标题归一化：剥结构标记、压空白，用于 heading 比对与分节。"""
    cleaned = _MARKER_RE.sub("", str(text or ""))
    return " ".join(cleaned.split())


def _content_chars(text: str) -> str:
    """参与「语义实质内容」对账的字符：字母数字与中文（标点/空白不算）。"""
    return "".join(ch for ch in str(text or "") if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def strip_structure_markers(text: str) -> str:
    """逐行剥离行首结构标记与纯结构标题行；不删正文，供调用方按长度差决定是否采用。"""
    out = []
    for line in str(text or "").split("\n"):
        if _HEADING_ONLY_RE.match(line):
            continue
        out.append(_MARKER_RE.sub("", line))
    return _EMPTY_LINES_RE.sub("\n\n", "\n".join(out)).strip()


def stripped_marker_chars(text: str) -> str:
    """被剥离的结构记号里的内容字符（无损对账用：原文 = 结构标题 + 正文 + 本串）。"""
    return _content_chars(str(text or "")) and "".join(
        (Counter(_content_chars(text)) - Counter(_content_chars(strip_structure_markers(text)))).elements()
    )


def marker_char_set(text: str) -> set:
    """结构记号字符白名单（只含被剥离记号中出现过的内容字符）。"""
    return set(stripped_marker_chars(text))
