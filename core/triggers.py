# -*- coding: utf-8 -*-
"""四层触发词（种类/章/节/条目）：规范化、机械降级抽取、层内重叠归并建议。

定义见 docs/SPEC.md §2.3：每层 3~8 条，单条 2~6 字/词；trim、去重、英文小写、
去停用词、不得是句子；存储格式为 JSON 数组字符串（types/chapters/sections/entries.triggers）。
生成由 LLM 蓝图产出（core/tidy_blueprint.py），机械路径用本模块 fallback_triggers 兜底并标 degraded。
"""
from __future__ import annotations

import json
import math
import re

from .constants import get_cfg

MAX_ITEMS = 8
MIN_ITEMS = 3
MAX_LEN = 6
OVERLAP_THRESHOLD = 0.5
LAYERS = ("types", "chapters", "sections", "entries")

_STOP = frozenset(
    "的 了 和 与 及 或 在 是 就 都 而 也 很 这 那 一个 我们 你们 他们 "
    "the a an and or of to in on is are be it this that".split())
_SENTENCE = re.compile(r"[。！？!?；;，,、\n\r]")
_CLEAN = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")
_ASCII_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,15}")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
_FILLER = frozenset("得了和与及或在一个是就都而也很这那")


def _measure(item: str) -> int:
    """长度口径：中文按字；英文按词（单词也允许，视为 2）。"""
    if item.isascii():
        words = item.split()
        return len(words) if len(words) >= 2 else (2 if len(item) >= 2 else 0)
    return len(item)


def normalize(raw) -> list[str]:
    """trim/小写/去重/去停用词/长度与条数约束；容忍 JSON 字符串、逗号分隔串与 None。"""
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
        except (ValueError, TypeError):
            loaded = re.split(r"[,，、;；|\s]+", raw)
        raw = loaded if isinstance(loaded, list) else [loaded]
    out, seen = [], set()
    for item in raw or []:
        text = _CLEAN.sub("", str(item or "")).strip().lower()
        if not text or text in _STOP or _SENTENCE.search(str(item or "")):
            continue
        if not 2 <= _measure(text) <= MAX_LEN:
            continue
        if text in seen:
            continue
        seen.add(text)
        out.append(text)
        if len(out) >= MAX_ITEMS:
            break
    return out


def fallback_triggers(*texts) -> list[str]:
    """机械降级：从标题/正文抽高频 2~4 字词与英文词（结果由调用方标 degraded）。"""
    body = " ".join(str(t or "") for t in texts)
    counter: dict[str, int] = {}
    for word in _ASCII_WORD.findall(body):
        key = word.lower()
        counter[key] = counter.get(key, 0) + 2
    for run in _CJK_RUN.findall(body):
        for size in (2, 3, 4):
            for start in range(0, max(1, len(run) - size + 1)):
                gram = run[start:start + size]
                if gram and not set(gram) <= _FILLER:
                    counter[gram] = counter.get(gram, 0) + 1
    ranked = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    picked = normalize([item for item, _ in ranked])
    for extra in ("常规", "补充", "相关"):
        if len(picked) >= MIN_ITEMS:
            break
        if extra not in picked:
            picked.append(extra)
    return normalize(picked)[:MAX_ITEMS]


def ensure_layer(raw, *texts) -> tuple[list[str], bool]:
    """返回 (规范化触发词, 是否降级补足)；不足 MIN_ITEMS 时用关键词抽取兜底。"""
    items = normalize(raw)
    if len(items) >= MIN_ITEMS:
        return items[:MAX_ITEMS], False
    merged = normalize(items + fallback_triggers(*[t for t in texts if t] + [""]))
    return merged[:MAX_ITEMS], True


def layer_triggers(node, *texts) -> list[str]:
    """从蓝图节点取 triggers 并规范化（不足则降级补足；降级标记由调用方统一统计）。"""
    if isinstance(node, dict):
        return ensure_layer(node.get("triggers"), *texts)[0]
    return ensure_layer(node, *texts)[0]


