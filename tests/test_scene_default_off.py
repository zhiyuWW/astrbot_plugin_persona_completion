# -*- coding: utf-8 -*-
"""v68：默认不再注入场景提示词模板（强行注入会干扰模型、可能漏出思维链）。

覆盖：① 默认配置下 instruction_text() 返回空串（三处默认值一致）② 显式 enabled=True 仍注入默认模板。
"""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import scene_digest as SD  # noqa: E402

UMO = "webchat:FriendMessage:scene-default-off"


def _load_main():
    """按文件路径加载插件入口（宿主 app 目录也有同名 main 模块，不能裸 import）。"""
    spec = importlib.util.spec_from_file_location("persona_completion_main_off", ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["persona_completion_main_off"] = module
    spec.loader.exec_module(module)
    return module


MAIN = _load_main()


def test_default_off_consistent_and_no_instruction():
    """v74：scene 组已从 schema 删除；推理增强默认关闭，关闭时不推进任何场景模板计数。"""
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert "scene" not in schema
    assert MAIN.SETTING_DEFAULTS["reasoning"]["enabled"] is False
    assert SD.DEFAULT_ENABLED is False
    SD.reset_state()
    assert SD.instruction_text({}, UMO) == ""
    assert SD.instruction_text({"scene": {}}, UMO) == ""
    assert UMO not in SD._INSTR_TURNS


def test_explicit_enabled_true_still_injects_default_template():
    """保留可配置：显式 enabled=True 时默认模板照旧注入（{turns} 换 lookback_turns）。"""
    SD.reset_state()
    text = SD.instruction_text({"scene": {"enabled": True}}, UMO)
    assert text == SD.DEFAULT_INSTRUCTION.replace("{turns}", "6")
    assert SD._INSTR_TURNS[UMO] == 1
