# -*- coding: utf-8 -*-
"""注入判定可见性：每次 LLM 请求的注入判定都留一条可判读记录（注入/不注入都要有原因码）。

- 仅内存环形缓冲（最近 50 条），不落库、不写用户正文、不跨窗口混记；
- INFO 一行日志（统一前缀 [persona_completion]），注入正文只给 id 前缀与字符数，不刷屏；
- 原因码：injected / no_grant / type_not_allowed / no_hit / judged_irrelevant /
  judge_disabled / window_not_allowed / grant_stale_name / timeout / error / skip。
"""
from __future__ import annotations

import logging
import time
from collections import deque

try:  # 宿主 logger 可用就用它，离线测试退回标准 logging
    from astrbot.api import logger as _logger
except Exception:  # noqa: BLE001 - 非插件环境
    _logger = logging.getLogger("astrbot.plugin.persona_completion")

CAPACITY = 50
_ID_PREFIX = 10
_EVENTS = deque(maxlen=CAPACITY)


def reset() -> None:
    """清空环形缓冲（测试与运行期诊断重置用）。"""
    _EVENTS.clear()


def recent(limit: int = CAPACITY) -> list:
    """最近的判定事件（按时间正序返回，最多 limit 条）。"""
    items = list(_EVENTS)
    return items[-max(0, int(limit or 0)):] if limit else []


def _reason_code(status, result, candidates, selected, allowed) -> str:
    reason = str(getattr(result, "reason", "") or "")
    if "stage_timeout:" in reason:  # v48：某阶段超预算后带中间结果降级（优先于向量降级）
        stage = reason.split("stage_timeout:", 1)[1].split("：", 1)[0].strip()
        return "stage_timeout:" + (stage or "unknown")
    if "vector_slow" in reason:  # v48：查询向量超上限后走关键词召回
        return "vector_slow"
    if "rerank_timeout" in reason:
        return "rerank_timeout"
    if status in ("timeout", "error"):
        return status
    if "empty_library" in reason:
        return "empty_library"
    if status == "skip":
        if "window_kind" in reason:
            return "window_not_allowed"
        if "judge_disabled" in reason:
            return "judge_disabled"
        if "grant_stale_name" in reason or "stale_grant" in reason:
            return "grant_stale_name"
        if "no_grant" in reason or "未配置注入对象" in reason or "已停用" in reason \
                or "模式为 off" in reason or "总开关关闭" in reason:
            return "no_grant"
        return "skip"
    if result.injected:
        return "injected"
    if not candidates:
        if "vector_cold" in reason:
            return "vector_cold"
        return "no_grant" if not allowed else "no_hit"
    if selected:
        return "type_not_allowed"
    return "judged_irrelevant"


def _prefixes(injected, limit=8) -> str:
    return ",".join(str(item)[:_ID_PREFIX] for item in list(injected or [])[:limit])


def record_decision(umo, candidates, result, status, allowed_types=None, cot_diag=None) -> dict:
    """记录一次注入判定：写环形缓冲 + INFO 一行；任何异常都不影响注入链路。"""
    allowed = [str(item) for item in (allowed_types or []) if str(item)]
    selected = list(getattr(getattr(result, "judge", None), "selected", None) or [])
    decision = getattr(result, "judge", None)
    diag = getattr(decision, "diagnostics", None) or {}
    overall = float(getattr(decision, "overall", 0.0) or 0.0)
    relevant = bool(getattr(decision, "should_inject", False))
    cot = cot_diag or {}
    event = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "window": str(umo or ""),
        "injected": bool(result.injected),
        "reason": _reason_code(status, result, candidates, selected, allowed),
        "types": len(allowed),
        "candidates": len(candidates or []),
        "entries": len(result.injected or []),
        "ids": _prefixes(result.injected),
        "chars": len(result.block or ""),
        "cot": bool(cot.get("formatted")),
        "cot_steps": int(cot.get("steps") or 0),
        "cot_ms": int(cot.get("ms") or 0),
        "relevant": relevant,
        "overall": round(overall, 3),
        "ms": int(getattr(result, "latency_ms", 0) or 0),
        "stages": str(getattr(result, "stages", "") or ""),
        "stage": str(getattr(result, "stage", "") or ""),
        "judge_mode": str(diag.get("mode") or ("heuristic" if relevant else "")),
        "type_id": str(diag.get("type_id") or ""),
        "budget": int(diag.get("budget_chars") or 0),
        "judge_ms": int(diag.get("duration_ms") or 0),
        "fill_ms": int(diag.get("fill_ms") or 0),
        "batches": int(diag.get("batches") or 0),
        "questions": int(diag.get("questions") or 0),
        "payload_bytes": int(diag.get("payload_bytes") or 0),
        "skipped": len(diag.get("skipped") or []),
    }
    _EVENTS.append(event)
    try:
        _logger.info("[persona_completion] inject=%d reason=%s umo=%s types=%d candidates=%d "
                     "relevant=%d overall=%.2f selected=%d injected=%d ids=%s chars=%d "
                     "cot=%d/%dms ms=%d stages=%s stage=%s", 1 if event["injected"] else 0, event["reason"],
                     event["window"], event["types"], event["candidates"], 1 if relevant else 0,
                     overall, len(selected), event["entries"], event["ids"] or "-",
                     event["chars"], event["cot_steps"], event["cot_ms"], event["ms"],
                     event["stages"] or "-", event["stage"] or "-")
    except Exception:  # noqa: BLE001 - 日志失败不影响注入
        pass
    return event
