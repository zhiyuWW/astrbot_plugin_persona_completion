# -*- coding: utf-8 -*-
"""向量预热：落库/启动后异步补齐 entry_vectors，注入热路径只做纯读。

设计（v45）：
- 只走宿主事件循环里的 async embedding（复用 core.embed_sync.embed_async），不另造 HTTP；
- 不阻塞调用方：start() 只做一次同步计数 + create_task 后立即返回，HTTP 响应零等待；
- 进度写 kv `embed_warm_progress`，done/total 是**真实落库条数**（每批成功后刷新，禁止假进度）；
- 单飞：同一库 + 模型同时只有一个预热任务；重复调用复用进行中的 task；
- 重启续跑：start() 每次都按库内实时缺失重算，插件启动检测到「有 entries 但缺 vectors」即自动续跑。
"""
from __future__ import annotations

import asyncio
import time

from .constants import get_cfg
from . import embed_residency
from .embed_sync import embed_async_detailed
from .recall import entry_embed_text

try:  # 宿主 logger 可用就用它，离线测试退回标准 logging
    from astrbot.api import logger
except Exception:  # noqa: BLE001 - 非插件环境
    import logging

    logger = logging.getLogger(__name__)

WARM_KEY = "embed_warm_progress"
PAUSED_KEY = "embed_warm_paused"
DEFAULT_BATCH_SIZE = 32
RETRY_ATTEMPTS = 3                  # 单批取向量最多尝试次数（失败指数退避）
RETRY_BASE_SECONDS = 0.3            # 首次退避时长，之后翻倍
RETRY_MAX_SECONDS = 5.0             # 单次退避上限（不激进，避免长期占着事件循环）
MAX_CONSECUTIVE_FAILURES = 2        # 连续失败批数上限：到上限暂停本轮并写 kv
BATCH_YIELD_SECONDS = 0.05          # 批间让出事件循环，不和消息处理抢
EMBED_BATCH_TIMEOUT_SECONDS = 60.0  # 单批取向量超时（模型冷加载慢，但仍须有界）
SWITCH_WAIT_SECONDS = 5.0           # 模型驻留切换窗口最多让出等待
SWITCH_POLL_SECONDS = 0.2           # 切换窗口内的轮询间隔
_FIELDS = ("running", "done", "total", "missing", "model", "reason", "message",
           "error", "started_at", "updated_at", "cancelled")
_RUNNING: dict = {}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _task_key(store, model: str) -> str:
    return "%s|%s" % (id(store), model)


def model_of(embedder) -> str:
    """embedder 写入 entry_vectors.model 的键（与召回侧同一口径）。"""
    fn = getattr(embedder, "model_key", None)
    value = fn() if callable(fn) else getattr(embedder, "model_name", "")
    return str(value or "default")


def usable(embedder) -> bool:
    """embedding provider 是否可用（不可用时不假装预热成功）。"""
    return (embedder is not None and bool(getattr(embedder, "available", True))
            and callable(getattr(embedder, "embed", None)))


def _write(store, data: dict, key: str = WARM_KEY) -> dict:
    """尽力写 kv 进度；写失败只告警，不影响预热本身。"""
    try:
        store.set_kv(key, data)
    except Exception as exc:  # noqa: BLE001 - 进度写失败不阻断
        logger.warning("[persona_completion] 向量预热进度写入失败：%s", exc)
    return data


def pending_ids(store, model: str) -> list:
    """库内 active 但缺该模型向量的 entry_id（纯读，零计算）。"""
    if store is None:
        return []
    try:
        rows = store._rows(
            "SELECT e.entry_id FROM entries e LEFT JOIN entry_vectors v "
            "ON v.entry_id=e.entry_id AND v.model=? "
            "WHERE e.status='active' AND v.entry_id IS NULL ORDER BY e.entry_id",
            (model,))
        return [str(row["entry_id"]) for row in rows]
    except Exception as exc:  # noqa: BLE001 - 统计失败按无缺失处理，下次重算
        logger.warning("[persona_completion] 统计待预热向量失败：%s", exc)
        return []


def counts(store, model: str = "") -> dict:
    """{entries: active 条目数, done: 已有向量数, missing: 待预热数}。"""
    model = str(model or "default")
    ids = pending_ids(store, model)
    try:
        total = int(store._one("SELECT COUNT(*) AS n FROM entries WHERE status='active'")["n"] or 0)
    except Exception:  # noqa: BLE001
        total = 0
    return {"entries": total, "missing": len(ids), "done": max(0, total - len(ids))}


