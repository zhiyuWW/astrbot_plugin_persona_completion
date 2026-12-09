# -*- coding: utf-8 -*-
"""重建引擎单测：评分确定性、硬触发、确定性重建、无损拆分、回滚与自动开关。"""
import core.rebuild as rebuild_mod
from core.models import Entry
from core.rebuild import RebuildEngine, _split_text, _signature
from core import constants as C


def _fill(store, count=36, per=3, oversize=0):
    """造 count 条条目，按主题分章（每个主题一条章）。"""
    store.create_chapter("intimate", "主题章", "", 10, chapter_id="intimate-t1")
    topics = ["亲密互动中的节奏与停顿描写", "语言自然化的口语短句与语气词",
              "前戏过程中的感受调动与反馈", "日常互动里的主动示好与调侃"]
    for i in range(count):
        text = ("%s 第 %d 条正文。" % (topics[i % len(topics)], i)) * per
        if i < oversize:
            text = (topics[i % len(topics)] + "。") * 120  # > 900 字符
        store.create_entry(Entry(
            entry_id="intimate-t1-%04d" % (i + 1), type_id="intimate",
            chapter_id="intimate-t1", title="条目 %d" % i, text=text,
            source_heading="主题 %d > 小节" % (i % 4), content_hash=""))
    return count


def test_score_deterministic_and_range(store):
    _fill(store)
    engine = RebuildEngine(store)
    first, second = engine.compute_score("intimate"), engine.compute_score("intimate")
    assert first.score == second.score and 0 <= first.score <= 100
    assert first.per_chapter and first.hard_triggers is not None


def test_hard_triggers(store):
    store.create_chapter("intimate", "唯一章", "", 10, chapter_id="intimate-only")
    for i in range(10):
        text = ("内容" * 500) if i < 2 else ("正常长度的一段正文内容。")
        store.create_entry(Entry(entry_id="intimate-only-%04d" % (i + 1), type_id="intimate",
                                 chapter_id="intimate-only", title="t", text=text))
    metrics = RebuildEngine(store).compute_score("intimate")
    assert "chapter_share" in metrics.hard_triggers
    assert "oversize_ratio" in metrics.hard_triggers
    assert metrics.score > 0


def test_rebuild_deterministic_and_lossless(store):
    _fill(store, count=40)
    engine = RebuildEngine(store)
    before = sorted("".join(e.text for e in store.list_entries()))
    first = engine.rebuild("intimate", reason="test")
    assert first["ok"] is True and first["chapters_after"] >= 2
    after = sorted("".join(e.text for e in store.list_entries()))
    assert after == before
    assert store.stats()["entries"] == 40
    chapter_ids = [c.chapter_id for c in store.list_chapters("intimate")]
    titles = [c.title for c in store.list_chapters("intimate")]
    second = engine.rebuild("intimate", reason="test")
    assert second["ok"] is True
    assert [c.chapter_id for c in store.list_chapters("intimate")] == chapter_ids
    assert [c.title for c in store.list_chapters("intimate")] == titles
    history = store.list_rebuilds(5)
    assert len(history) == 2 and history[0]["result"]["ok"] is True


def test_rebuild_split_oversize(store):
    store.create_chapter("intimate", "长章", "", 10, chapter_id="intimate-long")
    text = "\n\n".join(["段落 %d：" % i + "描写内容" * 40 for i in range(12)])
    store.create_entry(Entry(entry_id="intimate-long-0001", type_id="intimate",
                             chapter_id="intimate-long", title="超长", text=text))
    result = RebuildEngine(store).rebuild("intimate")
    assert result["ok"] is True and result["split"] >= 1
    entries = store.list_entries("intimate")
    assert len(entries) == result["split"] + 1
    assert sorted("\n\n".join(e.text for e in entries)) == sorted(text)


def test_rebuild_rollback_on_signature_mismatch(store, monkeypatch):
    _fill(store, count=24)
    chapters_before = [c.chapter_id for c in store.list_chapters("intimate")]
    texts_before = sorted(e.text for e in store.list_entries())
    real, calls = rebuild_mod._signature, {"n": 0}

    def fake(texts):
        calls["n"] += 1
        return real(texts) if calls["n"] == 1 else "deadbeef"

    monkeypatch.setattr(rebuild_mod, "_signature", fake)
    result = RebuildEngine(store).rebuild("intimate")
    assert result["ok"] is False and "无损校验失败" in result["error"]
    assert [c.chapter_id for c in store.list_chapters("intimate")] == chapters_before
    assert sorted(e.text for e in store.list_entries()) == texts_before


def test_need_and_auto_rebuild(store):
    engine = RebuildEngine(store)
    assert engine.need_rebuild("intimate", 0) is True
    assert engine.auto_rebuild_if_needed("intimate", 0, auto=False) is None
    _fill(store, count=24)
    assert engine.auto_rebuild_if_needed("intimate", 0, auto=True)["ok"] is True


class _FakeEmbedder:
    """测试用 embedder：返回确定性向量（不同文本同向量，只为触发写库路径）。"""

    model_name = "fake"

    def embed(self, texts):
        return [[0.1, 0.2, 0.3, 0.4] for _ in texts]


def _fill_two_chapters(store, count=6):
    for index, chapter_id in enumerate(("intimate-c1", "intimate-c2")):
        store.create_chapter("intimate", chapter_id, "", 10, chapter_id=chapter_id)
        for i in range(count):
            store.create_entry(Entry(
                entry_id="%s-%04d" % (chapter_id, i + 1), type_id="intimate",
                chapter_id=chapter_id, title="主题 %d" % index,
                text="第 %d 章第 %d 条正文，%s。" % (index, i, "描写内容" * (i + 1))))


def test_compute_score_readonly_without_persist(store):
    """P1-9：只读评分（含 need_rebuild）不写 entry_vectors；显式 persist=True 才落库。"""
    _fill_two_chapters(store)
    engine = RebuildEngine(store, _FakeEmbedder())
    engine.need_rebuild("intimate", 0)
    engine.compute_score("intimate")
    assert store.get_entry_embeddings("fake") == {}
    engine.compute_score("intimate", persist=True)
    vectors = store.get_entry_embeddings("fake")
    assert len(vectors) == store.stats()["entries"] == 12


def test_split_text_is_lossless():
    text = "第一段内容。\n\n第二段内容。\n\n第三段内容。"
    chunks = _split_text(text, 5)
    assert "\n\n".join(chunks) == text and all(chunks)
    assert _signature([text]) == _signature(chunks)
