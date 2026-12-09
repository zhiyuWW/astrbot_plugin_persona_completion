# -*- coding: utf-8 -*-
"""v75 召回回归修复单测：A digest 扩展恢复 / B 长 query 词法召回 / C forced_top1 下限 / D 跳过原因码。"""
import asyncio
from types import SimpleNamespace

from core import scene_digest as SD
from core import query_build as QB
from core import reasoning_ctx
from core import judge_choice as J
from core.models import Entry, JudgeDecision, RecallCandidate, TargetBinding
from core.pipeline import InjectionPipeline
from core.recall import RecallEngine

UMO = "webchat:FriendMessage:recall-fix"


def run(coro):
    return asyncio.run(coro)


def _entry(entry_id="e1", text="先安抚情绪，再推进话题。"):
    return Entry(entry_id=entry_id, type_id="intimate", chapter_id="intimate-a1",
                 title="标题", text=text, summary=text[:20], status="active", role="body")


class FakeStore:
    def __init__(self, entries, vectors=None):
        self.entries, self.vectors = list(entries), dict(vectors or {})
        self.triggers = {}

    def trigger_maps(self):
        return self.triggers

    def list_entries(self, type_id=None, chapter_id=None, keyword=None, status="active",
                     limit=None, offset=0):
        return [entry for entry in self.entries if entry.status == status]

    def get_entry_embeddings(self, model):
        return dict(self.vectors)


class FakeEmbedder:
    available = True
    model_name = "fake"

    def __init__(self, vector):
        self.vector = list(vector)

    def model_key(self):
        return self.model_name

    async def embed(self, texts):
        return [list(self.vector)]


class FakeRecall:
    def __init__(self, candidates=None):
        self.candidates, self.calls = list(candidates or []), []
        self.vector_skip, self.vector_dim_mismatch = "", 0

    async def recall(self, query, ctx, limit=8, pool=24):
        self.calls.append({"query": query, "ctx": ctx})
        return list(self.candidates)


class FakeJudge:
    def __init__(self, decision=None):
        self.decision = decision or JudgeDecision()

    async def decide(self, candidates, ctx):
        return self.decision


def _config():
    return {"injection": {"enabled": True, "timeout_seconds": 2.5, "require_binding": True,
                          "allow_unknown_kind": True},
            "retrieval": {"recall_top_k": 8, "recall_pool": 24},
            "judge": {"max_chars": 2000, "max_entries": 2}}


def _bind(store):
    store.upsert_target(TargetBinding(umo=UMO, enabled=True, mode="inject",
                                      allowed_types=["*"], updated_at="2026-01-01T00:00:00Z"))


