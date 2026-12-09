# -*- coding: utf-8 -*-
"""v46：落库状态按真实库校正（accepted 后不再显示「未落库」）+ 进度按条目/操作计数。

真机现状：方案 tidy-b9dde71aa6cb 已 accepted/decided_at=2026-12-05T15:31:08Z，
但 kv last_tidy_progress 仍显示「重建方案已生成（未落库）」且 done=634 而 detail=0/634。
"""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from core import rebuild_full as R
from core import rebuild_landed as RL
from core import tidy as T
from core import tidy_progress as TP
from core.models import Entry, Section, content_hash, now_iso
from core.panel_api import PanelApi

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / "persona_completion"


@pytest.fixture(autouse=True)
def _isolate_progress():
    TP.reset()
    yield
    TP.reset()


class _KVStore:
    """Progress 只用到 set_kv/get_kv 的最小替身。"""

    def __init__(self):
        self.kv = {}

    def set_kv(self, key, value):
        self.kv[key] = dict(value)

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)


def _entry(index):
    text = "测试正文第 %d 条：用于计数。" % index
    return Entry(entry_id="intimate-a0-%04d" % index, type_id="intimate",
                 chapter_id="intimate-a0", title="标题%d" % index, text=text,
                 summary=text[:20], content_hash=content_hash(text),
                 created_at=now_iso(), updated_at=now_iso())


def _seed(store, entries=3):
    store.create_chapter("intimate", "亲密回应", "", 0, chapter_id="intimate-a0")
    store.upsert_section(Section(section_id="s1", chapter_id="intimate-a0",
                                 title="合", sort_order=0))
    for index in range(entries):
        store.create_entry(_entry(index))


def _plan():
    return {"mode": "blueprint", "ops": [], "blueprint": [], "diagnostics": {},
            "rationale": ""}


def _proposal(store, status="pending", decided_at="", batch="b1"):
    pid = T.save_proposal(store, batch, _plan())["proposal_id"]
    if status != "pending" or decided_at:
        with store.transaction():
            store._conn.execute("UPDATE tidy_proposals SET status=?, decided_at=? "
                                "WHERE proposal_id=?", (status, decided_at, pid))
    return pid


def _set_progress(store, pid, message="重建方案已生成（未落库）", done=634, total=634):
    store.set_kv(TP.KEY, {
        "running": False, "phase": "done", "phase_label": "已完成",
        "done": done, "total": total, "elapsed_ms": 922487,
        "started_at": "2026-12-05T15:00:00Z", "message": message,
        "detail": "组装落库 0/%d：序列化方案 JSON" % total, "degraded": False,
        "proposal_id": pid, "error": None, "unit": "个操作",
        "updated_ts": 1796483861.27, "ts": 1796483861.27})


# ---------------------------------------------------------------- A：落库状态校正
def test_accepted_proposal_corrects_stale_kv_message(store):
    """真机缺陷：accepted 后旧 kv 的「未落库」必须在下一次 GET 就被真实计数文案取代。"""
    _seed(store, 3)
    pid = _proposal(store, "accepted", "2026-12-05T15:31:08Z")
    _set_progress(store, pid)
    data = TP.view(store)
    assert data["landed"]["status"] == "accepted"
    assert (data["landed"]["chapters"], data["landed"]["sections"],
            data["landed"]["entries"]) == (1, 1, 3)
    assert data["landed"]["proposal_id"] == pid
    assert data["message"] == "已落库：1 章 / 1 节 / 3 条"
    assert "未落库" not in data["message"]
    assert data["detail"] == "组装落库 0/634：序列化方案 JSON", "文案校正不得篡改 detail"
    assert data["unit"] == "个操作"


def test_pending_proposal_is_explicitly_not_landed(store):
    """反向撒谎也要纠正：旧 kv 写「全量重建已落库」，方案其实还 pending。"""
    _seed(store, 1)
    pid = _proposal(store, "pending")
    _set_progress(store, pid, message="全量重建已落库")
    data = TP.view(store)
    assert data["landed"]["status"] == "pending"
    assert data["message"] == "方案已生成，待审阅（尚未落库）"


