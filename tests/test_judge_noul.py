# -*- coding: utf-8 -*-
"""v67 第一步 noul 种类选择 / 单候选直采 / 降级启发式多选单测。

noul 通道只对宿主 DecisionService / DecisionProvider 生效；测试桩与自定义对象仍走 choice
旧路径（既有用例锁死），故这里用 DecisionService 子类冒充宿主门面。
"""
import asyncio
from types import SimpleNamespace

from astrbot.core.provider.decision import DecisionService
from astrbot.core.provider.entities import DecisionBooleanAnswer, DecisionBooleanQuestion

from core import judge_choice as J
from core import judge_type as T
from core.judge import JudgeEngine
from core.models import Entry, RecallCandidate, content_hash, now_iso


def run(coro):
    return asyncio.run(coro)


def cand(entry_id, type_id="intimate", chapter_id="intimate-a1", score=0.8, source="vector"):
    return RecallCandidate(entry_id=entry_id, score=score, source=source, title="标题" + entry_id,
                           summary="摘要" + entry_id, type_id=type_id, chapter_id=chapter_id)


def config(**kw):
    base = {"judge": {"entry_threshold": 0.55, "max_entries": 8, "overall_threshold": 0.5},
            "injection": {"cot_format": True, "max_chars": 2000}}
    for section, values in kw.items():
        base.setdefault(section, {}).update(values)
    return base


def seed(store, entry_id, text, type_id="intimate", chapter_id="intimate-a1", title="标题"):
    store.create_chapter(type_id, "夜聊", order=0, chapter_id=chapter_id)
    entry = Entry(entry_id=entry_id, type_id=type_id, chapter_id=chapter_id, section_id="",
                  title=title, text=text, summary="", content_hash=content_hash(text),
                  created_at=now_iso(), updated_at=now_iso())
    store.create_entry(entry)
    return entry


def make_ctx(store, allowed=("*",)):
    ctx = {"window": {"umo": "umo://x", "kind": "private"}, "user_text": "他说今天有点累",
           "recent": ["轮1"], "allowed_types": list(allowed), "entry_lookup": store.get_entry}
    ctx.update(J.build_catalog(store))
    return ctx


class NoulService(DecisionService):
    """假宿主门面：noul 题按 probs 顺序答，choice 题按 entry_probs 答；fail_* 模拟 ask 抛错。"""

    def __init__(self, probs=None, entry_probs=None, fail_first=False, fail_second=False,
                 drop_ids=()):
        self.probs = list(probs or [])
        self.entry_probs = dict(entry_probs or {})
        self.fail_first = fail_first
        self.fail_second = fail_second
        self.drop_ids = set(drop_ids)
        self.calls = []

    def _probability(self, question, index):
        """noul 概率：条目题按题面里的 entry_id 取 entry_probs，其余按 probs 顺序。"""
        text = str(getattr(question, "instructions", "") or "")
        for entry_id, probability in self.entry_probs.items():
            if entry_id in text:
                return probability
        return self.probs[index] if index < len(self.probs) else 0.1

    async def ask(self, questions, state=None, *, provider_id=None):
        self.calls.append({"questions": dict(questions), "state": state})
        answers = {}
        for index, (head, question) in enumerate(questions.items()):
            if isinstance(question, DecisionBooleanQuestion):
                if self.fail_first or (self.fail_second and head.startswith("entry_")):
                    raise RuntimeError("host lacks noul branch")
                if any(entry_id in str(getattr(question, "instructions", ""))
                       for entry_id in self.drop_ids):
                    continue
                answers[head] = DecisionBooleanAnswer(
                    probability=self._probability(question, index))
            elif head == "type_choice":
                options = list(question.criteria)
                probs = {option: (0.9 if index == 0 else 0.05)
                         for index, option in enumerate(options)}
                pick = max(probs, key=probs.get)
                answers[head] = SimpleNamespace(choice=pick, probability=probs[pick],
                                                probabilities=probs)
            else:
                options = list(question.criteria)
                probs = {option: self.entry_probs.get(option, 0.1) for option in options}
                pick = max(probs, key=probs.get)
                answers[head] = SimpleNamespace(choice=pick, probability=probs[pick],
                                                probabilities=probs)
        return answers


class PlainChoice:
    """非宿主 DecisionProvider 的旧式桩：必须仍走 choice 路径。"""

    def __init__(self):
        self.calls = []

    async def ask(self, questions, state=None, provider_id=None):
        self.calls.append({"questions": dict(questions), "state": state})
        answers = {}
        for head, question in questions.items():
            options = list(question.criteria)
            probs = {option: (0.9 if index == 0 else 0.05) for index, option in enumerate(options)}
            answers[head] = SimpleNamespace(choice=options[0], probability=probs[options[0]],
                                            probabilities=probs)
        return answers