def _put_digest(store, scene, forecast, turns_seen=3, source="cot"):
    SD.ensure_table(store)
    with store.transaction():
        store._conn.execute(
            "INSERT OR REPLACE INTO window_digests(umo,scene,forecast,intent,approach,source,"
            "turns_seen,created_ts,updated_ts) VALUES(?,?,?,?,?,?,?,?,?)",
            (UMO, scene, forecast, "轻声细语", "先安抚再追问", source, turns_seen,
             "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))


def _pipeline(store, recall, judge):
    return InjectionPipeline(store, recall, judge, _config(),
                             window_resolver=lambda umo: {"umo": umo, "kind": "private"})


# ---------------------------------------------------------------- A：扩展段恢复
def test_digest_extension_enters_query_when_reasoning_off(store):
    """reasoning.enabled=false（默认）时 window_digests 的扩展段仍进召回 query（<=150 字）。"""
    SD.reset_state()
    _bind(store)
    store.create_entry(_entry())
    _put_digest(store, "她刚洗完澡在擦头发", "她可能会问他要不要一起看电影")
    recall = FakeRecall([RecallCandidate(entry_id="e1", score=0.9, source="layer", title="标题",
                                         summary="摘要", type_id="intimate",
                                         chapter_id="intimate-a1")])
    judge = FakeJudge(JudgeDecision(should_inject=True, selected=["e1"],
                                    confidences={"e1": 0.9}, overall=0.9, reason="ok"))
    event = SimpleNamespace(unified_msg_origin=UMO, get_message_str=lambda: "她回来了")
    req = SimpleNamespace(prompt="她回来了", contexts=[])
    result = run(_pipeline(store, recall, judge).run(event, req))
    query = recall.calls[0]["query"]
    assert query.startswith("她回来了\n") and "【场景】" in query
    assert "她刚洗完澡在擦头发" in query and "她可能会问" in query
    assert len(query) <= 2000 and len(query) - len("她回来了") - 1 <= 150
    assert result.injected == ["e1"]


# ---------------------------------------------------------------- B：长 query 词法召回
def test_long_query_lexical_recall_without_extension():
    """不依赖 digest 扩展：长文本里只要有一段与库主题相近，bigram 路仍能召回 >=1 条。"""
    entry = _entry("e1", "他说自己今天很累，我先安抚情绪，再慢慢把话题推进到明天见面。")
    filler = "今天天气不错我们聊了很多别的事情" * 18
    query = filler + "\n" + "他说自己今天很累，先安抚情绪再推进话题"
    engine = RecallEngine(FakeStore([entry]), None, config={"retrieval": {}})
    result = run(engine.recall(query, {"allowed_types": ["intimate"]}, limit=5, pool=10))
    assert result and any(cand.source == "fts" for cand in result)
    assert max(cand.score for cand in result) > 0.3


# ---------------------------------------------------------------- C：forced_top1 下限
def test_forced_top1_below_floor_returns_empty():
    entry = _entry()
    candidates = [RecallCandidate(entry_id="e1", score=0.2, source="layer", title="标题",
                                  summary="摘要", type_id="intimate", chapter_id="intimate-a1")]
    ctx = {"window": {"umo": UMO, "kind": "private"}, "user_text": "x", "allowed_types": ["*"],
           "entry_lookup": lambda entry_id: entry}
    ctx.update(J.build_catalog(FakeStore([entry])))
    chosen, skipped = J.fill_by_budget([("e1", 0.2)], candidates, lambda _eid: entry, ctx,
                                       _config(), 2000)
    assert chosen == []
    assert any(item["reason"] == "forced_top1_floor" for item in skipped)


# ---------------------------------------------------------------- D：跳过原因码
def _warnings(monkeypatch):
    from core import recall as recall_mod
    recall_mod.reset_warn_codes()  # 模块级告警去重状态：每个用例从零开始
    seen = []
    monkeypatch.setattr(recall_mod.logger, "warning",
                        lambda message, *args: seen.append(message % args if args else message))
    return seen


def test_vector_skip_codes_logged_without_query_text(monkeypatch):
    warnings = _warnings(monkeypatch)
    engine = RecallEngine(FakeStore([_entry()]), None, config={"retrieval": {}})
    run(engine.recall("一些不该出现在日志里的查询正文", {"allowed_types": ["intimate"]}))
    assert engine.vector_skip == "no_embedder"
    assert any("recall_skip:no_embedder" in text for text in warnings)
    assert all("查询正文" not in text for text in warnings)
    from core import recall as recall_mod
    run(engine.recall("第二次请求的查询正文", {"allowed_types": ["intimate"]}))
    assert len([text for text in warnings if "recall_skip:no_embedder" in text]) == 1
    assert recall_mod._WARN_CODES.get("no_embedder") == 2  # 后续只计数、不再记 WARN
    assert all("查询正文" not in text for text in warnings)
    store = FakeStore([_entry()], {"e1": [1.0, 0.0]})
    engine = RecallEngine(store, FakeEmbedder([1.0, 0.0, 0.0]), config={"retrieval": {}})
    run(engine.recall("另一段查询正文", {"allowed_types": ["intimate"]}))
    assert engine.vector_skip == "dim_mismatch" and engine.vector_dim_mismatch == 1
    assert any("recall_skip:dim_mismatch" in text for text in warnings)
    assert all("查询正文" not in text for text in warnings)


def test_pipeline_reason_translates_recall_skip(store):
    _bind(store)
    store.create_entry(_entry())
    recall = FakeRecall([])
    recall.vector_skip = "no_embedder"
    event = SimpleNamespace(unified_msg_origin=UMO, get_message_str=lambda: "她回来了")
    req = SimpleNamespace(prompt="她回来了", contexts=[])
    result = run(_pipeline(store, recall, FakeJudge()).run(event, req))
    assert "recall_skip:no_embedder" in result.reason
    assert store.list_turns(limit=1) and "recall_skip:no_embedder" in (store.list_turns(limit=1)[0].get("reason") or "")

# ------------------------------------------------- P1-1：注入路径零写事务
def test_stored_extension_never_opens_write_transaction(store, monkeypatch):
    """stored_extension 走只读分支：一旦调用 store.transaction 即断言失败；表缺失也 fail-open。"""
    SD.reset_state()
    _put_digest(store, "她刚洗完澡在擦头发", "她可能会问他要不要一起看电影")

    def _boom(*_args, **_kwargs):
        raise AssertionError("注入热路径不得发起写事务（BEGIN IMMEDIATE）")

    monkeypatch.setattr(store, "transaction", _boom)
    extension, diag = SD.stored_extension(store, _config(), UMO)
    assert "【场景】" in extension and "她刚洗完澡" in extension
    assert diag["scene_source"] == "cot"
    SD.reset_state()
    store._conn.execute("DROP TABLE window_digests")  # 表缺失：只读查询失败也必须 fail-open
    extension, diag = SD.stored_extension(store, _config(), UMO)
    assert extension == "" and diag["scene_source"] == "none"


# ------------------------------------------------- 过期/超龄不产出扩展
def test_stored_extension_empty_when_digest_aged_out(store):
    """turns_seen 落后超过 max_age_turns 后不产出扩展（旧行超龄失效）。"""
    SD.reset_state()
    _put_digest(store, "她刚洗完澡在擦头发", "她可能会问他要不要一起看电影", turns_seen=1)
    config = {"scene": {"max_age_turns": 1}}
    first, _ = SD.stored_extension(store, config, UMO)    # age=0
    second, _ = SD.stored_extension(store, config, UMO)   # age=1（仍在上限内）
    third, diag = SD.stored_extension(store, config, UMO)  # age=2 > 1：超龄
    assert first and second
    assert third == "" and diag["digest_age_turns"] == 2


# ------------------------------------------------- P2-4：compose 显式 fail-open
def test_compose_extension_fail_open_when_digest_raises(monkeypatch):
    """stored_extension 抛异常时 compose_extension 返回空串且不抛（query 退回用户原文）。"""
    def _boom(*_args, **_kwargs):
        raise RuntimeError("模拟 window_digests 读取异常")

    monkeypatch.setattr(SD, "stored_extension", _boom)
    extension, diag = QB.compose_extension(object(), {"reasoning": {"enabled": False}}, UMO)
    assert extension == ""
    assert diag["extension_source"] == "none" and diag["extension_chars"] == 0


# ------------------------------------------------- reasoning 后缀优先于 digest
def test_reasoning_suffix_preferred_over_digest(store):
    """reasoning.enabled=true 且后缀非空时用 reasoning 后缀，digest 兜底不生效。"""
    SD.reset_state()
    reasoning_ctx.reset_state()
    _put_digest(store, "她刚洗完澡在擦头发", "她可能会问他要不要一起看电影")
    config = {"reasoning": {"enabled": True}}
    captured = reasoning_ctx.capture(
        UMO, SimpleNamespace(reasoning_content="她打算先问他要不要一起看电影"), config)
    reasoning_ctx.begin_turn(UMO, config)
    extension, diag = QB.compose_extension(store, config, UMO)
    assert captured and extension == "她打算先问他要不要一起看电影"
    assert diag["extension_source"] == "reasoning" and "【场景】" not in extension
    reasoning_ctx.reset_state()

