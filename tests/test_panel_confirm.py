# -*- coding: utf-8 -*-
"""面板页内确认框契约：iframe 无 allow-modals 时原生确认弹窗被浏览器拦截。

用户实测「全部采纳」多次无反应、后端零请求 —— 根因是 ui.js 的 confirmDo 用了 window.confirm。
前端没有 DOM 测试框架：这里用「源码结构断言 + 最小 DOM 桩下 Node 真跑 confirmDo」两层证据。
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / "persona_completion"

API_STUB = """
export function apiGet() { return Promise.resolve({}); }
export function apiPost() { return Promise.resolve({}); }
"""

# 最小 DOM 桩：只实现 confirmDo 用到的接口（createElement/appendChild/removeChild/
# addEventListener/removeEventListener/focus/textContent/body），不做 HTML 解析。
DOM_STUB = """
const DOC_LISTENERS = {};
function makeEl(tag) {
  return {
    tagName: tag, className: "", textContent: "", children: [], parentNode: null,
    listeners: {}, focus() {},
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    removeChild(child) {
      this.children = this.children.filter((item) => item !== child);
      child.parentNode = null;
      return child;
    },
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    removeEventListener(type, fn) {
      this.listeners[type] = (this.listeners[type] || []).filter((item) => item !== fn);
    },
  };
}
globalThis.document = {
  body: makeEl("body"),
  createElement: makeEl,
  getElementById() { return null; },
  addEventListener(type, fn) { (DOC_LISTENERS[type] = DOC_LISTENERS[type] || []).push(fn); },
  removeEventListener(type, fn) {
    DOC_LISTENERS[type] = (DOC_LISTENERS[type] || []).filter((item) => item !== fn);
  },
};
function textOf(node) {
  return String(node.textContent || "") + node.children.map(textOf).join("");
}
function buttonByLabel(node, label) {
  if (!node) return null;
  if (node.tagName === "button" && node.textContent === label) return node;
  for (const child of node.children) {
    const hit = buttonByLabel(child, label);
    if (hit) return hit;
  }
  return null;
}
function click(node) { node.listeners.click.forEach((fn) => fn({ target: node })); }
const ui = await import("./ui.js");
const body = globalThis.document.body;
const out = {};

const pending = ui.confirmDo("确认删除类型「甲」？此操作不可撤销。");
const mask = body.children[0];
out.maskClass = mask ? mask.className : "";
out.text = textOf(mask);
out.hasOk = !!buttonByLabel(mask, "确定");
out.hasCancel = !!buttonByLabel(mask, "取消");
click(buttonByLabel(mask, "确定"));
out.okValue = await pending;
out.maskRemovedAfterOk = body.children.length === 0;
out.keydownClearedAfterOk = (DOC_LISTENERS.keydown || []).length === 0;

const pendingCancel = ui.confirmDo("第二条");
click(buttonByLabel(body.children[0], "取消"));
out.cancelValue = await pendingCancel;
out.maskRemovedAfterCancel = body.children.length === 0;

const pendingEsc = ui.confirmDo("第三条");
const maskEsc = body.children[0];
(DOC_LISTENERS.keydown || []).forEach((fn) => fn({ key: "Escape" }));
out.escValue = await pendingEsc;
out.maskRemovedAfterEsc = body.children.length === 0;

const pendingMask = ui.confirmDo("第四条");
const maskMask = body.children[0];
maskMask.listeners.click.forEach((fn) => fn({ target: maskMask }));
out.maskClickValue = await pendingMask;
out.maskRemovedAfterMaskClick = body.children.length === 0;

