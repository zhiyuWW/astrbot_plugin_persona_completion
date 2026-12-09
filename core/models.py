# -*- coding: utf-8 -*-
"""数据模型（我来教你怎样开口）：全部 dataclass（frozen=False 便于序列化/编辑）。

四层结构：types → chapters → sections → entries（entry.section_id 指向节）。

字段定义以 docs/SPEC.md §2 为准；ID 规则见 SPEC §2 末段。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Any

from .modes import VALID_MODES, normalize_mode
# 合法枚举值
VALID_ROLES = ("body", "shell", "meta")
VALID_STATUS = ("active", "archived")
VALID_WINDOW_KINDS = ("private", "group")
VALID_SOURCES = ("companion_sqlite", "companion_api", "manual")
VALID_RECALL_SOURCES = ("vector", "fts", "rerank")
ROLE_BODY, ROLE_SHELL, ROLE_META = VALID_ROLES
STATUS_ACTIVE, STATUS_ARCHIVED = VALID_STATUS
# 序列化时需要转成 JSON 的字段（dataclass 内为 list/dict）
_JSON_FIELDS = ("tags",)

def now_iso() -> str:
    """当前 UTC 时间（秒级 ISO8601，带 Z）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

@dataclass
class Entry:
    """注入库条目（正文切段的基本单位）。"""

    entry_id: str = ""
    type_id: str = ""
    chapter_id: str = ""
    title: str = ""
    text: str = ""
    summary: str = ""
    tags: list[str] = field(default_factory=list)
    section_id: str = ""
    role: str = ROLE_BODY
    source_file: str = ""
    source_heading: str = ""
    source_start: int = 0
    source_end: int = 0
    source_realpath: str = ""
    source_sha256: str = ""
    content_hash: str = ""
    status: str = STATUS_ACTIVE
    canonical_of: str = ""
    created_at: str = ""
    updated_at: str = ""

@dataclass
class Chapter:
    """章节（重建/导入的聚合单位）。"""

    chapter_id: str = ""
    type_id: str = ""
    title: str = ""
    summary: str = ""
    order: int = 0
    entry_count: int = 0
    char_count: int = 0

@dataclass
class Section:
    """节（四层结构第三层；条目按节归组，供预览/注入上下文/面板树使用）。"""

    section_id: str = ""
    chapter_id: str = ""
    title: str = ""
    summary: str = ""
    sort_order: int = 0
    entry_count: int = 0
    created_at: str = ""
    updated_at: str = ""


@dataclass
class PromptType:
    """提示词类型（intimate / language / 可扩展）。"""

    type_id: str = ""
    name: str = ""
    description: str = ""
    order: int = 0
    enabled: bool = True


@dataclass
class WindowInfo:
    """陪伴插件的会话窗口信息（只读探测所得）。"""

    umo: str = ""
    platform: str = ""
    kind: str = ""
    native_id: str = ""
    label: str = ""
    nick: str = ""
    persona_id: str = ""
    source: str = "manual"
    degraded: bool = False


@dataclass
class TargetBinding:
    """注入对象（umo）与注入策略的绑定关系。"""

    umo: str = ""
    enabled: bool = True
    mode: str = "off"
    allowed_types: list[str] = field(default_factory=list)
    allowed_type_names: list[str] | None = None  # 名称快照（稳定锚）；None=未记录旧对象
    note: str = ""
    updated_at: str = ""


@dataclass
class RecallCandidate:
    """召回候选（供判定引擎使用）。"""

    entry_id: str = ""
    score: float = 0.0
    source: str = "fts"
    title: str = ""
    summary: str = ""
    section_id: str = ""
    type_id: str = ""
    chapter_id: str = ""


@dataclass
class JudgeDecision:
    """判定引擎的注入决策。"""

    should_inject: bool = False
    selected: list[str] = field(default_factory=list)
    confidences: dict[str, float] = field(default_factory=dict)
    overall: float = 0.0
    reason: str = ""
    degraded: bool = False
    provider: str = ""
    diagnostics: dict = field(default_factory=dict)  # v31 两步 choice / 预算装填诊断


@dataclass
class PipelineResult:
    """一次注入流水线的完整结果。"""

    injected: list[str] = field(default_factory=list)
    block: str = ""
    recall_source: str = ""
    judge: JudgeDecision | None = None
    latency_ms: int = 0
    degraded: bool = False
    reason: str = ""


@dataclass
class RebuildMetrics:
    """重建需求度评分（0-100 与五项分解指标）。"""

    imbalance: float = 0.0
    overlap: float = 0.0
    fragmentation: float = 0.0
    duplicate: float = 0.0
    growth: float = 0.0
    score: float = 0.0
    hard_triggers: list[str] = field(default_factory=list)
    per_chapter: list[dict] = field(default_factory=list)


