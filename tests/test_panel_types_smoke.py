# -*- coding: utf-8 -*-
"""新增面板路由冒烟测试：类型管理（GET/POST types、POST types/delete）与注入对象批量设置。

与 tests/test_panel_smoke.py 同一套思路（FakeRequest/FakeStore，不启 Web 服务器），
但单独成文件：主冒烟文件已接近单文件 400 行门禁上限，拆开更清晰。
覆盖：stats 结构、新增/更新类型、空名称 400、删除需 force、有条目 409、
批量动作（mode/types/boundary）生效、非法动作 400、写路由 fail-closed 403。
"""
from __future__ import annotations

import asyncio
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
    def __init__(self, entry_id):
        self.entry_id = entry_id
        self.type_id = C.TYPE_INTIMATE
        self.chapter_id = "intimate-ch01"
        self.title = "标题"
        self.text = "正文内容"
        self.status = "active"


class FakeStore:
    """内存版 LibraryStore：language 类型故意只有空章节、没有条目，用于覆盖 force 分支。"""

    def __init__(self):
        self.entries = {"intimate-ch01-0001": FakeEntry("intimate-ch01-0001")}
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
        return [dict(row, entry_count=0, char_count=0) for row in self.chapters.values()
                if not type_id or row["type_id"] == type_id]

    def list_entries(self, type_id=None, chapter_id=None, **kwargs):
        return [row for row in self.entries.values()
                if (not type_id or row.type_id == type_id)
                and (not chapter_id or row.chapter_id == chapter_id)]

    def get_target(self, umo):
        return self.targets.get(umo) or M.TargetBinding(umo=umo, mode="inject")

    def upsert_target(self, binding):
        self.targets[binding.umo] = binding
        return binding


class FakePlugin:
    def __init__(self, panel_user_ids=("alice",)):
        self.config = {"advanced": {"panel_user_ids": list(panel_user_ids)}}
        self.store = FakeStore()
        self.context = None
        self.logger = None

    def get_settings(self):
        return {"injection": {"enabled": True}}

    def diag(self):
        return {"degraded": False}


def _api(panel_user_ids=("alice",)):
    return PanelApi(FakePlugin(panel_user_ids=panel_user_ids))


def _run(coro):
    return asyncio.run(coro)


def test_types_list_includes_stats():
    """GET /panel/types：每项带 stats{chapters,entries}，供前端自适应展示。"""
    payload = _run(_api().api_types_get())
    assert payload["ok"] is True and payload["status"] == 200
    items = payload["data"]["items"]
    assert payload["data"]["total"] == len(items) == 2
    for item in items:
        assert {"chapters", "entries"} <= set(item["stats"])
    by_id = {item["type_id"]: item for item in items}
    assert by_id[C.TYPE_INTIMATE]["stats"] == {"chapters": 1, "entries": 1, "chars": 4, "inbox_entries": 0}
    assert by_id[C.TYPE_LANGUAGE]["stats"]["entries"] == 0
    assert by_id[C.TYPE_LANGUAGE]["stats"]["chapters"] == 1


def test_type_save_creates_then_updates():
    """POST /panel/types：先新增（created=true），再同 id 更新（created=false）。"""
    api = _api()
    created = _run(api.api_types_save(FakeRequest(body={"name": "调解指南", "description": "说明", "order": 30})))
    assert created["ok"] is True and created["data"]["created"] is True
    new_id = created["data"]["type"]["type_id"]
    assert new_id.startswith("type-")  # 缺 type_id 时按名称生成稳定 ID
    updated = _run(api.api_types_save(FakeRequest(
        body={"type_id": new_id, "name": "改名后", "description": "新说明", "order": 31})))
    assert updated["ok"] is True and updated["data"]["created"] is False
    assert updated["data"]["type"]["name"] == "改名后"
    assert len(api.plugin.store.types) == 3  # 更新不新增行


def test_type_save_requires_description_for_new_type():
    """新增类型必须填写一句边界说明（种类是最高层级，边界要清楚）；更新已有类型不强制。"""
    api = _api()
    denied = _run(api.api_types_save(FakeRequest(body={"name": "新种类"})))
    assert denied["ok"] is False and denied["status"] == 400
    assert "边界说明" in denied["error"]
    assert len(api.plugin.store.types) == 2  # 拒绝时没有写库
    updated = _run(api.api_types_save(FakeRequest(
        body={"type_id": C.TYPE_INTIMATE, "name": "示例种类 A", "description": ""})))
    assert updated["ok"] is True and updated["data"]["created"] is False


