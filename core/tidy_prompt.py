# -*- coding: utf-8 -*-
"""入库整理提示词门面：复用 core.prompt_store 的三文件能力，保留既有公开 API。

真源在数据目录 prompts/tidy_system.md；随包 prompts/tidy_system.md 只是默认模板。
共享内容规范由 prompt_store 的 {{content_norms}} 槽位注入，本模块不再保存规则副本。
"""
from __future__ import annotations

from . import prompt_store as _S

PROMPT_NAME = "tidy"
PROMPT_FILENAME = _S.PROMPTS["tidy"]["file"]
PROMPT_SUBDIR = _S.PROMPT_SUBDIR
SEED_KEY = "tidy_prompt_seeded"
BASELINE_KEY = "tidy_prompt_baseline"
REQUIRED_SECTIONS = _S.SECTION_TRIO
CONSTRAINT_KEYWORDS = tuple(_S.PROMPTS["tidy"]["keywords"])
SLOTS = tuple(_S.PROMPTS["tidy"]["slots"])


def default_path():
    return _S.default_path(PROMPT_NAME)


def prompt_path(base_dir):
    return _S.prompt_path(PROMPT_NAME, base_dir)


def digest(text: str) -> str:
    return _S.digest(text)


def section_sizes(text: str) -> dict:
    return _S.section_sizes(text)


def missing_sections(text: str) -> list:
    return _S.missing_sections(PROMPT_NAME, text)


def missing_keywords(text: str) -> list:
    return _S.missing_keywords(PROMPT_NAME, text)


def warnings(text: str) -> list:
    return _S.warnings(PROMPT_NAME, text)


def default_text() -> str:
    return _S.default_text(PROMPT_NAME)


def seed(store, base_dir) -> dict:
    """首次运行播种默认模板；已存在则绝不覆盖用户编辑。"""
    info = _S.seed(store, PROMPT_NAME, base_dir)
    if info.get("seeded") and store is not None:
        try:  # 兼容老库的播种基线键（历史测试/诊断按这两个 key 读）
            text = _S.disk_state(PROMPT_NAME, base_dir)["text"]
            store.set_kv(SEED_KEY, True)
            store.set_kv(BASELINE_KEY, {"sha256": digest(text),
                                        "at": _S.header_stamp(text)})
        except Exception:  # noqa: BLE001 - kv 不可用不影响提示词可用
            pass
    return info


def baseline_digest(store) -> str:
    try:
        value = store.get_kv(BASELINE_KEY) if store is not None else None
    except Exception:  # noqa: BLE001 - kv 不可用时退回默认
        value = None
    if isinstance(value, dict) and value.get("sha256"):
        return str(value["sha256"])
    return _S.baseline_digest(store, PROMPT_NAME)


def load(store, base_dir) -> dict:
    """只读（不落盘、不播种）读取当前生效提示词，附共享内容规范与时间戳。"""
    return _S.load(store, PROMPT_NAME, base_dir, baseline=baseline_digest(store))


def save(store, base_dir, text: str, base_updated_at: str = "") -> dict:
    info = _S.save(store, PROMPT_NAME, base_dir, text, base_updated_at=base_updated_at)
    if not info.get("conflict"):
        info["edited"] = info.get("sha256") != baseline_digest(store)
    return info


def reset(store, base_dir) -> dict:
    info = _S.reset(store, PROMPT_NAME, base_dir)
    info["edited"] = info.get("sha256") != baseline_digest(store)
    return info


def render(text: str, types: str = "", chapters: str = "", candidates: str = "",
           stats: str = "", norms: str = "") -> str:
    """把程序侧数据填进槽位；{{content_norms}} 注入共享内容规范。"""
    return _S.render(text, {"SOURCE_STATS": stats, "TYPES": types,
                            "CHAPTERS": chapters, "CANDIDATES": candidates}, norms=norms)
