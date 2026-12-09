# -*- coding: utf-8 -*-
"""文档体系一致性测试：CODE-MAP/README/AGENTS/DESIGN 四类约束。"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, "docs")


def _read(rel):
    with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fh:
        return fh.read()


def _docmap(*args):
    return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "docmap.py"), *args],
                          cwd=ROOT, capture_output=True, text=True)


def test_docmap_check_passes():
    """docmap --check 退出码 0：CODE-MAP 地图区与源码一致。"""
    result = _docmap("--check")
    assert result.returncode == 0, (result.stdout or "") + (result.stderr or "")


def test_readme_lists_every_doc():
    """docs/README.md 提到的每个 docs/*.md 都存在，且 README 覆盖全部文档。"""
    readme = _read(os.path.join("docs", "README.md"))
    names = sorted(name for name in os.listdir(DOCS) if name.endswith(".md"))
    assert names, "docs/ 下没有文档"
    missing_on_disk = [name for name in names if name not in readme]
    assert not missing_on_disk, "docs/README.md 未登记：%s" % ", ".join(missing_on_disk)
    for name in names:
        assert os.path.isfile(os.path.join(DOCS, name)), "docs/README.md 提到的文件不存在：%s" % name


def test_agents_points_to_docmap_and_design():
    """AGENTS.md 必须指向 docmap 与设计书，开工顺序才闭环。"""
    if not os.path.isfile(os.path.join(ROOT, "AGENTS.md")):
        pytest.skip("发布副本不含开发用 AGENTS.md")
    agents = _read("AGENTS.md")
    assert "tools/docmap.py" in agents
    assert "docs/DESIGN.md" in agents
    assert "docs/CODE-MAP.md" in agents


def test_design_contains_key_sections():
    """DESIGN.md 必须覆盖 bridge/面板、fail-closed、流水线、维护规程四类关键小节。"""
    design = _read(os.path.join("docs", "DESIGN.md"))
    for keyword in ("bridge", "面板", "fail-closed", "流水线", "维护规程"):
        assert keyword in design, "DESIGN.md 缺少关键内容：%s" % keyword
    assert "未验证" in design, "DESIGN.md 缺少「未验证」标注（无法证实的内容必须标注）"
