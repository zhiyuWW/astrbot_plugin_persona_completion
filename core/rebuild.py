# -*- coding: utf-8 -*-
"""重建需求度与重建引擎（SPEC §5）：五指标评分 + 硬触发 + 确定性 k-means 聚章。

设计要点：
- 全确定性：k-means 用「entry_id 最小者起始 + 最远优先」初始化，不依赖随机数；
  无 embedding 时用字符 bigram 的 md5 稳定哈希向量降级（同一文本永远同一向量）。
- 无损：重建只搬动/拆分 entry，不改写文本；拆分按段落边界、以 \n\n 拼接可完全还原原文本。
  前后签名取「全部字符的多重集 sha256」，对拆分/重排不变；不一致即事务回滚并报错。
"""
from __future__ import annotations

import hashlib, math
from collections import Counter
from dataclasses import asdict
from itertools import combinations

from . import constants as C
from .embed_sync import embed_async as _embed_async, embed_sync as _embed_sync
from .importer import _max_seq
from .importer_parse import _bigrams
from .models import (Entry, RebuildMetrics, chapter_slug, content_hash, make_entry_id, now_iso)
from .store import LibraryStore

WEIGHTS = C.REBUILD_WEIGHTS
HARD = C.REBUILD_HARD_TRIGGERS
MIN_ENTRIES = 20
VEC_DIM = 128
KMEANS_ITERS = 40
MERGE_COS = 0.85


# ----------------------------------------------------------------- 向量与签名
def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _norm_vec(vec):
    """向量归一化（零向量原样返回）。"""
    size = math.sqrt(_dot(vec, vec))
    return [x / size for x in vec] if size else list(vec)


def _hash_vector(text: str, dim: int = VEC_DIM) -> list[float]:
    """字符 bigram 的 md5 稳定哈希向量（无 embedding 时降级用，确定性）。"""
    vec = [0.0] * dim
    for gram in _bigrams("".join(ch for ch in text if ch.isalnum())):
        idx = int(hashlib.md5(gram.encode("utf-8")).hexdigest()[:8], 16) % dim
        vec[idx] += 1.0
    return _norm_vec(vec)


def _signature(texts) -> str:
    """无损签名：各 entry 以 \\n\\n 拼接后按字符排序再 sha256（对拆分/重排不变）。"""
    joined = "\n\n".join(texts)
    return hashlib.sha256("".join(sorted(joined)).encode("utf-8")).hexdigest()




# ----------------------------------------------------------------- 聚类
def _vector_of(entry: Entry, vectors) -> list[float]:
    return vectors.get(entry.entry_id) or _hash_vector(entry.text)


def _k_for(count: int) -> int:
    return max(3, min(20, int(round(count / 18.0))))


def _kmeans(entries, vectors, k: int, iters: int = KMEANS_ITERS):
    """确定性 k-means（余弦相似度）：最小 entry_id 起始 + 最远优先初始化。"""
    order = sorted(range(len(entries)), key=lambda i: entries[i].entry_id)
    k = max(1, min(k, len(order)))
    centers = [_vector_of(entries[order[0]], vectors)]
    used = {order[0]}
    while len(centers) < k:
        pick, worst = None, 2.0
        for idx in order:
            if idx in used:
                continue
            sim = max(_dot(_vector_of(entries[idx], vectors), c) for c in centers)
            if sim < worst:
                pick, worst = idx, sim
        if pick is None:
            break
        used.add(pick)
        centers.append(_vector_of(entries[pick], vectors))
    assign = [-1] * len(order)
    for _ in range(iters):
        current = []
        for idx in order:
            vec = _vector_of(entries[idx], vectors)
            sims = [_dot(vec, c) for c in centers]
            current.append(max(range(len(centers)), key=lambda ci: sims[ci]))
        changed = current != assign
        assign = current
        for ci in range(len(centers)):
            members = [_vector_of(entries[order[p]], vectors) for p in range(len(order))
                       if assign[p] == ci]
            if members:
                dim = len(members[0])
                centers[ci] = _norm_vec([sum(v[i] for v in members) / len(members)
                                         for i in range(dim)])
        if not changed:
            break
    clusters = [[] for _ in centers]
    for pos, ci in enumerate(assign):
        clusters[ci].append(entries[order[pos]])
    return [c for c in clusters if c]


