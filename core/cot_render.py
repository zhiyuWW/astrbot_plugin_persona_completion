# -*- coding: utf-8 -*-
"""出库思维链渲染：注入前把条目正文渲成步骤提示，库内正文与 DB 一律不动。

用户裁决（2026-12-05 回退）：入库不做思维链格式，入库正文保持自然叙述（视角归一仍在入库）；
思维链由「出库」（recall 命中 → 组块 → 挂 extra_user_content_parts 之间）程序渲染。

默认纯模板渲染（毫秒级、零 LLM）：按句/分号/换行切分 → 首句「情境/触发」、
后续句「步骤 1) 2) 3) …」、含「不要/避免/切记」的句子归入「注意」。
只加标签与编号，不改字句，绝不引入原文没有的事实/数字/专名；步骤数有上限但不丢信息。
可选 llm_cache：按 entry_id+正文 sha 缓存渲染结果，超时/异常回退原文；无 provider 回退模板。
"""
from __future__ import annotations

import hashlib
import re
import time

_SPLIT = re.compile(r"(?<=[。！？；!?;])|\n+")
_NUMBERED = re.compile(r"^\s*(?:\d+\s*[).、]|[（(]\s*\d+\s*[)）]|步骤\s*\d+|"
                       r"第[一二三四五六七八九十]+步|[\u2460-\u2473])")
_CAUTION = re.compile(r"不要|避免|别忘|切记|注意|不得|切勿")
MAX_STEPS = 8
_CACHE, _CACHE_MAX = {}, 512


def configured(config) -> tuple:
    """读注入侧配置：返回 (是否开启, 模式 template|llm_cache)。"""
    from .constants import get_cfg
    enabled = bool(get_cfg(config, "injection.cot_format", True))
    mode = str(get_cfg(config, "injection.cot_mode", "template") or "template").strip().lower()
    return enabled, (mode if mode in ("template", "llm_cache") else "template")


def entry_sha(entry) -> str:
    """正文 sha（与库内 content_hash 一致口径：只取正文）。"""
    return hashlib.sha256(str(getattr(entry, "text", "") or "").encode("utf-8")).hexdigest()[:16]


def _pieces(text: str) -> list:
    body = str(text or "").strip()
    return [piece.strip() for piece in _SPLIT.split(body) if piece and piece.strip()]


def _strip_marker(line: str) -> str:
    match = _NUMBERED.match(line)
    return line[match.end():].strip(" ：:、.。") if match else line.strip()


def numbered_pieces(text: str) -> bool:
    """正文是否已有编号步骤（沿用其顺序与语义，不重排）。"""
    return any(_NUMBERED.match(line) for line in str(text or "").splitlines())


def render_template(text: str) -> tuple:
    """确定性模板渲染，返回 (渲染文本, 步数, 回退原因)；无法切分时回退原文。"""
    pieces = _pieces(text)
    if len(pieces) < 2:
        return str(text or ""), 0, "too_short"
    if numbered_pieces(text):
        steps = [_strip_marker(line) for line in str(text or "").splitlines() if line.strip()]
        steps = [step for step in steps if step]
    else:
        steps = pieces
    if len(steps) < 2:
        return str(text or ""), 0, "too_short"
    head, body = steps[0], steps[1:]
    cautions = [step for step in body if _CAUTION.search(step)]
    normal = [step for step in body if step not in cautions]
    if len(normal) > MAX_STEPS:
        normal = normal[:MAX_STEPS - 1] + ["；".join(normal[MAX_STEPS - 1:])]
    lines = ["情境/触发：%s" % head]
    lines += ["步骤 %d）%s" % (index + 1, step) for index, step in enumerate(normal)]
    if cautions:
        lines.append("注意：%s" % "；".join(cautions))
    return "\n".join(lines), len(normal), ""


async def render_async(entry, text: str, config=None, provider=None) -> tuple:
    """注入前渲染入口：返回 (渲染文本, 步数, 回退原因)，任何异常都回退原文、绝不抛出。"""
    try:
        enabled, mode = configured(config)
    except Exception:  # noqa: BLE001 - 配置读取失败按关闭处理
        return str(text or ""), 0, "config_failed"
    if not enabled:
        return str(text or ""), 0, "disabled"
    body, steps, reason = _template(text)
    if mode != "llm_cache" or provider is None:
        return body, steps, reason or ("no_provider_template" if mode == "llm_cache" else "")
    return await _llm(entry, text, config, provider)


