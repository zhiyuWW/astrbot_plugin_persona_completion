# -*- coding: utf-8 -*-
"""提示词三文件 + 时间戳双向同步 + 乐观锁 + 候选经验 测试（需求 B/C 锁死）。"""
from __future__ import annotations

from pathlib import Path

from core import prompt_store as S
from core.panel_api import PanelApi


def _write_stamp(path, stamp, extra=""):
    text = path.read_text(encoding="utf-8")
    path.write_text(S.with_header(text, stamp) + extra, encoding="utf-8")


def test_three_defaults_and_shared_norms_slot():
    for name in S.names():
        text = S.default_text(name)
        assert text.strip(), name
        assert not S.missing_sections(name, text), S.missing_sections(name, text)
        assert not S.missing_keywords(name, text), S.missing_keywords(name, text)
    for name in ("tidy", "maintain"):
        text = S.default_text(name)
        assert "{{content_norms}}" in text
        assert "## 规范与边界" in text and "## 经验与踩坑" in text and "## 技巧" in text
        rendered = S.render(text, {"TYPES": "t"}, norms="共享规则-XYZ")
        assert "共享规则-XYZ" in rendered and "{{content_norms}}" not in rendered
    assert "第一人称" in S.default_text("norms")


def test_seed_once_never_overwrites_user_copy(tmp_path, store):
    first = S.seed(store, "tidy", tmp_path)
    assert first["seeded"] is True
    path = Path(first["path"])
    path.write_text(path.read_text(encoding="utf-8") + "\n用户追加", encoding="utf-8")
    again = S.seed(store, "tidy", tmp_path)
    assert again["seeded"] is False
    assert "用户追加" in path.read_text(encoding="utf-8")


def test_disk_newer_wins_and_updates_kv(tmp_path, store):
    S.seed(store, "tidy", tmp_path)
    path = S.prompt_path("tidy", tmp_path)
    _write_stamp(path, "2030-01-01T00:00:00+08:00", "\n磁盘较新标记")
    info = S.load(store, "tidy", tmp_path)
    assert "磁盘较新标记" in info["text"] and info["source"] == "file"
    meta = store.get_kv("prompt_meta:tidy")
    assert meta["updated_at"] == "2030-01-01T00:00:00+08:00"
    assert "磁盘较新标记" in meta["text"]


def test_plugin_newer_writes_back_to_disk(tmp_path, store):
    S.seed(store, "tidy", tmp_path)
    path = S.prompt_path("tidy", tmp_path)
    plugin_text = S.with_header(path.read_text(encoding="utf-8"),
                                "2031-01-01T00:00:00+08:00") + "\n插件较新标记"
    store.set_kv("prompt_meta:tidy", {"sha256": S.digest(plugin_text),
                                      "updated_at": "2031-01-01T00:00:00+08:00",
                                      "source": "panel", "text": plugin_text})
    info = S.load(store, "tidy", tmp_path)
    assert "插件较新标记" in info["text"] and info["changed"] == "plugin-won"
    assert "插件较新标记" in path.read_text(encoding="utf-8")


def test_equal_timestamp_and_sha_is_noop(tmp_path, store):
    S.seed(store, "tidy", tmp_path)
    path = S.prompt_path("tidy", tmp_path)
    before = path.read_text(encoding="utf-8")
    info = S.load(store, "tidy", tmp_path)
    assert info["changed"] == "noop"
    assert path.read_text(encoding="utf-8") == before


def test_save_conflict_returns_409_data_without_overwrite(tmp_path, store):
    S.seed(store, "tidy", tmp_path)
    current = S.load(store, "tidy", tmp_path)
    path = S.prompt_path("tidy", tmp_path)
    _write_stamp(path, "2032-01-01T00:00:00+08:00", "\n别人刚改的内容")
    result = S.save(store, "tidy", tmp_path, "我的覆盖正文", base_updated_at=current["updated_at"])
    assert result["conflict"] is True
    assert result["current_updated_at"] == "2032-01-01T00:00:00+08:00"
    assert result["current_sha256"] and "文件已被更新" in result["message"]
    assert "别人刚改的内容" in path.read_text(encoding="utf-8")


def test_save_then_load_reads_new_version(tmp_path, store):
    S.seed(store, "tidy", tmp_path)
    current = S.load(store, "tidy", tmp_path)
    saved = S.save(store, "tidy", tmp_path, current["text"] + "\n- 用户新增规范",
                   base_updated_at=current["updated_at"])
    assert saved.get("saved") and not saved.get("conflict")
    loaded = S.load(store, "tidy", tmp_path)
    assert "用户新增规范" in loaded["text"]
    assert loaded["sha256"] == saved["sha256"] and loaded["source"] == "panel"


