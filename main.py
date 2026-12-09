# -*- coding: utf-8 -*-
"""我来教你怎样开口插件入口：装配存储、运行时流水线、Web API 与启动自检。
设计原则（SPEC §0）：
- 任何核心模块缺失或异常都只降级、写日志，绝不让插件加载失败或打断主回复；
- 注入只走 extra_user_content_parts 临时块（由 core.injection 实现）；
- 面板注册失败不影响聊天链路。
"""
from __future__ import annotations
import asyncio
import importlib
import importlib.util
import logging
import os
import sys
import threading
from pathlib import Path
try:  # 有 AstrBot 运行时
    from astrbot.api.star import Context, Star
    from astrbot.api.event import filter as event_filter
except Exception:  # noqa: BLE001 - 离线单测/脚本直载时降级
    Context = object
    class Star:  # type: ignore[no-redef]
        def __init__(self, context=None, config=None):
            self.context = context
            self.config = config or {}
            self.logger = logging.getLogger("astrbot.plugin.persona_completion")
    class _NoopFilter:
        @staticmethod
        def on_llm_request(priority=0):
            def _deco(fn):
                return fn
            return _deco
        @staticmethod
        def on_llm_response(priority=0):
            def _deco(fn):
                return fn
            return _deco
    event_filter = _NoopFilter()
try:
    from .core import bootstrap as bootstrap_mod
    from .core import constants as C
    from .core import setting_store as SS
except Exception:  # noqa: BLE001
    from core import bootstrap as bootstrap_mod
    from core import constants as C
    from core import setting_store as SS