def test_pick_types_topk_and_threshold():
    probs = {"a": 0.9, "b": 0.7, "c": 0.4}
    assert T.pick_types(probs, 0.5) == [("a", 0.9), ("b", 0.7)]
    assert T.pick_types(probs, 0.5, top_k=1) == [("a", 0.9)]
    assert T.pick_types({"a": 0.1}, 0.5) == []


def test_fallback_pool_requires_min_probability():
    """v69 复审：类型回退受第一步概率下限约束，全部低于下限 ⇒ 空池（fail-closed）。"""
    candidates = [{"type_id": "b"}]  # 只有 b 有候选；a 是第一步选中但无候选的类型
    picks = [("a", 0.9)]
    pool, type_id = T.fallback_pool(candidates, picks,
                                    {"probabilities": {"a": 0.9, "b": 0.05}})
    assert pool == [] and type_id == ""
    pool, type_id = T.fallback_pool(candidates, picks,
                                    {"probabilities": {"a": 0.9, "b": 0.6}})
    assert type_id == "b" and pool == candidates
    assert T.FALLBACK_MIN_PROBABILITY > 0


def test_noul_question_shape_is_true_false():
    question = T.noul_question("亲密｜章1/节1/条目2｜触发词：勾引")
    assert isinstance(question, DecisionBooleanQuestion)
    assert set(question.criteria) == {"true", "false"}
    assert all(isinstance(value, str) and value for value in question.criteria.values())