def test_newer_accepted_proposal_supersedes_old(store):
    _seed(store, 2)
    old = _proposal(store, "accepted", "2026-12-05T10:00:00Z")
    new = _proposal(store, "accepted", "2026-12-05T15:31:08Z")
    _set_progress(store, old)
    data = TP.view(store)
    assert data["landed"]["status"] == "superseded"
    assert data["landed"]["superseded_by"] == new
    assert data["message"] == "已被新方案 %s 取代" % new


def test_unknown_proposal_falls_back_to_latest_accepted(store):
    """旧 kv/清理场景：progress 指向的方案记录不存在，但库里已有 accepted ⇒ 按已落库报。"""
    _seed(store, 1)
    pid = _proposal(store, "accepted", "2026-12-05T15:31:08Z")
    _set_progress(store, "tidy-gone", message="重建方案已生成（未落库）")
    data = TP.view(store)
    assert data["landed"]["status"] == "accepted"
    assert data["landed"]["proposal_id"] == pid
    assert data["message"] == "已落库：1 章 / 1 节 / 1 条"


def test_view_is_readonly_and_exposes_landed(store):
    _seed(store, 1)
    pid = _proposal(store, "pending")
    _set_progress(store, pid)
    writes, original = [], store.set_kv

    def _record(key, value):
        writes.append(key)
        return original(key, value)

    store.set_kv = _record
    data = TP.view(store)
    assert writes == [], "GET 校正文案只读，不得回写 kv"
    assert "unit" in data and "landed" in data
    assert TP.view(store)["landed"] is None if not store.get_kv(TP.KEY) else True


def test_fresh_store_has_unit_and_no_landed(store):
    data = TP.view(store)
    assert data["landed"] is None
    assert data["unit"] == "项"
    assert data["message"] == "尚未运行过全量重建"


def test_landed_requires_store_and_never_raises_on_fake():
    assert RL.landed(None) is None
    assert TP.view(_KVStore())["landed"] is None, "替身 store 无方案表时不得抛异常"


# ---------------------------------------------------------------- B：按条目/操作计数
def test_blueprint_progress_counts_entries_not_batches(monkeypatch):
    rows = [{"entry_id": "e%d" % i, "type_id": "intimate"} for i in range(120)]
    monkeypatch.setattr(T, "candidates", lambda docs, limit=600: (rows, 0))
    store = _KVStore()
    prog = TP.Progress(store)
    total = TP.begin_blueprint(prog, [], {"tidy": {"blueprint_batch": 40}})
    assert total == 120 and prog.total == 120 and prog.unit == "条"
    assert "按条目" in prog.message
    hook = TP.blueprint_hook(prog)
    hook(0, 3, 40, 120)
    snap1 = dict(store.kv[TP.KEY])
    hook(1, 3, 40, 120)
    snap2 = dict(store.kv[TP.KEY])
    hook(2, 3, 40, 120)
    snap3 = dict(store.kv[TP.KEY])
    assert (snap1["done"], snap2["done"], snap3["done"]) == (0, 40, 80)
    assert "第 2/3 批" in snap2["detail"] and "候选条目 41–80" in snap2["detail"]
    hook(3, 3)
    final = dict(store.kv[TP.KEY])
    assert final["done"] == final["total"] == 120
    assert final["unit"] == "条"


