# -*- coding: utf-8 -*-
"""面板前端可加载性：全部 JS 必须能按 ES 模块解析，且 app.js 的静态 import 链真的能加载。

回归背景：真机验收整页白屏，根因是视图里引号不配对（targets.js）+ 导入了不存在的导出
（settings.js 的 BOUNDARIES）。注意本机 Node 24 的 `node --check 文件` 对含 import 的文件会
静默通过（先按 CommonJS 解析失败后吞掉错误），因此这里用 `--input-type=module --check`
强制按 ES 模块解析，再用带 DOM 桩的 Node 真加载 app.js 全链路。
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / "persona_completion"

HARNESS = """
const modules = __MODULES__;
function makeNode() {
  return {
    innerHTML: "", textContent: "", value: "", checked: false, className: "", style: {},
    dataset: {}, classList: { toggle() {}, add() {}, remove() {} },
    addEventListener() {}, removeEventListener() {}, appendChild() {}, focus() {},
    querySelectorAll() { return []; }, querySelector() { return null; },
    contains() { return true; }, closest() { return null; },
  };
}
const nodes = new Map();
function nodeFor(id) {
  if (!nodes.has(id)) nodes.set(id, makeNode());
  return nodes.get(id);
}
globalThis.document = {
  getElementById: nodeFor, querySelectorAll() { return []; }, querySelector() { return null; },
  addEventListener() {}, createElement() { return makeNode(); },
};
globalThis.window = {
  location: { pathname: "/api/v1/plugins/astrbot_plugin_persona_completion/views/persona_completion/" },
  addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
  confirm() { return false; },
};
globalThis.CustomEvent = class {
  constructor(type, options) { this.type = type; this.detail = options && options.detail; }
};
globalThis.fetch = function () { return Promise.reject(new Error("离线测试不联网")); };
const loaded = [];
for (const name of modules) {
  await import("./pages/" + name);
  loaded.push(name);
}
await new Promise(function (resolve) { setTimeout(resolve, 30); });
console.log(JSON.stringify({
  ok: true, modules: loaded.length, expected: modules.length,
  nav: nodeFor("nav").innerHTML.length, panels: nodeFor("panels").innerHTML.length,
}));
"""


def _node_or_skip():
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过前端模块加载测试")
    return node


def test_every_page_module_parses_as_esm():
    """每份 JS 都以 ES 模块身份通过语法检查（node --check 直接跑文件在本机不可靠）。"""
    node = _node_or_skip()
    files = sorted(PAGES.rglob("*.js"))
    assert files, "没有找到面板 JS"
    broken = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        proc = subprocess.run([node, "--input-type=module", "--check"], input=source,
                              capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip().splitlines()
            broken.append("%s: %s" % (path.name, detail[0] if detail else "语法错误"))
    assert not broken, "以下模块无法按 ES 模块解析：\n" + "\n".join(broken)


def test_app_import_graph_loads_without_missing_exports(tmp_path):
    """用 DOM 桩真实加载 app.js：静态 import 链、命名导出、视图默认导出全链路校验。"""
    node = _node_or_skip()
    shutil.copytree(PAGES, tmp_path / "pages")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    names = [path.relative_to(PAGES).as_posix() for path in sorted(PAGES.rglob("*.js"))]
    (tmp_path / "harness.mjs").write_text(HARNESS.replace("__MODULES__", json.dumps(names)),
                                          encoding="utf-8")
    proc = subprocess.run([node, "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    assert lines, proc.stdout
    payload = json.loads(lines[-1])
    assert payload["ok"] is True
    assert payload["modules"] == payload["expected"] >= 10, payload
    assert payload["nav"] > 0 and payload["panels"] > 0, "app.js 框架未渲染出导航/面板骨架"


def test_settings_view_does_not_import_removed_boundaries():
    """边界维度已删除：设置页不得再 import/使用 BOUNDARIES。"""
    settings_js = (PAGES / "views" / "settings.js").read_text(encoding="utf-8")
    assert "BOUNDARIES" not in settings_js, "settings.js 仍引用已删除的 BOUNDARIES 导出"
    meta_js = (PAGES / "meta.js").read_text(encoding="utf-8")
    assert "BOUNDARIES" not in meta_js, "meta.js 不应再导出边界维度"


HARNESS_DIAG = """
globalThis.document = { addEventListener() {}, getElementById() { return null; },
  querySelectorAll() { return []; } };
globalThis.window = { location: { pathname: "" } };
const mod = await import("./pages/views/diag.mjs");
const empty = mod.tidySummaryHtml({});
const sample = mod.tidySummaryHtml({
  files: 12, parsed: 559, chapters: 114, sections: 300, duration_ms: 68,
  semantic: "none",
  prompt: { sha256: "9c51adff8035ec4b", edited: false },
  tidy: { candidates_unique: 7, rejected_ops: 2, degrade_reason: "未启用 decision provider",
          prompt_sha256: "9c51adff8035ec4b", prompt_edited: false, mode: "none", ops: 0, batches: 0 },
});
const edited = mod.tidySummaryHtml({
  files: 1, parsed: 1, chapters: 1, sections: 1, semantic: "applied",
  prompt: { sha256: "abc", edited: false },
  tidy: { candidates_unique: 3, rejected_ops: 0, prompt_edited: true, mode: "applied" },
});
console.log(JSON.stringify({ empty: empty, sample: sample, edited: edited }));
"""


def test_diagnostics_renders_tidy_summary_card(tmp_path):
    """诊断页必须把 last_report 渲染成卡片；无记录时显示「尚无整理记录」而不是空白。"""
    node = _node_or_skip()
    shutil.copytree(PAGES, tmp_path / "pages")
    shutil.copyfile(PAGES / "views" / "diagnostics.js", tmp_path / "pages" / "views" / "diag.mjs")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(HARNESS_DIAG, encoding="utf-8")
    proc = subprocess.run([node, "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert "尚无整理记录" in payload["empty"]
    assert "用户已编辑" in payload["edited"]
    assert "未降级" in payload["edited"] or "语义整理已生效" in payload["edited"]
    for keyword in ("9c51adff8035ec4b", "随包默认", "rejected", "降级原因",
                    "候选数", "未启用 decision provider"):
        assert keyword in payload["sample"], "整理摘要卡片缺字段：%s" % keyword


HARNESS_TIDY = """
globalThis.document = { addEventListener() {}, getElementById() { return null; },
  querySelectorAll() { return []; }, querySelector() { return null; } };
