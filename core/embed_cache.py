# -*- coding: utf-8 -*-
"""查询向量短 TTL 复用（v69）：同一 (model, query) 45s 内跳过重复 embedding 请求。

真机痛点：每轮注入都要为同一段 query 重新 embed；同一 UMO 连续多轮上下文高度重叠，
而 embed 是整条链路最慢的一段。缓存只在本进程内存里、键含模型名，命中时零外部请求。

v69 复审修复（独立复审「中」级问题）：
- 过期项在写缓存时顺带清理，并设硬上限 QUERY_EMBED_CACHE_MAX 条，超限按最久未使用淘汰；
  旧实现过期项永不删除，内存随 query 数无界增长。
- 诊断值随本次调用返回（`(向量, {"state", "cache_hit"})`），不再写引擎的共享可变属性，
  避免并发调用互相覆盖诊断。
- `embedder.model_key()` 抛错只降级为「本条不读写缓存」，仍照常 embed，不打断注入链路。
"""
from __future__ import annotations

import asyncio
import logging
import time

from .constants import get_cfg
from .injection_budget import DEFAULT_QUERY_EMBED_SECONDS

try:
    from astrbot.api import logger
except Exception:  # 离线测试 / 非插件环境
    logger = logging.getLogger(__name__)

QUERY_EMBED_CACHE_SECONDS = 45.0  # 30~60s 取中值
QUERY_EMBED_CACHE_MAX = 64  # 硬上限：只缓存最近 64 个 (model, query)


def _cache(engine) -> dict:
    cache = getattr(engine, "_query_vec_cache", None)
    if cache is None:
        cache = engine._query_vec_cache = {}
    return cache


def _evict(cache: dict, now: float) -> None:
    """清理过期项，再按最久未使用淘汰，保证条数不超过硬上限。"""
    expired = [key for key, (stamp, _value) in cache.items()
               if now - stamp >= QUERY_EMBED_CACHE_SECONDS]
    for key in expired:
        cache.pop(key, None)
    while len(cache) > QUERY_EMBED_CACHE_MAX:
        cache.pop(next(iter(cache)), None)


def _model_key(engine):
    """embedder 的模型键；抛错或不可用时返回 None（本条不读写缓存，仍照常 embed）。"""
    model_fn = getattr(engine.embedder, "model_key", None)
    if callable(model_fn):
        try:
            return str(model_fn() or "")
        except Exception as exc:  # noqa: BLE001 - 模型键只是缓存维度，失败不阻断召回
            logger.warning("[persona_completion] 读取 embedding 模型键失败，本次跳过缓存：%s", exc)
            return None
    return str(getattr(engine.embedder, "model_name", "") or "")


def _diag(state: str = "", cache_hit: bool = False) -> dict:
    """本次调用诊断：state 为空表示无降级；cache_hit 供 reason 记 embed_cache_hit。"""
    return {"state": state, "cache_hit": bool(cache_hit)}


def _read_cache(cache: dict, key):
    """读缓存：过期即删并返回 None；命中时刷新为最近使用（LRU）。"""
    if key is None:
        return None
    cached = cache.get(key)
    if cached is None:
        return None
    if time.monotonic() - cached[0] >= QUERY_EMBED_CACHE_SECONDS:
        cache.pop(key, None)
        return None
    cache[key] = cache.pop(key)
    return cached[1]


def _write_cache(cache: dict, key, vector) -> None:
    """写缓存并顺带清理过期项、压到硬上限。"""
    if key is None:
        return
    cache[key] = (time.monotonic(), vector)
    _evict(cache, time.monotonic())


async def query_vector(engine, query: str):
    """预算内取查询向量：同 (model, query) 45s 内复用；超时/失败返回 None。

    返回 `(向量|None, {"state": 状态码, "cache_hit": 是否命中})`，状态码为空表示无降级。
    """
    embed = getattr(engine.embedder, "embed", None)
    if not callable(embed):
        return None, _diag("embed_failed")
    model = _model_key(engine)
    cache = _cache(engine)
    key = (str(model), str(query)) if model is not None else None
    cached = _read_cache(cache, key)
    if cached is not None:
        return cached, _diag("cache_hit", True)
    timeout = float(get_cfg(engine.config, "retrieval.query_embed_timeout_seconds",
                            DEFAULT_QUERY_EMBED_SECONDS) or 0)
    try:
        value = embed([query])
        if hasattr(value, "__await__"):
            value = await asyncio.wait_for(value, timeout) if timeout > 0 else await value
    except asyncio.TimeoutError:
        logger.warning("[persona_completion] 查询向量超时（%.2fs），降级关键词召回", timeout)
        return None, _diag("embed_timeout")
    except Exception as exc:  # noqa: BLE001 - 取向量失败只降级，不打断注入
        logger.warning("[persona_completion] 查询向量失败，降级关键词召回：%s", exc)
        return None, _diag("embed_failed")
    if not isinstance(value, (list, tuple)) or not value or not value[0]:
        return None, _diag("embed_failed")
    _write_cache(cache, key, value[0])
    return value[0], _diag()
