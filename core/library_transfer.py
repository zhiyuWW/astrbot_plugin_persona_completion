# -*- coding: utf-8 -*-
"""库导出/导入（分享库）：业务数据 JSON 包 + sha256 校验 + 只读试运行 + 快照后落库。

只导出 types/chapters/entries 三层业务字段（触发词一并带走），不导出本机路径、配置、
凭据、UMO 或 turn_logs。判重靠业务自然键：type 按 type_id；chapter 按 (type_id, 标题)；
entry 按 (目标章节, content_hash)。导入绝不覆盖既有记录：冲突只报告、不写入。
"""
from __future__ import annotations

import hashlib
import json

from . import constants as C
from .models import Entry, chapter_slug, content_hash, make_entry_id, now_iso

FORMAT = "persona-completion-library"
FORMAT_VERSION = 1
BACKUP_REASON = "before_library_import"
MAX_TYPES, MAX_CHAPTERS, MAX_ENTRIES, MAX_TEXT = 200, 2000, 5000, 20000
COUNT_KEYS = ("types", "chapters", "entries")
_KIND = {"type": "types", "chapter": "chapters", "entry": "entries"}
_PLAN_ACTIONS = ("new", "duplicate", "conflict")


class BundleError(ValueError):
    """分享包校验/导入失败；消息直接展示给用户（status_code 供面板转 HTTP 码）。"""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = int(status_code)


def _digest(payload) -> str:
    """payload 规范化 JSON（键排序、紧凑分隔符）的 sha256。"""
    raw = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _triggers(store) -> dict:
    try:
        return store.trigger_maps() or {}
    except Exception:  # noqa: BLE001 - 老库缺 triggers 列时按空处理
        return {}


def _triggers_of(maps, layer, row_id) -> list:
    return [str(item) for item in ((maps.get(layer) or {}).get(str(row_id)) or [])]


def export_bundle(store) -> dict:
    """把当前注入库导出成可分享的 JSON 包（只读，不写库、不带本机信息）。"""
    maps = _triggers(store)
    types = []
    for row in store.list_types() or []:
        types.append({"type_id": str(row.type_id), "name": str(row.name or ""),
                      "description": str(row.description or ""), "order": int(row.order or 0),
                      "enabled": bool(row.enabled),
                      "triggers": _triggers_of(maps, "types", row.type_id)})
    chapters = []
    for row in store.list_chapters() or []:
        chapters.append({"chapter_id": str(row.chapter_id), "type_id": str(row.type_id),
                         "title": str(row.title or ""), "summary": str(row.summary or ""),
                         "order": int(row.order or 0),
                         "triggers": _triggers_of(maps, "chapters", row.chapter_id)})
    entries = []
    for row in store.list_entries(status="active") or []:
        if str(getattr(row, "role", "body") or "body") != "body":
            continue
        text = str(row.text or "")
        entries.append({"type_id": str(row.type_id), "chapter_id": str(row.chapter_id),
                        "title": str(row.title or ""), "text": text,
                        "summary": str(row.summary or ""),
                        "tags": [str(tag) for tag in (row.tags or [])],
                        "content_hash": str(row.content_hash or content_hash(text)),
                        "triggers": _triggers_of(maps, "entries", row.entry_id)})
    payload = {"types": types, "chapters": chapters, "entries": entries}
    counts = {key: len(payload[key]) for key in COUNT_KEYS}
    return {"format": FORMAT, "format_version": FORMAT_VERSION,
            "plugin_version": str(C.PLUGIN_VERSION), "exported_at": now_iso(),
            "counts": counts, "sha256": _digest(payload), "payload": payload}


def bundle_summary(bundle) -> dict:
    """面板展示用摘要（不含 payload 正文）。"""
    data = bundle if isinstance(bundle, dict) else {}
    return {key: data.get(key) for key in
            ("format", "format_version", "plugin_version", "exported_at", "counts", "sha256")}


def _require(cond, message):
    if not cond:
        raise BundleError(message)


def _text(item, key, label, allow_empty=False):
    value = item.get(key) if isinstance(item, dict) else None
    _require(isinstance(value, str), "%s.%s 必须是字符串" % (label, key))
    _require(allow_empty or value.strip() != "", "%s.%s 不能为空" % (label, key))
    return value


def _int(item, key, label, default=0):
    value = item.get(key, default) if isinstance(item, dict) else default
    _require(isinstance(value, int) and not isinstance(value, bool),
             "%s.%s 必须是整数" % (label, key))
    return value


def _tags(item, key, label):
    value = item.get(key, []) if isinstance(item, dict) else []
    _require(isinstance(value, list), "%s.%s 必须是字符串列表" % (label, key))
    _require(all(isinstance(tag, str) for tag in value), "%s.%s 必须是字符串列表" % (label, key))
    return [str(tag) for tag in value]


