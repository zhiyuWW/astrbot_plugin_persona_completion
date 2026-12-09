# -*- coding: utf-8 -*-
"""v66 审计 P1-1：main._auto_import_plan 的 import_tidy 导入必须有兜底，不许裸 `from . import`。

两组断言：① 源码 AST（导入形态正确、无裸包根相对导入）；② 真实 import 探针（子进程
import main 后真正调用 _import_core("import_tidy")，验证包根无该模块时仍能解析）。
"""
from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.expanduser(os.environ.get("ASTRBOT_APP", ""))
MAIN = os.path.join(ROOT, "main.py")


def _plan_node_and_source():
    source = open(MAIN, encoding="utf-8").read()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_auto_import_plan":
            return node, source
    raise AssertionError("main.py 找不到 _auto_import_plan")


def _import_nodes(func):
    return [node for node in ast.walk(func)
            if isinstance(node, (ast.Import, ast.ImportFrom))]


def test_auto_import_plan_has_no_bare_package_root_import():
    """不允许 `from . import import_tidy`（包根没有该模块，旧写法必 ImportError）。"""
    func, source = _plan_node_and_source()
    for node in _import_nodes(func):
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None:
            names = {alias.name for alias in node.names}
            assert "import_tidy" not in names, "裸包根导入 %s" % ast.get_source_segment(source, node)
    segment = ast.get_source_segment(source, func) or ""
    # 修法二选一：走统一懒加载 _import_core("import_tidy")，或 try/except 兜底到 core
    assert '_import_core("import_tidy")' in segment or "from core import import_tidy" in segment


def test_import_resolves_without_package_root_module():
    """真实探针：子进程里 import main 后调用 _import_core("import_tidy")，必须能拿到模块。"""
    if not APP or not os.path.isdir(APP):
        pytest.skip("未设置 ASTRBOT_APP（AstrBot 源码目录），跳过 import 探针")
    assert importlib.util.find_spec("import_tidy") is None  # 包根确实没有该模块
    code = ("import main\n"
            "mod = main.PersonaCompletionPlugin._import_core(object(), 'import_tidy')\n"
            "assert callable(mod.semantic_import), mod\n")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        [p for p in [ROOT, APP] if p] + [p for p in [os.environ.get("PYTHONPATH", "")] if p]))
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
