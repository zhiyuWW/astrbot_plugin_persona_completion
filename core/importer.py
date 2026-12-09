# -*- coding: utf-8 -*-
"""素材导入（Importer）：扫描 -> 结构解析（章/节/条目）-> 去重合并 -> 落库 + 报告。

解析内核在 core/importer_parse.py：markdown 标题只作结构元数据，条目正文剥离结构记号；
无损校验用双口径（语义覆盖率 + 抽样逐条对照），任一不满足则该文件写入 errors 并跳过。

落库结构：types -> chapters -> sections -> entries（四层）。重复导入幂等（去重池判定）。
"""
from __future__ import annotations

import hashlib

import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from . import constants as C
from .importer_parse import (PACK_MAX, _bigrams, _jaccard, _new_paragraphs, _norm, _shingles,
                             _slug, parse_document, verify_document, verify_mechanical)
from .importer_verify import clean_source, strip_toc_blocks
from .models import (ROLE_SHELL, Entry, Section, chapter_slug, content_hash, make_entry_id, now_iso)
from . import import_registry
from .store import LibraryStore
from .type_resolve import TypeRegistry, read_materials, walk_files

DUP_JACCARD, MERGE_JACCARD = 0.92, 0.75
REBUILD_DUP_JACCARD = 0.82


@dataclass
class ImportResult:
    """一次扫描的汇总结果（可直接 JSON 序列化给面板）。"""

    scanned_files: int = 0
    parsed_entries: int = 0
    added: int = 0
    merged: int = 0
    skipped_dup: int = 0
    skipped_shell: int = 0
    new_chapters: int = 0
    new_sections: int = 0
    errors: list = field(default_factory=list)
    rebuild_score: float = 0.0
    report: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _to_entry(item, type_id: str, chapter_id: str, section_id: str, rel: str, chap, sec,
              entry_id: str = "") -> Entry:
    """解析产物 -> Entry；entry_id 由 _file_entries 按章内源顺序确定性分配。"""
    return Entry(
        entry_id=entry_id, type_id=type_id, chapter_id=chapter_id, section_id=section_id,
        title=item["title"], text=item["text"], summary=item["summary"], role=item["role"],
        source_file=rel, source_heading="%s > %s > %s" % (chap["title"], sec["title"], item["title"]),
        source_start=item["source_start"], source_end=item["source_end"],
        content_hash=item["content_hash"], created_at=now_iso(), updated_at=now_iso())


def _file_entries(rel: str, text: str, type_hint: str, default_type: str, source_meta=None):
    """单文件 -> (Entry 列表, 覆盖率报告, 章/节结构清单)。

    解析前先做残留结构记号清理（章节引用/【】），再排除文档内部目录/索引块，
    之后才做无损对账；清理改写与目录排除分别写进覆盖率报告，供面板与残差报告分列。
    type_hint 是调用方用 core/type_resolve.TypeRegistry 推导出的 type_id；空值才兜底 default_type。
    """
    type_id = type_hint or default_type or C.TYPE_INTIMATE
    cleaned, rewrites = clean_source(text)
    stripped, toc = strip_toc_blocks(cleaned)
    doc = parse_document(stripped, rel, type_id)
    coverage = verify_document(stripped, doc)
    coverage.update(residue_rewrites=rewrites, residue_rewrite_count=len(rewrites),
                    toc=toc, toc_lines=toc["toc_lines"], toc_chars=toc["toc_chars"],
                    toc_blocks=toc["toc_blocks"])
    chapters, entries = [], []
    for c_order, chap in enumerate(doc["chapters"]):
        # 章 id 用完整路径+序号+标题的短哈希：_slug 会丢中文导致低熵碰撞，这里保证唯一
        chapter_id = "%s-%s" % (type_id, hashlib.sha1(
            ("%s|%d|%s" % (rel, c_order, chap["title"])).encode("utf-8")).hexdigest()[:10])
        sections, seq = [], 0
        for s_order, sec in enumerate(chap["sections"]):
            section_id = "%s-s%02d" % (chapter_id, s_order + 1)
            for item in sec["entries"]:
                seq += 1  # 序号按章内累计，避免同章多节从 1 重排导致 entry_id 冲突
                entry_id = make_entry_id(type_id, chapter_slug(chapter_id, type_id), seq)
                entries.append(_to_entry(item, type_id, chapter_id, section_id, rel, chap, sec,
                                         entry_id=entry_id))
            sections.append({"section_id": section_id, "title": sec["title"],
                             "sort_order": s_order, "entries": len(sec["entries"])})
        chapters.append({"chapter_id": chapter_id, "type_id": type_id,
                         "title": chap["title"], "order": c_order, "sections": sections})
    coverage.update(chapters=len(chapters), sections=sum(len(c["sections"]) for c in chapters),
                    lossless_semantic=coverage["lossless"])
    real = str((source_meta or {}).get("realpath") or "")
    sha = str((source_meta or {}).get("sha256") or "")
    for entry in entries:
        entry.source_realpath, entry.source_sha256 = real, sha
    return entries, coverage, chapters


