# -*- coding: utf-8 -*-
"""种类授权按名称生效（fail-closed）：重建/改名后旧授权失效、默认零注入、跨窗口隔离。"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from core import constants as C
from core import injection_log as ILOG
from core import rebuild_full as R
from core.models import Entry, JudgeDecision, RecallCandidate, TargetBinding
from core.panel_actions import _apply_batch
from core.panel_guard import PanelError
from core.pipeline import InjectionPipeline, type_allowed
from core.store import LibraryStore

UMO_A = "webchat:FriendMessage:window-a"
UMO_B = "webchat:FriendMessage:window-b"
UMO_C = "webchat:FriendMessage:window-c"
T1, T2 = C.TYPE_INTIMATE, C.TYPE_LANGUAGE


class _Event:
    def __init__(self, umo=UMO_A):
        self.unified_msg_origin = umo


class _Req:
    def __init__(self, text="今天想聊点什么"):
        self.prompt, self.contexts = text, []


class _Recall:
    def __init__(self, entries):
        self.entries = list(entries)

    async def recall(self, query, ctx, limit=8, pool=24):
        allowed = [str(item) for item in (ctx.get("allowed_types") or [])]
        if not allowed:
            return []
        return [RecallCandidate(entry_id=e.entry_id, score=1.0, source="fts", type_id=e.type_id,
                                title=e.title) for e in self.entries
                if type_allowed(allowed, e.type_id)][:limit]


class _Judge:
    async def decide(self, candidates, ctx):
        ids = [c.entry_id for c in candidates]
        return JudgeDecision(should_inject=bool(ids), selected=ids, overall=0.9, reason="ok")


def _cfg():
    return {"injection": {"enabled": True, "require_binding": True, "timeout_seconds": 0,
                          "allowed_window_kinds": ["private"], "allow_unknown_kind": False},
            "judge": {"enabled": True, "max_chars": 2000}, "retrieval": {}}


def _run(store, entries, umo=UMO_A):
    pipe = InjectionPipeline(store, _Recall(entries), _Judge(), _cfg(),
                             window_resolver=lambda _umo: {"kind": "private"})
    return asyncio.run(pipe.run(_Event(umo), _Req()))


def _entry(store, type_id, entry_id):
    chapter_id = type_id + "-a1"
    if store.get_chapter(chapter_id) is None:
        store.create_chapter(type_id, "章一", chapter_id=chapter_id)
    store.create_entry(Entry(entry_id=entry_id, type_id=type_id, chapter_id=chapter_id,
                             title="标题" + entry_id, source_heading="节一",
                             text="正文内容足够长的占位文本" + entry_id))


def _grant(store, umo=UMO_A, ids=(T1,)):
    store.upsert_target(TargetBinding(umo=umo, enabled=True, mode="inject",
                                      allowed_types=list(ids), note=""))
    return store.get_target(umo)


def test_rename_type_after_grant_disables_injection(store):
    """① 授权按名称生效：种类改名 ⇒ 该窗口零注入，原因可断言。"""
    _entry(store, T1, "int-a")
    target = _grant(store, ids=[T1])
    assert target.allowed_type_names == ["示例种类 A"]
    store.update_type(T1, name="示例种类 A（改名）")
    ILOG.reset()
    result = _run(store, store.list_entries())
    assert result.injected == [] and result.block == ""
    assert "grant_stale_name" in result.reason
    assert ILOG.recent(1)[0]["reason"] == "grant_stale_name"
    assert store.resolve_grant(store.get_target(UMO_A)) == {
        "type_ids": [], "stale_names": ["示例种类 A"], "wildcard": False, "recorded": True}


def test_same_name_after_rebuild_keeps_grant(store):
    """② 名称未变 ⇒ 重建/重放后仍按授权注入（新 id 也能按名称对上）。"""
    _entry(store, T1, "int-a")
    _grant(store, ids=[T1])
    # 模拟「全量重建后种类复用同一名称、id 变化」：旧 id 删除、新 id 同名称
    store.delete_type(T1)
    store.ensure_type("intimate-rebuilt", "示例种类 A", "重建后的同名种类", 0)
    store.update_entry("int-a", type_id="intimate-rebuilt", chapter_id="intimate-rebuilt-a1")
    result = _run(store, store.list_entries())
    assert result.injected == ["int-a"]


def test_unregistered_window_is_zero_injection(store):
    """③ 从未登记的窗口 ⇒ 零注入（require_binding 默认 true）。"""
    _entry(store, T1, "int-a")
    assert store.get_target(UMO_C) is None
    result = _run(store, store.list_entries(), umo=UMO_C)
    assert result.injected == [] and result.block == ""
    assert "未配置注入对象" in result.reason


def test_empty_null_and_unknown_grants_are_zero(store):
    """④ allowed_types=[] / NULL / 含未知项 ⇒ 零注入。"""
    _entry(store, T1, "int-a")
    _entry(store, T2, "lang-a")
    entries = store.list_entries()
    _grant(store, umo=UMO_A, ids=[])
    assert _run(store, entries, umo=UMO_A).injected == []
    _grant(store, umo=UMO_B, ids=["type-ghost"])
    assert store.get_target(UMO_B).allowed_type_names == [""]
    assert _run(store, entries, umo=UMO_B).injected == []
    # NULL 授权（历史行等价语义）：直接构造不授予任何种类的绑定
    store.upsert_target(TargetBinding(umo=UMO_C, enabled=True, mode="inject", allowed_types=None))
    assert store.get_target(UMO_C).allowed_types == []
    assert _run(store, entries, umo=UMO_C).injected == []


def test_wildcard_only_when_user_explicit_and_rebuild_never_creates_grants(store, tmp_path):
    """⑤ "*" 只在用户显式选择时存在；重建/adopt 不产生也不扩写任何授权。"""
    _entry(store, T1, "int-a")
    _entry(store, T2, "lang-a")
    _grant(store, umo=UMO_A, ids=["*"])
    assert store.get_target(UMO_A).allowed_type_names == ["*"]
    assert sorted(_run(store, store.list_entries(), umo=UMO_A).injected) == ["int-a", "lang-a"]

    # 全量重建（adopt 落库）不得创建/改写 targets
    source = tmp_path / "素材"
    source.mkdir()
    (source / "小教材.md").write_text("# 日常勾引\n\n先放慢动作，手掌贴住后颈，再靠近耳边说话。" * 3,
                                      encoding="utf-8")
    before = [(t.umo, t.allowed_types, t.allowed_type_names) for t in store.list_targets()]
    asyncio.run(R.run_full(store, [str(source)], {}, None, apply=True))
    after = [(t.umo, t.allowed_types, t.allowed_type_names) for t in store.list_targets()]
    assert after == before  # 重建不改写任何授权：已有 "*" 原样保留、也不会新增
    assert [t.umo for t in store.list_targets() if "*" in (t.allowed_types or [])] == [UMO_A]


def test_rebuild_adopt_never_creates_binding_for_unbound_windows(store, tmp_path):
    """⑤续 空授权库：adopt 之后依然没有任何窗口被默认授权。"""
    source = tmp_path / "素材"
    source.mkdir()
    (source / "小教材.md").write_text("# 日常勾引\n\n先放慢动作，手掌贴住后颈，再靠近耳边说话。" * 3,
                                      encoding="utf-8")
    assert store.list_targets() == []
    asyncio.run(R.run_full(store, [str(source)], {}, None, apply=True))
    assert store.list_targets() == []


def test_cross_window_grants_are_isolated(store):
    """⑥ 跨窗口隔离：A 的授权绝不影响 B；B 零注入。"""
    _entry(store, T1, "int-a")
    _entry(store, T2, "lang-a")
    entries = store.list_entries()
    _grant(store, umo=UMO_A, ids=[T1])
    assert _run(store, entries, umo=UMO_A).injected == ["int-a"]
    _grant(store, umo=UMO_B, ids=[T2])
    assert _run(store, entries, umo=UMO_B).injected == ["lang-a"]
    assert _run(store, entries, umo=UMO_A).injected == ["int-a"]
    assert _run(store, entries, umo=UMO_C).injected == []


def test_old_database_migration_adds_column_then_index_and_fails_closed(tmp_path):
    """DB 迁移：老库缺列先补列再建索引（幂等），旧行无名称快照 ⇒ 零注入不崩。"""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE targets (umo TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, "
                 "mode TEXT NOT NULL DEFAULT 'off', allowed_types TEXT NOT NULL DEFAULT '[]', "
                 "max_boundary_level INTEGER NOT NULL DEFAULT 1, note TEXT NOT NULL DEFAULT '', "
                 "updated_at TEXT NOT NULL DEFAULT '')")
    conn.execute("INSERT INTO targets(umo,enabled,mode,allowed_types) VALUES(?,?,?,?)",
                 (UMO_A, 1, "inject", '["intimate"]'))
    conn.commit()
    conn.close()
    store = LibraryStore(str(path))
    cols = {row[1] for row in store._rows("PRAGMA table_info(targets)")}
    assert "allowed_type_names" in cols
    _entry(store, T1, "int-a")
    assert store.get_target(UMO_A).allowed_type_names == []
    assert _run(store, store.list_entries()).injected == []
    reopened = LibraryStore(str(path))  # 幂等：重复启动不再 ALTER、不报错
    assert "allowed_type_names" in {row[1] for row in reopened._rows("PRAGMA table_info(targets)")}


def test_panel_batch_types_empty_clears_and_never_writes_implicit_wildcard():
    """写侧：空提交 = 显式撤销全部授权（fail-closed），不产生隐式 *；具体种类原样落库。"""
    binding = TargetBinding(umo=UMO_A, mode="inject", allowed_types=[T1])
    _apply_batch(binding, "types", [])
    assert binding.allowed_types == [] and binding.allowed_type_names == []
    _apply_batch(binding, "types", [T1])
    assert binding.allowed_types == [T1]
    _apply_batch(binding, "types", ["*"])
    assert binding.allowed_types == ["*"]


def test_panel_batch_empty_types_clears_names_and_stops_injection(store):
    """空列表批量落库：allowed_types=[] 与 allowed_type_names=[]，该窗口随即零注入（fail-closed）。"""
    _entry(store, T1, "int-a")
    _grant(store, ids=[T1])
    assert store.get_target(UMO_A).allowed_type_names == ["示例种类 A"]
    store.upsert_target(_apply_batch(store.get_target(UMO_A), "types", []))
    saved = store.get_target(UMO_A)
    assert saved.allowed_types == [] and saved.allowed_type_names == []
    assert _run(store, store.list_entries(), umo=UMO_A).injected == []
