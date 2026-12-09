# -*- coding: utf-8 -*-
"""入库内容质量硬闸门（v37）：人称机械归一 + 素材头/元话语 + 章级近似去重 + 上游过程章。

用户裁决（2026-12-05）：示例种类 A中「女方 / 指自己的她」= 第一人称主体「我」，
「男方 / 指用户的他」= 用户「你」。v29 只写了提示词规范、LLM 不遵守 ⇒ 本模块做
**代码级机械归一 + 残留硬拒收**（fail-closed：宁可丢条，也不许把未归一正文写进注入库），
并在章级合并同义章、拒收上游过程章。

纯函数、可单测、不依赖 DB/provider。规范同源：元话语词表直接复用
core/entry_filter.META_DISCOURSE_WORDS（不复制第二份）；上游过程章词扩展在
entry_filter.CHAPTER_BLOCK_WORDS，本模块只做语义封装与章级近似合并。
"""
from __future__ import annotations

import re

from . import entry_filter
from .constants import TYPE_INTIMATE

# 对白（引号内）是白名单：与 prompts/content_norms.md「引号内对白原文不改」同一口径。
_QUOTE = re.compile(r"(“[^”]*”|「[^」]*」|『[^』]*』|\"[^\"]*\"|‘[^’]*’)")
# 人称机械归一：长词优先（女方/男方先于代词），单趟扫描一次替换，禁止 replace 链二次替换。
# 排除「她们/他们/其他/他人/他乡/他日/他处/他方/他物/他年/他国/他意/他者/吉他」等非指代词。
_PERSON = re.compile(r"女方|男方|她(?!们)|(?<![其吉])他(?![们人乡土日处方物年国意者])")
_PERSON_MAP = {"女方": "我", "男方": "你", "她": "我", "他": "你"}
# 素材头专属痕迹（教材/学习目标等元话语词由 entry_filter.META_DISCOURSE_WORDS 覆盖）：
# 教材编号 DS-COMM-01 / 版本 v1.0 / 教材性质 / 素材编号 / 练习与验收 / generated 残留。
_HEADER = re.compile(r"教材编号|教材性质|素材编号|素材来源|练习与验收|版本\s*[vV]\s*\d"
                     r"|(?<![A-Za-z])generated(?![A-Za-z])|DS-[A-Z]{2,}-\d+")
_FIRST_PERSON_TYPES = {TYPE_INTIMATE}
_GRAM = 2
_STOP = "的了与和及之后前在"
_SIMILAR = 0.8
# 领域同义归一：纯字面 bigram 对「腔内感觉 vs 腔内余韵」只有 0.33，达不到 0.8；
# 用户裁决要求同义章合并，故用概念 token 补语义（同义组任一成员出现即贡献同一 token）。
_CONCEPTS = (
    ("感受", ("感觉", "感受", "余韵", "余温", "回味", "体感")),
    ("体位", ("体位", "姿势", "骑乘", "侧卧", "仰卧", "后入", "跪姿", "站立")),
    ("内射", ("内射", "射精", "射后")),
    ("正面", ("正面", "面对面")),
    ("腔内", ("腔内", "内部")),
    ("清理", ("清理", "清洗", "清洁")),
    ("节奏", ("节奏", "频率", "速度")),
    ("沟通", ("沟通", "交流", "对话")),
)


def configure(first_person_types=None) -> list:
    """运行期声明「规范里要求第一人称」的种类（默认只 intimate）；返回生效种类列表。"""
    if first_person_types is not None:
        _FIRST_PERSON_TYPES.clear()
        _FIRST_PERSON_TYPES.update(str(item) for item in first_person_types if str(item).strip())
    return sorted(_FIRST_PERSON_TYPES)


def first_person_applies(type_id) -> bool:
    """该种类是否启用第一人称机械归一（其余种类不动，避免误伤）。"""
    return str(type_id or "").strip() in _FIRST_PERSON_TYPES