def _max_seq(entries) -> int:
    top = 0
    for entry in entries:
        tail = entry.entry_id.rsplit("-", 1)[-1]
        if tail.isdigit():
            top = max(top, int(tail))
    return top


# ----------------------------------------------------------------- 去重池
class _Pool:
    """去重候选池：content_hash 表 + 4-gram 倒排索引（候选）+ 字符 bigram（相似度）。"""

    def __init__(self):
        self.items = {}
        self.grams = {}
        self.bigrams = {}
        self.hashes = {}
        self.index = {}

    def add(self, entry: Entry) -> None:
        eid = entry.entry_id
        norm = _norm(entry.text)
        self.items[eid] = entry
        self.grams[eid] = _shingles(norm)
        self.bigrams[eid] = _bigrams(norm)
        self.hashes.setdefault(entry.content_hash or content_hash(entry.text), eid)
        for gram in self.grams[eid]:
            self.index.setdefault(gram, set()).add(eid)

    def remove(self, eid: str) -> None:
        self.items.pop(eid, None)
        self.hashes = {h: i for h, i in self.hashes.items() if i != eid}
        for gram in self.grams.pop(eid, ()):
            self.index.get(gram, set()).discard(eid)
        self.bigrams.pop(eid, None)

    def match(self, entry: Entry):
        same = self.hashes.get(entry.content_hash or content_hash(entry.text))
        if same:
            return same, 1.0
        norm = _norm(entry.text)
        cand = set()
        for gram in _shingles(norm):
            cand |= self.index.get(gram, set())
        bigr = _bigrams(norm)
        best, score = "", 0.0
        for eid in cand:
            value = _jaccard(bigr, self.bigrams[eid])
            if value > score:
                best, score = eid, value
        return best, score


def _dup_char_ratio(store) -> float:
    """库内近重复（bigram Jaccard>=0.82）条目字符占比，供重建需求度 D 指标。"""
    entries = store.list_entries()
    total = sum(len(e.text) for e in entries)
    if not total:
        return 0.0
    grams = {e.entry_id: _shingles(_norm(e.text)) for e in entries}
    bigr = {e.entry_id: _bigrams(_norm(e.text)) for e in entries}
    index = {}
    for eid, sh in grams.items():
        for gram in sh:
            index.setdefault(gram, []).append(eid)
    dup = set()
    for eid, sh in grams.items():
        shared = {}
        for gram in sh:
            for other in index[gram]:
                if other != eid and other not in dup:
                    shared[other] = shared.get(other, 0) + 1
        for other, n in shared.items():
            if n < 0.5 * min(len(sh), len(grams[other])):
                continue
            if _jaccard(bigr[eid], bigr[other]) >= REBUILD_DUP_JACCARD:
                dup.update((eid, other))
    return round(sum(len(e.text) for e in entries if e.entry_id in dup) / total, 4)


