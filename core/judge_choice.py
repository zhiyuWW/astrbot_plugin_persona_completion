# -*- coding: utf-8 -*-
"""两步裁决 + 预算装填（Jev DecisionProvider，契约见 SPEC §6.3）。

第一步选已授权种类、第二步选条目 entry_id，两步都优先走 noul 是/否题（规避宿主 choice
概率和校验，取证见 core/judge_type.py）：宿主不支持 noul/测试桩/ask 抛错时各自整体回退原
choice 题型——第一步见 `_step_one`，第二步见 core/judge_entry.py（每个候选一问、单请求批量
提交，不增加每轮请求次数）。第二步 choice 题仍受 ≤255 项/题、≤16 题/次、JSON≤1MiB 约束
（超限按章分批）；v73 起单候选批次照常发问（不再钉概率 1.0），装填前再按
「概率带 + 章节去重 + Gumbel 噪声」做相关性约束发散（core/selection.py，只改排序）；
payload 只含 id/标题/触发词/字数/章节名，绝不含正文；概率排序后按 injection.max_chars
贪心装填；机械 CoT 由 core.cot_mech 生成（本模块零 LLM 依赖）。
"""
from __future__ import annotations

import json
import logging
import time

from . import judge_entry, judge_type, selection
from .constants import get_cfg
from .cot_mech import block_shell, build_block, clip, entry_text, escape_absorb_tags, get
from .judge_catalog import build_catalog, type_allowed, type_options
from .models import JudgeDecision

try:
    from astrbot.api import logger
except Exception:  # 离线测试 / 非插件环境
    logger = logging.getLogger(__name__)

BUDGET_KEY = "injection.max_chars"
LEGACY_BUDGET_KEY = "judge.max_chars"
BUDGET_DEFAULT = 5000
BUDGET_MIN = 200
BUDGET_MAX = 20000
MAX_OPTIONS = 255
MAX_QUESTIONS = 16
MAX_PAYLOAD_BYTES = 1024 * 1024
STATE_TEXT_CHARS = 300
HER_STATE_CHARS = 120
RECENT_TURNS = 6
FORCED_TOP1_MIN_SCORE = 0.30  # forced_top1 最低分硬下限（v75：低分候选不再无条件强选）
FORCED_TOP1_FLOOR_RATIO = 0.6  # 与 entry_threshold 的比例下限
_ENTRY_STEP = ("当前对话里，下面哪一条情景候选最贴近语境的表达方式与细节？"
               "请按贴合程度给出各候选的概率分布（只选一条）。")

# ---------------------------------------------------------------- 配置口径
def budget_spec(config) -> tuple:
    """注入字符预算：(实际值, 来源)。优先 injection.max_chars，回落旧 judge.max_chars。

    AstrBot 会用 _conf_schema.json 默认值先补齐配置，所以「新键=默认 5000 且旧键被改成
    非默认值」按用户改过的旧值处理（迁移口径见 SPEC §6.3）。
    """
    new = get_cfg(config, BUDGET_KEY, None)
    legacy = get_cfg(config, LEGACY_BUDGET_KEY, None)
    source, raw = BUDGET_KEY, new
    if new is None or str(new).strip() == "":
        raw = legacy if legacy is not None else BUDGET_DEFAULT
        source = LEGACY_BUDGET_KEY if legacy is not None else "default"
    else:
        try:
            new_num = int(new)
        except (TypeError, ValueError):
            new_num = None
        try:
            legacy_num = int(legacy) if legacy is not None and str(legacy).strip() != "" else None
        except (TypeError, ValueError):
            legacy_num = None
        if new_num == BUDGET_DEFAULT and legacy_num not in (None, BUDGET_DEFAULT):
            raw, source = legacy_num, LEGACY_BUDGET_KEY + "(migrated)"
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value, source = BUDGET_DEFAULT, "default"
    return max(BUDGET_MIN, min(BUDGET_MAX, value)), source

def budget_chars(config) -> int:
    """只取预算值（供流水线/测试使用）。"""
    return budget_spec(config)[0]

