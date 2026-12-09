# -*- coding: utf-8 -*-
"""蓝图单批发送：某批超时后对半拆分重试（与决策通道 422 二分缩半同风格）。

真机故障背景：11 批中第 7 批超过单批超时上限，旧实现直接整批丢弃 40 条候选。
现在某批超时先对半拆成两批重试，仍超时再拆一层（40→20+20→10+10，最多 MAX_DEPTH 层）；
只有最终仍超时的半批计为丢失，成功半批照常参与蓝图合并，其余批不受影响。
本模块不抛异常（保持「降级但不阻塞」语义），统计交回调用方写入诊断与日志。
"""
from __future__ import annotations

import asyncio

MAX_DEPTH = 2  # 40 → 20+20 → 10+10；超过两层只丢仍超时的半批，避免无限二分


def _empty() -> dict:
    """一次发送的累计器：成功结果、超时次数、重试次数、恢复/丢失候选数、错误类型。"""
    return {"results": [], "timeouts": 0, "retried": 0, "recovered": 0,
            "lost": 0, "errors": []}


def _merge(left: dict, right: dict) -> dict:
    """合并父子半批的累计器（list 拼接、计数相加）。"""
    for key in ("results", "errors"):
        left[key] = left[key] + right[key]
    for key in ("timeouts", "retried", "recovered", "lost"):
        left[key] += right[key]
    return left


async def _send_one(chunk, build, send, depth: int) -> dict:
    """发一批；超时对半拆分重试，最终仍超时的半批计入 lost（只丢那一半）。"""
    out = _empty()
    prompt = build(chunk)
    try:
        text = await send(prompt)
    except asyncio.TimeoutError:
        out["timeouts"] = 1
        if depth < MAX_DEPTH and len(chunk) > 1:
            out["retried"] = 1
            half = (len(chunk) + 1) // 2
            for part in (chunk[:half], chunk[half:]):
                out = _merge(out, await _send_one(part, build, send, depth + 1))
            return out
        out["lost"] = len(chunk)
        out["errors"] = ["timeout"]
        return out
    except Exception as exc:  # noqa: BLE001 - 非超时异常保持原语义：整批放弃不重试
        out["errors"] = [type(exc).__name__]
        return out
    out["results"] = [(chunk, prompt, text, depth)]
    if depth > 0:
        out["recovered"] = len(chunk)
    return out


def _advance(on_batch, done, total, size, candidates) -> None:
    """批开始回调；进度钩子失败不影响整理。"""
    if on_batch is None:
        return
    try:
        on_batch(done, total, size, candidates)
    except Exception:  # noqa: BLE001 - 进度回调失败不影响整理
        pass


async def send_batches(chunks, *, build, send, on_batch=None, total_candidates=0) -> dict:
    """逐批发送蓝图请求，返回成功结果与超时重试统计（绝不抛出）。

    build(chunk) -> 提示词；send(prompt) -> 模型文本（超时由调用方在 send 内施加）。
    """
    report = {"results": [], "errors": [], "timeout_batches": [],
              "retried": 0, "recovered": 0, "lost": 0, "degrade_code": ""}
    for index, chunk in enumerate(chunks):
        _advance(on_batch, index, len(chunks), len(chunk), total_candidates)
        part = await _send_one(chunk, build, send, 0)
        if part["timeouts"]:
            report["timeout_batches"].append(index)
        for key in ("retried", "recovered", "lost"):
            report[key] += part[key]
        report["results"].extend((index, seg, prompt, text, depth)
                                 for seg, prompt, text, depth in part["results"])
        report["errors"].extend("%d:%s" % (index, item) for item in part["errors"])
    kinds = [item.split(":", 1)[-1] for item in report["errors"]]
    report["degrade_code"] = ("llm_timeout" if "timeout" in kinds else
                              "llm_error" if kinds else "")
    return report


def degrade_reason(diag, timeout) -> str:
    """把超时批次与重试结果写成可读中文（数字均取自实测，不虚报「其余正常」）。"""
    code = str(diag.get("degrade_code") or "")
    if code != "llm_timeout":
        return "部分批次失败（%s），已按成功批次出蓝图" % code
    batches = int(diag.get("batches") or 0)
    marks = "、".join(str(int(item) + 1) for item in diag.get("timeout_batches") or []) or "?"
    retried = int(diag.get("retried") or 0)
    recovered = int(diag.get("recovered") or 0)
    lost = int(diag.get("lost") or 0)
    if lost:
        retry = "对半重试 %d 次后恢复 %d 条候选，仍有 %d 条候选未进入蓝图" % (
            retried, recovered, lost)
    else:
        retry = "对半重试 %d 次后全部候选已进入蓝图" % retried
    parts = ["第 %s/%d 批超时（%ds）" % (marks, batches, int(timeout)), retry]
    failed = {int(str(item).split(":")[0]) for item in diag.get("errors") or []
              if str(item).split(":")[0].isdigit()}
    normal = batches - len(set(int(i) for i in diag.get("timeout_batches") or []) | failed)
    if normal > 0:
        parts.append("其余 %d 批正常" % normal)
    return "，".join(parts)
