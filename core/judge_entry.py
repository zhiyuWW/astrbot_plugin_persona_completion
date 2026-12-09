# -*- coding: utf-8 -*-
"""第二步「选条目」的 noul 是/否题通道（v70）：规避宿主 choice 概率和校验。

真机取证与第一步同源（见 core/judge_type.py 顶部）：宿主 System One 端点按 float32 出概率，
choice 题校验用 math.isclose(sum(probabilities), 1.0)（rel_tol=1e-9）恒为 False ⇒ 第二步
choice 题 100% 被判非法（backend.log 19:04:27「Invalid choice answer for q0」），整轮裁决落进
启发式。本模块把第二步改成「每个候选一问是否贴合当前语境」的 noul 题：同一轮批量提交全部题头
（**不额外增加 LLM 轮次**；分片之间并发，墙钟≈单请求），按单值概率排序后交回
core/judge_choice 原有的阈值/预算/条数逻辑。

**端点单请求题数硬上限＝16**（实测 16 题 200、17 题起 422 JEV_INVALID_REQUEST，
与 payload 字节数无关：16 题配 11KB 级指令仍 200）。故题表按 16 题分片、asyncio.gather
**并发**提交；24 候选实测 16+8 并发 359–490ms，与单请求 204–503ms 同量级，不拖长链路。
题头总量上限 NOUL_MAX_ENTRIES=255（召回池远低于它）；超限按召回分序截断记 batch_cap。
**缺题头/未获答案的候选按概率 0 处理**（不抛错），排序在中性时用召回分兜底；
**部分分片失败**同样按 0 容错，**全部失败**才上抛（交给 choice 回退）。

回退（fail-closed）：宿主实体层无 noul 题类 / 调用方不是宿主 DecisionService/DecisionProvider
（测试桩）/ ask 抛错 ⇒ 由 core/judge_choice 整体回退原 choice 路径。
"""
from __future__ import annotations

import asyncio

from . import judge_type
from .cot_mech import clip, entry_text, get

TITLE_CHARS = 40
TRIGGER_CHARS = 60
META_DESC_CHARS = 200
NOUL_MAX_ENTRIES = 255
# 端点单请求题数硬上限：实测 16 题 200、17 题起 422 JEV_INVALID_REQUEST（与字节数无关）。
NOUL_MAX_QUESTIONS = 16
_ENTRY_NOUL_STEP = "当前对话里，这一条情景候选是否贴合语境的表达方式与细节？%s"
_ENTRY_NOUL_TRUE = "该候选贴合当前语境，可作为本轮回复的表达参考。"
_ENTRY_NOUL_FALSE = "该候选不贴合当前语境，本轮不做参考。"


def entry_meta(entry_id, lookup, ctx) -> dict:
    """条目元数据：标题/触发词/字数（触发词取 trigger_maps，不读正文入 payload）。"""
    cached = ctx.setdefault("_entry_meta", {})
    if entry_id in cached:
        return cached[entry_id]
    candidate = (ctx.get("_candidate_meta") or {}).get(entry_id)
    title = str(get(candidate, "title", "") or "") if candidate is not None else ""
    if not title and callable(lookup):
        try:
            title = str(getattr(lookup(entry_id), "title", "") or "")
        except Exception:  # noqa: BLE001 - 标题取不到只影响描述
            title = ""
    triggers = (ctx.get("entry_triggers") or {}).get(entry_id) or []
    meta = {"title": title, "triggers": list(triggers),
            "chars": len(entry_text(entry_id, lookup, ctx))}
    cached[entry_id] = meta
    return meta


def entry_label(meta, entry_id) -> str:
    """候选描述：标题｜触发词｜字数（choice criteria 与 noul 题面共用，截断到 META_DESC_CHARS）。"""
    title = clip(meta["title"], TITLE_CHARS) or entry_id
    triggers = clip("、".join(meta["triggers"]), TRIGGER_CHARS) or "无"
    return clip("%s｜%s｜%d字" % (title, triggers, meta["chars"]), META_DESC_CHARS)


def chunk_questions(questions, size=NOUL_MAX_QUESTIONS) -> list:
    """按端点题数上限把题表切成若干有序分片（每片 ≤ size）；空表返回 []。"""
    items, limit = list((questions or {}).items()), max(1, int(size))
    return [dict(items[start:start + limit]) for start in range(0, len(items), limit)]


async def ask_chunks(ask, chunks, state) -> dict:
    """并发提交各分片并合并答案；单片直接发，整片失败按 0 容错、全失败才上抛。"""
    if not chunks:
        return {}
    if len(chunks) == 1:
        return dict(await ask(chunks[0], state) or {})
    results = await asyncio.gather(*(ask(chunk, state) for chunk in chunks),
                                   return_exceptions=True)
    merged, failures = {}, []
    for result in results:
        if isinstance(result, BaseException):
            failures.append(result)
            continue
        merged.update(result or {})
    if len(failures) == len(chunks):
        raise failures[0]
    return merged


async def noul_entry_step(ask, groups, pool, describe, state, step2, counts) -> tuple:
    """noul 条目选择：每个可问候选一问、单请求提交；返回 (排序结果, 直采 id, 截断 id, 载荷裁掉 id, 字节)。

    v73：**取消「同章单候选免问直采 1.0」**（真机 turn_logs #211–#215 连续五轮被同两条
    钉 1.0 的候选占满 max_entries=2，与话题无关）。noul 一题只问一个候选、与分批无关，
    故单例照常发问，概率由裁决给出；缺答案的候选按 0 处理，同分时按召回分降序兜底。
    异常（ask 抛错）直接上抛，由调用方 fallback 到 choice 路径。
    """
    options = [(str(get(item, "entry_id", "")), describe(item))
               for batch in groups for item in batch]
    questions, heads = judge_type.build_noul_questions(
        options[:NOUL_MAX_ENTRIES], head_prefix="entry", template=_ENTRY_NOUL_STEP,
        true_text=_ENTRY_NOUL_TRUE, false_text=_ENTRY_NOUL_FALSE)
    questions, heads, dropped = judge_type.fit_noul_payload(questions, heads, state)
    chunks = chunk_questions(questions)
    answers = {}
    if chunks:
        counts["asks"] += len(chunks)
        answers = await ask_chunks(ask, chunks, state)
    step2.update(mode="noul", heads=len(questions), asks=len(chunks))
    probabilities = judge_type.parse_noul_answers(answers, heads)
    score = {str(get(item, "entry_id", "")): float(get(item, "score", 0.0) or 0.0)
             for item in pool}
    ranked = []
    for item in pool:
        entry_id = str(get(item, "entry_id", ""))
        # 缺题头/未获答案按 0（fail-closed，靠召回分兜底排序）；不再有「单例直采 1.0」
        ranked.append((entry_id, probabilities.get(entry_id, 0.0)))
    ranked.sort(key=lambda pair: (-pair[1], -score.get(pair[0], 0.0), pair[0]))
    capped = [entry_id for entry_id, _label in options[NOUL_MAX_ENTRIES:]]
    return ranked, [], capped, list(dropped), judge_type.noul_payload_bytes(questions, state)
