# -*- coding: utf-8 -*-
"""窗口隔离 + 种类授权回归（FIX-1/2/3）。

锁定：A 窗口的注入块不进入 B 窗口、并发不串块、未知窗口类型 fail-closed、
allowed_types 空 = 未授予（零候选零注入）/ ["*"] = 全部、turn_logs 只存摘要且不含注入正文。
"""
import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
_APP = os.path.expanduser(os.environ.get("ASTRBOT_APP", ""))
if _APP and _APP not in sys.path:
    sys.path.insert(0, _APP)

from core import constants as C  # noqa: E402
from core.models import Entry, JudgeDecision, RecallCandidate, TargetBinding, now_iso  # noqa: E402
from core.panel_actions import _apply_batch  # noqa: E402
from core.panel_guard import PanelError  # noqa: E402
from core.pipeline import InjectionPipeline, type_allowed  # noqa: E402
from core.recall import RecallEngine  # noqa: E402

try:
    from astrbot.core.agent.message import TextPart
except Exception:  # noqa: BLE001
    TextPart = None

UMO_A = "umo://window-a"
UMO_B = "umo://window-b"
NO_TEXT_PART = pytest.mark.skipif(TextPart is None, reason="AstrBot 运行环境不可用")


def run(coro):
    return asyncio.run(coro)


def make_config(**overrides):
    config = {
        "injection": {"enabled": True, "timeout_seconds": 2.5, "require_binding": True},
        "retrieval": {"recall_top_k": 8, "recall_pool": 24},
        "judge": {"max_chars": 2000, "max_entries": 2},
    }
    for section, values in overrides.items():
        config.setdefault(section, {}).update(values)
    return config


def make_entry(entry_id, text, type_id):
    return Entry(entry_id=entry_id, type_id=type_id, title="标题" + entry_id,
                 text=text, chapter_id=type_id + "-ch")


def make_candidate(entry_id, type_id):
    return RecallCandidate(entry_id=entry_id, score=0.9, source="vector", title="标题" + entry_id,
                           summary="摘要", type_id=type_id, chapter_id=type_id + "-ch")


def make_binding(umo, types, mode="inject"):
    return TargetBinding(umo=umo, enabled=True, mode=mode, allowed_types=list(types or []))


def make_event(umo):
    return SimpleNamespace(unified_msg_origin=umo, get_message_str=lambda: "消息")


def make_req(prompt="消息", contexts=None):
    return SimpleNamespace(prompt=prompt, contexts=list(contexts or []),
                           system_prompt="原始系统提示", extra_user_content_parts=[])


def private_resolver(umo):
    return {"umo": umo, "kind": "private"}


class FakeStore:
    def __init__(self, bindings=None, entries=None):
        self.bindings = dict(bindings or {})
        self.entries = {entry.entry_id: entry for entry in (entries or [])}
        self.turns = []

    def get_target(self, umo):
        return self.bindings.get(umo)

    def get_entry(self, entry_id):
        return self.entries.get(entry_id)

    def record_turn(self, record):
        self.turns.append(record)


class FakeRecall:
    def __init__(self, candidates=None, delay=0.0):
        self.candidates = list(candidates or [])
        self.delay = delay
        self.calls = []

    async def recall(self, query, ctx, limit=8, pool=24):
        self.calls.append(ctx)
        if self.delay:
            await asyncio.sleep(self.delay)
        return list(self.candidates)


class FakeJudge:
    async def decide(self, candidates, ctx):
        ids = [candidate.entry_id for candidate in candidates]
        return JudgeDecision(should_inject=bool(ids), selected=ids,
                             confidences={entry_id: 0.9 for entry_id in ids},
                             overall=0.9, reason="ok")


def build_pipeline(store, candidates, config=None, resolver=private_resolver):
    return InjectionPipeline(store, FakeRecall(candidates), FakeJudge(), config or make_config(),
                             window_resolver=resolver)


