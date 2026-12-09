# -*- coding: utf-8 -*-
"""存储层单测：CRUD、FTS、事务回滚、revision、向量、统计与历史。"""
import threading

import pytest

from core.models import Entry, TargetBinding


def test_ensure_and_list_types(store):
    types = store.list_types()
    assert [t.type_id for t in types] == ["intimate", "language"]
    assert types[0].name


def test_chapter_crud_and_delete_moves_entries(store):
    chapter = store.create_chapter("intimate", "新章", "摘要", 5)
    assert chapter.chapter_id == "intimate-新章"[:0] or chapter.chapter_id.startswith("intimate-")
    store.create_entry(Entry(entry_id="intimate-x-0001", type_id="intimate",
                             chapter_id=chapter.chapter_id, title="t", text="正文内容"))
    assert store.get_chapter(chapter.chapter_id).entry_count == 1
    assert store.update_chapter(chapter.chapter_id, title="改名").title == "改名"
    assert store.delete_chapter(chapter.chapter_id) is True
    assert store.get_entry("intimate-x-0001").chapter_id == "intimate-inbox"
    with pytest.raises(ValueError):
        store.delete_chapter("intimate-inbox")


def test_entry_crud_fts_and_stats(store):
    store.create_chapter("intimate", "A4", "", 10)
    store.create_entry(Entry(entry_id="intimate-a4-0001", type_id="intimate",
                             chapter_id="intimate-a4", title="问候", text="今天天气很好，适合散步。"))
    store.create_entry(Entry(entry_id="intimate-a4-0002", type_id="intimate",
                             chapter_id="intimate-a4", title="告别", text="明天再聊。"))
    hits = store.list_entries(keyword="散步")
    assert [e.entry_id for e in hits] == ["intimate-a4-0001"]
    assert store.list_entries(keyword="不存在的词") == []
    stats = store.stats("intimate")
    assert stats["entries"] == 2 and stats["chars"] >= 10 and stats["chapters"] == 1


def test_update_writes_revision(store):
    store.create_entry(Entry(entry_id="intimate-a0-0001", type_id="intimate",
                             chapter_id="intimate-a0", title="t", text="旧文本"))
    updated = store.update_entry("intimate-a0-0001", text="新文本", reason="refine:x#y")
    assert updated.text == "新文本"
    revisions = store.list_entry_revisions("intimate-a0-0001")
    assert revisions and revisions[0]["text"] == "旧文本"
    assert revisions[0]["reason"] == "refine:x#y"


def test_transaction_rollback_and_nested(store):
    store.create_entry(Entry(entry_id="intimate-a0-0001", type_id="intimate",
                             chapter_id="intimate-a0", title="t", text="原始"))
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.update_entry("intimate-a0-0001", text="事务内改")
            with store.transaction():
                store.update_entry("intimate-a0-0001", text="嵌套改")
            assert store.get_entry("intimate-a0-0001").text == "嵌套改"
            raise RuntimeError("回滚")
    assert store.get_entry("intimate-a0-0001").text == "原始"


def test_delete_entries_and_bulk_move(store):
    for i in range(3):
        store.create_entry(Entry(entry_id="intimate-a0-%04d" % (i + 1), type_id="intimate",
                                 chapter_id="intimate-a0", title="t", text="正文 %d" % i))
    store.create_chapter("intimate", "B1", "", 20)
    assert store.bulk_update_chapter(["intimate-a0-0001", "intimate-a0-0002"], "intimate-b1") == 2
    assert store.get_entry("intimate-a0-0001").chapter_id == "intimate-b1"
    assert store.delete_entries(["intimate-a0-0003", "不存在的 id"]) == 1
    assert store.get_entry("intimate-a0-0003") is None


def test_bulk_move_rejects_missing_chapter(store):
    """P1-5：移到不存在的章必须拒绝，条目 chapter_id 保持不变。"""
    store.create_entry(Entry(entry_id="intimate-a0-0001", type_id="intimate",
                             chapter_id="intimate-a0", title="t", text="正文"))
    with pytest.raises(ValueError):
        store.bulk_update_chapter(["intimate-a0-0001"], "intimate-不存在")
    assert store.get_entry("intimate-a0-0001").chapter_id == "intimate-a0"


