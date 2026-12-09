# -*- coding: utf-8 -*-
"""重建进度的细粒度回调（v46）：主进度按条目/操作计数，detail 报当前具体对象。

契约见 docs/SPEC.md：progress 新增 detail（当前具体对象）、updated_ts（最后推进的 epoch 秒）、
unit（本阶段计数单位）。这里只做阶段内子步回调；状态机、写库节流与心跳仍在
core/tidy_progress.py。刻意不 import tidy_progress：本模块被 tidy_progress 反向导入
（TP.batch_hook 兼容口径），保持单向依赖避免循环。
"""
from __future__ import annotations

import time


def _safe(call, *args, **kwargs) -> None:
    """进度回调失败绝不影响重建主流程。"""
    try:
        call(*args, **kwargs)
    except Exception:  # noqa: BLE001 - 进度只是观测，不得反噬主流程
        pass


def batch_hook(progress):
    """judge 阶段逐批回调：detail=「裁决第 k/m 批，候选对 n」。"""
    if progress is None:
        return None

    def _on_batch(done, total, questions=0):
        total = max(int(total or 0), 1)
        done = min(max(int(done or 0), 0), total)
        _safe(progress.update, done, total=total, force=True,
              message="语义裁决 %d/%d 批" % (done, total),
              detail="裁决第 %d/%d 批，候选对 %d" % (done, total, int(questions or 0)))

    return _on_batch


def blueprint_hook(progress, clock=time.time):
    """blueprint 阶段逐批回调（v46）：主进度按候选条目，detail 仍报「第 k/N 批」。

    历史缺陷：v34 按批计数（done/total=11 批），与收尾按操作计数的 634 混在同一条进度上。
    现在 total=候选条目总数，每批完成 done += 该批候选数（send_batches 传入 size）。
    """
    if progress is None:
        return None
    state = {"started": None, "processed": 0, "rows": 0}

    def _on_batch(done, total, chunk_len=None, rows_total=None):
        total_batches = max(int(total or 0), 1)
        rows = max(int(rows_total or 0), int(getattr(progress, "total", 0) or 0), 1)
        state["rows"] = max(state["rows"], rows)
        if chunk_len is None:  # 批循环结束：done=total=条目数，detail 写最终步
            _safe(progress.update, state["rows"], total=state["rows"], force=True,
                  message="生成蓝图：已处理 %d/%d 条（%d/%d 批）"
                          % (state["rows"], state["rows"], total_batches, total_batches),
                  detail="蓝图 %d 批已全部返回（共 %d 条候选）"
                         % (total_batches, state["rows"]))
            return
        done_batches = min(max(int(done or 0), 0), total_batches)
        now = float(clock())
        used = 0.0 if state["started"] is None else max(0.0, now - float(state["started"]))
        state["started"] = now
        start = int(state["processed"]) + 1
        done_entries = int(state["processed"])   # 批开始瞬间：本批还没处理，done=上一批累计
        state["processed"] = min(state["rows"], state["processed"] + max(0, int(chunk_len or 0)))
        detail = "第 %d/%d 批：候选条目 %d–%d（共 %d）" % (
            done_batches + 1, total_batches, start, state["processed"], state["rows"])
        message = "生成蓝图：已处理 %d/%d 条（第 %d/%d 批%s）" % (
            done_entries, state["rows"], done_batches + 1, total_batches,
            "，上一批用时 %.0fs" % used if used else "")
        _safe(progress.update, done_entries, total=state["rows"], force=True,
              message=message, detail=detail)

    return _on_batch


# persist（组装落库）阶段：蓝图批次全部返回后到落库完成之间的真实耗时步骤。
# 顺序即执行序；len(ASSEMBLY_STEPS) 就是 detail 里 k/n 的 n（唯一来源，别处不重复硬编码）。
ASSEMBLY_STEPS = ("合并蓝图章/节", "Jev 复核章/节名称", "拆节", "触发词重叠",
                  "组装操作集", "润色改写收口", "第一人称改写", "整理诊断")


def persist_hook(progress):
    """persist 准备阶段逐步回调：步骤开始前 force 写「组装落库 k/n：<在做什么>」。

    k=已完成的步数（下一步开始前推进）；单位是「步」，与随后按「操作」计数的落库子阶段
    用 unit 字段区分（v46：混单位是同一条进度条自相矛盾的根因之一）。
    """
    if progress is None:
        return None
    total = len(ASSEMBLY_STEPS)
    state = {"begun": False}

    def _on_step(index):
        if not state["begun"]:
            state["begun"] = True
            _safe(progress.begin, "persist", total, "组装落库（准备阶段：%d 步）" % total,
                  unit="步")
        index = min(max(int(index or 0), 0), total)
        label = ASSEMBLY_STEPS[index] if index < total else "收尾"
        text = "组装落库 %d/%d：%s" % (min(index + 1, total), total, label)
        _safe(progress.update, index, total=total, force=True, message=text, detail=text)

    return _on_step


def begin_persist(progress, ops: int) -> None:
    """ops 子阶段进入：total=操作数，并在 detail 明写单位切换（百分比可能回落）。"""
    if progress is None:
        return
    ops = max(0, int(ops or 0))
    _safe(progress.begin, "persist", ops,
          "组装落库（按操作计数：共 %d 个操作）" % ops,
          "进入下一阶段，进度改为按操作计数：组装落库 0/%d：序列化方案 JSON" % ops,
          unit="个操作")


def finish_persist(progress, ops: int, landed: bool, applied=None, rejected=None) -> None:
    """收尾写最终步（与 done/total 同单位）：修「done=634 而 detail=0/634」的矛盾。"""
    if progress is None:
        return
    ops = max(0, int(ops or 0))
    if landed:
        tail = "已落库"
        if applied is not None:
            tail = "已落库，应用 %d 条、拒收 %d 条" % (int(applied), int(rejected or 0))
        message = "已落库 %d 个操作" % ops
    else:
        tail = "方案已保存，待审阅（未落库）"
        message = "整理方案已保存（未落库，共 %d 个操作）" % ops
    _safe(progress.update, ops, total=ops, force=True, message=message,
          detail="组装落库 %d/%d：完成（%s）" % (ops, ops, tail))
