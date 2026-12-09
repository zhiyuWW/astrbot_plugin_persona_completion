# -*- coding: utf-8 -*-
"""全量重建四阶段进度（kv `last_tidy_progress`）与后台任务单飞。

契约见 docs/SPEC.md：progress = {running, phase, phase_label, done, total, elapsed_ms,
started_at, message, degraded, proposal_id, error}。
阶段：parse -> judge -> blueprint -> persist -> done / failed。blueprint 需要 judge 产出的
合并操作作为输入，故实际执行序是 parse -> judge -> blueprint -> persist（阶段枚举顺序同契约）。
写库节流：阶段边界必写、阶段内每跨 10% 写一次、子步 detail 可强制写；看门狗心跳每 ≥TOUCH_MIN_INTERVAL
秒至多写一次；单次运行写入 ≤MAX_WRITES 次（收尾必写不受预算限制）。
单飞：同一 store 同一时刻至多一个后台任务；重复启动返回 False（面板据此回 409）。
"""
from __future__ import annotations

import asyncio
import time

from . import rebuild_landed as RL
from .models import now_iso

KEY = "last_tidy_progress"
PHASES = ("parse", "blueprint", "judge", "persist", "done", "failed")
MAX_WRITES = 600               # v36：心跳也占预算（每 ≥2s 一次）⇒ 200 不够覆盖 900s 级重建
TOUCH_MIN_INTERVAL = 2.0       # 心跳最小写库间隔（秒）：看门狗 5s tick，再密就刷爆 kv
STALL_SECONDS = 240.0          # v34：看门狗按「停滞」而非总时长判定（蓝图历史 485~547s）
MAX_SECONDS = 3600.0           # 总时长硬顶：只防真死循环，不是正常重建的时限
WATCH_TICK = 5.0               # 看门狗轮询间隔
_LABELS = {"parse": "解析素材", "blueprint": "生成蓝图", "judge": "语义裁决（Jev）",
           "persist": "组装落库", "done": "已完成", "failed": "失败"}
_RUNNING = {}  # id(store) -> (store, asyncio.Task)：强引用，避免 store 被回收后 id 复用
# v46：各阶段计数单位不同（文件/批/条目/操作）——单位必须显式下发，前端才能写清「已处理 k/N 条」。
_UNITS = {"parse": "个文件", "blueprint": "条", "judge": "批",
          "persist": "个操作", "done": "项", "failed": "项"}


def phase_unit(phase) -> str:
    return _UNITS.get(str(phase or ""), "项")


def phase_label(phase) -> str:
    return _LABELS.get(str(phase or ""), str(phase or ""))


