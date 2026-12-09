# -*- coding: utf-8 -*-
"""四层触发词评分的召回接线（v30）：上层命中⇒下层全量候选 + 逐层分数融合。

score_layers 只回答「每层各自多少分」；本模块把它变成召回候选：
- 命中判定：某层某行 score ≥ 阈值（默认 0.5）⇒ 该行命中；
- 扩散：种类命中 ⇒ 该种类下全部 eligible 条目进候选；章命中 ⇒ 该章全部；
  节命中 ⇒ 该节全部；条目命中 ⇒ 条目自身。章/节/条目分数此后只参与排序，不参与入选；
- 融合：候选分 = 原有向量/词法分 + 四层归一分数之和（各层等权，无深度衰减）；
- 边界：只用调用方已按窗口授权过滤的 eligible 条目，不扩大跨窗口候选。

本文件同时承载 score_layers 需要的四层行元数据收集（避免 core/triggers.py 超 400 行）。
"""
from __future__ import annotations

from .constants import get_cfg
from .models import RecallCandidate
from .triggers import LAYERS, score_layers

_ZERO = {"type_score": 0.0, "chapter_score": 0.0, "section_score": 0.0, "entry_score": 0.0}


def _listed(store, name):
    """安全调 store 的列表方法；缺方法/异常返回 None（用触发词表键兜底）。"""
    getter = getattr(store, name, None)
    if not callable(getter):
        return None
    try:
        return list(getter() or [])
    except Exception:  # noqa: BLE001 - 元数据读不到不阻塞评分
        return None


def collect_layer_rows(store, maps, entries):
    """四层待评分子行（id/名称/隶属）：store 元数据缺失时退回触发词表键。"""
    entry_list = list(entries) if entries is not None else (_listed(store, "list_entries") or [])
    type_of_chapter, chapter_of_section = {}, {}
    for entry in entry_list:
        chapter = str(getattr(entry, "chapter_id", "") or "")
        section = str(getattr(entry, "section_id", "") or "")
        if chapter:
            type_of_chapter.setdefault(chapter, str(getattr(entry, "type_id", "") or ""))
        if section:
            chapter_of_section.setdefault(section, chapter)
    types = _listed(store, "list_types")
    if types is None:
        type_rows = [{"id": str(key), "name": "", "type_id": str(key)}
                     for key in (maps.get("types") or {})]
    else:
        type_rows = [{"id": str(getattr(item, "type_id", "")),
                      "name": str(getattr(item, "name", "") or ""),
                      "type_id": str(getattr(item, "type_id", "") or "")} for item in types]
    chapters = _listed(store, "list_chapters")
    if chapters is None:
        chapter_rows = [{"id": str(key), "name": "", "type_id": type_of_chapter.get(str(key), "")}
                        for key in (maps.get("chapters") or {})]
    else:
        chapter_rows = [{"id": str(getattr(item, "chapter_id", "")),
                         "name": str(getattr(item, "title", "") or ""),
                         "type_id": str(getattr(item, "type_id", "") or "")} for item in chapters]
        for row in chapter_rows:
            type_of_chapter.setdefault(row["id"], row["type_id"])
    sections = _listed(store, "list_sections")
    if sections is None:
        section_rows = [{"id": str(key), "name": "",
                         "chapter_id": chapter_of_section.get(str(key), ""),
                         "type_id": type_of_chapter.get(chapter_of_section.get(str(key), ""), "")}
                        for key in (maps.get("sections") or {})]
    else:
        section_rows = []
        for item in sections:
            section_id = str(getattr(item, "section_id", "") or "")
            chapter_id = str(getattr(item, "chapter_id", "") or "")
            section_rows.append({"id": section_id, "name": str(getattr(item, "title", "") or ""),
                                 "chapter_id": chapter_id,
                                 "type_id": type_of_chapter.get(chapter_id, "")})
    entry_rows = [{"id": str(getattr(entry, "entry_id", "") or ""),
                   "name": str(getattr(entry, "title", "") or ""),
                   "type_id": str(getattr(entry, "type_id", "") or ""),
                   "chapter_id": str(getattr(entry, "chapter_id", "") or ""),
                   "section_id": str(getattr(entry, "section_id", "") or "")}
                  for entry in entry_list if str(getattr(entry, "entry_id", "") or "")]
    return {"types": type_rows, "chapters": chapter_rows,
            "sections": section_rows, "entries": entry_rows}


def _threshold(config):
    return float(get_cfg(config, "retrieval.trigger_threshold", 0.5) or 0.5)


def _index(rows):
    """{row_id: (score, hits)}；便于按 id 查某层分数是否达阈值。"""
    return {str(row.get("id", "")): (float(row.get("score") or 0.0), list(row.get("hits") or []))
            for row in rows or []}


