# -*- coding: utf-8 -*-
"""无损校验与残留结构记号清理（从 core/importer_parse.py 拆出，保持单文件 ≤400 行）。

校验口径：① 双向字符对账（源非空白字 = 落库正文 + 标题 + 剥离记号，正文/标题各查缺失与伪造）；
② 独立抽样逐条对照（按源文件行切片重算，不复用生成期的 _body_text）。
"""
from __future__ import annotations

import re
from collections import Counter

from .text_normalize import normalize_heading, strip_structure_markers

HEAD_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
SAMPLE_MIN = 30
_SAMPLE_STRIP_RE = re.compile(
    r"^\s*(?:第[一二三四五六七八九十百零〇0-9]+[章节部分篇单元讲]"
    r"|[(（][一二三四五六七八九十]+[)）]"
    r"|[一二三四五六七八九十]+、"
    r"|\d{1,2}[.、．]\s*"
    r"|【[^】]{1,40}】)"
)
_SAMPLE_HEADING_ONLY_RE = re.compile(
    r"^\s*第[一二三四五六七八九十百零〇0-9]+[章节部分篇单元讲]\s*$")


def _body_text(lines, a, b):
    """生成期正文重建（仅用于定位 source_start/source_end 不一致，惰性导入避免循环依赖）。"""
    from .importer_parse import _body_text as impl
    return impl(lines, a, b)


# ----------------------------------------------------------------- 残留结构记号清理
_CHAPTER_REF_RE = re.compile(r"第[一二三四五六七八九十百零〇0-9]{1,3}[章节部分篇单元讲]")
_CHAPTER_RANGE_RE = re.compile(
    r"第[一二三四五六七八九十百零〇0-9]{1,3}[章节部分篇单元讲]"
    r"(?:到|至|—|-|~)(?:第)?[一二三四五六七八九十百零〇0-9]{1,3}[章节部分篇单元讲]?")
_CHAPTER_RANGE_ALT_RE = re.compile(
    r"第[一二三四五六七八九十百零〇0-9]{1,3}(?:到|至)"
    r"[一二三四五六七八九十百零〇0-9]{1,3}[章节部分篇单元讲]")
_CHAPTER_VERB_RE = re.compile(
    r"(见|对照|参见|参考|按|依据|根据|用|如|同)(第[一二三四五六七八九十百零〇0-9]{1,3}"
    r"[章节部分篇单元讲])")
_BRACKET_PAIR_RE = re.compile(r"【([^】]{0,40})】")
_TOC_HEAD_RE = re.compile(r"^\s*#{1,6}\s*(?:目\s*录|索\s*引|条目索引|内容索引|全量索引|条目|contents)\s*$", re.I)
_TOC_PAGE_RE = re.compile(r"^\s*(?:[-*]\s*)?(\S.{1,60}?)\s*(?:\.{2,}|…+|·{2,}|\s{2,})\s*(\d{1,4})\s*$")


def _chapter_rewrites(line: str) -> tuple:
    """行内章节引用的最小改写：范围/引用统一改成「前文」，返回 (新行, 改写对)。"""
    changes = []
    for pattern in (_CHAPTER_RANGE_RE, _CHAPTER_RANGE_ALT_RE):
        while True:
            match = pattern.search(line)
            if match is None:
                break
            changes.append([match.group(0), "前文"])
            line = line[:match.start()] + "前文" + line[match.end():]
    while True:
        match = _CHAPTER_VERB_RE.search(line)
        if match is None:
            break
        changes.append([match.group(0), match.group(1) + "前文"])
        line = line[:match.start()] + match.group(1) + "前文" + line[match.end():]
    while True:
        match = _CHAPTER_REF_RE.search(line)
        if match is None:
            break
        changes.append([match.group(0), "前文"])
        line = line[:match.start()] + "前文" + line[match.end():]
    return line, changes


