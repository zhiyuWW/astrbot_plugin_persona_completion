# -*- coding: utf-8 -*-
"""noul 是/否题方案（第一步「选种类」/第二步「选条目」共用），失败整体回退 choice。

真机取证（2026-12-08）：宿主 System One 端点按 float32 出概率，choice 题的概率和实测为
0.9999999701976776 / 1.0000000596046448；宿主 choice 校验用 math.isclose(sum, 1.0)
（rel_tol=1e-9）恒为 False ⇒ choice 题 100% 被判非法，裁决永远落进启发式。noul 分支
（非 choice/score 问题类型）只校验单值概率 ∈ [0,1]，既无求和约束、也无「≥2 选项」限制。

做法：已授权且启用的种类每个一问「是否适合」，criteria 固定 {"true","false"}，同一 ask
请求批量提交（**不增加 LLM 请求次数**），按概率取 top-k 并过最小概率阈值。阈值沿用
judge.overall_threshold（默认 0.5，原本就是第一步种类概率下限，语义一致）；top-k 固定
NOUL_TOP_K=2（judge.max_entries 默认 2，取更多种类只会稀释第二步分批与注入预算）。

回退（fail-closed）：宿主实体层无 noul 题类、调用方不是宿主 DecisionService/DecisionProvider
（测试桩/自定义对象）、或 ask 抛错、或答案缺概率 ⇒ 调用方整体退回原 choice 路径。
"""
from __future__ import annotations

import json

from .cot_mech import clip

TYPE_STEP = ("当前对话里，下面哪一个情景种类的条目最适合作为本轮回复的表达参考？"
             "请按贴合程度给出各选项的概率分布（只选一个）。")
NOUL_TOP_K = 2
#: 类型回退的最低第一步概率：低于它说明第一步已判定该种类不适配，回退不应绕过概率下限。
FALLBACK_MIN_PROBABILITY = 0.15
NOUL_STEP_CHARS = 200
MAX_PAYLOAD_BYTES = 1024 * 1024  # 宿主单次 ask 请求体上限（与 choice 路径同口径）
NOUL_INSTRUCTIONS = "当前对话里，种类「%s」是否适合作为本轮回复的表达参考？"
NOUL_TRUE = "该种类切合当前情景，可作为本轮回复的表达参考。"
NOUL_FALSE = "该种类不切合当前情景，本轮不做参考。"


def choice_question(instructions, criteria):
    """宿主 choice 题对象（仅为让 core/judge_choice 少一处宿主 import）。"""
    from astrbot.core.provider.entities import DecisionChoiceQuestion
    return DecisionChoiceQuestion(instructions=instructions, criteria=criteria)


def choice_answer(answer) -> tuple:
    """解析 choice 答案：返回 (choice, {option_id: prob})；结构不合法返回 ("", {})。"""
    if answer is None:
        return "", {}
    if isinstance(answer, dict):
        choice, probabilities = answer.get("choice"), answer.get("probabilities") or {}
        single = answer.get("probability")
    else:
        choice = getattr(answer, "choice", None)
        probabilities = getattr(answer, "probabilities", None) or {}
        single = getattr(answer, "probability", None)
    probs = {}
    for key, value in dict(probabilities or {}).items():
        try:
            probs[str(key)] = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            continue
    if not probs and isinstance(single, (int, float)) and choice:
        probs[str(choice)] = max(0.0, min(1.0, float(single)))
    return str(choice or ""), probs


def _noul_class():
    """返回宿主的 noul 题类；老宿主/无宿主时返回 None（调用方回退 choice）。"""
    try:
        from astrbot.core.provider.entities import DecisionBooleanQuestion
        return DecisionBooleanQuestion
    except Exception:  # noqa: BLE001 - 老版本实体层可能没有该类
        pass
    try:  # 更老宿主：非 choice/score 的基类 DecisionQuestion 走 noul 分支
        from astrbot.core.provider.entities import DecisionQuestion
        return DecisionQuestion if isinstance(DecisionQuestion, type) else None
    except Exception:  # noqa: BLE001 - 实体层不可用
        return None


def supports_noul(provider) -> bool:
    """noul 通道资格：宿主有 noul 题类，且调用方是宿主 DecisionService/DecisionProvider。

    测试桩与第三方自定义对象一律走 choice 旧路径，既有调用方行为不变。
    """
    if _noul_class() is None:
        return False
    try:
        from astrbot.core.provider.decision import DecisionService
        from astrbot.core.provider.provider import DecisionProvider
    except Exception:  # noqa: BLE001 - 老宿主没有统一 decision 门面
        return False
    try:
        return isinstance(provider, (DecisionService, DecisionProvider))
    except Exception:  # noqa: BLE001 - 鸭子类型对象按不支持处理
        return False


def noul_question(desc, *, template=NOUL_INSTRUCTIONS, true_text=NOUL_TRUE,
                  false_text=NOUL_FALSE):
    """单个候选的 noul 是/否题；题面只带描述，不含条目正文。"""
    cls = _noul_class()
    if cls is None:
        raise RuntimeError("宿主实体层没有 noul 布尔题类型")
    instructions = template % clip(str(desc or ""), NOUL_STEP_CHARS)
    return cls(instructions=instructions, criteria={"true": true_text, "false": false_text})