# ----------------------------------------------------------------- 导入器
class Importer:
    """素材导入器：同步接口，供后台线程/面板调用。"""

    def __init__(self, store: LibraryStore, config: Any = None, embedder: Any = None):
        self.store = store
        self.config = config or {}
        self.embedder = embedder
        self._seq = {}
        self._touched = set()
        self._chapters = {}
        self._sections = {}

    def parse_file(self, path: str, type_hint: str = "") -> list:
        """解析单个 .md/.txt 文件（不落库）。"""
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        entries, _coverage, _chapters = _file_entries(
            os.path.basename(path), text, type_hint, type_hint)
        return entries

    def _walk(self, dirs) -> list:
        """递归扫描：按 realpath 跨 root 去重；实现见 core/type_resolve.walk_files。"""
        return walk_files(dirs)

    def _pool(self) -> _Pool:
        pool = _Pool()
        for entry in self.store.list_entries():
            pool.add(entry)
        return pool

    def _persist_structure(self, chapters, result: ImportResult, registry: TypeRegistry) -> None:
        """确保类型/章/节存在（章节标题来自结构元数据，条目再挂节）。"""
        for chapter in chapters:
            type_id = chapter.get("type_id") or chapter["chapter_id"].split("-")[0]
            registry.ensure(type_id)
            if self.store.get_chapter(chapter["chapter_id"]) is None:
                self.store.create_chapter(type_id, chapter["title"], order=chapter["order"],
                                          chapter_id=chapter["chapter_id"])
                result.new_chapters += 1
            for section in chapter["sections"]:
                if self.store.get_section(section["section_id"]) is None:
                    self.store.upsert_section(Section(
                        section_id=section["section_id"], chapter_id=chapter["chapter_id"],
                        title=section["title"], sort_order=section["sort_order"]))
                    result.new_sections += 1
                self._sections[section["section_id"]] = section["entries"]

    def _persist(self, entry: Entry, result: ImportResult) -> Entry:
        """落库：优先复用解析阶段分配的确定性 entry_id（同素材重复解析得同一 id）。"""
        chapter_id = entry.chapter_id
        if entry.entry_id and self.store.get_entry(entry.entry_id) is None:
            entry.created_at = entry.updated_at = now_iso()
            self._touched.add(entry.type_id)
            self._chapters[chapter_id] = self._chapters.get(chapter_id, 0) + 1
            return self.store.create_entry(entry)
        seq = self._seq.get(chapter_id)
        if seq is None:
            seq = _max_seq(self.store.list_entries(chapter_id=chapter_id, status=None))
        self._seq[chapter_id] = seq + 1
        entry.entry_id = make_entry_id(entry.type_id, chapter_slug(chapter_id, entry.type_id),
                                       seq + 1)
        entry.created_at = entry.updated_at = now_iso()
        self._touched.add(entry.type_id)
        self._chapters[chapter_id] = self._chapters.get(chapter_id, 0) + 1
        return self.store.create_entry(entry)

    def _process(self, entry: Entry, pool: _Pool, result: ImportResult, dry_run: bool) -> None:
        """三级去重：完全相同/子集重复 -> 跳过；近似但含新增信息 -> 合并细化；否则新增。"""
        if entry.role == ROLE_SHELL:
            result.skipped_shell += 1
        similar, score = pool.match(entry)
        if similar and score >= DUP_JACCARD:
            result.skipped_dup += 1
            return
        if similar and score >= MERGE_JACCARD:
            old = pool.items[similar]
            extra = _new_paragraphs(old.text, entry.text)
            if not extra:
                result.skipped_dup += 1
                return
            text = old.text.rstrip("\n") + "\n\n" + "\n\n".join(extra)
            reason = "refine:%s#%s" % (entry.source_file, entry.source_heading.split(" > ")[-1])
            result.merged += 1
            if dry_run:
                return
            updated = self.store.update_entry(similar, text=text, reason=reason)
            pool.remove(similar)
            pool.add(updated)
            self._touched.add(updated.type_id)
            return
        result.added += 1
        if dry_run:
            entry.entry_id = "@dry-%d" % len(pool.items)
            pool.add(entry)
            return
        pool.add(self._persist(entry, result))

    def _score(self, result: ImportResult, dry_run: bool) -> None:
        """导入后计算各类型重建需求度；配置开启且超阈值时自动重建。"""
        from .rebuild import RebuildEngine
        engine = RebuildEngine(self.store, self.embedder)
        types = sorted(self._touched) or sorted({t.type_id for t in self.store.list_types()})
        scores = {tid: engine.compute_score(tid) for tid in types}
        result.rebuild_score = max([m.score for m in scores.values()] or [0.0])
        result.report["rebuild_scores"] = {k: round(v.score, 2) for k, v in scores.items()}
        auto = bool(C.get_cfg(self.config, "rebuild.auto", False))
        threshold = float(C.get_cfg(self.config, "rebuild.threshold", 65))
        if auto and not dry_run and result.added:
            for type_id, metrics in scores.items():
                if metrics.score >= threshold:
                    engine.auto_rebuild_if_needed(type_id, threshold, True)

    def _file_report(self, rel, entries, coverage) -> dict:
        """单文件报告：条数/覆盖率/剥离比例/结构数。"""
        return {"file": rel, "entries": len(entries), "chars": coverage["content_chars"],
                "lossless": bool(coverage["lossless"]), "mode": coverage["mode"],
                "coverage": 1.0 if coverage["lossless"] else 0.0,
                "stripping_ratio": coverage["stripping_ratio"],
                "stripped_chars": coverage["stripped_chars"],
                "chapters": coverage["chapters"], "sections": coverage["sections"],
                "problems": coverage.get("problems") or [],
                "sample_checked": coverage.get("sample_checked", 0),
                "residue_rewrites": coverage.get("residue_rewrite_count", 0),
                "toc_lines": coverage.get("toc_lines", 0),
                "toc_chars": coverage.get("toc_chars", 0),
                "toc_blocks": coverage.get("toc_blocks") or [],
                "unclaimed_headings": coverage.get("unclaimed_headings", 0),
                "missing_body_chars": coverage.get("missing_body_chars", 0),
                "missing_title_chars": coverage.get("missing_title_chars", 0),
                "file_title_chars": coverage.get("file_title_chars", 0)}

    def scan(self, dirs, dry_run: bool = False, default_type: str = "") -> ImportResult:
        """递归导入目录；dry_run 只统计不写库（不建类型/章节、不写 import_runs）。"""
        started, started_iso = time.time(), now_iso()
        result = ImportResult()
        self._touched, self._chapters = set(), {}
        self._seq, self._sections = {}, {}
        items, type_diag, registry = read_materials(dirs, default_type, self.store,
                                                    dry_run=dry_run, batch_id=started_iso)
        sources = type_diag.pop("sources", {}) or {}
        result.scanned_files = int(type_diag.pop("scanned_files", 0))
        result.errors.extend(type_diag.pop("read_errors", []))
        if not dry_run and sources:
            source_result = import_registry.apply_sources(self.store, sources)
            result.report["sources_deleted"] = source_result["deleted"]
            result.report["backup"] = source_result.get("backup") or {}
        pool = self._pool()  # 去重池必须在删旧条目之后建，避免匹配到已被替换的旧内容
        for rel, text, type_id, source_meta in items:
            entries, coverage, chapters = _file_entries(rel, text, type_id, default_type,
                                                        source_meta)
            result.parsed_entries += len(entries)
            if not coverage["lossless"]:
                try:
                    coverage = verify_mechanical(text.split("\n"), [e.__dict__ for e in entries])
                except Exception:  # noqa: BLE001 - 机械兜底也必须给结论
                    coverage = {"mode": "mechanical", "lossless": False}
            if not coverage.get("lossless"):
                result.errors.append("%s: 无损校验失败（%s）" % (
                    rel, "；".join((coverage.get("problems") or ["未知"])[:3])))
                result.report.setdefault("skipped", []).append(
                    {"file": rel, "reason": "无损校验失败", "problems": coverage.get("problems") or []})
                continue
            if not dry_run:
                self._persist_structure(chapters, result, registry)
            result.report.setdefault("files", []).append(self._file_report(rel, entries, coverage))
            for entry in entries:
                self._process(entry, pool, result, dry_run)
        result.report.update(chapters=dict(self._chapters), dry_run=bool(dry_run),
                             new_sections=result.new_sections, **type_diag,
                             dup_char_ratio=_dup_char_ratio(self.store),
                             elapsed_ms=int((time.time() - started) * 1000),
                             finished_at=now_iso())
        self._score(result, dry_run)
        result.report["sources_summary"] = import_registry.summary_of(sources)
        if not dry_run and sources:
            commit = import_registry.commit_sources(self.store, sources, batch_id=started_iso)
            result.report["sources_summary"]["registry_rows"] = commit["rows"]
        if not dry_run:
            self.store.set_kv("dup_char_ratio", result.report["dup_char_ratio"])
            self.store.record_import_run({
                "started_at": started_iso, "finished_at": result.report["finished_at"],
                "scanned_files": result.scanned_files, "parsed_entries": result.parsed_entries,
                "added": result.added, "merged": result.merged, "skipped_dup": result.skipped_dup,
                "skipped_shell": result.skipped_shell, "new_chapters": result.new_chapters,
                "errors": result.errors, "report": result.report})
        return result
