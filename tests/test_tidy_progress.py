# -*- coding: utf-8 -*-
"""v32a：全量重建四阶段进度状态机、后台单飞与面板载荷透传（不新增路由）。"""
import asyncio
import logging

import pytest

from core import injection_log as ILOG
from core import rebuild_full as R
from core import tidy_progress as TP
from core.panel_api import PanelApi

@pytest.fixture(autouse=True)
def _isolate_progress():
    TP.reset()
    yield
    TP.reset()


CONTRACT = {"running", "phase", "phase_label", "done", "total", "elapsed_ms",
            "started_at", "message", "degraded", "proposal_id", "error",
            "detail", "updated_ts", "unit"}   # v46 新增 unit（阶段计数单位）
VIEW_CONTRACT = CONTRACT | {"landed"}        # v46：landed 只在 GET（view）按真实库状态算出


class FakeStore:
    def __init__(self):
        self.kv, self.keys = {}, []

    def set_kv(self, key, value):
        self.kv[key] = value
        self.keys.append(key)

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)


def _clock():
    _clock.t += 1.0
    return _clock.t


_clock.t = 1000.0


class _Plugin:
    def __init__(self, store):
        self.store = store
        self.config = {"advanced": {"panel_user_ids": "admin"}}
        self.logger = logging.getLogger("test.progress")
        self.context = None

    def get_settings(self):
        return {}


class _Req:
    username = "admin"
    query = {}

    async def json(self, default=None):
        return {}


def test_contract_fields_and_idle_state():
    data = TP.view(FakeStore())
    assert set(data) == VIEW_CONTRACT, "progress 字段必须与契约一字不差（v46 含 landed）"
    assert data["phase"] == "done" and data["running"] is False
    assert TP.PHASES == ("parse", "blueprint", "judge", "persist", "done", "failed")


def test_state_machine_monotonic_and_write_cap():
    store = FakeStore()
    prog = TP.Progress(store, clock=_clock).begin("parse", 100, "解析素材")
    seen = []
    for done in range(1, 101):
        prog.update(done, message="已解析 %d" % done)
        seen.append(prog.done)
    assert seen == list(range(1, 101)), "done 必须单调不减"
    prog.begin("judge", 4)
    for done, total in ((1, 4), (2, 4), (4, 4)):
        prog.update(done, total)
    prog.begin("blueprint", 1).update(1, 1)
    prog.begin("persist", 30).update(30, 30)
    prog.finish("prop-1", degraded=True, message="完成")
    assert len(store.keys) <= TP.MAX_WRITES, "单次运行 kv 写入必须 ≤25 次"
    assert "last_tidy_progress" == TP.KEY == store.keys[-1]
    data = TP.view(store)
    assert data["phase"] == "done" and data["proposal_id"] == "prop-1"
    assert data["degraded"] is True and data["running"] is False and data["elapsed_ms"] >= 0


def _write_through_blueprint(cap, monkeypatch):
    """模拟真机顺序（parse 12 个文件 → judge → blueprint 11 批），返回最后一次 kv 载荷。"""
    monkeypatch.setattr(TP, "MAX_WRITES", cap)
    store = FakeStore()
    prog = TP.Progress(store, clock=_clock).begin("parse", 12, "解析素材")
    for done in range(1, 13):
        prog.update(done)
    prog.begin("judge", 4).update(4, 4)
    prog.begin("blueprint", 11)
    for done in range(1, 12):
        prog.update(done, total=11, message="生成蓝图 %d/11 批" % done)
    return store.kv[TP.KEY]


def test_blueprint_batches_keep_writing_past_parse_budget(monkeypatch):
    """v35：旧预算 25 次会被解析阶段吃光 ⇒ 蓝图进度冻结（真机实测停在 done=5）；提高后每批都写。"""
    frozen = _write_through_blueprint(25, monkeypatch)
    assert frozen["done"] < 11, "旧预算 25 次应把蓝图进度冻结住（回归基线）"
    fresh = _write_through_blueprint(200, monkeypatch)
    assert fresh["done"] == 11 and fresh["total"] == 11, "蓝图第 11 批必须写进 kv"
    assert "11/11" in fresh["message"]