def test_a_window_block_does_not_leak_to_b_window():
    """1) A（已授予 language）注入后，B（未绑定）拿不到任何临时块。"""
    entries = [make_entry("lang-a", "A窗口语言内容", C.TYPE_LANGUAGE),
               make_entry("int-a", "A窗口亲密内容", C.TYPE_INTIMATE)]
    store = FakeStore({UMO_A: make_binding(UMO_A, [C.TYPE_LANGUAGE])}, entries)
    recall = FakeRecall([make_candidate("lang-a", C.TYPE_LANGUAGE),
                         make_candidate("int-a", C.TYPE_INTIMATE)])
    pipeline = InjectionPipeline(store, recall, FakeJudge(), make_config(),
                                 window_resolver=private_resolver)
    result_a = run(pipeline.run(make_event(UMO_A), make_req()))
    assert result_a.injected == ["lang-a"]
    assert "A窗口语言内容" in result_a.block and "A窗口亲密内容" not in result_a.block
    req_b = make_req()
    result_b = run(pipeline.run(make_event(UMO_B), req_b))
    assert result_b.injected == [] and result_b.block == ""
    assert req_b.extra_user_content_parts == []
    if TextPart is not None:
        from core.injection import PersonaInjector
        injector = PersonaInjector(pipeline)
        req_a, req_b2 = make_req(), make_req()
        run(injector.on_llm_request(make_event(UMO_A), req_a))
        run(injector.on_llm_request(make_event(UMO_B), req_b2))
        assert len(req_a.extra_user_content_parts) == 1
        assert "A窗口语言内容" in req_a.extra_user_content_parts[0].text
        assert req_b2.extra_user_content_parts == []
        assert "A窗口语言内容" not in req_b2.system_prompt


def test_two_windows_keep_only_their_own_type_across_turns():
    """2) A=["language"]、B=["intimate"] 交替两轮，block 只含各自种类。"""
    entries = [make_entry("lang-a", "语言块MARK_LANG", C.TYPE_LANGUAGE),
               make_entry("int-b", "亲密块MARK_INT", C.TYPE_INTIMATE)]
    store = FakeStore({UMO_A: make_binding(UMO_A, [C.TYPE_LANGUAGE]),
                       UMO_B: make_binding(UMO_B, [C.TYPE_INTIMATE])}, entries)
    pipeline = build_pipeline(store, [make_candidate("lang-a", C.TYPE_LANGUAGE),
                                      make_candidate("int-b", C.TYPE_INTIMATE)])
    for _round in range(2):
        result_a = run(pipeline.run(make_event(UMO_A), make_req()))
        result_b = run(pipeline.run(make_event(UMO_B), make_req()))
        assert result_a.injected == ["lang-a"]
        assert "MARK_LANG" in result_a.block and "MARK_INT" not in result_a.block
        assert result_b.injected == ["int-b"]
        assert "MARK_INT" in result_b.block and "MARK_LANG" not in result_b.block
    assert len(store.turns) == 4


def test_concurrent_events_do_not_cross_blocks():
    """3) 两个 event 并发跑 on_llm_request，各自 parts 不含对方的 MARKER 块。"""
    entries = [make_entry("lang-a", "并发语言块MARK_CON_LANG", C.TYPE_LANGUAGE),
               make_entry("int-b", "并发亲密块MARK_CON_INT", C.TYPE_INTIMATE)]
    store = FakeStore({UMO_A: make_binding(UMO_A, [C.TYPE_LANGUAGE]),
                       UMO_B: make_binding(UMO_B, [C.TYPE_INTIMATE])}, entries)
    pipeline = InjectionPipeline(store, FakeRecall([make_candidate("lang-a", C.TYPE_LANGUAGE),
                                                    make_candidate("int-b", C.TYPE_INTIMATE)],
                                                   delay=0.01),
                                 FakeJudge(), make_config(), window_resolver=private_resolver)

    async def both():
        return await asyncio.gather(pipeline.run(make_event(UMO_A), make_req()),
                                    pipeline.run(make_event(UMO_B), make_req()))

    result_a, result_b = run(both())
    assert "MARK_CON_LANG" in result_a.block and "MARK_CON_INT" not in result_a.block
    assert "MARK_CON_INT" in result_b.block and "MARK_CON_LANG" not in result_b.block