def test_three_files_are_independent(tmp_path, store):
    S.seed_all(store, tmp_path)
    tidy = S.load(store, "tidy", tmp_path)
    maintain = S.load(store, "maintain", tmp_path)
    norms = S.load(store, "norms", tmp_path)
    S.save(store, "tidy", tmp_path, tidy["text"] + "\n- 只改入库提示词",
           base_updated_at=tidy["updated_at"])
    assert "只改入库提示词" in S.load(store, "tidy", tmp_path)["text"]
    assert "只改入库提示词" not in S.load(store, "maintain", tmp_path)["text"]
    assert S.load(store, "maintain", tmp_path)["sha256"] == maintain["sha256"]
    assert S.load(store, "norms", tmp_path)["sha256"] == norms["sha256"]


def test_candidate_needs_adoption_before_writing(tmp_path, store):
    S.seed(store, "tidy", tmp_path)
    before = S.load(store, "tidy", tmp_path)["text"]
    S.record_candidates(store, "tidy", [{"kind": "技巧", "text": "候选技巧-ABC"}])
    assert "候选技巧-ABC" not in S.load(store, "tidy", tmp_path)["text"]
    rows = S.list_candidates(store, "tidy")
    assert len(rows) == 1
    current = S.load(store, "tidy", tmp_path)
    adopted = S.adopt_candidate(store, "tidy", tmp_path, rows[0]["id"],
                                base_updated_at=current["updated_at"])
    assert adopted["adopted"] is True and adopted["section"] == "## 技巧"
    text = S.load(store, "tidy", tmp_path)["text"]
    assert "候选技巧-ABC" in text and not S.list_candidates(store, "tidy")
    assert before != text


def test_panel_prompt_routes_cover_three_prompts():
    names = [item.split()[2] for item in PanelApi._ROUTE_SPEC.split("|")]
    for handler in ("api_tidy_prompt", "api_tidy_prompt_save", "api_tidy_prompt_reset",
                    "api_tidy_prompt_candidates", "api_tidy_prompt_adopt"):
        assert handler in names

def test_adopt_with_edited_text_flattens_newlines(tmp_path, store):
    """面板编辑后采纳：写入的是改过的正文，且换行压成一行（不破坏 markdown 列表）。"""
    S.seed(store, "tidy", tmp_path)
    S.record_candidates(store, "tidy", [{"kind": "经验", "text": "候选原文-OLD"}])
    rows = S.list_candidates(store, "tidy")
    current = S.load(store, "tidy", tmp_path)
    adopted = S.adopt_candidate(store, "tidy", tmp_path, rows[0]["id"],
                                base_updated_at=current["updated_at"],
                                text=" 改后的第一行\n改后的第二行\n改后的第三行 ")
    assert adopted["adopted"] is True
    text = S.load(store, "tidy", tmp_path)["text"]
    assert "- 改后的第一行 改后的第二行 改后的第三行" in text
    assert "改后的第一行\n" not in text, "编辑器文本必须先扁平化再拼 '- '"
    assert "候选原文-OLD" not in text, "传 text 时不再写候选原文"


def test_adopt_without_text_keeps_candidate_text_verbatim(tmp_path, store):
    """不传 text 时与旧行为逐字一致：写的仍是候选原文。"""
    S.seed(store, "tidy", tmp_path)
    S.record_candidates(store, "tidy", [{"kind": "技巧", "text": "候选原文-逐字保留"}])
    rows = S.list_candidates(store, "tidy")
    current = S.load(store, "tidy", tmp_path)
    adopted = S.adopt_candidate(store, "tidy", tmp_path, rows[0]["id"],
                                base_updated_at=current["updated_at"])
    assert adopted["adopted"] is True
    assert "- 候选原文-逐字保留" in S.load(store, "tidy", tmp_path)["text"]


def test_adopt_route_takes_optional_text_and_route_count_unchanged():
    """adopt 路由仍是原路径（总数 39，v1.2.0 分享库 +3），并会读取请求体里的可选 text。"""
    items = PanelApi._ROUTE_SPEC.split("|")
    assert len(items) == 39, "路由总数必须是 39（v1.2.0 分享库 +3）"
    assert any(item.split()[2] == "api_tidy_prompt_adopt" for item in items)
    source = (Path(__file__).resolve().parents[1] / "core" / "panel_prompt_candidates.py").read_text(encoding="utf-8")
    assert 'body.get("text")' in source and "text=text if isinstance(text, str)" in source