def _centroid(members, vectors):
    vecs = [_vector_of(entry, vectors) for entry in members]
    dim = len(vecs[0])
    return _norm_vec([sum(v[i] for v in vecs) / len(vecs) for i in range(dim)])


def _merge_clusters(clusters, vectors, limit: float = MERGE_COS):
    """迭代合并 centroid 余弦 > limit 的簇（确定性：按组合顺序，稳定收敛）。"""
    clusters = [list(c) for c in clusters]
    changed = True
    while changed and len(clusters) > 1:
        changed = False
        cents = [_centroid(c, vectors) for c in clusters]
        for i, j in combinations(range(len(clusters)), 2):
            if not clusters[i] or not clusters[j]:
                continue
            if _dot(cents[i], cents[j]) <= limit:
                continue
            clusters[i] = clusters[i] + clusters[j]
            clusters[j] = []
            cents[i] = _centroid(clusters[i], vectors)
            changed = True
        clusters = [c for c in clusters if c]
    return clusters


def _chapter_title(members) -> str:
    """章名取簇内最常见的 source_heading 顶层关键词。"""
    counter = Counter()
    for entry in members:
        head = (entry.source_heading or "").split(" > ")[0].strip()
        if head:
            counter[head] += 1
    if not counter:
        return "重建章"
    return counter.most_common(1)[0][0][:40]


def _plan_chapters(clusters):
    """簇 -> 落库计划（标题去重；顺序确定：条目数降序、entry_id 升序）。"""
    plan = []
    for members in clusters:
        members = sorted(members, key=lambda e: e.entry_id)
        plan.append({"title": _chapter_title(members), "members": members})
    plan.sort(key=lambda group: (-len(group["members"]), group["members"][0].entry_id))
    seen = {}
    for group in plan:
        title = group["title"]
        seen[title] = seen.get(title, 0) + 1
        if seen[title] > 1:
            group["title"] = "%s（%d）" % (title, seen[title])
    return plan


def _split_text(text: str, target: int):
    """按段落边界切分；\n\n.join(结果) == text 恒成立（无损拆分）。"""
    parts = text.split("\n\n")
    chunks, current = [], None
    for part in parts:
        current = part if current is None else current + "\n\n" + part
        if len(current) >= target:
            chunks.append(current)
            current = None
    if current is not None:
        chunks.append(current)
    return chunks