def raw_entry_triggers(raw) -> dict:
    """解析蓝图顶层 entry_triggers：[{entry_id, triggers}] -> {entry_id: [..]}。"""
    out = {}
    for item in (raw or {}).get("entry_triggers") or []:
        if isinstance(item, dict) and item.get("entry_id"):
            out[str(item["entry_id"])] = normalize(item.get("triggers"))
    return out


def pick(mapping: dict, ids) -> dict:
    return {str(eid): list(mapping.get(str(eid)) or []) for eid in ids}


def entry_layer(raw, title="", text="") -> tuple[list[str], bool]:
    """条目层触发词：优先蓝图给出；缺失时按标题/正文抽取并返回 degraded=True。"""
    items = normalize(raw)
    if len(items) >= MIN_ITEMS:
        return items, False
    return ensure_layer(items, title, text)


def token_set(items) -> set:
    """触动词集：中文取整词 + 2-gram，英文取整词（层内重叠度量用）。"""
    tokens = set()
    for item in normalize(items):
        tokens.add(item)
        if not item.isascii():
            for index in range(len(item) - 1):
                tokens.add(item[index:index + 2])
    return tokens


def _jaccard(left: set, right: set) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / float(len(left | right))


def _pairs(items, threshold: float, level: str) -> list[dict]:
    rows = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            left, right = items[i], items[j]
            score = round(_jaccard(token_set(left[1]), token_set(right[1])), 3)
            if score < threshold:
                continue
            rows.append({"level": level, "left": left[2], "right": right[2],
                         "left_triggers": normalize(left[1]),
                         "right_triggers": normalize(right[1]), "score": score,
                         "suggestion": "触发词高度重叠，建议归到同一%s" %
                                       ("章" if level == "chapter" else "节")})
    rows.sort(key=lambda row: -row["score"])
    return rows[:20]


def overlap_suggestions(blueprint, threshold: float = OVERLAP_THRESHOLD) -> list[dict]:
    """层内触发动词/词集重叠度：高重叠 ⇒ 建议归到同一章/节（只含名称/触发词，不含正文）。"""
    rows = _pairs([("chapter", c.get("triggers") or [], c.get("title", ""))
                   for c in blueprint or []], threshold, "chapter")
    for chapter in blueprint or []:
        rows.extend(_pairs([("section", s.get("triggers") or [], s.get("title", ""))
                            for s in chapter.get("sections") or []], threshold, "section"))
    return rows


def attach_overlap(blueprint) -> list[dict]:
    """把重叠建议写进蓝图节点（审阅页可见）并返回明细（诊断 trigger_overlap）。"""
    rows = overlap_suggestions(blueprint)
    index = {}
    for row in rows:
        index.setdefault(("chapter", row["left"]), []).append("与「%s」相似 %.2f" %
                                                             (row["right"], row["score"]))
    for chapter in blueprint or []:
        chapter["overlap_hints"] = index.get(("chapter", chapter.get("title", "")), [])
        for section in chapter.get("sections") or []:
            section["overlap_hints"] = index.get(("section", section.get("title", "")), [])
    return rows


def bump(diag, key, count=1) -> None:
    """诊断计数（缺 triggers 降级等），diag 为 None 时静默跳过。"""
    if diag is not None:
        diag[key] = diag.get(key, 0) + count


def layer_triggers(node, diag, layer) -> list:
    """章/节触发词：规范化蓝图给出值；不足 MIN_ITEMS 用 fallback 降级并计入诊断。"""
    items, degraded = ensure_layer(node.get("triggers"), node.get("title", ""),
                                   node.get("summary", ""))
    if degraded:
        bump(diag, "triggers_fallback_" + layer)
    return items


