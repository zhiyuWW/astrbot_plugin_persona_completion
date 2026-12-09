"""面板前端契约回归测试。

背景：插件页是核心注入的 sandbox iframe（无 allow-same-origin，不透明源），
页内直连 /api/v1 拿不到 dashboard 凭据，必须经宿主 bridge 代发。
前端已按视图拆分（app.js 框架 + ui/meta + views/*.js），因此这里递归扫描全部 JS：
只要新增了页面调用而没注册路由，本测试就会失败。
另外锁定「前端不得硬编码类型 ID」——类型是数据驱动的，可随时增删。
"""
import json
import re
from pathlib import Path

from core import constants as C
from core.panel_api import ROUTE_PREFIX, PanelApi

PLUGIN = C.PLUGIN_NAME
PAGES = Path(__file__).resolve().parent.parent / "pages" / "persona_completion"


def _js_files():
    return sorted(PAGES.rglob("*.js"))


def _read(path):
    return path.read_text(encoding="utf-8")


def _registered():
    """返回 {(endpoint, method)}，endpoint 形如 'panel/bootstrap'。"""
    out = set()
    for item in PanelApi._ROUTE_SPEC.split("|"):
        path, method, _name, _desc = item.split()
        endpoint = (ROUTE_PREFIX.strip("/") + path).strip("/")
        if endpoint.startswith(PLUGIN + "/"):
            endpoint = endpoint[len(PLUGIN) + 1:]
        out.add((endpoint, method.upper()))
    return out


def test_network_layer_prefers_host_bridge():
    api_js = _read(PAGES / "api.js")
    assert "AstrBotPluginView" in api_js, "面板网络层必须经宿主 bridge 调用"
    assert "AstrBotPluginPage" in api_js, "需兼容旧桥别名"
    ready_at = api_js.find("ready")
    fetch_at = api_js.find("fetch(")
    assert 0 < ready_at < fetch_at, "bridge 必须在直连 fetch 之前被尝试"


def test_page_assets_are_relative_module():
    html = _read(PAGES / "index.html")
    assert 'type="module" src="app.js"' in html
    app_js = _read(PAGES / "app.js")
    assert 'from "./ui.js"' in app_js, "app.js 必须复用 ui.js 框架层"
    assert "fetch(" not in app_js
    for path in _js_files():
        if path.name == "api.js":
            continue
        assert "fetch(" not in _read(path), "%s 不得自带 fetch，必须走 api.js" % path.name
    for path in sorted((PAGES / "views").glob("*.js")):
        text = _read(path)
        if "apiGet(" in text or "apiPost(" in text:
            assert 'from "../api.js"' in text, "%s 必须从 api.js 取网络层" % path.name


def test_every_frontend_call_has_a_route():
    registered = _registered()
    calls = []
    for path in _js_files():
        for verb, called in re.findall(r'api(Get|Post)\(\s*"([^"?#]+)', _read(path)):
            calls.append((path.name, called, verb.upper()))
    assert calls, "未解析到面板 API 调用"
    missing = sorted({(called, method) for _name, called, method in calls
                      if (called.lstrip("/"), method) not in registered})
    assert not missing, "前端调用了未注册的接口：%r" % (missing,)
    assert ("panel/targets/delete", "POST") in registered, "bridge 只支持 get/post，删除需 POST 孪生路由"


def test_type_and_batch_routes_are_covered_by_frontend():
    registered = _registered()
    for endpoint, method in (
        ("panel/types", "GET"), ("panel/types", "POST"), ("panel/types/delete", "POST"),
        ("panel/targets/batch", "POST"),
    ):
        assert (endpoint, method) in registered, "后端缺路由 %s %s" % (method, endpoint)
    text = "\n".join(_read(path) for path in _js_files())
    for call in ('"panel/types"', '"panel/types/delete"', '"panel/targets/batch"'):
        assert call in text, "前端未使用 %s" % call


def test_targets_batch_bar_has_only_two_type_buttons_and_keep_disables_apply():
    """批量条删掉「批量注入状态」整块；两个类型按钮带 data-act；下拉「保持原样」时应用按钮 disabled。"""
    text = _read(PAGES / "views" / "targets.js")
    for gone in ("batch-mode", "批量注入状态"):
        assert gone not in text, "targets.js 仍残留 %s" % gone
    for act in ('data-act="batch-types-apply"', 'data-act="batch-types-clear"'):
        assert act in text, "批量条缺按钮 %s" % act
    assert 'const applyDisabled = total && batchType !== "__keep" ? "" : " disabled";' in text, \
        "batchType=__keep 时「应用允许类型」按钮必须 disabled"
    assert "个窗口应用允许类型（注入）" in text and "个窗口取消允许类型（不注入）" in text
    assert 'also_mode: clear ? "off" : "inject"' in text, "两个按钮必须一次请求同时写注入状态"


def test_proposal_routes_are_covered_by_frontend():
    """类型拆分提议的三条路由必须注册且被重建页使用（人工审阅闭环）。"""
    registered = _registered()
    for endpoint, method in (("panel/proposals", "GET"),
                             ("panel/proposals/generate", "POST"),
                             ("panel/proposals/decide", "POST")):
        assert (endpoint, method) in registered, "后端缺路由 %s %s" % (method, endpoint)
    text = "\n".join(_read(path) for path in _js_files())
    for call in ('"panel/proposals"', '"panel/proposals/generate"', '"panel/proposals/decide"'):
        assert call in text, "前端未使用 %s" % call


