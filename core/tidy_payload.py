# -*- coding: utf-8 -*-
"""整理链路 decision 请求瘦身：state 只放规范+统计，候选按预算分批（v34，契约见 SPEC §6.4）。

修复点：语义整理每次请求都把全部候选正文拼进 prompt 并整份作为 state 发给 decision
provider（实测 tokens=117182、候选 400 ⇒ 上游 token 超限 HTTP 422）。本模块复用注入裁决
（core/judge_choice.py）的纪律：state 只含规范摘要 + 统计数字；候选只以
「id｜标题｜章｜节｜字数」短标识 + 每批参与比较的两条候选短摘要出现在问题里；
按 MAX_PAYLOAD_CHARS / MAX_PAYLOAD_BYTES 分批并做发车前体积校验，超限继续减批/裁题。
v36 再加 token 双预算（estimate_tokens/batch_tokens）：发送前按保守 token 估算分批，
单批 token 上限默认 6000（config: tidy.decision_max_tokens）；若上游仍回 422 类超限，
该批二分后重试（最多 MAX_SHRINK 次），缩到最小仍失败才降级——正常情况不再出现
「部分批次失败」。
"""
from __future__ import annotations

import asyncio
import json

MAX_QUESTIONS = 16          # 每批题数上限（与注入裁决同纪律）
MAX_PAYLOAD_CHARS = 24000   # 单批字符安全阈值（与 token 预算取更严者）
MAX_PAYLOAD_BYTES = 256 * 1024  # 单批请求体硬上限
PAIR_TEXT_CHARS = 160       # 每侧候选正文摘要上限：只带本批参与比较的少量正文
TITLE_CHARS = 40
_OVERHEAD = 120             # 单题 JSON/字段固定开销估算（字符）
_OVERHEAD_TOKENS = 8        # 单题 JSON/字段固定开销估算（token，保守取小）
DEFAULT_MAX_BATCH_TOKENS = 6000  # 单批 token 预算默认值：远低于上游编码后上限
MAX_SHRINK = 2              # 超限批最多二分重试次数（1 次=两半，2 次=四分之一）
_LIMIT_STATUS = ("400", "413", "422")  # 上游体积/编码超限类 HTTP 状态
_LIMIT_WORDS = ("422", "413", "too large", "token limit", "max_tokens",
                "context length", "maximum context", "exceed", "oversize")


def build_state(prompt_text, norms, types_text, chapters_text, stats_text,
                *, rows, pairs, size, threshold) -> str:
    """构造 state：只放规范摘要 + 统计数字，候选正文一律不进（v34 硬约束）。"""
    from . import tidy_prompt
    body = tidy_prompt.render(prompt_text or tidy_prompt.default_text(),
                              types=types_text, chapters=chapters_text, candidates="",
                              stats=stats_text, norms=norms or "")
    note = ("\n\n【本轮整理契约】本次只做「是否合并」布尔裁决，不生成任何文本。"
            "state 只含规范摘要与统计数字，候选正文绝不整份拼进 state；候选只以 "
            "id｜标题｜章｜节｜字数 的短标识、以及每批真正参与比较的两条候选短摘要"
            "（每侧 ≤%d 字）出现在问题里。候选 %d 条、候选对 %d 对、每批 ≤%d 题、"
            "合并阈值 %.2f。" % (PAIR_TEXT_CHARS, int(rows), int(pairs), int(size),
                                float(threshold)))
    return body + note


def _snippet(row, text_chars: int = PAIR_TEXT_CHARS) -> str:
    return " ".join(str(row.get("text") or "").split())[:max(0, int(text_chars))]


def candidate_digest(row) -> str:
    """候选短标识：id｜标题｜章｜节｜字数（不含正文）。"""
    title = " ".join(str(row.get("title") or "").split())[:TITLE_CHARS] or "无"
    return "id=%s｜标题=%s｜章=%s｜节=%s｜%d字" % (
        row.get("entry_id", ""), title, row.get("chapter_id", ""),
        row.get("section_id", "") or "无", len(str(row.get("text") or "")))