def test_noul_step_one_boolean_question_per_type(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    seed(store, "intimate-a1-0002", "先安抚情绪再推进话题。")
    seed(store, "language-a1-0001", "换一种说法更自然。", type_id="language",
         chapter_id="language-a1")
    service = NoulService(probs=[0.9, 0.2])
    judge = JudgeEngine(service, config())
    result = run(judge.decide([cand("intimate-a1-0001"), cand("intimate-a1-0002"),
                               cand("language-a1-0001", type_id="language",
                                    chapter_id="language-a1")], make_ctx(store)))
    options = J.type_options(J.build_catalog(store)["type_catalog"], ["*"])
    step1 = service.calls[0]["questions"]
    assert len(step1) == len(options) and all(isinstance(q, DecisionBooleanQuestion)
                                              for q in step1.values())
    assert result.diagnostics["step1"]["mode"] == "noul"
    assert result.diagnostics["type_ids"] == ["intimate"]
    assert len(service.calls) == 2  # noul 种类题 + 条目题：与旧两步一样最多 2 次


def test_noul_topk_keeps_two_types_above_threshold(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    seed(store, "language-a1-0001", "换一种说法更自然。", type_id="language",
         chapter_id="language-a1")
    service = NoulService(probs=[0.8, 0.7])
    result = run(JudgeEngine(service, config()).decide(
        [cand("intimate-a1-0001"), cand("language-a1-0001", type_id="language",
                                        chapter_id="language-a1")], make_ctx(store)))
    assert result.diagnostics["type_ids"] == ["intimate", "language"]
    assert set(result.selected) == {"intimate-a1-0001", "language-a1-0001"}


def test_recall_pool_16_yields_single_judge_shard():
    """v78：recall_pool 默认 16 = NOUL_MAX_QUESTIONS ⇒ 16 个候选恰好 1 个判官分片（单请求）。"""
    from core import judge_entry
    assert judge_entry.NOUL_MAX_QUESTIONS == 16
    questions, heads = T.build_noul_questions(
        [("e%02d" % index, "候选%d" % index) for index in range(16)])
    assert len(heads) == 16
    assert len(judge_entry.chunk_questions(questions)) == 1
    more, _heads = T.build_noul_questions(
        [("e%02d" % index, "候选%d" % index) for index in range(17)])
    assert len(judge_entry.chunk_questions(more)) == 2


def test_noul_low_probability_is_no_grant(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    service = NoulService(probs=[0.2, 0.1])
    result = run(J.decide_two_step(service, [cand("intimate-a1-0001")],
                                   make_ctx(store), config(), service.ask))
    assert result.should_inject is False
    assert result.reason == "no_grant:low_probability"
    assert result.diagnostics["step1"]["mode"] == "noul"
    assert len(service.calls) == 1


def test_noul_failure_falls_back_to_choice(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    seed(store, "intimate-a1-0002", "先安抚情绪再推进话题。")
    service = NoulService(fail_first=True)
    result = run(JudgeEngine(service, config()).decide(
        [cand("intimate-a1-0001"), cand("intimate-a1-0002")], make_ctx(store)))
    assert result.diagnostics["step1"]["mode"] == "choice"
    assert result.diagnostics["step1"]["noul_fallback"] == "RuntimeError"
    assert result.should_inject is False  # v75：未获概率按 0.1 先验 < forced_top1 下限 ⇒ 不注入
    assert len(service.calls) == 4  # noul 种类失败 + choice 种类 + noul 条目失败 + choice 条目
    assert result.diagnostics["step2"]["noul_fallback"] == "RuntimeError"


def test_plain_provider_keeps_choice_path(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    seed(store, "intimate-a1-0002", "先安抚情绪再推进话题。")
    plain = PlainChoice()
    result = run(JudgeEngine(plain, config()).decide(
        [cand("intimate-a1-0001"), cand("intimate-a1-0002")], make_ctx(store)))
    assert result.diagnostics["step1"]["mode"] == "choice"
    assert result.diagnostics["step2"]["mode"] == "choice"  # 非宿主门面：第二步也不走 noul
    assert all(not isinstance(q, DecisionBooleanQuestion)
               for call in plain.calls for q in call["questions"].values())


def test_single_candidate_is_asked_not_pinned(store):
    """v73：同章单候选不再免问直采 1.0（旧行为让真机连续五轮注入同两条），照常发问。"""
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    service = NoulService(probs=[0.9])
    result = run(JudgeEngine(service, config()).decide(
        [cand("intimate-a1-0001")], make_ctx(store, allowed=("intimate",))))
    assert len(service.calls) == 1  # 单种类免问；条目题照常发问
    assert result.selected == ["intimate-a1-0001"]
    assert not any(item["reason"] == "single_candidate" for item in result.diagnostics["skipped"])
    assert result.diagnostics["questions"] == 1
    assert result.diagnostics["step2"]["mode"] == "noul"
    assert result.diagnostics["step2"]["heads"] == 1


def test_single_type_multi_candidate_skips_step1(store):
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。")
    seed(store, "intimate-a1-0002", "先安抚情绪再推进话题。")
    service = NoulService(probs=[0.9, 0.4])  # 单种类跳过第一步 ⇒ 条目 noul 题按 probs 顺序答
    result = run(JudgeEngine(service, config()).decide(
        [cand("intimate-a1-0001"), cand("intimate-a1-0002")],
        make_ctx(store, allowed=("intimate",))))
    assert result.diagnostics["step1"]["skipped"] is True
    assert len(service.calls) == 1  # 只有条目题
    assert result.selected == ["intimate-a1-0001"]


def test_step2_noul_ranks_entries_by_probability(store):
    """② 第二步走 noul：每个候选一问、单请求批量提交，按概率排序取 top-k。"""
    for index in range(1, 4):
        seed(store, "intimate-a1-000%d" % index, "第%d段正文：语气轻一点。" % index,
             title="标题intimate-a1-000%d" % index)
    seed(store, "language-a1-0001", "换一种说法更自然。", type_id="language",
         chapter_id="language-a1")
    service = NoulService(probs=[0.9, 0.05],
                          entry_probs={"intimate-a1-0001": 0.3, "intimate-a1-0002": 0.9,
                                       "intimate-a1-0003": 0.7})
    result = run(JudgeEngine(service, config()).decide(
        [cand("intimate-a1-000%d" % index) for index in range(1, 4)], make_ctx(store)))
    assert result.diagnostics["step2"] == {"mode": "noul", "heads": 3, "asks": 1,
                                           "noul_fallback": ""}
    assert result.selected == ["intimate-a1-0002", "intimate-a1-0003"]
    assert len(service.calls) == 2  # 种类 noul + 条目 noul：与旧两步一样最多 2 次请求
    assert sum(isinstance(q, DecisionBooleanQuestion)
               for call in service.calls for q in call["questions"].values()) == 5


def test_step2_missing_heads_count_as_zero(store):
    """③ 部分题头缺失：缺的按概率 0 处理，仍能按其余答案定案。"""
    for index in range(1, 4):
        seed(store, "intimate-a1-000%d" % index, "第%d段正文：语气轻一点。" % index,
             title="标题intimate-a1-000%d" % index)
    seed(store, "language-a1-0001", "换一种说法更自然。", type_id="language",
         chapter_id="language-a1")
    service = NoulService(probs=[0.9, 0.05], drop_ids=("intimate-a1-0002",),
                          entry_probs={"intimate-a1-0001": 0.2, "intimate-a1-0002": 0.9,
                                       "intimate-a1-0003": 0.9})
    result = run(JudgeEngine(service, config()).decide(
        [cand("intimate-a1-000%d" % index) for index in range(1, 4)], make_ctx(store)))
    assert result.should_inject is True
    assert result.selected == ["intimate-a1-0003"]
    assert result.diagnostics["step2"]["mode"] == "noul"
    assert any(item["entry_id"] == "intimate-a1-0002" and item["reason"] == "low_probability"
               for item in result.diagnostics["skipped"])


def test_step2_noul_error_falls_back_to_choice(store):
    """④ 第二步 noul ask 抛错：不抛到上层，整体回退 choice 并记异常类名。"""
    seed(store, "intimate-a1-0001", "夜里可以轻一点说话。", title="标题intimate-a1-0001")
    seed(store, "intimate-a1-0002", "先安抚情绪再推进话题。", title="标题intimate-a1-0002")
    seed(store, "language-a1-0001", "换一种说法更自然。", type_id="language",
         chapter_id="language-a1")
    service = NoulService(probs=[0.9, 0.05], fail_second=True,
                          entry_probs={"intimate-a1-0001": 0.9, "intimate-a1-0002": 0.4})
    result = run(JudgeEngine(service, config()).decide(
        [cand("intimate-a1-0001"), cand("intimate-a1-0002")], make_ctx(store)))
    assert result.should_inject is True
    assert result.selected == ["intimate-a1-0001"]
    assert len(service.calls) == 3  # 种类 noul + 条目 noul 抛错 + 条目 choice
    assert result.diagnostics["step2"] == {"mode": "choice", "heads": 1,
                                           "noul_fallback": "RuntimeError"}


class ChunkFailService(NoulService):
    """第二片条目题抛错、第一片正常：验证分片失败按 0 容错而非整步回退。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.entry_batches = 0

    async def ask(self, questions, state=None, *, provider_id=None):
        if any(head.startswith("entry_") for head in questions):
            self.entry_batches += 1
            if self.entry_batches == 2:
                self.calls.append({"questions": dict(questions), "state": state})
                raise RuntimeError("second chunk 422")
        return await super().ask(questions, state, provider_id=provider_id)


def seed_many_entries(store, count=24):
    ids = ["intimate-a1-%04d" % index for index in range(1, count + 1)]
    for position, entry_id in enumerate(ids, start=1):
        seed(store, entry_id, "第%d段正文：语气轻一点。" % position, title="标题" + entry_id)
    seed(store, "language-a1-0001", "换一种说法更自然。", type_id="language",
         chapter_id="language-a1")
    return ids


def test_step2_chunks_questions_above_endpoint_limit(store):
    """⑤ 候选超过端点 16 题硬上限：按 16 分片、全部候选项都被问到（不再整批 422）。"""
    ids = seed_many_entries(store)
    entry_probs = {entry_id: (0.9 if entry_id == ids[20] else 0.1) for entry_id in ids}
    service = NoulService(probs=[0.9, 0.05], entry_probs=entry_probs)
    result = run(JudgeEngine(service, config()).decide(
        [cand(entry_id) for entry_id in ids], make_ctx(store)))
    entry_calls = [call for call in service.calls
                   if any(head.startswith("entry_") for head in call["questions"])]
    assert [len(call["questions"]) for call in entry_calls] == [16, 8]
    assert result.diagnostics["step2"]["mode"] == "noul"
    assert result.diagnostics["step2"]["heads"] == 24
    assert result.diagnostics["step2"]["asks"] == 2
    assert result.selected == [ids[20]]


def test_step2_partial_chunk_failure_counts_missing_as_zero(store):
    """⑥ 第二片抛错：该片候选按 0 处理、第一片照常定案，不整步回退 choice。"""
    ids = seed_many_entries(store)
    entry_probs = {entry_id: (0.9 if entry_id == ids[0] else 0.1) for entry_id in ids}
    service = ChunkFailService(probs=[0.9, 0.05], entry_probs=entry_probs)
    result = run(JudgeEngine(service, config()).decide(
        [cand(entry_id) for entry_id in ids], make_ctx(store)))
    assert result.diagnostics["step2"]["mode"] == "noul"
    assert result.diagnostics["step2"]["asks"] == 2
    assert result.diagnostics["step2"]["noul_fallback"] == ""
    assert result.selected == [ids[0]]


def test_step2_all_chunks_failing_falls_back_to_choice(store):
    """⑦ 所有分片都抛错 ⇒ 上抛，由 judge_choice 整步回退 choice（fail-closed）。"""
    ids = seed_many_entries(store)
    service = NoulService(probs=[0.9, 0.05], fail_second=True,
                          entry_probs={entry_id: 0.1 for entry_id in ids})
    result = run(JudgeEngine(service, config()).decide(
        [cand(entry_id) for entry_id in ids], make_ctx(store)))
    assert len(service.calls) == 4  # 种类 noul + 两片条目 noul 各抛错 + 条目 choice
    assert result.diagnostics["step2"]["mode"] == "choice"
    assert result.diagnostics["step2"]["noul_fallback"] == "RuntimeError"
