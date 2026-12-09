# -*- coding: utf-8 -*-
"""面板读取路径回归：老 schema 库兼容读 + @safe 错误透出 + 注入库前端渲染。

真机背景（2026-12-05）：「注入库读取失败」不是旧库不兼容——两份真实 library.db 只读副本
逐个调 list_*/_entry_summary 全通；真因是前端 library.js 的 expanded 未初始化 types/chapters，
render() 抛 TypeError 被 load() 捕获。这里同时锁死后端兼容读与前端渲染两条回归。
"""
import asyncio
import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from core import constants as C
from core import models as M
from core.models import TargetBinding
from core.panel_api import PanelApi
from core.panel_guard import safe
from core.store import LibraryStore

ROOT = Path(__file__).resolve().parents[1]
LIBRARY_JS = ROOT / "pages" / "persona_completion" / "views" / "library.js"
RENDER_JS = ROOT / "pages" / "persona_completion" / "lib" / "render.js"

LEGACY_DDL = """
CREATE TABLE types (type_id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE chapters (chapter_id TEXT PRIMARY KEY, type_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '');
CREATE TABLE entries (entry_id TEXT PRIMARY KEY, type_id TEXT NOT NULL, chapter_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]', role TEXT NOT NULL DEFAULT 'body', source_file TEXT NOT NULL DEFAULT '', source_heading TEXT NOT NULL DEFAULT '', source_start INTEGER NOT NULL DEFAULT 0, source_end INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active');
"""


class _Req:
    """最小请求桩：_safe 会调用 self._req(req)，传 None 会落到宿主 request 代理。"""

    query = {}


class _Plugin:
    def __init__(self, store):
        self.store, self.logger, self.config, self.context = store, None, {}, None


def _legacy_db(path):
    """模拟 v3 旧库：没有 sections 表、entries 也没有 section_id 列。"""
    conn = sqlite3.connect(str(path))
    conn.executescript(LEGACY_DDL)
    conn.execute("INSERT INTO types VALUES ('intimate','亲密','',0,1)")
    conn.execute("INSERT INTO chapters VALUES ('intimate-c1','intimate','旧章','',0,'','')")
    conn.execute("INSERT INTO entries(entry_id,type_id,chapter_id,title,text) "
                 "VALUES ('intimate-c1-0001','intimate','intimate-c1','旧条目','正文')")
    conn.commit()
    conn.close()


def test_api_library_reads_legacy_schema(tmp_path):
    """旧库缺 sections 表/缺 section_id 列：打开即兼容迁移，panel/library 仍返回 ok。"""
    db = tmp_path / "library.db"
    _legacy_db(db)
    store = LibraryStore(str(db))
    payload = asyncio.run(PanelApi(_Plugin(store)).api_library(_Req()))
    assert payload["ok"] is True, payload
    data = payload["data"]
    assert data["total"] == 1
    assert data["entries"][0]["entry_id"] == "intimate-c1-0001"
    assert data["entries"][0]["section_id"], "老库条目应被迁移进默认节"
    assert store.list_sections(), "老库应被迁移出节，读路径不因缺表报错"


def test_api_library_payload_has_four_layer_fields():
    """四层结构增量字段：条目带 section_id/chars，章带 order/entry_count，节带 sort_order。"""
    store = LibraryStore(":memory:")
    store.create_chapter("intimate", "章一", chapter_id="intimate-c1")
    from core.models import Entry
    store.create_entry(Entry(entry_id="intimate-c1-0001", type_id="intimate",
                             chapter_id="intimate-c1", title="条目", text="正文"))
    store.migrate_sections()  # 按章生成默认节并回填 section_id
    payload = asyncio.run(PanelApi(_Plugin(store)).api_library(_Req()))
    data = payload["data"]
    entry, chapter, section = data["entries"][0], data["chapters"][0], data["sections"][0]
    assert entry["section_id"] and entry["section_id"] == section["section_id"]
    assert entry["chars"] == 2
    assert chapter["order"] == 0 and chapter["entry_count"] == 1
    assert section["sort_order"] == 0 and section["entry_count"] == 1


def test_safe_error_body_carries_exception_type_and_first_line():
    """@safe 500：响应体带异常类型与首行消息，但不带堆栈/正文后续行。"""

    class Api:
        logger = None

        def _req(self, req):
            return req

    @safe
    async def boom(self, req=None):
        raise ValueError("列 section_id 不存在\n第二行不应出现")

    payload = asyncio.run(boom(Api()))
    assert payload["ok"] is False and payload["status"] == 500
    assert "ValueError" in payload["error"] and "列 section_id 不存在" in payload["error"]
    assert "第二行" not in payload["error"]
    assert "trace_id=" in payload["error"]


RENDER_HARNESS = """
import { toasts } from "./ui.js";
const view = (await import("./views/library.js")).default;
const root = { innerHTML: "", addEventListener: function () {}, querySelectorAll: function () { return []; } };
let mountError = null;
try { view.mount(root); } catch (err) { mountError = String(err && err.message || err); }
try { await view.refresh(); } catch (err) {
  console.log(JSON.stringify({ mountError: mountError, refreshError: String(err && err.message || err), toasts: toasts }));
  process.exit(0);
}
console.log(JSON.stringify({ mountError: mountError, refreshError: null, toasts: toasts }));
"""

UI_STUB = """
export function esc(v) { return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
export function $(id) { return { id: id, innerHTML: "", className: "", textContent: "", dataset: {}, addEventListener: function () {} }; }
export const toasts = [];
export function toast(message, isError) { toasts.push([!!isError, String(message)]); }
export function tip() { return ""; }
export function badge(text) { return String(text == null ? "" : text); }
export function typeName(id) { return id; }
export const state = { bootstrap: null, types: [{ type_id: "intimate", name: "亲密" }], settings: null, weakAuth: false, activeTab: "" };
export function delegate() {}
"""

