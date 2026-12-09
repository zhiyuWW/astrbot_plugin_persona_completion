# -*- coding: utf-8 -*-
"""可见正文里的场景两行：按行删除 + 安全写回（v53）。

宿主 LLMResponse.completion_text 的 setter 有坑：result_chain 非空时会把整条链
清空成单个 Plain（图片/@ 等组件一起丢）。写回分三种情况：无链直接赋值；恰好一个
Plain 组件时只改它的 text；多组件一律跳过（宁可这轮漏删也不毁消息链）。
"""
from __future__ import annotations

import logging

logger = logging.getLogger("astrbot.plugin.persona_completion")


def visible_text(resp) -> str:
    """宿主可见正文（completion_text 属性；离线桩缺该属性时为空串）。"""
    return str(getattr(resp, "completion_text", "") or "")


def _line_span(text: str, pos: int) -> tuple:
    """pos 所在行的 [start, end)，end 含该行换行符。"""
    start = text.rfind("\n", 0, max(0, pos)) + 1
    end = text.find("\n", pos)
    return start, (len(text) if end < 0 else end + 1)


def strip_lines(text: str, starts) -> tuple:
    """按行删掉 starts 指向的行（含行首空白与紧邻多余空行），返回 (新文本, 行数)。"""
    spans = sorted({_line_span(text, int(pos)) for pos in starts})
    merged = []
    for start, end in spans:
        while start > 0 and text[start - 1] == "\n" and (start < 2 or text[start - 2] == "\n"):
            start -= 1
        while end < len(text) and text[end] == "\n":
            end += 1
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    out, cursor = [], 0
    for start, end in merged:
        out.append(text[cursor:start])
        cursor = end
    out.append(text[cursor:])
    return "".join(out), len(spans)


def strip_resp(resp, text: str, starts) -> tuple:
    """删掉可见正文里命中的两行并安全写回；返回 (删掉行数, 是否因多组件跳过)。"""
    if not text or not starts:
        return 0, 0
    new_text, removed = strip_lines(text, starts)
    if not removed or not new_text.strip():
        return 0, 0
    if not _write_text(resp, new_text):
        return 0, 1
    return removed, 0


def _write_text(resp, value: str) -> bool:
    """安全写回可见正文；多组件时返回 False（宁可漏删也不毁链）。"""
    try:
        chain = getattr(resp, "result_chain", None)
        parts = list(getattr(chain, "chain", None) or []) if chain is not None else []
        if not parts:
            resp.completion_text = value
            return True
        part = parts[0]
        if len(parts) == 1 and type(part).__name__ == "Plain" and hasattr(part, "text"):
            part.text = value
            return True
        return False
    except Exception as exc:  # noqa: BLE001 - 写回失败不影响主回复
        logger.warning("[persona_completion] 可见正文两行删除写回失败（已忽略）：%s", exc)
        return False
