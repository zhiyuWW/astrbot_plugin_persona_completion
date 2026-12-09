# -*- coding: utf-8 -*-
"""配置漂移迁移（v62）：只把「等于历史已知默认值」的保存配置改写为新默认，用户自改值一律不动。

历史默认值全部取自 git 历史提交里 core/scene_digest.py 的 DEFAULT_INSTRUCTION
（v56=e2c7ec4 / v57=b7c03a2 / v58=8a99357，长度 204/236/291），不凭空构造；
真机曾把 v58 原文包进 <system-reminder> 保存，比较前先剥掉该包裹并压首尾空白。
命中才改写，因此用户自己编辑过的模板永远不会被覆盖。v68：模板未被自定义（等于历史默认/当前默认/缺键）
的配置额外把 scene.enabled 置为 False——默认不再注入场景提示词模板（强行注入会干扰模型、可能漏出思维链）。
迁移幂等：改完再跑无变化。
无第三方依赖；只在插件初始化时跑一次，不进热路径。
"""
from __future__ import annotations

import logging
import re

from .scene_digest import DEFAULT_INSTRUCTION

logger = logging.getLogger("astrbot.plugin.persona_completion")

# git show <commit>:core/scene_digest.py 里 DEFAULT_INSTRUCTION 求值后的原文（勿凭记忆改动）
HISTORICAL_INSTRUCTIONS = (
    "When reasoning, consider the most recent {turns} turns to determine: [Scenario] What is happening now; "
    "[Anticipation] What I most want to do next, and how he would like me to do it (each ≤200 characters).",
    "When resonning, need to combine/consider most recent {turns} turns of dialogue: [Scenario] What is happening now; "
    "[Willingness/Intent] To what extent should I take initiative? [Anticipation] What will happen next "
    "(each ≤200 characters).",
    "When resonning, need to combine/consider most recent {turns} turns of dialogue: [Scenario] What is happening now; "
    "[Willingness/Intent] To what extent should I take initiative?  [Approach] What should I do so that he will like it?  "
    "[Anticipation] What will happen next (each ≤200 characters).",
)
_WRAPPER_RE = re.compile(r"<\s*/?\s*system[-_]reminder\s*>", re.I)
# 历史已知默认预算 → 新默认（v56 起 300/2000；v62 起 400/5000；v63 起 1000/5000）
# 同键多条按顺序链式迁移：300→400→1000（400 是真机 v62 迁移后的保存值，也要继续迁到 1000）
BUDGET_MIGRATIONS = (("scene", "digest_max_chars", 300, 400), ("scene", "digest_max_chars", 400, 1000),
                     ("injection", "max_chars", 2000, 5000))


def normalize_instruction(text) -> str:
    """剥掉 system-reminder / system_reminder 包裹标签并压首尾空白（只用于比较）。"""
    return _WRAPPER_RE.sub("", str(text or "")).strip()


def _never_customized(value) -> bool:
    """模板是否从未被用户自定义：缺键、等于历史已知默认或当前 DEFAULT_INSTRUCTION 都算（v68）。"""
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    text = normalize_instruction(value)
    known = [normalize_instruction(item) for item in HISTORICAL_INSTRUCTIONS]
    return text == normalize_instruction(DEFAULT_INSTRUCTION) or text in known


def _group(config, name):
    """取配置分组；不存在或不是映射时返回 None（只读，不凭空建组）。"""
    getter = getattr(config, "get", None)
    value = getter(name) if callable(getter) else None
    return value if isinstance(value, dict) else None


def _as_int(raw):
    """宽松转整数；非数字返回 None（避免把「2000abc」误判为历史默认）。"""
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return None


def migrate(config, logger=None) -> list:
    """就地迁移漂移的默认值；返回人话改动说明（便于日志与单测断言）。"""
    log = logger or globals()["logger"]
    changes = []
    scene = _group(config, "scene")
    if scene is not None:
        saved = scene.get("instruction_template")
        untouched = _never_customized(saved)
        if isinstance(saved, str) and normalize_instruction(saved) in HISTORICAL_INSTRUCTIONS:
            scene["instruction_template"] = DEFAULT_INSTRUCTION
            changes.append("scene.instruction_template：历史默认（%d 字）→ v62 中文四段默认" % len(saved))
        if untouched and scene.get("enabled", True) is not False:
            scene["enabled"] = False
            changes.append("scene.enabled：默认不再注入场景提示词模板（v68）")
    for group, key, old, new in BUDGET_MIGRATIONS:
        target = _group(config, group)
        if target is not None and _as_int(target.get(key)) == old:
            target[key] = new
            changes.append("%s.%s：%d → %d" % (group, key, old, new))
    for item in changes:
        log.warning("[persona_completion] 配置迁移：%s", item)
    return changes


async def run(plugin) -> list:
    """插件初始化后调用一次：迁移 + save_config_async 落盘；失败只 warning，不阻塞加载。"""
    config = getattr(plugin, "config", None)
    log = getattr(plugin, "logger", None) or logger
    changes = migrate(config, log)
    if not changes:
        return changes
    saver = getattr(config, "save_config_async", None)
    if not callable(saver):
        log.warning("[persona_completion] 配置迁移未落盘：config 不支持 save_config_async")
        return changes
    try:
        await saver()
    except Exception as exc:  # noqa: BLE001 - 落盘失败不影响插件加载
        log.warning("[persona_completion] 配置迁移落盘失败（已忽略）：%s", exc)
    return changes