# ---------------------------------------------------------------- 状态
def build_state(ctx: dict) -> dict:
    """第一步/第二步共用 state：窗口 + 本轮原话 + 近轮 + 规范短句（无条目正文）。"""
    window = ctx.get("window")
    if not isinstance(window, dict):
        window = {"umo": getattr(window, "umo", "")}
    window_info = {key: str(window.get(key, "") or "")
                   for key in ("umo", "kind", "persona_id", "label", "nick")}
    turns = []
    for item in list(ctx.get("recent") or ctx.get("history") or [])[-RECENT_TURNS:]:
        text = " ".join(str(item if isinstance(item, str) else item or "").split())
        if text:
            turns.append(text[:STATE_TEXT_CHARS])
    return {"window": window_info,
            "user_message": str(ctx.get("user_text") or ctx.get("query") or "")[:STATE_TEXT_CHARS],
            "recent_turns": turns,
            "norm": "候选只提供 id/标题/触发词/字数/章节名；不要要求或复述条目正文。",
            "scene": str(ctx.get("scene_state") or "")[:150],
            "her_state": str(ctx.get("her_state") or "")[:HER_STATE_CHARS]}

def serialize_payload(questions: dict, state) -> str:
    """按 provider choice 序列化口径重建请求体（字节上限守卫与测试断言用）。"""
    probe = {"state": state if state is not None else "", "questions": {}}
    for head, question in (questions or {}).items():
        criteria = getattr(question, "criteria", None) or {}
        probe["questions"][str(head)] = {
            "type": "choice",
            "instructions": str(getattr(question, "instructions", "") or ""),
            "choices": [{"value": str(key), "description": str(value)}
                        for key, value in criteria.items()],
        }
    return json.dumps(probe, ensure_ascii=False)

def payload_bytes(questions: dict, state) -> int:
    """估算 JSON 请求体字节数（UTF-8）。"""
    return len(serialize_payload(questions, state).encode("utf-8"))

# ---------------------------------------------------------------- 分批与问题
def plan_batches(candidates) -> tuple:
    """第二步分批：≤255 选项/题、≤16 题；超批数按章（召回分排序后）截断。"""
    chapters = {}
    for item in candidates:
        chapters.setdefault(str(get(item, "chapter_id", "")), []).append(item)
    groups = []
    for chapter_id, items in chapters.items():
        items = sorted(items, key=lambda c: -float(get(c, "score", 0.0) or 0.0))
        for index in range(0, len(items), MAX_OPTIONS):
            groups.append(items[index:index + MAX_OPTIONS])
    skipped = []
    if len(groups) > MAX_QUESTIONS:
        for group in groups[MAX_QUESTIONS:]:
            for item in group:
                skipped.append({"entry_id": str(get(item, "entry_id", "")),
                                "reason": "batch_cap",
                                "chapter_id": str(get(item, "chapter_id", ""))})
        groups = groups[:MAX_QUESTIONS]
    return groups, skipped

def build_questions(batches, candidates, lookup, ctx) -> tuple:
    """构造第二步 choice 问题；单候选批次宿主必判非法 ⇒ 不发问、直接采信。

    返回 (问题表, 直采 entry_id 列表)：直采条目由调用方以 single_candidate 记进 skipped。
    """
    questions, singles = {}, []
    for index, batch in enumerate(batches):
        if len(batch) < 2:
            singles.extend(str(get(candidate, "entry_id", "")) for candidate in batch)
            continue
        criteria = {}
        for candidate in batch:
            entry_id = str(get(candidate, "entry_id", ""))
            meta = judge_entry.entry_meta(entry_id, lookup, ctx)
            criteria[entry_id] = judge_entry.entry_label(meta, entry_id)
        questions["q%d" % index] = judge_type.choice_question(_ENTRY_STEP, criteria)
    return questions, singles

def fit_payload(questions: dict, state) -> tuple:
    """请求体 ≤1 MiB 守卫：超限从末尾题裁掉并记 payload_cap 跳过。"""
    dropped, keys = [], list(questions)
    while keys and payload_bytes(questions, state) > MAX_PAYLOAD_BYTES:
        removed = keys.pop()
        dropped.append(removed)
        questions = {key: value for key, value in questions.items() if key != removed}
    return questions, dropped