def clean_source(text: str) -> tuple:
    """源文预处理：剥离/改写残留结构记号（章节引用、【】分隔符、行首项目符号）。

    返回 (清理后文本, 改写记录)。改写逐条带行号与理由，供报告「最小改写」栏展示；
    改写引入的字符不参与无损对账（对账在清理后文本上进行），改写本身单独报告。
    """
    lines, rewrites = [], []
    for lineno, raw in enumerate(str(text or "").split("\n"), start=1):
        line = raw
        if "【" in line or "】" in line:
            before = line
            line = _BRACKET_PAIR_RE.sub(r"\1", line).replace("【", "").replace("】", "")
            if line != before:
                rewrites.append({"line": lineno, "kind": "结构括号", "before": before,
                                 "after": line, "reason": "【】仅为分隔符，保留内部词"})
        line, changes = _chapter_rewrites(line)
        if changes:
            rewrites.append({"line": lineno, "kind": "章节引用", "before": raw,
                             "after": line, "reason": "指向本书章节的引用改为「前文」",
                             "changes": changes})
        lines.append(line)
    return "\n".join(lines), rewrites


def strip_toc_blocks(text: str) -> tuple:
    """识别并排除文档内部目录/索引块（不落库、不进无损分母）。

    两类：① 「目录/索引/全量索引/条目/Contents」小节 —— 整节排除（含小标题，
    到下一条同级或更高级标题为止）；② 独立成块的「标题……页码」行，连续 ≥3 行判定为目录。
    被排除的行置空但保留行号，供条目 source_start/source_end 继续对齐。
    返回 (处理后文本, 报告)；报告含块清单、排除行数与非空白字符数。
    """
    lines = str(text or "").split("\n")
    skipped, blocks = set(), []
    index = 0
    while index < len(lines):
        head = HEAD_RE.match(lines[index])
        if head is not None and _TOC_HEAD_RE.match(lines[index]):
            level, end = len(head.group(1)), index + 1
            while end < len(lines):
                nxt = HEAD_RE.match(lines[end])
                if nxt is not None and len(nxt.group(1)) <= level:
                    break
                end += 1
            skipped.update(range(index, end))
            blocks.append({"kind": "目录小节", "heading": normalize_heading(head.group(2)),
                           "start": index + 1, "end": end})
            index = end
            continue
        if _TOC_PAGE_RE.match(lines[index]):
            end = index
            while end < len(lines) and _TOC_PAGE_RE.match(lines[end]):
                end += 1
            if end - index >= 3:
                skipped.update(range(index, end))
                blocks.append({"kind": "页码目录行", "heading": "",
                               "start": index + 1, "end": end})
                index = end
                continue
        index += 1
    toc_chars = sum(sum(_nonws(lines[i]).values()) for i in skipped)
    for block in blocks:
        block["chars"] = sum(sum(_nonws(lines[i]).values())
                             for i in range(block["start"] - 1, block["end"]))
    result = ["" if i in skipped else line for i, line in enumerate(lines)]
    return "\n".join(result), {"toc_lines": len(skipped), "toc_chars": toc_chars,
                                "toc_blocks": blocks}


# ----------------------------------------------------------------- 无损校验
def _nonws(text: str) -> Counter:
    """非空白字符多重集（无损对账字符口径；比旧 _norm 多覆盖标点）。"""
    return Counter(ch for ch in str(text or "") if not ch.isspace())


def _heading_parts(line: str) -> tuple:
    """标题行 -> (被 normalize_heading 剥掉的记号字符, 标题保留字符)。"""
    match = HEAD_RE.match(line)
    raw = match.group(2) if match else line
    kept = normalize_heading(raw)
    return _nonws(raw) - _nonws(kept), _nonws(kept)


def _line_parts(line: str) -> tuple:
    """正文行 -> (被 strip_structure_markers 剥掉的记号字符, 保留字符)。"""
    cleaned = strip_structure_markers(line)
    return _nonws(line) - _nonws(cleaned), _nonws(cleaned)


def _sample_body(lines, a, b) -> str:
    """独立抽样口径：直接按源文件行切片重算正文，不复用 _body_text。"""
    out = []
    for line in lines[a:b]:
        if HEAD_RE.match(line) or _SAMPLE_HEADING_ONLY_RE.match(line):
            continue
        out.append(_SAMPLE_STRIP_RE.sub("", line))
    return "\n".join(out)


def _title_counter(doc) -> Counter:
    """已落库标题字符多重集：章标题 + 节标题 + 条目标题。"""
    counter = Counter()
    for chapter in doc.get("chapters") or []:
        counter.update(_nonws(chapter.get("title", "")))
        for section in chapter.get("sections") or []:
            counter.update(_nonws(section.get("title", "")))
    for entry in doc.get("entries") or []:
        counter.update(_nonws(entry.get("title", "")))
    return counter


