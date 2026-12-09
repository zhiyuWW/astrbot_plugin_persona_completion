# -*- coding: utf-8 -*-
"""注入预算与分阶段执行（v48）。

v48 真机定位：注入总预算 2.5s 原先只在外层 pipeline 设墙钟，内部阶段没有上限；
core/recall.py 的 `_maybe_rerank` 对宿主重排序 provider 无上限地 await，而该 provider
背后的 llama-server 会被驻留策略空闲卸载，首个请求要等冷启动（supervisor 日志实测
backend ready 2.24~2.67s），整个 recall 被外层墙钟砍掉，候选来不及回传，日志只剩
candidates=0 reason=timeout。

本模块把总预算切成 per-stage 上限，并保证：任一阶段超预算 -> 带着已有中间结果降级，
不再整体超时；同时产出 `stages=window:12,grant:3,recall:1480,judge:-,render:-` 的
分阶段毫秒数与卡点阶段，供 inject= 行判读。
"""
from __future__ import annotations

import asyncio
import time

from .constants import get_cfg

DEFAULT_QUERY_EMBED_SECONDS = 1.2  # 查询向量嵌入上限（所有分支共用）
STAGE_ORDER = ("window", "grant", "recall", "judge", "render")
STAGE_LABELS = {
    "window": "窗口信息读取",
    "grant": "授权与上下文解析",
    "recall": "召回",
    "judge": "裁决",
    "render": "渲染",
}
#: 未配置时的阶段上限（秒）；总预算更小时由 cap_for 按剩余墙钟进一步压低。
_DEFAULT_BOUNDS = {"window": 0.3, "recall": 1.6, "judge": 1.2, "render": 0.25}
_MIN_CAP = 0.01
#: v72：裁决优先分配时，召回至少要保住「等比例额度」的这个比例，否则说明总预算本身太小，
#: 退回各阶段等比例缩放（小总预算下不牺牲召回去抬裁决）。
RECALL_KEEP_SHARE = 0.5
# v69：总超时维持 2.5s，不靠抬总预算换 judge 时间，而是把 judge 预算做成**动态**：
# 实际上限 = min(judge 阶段上限, 剩余墙钟 − render 预留)；**剩余墙钟允许时下限 0.3s**、
# 上限 1.2s（配置键只作上限语义）。总预算过小、剩余墙钟不足 0.3s（或各阶段上限之和被
# 按比例压到 0.3 以下）时按剩余墙钟比例缩小，但绝不小于 _MIN_CAP，保证阶段不会被 0 预算跳过。
# 各阶段上限之和仍须 ≤ 总超时 × 0.9，否则按比例缩放并记 budget_clamped。
JUDGE_TIMEOUT_KEY = "injection.judge_timeout_seconds"
JUDGE_TIMEOUT_DEFAULT = 1.2
JUDGE_TIMEOUT_MIN = 0.3
JUDGE_TIMEOUT_MAX = 1.2
TOTAL_MARGIN = 0.9
_BOUND_EPS = 1e-9


def _stage_cap(stage: str, config) -> float:
    """阶段上限：judge 走独立键并钳制；其余沿用 injection.<stage>_timeout_seconds。"""
    if stage == "judge":
        raw = get_cfg(config, JUDGE_TIMEOUT_KEY, JUDGE_TIMEOUT_DEFAULT)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = JUDGE_TIMEOUT_DEFAULT
        return max(JUDGE_TIMEOUT_MIN, min(JUDGE_TIMEOUT_MAX, value))
    cap = float(get_cfg(config, "injection.%s_timeout_seconds" % stage, 0) or 0)
    return cap if cap > 0 else float(_DEFAULT_BOUNDS.get(stage, 0.0) or 0.0)