def test_type_save_rejects_empty_name():
    payload = _run(_api().api_types_save(FakeRequest(body={"name": "   "})))
    assert payload["ok"] is False and payload["status"] == 400
    assert "名称" in payload["error"]


def test_type_delete_requires_force_when_chapters_exist():
    """只有空章节的类型：不带 force 需确认（409），带 force=true 才真删。"""
    api = _api()
    denied = _run(api.api_types_delete(FakeRequest(body={"type_id": C.TYPE_LANGUAGE})))
    assert denied["ok"] is False and denied["status"] == 409
    assert "force=true" in denied["error"]
    assert C.TYPE_LANGUAGE in api.plugin.store.types  # 拒绝时没有写库
    forced = _run(api.api_types_delete(FakeRequest(body={"type_id": C.TYPE_LANGUAGE, "force": True})))
    assert forced["ok"] is True and forced["data"]["deleted"] is True
    remaining = [item["type_id"] for item in _run(api.api_types_get())["data"]["items"]]
    assert C.TYPE_LANGUAGE not in remaining
    assert all(row["type_id"] != C.TYPE_LANGUAGE for row in api.plugin.store.chapters.values())


def test_type_delete_rejects_type_with_entries():
    """有条目的类型一律 409（先删/移条目），即使带 force 也不行。"""
    api = _api()
    denied = _run(api.api_types_delete(FakeRequest(body={"type_id": C.TYPE_INTIMATE, "force": True})))
    assert denied["ok"] is False and denied["status"] == 409
    assert "条目" in denied["error"]
    remaining = [item["type_id"] for item in _run(api.api_types_get())["data"]["items"]]
    assert C.TYPE_INTIMATE in remaining


def test_targets_batch_applies_each_action():
    """POST /panel/targets/batch：mode / types 两种动作逐 umo 生效并回条数。"""
    api = _api()
    mode = _run(api.api_targets_batch(FakeRequest(
        body={"umos": ["u1", "u2"], "action": "mode", "value": "off"})))
    assert mode["ok"] is True and mode["data"]["updated"] == 2
    assert api.plugin.store.targets["u1"].mode == "off"
    assert api.plugin.store.targets["u1"].enabled is False  # mode=off 同步 enabled
    assert api.plugin.store.targets["u2"].mode == "off"

    typed = _run(api.api_targets_batch(FakeRequest(
        body={"umos": ["u1"], "action": "types", "value": [C.TYPE_LANGUAGE]})))
    assert typed["ok"] is True and typed["data"]["updated"] == 1
    assert api.plugin.store.targets["u1"].allowed_types == [C.TYPE_LANGUAGE]

    legacy = _run(api.api_targets_batch(FakeRequest(
        body={"umos": ["u2"], "action": "boundary", "value": 3})))
    assert legacy["ok"] is False and legacy["status"] == 400  # 边界等级维度已删除


def test_targets_batch_empty_types_clears_grants():
    """批量 types 空列表 = 清空授权（不再 400）：落库 allowed_types=[] / allowed_type_names=[]。"""
    api = _api()
    typed = _run(api.api_targets_batch(FakeRequest(
        body={"umos": ["u1"], "action": "types", "value": [C.TYPE_LANGUAGE]})))
    assert typed["ok"] is True
    assert api.plugin.store.targets["u1"].allowed_types == [C.TYPE_LANGUAGE]
    cleared = _run(api.api_targets_batch(FakeRequest(
        body={"umos": ["u1", "u2"], "action": "types", "value": []})))
    assert cleared["ok"] is True and cleared["data"]["updated"] == 2
    for umo in ("u1", "u2"):
        assert api.plugin.store.targets[umo].allowed_types == []
        assert api.plugin.store.targets[umo].allowed_type_names == []