def _parse(obj):
    if isinstance(obj, (bytes, bytearray)):
        obj = obj.decode("utf-8", "replace")
    if isinstance(obj, str):
        raw = obj.lstrip("\ufeff").strip()
        _require(bool(raw), "分享包为空：请选择导出的 library-*.json 文件")
        try:
            obj = json.loads(raw)
        except ValueError as exc:
            raise BundleError("分享包不是合法 JSON：%s" % str(exc).splitlines()[0][:160]) from exc
    _require(isinstance(obj, dict), "分享包顶层必须是 JSON 对象")
    return obj


def validate_bundle(obj) -> dict:
    """校验分享包结构、必填键与 sha256；返回规范化后的包（不写库）。"""
    obj = _parse(obj)
    _require(obj.get("format") == FORMAT,
             "不是本插件的分享包：format=%r（应为 %r）" % (obj.get("format"), FORMAT))
    _require(obj.get("format_version") == FORMAT_VERSION,
             "分享包版本不支持：format_version=%r（当前支持 %d）"
             % (obj.get("format_version"), FORMAT_VERSION))
    for key in ("plugin_version", "exported_at", "counts", "sha256", "payload"):
        _require(key in obj, "分享包缺少必填键：%s" % key)
    payload = obj["payload"]
    _require(isinstance(payload, dict), "payload 必须是 JSON 对象")
    for key in COUNT_KEYS:
        _require(isinstance(payload.get(key), list), "payload.%s 必须是列表" % key)
    counts = obj["counts"]
    _require(isinstance(counts, dict), "counts 必须是 JSON 对象")
    for key in COUNT_KEYS:
        _require(isinstance(counts.get(key), int) and not isinstance(counts.get(key), bool),
                 "counts.%s 必须是整数" % key)
        _require(counts[key] == len(payload[key]),
                 "counts 与 payload 不符：counts.%s=%s，payload 中 %d 条"
                 % (key, counts[key], len(payload[key])))
    _require(counts["types"] <= MAX_TYPES, "分享包类型过多（上限 %d）" % MAX_TYPES)
    _require(counts["chapters"] <= MAX_CHAPTERS, "分享包章节过多（上限 %d）" % MAX_CHAPTERS)
    _require(counts["entries"] <= MAX_ENTRIES, "分享包条目过多（上限 %d）" % MAX_ENTRIES)
    expected = _digest(payload)
    given = str(obj.get("sha256") or "").strip()
    _require(given == expected,
             "sha256 校验失败：包内 %s，按 payload 重算 %s（payload 被修改或导出时损坏）"
             % (given or "（空）", expected))
    _validate_items(payload)
    return obj


def _validate_items(payload) -> None:
    type_ids = set()
    for index, item in enumerate(payload["types"]):
        label = "payload.types[%d]" % index
        _require(isinstance(item, dict), label + " 必须是对象")
        type_id = _text(item, "type_id", label)
        _require(type_id not in type_ids, "类型 ID 重复：%s" % type_id)
        type_ids.add(type_id)
        _text(item, "name", label)
        _text(item, "description", label, allow_empty=True)
        _int(item, "order", label)
        _tags(item, "triggers", label)
    chapter_ids, chapter_titles = set(), {}
    for index, item in enumerate(payload["chapters"]):
        label = "payload.chapters[%d]" % index
        _require(isinstance(item, dict), label + " 必须是对象")
        chapter_id = _text(item, "chapter_id", label)
        type_id = _text(item, "type_id", label)
        title = _text(item, "title", label)
        _require(chapter_id not in chapter_ids, "章节 ID 重复：%s" % chapter_id)
        _require(type_id in type_ids, "章节 %s 引用了未导出的类型：%s" % (chapter_id, type_id))
        chapter_ids.add(chapter_id)
        chapter_titles[chapter_id] = (type_id, title)
        _text(item, "summary", label, allow_empty=True)
        _int(item, "order", label)
        _tags(item, "triggers", label)
    for index, item in enumerate(payload["entries"]):
        label = "payload.entries[%d]" % index
        _require(isinstance(item, dict), label + " 必须是对象")
        type_id = _text(item, "type_id", label)
        chapter_id = _text(item, "chapter_id", label)
        text = _text(item, "text", label)
        _require(len(text) <= MAX_TEXT, "%s.text 超过 %d 字上限" % (label, MAX_TEXT))
        _require(chapter_id in chapter_ids, "%s 引用了未导出的章节：%s" % (label, chapter_id))
        _require(chapter_titles[chapter_id][0] == type_id,
                 "%s 的 type_id 与所属章节不一致：%s vs %s"
                 % (label, type_id, chapter_titles[chapter_id][0]))
        _text(item, "title", label)
        _text(item, "summary", label, allow_empty=True)
        _tags(item, "tags", label)
        _tags(item, "triggers", label)
        given = item.get("content_hash")
        if given is not None:
            _require(isinstance(given, str), label + ".content_hash 必须是字符串")
            _require(given == content_hash(text),
                     "%s.content_hash 与正文不一致（正文被修改或损坏）" % label)