def _collect_probabilities(answers, questions, pool, ctx) -> list:
    """摊平各批 choice 概率；缺答案的候选按召回分×0.4 折算（低概率可被阈值过滤）。"""
    probs = {}
    for head, _question in (questions or {}).items():
        _choice, distribution = judge_type.choice_answer((answers or {}).get(head))
        for option_id, probability in distribution.items():
            probs[option_id] = max(probs.get(option_id, 0.0), probability)
    ranked = []
    for candidate in pool:
        entry_id = str(get(candidate, "entry_id", ""))
        if entry_id in probs:
            ranked.append((entry_id, probs[entry_id]))
        else:
            score = max(0.0, min(1.0, float(get(candidate, "score", 0.0) or 0.0)))
            ranked.append((entry_id, score * 0.4))
    return ranked

async def _entry_ranks(decision, ask, groups, pool, lookup, ctx, state, step2, counts) -> tuple:
    """第二步排序：优先 noul（单请求覆盖全池），失败整体回退 choice。

    返回 (排序结果, 直采 id, 截断 id, 载荷裁掉 id, 请求体字节)；排序口径与原 choice 一致。
    """
    if judge_type.supports_noul(decision):
        try:
            return await judge_entry.noul_entry_step(
                ask, groups, pool,
                lambda item: judge_entry.entry_label(
                    judge_entry.entry_meta(str(get(item, "entry_id", "")), lookup, ctx),
                    str(get(item, "entry_id", ""))),
                state, step2, counts)
        except Exception as exc:  # noqa: BLE001 - 回退 choice 前只记原因，不吞成静默降级
            logger.warning("[persona_completion] noul 条目选择失败，回退 choice：%s", exc)
            step2.update(mode="choice", heads=0, noul_fallback=type(exc).__name__)
    questions, single_ids = build_questions(groups, pool, lookup, ctx)
    questions, payload_skips = fit_payload(questions, state)
    answers = await ask(questions, state) if questions else {}
    counts["asks"] += 1 if questions else 0
    ranked = _collect_probabilities(answers, questions, pool, ctx)
    # v73：单候选批次不再钉 1.0 —— 未发问的候选统一按「召回分×0.4」先验，可被阈值过滤
    ranked.sort(key=lambda item: (-item[1], item[0]))
    step2["heads"] = len(questions)
    return ranked, single_ids, [], payload_skips, payload_bytes(questions, state)


def fill_by_budget(ranked, candidates, lookup, ctx, config, budget) -> tuple:
    """按概率贪心装填；硬约束：种类命中后能装填就至少注入 1 条。"""
    threshold = float(get_cfg(config, "judge.entry_threshold", 0.45))
    max_entries = max(1, int(get_cfg(config, "judge.max_entries", 3) or 3))
    skipped, chosen = [], []
    for entry_id, probability in ranked:
        if len(chosen) >= max_entries:
            skipped.append({"entry_id": entry_id, "reason": "max_entries",
                            "probability": round(probability, 4)})
            continue
        if probability < threshold:
            skipped.append({"entry_id": entry_id, "reason": "low_probability",
                            "probability": round(probability, 4)})
            continue
        trial = chosen + [entry_id]
        injected, _block, _diag = build_block(trial, candidates, lookup, ctx, config, budget)
        if entry_id in injected:
            chosen = trial
        else:
            skipped.append({"entry_id": entry_id, "reason": "over_budget",
                            "probability": round(probability, 4)})
    if not chosen:
        floor = max(FORCED_TOP1_MIN_SCORE, threshold * FORCED_TOP1_FLOOR_RATIO)
        top_id, top_probability = ranked[0] if ranked else ("", 0.0)
        if float(top_probability) < floor:  # v75：最高分不过下限 ⇒ 本轮不注入（拒绝噪声强选）
            skipped.append({"entry_id": top_id, "reason": "forced_top1_floor",
                            "probability": round(float(top_probability), 4),
                            "floor": round(floor, 4)})
            return chosen, skipped
        for entry_id, probability in ranked:
            injected, _block, _diag = build_block([entry_id], candidates, lookup, ctx, config, budget)
            if entry_id in injected:
                chosen = [entry_id]
                skipped = [item for item in skipped if item["entry_id"] != entry_id]
                skipped.append({"entry_id": entry_id, "reason": "forced_top1",
                                "probability": round(probability, 4)})
                break
    return chosen, skipped

_DIAG_KEYS = ("mode", "type_id", "type_ids", "step1", "step2", "type_fallback", "skipped", "batches", "questions",
              "payload_bytes", "budget_chars", "budget_source", "duration_ms",
              "fill_ms", "injected_chars", "ask_calls")

