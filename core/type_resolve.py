# -*- coding: utf-8 -*-
"""导入期种类推导与统一素材读取（机械 scan 与全量/语义重建共用一套口径）。

规则（SPEC §5，用户口径 v26）：
- **散文件非法**：白名单根目录下的散文件一律不导入（无论是否指定导入类型），计入
  skipped_root_files；种类名 = 文件相对白名单根的首个目录分量。
- default_type 为空（不指定）：子文件夹内文件按首层目录名定种类（同名复用/缺失新建）；
  非空（指定）：整批子文件夹内文件归该种类（名称精确匹配复用，旧 type_id 兼容）。
- 登记表（core/import_registry.import_sources）按 realpath + sha256 判定：
  同路径同内容 skipped_unchanged（不重解析、不落库）；同路径内容变 modified（旧条目在采纳时删）；
  不同路径同内容 skipped_duplicate（记 same_as，只入一份）；磁盘已无但台账有 missing。
- 新建种类：enabled=1、description 空、零授权（fail-closed）；dry_run 只登记计划不落库。
"""
from __future__ import annotations

import hashlib
import os
import re

from . import import_registry

_ID_BODY_MAX = 40


def name_for_file(rel) -> str:
    """文件相对白名单根的路径 -> 种类名（首个目录分量）；散文件返回空串（调用方跳过）。"""
    parts = [part for part in str(rel or "").replace("\\", "/").split("/")
             if part not in ("", ".")]
    return parts[0].strip() if len(parts) >= 2 else ""


def type_id_for(name) -> str:
    """名称 -> 稳定 type_id：可读 ASCII 主体 + 名称摘要；同名称永远同 id，大小写不同即不同 id。"""
    text = str(name or "").strip()
    body = re.sub(r"[^0-9a-z]+", "-", text.lower()).strip("-")[:_ID_BODY_MAX]
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    return "t-%s-%s" % (body, digest) if body else "t-" + digest


class TypeRegistry:
    """导入期种类注册表：名称 -> type_id；未命名的种类按需新建（dry_run 只预览不写）。"""

    def __init__(self, store=None, default_type="", dry_run: bool = False):
        self.store = store
        self._raw_default = str(default_type or "").strip()
        self.dry_run = bool(dry_run)
        self._by_name, self._names_by_id = {}, {}
        self.created, self.resolved = [], {}
        if store is not None:
            self._load()

    def _load(self) -> None:
        for item in self.store.list_types() or []:
            name = str(getattr(item, "name", "") or "")
            type_id = str(getattr(item, "type_id", "") or "")
            if name and type_id and name not in self._by_name:
                self._by_name[name] = type_id
                self._names_by_id[type_id] = name

    def forced_type_id(self) -> str:
        """指定种类（default_type 非空）的 type_id；未指定返回空串，表示按目录名分流。"""
        raw = self._raw_default
        if not raw:
            return ""
        if raw in self._by_name:
            self.resolved[raw] = self._by_name[raw]
            return self._by_name[raw]
        if raw in self._names_by_id:
            self.resolved[self._names_by_id[raw]] = raw
            return raw
        return self.resolve(raw)

    def name_of(self, type_id) -> str:
        return self._names_by_id.get(str(type_id or ""), "")

    def resolve(self, name) -> str:
        """种类名 -> type_id：已有种类精确复用，未命中则按名称新建（dry_run 只登记计划）。"""
        text = str(name or "").strip()
        if not text:
            return ""
        hit = self._by_name.get(text)
        if hit:
            self.resolved[text] = hit
            return hit
        type_id = self._unique(type_id_for(text), text)
        self.resolved[text] = type_id
        self._by_name[text] = type_id
        self._names_by_id[type_id] = text
        self.created.append(text)
        if not self.dry_run and self.store is not None:
            self.store.ensure_type(type_id, text, "", order=self._next_order())
        return type_id

    def ensure(self, type_id) -> None:
        """落库前确保 type_id 存在（只补建，不改已有种类的名称/排序）。"""
        if self.dry_run or self.store is None or not type_id:
            return
        if self.store.get_type(type_id) is not None:
            return
        name = self._names_by_id.get(str(type_id)) or str(type_id)
        self.store.ensure_type(str(type_id), name, "", order=self._next_order())

    def _unique(self, base: str, name: str) -> str:
        """同一 type_id 被其它名称占用时按序号避让；同名仍稳定复现。"""
        if self.store is None:
            return base
        candidate, seq = base, 2
        while seq <= 99:
            row = self.store.get_type(candidate)
            if row is None or str(getattr(row, "name", "")) == name:
                return candidate
            candidate = "%s-%d" % (base, seq)
            seq += 1
        return base

    def _next_order(self) -> int:
        values = [int(getattr(row, "order", 0) or 0) for row in (self.store.list_types() or [])]
        return (max(values) if values else 0) + 10


def walk_files(dirs) -> list:
    """递归扫描素材目录：按 realpath 跨 root 去重，返回 (rel, full, root)，rel 相对首个命中的 root。"""
    files, seen = [], set()
    for root_dir in dirs or []:
        if not root_dir or not os.path.isdir(root_dir):
            continue
        for base, subdirs, names in os.walk(root_dir):
            subdirs[:] = sorted(d for d in subdirs if not d.startswith("."))
            for name in sorted(names):
                if name.startswith(".") or not name.lower().endswith((".md", ".txt")):
                    continue
                full = os.path.join(base, name)
                key = os.path.realpath(full)
                if key in seen:
                    continue
                seen.add(key)
                files.append((os.path.relpath(full, root_dir), full, root_dir))
    return files


