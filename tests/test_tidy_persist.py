# -*- coding: utf-8 -*-
"""v38：蓝图批次返回后的「组装落库」阶段必须可见（phase=persist / detail=组装落库 k/n）。

真机缺陷：11 批蓝图约 480s 返回后还有约 160s（Jev 名称复核/拆节/触发词/组装 ops/改写）
才出方案，这段时间 kv 一直停在 phase=blueprint done=11/11 ⇒ 用户视角是卡死。
"""
import asyncio
import re

from core import rebuild_full as R
from core import tidy_progress as TP


class _KVStore:
    """只记录 kv 写入的最小 store 替身（Progress 只用到 set_kv）。"""

    def __init__(self):
        self.kv = {}

    def set_kv(self, key, value):
        self.kv[key] = dict(value)

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)


def test_persist_label_from_single_mapping_table():
    """phase_label 只有 _LABELS 一个来源：persist 必须是「组装落库」。"""
    assert TP.phase_label("persist") == "组装落库"
    assert TP._LABELS["persist"] == "组装落库"


def test_persist_hook_writes_assembly_steps():
    """钩子逐步写 phase=persist / total>0 / detail=组装落库 k/n / done 到 total。"""
    assert TP.persist_hook(None) is None
    total = len(TP.ASSEMBLY_STEPS)
    assert total >= 5, "组装步骤表不能退化成 1 步"
    store = _KVStore()
    prog = TP.Progress(store)
    hook = TP.persist_hook(prog)
    dones = []
    for index in range(total + 1):
        hook(index)
        kv = store.kv[TP.KEY]
        assert kv["phase"] == "persist"
        assert kv["phase_label"] == "组装落库"
        assert kv["total"] == total and kv["total"] > 0
        assert re.search(r"组装落库 %d/%d：" % (min(index + 1, total), total), kv["detail"]), kv["detail"]
        dones.append(kv["done"])
    assert dones == list(range(total + 1)), "done 必须单调推进到 total"
    assert store.kv[TP.KEY]["done"] == store.kv[TP.KEY]["total"] == total


def test_blueprint_plan_wires_stage_callback():
    """tidy_blueprint 的尾部每一步都接 on_stage（不是只写一次）。"""
    import inspect
    from core import tidy_blueprint as TB
    src = inspect.getsource(TB.blueprint_plan)
    assert "on_stage" in src and src.count("stage(") >= len(TB.ASSEMBLY_STEPS)


def test_run_full_blueprint_tail_visible_as_persist(store, monkeypatch):
    """rebuild_full 必须把 persist 钩子传给 blueprint_plan；尾部期间 kv 即 phase=persist。"""
    prog = TP.Progress(store)
    snaps = []

    async def fake_blueprint(*args, on_batch=None, on_stage=None, **kwargs):
        assert on_stage is not None, "rebuild_full 必须把 persist 钩子传给 blueprint_plan"
        for index in range(len(TP.ASSEMBLY_STEPS) + 1):
            on_stage(index)
            snaps.append(dict(store.get_kv(TP.KEY) or {}))
        return {"mode": "none", "ops": [], "blueprint": [], "diagnostics": {}, "rationale": ""}

    def fake_docs(*args, **kwargs):
        return [], [], [], {}

    async def fake_semantic(*args, on_batch=None, **kwargs):
        return {"mode": "none", "ops": [], "diagnostics": {}}

    monkeypatch.setattr(R, "_read_docs", fake_docs)
    monkeypatch.setattr(R, "semantic_plan", fake_semantic)
    monkeypatch.setattr(R, "blueprint_plan", fake_blueprint)
    asyncio.run(R.run_full(store, [], {}, None, apply=False, progress=prog))
    assert snaps, "蓝图尾部必须上报组装落库进度"
    assert all(item["phase"] == "persist" for item in snaps)
    assert re.search(r"组装落库 1/%d：" % len(TP.ASSEMBLY_STEPS), snaps[0]["detail"])
    assert snaps[-1]["done"] == snaps[-1]["total"] == len(TP.ASSEMBLY_STEPS)
    assert TP.view(store)["phase"] == "done"
