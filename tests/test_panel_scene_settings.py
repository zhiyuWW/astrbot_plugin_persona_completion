# -*- coding: utf-8 -*-
"""v59：场景摘要提示词搬进插件面板（设置读写 / 默认值下发 / 空串回退）。

真机背景：模板原先只能在 AstrBot 配置页编辑（单行 input 改长英文串体验差），
现在面板「设置」页有独立的多行 textarea + 保存 + 恢复默认。
"""
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import scene_digest as SD  # noqa: E402
from core.panel_api import PanelApi  # noqa: E402


def _load_main():
    """按文件路径加载插件入口（宿主 app 目录也有名为 main 的模块，不能裸 import main）。"""
    spec = importlib.util.spec_from_file_location("persona_completion_main", ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["persona_completion_main"] = module
    spec.loader.exec_module(module)
    return module


MAIN = _load_main()

UMO = "webchat:FriendMessage:panel-scene"
CUSTOM = "自定义 {turns} 文本：\n第一段\n第二段 ≤200"


class _Req:
    """最小请求桩：_write 需要 username，_body 需要 async json()。"""

    query = {}
    username = "panel-admin"

    def __init__(self, body=None):
        self._body = body or {}

    async def json(self, default=None):
        return self._body


def make_plugin(tmp_path, monkeypatch):
    """真插件 + 临时数据目录；配置带 scene.enabled 与写面板白名单。"""
    monkeypatch.setattr(MAIN.PersonaCompletionPlugin, "_resolve_data_dir", lambda self: tmp_path)
    config = {"scene": {"enabled": True}, "advanced": {"panel_user_ids": ["panel-admin"]}}
    return MAIN.PersonaCompletionPlugin(config=config)


def test_apply_settings_roundtrip(tmp_path, monkeypatch):
    """v74：面板白名单改为 reasoning 组；scene 组已从 schema/默认值删除。"""
    plugin = make_plugin(tmp_path, monkeypatch)
    asyncio.run(plugin.apply_settings({"reasoning": {"enabled": True}}))
    assert plugin.get_settings()["reasoning"]["enabled"] is True
    assert "scene" not in plugin.get_settings()
    assert "scene" not in plugin.get_setting_defaults()


def test_explicit_empty_template_means_no_injection(tmp_path, monkeypatch):
    """v74：旧场景模板注入链路停用，面板白名单不再含 scene 组。"""
    plugin = make_plugin(tmp_path, monkeypatch)
    defaults = plugin.get_setting_defaults()
    assert "scene" not in defaults
    assert defaults["reasoning"]["enabled"] is False
    assert "scene" not in plugin.get_settings()


def test_str_coerce_keeps_newlines_and_blank():
    """③ _coerce 的 str 分支：换行/前后空白原样保留，空串合法（不 strip、不回落默认）。"""
    P = MAIN.PersonaCompletionPlugin

    assert P._coerce("a\nb\n", "") == "a\nb\n"
    assert P._coerce("  前后空白  ", "") == "  前后空白  "
    assert P._coerce("", "默认") == ""
    assert P._coerce(None, "默认") == ""


def test_panel_settings_routes_defaults_and_effective(tmp_path, monkeypatch):
    """v74：/settings 的 defaults 含 reasoning 组、不含 scene 组；reasoning 可写回。"""
    plugin = make_plugin(tmp_path, monkeypatch)
    api = PanelApi(plugin)
    got = asyncio.run(api.api_settings_get(_Req()))
    assert got["ok"] is True, got
    data = got["data"]
    assert data["defaults"]["reasoning"]["enabled"] is False
    assert "scene" not in data["defaults"]
    saved = asyncio.run(api.api_settings_save(_Req({"settings": {"reasoning": {"enabled": True}}})))
    assert saved["ok"] is True, saved
    assert saved["data"]["settings"]["reasoning"]["enabled"] is True


def test_v61_catalog_and_budget_defaults_are_panel_editable(tmp_path, monkeypatch):
    """v74：目录/场景配置组已删除；注入正文预算仍可编辑，reasoning 组可写。"""
    plugin = make_plugin(tmp_path, monkeypatch)
    defaults = plugin.get_setting_defaults()
    assert "scene" not in defaults
    assert defaults["reasoning"]["enabled"] is False
    assert defaults["injection"]["max_chars"] == 5000
    asyncio.run(plugin.apply_settings({"injection": {"max_chars": 6000},
                                      "reasoning": {"enabled": True}}))
    assert plugin.get_settings()["injection"]["max_chars"] == 6000
    assert plugin.get_settings()["reasoning"]["enabled"] is True


def _schema_leaves(node):
    """递归取 _conf_schema.json 叶子：{点分路径: schema 默认值}。"""
    leaves = {}

    def walk(prefix, item):
        items = item.get("items") if isinstance(item, dict) else None
        if isinstance(items, dict) and items:
            for name, child in items.items():
                walk(prefix + "." + name if prefix else name, child)
        elif prefix:
            leaves[prefix] = item.get("default") if isinstance(item, dict) else None
        elif isinstance(item, dict):
            for name, child in item.items():
                walk(name, child)

    walk("", node)
    return leaves


def _default_leaves(node):
    """递归取 SETTING_DEFAULTS 叶子：{点分路径: 面板默认值}。"""
    leaves = {}

    def walk(prefix, item):
        for key, value in item.items():
            path = prefix + "." + key if prefix else key
            if isinstance(value, dict):
                walk(path, value)
            else:
                leaves[path] = value

    walk("", node)
    return leaves


def test_setting_defaults_mirror_schema():
    """门禁：main.SETTING_DEFAULTS 是面板保存白名单，叶子键与默认值必须与 schema 完全一致。

    以前它漏了 judge.diversity / rebuild.split_in_sim_min / backup / tidy 四项，面板保存后
    被静默丢弃；本测试让第三处真源再漂移时直接红。
    """
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    expected = _schema_leaves(schema)
    actual = _default_leaves(MAIN.SETTING_DEFAULTS)
    assert set(actual) == set(expected), {
        "schema 有、SETTING_DEFAULTS 缺": sorted(set(expected) - set(actual)),
        "SETTING_DEFAULTS 有、schema 无": sorted(set(actual) - set(expected)),
    }
    bad = {path: (actual[path], expected[path]) for path in expected
           if actual[path] != expected[path]}
    assert not bad, "默认值与 schema 不一致：%r" % (bad,)


def test_apply_settings_merges_nested_diversity(tmp_path, monkeypatch):
    """三级路径的保存链路：judge.diversity 按子键合并，只改一项不覆盖同组其它子项。"""
    plugin = make_plugin(tmp_path, monkeypatch)
    asyncio.run(plugin.apply_settings({"judge": {"diversity": {"temperature": 0.3}}}))
    diversity = plugin.get_settings()["judge"]["diversity"]
    assert diversity["temperature"] == 0.3
    assert diversity["band"] == 0.12 and diversity["chapter_penalty"] == 0.2 and diversity["seed"] == 0
    assert plugin.get_setting_defaults()["judge"]["diversity"]["temperature"] == 0.12
    asyncio.run(plugin.apply_settings({"tidy": {"first_person_batch": 30},
                                       "injection": {"allow_unknown_kind": True}}))
    assert plugin.get_settings()["tidy"]["first_person_batch"] == 30
    assert plugin.get_settings()["injection"]["allow_unknown_kind"] is True
