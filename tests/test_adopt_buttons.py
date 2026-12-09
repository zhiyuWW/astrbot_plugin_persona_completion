# -*- coding: utf-8 -*-
"""v45 P4：两个「采纳」入口的副作用必须就地写清（追加 vs 清空重建）。

用户踩坑：把整理审阅页的「全部采纳」（只追加/合并进现有注入库，非破坏）与全量重建页的
「采纳并落库」（先归档、再清空现有注入库重建，破坏性）当成同一件事，采纳成功后才发现库是空的。
本测试锁死四件事：
① 只改可见文字 —— 按钮 id / data-act / handler 名 / 路由 / 请求体一律不动；
② 两个按钮标签分别写明「追加，不清空」与「清空」；旁边各有一行小字说明副作用差别；
③ 两个确认框（页内 confirmDo，不是 window.confirm）第一句先交代清不清空；
④ A 的数字口径（真实 op 总数 / 列表可见的默认勾选数 / 前 500 条截断）保持 v44 的写法，且文案不含「机械」。

两层证据，沿用 test_review_type_labels.py 的做法：源码结构断言 + 最小 DOM 桩下 Node 真跑
mount/refresh/点击，拿到实际渲染出的标签、提示与 confirmDo 收到的文案。
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / "persona_completion"


def _read(rel):
    return (PAGES / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 源码结构层

def test_buttons_keep_ids_handlers_and_routes():
    """只改可见文字：id / data-act / handler / 路由 / 请求体全部保持原样。"""
    blueprint = _read("views/tidy/blueprint.js")
    view = _read("views/tidy.js")
    full = _read("views/full.js")
    assert 'data-act="accept-all"' in blueprint, "整理审阅页主按钮的 data-act 不得改"
    assert '"accept-all": function () { acceptAll(); },' in view, "accept-all 事件绑定不得改"
    assert 'panel/tidy/decide' in view and 'decide("accept", null);' in view, "追加落库仍走原路由与 handler"
    assert 'data-act="adopt"' in full, "全量重建页按钮的 data-act 不得改"
    assert 'if (act === "adopt") { event.preventDefault(); adoptRebuild(); }' in full
    assert 'panel/rebuild/full/adopt' in full and "{ confirm: true }" in full, "清库重建仍走原路由与 confirm 体"
    from core.panel_api import PanelApi
    assert len(PanelApi._ROUTE_SPEC.split("|")) == 39, "路由总数现在是 39 条（v1.2.0 新增分享库 3 条）"


def test_pages_use_confirmdo_not_native_dialogs():
    """页内确认框（confirmDo）不变；pages/ 下不得出现 window.confirm 或裸 alert。"""
    for path in sorted(PAGES.rglob("*.js")):
        text = path.read_text(encoding="utf-8")
        assert "window.confirm" not in text, "pages/ 下 window.confirm 必须保持 0：%s" % path
        assert not re.search(r"(?<![.\w])alert\s*\(", text), "pages/ 下不得用 alert：%s" % path


# ---------------------------------------------------------------- Node 真跑层

UI_CONFIRM_STUB = """
export * from "./ui_real.js";
export const CONFIRMS = [];
export function confirmDo(message) { CONFIRMS.push(String(message)); return Promise.resolve(false); }
"""

API_STUB = """
import { readFileSync } from "node:fs";
const PAYLOAD = JSON.parse(readFileSync("./payload.json", "utf8"));
export function apiGet() { return Promise.resolve(PAYLOAD.tidy); }
export function apiPost() { return Promise.resolve({}); }
"""

HARNESS = """
import { readFileSync } from "node:fs";
const PAYLOAD = JSON.parse(readFileSync("./payload.json", "utf8"));

// 最小 DOM 桩：mount / refresh / 点击 用到的接口（与 test_review_type_labels.py 同款写法）。
const CHECKBOXES = [];
const ELS = {};
function makeEl(id) {
  return {
    id: id, innerHTML: "", textContent: "", className: "", dataset: {}, listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    querySelectorAll(selector) { return selector === ".op-ck" ? CHECKBOXES : []; },
    querySelector() { return null; },
  };
}
globalThis.document = {
  body: makeEl("body"),
  createElement(tag) { return makeEl(tag); },
  getElementById(id) { if (!ELS[id]) ELS[id] = makeEl(id); return ELS[id]; },
  addEventListener() {}, removeEventListener() {},
  querySelectorAll() { return []; },
};
globalThis.window = { addEventListener() {}, dispatchEvent() { return true; } };
globalThis.CustomEvent = class {
  constructor(type, options) { this.type = type; this.detail = options && options.detail; }
};

const ui = await import("./pages/ui.js");
const tidy = await import("./pages/views/tidy.js");
const full = await import("./pages/views/full.js");
const out = {};
function mountRoot() {
  return {
    innerHTML: "", dataset: {}, listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    querySelectorAll() { return []; },
    contains() { return true; },
  };
}
function fire(root, act) {
  (root.listeners.click || []).forEach(function (fn) {
    fn({ target: { closest: function () { return { dataset: { act: act } }; } }, preventDefault: function () {} });
  });
}
function pick(html, pattern) {
  const hit = String(html || "").match(pattern);
  return hit ? hit[1] : "";
}

