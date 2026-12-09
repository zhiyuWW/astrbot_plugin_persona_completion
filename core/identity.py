# -*- coding: utf-8 -*-
"""身份桥接：从陪伴插件读取可注入窗口（只读，任何失败都降级不抛异常）。

数据源优先级（SPEC §7）：① 陪伴扩展 API ② 只读 sqlite（mode=ro，TTL 缓存）③ 手动列表。
permission_hint / access 标注仅作提示，不据此放行：放行由 targets 绑定与
injection.allowed_window_kinds 决定。
"""
from __future__ import annotations

import inspect
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import quote

from .constants import COMPANION_DB_REL
from .models import WindowInfo

logger = logging.getLogger(__name__)

COMPANION_PLUGIN_NAME = "astrbot_plugin_private_companion"
COMPANION_API_GETTER = "get_private_companion_api"
DEFAULT_TTL = 60.0
SQLITE_TIMEOUT = 2.0
UMO_KINDS = {"private": "FriendMessage", "group": "GroupMessage"}
KIND_LABELS = {"private": "私聊", "group": "群聊"}
NICK_VIEW_KIND = "person.acquaintance.v1"
ACCESS_UNVERIFIED = "unverified"  # private 窗口查不到 conversation.reply 授权
ACCESS_UNKNOWN = "unknown"  # 未标注 / 无法判定（保守默认）

def _default_db_path() -> str: return os.path.expanduser("~/.astrbot/data/" + COMPANION_DB_REL)

def _monotonic() -> float: return time.monotonic()  # 单测可替换以验证 TTL

def _meta(source: str, degraded: bool, reason: str) -> dict:
    return {"source": source, "degraded": bool(degraded), "reason": reason}

def _umo_for(platform: str, kind: str, native_id: str) -> str:
    return "%s:%s:%s" % (platform, UMO_KINDS.get(kind, "FriendMessage"), native_id)

def parse_umo(umo: str) -> tuple[str, str, str]:
    """解析 UMO 为 (platform, kind, native_id)，非法输入尽量兜底。"""
    parts = str(umo or "").strip().split(":")
    if len(parts) < 3:
        return "", "private", ""
    return parts[0], ("group" if "group" in parts[1].lower() else "private"), ":".join(parts[2:])

def _kind_of(scope_kind) -> str: return "group" if str(scope_kind or "").strip().lower() == "group" else "private"

def window_access(window) -> str:
    """读取窗口授权标注；字段缺失按 unknown（保守默认）处理。"""
    return str(getattr(window, "access", "") or ACCESS_UNKNOWN)

def _make_window(umo, platform, kind, native_id, nick, persona_id, source) -> WindowInfo:
    """构造 WindowInfo；label 优先用昵称，否则「私聊/群聊 · id」。"""
    label = nick or "%s · %s" % (KIND_LABELS.get(kind, "窗口"), native_id)
    return WindowInfo(umo=umo, platform=platform, kind=kind, native_id=native_id, label=label,
                      nick=nick or "", persona_id=persona_id or "", source=source, degraded=False)

def _dedupe(items) -> list[WindowInfo]:
    seen: set[str] = set()
    return [item for item in items
            if item is not None and item.umo and not (item.umo in seen or seen.add(item.umo))]

def _open_readonly(path: str) -> sqlite3.Connection:
    """以 URI mode=ro 打开外部库，绝不写。"""
    conn = sqlite3.connect("file:%s?mode=ro" % quote(str(path)), uri=True, timeout=SQLITE_TIMEOUT)
    conn.row_factory = sqlite3.Row
    return conn

def _rows(conn: sqlite3.Connection, tables: set[str], table: str, sql: str) -> list:
    """表不存在返回空；列不匹配等 sqlite 错误抛给调用方统一降级。"""
    return list(conn.execute(sql)) if table in tables else []

def _row_get(row, *names: str, default: str = "") -> str:
    for name in names:
        value = row.get(name) if isinstance(row, dict) else getattr(row, name, None)
        if value not in (None, ""):
            return str(value)
    return default

def _persona_from_roles(roles) -> str:
    """从 target_inventory 的 roles 推断 persona_id（仅展示提示）。"""
    for role in roles if isinstance(roles, (list, tuple)) else ():
        ids = role.get("persona_ids") if isinstance(role, dict) else None
        if ids:
            return str(ids[0])
        persona = role.get("persona_id") if isinstance(role, dict) else getattr(role, "persona_id", "")
        if persona:
            return str(persona)
    return ""

