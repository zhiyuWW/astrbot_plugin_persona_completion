# -*- coding: utf-8 -*-
"""v33b 面板「注入库备份」UI 契约：GET 载荷 / action 分发与 confirm / 重建运行中拒绝 / 前端渲染。

后端用 PanelApi 直接调用（不需要宿主实例）；前端用「源码结构断言 + Node 真跑纯渲染函数」两层证据。
路由数锁定：备份动作复用既有 POST panel/settings 的 body.action 分发，不新增路由；
v1.2.0 分享库新增 3 条后总数为 39。
"""
import asyncio
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import panel_actions as A
from core.panel_api import PanelApi

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / "persona_completion"


class _Req:
    """最小的面板请求桩：写门禁要 username，_body 要 await json()。"""

    def __init__(self, body, username="admin"):
        self._body = body
        self.username = username
        self.query = {}

    async def json(self, default=None):
        return self._body


def _plugin(store, config=None):
    cfg = {"advanced": {"panel_user_ids": ["admin"]},
           "backup": {"enabled": True, "keep_auto": 10, "dir": ""}}
    cfg.update(config or {})
    return SimpleNamespace(store=store, config=cfg, logger=logging.getLogger("test.panel"))


def _api(store, config=None):
    return PanelApi(_plugin(store, config))


def _row(backup_id="library-20261205-120000-manual", **kw):
    row = {"id": backup_id, "file": backup_id + ".db", "created_at": "2026-12-05T12:00:00Z",
           "reason": "manual", "label": "首次", "size": 2048,
           "counts": {"types": 2, "chapters": 3, "sections": 4, "entries": 42, "targets": 1},
           "sha256": "0123456789abcdef0123456789abcdef", "present": True, "missing": False}
    row.update(kw)
    return row


# ---------------------------------------------------------------- GET 载荷
def test_diagnostics_get_carries_backups_and_config(store, monkeypatch):
    monkeypatch.setattr(A.B, "list_backups", lambda **kw: [_row(),
                        _row("library-20261205-130000-auto_adopt", reason="auto_adopt", missing=True, present=False)])
    monkeypatch.setattr(A.B, "backup_dir", lambda **kw: "/data/backups")
    data = asyncio.run(_api(store).api_diagnostics(_Req({})))["data"]
    assert "backups" in data and "backup_config" in data
    assert [row["reason_label"] for row in data["backups"]] == ["手动", "采纳前自动"]
    first = data["backups"][0]
    assert first["sha256"] == "0123456789ab", "sha256 只下发前缀"
    assert first["counts"]["entries"] == 42 and first["size"] == 2048
    assert data["backups"][1]["orphan"] is True and first["orphan"] is False
    assert data["backup_config"] == {"enabled": True, "keep_auto": 10, "dir": "", "dir_actual": "/data/backups"}


# ---------------------------------------------------------------- action 分发与 confirm
def test_backup_create_dispatches_through_settings_route(store, monkeypatch):
    calls = []
    monkeypatch.setattr(A.B, "create_backup", lambda *a, **kw: calls.append(kw) or {
        "ok": True, "status": "created", "id": "bk-1", "skipped": False})
    monkeypatch.setattr(A, "backups_payload", lambda api: {"backups": [], "backup_config": {}})
    env = asyncio.run(_api(store).api_settings_save(_Req({"action": "backup_create"})))
    assert env["ok"] is True, env
    assert env["data"]["created"] is True and env["data"]["backup"] == "bk-1"
    assert len(calls) == 1, "手动备份走引擎 create_backup(manual)"


@pytest.mark.parametrize("action", ["backup_restore", "backup_delete"])
def test_restore_and_delete_require_confirm_before_engine(store, monkeypatch, action):
    calls = []

    def _spy(*args, **kwargs):
        calls.append(args)
        raise AssertionError("缺 confirm 时不得调用引擎")

    monkeypatch.setattr(A.B, "restore_backup", _spy)
    monkeypatch.setattr(A.B, "delete_backup", _spy)
    env = asyncio.run(_api(store).api_settings_save(_Req({"action": action, "backup_id": "bk-1"})))
    assert env["ok"] is False and env["status"] == 400, env
    assert "confirm=true" in env["error"]
    assert calls == [], "缺 confirm 必须 400 且引擎未被调用"


def test_restore_rejected_while_rebuild_running(store, monkeypatch):
    calls = []
    monkeypatch.setattr(A.TP, "busy", lambda store_: True)
    monkeypatch.setattr(A.TP, "view", lambda store_: {"running": True, "message": "语义裁决：第 2/3 批"})
    monkeypatch.setattr(A.B, "restore_backup", lambda *a, **kw: calls.append(a) or {})
    body = {"action": "backup_restore", "backup_id": "bk-1", "confirm": True}
    env = asyncio.run(_api(store).api_settings_save(_Req(body)))
    assert env["ok"] is False and env["status"] == 409, env
    assert "全量重建正在运行" in env["error"] and "语义裁决" in env["error"]
    assert calls == [], "重建在跑时不得调用回滚引擎"