def pair_instructions(pair) -> str:
    """一对候选的判定问题：短标识 + 两侧各一小段正文摘要（合并判定的必要正文信息）。"""
    left, right = pair["left"], pair["right"]
    return ("条目A（%s；摘要：%s）\n条目B（%s；摘要：%s）\n"
            "两者是否主题相同、内容高度重复，应当合并为同一个条目？"
            % (candidate_digest(left), _snippet(left),
               candidate_digest(right), _snippet(right)))


def questions_for(chunk) -> dict:
    """把一批候选对渲染成 question -> instructions（state 由调用方统一给，不含正文）。"""
    return {"q%d" % seq: pair_instructions(pair) for seq, pair in enumerate(chunk)}


def payload_chars(state, chunk) -> int:
    """估算一批请求的字符体量（state + 各题 instructions + JSON 固开销）。"""
    return len(str(state or "")) + sum(len(pair_instructions(pair)) + _OVERHEAD
                                       for pair in chunk)


def serialize_payload(questions, state) -> str:
    """按 provider 布尔题口径重建请求体（体积守卫与测试断言用）。"""
    probe = {"state": state if state is not None else "", "questions": {}}
    for head, instructions in (questions or {}).items():
        probe["questions"][str(head)] = {"type": "boolean",
                                         "instructions": str(instructions or "")}
    return json.dumps(probe, ensure_ascii=False)


def payload_bytes(questions, state) -> int:
    """估算 JSON 请求体字节数（UTF-8）。"""
    return len(serialize_payload(questions, state).encode("utf-8"))


def estimate_tokens(text) -> int:
    """保守估算 token：非 ASCII（中文/全角等）每字≈1 token，ASCII 每 4 字符≈1 token 向上取整。

    刻意高估：上游先把文本编码成 token 再比对上限，估高只会多分批（更慢），
    估低会直接撞 422（本模块要消灭的失败模式）。
    """
    body = str(text or "")
    wide = sum(1 for char in body if ord(char) > 127)
    narrow = len(body) - wide
    return wide + (narrow + 3) // 4


def question_tokens(chunk) -> int:
    """一批「问题」的估算 token（每题 instructions + 固定开销），不含 state。"""
    return sum(estimate_tokens(pair_instructions(pair)) + _OVERHEAD_TOKENS
               for pair in chunk)


def batch_tokens(state, chunk) -> int:
    """估算一批完整请求的 token 体量：state 固定开销 + 该批问题。"""
    return estimate_tokens(state) + question_tokens(chunk)


def _token_cap(max_tokens) -> int:
    """单批 token 上限：配置值非法时回落默认；下限 500 防止过小配置把批切成空转。"""
    try:
        cap = int(max_tokens or DEFAULT_MAX_BATCH_TOKENS)
    except (TypeError, ValueError):
        cap = DEFAULT_MAX_BATCH_TOKENS
    return max(500, cap)


def plan_batches(state, pairs, size, max_tokens=None) -> list:
    """双预算分批：每批 ≤size 题、≤MAX_PAYLOAD_CHARS 字符、问题估算 ≤token 上限。

    批上限取 min(题数上限, token 上限)；token 只累计**问题正文**（state 是每批固定
    开销，由 build_state 瘦身契约与字符/字节守卫约束，不占问题预算）。字符阈值是
    第二道发车前守卫，state 再大也不会把问题预算挤成 1 题/批。
    """
    size = max(1, min(MAX_QUESTIONS, int(size or 1)))
    cap = _token_cap(max_tokens)
    batches, current = [], []
    for pair in pairs:
        trial = current + [pair]
        over = (len(trial) > size
                or payload_chars(state, trial) > MAX_PAYLOAD_CHARS
                or question_tokens(trial) > cap)
        if current and over:
            batches.append(current)
            current = [pair]
        else:
            current = trial
    if current:
        batches.append(current)
    return batches


def fit_payload(questions, state) -> tuple:
    """请求体 ≤MAX_PAYLOAD_BYTES 守卫：超限从末尾题裁掉并返回被裁题号。"""
    dropped, keys = [], list(questions)
    while keys and payload_bytes(questions, state) > MAX_PAYLOAD_BYTES:
        removed = keys.pop()
        dropped.append(removed)
        questions = {key: value for key, value in questions.items() if key != removed}
    return questions, dropped