def _manual_to_window(item) -> WindowInfo | None:
    """手动列表项（WindowInfo / dict / umo 字符串）→ WindowInfo。"""
    if item is None:
        return None
    if isinstance(item, str):
        platform, kind, native_id = parse_umo(item)
        return (_make_window(item.strip(), platform, kind, native_id, "", "", "manual")
                if platform and native_id else None)
    umo = _row_get(item, "umo")
    umo_platform, umo_kind, umo_native = parse_umo(umo)
    platform = _row_get(item, "platform") or umo_platform
    kind = _kind_of(_row_get(item, "kind") or umo_kind)
    native_id = _row_get(item, "native_id") or umo_native
    if not (platform and native_id):
        return None
    nick, label = _row_get(item, "nick"), _row_get(item, "label")
    if not nick and label and label not in ("私聊", "群聊"):
        nick = label
    return _make_window(umo or _umo_for(platform, kind, native_id), platform, kind,
                        native_id, nick, _row_get(item, "persona_id"), "manual")

def _record_to_window(record: tuple, nicks: dict) -> WindowInfo | None:
    platform, kind, native_id, persona_id = record
    if not platform or not native_id or native_id == "*":
        return None
    return _make_window(_umo_for(platform, kind, native_id), platform, kind, native_id,
                        nicks.get((platform, native_id), ""), persona_id, "companion_sqlite")

def _scope_sql(table: str, filtered: bool | None) -> str:
    """同构表查询；filtered=None 表示不带 scope_kind 列（该列缺失时的兜底）。"""
    cols = ("platform, scope_kind, native_scope_id" if filtered is not None
            else "platform, native_scope_id")
    sql = ("SELECT DISTINCT %s FROM %s WHERE native_scope_id IS NOT NULL "
           "AND native_scope_id != ''") % (cols, table)
    return sql + (" AND scope_kind IN ('private', 'group')" if filtered else "")

def _scope_rows(conn: sqlite3.Connection, tables: set[str], table: str) -> list[tuple]:
    """role_bindings / namespaces 同构：取 (platform, scope_kind, native_scope_id)。

    先按 scope_kind 过滤；该列不可用时逐级降级（不抛），kind 交给 _kind_of 兜底。
    """
    for filtered in (True, False, None):
        try:
            rows = _rows(conn, tables, table, _scope_sql(table, filtered))
        except sqlite3.Error:
            continue
        return [(str(row["platform"]),
                 _kind_of(row["scope_kind"] if "scope_kind" in row.keys() else ""),
                 str(row["native_scope_id"]), "") for row in rows]
    return []

def _collect_scope_rows(conn: sqlite3.Connection, tables: set[str]) -> list[tuple]:
    return _scope_rows(conn, tables, "role_bindings") + _scope_rows(conn, tables, "namespaces")

def _collect_routes(conn: sqlite3.Connection, tables: set[str]) -> list[tuple]:
    """conversation_routes.record_json 里的 scope 快照 → 窗口记录。"""
    out: list[tuple] = []
    sql = "SELECT record_json FROM conversation_routes"
    for row in _rows(conn, tables, "conversation_routes", sql):
        try:
            scope = (json.loads(row["record_json"] or "{}") or {}).get("scope") or {}
        except (TypeError, ValueError, AttributeError):
            continue
        if isinstance(scope, dict):
            out.append((str(scope.get("platform") or ""), _kind_of(scope.get("kind")),
                        str(scope.get("native_scope_id") or scope.get("session_id") or ""), ""))
    return out

def _collect_bindings(conn: sqlite3.Connection, tables: set[str]) -> list[tuple]:
    """identity_bindings(platform, native_account_id) → 私聊窗口记录。"""
    sql = ("SELECT DISTINCT platform, native_account_id FROM identity_bindings "
           "WHERE platform != 'dashboard' AND native_account_id IS NOT NULL "
           "AND native_account_id != ''")
    return [(str(row["platform"]), "private", str(row["native_account_id"]), "")
            for row in _rows(conn, tables, "identity_bindings", sql)]