def entry_trigger_map(raw, ids, by_id, diag) -> dict:
    """条目层触发词：优先蓝图 entry_triggers，缺失按标题/正文机械抽取并计降级。"""
    given = raw_entry_triggers(raw)
    out, degraded = {}, 0
    for eid in ids:
        entry = by_id.get(eid)
        items, missing = entry_layer(given.get(eid), getattr(entry, "title", ""),
                                     getattr(entry, "text", ""))
        out[eid] = items
        degraded += 1 if missing else 0
    bump(diag, "triggers_fallback_entries", degraded)
    return out


def boost_scores(store, query, entries) -> dict:
    """兼容层：四层逐层归一分数之和（0..1 封顶）；内部转调 score_layers。

    旧调用方（含既有测试）继续可用；召回排序改用 recall_layers 的分层融合。
    """
    entries = list(entries or [])
    try:
        maps = store.trigger_maps()
    except Exception:  # noqa: BLE001 - 触发词不可用不阻塞召回
        return {}
    if not isinstance(maps, dict) or not any(maps.get(layer) for layer in LAYERS):
        return {}
    layers = score_layers(store, query, entries=entries)
    scores = {layer: {str(row["id"]): float(row["score"]) for row in layers.get(layer) or []}
              for layer in LAYERS}
    out = {}
    for entry in entries:
        eid = str(getattr(entry, "entry_id", "") or "")
        total = (scores["entries"].get(eid, 0.0)
                 + scores["sections"].get(str(getattr(entry, "section_id", "") or ""), 0.0)
                 + scores["chapters"].get(str(getattr(entry, "chapter_id", "") or ""), 0.0)
                 + scores["types"].get(str(getattr(entry, "type_id", "") or ""), 0.0))
        out[eid] = round(min(1.0, total), 4)
    return out
# ---------------------------------------------------------------------------
# 四层触发词评分（v30）：逐层独立、等权无深度衰减；泛词抑制；上行命中扩散见 recall_layers。
_LAYER_DEPTH = {"types": 0, "chapters": 1, "sections": 2, "entries": 3}
_ASCII_TOKEN = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
DEFAULT_GENERIC_WORDS = frozenset((
    "每轮 决策 对话 聊天 用户 内容 相关 话题 日常 情况 情绪 沟通 互动 回应 "
    "轮次 回合 当前 现在 继续 需要 可以 应该 时候 一个 我们 你们 他们 这个 那个 "
    "怎么 什么 为何 如何 进行 起来 这样 那样 以及 及其 "
    "chat talk user content topic daily emotion communication interaction "
    "decision round turn situation related"
).split())
_SCORE_DEFAULTS = {"threshold": 0.5, "df_ratio": 0.6, "generic_words": None}


def configure(**values):
    """运行期覆盖评分参数（threshold / df_ratio / generic_words）；配置项优先于这里。"""
    for key in _SCORE_DEFAULTS:
        if key in values:
            _SCORE_DEFAULTS[key] = values[key]


def _score_setting(config, key):
    """取参数：retrieval.trigger_<key> 配置优先，其次 configure()，最后默认。"""
    value = get_cfg(config, "retrieval.trigger_" + key, None)
    return _SCORE_DEFAULTS[key] if value is None else value


def compact(text) -> str:
    """归一化：去空白/标点、拉丁转小写（触发器与 query 同一口径）。"""
    return _CLEAN.sub("", str(text or "")).lower()


def match_tokens(text) -> set:
    """匹配词元：中文按字符 bigram，英文/数字按词（小写）。"""
    lowered = str(text or "").lower()
    tokens = {word for word in _ASCII_TOKEN.findall(lowered) if len(word) >= 2}
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            tokens.add(run)
        else:
            tokens.update(run[index:index + 2] for index in range(len(run) - 1))
    return tokens


def _generic_words(config):
    """泛词表：配置为逗号串/列表时替换默认表；空串表示关闭静态泛词抑制。"""
    raw = _score_setting(config, "generic_words")
    if raw is None:
        return DEFAULT_GENERIC_WORDS
    items = re.split(r"[,，、;；\s]+", raw) if isinstance(raw, str) else list(raw or [])
    return frozenset(compact(str(item)) for item in items if compact(str(item)))