def _roots_of(dirs) -> list:
    out = []
    for item in dirs or []:
        try:
            real = os.path.realpath(os.path.expanduser(str(item)))
        except (OSError, ValueError):
            continue
        if real and os.path.isdir(real) and real not in out:
            out.append(real)
    return out


def _under(real: str, roots) -> bool:
    return any(real == root or real.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


def _material(rel, real, sha, size, chars, type_id, type_name, status, same_as="",
              old_sha256="") -> dict:
    return {"rel": rel, "realpath": real, "sha256": sha, "size": int(size or 0),
            "chars": int(chars or 0), "type_id": type_id, "type_name": type_name,
            "status": status, "same_as": same_as, "old_sha256": old_sha256}


def read_materials(dirs, default_type: str = "", store=None, dry_run: bool = False,
                   batch_id: str = "") -> tuple:
    """统一素材读取（机械 scan 与全量/语义重建共用）。

    返回 (items, diag, registry)：items 为 (rel, 正文, type_id, 素材元数据) 四元组，只含
    imported / modified 两类（需要解析落库的）；diag 带 skipped_root_files /
    skipped_duplicate_content / materials / sources；sources 是本次素材计划（含旧 sha），
    由调用方在采纳/落库时交给 core/import_registry 做删旧与写台账。
    """
    walked = walk_files(dirs)
    registry = TypeRegistry(store, default_type, dry_run=dry_run)
    forced = registry.forced_type_id()
    known = import_registry.rows_by_realpath(store) if store is not None else {}
    known_sha = import_registry.rows_by_sha(store) if store is not None else {}
    roots = _roots_of(dirs)
    seen, items, materials, root_files, dupes, errors = {}, [], [], [], [], []
    for rel, full, root in walked:
        name = name_for_file(rel)
        real = os.path.realpath(full)
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            size = os.path.getsize(full)
        except OSError as exc:
            errors.append("%s: 读取失败 %s" % (rel, exc))
            materials.append(_material(rel, real, "", 0, 0, "", "", "failed"))
            continue
        sha = import_registry.sha256_text(text)
        row = known.get(real)
        old_sha = str(row.get("sha256") or "") if row else ""
        status, same_as = "imported", ""
        if not name:  # 散文件非法：无论是否指定导入类型都不导入
            status = "skipped_root_files"
            root_files.append(rel)
        elif row and old_sha == sha:
            status = "skipped_unchanged"
        elif row and old_sha != sha:
            status = "modified"
        elif sha in seen:
            status, same_as = "skipped_duplicate", seen[sha]
        elif sha in known_sha and str(known_sha[sha].get("realpath") or "") != real:
            status, same_as = "skipped_duplicate", str(known_sha[sha].get("rel") or "")
        type_id = type_name = ""
        if status in ("imported", "modified", "skipped_unchanged"):
            type_id = forced or registry.resolve(name)
            type_name = (registry.name_of(type_id) or (str(default_type) if forced else name))
            if row and str(row.get("type_id") or "") and status in ("skipped_unchanged",):
                type_id = str(row.get("type_id") or type_id)
                type_name = str(row.get("type_name") or type_name)
        meta = _material(rel, real, sha, size, len(text), type_id, type_name, status,
                         same_as, old_sha if status in ("modified", "skipped_duplicate") else "")
        if status in ("imported", "modified"):
            if sha in seen:  # 同批同内容（例如两个文件都被改成了同一份）：只入一份
                status = "skipped_duplicate"
                meta.update(status=status, same_as=seen[sha])
                dupes.append({"file": rel, "same_as": seen[sha]})
            elif sha in known_sha and str(known_sha[sha].get("realpath") or "") != real:
                status = "skipped_duplicate"
                meta.update(status=status, same_as=str(known_sha[sha].get("rel") or ""))
                dupes.append({"file": rel, "same_as": meta["same_as"]})
            else:
                seen[sha] = rel
                items.append((rel, text, type_id, meta))
        elif status == "skipped_duplicate":
            dupes.append({"file": rel, "same_as": same_as})
        materials.append(meta)
    missing = [real for real in known if real not in {os.path.realpath(full) for _r, full, _root in walked}
               and _under(real, roots)]
    sources = {"batch_id": str(batch_id or ""), "roots": roots, "materials": materials,
               "imported": [m for m in materials if m["status"] == "imported"],
               "modified": [m for m in materials if m["status"] == "modified"],
               "duplicates": [m for m in materials if m["status"] == "skipped_duplicate"],
               "unchanged": [m for m in materials if m["status"] == "skipped_unchanged"],
               "root_files": [m["rel"] for m in materials if m["status"] == "skipped_root_files"],
               "missing": missing, "errors": [m for m in materials if m["status"] == "failed"]}
    diag = {"scanned_files": len(walked), "default_type": forced,
            "types_created": list(registry.created), "types_resolved": dict(registry.resolved),
            "skipped_root_files": root_files, "skipped_duplicate_content": dupes,
            "read_errors": errors, "materials": materials, "sources": sources,
            "sources_summary": import_registry.summary_of(sources)}
    return items, diag, registry
