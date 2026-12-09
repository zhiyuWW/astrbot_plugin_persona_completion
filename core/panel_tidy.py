# -*- coding: utf-8 -*-
"""面板「全量重建 / 语义整理审阅 / 整理提示词 / 诊断」路由处理器（mixin，由 PanelApi 继承）。

放在独立模块是为了让 core/panel_api.py 保持 <400 行；路由描述不得含空格。
"""
from __future__ import annotations

import inspect
from pathlib import Path

from . import constants as C
from . import prompt_store as S
from . import rebuild_full as R
from . import tidy as T
from . import tidy_prompt as P
from . import tidy_progress as TP
from .panel_guard import LOG, PanelError, write as _write, safe as _safe, ok as _ok, as_int
from .panel_prompt_candidates import PromptCandidateRoutesMixin
from .recall import provider_pid


def _plain(obj):
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    return str(obj)


class _ChatModelOverride:
    """chat_model 覆盖包装：tidy_blueprint 固定传 model=None，这里替换成配置的模型。"""

    def __init__(self, provider, model: str):
        self._provider = provider
        self.model = str(model or "")

    def __getattr__(self, name):
        return getattr(self._provider, name)

    async def text_chat(self, **kwargs):
        if not kwargs.get("model"):
            kwargs["model"] = self.model
        return await self._provider.text_chat(**kwargs)


def _provider_model(provider) -> str:
    """读 provider 当前模型名；读不到返回空串（不伪造）。"""
    fn = getattr(provider, "meta", None)
    meta = None
    if callable(fn):
        try:
            meta = fn()
        except Exception:  # noqa: BLE001 - 元数据读不到不影响调用
            meta = None
    return str(getattr(meta, "model", "") or getattr(provider, "model", "") or "")


def _warm(plugin, reason: str) -> None:
    """落库后异步预热缺失向量（起后台任务立即返回，不阻塞 HTTP 响应）。"""
    try: from . import embed_warm; embed_warm.start_for_plugin(plugin, reason)
    except Exception as exc: LOG.warning("[persona_completion] 向量预热启动失败：%s", exc)

def _warm_view(plugin) -> dict:
    try: from . import embed_warm; return embed_warm.status(getattr(plugin, "store", None))
    except Exception: return {}


