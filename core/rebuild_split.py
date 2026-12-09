# -*- coding: utf-8 -*-
"""类型拆分提议算法（SPEC §8 / DESIGN §5.5）：纯计算 + 只读库，绝不写库。

输入一个类型下的条目，找出「边界清楚、可以独立成一种指南」的内容簇，产出候选提议：
- 有 embedding：k=2 的确定性 k-means（固定种子 + 10 轮上限），两簇质心余弦 < 0.62 才提议；
- 无 embedding（初始库常见）：退化为章节级启发式。候选簇先过「簇内凝聚度」门槛
  （簇内两两正文 3-gram Jaccard 均值 ≥ 门槛，默认 0.06，可由配置 rebuild.split_in_sim_min 或调用参数调整），再要求「与最近邻章节的相似度 < 0.25」，
  其中簇间相似度 = 0.8×正文 3-gram Jaccard + 0.2×标题词面 Jaccard（标题跨主题天然不共享词，
  只能作辅助项）。正文先去掉标点与高频虚词，避免虚词占满 3-gram 交集把相似度拉平。
提议只描述「新指南包括哪些条目 + 建议名字 + 建议边界说明」，是否采纳由用户在面板决定。
"""
from __future__ import annotations

import math
import random
from collections import Counter

from . import constants as C
from . import proposals_store as PS

VEC_COS_MAX = 0.62          # 向量路径：两簇质心余弦低于此值才认为「内容确实可分开」
TEXT_SIM_MAX = 0.25         # 启发式：候选簇与最近邻章节的相似度上限（越高越像同一主题）
IN_SIM_MIN = 0.06           # 簇内凝聚门槛默认值（低于它说明簇本身松散，不该独立）；用户可调
IN_SIM_FLOOR = 0.02         # 可调下限：再低等于不设门槛，随意章节都会被提议，误报失控
IN_SIM_CEIL = 0.50          # 可调上限：50% 已接近近重复，再高永远不会提议
SPLIT_CFG_KEY = "rebuild.split_in_sim_min"  # 插件配置键（_conf_schema.json 同名字段）
TEXT_WEIGHT = 0.8           # 簇间相似度里正文 3-gram 的权重（主项）
TITLE_WEIGHT = 0.2          # 标题词面权重（辅助项：不同章节标题本来就很少共享词）
TWO_MEANS_ITER = 10         # k-means 迭代上限（固定种子，结果确定）
SEED = 20261205             # 固定随机种子，保证同一库多次生成结果一致
NAME_MAX = 12               # suggested_name 截断长度
DESC_MAX = 60               # suggested_description 截断长度
GRAM = 3                    # 正文 n-gram 粒度
SAMPLE_ENTRIES = 60         # 每簇参与文本 3-gram 的条目上限（控制耗时）
SAMPLE_CHARS = 300          # 每条参与 3-gram 的字符上限
MAX_PER_TYPE = 5000         # 单类型参与计算的条目上限
COHESION_SAMPLE = 20        # 簇内凝聚度：每簇抽样条目上限（20 条 -> 190 对，耗时可控）
CHAPTER_CANDIDATE_MAX = 12  # 启发式：单类型参与评分的最大章节数（大库控时）

# 高频虚词：在 3-gram 交集里只贡献噪声（跨主题都会出现），正文相似度前先剔除。
STOP_CHARS = frozenset(
    "的了着过是在有和为与及或但这那你我他她它您们就都也很不没把被让给对从向于以之地"
    "得吗呢吧啊呀哦嗯个些么什怎再又还已并且因此所以如果虽然然后而且可能需要应该"
    "什么怎么这样那样不是没有就是还是我们你们他们")