class StageBudget:
    """一次注入的墙钟预算：总账 + 各阶段上限 + 分阶段计时/卡点。"""

    def __init__(self, total: float, config=None):
        self.total = max(0.0, float(total or 0.0))
        self.deadline = time.monotonic() + self.total if self.total > 0 else None
        self.config = config
        self.timings = {}
        self.timeouts = []
        self.errors = []
        self.last_error = None
        self.bounds = {stage: _stage_cap(stage, config) for stage in STAGE_ORDER}
        # 自洽：各阶段上限之和不得超过总超时 × 0.9，超出按比例缩放并记 budget_clamped
        self.clamped = False
        self.diagnostics = {}
        total_bounds = sum(self.bounds.values())
        cap_total = self.total * TOTAL_MARGIN
        if self.total > 0 and total_bounds > cap_total + _BOUND_EPS:
            self._allocate(cap_total, total_bounds)
            self.clamped = True
            self.diagnostics["budget_total_seconds"] = round(self.total, 3)

    def _allocate(self, cap_total: float, total_bounds: float) -> None:
        """超出 0.9×总超时时重新分配（v72：裁决优先，缺口从召回的额度里挪）。

        真机实测（2026-12-08）：第二步 noul 一次取证 490–611ms，若各阶段等比例缩放，judge
        只剩 0.61s ⇒ 三取一超时；而召回实耗仅 23–24ms，其上限只是熔断线。故窗口/渲染仍按
        等比例缩放（实耗 ms 级），judge 先抬到自身上限，剩余额度全给召回。
        仅当召回残余仍 ≥ 等比例额度的一半时生效；否则说明总预算本身太小，退回等比例缩放。
        """
        factor = cap_total / total_bounds if total_bounds > 0 else 0.0
        window = self.bounds["window"] * factor
        render = self.bounds["render"] * factor
        recall_uniform = self.bounds["recall"] * factor
        judge = min(self.bounds["judge"], max(0.0, cap_total - window - render))
        residual = cap_total - window - render - judge
        if (judge > self.bounds["judge"] * factor + _BOUND_EPS
                and residual >= recall_uniform * RECALL_KEEP_SHARE):
            self.bounds.update(window=window, render=render, judge=judge, recall=residual)
            self.diagnostics["budget_clamped"] = round(factor, 4)
            self.diagnostics["budget_priority"] = "judge"
            return
        for stage in STAGE_ORDER:
            self.bounds[stage] = self.bounds[stage] * factor
        self.diagnostics["budget_clamped"] = round(factor, 4)

    def remaining(self) -> float:
        return float("inf") if self.deadline is None else max(0.0, self.deadline - time.monotonic())

    def cap_for(self, stage: str, reserve: float = 0.0) -> float:
        """阶段可用上限 = min(阶段配置上限, 剩余墙钟 - 后续阶段保留)；<=0 表示已无预算。"""
        if stage == "judge":
            return self._judge_cap(reserve)
        cap = self.bounds.get(stage, 0.0) or 0.0
        left = self.remaining()
        if left != float("inf"):
            left = max(0.0, left - max(0.0, float(reserve or 0.0)))
            if left <= 0:  # 保留额度已吃光剩余墙钟：仍给本阶段剩余墙钟的最后一次机会
                left = min(_MIN_CAP, self.remaining()) if self.remaining() <= 0 else self.remaining()
            cap = min(cap, left) if cap > 0 else left
        if cap <= 0:
            return 0.0
        return max(_MIN_CAP, float(cap))

    def _judge_cap(self, reserve: float) -> float:
        """动态裁决预算：min(judge 上限, 剩余墙钟 − render 预留)。

        剩余墙钟允许时保底 JUDGE_TIMEOUT_MIN=0.3s；剩余墙钟不足 0.3s（或 bounds 已被总预算
        比例缩放压到 0.3 以下）时按剩余墙钟比例缩小，但绝不小于 _MIN_CAP。
        """
        upper = float(self.bounds.get("judge", 0.0) or 0.0) or JUDGE_TIMEOUT_DEFAULT
        remaining = self.remaining()
        if remaining == float("inf"):
            return upper
        left = max(0.0, remaining - max(0.0, float(reserve or 0.0)))
        allowance = left if left > 0 else remaining  # 预留吃光剩余墙钟：给最后一次机会
        if allowance >= JUDGE_TIMEOUT_MIN:
            return min(upper, allowance)
        return max(_MIN_CAP, min(upper, allowance))

    def time_sync(self, stage: str, fn):
        """同步阶段计时（同步代码无法被 wait_for 打断，只能如实记账，多次调用累加）。"""
        started = time.monotonic()
        try:
            return fn()
        finally:
            ms = (time.monotonic() - started) * 1000.0
            self.timings[stage] = self.timings.get(stage, 0.0) + ms

    async def run(self, stage: str, factory, default=None, reserve: float = 0.0):
        """在上限内执行阶段协程；超时/异常返回 (default, status)，绝不外抛。"""
        cap = self.cap_for(stage, reserve)
        started = time.monotonic()
        status, value = "ok", default
        if cap <= 0:
            status = "skipped"
        else:
            try:
                value = await asyncio.wait_for(factory(), cap)
            except asyncio.TimeoutError:
                status = "timeout"
                self.timeouts.append(stage)
            except Exception as exc:  # noqa: BLE001 - 阶段异常一律降级，绝不打断主回复
                status = "error"
                self.errors.append(stage)
                self.last_error = exc
        self.timings[stage] = self.timings.get(stage, 0.0) + (time.monotonic() - started) * 1000.0
        return value, status

    def stages_text(self) -> str:
        return ",".join(
            ("%s:%d" % (stage, int(self.timings[stage]))) if stage in self.timings else stage + ":-"
            for stage in STAGE_ORDER)

    def culprit(self) -> str:
        """卡点阶段：优先第一个超时阶段；否则报最慢的超预算阶段；都没有写 -。"""
        if self.timeouts:
            return self.timeouts[0]
        slowest, slowest_ms = "-", 0.0
        for stage, ms in self.timings.items():
            bound = float(self.bounds.get(stage, 0.0) or 0.0) * 1000.0
            if bound > 0 and ms > bound and ms > slowest_ms:
                slowest, slowest_ms = stage, ms
        return slowest

    def stage_note(self) -> str:
        """供 result.reason 的中文降级说明（无超时阶段返回空串）。"""
        notes = []
        for stage in self.timeouts:
            notes.append("stage_timeout:%s：%s超出本阶段预算（%.2fs）导致超时，已带已有中间结果降级"
                         % (stage, STAGE_LABELS.get(stage, stage), self.bounds.get(stage, 0.0) or 0.0))
        return "；".join(notes)

    def attach(self, result):
        """把分阶段计时挂到结果对象（PipelineResult 非 slots，可挂诊断字段）。"""
        try:
            result.stages = self.stages_text()
            result.stage = self.culprit()
            result.budget_clamped = bool(self.clamped)
            result.budget_diag = dict(self.diagnostics)
        except Exception:  # noqa: BLE001 - 诊断字段挂不上不影响注入
            pass
        return result
