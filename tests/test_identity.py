# -*- coding: utf-8 -*-
"""CompanionBridge 单元测试：临时 sqlite 造陪伴库 + 降级 + TTL 缓存。"""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from dataclasses import dataclass

import pytest


def _ensure_models() -> None:
    """core/models.py 由他人实现；尚未落地时注入等价桩，落地后使用真实模型。"""
    try:
        import core.models  # noqa: F401
        return
    except ImportError:
        pass
    module = types.ModuleType("core.models")

    @dataclass
    class WindowInfo:
        umo: str = ""
        platform: str = ""
        kind: str = "private"
        native_id: str = ""
        label: str = ""
        nick: str = ""
        persona_id: str = ""
        source: str = "manual"
        degraded: bool = False

    module.WindowInfo = WindowInfo
    sys.modules["core.models"] = module
    import core
    core.models = module


_ensure_models()

from core import identity  # noqa: E402
from core.identity import CompanionBridge, parse_umo, window_access  # noqa: E402

PLATFORM = "aiocqhttp"


def _create_db(path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE namespaces (
            namespace_id TEXT PRIMARY KEY, owner TEXT, platform TEXT, scope_kind TEXT,
            native_scope_id TEXT);
        CREATE TABLE role_bindings (
            platform TEXT, scope_kind TEXT, native_scope_id TEXT);
        CREATE TABLE conversation_routes (scope_key TEXT PRIMARY KEY, record_json TEXT);
        CREATE TABLE identity_bindings (
            binding_id TEXT PRIMARY KEY, platform TEXT, native_account_id TEXT);
        CREATE TABLE memory_views (
            view_id TEXT PRIMARY KEY, kind TEXT, document_json TEXT);
        CREATE TABLE identity_grants (subject_id TEXT, capability TEXT);
        """
    )
    return conn


def _seed(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT INTO namespaces VALUES (?,?,?,?,?)",
        [("ns1", "x", PLATFORM, "private", "1001"),
         ("ns2", "x", PLATFORM, "group", "2002")],
    )
    conn.execute(
        "INSERT INTO conversation_routes VALUES (?,?)",
        ("key-1", json.dumps({"scope": {"platform": PLATFORM, "kind": "private",
                                        "native_scope_id": "3003"}})),
    )
    conn.executemany(
        "INSERT INTO identity_bindings VALUES (?,?,?)",
        [("b1", PLATFORM, "4004"), ("b2", "dashboard", "admin")],
    )
    person = {"native_account_id": "1001", "platform_nickname": "示例角色",
              "admin_nickname": None,
              "route": {"platform": PLATFORM, "role_id": "role-1"}}
    conn.execute("INSERT INTO memory_views VALUES (?,?,?)",
                 ("v1", identity.NICK_VIEW_KIND, json.dumps(person)))
    conn.execute("INSERT INTO identity_grants VALUES (?,?)",
                 ("onebot-user:1001", "conversation.reply"))
    conn.commit()


@pytest.fixture()
def db_path(tmp_path):
    path = tmp_path / "companion-v2.sqlite3"
    conn = _create_db(path)
    _seed(conn)
    conn.close()
    return path


def _bridge(db_path, **kwargs):
    kwargs.setdefault("ttl", 0)  # 默认关缓存，测试显式打开
    return CompanionBridge(companion_db_path=str(db_path), **kwargs)


def test_enumerates_windows_from_sqlite(db_path):
    items, meta = _bridge(db_path).list_windows()
    umos = [item.umo for item in items]
    assert meta["source"] == "companion_sqlite"
    assert meta["degraded"] is False
    assert "%s:FriendMessage:1001" % PLATFORM in umos
    assert "%s:GroupMessage:2002" % PLATFORM in umos
    assert "%s:FriendMessage:3003" % PLATFORM in umos
    assert "%s:FriendMessage:4004" % PLATFORM in umos
    assert len(items) == 4
    kinds = {item.umo: item.kind for item in items}
    assert kinds["%s:GroupMessage:2002" % PLATFORM] == "group"
    assert all(item.source == "companion_sqlite" for item in items)


def test_nick_and_label_from_memory_views(db_path):
    window = _bridge(db_path).resolve_window("%s:FriendMessage:1001" % PLATFORM)
    assert window is not None
    assert window.nick == "示例角色"
    assert window.label == "示例角色"
    group = _bridge(db_path).resolve_window("%s:GroupMessage:2002" % PLATFORM)
    assert group.nick == ""
    assert group.label == "群聊 · 2002"


def test_cache_ttl(db_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(identity, "_monotonic", lambda: clock[0])
    bridge = CompanionBridge(companion_db_path=str(db_path), ttl=60)
    assert len(bridge.list_windows()[0]) == 4

    conn = sqlite3.connect(str(db_path))
    conn.execute("INSERT INTO namespaces VALUES (?,?,?,?,?)",
                 ("ns3", "x", PLATFORM, "private", "5005"))
    conn.commit()
    conn.close()

    assert len(bridge.list_windows()[0]) == 4  # TTL 内走缓存
    clock[0] += 61.0
    assert len(bridge.list_windows()[0]) == 5  # 过期后重新读库


def test_missing_db_degrades(tmp_path):
    items, meta = _bridge(tmp_path / "absent.sqlite3").list_windows()
    assert items == []
    assert meta["degraded"] is True
    assert meta["reason"]


def test_schema_change_degrades(tmp_path):
    path = tmp_path / "broken.sqlite3"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE unrelated (id INTEGER)")
    conn.commit()
    conn.close()
    items, meta = _bridge(path).list_windows()
    assert items == []
    assert meta["degraded"] is True
    assert "陪伴库" in meta["reason"]


def test_manual_list_fallback(tmp_path):
    bridge = CompanionBridge(
        companion_db_path=str(tmp_path / "absent.sqlite3"),
        manual_windows=["%s:FriendMessage:9" % PLATFORM,
                        {"umo": "%s:GroupMessage:8" % PLATFORM, "nick": "某群"}],
    )
    items, meta = bridge.list_windows()
    assert meta["source"] == "manual"
    assert meta["degraded"] is False
    assert [item.umo for item in items] == ["%s:FriendMessage:9" % PLATFORM,
                                            "%s:GroupMessage:8" % PLATFORM]
    assert items[1].nick == "某群"


def test_permission_hint(db_path):
    bridge = _bridge(db_path)
    private = bridge.resolve_window("%s:FriendMessage:1001" % PLATFORM)
    hint = bridge.permission_hint(private)
    assert hint == {"claims": True, "private_access": True, "group_allowed": None}
    group = bridge.resolve_window("%s:GroupMessage:2002" % PLATFORM)
    assert bridge.permission_hint(group)["group_allowed"] is True
    missing = bridge.permission_hint("%s:FriendMessage:777" % PLATFORM)
    assert missing == {"claims": False, "private_access": None, "group_allowed": None}


def test_api_tier_takes_priority(db_path):
    rows = [
        {"platform_id": PLATFORM, "scope_kind": "private", "participant_id": "7001",
         "display_name": "昵称7", "roles": [{"persona_ids": ["persona-7"]}]},
        {"platform_id": PLATFORM, "scope_kind": "group", "group_id": "7002",
         "participant_id": "", "group_name": "某群"},
        {"platform_id": PLATFORM, "scope_kind": "private", "participant_id": "*"},
    ]

    class FakeWebAPI:
        @staticmethod
        def target_inventory(refresh_routes=False):
            return rows

    api = types.SimpleNamespace(
        controller=types.SimpleNamespace(web_api=FakeWebAPI),
        bridge_lifecycle_status=lambda: {"active": True},
    )
    module = types.ModuleType("fake_companion")
    module.PLUGIN_NAME = "astrbot_plugin_private_companion"
    module.get_private_companion_api = lambda: api
    bridge = CompanionBridge(companion_db_path=str(db_path), modules={"fake": module})
    items, meta = bridge.list_windows()
    assert meta["source"] == "companion_api"
    assert [item.umo for item in items] == ["%s:FriendMessage:7001" % PLATFORM,
                                            "%s:GroupMessage:7002" % PLATFORM]
    assert items[0].nick == "昵称7"
    assert items[0].persona_id == "persona-7"
    assert items[0].label == "昵称7"


def test_inactive_api_falls_back_to_sqlite(db_path):
    api = types.SimpleNamespace(controller=types.SimpleNamespace(),
                                bridge_lifecycle_status=lambda: {"active": False})
    module = types.ModuleType("fake_companion")
    module.PLUGIN_NAME = "astrbot_plugin_private_companion"
    module.get_private_companion_api = lambda: api
    items, meta = CompanionBridge(companion_db_path=str(db_path),
                                  modules={"fake": module}).list_windows()
    assert meta["source"] == "companion_sqlite"
    assert len(items) == 4


def test_parse_umo():
    assert parse_umo("aiocqhttp:GroupMessage:123") == ("aiocqhttp", "group", "123")
    assert parse_umo("aiocqhttp:FriendMessage:9:9") == ("aiocqhttp", "private", "9:9")
    assert parse_umo("bad") == ("", "private", "")


def test_unverified_access_marking(db_path):
    items, _meta = _bridge(db_path).list_windows()
    by_umo = {item.umo: item for item in items}
    # 4004 只有 identity_bindings，无 conversation.reply 授权 → unverified
    assert window_access(by_umo["%s:FriendMessage:4004" % PLATFORM]) == "unverified"
    # 1001 有 identity_grants 授权 → 不标 unverified
    assert window_access(by_umo["%s:FriendMessage:1001" % PLATFORM]) != "unverified"
    group = by_umo["%s:GroupMessage:2002" % PLATFORM]
    assert getattr(group, "needs_explicit", False) is True
    # 字段缺失时保守默认 unknown
    assert window_access(object()) == "unknown"


def test_role_bindings_scope_kind_filtered(db_path):
    conn = sqlite3.connect(str(db_path))
    conn.executemany("INSERT INTO role_bindings VALUES (?,?,?)",
                     [(PLATFORM, "private", "6001"), (PLATFORM, "group", "6002"),
                      (PLATFORM, "*", "6003"), (PLATFORM, "template", "6004")])
    conn.commit()
    conn.close()
    umos = [item.umo for item in _bridge(db_path).list_windows()[0]]
    assert "%s:FriendMessage:6001" % PLATFORM in umos
    assert "%s:GroupMessage:6002" % PLATFORM in umos
    assert not any("6003" in umo or "6004" in umo for umo in umos)


def test_role_bindings_missing_scope_kind_column_degrades(tmp_path):
    path = tmp_path / "old-schema.sqlite3"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        "CREATE TABLE role_bindings (platform TEXT, native_scope_id TEXT);"
        "CREATE TABLE namespaces (platform TEXT, native_scope_id TEXT);"
    )
    conn.execute("INSERT INTO role_bindings VALUES (?,?)", (PLATFORM, "8001"))
    conn.commit()
    conn.close()
    items, meta = _bridge(path).list_windows()
    assert meta["degraded"] is False
    assert "%s:FriendMessage:8001" % PLATFORM in [item.umo for item in items]