def test_views_do_not_hardcode_type_ids():
    """类型是数据驱动的：视图层不得出现具体 type_id 字面量。"""
    for path in sorted((PAGES / "views").glob("*.js")) + [PAGES / "app.js", PAGES / "ui.js"]:
        text = _read(path)
        hits = re.findall(r'["\x27](intimate|language)["\x27]', text)
        assert not hits, "%s 硬编码了类型 ID：%r" % (path.name, hits)


def test_view_modules_are_small_and_registered():
    app_js = _read(PAGES / "app.js")
    views = sorted((PAGES / "views").glob("*.js"))
    assert len(views) >= 7, "视图应拆分为 targets/library/types/import/rebuild/settings/diagnostics"
    for path in views:
        text = _read(path)
        assert "export default view" in text, "%s 必须导出默认视图" % path.name
        assert "id:" in text
    for name in ("targets", "library", "types", "import", "rebuild", "settings", "diagnostics"):
        assert 'from "./views/%s.js"' % name in app_js, "app.js 未挂载 %s 视图" % name
    for path in [PAGES / "app.js"] + views:
        assert len(_read(path).splitlines()) <= 400, "%s 超过 400 行" % path.name



def _schema_leaf_paths(node):
    """递归收集 _conf_schema.json 的全部叶子键（点分路径，如 judge.diversity.temperature）。"""
    paths = set()

    def walk(prefix, item):
        items = item.get("items") if isinstance(item, dict) else None
        if isinstance(items, dict) and items:
            for name, child in items.items():
                walk(prefix + "." + name if prefix else name, child)
        elif prefix:
            paths.add(prefix)
        elif isinstance(item, dict):
            # 顶层就是「组 → 组定义」，没有统一的 items 包裹
            for name, child in item.items():
                walk(name, child)

    walk("", node)
    return paths


def _panel_field_paths():
    """解析 meta-settings.js：group 起一段，字段 key 拼成 group.key（key 允许点分）。"""
    text = _read(PAGES / "meta-settings.js")
    groups, paths = [], []
    current = None
    for name, value in re.findall(r'\b(group|key):\s*"([^"]+)"', text):
        if name == "group":
            current = value
            groups.append(value)
        elif current:
            paths.append(current + "." + value)
    return groups, paths, text


def test_settings_panel_matches_schema_bidirectionally():
    """门禁：面板设置页字段（group+key 拼点分路径）与 schema 叶子键必须双向集合相等。

    以前面板多出 scene.* 陈旧字段、又漏掉 reasoning/diversity 等新键；此断言让任何
    一侧增删而不改另一侧都直接红，并在下面显式锁死 scene.* 不再回流。
    """
    schema = json.loads((Path(__file__).resolve().parent.parent / "_conf_schema.json")
                        .read_text(encoding="utf-8"))
    schema_paths = _schema_leaf_paths(schema)
    groups, panel_paths, text = _panel_field_paths()
    assert len(panel_paths) == len(set(panel_paths)), "面板字段路径重复：%r" % (
        sorted({p for p in panel_paths if panel_paths.count(p) > 1}),)
    only_schema = sorted(schema_paths - set(panel_paths))
    only_panel = sorted(set(panel_paths) - schema_paths)
    assert not only_schema, "schema 有、面板设置页缺：%r" % (only_schema,)
    assert not only_panel, "面板设置页有、schema 无（陈旧字段）：%r" % (only_panel,)
    assert not [p for p in schema_paths if p.startswith("scene.")], "scene.* 不得回流 schema"
    assert "scene" not in groups, "scene 分组不得回流设置页"
    assert "cot_llm_timeout" not in text, "injection.cot_llm_timeout 不在 schema，面板不得保留"
    for chunk in text.split('{ key: "')[1:]:
        assert "desc:" in chunk, "每个设置字段都必须有 desc：%r" % (chunk[:80],)


def test_split_threshold_is_configurable():
    """拆分提议凝聚门槛必须能从设置页调：配置键 + 面板字段 + 重建页回显。"""
    meta = _read(PAGES / "meta-settings.js")
    assert "split_in_sim_min" in meta, "设置页需提供拆分提议凝聚门槛"
    view = _read(PAGES / "views" / "rebuild.js")
    assert "in_sim_min" in view, "重建页需回显本次生效门槛"
    schema = json.loads((Path(__file__).resolve().parent.parent / "_conf_schema.json")
                        .read_text(encoding="utf-8"))
    field = schema["rebuild"]["items"]["split_in_sim_min"]
    assert field["type"] == "float" and float(field["default"]) == 0.06
    assert float(field["min"]) == 0.02 and float(field["max"]) == 0.50

def test_recall_only_mode_is_gone_from_contract():
    """注入模式只有 inject / off：前端 MODES 与后端 _MODES/_BATCH_MODES 都不含 recall_only。"""
    from core.panel_api import _MODES
    from core.panel_actions import _BATCH_MODES
    assert _MODES == ("off", "inject")
    assert _BATCH_MODES == ("off", "inject")
    meta = _read(PAGES / "meta.js")
    assert 'value: "recall_only"' not in meta and "只召回" not in meta
    assert "MODES[2]" not in meta, "两项后回退下标必须改为末项"
    assert "只召回" not in _read(PAGES / "views" / "targets.js")
