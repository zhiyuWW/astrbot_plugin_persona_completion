# -*- coding: utf-8 -*-
"""整理审阅页：种类列显示中文名 + 空库风险提示（只提示、不改默认勾选）+ 落库操作数口径。

用户实测两处反馈：
① 章节点前那一列显示 intimate（种类 id）而不是中文名「示例种类 A」；
② 默认只勾章/节结构项，直接「采纳选中」会落出 0 条条目的空库，页面没有任何提示。
前端没有 DOM 测试框架：沿用 test_panel_confirm.py 的做法 —— 源码结构断言 + 最小 DOM 桩下
Node 真跑渲染函数，两层证据都覆盖。
第三处是用户报的口径歧义：后端 preview(max_rows=500) 只下发前 500 行，preview.total 才是真实 op 总数
（真机 634）。确认框曾用 rows.length 说「将落库 500 个操作」，与标题的 634 互相矛盾。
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

def test_chapter_badge_uses_type_name_with_id_fallback():
    """种类列必须走 typeName（中文名优先、拿不到时兜底 id），不得再直接渲染 chapter.type_id。"""
    detail = _read("views/tidy/blueprint.js")
    assert "typeName" in detail, "蓝图模块未使用 ui.js 的 typeName"
    assert 'typeName(chapter.type_id)' in detail, "章节点没有把 type_id 翻成中文名"
    assert re.search(r"badge\(\s*chapter\.type_id\s*\|\|", detail) is None, \
        "仍在直接渲染 chapter.type_id（会显示 intimate）"
    assert '"未分类"' in detail, "空 type_id 必须兜底「未分类」而不是空白"


def test_entry_warning_wired_and_toggles():
    """空库风险提示：初始按默认勾选渲染，并在勾选变化时实时重算。"""
    detail = _read("views/tidy/blueprint.js")
    assert "export function entryWarnHtml" in detail
    assert "tidy-entry-warn" in detail
    assert "0 条条目的空库" in detail and "按方案落库（追加）" in detail
    view = _read("views/tidy.js")
    assert "entryWarnHtml" in view and "updateEntryWarn" in view
    assert 'classList.contains("op-ck")' in view, "勾选变化必须触发提示重算"


# ---------------------------------------------------------------- Node 真跑层

# ui.js 的 confirmDo 换成记录桩：拿到 acceptAll 实际拼出的文案，并 resolve false（取消），
# 避免触发后续落库；覆盖层本身的 DOM 真跑另有 tests/test_panel_confirm.py 覆盖。
# 显式导出的同名符号优先于 export *，所以 views 拿到的 state/toast/esc 仍是真 ui.js 实现。
UI_CONFIRM_STUB = """
export * from "./ui_real.js";
export const CONFIRMS = [];
export function confirmDo(message) { CONFIRMS.push(String(message)); return Promise.resolve(false); }
"""

API_STUB = """
import { readFileSync } from "node:fs";
const PAYLOAD = JSON.parse(readFileSync("./payload.json", "utf8"));
export const TIDY = PAYLOAD.tidy || {};
export function apiGet() { return Promise.resolve(TIDY); }
export function apiPost() { return Promise.resolve({}); }
"""

HARNESS = """
import { readFileSync } from "node:fs";
const PAYLOAD = JSON.parse(readFileSync("./payload.json", "utf8"));