def _map_outside(text: str, func) -> str:
    """只处理引号外叙述层（对白原文白名单，与 v29 校验同一口径）。"""
    parts = _QUOTE.split(str(text or ""))
    for index in range(0, len(parts), 2):
        parts[index] = func(parts[index])
    return "".join(parts)


def _person_sub(body: str) -> str:
    return _PERSON.sub(lambda match: _PERSON_MAP[match.group(0)], body)


def normalize_person(text: str) -> str:
    """确定性人称归一：女方→我、男方→你、指自己的她→我、指用户的他→你。

    单趟扫描（一次 regex.sub），不会出现「我」被再次替换；她们/他们/其他/他人 不动。
    """
    return _map_outside(text, _person_sub)


def person_residual(text: str) -> list:
    """归一后仍残留的禁用指代（引号外），空列表=通过；供 hard gate 兜底。"""
    found, parts = set(), _QUOTE.split(str(text or ""))
    for index in range(0, len(parts), 2):
        found.update(_PERSON.findall(parts[index]))
    return sorted(found)


def meta_discourse(text: str) -> str:
    """元话语命中的词（直接复用 entry_filter.META_DISCOURSE_WORDS，不复制第二份词表）。"""
    return entry_filter.meta_discourse_hit(text)


def _header_hit(text: str) -> str:
    """素材头专属版式痕迹（教材编号/版本 v1.0/教材性质/generated 等），不含元话语词表。"""
    match = _HEADER.search(str(text or ""))
    return match.group(0) if match else ""


def material_header(text: str) -> str:
    """素材头/元话语命中标记；空串=通过。先查元话语词表，再查素材头专属版式痕迹。"""
    return meta_discourse(text) or _header_hit(text)


def review_entry(type_id, title, text, meta: bool = True) -> tuple:
    """条目生成/落库共用复核：返回 (归一后正文, 原因码)；原因码非空即拒收该条。

    顺序即硬约束：先人称机械归一，再残留硬校验，再素材头/元话语；不通过绝不半改放行。
    meta=False 时只查素材头版式痕迹，元话语词表留给 entry_filter.screen（沿用 meta_discourse 原因码）。
    """
    body = normalize_person(text) if first_person_applies(type_id) else str(text or "")
    if first_person_applies(type_id):
        residue = person_residual(body)
        if residue:
            return body, "person_residual:" + "、".join(residue)
    hit = (material_header if meta else _header_hit)(str(title or "") + "\n" + body)
    if hit:
        return body, "material_header:" + hit
    return body, ""


def gate_entry(op: dict, stats: dict) -> tuple:
    """落库前唯一收口（core/tidy_apply._screen_op 调用）：原地归一正文，命中即拒收并计数。"""
    kind = str(op.get("kind") or "")
    entry = op.get("entry") or {}
    if kind == "create" and entry:
        body, code = review_entry(entry.get("type_id"), entry.get("title"),
                                  entry.get("text"), meta=False)
        entry["text"] = body
    elif kind == "rewrite":
        body, code = review_entry(op.get("type_id"), "", op.get("text"), meta=False)
        op["text"] = body
    else:
        return True, ""
    if not code:
        return True, ""
    key = "rejected_person" if code.startswith("person") else "rejected_material"
    stats[key] = stats.get(key, 0) + 1
    reasons = stats.setdefault("rejected_reasons", {})
    reasons[code] = reasons.get(code, 0) + 1
    return False, code


# ----------------------------------------------------------------- 章级
def upstream_process_chapter(title: str) -> str:
    """上游过程章（接入/排障/延伸阅读/对照演练/质量验收/附录/使用说明…）命中词；空串=通过。

    直接复用 entry_filter 的章级词表（CHAPTER_BLOCK_WORDS 已扩展上游过程词），不另建词表。
    """
    return entry_filter.chapter_blocked(title)