LOGGER = logging.getLogger("astrbot.plugin.persona_completion")
# 配置默认值/白名单/热更新真源在 core/setting_store.py（与 _conf_schema.json 叶子键一一对应）
SETTING_DEFAULTS = SS.SETTING_DEFAULTS  # 兼容旧引用（tests / 旧调用）
class PersonaCompletionPlugin(Star):
    name = C.PLUGIN_NAME
    author = "用户"
    def __init__(self, context=None, config=None):
        super().__init__(context, config)
        self.config = config if config is not None else getattr(self, "config", {}) or {}
        self.logger = getattr(self, "logger", LOGGER)
        self.data_dir = self._resolve_data_dir()
        self.db_path = self.data_dir / C.DB_FILENAME
        self.store = None
        self.bridge = None
        self.injector = None
        self.pipeline = None
        self.panel_api = None
        self._importer = None
        self._rebuild = None
        self._embedder = None
        self._runtime_error = ""
        self._reasons = []
        self._init_store()
        try: self._import_core("backup").configure(self.config, str(self.db_path), str(self.data_dir)); self._import_core("reasoning_ctx").configure(self.config)
        except Exception as exc:  # noqa: BLE001
            self._degrade("备份模块初始化失败：" + str(exc))
        self._register_panel()
        if C.get_cfg(self.config, "source.auto_import_on_start", False): self._start_auto_import()
    # ------------------------------------------------------------------ 目录
    def _resolve_data_dir(self):
        return bootstrap_mod.resolve_data_dir(C.PLUGIN_NAME, Path(__file__).resolve().parent)
    # ------------------------------------------------------------------ 装配
    def _import_core(self, name):
        pkg = __package__ or C.PLUGIN_NAME
        try:
            return importlib.import_module(".core." + name, pkg)
        except Exception:  # noqa: BLE001
            return importlib.import_module("core." + name)
    def _init_store(self):
        try:
            module = self._import_core("store")
            self.store = self._open_store(module)
            self._seed_initial_library(module)
        except Exception as exc:  # noqa: BLE001
            self.store = None
            self._degrade("存储初始化失败：" + str(exc))
    def _open_store(self, module):
        store = module.LibraryStore(str(self.db_path))
        init = getattr(store, "init_schema", None)
        if callable(init): init()
        return store
    def _seed_initial_library(self, module):
        """空库首次播种随包初始库；随包库换版本时备份旧库后重播（不静默覆盖用户库）。"""
        if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules:
            return  # 离线测试保持空库基线，引导只在真实运行环境发生
        bundle = str(Path(__file__).resolve().parent / "devdata" / C.DB_FILENAME)
        guide = self._import_core("bootstrap")
        outcome = guide.apply(self.store, bundle, str(self.db_path),
                              lambda: self._open_store(module))
        self.store = outcome["store"]
        for line in outcome["logs"]:
            self.logger.warning("我来教你怎样开口：%s", line)
    def _module_exists(self, name):
        pkg = __package__ or C.PLUGIN_NAME
        try:
            return importlib.util.find_spec(pkg + ".core." + name) is not None
        except Exception:  # noqa: BLE001
            return False
    def _degrade(self, reason):
        self._reasons.append(str(reason))
        if len(self._reasons) > 20: self._reasons = self._reasons[-20:]
        self.logger.warning("我来教你怎样开口降级：%s", reason)
    def diag(self):
        modules = {}
        for name in ("models", "store", "importer", "rebuild", "recall",
                     "judge", "pipeline", "identity", "injection"):
            modules[name] = self._module_exists(name)
        return {
            "plugin": C.PLUGIN_NAME,
            "version": C.PLUGIN_VERSION,
            "data_dir": str(self.data_dir),
            "db_path": str(self.db_path),
            "store": self.store is not None,
            "bridge": self.bridge is not None,
            "injector": self.injector is not None,
            "panel": self.panel_api is not None,
            "modules": modules,
            "degraded": bool(self._reasons),
            "reasons": list(self._reasons),
            "priority": C.ON_LLM_REQUEST_PRIORITY,
        }
    # ------------------------------------------------------------------ 面板
    def _register_panel(self):
        try:
            module = self._import_core("panel_api")
            self.panel_api = module.PanelApi(self)
            count = self.panel_api.register()
            self.logger.info("我来教你怎样开口面板 API 已注册 %s 条路由", count)
        except Exception as exc:  # noqa: BLE001
            self.panel_api = None
            self._degrade("面板 API 注册失败：" + str(exc))
            self.logger.warning("面板 API 注册失败（不影响聊天链路）：%s", exc)
    # ------------------------------------------------------------------ 配置
    def get_settings(self):
        """面板 GET：按白名单读取当前配置值（真源 core/setting_store.py）。"""
        return SS.get_settings(self.config)

    def get_setting_defaults(self):
        """面板「恢复默认」的默认值快照（与 get_settings 同源）。"""
        return SS.get_setting_defaults()

    async def apply_settings(self, patch):
        """面板 POST：白名单过滤 + 热更新内存配置并落盘（含 judge.diversity 二级合并）。"""
        return await SS.apply_settings(self, patch)

    @staticmethod
    def _coerce(raw, default):
        """兼容旧调用：类型强转真源在 core/setting_store.py。"""
        return SS._coerce(raw, default)
    # ------------------------------------------------------------------ 依赖工厂
    def _make_embedder(self):
        if self._embedder is not None: return self._embedder
        try:
            module = self._import_core("recall")
            model_name = str(C.get_cfg(self.config, "retrieval.embedding_provider_id", "") or "")
            provider = bootstrap_mod.pick_embedding_provider(self.context, model_name)
            embedder = module.Embedder(provider, model_name)
            # 无可用 provider 时不交给 importer/rebuild，避免同步环境对 async embed 空等
            self._embedder = embedder if getattr(embedder, "available", True) else None
        except Exception as exc:  # noqa: BLE001
            self._degrade("嵌入器不可用：" + str(exc))
            self._embedder = None
        return self._embedder
    def _cot_provider(self):
        """注入侧 llm_cache 文本 provider：活体列表 + 静默回落（与导入/整理同一选择口径）。"""
        try:
            from . import import_tidy
        except Exception:  # noqa: BLE001
            from core import import_tidy
        try:
            return import_tidy.resolve_chat_provider(self.context, self.config)[0]
        except Exception:  # noqa: BLE001 - 取不到按模板渲染
            return None
    def _decision_service(self):
        return getattr(self.context, "decision", None)
    def make_importer(self):
        if self._importer is not None: return self._importer
        if self.store is None: return None
        try:
            module = self._import_core("importer")
            self._importer = module.Importer(self.store, self.config, embedder=self._make_embedder())
            return self._importer
        except Exception as exc:  # noqa: BLE001
            self._degrade("导入模块不可用：" + str(exc))
            return None
    def make_rebuild_engine(self):
        if self._rebuild is not None: return self._rebuild
        if self.store is None: return None
        try:
            module = self._import_core("rebuild")
            self._rebuild = module.RebuildEngine(self.store, embedder=self._make_embedder())
            return self._rebuild
        except Exception as exc:  # noqa: BLE001
            self._degrade("重建模块不可用：" + str(exc))
            return None
    def get_bridge(self):
        if self.bridge is not None: return self.bridge
        try:
            module = self._import_core("identity")
            self.bridge = module.CompanionBridge(None, ttl=60)
        except Exception as exc:  # noqa: BLE001
            self._degrade("身份桥不可用：" + str(exc))
            return None
        return self.bridge
    # ------------------------------------------------------------------ 运行时
    def _build_runtime(self):
        if self.injector is not None: return
        if self.store is None:
            raise RuntimeError("存储不可用")
        recall_mod = self._import_core("recall")
        judge_mod = self._import_core("judge")
        pipeline_mod = self._import_core("pipeline")
        injection_mod = self._import_core("injection")
        embedder = self._make_embedder()
        recall = recall_mod.RecallEngine(self.store, embedder, rewriter=None,
                                         reranker=recall_mod.make_reranker(self.context, self.config))
        judge = judge_mod.JudgeEngine(self._decision_service(), self.config)
        # 身份桥懒加载一次（失败只降级不阻断）；没有 resolve_window 时退化为最小窗口
        bridge = self.get_bridge()
        resolver = getattr(bridge, "resolve_window", None) if bridge is not None else None
        self.pipeline = pipeline_mod.InjectionPipeline(
            self.store, recall, judge, self.config,
            window_resolver=resolver if callable(resolver) else None)
        self.pipeline.cot_provider = self._cot_provider  # 懒活体解析：template 模式不会被调用
        self.injector = injection_mod.PersonaInjector(self.pipeline, self.config)
        try: self._import_core("embed_warm").start_for_plugin(self, "startup_resume")
        except Exception as exc: self._degrade("向量预热后台任务启动失败：" + str(exc))

    def _ensure_live_deps(self):
        """依赖懒补齐（v77）：插件先于 provider 加载时，启动装配拿到的是空 provider 列表。

        只补齐缺失的 embedder/reranker；补齐成功后每轮仅 2 次属性判断，不枚举 provider、不 await。
        补齐失败一律 fail-open（沿用词法召回/不重排），绝不影响本轮注入。
        """
        recall = getattr(getattr(self, "pipeline", None), "recall", None)
        if recall is None:
            return
        try:
            if getattr(recall, "embedder", None) is None:
                self._embedder = None  # 启动期拿空列表时未缓存，这里强制重试一次
                embedder = self._make_embedder()
                if embedder is not None:
                    recall.embedder = embedder
        except Exception as exc:  # noqa: BLE001 - 补齐失败只降级，不影响本轮注入
            self.logger.warning("向量依赖懒补齐失败（已静默降级）：%s", exc)
        try:
            if getattr(recall, "reranker", None) is None:
                reranker = self._import_core("recall").make_reranker(self.context, self.config)
                if reranker is not None:
                    recall.reranker = reranker
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("重排依赖懒补齐失败（已静默降级）：%s", exc)

    @event_filter.on_llm_request(priority=C.ON_LLM_REQUEST_PRIORITY)
    async def on_llm_request(self, event, req):
        try: self._import_core("reasoning_ctx").begin_turn(str(getattr(event, "unified_msg_origin", None) or getattr(event, "umo", None) or ""))
        except Exception:  # noqa: BLE001 - 推理增强始终 fail-open
            pass
        injector = self.injector
        if injector is None:
            try:
                self._build_runtime()
            except Exception as exc:  # noqa: BLE001
                if not self._runtime_error:
                    self._runtime_error = str(exc)
                    self._degrade("运行时装配失败：" + str(exc))
                return
            injector = self.injector
        if injector is None: return
        self._ensure_live_deps()  # v77：首次请求补启动期缺失的 embedder/reranker（缺失时才枚举）
        try:
            await injector.on_llm_request(event, req)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("临时块注入失败（已静默降级）：%s", exc)
    @event_filter.on_llm_response()
    async def on_llm_response(self, event, resp):
        try: self._import_core("reasoning_ctx").capture(str(getattr(event, "unified_msg_origin", None) or getattr(event, "umo", None) or ""), resp)
        except Exception:  # noqa: BLE001 - 推理增强始终 fail-open
            pass

    async def initialize(self):
        try: await self._import_core("config_migrate").run(self)
        except Exception as exc: self.logger.warning("配置迁移失败（已忽略）：%s", exc)
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:  # noqa: BLE001 - 无运行循环时自动导入显式跳过
            self._loop = None
        try:
            self._build_runtime()
        except Exception as exc:  # noqa: BLE001
            self._runtime_error = str(exc)
            self._degrade("启动自检：运行时装配失败：" + str(exc))
    async def terminate(self):
        try:
            if self.store is not None:
                close = getattr(self.store, "close", None)
                if callable(close): close()
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("关闭存储失败：%s", exc)
        self.store = None
    # ------------------------------------------------------------------ 自动导入
    def _start_auto_import(self):
        thread = threading.Thread(
            target=self._auto_import_worker,
            name="persona-completion-auto-import",
            daemon=True,
        )
        thread.start()
    def _auto_import_worker(self):
        """后台线程只负责调度：解析+语义整理必须在主事件循环里跑（provider 客户端绑主循环）。"""
        dirs = C.get_cfg(self.config, "source.import_dirs", []) or []
        if not isinstance(dirs, (list, tuple)) or not dirs:
            self.logger.info("自动导入跳过：未配置 source.import_dirs")
            return
        loop = getattr(self, "_loop", None)
        if loop is None or loop.is_closed():
            self.logger.warning("自动导入跳过：事件循环未就绪（不在子线程直接调用 provider）")
            return
        default_type = C.get_cfg(self.config, "source.default_type", "")
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._auto_import_plan(list(dirs), default_type), loop)
            report = future.result(timeout=900)
            self.logger.info("自动导入完成（只产整理方案，未落库）：mode=%s ops=%s degraded=%s",
                             report.get("mode"), (report.get("summary") or {}).get("ops"),
                             report.get("degraded"))
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("自动导入失败（不影响插件运行）：%s", exc)

    async def _auto_import_plan(self, dirs, default_type):
        """自动导入：与面板导入同一条语义整理通道，只产待审方案。"""
        import_tidy = self._import_core("import_tidy")  # v66 P1-1：包根无该模块，走统一懒加载
        chat, source, _reason = import_tidy.resolve_chat_provider(
            getattr(self, "context", None), self.config)
        report = await import_tidy.semantic_import(
            self.store, dirs, self.config, self._decision_service(), chat_provider=chat,
            chat_source=source, prompt_base_dir=str(self.data_dir or ""),
            default_type=default_type, logger=self.logger)
        if report.get("degraded"):
            self.logger.warning("自动导入降级（未做语义整理）：%s", report.get("degrade_code"))
        return report
    def maybe_auto_rebuild(self, type_id):
        if not C.get_cfg(self.config, "rebuild.auto", False): return None
        if self.store is None: return None
        try:
            engine = self.make_rebuild_engine()
            if engine is None: return None
            threshold = int(C.get_cfg(self.config, "rebuild.threshold", 65) or 65)
            auto = getattr(engine, "auto_rebuild_if_needed", None)
            if callable(auto): return auto(type_id, threshold, True)
            need = getattr(engine, "need_rebuild", None)
            if callable(need) and need(type_id, threshold): return engine.rebuild(type_id, reason="auto")
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("自动重建失败：%s", exc)
        return None