def test_delete_entries_archives_revision(store):
    """P2-1：删除前留档——revision(reason='delete') 可查，kv 保留元数据快照。"""
    store.create_entry(Entry(entry_id="intimate-a0-0001", type_id="intimate",
                             chapter_id="intimate-a0", title="留档", text="误删正文"))
    assert store.delete_entries(["intimate-a0-0001"]) == 1
    revisions = store.list_entry_revisions("intimate-a0-0001")
    assert revisions and revisions[0]["reason"] == "delete"
    assert revisions[0]["text"] == "误删正文"
    archived = store._rows("SELECT value FROM kv WHERE key LIKE 'batch_delete:%'")
    assert archived and "intimate-a0-0001" in archived[0]["value"]
    assert "留档" in archived[0]["value"]


def test_concurrent_read_write_smoke(store):
    """P1-4：读操作加锁，写事务与并发读交替不报错、不读到未提交中间态。"""
    store.create_entry(Entry(entry_id="intimate-a0-0001", type_id="intimate",
                             chapter_id="intimate-a0", title="t", text="初始文本"))
    errors = []

    def writer():
        try:
            for i in range(40):
                with store.transaction():
                    store.update_entry("intimate-a0-0001", text="未提交中间态 %d" % i)
                    store.update_entry("intimate-a0-0001", text="已提交文本 %d" % i)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader():
        try:
            for _ in range(120):
                entry = store.get_entry("intimate-a0-0001")
                assert entry is not None and len(store.list_entries()) == 1
                assert not entry.text.startswith("未提交中间态"), "读到未提交事务的中间态"
                assert entry.text == "初始文本" or entry.text.startswith("已提交文本 ")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert not errors, errors


def test_embeddings_roundtrip(store):
    store.create_entry(Entry(entry_id="intimate-a0-0001", type_id="intimate",
                             chapter_id="intimate-a0", title="t", text="向量"))
    store.set_entry_embedding("intimate-a0-0001", "test", [0.1, -0.25, 3.0])
    vectors = store.get_entry_embeddings("test")
    assert [round(x, 4) for x in vectors["intimate-a0-0001"]] == [0.1, -0.25, 3.0]


def test_targets_and_kv(store):
    target = TargetBinding(umo="webchat:FriendMessage:a", enabled=True, mode="inject",
                           allowed_types=["intimate"], note="x")
    store.upsert_target(target)
    assert store.get_target("webchat:FriendMessage:a").mode == "inject"
    assert store.list_targets()[0].umo == "webchat:FriendMessage:a"
    assert store.delete_target("webchat:FriendMessage:a") is True
    store.set_kv("dup_char_ratio", 0.25)
    assert store.get_kv("dup_char_ratio") == 0.25
    assert store.get_kv("none", 7) == 7


def test_import_rebuild_history(store):
    store.record_import_run({"started_at": "a", "finished_at": "b", "scanned_files": 2,
                             "parsed_entries": 3, "added": 2, "errors": ["e"], "report": {"k": 1}})
    run = store.list_import_runs(5)[0]
    assert run["added"] == 2 and run["errors"] == ["e"] and run["report"] == {"k": 1}
    store.record_rebuild({"score": 50.0}, {"type_id": "intimate", "ok": True})
    rebuild = store.list_rebuilds(5)[0]
    assert rebuild["type_id"] == "intimate" and rebuild["result"]["ok"] is True
    assert rebuild["metrics"]["score"] == 50.0


def test_fts_fallback_like_path(store):
    """keyword 命中不到 FTS 时走 LIKE 兜底（标点/短词）。"""
    store.create_entry(Entry(entry_id="intimate-a0-0001", type_id="intimate",
                             chapter_id="intimate-a0", title="标点", text="他说：“走吧”。"))
    assert [e.entry_id for e in store.list_entries(keyword="走吧")] == ["intimate-a0-0001"]


