# -*- coding: utf-8 -*-
"""v32 面板前端契约：注入库四层树触发词 / 全量重建进度轮询 / 空状态误报修复 / 诊断 v31 字段。

前端没有 DOM 测试框架：这里用「源码结构断言 + 最小 DOM 桩下 Node 真跑纯渲染函数」两层证据。
"""
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from core.panel_api import PanelApi

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / "persona_completion"
VIEWS = PAGES / "views"


def _read(rel):
    return (PAGES / rel).read_text(encoding="utf-8")


def _slice_function(text, name):
    """截取顶层函数体（从 'function name(' 到下一行行首的 '}'），用于断言某分支不含禁词。"""
    match = re.search(r"\n(?:export )?function " + re.escape(name) + r"\(", text)
    assert match, "找不到函数 " + name
    start = match.start() + 1
    end = text.find("\n}\n", start)
    assert end > 0, "函数 " + name + " 未以行首 } 结束"
    return text[start:end]


def test_tidy_view_is_split_under_line_limit():
    """tidy.js 399 行是硬上限：v32 必须先拆成视图 + 蓝图详情两个模块，且都 ≤400 行。"""
    view = _read("views/tidy.js")
    detail = _read("views/tidy/blueprint.js")
    assert len(view.splitlines()) <= 400, "views/tidy.js 超过 400 行"
    assert len(detail.splitlines()) <= 400, "views/tidy/blueprint.js 超过 400 行"
    assert 'from "./tidy/blueprint.js"' in view, "tidy.js 必须从拆出的蓝图模块导入"
    assert "export function renderProposal" in detail and "export function emptyHtml" in view
    # 拆出后页面路由/面板菜单不新增：蓝图模块不是视图，不进 app.js 的 VIEWS。
    app = _read("app.js")
    assert "blueprint" not in app, "蓝图详情模块不得注册为新面板视图"
    for needle in ("degradeBanner", "部分批次超时", "未降级", "方案未生成"):
        assert needle in view, "tidy.js 缺失败可见性契约：" + needle
    # v39 诚实口径：有 LLM 产出时不得出现「降级为机械整理 / 未使用 LLM」这类误导。
    assert "Jev 判定不可用" not in view and "未使用 LLM 语义整理" not in view


def test_library_tree_renders_four_layer_trigger_chips():
    """注入库四层树：每层节点都渲染该层自己的触发词 chips + 计数；空层显示占位。"""
    text = _read("views/library.js")
    for needle in ("种类触发词", "章触发词", "节触发词", "条目触发词"):
        assert needle in text, "四层树缺触发词层标签：" + needle
    assert "function triggerChips(" in text, "缺少逐层触发词渲染函数"
    assert "无（该层未配置触发词）" in text, "空层必须显示占位而不是留白"
    assert "（该种类暂无章）" in text and "（本章暂无节）" in text and "（本节暂无条目）" in text
    assert "layer_scores" in text and "trigger_hits" in text, "命中分数/命中词来自候选字段"
    assert "字" in text and "badge(count" in text, "条目/章必须显示字数与计数"
    assert '"panel/library"' in text and '"panel/entry' in text, "数据仍走既有路由"


def test_full_view_polls_progress_and_fixes_empty_state():
    """进度条：契约字段 + 四阶段 + 2s 轮询既有 GET；空状态不得误报「方案未生成」。"""
    text = _read("views/full.js")
    progress_text = _read("views/full/progress.js")   # v36 进度渲染拆到子目录模块
    combined = text + progress_text
    for field in ("phase", "phase_label", "done", "total", "elapsed_ms", "started_at",
                  "message", "degraded", "proposal_id", "error", "detail", "updated_ts"):
        assert field in combined, "进度渲染缺契约字段：" + field
    for phase in ("parse", "blueprint", "judge", "persist"):
        assert '["' + phase + '"' in combined or '"' + phase + '"' in combined, "四阶段缺：" + phase
    assert "POLL_MS = 2000" in text, "运行中必须每 2 秒轮询"
    assert 'apiGet("panel/tidy")' in text, "轮询必须走既有 GET panel/tidy（不新增路由）"
    assert "clearInterval(pollTick)" in text, "done/failed 必须停止轮询"
    assert "fmtDuration" in text and "已耗时" in text, "elapsed_ms 必须转成本地可读时长"
    assert "createTicker" in text and "shouldTick" in text, "v36 必须有 1s 本地重绘计时器"
    assert "stopProgressTick()" in text, "done/failed 必须停掉本地计时器"
    idle = _slice_function(text, "idleHtml")
    assert "本次未发起重建" in idle, "空状态必须说明本次未发起重建"
    assert "已有 " in idle and "条待审阅方案" in idle, "有空状态时必须提示既有待审方案数"
    assert "去整理审阅" in idle and 'goTab("tidy")' in text, "提示后必须能跳到整理审阅（不新增路由）"
    assert "方案未生成" not in idle, "无本次结果的分支不得渲染「方案未生成」"
    empty_plan = _slice_function(text, "emptyPlanHtml")
    assert "方案未生成" in empty_plan, "仅「本次运行 0 操作」分支保留失败文案"
    for needle in ("finally", "setBusy(false)", "生成重建方案失败", "未产出可用语义方案"):
        assert needle in text, "full.js 缺失败可见性契约：" + needle