class EmbedWarmer:
    """一次预热运行：分批取向量并逐批落库，进度实时写 kv。"""

    def __init__(self, store, embedder, config=None, batch_size: int = DEFAULT_BATCH_SIZE,
                 resolver=None, retry_attempts: int = RETRY_ATTEMPTS,
                 retry_base: float = RETRY_BASE_SECONDS):
        self.store = store
        self.embedder = embedder
        self.config = config
        self.batch_size = max(1, int(batch_size or DEFAULT_BATCH_SIZE))
        self.resolver = resolver              # 每批前重新取宿主当前 provider；None=沿用传入实例
        self.retry_attempts = max(1, int(retry_attempts or RETRY_ATTEMPTS))
        self.retry_base = max(0.0, float(retry_base or 0.0))
        self.model = model_of(embedder)
        self.state = {"running": False, "done": 0, "total": 0, "missing": 0,
                      "model": self.model, "reason": "", "message": "", "error": "",
                      "started_at": "", "updated_at": "", "cancelled": False}

    def _flush(self, **fields) -> dict:
        self.state.update(fields)
        self.state["updated_at"] = _now()
        return _write(self.store, dict(self.state))

    def _message(self) -> str:
        done, total = int(self.state["done"]), int(self.state["total"])
        return "已预热 %d/%d 条向量" % (done, total)

    def _collect(self, pending: list) -> list:
        """只取待预热的 active 条目（按 entry_id 过滤，避免预热期间新增条目被漏算）。"""
        wanted = set(pending)
        try:
            entries = list(self.store.list_entries(status="active") or [])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[persona_completion] 读取待预热条目失败：%s", exc)
            return []
        return [entry for entry in entries if str(entry.entry_id) in wanted]

    # ---------------------------------------------------------- 驻留兼容与重试
    def _refresh_embedder(self) -> None:
        """每批前重新取宿主当前 embedding provider，不沿用可能已失效的旧实例。

        只有模型键一致时才切换：宿主换成本地别的模型时，不能把新向量写进旧模型名下。
        """
        if not callable(self.resolver):
            return
        try:
            fresh = self.resolver()
        except Exception as exc:  # noqa: BLE001 - 刷新失败沿用旧实例，预热不中断
            logger.warning("[persona_completion] 向量预热刷新 embedding provider 失败（沿用旧实例）：%s",
                           type(exc).__name__)
            return
        if not usable(fresh):
            return
        fresh_model = model_of(fresh)
        if fresh_model != self.model:
            logger.info("[persona_completion] 宿主 embedding 模型已变为 %s，本次预热沿用 %s，避免混写向量",
                        fresh_model, self.model)
            return
        if fresh is not self.embedder:
            logger.info("[persona_completion] 向量预热已切到宿主当前的 embedding provider")
        self.embedder = fresh

    async def _wait_residency(self) -> str:
        """模型驻留切换窗口内让出：返回空串=可以继续，否则为暂停原因。"""
        waited = 0.0
        while True:
            reason = embed_residency.pause_reason()
            if not reason:
                return ""
            if waited >= SWITCH_WAIT_SECONDS:
                return "模型驻留切换窗口持续未结束（%s）" % reason
            await asyncio.sleep(SWITCH_POLL_SECONDS)
            waited += SWITCH_POLL_SECONDS

    async def _embed_batch(self, texts) -> tuple:
        """一批取向量：失败按指数退避重试；返回 (vectors, 中文失败原因)。"""
        detail = ""
        attempts = max(1, int(self.retry_attempts))
        for attempt in range(1, attempts + 1):
            vectors, detail = await embed_async_detailed(
                self.embedder, texts, timeout=EMBED_BATCH_TIMEOUT_SECONDS)
            if vectors and len(vectors) == len(texts):
                return vectors, ""
            if attempt >= attempts:
                break
            delay = min(float(self.retry_base) * (2 ** (attempt - 1)), RETRY_MAX_SECONDS)
            logger.warning("[persona_completion] 向量预热第 %d/%d 次取向量失败（%s），%.1fs 后重试",
                           attempt, attempts, detail or "返回数量不符", delay)
            await asyncio.sleep(delay)
        return None, detail or "返回数量不符（%s/%d）" % (len(vectors or []), len(texts))

    def _pause(self, done: int, total: int, reason: str) -> dict:
        """暂停本轮预热：写 kv embed_warm_paused 记原因，下次启动或下一次落库再续。"""
        message = ("向量预热已暂停：%s（已预热 %d/%d 条，下次启动或下一次落库续跑）"
                   % (reason, done, total))
        logger.warning("[persona_completion] %s", message)
        _write(self.store, {"paused": True, "reason": str(reason), "message": message,
                            "done": done, "total": total, "model": self.model,
                            "at": _now()}, PAUSED_KEY)
        return self._finish(done, total, "", paused_reason=reason)

    async def run(self, reason: str = "manual") -> dict:
        pending = pending_ids(self.store, self.model)
        total = len(pending)
        self._flush(running=True, done=0, total=total, missing=total, reason=str(reason),
                    started_at=_now(), message=self._message(), error="", cancelled=False)
        _write(self.store, {"paused": False, "reason": "", "done": 0, "total": total,
                            "model": self.model, "at": _now(),
                            "message": "向量预热进行中"}, PAUSED_KEY)
        if total == 0:
            return self._finish(0, 0, "")
        entries = self._collect(pending)
        done = 0
        failures = 0
        last_error = ""
        try:
            for start in range(0, len(entries), self.batch_size):
                batch = entries[start:start + self.batch_size]
                window = await self._wait_residency()
                if window:                       # 驻留切换中：先让出，必要时暂停本轮
                    return self._pause(done, total, window)
                self._refresh_embedder()
                vectors, why = await self._embed_batch(
                    [entry_embed_text(item) for item in batch])
                if not vectors:                  # 整批失败：累计，到上限暂停（不整批报废）
                    failures += 1
                    last_error = why
                    if failures >= MAX_CONSECUTIVE_FAILURES:
                        return self._pause(done, total, "embedding 调用连续失败（%s）" % why)
                    continue
                for entry, vector in zip(batch, vectors):
                    self.store.set_entry_embedding(str(entry.entry_id), self.model, vector)
                done += len(batch)
                failures = 0
                self._flush(done=done, total=total, missing=max(0, total - done),
                            message=self._message())
                await asyncio.sleep(BATCH_YIELD_SECONDS)   # 批间让出事件循环
            error = ("embedding 调用失败：%s（已退避重试 %d 次）"
                     % (last_error, self.retry_attempts) if failures else "")
            return self._finish(done, total, error)
        except asyncio.CancelledError:
            self._finish(done, total, "任务被取消（宿主关闭或重启），下次启动续跑", cancelled=True)
            raise
        except Exception as exc:  # noqa: BLE001 - 预热失败只降级，不影响注入与面板
            detail = "%s：%s" % (type(exc).__name__, str(exc) or "")
            logger.warning("[persona_completion] 向量预热中止（已预热 %d/%d）：%s",
                           done, total, detail)
            self._finish(done, total, detail)
            return {"done": done, "total": total, "model": self.model, "error": detail}

    def _finish(self, done: int, total: int, error: str, cancelled: bool = False,
                paused_reason: str = "") -> dict:
        if error:
            message = "预热中止：已预热 %d/%d 条（%s）" % (done, total, error)
        elif paused_reason:
            message = ("向量预热已暂停：%s（已预热 %d/%d 条，下次启动或下一次落库续跑）"
                       % (paused_reason, done, total))
        else:
            message = "已预热 %d/%d 条向量（完成）" % (done, total)
        self._flush(running=False, done=done, total=total, missing=max(0, total - done),
                    error=error, cancelled=bool(cancelled), message=message)
        return {"done": done, "total": total, "model": self.model, "error": error}


