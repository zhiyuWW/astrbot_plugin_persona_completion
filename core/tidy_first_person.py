# -*- coding: utf-8 -*-
"""视角归一改写：硬校验 + 预览/回滚数据。用户裁决：入库只做视角归一，思维链移到出库（注入前渲染）。

用户裁决（2026-12-05 落实）：指南所述「主体」= 第一人称「我/我的」；「用户」（对话对象）
= 第三人称「他/她/对方/Ta」，不得写成「我」。判定必须读上下文（Jev 二元判定见
tidy_blueprint 的名称/拆节复核；改写段的指代判定写在提示词里，由 LLM 结合上下文改写），

校验方案（阈值可复核，不直接删旧校验）：
① 数字子集：改写后的数字必须全部出现在原文；
② 专名不新增：引号/书名号外的大写英文与书名号专名必须 ⊆ 原文；
③ 关键短语覆盖：原文按标点切段后的 2-gram 采样集，在改写后正文中的覆盖率 ≥ 0.55；
⑤ 视角：引号外叙述层必须有「我/咱」，且不得残留「用户/本人/该角色/某人/这个人/那个人」；
   允许并保留「他/她/对方/Ta」指用户；原文明确出现「用户/你」指对话对象而改写后没有任何
   第三人称标记 → 判为「用户被写成我」的错位并拒收；
不通过 → 保留原文并写 rejected 原因，绝不半改；无 chat provider/关闭开关 → 显式降级。
"""
from __future__ import annotations

import asyncio
import json
import re

from . import tidy as T

_DIGIT = re.compile(r"\d+(?:\.\d+)?")
_QUOTE = re.compile(r"“[^”]*”|「[^」]*」|『[^』]*』|\"[^\"]*\"|‘[^’]*’")
_SUBJECT_TERMS = re.compile(r"用户|本人|该角色|某人|这个人|那个人")
_THIRD = re.compile(r"他|她|对方|Ta|ta")
_FIRST = re.compile(r"[我咱]")
_ASCII = re.compile(r"[A-Za-z]{2,}")
_BOOK = re.compile(r"《[^》]+》")
_STEP = re.compile(r"^\s*(?:\d+\s*[).、]|[（(]\s*\d+\s*[)）]|步骤\s*\d+|第[一二三四五六七八九十]+步)")
_JSON_START, _JSON_END = "{", "}"
_DEFAULT_BATCH, _REWRITE_CAP = 20, 60
_KEY_COVERAGE, _GRAM_FLOOR = 0.55, 0.30


_BARE_AI = re.compile(r"(?<![A-Za-z])AI(?![A-Za-z])|(?<![A-Za-z])ai(?![A-Za-z])")


def mask_quotes(text: str) -> str:
    """把引号内对白替换成占位符：对白原文属于白名单，不参与人称判定。"""
    return _QUOTE.sub("「对白」", str(text or ""))


def _norm(text: str) -> str:
    return "".join(char for char in str(text or "") if char.isalnum())


def _phrases(text: str):
    """原文按标点切段后的 2-gram 采样集（步长 3），作为关键短语覆盖的分母。"""
    body = _norm(text)
    return {body[index:index + 2] for index in range(0, max(0, len(body) - 1), 3)}


def _grams(text: str):
    body = _norm(text)
    return {body[index:index + 3] for index in range(0, max(0, len(body) - 2), 5)}


def _proper_tokens(text: str) -> set:
    body = str(text or "")
    return {token.lower() for token in _ASCII.findall(body)} | set(_BOOK.findall(body))


def fact_grounded(new: str, old: str) -> bool:
    """改写事实校验：数字子集 + 专名不新增 + 关键短语覆盖 ≥0.55 + 3-gram 下限 ≥0.30。"""
    new, old = str(new or "").strip(), str(old or "").strip()
    if not new or len(new) < max(20, int(len(old) * 0.5)):
        return False
    old_digits = set(_DIGIT.findall(old))
    if any(item not in old_digits for item in _DIGIT.findall(new)):
        return False
    if _proper_tokens(new) - _proper_tokens(old):
        return False
    body = _norm(new)
    phrases = _phrases(old)
    if phrases:
        hit = sum(1 for item in phrases if item in body)
        if hit / len(phrases) < _KEY_COVERAGE:
            return False
    grams = _grams(old)
    if not grams:
        return True
    hit = sum(1 for gram in grams if gram in body)
    return hit / len(grams) >= _GRAM_FLOOR


