# -*- coding: utf-8 -*-
"""注入模式唯一入口：对外只有 off / inject 两种。

历史数据的 mode='recall_only'（「只召回不注入」，已按用户裁决下线）只在读取路径归一为 off：
零注入、fail-closed，不写迁移脚本、不改历史行。写入路径由面板层严格校验（见 panel_api/panel_actions），
遇到 recall_only 或其它非法值一律 400 且不落库。
"""
from __future__ import annotations

VALID_MODES = ("off", "inject")


def normalize_mode(value) -> str:
    """任意存储值 -> 合法注入模式；非 inject / off（含历史 recall_only、空值、未知值）一律归一为 off。"""
    text = str(value or "").strip().lower()
    return text if text in VALID_MODES else "off"