class TidyRoutesMixin(PromptCandidateRoutesMixin):
    """提供重建 / 整理审阅 / 提示词 / 诊断相关的面板路由。"""

    EXTRA_ROUTES = ("/rebuild/full POST api_rebuild_full 全量重建（解析+整理+预览，只产方案）|"
                    "/rebuild/full/adopt POST api_rebuild_full_adopt 采纳全量重建方案并落库|"
                    "/tidy GET api_tidy_list 待审语义整理方案|"
                    "/tidy/decide POST api_tidy_decide 采纳或丢弃语义整理方案|"
                    "/tidy/prompt GET api_tidy_prompt 读取三类提示词与版本|"
                    "/tidy/prompt/save POST api_tidy_prompt_save 保存指定提示词（乐观锁）|"
                    "/tidy/prompt/reset POST api_tidy_prompt_reset 恢复指定提示词默认|"
                    "/tidy/prompt/candidates GET api_tidy_prompt_candidates 读取候选经验与技巧|"
                    "/tidy/prompt/adopt POST api_tidy_prompt_adopt 采纳候选经验或技巧写入提示词|"
                    "/tidy/diagnostics GET api_tidy_diagnostics 上次整理诊断|"
                    "/tidy/rollback POST api_tidy_rollback 回滚已采纳的整理方案")

    # ---------------------------------------------------------------- 基础设施
    def _store_or_503(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            raise PanelError("注入库未初始化", 503)
        return store

    def _prompt_base(self) -> str:
        """提示词可写目录：插件数据目录；测试/独立运行退回仓库 data 目录。"""
        data_dir = getattr(self.plugin, "data_dir", None)
        if data_dir:
            return str(data_dir)
        configured = C.get_cfg(getattr(self.plugin, "config", None), "tidy.prompt_dir", "")
        if configured:
            return str(configured)
        return str(Path(__file__).resolve().parent.parent / "data")

    def _decision_provider(self):
        ctx = getattr(self.plugin, "context", None)
        for source in (getattr(ctx, "provider_manager", None), ctx):
            items = getattr(source, "decision_provider_insts", None) if source is not None else None
            if items:
                service = getattr(ctx, "decision", None)
                return service if service is not None else items[0]
        return getattr(ctx, "decision", None)

    def _rebuild_dirs(self):
        raw = C.get_cfg(getattr(self.plugin, "config", None), "source.import_dirs", []) or []
        if isinstance(raw, str):
            raw = raw.splitlines()
        dirs = [str(item).strip() for item in raw if str(item).strip()]
        return dirs or [str(Path.home() / "Downloads" / "persona_materials")]

    def _chat_candidates(self):
        """实时枚举宿主文本生成 provider；只保留有 text_chat 的实例。"""
        ctx = getattr(self.plugin, "context", None)
        try:
            items = list(ctx.get_all_providers() or []) if ctx is not None else []
        except Exception:  # noqa: BLE001 - provider 枚举失败按无改写降级
            items = []
        return [item for item in items if callable(getattr(item, "text_chat", None))]

    def _chat_config(self) -> str:
        return str(C.get_cfg(getattr(self.plugin, "config", None), "tidy.chat_provider_id", "") or "").strip()

    def _chat_model(self) -> str:
        return str(C.get_cfg(getattr(self.plugin, "config", None), "tidy.chat_model", "") or "").strip()

    def _resolve_chat_provider(self):
        """返回 (provider, source, reason)：配置命中→config；无效/未配置→静默回落第一个可用项。

        先与实时列表比对再命中，未命中直接回落（不调用 get_provider_by_id，避免宿主刷
        "provider not found" warning），与陪伴插件的 provider 解析方式一致。
        """
        configured = self._chat_config()
        items = self._chat_candidates()
        if not items:
            return None, "none", "宿主没有可用的文本生成 provider"
        if not configured:
            return items[0], "fallback", "未配置改写 provider，自动使用第一个可用文本 provider"
        for item in items:
            if provider_pid(item) == configured:
                return item, "config", "使用配置指定的改写 provider"
        return items[0], "fallback", "配置的改写 provider 不存在或缺少文本生成能力，已静默回落第一个可用项"

    def _chat_provider(self):
        """改写通道 provider：按配置现查并静默回落；配置了 chat_model 时包一层模型覆盖。"""
        provider, _source, _reason = self._resolve_chat_provider()
        if provider is None:
            return None
        model = self._chat_model()
        return _ChatModelOverride(provider, model) if model else provider

    def _provider_diag(self) -> dict:
        """四类用途的 provider 选择诊断（只读；不写 warning 日志）。"""
        config = getattr(self.plugin, "config", None)
        provider, source, reason = self._resolve_chat_provider()
        model = self._chat_model() if provider is not None else ""
        return {"chat_provider_id": provider_pid(provider) if provider is not None else "",
                "chat_provider_source": source, "chat_provider_reason": reason,
                "chat_model_configured": model,
                "chat_model_effective": model or _provider_model(provider),
                "embedding_provider_id": str(C.get_cfg(config, "retrieval.embedding_provider_id", "") or ""),
                "rerank_provider_id": str(C.get_cfg(config, "retrieval.rerank_provider_id", "") or ""),
                "decision_provider_id": str(C.get_cfg(config, "judge.decision_provider_id", "") or "")}

    def _run_full(self, apply: bool, progress=None):
        engine = getattr(self.plugin, "run_full_rebuild", None)
        if callable(engine):
            kwargs = {"apply": apply}
            if "progress" in inspect.signature(engine).parameters:
                kwargs["progress"] = progress
            return engine(**kwargs)
        config = getattr(self.plugin, "config", None)
        # 设置页承诺「导入时默认落到哪个类型」：重建与导入同口径，空值仍回落 intimate
        default_type = C.get_cfg(config, "source.default_type", "")
        kwargs = dict(apply=apply, default_type=default_type,
                      logger=getattr(self.plugin, "logger", None),
                      prompt_base_dir=self._prompt_base(), progress=progress)
        if "chat_provider" in inspect.signature(R.run_full).parameters:
            kwargs["chat_provider"] = self._chat_provider()
        return R.run_full(self._store_or_503(), self._rebuild_dirs(), config,
                          self._decision_provider(), **kwargs)

    def _progress(self) -> dict:
        return TP.view(getattr(self.plugin, "store", None))

    def _start_full(self, apply: bool):
        """启动后台重建（单飞）：返回初始进度快照；已在运行抛 409。"""
        store = self._store_or_503()
        if TP.busy(store):
            raise PanelError("重建正在运行（同一时刻只允许一个），请轮询 GET panel/tidy 的 progress", 409)
        progress = TP.Progress(store)
        progress.begin("parse", 0, "重建已启动（后台执行），正在扫描素材目录")
        if not TP.start(store, lambda: self._run_full_bg(apply, progress)):
            progress.fail("事件循环不可用，后台任务未启动")
            raise PanelError("后台任务启动失败，请稍后重试", 503)
        return _plain(progress.snapshot())

    async def _run_full_bg(self, apply: bool, progress):
        """后台执行体：失败已由 rebuild_full 写 failed 进度；这里兜底其余异常。"""
        try:
            report = self._run_full(apply, progress=progress)
            report = await report if inspect.isawaitable(report) else report
            if progress.phase != "done":  # 引擎未写终态时由路由层兜底（替身引擎/自测）
                TP.finalize(progress, report if isinstance(report, dict) else {}, apply)
            if apply: _warm(self.plugin, "rebuild_full_adopt")  # P0：全量重建落库后异步补向量
            return report
        except Exception as exc:  # noqa: BLE001 - 后台异常不抛给事件循环
            TP.fail_pending(progress, str(exc) or type(exc).__name__)
            raise

    # ---------------------------------------------------------------- 增量导入
    async def _import_semantic(self, dirs, default_type=""):
        """增量导入：解析 -> 增量 -> 语义整理（入库提示词 tidy）-> 只产方案，不落库。"""
        from . import import_tidy
        chat, source, reason = self._resolve_chat_provider()
        if chat is not None and self._chat_model():
            chat = _ChatModelOverride(chat, self._chat_model())
        report = await import_tidy.semantic_import(
            self._store_or_503(), dirs, getattr(self.plugin, "config", None),
            self._decision_provider(), chat_provider=chat, chat_source=source,
            prompt_base_dir=self._prompt_base(), default_type=default_type,
            logger=getattr(self.plugin, "logger", None))
        report["chat_provider_reason"] = reason
        return report

    # ---------------------------------------------------------------- 整理方案
    @_safe
    async def api_tidy_list(self, req=None):
        store = self._store_or_503()
        rows = []
        for item in T.list_proposals(store, "pending", 20):
            proposal = T.get_proposal(store, item["proposal_id"]) or {}
            rows.append({"proposal_id": item["proposal_id"], "batch_id": item.get("batch_id", ""),
                         "source": item.get("source", ""), "created_at": item.get("created_at", ""),
                         "report": _plain(item.get("report") or {}),
                         "preview": _plain(proposal.get("preview") or {})})
        return _ok({"items": rows, "total": len(rows), "progress": _plain(self._progress()),
                    "health": _plain(R.load_health(store))})

    @_write
    async def api_tidy_decide(self, req=None):
        store = self._store_or_503()
        body = await self._body(req)
        proposal_id = str(body.get("proposal_id", "") or "").strip()
        if not proposal_id:
            raise PanelError("缺少 proposal_id")
        proposal = T.get_proposal(store, proposal_id)
        if proposal is None:
            raise PanelError("整理方案不存在或已被处理", 404)
        action = str(body.get("action", "") or "").strip()
        if action == "discard":
            return _ok(T.discard(store, proposal_id))
        if action != "accept":
            raise PanelError("action 只能是 accept / discard")
        selected = body.get("selected")
        selected = {as_int(i, -1) for i in selected} if isinstance(selected, list) else None
        adopted = T.adopt(store, proposal, selected)
        _warm(self.plugin, "tidy_adopt")  # P0：采纳落库后异步补向量，不阻塞响应
        return _ok(adopted)

    # ---------------------------------------------------------------- 提示词（三文件共用通道）
    def _prompt_name(self, value="") -> str:
        name = str(value or "tidy").strip() or "tidy"
        if name not in S.names():
            raise PanelError("未知提示词：%s（可选 %s）" % (name, "、".join(S.names())))
        return name

    def _load_prompt(self, store, name, base):
        """tidy 保留既有门面的基线口径，其余两类走通用提示词存储。"""
        return P.load(store, base) if name == "tidy" else S.load(store, name, base)

    @_safe
    async def api_tidy_prompt(self, req=None):
        store = self._store_or_503()
        base = self._prompt_base()
        name = self._prompt_name(self._query(req, "name", "tidy"))
        prompts = {}
        for key in S.names():
            info = self._load_prompt(store, key, base)
            prompts[key] = _plain(dict(info, name=key, cand_count=len(S.list_candidates(store, key))))
        return _ok({"prompt": prompts[name], "prompts": [prompts[key] for key in S.names()],
                    "names": list(S.names()), "default_path": str(P.default_path())})

    @_write
    async def api_tidy_prompt_save(self, req=None):
        body = await self._body(req)
        store, base = self._store_or_503(), self._prompt_base()
        name = self._prompt_name(body.get("name"))
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise PanelError("提示词不能为空")
        base_at = str(body.get("base_updated_at") or "")
        if name == "tidy":
            info = P.save(store, base, text, base_updated_at=base_at)
        else:
            info = S.save(store, name, base, text, base_updated_at=base_at)
        if info.get("conflict"):
            raise PanelError(info.get("message") or "提示词已被更新，请先重新加载", 409)
        return _ok({"prompt": _plain(info), "name": name,
                    "applies": "下一次整理/重建生效（本模块无内存缓存，保存即生效）"})

    @_write
    async def api_tidy_prompt_reset(self, req=None):
        body = await self._body(req)
        if not bool(body.get("confirm")):
            raise PanelError("危险操作：请在请求体传 confirm=true（会覆盖当前编辑）")
        store, base = self._store_or_503(), self._prompt_base()
        name = self._prompt_name(body.get("name"))
        info = P.reset(store, base) if name == "tidy" else S.reset(store, name, base)
        return _ok({"prompt": _plain(info), "name": name, "applies": "下一次整理/重建生效"})

    # ---------------------------------------------------------------- 诊断
    @_safe
    async def api_tidy_diagnostics(self, req=None):
        store = self._store_or_503()
        report = store.get_kv("last_tidy_report", {}) or {}
        base = self._prompt_base()
        prompt = P.load(store, base)
        prompts = [{"name": key, "label": S.spec(key)["label"],
                    "sha256": info.get("sha256"), "source": info.get("source"),
                    "updated_at": info.get("updated_at"),
                    "edited": info.get("edited"),
                    "warnings": _plain(info.get("warnings"))}
                   for key in S.names() for info in (self._load_prompt(store, key, base),)]
        health = R.load_health(store)
        return _ok({"last_report": _plain(report), "health": _plain(health),
                    "progress": _plain(self._progress()),
                    "embed_warm": _plain(_warm_view(self.plugin)),
                    "degraded": bool(health.get("degraded")),
                    "last_failure": _plain(health if health.get("ok") is False else {}),
                    "providers": self._provider_diag(),
                    "prompts": prompts,
                    "prompt": {"name": "tidy", "sha256": prompt.get("sha256"),
                               "edited": prompt.get("edited"),
                               "path": prompt.get("path"), "mtime": prompt.get("updated_at"),
                               "sections": _plain(prompt.get("sections")),
                               "warnings": _plain(prompt.get("warnings"))}})

    # ---------------------------------------------------------------- 回滚
    @_write
    async def api_tidy_rollback(self, req=None):
        store = self._store_or_503()
        body = await self._body(req)
        proposal_id = str(body.get("proposal_id", "") or "").strip()
        if not proposal_id:
            raise PanelError("缺少 proposal_id")
        from .tidy_apply import rollback_proposal
        return _ok(rollback_proposal(store, proposal_id))

    # ---------------------------------------------------------------- 重建
    @_write
    async def api_rebuild_full(self, req=None):
        await self._body(req)
        progress = self._start_full(apply=False)
        return _ok({"started": True, "apply": False, "progress": progress,
                    "message": "重建已进入后台执行：轮询 GET panel/tidy 的 data.progress；"
                               "失败原因见 progress.error 与诊断页 last_tidy_health",
                    "danger": "全量重建会清空现有注入库；确认无误后再点「采纳并落库」"})

    @_write
    async def api_rebuild_full_adopt(self, req=None):
        body = await self._body(req)
        if not bool(body.get("confirm")):
            raise PanelError("危险操作：请在请求体传 confirm=true（面板需二次确认）")
        progress = self._start_full(apply=True)
        return _ok({"started": True, "apply": True, "progress": progress,
                    "message": "落库已进入后台执行：轮询 GET panel/tidy 的 data.progress；"
                               "完成后看诊断页 last_report 与注入库条目数"})