API_STUB = """
import { readFileSync } from "node:fs";
const PAYLOAD = JSON.parse(readFileSync("./payload.json", "utf8"));
export function apiGet() { return Promise.resolve(PAYLOAD); }
export function apiPost() { return Promise.resolve({}); }
"""

RENDER_PAYLOAD = {
    "type_id": None, "chapter_id": None, "section_id": None, "total": 1,
    "chapters": [{"chapter_id": "intimate-c1", "type_id": "intimate", "title": "第一章",
                  "summary": "", "order": 10, "entry_count": 1, "char_count": 2}],
    "sections": [{"section_id": "intimate-c1-s01", "chapter_id": "intimate-c1", "title": "节一",
                  "summary": "", "sort_order": 1, "entry_count": 1,
                  "created_at": "", "updated_at": ""}],
    "entries": [{"entry_id": "intimate-c1-0001", "type_id": "intimate",
                 "chapter_id": "intimate-c1", "title": "条目一", "summary": "",
                 "section_id": "intimate-c1-s01", "role": "body", "status": "active",
                 "tags": [], "updated_at": "", "chars": 2}],
}


def test_library_view_renders_without_error(tmp_path):
    """Node 真跑 library.js：有种类/章/节/条目时 render 不得抛错（expanded 四桶回归）。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机未安装 node，跳过前端渲染回归")
    (tmp_path / "views").mkdir()
    (tmp_path / "lib").mkdir()
    shutil.copyfile(LIBRARY_JS, tmp_path / "views" / "library.js")
    shutil.copyfile(RENDER_JS, tmp_path / "lib" / "render.js")
    (tmp_path / "ui.js").write_text(UI_STUB, encoding="utf-8")
    (tmp_path / "api.js").write_text(API_STUB, encoding="utf-8")
    (tmp_path / "payload.json").write_text(json.dumps(RENDER_PAYLOAD, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "run.mjs").write_text(RENDER_HARNESS, encoding="utf-8")
    proc = subprocess.run([node, "run.mjs"], cwd=str(tmp_path), capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    result = json.loads(lines[-1])
    assert result["mountError"] is None
    assert result["refreshError"] is None, result
    assert result["toasts"] == [], result

class _Bridge:
    """最小身份桥：只实现 api_windows 用到的 list_windows()。"""

    def __init__(self, umos):
        self.umos = list(umos)

    def list_windows(self):
        windows = [M.WindowInfo(umo=umo, kind="private", source="manual") for umo in self.umos]
        return windows, {"source": "manual", "degraded": False, "reason": ""}


class _WindowPlugin(_Plugin):
    def __init__(self, store, umos):
        super().__init__(store)
        self.umos = list(umos)

    def get_bridge(self):
        return _Bridge(self.umos)


def _window_binding(store, umo):
    """走 GET panel/windows 拿该窗口的 binding 载荷（只读接口）。"""
    payload = asyncio.run(PanelApi(_WindowPlugin(store, [umo])).api_windows(_Req()))
    assert payload["ok"] is True, payload
    items = payload["data"]["items"]
    assert items and items[0]["umo"] == umo, items
    return items[0]["binding"]


def test_window_binding_stale_after_type_rename(store):
    """① 种类改名后：allowed_types 不含新 id，allowed_types_stale 标出旧名。"""
    umo = "webchat:FriendMessage:rename"
    store.upsert_target(TargetBinding(umo=umo, enabled=True, mode="inject",
                                      allowed_types=[C.TYPE_INTIMATE]))
    old_name = store.get_target(umo).allowed_type_names[0]
    store.update_type(C.TYPE_INTIMATE, name="示例种类 A（改名）")
    binding = _window_binding(store, umo)
    assert binding["allowed_types"] == []
    assert binding["allowed_types_stale"] == [old_name]
    assert binding["allowed_type_names"] == [old_name]


def test_window_binding_ids_match_names_when_unchanged(store):
    """② 名称未变：解析后的 type_id 列表与名称快照一一对应（前端按 ids 筛选不出错）。"""
    umo = "webchat:FriendMessage:stable"
    ids = [C.TYPE_INTIMATE, C.TYPE_LANGUAGE]
    store.upsert_target(TargetBinding(umo=umo, enabled=True, mode="inject", allowed_types=list(ids)))
    names = {item.type_id: item.name for item in store.list_types()}
    binding = _window_binding(store, umo)
    assert binding["allowed_types"] == ids
    assert binding["allowed_type_names"] == [names[type_id] for type_id in ids]
    assert binding["allowed_types_stale"] == []


def test_window_binding_empty_grant_is_empty_not_wildcard(store):
    """③ 已登记但未授予任何种类：两个列表都为空，绝不以 ["*"] 兜底。"""
    umo = "webchat:FriendMessage:empty"
    store.upsert_target(TargetBinding(umo=umo, enabled=True, mode="inject", allowed_types=[]))
    binding = _window_binding(store, umo)
    assert binding["allowed_types"] == []
    assert binding["allowed_type_names"] == []
    assert binding["allowed_types_stale"] == []


def test_legacy_recall_only_binding_normalizes_to_off_on_read(store):
    """旧数据 mode='recall_only'（历史行）读时归一为 off：不迁移、不改历史行，面板只看到 off。"""
    umo = "webchat:FriendMessage:legacy-recall"
    store.upsert_target(TargetBinding(umo=umo, enabled=True, mode="recall_only", allowed_types=[]))
    assert store.get_target(umo).mode == "off"  # store 读取路径（model_from_dict）归一见 off
    assert _window_binding(store, umo)["mode"] == "off"  # 面板载荷不会回显 recall_only
