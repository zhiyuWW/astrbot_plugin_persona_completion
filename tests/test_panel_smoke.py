# -*- coding: utf-8 -*-
"""面板路由冒烟测试：fake request/store，不需要真实 Web 服务器。

覆盖 P0-2 写权限 fail-closed、P0-3 导入目录白名单、P1-8 500 信封不泄露内部异常。
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import constants as C  # noqa: E402
from core import models as M  # noqa: E402
from core.panel_api import PanelApi  # noqa: E402


class FakeRequest:
    def __init__(self, username="alice", body=None, query=None):
        self.username = username
        self._body = body or {}
        self.query = query or {}

    async def json(self, default=None):
        return self._body if self._body is not None else default


class FakeEntry:
    def __init__(self, entry_id, title="标题", text="正文内容"):
        self.entry_id = entry_id
        self.type_id = C.TYPE_INTIMATE
        self.chapter_id = "intimate-ch01"
        self.title = title
        self.text = text
        self.summary = "摘要"
        self.tags = ["tag1"]
        self.boundary_level = 1
        self.role = "body"
        self.status = "active"
        self.updated_at = "2026-01-01T00:00:00"


class FakeStore:
    def __init__(self):
        self.entries = {"intimate-ch01-0001": FakeEntry("intimate-ch01-0001")}
        self.deleted = []
        self.updated = None
        self.targets = {}
        self.types = {
            C.TYPE_INTIMATE: {"type_id": C.TYPE_INTIMATE, "name": "示例种类 A",
                              "description": "亲密情景参考", "order": 10, "enabled": True},
            C.TYPE_LANGUAGE: {"type_id": C.TYPE_LANGUAGE, "name": "示例种类 B",
                              "description": "口语与语用", "order": 20, "enabled": True},
        }
        self.chapters = {
            "intimate-ch01": {"chapter_id": "intimate-ch01", "type_id": C.TYPE_INTIMATE,
                              "title": "第一章", "order": 1},
            "language-ch01": {"chapter_id": "language-ch01", "type_id": C.TYPE_LANGUAGE,
                              "title": "空章", "order": 2},
        }

    def list_types(self):
        return [dict(item) for item in self.types.values()]

    def get_type(self, type_id):
        item = self.types.get(type_id)
        return dict(item) if item else None

    def ensure_type(self, type_id, name, description="", order=0):
        if type_id in self.types:
            self.types[type_id].update(name=name, description=description, order=order)
        else:
            self.types[type_id] = {"type_id": type_id, "name": name, "description": description,
                                   "order": order, "enabled": True}
        return dict(self.types[type_id])

    def update_type(self, type_id, **kw):
        item = self.types.get(type_id)
        if item is None:
            return None
        for key, value in kw.items():
            item["sort_order" if key == "order" else key] = value
        return dict(item)

    def delete_type(self, type_id):
        existed = self.types.pop(type_id, None)
        for chapter_id in [cid for cid, row in self.chapters.items() if row["type_id"] == type_id]:
            self.chapters.pop(chapter_id, None)
        return 1 if existed else 0

    def stats(self, type_id=None):
        entries = [row for row in self.entries.values() if type_id in (None, row.type_id)]
        chapters = [row for row in self.chapters.values() if type_id in (None, row["type_id"])]
        return {"types": len(self.types) if type_id is None else 1,
                "chapters": len(chapters), "entries": len(entries),
                "chars": sum(len(row.text) for row in entries), "inbox_entries": 0}

    def list_chapters(self, type_id=None):
        out = []
        for row in self.chapters.values():
            if type_id and row["type_id"] != type_id:
                continue
            count = sum(1 for entry in self.entries.values()
                        if entry.chapter_id == row["chapter_id"] and entry.status == "active")
            out.append(dict(row, entry_count=count, char_count=0))
        return out

    def list_entries(self, type_id=None, chapter_id=None, **kwargs):
        return [row for row in self.entries.values()
                if (not type_id or row.type_id == type_id)
                and (not chapter_id or row.chapter_id == chapter_id)]

    def get_entry(self, entry_id):
        return self.entries.get(entry_id)

    def get_target(self, umo):
        if umo in self.targets:
            return self.targets[umo]
        return M.TargetBinding(umo=umo, mode="inject")

    def upsert_target(self, binding):
        self.targets[binding.umo] = binding
        return binding

    def update_entry(self, entry_id, **fields):
        self.updated = (entry_id, fields)
        return self.entries.get(entry_id)

    def delete_entries(self, ids):
        self.deleted.extend(ids)
        return len(ids)

    def list_turns(self, limit):
        return [{"umo": "u1", "injected": 1, "reason": "ok"}][:limit]

    def list_import_runs(self, limit):
        return [{"run_id": 1, "added": 297}][:limit]

    def list_rebuilds(self, limit):
        return [{"score": 12.5}][:limit]


class FakeMetrics:
    def __init__(self):
        self.imbalance = 0.1
        self.overlap = 0.2
        self.fragmentation = 0.3
        self.duplicate = 0.0
        self.growth = 0.4
        self.score = 23.5
        self.hard_triggers = []
        self.per_chapter = []


class FakeRebuild:
    def compute_score(self, type_id):
        return FakeMetrics()

    def rebuild(self, type_id, reason="manual"):
        return {"type_id": type_id, "reason": reason, "ok": True}


class FakeBridge:
    def list_windows(self):
        return ([{"umo": "u1", "platform": "qq", "kind": "private", "label": "测试窗口"}],
                {"source": "companion_sqlite", "degraded": False, "reason": ""})


class FakeImporter:
    """只记录调用参数，不碰文件系统。"""

    def __init__(self):
        self.calls = []

    def scan(self, dirs, dry_run=True, default_type=""):
        self.calls.append({"dirs": list(dirs), "dry_run": dry_run, "default_type": default_type})
        return {"scanned_files": len(dirs), "added": 0, "errors": []}


class FakePlugin:
    def __init__(self, panel_user_ids=("alice",), import_dirs=()):
        self.config = {
            "advanced": {"panel_user_ids": list(panel_user_ids)},
            "source": {"import_dirs": list(import_dirs)},
        }
        self.store = FakeStore()
        self.context = None
        self.importer = FakeImporter()

    def get_settings(self):
        return {"source": {"import_dirs": list(self.config["source"]["import_dirs"])},
                "injection": {"enabled": True}}

    async def apply_settings(self, patch):
        self.config.update(patch)
        return {"source.import_dirs": []}

    def diag(self):
        return {"degraded": False, "modules": {"store": True}, "reasons": []}

    def get_bridge(self):
        return FakeBridge()

    def make_rebuild_engine(self):
        return FakeRebuild()

    def make_importer(self):
        return self.importer


def _api(panel_user_ids=("alice",), import_dirs=()):
    return PanelApi(FakePlugin(panel_user_ids=panel_user_ids, import_dirs=import_dirs))


def _run(coro):
    return asyncio.run(coro)


def test_bootstrap_structure():
    payload = _run(_api().api_bootstrap())
    assert payload["ok"] is True and payload["status"] == 200
    data = payload["data"]
    assert data["version"] == C.PLUGIN_VERSION
    assert data["types"][0]["type_id"] == C.TYPE_INTIMATE
    assert data["chapters"][0]["entry_count"] == 1
    assert "providers" in data and "settings" in data
    assert payload["_meta"]["weak_auth"] is False  # 已配置名单


def test_windows_lists_binding():
    payload = _run(_api().api_windows())
    data = payload["data"]
    assert payload["ok"] is True
    assert data["items"][0]["umo"] == "u1"
    assert data["items"][0]["binding"]["mode"] == "inject"
    assert data["source"] == "companion_sqlite"


def test_library_summary_without_full_text():
    payload = _run(_api().api_library(FakeRequest(query={"type_id": C.TYPE_INTIMATE})))
    entries = payload["data"]["entries"]
    assert payload["ok"] is True and entries
    assert "text" not in entries[0]
    assert entries[0]["chars"] == 4


def test_entry_get_and_update():
    api = _api()
    got = _run(api.api_entry_get(FakeRequest(query={"id": "intimate-ch01-0001"})))
    assert got["data"]["entry"]["title"] == "标题"
    saved = _run(api.api_entry_save(FakeRequest(
        body={"entry_id": "intimate-ch01-0001", "title": "新标题", "text": "新正文"})))
    assert saved["ok"] is True and saved["data"]["updated"] is True
    assert api.plugin.store.updated[0] == "intimate-ch01-0001"
    assert saved["data"]["weak_auth"] is False  # 已配置 panel_user_ids，非弱鉴权


def test_batch_delete():
    api = _api()
    payload = _run(api.api_entries_delete(FakeRequest(body={"ids": ["a", "b"]})))
    assert payload["ok"] is True and payload["data"]["deleted"] == 2
    assert api.plugin.store.deleted == ["a", "b"]


def test_rebuild_score_route():
    payload = _run(_api().api_rebuild_score(FakeRequest(query={"type_id": C.TYPE_INTIMATE})))
    data = payload["data"]
    assert payload["ok"] is True
    assert data["metrics"]["score"] == 23.5
    assert set(("imbalance", "overlap", "fragmentation", "duplicate", "growth")) <= set(data["metrics"])


def test_write_routes_fail_closed_without_panel_user_ids():
    """P0-2：未配置名单时写路由一律 403，只读放行并标 weak_auth。"""
    api = _api(panel_user_ids=())
    denied = _run(api.api_entry_save(FakeRequest(
        body={"entry_id": "intimate-ch01-0001", "title": "改", "text": "改正文"})))
    assert denied["status"] == 403 and denied["ok"] is False
    assert "advanced.panel_user_ids" in denied["error"]
    assert api.plugin.store.updated is None  # 写没发生
    assert _run(api.api_target_upsert(FakeRequest(body={"umo": "u1", "mode": "inject"})))["status"] == 403
    assert _run(api.api_entries_delete(FakeRequest(body={"ids": ["a"]})))["status"] == 403
    assert api.plugin.store.deleted == []
    # 只读：放行，并在 _meta 标记弱鉴权
    read = _run(api.api_library(FakeRequest()))
    assert read["ok"] is True and read["_meta"]["weak_auth"] is True
    settings = _run(api.api_settings_get())
    assert settings["ok"] is True and settings["data"]["weak_auth"] is True
    assert settings["_meta"]["weak_auth"] is True


def test_write_routes_require_listed_dashboard_user():
    """P0-2：已配置名单时只放行名单内用户，未登录 401、名单外 403。"""
    api = _api(panel_user_ids=("bob",))
    other = _run(api.api_entry_save(FakeRequest(
        username="alice", body={"entry_id": "intimate-ch01-0001", "title": "改", "text": "改正文"})))
    assert other["status"] == 403 and "advanced.panel_user_ids" in other["error"]
    assert api.plugin.store.updated is None
    anonymous = _run(api.api_entries_delete(FakeRequest(username="", body={"ids": ["a"]})))
    assert anonymous["status"] == 401
    allowed = _run(api.api_entry_save(FakeRequest(
        username="bob", body={"entry_id": "intimate-ch01-0001", "title": "改", "text": "改正文"})))
    assert allowed["ok"] is True and allowed["data"]["weak_auth"] is False


def test_import_rejects_dirs_outside_whitelist(tmp_path):
    """P0-3：只允许 source.import_dirs 及其子目录，前缀按分隔符边界判断。"""
    allowed_root = tmp_path / "素材"
    (allowed_root / "子目录").mkdir(parents=True)
    sibling = tmp_path / "素材2"  # 前缀相同但不是子目录
    sibling.mkdir()
    outside = tmp_path / "外部目录"
    outside.mkdir()
    api = _api(import_dirs=[str(allowed_root)])
    for bad in (str(outside), str(sibling)):
        payload = _run(api.api_import(FakeRequest(body={"dirs": [bad], "dry_run": True})))
        assert payload["status"] == 400, bad
        assert "source.import_dirs" in payload["error"]
        assert os.path.realpath(str(allowed_root)) in payload["error"]  # 回传允许目录清单
    assert api.plugin.importer.calls == []  # 未白名单的目录不会被扫描
    ok = _run(api.api_import(FakeRequest(
        body={"dirs": [str(allowed_root / "子目录")], "dry_run": True})))
    assert ok["ok"] is True and ok["data"]["dry_run"] is True
    assert ok["data"]["result"]["scanned_files"] == 1
    assert api.plugin.importer.calls[0]["dirs"] == [str(allowed_root / "子目录")]


def test_import_without_dirs_uses_configured_dirs(tmp_path):
    allowed_root = tmp_path / "素材"
    allowed_root.mkdir()
    api = _api(import_dirs=[str(allowed_root)])
    payload = _run(api.api_import(FakeRequest(body={"dry_run": True})))
    assert payload["ok"] is True
    assert api.plugin.importer.calls[0]["dirs"] == [os.path.realpath(str(allowed_root))]
    empty = _run(_api(import_dirs=()).api_import(FakeRequest(body={"dry_run": True})))
    assert empty["status"] == 400 and "source.import_dirs" in empty["error"]


def test_500_envelope_hides_internal_exception():
    """P1-8：500 回固定文案 + 异常类型/首行消息 + trace_id，堆栈与正文后续行只进日志。"""
    api = _api()

    def boom(*args, **kwargs):
        raise RuntimeError("存储炸了 /Users/secret/path.db")

    api.plugin.store.delete_entries = boom
    payload = _run(api.api_entries_delete(FakeRequest(body={"ids": ["a"]})))
    assert payload["ok"] is False and payload["status"] == 500
    assert payload["data"] is None
    assert "内部错误（详见服务端日志）" in payload["error"]
    assert "trace_id=" in payload["error"]
    assert "RuntimeError" in payload["error"], "响应体应带异常类型（面板可读原因）"
    assert "存储炸了" in payload["error"], "响应体应带首行消息"
    assert "Traceback" not in payload["error"] and "raise RuntimeError" not in payload["error"]