// 最小 DOM 桩：只实现 renderProposal / mount+refresh / 勾选变化事件用到的接口。
const CHECKBOXES = [];
const ELS = {};
function makeEl(id) {
  const el = {
    id: id, innerHTML: "", textContent: "", className: "", dataset: {}, listeners: {},
    addEventListener(type, fn) { (el.listeners[type] = el.listeners[type] || []).push(fn); },
    querySelectorAll(selector) { return selector === ".op-ck" ? CHECKBOXES : []; },
    querySelector() { return null; },
  };
  return el;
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

const ui = await import("./ui.js");
const tidy = await import("./views/tidy.js");
const blueprint = await import("./views/tidy/blueprint.js");
const out = {};
const item = PAYLOAD.item;
const rows = item.preview.rows;

// ① 有中文名 → 显示中文名；无中文名 → 兜底 id；空 type_id → 未分类。
ui.state.types = PAYLOAD.types;
out.namedHtml = tidy.renderProposal(item);
ui.state.types = [];
out.fallbackHtml = tidy.renderProposal(item);
ui.state.types = PAYLOAD.types;
out.emptyTypeHtml = tidy.renderProposal(PAYLOAD.edgeItem);

// ② 纯函数：默认勾选（只有章/节）→ 警告；带上条目 → 消失；方案不含条目创建 → 永不提示。
out.defaultHtml = tidy.renderProposal(item);
out.pureDefault = blueprint.entryWarnHtml(rows, [0, 1]);
out.pureWithEntry = blueprint.entryWarnHtml(rows, [0, 1, 2]);
out.pureNoCreate = blueprint.entryWarnHtml([{ index: 0, kind: "create_chapter", checked: true }], [0]);

// ③ DOM 真跑：mount + refresh 得到初始 HTML，再触发 change 事件看提示是否随勾选实时增减。
rows.forEach(function (row) {
  CHECKBOXES.push({ checked: !!row.checked, dataset: { index: String(row.index) } });
});
const LISTENERS = {};
const root = {
  innerHTML: "", dataset: {},
  addEventListener(type, fn) { (LISTENERS[type] = LISTENERS[type] || []).push(fn); },
  querySelectorAll(selector) { return selector === ".op-ck" ? CHECKBOXES : []; },
  contains() { return true; },
};
tidy.default.mount(root);
await tidy.default.refresh();
out.mountedBody = ELS["tidy-body"].innerHTML;
function fireChange() {
  (LISTENERS.change || []).forEach(function (fn) {
    fn({ target: { classList: { contains: function (cls) { return cls === "op-ck"; } } } });
  });
}
function setEntry(checked) {
  CHECKBOXES.forEach(function (node) {
    if (Number(node.dataset.index) === PAYLOAD.entryIndex) node.checked = checked;
  });
  fireChange();
}
setEntry(false);
out.warnDefault = ELS["tidy-entry-warn"].innerHTML;
out.warnDefaultFlag = tidy.updateEntryWarn(root);
setEntry(true);
out.warnAfterEntryChecked = ELS["tidy-entry-warn"].innerHTML;
out.warnAfterEntryCheckedFlag = tidy.updateEntryWarn(root);
setEntry(false);
out.warnAfterEntryUnchecked = ELS["tidy-entry-warn"].innerHTML;

// ④ 口径一致：切成「真实总数 634 / 列表被截断到 500 行」的方案，检查列表标题与确认框都用真实总数。
const apiMod = await import("./api.js");
apiMod.TIDY.items = [PAYLOAD.truncItem];
await tidy.default.refresh();
out.truncPage = ELS["tidy-body"].innerHTML;
function fireClick(act) {
  (LISTENERS.click || []).forEach(function (fn) {
    fn({
      target: { closest: function () { return { dataset: { act: act } }; } },
      preventDefault: function () {},
    });
  });
}
fireClick("accept-all");
await new Promise(function (resolve) { setTimeout(resolve, 30); });
out.confirmCount = ui.CONFIRMS.length;
out.confirmText = ui.CONFIRMS.length ? ui.CONFIRMS[ui.CONFIRMS.length - 1] : "";
console.log(JSON.stringify(out));
"""

ITEM = {
    "proposal_id": "tidy-ui-1", "batch_id": "b1", "source": "blueprint",
    "created_at": "2026-12-05T10:00:00Z",
    "report": {"semantic": "blueprint", "files": 3, "parsed": 9,
               "tidy": {"mode": "blueprint", "provider": "chat", "model": "m",
                        "candidates_unique": 9, "batches": 1, "batch_size": 40,
                        "blueprint_chapters": 2, "blueprint_sections": 2,
                        "blueprint_entries": 2}},
    "preview": {
        "mode": "blueprint", "total": 4,
        "blueprint": [
            {"type_id": "intimate", "title": "边界与亲密",
             "sections": [{"title": "称呼", "entry_ids": ["e1"]}]},
            {"type_id": "language", "title": "语言自然化",
             "sections": [{"title": "语气", "entry_ids": ["e2"]}]},
        ],
        # 真实默认：章/节结构项勾选，条目创建不勾选（用户看到「默认勾选 175 个」的来源）。
        "rows": [
            {"index": 0, "kind": "create_chapter", "checked": True, "title": "边界与亲密"},
            {"index": 1, "kind": "create_section", "checked": True, "title": "称呼"},
            {"index": 2, "kind": "create", "checked": False, "title": "昵称",
             "entry_ids": ["e1"], "text": "宝宝，过来。"},
            {"index": 3, "kind": "create", "checked": False, "title": "语气",
             "entry_ids": ["e2"], "text": "嗯嗯，好呀。"},
        ],
    },
}

EDGE_ITEM = {
    "proposal_id": "tidy-ui-2", "batch_id": "", "source": "blueprint",
    "created_at": "2026-12-05T10:00:00Z",
    "report": {"semantic": "blueprint", "tidy": {"mode": "blueprint"}},
    "preview": {"mode": "blueprint", "total": 0, "rows": [],
                "blueprint": [{"type_id": "", "title": "未命名章", "sections": []},
                              {"type_id": "deleted-type", "title": "已删种类章", "sections": []}]},
}


def _truncated_rows():
    """后端 preview(max_rows=500) 的真实形态：只下发前 500 行，其中前 159 行是默认勾选的章/节结构项。"""
    rows = []
    for index in range(500):
        section = index < 159
        rows.append({"index": index, "kind": "create_section" if section else "create",
                     "checked": section,
                     "title": ("结构项%d" % index) if section else ("条目%d" % index),
                     "entry_ids": [] if section else ["e%d" % index]})
    return rows


# preview.total=634 是真实 op 总数；rows 只有 500 行（被截断）—— 用户报「500 vs 634」矛盾的来源。
TRUNC_ITEM = {
    "proposal_id": "tidy-ui-trunc", "batch_id": "b2", "source": "blueprint",
    "created_at": "2026-12-05T10:00:00Z",
    "report": {"semantic": "blueprint", "tidy": {"mode": "blueprint", "ops": 634}},
    "preview": {"mode": "blueprint", "total": 634, "rows": _truncated_rows(), "blueprint": []},
}


def _node_or_skip():
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过审阅页前端真跑契约")
    return node


def _run(tmp_path):
    files = {
        "ui_real.js": _read("ui.js"),
        "ui.js": UI_CONFIRM_STUB,
        "api.js": API_STUB,
        "lib/render.js": _read("lib/render.js"),
        "views/tidy.js": _read("views/tidy.js"),
        "views/tidy/blueprint.js": _read("views/tidy/blueprint.js"),
    }
    for rel, content in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    payload = {"types": [{"type_id": "intimate", "name": "示例种类 A"},
                         {"type_id": "language", "name": "示例种类 B"}],
               "item": ITEM, "edgeItem": EDGE_ITEM, "truncItem": TRUNC_ITEM, "entryIndex": 2,
               "tidy": {"items": [ITEM], "total": 1, "health": {}}}
    (tmp_path / "payload.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run([_node_or_skip(), "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_type_name_shown_and_id_fallback(tmp_path):
    """① 有中文名显示中文名；无中文名兜底 id；空 type_id 显示「未分类」，不出现 undefined。"""
    result = _run(tmp_path)
    named = result["namedHtml"]
    for name in ("示例种类 A", "示例种类 B"):
        assert name in named, "有中文名时必须显示中文名：%s" % name
    for raw in ("intimate", "language"):
        assert 'class="badge ">' + raw + "</span>" not in named, \
            "有中文名时不得再显示种类 id：%s" % raw
    assert "undefined" not in named and "null" not in named
    # 中文名拿不到（种类已删除 / 前端未拉到 types）时兜底 id，不许空白。
    fallback = result["fallbackHtml"]
    for raw in ("intimate", "language"):
        assert 'class="badge ">' + raw + "</span>" in fallback, "拿不到中文名时必须兜底 id：%s" % raw
    edge = result["emptyTypeHtml"]
    assert "未分类" in edge, "空 type_id 必须显示「未分类」"
    assert "deleted-type" in edge, "种类已删除时必须兜底显示 id"
    assert "undefined" not in edge


def test_empty_library_warning_appears_and_disappears(tmp_path):
    """② 条目数为 0 且方案含条目创建 → 警告；勾上条目 → 消失；不含条目创建 → 永不提示。"""
    result = _run(tmp_path)
    assert "0 条条目的空库" in result["defaultHtml"], "默认只有结构项勾选时必须渲染空库警告"
    assert "当前只勾选了章/节结构项" in result["mountedBody"], "页面初始 HTML 就要带警告"
    assert "0 条条目的空库" in result["pureDefault"]
    assert result["pureWithEntry"] == "", "勾上条目后纯函数必须返回空串"
    assert result["pureNoCreate"] == "", "本方案不含条目创建时不得提示空库"
    assert "空库" in result["warnDefault"], "勾选变化后警告必须出现"
    assert result["warnAfterEntryChecked"] == "", "勾上任意条目后警告必须实时消失"
    assert "空库" in result["warnAfterEntryUnchecked"], "再取消条目勾选后警告必须重新出现"


def test_accept_all_confirm_uses_real_total_not_truncated_rows(tmp_path):
    """③ 口径一致：真实总数 634 > 列表 500 行时，确认框与变更列表标题都按 634 报，不得用 rows.length 冒充落库数。"""
    result = _run(tmp_path)
    page = result["truncPage"]
    assert "共 634 个操作" in page, "变更列表标题必须显示真实 op 总数"
    assert "默认勾选 159 个" in page, "默认勾选数仍取可见行里的 checked 行，并写明口径"
    assert "列表只显示前 500 条" in page, "预览截断必须在变更列表里可见"
    assert "采纳仍按全部 634 条执行" in page
    text = result["confirmText"]
    assert result["confirmCount"] == 1, "点「按方案落库（追加）」必须弹出一次确认框"
    assert "落库共 634 个操作" in text, "确认文案必须用真实总数：%s" % text
    assert "500 个操作" not in text, "确认文案不得把被截断的 rows.length 当落库数：%s" % text
    assert "列表可见的 159 个是当前默认勾选的章/节结构项" in text, "勾选数只能按可见行统计，必须写明：%s" % text
    assert "条目创建/合并/改写也会一并落库" in text, text
    assert "只显示前 500 条" in text and "采纳仍按全部 634 条执行" in text, text
    # v45 P4：确认框第一句必须先说清「不清空」，再讲数字口径。
    assert text.startswith("不会清空现有注入库，只把本方案的 634 个操作追加/合并进去。"), text
    assert text.endswith("。确定继续？"), text
    # 未截断方案（total == rows.length）不显示截断提示，避免误导。
    assert "只显示前" not in result["namedHtml"]
