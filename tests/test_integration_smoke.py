# -*- coding: utf-8 -*-
"""集成联调冒烟（离线）：main 装配 / 面板全路由 / 注入全链。

不启动真实 AstrBot、不写 ~/.astrbot：AstrBot 数据目录经 monkeypatch 指向 tmp_path。
面板路由对真实 LibraryStore + Importer + RebuildEngine 联调；注入链走真实
RecallEngine(bigram 降级) → JudgeEngine(启发式/假决策) → InjectionPipeline → PersonaInjector。
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import constants as C  # noqa: E402
from core.importer import Importer  # noqa: E402
from core.judge import JudgeEngine  # noqa: E402
from core.models import Entry, TargetBinding, content_hash, now_iso  # noqa: E402
from core.panel_api import ROUTE_PREFIX, PanelApi  # noqa: E402
from core.pipeline import InjectionPipeline  # noqa: E402
from core import tidy as T  # noqa: E402
from core.recall import RecallEngine  # noqa: E402

# 注意：sys.path 首位是 AstrBot app 目录，也有 main.py —— 按路径加载本插件入口
_SPEC = importlib.util.spec_from_file_location("persona_completion_entry", ROOT / "main.py")
_ENTRY = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_ENTRY)
PersonaCompletionPlugin = _ENTRY.PersonaCompletionPlugin

UMO = "webchat:FriendMessage:smoke"


def _run(coro):
    return asyncio.run(coro)


def _seed_entry(store, chapter_id, entry_id, title, text, boundary=0):
    return store.create_entry(Entry(
        entry_id=entry_id, type_id=C.TYPE_INTIMATE, chapter_id=chapter_id, title=title,
        text=text, summary=text[:30], tags=["冒烟"], role="body",
        source_file="smoke", source_heading=title, source_start=0, source_end=len(text),
        content_hash=content_hash(text), created_at=now_iso(), updated_at=now_iso()))


class FakeContext:
    """fake AstrBot Context：只实现装配需要的 register_web_api 与 provider 探测。"""

    def __init__(self):
        self.web_apis = []
        self.decision = None
        self.provider_manager = None
        self.embedding_provider_insts = []
        self.rerank_provider_insts = []
        self.decision_provider_insts = []

    def register_web_api(self, route, handler, methods, desc):
        self.web_apis.append((route, tuple(methods), desc, handler))

    def get_all_embedding_providers(self):
        return []


class FakeRequest:
    def __init__(self, username="alice", body=None, query=None):
        self.username = username
        self._body = body or {}
        self.query = query or {}

    async def json(self, default=None):
        return self._body


class FakeBridge:
    def list_windows(self):
        return ([SimpleNamespace(umo=UMO, platform="webchat", kind="private", label="冒烟窗口")],
                {"source": "companion_api", "degraded": False, "reason": ""})


class FakeDecision:
    """假裁决 provider：对全部问题返回高概率。"""

    def __init__(self, probability=0.9):
        self.probability = probability
        self.calls = 0

    async def ask(self, questions, state, **kwargs):
        self.calls += 1
        answers = {}
        for head, question in questions.items():
            options = list(getattr(question, "criteria", {}) or {})
            if not options:
                continue
            pick = options[0]
            rest = max(1, len(options) - 1)
            answers[head] = {
                "choice": pick,
                "probability": self.probability,
                "probabilities": {option: (self.probability if option == pick
                                           else (1.0 - self.probability) / rest)
                                  for option in options},
            }
        return answers


class FakeEmbedder:
    """假嵌入器：同步返回定长向量（用于 Importer/Rebuild 的降级联调）。"""

    model_name = "fake-embed"

    def available(self):
        return True

    async def embed(self, texts):
        return [[1.0, 0.5, 0.25] for _ in texts]


class BrokenEmbedder(FakeEmbedder):
    async def embed(self, texts):
        raise RuntimeError("嵌入服务不可用")


@pytest.fixture()
def plugin(tmp_path, monkeypatch):
    """在 fake context 下实例化 main 插件，数据目录固定到 tmp_path。"""
    import astrbot.core.star.star_tools as star_tools
    import astrbot.core.utils.astrbot_path as astrbot_path
    data = tmp_path / "plugin_data"
    monkeypatch.setattr(astrbot_path, "get_astrbot_plugin_data_path", lambda: str(data))
    monkeypatch.setattr(star_tools.StarTools, "get_data_dir",
                        classmethod(lambda cls, name=None: tmp_path / "star_data"))
    context = FakeContext()
    # 面板写权限 fail-closed：集成测试按「正确配置后通过」验证，配一个允许写的 dashboard 用户名；
    # 导入白名单指向本用例的 tmp_path，素材目录 material_dir 在其子目录内。
    config = {"advanced": {"panel_user_ids": ["alice"]},
              "source": {"import_dirs": [str(tmp_path)]},
              "injection": {"allow_unknown_kind": True}}
    instance = PersonaCompletionPlugin(context, config)
    instance.bridge = FakeBridge()
    yield instance
    if instance.store is not None:
        instance.store.close()


@pytest.fixture()
def material_dir(tmp_path):
    root = tmp_path / "素材"
    (root / "示例种类 A").mkdir(parents=True)
    (root / "示例种类 B").mkdir(parents=True)
    (root / "示例种类 A" / "01-日常.md").write_text(
        "# 示例种类 A\n\n## 日常相处\n\n今晚一起吃饭的时候，先问对方今天过得怎么样，"
        "慢慢聊，不要急着给建议。吃饭的节奏放慢一点，给对方留出说话的空间。\n\n"
        "吃完饭后可以一起散步，聊一些轻松的话题，注意观察对方的情绪变化。\n",
        encoding="utf-8")
    (root / "示例种类 B" / "01-语气.md").write_text(
        "# 示例种类 B\n\n## 语气\n\n说话别太书面，短句比长句自然，少用排比和总结句。"
        "回答前先接住对方的话，再补充自己的感受，避免一次说太多。\n",
        encoding="utf-8")
    return root


# ---------------------------------------------------------------- main 装配
def test_main_instantiation_registers_hooks_and_routes(plugin, tmp_path):
    context = plugin.context
    assert plugin.store is not None
    assert plugin.panel_api is not None
    assert len(context.web_apis) == len(PanelApi._ROUTE_SPEC.split("|"))  # 路由数随 _ROUTE_SPEC 自适应
    routes = [item[0] for item in context.web_apis]
    # 18 次注册 / 15 个唯一路径（targets、entry、settings 各 GET+POST 共用路径）
    assert len(set(routes)) == len({item.split()[0] for item in PanelApi._ROUTE_SPEC.split("|")})
    assert all(route.startswith(ROUTE_PREFIX + "/") for route in routes)
    assert ROUTE_PREFIX + "/bootstrap" in routes
    diag = plugin.diag()
    assert diag["degraded"] is False, diag["reasons"]
    assert diag["store"] is True and diag["panel"] is True
    assert str(plugin.data_dir).startswith(str(tmp_path))
    assert (plugin.data_dir / C.DB_FILENAME).exists()
    # on_llm_request 钩子存在且可调用（fake context 下真实 astrbot 装饰器）
    assert callable(plugin.on_llm_request)
    assert plugin.on_llm_request.__name__ == "on_llm_request"
    # 无任何 provider 时装配仍成功（降级路径不抛错）
    plugin._build_runtime()
    assert plugin.pipeline is not None and plugin.injector is not None


# ------------------------------------------------------------- 面板全路由
def test_panel_routes_with_real_store_importer_rebuild(plugin, material_dir):
    api = PanelApi(plugin)
    # bootstrap
    boot = _run(api.api_bootstrap())
    assert boot["ok"] is True and boot["status"] == 200 and boot["error"] is None
    assert {"types", "chapters", "settings", "providers", "version", "degraded"} <= set(boot["data"])
    assert boot["data"]["version"] == C.PLUGIN_VERSION
    # targets 新建 → windows 回显 binding → 删除
    saved = _run(api.api_target_upsert(FakeRequest(body={
        "umo": UMO, "enabled": True, "mode": "inject", "allowed_types": ["intimate"], "note": "冒烟"})))
    assert saved["ok"] is True and saved["data"]["weak_auth"] is False  # 已配置名单，非弱鉴权
    assert plugin.store.get_target(UMO).mode == "inject"
    windows = _run(api.api_windows())
    assert windows["ok"] is True and windows["data"]["items"][0]["binding"]["mode"] == "inject"
    dropped = _run(api.api_target_delete(FakeRequest(query={"umo": UMO})))
    assert dropped["ok"] is True and dropped["data"]["deleted"] is True
    assert plugin.store.get_target(UMO) is None
    # import：dry-run 只解析预览；真导入只产整理方案（不落库），采纳后才写入注入库
    dry = _run(api.api_import(FakeRequest(body={
        "dirs": [str(material_dir)], "dry_run": True, "default_type": C.TYPE_INTIMATE})))
    assert dry["ok"] is True and dry["data"]["mode"] == "preview"
    assert dry["data"]["result"]["scanned_files"] == 2
    real = _run(api.api_import(FakeRequest(body={
        "dirs": [str(material_dir)], "dry_run": False, "default_type": C.TYPE_INTIMATE})))
    assert real["ok"] is True and real["data"]["mode"] == "proposal"
    assert real["data"]["applied"] is False and "未写入注入库" in real["data"]["note"]
    assert plugin.store.stats()["entries"] == 0  # 采纳前不落库
    report = real["data"]["report"]
    assert report["diagnostics"]["path"] == "import" and report["applied"] is False
    proposal = T.get_proposal(plugin.store, report["proposal"]["proposal_id"])
    adopted = T.adopt(plugin.store, proposal)
    assert adopted["applied"] >= 2 and plugin.store.stats()["entries"] >= 2
    again = _run(api.api_import(FakeRequest(body={"dirs": [str(material_dir)], "dry_run": False})))
    assert again["data"]["report"]["mode"] == "none"  # 库内已有同内容，无新增
    history = _run(api.api_import_history(FakeRequest(query={"limit": 10})))
    assert history["ok"] is True
    # library：不含全文
    library = _run(api.api_library(FakeRequest()))
    assert library["ok"] is True and library["data"]["total"] >= 2
    assert "text" not in library["data"]["entries"][0] and "chars" in library["data"]["entries"][0]
    # entry 新建 → 读取（全文+修订）→ 更新
    chapter = plugin.store.create_chapter(C.TYPE_INTIMATE, "面板测试章")
    created = _run(api.api_entry_save(FakeRequest(body={
        "type_id": C.TYPE_INTIMATE, "chapter_id": chapter.chapter_id,
        "title": "面板新建", "text": "面板新建正文内容。", "tags": ["面板"]})))
    assert created["ok"] is True and created["data"]["created"] is True
    entry_id = created["data"]["entry_id"]
    got = _run(api.api_entry_get(FakeRequest(query={"id": entry_id})))
    assert got["ok"] is True and got["data"]["entry"]["title"] == "面板新建"
    assert isinstance(got["data"]["revisions"], list)
    updated = _run(api.api_entry_save(FakeRequest(body={
        "entry_id": entry_id, "title": "面板更新", "text": "面板更新正文内容。"})))
    assert updated["ok"] is True and updated["data"]["updated"] is True
    stored = plugin.store.get_entry(entry_id)
    assert stored.title == "面板更新" and stored.content_hash == content_hash("面板更新正文内容。")
    # entries/move → batch delete
    target_chapter = plugin.store.create_chapter(C.TYPE_INTIMATE, "面板移动目标")
    moved = _run(api.api_entries_move(FakeRequest(body={
        "ids": [entry_id], "chapter_id": target_chapter.chapter_id})))
    assert moved["ok"] is True and moved["data"]["moved"] == 1
    assert plugin.store.get_entry(entry_id).chapter_id == target_chapter.chapter_id
    removed = _run(api.api_entries_delete(FakeRequest(body={"ids": [entry_id]})))
    assert removed["ok"] is True and removed["data"]["deleted"] == 1
    assert plugin.store.get_entry(entry_id) is None
    # rebuild score → 手动重建 → 历史
    score = _run(api.api_rebuild_score(FakeRequest(query={"type_id": C.TYPE_INTIMATE})))
    assert score["ok"] is True
    assert {"imbalance", "overlap", "fragmentation", "duplicate", "growth", "score"} <= set(
        score["data"]["metrics"])
    rebuilt = _run(api.api_rebuild_run(FakeRequest(body={"type_id": C.TYPE_INTIMATE})))
    assert rebuilt["ok"] is True and rebuilt["data"]["result"] is not None
    build_history = _run(api.api_rebuild_history(FakeRequest(query={"limit": 5})))
    assert build_history["ok"] is True and build_history["data"]["items"]
    # settings 读 → 写热更新（读回生效）
    settings = _run(api.api_settings_get())
    assert settings["ok"] is True and settings["data"]["weak_auth"] is False  # 已配置名单，非弱鉴权
    assert "injection" in settings["data"]["settings"]
    saved_cfg = _run(api.api_settings_save(FakeRequest(body={"settings": {
        "injection": {"enabled": False}, "judge": {"max_entries": 1}}})))
    assert saved_cfg["ok"] is True
    assert saved_cfg["data"]["changed"]["injection.enabled"] is False
    assert plugin.get_settings()["injection"]["enabled"] is False
    # diagnostics
    diag = _run(api.api_diagnostics(FakeRequest(query={"limit": 5})))
    assert diag["ok"] is True and diag["data"]["limit"] == 5
    assert {"turns", "import_history", "rebuild_history", "diag"} <= set(diag["data"])


def test_panel_degraded_and_error_branches(plugin):
    api = PanelApi(plugin)
    assert _run(api.api_entry_save(FakeRequest(username="", body={"title": "x", "text": "y"})))[
        "status"] == 401
    assert _run(api.api_entry_get(FakeRequest(query={"id": "no-such"})))["status"] == 404
    assert _run(api.api_entry_save(FakeRequest(body={"title": "x", "text": " "})))["status"] == 400
    assert _run(api.api_target_upsert(FakeRequest(body={"umo": "u", "mode": "bad"})))[
        "status"] == 400
    assert _run(api.api_import(FakeRequest(body={"dirs": ["/不存在/目录"]})))["status"] == 400
    assert _run(api.api_entries_delete(FakeRequest(body={"ids": []})))["status"] == 400
    assert _run(api.api_settings_save(FakeRequest(body={"settings": []})))["status"] == 400
    real_store = plugin.store
    try:
        # 存储缺失：bootstrap/library 降级但不是错误信封；entry 返回 503
        plugin.store = None
        boot = _run(api.api_bootstrap())
        assert boot["ok"] is True and boot["data"]["degraded"] is True
        assert boot["data"]["types"] == [dict(item) for item in C.BUILTIN_TYPES]
        library = _run(api.api_library(FakeRequest()))
        assert library["ok"] is True and library["data"]["total"] == 0
        assert _run(api.api_entry_get(FakeRequest(query={"id": "x"})))["status"] == 503
        # 身份桥缺失：windows 降级并给原因
        plugin.get_bridge = lambda: None
        windows = _run(api.api_windows())
        assert windows["ok"] is True and windows["data"]["degraded"] is True
        assert windows["data"]["reason"]
        # 重建模块缺失：503
        plugin.make_rebuild_engine = lambda: None
        assert _run(api.api_rebuild_score(FakeRequest()))["status"] == 503
    finally:
        plugin.store = real_store


# -------------------------------------------------------------- 注入全链
def test_injection_chain_heuristic_marker_and_idempotent(plugin):
    store = plugin.store
    chapter = store.create_chapter(C.TYPE_INTIMATE, "晚餐")
    _seed_entry(store, chapter.chapter_id, "intimate-dinner-0001", "晚餐相处",
                "今晚一起吃饭的时候，先问对方今天过得怎么样，慢慢聊，不要急着给建议。")
    store.upsert_target(TargetBinding(umo=UMO, enabled=True, mode="inject",
                                      allowed_types=[C.TYPE_INTIMATE],
                                      note="", updated_at=now_iso()))
    plugin._build_runtime()
    event = SimpleNamespace(unified_msg_origin=UMO, message_str="今晚一起吃饭",
                            get_message_str=lambda: "今晚一起吃饭")
    request = SimpleNamespace(prompt="今晚一起吃饭", contexts=[],
                              system_prompt="原有系统提示", extra_user_content_parts=[])
    _run(plugin.on_llm_request(event, request))
    parts = request.extra_user_content_parts
    assert len(parts) == 2  # v61：MARKER 条目块 + 素材目录裸 part
    block = next(part.text for part in parts if C.MARKER in part.text)
    assert C.BLOCK_HEADER in block and C.BLOCK_FOOTER in block
    assert "晚餐相处" in block
    assert all(getattr(part, "_no_save", False) is True for part in parts)
    assert any(part.text.startswith("【可用素材目录】") for part in parts)
    assert request.system_prompt == "原有系统提示"
    assert request.prompt == "今晚一起吃饭"
    turns = store.list_turns(5)
    assert turns and len(turns[0]["injected"]) >= 1
    # 幂等：再跑一次只剩一个自有块；外部 part 不被误删
    request.extra_user_content_parts.append(SimpleNamespace(text="别人的内容"))
    _run(plugin.on_llm_request(event, request))
    own = [part for part in request.extra_user_content_parts if C.MARKER in getattr(part, "text", "")]
    assert len(own) == 1
    assert any(getattr(part, "text", "") == "别人的内容"
               for part in request.extra_user_content_parts)


def test_injection_chain_fake_decision_and_degraded_gate(plugin):
    store = plugin.store
    chapter = store.create_chapter(C.TYPE_INTIMATE, "夜聊")
    _seed_entry(store, chapter.chapter_id, "intimate-night-0001", "夜聊",
                "夜深了可以聊聊今天的小事，语气轻一点，句子短一点。")
    store.upsert_target(TargetBinding(umo=UMO, enabled=True, mode="inject", allowed_types=["*"], note="", updated_at=now_iso()))
    config = {"injection": {"timeout_seconds": 2.5, "require_binding": True,
                            "allow_unknown_kind": True},
              "judge": {"max_entries": 2, "max_chars": 2000}}
    recall = RecallEngine(store, FakeEmbedder())
    decision = FakeDecision(0.9)
    judge = JudgeEngine(decision, config)
    pipeline = InjectionPipeline(store, recall, judge, config)
    event = SimpleNamespace(unified_msg_origin=UMO, message_str="夜深了可以聊聊今天的小事",
                            get_message_str=lambda: "夜深了可以聊聊今天的小事")
    request = SimpleNamespace(prompt="夜深了可以聊聊今天的小事", contexts=[],
                              system_prompt="系统提示", extra_user_content_parts=[])
    result = _run(pipeline.run(event, request))
    # v73：单候选批次照常发问（不再直采），故第一步种类题之外还会有条目题
    assert decision.calls == 1
    assert result.degraded is False and result.judge is not None
    assert result.judge.should_inject is True and result.injected
    assert C.MARKER in result.block
    # 无 binding → 门禁跳过，不抛错、不注入
    request2 = SimpleNamespace(prompt="夜深了可以聊聊今天的小事", contexts=[],
                               system_prompt="系统提示", extra_user_content_parts=[])
    event2 = SimpleNamespace(unified_msg_origin="webchat:FriendMessage:nobinding")
    skipped = _run(pipeline.run(event2, request2))
    assert skipped.injected == [] and skipped.block == ""
    assert "未配置注入对象" in skipped.reason


def test_importer_embedder_fallback_without_embedding(tmp_path, store):
    source = tmp_path / "素材"
    (source / "示例种类 A").mkdir(parents=True)
    (source / "示例种类 A" / "素材.md").write_text("# 示例种类 A\n\n## 相处\n\n一起吃饭时先问对方今天怎么样，"
                                    "慢慢聊，不要急着给建议。\n", encoding="utf-8")
    result = Importer(store, {}, BrokenEmbedder()).scan([str(source)], dry_run=False,
                                                       default_type=C.TYPE_INTIMATE)
    assert not result.errors and result.added >= 1
    assert store.stats()["entries"] == result.added