class Progress:
    """一次重建运行的进度记录器：只在阶段边界与每 10% 写 kv。"""

    def __init__(self, store, clock=time.time):
        self.store = store
        self._clock = clock
        self.started_at = now_iso()
        self._started_ts = float(clock())
        self.phase, self.done, self.total = "parse", 0, 0
        self.unit = phase_unit("parse")
        self.message, self.detail, self.degraded = "重建已启动", "", False
        self.proposal_id = self.error = None
        self.running, self.writes, self._last_step = True, 0, -1
        self._last_advance = float(self._clock())   # 停滞判定时钟：只有真实推进才刷新
        self.updated_ts = self._started_ts           # 最后推进/心跳的 epoch 秒（前端据此外推秒数）
        self._last_touch_write = 0.0                 # 上次心跳写库的 epoch 秒（0=从未写过）

    def payload(self) -> dict:
        elapsed = int((self._clock() - self._started_ts) * 1000)
        return {"running": bool(self.running), "phase": self.phase,
                "phase_label": phase_label(self.phase), "done": int(self.done),
                "total": int(self.total), "elapsed_ms": max(0, elapsed),
                "started_at": self.started_at, "message": self.message,
                "degraded": bool(self.degraded), "proposal_id": self.proposal_id,
                "unit": str(self.unit or ""), "error": self.error,
                "detail": str(self.detail),
                "updated_ts": float(self.updated_ts), "ts": self._started_ts}

    def idle_seconds(self) -> float:
        """距上次进度推进的秒数（看门狗据此判定停滞；与 kv 写入节流无关）。"""
        return max(0.0, float(self._clock()) - float(self._last_advance))

    def snapshot(self) -> dict:
        """契约字段快照（不含写库用的内部 ts 字段）。"""
        data = self.payload()
        data.pop("ts", None)
        return data

    def _write(self, final: bool = False) -> None:
        if self.store is None:
            return
        if not final and self.writes >= MAX_WRITES - 2:
            return  # 收尾写（done/failed）永远放行，否则失败态会静默丢进库外
        try:
            self.store.set_kv(KEY, self.payload())
        except Exception:  # noqa: BLE001 - 进度写失败不能影响重建主流程
            return
        self.writes += 1

    def begin(self, phase: str, total: int = 0, message: str = "", detail: str = "",
              unit: str = "") -> "Progress":
        self.phase = phase if phase in PHASES else self.phase
        self.done, self.total = 0, max(0, int(total or 0))
        self.unit = str(unit or phase_unit(self.phase))
        self.message = message or phase_label(self.phase)
        self.detail = str(detail or "")
        self._last_step, self._last_advance = -1, float(self._clock())
        self.updated_ts = float(self._clock())
        self._write()
        return self

    def set_total(self, total: int, message: str = "") -> "Progress":
        self._last_advance = float(self._clock())
        self.updated_ts = float(self._clock())
        self.total = max(self.done, int(total or 0))
        if message:
            self.message = message
        self._write()
        return self

    def update(self, done=None, total=None, message=None, force: bool = False,
               detail=None) -> "Progress":
        if not self.running:
            return self
        if done is not None:
            self.done = max(self.done, int(done))
        if total is not None:
            self.total = max(0, int(total))
        if self.total:
            self.done = min(self.done, self.total)
        if message is not None:
            self.message = message
        if detail is not None:
            self.detail = str(detail)
        self._last_advance = float(self._clock())
        self.updated_ts = float(self._clock())
        step = int(100 * self.done // self.total) // 10 if self.total else 0
        if force or step > self._last_step:
            self._last_step = max(self._last_step, step)
            self._write()
        return self

    def touch(self) -> "Progress":
        """看门狗心跳：刷新 elapsed_ms/updated_ts，≥TOUCH_MIN_INTERVAL 秒才写一次库。

        刻意不刷新 _last_advance（停滞判定时钟）——否则看门狗每 tick 都以为「有推进」，
        连续无进展也永远不会中止。
        """
        if not self.running:
            return self
        now = float(self._clock())
        self.updated_ts = now
        if self.store is None:
            return self
        if self._last_touch_write > 0 and now - self._last_touch_write < TOUCH_MIN_INTERVAL:
            return self
        self._last_touch_write = now
        self._write()
        return self

    def finish(self, proposal_id=None, degraded: bool = False,
               message: str = "已完成") -> "Progress":
        self.running, self.phase, self.degraded = False, "done", bool(degraded)
        self.proposal_id, self.message = proposal_id, message
        self.done = self.total
        self._write(final=True)
        return self

    def fail(self, error) -> "Progress":
        self.running, self.phase = False, "failed"
        self.error = str(error)[:500] if error else "未知错误"
        self.message = "重建失败（%s）" % phase_label(self.phase)
        self._write(final=True)
        return self


def busy(store) -> bool:
    item = _RUNNING.get(id(store))
    return bool(item and not item[1].done())


def start(store, factory) -> bool:
    """启动后台任务（单飞）：factory 为无参可调用，返回 coroutine。"""
    if store is None or busy(store):
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    task = loop.create_task(factory())
    key = id(store)

    def _settle(done):
        if _RUNNING.get(key) is not None and _RUNNING[key][1] is done:
            _RUNNING.pop(key, None)
        if not done.cancelled():
            try:
                done.exception()  # 消费异常，避免 event loop 报「异常未被取回」
            except Exception:  # noqa: BLE001 - 仅消费，不影响进度
                pass

    _RUNNING[key] = (store, task)
    task.add_done_callback(_settle)
    return True


def reset() -> None:
    """清空后台任务登记（测试隔离用；不取消任务）。"""
    _RUNNING.clear()


def fail_pending(progress, error) -> None:
    """未进入终态才写失败：避免 run_full 已写 failed 后被重复覆盖。"""
    if progress is not None and progress.phase not in ("done", "failed"):
        progress.fail(error)


class WatchdogAbort(RuntimeError):
    """看门狗中止：stage=stall（连续无进度）或 timeout（超总硬顶）；run_full 据此记诊断。"""

    def __init__(self, message: str, stage: str = "stall"):
        super().__init__(message)
        self.stage = stage


def _heartbeat(progress) -> None:
    """看门狗心跳：刷新 elapsed_ms/updated_ts；写库间隔由 Progress.touch 控制。"""
    touch = getattr(progress, "touch", None)
    if touch is None:
        return
    try:
        touch()
    except Exception:  # noqa: BLE001 - 心跳失败不能中止正常重建
        pass


async def guard(pipeline, progress=None, started=None, *, stall_seconds=STALL_SECONDS,
                max_seconds=MAX_SECONDS, tick=WATCH_TICK, clock=time.time) -> dict:
    """停滞看门狗（v34）：进度持续推进就不中止，连续 stall_seconds 毫无进展才中止。

    历史缺陷：v28 的 asyncio.wait_for 总时长 300s 会把正常但慢的蓝图（实测 485/547s）
    判死。改为按 kv 进度的推进速度判定：Progress.idle_seconds() 增长到 stall_seconds
    即中止；另保留很宽的总硬顶 max_seconds 防真死循环。
    """
    started = float(started if started is not None else clock())
    task = asyncio.ensure_future(pipeline)
    try:
        while True:
            elapsed = float(clock()) - started
            if elapsed >= float(max_seconds):
                raise WatchdogAbort("全量重建超过总硬顶 %ds 已中止" % int(max_seconds),
                                    stage="timeout")
            await asyncio.wait({task}, timeout=max(0.001, min(tick, max_seconds - elapsed)))
            if task.done():
                return task.result()
            _heartbeat(progress)
            idle = progress.idle_seconds() if progress is not None else 0.0
            if idle >= float(stall_seconds):
                raise WatchdogAbort(
                    "全量重建连续 %ds 无进度已中止（当前阶段：%s）"
                    % (int(stall_seconds), phase_label(progress.phase)), stage="stall")
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 清理不吞诊断
                pass


def begin_blueprint(progress, doc_files, config=None) -> int:
    """蓝图阶段按条目计量（v46）：total=候选条目数（真机本轮 439），done 每批 += 该批条目数。

    历史缺陷：v34 按批计数（done/total=11 批），与收尾按操作计数的 634 混在同一条上，
    用户看不出真实进度；本版主进度按条目，detail 仍报「第 k/N 批：候选条目 a–b」。
    """
    total, batches = 1, 1
    try:
        from . import tidy as T
        from .constants import get_cfg
        limit = int(get_cfg(config, "tidy.blueprint_max_entries", 600) or 600)
        size = max(1, int(get_cfg(config, "tidy.blueprint_batch", 40) or 40))
        rows = T.candidates(doc_files, limit=limit)[0]
        total, batches = max(1, len(rows)), max(1, len(T._batch(rows, size)))
    except Exception:  # noqa: BLE001 - 预计算失败按 1 条/1 批报进度，不阻塞重建
        pass
    if progress is not None:
        detail = ("进入下一阶段，进度改为按候选条目计数：第 1/%d 批" % batches)
        progress.begin("blueprint", total,
                       "生成蓝图（按条目：共 %d 条候选，%d 批）" % (total, batches),
                       detail=detail, unit="条")
    return total


def finalize(progress, report, apply: bool = False) -> None:
    """成功后写 phase=done + proposal_id（降级标记透传）。"""
    if progress is None:
        return
    report = report if isinstance(report, dict) else {}
    proposal = report.get("proposal") or {}
    summary = report.get("summary") or {}
    tidy = summary.get("tidy") or {}
    degraded = bool(summary.get("degraded") or tidy.get("degraded")
                    or str(summary.get("semantic") or "") in ("", "none"))
    progress.finish(proposal.get("proposal_id"), degraded,
                    message=("全量重建已落库" if apply else "重建方案已生成（未落库）"))


def _normalize(raw) -> dict:
    raw = dict(raw or {})
    phase = str(raw.get("phase") or "done")
    if phase not in PHASES:
        phase = "done"
    running = bool(raw.get("running"))
    elapsed = max(0, int(raw.get("elapsed_ms") or 0))
    ts = raw.get("ts")
    if running and isinstance(ts, (int, float)):
        elapsed = max(elapsed, int((time.time() - float(ts)) * 1000))
    return {"running": running, "phase": phase,
            "phase_label": str(raw.get("phase_label") or phase_label(phase)),
            "done": max(0, int(raw.get("done") or 0)),
            "total": max(0, int(raw.get("total") or 0)), "elapsed_ms": elapsed,
            "started_at": raw.get("started_at") or None,
            "message": str(raw.get("message") or ""),
            "detail": str(raw.get("detail") or ""),
            "unit": str(raw.get("unit") or ""),
            "updated_ts": float(raw.get("updated_ts") or 0.0),
            "degraded": bool(raw.get("degraded")),
            "proposal_id": raw.get("proposal_id") or None,
            "error": raw.get("error") or None}


def view(store) -> dict:
    """读 kv 并归一成契约字段；running 但内存里没有活任务 ⇒ 判为上次未正常结束。"""
    raw = {}
    if store is not None:
        try:
            raw = store.get_kv(KEY, {}) or {}
        except Exception:  # noqa: BLE001 - 读不到按无记录处理
            raw = {}
    data = _normalize(raw)
    data["unit"] = data.get("unit") or phase_unit(data["phase"])
    data["landed"] = None
    # v46：终态必须用真实库状态校正文案（accepted 后旧 kv 的「未落库」不会再下发）。
    if raw and not data["running"] and data["phase"] == "done":
        data["landed"] = RL.landed(store, data.get("proposal_id")) or None
    if data["landed"]:
        data["message"] = data["landed"]["message"]
    if not raw:
        data.update(phase="done", phase_label=phase_label("done"),
                    message="尚未运行过全量重建")
    if data["running"] and not busy(store):
        data.update(running=False, phase="failed", phase_label=phase_label("failed"),
                    error=data.get("error") or "上次重建未正常结束（宿主重启或进程中断）",
                    message="上次重建未正常结束")
    return data

from .tidy_watch import (ASSEMBLY_STEPS, batch_hook, begin_persist,  # noqa: E402,F401
                         blueprint_hook, finish_persist, persist_hook)