def test_restore_failure_message_passthrough_and_success_counts(store, monkeypatch):
    def _boom(*a, **kw):
        raise A.B.BackupRestoreError("回滚失败，已自动还原到操作前状态：磁盘已满")

    monkeypatch.setattr(A.TP, "busy", lambda store_: False)
    monkeypatch.setattr(A.B, "restore_backup", _boom)
    body = {"action": "backup_restore", "backup_id": "bk-1", "confirm": True}
    env = asyncio.run(_api(store).api_settings_save(_Req(body)))
    assert env["ok"] is False and env["status"] == 409
    assert "磁盘已满" in env["error"], "BackupRestoreError 原文必须透出"

    monkeypatch.setattr(A.B, "restore_backup", lambda *a, **kw: {
        "ok": True, "counts": {"types": 2, "chapters": 3, "sections": 4, "entries": 42},
        "before_restore": "bk-before", "integrity": "ok"})
    monkeypatch.setattr(A, "backups_payload", lambda api: {"backups": [], "backup_config": {}})
    env = asyncio.run(_api(store).api_settings_save(_Req(body)))
    assert env["ok"] is True and env["data"]["counts"]["entries"] == 42
    assert env["data"]["restored"] == "bk-1" and env["data"]["before_restore"] == "bk-before"


def test_delete_dispatches_with_confirm(store, monkeypatch):
    calls = []
    monkeypatch.setattr(A.B, "delete_backup", lambda bid, **kw: calls.append(bid) or {
        "ok": True, "deleted": bid})
    monkeypatch.setattr(A, "backups_payload", lambda api: {"backups": [], "backup_config": {}})
    body = {"action": "backup_delete", "backup_id": "bk-9", "confirm": True}
    env = asyncio.run(_api(store).api_settings_save(_Req(body)))
    assert env["ok"] is True and env["data"]["deleted"] == "bk-9"
    assert calls == ["bk-9"]


# ---------------------------------------------------------------- 前端契约
def test_frontend_contract_and_no_new_tab_or_route():
    text = (PAGES / "views" / "diagnostics.js").read_text(encoding="utf-8")
    for needle in ("backupHtml", "REASON_LABELS", "立即备份", "回滚到此", "确认回滚？",
                   "确认删除？", "backup_create", "backup_restore", "backup_delete",
                   "手动", "采纳前自动", "导入前自动", "回滚前", "重建前", "快照文件缺失"):
        assert needle in text, "诊断页备份区块缺契约：" + needle
    assert '"panel/settings"' in text, "备份动作复用既有 POST panel/settings（不新增路由）"
    app = (PAGES / "app.js").read_text(encoding="utf-8")
    assert "backup" not in app, "备份区块不得注册为新的菜单 tab"
    assert app.count("VIEWS = [") == 1 and len(re.findall(r"from \"\./views/", app)) == 10
    assert len(PanelApi._ROUTE_SPEC.split("|")) == 39, "路由总数必须是 39 条（v1.2.0 分享库 +3）"


# ---------------------------------------------------------------- Node 真跑（最小 DOM 桩）
UI_STUB = """
export function esc(v) { return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
const NODES = {};
export function $(id) { if (!NODES[id]) NODES[id] = { id: id, innerHTML: "", className: "", textContent: "", dataset: {}, addEventListener: function () {} }; return NODES[id]; }
export function toast() { return true; }
export function tip() { return ""; }
export function delegate() { return true; }
export function fmtTime(v) { return v ? String(v).replace("T", " ").replace("Z", "") : "—"; }
"""

API_STUB = """
export function apiGet() { return Promise.resolve({}); }
export function apiPost() { return Promise.resolve({}); }
"""

HARNESS = """
const mod = await import("./views/diagnostics.js");
const rows = [
  { id: "bk-1", created_at: "2026-12-05T12:00:00Z", reason: "auto_adopt", label: "采纳前",
    size: 2048, counts: { entries: 42 }, sha256: "0123456789ab", orphan: false },
  { id: "bk-2", created_at: "2026-12-05T13:00:00Z", reason: "before_restore", size: 4096,
    counts: { entries: 7 }, sha256: "ffffff", orphan: true },
];
console.log(JSON.stringify({
  html: mod.backupHtml(rows, { enabled: true, keep_auto: 10, dir: "", dir_actual: "/data/backups" }),
  empty: mod.backupHtml([], { enabled: false, keep_auto: 3, dir: "/custom", dir_actual: "/custom" }),
  labels: ["manual", "auto_import", "auto_adopt", "before_rebuild", "before_restore"].map(mod.reasonLabel),
  sizes: [mod.sizeText(512), mod.sizeText(2048), mod.sizeText(3 * 1024 * 1024)],
}));
"""


def _node_or_skip():
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过前端渲染契约")
    return node


def test_backup_html_renders_rows_and_reason_labels(tmp_path):
    node = _node_or_skip()
    for rel, content in (("views/diagnostics.js", (PAGES / "views" / "diagnostics.js").read_text(encoding="utf-8")),
                         ("ui.js", UI_STUB), ("api.js", API_STUB)):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run([node, "harness.mjs"], cwd=str(tmp_path), capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    html = payload["html"]
    for needle in ("立即备份", "自动备份：已开启", "自动保留 10 份", "/data/backups",
                   "2026-12-05 12:00", "采纳前自动", "回滚前", "42 条", "2 KB",
                   "0123456789ab", "回滚到此", "删除", "快照文件缺失，无法回滚"):
        assert needle in html, "备份 HTML 缺：%s" % needle
    empty = payload["empty"]
    assert "暂无备份" in empty and "已关闭" in empty and "/custom" in empty and "（自定义）" in empty
    assert payload["labels"] == ["手动", "导入前自动", "采纳前自动", "重建前", "回滚前"]
    assert payload["sizes"] == ["512 B", "2 KB", "3.0 MB"]