def build_layer_bundle(store, query, entries, config=None):
    """算一次四层评分并展开候选：{layers, by_entry, expanded, hit, threshold}。"""
    entries = list(entries or [])
    threshold = _threshold(config)
    empty = {"layers": {}, "by_entry": {}, "expanded": [], "hit": False, "threshold": threshold}
    if not entries or not str(query or "").strip():
        return empty
    try:
        layers = score_layers(store, query, type_ids=None, entries=entries, config=config)
    except Exception:  # noqa: BLE001 - 触发词不可用不阻塞既有召回
        return empty
    maps = {layer: _index(layers.get(layer)) for layer in LAYERS}
    hit_ids = {layer: {row_id for row_id, (score, _hits) in index.items() if score >= threshold}
               for layer, index in maps.items()}
    by_entry, expanded = {}, []
    for entry in entries:
        entry_id = str(getattr(entry, "entry_id", "") or "")
        type_id = str(getattr(entry, "type_id", "") or "")
        chapter_id = str(getattr(entry, "chapter_id", "") or "")
        section_id = str(getattr(entry, "section_id", "") or "")
        scores = {
            "type_score": maps["types"].get(type_id, (0.0, []))[0],
            "chapter_score": maps["chapters"].get(chapter_id, (0.0, []))[0],
            "section_score": maps["sections"].get(section_id, (0.0, []))[0],
            "entry_score": maps["entries"].get(entry_id, (0.0, []))[0],
        }
        hits = []
        for layer, row_id in (("types", type_id), ("chapters", chapter_id),
                              ("sections", section_id), ("entries", entry_id)):
            for hit in maps[layer].get(row_id, (0.0, []))[1]:
                hits.append({"layer": layer, "id": row_id,
                             "trigger": str(hit.get("trigger", "")),
                             "score": round(float(hit.get("score") or 0.0), 4)})
        by_entry[entry_id] = {"layer_scores": scores,
                              "boost": round(sum(scores.values()), 4), "trigger_hits": hits}
        if (type_id in hit_ids["types"] or chapter_id in hit_ids["chapters"]
                or section_id in hit_ids["sections"] or entry_id in hit_ids["entries"]):
            expanded.append(entry_id)
    return {"layers": layers, "by_entry": by_entry, "expanded": expanded,
            "hit": any(hit_ids.values()), "threshold": threshold}


def _candidate(entry, score, source):
    return RecallCandidate(
        entry_id=str(getattr(entry, "entry_id", "") or ""),
        score=float(score), source=source,
        title=str(getattr(entry, "title", "") or ""),
        summary=str(getattr(entry, "summary", "") or ""),
        section_id=str(getattr(entry, "section_id", "") or ""),
        type_id=str(getattr(entry, "type_id", "") or ""),
        chapter_id=str(getattr(entry, "chapter_id", "") or ""),
    )


def layer_merge(merged, entries, bundle, pool):
    """四层分数融进候选并按融合分排序；上层扩散候选全量保留（受候选池上限约束）。"""
    merged = dict(merged or {})
    by_entry = (bundle or {}).get("by_entry") or {}
    by_id = {str(getattr(entry, "entry_id", "") or ""): entry for entry in entries or []}
    for entry_id in (bundle or {}).get("expanded") or []:
        if entry_id not in merged and entry_id in by_id:
            merged[entry_id] = _candidate(by_id[entry_id], 0.0, "layer")
    for candidate in merged.values():
        info = by_entry.get(str(candidate.entry_id)) or {}
        scores = dict(_ZERO)
        scores.update(info.get("layer_scores") or {})
        candidate.layer_scores = scores
        candidate.trigger_hits = list(info.get("trigger_hits") or [])
        candidate.score = float(candidate.score or 0.0) + float(info.get("boost") or 0.0)
    ranked = sorted(merged.values(), key=lambda item: item.score, reverse=True)
    keep = max(1, int(pool or 24))
    return ranked[:max(keep, min(len((bundle or {}).get("expanded") or []), keep))]


def respawn(candidate, score):
    """重排后换分复制候选；保留分层分数与触发词命中（v32 面板/诊断可直接用）。"""
    item = RecallCandidate(
        entry_id=str(getattr(candidate, "entry_id", "") or ""),
        score=float(score), source="rerank",
        title=str(getattr(candidate, "title", "") or ""),
        summary=str(getattr(candidate, "summary", "") or ""),
        section_id=str(getattr(candidate, "section_id", "") or ""),
        type_id=str(getattr(candidate, "type_id", "") or ""),
        chapter_id=str(getattr(candidate, "chapter_id", "") or ""),
    )
    item.layer_scores = dict(getattr(candidate, "layer_scores", {}) or {})
    item.trigger_hits = list(getattr(candidate, "trigger_hits", []) or [])
    return item