def _entry_key(chapter_id, text) -> str:
    return "%s|%s" % (chapter_id, content_hash(text))


def plan_import(store, bundle) -> dict:
    """只读试运行：按自然键把分享包分成 new / duplicate / conflict，不写库。"""
    payload = validate_bundle(bundle)["payload"]
    types_by_id = {str(t["type_id"]): t for t in payload["types"]}
    chapters_by_id = {str(c["chapter_id"]): c for c in payload["chapters"]}
    existing_types = {str(row.type_id): row for row in store.list_types() or []}
    existing_chapters = store.list_chapters() or []
    chapter_by_id = {str(row.chapter_id): row for row in existing_chapters}
    chapter_by_title = {(str(row.type_id), str(row.title or "")): row for row in existing_chapters}
    plan = {action: [] for action in _PLAN_ACTIONS}
    target_chapter, chapter_conflict = {}, set()
    for type_id, item in types_by_id.items():
        old = existing_types.get(type_id)
        if old is None:
            plan["new"].append({"kind": "type", "key": type_id, "type_id": type_id,
                                "name": item["name"], "data": dict(item)})
            continue
        same_name = str(old.name or "") == str(item["name"] or "")
        reason = "类型已存在" if same_name else "类型 ID 已存在但名称不同（%s → %s）" % (
            item["name"], str(old.name or ""))
        plan["duplicate" if same_name else "conflict"].append(
            {"kind": "type", "key": type_id, "type_id": type_id,
             "name": item["name"], "reason": reason})
    for chapter_id, item in chapters_by_id.items():
        old = chapter_by_id.get(chapter_id)
        if old is not None:
            if str(old.type_id) == item["type_id"] and str(old.title or "") == item["title"]:
                target_chapter[chapter_id] = chapter_id
                plan["duplicate"].append({"kind": "chapter", "key": chapter_id,
                                          "chapter_id": chapter_id, "type_id": item["type_id"],
                                          "title": item["title"], "reason": "章节已存在"})
            else:
                chapter_conflict.add(chapter_id)
                plan["conflict"].append({"kind": "chapter", "key": chapter_id,
                                         "chapter_id": chapter_id, "type_id": item["type_id"],
                                         "title": item["title"],
                                         "reason": "章节 ID 已存在但标题/类型不同"})
            continue
        same = chapter_by_title.get((item["type_id"], item["title"]))
        if same is not None:
            target_chapter[chapter_id] = str(same.chapter_id)
            plan["duplicate"].append({"kind": "chapter", "key": chapter_id,
                                      "chapter_id": str(same.chapter_id),
                                      "type_id": item["type_id"], "title": item["title"],
                                      "reason": "同类型下已有同名章节"})
            continue
        target_chapter[chapter_id] = chapter_id
        plan["new"].append({"kind": "chapter", "key": chapter_id, "chapter_id": chapter_id,
                            "type_id": item["type_id"], "title": item["title"],
                            "data": dict(item)})
    seen = set()
    for index, item in enumerate(payload["entries"]):
        key = _entry_key(item["chapter_id"], item["text"])
        base = {"kind": "entry", "key": key, "chapter_id": target_chapter.get(item["chapter_id"], ""),
                "type_id": item["type_id"], "title": item["title"], "index": index}
        if item["chapter_id"] in chapter_conflict:
            plan["conflict"].append(dict(base, reason="所属章节存在冲突，条目未写入"))
            continue
        if key in seen:
            plan["duplicate"].append(dict(base, reason="包内重复条目"))
            continue
        seen.add(key)
        rows = store.list_entries(chapter_id=base["chapter_id"], status=None) if base["chapter_id"] else []
        hashes = {str(row.content_hash or content_hash(str(row.text or ""))): row for row in rows}
        old = hashes.get(content_hash(item["text"]))
        if old is not None:
            plan["duplicate"].append(dict(base, reason="同章节已有相同内容的条目"))
            continue
        same_title = [row for row in rows if str(row.title or "") == item["title"]]
        if same_title:
            plan["conflict"].append(dict(base, reason="同章节已有同名但内容不同的条目"))
            continue
        plan["new"].append(dict(base, reason="", data=dict(item)))
    counts = {action: {kind: sum(1 for row in plan[action]
                                  if _KIND.get(row["kind"]) == kind)
                       for kind in COUNT_KEYS} for action in _PLAN_ACTIONS}
    for action in _PLAN_ACTIONS:
        counts[action]["total"] = len(plan[action])
    plan["counts"] = counts
    return plan