// ① 整理审阅页：真跑 mount + refresh，拿到按钮标签与旁边小字，再点一次拿 confirmDo 文案。
PAYLOAD.item.preview.rows.forEach(function (row) {
  CHECKBOXES.push({ checked: !!row.checked, dataset: { index: String(row.index) } });
});
const tidyRoot = mountRoot();
tidy.default.mount(tidyRoot);
await tidy.default.refresh();
out.appendLabel = pick(ELS["tidy-body"].innerHTML, /data-act="accept-all">([^<]*)</);
out.appendHint = pick(ELS["tidy-body"].innerHTML, /data-hint="adopt-append">([^<]*)</);
fire(tidyRoot, "accept-all");
await new Promise(function (resolve) { setTimeout(resolve, 30); });
out.appendConfirm = ui.CONFIRMS[0] || "";

// ② 全量重建页：真跑 mount，拿到按钮标签与旁边小字，再点一次拿 confirmDo 文案。
const fullRoot = mountRoot();
full.default.mount(fullRoot);
out.clearLabel = pick(fullRoot.innerHTML, /data-act="adopt">([^<]*)</);
out.clearHint = pick(fullRoot.innerHTML, /data-hint="adopt-clear">([^<]*)</);
fire(fullRoot, "adopt");
await new Promise(function (resolve) { setTimeout(resolve, 30); });
out.clearConfirm = ui.CONFIRMS.filter(function (text) {
  return String(text).indexOf("会先归档并清空现有注入库") === 0;
})[0] || "";
out.confirmCount = ui.CONFIRMS.length;
console.log(JSON.stringify(out));
"""


def _truncated_rows():
    """后端 preview(max_rows=500) 的真实形态：总量 634，只下发前 500 行，前 159 行是默认勾选的结构项。"""
    rows = []
    for index in range(500):
        section = index < 159
        rows.append({"index": index, "kind": "create_section" if section else "create",
                     "checked": section,
                     "title": ("结构项%d" % index) if section else ("条目%d" % index),
                     "entry_ids": [] if section else ["e%d" % index]})
    return rows


ITEM = {
    "proposal_id": "tidy-adopt-v45", "batch_id": "b45", "source": "blueprint",
    "created_at": "2026-12-05T10:00:00Z",
    "report": {"semantic": "blueprint", "tidy": {"mode": "blueprint", "ops": 634}},
    "preview": {"mode": "blueprint", "total": 634, "rows": _truncated_rows(), "blueprint": []},
}


def _node_or_skip():
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过采纳按钮真跑契约")
    return node


def _run(tmp_path):
    shutil.copytree(PAGES, tmp_path / "pages")
    (tmp_path / "pages" / "ui_real.js").write_text(_read("ui.js"), encoding="utf-8")
    (tmp_path / "pages" / "ui.js").write_text(UI_CONFIRM_STUB.strip(), encoding="utf-8")
    (tmp_path / "pages" / "api.js").write_text(API_STUB.strip(), encoding="utf-8")
    (tmp_path / "payload.json").write_text(
        json.dumps({"item": ITEM, "tidy": {"items": [ITEM], "total": 1, "health": {}}},
                   ensure_ascii=False), encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run([_node_or_skip(), "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_adopt_buttons_copy_disambiguates_append_vs_clear(tmp_path):
    """真跑渲染：两个按钮标签、旁边小字、两个确认框都写清「追加」还是「清空」，且不含「机械」。"""
    result = _run(tmp_path)
    append_label = result["appendLabel"]
    clear_label = result["clearLabel"]
    assert "追加" in append_label and "不清空" in append_label, "追加按钮可见文字必须写明追加、不清空：%r" % append_label
    assert "清空" in clear_label, "清空重建按钮可见文字必须写明清空：%r" % clear_label
    assert "追加" in result["appendHint"] and "清空" in result["appendHint"], result["appendHint"]
    assert "清空" in result["clearHint"] and "追加" in result["clearHint"], result["clearHint"]
    for text in (append_label, clear_label, result["appendHint"], result["clearHint"],
                 result["appendConfirm"], result["clearConfirm"]):
        assert "机械" not in text, "采纳入口文案不得出现禁用词「机械」：%s" % text

    # A（整理审阅）：第一句先说不清空，再讲数字口径 —— v44 的真实总数/可见勾选数/500 条截断不得改坏。
    append_text = result["appendConfirm"]
    assert result["confirmCount"] == 2, "两个按钮各弹一次页内确认框"
    assert append_text.startswith("不会清空现有注入库，只把本方案的 634 个操作追加/合并进去。"), append_text
    assert "落库共 634 个操作" in append_text, append_text
    assert "列表可见的 159 个是当前默认勾选的章/节结构项" in append_text, append_text
    assert "只显示前 500 条" in append_text and "采纳仍按全部 634 条执行" in append_text, append_text
    assert "500 个操作" not in append_text, "不得把被截断的 500 行当落库数：%s" % append_text

    # B（全量重建）：第一句先说是清空，破坏性必须在确认框里先说。
    clear_text = result["clearConfirm"]
    assert clear_text.startswith("会先归档并清空现有注入库"), clear_text