# ---------------------------------------------------------------- 序列化辅助
def entry_to_dict(entry: Entry, with_empty: bool = True) -> dict:
    """Entry -> 可 JSON 化字典（tags 保持 list）。"""
    data = asdict(entry)
    if not with_empty:
        data = {k: v for k, v in data.items() if v not in ("", None, [], 0, False)}
    return data


def entry_from_dict(data: dict | None) -> Entry:
    """字典 -> Entry；容忍未知键、tags 为 JSON 字符串。"""
    import json

    if not data:
        return Entry()
    known = {f.name for f in fields(Entry)}
    kwargs: dict[str, Any] = {}
    for key in known:
        if key in data and data[key] is not None:
            kwargs[key] = data[key]
    tags = kwargs.get("tags")
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except (ValueError, TypeError):
            tags = [tags] if tags else []
    kwargs["tags"] = list(tags or [])
    return Entry(**kwargs)


def model_to_dict(obj: Any) -> dict:
    """任意 dataclass 模型 -> 字典（深层复制 list/dict）。"""
    data = asdict(obj)
    for key in _JSON_FIELDS:
        if isinstance(data.get(key), list):
            data[key] = list(data[key])
    return data


def model_from_dict(cls, data: dict | None):
    """字典 -> 指定 dataclass 模型；容忍未知键。"""
    import json

    if not data:
        return cls()
    known = {f.name for f in fields(cls)}
    kwargs: dict[str, Any] = {}
    for key in known:
        if key in data and data[key] is not None:
            kwargs[key] = data[key]
    if "sort_order" in data and "order" in known:
        kwargs["order"] = data["sort_order"]
    for key, value in list(kwargs.items()):
        if value in ("", None):
            continue
        if isinstance(value, str) and value[:1] in "[{":
            try:
                kwargs[key] = json.loads(value)
            except (ValueError, TypeError):
                pass
    if cls is TargetBinding:
        kwargs["allowed_types"] = list(kwargs.get("allowed_types") or [])
        kwargs["allowed_type_names"] = list(kwargs.get("allowed_type_names") or []) if "allowed_type_names" in data else None
        kwargs["enabled"] = bool(kwargs.get("enabled", True))
        kwargs["mode"] = normalize_mode(kwargs.get("mode", "off"))  # 历史 recall_only 读时归一 off
    if cls is PromptType:
        kwargs["enabled"] = bool(kwargs.get("enabled", True))
    return cls(**kwargs)


def make_entry_id(type_id: str, chapter_slug: str, seq: int) -> str:
    """按 SPEC §2 规则生成 entry_id：{type}-{chapter_slug}-{seq:04d}。"""
    return "%s-%s-%04d" % (type_id, chapter_slug, seq)


def chapter_slug(chapter_id: str, type_id: str) -> str:
    """从 chapter_id 里剥掉类型前缀，得到 chapter_slug。"""
    prefix = type_id + "-"
    cid = chapter_id or ""
    return cid[len(prefix):] if cid.startswith(prefix) else cid


