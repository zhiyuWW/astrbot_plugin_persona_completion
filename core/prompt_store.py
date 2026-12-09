# -*- coding: utf-8 -*-
"""三类提示词统一存取：数据目录真源 + 随包默认 + 时间戳双向同步 + 乐观锁 + 候选经验。

设计约束（用户需求）：
- 真源在可写数据目录（prompts/<file>），安装目录 prompts/<file> 只是默认模板；seed 一次不覆盖。
- 每个文件头写 <!-- updated_at: ISO8601 -->；sha256 指纹按「去掉时间戳行」的内容计算，
  因此只改时间戳不改内容时 sha 不变。
- 插件侧 kv 记 prompt_meta:<name> = {sha256, updated_at, source, text}；加载时比较磁盘
  header 时间戳（缺失退回 mtime）与 kv，较新者为准：磁盘较新→以磁盘为准并更新 kv；
  插件较新→把 kv 正文写回磁盘；相等且 sha 相同→no-op。
- 面板保存带 base_updated_at 乐观锁：磁盘已更新过则返回冲突（不静默覆盖）。
- 整理/重建只产出「候选经验/技巧」到 kv，用户采纳后才追加进提示词对应段，不自动漂移。
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime
from pathlib import Path

PROMPT_SUBDIR = "prompts"
META_PREFIX = "prompt_meta:"
BASELINE_PREFIX = "prompt_baseline:"
CAND_PREFIX = "prompt_candidates:"
SEED_PREFIX = "prompt_seeded:"
HEADER_RE = re.compile(r"<!--\s*updated_at:\s*([0-9T:.+\-Z]+)\s*-->")
SECTION_TRIO = ("## 规范与边界", "## 经验与踩坑", "## 技巧")

PROMPTS = {
    "tidy": {
        "file": "tidy_system.md", "label": "入库整理",
        "desc": "入库语义整理（第一人称过滤、蓝图、润色）使用的规范与经验",
        "sections": SECTION_TRIO,
        "keywords": ("不得编造", "第一人称", "原文"),
        "slots": ("{{SOURCE_STATS}}", "{{TYPES}}", "{{CHAPTERS}}", "{{CANDIDATES}}",
                  "{{content_norms}}"),
    },
    "maintain": {
        "file": "maintain_system.md", "label": "维护重建",
        "desc": "增量维护与全量重建使用的规范与经验（与入库整理共享内容规范）",
        "sections": SECTION_TRIO,
        "keywords": ("不得编造", "第一人称", "原文"),
        "slots": ("{{SOURCE_STATS}}", "{{TYPES}}", "{{CHAPTERS}}", "{{CANDIDATES}}",
                  "{{content_norms}}"),
    },
    "norms": {
        "file": "content_norms.md", "label": "共享内容规范",
        "desc": "两套提示词共享的内容要求（第一人称过滤、不得新增事实、剥结构记号等）",
        "sections": (),
        "keywords": ("第一人称", "不新增", "女方", "元话语"),
        "slots": (),
    },
}
SOURCE_LABELS = {"default": "默认模板", "seed": "默认模板（首次播种）",
                 "panel": "面板保存", "file": "磁盘文件",
                 "default-updated": "插件默认已更新（接管未编辑副本）"}


def names() -> tuple:
    return tuple(PROMPTS)


def spec(name: str) -> dict:
    item = PROMPTS.get(str(name or ""))
    if item is None:
        raise KeyError("未知提示词：%s（可选 %s）" % (name, "、".join(PROMPTS)))
    return dict(item, name=str(name))


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def default_path(name: str) -> Path:
    return Path(__file__).resolve().parent.parent / PROMPT_SUBDIR / spec(name)["file"]


def prompt_path(name: str, base_dir) -> Path:
    return Path(base_dir) / PROMPT_SUBDIR / spec(name)["file"]


def default_text(name: str) -> str:
    return _read(default_path(name))


def iso_now() -> str:
    """本地时间 ISO8601（秒级，带 +08:00 形式的时区）。"""
    raw = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    return raw[:-2] + ":" + raw[-2:] if len(raw) == 15 else raw


def _to_epoch(value: str):
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def _normalized(text: str) -> str:
    """去掉时间戳行与首尾空行后的正文：只改时间戳不改变 sha256。"""
    raw = [line.rstrip() for line in str(text or "").splitlines()
           if not HEADER_RE.search(line)]
    lines = []
    for line in raw:
        if not line.strip() and lines and not lines[-1].strip():
            continue
        lines.append(line)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def digest(text: str) -> str:
    return hashlib.sha256(_normalized(text).encode("utf-8")).hexdigest()[:16]


def header_stamp(text: str) -> str:
    found = HEADER_RE.search(str(text or ""))
    return found.group(1) if found else ""


def with_header(text: str, stamp: str) -> str:
    """写入/替换文件头时间戳；已有 header 原位替换，否则插在一级标题之后。"""
    body = str(text if text is not None else "")
    line = "<!-- updated_at: %s -->" % stamp
    if HEADER_RE.search(body):
        return HEADER_RE.sub(line, body, count=1)
    lines = body.splitlines()
    if lines and lines[0].startswith("# "):
        return "\n".join([lines[0], "", line] + lines[1:])
    return line + "\n\n" + body


def _kv_get(store, key, default=None):
    try:
        value = store.get_kv(key) if store is not None else None
    except Exception:  # noqa: BLE001 - kv 不可用不阻塞提示词读取
        value = None
    return default if value is None else value


def _kv_set(store, key, value) -> None:
    try:
        if store is not None:
            store.set_kv(key, value)
    except Exception:  # noqa: BLE001 - kv 写失败不阻塞磁盘真源
        pass


def meta_key(name: str) -> str:
    return META_PREFIX + str(name)


def baseline_digest(store, name: str) -> str:
    value = _kv_get(store, BASELINE_PREFIX + str(name), {})
    if isinstance(value, dict) and value.get("sha256"):
        return str(value["sha256"])
    return digest(default_text(name))


def disk_state(name: str, base_dir) -> dict:
    path = prompt_path(name, base_dir)
    text = _read(path)
    stamp = header_stamp(text)
    if not stamp:
        try:
            stamp = iso_now() if path.is_file() else ""
            if stamp:
                stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%dT%H:%M:%S%z")
                stamp = stamp[:-2] + ":" + stamp[-2:]
        except OSError:
            stamp = ""
    return {"path": str(path), "exists": path.is_file(), "text": text,
            "sha256": digest(text), "updated_at": stamp}


def section_sizes(text: str) -> dict:
    sizes, current = {}, "(前言)"
    for line in str(text or "").splitlines():
        if line.startswith("## "):
            current = line.strip()
        sizes[current] = sizes.get(current, 0) + len(line) + 1
    return sizes


def missing_sections(name: str, text: str) -> list:
    body = str(text or "")
    return [item for item in spec(name)["sections"] if item not in body]


def missing_keywords(name: str, text: str) -> list:
    body = str(text or "")
    return [word for word in spec(name)["keywords"] if word not in body]


def warnings(name: str, text: str) -> list:
    out = ["缺少必需章节：%s" % item for item in missing_sections(name, text)]
    out += ["缺少关键约束词：%s" % item for item in missing_keywords(name, text)]
    out += ["缺少槽位：%s（程序将无法填入该项）" % slot for slot in spec(name)["slots"]
            if slot not in str(text or "")]
    return out


def _norms_text(store, base_dir) -> str:
    info = effective(store, "norms", base_dir, attach_norms=False)
    return info["text"]


def effective(store, name: str, base_dir, baseline=None, attach_norms: bool = True) -> dict:
    """解析当前生效版本并双向同步（磁盘新→以磁盘为准；插件新→写回磁盘）。"""
    item = spec(name)
    disk = disk_state(name, base_dir)
    meta = _kv_get(store, meta_key(name), {})
    meta = meta if isinstance(meta, dict) else {}
    meta_sha = str(meta.get("sha256") or "")
    meta_at = str(meta.get("updated_at") or "")
    meta_text = str(meta.get("text") or "")
    source, changed = "default", "default"
    drift = bool(meta_sha and disk["sha256"] and meta_sha != disk["sha256"])
    text = disk["text"]
    updated_at = disk["updated_at"]
    if not disk["exists"] or not text.strip():
        text, source, changed = default_text(name), "default", "default"
        updated_at = ""

    if text.strip() and not disk["exists"]:
        pass
    elif not meta_sha:
        source, changed = "file", "disk-won"
        _kv_set(store, meta_key(name), {"sha256": disk["sha256"],
                                        "updated_at": disk["updated_at"],
                                        "source": "file", "text": disk["text"]})
    else:
        disk_epoch = _to_epoch(disk["updated_at"])
        meta_epoch = _to_epoch(meta_at)
        newer = "disk" if (disk_epoch or 0) > (meta_epoch or 0) else (
            "plugin" if (meta_epoch or 0) > (disk_epoch or 0) else "same")
        if newer == "disk" or (newer == "same" and disk["sha256"] != meta_sha):
            source, changed = "file", "disk-won"
            _kv_set(store, meta_key(name), {"sha256": disk["sha256"],
                                            "updated_at": disk["updated_at"],
                                            "source": "file", "text": disk["text"]})
        elif newer == "plugin" and meta_text.strip():
            _write(prompt_path(name, base_dir), meta_text)
            text, updated_at = meta_text, meta_at
            source, changed = (meta.get("source") or "panel"), "plugin-won"
        else:
            base = meta.get("source") or "file"
            source = "file" if base in ("seed", "file") else base
            changed = "noop"
            text, updated_at = disk["text"], disk["updated_at"]
    baseline_sha = baseline if baseline is not None else baseline_digest(store, name)
    default_body = default_text(name)
    if digest(text) == baseline_sha and digest(default_body) != digest(text):
        # 用户从未编辑过（正文仍等于播种基线）而插件默认模板已更新 → 取最新的插件默认
        stamp = iso_now()
        text = with_header(default_body, stamp)
        _write(prompt_path(name, base_dir), text)
        _kv_set(store, meta_key(name), {"sha256": digest(text), "updated_at": stamp,
                                        "source": "default", "text": text})
        updated_at, source, changed = stamp, "default", "default-won"
    info = {"name": name, "label": item["label"], "desc": item["desc"],
            "text": text, "path": disk["path"], "source": source,
            "source_label": SOURCE_LABELS.get(source, source),
            "sha256": digest(text), "updated_at": updated_at,
            "updated_at_local": _local(updated_at), "bytes": len(text.encode("utf-8")),
            "changed": changed, "drift": drift, "exists": disk["exists"],
            "edited": digest(text) != baseline_sha,
            "default_changed": digest(text) != digest(default_body),
            "sections": section_sizes(text), "missing_sections": missing_sections(name, text),
            "warnings": warnings(name, text),
            "available": bool(text.strip()), "default_path": str(default_path(name))}
    if attach_norms and name != "norms":
        norms = _norms_text(store, base_dir)
        info["norms"] = norms
        info["norms_sha256"] = digest(norms)
        info["norms_source"] = effective(store, "norms", base_dir,
                                         attach_norms=False)["source"]
    return info


def _local(value: str) -> str:
    epoch = _to_epoch(value)
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch)) if epoch else ""


def load(store, name: str, base_dir, baseline=None) -> dict:
    return effective(store, name, base_dir, baseline=baseline)


def seed(store, name: str, base_dir) -> dict:
    """首次运行写入默认模板（带时间戳），之后永不覆盖用户副本。"""
    path = prompt_path(name, base_dir)
    item = spec(name)
    seeded = False
    body = default_text(name)
    if not path.is_file() and body.strip():
        stamp = iso_now()
        text = with_header(body, stamp)
        _write(path, text)
        _kv_set(store, meta_key(name), {"sha256": digest(text), "updated_at": stamp,
                                        "source": "seed", "text": text})
        _kv_set(store, BASELINE_PREFIX + name, {"sha256": digest(text), "at": stamp})
        _kv_set(store, SEED_PREFIX + name, True)
        seeded = True
    return {"name": name, "path": str(path), "seeded": seeded, "file": item["file"]}


def seed_all(store, base_dir) -> dict:
    return {"items": [seed(store, name, base_dir) for name in names()]}


def save(store, name: str, base_dir, text: str, base_updated_at: str = "") -> dict:
    """面板保存（唯一写入口）：带 base_updated_at 时做乐观锁，冲突不覆盖。"""
    body = str(text if text is not None else "")
    current = effective(store, name, base_dir)
    base = str(base_updated_at or "")
    if base and current.get("updated_at") and base != current["updated_at"]:
        return {"conflict": True, "name": name, "base_updated_at": base,
                "current_updated_at": current["updated_at"],
                "current_sha256": current["sha256"], "source": current["source"],
                "message": "提示词文件已被更新（磁盘 %s / 你基于 %s，当前 sha256=%s），"
                           "请先重新加载或确认覆盖" % (
                               current["updated_at"], base, current["sha256"])}
    stamp = iso_now()
    stamped = with_header(body, stamp)
    _write(prompt_path(name, base_dir), stamped)
    _kv_set(store, meta_key(name), {"sha256": digest(stamped), "updated_at": stamp,
                                    "source": "panel", "text": stamped})
    info = effective(store, name, base_dir)
    info.update(saved=True, warning_count=len(info.get("warnings") or []))
    return info


def reset(store, name: str, base_dir) -> dict:
    stamp = iso_now()
    body = with_header(default_text(name), stamp)
    _write(prompt_path(name, base_dir), body)
    _kv_set(store, meta_key(name), {"sha256": digest(body), "updated_at": stamp,
                                    "source": "default", "text": body})
    info = effective(store, name, base_dir)
    info.update(restored=True)
    return info


def render(text: str, slots=None, norms: str = "") -> str:
    """把程序侧数据填进槽位；{{content_norms}} 注入共享内容规范。"""
    out = str(text or "")
    for key, value in dict(slots or {}).items():
        out = out.replace("{{%s}}" % key, str(value or ""))
        out = out.replace("{{%s}}" % str(key).upper(), str(value or ""))
    if norms:
        out = out.replace("{{content_norms}}", str(norms))
        out = out.replace("{{CONTENT_NORMS}}", str(norms))
    return out


from .prompt_candidates import (adopt_candidate, drop_candidate,  # noqa: E402,F401
                                list_candidates, record_candidates)