def test_final_write_never_dropped_when_budget_exhausted(monkeypatch):
    """v35：收尾写（done/failed）不受写入预算限制，否则失败态会静默丢失。"""
    monkeypatch.setattr(TP, "MAX_WRITES", 3)
    store = FakeStore()
    prog = TP.Progress(store, clock=_clock).begin("parse", 20, "解析素材")
    for done in range(1, 21):
        prog.update(done)
    assert prog.writes <= TP.MAX_WRITES
    prog.fail("全量重建连续 420s 无进度已中止")
    data = TP.view(store)
    assert data["phase"] == "failed" and "420" in (data["error"] or "")

def test_done_never_decreases_within_phase():
    prog = TP.Progress(FakeStore()).begin("parse", 10)
    prog.update(5)
    prog.update(3)
    assert prog.done == 5


def test_failed_phase_writes_error():
    store = FakeStore()
    prog = TP.Progress(store).begin("judge", 4)
    prog.fail("HTTP 422 请求体过大")
    data = TP.view(store)
    assert data["phase"] == "failed" and data["running"] is False
    assert "422" in data["error"] and data["phase_label"] == "失败"


def test_stale_running_is_failed_on_read():
    store = FakeStore()
    store.set_kv(TP.KEY, {"running": True, "phase": "judge", "started_at": "2026-12-05T00:00:00Z",
                          "ts": 0.0, "total": 4, "done": 2})
    data = TP.view(store)
    assert data["running"] is False and data["phase"] == "failed"
    assert "未正常结束" in data["message"]


def test_judge_batch_hook_advances_total():
    prog = TP.Progress(FakeStore()).begin("judge", 0)
    hook = TP.batch_hook(prog)
    hook(1, 4, 6)
    hook(2, 4, 5)
    assert (prog.done, prog.total) == (2, 4)
    assert "第 2/4 批" in prog.detail and "候选对 5" in prog.detail
    assert TP.batch_hook(None) is None


def test_read_docs_reports_per_file_progress(monkeypatch):
    store, prog = FakeStore(), TP.Progress(FakeStore())
    items = [("a.md", "正文", "intimate", {}), ("b.md", "正文", "intimate", {})]
    monkeypatch.setattr(R, "read_materials", lambda *a, **k: (items, {}, []))
    coverage = {"lossless": True, "chapters": 1, "sections": 1, "content_chars": 2,
                "stripping_ratio": 0.0, "toc_lines": 0, "toc_chars": 0, "toc_blocks": [],
                "residue_rewrite_count": 0, "sample_checked": 0}
    monkeypatch.setattr(R, "_file_entries",
                        lambda rel, text, type_id, default_type, meta: ([], coverage, []))
    _docs, files, _errors, _diag = R._read_docs(["x"], "", store, progress=prog)
    assert len(files) == 2 and prog.phase == "parse"
    assert (prog.done, prog.total) == (2, 2)


class _RecordingStore:
    def __init__(self, inner):
        self.inner, self.progress = inner, []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def set_kv(self, key, value):
        if key == TP.KEY:
            self.progress.append(dict(value))
        return self.inner.set_kv(key, value)


def test_run_full_phase_order_and_done(store, monkeypatch):
    prog = TP.Progress(_RecordingStore(store))
    wrapped = prog.store

    def fake_docs(*args, **kwargs):
        prog.begin("parse", 2)
        prog.set_total(2)
        prog.update(2)
        return [], [], [], {}

    async def fake_semantic(*args, on_batch=None, **kwargs):
        if on_batch:
            on_batch(1, 2)
            on_batch(2, 2)
        return {"mode": "none", "ops": [], "diagnostics": {}}

    async def fake_blueprint(*args, **kwargs):
        return {"mode": "none", "ops": [], "blueprint": [], "diagnostics": {}, "rationale": ""}

    monkeypatch.setattr(R, "_read_docs", fake_docs)
    monkeypatch.setattr(R, "semantic_plan", fake_semantic)
    monkeypatch.setattr(R, "blueprint_plan", fake_blueprint)
    report = asyncio.run(R.run_full(wrapped, [], {}, None, apply=False, progress=prog))
    phases = [item["phase"] for item in wrapped.progress]
    assert phases[0] == "parse" and phases[-1] == "done"
    order = [TP.PHASES.index(name) for name in ("parse", "judge", "blueprint", "persist")]
    firsts = [phases.index(TP.PHASES[index]) for index in order]
    assert firsts == sorted(firsts), "阶段必须按 parse->judge->blueprint->persist 推进"
    data = TP.view(wrapped)
    assert data["proposal_id"] == (report.get("proposal") or {}).get("proposal_id")
    assert data["running"] is False


