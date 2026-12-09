# -*- coding: utf-8 -*-
"""v36 进度可见性前端契约：done/total + 当前 detail + 本地走字的「已用 mm:ss（本步已 Xs）」。

前端无 DOM 测试框架：这里用最小 DOM 桩在 Node 里真跑纯渲染/计时模块，再用源码契约锁住
「done/failed 后停掉 1s 计时器」的接线。
"""
import json
import shutil
import subprocess
from pathlib import Path

from core.panel_api import PanelApi

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / "persona_completion"


def _read(rel):
    return (PAGES / rel).read_text(encoding="utf-8")


def _node_or_skip():
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("本机未安装 node，跳过前端渲染契约")
    return node


UI_STUB = """
export function esc(v) { return String(v == null ? "" : v).replace(/&/g, "&amp;")
  .replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
"""

HARNESS = """
const mod = await import("./views/full/progress.js");
let t = 1000000;
const mon = mod.createMonitor(function () { return t; });
const p = { running: true, phase: "blueprint", phase_label: "生成蓝图", done: 1, total: 3,
  elapsed_ms: 60000, updated_ts: 997, detail: "第 2/3 批：候选条目 41–80（共 120）",
  message: "生成蓝图 1/3 批", degraded: false, started_at: null, proposal_id: null, error: null };
const html1 = mon.html(p);
t += 7000;
const html2 = mon.html(p);
const doneHtml = mon.html({ running: false, phase: "done", phase_label: "已完成", done: 3,
  total: 3, elapsed_ms: 120000, updated_ts: 1007, detail: "蓝图 3 批已全部返回",
  message: "重建方案已生成（未落库）", degraded: false, error: null });
let started = 0, cleared = 0;
const ticker = mod.createTicker(function () {}, { ms: 1000,
  setInterval: function () { started += 1; return 7; },
  clearInterval: function () { cleared += 1; } });
const first = ticker.start();
const second = ticker.start();
ticker.stop();
ticker.stop();
console.log(JSON.stringify({ html1: html1, html2: html2, doneHtml: doneHtml,
  started: started, cleared: cleared, first: first, second: second,
  ticking: [mod.shouldTick({ running: true }),
            mod.shouldTick({ phase: "done", running: false }),
            mod.shouldTick({ phase: "failed", running: false })],
  clocks: [mod.fmtClock(65000), mod.fmtClock(3725000)] }));
"""


def _run(tmp_path):
    files = {"views/full/progress.js": _read("views/full/progress.js"), "ui.js": UI_STUB}
    for rel, content in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run([_node_or_skip(), "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_progress_card_shows_done_detail_and_live_seconds(tmp_path):
    """三段信息齐全：已完成 done/total、当前：<detail>、已用 mm:ss（本步已 Xs）。"""
    result = _run(tmp_path)
    html1 = result["html1"]
    assert "已完成 <b>1 / 3" in html1, "进度卡缺「已完成 done/total」"
    assert "当前：<b>第 2/3 批：候选条目 41–80（共 120）" in html1, "进度卡缺「当前：detail」"
    assert "已用 01:03（本步已 0 秒）" in html1, "已用必须 mm:ss 且带本步秒数"
    assert "已耗时 1 分 3 秒" in html1, "本地可读时长保留"
    assert "第 1 步" not in html1


def test_live_seconds_advance_without_new_backend_payload(tmp_path):
    """后端 2s 轮询未到时，界面上的秒数仍每秒走：同一份 progress 7s 后「本步已 7 秒」。"""
    result = _run(tmp_path)
    assert "（本步已 7 秒）" in result["html2"], "同一 payload 下本步秒数没有本地推进"
    assert "已用 01:10" in result["html2"], "updated_ts 外推没有把已用时长续上"
    assert result["clocks"] == ["01:05", "1:02:05"]


def test_done_state_stops_ticking(tmp_path):
    """done/failed 不再是 running ⇒ shouldTick=false，且 html 不再渲染「本步已」，计时器可停。"""
    result = _run(tmp_path)
    assert result["ticking"] == [True, False, False]
    assert "本步已" not in result["doneHtml"], "done 状态不得继续显示本步计时"
    assert "已完成 <b>3 / 3" in result["doneHtml"]
    assert result["started"] == 1 and result["cleared"] == 1, "重复 start 不得叠加计时器"
    assert result["first"] is True and result["second"] is False


def test_full_view_wires_ticker_and_stops_on_done():
    """源码契约：views/full.js 运行中启动 1s 重绘，done/failed 分支停计时器。"""
    text = _read("views/full.js")
    for needle in ("createMonitor()", "createTicker(redrawProgress)", "renderProgress(",
                   "monitor.html(liveProgress)", "shouldTick(", "stopProgressTick()"):
        assert needle in text, "full.js 缺 v36 进度接线：" + needle
    assert len(set(PanelApi._ROUTE_SPEC.split("|"))) == 39, "路由总数必须是 39 条（v1.2.0 分享库 +3）"