def test_begin_and_finish_persist_same_unit():
    store = _KVStore()
    prog = TP.Progress(store)
    TP.begin_persist(prog, 634)
    kv = dict(store.kv[TP.KEY])
    assert kv["phase"] == "persist" and kv["phase_label"] == "组装落库"
    assert kv["total"] == 634 and kv["unit"] == "个操作"
    assert "进入下一阶段，进度改为按操作计数" in kv["detail"]
    TP.finish_persist(prog, 634, landed=False)
    kv = dict(store.kv[TP.KEY])
    assert kv["done"] == kv["total"] == 634
    assert kv["detail"].startswith("组装落库 634/634：完成")
    assert "0/634" not in kv["detail"], "收尾 detail 必须写最终步，不许停在 0/634"
    assert "未落库" in kv["message"]


def test_run_full_preview_final_progress_consistent(store, monkeypatch):
    """apply=False 收尾：done=total=操作数，detail 是最终步，文案由 landed 定为待审阅。"""
    _seed(store, 1)
    prog = TP.Progress(store)
    ops = [{"kind": "create_chapter", "chapter_id": "c%d" % i, "title": "章%d" % i}
           for i in range(3)]

    async def fake_blueprint(*args, on_batch=None, on_stage=None, **kwargs):
        return {"mode": "blueprint", "ops": ops, "blueprint": [], "diagnostics": {},
                "rationale": ""}

    async def fake_semantic(*args, **kwargs):
        return {"mode": "none", "ops": [], "diagnostics": {}}

    monkeypatch.setattr(R, "_read_docs", lambda *a, **k: ([], [], [], {}))
    monkeypatch.setattr(R, "semantic_plan", fake_semantic)
    monkeypatch.setattr(R, "blueprint_plan", fake_blueprint)
    monkeypatch.setattr(T, "candidates", lambda docs, limit=600: ([], 0))
    asyncio.run(R.run_full(store, [], {}, None, apply=False, progress=prog))
    data = TP.view(store)
    assert data["done"] == data["total"] == 3
    assert data["detail"].startswith("组装落库 3/3：完成")
    assert data["phase"] == "done"
    assert data["landed"]["status"] == "pending"
    assert data["message"] == "方案已生成，待审阅（尚未落库）"
    assert data["unit"] == "个操作"


# ---------------------------------------------------------------- 前端契约
UI_STUB = """
export function esc(v) { return String(v == null ? "" : v).replace(/&/g, "&amp;")
  .replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
"""

HARNESS = """
const mod = await import("./views/full/progress.js");
const bar = mod.barHtml({ done: 12, total: 100, unit: "个操作" });
const card = mod.progressHtml({ phase: "done", phase_label: "已完成", done: 51, total: 51,
  unit: "条", message: "已落库：51 章 / 128 节 / 330 条", landed: { status: "accepted" },
  elapsed_ms: 1000, updated_ts: 0, running: false });
const sup = mod.progressHtml({ phase: "done", phase_label: "已完成", done: 634, total: 634,
  unit: "个操作", message: "已被新方案 tidy-new 取代", landed: { status: "superseded",
  superseded_by: "tidy-new" }, elapsed_ms: 1, updated_ts: 0, running: false });
console.log(JSON.stringify({ bar: bar, card: card, sup: sup }));
"""


def _read(rel):
    return (PAGES / rel).read_text(encoding="utf-8")


def test_frontend_bar_shows_unit_and_landed_message(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过前端渲染契约")
    files = {"views/full/progress.js": _read("views/full/progress.js"), "ui.js": UI_STUB}
    for rel, content in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run([node, "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert "已处理 12 / 100 个操作（12%）" in result["bar"]
    assert "已落库：51 章 / 128 节 / 330 条" in result["card"]
    assert "本阶段单位：条" in result["card"]
    assert "已被新方案 tidy-new 取代" in result["sup"]
    assert "当前库已由新方案 tidy-new 落库" in result["sup"]


def test_full_js_prefers_landed_message_and_routes_unchanged():
    text = _read("views/full.js")
    assert "landed" in text and "landed.message" in text, "full.js 必须渲染校正后的落库文案"
    assert len(set(PanelApi._ROUTE_SPEC.split("|"))) == 39, "路由总数必须是 39 条（v1.2.0 分享库 +3）"