def test_has_active_entries_single_query(store):
    """v66 P1-2：判「库是否为空」只发 1 条 LIMIT 1 存在性 SQL，不再跑 stats 的 4 条聚合。"""
    trace = []
    store._conn.set_trace_callback(trace.append)
    try:
        assert store.has_active_entries() is False  # 空库
        store.create_entry(Entry(entry_id="intimate-h-0001", type_id="intimate",
                                 chapter_id="intimate-a0", title="归档", text="归档正文",
                                 status="archived"))
        trace.clear()
        assert store.has_active_entries() is False  # 只有归档条目同样视为空
        store.create_entry(Entry(entry_id="intimate-h-0002", type_id="intimate",
                                 chapter_id="intimate-a0", title="活跃", text="活跃正文"))
        trace.clear()
        assert store.has_active_entries() is True
    finally:
        store._conn.set_trace_callback(None)
    assert len(trace) == 1, trace  # 只发 1 条 SQL
    assert "FROM entries" in trace[0] and "LIMIT 1" in trace[0]
    assert "COUNT" not in trace[0].upper() and "SUM(" not in trace[0].upper()


def test_record_turn_persists_full_diagnostics(store):
    """v66 P1-3：pipeline 传入的 13 项诊断全部落库，list_turns 反序列化回同值。"""
    record = dict(ts="2026-12-07T10:00:00", umo="webchat:FriendMessage:a", kind="private",
                  status="ok", query="问题", candidate_ids=["intimate-a0-0001", "intimate-a0-0002"],
                  recall_source="vector", should_inject=True, overall=0.75,
                  confidences={"intimate-a0-0001": 0.6, "intimate-a0-0002": 0.4},
                  selected=["intimate-a0-0001"], injected=["intimate-a0-0001"],
                  degraded=False, latency_ms=12, reason="原因", block_chars=34)
    store.record_turn(record)
    row = store.list_turns(1)[0]
    assert row["status"] == "ok" and row["recall_source"] == "vector"
    assert row["candidate_ids"] == record["candidate_ids"]
    assert row["confidences"] == record["confidences"]
    assert row["selected"] == ["intimate-a0-0001"] and row["injected"] == ["intimate-a0-0001"]
    assert row["overall"] == 0.75 and row["block_chars"] == 34 and row["should_inject"] is True
    assert row["latency_ms"] == 12 and row["degraded"] is False
    assert row["created_at"] == "2026-12-07T10:00:00"  # ts 与 created_at 重叠：只落一份


def test_turn_logs_old_schema_migrated_and_readable(tmp_path):
    """v66 P1-3：按老 schema 建库 → 启动时幂等补列，老行可读、新行全字段可写。"""
    import sqlite3

    from core.store import LibraryStore

    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE turn_logs (log_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "umo TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '', "
                 "query TEXT NOT NULL DEFAULT '', injected TEXT NOT NULL DEFAULT '[]', "
                 "reason TEXT NOT NULL DEFAULT '', latency_ms INTEGER NOT NULL DEFAULT 0, "
                 "degraded INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT '')")
    conn.execute("INSERT INTO turn_logs(umo) VALUES('old-window')")
    conn.commit()
    conn.close()
    db = LibraryStore(path)
    try:
        old = db.list_turns(5)[0]
        assert old["umo"] == "old-window" and old["injected"] == []
        assert old["status"] == "" and old["candidate_ids"] == []
        assert old["confidences"] == {} and old["selected"] == []
        assert old["should_inject"] is False and old["block_chars"] == 0 and old["overall"] == 0.0
        db.record_turn({"umo": "u", "status": "skip", "candidate_ids": ["a"],
                        "confidences": {"a": 0.1}, "selected": [], "block_chars": 0,
                        "recall_source": "none"})
        fresh = db.list_turns(1)[0]
        assert fresh["status"] == "skip" and fresh["candidate_ids"] == ["a"]
        assert fresh["confidences"] == {"a": 0.1} and fresh["recall_source"] == "none"
    finally:
        db.close()
