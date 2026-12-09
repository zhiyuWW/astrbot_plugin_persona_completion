# -*- coding: utf-8 -*-
"""v31 两步 choice 裁决 / 注入预算 / 机械思维链单测。"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from core import judge_choice as J
from core.cot_mech import build_block
from core.models import Entry, RecallCandidate, TargetBinding, content_hash, now_iso
from core.judge import JudgeEngine


def run(coro):
    return asyncio.run(coro)


def cand(entry_id, type_id="intimate", chapter_id="intimate-a1", score=0.8, section_id=""):
    return RecallCandidate(entry_id=entry_id, score=score, source="vector", title="标题" + entry_id,
                           summary="摘要" + entry_id, type_id=type_id, chapter_id=chapter_id,
                           section_id=section_id)


def config(**kw):
    base = {"judge": {"entry_threshold": 0.55, "max_entries": 8, "overall_threshold": 0.5},
            "injection": {"cot_format": True, "max_chars": 2000}}
    for section, values in kw.items():
        base.setdefault(section, {}).update(values)
    return base


def seed(store, entry_id, text, title="标题", chapter_id="intimate-a1", type_id="intimate",
         section_id="", chapter_title="夜聊", chapter_order=0):
    store.create_chapter(type_id, chapter_title, order=chapter_order, chapter_id=chapter_id)
    if section_id:
        from core.models import Section
        store.upsert_section(Section(section_id=section_id, chapter_id=chapter_id,
                                     title="节" + section_id, sort_order=0))
    entry = Entry(entry_id=entry_id, type_id=type_id, chapter_id=chapter_id,
                  section_id=section_id, title=title, text=text, summary="",
                  content_hash=content_hash(text), created_at=now_iso(), updated_at=now_iso())
    store.create_entry(entry)
    return entry


def make_ctx(store, allowed=("*",), user_text="他说今天有点累"):
    ctx = {"window": {"umo": "umo://x", "kind": "private"}, "user_text": user_text,
           "recent": ["轮1", "轮2"], "allowed_types": list(allowed),
           "entry_lookup": store.get_entry}
    ctx.update(J.build_catalog(store))
    return ctx


class FakeChoice:
    """假 choice provider：第一步按 type_pick，第二步按 entry_probs 给概率。"""

    def __init__(self, type_pick=None, entry_probs=None, type_probs=None, error=None):
        self.type_pick = type_pick
        self.entry_probs = dict(entry_probs or {})
        self.type_probs = dict(type_probs or {})
        self.error = error
        self.calls = []

    async def ask(self, questions, state=None, provider_id=None):
        self.calls.append({"questions": dict(questions), "state": state,
                           "provider_id": provider_id})
        if self.error is not None:
            raise self.error
        answers = {}
        for head, question in questions.items():
            options = list(question.criteria)
            if head == "type_choice":
                pick = self.type_pick or options[0]
                raw = {option: self.type_probs.get(option, 0.05) for option in options}
                if pick in raw:
                    raw[pick] = max(raw.get(pick, 0.0), 0.9)
            else:
                raw = {option: self.entry_probs.get(option, 0.1) for option in options}
                pick = max(raw, key=raw.get)
            probs = {option: round(max(0.0, min(1.0, value)), 4) for option, value in raw.items()}
            answers[head] = SimpleNamespace(choice=pick, probability=probs.get(pick, 0.0),
                                            probabilities=probs, confidence=0.9)
        return answers


# ---------------------------------------------------------------- 预算口径
def test_budget_prefers_inject_key():
    assert J.budget_spec({"injection": {"max_chars": 1200}, "judge": {"max_chars": 2000}}) == (1200, "injection.max_chars")


def test_budget_falls_back_to_legacy_when_new_missing():
    assert J.budget_spec({"judge": {"max_chars": 777}}) == (777, "judge.max_chars")
    assert J.budget_spec({}) == (5000, "default")


def test_budget_migrates_customized_legacy_value():
    got = J.budget_spec({"injection": {"max_chars": 5000}, "judge": {"max_chars": 3000}})
    assert got == (3000, "judge.max_chars(migrated)")


def test_budget_clamps_to_bounds():
    assert J.budget_spec({"injection": {"max_chars": 10}})[0] == J.BUDGET_MIN
    assert J.budget_spec({"injection": {"max_chars": 999999}})[0] == J.BUDGET_MAX


# ---------------------------------------------------------------- 第一步
def test_type_options_only_authorized_and_enabled(store):
    ctx = J.build_catalog(store)
    options = J.type_options(ctx["type_catalog"], ["*"])
    assert {option[0] for option in options} == {"intimate", "language"}
    only = J.type_options(ctx["type_catalog"], ["intimate"])
    assert [option[0] for option in only] == ["intimate"]
    assert J.type_options(ctx["type_catalog"], []) == []


def test_no_grant_when_no_authorized_type(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    fake = FakeChoice()
    result = run(J.decide_two_step(fake, [cand("intimate-a1-0001")],
                                   make_ctx(store, allowed=[]), config(), fake.ask))
    assert result.should_inject is False and result.reason.startswith("no_grant")
    assert fake.calls == []


def test_two_step_selects_by_probability(store):
    seed(store, "intimate-a1-0001", "第一段正文：夜里可以轻一点说话。")
    seed(store, "intimate-a1-0002", "第二段正文：先安抚情绪再推进话题。")
    fake = FakeChoice(entry_probs={"intimate-a1-0001": 0.9, "intimate-a1-0002": 0.4})
    judge = JudgeEngine(fake, config())
    result = run(judge.decide([cand("intimate-a1-0001"), cand("intimate-a1-0002")], make_ctx(store)))
    assert result.should_inject is True
    assert result.selected == ["intimate-a1-0001"]
    assert result.diagnostics["mode"] == "choice"
    assert result.diagnostics["type_id"] == "intimate"
    assert result.diagnostics["batches"] == 1 and result.diagnostics["questions"] == 2
    assert result.diagnostics["duration_ms"] >= 0
    assert result.diagnostics["budget_chars"] == 2000
    assert all(item["reason"] in ("low_probability", "over_budget", "max_entries", "forced_top1",
                                  "batch_cap", "payload_cap") for item in result.diagnostics["skipped"])
    # 两步各一次 provider 调用
    assert len(fake.calls) == 2


def test_step1_choice_not_allowed_is_no_grant(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    fake = FakeChoice(type_pick="not-a-type")
    result = run(J.decide_two_step(fake, [cand("intimate-a1-0001")], make_ctx(store),
                                   config(), fake.ask))
    assert result.reason == "no_grant:choice_not_allowed"


def test_provider_error_degrades_to_heuristic(store):
    fake = FakeChoice(error=RuntimeError("boom"))
    result = run(JudgeEngine(fake, config()).decide([cand("intimate-a1-0001", score=0.9)], make_ctx(store)))
    assert result.degraded is True and result.provider == "heuristic"


def test_type_fallback_when_chosen_type_has_no_candidates(store):
    """C：第一步选中的类型在召回池为空 ⇒ 按第一步分数回退下一个有候选的类型。"""
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    fake = FakeChoice(type_pick="language",
                      type_probs={"language": 0.9, "intimate": 0.6})  # 候选池只有 intimate 条目
    result = run(JudgeEngine(fake, config()).decide(
        [cand("intimate-a1-0001", score=0.9)], make_ctx(store)))
    assert result.should_inject is True
    assert result.selected == ["intimate-a1-0001"]
    assert result.diagnostics["type_fallback"]["to"] == "intimate"


def test_type_fallback_below_probability_floor_is_fail_closed(store):
    """v69 复审：回退种类第一步概率低于下限 ⇒ 不注入（type_no_candidates）。"""
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    fake = FakeChoice(type_pick="language")  # intimate 的第一步概率默认 0.05 < 0.15
    result = run(J.decide_two_step(fake, [cand("intimate-a1-0001")],
                                   make_ctx(store), config(), fake.ask))
    assert result.should_inject is False
    assert result.reason.startswith("type_no_candidates")


def test_type_no_candidates_when_no_type_has_pool(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    fake = FakeChoice(type_pick="language")
    result = run(J.decide_two_step(fake, [cand("manga-0001", type_id="manga")],
                                   make_ctx(store), config(), fake.ask))
    assert result.should_inject is False
    assert result.reason.startswith("type_no_candidates")


# ---------------------------------------------------------------- payload 不含正文
def test_payload_contains_no_entry_body(store):
    secret = "这是一段绝不应该出现在裁决请求里的条目正文" * 3
    seed(store, "intimate-a1-0001", secret, title="秘密标题")
    seed(store, "intimate-a1-0002", "第二条正文。", title="普通标题")
    fake = FakeChoice()
    run(J.decide_two_step(fake, [cand("intimate-a1-0001"), cand("intimate-a1-0002")],
                          make_ctx(store), config(), fake.ask))
    entry_calls = [call for call in fake.calls if "type_choice" not in call["questions"]]
    assert entry_calls, "第二步 choice 问题必须发出"
    payload = J.serialize_payload(entry_calls[0]["questions"], entry_calls[0]["state"])
    assert secret not in payload
    assert "绝不应该出现在裁决请求里" not in payload
    assert "秘密标题" in payload  # 标题/触发词/字数允许出现


# ---------------------------------------------------------------- 分批/上限
def test_plan_batches_splits_at_255_and_caps_16():
    many = [cand("e%04d" % index, chapter_id="ch%d" % (index // 200)) for index in range(600)]
    groups, skipped = J.plan_batches(many)
    assert len(groups) == 3 and all(len(group) <= 255 for group in groups)
    assert skipped == []
    chapters = [cand("f%03d" % index, chapter_id="ch%d" % index) for index in range(20)]
    groups, skipped = J.plan_batches(chapters)
    assert len(groups) == J.MAX_QUESTIONS
    assert len(skipped) == 4 and all(item["reason"] == "batch_cap" for item in skipped)


# ---------------------------------------------------------------- 装填硬约束
def test_forced_top1_when_all_below_threshold(store):
    # v73：全部低于阈值时走 forced_top1；v75 起仍要求最高分 >= max(0.30, threshold*0.6)
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    seed(store, "intimate-a1-0002", "先安抚情绪再推进话题。")
    fake = FakeChoice(entry_probs={"intimate-a1-0001": 0.40, "intimate-a1-0002": 0.01})
    result = run(JudgeEngine(fake, config()).decide(
        [cand("intimate-a1-0001"), cand("intimate-a1-0002")], make_ctx(store)))
    assert result.selected == ["intimate-a1-0001"]
    assert any(item["reason"] == "forced_top1" for item in result.diagnostics["skipped"])


def test_forced_top1_floor_blocks_low_score_injection(store):
    """v75：最高分低于 max(0.30, entry_threshold*0.6) 时不再强选，本轮不注入并记原因码。"""
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    seed(store, "intimate-a1-0002", "先安抚情绪再推进话题。")
    fake = FakeChoice(entry_probs={"intimate-a1-0001": 0.02, "intimate-a1-0002": 0.02})
    result = run(JudgeEngine(fake, config()).decide(
        [cand("intimate-a1-0001"), cand("intimate-a1-0002")], make_ctx(store)))
    assert result.should_inject is False and result.selected == []
    assert "forced_top1_floor" in result.reason
    assert any(item["reason"] == "forced_top1_floor" for item in result.diagnostics["skipped"])


def test_v78_forced_top1_floor_formula_at_entry_threshold_045(store):
    """v78：entry_threshold=0.45 ⇒ 下限 max(0.30, 0.45*0.6)=0.30；0.29 不注入、0.30 保底选中。"""
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    seed(store, "intimate-a1-0002", "先安抚情绪再推进话题。")
    cfg = config(judge={"entry_threshold": 0.45, "max_entries": 2})
    low = run(JudgeEngine(FakeChoice(entry_probs={"intimate-a1-0001": 0.29,
                                                  "intimate-a1-0002": 0.28}), cfg)
              .decide([cand("intimate-a1-0001"), cand("intimate-a1-0002")], make_ctx(store)))
    floor = next(item for item in low.diagnostics["skipped"]
                 if item["reason"] == "forced_top1_floor")
    assert low.should_inject is False and floor["floor"] == pytest.approx(0.30)
    edge = run(JudgeEngine(FakeChoice(entry_probs={"intimate-a1-0001": 0.30,
                                                   "intimate-a1-0002": 0.05}), cfg)
               .decide([cand("intimate-a1-0001"), cand("intimate-a1-0002")], make_ctx(store)))
    assert edge.selected == ["intimate-a1-0001"]


def test_v78_entry_threshold_045_fills_two_of_three(store):
    """v78：概率 [0.49,0.46,0.24] + entry_threshold=0.45 ⇒ 选前两条，0.24 记 low_probability。"""
    for index in range(3):
        seed(store, "intimate-a1-000%d" % (index + 1), "第%d段正文：语气轻一点。" % index)
    cfg = config(judge={"entry_threshold": 0.45, "max_entries": 2,
                        "diversity": {"temperature": 0, "band": 0.12,
                                      "chapter_penalty": 0, "seed": 0}})
    fake = FakeChoice(entry_probs={"intimate-a1-0001": 0.49,
                                   "intimate-a1-0002": 0.46,
                                   "intimate-a1-0003": 0.24})
    result = run(JudgeEngine(fake, cfg).decide(
        [cand("intimate-a1-0001"), cand("intimate-a1-0002"), cand("intimate-a1-0003")],
        make_ctx(store)))
    assert set(result.selected) == {"intimate-a1-0001", "intimate-a1-0002"}
    skipped = {item["entry_id"]: item["reason"] for item in result.diagnostics["skipped"]}
    assert skipped.get("intimate-a1-0003") in ("low_probability", "max_entries")


def test_over_budget_skip_when_nothing_fits(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。" * 10)
    result = run(JudgeEngine(FakeChoice(entry_probs={"intimate-a1-0001": 0.9}),
                             config(judge={"entry_threshold": 0.2},
                                    injection={"max_chars": 200}))
                 .decide([cand("intimate-a1-0001", score=0.9)], make_ctx(store)))
    if not result.selected:
        assert any(item["reason"] == "over_budget" for item in result.diagnostics["skipped"])


def test_max_entries_cap(store):
    for index in range(3):
        seed(store, "intimate-a1-000%d" % (index + 1), "第%d段正文：语气轻一点。" % index)
    fake = FakeChoice(entry_probs={"intimate-a1-000%d" % (index + 1): 0.9 for index in range(3)})
    result = run(JudgeEngine(fake, config(judge={"max_entries": 2}))
                 .decide([cand("intimate-a1-000%d" % (index + 1)) for index in range(3)], make_ctx(store)))
    assert len(result.selected) == 2


# ---------------------------------------------------------------- 机械 CoT
def test_mechanical_block_orders_chapter_section_entry(store):
    seed(store, "intimate-a1-0001", "甲正文", chapter_id="intimate-a1", section_id="intimate-a1-s1",
         chapter_title="第一章")
    seed(store, "intimate-a2-0001", "乙正文", chapter_id="intimate-a2",
         chapter_title="第二章", chapter_order=1)
    ctx = make_ctx(store)
    injected, block, diag = build_block(
        ["intimate-a2-0001", "intimate-a1-0001"],
        [cand("intimate-a1-0001"), cand("intimate-a2-0001", chapter_id="intimate-a2")],
        store.get_entry, ctx, config(), 2000)
    assert set(injected) == {"intimate-a1-0001", "intimate-a2-0001"}
    assert block.index("甲正文") < block.index("乙正文")
    assert "【章：第一章】" in block and "【章：第二章】" in block
    assert len(block) <= 2000 and diag["entries"] == 2


def test_mechanical_block_respects_budget(store):
    seed(store, "intimate-a1-0001", "长正文" * 400)
    ctx = make_ctx(store)
    _injected, block, _diag = build_block(["intimate-a1-0001"], [cand("intimate-a1-0001")],
                                          store.get_entry, ctx, config(injection={"max_chars": 300}), 300)
    assert len(block) <= 300


def test_pipeline_mechanical_cot_never_calls_llm(store, monkeypatch):
    from core.pipeline import InjectionPipeline
    from core.recall import RecallEngine

    class FakeRecall:
        async def recall(self, query, ctx, limit=8, pool=24):
            return [cand("intimate-a1-0001", score=1.0)]

    seed(store, "intimate-a1-0001", "夜里可以轻一点说话，先安抚情绪。")
    store.upsert_target(TargetBinding(umo="umo://x", enabled=True, mode="inject",
                                      allowed_types=["*"], updated_at=now_iso()))
    fake = FakeChoice()
    pipeline_config = config(injection={"enabled": True, "allow_unknown_kind": True,
                                       "timeout_seconds": 5})
    pipeline = InjectionPipeline(store, FakeRecall(), JudgeEngine(fake, pipeline_config),
                                 pipeline_config)
    touched = []

    def provider_getter():
        touched.append(1)
        raise AssertionError("注入路径不允许解析文本 provider")

    pipeline.cot_provider = provider_getter
    event = SimpleNamespace(unified_msg_origin="umo://x", get_message_str=lambda: "他说今天有点累")
    req = SimpleNamespace(prompt="他说今天有点累", contexts=[], extra_user_content_parts=[])
    result = run(pipeline.run(event, req))
    assert result.injected == ["intimate-a1-0001"]
    assert touched == [] and len(fake.calls) == 1  # 单种类免问，渲染零 provider
    assert "【章：" in result.block and "情境/触发" not in result.block
