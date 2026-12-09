# -*- coding: utf-8 -*-
"""推理增强（v74）：被动读取主回复的 reasoning_content，为下一轮召回查询与裁决上下文各补一段她这一侧的语境。

用户裁决：放弃 scene_digest 的标记协议（要求模型在思考里写四段标记，真机 207 轮里 206 轮被丢弃，
摘要恒为空），改为无标记、被动、fail-open。设计约束：
- 只在内存里累计「同一轮内最长的一次 reasoning」：一次用户轮会多次触发 on_llm_response
  （工具轮 + 最终轮），旧实现 _finish 直接覆盖，只剩最终轮很短的思考；
- 单轮 TTL：begin_turn 把本轮结果冻结为 _PREV 再清空 _CURRENT，下一轮只读 _PREV；
- 绝不落库、绝不写 kv、绝不把 reasoning 正文写进日志；
- 关闭 / 无 reasoning_content / 空串 / 任何异常 => 空串，绝不抛错；
- 防自我强化：与上一轮注入正文的 bigram 重合 >=0.7（复用 scene_digest.echo_overlap）时返回空串。
"""
from __future__ import annotations

import logging

from . import scene_digest
from .constants import get_cfg

logger = logging.getLogger("astrbot.plugin.persona_completion")

DEFAULT_ENABLED = False
QUERY_SUFFIX_CHARS = 200
HER_STATE_CHARS = 120
BASE_MAX_CHARS = 240
ECHO_OVERLAP_BLOCK = 0.7
_MAX_WINDOWS = 256

_CONFIG = None
_CURRENT: dict = {}  # umo -> 本轮已见最长 reasoning（单行化）
_PREV: dict = {}     # umo -> 上一轮冻结的 reasoning（单轮 TTL）


def reset_state() -> None:
    """清空内存状态（测试用）。"""
    _CURRENT.clear()
    _PREV.clear()


def configure(config) -> None:
    """注入配置（main.py 每次 hook 调用；测试也可直接传 config 给各函数）。"""
    global _CONFIG
    _CONFIG = config


def _cfg(config):
    return config if config is not None else _CONFIG


def enabled(config=None) -> bool:
    """推理增强开关；缺键按关闭处理（与 schema 默认一致）。"""
    try:
        return bool(get_cfg(_cfg(config), "reasoning.enabled", DEFAULT_ENABLED))
    except Exception:  # noqa: BLE001 - 配置读取异常按关闭
        return False


def _clean(text) -> str:
    """单行化：所有空白折叠为单个空格（绝不写盘/日志）。"""
    return " ".join(str(text or "").split())


def begin_turn(umo, config=None) -> None:
    """注入开始时调用：上一轮结果冻结为 _PREV，本轮计数清零（单轮 TTL）。"""
    try:
        if not enabled(config):
            return
        key = str(umo or "")
        if not key:
            return
        _PREV[key] = str(_CURRENT.pop(key, "") or "")
        if len(_PREV) > _MAX_WINDOWS:
            _PREV.pop(next(iter(_PREV)))
    except Exception:  # noqa: BLE001 - fail-open
        return


def capture(umo, resp, config=None) -> str:
    """on_llm_response 调用：同轮内保留最长的一次 reasoning（内存 only）。"""
    try:
        if not enabled(config):
            return ""
        key = str(umo or "")
        if not key:
            return ""
        text = _clean(getattr(resp, "reasoning_content", "") or "")
        if not text:
            return ""
        if len(text) > len(_CURRENT.get(key) or ""):
            _CURRENT[key] = text
        if len(_CURRENT) > _MAX_WINDOWS:
            _CURRENT.pop(next(iter(_CURRENT)))
        return _CURRENT.get(key) or ""
    except Exception:  # noqa: BLE001 - 读字段失败按无推理
        return ""


def _base(umo) -> str:
    """上一轮 reasoning：单行化后取尾部 <=240 字。"""
    text = _clean(_PREV.get(str(umo or "")) or "")
    return text[-BASE_MAX_CHARS:] if len(text) > BASE_MAX_CHARS else text


def _slice(umo, last_injected, limit, config=None) -> str:
    try:
        if not enabled(config):
            return ""
        text = _base(umo)
        if not text:
            return ""
        if scene_digest.echo_overlap(text, last_injected) >= ECHO_OVERLAP_BLOCK:
            return ""  # 她在复述上一轮注入内容：不用来强化自己
        return text[-limit:] if len(text) > limit else text
    except Exception:  # noqa: BLE001 - fail-open
        return ""


def query_suffix(umo, last_injected, config=None) -> str:
    """召回查询后缀：她打算怎么做这一侧，最多 200 字；关闭/无内容/回显时为空串。"""
    return _slice(umo, last_injected, QUERY_SUFFIX_CHARS, config)


def her_state(umo, last_injected, config=None) -> str:
    """裁决 state 的她这一侧语境，最多 120 字；关闭/无内容/回显时为空串。"""
    return _slice(umo, last_injected, HER_STATE_CHARS, config)
