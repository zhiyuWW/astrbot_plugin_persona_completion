# -*- coding: utf-8 -*-
"""面板设置白名单、默认值与热更新落盘（v75 从 main.py 拆出，控单文件行数）。

三处真源：`_conf_schema.json` 是配置契约；`SETTING_DEFAULTS` 是面板保存白名单与
「恢复默认」默认值，必须与 schema 叶子键一一对应（由 tests 双向断言兜底）；
`apply_settings` 先按白名单过滤（不在其中的键静默丢弃），再写回内存 config 并落盘。
`judge.diversity` 是二级对象：按子键合并写入，只改一项不会覆盖同组其它子项。
"""
from __future__ import annotations

try:
    from . import constants as C
except Exception:  # noqa: BLE001 - 离线直载（脚本按文件路径加载 main 时的包上下文差异）
    from core import constants as C

# 面板保存白名单 + 「恢复默认」默认值：叶子键必须与 _conf_schema.json 完全一致。
SETTING_DEFAULTS = {
    "source": {"import_dirs": [], "default_type": "", "auto_import_on_start": False},
    "retrieval": {"embedding_provider_id": "", "recall_top_k": 8, "recall_pool": 16,
                  "rerank_provider_id": "", "use_rerank": True, "min_vector_score": 0.25},
    "judge": {"decision_provider_id": "", "enabled": True, "overall_threshold": 0.5,
              "entry_threshold": 0.45, "max_entries": 3, "max_chars": 5000,
              "diversity": {"temperature": 0.12, "band": 0.12,
                            "chapter_penalty": 0.2, "seed": 0}},
    "injection": {"enabled": True, "priority": C.ON_LLM_REQUEST_PRIORITY, "timeout_seconds": 2.5,
                  "judge_timeout_seconds": 1.2,
                  "allowed_window_kinds": ["private"], "require_binding": True,
                  "allow_unknown_kind": False, "log_turns": True, "cot_format": True,
                  "cot_mode": "template", "max_chars": 5000},
    "reasoning": {"enabled": False},
    "rebuild": {"threshold": 65, "auto": False, "min_entries": 20, "split_in_sim_min": 0.06},
    "backup": {"enabled": True, "keep_auto": 10, "dir": ""},
    "tidy": {"chat_provider_id": "", "chat_model": "", "first_person_enabled": True,
             "first_person_batch": 20, "llm_timeout_seconds": 180,
             "decision_max_tokens": 6000},
    "advanced": {"panel_user_ids": [], "debug": False},
}


def get_settings(config):
    """面板 GET：按白名单读取当前配置值（缺键回落默认；二级对象逐子键读）。"""
    out = {}
    for group, items in SETTING_DEFAULTS.items():
        values = {}
        for key, default in items.items():
            if isinstance(default, dict):
                values[key] = {
                    sub: C.get_cfg(config, group + "." + key + "." + sub, sub_default)
                    for sub, sub_default in default.items()
                }
            else:
                values[key] = C.get_cfg(config, group + "." + key, default)
        out[group] = values
    return out


def get_setting_defaults():
    """面板「恢复默认」的默认值快照（与 get_settings 同源；二级对象深拷贝一层）。"""
    return {group: {key: (dict(value) if isinstance(value, dict) else value)
                    for key, value in items.items()}
            for group, items in SETTING_DEFAULTS.items()}


def _group_dict(config, group):
    """取组内存配置；缺失/非 dict 时就地建空 dict（不可写则返回 None）。"""
    current = config.get(group) if hasattr(config, "get") else None
    if isinstance(current, dict):
        return current
    current = {}
    try:
        config[group] = current
    except Exception:  # noqa: BLE001
        return None
    return current


async def apply_settings(plugin, patch):
    """按白名单热更新内存配置并落盘；返回 {"组.键": 新值}（二级对象记到子键）。"""
    config = getattr(plugin, "config", None)
    changed = {}
    for group, values in (patch or {}).items():
        defaults = SETTING_DEFAULTS.get(group)
        if not defaults or not isinstance(values, dict):
            continue
        current = _group_dict(config, group)
        if current is None:
            continue
        for key, raw in values.items():
            if key not in defaults:
                continue
            default = defaults[key]
            if isinstance(default, dict):
                merged, subs = _merge_nested(current.get(key), default, raw)
                if merged is None:
                    continue
                current[key] = merged
                for sub, value in subs.items():
                    changed[group + "." + key + "." + sub] = value
                continue
            value = _coerce(raw, default)
            current[key] = value
            changed[group + "." + key] = value
    saver = getattr(config, "save_config_async", None)
    if changed and callable(saver):
        try:
            await saver()
        except Exception as exc:  # noqa: BLE001
            if hasattr(plugin, "_degrade"):
                plugin._degrade("配置落盘失败：" + str(exc))
    return changed


def _merge_nested(current, defaults, raw):
    """二级对象按子键合并：只写 patch 里出现且白名单内的子键，保留同组其它子项。"""
    if not isinstance(raw, dict):
        return None, {}
    merged = dict(current) if isinstance(current, dict) else dict(defaults)
    changed = {}
    for sub, sub_raw in raw.items():
        if sub not in defaults:
            continue
        merged[sub] = _coerce(sub_raw, defaults[sub])
        changed[sub] = merged[sub]
    return merged, changed


def _coerce(raw, default):
    """类型强转：bool/int/float/list 按默认值类型；字符串原样保留（不 strip）。"""
    if isinstance(default, bool):
        if isinstance(raw, str):
            return raw.strip().lower() in ("1", "true", "yes", "on", "是")
        return bool(raw)
    if isinstance(default, int):
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            return default
    if isinstance(default, float):
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default
    if isinstance(default, list):
        if isinstance(raw, str):
            cleaned = raw.replace("；", ";").replace("，", ";").replace(",", ";")
            raw = [part.strip() for part in cleaned.split(";") if part.strip()]
        if not isinstance(raw, (list, tuple)):
            return list(default)
        return [str(item) for item in raw if str(item).strip()]
    return "" if raw is None else str(raw)