def start(store, embedder=None, config=None, reason: str = "manual",
          batch_size: int = DEFAULT_BATCH_SIZE, resolver=None):
    """起后台预热任务（不阻塞）；无缺失/无 provider 时返回 None 并写如实进度。"""
    if store is None:
        return None
    if not usable(embedder):
        _write(store, {"running": False, "done": 0, "total": 0, "missing": 0, "model": "",
                       "reason": str(reason), "error": "no_embedder",
                       "started_at": _now(), "updated_at": _now(), "cancelled": False,
                       "message": "没有可用的 embedding provider，向量预热未启动（召回走关键词降级）"})
        return None
    model = model_of(embedder)
    key = _task_key(store, model)
    running = _RUNNING.get(key)
    if running is not None and not running.done():
        return running
    pending = pending_ids(store, model)
    if not pending:
        _write(store, {"running": False, "done": 0, "total": 0, "missing": 0, "model": model,
                       "reason": str(reason), "error": "",
                       "started_at": _now(), "updated_at": _now(), "cancelled": False,
                       "message": "向量已齐全，无需预热"})
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # 无事件循环：留给启动时/下一次落库后续跑
        logger.warning("[persona_completion] 无运行中的事件循环，向量预热推迟到下次启动续跑")
        return None
    warmer = EmbedWarmer(store, embedder, config, batch_size=batch_size, resolver=resolver)
    task = loop.create_task(warmer.run(reason))

    def _settle(done_task):
        if _RUNNING.get(key) is done_task:
            _RUNNING.pop(key, None)
        try:  # 消费异常，避免 "Task exception was never retrieved"
            done_task.exception()
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    task.add_done_callback(_settle)
    _RUNNING[key] = task
    return task