def test_targets_batch_types_with_also_mode_sets_mode_together():
    """also_mode：应用类型即注入 / 取消类型即不注入，两字段同一次请求落库；缺省不改注入状态。"""
    api = _api()
    applied = _run(api.api_targets_batch(FakeRequest(body={
        "umos": ["u1"], "action": "types", "value": [C.TYPE_LANGUAGE], "also_mode": "inject"})))
    assert applied["ok"] is True and applied["data"]["also_mode"] == "inject"
    saved = api.plugin.store.targets["u1"]
    assert saved.allowed_types == [C.TYPE_LANGUAGE]
    assert saved.mode == "inject" and saved.enabled is True
    cleared = _run(api.api_targets_batch(FakeRequest(body={
        "umos": ["u1"], "action": "types", "value": [], "also_mode": "off"})))
    assert cleared["ok"] is True and cleared["data"]["also_mode"] == "off"
    saved = api.plugin.store.targets["u1"]
    assert saved.allowed_types == [] and saved.mode == "off" and saved.enabled is False
    # 缺省 also_mode ⇒ 与旧版一致，不改注入状态
    _run(api.api_targets_batch(FakeRequest(
        body={"umos": ["u2"], "action": "mode", "value": "off"})))
    keep = _run(api.api_targets_batch(FakeRequest(
        body={"umos": ["u2"], "action": "types", "value": [C.TYPE_LANGUAGE]})))
    assert keep["ok"] is True and keep["data"]["also_mode"] is None
    assert api.plugin.store.targets["u2"].mode == "off"
    # 非法 also_mode：先校验后写库 ⇒ 400 且不落库
    denied = _run(api.api_targets_batch(FakeRequest(body={
        "umos": ["u3"], "action": "types", "value": [C.TYPE_LANGUAGE], "also_mode": "on"})))
    assert denied["ok"] is False and denied["status"] == 400
    assert "u3" not in api.plugin.store.targets


def test_target_upsert_rejects_recall_only_mode():
    """写入侧不再接受 recall_only：POST /panel/targets 400 且不落库。"""
    api = _api()
    payload = _run(api.api_target_upsert(FakeRequest(body={"umo": "u9", "mode": "recall_only"})))
    assert payload["ok"] is False and payload["status"] == 400
    assert "off / inject" in payload["error"]
    assert "u9" not in api.plugin.store.targets


def test_targets_batch_rejects_recall_only_and_keeps_db():
    """批量 also_mode / mode 写 recall_only 一律 400，且该窗口既有状态与授权都不变。"""
    api = _api()
    _run(api.api_targets_batch(FakeRequest(
        body={"umos": ["u1"], "action": "mode", "value": "inject"})))
    assert api.plugin.store.targets["u1"].mode == "inject"
    for body in (
        {"umos": ["u1"], "action": "types", "value": [C.TYPE_LANGUAGE], "also_mode": "recall_only"},
        {"umos": ["u1"], "action": "mode", "value": "recall_only"},
    ):
        denied = _run(api.api_targets_batch(FakeRequest(body=body)))
        assert denied["ok"] is False and denied["status"] == 400
        assert "off / inject" in denied["error"]
    saved = api.plugin.store.targets["u1"]
    assert saved.mode == "inject" and saved.allowed_types == []  # 校验先于写库，库内不变


def test_targets_batch_rejects_unknown_action():
    payload = _run(_api().api_targets_batch(FakeRequest(
        body={"umos": ["u1"], "action": "drop-db", "value": 1})))
    assert payload["ok"] is False and payload["status"] == 400
    assert "mode / types" in payload["error"]


def test_targets_batch_requires_umos():
    payload = _run(_api().api_targets_batch(FakeRequest(body={"action": "mode", "value": "inject"})))
    assert payload["ok"] is False and payload["status"] == 400
    assert "umo" in payload["error"]


def test_new_write_routes_fail_closed_without_panel_user_ids():
    """P0-2：新增的类型写路由与批量设置路由同样 fail-closed 403，且不写库。"""
    api = _api(panel_user_ids=())
    before_types = dict(api.plugin.store.types)
    denied = [
        _run(api.api_types_save(FakeRequest(body={"name": "偷偷加"}))),
        _run(api.api_types_delete(FakeRequest(body={"type_id": C.TYPE_LANGUAGE, "force": True}))),
        _run(api.api_targets_batch(FakeRequest(body={"umos": ["u1"], "action": "mode", "value": "inject"}))),
    ]
    for payload in denied:
        assert payload["ok"] is False and payload["status"] == 403
        assert "advanced.panel_user_ids" in payload["error"]
    assert api.plugin.store.types == before_types  # 写没发生
    assert api.plugin.store.targets == {}
    read = _run(api.api_types_get())
    assert read["ok"] is True and read["_meta"]["weak_auth"] is True
