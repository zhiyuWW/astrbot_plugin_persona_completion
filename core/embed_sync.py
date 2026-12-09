# -*- coding: utf-8 -*-
"""同步/异步桥接宿主 async embedder（AstrBot 是 asyncio 宿主，重建是同步代码）。

真机实测（2026-12-05，Ollama embedding provider）：
- 事件循环线程里把协程丢进子线程新事件循环**不可用**——provider 的 aiohttp 连接池绑定
  宿主主循环，子循环解析 DNS 时抛 "got Future ... attached to a different loop"，
  还会污染主循环后续 embedding 调用（recall 也连着失败）；
- 因此运行中事件循环下不再建线程：立即 close() 协程并降级 None（reason=loop_thread_no_embed），
  零泄漏、零 RuntimeWarning、不触发 provider 报错；
- 已有 async 上下文的入口（面板重建 / 导入）走 embed_async() / rebuild_run()，在调用方
  事件循环里 await 真实向量并落库，随后同步重建直接复用库内向量。
"""
from __future__ import annotations

import asyncio

try:
    from astrbot.api import logger
except Exception:  # 离线测试 / 非插件环境
    import logging

    logger = logging.getLogger(__name__)

EMBED_TIMEOUT_SECONDS = 30.0


def _warn(reason: str, detail=None) -> None:
    """降级告警：只打原因与异常类型名，不打正文。"""
    logger.warning("[persona_completion] 重建取向量降级（%s）：%s",
                   reason, type(detail).__name__ if detail is not None else "")


def _close_quietly(awaited) -> None:
    """尽力关闭未 await 的协程（已关闭/已运行时静默跳过）。"""
    close = getattr(awaited, "close", None)
    try:
        if callable(close):
            close()
    except Exception:  # noqa: BLE001
        pass


def embed_sync(embedder, texts, timeout: float = EMBED_TIMEOUT_SECONDS):
    """同步取向量：无运行循环走 asyncio.run；有运行循环立刻安全降级返 None。"""
    embed = getattr(embedder, "embed", None)
    if not callable(embed):
        _warn("no_embed_method")
        return None
    try:
        value = embed(texts)
    except Exception as exc:  # noqa: BLE001 - 取向量失败一律降级，不阻塞重建
        _warn("error", exc)
        return None
    if not hasattr(value, "__await__"):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            return asyncio.run(asyncio.wait_for(value, timeout) if timeout else value)
        except Exception as exc:  # noqa: BLE001
            _close_quietly(value)
            _warn("no_running_loop_exec", exc)
            return None
    # 运行中的事件循环：宿主 provider 绑定该循环，跨循环执行在真机不可用（见模块注释）。
    _close_quietly(value)
    _warn("loop_thread_no_embed")
    return None


async def embed_async(embedder, texts):
    """在调用方事件循环里 await 真实向量；失败降级 None（原因可诊断，不打正文）。"""
    embed = getattr(embedder, "embed", None)
    if not callable(embed):
        _warn("no_embed_method")
        return None
    try:
        value = embed(texts)
        return await value if hasattr(value, "__await__") else value
    except Exception as exc:  # noqa: BLE001
        _warn("async_embed_error", exc)
        return None


async def embed_async_detailed(embedder, texts, timeout: float = 0.0):
    """与 embed_async 同一降级语义，但把失败原因一并返回，供预热判断是否重试。

    返回 (vectors, detail)：成功返回 (向量列表, "")；失败返回 (None, 中文原因)。
    与 embed_async 的差别只有「不吞掉原因」，调用方的降级口径（永不抛错）保持一致。
    """
    embed = getattr(embedder, "embed", None)
    if not callable(embed):
        return None, "provider 缺少可用的 embedding 接口"
    try:
        value = embed(texts)
        if hasattr(value, "__await__"):
            value = await (asyncio.wait_for(value, timeout) if timeout else value)
    except asyncio.TimeoutError:
        return None, "调用超时（超过 %gs）" % float(timeout or 0)
    except Exception as exc:  # noqa: BLE001 - 失败一律降级，不阻断预热
        return None, "调用异常：%s" % type(exc).__name__
    if not value:
        return None, "provider 返回空向量（可能不可用或已被宿主降级）"
    return value, ""


async def rebuild_run(engine, type_id: str, reason: str = "manual"):
    """async 入口重建：先在当前循环 await 真实向量落库，再跑同步重建（无预取能力直接跑）。"""
    prefill = getattr(engine, "aprecompute_vectors", None)
    if callable(prefill):
        try:
            await prefill(type_id)
        except Exception as exc:  # noqa: BLE001 - 预取失败仍走同步路径的哈希降级
            _warn("prefill_error", exc)
    return engine.rebuild(type_id, reason=reason)
