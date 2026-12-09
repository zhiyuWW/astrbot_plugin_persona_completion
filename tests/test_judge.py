# -*- coding: utf-8 -*-
"""裁决引擎单测：choice 两步、无授权/异常降级、启发式阈值、state 不含正文。"""
import asyncio
import json
from types import SimpleNamespace

from core.judge import JudgeEngine
from core.models import RecallCandidate


def run(coro):
    return asyncio.run(coro)


def candidate(entry_id, score, source="vector", title=None, type_id="intimate"):
    return RecallCandidate(entry_id=entry_id, score=score, source=source,
                           title=title or ("标题" + entry_id), summary="摘要" + entry_id,
                           type_id=type_id, chapter_id=type_id + "-ch")


class FakeDecision:
    def __init__(self, error=None):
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
            probs = {option: (0.9 if index == 0 else 0.05) for index, option in enumerate(options)}
            answers[head] = SimpleNamespace(choice=options[0], probability=probs[options[0]],
                                            probabilities=probs, confidence=0.9)
        return answers


CONFIG = {"judge": {"entry_threshold": 0.55, "max_entries": 2, "overall_threshold": 0.5},
          "injection": {"max_chars": 2000}}
CATALOG = {"type_catalog": [{"type_id": "intimate", "name": "亲密", "enabled": True,
                             "chapters": 1, "sections": 1, "entries": 2, "triggers": ["勾引"]},
                            {"type_id": "language", "name": "语言", "enabled": True,
                             "chapters": 1, "sections": 1, "entries": 1, "triggers": []}]}
CTX = {"umo": "umo://x", "user_text": "他说今天有点累", "allowed_types": ["*"],
       "window": {"umo": "umo://x", "kind": "private"}, "recent": ["轮1"],
       "entry_lookup": lambda entry_id: None}
CTX.update(CATALOG)


def test_choice_questions_are_choice_type():
    # 非宿主 DecisionService 的桩走 choice 旧路径；两个候选才构成一次条目题
    decision = FakeDecision()
    run(JudgeEngine(decision, CONFIG).decide(
        [candidate("c1", 0.8), candidate("c2", 0.7)], dict(CTX)))
    assert len(decision.calls) == 2
    from astrbot.core.provider.entities import DecisionChoiceQuestion
    assert isinstance(decision.calls[0]["questions"]["type_choice"], DecisionChoiceQuestion)
    assert list(decision.calls[1]["questions"]) == ["q0"]


def test_state_has_no_entry_body():
    secret = "这是一段绝不应该塞进 state 的条目全文" * 5
    decision = FakeDecision()
    ctx = dict(CTX)
    ctx["recent"] = ["上下文%d" % index + "x" * 400 for index in range(10)]
    run(JudgeEngine(decision, CONFIG).decide([candidate("c1", 0.9)], ctx))
    state = decision.calls[0]["state"]
    assert len(state["recent_turns"]) == 6
    assert all(len(turn) <= 300 for turn in state["recent_turns"])
    assert state["window"]["kind"] == "private"
    dumped = json.dumps(state, ensure_ascii=False)
    assert secret not in dumped and "text" not in state


def test_decision_error_falls_back_to_heuristic():
    decision = FakeDecision(error=RuntimeError("DecisionError: unavailable"))
    candidates = [candidate("c1", 0.70, "vector"), candidate("c2", 0.50, "vector"),
                  candidate("c3", 0.80, "fts")]
    result = run(JudgeEngine(decision, CONFIG).decide(candidates, dict(CTX)))
    assert result.degraded is True and result.provider == "heuristic"
    # v67：降级启发式按分数取至多 judge.max_entries 条（c3 0.80 → c1 0.70），保序
    assert result.selected == ["c3", "c1"] and "启发式" in result.reason


def test_no_decision_service_degrades():
    result = run(JudgeEngine(None, CONFIG).decide(
        [candidate("c1", 0.65, "fts"), candidate("c2", 0.30, "fts")], dict(CTX)))
    assert result.degraded is True and result.selected == ["c1"]


def test_heuristic_below_threshold_skips():
    result = run(JudgeEngine(None, CONFIG).decide(
        [candidate("c1", 0.4, "vector"), candidate("c2", 0.3, "fts")], dict(CTX)))
    assert result.should_inject is False and result.selected == []


def test_empty_candidates():
    result = run(JudgeEngine(None, CONFIG).decide([], dict(CTX)))
    assert result.should_inject is False and result.selected == [] and result.degraded is False


def test_heuristic_source_thresholds_select_top_k():
    """B：分档阈值（layer 0.30 / vector 0.55 / fts 0.60）后按分数直选至多 max_entries。"""
    l1, l2 = candidate("l1", 0.45, "layer"), candidate("l2", 0.35, "layer")
    for item in (l1, l2):  # v69 复审：layer 直选另需节/条目级命中
        item.layer_scores = {"type_score": 0.1, "chapter_score": 0.0,
                             "section_score": 0.6, "entry_score": 0.0}
    l3 = candidate("l3", 0.20, "layer")
    l3.layer_scores = {"type_score": 0.1, "chapter_score": 0.0,
                       "section_score": 0.6, "entry_score": 0.0}
    candidates = [l1, l2, candidate("v1", 0.60, "vector"), candidate("f1", 0.65, "fts"), l3]
    result = run(JudgeEngine(None, {"judge": {"max_entries": 3}}).decide(candidates, dict(CTX)))
    assert result.selected == ["f1", "v1", "l1"] and result.degraded is True
    picked = run(JudgeEngine(None, {"judge": {"max_entries": 5}}).decide(candidates, dict(CTX)))
    assert picked.selected == ["f1", "v1", "l1", "l2"]


def test_layer_type_only_hit_is_not_direct_selected():
    """v69 复审：只靠种类级触发词扩散的 layer 候选在降级时不得被直选（fail-closed）。"""
    weak = candidate("weak", 0.90, "layer")
    weak.layer_scores = {"type_score": 0.90, "chapter_score": 0.0,
                         "section_score": 0.0, "entry_score": 0.0}
    strong = candidate("strong", 0.70, "layer")
    strong.layer_scores = {"type_score": 0.0, "chapter_score": 0.0,
                           "section_score": 0.0, "entry_score": 0.60}
    result = run(JudgeEngine(None, {"judge": {"max_entries": 2}}).decide(
        [weak, strong], dict(CTX)))
    assert result.selected == ["strong"]
    only = run(JudgeEngine(None, {"judge": {"max_entries": 2}}).decide([weak], dict(CTX)))
    assert only.should_inject is False and only.selected == []


def test_no_authorized_types_is_no_grant_without_provider_call():
    decision = FakeDecision()
    ctx = dict(CTX)
    ctx["allowed_types"] = []
    result = run(JudgeEngine(decision, CONFIG).decide([candidate("c1", 0.8)], ctx))
    assert result.should_inject is False and result.reason.startswith("no_grant")
    assert decision.calls == []