def build_noul_questions(options, *, head_prefix="type", template=NOUL_INSTRUCTIONS,
                         true_text=NOUL_TRUE, false_text=NOUL_FALSE) -> tuple:
    """每个候选一题；返回 ({head: 题}, {head: 候选 id})，head = <prefix>_<序号>。"""
    questions, heads = {}, {}
    for index, (option_id, desc) in enumerate(options):
        head = "%s_%d" % (head_prefix, index)
        questions[head] = noul_question(desc, template=template, true_text=true_text,
                                        false_text=false_text)
        heads[head] = str(option_id)
    return questions, heads


def _bool_probability(answer):
    """从 noul 答案取概率；宿主 DecisionBooleanAnswer 与 dict 两种形态都认。"""
    if answer is None:
        return None
    if isinstance(answer, dict):
        raw = answer.get("noul", answer.get("probability"))
    else:
        raw = getattr(answer, "probability", None)
    try:
        return max(0.0, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return None


def parse_noul_answers(answers, heads) -> dict:
    """解析各题概率；返回 {type_id: prob}，一条可用概率都没有时返回 {}。"""
    out = {}
    for head, type_id in (heads or {}).items():
        probability = _bool_probability((answers or {}).get(head))
        if probability is None:
            continue
        out[str(type_id)] = max(out.get(str(type_id), 0.0), probability)
    return out


def pick_types(probabilities, threshold, top_k=NOUL_TOP_K) -> list:
    """按概率降序取 top-k，只保留 ≥ threshold 的种类；保序去重。"""
    ranked = sorted(((str(type_id), float(prob)) for type_id, prob in (probabilities or {}).items()),
                    key=lambda item: (-item[1], item[0]))
    picks, seen = [], set()
    for type_id, probability in ranked:
        if probability < threshold or type_id in seen:
            continue
        seen.add(type_id)
        picks.append((type_id, probability))
        if len(picks) >= max(1, int(top_k)):
            break
    return picks


def ordered_type_ids(picks, step1) -> list:
    """种类回退顺序：第一步 picks 在前，其余种类按第一步概率降序（无概率的排最后）。"""
    ordered, seen = [], set()
    probabilities = step1.get("probabilities") or {}
    ranked = sorted(((str(type_id), float(prob)) for type_id, prob in probabilities.items()),
                    key=lambda item: (-item[1], item[0]))
    for type_id, _prob in list(picks or []) + ranked:
        type_id = str(type_id)
        if type_id and type_id not in seen:
            seen.add(type_id)
            ordered.append(type_id)
    return ordered


def _type_id_of(item) -> str:
    """候选种类 id：兼容 RecallCandidate 对象与 dict。"""
    if isinstance(item, dict):
        return str(item.get("type_id", "") or "")
    return str(getattr(item, "type_id", "") or "")


def fallback_pool(candidates, picks, step1) -> tuple:
    """所选种类无候选时按第一步分数取下一个有候选且概率 ≥ FALLBACK_MIN_PROBABILITY 的种类。

    返回 (pool, type_id)；全部候选种类的第一步概率都低于下限时返回空，调用方据此
    fail-closed（返回 no_grant:type_no_candidates，不绕过概率下限硬塞不适配类型）。
    """
    by_type = {}
    for item in candidates or []:
        by_type.setdefault(_type_id_of(item), []).append(item)
    probabilities = step1.get("probabilities") or {}
    for type_id in ordered_type_ids(picks, step1):
        try:
            likelihood = float(probabilities.get(type_id, 0.0) or 0.0)
        except (TypeError, ValueError):
            likelihood = 0.0
        if likelihood < FALLBACK_MIN_PROBABILITY:
            continue
        pool = by_type.get(type_id)
        if pool:
            return pool, type_id
    return [], ""


def noul_payload_bytes(questions, state) -> int:
    """估算 noul 请求体字节数（UTF-8），用于 step1 诊断。"""
    probe = {"state": state if state is not None else "", "questions": {}}
    for head, question in (questions or {}).items():
        probe["questions"][str(head)] = {
            "type": "noul",
            "instructions": str(getattr(question, "instructions", "") or ""),
            "criteria": dict(getattr(question, "criteria", None) or {}),
        }
    return len(json.dumps(probe, ensure_ascii=False).encode("utf-8"))


def fit_noul_payload(questions, heads, state) -> tuple:
    """noul 请求体 ≤1 MiB 守卫：超限从末尾裁题并同步删题头，返回 (题表, 题头表, 被裁 id)。"""
    dropped, keys = [], list(questions)
    while keys and noul_payload_bytes(questions, state) > MAX_PAYLOAD_BYTES:
        removed = keys.pop()
        dropped.append(str((heads or {}).get(removed, "")))
        questions = {key: value for key, value in questions.items() if key != removed}
        heads = {key: value for key, value in (heads or {}).items() if key != removed}
    return questions, heads, [entry_id for entry_id in dropped if entry_id]