# ----------------------------------------------------------------- 引擎
class RebuildEngine:
    """重建需求度评分与重建执行（同步接口，供面板/后台线程调用）。"""

    def __init__(self, store: LibraryStore, embedder=None):
        self.store = store
        self.embedder = embedder

    def _model(self) -> str:
        return getattr(self.embedder, "model_name", "") or "default"

    def _vectors(self, entries, persist: bool = False) -> dict:
        """取/补条目向量；缺失且无 embedder 时用稳定哈希向量降级。仅 persist=True 才落库。"""
        model = self._model()
        vectors = dict(self.store.get_entry_embeddings(model) or {})
        missing = [e for e in entries if e.entry_id not in vectors]
        if missing and self.embedder is not None:
            fresh = _embed_sync(self.embedder, [e.text for e in missing])
            for entry, vec in zip(missing, fresh or []):
                if not vec:
                    continue
                vectors[entry.entry_id] = [float(x) for x in vec]
                if persist:
                    self.store.set_entry_embedding(entry.entry_id, model, vectors[entry.entry_id])
        for entry in entries:
            vectors.setdefault(entry.entry_id, _hash_vector(entry.text))
        return vectors

    async def aprecompute_vectors(self, type_id: str) -> int:
        """async 入口预取向量：当前循环 await 真实 embedding 并落库；失败返 0（仍哈希降级）。"""
        model = self._model()
        try:
            entries = self.store.list_entries(type_id=type_id)
            known = self.store.get_entry_embeddings(model) or {}
        except Exception:  # noqa: BLE001 - 预取失败不阻塞重建
            return 0
        missing = [e for e in entries if e.entry_id not in known]
        if not missing or self.embedder is None:
            return 0
        fresh = await _embed_async(self.embedder, [e.text for e in missing])
        for entry, vec in zip(missing, fresh or []):
            if vec:
                self.store.set_entry_embedding(entry.entry_id, model, [float(x) for x in vec])
        return len(fresh or [])

    def _growth(self, type_id: str, total: int) -> float:
        last = 0
        for run in self.store.list_rebuilds(50):
            result = run.get("result") or {}
            if result.get("type_id") == type_id and result.get("chars"):
                last = int(result["chars"])
                break
        fresh = max(0, total - last)
        return _clamp(fresh / float(max(total * 0.25, 500.0)))

    def compute_score(self, type_id: str, persist: bool = False) -> RebuildMetrics:
        """五指标 + 加权总分 + 硬触发；默认纯读（persist=False 不写向量），确定性。"""
        entries = self.store.list_entries(type_id=type_id)
        chapters = self.store.list_chapters(type_id=type_id)
        total = sum(len(e.text) for e in entries)
        count = len(chapters)
        shares = [(c.char_count / total) if total else 0.0 for c in chapters]
        imbalance = 0.0
        if count > 1 and total:
            entropy = -sum(p * math.log(p) for p in shares if p > 0)
            imbalance = _clamp(1.0 - entropy / math.log(count))
        overlap, max_cos = 0.0, 0.0
        if count > 1 and entries:
            vectors = self._vectors(entries, persist)
            sims = _chapter_sims(entries, chapters, vectors)
            if sims:
                max_cos = max(sims)
                overlap = _clamp(sum(sims) / len(sims) / 0.75)
        good = sum(1 for e in entries if C.ENTRY_MIN_CHARS <= len(e.text) <= C.ENTRY_MAX_CHARS)
        fragmentation = _clamp(1.0 - (good / len(entries) if entries else 0.0))
        sizes = [c.entry_count for c in chapters]
        if len(sizes) > 1 and sum(sizes):
            mean = sum(sizes) / len(sizes)
            var = sum((x - mean) ** 2 for x in sizes) / len(sizes)
            cv = (var ** 0.5) / mean if mean else 0.0
            fragmentation = _clamp(fragmentation + 0.5 * min(1.0, cv / 1.5))
        values = {"imbalance": imbalance, "overlap": overlap, "fragmentation": fragmentation,
                  "duplicate": float(self.store.get_kv("dup_char_ratio", 0.0) or 0.0),
                  "growth": self._growth(type_id, total)}
        score = 100.0 * sum(WEIGHTS[key] * _clamp(value) for key, value in values.items())
        hard = []
        if shares and max(shares) > HARD["chapter_share"]:
            hard.append("chapter_share")
        if max_cos > HARD["chapter_max_cos"]:
            hard.append("chapter_max_cos")
        oversize = sum(1 for e in entries if len(e.text) > C.ENTRY_MAX_CHARS)
        if entries and oversize / len(entries) > HARD["oversize_ratio"]:
            hard.append("oversize_ratio")
        score = min(100.0, score + 8.0 * len(hard))
        per_chapter = [{"chapter_id": c.chapter_id, "title": c.title, "entries": c.entry_count,
                        "chars": c.char_count, "share": round(shares[i], 4)}
                       for i, c in enumerate(chapters)]
        return RebuildMetrics(imbalance=round(imbalance, 4), overlap=round(overlap, 4),
                              fragmentation=round(fragmentation, 4),
                              duplicate=round(values["duplicate"], 4),
                              growth=round(values["growth"], 4), score=round(score, 2),
                              hard_triggers=hard, per_chapter=per_chapter)

    def need_rebuild(self, type_id: str, threshold=65) -> bool:
        return self.compute_score(type_id, persist=False).score >= float(threshold)

    def auto_rebuild_if_needed(self, type_id: str, threshold=65, auto=False):
        """满足「开关开 + 超阈值 + 条目数≥MIN_ENTRIES」才自动重建；否则返回 None。"""
        if not auto or len(self.store.list_entries(type_id=type_id)) < MIN_ENTRIES:
            return None
        if not self.need_rebuild(type_id, threshold):
            return None
        return self.rebuild(type_id, reason="auto")

    def rebuild(self, type_id: str, reason: str = "manual") -> dict:
        """确定性重建：聚章 → 合并相似簇 → 搬条/拆超长 → 无损校验（失败回滚）。"""
        entries = self.store.list_entries(type_id=type_id)
        if not entries:
            return {"ok": False, "type_id": type_id, "reason": reason, "error": "无条目可重建"}
        before_metrics = self.compute_score(type_id, persist=True)
        before_sig = _signature([e.text for e in entries])
        vectors = self._vectors(entries, persist=True)
        clusters = _merge_clusters(_kmeans(entries, vectors, _k_for(len(entries))), vectors)
        plan = _plan_chapters(clusters)
        after_entries, stats = entries, {"split": 0}
        result = {"ok": True, "type_id": type_id, "reason": reason,
                  "entries_before": len(entries), "entries_after": len(entries),
                  "chapters_before": len(self.store.list_chapters(type_id=type_id)),
                  "chapters_after": len(plan), "split": 0, "signature_before": before_sig}
        try:
            with self.store.transaction():
                stats = self._apply(type_id, plan)
                after_entries = self.store.list_entries(type_id=type_id)
                if _signature([e.text for e in after_entries]) != before_sig:
                    raise ValueError("无损校验失败：重建前后字符多重集不一致，已回滚")
        except ValueError as exc:
            result.update(ok=False, error=str(exc))
        if not result["ok"]:
            self.store.record_rebuild(asdict(before_metrics), result)
            return result
        after_metrics = self.compute_score(type_id)
        result.update(entries_after=len(after_entries), split=int(stats.get("split", 0)),
                      chars=sum(len(e.text) for e in after_entries),
                      score_before=before_metrics.score, score_after=after_metrics.score,
                      signature_after=_signature([e.text for e in after_entries]))
        self.store.record_rebuild(asdict(after_metrics), result)
        return result

    def _apply(self, type_id: str, plan) -> dict:
        """落库：新建/更新目标章 → 搬条 → 拆超长 → 清理空章。"""
        stats = {"split": 0, "moved": 0}
        old_ids = [c.chapter_id for c in self.store.list_chapters(type_id=type_id)]
        new_ids = []
        for pos, group in enumerate(plan):
            chapter_id = "%s-r%02d" % (type_id, pos + 1)
            title, order = group["title"], (pos + 1) * 10
            if self.store.get_chapter(chapter_id) is None:
                self.store.create_chapter(type_id, title, order=order, chapter_id=chapter_id)
            else:
                self.store.update_chapter(chapter_id, title=title, order=order)
            new_ids.append(chapter_id)
            stats["moved"] += self.store.bulk_update_chapter(
                [e.entry_id for e in group["members"]], chapter_id)
        for pos, group in enumerate(plan):
            for entry in group["members"]:
                stats["split"] += self._split_entry(entry, new_ids[pos])
        for chapter_id in old_ids:
            if chapter_id in new_ids:
                continue
            chapter = self.store.get_chapter(chapter_id)
            if chapter is not None and chapter.entry_count == 0 \
                    and not chapter_id.endswith(C.INBOX_SUFFIX):
                self.store.delete_chapter(chapter_id)
        return stats

    def _split_entry(self, entry: Entry, chapter_id: str) -> int:
        """超长 entry 按段落边界拆分；原 entry 保留首段，其余新建（文本拼接可还原）。"""
        if len(entry.text) <= C.ENTRY_MAX_CHARS:
            return 0
        chunks = _split_text(entry.text, C.ENTRY_TARGET_CHARS)
        if len(chunks) < 2:
            return 0
        self.store.update_entry(entry.entry_id, text=chunks[0], reason="rebuild:split")
        seq = _max_seq(self.store.list_entries(chapter_id=chapter_id, status=None))
        for offset, chunk in enumerate(chunks[1:], 1):
            seq += 1
            clone = Entry(
                entry_id=make_entry_id(entry.type_id, chapter_slug(chapter_id, entry.type_id), seq),
                type_id=entry.type_id, chapter_id=chapter_id,
                title="%s（续 %d）" % (entry.title, offset), text=chunk,
                summary=entry.summary, tags=list(entry.tags),
                role=entry.role,
                source_file=entry.source_file, source_heading=entry.source_heading,
                source_start=entry.source_start, source_end=entry.source_end,
                content_hash=content_hash(chunk), created_at=now_iso(), updated_at=now_iso())
            self.store.create_entry(clone)
        return len(chunks) - 1


def _chapter_sims(entries, chapters, vectors) -> list:
    """章 centroid 两两余弦（截断到 [0,1]）；单章或无条目返回空列表。"""
    groups = {}
    for entry in entries:
        groups.setdefault(entry.chapter_id, []).append(entry)
    cents = []
    for chapter in chapters:
        members = groups.get(chapter.chapter_id) or []
        if members:
            cents.append(_centroid(members, vectors))
    sims = []
    for i in range(len(cents)):
        for j in range(i + 1, len(cents)):
            sims.append(_clamp(_dot(cents[i], cents[j])))
    return sims
