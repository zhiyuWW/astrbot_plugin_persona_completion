# -*- coding: utf-8 -*-
"""入库/重建的「有效信息」闸门（A1~A8 + 元话语/章级/人称闸门）：不合格内容不得落库，返回原因码。

规则来源 prompts/content_norms.md 的「有效信息闸门」「元话语闸门」「章级结构闸门」；
LLM 提示词负责生成侧，本模块是落库前的确定性复核（core/tidy_apply.py / core/tidy_blueprint.py 调用）。
词表驱动、运行期可配置：META_DISCOURSE_WORDS / CHAPTER_BLOCK_WORDS 是默认词表，
configure() 可整体替换（面板/配置要扩展词表时调用，不必改代码）。
"""
from __future__ import annotations

import re

_YAML_KEY = re.compile(r"^\s*(title|entries|generated|tags?|type|chapter|section|source|author|date|id|url|link)\s*:\s*\S", re.I | re.M)
_MD_HEADING = re.compile(r"^\s*#{1,6}\s", re.M)
_NUMBERED = re.compile(r"^\s*(第[一二三四五六七八九十百零\d]+[章节部分篇回]|[0-9]+(\.[0-9]+)+)\s*$", re.M)
_TOC = re.compile(r"(\.{4,}|…{2,}|·{3,}|^\s*目录\s*$)", re.M)
_SEPARATOR = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,}|={3,})\s*$", re.M)
_PAGE_NO = re.compile(r"^\s*[-—–]?\s*\d{1,4}\s*[-—–]?\s*$", re.M)
_DATE = re.compile(r"(20\d{2}|19\d{2})\s*[-/年\.]\s*\d{1,2}\s*[-/月\.]\s*\d{1,2}")
_REF_SECTION = re.compile(r"(参考\s*文献|参考\s*链接|参考书目|脚注|目录|前言|后记|结语|致谢|序言|索引)")
_USAGE = re.compile(r"(使用边界|使用规范|注入权限|权限说明|核心用户|私聊窗口|读取和使用|适用范围|适用对象|仅限.{0,12}(恋人|伴侣))")
_EXAMPLE_ONLY = re.compile(r"^\s*(例如|比如|示例|例[:：]|正例|反例|举例)")
_TRANSITION = re.compile(r"^\s*(首先|其次|再次|总之|综上|接下来|下面|最后)[，,。\s]")
_BARE_AI = re.compile(r"(?<![A-Za-z])AI(?![A-Za-z])|(?<![A-Za-z])ai(?![A-Za-z])")
# AI 自称：除裸 AI 外，素材里的「模型/本助手/AI 助手」同样禁止残留（原因码沿用 ai_subject_left）
_AI_SELF = re.compile(r"本\s*助手|AI\s*助手|模型")
_DATA_LINE = re.compile(r"(\|.*\||^\s*\S+\s*[:：]\s*-?\d+(\.\d+)?\s*%?\s*$)")
_QUOTED = re.compile(r"“[^”]*”|「[^」]*」|『[^』]*』|\"[^\"]*\"|‘[^’]*’")
_UNQUOTED_PERSON = re.compile(r"女方|男方")
_THIRD_SELF = re.compile(r"她")

# 元话语/上游过程措辞：素材「这份指南怎么被整理出来」的过程性描述，命中即拒收（reason=meta_discourse）
META_DISCOURSE_WORDS = ("教材", "学习目标", "训练目标", "本节你将学到", "本节我们将",
                        "练习", "本章小结", "本章回顾", "结语", "参考资料", "参考教材",
                        "目录", "更新日志", "首先我们", "接下来", "训练总纲",
                        "学习路径", "使用边界", "免责声明")
# 章级过滤：章名命中即整章不建（其下条目一律不落库）
CHAPTER_BLOCK_WORDS = ("总纲", "前言", "序", "目录", "说明", "导论", "免责",
                       "使用边界", "学习路径", "训练总纲", "概述",
                       "接入", "排障", "延伸阅读", "对照演练", "质量验收", "附录")
_WORDS = {"meta": META_DISCOURSE_WORDS, "chapter": CHAPTER_BLOCK_WORDS}

MIN_CONTENT = 24
MAX_RESIDUE_RATIO = 0.5
MAX_DATA_RATIO = 0.5


def words() -> dict:
    """当前生效词表（副本），供诊断/测试读取。"""
    return {"meta": tuple(_WORDS["meta"]), "chapter": tuple(_WORDS["chapter"])}