def verify_mechanical(lines, entries) -> dict:
    """机械降级口径：不做语义剥离，只核对「源非空白字 = 正文 + 标题」。"""
    src = _nonws("\n".join(lines))
    titles = Counter()
    for line in lines:
        match = HEAD_RE.match(line)
        if match:
            titles.update(_nonws(normalize_heading(match.group(2))))
    got = Counter()
    for entry in entries:
        got.update(_nonws(entry.get("text", "")))
    expect = src - titles
    missing, extra = expect - got, got - expect
    return {"mode": "mechanical", "lossless": bool(entries) and not missing and not extra,
            "content_chars": sum(src.values()), "covered_chars": sum(got.values())}


def verify_document(text: str, doc: dict) -> dict:
    """双口径无损校验：① 双向字符对账（正文/标题各查缺失与伪造）；② 独立抽样逐条对照。"""
    lines = text.split("\n")
    entries = doc.get("entries") or []
    heads = [index for index, line in enumerate(lines) if HEAD_RE.match(line)]
    used = set(doc.get("used_head_lines") or heads)
    file_titles = set(doc.get("file_title_lines") or [])
    problems, unclaimed = [], []
    expected_body, title_expected, marker = Counter(), Counter(), Counter()
    file_title_chars = Counter()
    for index, line in enumerate(lines):
        if index in used:
            dropped, kept = _heading_parts(line)
            marker.update(dropped)
            if index in file_titles:
                file_title_chars.update(_nonws(line))
            else:
                title_expected.update(kept)
            continue
        if index in heads:
            unclaimed.append(index)
            file_title_chars.update(_nonws(line))
            continue
        dropped, kept = _line_parts(line)
        marker.update(dropped)
        expected_body.update(kept)
    for entry in entries:
        a = max(0, entry["source_start"] - 1)
        b = min(len(lines), entry["source_end"])
        if _body_text(lines, a, b) != entry["text"]:
            problems.append("正文重建不一致：%s" % entry.get("title", "")[:40])
    actual_body = Counter()
    for entry in entries:
        actual_body.update(_nonws(entry.get("text", "")))
    missing_body, extra_body = expected_body - actual_body, actual_body - expected_body
    actual_title = _title_counter(doc)
    missing_title, extra_title = title_expected - actual_title, actual_title - title_expected
    if unclaimed:
        problems.append("标题行未被结构消费 %d 行（首行第 %d 行）"
                        % (len(unclaimed), unclaimed[0] + 1))
    if missing_body:
        problems.append("源正文未落库 %d 字" % sum(missing_body.values()))
    if extra_body:
        problems.append("落库正文多出源文 %d 字" % sum(extra_body.values()))
    if missing_title:
        problems.append("标题文字未落库 %d 字" % sum(missing_title.values()))
    sample = entries if len(entries) <= SAMPLE_MIN else [
        entries[int(i * (len(entries) - 1) / (SAMPLE_MIN - 1))] for i in range(SAMPLE_MIN)]
    sample_bad = []
    for item in sample:
        a = max(0, item["source_start"] - 1)
        b = min(len(lines), item["source_end"])
        if _nonws(_sample_body(lines, a, b)) != _nonws(item["text"]):
            sample_bad.append(item)
    if sample_bad:
        problems.append("抽样对照失败 %d 条" % len(sample_bad))
    content_chars = sum(_nonws(text).values())
    stripped_chars = sum(marker.values())
    return {"mode": "semantic", "lossless": not problems, "problems": problems[:5],
            "entries": len(entries), "rebuilt_entries": len(entries),
            "sample_checked": len(sample) - len(sample_bad),
            "content_chars": content_chars, "stripped_chars": stripped_chars,
            "stripping_ratio": round(stripped_chars / content_chars, 4) if content_chars else 0.0,
            "structure_headings": len(heads), "chapters": len(doc.get("chapters") or []),
            "unclaimed_headings": len(unclaimed),
            "file_title_chars": sum(file_title_chars.values()),
            "missing_body_chars": sum(missing_body.values()),
            "extra_body_chars": sum(extra_body.values()),
            "missing_title_chars": sum(missing_title.values()),
            "extra_title_chars": sum(extra_title.values())}

