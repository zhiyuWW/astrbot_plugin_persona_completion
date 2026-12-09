# -*- coding: utf-8 -*-
"""候选经验/技巧：整理/重建只登记候选，用户在面板采纳后才写入提示词（不自动漂移）。"""
from __future__ import annotations

import hashlib

from .prompt_store import (CAND_PREFIX, digest, effective, iso_now, save, _kv_get,
                           _kv_set)


def record_candidates(store, name: str, lines, prompt_info=None) -> dict:
    """整理/重建后只登记「候选经验/技巧」，绝不自动写入提示词。"""
    existing = list_candidates(store, name)
    seen = {item["text"] for item in existing}
    added = []
    for item in lines or []:
        if isinstance(item, str):
            item = {"text": item, "kind": "经验"}
        text = str(item.get("text") or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        added.append({"id": hashlib.sha256(text.encode("utf-8")).hexdigest()[:10],
                      "text": text, "kind": item.get("kind") or "经验",
                      "at": iso_now(), "prompt_sha256": str((prompt_info or {}).get("sha256") or "")})
    if added:
        _kv_set(store, CAND_PREFIX + name, existing + added)
    return {"added": len(added), "total": len(existing) + len(added)}


def list_candidates(store, name: str) -> list:
    value = _kv_get(store, CAND_PREFIX + name, [])
    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def drop_candidate(store, name: str, candidate_id: str) -> dict:
    rows = [item for item in list_candidates(store, name)
            if str(item.get("id")) != str(candidate_id)]
    _kv_set(store, CAND_PREFIX + name, rows)
    return {"name": name, "removed": True, "total": len(rows)}


def _append_to_section(text: str, section: str, line: str) -> str:
    """把一行候选追加到指定二级章节末尾；章节缺失时追加到文末。"""
    body = str(text or "")
    pos = body.find(section)
    if pos < 0:
        return body.rstrip("\n") + "\n\n" + section + "\n\n" + line + "\n"
    nxt = body.find("\n## ", pos + len(section))
    if nxt < 0:
        return body.rstrip("\n") + "\n" + line + "\n"
    return body[:nxt].rstrip("\n") + "\n" + line + "\n" + body[nxt:]


def adopt_candidate(store, name: str, base_dir, candidate_id: str,
                    base_updated_at: str = "", text: str = "") -> dict:
    """用户采纳候选：追加进对应经验/技巧段，走同一 save 通道与时间戳校验。

    text 非空 = 面板「编辑后保存并采纳」用改过的正文；先把换行拆开再用空格连成一行，
    避免多行文本把提示词的 markdown 列表拆坏。text 为空时逐字写候选原文（旧行为）。
    """
    rows = list_candidates(store, name)
    target = next((item for item in rows if str(item.get("id")) == str(candidate_id)), None)
    if target is None:
        return {"name": name, "adopted": False, "reason": "候选不存在或已被处理"}
    section = "## 技巧" if "技巧" in str(target.get("kind")) else "## 经验与踩坑"
    chosen = str(text or "").strip()
    line = " ".join(chosen.splitlines()) if chosen else str(target.get("text"))
    current = effective(store, name, base_dir)
    body = _append_to_section(current["text"], section, "- " + line)
    saved = save(store, name, base_dir, body, base_updated_at=base_updated_at)
    if saved.get("conflict"):
        saved.update(adopted=False, candidate_id=candidate_id)
        return saved
    drop_candidate(store, name, candidate_id)
    saved.update(name=name, adopted=True, candidate_id=candidate_id, section=section)
    return saved