def _generic_item(item, generic) -> bool:
    """整条触发词是否只由泛词拼成（剔除泛词后不足 2 字）⇒ 不参与命中。"""
    residue = compact(item)
    if not residue:
        return True
    for word in sorted(generic, key=len, reverse=True):
        if word:
            residue = residue.replace(word, "")
    return len(residue) < 2


def _token_weights(items, generic, df_ratio):
    """层内词元权重：静态泛词硬归零；df/N ≥ 阈值者按 1/(1+ln(1+df)) 平滑衰减。"""
    token_sets = [match_tokens(item) for item in items]
    frequency = {}
    for tokens in token_sets:
        for token in tokens:
            frequency[token] = frequency.get(token, 0) + 1
    total = max(1, len(items))
    weights = {}
    for token, count in frequency.items():
        if token in generic:
            weights[token] = 0.0
        elif count / float(total) >= df_ratio:
            weights[token] = 1.0 / (1.0 + math.log(1.0 + count))
        else:
            weights[token] = 1.0
    return token_sets, weights


def _score_items(items, query_tokens, query_compact, generic, df_ratio):
    """单层评分：逐条触发词覆盖率 → noisy-OR 累积到 0..1；无任何深度系数。"""
    if not items or not query_tokens:
        return 0.0, []
    token_sets, weights = _token_weights(items, generic, df_ratio)
    hits, accumulated = [], 0.0
    for index, item in enumerate(items):
        if _generic_item(item, generic) or not token_sets[index]:
            continue
        text = compact(item)
        if not item.isascii() and len(text) >= 2 and text in query_compact:
            value = 1.0
        else:
            denominator = sum(weights.get(token, 0.0) for token in token_sets[index])
            if denominator <= 0:
                continue
            matched = sum(weights.get(token, 0.0) for token in token_sets[index] & query_tokens)
            value = matched / denominator
        if value <= 0:
            continue
        value = min(1.0, value)
        hits.append({"trigger": item, "score": round(value, 4)})
        accumulated = 1.0 - (1.0 - accumulated) * (1.0 - value)
    hits.sort(key=lambda row: -row["score"])
    return round(accumulated, 4), hits



def score_layers(store, query, type_ids=None, entries=None, config=None) -> dict:
    """四层触发词逐层评分：{layer: [{id,name,score,hits,depth,...}]}，每层 0..1 无深度衰减。

    每层分数只由本层触发器决定；type_ids/entries 限定评分范围（跨窗口隔离）。
    """
    try:
        maps = store.trigger_maps()
    except Exception:  # noqa: BLE001 - 触发词不可用不阻塞召回
        maps = {}
    if not isinstance(maps, dict):
        maps = {}
    allowed = None
    if type_ids is not None:
        allowed = {str(item) for item in type_ids if item and str(item) != "*"} or None
    elif entries is not None:
        allowed = {str(getattr(item, "type_id", "") or "") for item in entries}
        allowed = {item for item in allowed if item} or None
    query_tokens = match_tokens(query)
    query_compact = compact(query)
    generic = _generic_words(config)
    df_ratio = float(_score_setting(config, "df_ratio") or 0.6)
    from .recall_layers import collect_layer_rows
    rows = collect_layer_rows(store, maps, entries)
    result = {layer: [] for layer in LAYERS}
    for layer in LAYERS:
        items_by_id = maps.get(layer) or {}
        for meta in rows.get(layer) or []:
            if allowed is not None and meta.get("type_id") and str(meta["type_id"]) not in allowed:
                continue
            items = list(items_by_id.get(str(meta["id"])) or [])
            score, hits = _score_items(items, query_tokens, query_compact, generic, df_ratio)
            result[layer].append(dict(meta, depth=_LAYER_DEPTH[layer], score=score, hits=hits))
    return result