console.log(JSON.stringify(out));
"""


def _node_or_skip():
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过面板确认框真跑契约")
    return node


def _run(tmp_path):
    (tmp_path / "ui.js").write_text((PAGES / "ui.js").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "api.js").write_text(API_STUB, encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(DOM_STUB, encoding="utf-8")
    proc = subprocess.run([_node_or_skip(), "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_ui_js_has_no_window_confirm():
    """① 源码层：ui.js 不得再出现 window.confirm；所有面板 JS 也不得用裸确认框。"""
    ui_js = (PAGES / "ui.js").read_text(encoding="utf-8")
    assert "window.confirm" not in ui_js, "ui.js 仍在用 window.confirm（iframe 内会被拦截）"
    offenders = []
    for path in sorted(PAGES.rglob("*.js")):
        text = path.read_text(encoding="utf-8")
        if "window.confirm" in text or re.search(r"(?<![.\w])confirm\s*\(", text):
            offenders.append(str(path.relative_to(PAGES)))
    assert not offenders, "面板仍有原生确认弹窗调用：%r" % (offenders,)
    assert "confirm-mask" in ui_js and "确定" in ui_js and "取消" in ui_js
    assert "btn primary" in ui_js, "确认按钮必须复用 .btn/.btn.primary 样式"


def test_all_confirm_calls_are_awaited():
    """② 调用点层：10 处调用全部 await（或在 async 里返回 Promise），没有同步漏改。"""
    total = 0
    offenders = []
    for path in sorted((PAGES / "views").rglob("*.js")):
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "confirmDo(" not in line:
                continue
            total += 1
            if "await confirmDo(" in line:
                continue
            # 唯一允许的例外：async 函数里 return confirmDo(...)（调用方 await 它）
            if "return confirmDo(" in line and "async function" in path.read_text(encoding="utf-8"):
                continue
            offenders.append("%s:%d: %s" % (path.name, line_no, line.strip()))
    assert total == 10, "confirmDo 调用点应为 10 处（tidy 2 / prompt 2 / full 1 / targets 3 / types 1 / rebuild 1），实际 %d" % total
    assert not offenders, "存在同步 confirmDo 调用：%r" % (offenders,)
    targets = (PAGES / "views" / "targets.js").read_text(encoding="utf-8")
    assert "async function confirmTypes(clear)" in targets, "confirmTypes 必须为 async（内部 return Promise）"


def test_confirm_overlay_styles_exist_and_above_toast():
    """③ 样式层：覆盖层 z-index 必须高于 toast(999)，且新增样式在 style.css 尾部。"""
    css = (PAGES / "style.css").read_text(encoding="utf-8")
    assert len(css.splitlines()) <= 400
    mask_rule = re.search(r"\.confirm-mask\s*\{([^}]*)\}", css)
    assert mask_rule, "style.css 缺 .confirm-mask 覆盖层样式"
    z_index = re.search(r"z-index:\s*(\d+)", mask_rule.group(1))
    assert z_index, ".confirm-mask 缺 z-index"
    assert int(z_index.group(1)) > 1000, "确认框 z-index 必须 >1000，实际 %s" % z_index.group(1)
    for cls in (".confirm-box", ".confirm-text", ".confirm-actions"):
        assert cls in css, "style.css 缺确认框样式：" + cls
    assert css.index(".confirm-mask") > css.index(".toast"), "确认框样式应追加在 style.css 尾部"


def test_confirm_do_runs_in_minimal_dom_stub(tmp_path):
    """④ 真跑层：最小 DOM 桩下调用 confirmDo，overlay 立即出现；点确定/取消 resolve 正确。"""
    result = _run(tmp_path)
    print("NODE confirmDo:", json.dumps(result, ensure_ascii=False))
    assert "confirm-mask" in result["maskClass"], "调用后必须立即出现页内覆盖层"
    assert result["hasOk"] and result["hasCancel"], "覆盖层必须含「确定」「取消」两个按钮"
    assert "确认删除类型「甲」？此操作不可撤销。" in result["text"], "覆盖层必须显示确认文案"
    assert result["okValue"] is True, "点「确定」必须 resolve true"
    assert result["cancelValue"] is False, "点「取消」必须 resolve false"
    assert result["escValue"] is False, "按 Esc 必须 resolve false"
    assert result["maskClickValue"] is False, "点遮罩必须 resolve false"
    for key in ("maskRemovedAfterOk", "maskRemovedAfterCancel",
                "maskRemovedAfterEsc", "maskRemovedAfterMaskClick"):
        assert result[key] is True, "关闭后必须移除覆盖层：" + key
    assert result["keydownClearedAfterOk"] is True, "关闭后必须移除 keydown 监听（避免泄漏）"