def _resolver_for(plugin):
    """取宿主当前 embedding provider 的解析器（每批前重新枚举活体列表，不缓存旧实例）。

    解析失败退回插件自己的 _make_embedder（旧行为），预热绝不因此整轮失败。
    """
    def resolve():
        context = getattr(plugin, "context", None)
        if context is not None:
            try:
                from . import bootstrap as _bootstrap
                from .recall import Embedder
                config = getattr(plugin, "config", None)
                pid = str(get_cfg(config, "retrieval.embedding_provider_id", "") or "")
                provider = _bootstrap.pick_embedding_provider(context, pid)
                if provider is not None:
                    return Embedder(provider, pid)
            except Exception as exc:  # noqa: BLE001 - 解析失败退回缓存实例
                logger.warning(
                    "[persona_completion] 运行时解析 embedding provider 失败（退回缓存实例）：%s",
                    type(exc).__name__)
        factory = getattr(plugin, "_make_embedder", None)
        return factory() if callable(factory) else getattr(plugin, "_embedder", None)
    return resolve


def start_for_plugin(plugin, reason: str = "manual"):
    """面板/启动入口：从插件对象解析 store/embedder/config 后起预热任务。"""
    store = getattr(plugin, "store", None)
    factory = getattr(plugin, "_make_embedder", None)
    embedder = factory() if callable(factory) else getattr(plugin, "_embedder", None)
    try:
        resolver = _resolver_for(plugin)
    except Exception:  # noqa: BLE001 - 解析器构建失败只失去「每批刷新」能力
        resolver = None
    return start(store, embedder, getattr(plugin, "config", None), reason=reason,
                 resolver=resolver)


def status(store, config=None) -> dict:
    """归一化进度视图（诊断页用）：running 只有在内存里真有活任务时才是 True。"""
    raw = {}
    if store is not None:
        try:
            raw = dict(store.get_kv(WARM_KEY, {}) or {})
        except Exception:  # noqa: BLE001 - 读不到按未运行过处理
            raw = {}
    data = {"running": False, "done": 0, "total": 0, "missing": 0, "model": "",
            "reason": "", "message": "尚未预热过向量", "error": "", "cancelled": False,
            "started_at": "", "updated_at": "", "stale": False, "progress": "0/0",
            "label": "尚未预热过向量"}
    if not raw:
        try:
            embedder = None
            factory = getattr(store, "embedder", None)  # 测试/离线可注入
            if embedder is not None and usable(embedder):
                data.update(counts(store, model_of(embedder)))
        except Exception:  # noqa: BLE001
            pass
        data["progress"] = "%d/%d" % (int(data["done"]), int(data["total"]))
        return data
    for key in _FIELDS:
        if key in raw:
            data[key] = raw[key]
    data["done"] = max(0, int(data.get("done") or 0))
    data["total"] = max(0, int(data.get("total") or 0))
    data["missing"] = max(0, int(data.get("missing") or 0))
    model = str(data.get("model") or "")
    task = _RUNNING.get(_task_key(store, model)) if model else None
    alive = task is not None and not task.done()
    data["running"] = bool(raw.get("running")) and alive
    if raw.get("running") and not alive:
        data.update(stale=True,
                    message="上次向量预热未完成（进程中断或任务丢失），下次启动会自动续跑")
    elif data["running"]:
        data["message"] = str(data.get("message") or "已预热 %d/%d 条向量"
                               % (data["done"], data["total"]))
    data["progress"] = "%d/%d" % (data["done"], data["total"])
    data["label"] = ("已预热 %s 条向量" % data["progress"] if data["total"]
                     else str(data.get("message") or "尚无待预热条目"))
    return data