globalThis.window = { location: { pathname: "" }, addEventListener() {},
  dispatchEvent() { return true; }, confirm() { return false; } };
globalThis.CustomEvent = class {
  constructor(type, options) { this.type = type; this.detail = options && options.detail; }
};
const mod = await import("./pages/views/tidy_view.mjs");
const item = {
  proposal_id: "tidy-abc123", batch_id: "batch-1", source: "blueprint",
  created_at: "2026-12-05T10:00:00Z",
  report: { files: 12, parsed: 559, duration_ms: 812, semantic: "blueprint",
    prompt: { sha256: "9c51adff8035ec4b", edited: true },
    tidy: { mode: "blueprint", provider: "chat", model: "gpt-x", candidates_unique: 7,
      batches: 3, batch_size: 40, token_estimate: 1234, blueprint_chapters: 1,
      blueprint_sections: 1, blueprint_entries: 2 } },
  preview: { mode: "blueprint", total: 4, truncated: 2,
    blueprint: [{ type_id: "intimate", title: "边界与亲密",
      sections: [{ title: "称呼", entry_ids: ["e1", "e2"], entries: 2 }] }],
    rows: [
      { index: 0, kind: "create", checked: false, title: "昵称", entry_ids: ["e1"],
        text: "这是条目一的正文".repeat(8), rationale: "按蓝图归入称呼节" },
      { index: 1, kind: "merge", checked: false, title: "合并称呼", keep_text: "保留正文全文",
        dropped: [{ entry_id: "e3", title: "旧一", text: "被删除正文甲" }],
        drop_texts: ["被删除正文甲"], drop_chars: 6,
        warning: "合并将删除 1 条正文（6 字）；删除前写入 entry_revisions，可回滚",
        entry_ids: ["e1", "e3"], rationale: "同义重复" },
      { index: 2, kind: "rewrite", checked: false, rewritten: true, title: "改写称呼",
        entry_ids: ["e2"], before: "改写前的正文", text: "改写后的正文", rationale: "去口语化" },
      { index: 3, kind: "bogus", checked: false, invalid: "未知或未实现的操作：bogus（落盘时被拒绝）" }
    ] }
};
const noProvider = mod.renderProposal({ proposal_id: "p2",
  report: { tidy: { degrade_code: "no_chat_provider",
    degrade_reason: "未启用文本生成 provider，本次只做判定不改写" } },
  preview: { rows: [], blueprint: [] } });
const outcome = mod.renderOutcome({ kind: "accepted", proposal_id: "tidy-abc123",
  result: { applied: 3, rollback_key: "tidy_rollback:tidy-abc123",
    rejected: [{ index: 1, orig_index: 2, kind: "merge", reason: "条目不存在：e9" }] } });
const unavailable = mod.renderOutcome({ kind: "rollback-unavailable",
  proposal_id: "tidy-abc123", reason: "HTTP 404" });
console.log(JSON.stringify({ empty: mod.emptyHtml(), html: mod.renderProposal(item),
  noProvider: noProvider, outcome: outcome, unavailable: unavailable }));
"""


def test_tidy_review_view_renders_blueprint_ops_and_diagnostics(tmp_path):
    """整理审阅视图：蓝图/合并全文/改写对照/诊断/采纳结果必须在同一份 HTML 里可断言。"""
    node = _node_or_skip()
    shutil.copytree(PAGES, tmp_path / "pages")
    shutil.copyfile(PAGES / "views" / "tidy.js", tmp_path / "pages" / "views" / "tidy_view.mjs")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(HARNESS_TIDY, encoding="utf-8")
    proc = subprocess.run([node, "harness.mjs"], cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert "当前没有待审阅的整理方案" in payload["empty"]
    html = payload["html"]
    for keyword in ("边界与亲密", "intimate", "昵称", "…", "2 条 · ", "1 节",
                    "合并不可逆", "被删除正文甲", "6 字", "改写前的正文", "改写后的正文",
                    "gpt-x", "9c51adff", "用户已编辑", "候选数", "1234",
                    "章 1 / 节 1 / 条目 2", "被截断", "2 个操作", "落盘时被拒绝"):
        assert keyword in html, "整理审阅视图缺关键信息：%s" % keyword
    assert "未启用文本生成 provider：本次只判定不改写" in payload["noProvider"]
    accepted = payload["outcome"]
    for keyword in ("已采纳方案 tidy-abc123", "应用 3 个", "tidy_rollback:tidy-abc123",
                    "回滚本次采纳", "条目不存在：e9"):
        assert keyword in accepted, "采纳结果条缺字段：%s" % keyword
    assert "回滚接口不可用" in payload["unavailable"]
    assert "HTTP 404" in payload["unavailable"]
