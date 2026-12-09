# -*- coding: utf-8 -*-
"""类型拆分提议：算法（向量/启发式）、人工决定采纳/忽略、路由与默认不注入回归。

覆盖 SPEC §8 与 DESIGN §5.5：propose_splits 只读库；同条目集合 pending 去重；
accept 事务内建新类型+迁移条目；reject 库不变；非法 action / 空或非法 entry_ids 400；
三条新路由写操作 fail-closed；老库启动自动补 type_proposals 表。
"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import panel_proposals as PP  # noqa: E402
from core import proposals_store as PS  # noqa: E402
from core import rebuild_split as RS  # noqa: E402
from core.models import Entry  # noqa: E402
from core.panel_api import PanelApi  # noqa: E402
from core.store import LibraryStore  # noqa: E402

TYPE = "t-split"
TEXT_A = "身体接触时先放慢动作，手掌贴住后颈，指尖沿着肩线慢慢滑下，注意她的呼吸变化。"
TEXT_B = "电话里先听她把话说完，语速比平时慢半拍，停顿留白，结尾用一句反问把话轮交回去。"


class FakeRequest:
    def __init__(self, username="alice", body=None, query=None):
        self.username = username
        self._body = body or {}
        self.query = query or {}

    async def json(self, default=None):
        return self._body if self._body is not None else default


class FakePlugin:
    def __init__(self, store, panel_user_ids=("alice",)):
        self.config = {"advanced": {"panel_user_ids": list(panel_user_ids)}}
        self.store = store
        self.context = None
        self.logger = None


def _run(coro):
    return asyncio.run(coro)


def _api(store, panel_user_ids=("alice",)):
    return PanelApi(FakePlugin(store, panel_user_ids))


def _entry(chapter_id, seq: int, text: str, title: str = "") -> Entry:
    return Entry(entry_id="%s-%03d" % (chapter_id, seq), type_id=TYPE,
                 chapter_id=chapter_id, title=title or "条目 %d" % seq, text=text)


def _build(tmp_path, per_chapter=12, text_a=TEXT_A, text_b=TEXT_B, title_a="身体接触与抚摸",
           title_b="语音通话节奏"):
    store = LibraryStore(str(tmp_path / "split.db"))
    store.ensure_type(TYPE, "混合指南", "测试用：两个边界不同的内容簇", 30)
    for chapter_id, title, text in ((TYPE + "-a", title_a, text_a), (TYPE + "-b", title_b, text_b)):
        store.create_chapter(TYPE, title, order=10, chapter_id=chapter_id)
        for seq in range(1, per_chapter + 1):
            store.create_entry(_entry(chapter_id, seq, text + "（%d）" % seq, "%s %d" % (title, seq)))
    return store


def _proposal_count(store):
    return len(store._rows("SELECT * FROM type_proposals"))


def test_heuristic_without_vectors_proposes_split(tmp_path):
    """无向量（初始库常见）：章节级启发式能找到边界清楚的两簇并给出建议名字与说明。"""
    store = _build(tmp_path)
    items = RS.propose_splits(store)
    assert len(items) == 1
    row = items[0]
    assert row["source_type_id"] == TYPE and row["basis"] == "chapter"
    assert row["suggested_name"] and len(row["suggested_name"]) <= 12
    assert row["suggested_description"] and len(row["suggested_description"]) <= 60
    assert row["entry_count"] >= 5 and len(row["entry_ids"]) == row["entry_count"]
    assert row["source_entry_count"] == 24
    assert "簇内凝聚" in row["rationale"] and "簇间相似度" in row["rationale"]
    assert "剩余凝聚" in row["rationale"] and "涉及章节" in row["rationale"]
    assert row["in_sim"] >= RS.IN_SIM_MIN and row["rest_in_sim"] >= 0.0
    assert _proposal_count(store) == 0, "propose_splits 不得写库"
    assert len(store.list_entries(type_id=TYPE)) == 24, "propose_splits 不得搬条目"


def test_heuristic_is_deterministic(tmp_path):
    store = _build(tmp_path)
    first = RS.propose_splits(store)[0]["entry_ids"]
    second = RS.propose_splits(store)[0]["entry_ids"]
    assert first == second


def test_similar_chapters_do_not_propose(tmp_path):
    """两章主题接近（标题词面与文本 3-gram 都相似）时不提议：边界不清楚就不该拆。"""
    store = _build(tmp_path, text_a="身体接触时先放慢动作，手掌贴住后颈，指尖沿着肩线慢慢滑下。",
                   text_b="身体接触时先放慢动作，手掌贴住后颈，指尖沿着肩线缓缓滑下。",
                   title_a="身体接触与抚摸", title_b="身体接触与触碰")
    assert RS.propose_splits(store) == []


def test_small_type_is_skipped(tmp_path):
    store = _build(tmp_path, per_chapter=5)  # 10 条 < 默认 24 条门槛
    assert RS.propose_splits(store) == []


def test_vector_clusters_near_orthogonal_propose(tmp_path):
    """库内有向量时走向量路径：两组近正交向量应被 k=2 聚类识别为可拆分。"""
    store = _build(tmp_path)
    for pos, entry in enumerate(store.list_entries(type_id=TYPE)):
        vec = [1.0, 0.0, 0.0, 0.0] if entry.chapter_id.endswith("-a") else [0.0, 1.0, 0.0, 0.0]
        store.set_entry_embedding(entry.entry_id, "test-model", [x + pos * 0.001 for x in vec])
    items = RS.propose_splits(store)
    assert len(items) == 1 and items[0]["basis"] == "vector"
    assert items[0]["entry_count"] == 12


def test_pending_duplicate_is_not_proposed_again(tmp_path):
    """同一来源类型 + 相同条目集合的 pending 提议不重复生成（entry_ids 去重）。"""
    store = _build(tmp_path)
    saved = PS.save_proposal(store, RS.propose_splits(store)[0])
    assert saved["status"] == "pending" and saved["entry_ids"]
    assert RS.propose_splits(store) == []


def test_accept_creates_type_migrates_entries_and_closes_proposal(tmp_path):
    store = _build(tmp_path)
    proposal = PS.save_proposal(store, RS.propose_splits(store)[0])
    api = _api(store)
    payload = _run(api.api_proposals_decide(FakeRequest(body={
        "proposal_id": proposal["proposal_id"], "action": "accept",
        "name": "身体接触指南", "description": "只放身体接触与抚摸的写法。",
    })))
    assert payload["ok"] is True and payload["status"] == 200
    data = payload["data"]
    assert data["status"] == "accepted" and data["moved"] == len(proposal["entry_ids"])
    new_id = data["type"]["type_id"]
    assert data["type"]["description"] == "只放身体接触与抚摸的写法。"
    assert store.get_type(new_id) is not None
    migrated = store.list_entries(type_id=new_id)
    assert len(migrated) == len(proposal["entry_ids"])
    assert all(entry.chapter_id == data["chapter_id"] for entry in migrated)
    assert len(store.list_entries(type_id=TYPE)) == 24 - len(proposal["entry_ids"])
    assert PS.get_proposal(store, proposal["proposal_id"])["status"] == "accepted"
    assert PS.list_proposals(store, "pending") == []


def test_reject_changes_status_only(tmp_path):
    store = _build(tmp_path)
    proposal = PS.save_proposal(store, RS.propose_splits(store)[0])
    before = {entry.entry_id: entry.type_id for entry in store.list_entries()}
    payload = _run(_api(store).api_proposals_decide(FakeRequest(body={
        "proposal_id": proposal["proposal_id"], "action": "reject"})))
    assert payload["ok"] is True and payload["data"]["status"] == "rejected"
    assert {entry.entry_id: entry.type_id for entry in store.list_entries()} == before
    assert store.get_type("type-身体接触指南") is None
    assert PS.get_proposal(store, proposal["proposal_id"])["status"] == "rejected"


def test_decide_invalid_action_is_400(tmp_path):
    store = _build(tmp_path)
    proposal = PS.save_proposal(store, RS.propose_splits(store)[0])
    payload = _run(_api(store).api_proposals_decide(FakeRequest(body={
        "proposal_id": proposal["proposal_id"], "action": "auto-apply"})))
    assert payload["ok"] is False and payload["status"] == 400
    assert "accept / reject" in payload["error"]
    assert PS.get_proposal(store, proposal["proposal_id"])["status"] == "pending"


def test_accept_rejects_empty_or_foreign_entry_ids(tmp_path):
    store = _build(tmp_path)
    proposal = PS.save_proposal(store, RS.propose_splits(store)[0])
    api = _api(store)
    base = {"proposal_id": proposal["proposal_id"], "action": "accept",
            "name": "新指南", "description": "边界说明"}
    empty = _run(api.api_proposals_decide(FakeRequest(body=dict(base, entry_ids=[]))))
    assert empty["ok"] is False and empty["status"] == 400
    foreign = _run(api.api_proposals_decide(FakeRequest(body=dict(base, entry_ids=["no-such-entry"]))))
    assert foreign["ok"] is False and foreign["status"] == 400
    assert "不属于原类型或已不存在" in foreign["error"]
    assert PS.get_proposal(store, proposal["proposal_id"])["status"] == "pending"
    assert len(store.list_entries(type_id=TYPE)) == 24


def test_accept_requires_boundary_description(tmp_path):
    store = _build(tmp_path)
    proposal = PS.save_proposal(store, RS.propose_splits(store)[0])
    payload = _run(_api(store).api_proposals_decide(FakeRequest(body={
        "proposal_id": proposal["proposal_id"], "action": "accept",
        "name": "新指南", "description": "   "})))
    assert payload["ok"] is False and payload["status"] == 400
    assert "边界说明" in payload["error"]


def test_proposal_routes_fail_closed_without_panel_user_ids(tmp_path):
    store = _build(tmp_path)
    api = _api(store, panel_user_ids=())
    generate = _run(api.api_proposals_generate(FakeRequest(body={})))
    decide = _run(api.api_proposals_decide(FakeRequest(body={"proposal_id": "x", "action": "reject"})))
    for payload in (generate, decide):
        assert payload["ok"] is False and payload["status"] == 403
        assert "advanced.panel_user_ids" in payload["error"]
    assert _proposal_count(store) == 0
    read = _run(api.api_proposals_get(FakeRequest()))
    assert read["ok"] is True and read["_meta"]["weak_auth"] is True


def test_generate_route_saves_pending_proposals(tmp_path):
    store = _build(tmp_path)
    payload = _run(_api(store).api_proposals_generate(FakeRequest(body={"min_entries": 10})))
    assert payload["ok"] is True
    assert payload["data"]["created"] == 1
    items = _run(_api(store).api_proposals_get(FakeRequest()))["data"]["items"]
    assert len(items) == 1 and items[0]["status"] == "pending"
    assert items[0]["entries"] and items[0]["source_type_name"] == "混合指南"


def test_old_database_gets_proposal_table_on_startup(tmp_path):
    """老库（没有 type_proposals）启动时自动补表，不要求重建库。"""
    db_path = tmp_path / "split.db"
    _build(tmp_path).close()
    raw = sqlite3.connect(str(db_path))
    raw.execute("DROP TABLE type_proposals")
    raw.commit()
    raw.close()
    reopened = LibraryStore(str(db_path))
    assert reopened.get_type(TYPE) is not None
    assert PS.list_proposals(reopened) == []
    reopened.close()


def test_unbound_window_defaults_to_no_injection(tmp_path):
    """默认零注入回归：新建库不存在任何注入绑定，TargetBinding 默认 mode=off。"""
    from core.models import TargetBinding

    assert TargetBinding().mode == "off"
    store = LibraryStore(str(tmp_path / "empty.db"))
    assert store.list_targets() == []
    assert store.get_target("webchat:brand-new-window") is None
    store.close()

# --------------------------------------------------- 真机暴露的「过度提议」回归
SCATTER = [
    "厨房里先把水烧开再下挂面，面条浮起后加一碗冷水，出锅前撒葱花。",
    "地铁早高峰时站在车门边，留意下一站的换乘提示，别坐过站。",
    "把旧硬盘拆下来装进移动盒，接上电脑再核对分区表是否完好。",
    "周末去山里走一段防火道，背包里带两升水和一件薄外套。",
    "账本每月底对一次，把发票按月份夹进文件夹，年底一起归档。",
    "相机电池在低温下掉电快，出门前把备用电池揣进内袋。",
    "给阳台的薄荷换盆，盆底垫陶粒，浇透水后放在半阴处缓苗。",
    "写长邮件先列三段要点，第一段说结论，后面两段补背景。",
    "旧地图的比例尺是五千分之一，等高线间距看着比新版密。",
]


def _scatter_store(tmp_path, per_chapter=9, chapters=3):
    """构造「章节内条目互不相干」的库：真机初始库的典型形态（章节按来源切分，不是按文风聚类）。"""
    store = LibraryStore(str(tmp_path / "scatter.db"))
    store.ensure_type(TYPE, "混合指南", "测试用：章节内部松散", 30)
    for index in range(chapters):
        chapter_id = "%s-s%d" % (TYPE, index)
        store.create_chapter(TYPE, "杂项记录 %d" % (index + 1), order=10, chapter_id=chapter_id)
        for seq in range(per_chapter):
            text = SCATTER[(index * per_chapter + seq) % len(SCATTER)]
            store.create_entry(_entry(chapter_id, seq + 1, text, "杂项 %d" % (seq + 1)))
    return store


def test_scattered_chapters_are_not_proposed(tmp_path):
    """簇内不凝聚（条目互不相干）就不提议：旧实现只看标题不同，会把这 3 章全部提议拆分。"""
    store = _scatter_store(tmp_path)
    entries = store.list_entries(type_id=TYPE)
    assert len(entries) == 27
    profiles = RS._chapter_groups(store, TYPE, entries)
    assert profiles and all(RS._in_sim(p["members"]) < RS.IN_SIM_MIN
                            for p in profiles.values())
    assert RS.propose_splits(store) == []
    assert _proposal_count(store) == 0


def test_identical_text_with_disjoint_titles_is_not_proposed(tmp_path):
    """标题完全不同但正文一样：0.8 的正文权重把簇间相似度顶到门槛以上，不提议（旧实现会误判）。"""
    store = _build(tmp_path, title_a="床笫之间", title_b="电话沟通",
                   text_a=TEXT_A, text_b=TEXT_A + "。")
    assert RS.propose_splits(store) == []


def test_text_normalization_drops_punctuation_and_stopwords():
    """正文 3-gram 先去掉标点与高频虚词：虚词不能把相似度拉平，也不能制造假交集。"""
    assert RS._jaccard(RS._ngrams("我们，身体的接触！"), RS._ngrams("身体接触")) == 1.0
    assert RS._jaccard(RS._ngrams("我们在，身体！"), RS._ngrams("身体接触")) == 0.0


def test_heuristic_thresholds_match_documented_values():
    """阈值是对外契约（SPEC §8），改动必须同步文档与测试。"""
    assert RS.IN_SIM_MIN == 0.06 and RS.TEXT_SIM_MAX == 0.25
    assert RS.TEXT_WEIGHT == 0.8 and RS.TITLE_WEIGHT == 0.2


def test_heuristic_proposal_reports_both_cohesions(tmp_path):
    store = _build(tmp_path)
    row = RS.propose_splits(store)[0]
    assert row["in_sim"] >= RS.IN_SIM_MIN
    assert 0.0 <= row["rest_in_sim"] <= 1.0
    assert row["sim"] < RS.TEXT_SIM_MAX

# --------------------------------------------------- 可调凝聚门槛（配置 / body / 面板）
SHARED_A = "模板写法：先放慢节奏再逐层推进，注意反馈并随时确认"
SHARED_B = "另一模板：先列要点再补细节，语速平稳并留出停顿"


def _odd_tail(seed: int, length: int = 220) -> str:
    """确定性生成与主题无关的长尾：3-gram 几乎不与其它条目重合，用来把簇内凝聚度调进中间区间。"""
    return "".join(chr(0x4E00 + (index * index * 17 + index * seed * 31 + seed * 131) % 2000)
                   for index in range(length))


def _tuned_store(tmp_path, per_chapter=12):
    """两章各有固定模板 + 随机长尾：簇内凝聚约 0.05，正好落在默认 0.06 门槛之下、0.03 之上。"""
    store = LibraryStore(str(tmp_path / "tuned.db"))
    store.ensure_type(TYPE, "混合指南", "测试用：凝聚度处于门槛区间", 30)
    for index, (chapter_id, title, shared) in enumerate((
            (TYPE + "-a", "模板甲类记录", SHARED_A),
            (TYPE + "-b", "模板乙类摘要", SHARED_B))):
        store.create_chapter(TYPE, title, order=10, chapter_id=chapter_id)
        for seq in range(per_chapter):
            store.create_entry(_entry(chapter_id, seq + 1,
                                      shared + _odd_tail(index * 100 + seq), title))
    return store


def test_default_threshold_keeps_borderline_clusters_out(tmp_path):
    """同一份数据：默认 0.06 不提议，调到 0.03 才提议——门槛是用户可决定的，不是写死的。"""
    store = _tuned_store(tmp_path)
    entries = store.list_entries(type_id=TYPE)
    values = [RS._in_sim(p["members"]) for p in RS._chapter_groups(store, TYPE, entries).values()]
    assert values and all(0.02 < value < RS.IN_SIM_MIN for value in values)
    assert RS.propose_splits(store) == []
    items = RS.propose_splits(store, in_sim_min=0.03)
    assert len(items) == 1 and items[0]["in_sim"] >= 0.03


def test_threshold_is_read_from_plugin_config(tmp_path):
    """不传参数时读插件配置 rebuild.split_in_sim_min（默认 0.06）。"""
    store = _tuned_store(tmp_path)
    assert RS.resolve_in_sim_min(None, None) == (RS.IN_SIM_MIN, "")
    assert RS.resolve_in_sim_min({"rebuild": {"split_in_sim_min": 0.03}}) == (0.03, "")
    api = _api(store)
    api.plugin.config = {"advanced": {"panel_user_ids": ["alice"]},
                         "rebuild": {"split_in_sim_min": 0.03}}
    payload = _run(api.api_proposals_generate(FakeRequest(body={})))
    assert payload["ok"] is True
    assert payload["data"]["in_sim_min"] == 0.03 and payload["data"]["created"] == 1


def test_body_threshold_overrides_config_and_is_clamped(tmp_path):
    """body 里的 in_sim_min 优先于配置；越界钳制到 0.02~0.50 并在响应里说明。"""
    store = _tuned_store(tmp_path)
    api = _api(store)
    api.plugin.config = {"advanced": {"panel_user_ids": ["alice"]},
                         "rebuild": {"split_in_sim_min": 0.03}}
    high = _run(api.api_proposals_generate(FakeRequest(body={"in_sim_min": 0.5})))
    assert high["data"]["in_sim_min"] == 0.5 and high["data"]["created"] == 0
    clamped = _run(api.api_proposals_generate(FakeRequest(body={"in_sim_min": 9})))
    assert clamped["data"]["in_sim_min"] == RS.IN_SIM_CEIL
    assert "钳制" in clamped["data"]["in_sim_min_note"]
    low = _run(api.api_proposals_generate(FakeRequest(body={"in_sim_min": 0.001})))
    assert low["data"]["in_sim_min"] == RS.IN_SIM_FLOOR


def test_proposals_get_echoes_effective_threshold(tmp_path):
    """列表接口回显当前生效门槛，重建页据此显示为什么 0 条。"""
    store = _build(tmp_path)
    api = _api(store)
    got = _run(api.api_proposals_get(FakeRequest()))
    assert got["ok"] is True and got["data"]["in_sim_min"] == RS.IN_SIM_MIN
    api.plugin.config = {"advanced": {"panel_user_ids": ["alice"]},
                         "rebuild": {"split_in_sim_min": 0.1}}
    got = _run(api.api_proposals_get(FakeRequest()))
    assert got["data"]["in_sim_min"] == 0.1