def test_background_single_flight(monkeypatch):
    TP.reset()
    store = FakeStore()
    api = PanelApi(_Plugin(store))
    release = asyncio.Event()

    async def slow(apply, progress=None):
        await release.wait()
        progress.finish("prop-s", False, "完成")
        return {"proposal": {"proposal_id": "prop-s"}, "summary": {}}

    monkeypatch.setattr(api, "_run_full", lambda apply, progress=None: slow(apply, progress))

    async def scenario():
        first = await api.api_rebuild_full(_Req())
        second = await api.api_rebuild_full(_Req())
        assert first["ok"] is True and first["data"]["started"] is True
        assert first["data"]["progress"]["running"] is True
        assert second["ok"] is False and second["status"] == 409, "重复 POST 必须 409 单飞"
        assert TP.busy(store) is True
        release.set()
        for _ in range(100):
            if not TP.busy(store):
                break
            await asyncio.sleep(0)
        return first, second

    asyncio.run(scenario())
    assert TP.busy(store) is False
    data = TP.view(store)
    assert data["phase"] == "done" and data["proposal_id"] == "prop-s"
    TP.reset()


def test_get_payloads_carry_progress(store):
    api = PanelApi(_Plugin(store))
    listed = asyncio.run(api.api_tidy_list(_Req()))
    assert set(listed["data"]["progress"]) == VIEW_CONTRACT
    diag = asyncio.run(api.api_tidy_diagnostics(_Req()))
    assert diag["data"]["progress"]["phase"] in TP.PHASES


def test_diagnostics_passes_v31_injection_fields(store):
    from types import SimpleNamespace
    ILOG.reset()
    decision = SimpleNamespace(
        selected=["e1"], overall=0.9, should_inject=True,
        diagnostics={"mode": "choice", "type_id": "intimate", "budget_chars": 2000,
                     "duration_ms": 12, "fill_ms": 7, "batches": 2, "questions": 3,
                     "payload_bytes": 456, "skipped": ["s1"]})
    result = SimpleNamespace(injected=["e1"], block="注入块", latency_ms=5, judge=decision)
    ILOG.record_decision("umo:x", ["e1"], result, "injected", ["intimate"],
                         {"formatted": True, "steps": 3, "ms": 4})
    data = asyncio.run(PanelApi(_Plugin(store)).api_diagnostics(_Req()))
    row = data["data"]["injection_log"][-1]
    for key in ("judge_mode", "type_id", "budget", "judge_ms", "fill_ms", "batches",
                "questions", "payload_bytes", "skipped"):
        assert key in row, "诊断载荷缺少 v31 字段：" + key
    assert row["judge_mode"] == "choice" and row["budget"] == 2000
    assert row["payload_bytes"] == 456 and row["skipped"] == 1


class _FrozenClock:
    def __init__(self, t=1000.0):
        self.t = float(t)

    def __call__(self):
        return self.t


def test_payload_carries_detail_and_updated_ts():
    """v36：detail=当前处理对象、updated_ts=最后推进的 epoch 秒；既有契约字段一个不少。"""
    clock = _FrozenClock()
    prog = TP.Progress(FakeStore(), clock=clock).begin("blueprint", 3, "生成蓝图")
    prog.update(1, total=3, force=True, detail="第 2/3 批：候选条目 41–80（共 120）")
    data = prog.snapshot()
    assert data["detail"] == "第 2/3 批：候选条目 41–80（共 120）"
    assert isinstance(data["updated_ts"], float) and data["updated_ts"] == clock.t
    for key in CONTRACT - {"detail", "updated_ts"}:
        assert key in data, "v36 不得删掉既有契约字段：" + key


