"""面板前端网络层行为测试：用 Node 真实执行 pages/persona_completion/api.js。

锁定的回归点：host 桥的 ready() resolve 的是「首帧 context」，不是 bridge 本身；
网络层必须再拿到 window.AstrBotPluginView 才能调 apiGet，否则会静默降级成沙箱内直连 fetch（被 CORS 拦）。
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
API_JS = ROOT / "pages" / "persona_completion" / "api.js"
VIEW_PATH = "/api/v1/plugins/astrbot_plugin_persona_completion/views/persona_completion/_t/token/"

BRIDGE_READY_HARNESS = """
const calls = [];
let fetchCalls = 0;
globalThis.window = {
  location: { pathname: "%s" },
  AstrBotPluginView: {
    ready: async function () { return { target: "plugin_page" }; },
    apiGet: async function (endpoint, params) {
      calls.push([endpoint, params || null]);
      return { ok: true, data: { types: ["fake-type"] } };
    },
    apiPost: async function (endpoint, body) {
      calls.push([endpoint, body || null]);
      return { ok: true, data: { saved: true } };
    },
  },
};
globalThis.fetch = function () {
  fetchCalls += 1;
  return Promise.reject(new Error("直连不应被调用"));
};
const mod = await import("./panel_api.mjs");
const data = await mod.apiGet("panel/bootstrap");
console.log(JSON.stringify({ calls: calls, fetchCalls: fetchCalls, data: data }));
""" % VIEW_PATH

BRIDGE_TIMEOUT_HARNESS = """
let fetchCalls = 0;
globalThis.window = {
  location: { pathname: "%s" },
  AstrBotPluginView: {
    ready: function () { return new Promise(function () {}); },
    apiGet: async function () { throw new Error("桥未就绪不应被调用"); },
    apiPost: async function () { throw new Error("桥未就绪不应被调用"); },
  },
};
globalThis.fetch = function () {
  fetchCalls += 1;
  return Promise.reject(new Error("模拟跨源被拦"));
};
const mod = await import("./panel_api.mjs");
try {
  await mod.apiGet("panel/bootstrap");
  console.log(JSON.stringify({ error: null, fetchCalls: fetchCalls }));
} catch (err) {
  console.log(JSON.stringify({ error: String(err.message || err), fetchCalls: fetchCalls }));
}
""" % VIEW_PATH


def _run_node(tmp_path, harness_source):
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过前端网络层行为测试")
    shutil.copyfile(API_JS, tmp_path / "panel_api.mjs")
    (tmp_path / "harness.mjs").write_text(harness_source, encoding="utf-8")
    proc = subprocess.run(
        [node, "harness.mjs"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    assert lines, proc.stdout
    return json.loads(lines[-1])


def test_bridge_channel_is_really_used(tmp_path):
    payload = _run_node(tmp_path, BRIDGE_READY_HARNESS)
    assert payload["calls"] == [["panel/bootstrap", {}]]
    assert payload["fetchCalls"] == 0, "桥可用时不得降级为直连 fetch"
    assert payload["data"] == {"types": ["fake-type"]}


def test_bridge_timeout_reports_channel_reason(tmp_path):
    payload = _run_node(tmp_path, BRIDGE_TIMEOUT_HARNESS)
    assert payload["fetchCalls"] == 2, "桥超时后应尝试两条直连基址"
    assert "宿主桥" in payload["error"], payload["error"]
    assert "ready() 超时" in payload["error"], payload["error"]