def _exc_detail(batch: int, exc: Exception, chunk_size: int = 0) -> dict:
    """异常详情：类型/消息/HTTP 状态码/响应体前 200 字符（有则取，不伪造）。"""
    message = str(exc) or ""
    status = getattr(exc, "status_code", "") or ""
    body = getattr(exc, "body_head", "") or ""
    response = getattr(exc, "response", None)
    if not body and response is not None:
        try:
            body = str(getattr(response, "text", "") or "")[:200]
        except Exception:  # noqa: BLE001 - 响应体读不到不影响诊断
            body = ""
    return {"batch": batch, "error_type": type(exc).__name__, "message": message[:300],
            "status_code": str(status)[:20], "body_head": str(body)[:200],
            "chunk_size": int(chunk_size)}


def merge_op(pair, probability: float) -> dict:
    """合并 op：保留较长正文，同时携带被删条目全文，供预览审计与回滚还原。"""
    left, right = pair["left"], pair["right"]
    keep, drop = (left, right) if len(left["text"]) >= len(right["text"]) else (right, left)
    return {"kind": "merge", "entry_ids": [keep["entry_id"], drop["entry_id"]],
            "text": keep["text"], "keep_title": keep["title"],
            "drop_entries": [{"entry_id": drop["entry_id"], "title": drop["title"],
                              "text": drop["text"]}],
            "drop_chars": len(drop["text"]),
            "rationale": "%s 与 %s 高度重复（相似度 %.2f，provider 判定 p=%.2f）："
            "保留较长正文，删除另一条（可回滚）" % (
                keep["entry_id"], drop["entry_id"], pair["score"], probability)}


def _advance(on_batch, done, total, questions=None) -> None:
    if on_batch is None:
        return
    try:
        on_batch(done, total, questions)
    except Exception:  # noqa: BLE001 - 进度回调失败不影响裁决
        pass


def _is_limit_error(exc: Exception) -> bool:
    """判断是否「上游体积/token 超限」类错误（可缩批重试），超时/鉴权等不算。"""
    if isinstance(exc, asyncio.TimeoutError):
        return False
    status = str(getattr(exc, "status_code", "") or "")[:3]
    if status in _LIMIT_STATUS:
        return True
    message = str(exc or "").lower()
    return any(word in message for word in _LIMIT_WORDS)


async def _ask_once(decision_service, chunk, state, timeout, question_factory=None) -> tuple:
    """构造并发送一批布尔题；返回 (生效候选对, 题表, 答案, 被裁题号)。

    question_factory 可替换题型构造（名称复核/拆节复用同一套发送与缩批重试），
    缺省仍按候选对渲染，语义整理路径行为不变。
    """
    from astrbot.core.provider.entities import DecisionBooleanQuestion
    factory = question_factory or questions_for
    questions, dropped = fit_payload(factory(chunk), state)
    effective = chunk[:len(questions)]
    payload = {key: DecisionBooleanQuestion(
        instructions=value, criteria={"true": "应当合并", "false": "不应合并"})
        for key, value in questions.items()}
    call = decision_service.ask(payload, state)
    answers = await asyncio.wait_for(call, timeout) if timeout else await call
    return effective, questions, answers, dropped


