# -*- coding: utf-8 -*-
"""只读探测生活插件（astrbot_plugin_better_life）的模型驻留状态。

背景（v47 兼容层）：生活插件的「模型驻留」会在 AstrBot 的 ollama embedding provider
类上包一层 get_embeddings（按需调起 + 空闲 keep_alive=0 卸载，见其
tts/local_service_ondemand.py 与 residency/）。它不替换 provider 实例，但在
「启动模型 / 卸载模型」的切换窗口里，我们的 embedding 调用可能被拖慢或短暂失败。
本模块只在**不侵入其私有实现**的前提下读它已注册的契约快照，判断是否处于切换窗口，
供向量预热让出。

边界：只查 sys.modules 里**已加载**的 runtime.contracts.model_residency，调它的
available() / snapshot() 两个纯读函数；不 import 对方模块、不写任何状态。对方未启用、
未安装或版本不同（找不到模块）时返回空结果，调用方按「探测不到」退化为失败退避 + 暂停。
"""
from __future__ import annotations

import sys

CONTRACT_SUFFIX = "runtime.contracts.model_residency"
"""对方契约模块名的后缀（其包名随插件目录变化，只按后缀匹配，避免耦合）。"""

EMBED_BACKEND = "ollama-embed"
"""对方注册表里 embedding 后端的登记名（residency/adapters.py:676）。"""

SWITCH_STATES = ("starting", "unloading")
"""会让 embedding 调用变慢/失败的切换窗口状态。"""


def find_contract():
    """返回已加载的驻留契约模块；找不到返回 None（不 import，零副作用）。"""
    for module in list(sys.modules.values()):
        name = getattr(module, "__name__", "") or ""
        if name == CONTRACT_SUFFIX or name.endswith("." + CONTRACT_SUFFIX):
            if callable(getattr(module, "snapshot", None)):
                return module
    return None


def snapshot():
    """契约注册表的状态快照（只读）；不可用/探测异常返回空列表。"""
    module = find_contract()
    if module is None:
        return []
    try:
        available = getattr(module, "available", None)
        if callable(available) and not available():
            return []
        return [row for row in (module.snapshot() or []) if isinstance(row, dict)]
    except Exception:  # noqa: BLE001 - 探测失败按不可用处理，绝不影响预热
        return []


def backend_state(name: str = EMBED_BACKEND) -> dict:
    """取指定后端的状态行；未登记返回空 dict。"""
    for row in snapshot():
        if str(row.get("name") or "") == name:
            return row
    return {}


def switching(name: str = EMBED_BACKEND) -> bool:
    """后端是否处于启动/卸载的切换窗口（预热此时应让出）。"""
    return str(backend_state(name).get("state") or "") in SWITCH_STATES


def pause_reason(name: str = EMBED_BACKEND) -> str:
    """切换窗口的中文原因；不在窗口返回空串。"""
    state = str(backend_state(name).get("state") or "")
    if state == "starting":
        return "本地 embedding 模型正在加载（模型驻留后端启动中）"
    if state == "unloading":
        return "本地 embedding 模型正在卸载（模型驻留后端切换中）"
    return ""