def test_touch_heartbeat_rate_limited_and_keeps_stall_clock():
    """v36：心跳刷新 elapsed_ms/updated_ts，但 ≥2s 才写库，且不刷新停滞判定时钟。"""
    clock = _FrozenClock()
    prog = TP.Progress(FakeStore(), clock=clock).begin("blueprint", 3, "生成蓝图")
    base = prog.writes
    for _ in range(1000):
        prog.touch()
    assert prog.writes - base == 1, "同一时刻的连续心跳只允许写一次（≥2s 最小间隔）"
    clock.t += 100.0
    prog.touch()
    assert prog.writes - base == 2, "距上次心跳已过 100s，必须再写一次"
    assert prog.idle_seconds() == 100.0, "心跳不得刷新 _last_advance，否则看门狗永不判停滞"
    payload = prog.payload()
    assert payload["updated_ts"] == clock.t and payload["elapsed_ms"] >= 100000


def test_heartbeat_writes_bounded_by_budget(monkeypatch):
    """v36：心跳不会导致无界写库 —— 受 MAX_WRITES 封顶，且收尾写仍必达。"""
    monkeypatch.setattr(TP, "MAX_WRITES", 5)
    clock, store = _FrozenClock(), FakeStore()
    prog = TP.Progress(store, clock=clock).begin("blueprint", 3, "生成蓝图")
    for _ in range(200):
        clock.t += 5.0
        prog.touch()
    assert prog.writes <= 5, "心跳写库必须受 MAX_WRITES 约束"
    prog.finish("prop-hb", False, "完成")
    assert TP.view(store)["phase"] == "done", "预算耗尽后收尾写仍必须落库"


def test_blueprint_batch_start_detail_visible_before_batch(monkeypatch):
    """v36 核心证据：blueprint 每批开始前 kv 就能看到「第 k/N 批」，此时 done 仍是上一批。"""
    from core import tidy as T
    from core import tidy_blueprint as B
    from core import tidy_prompt

    rows = [{"entry_id": "e%d" % i, "type_id": "t-intimate", "title": "条目 %d" % i,
             "chapter_id": "c1", "section_id": "s1", "text": "正文"} for i in range(120)]
    monkeypatch.setattr(T, "candidates", lambda docs, limit=600: (rows, 0))
    monkeypatch.setattr(T, "_source_stats", lambda docs: "")
    monkeypatch.setattr(T, "_types_text", lambda docs: "")
    monkeypatch.setattr(T, "_chapters_text", lambda docs: "")
    monkeypatch.setattr(tidy_prompt, "render", lambda *args, **kwargs: "base")
    monkeypatch.setattr(B, "_num", lambda config, dotted, default, cast: default)

    async def fake_chat(*args, **kwargs):
        return "{}"

    monkeypatch.setattr(B, "chat_text", fake_chat)
    store = FakeStore()
    prog = TP.Progress(store, clock=_FrozenClock()).begin("blueprint", 3, "生成蓝图")
    inner = TP.blueprint_hook(prog)
    snapshots = []

    def on_batch(*args):
        inner(*args)                              # 先由进度钩子写 kv
        snapshots.append(dict(store.kv[TP.KEY]))  # 再取「批开始瞬间」的 kv

    asyncio.run(B.blueprint_plan(object(), None, [], None, on_batch=on_batch))
    assert len(snapshots) >= 3, "120 条候选按默认 40/批应触发 3 个批开始回调"
    assert "第 1/3 批" in snapshots[0]["detail"]
    assert "第 2/3 批" in snapshots[1]["detail"], "第 2 批开始前 kv 必须已写出「第 2/3 批」"
    assert snapshots[1]["done"] == 40, "v46：主进度按条目——第 2 批开始前 done=首批 40 条"
    assert snapshots[1]["total"] == 120, "v46：total 是候选条目总数，不是批数"
    assert "候选条目 41–80" in snapshots[1]["detail"]