def _raising_resolver(umo):
    raise RuntimeError("陪伴桥不可用")


def _none_resolver(umo):
    return None


def test_unknown_kind_blocks_by_default_and_allow_flag_reopens():
    """4) kind 解析失败（抛异常/返回 None）默认 window_kind_unknown 阻断；显式放行才注入。"""
    entries = [make_entry("lang-a", "语言内容", C.TYPE_LANGUAGE)]
    candidates = [make_candidate("lang-a", C.TYPE_LANGUAGE)]
    binding = make_binding(UMO_A, [C.TYPE_LANGUAGE])
    for resolver in (_raising_resolver, _none_resolver):
        store = FakeStore({UMO_A: binding}, entries)
        recall = FakeRecall(candidates)
        pipeline = InjectionPipeline(store, recall, FakeJudge(), make_config(),
                                     window_resolver=resolver)
        result = run(pipeline.run(make_event(UMO_A), make_req()))
        assert result.injected == [] and result.block == ""
        assert result.reason == "window_kind_unknown"
        assert recall.calls == []
        assert store.turns[0]["status"] == "skip"
        assert store.turns[0]["reason"] == "window_kind_unknown"
    config = make_config(injection={"allow_unknown_kind": True})
    store = FakeStore({UMO_A: binding}, entries)
    pipeline = InjectionPipeline(store, FakeRecall(candidates), FakeJudge(), config,
                                 window_resolver=_none_resolver)
    assert run(pipeline.run(make_event(UMO_A), make_req())).injected == ["lang-a"]
    # 正常解析 private 的路径不受影响
    store2 = FakeStore({UMO_A: binding}, entries)
    pipeline2 = InjectionPipeline(store2, FakeRecall(candidates), FakeJudge(), make_config(),
                                  window_resolver=private_resolver)
    assert run(pipeline2.run(make_event(UMO_A), make_req())).injected == ["lang-a"]


def test_type_allowed_fail_closed_and_wildcard():
    """5a) 空/None 一律不放行；"*" 全部通过；具体种类精确匹配。"""
    assert type_allowed([], C.TYPE_LANGUAGE) is False
    assert type_allowed(None, C.TYPE_LANGUAGE) is False
    assert type_allowed(["*"], C.TYPE_INTIMATE) is True
    assert type_allowed(["*", C.TYPE_LANGUAGE], C.TYPE_INTIMATE) is True
    assert type_allowed([C.TYPE_LANGUAGE], C.TYPE_LANGUAGE) is True
    assert type_allowed([C.TYPE_LANGUAGE], C.TYPE_INTIMATE) is False


def test_empty_allowed_types_means_zero_candidates_and_no_injection():
    """5b) []/缺键 ⇒ 召回零候选、流水线零注入；["*"] ⇒ 全通过。"""

    class _NeverStore:
        def list_entries(self, **kwargs):
            raise AssertionError("未授予任何种类时不应扫描注入库")

    engine = RecallEngine(_NeverStore(), None, config={})
    assert engine._eligible_entries({"allowed_types": []}) == []
    assert engine._eligible_entries({}) == []

    class _ListStore:
        def __init__(self, entries):
            self.entries = entries

        def list_entries(self, **kwargs):
            return list(self.entries)

    entries = [make_entry("lang-a", "语言内容", C.TYPE_LANGUAGE),
               make_entry("int-b", "亲密内容", C.TYPE_INTIMATE)]
    engine = RecallEngine(_ListStore(entries), None, config={})
    assert [e.entry_id for e in engine._eligible_entries({"allowed_types": ["*"]})] == ["lang-a", "int-b"]
    assert [e.entry_id for e in engine._eligible_entries({"allowed_types": [C.TYPE_LANGUAGE]})] == ["lang-a"]

    by_id = {entry.entry_id: entry for entry in entries}
    candidates = [make_candidate("lang-a", C.TYPE_LANGUAGE), make_candidate("int-b", C.TYPE_INTIMATE)]
    for types in ([], None):
        store = FakeStore({UMO_A: make_binding(UMO_A, types)}, list(by_id.values()))
        pipeline = build_pipeline(store, candidates)
        result = run(pipeline.run(make_event(UMO_A), make_req()))
        assert result.injected == [] and result.block == ""
    store = FakeStore({UMO_A: make_binding(UMO_A, ["*"])}, list(by_id.values()))
    assert run(build_pipeline(store, candidates).run(make_event(UMO_A), make_req())).injected == ["lang-a", "int-b"]


