# -*- coding: utf-8 -*-
"""召回引擎：向量余弦召回 + 字符 bigram 倒排降级（我来教你怎样开口插件）。

设计要点：provider 由外部注入、离线可 fake；embedding 探测三档；无 embedding 时用字符
bigram 倒排（中文友好，索引 TTL 缓存在内存）；召回阶段即完成 shell/类型过滤。
"""
from __future__ import annotations

import asyncio
import math
import time
from collections import Counter
from .constants import get_cfg
from . import recall_lexical
from .recall_lexical import char_bigrams
from .recall_layers import build_layer_bundle, layer_merge, respawn
from .models import RecallCandidate
from .pipeline import type_allowed

try:
    from astrbot.api import logger
except Exception:  # 离线测试 / 非插件环境
    import logging

    logger = logging.getLogger(__name__)

try:  # numpy 可选：缺失时用纯 Python 计算余弦
    import numpy as _np
except Exception:  # pragma: no cover - 取决于部署环境
    _np = None

_DEFAULT_MODEL = "default"
_INDEX_TTL_SECONDS = 60.0
QUERY_EMBED_TIMEOUT_SECONDS = 1.2  # 注入预算内查询嵌入的上限，超时即降级关键词召回
_WARN_CODES: dict = {}  # v75：按原因码进程级去重（首条 WARN，后续仅累计次数）


def reset_warn_codes() -> None:
    """清空告警去重计数（测试与诊断重置用）。"""
    _WARN_CODES.clear()


def _warn_once(code: str, message: str, *args) -> None:
    """同一原因码只打首条 WARN，后续仅累计（热路径按请求调用，防刷日志）。"""
    _WARN_CODES[code] = int(_WARN_CODES.get(code, 0) or 0) + 1
    if _WARN_CODES[code] == 1:
        logger.warning(message, *args)


def _cosine(a, b) -> float:
    """余弦相似度；长度不一致视为 0，numpy 存在时走快速路径。"""
    if not a or not b or len(a) != len(b): return 0.0
    if _np is not None:
        try:
            va, vb = _np.asarray(a, dtype=_np.float32), _np.asarray(b, dtype=_np.float32)
            na, nb = float(_np.linalg.norm(va)), float(_np.linalg.norm(vb))
            return float(va.dot(vb) / (na * nb)) if na > 0 and nb > 0 else 0.0
        except Exception:
            pass  # 退回纯 Python
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def entry_embed_text(entry) -> str:
    """条目的向量化文本：标题 + 摘要（缺省取正文前段）+ 正文前 600 字。"""
    title = str(getattr(entry, "title", "") or "")
    summary = str(getattr(entry, "summary", "") or "")
    text = str(getattr(entry, "text", "") or "")
    body = summary or text[:300]
    merged = "\n".join(part for part in (title, body, text[:600]) if part)
    return merged[:1200] or title


def _validate_vectors(vectors, expected: int):
    """校验 provider 返回的向量批：长度必须等于输入长度，否则返回 None。"""
    if not isinstance(vectors, (list, tuple)) or len(vectors) != expected:
        return None
    validated = []
    for vector in vectors:
        if not isinstance(vector, (list, tuple)) or not vector:
            return None
        try:
            validated.append([float(value) for value in vector])
        except (TypeError, ValueError):
            return None
    return validated


class Embedder:
    """embedding provider 的能力探测封装；任何失败返回 None，由调用方降级。"""

    def __init__(self, provider_or_none=None, model_name=""):
        self.provider = provider_or_none
        self.model_name = str(model_name or "")

    @property
    def available(self) -> bool:
        return self.provider is not None

    def model_key(self) -> str:
        """写入 entry_vectors.model 的键：优先配置的模型名。"""
        return self.model_name or _DEFAULT_MODEL

    async def embed(self, texts):
        """批量取向量；provider 缺失或任一失败返回 None（整批失败语义）。"""
        if not texts or self.provider is None:
            return None
        provider = self.provider
        try:
            if hasattr(provider, "get_embeddings_batch"):
                vectors = await provider.get_embeddings_batch(list(texts))
            elif hasattr(provider, "get_embeddings"):
                vectors = await provider.get_embeddings(list(texts))
            elif hasattr(provider, "get_embedding"):
                vectors = [await provider.get_embedding(text) for text in texts]
            else:
                logger.warning("[persona_completion] embedding provider 缺少可用接口")
                return None
        except Exception as exc:
            logger.warning("[persona_completion] embedding 调用失败：%s", exc)
            return None
        return _validate_vectors(vectors, len(texts))


