# -*- coding: utf-8 -*-
"""全局常量与配置读取（我来教你怎样开口插件）。"""

PLUGIN_NAME = "astrbot_plugin_persona_completion"
PLUGIN_DISPLAY_NAME = "我来教你怎样开口"
PLUGIN_VERSION = "1.3.1"

# 注入块标记（幂等清理的唯一依据）
MARKER = "<!-- persona_completion_v1 -->"
BLOCK_HEADER = "<persona_completion_context>"
BLOCK_FOOTER = "</persona_completion_context>"
BLOCK_HINT = "【情景提示·内部参考】以下内容仅供本轮表达与描写参考，不要逐字复述、不要暴露来源。"

# 注入优先级：陪伴 250000 → 本插件 100000 → 记忆 -20
ON_LLM_REQUEST_PRIORITY = 100000

# 允许注入的窗口类型默认值：默认只放行私聊，群聊需显式配置
DEFAULT_ALLOWED_WINDOW_KINDS = ["private"]

# 类型
TYPE_INTIMATE = "intimate"
TYPE_LANGUAGE = "language"
BUILTIN_TYPES = [
    {"type_id": TYPE_INTIMATE, "name": "示例种类 A", "description": "示例：某类行为与流程参考", "order": 10},
    {"type_id": TYPE_LANGUAGE, "name": "示例种类 B", "description": "示例：某类表达风格与语用规则", "order": 20},
]

# 边界等级 0-3（0=日常，3=最私密；仅作为权限过滤字段）
BOUNDARY_LEVELS = [0, 1, 2, 3]

# 条目长度目标
ENTRY_MIN_CHARS = 150
ENTRY_TARGET_CHARS = 600
ENTRY_MAX_CHARS = 900

# 待整理章
INBOX_SUFFIX = "inbox"

# 运行时数据
DATA_DIRNAME = "persona_completion"
DB_FILENAME = "library.db"

# 外部陪伴插件 DB（只读，路径可由配置覆盖）
COMPANION_DB_REL = "plugin_data/astrbot_plugin_private_companion/installations/main/runtime/companion-v2.sqlite3"

# 重建评分权重
REBUILD_WEIGHTS = {
    "imbalance": 0.25,
    "overlap": 0.30,
    "fragmentation": 0.20,
    "duplicate": 0.15,
    "growth": 0.10,
}
REBUILD_HARD_TRIGGERS = {
    "chapter_share": 0.35,
    "chapter_max_cos": 0.55,
    "oversize_ratio": 0.15,
}


def get_cfg(config, dotted: str, default=None):
    """从 AstrBot 插件配置（dict 或带 get 的对象）按点路径读取，缺失返回默认值。"""
    if config is None:
        return default
    cur = config
    parts = dotted.split(".")
    for idx, key in enumerate(parts):
        if isinstance(cur, dict):
            if key not in cur:
                return default
            cur = cur[key]
        else:
            getter = getattr(cur, "get", None)
            if callable(getter):
                try:
                    nxt = getter(key, _MISSING)
                except TypeError:
                    nxt = getter(key)
                if nxt is _MISSING:
                    return default
                cur = nxt
            else:
                return default
    return default if cur is _MISSING else cur


_MISSING = object()


def allowed_window_kinds(config) -> list[str]:
    """读 injection.allowed_window_kinds；兼容字符串/列表，缺失或非法时用默认值。"""
    raw = get_cfg(config, "injection.allowed_window_kinds", DEFAULT_ALLOWED_WINDOW_KINDS)
    if isinstance(raw, str):
        raw = raw.replace("，", ",").split(",")
    if not isinstance(raw, (list, tuple)):
        return list(DEFAULT_ALLOWED_WINDOW_KINDS)
    kinds = [str(item).strip().lower() for item in raw if str(item).strip()]
    return kinds or list(DEFAULT_ALLOWED_WINDOW_KINDS)