def _result(**kwargs) -> JudgeDecision:
    diagnostics = {key: kwargs.pop(key) for key in _DIAG_KEYS if key in kwargs}
    data = dict(should_inject=False, selected=[], confidences={}, overall=0.0,
                reason="", degraded=False, provider="choice", diagnostics=diagnostics)
    data.update(kwargs)
    return JudgeDecision(**data)

def _no_grant(reason, *, type_id="", step1=None, budget=0, source="", duration=0,
              mode="choice"):
    return _result(reason=reason, mode=str(mode), type_id=str(type_id),
                   step1=dict(step1 or {}), budget_chars=int(budget),
                   budget_source=str(source), duration_ms=int(duration))

# ---------------------------------------------------------------- 第一步（种类）
async def _choice_step(ask, options, state, threshold, step1) -> tuple:
    """原 choice 种类选择（老宿主 / 测试桩 / noul 回退）；返回 (picks, reason, ask_calls)。"""
    questions = {"type_choice": judge_type.choice_question(judge_type.TYPE_STEP, dict(options))}
    step1["payload_bytes"] = payload_bytes(questions, state)
    answers = await ask(questions, state)
    choice, probs = judge_type.choice_answer((answers or {}).get("type_choice"))
    step1["chosen"] = str(choice or "")
    step1["probability"] = round(float(probs.get(choice, 0.0)), 4)
    step1["probabilities"] = {key: round(float(prob), 4) for key, prob in sorted(probs.items())}
    if choice not in {option_id for option_id, _desc in options}:
        return [], "no_grant:choice_not_allowed", 1
    if probs.get(choice, 0.0) < threshold:
        return [], "no_grant:low_probability", 1
    return [(choice, float(probs.get(choice, 0.0)))], "", 1

async def _try_noul(decision, ask, options, state, threshold, step1) -> tuple:
    """尝试 noul 种类选择；返回 (picks, reason, ask_calls, ok)，ok=False 时回退 choice。"""
    if not judge_type.supports_noul(decision):
        return [], "", 0, False
    try:
        questions, heads = judge_type.build_noul_questions(options)
        step1["payload_bytes"] = judge_type.noul_payload_bytes(questions, state)
        answers = await ask(questions, state)
        probabilities = judge_type.parse_noul_answers(answers, heads)
        if not probabilities:  # 宿主契约保证有答案；拿不到概率按 noul 不可用回退
            raise ValueError("noul 答案缺少概率")
        step1["probabilities"] = {key: round(float(prob), 4)
                                  for key, prob in sorted(probabilities.items())}
        picks = judge_type.pick_types(probabilities, threshold)
        if not picks:
            return [], "no_grant:low_probability", 1, True
        return picks, "", 1, True
    except Exception as exc:  # noqa: BLE001 - 回退 choice 前只记原因，不吞成静默降级
        logger.warning("[persona_completion] noul 种类选择失败，回退 choice：%s", exc)
        step1["noul_fallback"] = type(exc).__name__
        return [], "", 1, False

async def _step_one(decision, ask, options, state, threshold, step1, budget, source, started):
    """第一步：单种类免问 → noul（失败整体回退 choice）；返回 (picks, 失败结果, ask 次数)。"""
    ask_calls = 0
    if len(options) == 1:
        picks = [(options[0][0], 1.0)]
        step1.update(mode="single_type", chosen=picks[0][0], probability=1.0, skipped=True)
        return picks, None, ask_calls
    picks, reason, used, ok = await _try_noul(
        decision, ask, options, state, threshold, step1)
    ask_calls += used
    if ok:
        step1["mode"] = "noul"
    else:
        picks, reason, used = await _choice_step(ask, options, state, threshold, step1)
        ask_calls += used
        step1["mode"] = "choice"
    if reason:
        duration = int((time.monotonic() - started) * 1000)
        return None, _no_grant(reason, type_id=step1.get("chosen") or "", step1=step1,
                               budget=budget, source=source, mode=step1["mode"],
                               duration=duration), ask_calls
    step1.update(chosen=picks[0][0], probability=round(float(picks[0][1]), 4))
    return picks, None, ask_calls