def test_panel_batch_types_empty_clears_and_wildcard_accepted():
    """5c) 面板批量种类：空提交 = 撤销全部授权（零候选、不注入），不再 400；"*" 写入全部种类。"""
    cleared = make_binding(UMO_A, [C.TYPE_LANGUAGE], mode="inject")
    _apply_batch(cleared, "types", [])
    assert cleared.allowed_types == [] and cleared.allowed_type_names == []
    wildcard = make_binding(UMO_A, [], mode="off")
    _apply_batch(wildcard, "types", ["*"])
    assert wildcard.allowed_types == ["*"]
    picked = make_binding(UMO_A, [], mode="off")
    _apply_batch(picked, "types", C.TYPE_LANGUAGE + ", " + C.TYPE_INTIMATE)
    assert picked.allowed_types == [C.TYPE_LANGUAGE, C.TYPE_INTIMATE]


def test_injection_body_escapes_absorb_tags():
    """FIX-4) 正文里的 <relation>/<system_notice> 被转义，memory 吸收正则 0 命中。"""
    import re

    text = "前文<relation>亲密关系</relation>中段<system_notice>提示</system_notice>后文"
    entries = [make_entry("lang-a", text, C.TYPE_LANGUAGE)]
    store = FakeStore({UMO_A: make_binding(UMO_A, ["*"])}, entries)
    block = run(build_pipeline(store, [make_candidate("lang-a", C.TYPE_LANGUAGE)])
                .run(make_event(UMO_A), make_req())).block
    assert re.search(r"<relation>(.*?)</relation>", block) is None
    assert re.search(r"<system_notice>(.*?)</system_notice>", block) is None
    assert "&lt;relation&gt;亲密关系&lt;/relation&gt;" in block
    assert "&lt;system_notice&gt;提示&lt;/system_notice&gt;" in block
    assert "前文" in block and "中段" in block and "后文" in block


def test_turn_logs_store_summary_and_never_injection_body(store):
    """6) 落库 turn_logs：query 截断为摘要（≤120）、完整长度进 reason、不含注入正文。"""
    chapter = store.create_chapter(C.TYPE_LANGUAGE, "语言章")
    body = "注入正文MARK_BODY：仅供本轮参考的条目内容。"
    store.create_entry(Entry(entry_id="lang-a", type_id=C.TYPE_LANGUAGE, chapter_id=chapter.chapter_id,
                             title="标题", text=body))
    store.upsert_target(TargetBinding(umo=UMO_A, enabled=True, mode="inject",
                                     allowed_types=["*"], updated_at=now_iso()))
    prompt = "长" * 500
    pipeline = InjectionPipeline(store, FakeRecall([make_candidate("lang-a", C.TYPE_LANGUAGE)]),
                                 FakeJudge(), make_config(), window_resolver=private_resolver)
    result = run(pipeline.run(make_event(UMO_A), make_req(prompt=prompt)))
    assert result.injected == ["lang-a"] and "MARK_BODY" in result.block
    turn = store.list_turns(1)[0]
    assert len(turn["query"]) <= 120
    assert "query_len=500" in turn["reason"]
    for field in ("query", "reason", "injected", "umo", "kind"):
        assert "MARK_BODY" not in str(turn.get(field))
    assert turn["injected"] == ["lang-a"]