def test_diagnostics_renders_v31_injection_fields_compact():
    text = _read("views/diagnostics.js")
    for field in ("judge_mode", "type_id", "budget", "judge_ms", "fill_ms",
                  "batches", "questions", "payload_bytes", "skipped"):
        assert field in text, "诊断页缺 v31 字段：" + field
    assert "injectionTableHtml" in text and "table-wrap" in text and "compact" in text
    assert "INJECT_COLUMNS" in text, "列定义集中管理，便于紧凑表格裁列"


def test_no_new_routes_and_all_calls_registered():
    assert len(PanelApi._ROUTE_SPEC.split("|")) == 39, "路由总数必须是 39 条（v1.2.0 分享库 +3）"
    registered = set()
    for item in PanelApi._ROUTE_SPEC.split("|"):
        path, method, _name, _desc = item.split()
        endpoint = ("panel" + path).replace("//", "/").lstrip("/")
        registered.add((endpoint, method.upper()))
    calls = set()
    for path in PAGES.rglob("*.js"):
        for verb, called in re.findall(r'api(Get|Post)\(\s*"([^"?#]+)', path.read_text(encoding="utf-8")):
            calls.add((called, verb.upper()))
    missing = sorted(item for item in calls if item not in registered)
    assert not missing, "前端调用了未注册接口：%r" % (missing,)


# ---------------------------------------------------------------- Node 真跑（最小 DOM 桩）

UI_STUB = """
export function esc(v) { return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
const NODES = {};
export function $(id) { if (!NODES[id]) NODES[id] = { id: id, innerHTML: "", className: "", textContent: "", dataset: {}, addEventListener: function () {} }; return NODES[id]; }
export function toast(message, isError) { return [!!isError, String(message)]; }
export function tip() { return ""; }
export function confirmDo() { return false; }
export function num(v) { return v == null ? "—" : String(v); }
export function badge(text) { return String(text == null ? "" : text); }
export function typeName(id) { return id; }
export const state = { types: [{ type_id: "t-a", name: "种类甲" }, { type_id: "t-b", name: "种类乙" }] };
export const HANDLERS = {};
export function delegate(root, actions) { Object.assign(HANDLERS, actions); }
export function goTab() { return true; }
export function fmtTime(v) { return String(v || "—"); }
export function fmtDuration() { return "0 秒"; }
"""

API_SIMPLE = """
export function apiGet() { return Promise.resolve({}); }
export function apiPost() { return Promise.resolve({}); }
"""

API_STUB = """
import { readFileSync } from "node:fs";
const PAYLOAD = JSON.parse(readFileSync("./payload.json", "utf8"));
export function apiGet() { return Promise.resolve(PAYLOAD); }
export function apiPost() { return Promise.resolve({}); }
"""

LIBRARY_HARNESS = """
const view = (await import("./views/library.js")).default;
const root = { innerHTML: "", addEventListener: function () {}, querySelectorAll: function () { return []; } };
view.mount(root);
await view.refresh();
const ui = await import("./ui.js");
ui.HANDLERS["toggle-section"]({ dataset: { key: "s1" } });
const { $ } = ui;
console.log(JSON.stringify({ body: $("lib-body").innerHTML }));
"""