# ----------------------------------------------------------------- 基础工具
def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _norm(vec):
    size = math.sqrt(_dot(vec, vec))
    return [x / size for x in vec] if size else [0.0 for x in vec]


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _chars(text: str) -> str:
    """只保留字母数字与汉字，去掉标点空白。"""
    return "".join(ch for ch in (text or "") if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _content(text: str) -> str:
    """正文归一化：去标点后剔除高频虚词，只留承载主题的字。"""
    return "".join(ch for ch in _chars(text) if ch not in STOP_CHARS)


def _ngrams(text: str, size: int = GRAM) -> set:
    """正文 n-gram（已去停用词）：簇内凝聚度与簇间相似度的共同度量。"""
    clean = _content(text)
    if len(clean) < size:
        return {clean} if clean else set()
    return {clean[i:i + size] for i in range(len(clean) - size + 1)}


def _jaccard(left: set, right: set) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / float(len(left | right))


def _title_tokens(title: str) -> set:
    """章节标题分词：按标点切成词段，中文词段再切成 2 字片段（不引第三方分词库）。"""
    tokens = set()
    for part in (title or "").replace("·", " ").replace("/", " ").split():
        clean = _chars(part)
        if not clean:
            continue
        if len(clean) <= 2:
            tokens.add(clean)
        else:
            tokens.update(clean[i:i + 2] for i in range(len(clean) - 1))
    return tokens


def _sample(members, limit: int) -> list:
    """按 entry_id 排序后等距抽样：结果确定，且覆盖整段而不是只看开头几条。"""
    ordered = sorted(members, key=lambda entry: entry.entry_id)
    if len(ordered) <= limit:
        return ordered
    stride = len(ordered) / float(limit)
    return [ordered[int(index * stride)] for index in range(limit)]


def _pair_mean(values) -> float:
    """相似度矩阵的上三角均值（对角线不计），返回 0~1。"""
    count = len(values)
    if count < 2:
        return 0.0
    total = 0.0
    pairs = 0
    for i in range(count):
        for j in range(i + 1, count):
            total += values[i][j]
            pairs += 1
    return total / float(pairs) if pairs else 0.0


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def resolve_in_sim_min(config=None, value=None) -> tuple:
    """本次生效的凝聚门槛：显式参数 > 插件配置 > 默认 0.06。

    返回 (门槛, 说明)；越界钳制到 [IN_SIM_FLOOR, IN_SIM_CEIL]，说明里写清原因（空串 = 未钳制）。
    """
    if value is None:
        value = C.get_cfg(config, SPLIT_CFG_KEY, IN_SIM_MIN)
    try:
        num = float(value)
    except (TypeError, ValueError):
        return IN_SIM_MIN, "凝聚门槛取值无效，已回落默认 %.2f" % IN_SIM_MIN
    if num < IN_SIM_FLOOR or num > IN_SIM_CEIL:
        clamped = min(IN_SIM_CEIL, max(IN_SIM_FLOOR, num))
        return clamped, ("凝聚门槛 %.2f 超出 %.2f~%.2f，已钳制为 %.2f"
                         % (num, IN_SIM_FLOOR, IN_SIM_CEIL, clamped))
    return num, ""


# ----------------------------------------------------------------- 数据读取（只读）
def _enabled_types(store) -> list:
    rows = store.list_types() or []
    return [row for row in rows if getattr(row, "enabled", True) is not False]


def _load_vectors(store, entries) -> dict:
    """读库里已有向量（任一模型），返回 {entry_id: 归一化向量}；覆盖率不足 90% 视为无向量。"""
    wanted = {entry.entry_id for entry in entries}
    for row in store._rows("SELECT DISTINCT model FROM entry_vectors") or []:
        vectors = store.get_entry_embeddings(row["model"]) or {}
        hit = {eid: vec for eid, vec in vectors.items() if eid in wanted and vec}
        if len(hit) >= max(2, int(math.ceil(len(entries) * 0.9))):
            return {eid: _norm(vec) for eid, vec in hit.items()}
    return {}


def _chapter_map(store, type_id: str) -> dict:
    return {chapter.chapter_id: chapter for chapter in (store.list_chapters(type_id) or [])}


# ----------------------------------------------------------------- 簇内凝聚度
def _in_sim(members) -> float:
    """簇内平均相似度：抽样条目两两正文 3-gram Jaccard 的均值（0~1）。"""
    sample = _sample(members, COHESION_SAMPLE)
    if len(sample) < 2:
        return 0.0
    grams = [_ngrams((entry.text or "")[:SAMPLE_CHARS]) for entry in sample]
    matrix = [[_jaccard(grams[i], grams[j]) if i != j else 1.0 for j in range(len(grams))]
              for i in range(len(grams))]
    return _clamp01(_pair_mean(matrix))


def _vec_in_sim(members, vectors) -> float:
    """向量路径的簇内平均相似度：抽样条目两两余弦均值。"""
    vecs = [vectors[entry.entry_id] for entry in _sample(members, COHESION_SAMPLE)
            if entry.entry_id in vectors]
    if len(vecs) < 2:
        return 0.0
    matrix = [[_dot(vecs[i], vecs[j]) if i != j else 1.0 for j in range(len(vecs))]
              for i in range(len(vecs))]
    return _clamp01(_pair_mean(matrix))


# ----------------------------------------------------------------- 向量路径
def _two_means(pairs):
    """确定性 k=2 均值聚类；固定种子选初始中心，迭代到稳定或上限。返回 (簇1, 簇2, 余弦)。"""
    pairs = sorted(pairs, key=lambda item: item[0].entry_id)
    if len(pairs) < 2:
        return None
    rng = random.Random(SEED)
    first, second = rng.sample(range(len(pairs)), 2)
    centers = [_norm(pairs[first][1]), _norm(pairs[second][1])]
    assign = None
    for _round in range(TWO_MEANS_ITER):
        current = [0 if _dot(vec, centers[0]) >= _dot(vec, centers[1]) else 1
                   for _entry, vec in pairs]
        if current == assign:
            break
        assign = current
        for index in (0, 1):
            members = [vec for pos, (_entry, vec) in enumerate(pairs) if assign[pos] == index]
            if not members:
                return None
            centers[index] = _norm([sum(vec[i] for vec in members) / len(members)
                                    for i in range(len(members[0]))])
    if assign is None:
        return None
    clusters = [[], []]
    for pos, (_entry, _vec) in enumerate(pairs):
        clusters[assign[pos]].append(pairs[pos][0])
    if not clusters[0] or not clusters[1]:
        return None
    return clusters[0], clusters[1], _dot(centers[0], centers[1])


def _from_vectors(entries, vectors, min_cluster):
    pairs = [(entry, vectors[entry.entry_id]) for entry in entries if entry.entry_id in vectors]
    result = _two_means(pairs)
    if result is None:
        return None
    left, right, cos = result
    if min(len(left), len(right)) < min_cluster or cos >= VEC_COS_MAX:
        return None
    members = right if len(right) <= len(left) else left
    keep = {entry.entry_id for entry in members}
    rest = [entry for entry, _vec in pairs if entry.entry_id not in keep]
    return {"members": members, "sim": _clamp01(cos), "in_sim": _vec_in_sim(members, vectors),
            "rest_in_sim": _vec_in_sim(rest, vectors), "basis": "vector"}


# ----------------------------------------------------------------- 无向量：章节启发式
def _text_grams(members) -> set:
    grams = set()
    for entry in members[:SAMPLE_ENTRIES]:
        grams |= _ngrams((entry.text or "")[:SAMPLE_CHARS])
    return grams


def _chapter_groups(store, type_id: str, entries) -> dict:
    """按章节分组，预先算好每章的正文 3-gram 与标题词面（供簇间相似度复用）。"""
    chapters = _chapter_map(store, type_id)
    groups = {}
    for entry in entries:
        groups.setdefault(entry.chapter_id, []).append(entry)
    profiles = {}
    for chapter_id, members in groups.items():
        chapter = chapters.get(chapter_id)
        title = (chapter.title if chapter else "") or ""
        profiles[chapter_id] = {"members": members, "grams": _text_grams(members),
                                "tokens": _title_tokens(title), "title": title}
    return profiles


def _cluster_sim(left: dict, right: dict) -> float:
    """两簇相似度 = 0.8×正文 3-gram Jaccard + 0.2×标题词面 Jaccard。"""
    return (TEXT_WEIGHT * _jaccard(left["grams"], right["grams"])
            + TITLE_WEIGHT * _jaccard(left["tokens"], right["tokens"]))


def _rank_candidates(profiles: dict, min_cluster: int, total: int, in_sim_min: float) -> list:
    """逐章当候选：先过簇内凝聚度门槛，再按与最近邻章节的相似度排序（越小边界越清楚）。"""
    ordered = sorted(profiles.items(), key=lambda item: (-len(item[1]["members"]), item[0]))
    scored = []
    for chapter_id, profile in ordered[:CHAPTER_CANDIDATE_MAX]:
        size = len(profile["members"])
        if size < min_cluster or total - size < min_cluster:
            continue
        in_val = _in_sim(profile["members"])
        if in_val < in_sim_min:
            continue
        near = max([_cluster_sim(profile, other) for other_id, other in profiles.items()
                    if other_id != chapter_id and len(other["members"]) >= 2] or [0.0])
        if near >= TEXT_SIM_MAX:
            continue
        scored.append((near, -in_val, chapter_id, in_val))
    return scored


def _from_chapters(store, type_id: str, entries, min_cluster, in_sim_min):
    profiles = _chapter_groups(store, type_id, entries)
    scored = _rank_candidates(profiles, min_cluster, len(entries), in_sim_min)
    if not scored:
        return None
    near, _neg_in, chapter_id, in_val = min(scored)
    rest = [entry for entry in entries if entry.chapter_id != chapter_id]
    return {"members": profiles[chapter_id]["members"], "sim": _clamp01(near),
            "in_sim": in_val, "rest_in_sim": _in_sim(rest), "basis": "chapter"}


# ----------------------------------------------------------------- 提议组装
def _titles(members, chapters) -> list:
    counter = Counter()
    for entry in members:
        chapter = chapters.get(entry.chapter_id)
        title = (chapter.title if chapter else "") or (entry.source_heading or "").split(" > ")[0]
        if title:
            counter[str(title).strip()] += 1
    return [title for title, _count in counter.most_common(3)]


def _rationale(type_row, entries, name, members, found) -> str:
    return ("簇内凝聚 %.2f · 簇间相似度 %.2f · 剩余凝聚 %.2f · 原类型 %s（%d 条）与候选 %s（%d 条）"
            " · 涉及章节：%s"
            % (found["in_sim"], found["sim"], found["rest_in_sim"], type_row.name, len(entries),
               name, len(members), "/".join(found["titles"]) or "未识别"))


def _build(store, type_row, entries, found) -> dict:
    chapters = _chapter_map(store, type_row.type_id)
    members = sorted(found["members"], key=lambda entry: entry.entry_id)
    titles = _titles(members, chapters)
    name = _truncate("·".join(titles[:2]) or "新指南", NAME_MAX)
    join_titles = "」「".join(titles[:3]) or "待归纳内容"
    description = _truncate("把「%s」相关条目独立成一种指南。" % join_titles, DESC_MAX)
    found = dict(found, titles=titles)
    return {"proposal_id": PS.proposal_id_for(type_row.type_id,
                                              [entry.entry_id for entry in members]),
            "source_type_id": type_row.type_id, "source_type_name": type_row.name,
            "suggested_name": name, "suggested_description": description,
            "entry_ids": [entry.entry_id for entry in members],
            "entry_count": len(members), "source_entry_count": len(entries),
            "sim": round(found["sim"], 4), "in_sim": round(found["in_sim"], 4),
            "rest_in_sim": round(found["rest_in_sim"], 4), "basis": found["basis"],
            "rationale": _rationale(type_row, entries, name, members, found)}


def propose_splits(store, min_entries=24, min_cluster=5, max_proposals=3,
                   in_sim_min=None, config=None) -> list[dict]:
    """生成拆分提议（不写库、不自动应用）。同来源类型 + 相同条目集合的 pending 提议会跳过。

    凝聚门槛 in_sim_min：显式参数优先，其次插件配置 rebuild.split_in_sim_min，默认 0.06。
    """
    in_sim_min, _note = resolve_in_sim_min(config, in_sim_min)
    min_entries = max(2, int(min_entries))
    min_cluster = max(1, int(min_cluster))
    max_proposals = max(0, int(max_proposals))
    pending = PS.list_proposals(store, "pending")
    seen = {(row.get("source_type_id"), frozenset(row.get("entry_ids") or [])) for row in pending}
    out = []
    for type_row in _enabled_types(store):
        if len(out) >= max_proposals:
            break
        entries = (store.list_entries(type_id=type_row.type_id) or [])[:MAX_PER_TYPE]
        if len(entries) < max(min_entries, 2 * min_cluster):
            continue
        vectors = _load_vectors(store, entries)
        covered = [entry for entry in entries if entry.entry_id in vectors]
        found = (_from_vectors(covered, vectors, min_cluster) if len(covered) >= 2
                 else _from_chapters(store, type_row.type_id, entries, min_cluster, in_sim_min))
        if not found:
            continue
        key = (type_row.type_id, frozenset(entry.entry_id for entry in found["members"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(_build(store, type_row, entries, found))
    return out