def plan_fingerprint(plan) -> str:
    """计划指纹：动作 + 层级 + 自然键 + 原因，顺序无关；用于防止预览与落库之间库变了。"""
    rows = sorted([str(row["action"]), str(row.get("kind") or ""),
                   str(row.get("key") or ""), str(row.get("reason") or "")]
                  for row in _plan_rows(plan))
    raw = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _plan_rows(plan):
    for action in _PLAN_ACTIONS:
        for row in plan.get(action) or []:
            yield dict(row, action=action)


def plan_view(plan, limit=200) -> dict:
    """面板展示用计划视图（列表截断，计数完整）。"""
    out = {}
    for action in _PLAN_ACTIONS:
        rows = [dict({key: row.get(key) for key in
                      ("kind", "key", "type_id", "chapter_id", "title", "name", "reason")},
                     action=action) for row in (plan.get(action) or [])]
        out[action] = rows[:limit]
        out[action + "_truncated"] = len(rows) > limit
    out["counts"] = plan.get("counts") or {}
    return out


def _alloc_entry_id(store, type_id, chapter_id, used) -> str:
    slug = chapter_slug(chapter_id, type_id)
    seq = 1
    while seq < 100000:
        candidate = make_entry_id(type_id, slug, seq)
        if candidate not in used and store.get_entry(candidate) is None:
            used.add(candidate)
            return candidate
        seq += 1
    raise BundleError("无法为章节 %s 分配新的 entry_id" % chapter_id, 500)


def apply_import(plugin, store, bundle, plan=None, expected_plan_sha256="") -> dict:
    """试运行通过后落库：先做快照，再只写 new 部分；duplicate 跳过、conflict 不覆盖。"""
    from . import backup as B

    fresh = plan_import(store, bundle)  # 内部已完成 validate_bundle
    fingerprint = plan_fingerprint(fresh)
    expected = str(expected_plan_sha256 or "").strip()
    if expected and expected != fingerprint:
        raise BundleError("库数据在试运行之后已变化（计划指纹不一致），请重新试运行", 409)
    if plan is not None and plan_fingerprint(plan) != fingerprint:
        raise BundleError("传入的试运行计划与当前库不一致，请重新试运行", 409)
    written = {kind: 0 for kind in COUNT_KEYS}
    result = {"written": written, "plan_sha256": fingerprint,
              "skipped": {action: int((fresh["counts"].get(action) or {}).get("total") or 0)
                          for action in ("duplicate", "conflict")},
              "conflicts": plan_view(fresh)["conflict"],
              "backup": {"status": "skipped", "id": "", "file": "",
                         "message": "没有需要写入的新内容，未创建快照"}}
    if not fresh["new"]:
        return result
    snapshot = B.safe_create(BACKUP_REASON, label="导入分享库前快照",
                             store=store, config=getattr(plugin, "config", None))
    if not snapshot.get("ok"):
        raise BundleError("落库前快照失败，已取消导入：%s"
                          % str(snapshot.get("message") or "未知原因"), 500)
    result["backup"] = {"status": str(snapshot.get("status") or ""),
                        "id": str(snapshot.get("id") or ""),
                        "file": str(snapshot.get("file") or ""),
                        "message": str(snapshot.get("message") or "")}
    used = set()
    with store.transaction():
        for item in fresh["new"]:
            data = item["data"]
            if item["kind"] == "type":
                store.ensure_type(item["type_id"], data["name"], data["description"],
                                  data["order"])
                if data.get("triggers"):
                    store.set_triggers("types", item["type_id"], data["triggers"])
                written["types"] += 1
            elif item["kind"] == "chapter":
                store.create_chapter(item["type_id"], data["title"], data["summary"],
                                     data["order"], chapter_id=item["chapter_id"])
                if data.get("triggers"):
                    store.set_triggers("chapters", item["chapter_id"], data["triggers"])
                written["chapters"] += 1
            else:
                entry_id = _alloc_entry_id(store, item["type_id"], item["chapter_id"], used)
                text = data["text"]
                now = now_iso()
                store.create_entry(Entry(
                    entry_id=entry_id, type_id=item["type_id"], chapter_id=item["chapter_id"],
                    title=data["title"], text=text, summary=data.get("summary") or "",
                    tags=list(data.get("tags") or []), role="body", status="active",
                    source_file="library-import", content_hash=content_hash(text),
                    created_at=now, updated_at=now))
                if data.get("triggers"):
                    store.set_triggers("entries", entry_id, data["triggers"])
                written["entries"] += 1
    return result
