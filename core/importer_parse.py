# -*- coding: utf-8 -*-
"""素材解析内核：Markdown 结构 -> 章/节/条目三层（纯文本，无数据库）。

规则（docs/SPEC.md §5）：
- 标题只作为结构元数据（章名/节名/条目标题），**不进入条目正文**；
- 条目正文经 text_normalize.strip_structure_markers 剥离行首结构标记；
- 无损校验双口径：① 逐块重建 + 结构记号字符对账（剥离差必须等于白名单记号）；
  ② 抽样逐条对照（≥30 条，等价于逐行重建）。任一不满足 -> 调用方跳过该文件并写报告；
- 机械降级口径 verify_mechanical（字符多重集完全一致）仅在语义口径抛错时兜底。
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter

from . import constants as C
from .models import (ROLE_BODY, ROLE_META, ROLE_SHELL, content_hash, now_iso)
from .text_normalize import normalize_heading, strip_structure_markers, stripped_marker_chars

HEAD_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
# 独立抽样口径：镜像 text_normalize 的剥记号规则，但本模块内单独实现（改动任一侧即暴露差异）
_SAMPLE_STRIP_RE = re.compile(
    r"^\s*(?:第[一二三四五六七八九十百零〇0-9]+[章节部分篇单元讲]"
    r"|[(（][一二三四五六七八九十]+[)）]"
    r"|[一二三四五六七八九十]+、"
    r"|\d{1,2}[.、．]\s*"
    r"|【[^】]{1,40}】)"
)
_SAMPLE_HEADING_ONLY_RE = re.compile(
    r"^\s*第[一二三四五六七八九十百零〇0-9]+[章节部分篇单元讲]\s*$")
PACK_MAX = C.ENTRY_TARGET_CHARS
ATOM_MAX = C.ENTRY_MAX_CHARS
SAMPLE_MIN = 30
_META_TOKENS = ("目录", "索引", "统计", "元信息", "文件头", "更新记录", "版权")
_SHELL_TOKENS = ("前言", "结语", "使用边界", "适用边界", "学习目标", "教材定位",
                 "关于本教材", "阅读说明", "教学说明", "适用范围", "导言")


# ----------------------------------------------------------------- 文本工具
def _norm(text: str) -> str:
    return "".join(ch for ch in (text or "") if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _bigrams(norm_text: str) -> set:
    return {norm_text[i:i + 2] for i in range(max(0, len(norm_text) - 1))}


def _shingles(norm_text: str, k: int = 4) -> set:
    return {norm_text[i:i + k] for i in range(max(0, len(norm_text) - k + 1))}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def _paragraphs(text: str) -> list:
    return [p for p in re.split(r"\n\s*\n", text or "") if p.strip()]


def _new_paragraphs(old_text: str, new_text: str) -> list:
    old_norm = _norm(old_text)
    return [p for p in _paragraphs(new_text) if _norm(p) and _norm(p) not in old_norm]


def _slug(text: str) -> str:
    ascii_part = re.sub(r"[^a-z0-9]+", "", (text or "").lower())[:8]
    if len(ascii_part) >= 3:
        return ascii_part
    return hashlib.md5((text or "x").encode("utf-8")).hexdigest()[:6]


def _title(text: str) -> str:
    """标题取结构元数据：剥掉「第X章/一、」等记号；剥空了就保留原文。"""
    raw = " ".join(str(text or "").split())
    return normalize_heading(raw) or raw


def _role_for(*titles) -> str:
    head = " ".join(str(t or "") for t in titles)
    if any(token in head for token in _META_TOKENS):
        return ROLE_META
    if any(token in head for token in _SHELL_TOKENS):
        return ROLE_SHELL
    return ROLE_BODY


# ----------------------------------------------------------------- 结构切分
def _levels(heads) -> dict:
    counts = {}
    for _idx, level, _title_text in heads:
        counts[level] = counts.get(level, 0) + 1
    return counts


def _levels_for(heads) -> tuple:
    """返回 (章层级, 节层级)。单 h1 视为文件总标题，章从下一层起算。"""
    counts = _levels(heads)
    if counts.get(1) == 1 and len(counts) > 1:
        chapter = 2 if counts.get(2) else (3 if counts.get(3) else None)
    elif counts.get(1):
        chapter = 1
    else:
        chapter = 2 if counts.get(2) else (3 if counts.get(3) else None)
    section = chapter + 1 if chapter and counts.get(chapter + 1) else None
    return chapter, section


def _blocks(lines, start, end, level, default_title):
    """按指定层级的标题切块；无标题时整块作为一块。返回 [{'title','start','end','heads'}]。"""
    marks = [i for i in range(start, end) if (m := HEAD_RE.match(lines[i])) and len(m.group(1)) == level]
    if not marks:
        return [{"title": default_title, "start": start, "end": end, "heads": []}]
    out = []
    if start < marks[0]:
        out.append({"title": default_title, "start": start, "end": marks[0], "heads": []})
    for n, idx in enumerate(marks):
        nxt = marks[n + 1] if n + 1 < len(marks) else end
        out.append({"title": HEAD_RE.match(lines[idx]).group(2), "start": idx + 1, "end": nxt,
                    "heads": [idx]})
    return out


def _segments(lines, start, end):
    """连续非空且非标题行段（跳过任意级别的 markdown 标题行）。"""
    segs, cur = [], []
    for k in range(start, end):
        line = lines[k]
        if not line.strip() or HEAD_RE.match(line):
            if cur:
                segs.append(cur)
                cur = []
            continue
        cur.append(k)
    if cur:
        segs.append(cur)
    return segs


def _chunk(segs, lines):
    """把行段打包成 <= PACK_MAX 的块（单段超长按行切开）。返回 [(a, b)] 行区间。"""
    out, cur, size = [], [], 0
    for seg in segs:
        chars = sum(len(lines[k]) for k in seg) + len(seg)
        if chars > ATOM_MAX and not cur:
            for k in seg:
                out.append((k, k + 1))
            continue
        if cur and size + chars > PACK_MAX:
            out.append((cur[0][0], cur[-1][-1] + 1))
            cur, size = [], 0
        cur.append(seg)
        size += chars
    if cur:
        out.append((cur[0][0], cur[-1][-1] + 1))
    return out


def _body_text(lines, a, b) -> str:
    """行区间 -> 条目正文：跳过标题行、逐行剥结构记号、按空行分段。"""
    paras, cur = [], []
    for k in range(a, b):
        line = lines[k]
        if HEAD_RE.match(line):
            if cur:
                paras.append("\n".join(cur))
                cur = []
            continue
        cleaned = strip_structure_markers(line)
        if not cleaned.strip():
            if cur:
                paras.append("\n".join(cur))
                cur = []
            continue
        cur.append(cleaned.rstrip())
    if cur:
        paras.append("\n".join(cur))
    return "\n\n".join(p for p in paras if p.strip()).strip()


def _entry(a, b, title, lines, rel, chapter_title, section_title, type_id):
    text = _body_text(lines, a, b)
    if not text:
        return None
    return {
        "title": title or section_title or chapter_title,
        "text": text, "summary": text.split("\n")[0][:80], "role": _role_for(chapter_title, section_title, title),
        "source_start": a + 1, "source_end": b, "content_hash": content_hash(text),
        "created_at": now_iso(), "updated_at": now_iso(), "type_id": type_id,
    }


def _section_entries(lines, block, rel, chapter_title, section_title, level, type_id):
    """节内的条目：更深的标题切成条目块，无则按段落打包。返回 (条目, 被消费标题行号)。"""
    inner_levels = [lv for lv in range(1, 7) if any(
        (m := HEAD_RE.match(lines[k])) and len(m.group(1)) == lv
        for k in range(block["start"], block["end"]))]
    deep = [lv for lv in inner_levels if level and lv > level]
    entries, used = [], []
    if deep:
        subs = _blocks(lines, block["start"], block["end"], min(deep),
                       section_title or chapter_title)
        for sub in subs:
            used.extend(sub["heads"])
            for a, b in _chunk(_segments(lines, sub["start"], sub["end"]), lines):
                item = _entry(a, b, _title(sub["title"]), lines, rel, chapter_title,
                              section_title, type_id)
                if item:
                    entries.append(item)
        return entries, used
    for a, b in _chunk(_segments(lines, block["start"], block["end"]), lines):
        item = _entry(a, b, "", lines, rel, chapter_title, section_title, type_id)
        if item:
            entries.append(item)
    return entries, used


def parse_document(text: str, rel: str, type_id: str) -> dict:
    """单文件 -> {chapters:[{title, sections:[{title, entries:[...]}]}], entries:[...]}。"""
    lines = text.split("\n")
    heads = [(i, len(m.group(1)), m.group(2)) for i, line in enumerate(lines)
             if (m := HEAD_RE.match(line))]
    chapter_level, section_level = _levels_for(heads)
    counts = _levels(heads)
    # 单 h1 视为文件总标题（不建章）：它属于文件头元信息，无损对账单列，不算丢失
    file_title_lines = ([i for i, lv, _t in heads if lv == 1]
                        if counts.get(1) == 1 and len(counts) > 1 else [])
    doc = {"source_file": rel, "type_id": type_id, "chapters": [], "entries": [],
           "chapter_level": chapter_level, "section_level": section_level,
           "used_head_lines": list(file_title_lines), "file_title_lines": file_title_lines}
    if chapter_level is None:
        blocks = [{"title": "", "start": 0, "end": len(lines), "heads": []}]
    else:
        blocks = _blocks(lines, 0, len(lines), chapter_level, "")
    used = list(file_title_lines)
    for order, block in enumerate(blocks):
        used.extend(block["heads"])
        chap_title = _title(block["title"])
        chapter = {"title": chap_title or "正文", "order": order, "sections": []}
        doc["chapters"].append(chapter)
        if section_level is None:
            secs = [{"title": chap_title, "start": block["start"], "end": block["end"],
                     "heads": block["heads"]}]
        else:
            secs = _blocks(lines, block["start"], block["end"], section_level, chap_title)
        for s_order, sec in enumerate(secs):
            used.extend(sec["heads"])
            sec_title = _title(sec["title"]) or chap_title
            entries, sub_heads = _section_entries(lines, sec, rel, chap_title, sec_title,
                                                  section_level if section_level else chapter_level,
                                                  type_id)
            used.extend(sub_heads)
            if not entries:
                continue
            chapter["sections"].append({"title": sec_title or "正文", "order": s_order,
                                        "entries": entries, "block": [sec["start"], sec["end"]]})
            doc["entries"].extend(entries)
    doc["used_head_lines"] = sorted(set(used))
    return doc




# 校验/清理实现在 core/importer_verify.py（拆文件保持 ≤400 行）；此处重新导出保持调用方不变。
from .importer_verify import clean_source, verify_document, verify_mechanical  # noqa: E402,F401
