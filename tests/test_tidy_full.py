# -*- coding: utf-8 -*-
"""语义整理落盘/回滚 + 全量重建原子性 + TOC 排除的回归测试。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from core import rebuild_full as R  # noqa: E402
from core import tidy as T  # noqa: E402
from core.importer import Importer  # noqa: E402
from core.importer_verify import strip_toc_blocks  # noqa: E402
from core.models import Section  # noqa: E402
from core.tidy_apply import adopt, rollback_proposal, save_proposal  # noqa: E402
from conftest import make_entry  # noqa: E402


def _seed_section(store):
    store.create_chapter("intimate", "测试章", "", 1, chapter_id="intimate-t1")
    store.upsert_section(Section(section_id="intimate-t1-s01", chapter_id="intimate-t1",
                                 title="测试节", sort_order=1))
    for seq, text in enumerate(["第一条正文内容，用于合并测试。", "第二条正文内容，几乎重复。",
                                "第三条正文内容，保留不动。"], start=1):
        store.create_entry(make_entry(entry_id="intimate-t1-%04d" % seq, text=text,
                                      chapter_id="intimate-t1",
                                      section_id="intimate-t1-s01"))


def _adopt(store, ops, batch="t-batch"):
    plan = {"mode": "semantic", "ops": ops, "rationale": "测试"}
    proposal = save_proposal(store, batch, plan, {"files": 1})
    return adopt(store, {"proposal_id": proposal["proposal_id"], "ops": ops}), \
        proposal["proposal_id"]


def test_merge_lands_on_two_real_entries_and_rolls_back(store):
    _seed_section(store)
    keep = store.get_entry("intimate-t1-0001")
    drop = store.get_entry("intimate-t1-0002")
    result, pid = _adopt(store, [{"kind": "merge", "entry_ids": [keep.entry_id, drop.entry_id],
                                  "text": keep.text, "drop_entries": [
                                      {"entry_id": drop.entry_id, "title": drop.title,
                                       "text": drop.text}],
                                  "rationale": "测试合并"}])
    assert result["applied"] == 1 and result["rejected"] == []
    assert store.get_entry(drop.entry_id) is None
    assert store.get_entry(keep.entry_id) is not None
    rolled = rollback_proposal(store, pid)
    assert rolled["restored"] >= 1
    assert store.get_entry(drop.entry_id) is not None


def test_missing_entry_id_is_rejected_not_applied(store):
    _seed_section(store)
    result, _pid = _adopt(store, [
        {"kind": "merge", "entry_ids": ["intimate-t1-9999", "intimate-t1-9998"],
         "text": "不存在", "rationale": "缺 id"},
        {"kind": "未知操作", "entry_ids": ["intimate-t1-0001"]}])
    assert result["applied"] == 0
    assert len(result["rejected"]) == 2
    assert store.get_entry("intimate-t1-0001") is not None


def test_create_section_uses_real_title_and_order(store):
    store.create_chapter("intimate", "新建章", "", 1, chapter_id="intimate-c1")
    _result, _pid = _adopt(store, [{"kind": "create_section",
                                    "section_id": "intimate-c1-s02",
                                    "chapter_id": "intimate-c1", "title": "真实节名",
                                    "order": 7}])
    section = [item for item in store.list_sections()
               if item.section_id == "intimate-c1-s02"][0]
    assert section.title == "真实节名" and section.sort_order == 7


def test_adopt_refuses_non_pending_proposal(store):
    _seed_section(store)
    plan = {"mode": "mechanical", "ops": [], "rationale": "空"}
    proposal = save_proposal(store, "t-done", plan, None)
    adopt(store, {"proposal_id": proposal["proposal_id"], "ops": []})
    with pytest.raises(ValueError):
        adopt(store, {"proposal_id": proposal["proposal_id"], "ops": []})


def test_mechanical_plan_keeps_parse_entry_ids():
    docs = [{"source_file": "a.md", "type_id": "intimate",
             "entries": [make_entry(entry_id="intimate-zz-0007", chapter_id="intimate-zz")],
             "chapters": [{"chapter_id": "intimate-zz", "title": "章", "order": 0,
                           "sections": [{"section_id": "intimate-zz-s1", "title": "节",
                                         "sort_order": 0}]}]}]
    plan = T.mechanical_plan(docs)
    create = [op for op in plan["ops"] if op["kind"] == "create"][0]
    assert create["entry"]["entry_id"] == "intimate-zz-0007"


class _TimeoutDecision:
    """直接抛超时的假 provider，用于验证超时降级原因。"""

    async def ask(self, questions, state=None):
        raise asyncio.TimeoutError()


def test_semantic_plan_degrades_on_timeout():
    docs = [{"source_file": "a.md", "type_id": "intimate",
             "entries": [make_entry(entry_id="intimate-a0-0001",
                                    text="亲密互动节奏要自然，避免套话。" * 3),
                         make_entry(entry_id="intimate-a0-0002",
                                    text="亲密互动节奏要自然，避免套话。" * 3 + "略不同。")],
             "chapters": []}]
    plan = asyncio.run(T.semantic_plan(_TimeoutDecision(), docs, {}))
    assert plan["mode"] == "none"
    assert plan["diagnostics"]["degrade_code"] == "timeout"
    assert plan["diagnostics"]["failed_batches"] >= 1


def test_rebuild_full_rolls_back_when_adopt_fails(store, tmp_path, monkeypatch):
    source = tmp_path / "素材"
    source.mkdir()
    (source / "素材一.md").write_text("# 章一\n\n这是一段足够长的正文，用于重建测试。\n",
                                      encoding="utf-8")
    store.create_entry(make_entry(entry_id="intimate-old-0001", text="旧库内容必须保住。"))
    before = [entry.entry_id for entry in store.list_entries()]

    def _boom(*_args, **_kwargs):
        raise RuntimeError("模拟落盘失败")

    monkeypatch.setattr(R, "adopt", _boom)
    with pytest.raises(RuntimeError):
        asyncio.run(R.run_full(store, [str(source)], {}, None, apply=True))
    after = [entry.entry_id for entry in store.list_entries()]
    assert after == before, "重建失败必须回滚到旧库"


def test_strip_toc_blocks_reports_and_excludes(tmp_path, store):
    text = "# 文件\n## 目录\n| 分类 | 条数 |\n|---|---|\n| 甲 | 3 |\n## 全量索引\n" \
        "1. 条目甲 ...... 3\n2. 条目乙 ...... 5\n3. 条目丙 ...... 7\n" \
        "## 正文\n### 第一节\n正常正文内容，应当落库。\n"
    cleaned, info = strip_toc_blocks(text)
    assert info["toc_lines"] >= 4 and info["toc_chars"] > 0
    assert "条目甲" not in cleaned
    root = tmp_path / "素材"
    (root / "子目录").mkdir(parents=True)
    (root / "子目录" / "带目录.md").write_text(text, encoding="utf-8")
    result = Importer(store, {}).scan([str(root)])
    report = result.report["files"][0]
    assert report["toc_lines"] >= 4 and report["toc_chars"] > 0
    texts = "".join(entry.text for entry in store.list_entries())
    assert "......" not in texts and "全量索引" not in texts
    assert "正常正文内容" in texts


def test_mechanical_plan_dedupes_same_content_across_docs():
    """机械路径跨文档全局按 content_hash 去重：内容相同的两份 doc 只产 1 条条目。"""
    text = "完全相同的正文内容，用于验证跨文档去重与重复计数是否真的生效。"

    def _doc(name, chapter_id, entry_id):
        return {"source_file": name, "type_id": "intimate",
                "entries": [make_entry(entry_id=entry_id, text=text, chapter_id=chapter_id,
                                       source_file=name)],
                "chapters": [{"chapter_id": chapter_id, "title": "章", "order": 0,
                              "sections": [{"section_id": chapter_id + "-s1", "title": "节",
                                            "sort_order": 0}]}]}

    plan = T.mechanical_plan([_doc("a.md", "intimate-a", "intimate-a-0001"),
                              _doc("b.md", "intimate-b", "intimate-b-0001")])
    creates = [op for op in plan["ops"] if op["kind"] == "create"]
    assert len(creates) == 1
    assert creates[0]["entry"]["entry_id"] == "intimate-a-0001"
    assert creates[0]["entry"]["source_file"] == "a.md"
    assert plan["dropped"] == 1
    assert plan["diagnostics"]["mechanical_skipped_duplicate"] == 1


def test_run_full_passes_configured_default_type(store, tmp_path, monkeypatch):
    """全量重建把 source.default_type 传给 run_full；空值就是「不指定」（按目录名分流）。"""
    from core import constants as C
    from core import panel_tidy as PTD

    captured = {}

    async def _fake(*_args, **kwargs):
        captured.update(kwargs)
        return {"summary": {}}

    monkeypatch.setattr(R, "run_full", _fake)

    class _Routes(PTD.TidyRoutesMixin):
        pass

    plugin = SimpleNamespace(
        config={"source": {"import_dirs": [str(tmp_path)], "default_type": "language"}},
        store=store, logger=None, data_dir=str(tmp_path))
    routes = _Routes()
    routes.plugin = plugin
    assert asyncio.run(routes._run_full(apply=False)) == {"summary": {}}
    assert captured["default_type"] == "language" and captured["apply"] is False
    plugin.config["source"]["default_type"] = ""
    asyncio.run(routes._run_full(apply=False))
    assert captured["default_type"] == ""
