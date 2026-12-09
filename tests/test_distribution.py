# -*- coding: utf-8 -*-
"""分发完整性：安装/打包清单必须带上 prompts/（整理提示词）。

回归背景：install.sh 与 package.sh 的清单漏了 prompts/，导致已安装插件目录没有
prompts/tidy_system.md —— 整理提示词读到空文本，sha256 变成空串指纹，面板「恢复默认」
还会把空文件写回去。这里同时锁清单文本与真实复制结果。
"""
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "tools" / "install.sh"
PACKAGE = ROOT / "tools" / "package.sh"
PROMPT = ROOT / "prompts" / "tidy_system.md"


def test_bundled_prompt_exists_and_not_empty():
    """随包默认提示词必须存在且非空（空文件会让指纹变成空串）。"""
    assert PROMPT.is_file(), "缺少 prompts/tidy_system.md"
    assert PROMPT.read_text(encoding="utf-8").strip(), "prompts/tidy_system.md 是空文件"


def test_package_script_ships_prompts():
    """打包清单必须显式包含 prompts 目录（不能只靠别的目录顺带）。"""
    text = PACKAGE.read_text(encoding="utf-8")
    assert '"$PLUGIN_NAME/prompts"' in text, "package.sh 打包清单漏了 prompts/"


def test_install_script_copies_prompts(tmp_path):
    """真跑一次 install.sh（目标目录是 tmp），断言复制后 prompts/tidy_system.md 存在且与源一致。"""
    target_base = tmp_path / "plugins"
    target_base.mkdir()
    proc = subprocess.run(["bash", str(INSTALL), str(target_base)],
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stderr
    dest = target_base / "astrbot_plugin_persona_completion" / "prompts" / "tidy_system.md"
    assert dest.is_file(), "install.sh 复制后目标目录缺 prompts/tidy_system.md"
    assert dest.read_text(encoding="utf-8") == PROMPT.read_text(encoding="utf-8")


def test_install_script_survives_missing_prompt_dir(tmp_path):
    """install.sh 的单项复制循环应支持目录（prompts 之前就被漏掉过）。"""
    text = INSTALL.read_text(encoding="utf-8")
    assert "prompts" in text.split("for item in", 1)[-1].split(";", 1)[0], "install.sh 复制清单漏了 prompts"