LIBRARY_PAYLOAD = {
    "type_id": None, "chapter_id": None, "section_id": None, "total": 3,
    "trigger_maps": {"types": {"t-a": ["亲密", "边界"]}},
    "chapters": [
        {"chapter_id": "c1", "type_id": "t-a", "title": "章一", "order": 1, "triggers": ["称呼"]},
        {"chapter_id": "c2", "type_id": "t-a", "title": "章二", "order": 2, "triggers": []},
    ],
    "sections": [
        {"section_id": "s1", "chapter_id": "c1", "title": "节一", "sort_order": 1, "triggers": ["昵称"]},
    ],
    "entries": [
        {"entry_id": "e1", "type_id": "t-a", "chapter_id": "c1", "section_id": "s1",
         "title": "条目一", "chars": 12, "triggers": ["宝宝"],
         "layer_scores": {"type": 0.8, "chapter": 0.6, "section": 0.4, "entry": 0.2},
         "trigger_hits": ["宝宝"]},
        {"entry_id": "e2", "type_id": "t-a", "chapter_id": "c1",
         "title": "章默认节条目", "chars": 5, "triggers": []},
    ],
}


def _node_or_skip():
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过前端渲染契约")
    return node


def _run(tmp_path, files, harness, payload=None):
    for rel, content in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    if payload is not None:
        (tmp_path / "payload.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(harness, encoding="utf-8")
    proc = subprocess.run([_node_or_skip(), "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_library_tree_html_shows_each_layer_triggers(tmp_path):
    result = _run(tmp_path, {
        "views/library.js": _read("views/library.js"),
        "ui.js": UI_STUB,
        "api.js": API_STUB,
    }, LIBRARY_HARNESS, LIBRARY_PAYLOAD)
    html = result["body"]
    for needle in ("种类触发词", "章触发词", "节触发词", "条目触发词",
                   "亲密", "边界", "称呼", "昵称", "宝宝",
                   "12 字", "命中分", "2 章", "（该种类暂无章）", "（该层未配置触发词）"):
        assert needle in html, "四层树 HTML 缺：%s" % needle


FULL_HARNESS = """
globalThis.document = { addEventListener() {}, getElementById() { return null; },
  querySelectorAll() { return []; }, querySelector() { return null; } };
globalThis.window = { location: { pathname: "" }, addEventListener() {}, dispatchEvent() { return true; } };
globalThis.CustomEvent = class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } };
const full = await import("./views/full.js");
const idle = full.idleHtml({ phase: "done", message: "尚未运行过全量重建" }, 2);
const idle0 = full.idleHtml({ phase: "done", message: "尚未运行过全量重建" }, 0);
const steps = full.stepsHtml({ phase: "blueprint", running: true, total: 10, done: 4, elapsed_ms: 65000 });
const progress = full.progressHtml({ running: true, phase: "judge", phase_label: "语义裁决", done: 3,
  total: 10, elapsed_ms: 125000, started_at: "2026-12-05T10:00:00Z", message: "正在裁决", degraded: false,
  proposal_id: null, error: null });
console.log(JSON.stringify({ idle: idle, idle0: idle0, steps: steps, progress: progress,
  durations: [full.fmtDuration(3000), full.fmtDuration(65000), full.fmtDuration(3700000)] }));
"""


def test_full_progress_and_idle_state_render(tmp_path):
    result = _run(tmp_path, {"views/full.js": _read("views/full.js"),
                              "views/full/progress.js": _read("views/full/progress.js"),
                              "api.js": API_SIMPLE, "ui.js": UI_STUB}, FULL_HARNESS)
    assert "本次未发起重建" in result["idle"] and "已有 2 条待审阅方案" in result["idle"]
    assert "去整理审阅" in result["idle"]
    assert "方案未生成" not in result["idle"], "无结果空状态不得渲染「方案未生成」"
    assert "当前没有待审阅的整理方案" in result["idle0"]
    for needle in ("生成蓝图", "step active", "step done"):
        assert needle in result["steps"], "步骤条缺：%s" % needle
    for needle in ("语义裁决", "3 / 10", "已耗时 2 分 5 秒", "已耗时 2 分 5 秒"):
        assert needle in result["progress"], "进度卡缺：%s" % needle
    assert result["durations"] == ["3 秒", "1 分 5 秒", "1 小时 1 分"], result["durations"]


DIAG_HARNESS = """
const mod = await import("./views/diagnostics.js");
const html = mod.injectionTableHtml([{ ts: "2026-12-05T10:00:00Z", window: "umo/abc/def",
  injected: true, reason: "injected", candidates: 24, entries: 8, chars: 981,
  judge_mode: "choice", type_id: "t-a", budget: 2000, judge_ms: 12, fill_ms: 3,
  batches: 1, questions: 2, payload_bytes: 2374, skipped: 5 }]);
const empty = mod.injectionTableHtml([], "暂无注入判定记录");
console.log(JSON.stringify({ html: html, empty: empty }));
"""


def test_diagnostics_injection_table_shows_v31_fields(tmp_path):
    result = _run(tmp_path, {"views/diagnostics.js": _read("views/diagnostics.js"), "ui.js": UI_STUB,
                              "api.js": API_SIMPLE}, DIAG_HARNESS)  # noqa: E501
    html = result["html"]
    for needle in ("judge_mode", "type_id", "budget", "judge_ms", "fill_ms", "batches",
                   "questions", "payload_bytes", "skipped", "choice", "2374", "table-wrap",
                   "compact", "2000"):
        assert needle in html, "注入记录紧凑表缺：%s" % needle
    assert "暂无注入判定记录" in result["empty"]


# ---------------------------------------------------------------- v39 诚实文案（LLM 蓝图 vs 机械整理）

RENDER_STUB = """
export function charsOf(ids, map) {
  return ids.reduce(function (sum, id) { return sum + String((map[id] || {}).text || "").length; }, 0);
}
export function entryHtml(id) { return '<div class="entry">' + id + "</div>"; }
export function triggerLine() { return ""; }
"""

TIDY_HONESTY_HARNESS = """
import { readFileSync } from "node:fs";
const CASES = JSON.parse(readFileSync("./payload.json", "utf8"));
const mod = await import("./views/tidy.js");
const out = {};
for (const name of Object.keys(CASES)) {
  const item = CASES[name];
  out[name] = { banner: mod.degradeBanner(item), html: mod.renderProposal(item) };
}
console.log(JSON.stringify(out));
"""

TIDY_DOM_HARNESS = """
import { readFileSync } from "node:fs";
const PAYLOAD = JSON.parse(readFileSync("./payload.json", "utf8"));
const ELS = {};
globalThis.document = { getElementById(id) { if (!ELS[id]) ELS[id] = { id: id, innerHTML: "" }; return ELS[id]; } };
const tidy = (await import("./views/tidy.js")).default;
const root = { innerHTML: "", addEventListener() {}, querySelectorAll() { return []; } };
tidy.mount(root);
await tidy.refresh();
console.log(JSON.stringify({ body: ELS["tidy-body"].innerHTML }));
"""

_TIDY_TIDY = {"mode": "blueprint", "provider": "chat", "model": "", "candidates_unique": 439,
              "batches": 11, "batch_size": 40, "token_estimate": 888034,
              "blueprint_chapters": 48, "blueprint_sections": 137, "blueprint_entries": 365,
              "ops": 623, "duration_ms": 643258}
_PREVIEW_BLUEPRINT = {"mode": "blueprint", "total": 623,
                      "rows": [{"index": 0, "kind": "create_chapter", "checked": True, "title": "章一"}],
                      "blueprint": [{"type_id": "intimate", "title": "边界与亲密",
                                     "sections": [{"title": "称呼", "entry_ids": ["e1"]}]}]}
# 真机后端 note 在蓝图模式仍会误写成「已降级为机械路径」，前端必须忽略它。
_BAD_BACKEND_NOTE = "本次未做语义整理（部分批次失败（llm_timeout），已按成功批次出蓝图），已降级为机械路径：结构分节 + 去重"

_PARTIAL_ITEM = {
    "proposal_id": "tidy-9afb8ad82192", "batch_id": "2026-12-05T14:27:52Z", "source": "blueprint",
    "created_at": "2026-12-05T14:27:52Z",
    "report": {"files": 48, "parsed": 439, "duration_ms": 643258, "semantic": "blueprint",
               "note": _BAD_BACKEND_NOTE,
               "tidy": dict(_TIDY_TIDY, degrade_code="llm_timeout",
                            degrade_reason="部分批次失败（llm_timeout），已按成功批次出蓝图")},
    "preview": _PREVIEW_BLUEPRINT,
}
_MECHANICAL_ITEM = {
    "proposal_id": "tidy-mech", "batch_id": "", "source": "mechanical",
    "created_at": "2026-12-05T14:27:52Z",
    "report": {"semantic": "none", "degraded": True, "note": _BAD_BACKEND_NOTE,
               "tidy": {"provider": "", "model": "", "candidates_unique": 10, "batches": 0,
                        "degrade_code": "no_chat_provider",
                        "degrade_reason": "未启用文本生成 provider，本次只做判定不改写"}},
    "preview": {"mode": "mechanical", "total": 1, "blueprint": [],
                "rows": [{"index": 0, "kind": "create_section", "checked": True, "title": "节一"}]},
}
_FAILED_ITEM = {
    "proposal_id": "tidy-fail", "batch_id": "", "source": "none",
    "created_at": "2026-12-05T14:27:52Z",
    "report": {"semantic": "none", "degraded": True,
               "tidy": {"provider": "chat", "model": "", "candidates_unique": 439, "batches": 11,
                        "degrade_code": "llm_timeout",
                        "degrade_reason": "LLM 未产出可用蓝图（llm_timeout）"}},
    "preview": {"mode": "none", "total": 0, "blueprint": [], "rows": []},
}
_GREEN_ITEM = {
    "proposal_id": "tidy-green", "batch_id": "b2", "source": "blueprint",
    "created_at": "2026-12-05T14:27:52Z",
    "report": {"semantic": "blueprint", "tidy": dict(_TIDY_TIDY)},
    "preview": _PREVIEW_BLUEPRINT,
}


def _local_time(iso_value):
    return datetime.fromisoformat(iso_value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")


def test_tidy_banner_says_partial_timeout_not_mechanical_degrade(tmp_path):
    """用户截图主 bug：llm_timeout+chat+已出蓝图时，横幅必须说「部分批次超时/未降级」而非机械整理。"""
    result = _run(tmp_path, {
        "views/tidy.js": _read("views/tidy.js"),
        "views/tidy/blueprint.js": _read("views/tidy/blueprint.js"),
        "ui.js": UI_STUB, "api.js": API_SIMPLE, "lib/render.js": RENDER_STUB,
    }, TIDY_HONESTY_HARNESS, {"partial": _PARTIAL_ITEM, "mechanical": _MECHANICAL_ITEM,
                              "failed": _FAILED_ITEM, "green": _GREEN_ITEM})
    partial = result["partial"]
    banner = partial["banner"]
    assert "部分批次超时（llm_timeout）" in banner, banner
    assert "已按成功批次出蓝图" in banner and "未降级" in banner, banner
    for banned in ("降级为机械整理", "未使用 LLM", "本次未做语义整理"):
        assert banned not in banner, "有 LLM 产出时横幅不得误导：%s" % banned
    html = partial["html"]
    for banned in ("降级为机械", "未使用 LLM", "本次未做语义整理", "机械"):
        assert banned not in html, "蓝图已产出时整页不得出现机械口径：%s" % banned
    assert "仍为 LLM 语义蓝图，未降级" in html, "诊断块口径必须与横幅一致"
    assert "生成于 " + _local_time("2026-12-05T14:27:52Z") in html, "生成于必须取 created_at 并按本机时区渲染"
    assert "[object Object]" not in html, "生成于不得把对象直接拼进字符串"
    # 真·机械路径才允许出现「机械」；也禁止旧的误导短语。
    mech = result["mechanical"]["banner"]
    assert "没有可用的文本生成 provider" in mech and "机械整理" in mech, mech
    assert "已降级为机械整理" not in mech and "本次未使用 LLM 语义整理" not in mech
    assert "未产出 LLM 语义蓝图" in result["mechanical"]["html"]
    # LLM 试过但没产出：不得反过来说「未降级/仍为 LLM 蓝图」
    failed = result["failed"]["banner"]
    assert "未产出可用蓝图" in failed and "退化为机械整理" in failed, failed
    assert "未降级" not in failed and "仍为 LLM 语义蓝图" not in failed, failed
    # 全绿：不渲染横幅
    assert result["green"]["banner"] == ""


def test_tidy_page_dom_render_hides_misleading_banner(tmp_path):
    """DOM 桩真跑 mount+refresh：页面实际 innerHTML 里横幅与「生成于」都不得说谎。"""
    result = _run(tmp_path, {
        "views/tidy.js": _read("views/tidy.js"),
        "views/tidy/blueprint.js": _read("views/tidy/blueprint.js"),
        "ui.js": UI_STUB, "api.js": API_STUB, "lib/render.js": RENDER_STUB,
    }, TIDY_DOM_HARNESS, {"items": [_PARTIAL_ITEM], "total": 1, "health": {}})
    body = result["body"]
    assert "部分批次超时（llm_timeout）" in body and "未降级" in body, body
    for banned in ("降级为机械整理", "降级为机械", "未使用 LLM", "本次未做语义整理", "[object Object]"):
        assert banned not in body, "整理审阅页不得出现：%s" % banned
    assert "生成于 " + _local_time("2026-12-05T14:27:52Z") in body
    assert "边界与亲密" in body and "章一" in body, "DOM 渲染必须仍产出蓝图/ops 正文"