def first_person_ok(text: str, source_text: str = "") -> tuple:
    """视角硬校验：返回 (是否通过, 原因列表)。主体必须是「我」，用户保持第三人称。"""
    body = mask_quotes(text)
    reasons = []
    if not _FIRST.search(body):
        reasons.append("no_first_person")
    hits = sorted(set(_SUBJECT_TERMS.findall(body)))
    if hits:
        reasons.append("subject_residue:" + "、".join(hits[:6]))
    if _BARE_AI.search(body):
        reasons.append("ai_subject_left")
    source = mask_quotes(source_text) if source_text else ""
    source_user = bool(re.search(r"用户|你", source))
    if source_user and not _THIRD.search(body):
        reasons.append("misaligned_user_as_self")
    return (not reasons), reasons


def needs_first_person(text: str) -> bool:
    """是否需要视角归一：原文引号外没有「我」或残留主体指代。"""
    return not first_person_ok(text)[0]


def extract_json(text: str):
    """从模型输出里取出第一个 JSON 对象（容忍 ```json 围栏与前后说明）。"""
    body = str(text or "")
    start, end = body.find(_JSON_START), body.rfind(_JSON_END)
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(body[start:end + 1])
    except (ValueError, TypeError):
        return None


async def chat_text(provider, prompt: str, system: str, timeout: float) -> str:
    """调用文本生成 provider；空结果抛 ValueError 交给上层降级。"""
    call = provider.text_chat(**{"prompt": prompt, "system_prompt": system, "model": None})
    resp = await asyncio.wait_for(call, timeout) if timeout else await call
    text = str(getattr(resp, "completion_text", "") or "")
    if not text:
        for part in getattr(resp, "result_chain", None) or []:
            text += str(getattr(part, "text", "") or "")
    if not text.strip():
        raise ValueError("文本生成返回为空")
    return text


def chat_meta(provider) -> tuple:
    """读取 chat provider 的 id/model，读不到留空不伪造（蓝图诊断字段）。"""
    try:
        meta = getattr(provider, "meta", None)
        pid = getattr(provider, "provider_id", "") or getattr(meta, "id", "") or "chat"
        model = getattr(provider, "model", "") or getattr(meta, "model", "") or ""
        return str(pid), str(model)
    except Exception:  # noqa: BLE001 - 诊断信息缺失不影响整理
        return "chat", ""


def _entry_line(row: dict, limit: int = 240) -> str:
    text = str(row.get("text") or "").replace("\n", " ")
    return "- id=%s 正文=%s" % (row["entry_id"], text[:limit])


def _build_prompt(rows) -> str:
    """改写段提示词：主体=我、用户=他/她/对方；仅做视角归一，不改格式。"""
    head = ("请改写下列条目：① 视角归一——指南所述「主体」用第一人称「我/我的」，"
            "「用户」（对话对象）用第三人称「他/她/对方/Ta」，不得把用户写成「我」；"
            "结合上下文判断每处「她/他/你」指主体还是用户，不按字符机械替换；"
            "只改叙述层，引号内对白保持原文；不得新增事实、数字、专名或情节。")
    head += ("只输出一个 JSON 对象：{\"rewrites\":[{\"entry_id\":\"条目id\","
             "\"text\":\"改写后正文\",\"reason\":\"改动原因\"}]}；无法安全改写就省略该条。")
    return head + "\n" + "\n".join(_entry_line(row) for row in rows)


def _bump(diag: dict, reason: str, key: str = "first_person") -> None:
    diag["%s_rejected" % key] = diag.get("%s_rejected" % key, 0) + 1
    reasons = diag.setdefault("%s_reasons" % key, {})
    reasons[reason] = reasons.get(reason, 0) + 1


