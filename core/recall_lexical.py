# -*- coding: utf-8 -*-
"""字符 bigram 倒排召回与滑窗归一（v75）：长 query 不再被整段权重和压到阈值以下。

旧实现 score = 命中 idf 和 / 整个 query 的 idf 和。query 带上近轮尾部或 150 字扩展段后
（真机 239~413 字），单条命中再多也只剩几个百分点，必然低于 MIN_FTS_SCORE，词法路长期
零贡献。v75 改为把 query 切成重叠滑窗，逐窗归一后取最高分：只要 query 里有一段与条目主题
相近，就能拿到接近 1 分；短 query（<= 一个窗口）行为与原实现一致。
"""
from __future__ import annotations

import math
import re

MIN_FTS_SCORE = 0.15  # 单窗命中覆盖率下限（经验值，低于此视为噪声）
SEGMENT_CHARS = 24    # 滑窗长度（字符数；bigram 覆盖 SEGMENT_CHARS-1 个）
SEGMENT_STRIDE = 12   # 滑窗步长（50% 重叠，跨边界短语不被切断）
_TOKEN_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+")


def clean_text(text: str) -> str:
    """只保留汉字与字母数字（bigram 分词口径；英文按字符切）。"""
    return "".join(_TOKEN_RE.findall((text or "").lower()))


def char_bigrams(text: str) -> frozenset:
    """把文本切成字符 bigram 集合（中文友好；英文去空白后按字符切）。"""
    cleaned = clean_text(text)
    if len(cleaned) < 2:
        return frozenset({cleaned}) if cleaned else frozenset()
    return frozenset(cleaned[i:i + 2] for i in range(len(cleaned) - 1))


def query_windows(query: str) -> list:
    """query 的滑窗 bigram 集合；短 query 只有整段一个窗口。"""
    cleaned = clean_text(query)
    if len(cleaned) < 2:
        return []
    if len(cleaned) <= SEGMENT_CHARS:
        return [char_bigrams(cleaned)]
    windows = [char_bigrams(cleaned[start:start + SEGMENT_CHARS])
               for start in range(0, len(cleaned) - SEGMENT_CHARS + 1, SEGMENT_STRIDE)]
    tail = char_bigrams(cleaned[-SEGMENT_CHARS:])
    if tail != windows[-1]:
        windows.append(tail)  # 保证 query 尾部也被覆盖
    return windows


def _idf_map(windows, df, total):
    """窗口并集内全部 gram 的 idf。"""
    idf = {}
    for window in windows:
        for gram in window:
            if gram not in idf:
                idf[gram] = math.log(1.0 + total / (1.0 + df[gram]))
    return idf


def rank_entries(entries, grams_by_entry, df, total, query, min_score=MIN_FTS_SCORE, pool=24):
    """逐条算滑窗最高覆盖率；返回 [(entry, score)]（降序、池上限截断）。

    窗口 idf 权重在条目循环外预计算一次（v75 复审 P2：不要每条目每窗重复求和）。
    """
    windows = query_windows(query)
    if not windows:
        return []
    idf = _idf_map(windows, df, total)
    weights = [sum(idf[gram] for gram in window) or 1.0 for window in windows]
    scored = []
    for entry in entries:
        grams = grams_by_entry.get(str(getattr(entry, "entry_id", "")))
        if not grams:
            continue
        best = 0.0
        for weight, window in zip(weights, windows):
            matched = sum(idf[gram] for gram in window & grams)
            if matched / weight > best:
                best = matched / weight
        if best >= min_score:
            scored.append((entry, min(1.0, best)))
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:max(1, int(pool or 24))]