def _template(text: str) -> tuple:
    try:
        return render_template(text)
    except Exception:  # noqa: BLE001 - 渲染失败回退原文
        return str(text or ""), 0, "render_failed"


async def _llm(entry, text: str, config, provider) -> tuple:
    """llm_cache：有缓存命中即用；失败/超时回退原文（不抛出）。"""
    import asyncio
    from .constants import get_cfg
    from .tidy_first_person import chat_text
    key = "%s:%s" % (str(getattr(entry, "entry_id", "")), entry_sha(entry))
    hit = _CACHE.get(key)
    if hit is not None:
        return hit[0], hit[1], "cache_hit"
    prompt = ("把下面条目改写成可跟随的步骤提示：首行「情境/触发：」、随后「步骤 1）…」，"
              "含禁止/避免的句子放「注意：」。只加标签与编号，不改字句，不新增事实、数字、专名。\n"
              + str(text or ""))
    timeout = float(get_cfg(config, "injection.cot_llm_timeout", 0.8) or 0.8)
    started = time.monotonic()
    try:
        reply = await asyncio.wait_for(chat_text(provider, prompt, "", timeout), timeout + 1.0)
        body = str(reply or "").strip()
        steps = sum(1 for line in body.splitlines() if line.strip().startswith("步骤"))
        if not steps or len(body) > max(200, len(str(text or "")) * 3):
            raise ValueError("渲染结果不合格式")
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = (body, steps)
        return body, steps, ""
    except Exception:  # noqa: BLE001 - LLM 渲染失败回退原文
        _ = time.monotonic() - started
        return str(text or ""), 0, "llm_failed"

try:  # 宿主 logger 可用就用它，离线测试退回标准 logging
    from astrbot.api import logger as _logger
except Exception:  # noqa: BLE001 - 非插件环境
    import logging

    _logger = logging.getLogger("astrbot.plugin.persona_completion")


def _provider(getter):
    """解析 llm_cache 的文本 provider：可调用则活体取，失败/不可用一律 None。"""
    if getter is None:
        return None
    try:
        item = getter() if callable(getter) else getter
    except Exception:  # noqa: BLE001 - provider 解析失败按模板渲染
        return None
    return item if callable(getattr(item, "text_chat", None)) else None


def _log_diag(diag: dict) -> None:
    if not (diag.get("formatted") or diag.get("fallback")):
        return
    try:
        _logger.info("[persona_completion] cot_formatted=%d cot_steps=%d cot_ms=%d "
                     "cot_fallback=%d cot_reasons=%s", diag["formatted"], diag["steps"],
                     diag["ms"], diag["fallback"], diag["reasons"])
    except Exception:  # noqa: BLE001 - 日志失败不影响注入
        pass


async def apply_to_selected(selected, candidates, config=None,
                            provider_getter=None, get_entry=None) -> tuple:
    """注入前渲染选中条目：返回 (rendered: {entry_id: 文本}, diag)；库内正文不动，失败回退原文。

    provider_getter 只在 cot_mode=llm_cache 时调用（默认 template 全程零 LLM、零 provider 枚举）；
    get_entry 用于取库内正文，缺失时用召回候选上的文本兜底；本函数绝不抛出。
    """
    try:
        enabled, mode = configured(config)
    except Exception:  # noqa: BLE001 - 配置异常按关闭处理
        return {}, {"enabled": False}
    diag = {"enabled": enabled, "mode": mode, "formatted": 0, "steps": 0,
            "ms": 0, "fallback": 0, "reasons": {}}
    if not enabled:
        return {}, diag
    provider = _provider(provider_getter) if mode == "llm_cache" else None
    if mode == "llm_cache" and provider is None:
        diag["mode"] = "template"
    by_id = {str(getattr(item, "entry_id", "")): item for item in (candidates or [])}
    started = time.monotonic()
    rendered = {}
    for entry_id in selected or []:
        entry = get_entry(str(entry_id)) if callable(get_entry) else None
        text = (str(getattr(entry, "text", "") or "")
                or str(getattr(by_id.get(str(entry_id)), "text", "") or ""))
        if not text:
            continue
        body, steps, reason = await render_async(
            entry, text, config, provider if mode == "llm_cache" else None)
        rendered[str(entry_id)] = body
        if steps:
            diag["formatted"] += 1
            diag["steps"] += steps
        if reason:
            diag["fallback"] += 1
            diag["reasons"][reason] = diag["reasons"].get(reason, 0) + 1
    diag["ms"] = int((time.monotonic() - started) * 1000)
    _log_diag(diag)
    return rendered, diag