def _collect_nicks(conn: sqlite3.Connection, tables: set[str]) -> dict:
    """陪伴库熟人卡昵称：admin_nickname 优先，其次 platform_nickname。"""
    nicks: dict = {}
    sql = "SELECT document_json FROM memory_views WHERE kind = '%s'" % NICK_VIEW_KIND
    for row in _rows(conn, tables, "memory_views", sql):
        try:
            document = json.loads(row["document_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(document, dict):
            continue
        route = document.get("route") if isinstance(document.get("route"), dict) else {}
        platform = str(route.get("platform") or "")
        native_id = str(document.get("native_account_id") or route.get("native_account_id") or "")
        nick = str(document.get("admin_nickname") or document.get("platform_nickname") or "")
        if platform and native_id and nick:
            nicks[(platform, native_id)] = nick
    return nicks

class CompanionBridge:
    """陪伴插件身份桥接：窗口枚举 + 权限提示，全部只读、失败降级。"""

    def __init__(self, companion_db_path=None, ttl: float = 60, modules=None,
                 manual_windows=None):
        self.db_path = str(companion_db_path) if companion_db_path else _default_db_path()
        try:
            self.ttl = max(0.0, float(ttl if ttl is not None else DEFAULT_TTL))
        except (TypeError, ValueError):
            self.ttl = DEFAULT_TTL
        self._modules, self._manual = modules, list(manual_windows or [])
        self._cache_items: list[WindowInfo] = []
        self._cache_meta: dict = {"source": "none", "degraded": True, "reason": "尚未加载"}
        self._cache_at: float | None = None
        self._cache_key: str | None = None

    def list_windows(self) -> tuple[list[WindowInfo], dict]:
        """枚举窗口，返回 (items, {source, degraded, reason})；不抛异常。

        private 窗口无 conversation.reply 授权时标 access='unverified'；group 窗口标
        needs_explicit=True（只标注，不改变注入放行：放行看 targets 与窗口类型白名单）。
        """
        now = _monotonic()
        if (self._cache_at is not None and self._cache_key == self.db_path
                and now - self._cache_at < self.ttl):
            return list(self._cache_items), dict(self._cache_meta)
        items, meta = self._load()
        if not items and meta.get("degraded") and self._cache_items:
            items = list(self._cache_items)  # 加载失败时回退到最近一次缓存
        self._mark_access(items)
        self._cache_items, self._cache_meta = items, meta
        self._cache_at, self._cache_key = now, self.db_path
        return list(items), dict(meta)

    def _mark_access(self, items) -> None:
        """给窗口对象打授权标注（保守默认：缺字段按 unknown 处理）。"""
        for window in items:
            if getattr(window, "kind", "private") == "group":
                setattr(window, "needs_explicit", True)
                setattr(window, "access", ACCESS_UNKNOWN)
            elif self._private_access(window) is not True:
                setattr(window, "access", ACCESS_UNVERIFIED)

    def resolve_window(self, umo: str) -> WindowInfo | None:
        """按 UMO 找窗口，找不到返回 None。"""
        text = str(umo or "").strip()
        if not text:
            return None
        for window in self.list_windows()[0]:
            if window.umo == text:
                return window
        return None

    def permission_hint(self, window) -> dict:
        """权限提示（不据此放行）：claims / private_access / group_allowed。

        private_access=True=查到明确 conversation.reply 授权，None=无法判定（默认策略在陪伴侧）。
        """
        hint = {"claims": False, "private_access": None, "group_allowed": None}
        if isinstance(window, str):
            window = self.resolve_window(window)
        if window is None:
            return hint
        found = any(item.umo == window.umo for item in self.list_windows()[0])
        hint["claims"] = found
        if getattr(window, "kind", "private") == "group":
            hint["group_allowed"] = True if found else None
        else:
            hint["private_access"] = self._private_access(window)
        return hint

    def clear_cache(self) -> None:  # 配置/手动列表变更后调用
        self._cache_at = None
        self._cache_key = None

    def _load(self) -> tuple[list[WindowInfo], dict]:
        notes: list[str] = []
        for source, label, loader in (
                ("companion_api", "陪伴插件 API", self._from_api_or_empty),
                ("companion_sqlite", "陪伴库", self._from_sqlite),
                ("manual", "手动窗口列表", self._from_manual)):
            try:
                items = loader()
                if items:
                    return items, _meta(source, False, "")
                notes.append("%s未返回窗口" % label)
            except Exception as exc:  # noqa: BLE001 - 桥接绝不打断主流程
                notes.append("%s失败: %s" % (label, exc))
        return [], _meta("manual", True, "；".join(notes) or "没有可用的身份数据源")

    def _from_api_or_empty(self) -> list[WindowInfo]:
        api = self._find_api()
        return self._from_api(api) if api is not None else []

    def _find_api(self):
        """探测陪伴插件扩展 API（sys.modules + PLUGIN_NAME + getter 白名单）。"""
        modules = self._modules if self._modules is not None else sys.modules
        iterable = modules.values() if hasattr(modules, "values") else modules
        for module in tuple(iterable):
            if module is None:
                continue
            try:
                namespace = object.__getattribute__(module, "__dict__")
            except Exception:  # noqa: BLE001
                continue
            if str(namespace.get("PLUGIN_NAME", "")) != COMPANION_PLUGIN_NAME:
                continue
            api = self._probe_api(namespace.get(COMPANION_API_GETTER))
            if api is not None:
                return api
        return None

    @staticmethod
    def _probe_api(getter):
        """调用 getter 并校验可用性（有 bridge_lifecycle_status 就要求 active）。"""
        if not callable(getter):
            return None
        try:
            api = getter()
        except Exception:  # noqa: BLE001
            return None
        status = getattr(api, "bridge_lifecycle_status", None)
        if not callable(status):
            return api
        try:
            value = status()
        except Exception:  # noqa: BLE001
            return None
        return api if isinstance(value, dict) and value.get("active") is True else None

    def _from_api(self, api) -> list[WindowInfo]:
        """① 陪伴 API：controller.web_api.target_inventory → 窗口。"""
        controller = getattr(api, "controller", None)
        inventory = getattr(getattr(controller, "web_api", None), "target_inventory", None)
        if not callable(inventory):
            raise RuntimeError("陪伴 API 无 target_inventory 方法")
        rows = inventory(refresh_routes=False)
        if inspect.isawaitable(rows):
            close = getattr(rows, "close", None)
            if callable(close):
                close()
            raise RuntimeError("target_inventory 为异步接口，降级到 sqlite")
        out: list[WindowInfo] = []
        for row in rows or ():
            platform = _row_get(row, "platform_id", "platform")
            kind = _kind_of(_row_get(row, "scope_kind", "kind"))
            peer = _row_get(row, "participant_id") or _row_get(row, "group_id")
            if not platform or not peer or peer == "*":
                continue  # 通配模板不是具体注入对象
            display = _row_get(row, "display_name", "participant_name")
            roles = row.get("roles") if isinstance(row, dict) else getattr(row, "roles", None)
            out.append(_make_window(_umo_for(platform, kind, peer), platform, kind, peer,
                                    "" if display == peer else display,
                                    _persona_from_roles(roles), "companion_api"))
        return _dedupe(out)

    def _from_sqlite(self) -> list[WindowInfo]:
        """② 只读陪伴库：自适应探测表结构，逐表 try/except（任何 schema 变化降级）。"""
        if not Path(self.db_path).is_file():
            raise FileNotFoundError("陪伴插件数据库不存在: %s" % self.db_path)
        conn = _open_readonly(self.db_path)
        try:
            tables = {str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            records: list[tuple] = []
            nicks: dict = {}
            errors: list[str] = []
            for loader in (_collect_scope_rows, _collect_routes, _collect_bindings,
                           _collect_nicks):
                try:
                    result = loader(conn, tables)
                except sqlite3.Error as exc:
                    errors.append(str(exc))
                    continue
                if loader is _collect_nicks:
                    nicks = result
                else:
                    records.extend(result)
        finally:
            conn.close()
        items = _dedupe(_record_to_window(record, nicks) for record in records)
        if not items and errors:
            raise sqlite3.DatabaseError("；".join(errors[:3]))
        return items

    def _from_manual(self) -> list[WindowInfo]: return _dedupe(_manual_to_window(item) for item in self._manual)

    def _private_access(self, window) -> bool | None:
        """查 identity_grants 的 conversation.reply 授权（仅提示）。"""
        try:
            if not Path(self.db_path).is_file():
                return None
            conn = _open_readonly(self.db_path)
            try:
                tables = {str(row[0]) for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                suffix = ":%s" % window.native_id
                sql = ("SELECT subject_id FROM identity_grants "
                       "WHERE capability = 'conversation.reply'")
                for row in _rows(conn, tables, "identity_grants", sql):
                    if str(row["subject_id"]).endswith(suffix):
                        return True
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            logger.debug("读取陪伴插件授权失败（仅提示，忽略）", exc_info=True)
        return None