def configure(meta_words=None, chapter_words=None) -> dict:
    """运行期替换词表（可配置）：传 None 的项保持原样；返回生效词表。"""
    if meta_words is not None:
        _WORDS["meta"] = tuple(str(word) for word in meta_words if str(word).strip())
    if chapter_words is not None:
        _WORDS["chapter"] = tuple(str(word) for word in chapter_words if str(word).strip())
    return words()


def meta_discourse_hit(text: str) -> str:
    """命中的元话语词（空串=未命中）：上游过程措辞一律不入库。"""
    body = str(text or "")
    for word in _WORDS["meta"]:
        if word in body:
            return word
    return ""


def chapter_blocked(title: str) -> str:
    """章级过滤：返回命中的禁用词（空串=通过，整章可建）。"""
    name = re.sub(r"[\s　]+", "", str(title or ""))
    if not name:
        return ""
    for word in _WORDS["chapter"]:
        if len(word) == 1:
            if name == word or name.startswith(word):
                return word
        elif word in name:
            return word
    return ""


def person_ok(text: str, source: str = "") -> tuple:
    """人称硬校验：返回 (是否合格, 原因列表)。主体=我；用户=你/他；女方/她(指自己)须已改成我。"""
    body = _QUOTED.sub("「对白」", str(text or ""))
    origin = _QUOTED.sub("「对白」", str(source or ""))
    reasons = []
    residue = sorted(set(_UNQUOTED_PERSON.findall(body)))
    if residue:
        reasons.append("person_residue:" + "、".join(residue))
    if _THIRD_SELF.search(body):
        reasons.append("self_third_person")
    if _BARE_AI.search(body) or _AI_SELF.search(body):
        reasons.append("ai_subject_left")
    if not re.search(r"[我咱]", body):
        reasons.append("no_first_person")
    if re.search(r"你|男方|用户", origin) and not re.search(r"你|他|对方|Ta|ta", body):
        reasons.append("user_missing")
    return (not reasons), reasons


def filter_person_ops(ops, rows, diag) -> list:
    """改写校验：人称没归一（女方/男方/她指自己、AI 自称）的 rewrite 一律拒收保留原文。"""
    by_id = {row["entry_id"]: row for row in rows}
    kept = []
    for op in ops:
        eid = str((op.get("entry_ids") or [""])[0])
        source = str((by_id.get(eid) or {}).get("text") or "")
        passed, reasons = person_ok(str(op.get("text") or ""), source)
        if passed:
            kept.append(op)
            continue
        diag["person_rejected"] = diag.get("person_rejected", 0) + 1
        for reason in reasons:
            key = reason.split(":")[0]
            diag["person_reasons"][key] = diag["person_reasons"].get(key, 0) + 1
    return kept


def _lines(text: str) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def _residue_kind(line: str) -> str:
    for pattern, code in ((_YAML_KEY, "yaml_key"), (_NUMBERED, "heading_number"),
                          (_TOC, "toc_line"), (_SEPARATOR, "separator"),
                          (_PAGE_NO, "page_marker"), (_DATE, "date_stamp"),
                          (_MD_HEADING, "markdown_heading")):
        if pattern.search(line):
            return code
    return ""


def screen(title: str, text: str) -> tuple[bool, str]:
    """返回 (是否可作为条目入库, 原因码)；原因码为空表示通过。"""
    body = str(text or "").strip()
    head = str(title or "").strip()
    if _BARE_AI.search(body) or _AI_SELF.search(body):
        return False, "ai_subject_left"
    if meta_discourse_hit(head + "\n" + body):
        return False, "meta_discourse"
    lines = _lines(body)
    if not lines:
        return False, "empty_text"
    if len(body) < MIN_CONTENT:
        return False, "title_only"
    if _REF_SECTION.search(head) and len(body) < 120:
        return False, "reference_section"
    if _NUMBERED.search(head) and len(body) < 80:
        return False, "structure_title"
    residue = [_residue_kind(line) for line in lines]
    hit = sum(1 for code in residue if code)
    if hit and hit / float(len(lines)) >= MAX_RESIDUE_RATIO:
        return False, "structure_residue:" + residue[[i for i, code in enumerate(residue) if code][0]]
    usage_hits = len(set(_USAGE.findall(head + "\n" + body)))
    if usage_hits >= 2 or (usage_hits and len(body) < 120):
        return False, "usage_boundary"
    if _EXAMPLE_ONLY.search(lines[0]) and len(body) < 80:
        return False, "example_standalone"
    if _TRANSITION.search(lines[0]) and len(lines) <= 2:
        return False, "transition_only"
    data_lines = sum(1 for line in lines if _DATA_LINE.search(line))
    if len(lines) >= 2 and data_lines / float(len(lines)) >= MAX_DATA_RATIO:
        return False, "data_table"
    return True, ""