async def decide_two_step(decision, candidates, ctx, config, ask) -> JudgeDecision:
    """两步裁决：种类 → 条目 → 预算装填；provider 异常上抛，由 JudgeEngine 降级。"""
    started = time.monotonic()
    budget, source = budget_spec(config)
    allowed = [str(item) for item in (ctx.get("allowed_types") or [])]
    options = type_options(ctx.get("type_catalog") or [], allowed)
    threshold = float(get_cfg(config, "judge.overall_threshold", 0.5))
    step1 = {"options": len(options), "chosen": "", "probability": 0.0,
             "threshold": threshold, "skipped": False, "payload_bytes": 0, "mode": "choice"}
    if not options:
        return _no_grant("no_grant:无已授权且启用的种类", step1=step1, budget=budget,
                         source=source, duration=int((time.monotonic() - started) * 1000))
    state = build_state(ctx)
    picks, denied, ask_calls = await _step_one(
        decision, ask, options, state, threshold, step1, budget, source, started)
    if denied is not None:
        return denied
    chosen_types = [type_id for type_id, _prob in picks]
    chosen = chosen_types[0]
    allowed_set = set(chosen_types)
    pool = [item for item in candidates if str(get(item, "type_id", "")) in allowed_set]
    if not pool:  # v69：所选种类在召回池无候选 ⇒ 按第一步分数回退下一个有候选的种类
        pool, fallback_type = judge_type.fallback_pool(candidates, picks, step1)
        if not pool:
            return _no_grant("type_no_candidates：所选类型在召回池均无候选条目", type_id=chosen,
                             step1=step1, budget=budget, source=source, mode=step1["mode"],
                             duration=int((time.monotonic() - started) * 1000))
        step1["type_fallback"] = {"from": list(chosen_types), "to": fallback_type}
        chosen = fallback_type
    lookup = ctx.get("entry_lookup")
    groups, batch_skips = plan_batches(pool)
    step2, counts = {"mode": "choice", "heads": 0, "noul_fallback": ""}, {"asks": 0}
    ranked, single_ids, cap_ids, payload_skips, bytes_used = await _entry_ranks(
        decision, ask, groups, pool, lookup, ctx, state, step2, counts)
    ask_calls += counts["asks"]
    ranked = selection.diversify(ranked, pool, config)  # v73：相关性约束发散（只改排序）
    chosen_ids, fill_skips = fill_by_budget(ranked, pool, lookup, ctx, config, budget)
    skipped = list(batch_skips) + [{"entry_id": entry_id, "reason": "single_candidate"}
                                   for entry_id in single_ids] + list(fill_skips) + [
        {"entry_id": entry_id, "reason": "payload_cap"} for entry_id in payload_skips] + [
        {"entry_id": entry_id, "reason": "batch_cap"} for entry_id in cap_ids]
    _injected, block, block_diag = build_block(chosen_ids, pool, lookup, ctx, config, budget)
    duration = int((time.monotonic() - started) * 1000)
    reason = "%s: 种类 %s，%d 题，选中 %d 条" % (
        step1["mode"], "、".join(chosen_types), step2["heads"], len(chosen_ids))
    if step1.get("type_fallback"):
        reason += "，类型回退 %s→%s" % ("、".join(step1["type_fallback"]["from"]), chosen)
    if block_diag.get("truncated"):
        reason += "，预算截断 %d 条" % block_diag["truncated"]
    floor_skip = next((item for item in fill_skips if item.get("reason") == "forced_top1_floor"), None)
    if floor_skip:
        reason += "，forced_top1_floor 拦截（最高概率 %.2f < 下限 %.2f），本轮不注入" % (
            float(floor_skip.get("probability") or 0.0), float(floor_skip.get("floor") or 0.0))
    question_count = step2["heads"] + (0 if step1["skipped"] else 1)
    return _result(
        should_inject=bool(chosen_ids), selected=list(chosen_ids),
        confidences={entry_id: round(prob, 4) for entry_id, prob in ranked},
        overall=float(step1["probability"]), reason=reason, degraded=False,
        provider="choice", mode=step1["mode"], type_id=chosen, type_ids=chosen_types,
        step1=step1, step2=step2, type_fallback=step1.get("type_fallback") or {}, skipped=skipped,
        batches=len(groups), questions=question_count,
        payload_bytes=bytes_used, budget_chars=budget, budget_source=source,
        duration_ms=duration, fill_ms=int(block_diag.get("ms", 0)),
        injected_chars=len(block), ask_calls=ask_calls)