class Reranker:
    """重排序 provider 封装：按 retrieval.rerank_provider_id 注入，失败由召回降级。"""

    def __init__(self, provider=None, provider_id: str = "", source: str = "fallback"):
        self.provider = provider
        self.provider_id = str(provider_id or "")
        self.source = source

    async def rerank(self, query, documents, top_n=None):
        return await self.provider.rerank(query, documents, top_n=top_n) if self.provider else []


def provider_pid(provider) -> str:
    """安全读 provider id：宿主不同版本可能没有 meta() 或它抛错。"""
    fn = getattr(provider, "meta", None)
    meta = None
    if callable(fn):
        try:
            meta = fn()
        except Exception:  # noqa: BLE001 - 元数据读不到不影响调用
            meta = None
    return str(getattr(meta, "id", "") or getattr(provider, "provider_id", "") or "")


def _rerank_insts(ctx):
    for source in (getattr(ctx, "provider_manager", None), ctx):
        items = list(getattr(source, "rerank_provider_insts", None) or []) if source is not None else []
        if items:
            return [item for item in items if callable(getattr(item, "rerank", None))]
    return []


def resolve_rerank_provider(ctx, config=None):
    """返回 (provider, source, reason)：配置 id 命中→config；无效/未配置→静默回落第一个可用项。"""
    configured = str(get_cfg(config, "retrieval.rerank_provider_id", "") or "").strip()
    items = _rerank_insts(ctx)
    if not items:
        return None, "none", "宿主没有可用的重排序 provider"
    for item in items:
        if configured and provider_pid(item) == configured:
            return item, "config", "使用配置指定的重排序 provider"
    reason = ("配置的重排序 provider 不可用，已静默回落第一个可用项" if configured
              else "未配置重排序 provider，使用第一个可用项")
    return items[0], "fallback", reason


def make_reranker(ctx, config=None):
    """装配 RecallEngine 的 reranker；无可用 provider 返回 None（不重排、不报错）。"""
    provider, _source, _reason = resolve_rerank_provider(ctx, config)
    return Reranker(provider, provider_pid(provider) if provider is not None else "") \
        if provider is not None else None



