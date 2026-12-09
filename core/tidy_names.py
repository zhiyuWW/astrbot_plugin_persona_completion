# -*- coding: utf-8 -*-
"""Jev 名称复核 / 长节拆分：小 state、分批、422 缩批重试与可见诊断。

真机（2026-12-05 23:12:45–23:12:58，backend.log 连续 23 条 HTTP 422）的根因：
名称复核把 `base`（tidy_prompt.render 渲染出的完整整理提示词，含全部候选正文，
真机约 12 万字符）当作 decision provider 的 state 发给上游。同一次重建里
core.tidy_payload 的小 state 调用（payload_bytes≈35KB）成功，只有名称复核的大
state 每批都 422；上游请求体校验对 state 的「类型」并不限定字符串（实测
state=null 才 422，字符串/对象均放行），所以根因是 state 体积超上游上限，
不是「字符串不是对象」。

修法：state 一律传 None（provider 规则化为 {}，协议合法），名称只进 questions；
遇到 422/超限类错误按 8→4→2 缩批重试（直接复用 tidy_payload.send_batches 的
现成二分逻辑），只有缩到最小批仍失败才计数并跳过，绝不阻塞落库。
"""
from __future__ import annotations

from . import tidy as T
from . import tidy_payload as TP

NAME_BATCH = 8  # 每批名称数（与旧实现一致；缩批重试由 tidy_payload 负责）


def _num(config, dotted: str, default, cast):
    """读配置数值；与 core.tidy_blueprint._num 同口径（放这里避免循环导入）。"""
    from .constants import get_cfg
    try:
        return cast(get_cfg(config, dotted, default))
    except (TypeError, ValueError):
        return default


def _probability(answer) -> float:
    try:
        return float(getattr(answer, "probability", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def _boolean_questions(names, kind: str) -> dict:
    """名称复核题：题目只带名称与判定口径，不携带候选正文。"""
    from astrbot.core.provider.entities import DecisionBooleanQuestion
    return {"q%d" % seq: DecisionBooleanQuestion(
        instructions="候选%s名「%s」是否适合作为整理后的%s名称（概括内容、不是素材文件名）？"
                     % (kind, name, kind),
        criteria={"true": "适合", "false": "不适合"}) for seq, name in enumerate(names)}


def _split_questions(nodes) -> dict:
    """拆节判定题：true=条目过多应拆分（与 >=0.5 才拆的取用口径一致）。"""
    from astrbot.core.provider.entities import DecisionBooleanQuestion
    return {"q%d" % seq: DecisionBooleanQuestion(
        instructions="整理后的节「%s」条目过多，是否应拆成多个节？" % node["label"],
        criteria={"true": "需要拆分", "false": "不需要拆分"}) for seq, node in enumerate(nodes)}


def _answers(sent, handler) -> None:
    """遍历成功批次，把 (序号, 名称, 答案) 交给 handler；失败批不产生答案。"""
    for item in sent.get("results") or []:
        answers = item.get("answers")
        for seq, name in enumerate(item.get("chunk") or []):
            answer = answers.get("q%d" % seq) if isinstance(answers, dict) else None
            handler(name, _probability(answer))


def _count_failed(sent, diag, prefix: str) -> None:
    """失败计数：只有缩到最小批仍失败的名称（chunk_size 之和）才计入。"""
    failed = sum(int(detail.get("chunk_size") or 0) for detail in sent.get("details") or [])
    diag[prefix + "_failed"] = diag.get(prefix + "_failed", 0) + failed


async def review_names(service, names, kind, timeout, diag) -> list:
    """复核章/节名：≤8 名/批、state=None、422 缩批重试；返回被否决名称列表。"""
    unique = list(dict.fromkeys(names))
    diag["name_review_questions"] = len(unique)
    diag.setdefault("name_review_attempts", 0)
    diag.setdefault("name_review_failed", 0)
    if service is None or not unique:
        return []
    sent = await TP.send_batches(
        service, T._batch(unique, NAME_BATCH), None, timeout,
        question_factory=lambda part: _boolean_questions(part, kind))
    diag["name_review_attempts"] += int(sent.get("attempts") or 0)
    _count_failed(sent, diag, "name_review")
    rejected = []
    _answers(sent, lambda name, probability: rejected.append(name) if probability < 0.5 else None)
    return rejected


def _split_chosen(sent) -> set:
    chosen = set()
    _answers(sent, lambda node, probability: chosen.add(id(node["section"]))
             if probability >= 0.5 else None)
    return chosen


def _split_sections(tree, chosen, size, diag) -> None:
    """把被判定需拆的节按固定块大小拆成新节；未判定需拆的原样保留、顺序不变。"""
    if not chosen:
        return
    for chapter in tree:
        rebuilt = []
        for sec in chapter["sections"]:
            if id(sec) not in chosen:
                rebuilt.append(sec)
                continue
            parts = [sec["entry_ids"][i:i + size] for i in range(0, len(sec["entry_ids"]), size)]
            for index, part in enumerate(parts):
                rebuilt.append({
                    "title": "%s（%d）" % (sec["title"], index + 1) if len(parts) > 1
                    else sec["title"], "entry_ids": part,
                    "triggers": list(sec.get("triggers") or []),
                    "entry_triggers": {eid: (sec.get("entry_triggers") or {}).get(eid, [])
                                       for eid in part}})
            diag["splits"] = diag.get("splits", 0) + len(parts) - 1
        chapter["sections"] = rebuilt


async def split_long(service, tree, config, timeout, diag) -> None:
    """Jev 判定「每节条目是否过多需拆」；需要时按固定块大小拆成新节（失败不阻塞）。"""
    limit = max(5, _num(config, "tidy.section_max_entries", 40, int))
    size = max(5, _num(config, "tidy.section_split_entries", 30, int))
    diag.setdefault("splits", 0)
    diag.setdefault("split_review_attempts", 0)
    diag.setdefault("split_review_failed", 0)
    diag.setdefault("split_review_questions", 0)
    nodes = []
    for chapter in tree:
        for sec in chapter["sections"]:
            if len(sec["entry_ids"]) > limit:
                nodes.append({"chapter": chapter, "section": sec,
                              "label": "%s（%s）" % (chapter["title"], sec["title"])})
    diag["split_review_questions"] = len(nodes)
    if service is None or not nodes:
        return
    sent = await TP.send_batches(service, T._batch(nodes, NAME_BATCH), None, timeout,
                                 question_factory=_split_questions)
    diag["split_review_attempts"] += int(sent.get("attempts") or 0)
    _count_failed(sent, diag, "split_review")
    _split_sections(tree, _split_chosen(sent), size, diag)
