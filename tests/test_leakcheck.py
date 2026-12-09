# -*- coding: utf-8 -*-
"""tools/leakcheck.py 自测：命中要报 file:line，干净树要放行，片段本身不算命中。"""
import importlib.util
import os

_TOOL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "tools", "leakcheck.py")
_SPEC = importlib.util.spec_from_file_location("leakcheck", _TOOL)
L = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(L)

_TERM = "亲密" + "互动指南"   # 片段拼接：本文件自身不得命中黑名单
_CLEAN = "示例种类 A"


def test_scan_tree_reports_file_line_and_term(tmp_path):
    target = tmp_path / "leak.md"
    target.write_text("第一行\n第二行含 " + _TERM + " 的文本\n", encoding="utf-8")
    hits = L.scan_tree(str(tmp_path))
    assert len(hits) == 1
    rel, lineno, term, line = hits[0]
    assert rel == "leak.md"
    assert lineno == 2
    assert term == _TERM
    assert _TERM in line


def test_scan_tree_passes_clean_tree(tmp_path):
    (tmp_path / "ok.md").write_text(_CLEAN + " 示例：某类行为与流程参考\n", encoding="utf-8")
    assert L.scan_tree(str(tmp_path)) == []


def test_scan_text_ignores_incomplete_fragments(tmp_path):
    assert L.scan_text("亲密\n语言\n") == []


def test_main_returns_nonzero_on_hit(tmp_path, capsys, monkeypatch):
    (tmp_path / "bad.txt").write_text("前缀 " + _TERM + "\n", encoding="utf-8")
    real = L.scan_tree
    monkeypatch.setattr(L, "scan_tree", lambda root=L.ROOT: real(str(tmp_path)))
    monkeypatch.setattr(L, "scan_staged", lambda root=L.ROOT: [])
    assert L.main() == 1
    assert "bad.txt:1" in capsys.readouterr().out