def content_hash(text: str) -> str:
    """content_hash = sha256(规范化文本)；规范化 = 只保留字母数字与中文。"""
    import hashlib

    norm = "".join(ch for ch in (text or "") if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


# 存储层表结构 DDL（数据模型对应的 SQLite 建表语句，供 core.store 使用）
TABLE_DDL = {
    "types": "type_id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', description TEXT NOT NULL "
             "DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1, ""triggers TEXT NOT NULL DEFAULT '[]'",
    "chapters": "chapter_id TEXT PRIMARY KEY, type_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', "
                "summary TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0, "
                "created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '', ""triggers TEXT NOT NULL DEFAULT '[]'",
    "sections": "section_id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL DEFAULT '', title TEXT NOT "
                "NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL "
                "DEFAULT 0, created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '', ""triggers TEXT NOT NULL DEFAULT '[]'",
    "entries": "entry_id TEXT PRIMARY KEY, type_id TEXT NOT NULL DEFAULT '', chapter_id TEXT NOT "
               "NULL DEFAULT '', section_id TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', "
               "summary TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]', "
               "boundary_level INTEGER NOT NULL DEFAULT 0, role TEXT NOT NULL DEFAULT 'body', "
               "source_file TEXT NOT NULL DEFAULT '', source_heading TEXT NOT NULL DEFAULT '', "
               "source_start INTEGER NOT NULL DEFAULT 0, source_end INTEGER NOT NULL DEFAULT 0, "
               "content_hash TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active', "
               "canonical_of TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '', "
               "updated_at TEXT NOT NULL DEFAULT '', triggers TEXT NOT NULL DEFAULT '[]', "
               "source_realpath TEXT NOT NULL DEFAULT '', source_sha256 TEXT NOT NULL DEFAULT ''",
    "entry_vectors": "entry_id TEXT NOT NULL, model TEXT NOT NULL, dim INTEGER NOT NULL DEFAULT 0, "
                     "vector_blob BLOB, updated_at TEXT NOT NULL DEFAULT '', "
                     "PRIMARY KEY (entry_id, model)",
    "entry_revisions": "rev_id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id TEXT NOT NULL, "
                       "text TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', "
                       "created_at TEXT NOT NULL DEFAULT ''",
    "import_runs": "run_id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL DEFAULT '', "
                   "finished_at TEXT NOT NULL DEFAULT '', scanned_files INTEGER NOT NULL DEFAULT 0, "
                   "parsed_entries INTEGER NOT NULL DEFAULT 0, added INTEGER NOT NULL DEFAULT 0, "
                   "merged INTEGER NOT NULL DEFAULT 0, skipped_dup INTEGER NOT NULL DEFAULT 0, "
                   "skipped_shell INTEGER NOT NULL DEFAULT 0, new_chapters INTEGER NOT NULL "
                   "DEFAULT 0, errors TEXT NOT NULL DEFAULT '[]', report TEXT NOT NULL DEFAULT '{}'",
    "rebuild_history": "rebuild_id INTEGER PRIMARY KEY AUTOINCREMENT, type_id TEXT NOT NULL "
                       "DEFAULT '', reason TEXT NOT NULL DEFAULT '', metrics TEXT NOT NULL "
                       "DEFAULT '{}', result TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL "
                       "DEFAULT ''",
    "targets": "umo TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, mode TEXT NOT NULL "
               "DEFAULT 'off', allowed_types TEXT NOT NULL DEFAULT '[]', allowed_type_names TEXT NOT NULL DEFAULT '[]', max_boundary_level "
               "INTEGER NOT NULL DEFAULT 1, note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT "
               "NULL DEFAULT ''",
    "window_digests": "umo TEXT PRIMARY KEY, scene TEXT NOT NULL DEFAULT '', forecast TEXT NOT NULL DEFAULT '', "
                      "intent TEXT NOT NULL DEFAULT '', approach TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'none', "
                      "turns_seen INTEGER NOT NULL DEFAULT 0, created_ts TEXT NOT NULL, updated_ts TEXT NOT NULL",
    "turn_logs": "log_id INTEGER PRIMARY KEY AUTOINCREMENT, umo TEXT NOT NULL DEFAULT '', kind "
                 "TEXT NOT NULL DEFAULT '', query TEXT NOT NULL DEFAULT '', injected TEXT NOT NULL "
                 "DEFAULT '[]', reason TEXT NOT NULL DEFAULT '', latency_ms INTEGER NOT NULL DEFAULT 0, degraded INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT ''",
    "kv": "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT 'null', updated_at TEXT NOT NULL DEFAULT ''",
    "tidy_proposals": "proposal_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL DEFAULT '', "
                     "status TEXT NOT NULL DEFAULT 'pending', ops TEXT NOT NULL DEFAULT '[]', "
                     "preview TEXT NOT NULL DEFAULT '{}', report TEXT NOT NULL DEFAULT '{}', "
                     "source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '', "
                     "decided_at TEXT NOT NULL DEFAULT ''",
    "type_proposals": "proposal_id TEXT PRIMARY KEY, source_type_id TEXT NOT NULL DEFAULT '', "
                      "status TEXT NOT NULL DEFAULT 'pending', suggested_name TEXT NOT NULL "
                      "DEFAULT '', suggested_description TEXT NOT NULL DEFAULT '', entry_ids TEXT "
                      "NOT NULL DEFAULT '[]', rationale TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '', decided_at TEXT NOT NULL DEFAULT ''",
}
TABLE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_entries_chapter ON entries(chapter_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_sections_chapter ON sections(chapter_id, sort_order)",
    "CREATE INDEX IF NOT EXISTS idx_entries_type ON entries(type_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_entries_hash ON entries(content_hash)",
    "CREATE INDEX IF NOT EXISTS idx_entries_source ON entries(source_realpath, source_sha256)",
    "CREATE INDEX IF NOT EXISTS idx_rev_entry ON entry_revisions(entry_id)",
    "CREATE INDEX IF NOT EXISTS idx_proposals_status ON type_proposals(status, source_type_id)",
    "CREATE INDEX IF NOT EXISTS idx_tidy_status ON tidy_proposals(status, batch_id)",
)


# 内置 20 章映射（recon/materials.md §2）：代码 -> (类型, 章名, chapter_slug)
CHAPTERS = {
    "A0": ("intimate", "元信息与使用边界", "a0"),
    "A1": ("intimate", "日常勾引与开场", "a1"),
    "A2": ("intimate", "主动升级与榨取", "a2"),
    "A3": ("intimate", "前戏、侍奉与边缘控制", "a3"),
    "A4": ("intimate", "体位库与身体结构", "a4"),
    "A5": ("intimate", "感觉与过程描写", "a5"),
    "A6": ("intimate", "高潮、内射与事后", "a6"),
    "A7": ("intimate", "自拍与远程展示", "a7"),
    "A8": ("intimate", "状态维护与决策", "a8"),
    "A9": ("intimate", "边界、强度与自检", "a9"),
    "L0": ("language", "教材定位、边界与维护", "l0"),
    "L1": ("language", "会话功能与言外之意", "l1"),
    "L2": ("language", "自然口语、话轮与节奏", "l2"),
    "L3": ("language", "倾听、共情与陪伴", "l3"),
    "L4": ("language", "非防御性沟通", "l4"),
    "L5": ("language", "澄清与会话修复", "l5"),
    "L6": ("language", "主见、边界与拒绝", "l6"),
    "L7": ("language", "人格连续性与语域", "l7"),
    "L8": ("language", "网络语域与线上表达", "l8"),
    "L9": ("language", "训练案例、自检与验收", "l9"),
}
FILE_DEFAULT = {
    "互动中女方主动发起与榨取教材.md": "A2",
    "体位与感受_AI描写性爱的思考方法.md": "A5",
    "内射后腔体感觉描写教材.md": "A6",
    "前戏侍奉技术教材_寸止与龟头责.md": "A3",
    "基于状态感知的主动行为教材.md": "A8",
    "小穴及相关感觉描写教材.md": "A5",
    "性爱流程一般知识.md": "A4",
    "日常互动女方主动勾引使坏教材.md": "A1",
    "自拍互动与描写教材.md": "A7",
    "身体状态维护与驱动教材.md": "A8",
    "DS-Natural-Conversation-Textbook-v1.0.md": "L9",
    "人是怎么说话的.md": "L1",
}
CHAPTER_RULES = {
    "互动中女方主动发起与榨取教材.md": [("使用边界", "A9"), ("常见问题", "A9")],
    "体位与感受_AI描写性爱的思考方法.md": [
        ("使用边界", "A9"), ("前言", "A5"), ("第一章", "A5"), ("第二章", "A5"), ("第三章", "A5"),
        ("第四章", "A5"), ("第五章", "A4"), ("第六章", "A4"), ("第七章", "A3"), ("第八章", "A6"),
        ("第九章", "A2"), ("第十章", "A5"), ("第十一章", "A5"), ("第十二章", "A9"),
        ("第十三章", "A0"), ("第十四章", "A6"), ("结语", "A5")],
    "内射后腔体感觉描写教材.md": [("使用边界", "A9"), ("第六章", "A9"), ("结语", "A6")],
    "前戏侍奉技术教材_寸止与龟头责.md": [("使用边界", "A9")],
    "基于状态感知的主动行为教材.md": [("使用边界", "A9"), ("第六章", "A9")],
    "小穴及相关感觉描写教材.md": [("使用边界", "A9"), ("第五章", "A9"),
                                  ("第六章", "A8"), ("第七章", "A9")],
    "性爱流程一般知识.md": [("附录", "A9"), ("统计", "A0"), ("全量索引", "A4"), ("目录", "A4"),
                         ("单人 · 侍奉与前戏", "A3"), ("单人 · 1男1女", "A4"),
                         ("双女", "A4"), ("双男", "A4"), ("三女", "A4")],
    "日常互动女方主动勾引使坏教材.md": [("使用边界", "A9"), ("第四章", "A2"), ("第六章", "A9")],
    "自拍互动与描写教材.md": [("使用边界", "A9"), ("第八章", "A9")],
    "身体状态维护与驱动教材.md": [("使用边界", "A9"), ("第五章", "A6"), ("第六章", "A9")],
    "DS-Natural-Conversation-Textbook-v1.0.md": [
        ("自然会话", "L0"), ("导言", "L1"), ("学习目标", "L0"), ("教材适用边界", "L0"),
        ("第一章", "L1"), ("第二章", "L2"), ("第三章", "L1"), ("第四章", "L3"),
        ("第五章", "L4"), ("第六章", "L5"), ("第七章", "L6"), ("第八章", "L6"),
        ("第九章", "L7"), ("第十章", "L9"), ("第十一章", "L9"), ("第十二章", "L9"),
        ("第十三章", "L9"), ("第十四章", "L9"), ("附录", "L0")],
    "人是怎么说话的.md": [
        ("人是怎么说话的", "L0"), ("第一部分", "L1"), ("第二部分", "L1"), ("第三部分", "L2"),
        ("第四部分", "L1"), ("第五部分", "L3"), ("第六部分", "L7"), ("第七部分", "L2"),
        ("第八部分", "L3"), ("第九部分", "L2"), ("第十部分", "L9"),
        ("拓展一", "L8"), ("拓展二", "L8")],
}