def _content(text: str) -> str:
    return "".join(ch for ch in str(text or "").lower()
                   if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _title_tokens(title: str) -> set:
    """名称 token：中文按去停用词 bigram，英文/数字按词；极短名整体成 token。"""
    tokens = set()
    for part in re.split(r"[\s·/、,，。:：;；|（）()【】\[\]-]+", str(title or "").lower()):
        if not part:
            continue
        if part.isascii():
            tokens.update(word for word in re.findall(r"[a-z0-9]{2,}", part))
            continue
        clean = "".join(ch for ch in part if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
        clean = "".join(ch for ch in clean if ch not in _STOP)
        if len(clean) <= _GRAM:
            tokens.add(clean)
        else:
            tokens.update(clean[index:index + _GRAM] for index in range(len(clean) - _GRAM + 1))
    return tokens


def _concepts(title: str) -> set:
    name = _content(title)
    return {canonical for canonical, members in _CONCEPTS if any(item in name for item in members)}


def _overlap(left: set, right: set) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / float(min(len(left), len(right)))


def name_similarity(left: str, right: str) -> float:
    """章名相似度 0~1：双方各≥2 个概念 token 时按概念命中率，否则按字面 token 命中率。"""
    left_concepts, right_concepts = _concepts(left), _concepts(right)
    if len(left_concepts) >= 2 and len(right_concepts) >= 2:
        return _overlap(left_concepts, right_concepts)
    return _overlap(_title_tokens(left), _title_tokens(right))


def chapter_dedupe(titles) -> dict:
    """按章名相似度 ≥0.8 合并同义章：返回 {keep:[保留名], merged:{被并名: 保留名}}。

    贪心按首次出现顺序保留（确定序），重复调用幂等：保留下来的名字两两相似度 <0.8。
    """
    keep, merged = [], {}
    for title in [str(item) for item in (titles or [])]:
        target = next((candidate for candidate in keep
                       if name_similarity(title, candidate) >= _SIMILAR), "")
        if target:
            merged[title] = target
        else:
            keep.append(title)
    return {"keep": keep, "merged": merged}


def _attach_sections(keeper: dict, source: dict) -> None:
    """被并章的节与条目重挂到保留章：同名节合并 entry_ids，不同名节追加。"""
    sections = keeper.setdefault("sections", [])
    by_title = {str(sec.get("title")): sec for sec in sections}
    for sec in source.get("sections") or []:
        name = str(sec.get("title"))
        if name not in by_title:
            sections.append(sec)
            by_title[name] = sec
            continue
        target = by_title[name]
        target["entry_ids"] = list(target.get("entry_ids") or []) + [
            eid for eid in sec.get("entry_ids") or [] if eid not in (target.get("entry_ids") or [])]
        target.setdefault("entry_triggers", {}).update(sec.get("entry_triggers") or {})


def merge_duplicate_chapters(chapters, diag=None) -> list:
    """蓝图章级合并（核心 tidy_blueprint 调用）：同种类内合并近似章，条目重挂保留章。

    返回保留下来的章（保持原顺序）；被并/同名章的节先并入保留章，避免丢条目。
    """
    diag = diag if diag is not None else {}
    items = list(chapters or [])
    groups, order = {}, []
    for chapter in items:
        key = str(chapter.get("type_id") or "")
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(chapter)
    dropped, merged = set(), {}
    for key in order:
        index = {}
        for chapter in groups[key]:
            title = str(chapter.get("title"))
            if title in index:  # 同名章先并节，避免索引覆盖丢条目
                _attach_sections(index[title], chapter)
                dropped.add(id(chapter))
            else:
                index[title] = chapter
        result = chapter_dedupe(list(index))
        for title, target in result["merged"].items():
            source, keeper = index.get(title), index.get(target)
            if source is None or keeper is None or source is keeper:
                continue
            _attach_sections(keeper, source)
            dropped.add(id(source))
            merged[title] = target
            diag["chapters_deduped"] = diag.get("chapters_deduped", 0) + 1
            diag.setdefault("deduped_chapter_titles", []).append(title)
            diag.setdefault("merged_into", {})[title] = target
    return [chapter for chapter in items if id(chapter) not in dropped]