class RecallEngine:
    """混合召回：向量优先，bigram 倒排兜底，可选 rerank 重排。"""

    def __init__(self, store, embedder=None, rewriter=None, reranker=None, config=None):
        self.store = store
        self.embedder = embedder
        self.rewriter = rewriter  # 预留：查询改写（v1 不启用）
        self.reranker = reranker
        self.config = config
        self._index_grams = {}
        self._index_df = Counter()
        self._index_total = 1
        self._index_sig = None
        self._index_ts = 0.0
        self._min_vector_score = float(get_cfg(config, "retrieval.min_vector_score", 0.25))
        # 向量召回诊断（pipeline 据此在 reason 里如实标注 vector_cold）
        self.vector_state, self.vector_cold = "empty", False; self.vector_total = self.vector_missing = 0
        self.vector_skip, self.vector_dim_mismatch = "", 0  # v75：向量路跳过原因码与维度不一致计数
        self.embed_cache_hit = False  # 查询向量缓存命中（v69；本次召回单独重置）
        # v48：召回中途候选（阶段超预算后 pipeline 用它继续裁决）+ 重排熔断诊断
        self.partial_candidates = []; self.rerank_state = "off"; self._rerank_until = 0.0

    @property
    def use_rerank(self) -> bool:
        return bool(get_cfg(self.config, "retrieval.use_rerank", True))

    async def recall(self, query: str, ctx: dict, limit: int = 8, pool: int = 24):
        """召回候选并去重排序；返回 list[RecallCandidate]。"""
        ctx = dict(ctx or {})
        self.vector_state, self.vector_cold = "empty", False
        self.vector_missing = self.vector_total = 0
        self.vector_skip, self.vector_dim_mismatch = "", 0
        self.embed_cache_hit = False
        self.partial_candidates, self.rerank_state = [], "off"
        entries = self._eligible_entries(ctx)
        query = str(query or "").strip()
        if not entries or not query:
            return []
        self.vector_total = len(entries)
        limit = max(1, int(limit or 8))
        pool = max(limit, int(pool or 24))
        merged = {}
        for cand in await self._vector_recall(query, entries, pool):
            merged[cand.entry_id] = cand
        for cand in self._lexical_recall(query, entries, pool):
            old = merged.get(cand.entry_id)
            if old is None or cand.score > old.score:
                merged[cand.entry_id] = cand
        bundle = build_layer_bundle(self.store, query, entries, self.config)
        wanted = max(limit, min(len(bundle.get("expanded") or []), pool))
        self.partial_candidates = layer_merge(merged, entries, bundle, pool)
        ranked = await self._maybe_rerank(query, self.partial_candidates, wanted)
        return sorted(ranked, key=lambda item: item.score, reverse=True)[:wanted]

    def _eligible_entries(self, ctx: dict):
        """取 active 条目并按 shell/role/类型过滤。"""
        allowed = [str(t) for t in (ctx.get("allowed_types") or []) if t]
        if not allowed: return []
        try:
            if len(allowed) == 1 and allowed[0] != "*":
                entries = self.store.list_entries(type_id=allowed[0], status="active")
            else:
                entries = self.store.list_entries(status="active")
        except Exception as exc:
            logger.warning("[persona_completion] 读取条目失败，召回降级为空：%s", exc)
            return []
        eligible = []
        for entry in list(entries or []):  # shell/meta 与未授权类型一律不参与召回
            if str(getattr(entry, "status", "active") or "active") != "active":
                continue
            if str(getattr(entry, "role", "body") or "body") in ("shell", "meta"):
                continue
            if not type_allowed(allowed, getattr(entry, "type_id", "")):
                continue
            eligible.append(entry)
        return eligible
    async def _vector_recall(self, query: str, entries, pool: int):
        """向量余弦召回：纯读库内向量；缺向量时如实降级关键词，绝不在注入预算内补算。"""
        embedder = self.embedder
        if embedder is None or not getattr(embedder, "available", True):
            self.vector_state, self.vector_skip = "no_embedder", "no_embedder"
            _warn_once("no_embedder", "[persona_completion] 向量召回跳过：无 embedding provider"
                       "（reason=recall_skip:no_embedder；后续同码只计数）")
            return []
        model_fn = getattr(embedder, "model_key", None)
        model = (model_fn() if callable(model_fn) else (getattr(embedder, "model_name", "") or _DEFAULT_MODEL))
        try:
            vectors = dict(self.store.get_entry_embeddings(model) or {})
        except Exception as exc:
            logger.warning("[persona_completion] 读取条目向量失败：%s", exc)
            vectors = {}
        by_id = {str(entry.entry_id): entry for entry in entries}
        missing = [entry for entry in entries if str(entry.entry_id) not in vectors]
        self.vector_missing, self.vector_cold = len(missing), bool(missing)
        if not vectors:  # 冷启动：库内零向量 => 零成本读后直接走关键词路径
            self.vector_state = "cold"; return []
        self.vector_state = "partial" if missing else "ok"
        query_vec = await self._query_vector(query)
        if not query_vec:
            return []
        scored, mismatched = [], 0
        for entry_id, vector in vectors.items():
            entry = by_id.get(str(entry_id))
            if entry is None:
                continue
            if len(vector) != len(query_vec):
                mismatched += 1
                continue
            score = _cosine(query_vec, vector)
            if score >= self._min_vector_score:
                scored.append((score, entry))
        if mismatched:
            self.vector_dim_mismatch, self.vector_skip = mismatched, "dim_mismatch"
            _warn_once("dim_mismatch", "[persona_completion] 向量召回跳过 %d 条：向量维度与查询不一致"
                       "（期望 %d 维；reason=recall_skip:dim_mismatch；后续同码只计数）",
                       mismatched, len(query_vec))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [self._make_candidate(entry, score, "vector") for score, entry in scored[:pool]]

    async def _query_vector(self, query: str):
        """预算内取查询向量：同 query 45s 内复用（实现见 core/embed_cache.py）。

        embed_cache 只返回本次诊断、不写引擎属性；本方法把诊断落到自己的记录字段。
        """
        from .embed_cache import query_vector
        value, diag = await query_vector(self, query)
        self.embed_cache_hit = bool(diag.get("cache_hit"))
        state = str(diag.get("state") or "")
        if state:
            self.vector_state = state
        return value
    def _lexical_recall(self, query: str, entries, pool: int):
        """字符 bigram 倒排召回（滑窗归一；评分实现见 core/recall_lexical.py）。"""
        grams_by_entry, df, total = self._build_index(entries)
        pairs = recall_lexical.rank_entries(entries, grams_by_entry, df, total, query,
                                            pool=pool)
        return [self._make_candidate(entry, score, "fts") for entry, score in pairs]

    def _build_index(self, entries):
        """构建/复用 bigram 倒排索引（TTL 内存缓存，条目签名变化即重建）。"""
        signature = (len(entries),
                     tuple((str(e.entry_id), str(getattr(e, "updated_at", ""))) for e in entries))
        now = time.monotonic()
        if self._index_sig == signature and now - self._index_ts < _INDEX_TTL_SECONDS:
            return self._index_grams, self._index_df, self._index_total
        grams_by_entry, df = {}, Counter()
        for entry in entries:
            text = "\n".join(
                str(getattr(entry, field, "") or "")
                for field in ("title", "summary", "text")
            )
            grams = char_bigrams(text)
            grams_by_entry[str(entry.entry_id)] = grams
            df.update(grams)
        self._index_grams = grams_by_entry
        self._index_df = df
        self._index_total = max(1, len(entries))
        self._index_sig = signature
        self._index_ts = now
        return grams_by_entry, df, self._index_total

    async def _maybe_rerank(self, query: str, candidates, limit: int):
        """可选 rerank：把 relevance_score 覆盖到候选分数；v48 起有上限且超时即熔断冷却。"""
        if self.reranker is None or not self.use_rerank or len(candidates) < 2:
            return candidates
        if time.monotonic() < self._rerank_until:
            self.rerank_state = "cooldown"; return candidates
        docs = [
            "\n".join(
                str(getattr(cand, field, "") or "") for field in ("title", "summary")
            ).strip()
            or str(getattr(cand, "entry_id", ""))
            for cand in candidates
        ]
        cap = float(get_cfg(self.config, "retrieval.rerank_timeout_seconds", 0.45) or 0)
        cooldown = float(get_cfg(self.config, "retrieval.rerank_cooldown_seconds", 120) or 0)
        ask = self.reranker.rerank(query, docs, top_n=limit)
        try:
            results = await (asyncio.wait_for(ask, cap) if cap > 0 else ask)
        except asyncio.TimeoutError:
            self.rerank_state = "timeout"; self._rerank_until = time.monotonic() + cooldown
            logger.warning("[persona_completion] 重排序超时（%.2fs 上限），本轮沿用召回顺序，冷却 %.0fs", cap, cooldown)
            return candidates
        except Exception as exc:
            self.rerank_state = "error"
            logger.warning("[persona_completion] rerank 失败，沿用召回顺序：%s", exc)
            return candidates
        if not results:
            return candidates
        reranked, seen = [], set()
        for item in results:
            try:
                index = int(getattr(item, "index", -1))
            except (TypeError, ValueError):
                index = -1
            if index < 0 or index >= len(candidates) or index in seen:
                continue
            seen.add(index)
            score = float(getattr(item, "relevance_score", 0.0) or 0.0)
            reranked.append(self._replace_score(candidates[index], score))
        return reranked or candidates

    @classmethod
    def _replace_score(cls, candidate, score: float):
        return respawn(candidate, score)

    @staticmethod
    def _make_candidate(entry, score: float, source: str):
        return RecallCandidate(
            entry_id=str(getattr(entry, "entry_id", "")),
            score=float(score),
            source=source,
            title=str(getattr(entry, "title", "") or ""),
            summary=str(getattr(entry, "summary", "") or ""),
            section_id=str(getattr(entry, "section_id", "") or ""),
            type_id=str(getattr(entry, "type_id", "") or ""),
            chapter_id=str(getattr(entry, "chapter_id", "") or ""),
        )