async def _send_one(decision_service, chunk, state, timeout, depth, question_factory=None) -> tuple:
    """发一批；超限类错误则二分重试（最多 MAX_SHRINK 层）。

    返回 (成功结果, 失败详情, HTTP 尝试次数, 本次是否缩小过批次)。
    """
    try:
        effective, questions, answers, dropped = await _ask_once(
            decision_service, chunk, state, timeout, question_factory)
        return ([{"chunk": effective, "questions": questions, "answers": answers,
                  "dropped": dropped, "shrunk": depth > 0}], [], 1, depth > 0)
    except asyncio.TimeoutError:
        detail = {"batch": depth, "error_type": "TimeoutError",
                  "message": "decision provider 超时（>%ss）" % timeout,
                  "status_code": "", "body_head": "", "chunk_size": len(chunk)}
        return [], [detail], 1, depth > 0
    except Exception as exc:  # noqa: BLE001 - 单批失败按 fail-soft 处理
        if _is_limit_error(exc) and depth < MAX_SHRINK and len(chunk) > 1:
            half = (len(chunk) + 1) // 2
            results, failed, attempts = [], [], 1
            for part in (chunk[:half], chunk[half:]):
                found, bad, tries, _ = await _send_one(
                    decision_service, part, state, timeout, depth + 1, question_factory)
                results += found
                failed += bad
                attempts += tries
            if results or not failed:
                return results, failed, attempts, True
            first = dict(failed[0], chunk_size=len(chunk), attempts=attempts,
                         message="二分缩小重试 %d 次后仍失败：%s" % (
                             attempts - 1, str(failed[0].get("message") or "")[:200]))
            return [], [first], attempts, True
        return [], [_exc_detail(depth, exc, len(chunk))], 1, depth > 0


async def send_batches(decision_service, chunks, state, timeout, *, on_batch=None,
                    question_factory=None) -> dict:
    """逐批发送：正常一批一次成功；遇 422/超限先二分缩小重试，仍失败才记降级。"""
    results, errors, details = [], [], []
    degrade_code, attempts, shrunk = "", 0, False
    for index, chunk in enumerate(chunks):
        found, failed, tries, shrank = await _send_one(
            decision_service, chunk, state, timeout, 0, question_factory)
        attempts += tries
        shrunk = shrunk or shrank
        for item in found:
            item["batch"] = index
            results.append(item)
        for detail in failed:
            detail["batch"] = index
            details.append(detail)
            errors.append("%d:%s" % (index, detail["error_type"]))
            code = "timeout" if detail["error_type"] == "TimeoutError" else "error"
            degrade_code = degrade_code or code
        judged = len(chunk) if failed else sum(len(item["chunk"]) for item in found)
        _advance(on_batch, index + 1, len(chunks), judged)
    return {"results": results, "errors": errors, "details": details,
            "degrade_code": degrade_code, "attempts": attempts, "shrunk": shrunk}


async def verdicts(decision_service, pairs, state, size, threshold, timeout,
                   on_batch=None, max_tokens=None) -> tuple:
    """分批提问并汇总合并操作。

    返回 (ops, 未达阈值数, tokens, 错误批, 降级码, 异常详情, 统计)。
    单批缩到最小仍失败才记错误并跳过，绝不抛出（保持「降级但不阻塞」语义）。
    """
    ops, rejected, tokens, payload_cap = [], 0, 0, 0
    size = max(1, min(MAX_QUESTIONS, int(size or 1)))
    chunks = plan_batches(state, pairs, size, max_tokens)
    caps = [batch_tokens(state, chunk) for chunk in chunks]
    sent = await send_batches(decision_service, chunks, state, timeout, on_batch=on_batch)
    max_bytes = 0
    for item in sent["results"]:
        questions, effective = item["questions"], item["chunk"]
        payload_cap += len(item["dropped"])
        tokens += max(1, (len(str(state or "")) +
                          sum(len(value) for value in questions.values())) // 2)
        max_bytes = max(max_bytes, payload_bytes(questions, state))
        answers = item["answers"]
        for seq, pair in enumerate(effective):
            answer = answers.get("q%d" % seq) if isinstance(answers, dict) else None
            probability = float(getattr(answer, "probability", 0) or 0)
            if probability >= threshold:
                ops.append(merge_op(pair, probability))
            else:
                rejected += 1
    stats = {"batches": len(chunks), "questions": len(pairs), "payload_bytes": max_bytes,
             "payload_cap": payload_cap, "state_chars": len(str(state or "")),
             "batch_size": len(chunks[0]) if chunks else 0,
             "est_tokens": sum(caps), "max_batch_tokens": max(caps or [0]),
             "attempts": sent["attempts"], "shrunk": sent["shrunk"]}
    return (ops, rejected, tokens, sent["errors"], sent["degrade_code"], sent["details"],
            stats)
