# -*- coding: utf-8 -*-
"""v34：整理链路请求瘦身（state 无正文 / 按预算分批）+ 蓝图按批进度 + 停滞看门狗。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core import rebuild_full as R
from core import tidy as T
from core import tidy_blueprint as B
from core import tidy_payload as P
from core import tidy_progress as TP
from conftest import make_entry

BODY = ("亲密互动时要先确认对方状态，语气自然，不要夸张，也不要照搬套话；"
        "这一段会重复出现用于制造高相似候选对，确保预筛能产出足够多的候选对。" * 6)


def _docs(count=40):
    entries = [make_entry(entry_id="intimate-a0-%04d" % (i + 1), text=BODY + "第%d条。" % i)
               for i in range(count)]
    return [{"source_file": "a.md", "type_id": "intimate", "entries": entries,
             "chapters": [{"chapter_id": "intimate-a0", "title": "章", "order": 1,
                           "sections": []}]}]


def _state(docs, size=10):
    rows, _dropped = T.candidates(docs)
    pairs = T._pairs(rows)
    return P.build_state("自定义规范 {{CANDIDATES}}", "", "intimate", "素材章",
                         "文件 1，条目 %d" % len(rows),
                         rows=len(rows), pairs=len(pairs), size=size, threshold=0.6), rows, pairs


class FakeDecision:
    """fail_at=第几次调用失败；fail_ids=题面含该 id 就持续失败（含缩批重试）。"""

    def __init__(self, fail_at=(), fail_ids=()):
        self.calls, self.fail_at = [], set(fail_at)
        self.fail_ids = tuple(fail_ids)

    async def ask(self, questions, state=None):
        self.calls.append((questions, state))
        hit = len(self.calls) in self.fail_at
        if not hit and self.fail_ids:
            text = "".join(str(item) for item in questions.values())
            hit = any(entry_id in text for entry_id in self.fail_ids)
        if hit:
            raise RuntimeError("System One endpoint returned HTTP 422")
        return {key: SimpleNamespace(probability=0.9) for key in questions}


class FakeStore:
    def __init__(self):
        self.kv, self.keys = {}, []

    def set_kv(self, key, value):
        self.kv[key] = value
        self.keys.append(key)

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)


def test_state_contains_no_candidate_body_and_payload_is_controlled():
    docs = _docs(30)
    state, rows, pairs = _state(docs)
    assert "自定义规范" in state and "候选" in state
    assert BODY[:80] not in state and "第3条。" not in state, "候选正文不得进 state"
    assert len(state) < P.MAX_PAYLOAD_BYTES, "state 自身必须远小于请求硬上限"
    batch = P.plan_batches(state, pairs, 10)[0]
    payload = P.serialize_payload(P.questions_for(batch), state)
    assert BODY not in payload, "完整候选正文不得进请求体（只允许短摘要）"
    assert "id=" in payload and "摘要" in payload
    assert P.payload_bytes(P.questions_for(batch), state) <= P.MAX_PAYLOAD_BYTES


def test_oversized_pairs_are_split_into_budget_batches(monkeypatch):
    monkeypatch.setattr(P, "MAX_PAYLOAD_CHARS", 3000)
    docs = _docs(40)
    state, _rows, pairs = _state(docs)
    assert len(pairs) > 10
    batches = P.plan_batches(state, pairs, 16)
    assert len(batches) > 1, "超阈值必须分批"
    assert sum(len(item) for item in batches) == len(pairs), "分批不得丢候选对"
    for chunk in batches:
        assert len(chunk) <= P.MAX_QUESTIONS
        assert P.payload_chars(state, chunk) <= P.MAX_PAYLOAD_CHARS
    monkeypatch.undo()


def test_single_batch_failure_degrades_without_raising(monkeypatch):
    monkeypatch.setattr(P, "MAX_PAYLOAD_CHARS", 3000)
    service = FakeDecision(fail_at=(2,))
    plan = asyncio.run(T.semantic_plan(service, _docs(40), {"tidy": {"batch_size": 16}}))
    diag = plan["diagnostics"]
    assert len(service.calls) > 1 and diag["batches"] > 1
    assert diag["failed_batches"] == 1 and diag["degrade_code"] == "error"
    assert diag["degrade_reason"] and "已跳过" in diag["degrade_reason"]


class _Clock:
    def __init__(self, step):
        self.t, self.step = 0.0, float(step)

    def __call__(self):
        self.t += self.step
        return self.t


class _RecordingStore:
    def __init__(self):
        self.kv, self.progress = {}, []

    def set_kv(self, key, value):
        self.kv[key] = value
        if key == TP.KEY:
            self.progress.append(dict(value))

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)


def _blueprint(ids, chapter="亲密回应"):
    return ('{"chapters":[{"type_id":"intimate","title":"%s","summary":"场景",'
            '"sections":[{"title":"合","entry_ids":["%s","%s"]}]}],"rewrites":[]}'
            % (chapter, ids[0], ids[1]))


class _FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)

    async def text_chat(self, prompt=None, system_prompt=None, model=None):
        return SimpleNamespace(completion_text=self.replies.pop(0), result_chain=[])


def test_blueprint_progress_advances_batch_by_batch():
    docs = _docs(4)
    store, prog = _RecordingStore(), None
    prog = TP.Progress(store)
    total = TP.begin_blueprint(prog, docs, {"tidy": {"blueprint_batch": 2}})
    assert total == 4 and prog.total == 4 and prog.phase == "blueprint", "v46：total=候选条目数（4 条/2 批）"
    ids = [item.entry_id for item in docs[0]["entries"]]
    chat = _FakeChat([_blueprint(ids[:2]), _blueprint(ids[2:])])
    plan = asyncio.run(B.blueprint_plan(chat, FakeDecision(), docs,
                                       {"tidy": {"blueprint_batch": 2}},
                                       on_batch=TP.blueprint_hook(prog)))
    assert plan["mode"] == "blueprint" and plan["diagnostics"]["batches"] == 2
    phases = [item for item in store.progress if item["phase"] == "blueprint"]
    done = [item["done"] for item in phases]
    assert done == sorted(done), "蓝图 done 必须单调不减"
    assert done[-1] == 4 and phases[-1]["total"] == 4, "v46：蓝图 done/total 按条目推进到 4"
    assert any(item["message"].startswith("生成蓝图：已处理") and "第 1/2 批" in item["message"]
               for item in phases), "v46：message 报条目进度、批号退到括号里"
    assert TP.blueprint_hook(None) is None


def test_guard_allows_slow_but_progressing_rebuild():
    clock = _Clock(15.0)  # 每轮 ~30s；20 轮 ≈600s，已远超旧 300s 总时限
    prog = TP.Progress(FakeStore(), clock=clock).begin("blueprint", 10)

    async def pipeline():
        for index in range(1, 11):
            prog.update(index, 10, message="生成蓝图 %d/10 批" % index)
            await asyncio.sleep(0.01)
        return {"ok": True}

    report = asyncio.run(TP.guard(pipeline(), prog, stall_seconds=240.0,
                                  max_seconds=3600.0, tick=0.005, clock=clock))
    assert report == {"ok": True}, "总耗时可远超旧 300s，只要进度在推进就不得中止"


def test_guard_aborts_only_after_stall():
    clock = _Clock(1000.0)
    prog = TP.Progress(FakeStore(), clock=clock).begin("blueprint", 10)

    async def stuck():
        await asyncio.sleep(10)

    with pytest.raises(TP.WatchdogAbort) as excinfo:
        asyncio.run(TP.guard(stuck(), prog, stall_seconds=240.0,
                             max_seconds=3600.0, tick=0.005, clock=clock))
    assert "无进度" in str(excinfo.value) and excinfo.value.stage == "stall"


def test_stall_advice_has_no_wrong_attribution():
    for stage in ("stall", "timeout"):
        info = R.failure_info(TP.WatchdogAbort("x", stage=stage), stage=stage)
        for word in ("机械", "Jev", "token", "Token", "422"):
            assert word not in info["advice"], "停滞/超时建议不得归因到 Jev token 上限或推荐机械整理"
        assert "重跑" in info["advice"]


# ---------------------------------------------------------------- v36：安全规划
def _long_rows(count=400):
    """400 条候选 × 长触发词：用于验证发送前 token 预算与 payload 体积。"""
    rows = []
    for index in range(count):
        rows.append({"entry_id": "long-%04d" % index, "type_id": "intimate",
                     "chapter_id": "ch-%d" % (index % 4),
                     "section_id": "sec-%d" % (index % 7),
                     "title": "长触发词标题第%d条" % index + "亲密回应场景" * 4,
                     "text": "长触发词正文%d：" % index + BODY * 3 + "唯一尾巴%d" % index})
    return rows


def _long_pairs(rows):
    return [{"score": 0.9, "left": rows[index], "right": rows[index + 1]}
            for index in range(0, len(rows) - 1, 2)]


def test_estimate_tokens_chinese_and_english():
    """口径：中文 1 字≈1 token；英文 4 字符≈1 token 向上取整；空串 0。"""
    assert P.estimate_tokens("") == 0
    assert P.estimate_tokens("你好世界") == 4
    assert P.estimate_tokens("hello world") == 3
    assert P.estimate_tokens("中文 test") == 4          # 2 + ceil(5/4)
    assert P.estimate_tokens("中" * 100) == 100
    assert P.estimate_tokens("a" * 400) == 100
    assert P.estimate_tokens("中" * 100 + "a" * 400) == 200
    assert P.estimate_tokens("中文abc") == 3


def test_large_dataset_batches_stay_within_token_budget():
    """400 条候选 × 长触发词：每批 est_tokens ≤ 上限，且分批不丢候选对。"""
    rows = _long_rows()
    pairs = _long_pairs(rows)
    state = P.build_state("自定义规范 {{CANDIDATES}}", "", "intimate", "素材章",
                          "文件 1，条目 %d" % len(rows), rows=len(rows),
                          pairs=len(pairs), size=16, threshold=0.6)
    assert len(pairs) == 200
    batches = P.plan_batches(state, pairs, 16)
    assert len(batches) > 1 and sum(len(item) for item in batches) == len(pairs)
    for chunk in batches:
        assert len(chunk) <= P.MAX_QUESTIONS
        assert P.question_tokens(chunk) <= P.DEFAULT_MAX_BATCH_TOKENS
        assert P.payload_chars(state, chunk) <= P.MAX_PAYLOAD_CHARS
        assert P.batch_tokens(state, chunk) <= P.estimate_tokens(state) + 6000
    tight = P.plan_batches(state, pairs, 16, max_tokens=2000)
    assert sum(len(item) for item in tight) == len(pairs)
    for chunk in tight:
        assert P.question_tokens(chunk) <= 2000, "config 覆盖的 token 上限必须生效"


def test_limit_error_batch_is_bisected_and_semantic_kept():
    """第一批 422 → 二分重试成功：mode 仍 semantic、shrunk=True、结果不丢。"""

    class _LimitDecision:
        def __init__(self, limit=3):
            self.limit, self.sizes = limit, []

        async def ask(self, questions, state=None):
            self.sizes.append(len(questions))
            if len(questions) > self.limit:
                raise RuntimeError("System One endpoint returned HTTP 422")
            return {key: SimpleNamespace(probability=0.9) for key in questions}

    service = _LimitDecision(limit=4)
    plan = asyncio.run(T.semantic_plan(service, _docs(40), {"tidy": {"batch_size": 16}}))
    diag = plan["diagnostics"]
    assert plan["mode"] == "semantic", "缩批后成功必须仍走语义模式"
    assert diag["shrunk"] is True and diag["attempts"] > diag["batches"]
    assert diag["failed_batches"] == 0, "能缩批成功就不应记「部分批次失败」"
    assert diag["ops"] + diag["rejected_ops"] == diag["pairs"], "缩批不得丢候选对"
    assert len(service.sizes) > diag["batches"], "发生 422 的批必须重试"
    # max_batch_tokens 是「state + 本批问题」的完整请求估算：问题部分受 6000 预算约束，
    # state 是每批固定开销（默认提示词实测 ~5.8k 估算 token），故上界取 2×预算。
    assert 0 < diag["max_batch_tokens"] <= 2 * P.DEFAULT_MAX_BATCH_TOKENS
    assert diag["est_tokens"] > 0


def test_minimum_size_limit_failure_degrades_without_raise():
    """缩到最小仍 422：只降级不抛异常，操作集为空并写明原因。"""

    class _AlwaysLimit:
        async def ask(self, questions, state=None):
            raise RuntimeError("System One endpoint returned HTTP 422")

    plan = asyncio.run(T.semantic_plan(_AlwaysLimit(), _docs(40),
                                       {"tidy": {"batch_size": 16}}))
    diag = plan["diagnostics"]
    assert plan["mode"] == "none" and plan["ops"] == []
    assert diag["degrade_code"] == "error" and diag["degrade_reason"]
    assert diag["failed_batches"] == diag["batches"], "每批都缩到最小仍失败才允许降级"
    assert diag["shrunk"] is True


def test_request_payload_never_carries_candidate_body():
    """防回归（历史 tokens=117182/422）：请求体只带短摘要，候选长正文的尾巴不得出现。"""
    rows = _long_rows()
    pairs = _long_pairs(rows)
    state = P.build_state("自定义规范 {{CANDIDATES}}", "", "intimate", "素材章",
                          "文件 1，条目 %d" % len(rows), rows=len(rows),
                          pairs=len(pairs), size=16, threshold=0.6)
    assert "唯一尾巴" not in state, "候选正文不得进 state"
    assert P.estimate_tokens(state) < P.DEFAULT_MAX_BATCH_TOKENS, "state 自身必须远小于批预算"
    total = 0
    for chunk in P.plan_batches(state, pairs, 16):
        payload = P.serialize_payload(P.questions_for(chunk), state)
        assert "唯一尾巴" not in payload, "候选长正文不得整份进请求体（只允许 ≤160 字摘要）"
        assert "id=" in payload and "摘要" in payload
        assert P.payload_bytes(P.questions_for(chunk), state) <= P.MAX_PAYLOAD_BYTES
        assert P.question_tokens(chunk) <= P.DEFAULT_MAX_BATCH_TOKENS
        total += P.batch_tokens(state, chunk)
    assert total < 117182, "整轮请求量必须远低于历史 422 阈值"