async def rewrite_ops(chat_provider, rows, base: str, config=None, timeout: float = 90.0,
                      skip_ids=None, assigned_ids=None, logger=None) -> tuple:
    diag = {"first_person_candidates": 0, "first_person_rewritten": 0,
            "first_person_rejected": 0, "first_person_reasons": {},
            "first_person_char_delta": 0, "first_person_samples": [],
            "first_person_degraded": False, "first_person_batches": 0,
            "first_person_note": ""}
    if chat_provider is None:
        diag.update(first_person_degraded=True,
                    first_person_note="本次未做视角归一（未启用文本生成 provider；入库不做思维链，出库由注入侧渲染）")
        return [], diag
    from .constants import get_cfg
    if not bool(get_cfg(config, "tidy.first_person_enabled", True)):
        diag.update(first_person_degraded=True,
                    first_person_note="本次未做视角归一（设置里已关闭）")
        return [], diag
    skip = set(skip_ids or ())
    allowed = set(assigned_ids or ()) if assigned_ids is not None else None
    targets = [row for row in rows if row["entry_id"] not in skip
               and (allowed is None or row["entry_id"] in allowed)
               and needs_first_person(row.get("text", ""))]
    diag["first_person_candidates"] = len(targets)
    if not targets:
        diag["first_person_note"] = "候选正文已符合视角与格式要求，无需改写"
        return [], diag
    size = max(1, min(50, int(T._cfg_num(config, "tidy.first_person_batch", _DEFAULT_BATCH, int))))
    timeout = max(5.0, float(timeout or 90.0))
    ops, failed = [], 0
    for chunk in T._batch(targets, size):
        diag["first_person_batches"] += 1
        try:
            text = await chat_text(chat_provider, _build_prompt(chunk), base, timeout)
        except asyncio.TimeoutError:
            failed += 1
            _bump(diag, "timeout")
            continue
        except Exception:  # noqa: BLE001 - 单批失败不阻塞其余批，也不当成功
            failed += 1
            _bump(diag, "call_failed")
            continue
        raw = extract_json(text)
        if not isinstance(raw, dict):
            _bump(diag, "bad_json")
            continue
        by_id = {row["entry_id"]: row for row in chunk}
        for item in (raw.get("rewrites") or [])[:_REWRITE_CAP]:
            if not isinstance(item, dict):
                _bump(diag, "bad_item")
                continue
            eid = str(item.get("entry_id") or "")
            source = by_id.get(eid)
            new_text = str(item.get("text") or "").strip()
            if source is None:
                _bump(diag, "unknown_id")
                continue
            if not new_text:
                _bump(diag, "empty")
                continue
            if not fact_grounded(new_text, source["text"]):
                _bump(diag, "fact_ungrounded")
                continue
            ok, reasons = first_person_ok(new_text, source["text"])
            if not ok:
                _bump(diag, "first_person:" + ",".join(reasons))
                continue
            if source["text"] == new_text:
                _bump(diag, "unchanged")
                continue
            ops.append({"kind": "rewrite", "entry_ids": [eid], "text": new_text,
                        "before": source["text"],
                        "reason": "视角归一：" + (str(item.get("reason") or "")[:160])})
            diag["first_person_rewritten"] += 1
            diag["first_person_char_delta"] += len(new_text) - len(source["text"])
            if len(diag["first_person_samples"]) < 5:
                diag["first_person_samples"].append(eid)
            if len(ops) >= _REWRITE_CAP:
                break
        if len(ops) >= _REWRITE_CAP:
            break
    if failed:
        diag.update(first_person_degraded=True,
                    first_person_note="视角归一/思维链改写部分批次失败（%d 批），失败条目保留原文" % failed)
    return ops, diag


def accepted_rewrite_ops(raw, rows, diag) -> list:
    """把模型改写收敛成 rewrite op：id 属于本批、事实可溯源、第一人称合规。"""
    by_id = {row["entry_id"]: row for row in rows}
    ops, cap = [], 40
    for item in (raw or {}).get("rewrites") or []:
        if len(ops) >= cap or not isinstance(item, dict):
            break
        eid = str(item.get("entry_id") or "")
        source = by_id.get(eid)
        new_text = str(item.get("text") or "")
        if source is None or not fact_grounded(new_text, source["text"]):
            diag["rewrites_rejected"] = diag.get("rewrites_rejected", 0) + 1
            continue
        ok, _reasons = first_person_ok(new_text)
        if not ok:
            diag["rewrites_rejected"] = diag.get("rewrites_rejected", 0) + 1
            diag["first_person_rejected"] = diag.get("first_person_rejected", 0) + 1
            diag["first_person_reasons"] = dict(diag.get("first_person_reasons") or {},
                                                polish_rewrite=1)
            continue
        ops.append({"kind": "rewrite", "entry_ids": [eid], "text": new_text,
                    "before": source["text"], "reason": str(item.get("reason") or "")[:200]})
    return ops

