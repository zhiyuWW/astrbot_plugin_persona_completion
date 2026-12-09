# -*- coding: utf-8 -*-
"""场景摘要（scene digest）测试：T1–T28；全部用假 resp / 假 provider 真跑（临时库 + 真实 SQL）。"""
import asyncio
import hashlib
import json
import time
from types import SimpleNamespace

from core import scene_digest as SD
from core import scene_probe as SP
from core.models import (Entry, JudgeDecision, RecallCandidate, TargetBinding,
                         content_hash, now_iso)
from core.pipeline import InjectionPipeline

UMO_A = "webchat:FriendMessage:window-a"
UMO_B = "webchat:FriendMessage:window-b"
UMO_GROUP = "webchat:GroupMessage:group-1"
DEFAULT_TEXT = SD.DEFAULT_INSTRUCTION.replace("{turns}", "6")

def make_config(**scene):
    config = {
        "injection": {"enabled": True, "timeout_seconds": 2.5, "require_binding": True,
                      "allow_unknown_kind": False, "allowed_window_kinds": ["private"],
                      "log_turns": True},
        "retrieval": {"recall_top_k": 8, "recall_pool": 24},
        "judge": {"max_chars": 2000, "max_entries": 2},
        "scene": {"enabled": True, "strip_body": False},
    }
    config["scene"].update(scene)
    return config

def bind(store, umo, types=("intimate",), mode="inject", enabled=True):
    return store.upsert_target(TargetBinding(umo=umo, enabled=enabled, mode=mode, allowed_types=list(types)))

def resp(reasoning=None, chain=None):
    return SimpleNamespace(reasoning_content=reasoning, result_chain=chain)

def make_entry(entry_id="e1", text="今晚她想把话题拉回昨天的约定。", type_id="intimate"):
    return Entry(entry_id=entry_id, type_id=type_id, chapter_id=type_id + "-a0",
                 title="标题", text=text, content_hash=content_hash(text),
                 created_at=now_iso(), updated_at=now_iso())

def put_row(store, umo, scene="", forecast="", source="cot", turns_seen=1):
    SD.ensure_table(store)
    with store.transaction():
        store._conn.execute("INSERT OR REPLACE INTO window_digests(umo,scene,forecast,source,turns_seen,"
                            "created_ts,updated_ts) VALUES(?,?,?,?,?,?,?)",
                            (umo, scene, forecast, source, turns_seen, now_iso(), now_iso()))

def run_collect(store, umo, reasoning, kind="private", config=None, do_bind=True):
    config = config or make_config()
    if do_bind:
        bind(store, umo)
    getter = getattr(store, "get_target", None)
    binding = getter(umo) if callable(getter) else None
    return SD.collect(store, config, umo, kind, resp(reasoning), binding)

def read_probe(store):
    return SP.load(store)

def test_t1_two_windows_isolated_and_expiry_kept_verbatim(store):
    SD.reset_state()
    diag = run_collect(store, UMO_A, "【场景】她在厨房煮面【预想】她会端来一碗热汤")
    assert diag["written"] is True
    query_a, _, _ = SD.apply_context("A 窗口原话", store, make_config(), UMO_A)
    assert "在厨房煮面" in query_a and "她会端来一碗热汤" in query_a
    query_b, state_b, diag_b = SD.apply_context("B 窗口原话", store, make_config(), UMO_B)
    assert query_b == "B 窗口原话" and state_b == ""
    assert diag_b["scene_source"] == "none" and SD.load_digest(store, UMO_B) is None
    base, cfg = "当轮原话\n近轮摘要尾部", make_config()
    assert SD.apply_context(base, store, cfg, UMO_B)[0] == base
    put_row(store, UMO_B, "旧场景", "旧预想", source="none", turns_seen=3)
    assert SD.apply_context(base, store, cfg, UMO_B)[0] == base
    put_row(store, UMO_B, "旧场景", "旧预想", source="cot", turns_seen=1)
    fresh, state_line, diag = SD.apply_context(base, store, cfg, UMO_B)
    assert fresh.startswith(base + "\n") and diag["scene_source"] == "cot"
    assert state_line.startswith("【场景】") and len(state_line) <= 150
    SD._TURNS[UMO_B] = 1000  # 距上次更新远超 max_age_turns
    assert SD.apply_context(base, store, cfg, UMO_B)[0] == base

def test_t4_echo_overlap_blocks_overwrite(store):
    SD.reset_state()
    bind(store, UMO_A)
    injected = "她今晚会主动提起昨天那件事，他打算先安抚情绪再慢慢把话题拉回约定。"
    put_row(store, UMO_A, "旧场景", "旧预想")
    store.create_entry(make_entry("e1", injected))
    SD.remember_injection(store, UMO_A, ["e1"])
    assert SD.echo_overlap(injected, injected) >= 0.7
    diag = SD.collect(store, make_config(), UMO_A, "private",
                      resp("【场景】" + injected + "【预想】" + injected), store.get_target(UMO_A))
    assert diag["echo_blocked"] == 1
    probe = read_probe(store)
    assert probe["discard"] == "echo_block" and probe["stored"] is False
    assert probe["reasoning_chars"] > 0 and probe["marker_scene"] is True
    row = SD.load_digest(store, UMO_A)
    assert row["scene"] == "旧场景" and row["forecast"] == "旧预想"

def test_t5_long_reasoning_only_scans_tail_and_is_fast(store):
    SD.reset_state()
    head = "【场景】很早以前的旧场景【预想】旧预想。"
    reasoning = head + "无关的思考内容。" * 2500 + \
        "【场景】她刚洗完澡在擦头发。【预想】她大概会问他要不要一起看电影。"
    assert len(reasoning) > 20000
    parsed = SD.extract_digest(reasoning, make_config())
    assert parsed is not None
    assert parsed["scene"].startswith("她刚洗完澡") and "旧场景" not in parsed["scene"]
    diag = run_collect(store, UMO_A, reasoning)
    assert diag["written"] is True and diag["reasoning_len"] == len(reasoning)

def test_t7_encrypted_think_does_not_overwrite(store):
    SD.reset_state()
    put_row(store, UMO_A, "旧场景", "旧预想")
    chain = SimpleNamespace(chain=[SimpleNamespace(think="", encrypted="ENCRYPTED")])
    bind(store, UMO_A)
    diag = SD.collect(store, make_config(), UMO_A, "private",
                      SimpleNamespace(reasoning_content=None, result_chain=chain),
                      store.get_target(UMO_A))
    assert diag["written"] is False and diag["reason"] == "encrypted_think"
    assert SD.load_digest(store, UMO_A)["scene"] == "旧场景"

class FakeRecall:
    def __init__(self, candidates=None):
        self.candidates = list(candidates or [])
        self.calls = []

    async def recall(self, query, ctx, limit=8, pool=24):
        self.calls.append({"query": query, "ctx": ctx})
        return list(self.candidates)

class FakeJudge:
    def __init__(self, decision):
        self.decision = decision

    async def decide(self, candidates, ctx):
        return self.decision

def test_t8_digest_in_query_but_not_in_injected_body(store):
    """v74：旧场景摘要读侧停用，query 逐字不变、摘要不落注入正文。"""
    SD.reset_state()
    bind(store, UMO_A)
    store.create_entry(make_entry("e1", "先安抚情绪，再推进话题。"))
    put_row(store, UMO_A, "她刚洗完澡在擦头发", "她可能会问他要不要一起看电影")
    recall = FakeRecall([RecallCandidate(entry_id="e1", score=0.9, source="vector", title="标题",
                                         summary="摘要", type_id="intimate", chapter_id="intimate-a0")])
    judge = FakeJudge(JudgeDecision(should_inject=True, selected=["e1"],
                                    confidences={"e1": 0.9}, overall=0.9, reason="ok"))
    pipeline = InjectionPipeline(store, recall, judge, make_config(),
                                 window_resolver=lambda umo: {"umo": umo, "kind": "private"})
    event = SimpleNamespace(unified_msg_origin=UMO_A, get_message_str=lambda: "她回来了")
    req = SimpleNamespace(prompt="她回来了", contexts=[], extra_user_content_parts=[])
    result = asyncio.run(pipeline.run(event, req))
    query = recall.calls[0]["query"]
    assert query.startswith("她回来了\n")  # v75：digest 扩展恢复（与 scene.enabled 解耦）
    assert "【场景】" in query and "她刚洗完澡在擦头发" in query
    assert result.block and "她刚洗完澡在擦头发" not in result.block
    assert "她可能会问他要不要一起看电影" not in result.block
    assert pipeline.scene_diagnostics.get("extension_source") == "digest"

def test_instruction_segment_when_enabled_and_silent_when_disabled(store):
    SD.reset_state()
    text = SD.instruction_text(make_config(), UMO_A)
    assert "【场景】" in text and "【意愿】" in text and "【做法】" in text and len(text) <= 400
    assert SD._INSTR_TURNS[UMO_A] == 1
    assert SD.instruction_text(make_config(enabled=False), UMO_A) == ""
    SD._TURNS[UMO_A] = 1  # 轮次 1 对 every=2 不是整数倍 → 本次不发
    assert SD.instruction_text({"scene": {"enabled": True, "instruction_every_turns": 2}}, UMO_A) == ""
    run_collect(store, UMO_A, "【场景】她在厨房煮面【预想】她会端来一碗热汤")
    assert read_probe(store)["instr_turns"] == 1

def test_t9_discard_codes_written_to_probe(store):
    SD.reset_state()
    diag = run_collect(store, UMO_A, "")
    probe = read_probe(store)
    assert diag["written"] is False and diag["reason"] == "empty_reasoning"
    assert probe["discard"] == "empty_reasoning" and probe["stored"] is False
    assert probe["handled"] == 1 and probe["reasoning_chars"] == 0
    assert SD.load_digest(store, UMO_A) is None
    SD.reset_state()
    diag = run_collect(store, UMO_A, "她只是想了想，没有写出任何标记块。")
    probe = read_probe(store)
    assert diag["written"] is False and diag["reason"] == "no_markers"
    assert probe["discard"] == "marker_missing" and probe["stored"] is False
    assert probe["marker_scene"] is False and probe["marker_forecast"] is False
    assert SD.load_digest(store, UMO_A) is None

def test_t13_group_window_and_success_probe(store):
    SD.reset_state()
    run_collect(store, UMO_GROUP, "【场景】群里在聊工作【预想】会有人接话", kind="group")
    probe = read_probe(store)
    assert probe["discard"] == "window_blocked" and probe["stored"] is False and probe["handled"] == 1
    assert probe["last_umo_sha12"] == hashlib.sha256(UMO_GROUP.encode("utf-8")).hexdigest()[:12]
    assert UMO_GROUP not in json.dumps(probe, ensure_ascii=False)  # 不写明文 umo
    SD.reset_state()
    diag = run_collect(store, UMO_A, "【场景】她在厨房煮面【预想】她会端来一碗热汤")
    probe = read_probe(store)
    assert diag["written"] is True and probe["discard"] == "none" and probe["stored"] is True
    assert probe["handled"] == 2 and probe["marker_scene"] is True
    assert probe["marker_forecast"] is True and probe["last_ts"]
    assert SD.load_digest(store, UMO_A)["source"] == "cot"

def test_t15_probe_sample_and_plain_flags(store):
    """样本规则（v63：≤2000、头 800 + … + 尾 1199）与明文场景/预想判定都只观测、不影响定位。"""
    assert SP.sample_text("") == "" and SP.sample_text(None) == ""
    messy = "她想了一会儿。\r\n\t然后说：\t好。"
    assert SP.sample_text(messy) == "她想了一会儿。 然后说： 好。"
    exactly = "短" * 2000
    assert SP.sample_text(exactly) == exactly and "…" not in SP.sample_text(exactly)
    long_text = "头" + "中" * 2500 + "尾"
    sample = SP.sample_text(long_text)
    assert sample == long_text[:800] + "…" + long_text[-1199:]
    assert len(sample) == 2000 and sample.startswith("头") and sample.endswith("尾")
    SD.reset_state()
    run_collect(store, UMO_A, "现在 SCENE 正在发生，也许 Forecast 会变化。")
    probe = read_probe(store)
    assert probe["has_plain_scene"] is True and probe["has_plain_forecast"] is True
    assert probe["marker_scene"] is False and probe["discard"] == "marker_missing"
    SD.reset_state()
    run_collect(store, UMO_A, "她想了想，什么也没说。")
    probe = read_probe(store)
    assert probe["has_plain_scene"] is False and probe["has_plain_forecast"] is False
    assert probe["discard"] == "marker_missing"

def run_response(store, body, reasoning=None, chain=None, config=None):
    """跑一次 on_llm_response：可见正文 body + 可选 reasoning / result_chain / 配置覆盖。"""
    r = SimpleNamespace(reasoning_content=reasoning, result_chain=chain, completion_text=body)
    plugin = SimpleNamespace(store=store, config=config or make_config(),
                             pipeline=SimpleNamespace(window_resolver=lambda umo: {"kind": "private"}))
    asyncio.run(SD.on_response(plugin, SimpleNamespace(unified_msg_origin=UMO_A), r))
    return r

def test_t18_reasoning_marks_stored_and_body_untouched(store):
    """a) 思考里有合法两行 ⇒ stored=true、digest_source=reasoning，正文逐字不动。"""
    SD.reset_state()
    bind(store, UMO_A)
    body = "普通可见回复，没有标记。"
    r = run_response(store, body, "【场景】她在厨房煮面【预想】她会端来一碗热汤")
    row = SD.load_digest(store, UMO_A)
    assert row["scene"] == "她在厨房煮面" and row["source"] == "cot"
    assert r.completion_text == body
    probe = read_probe(store)
    assert (probe["digest_source"], probe["stored"], probe["stripped"]) == ("reasoning", True, 0)
    assert probe["marker_in_text"] is False and probe["violation_turns"] == 0

def test_t19_text_marker_is_violation_and_never_stripped_by_default(store):
    """b) 正文有标记、思考没有 ⇒ 默认不剥离、digest 不覆盖旧值、违约计数 +1。"""
    SD.reset_state()
    bind(store, UMO_A)
    put_row(store, UMO_A, "旧场景", "旧预想")
    body = "【场景】她刚洗完澡。\n【预想】她会问他要不要看电影。\n正文其余内容。"
    r = run_response(store, body, "她只是想了想，没有写标记。")
    assert r.completion_text == body
    row = SD.load_digest(store, UMO_A)
    assert row["scene"] == "旧场景" and row["forecast"] == "旧预想"
    probe = read_probe(store)
    assert probe["marker_in_text"] is True and probe["violation_turns"] == 1
    assert probe["discard"] == "reasoning_no_marker" and probe["stored"] is False
    run_response(store, body, "还是没有标记。")
    assert read_probe(store)["violation_turns"] == 2

def test_t20_strip_body_removes_marked_lines_keeping_rest(store):
    """c) strip_body=true（应急）⇒ 正文两行被删且其余逐字保留；摘要仍只来自思考。"""
    SD.reset_state()
    bind(store, UMO_A)
    body = "<pc_instr>气息还没匀。</pc_instr>\n【场景】她刚洗完澡。\n【预想】她会问他今晚有没有空。\n<pc_tts>嗯。</pc_tts>"
    r = run_response(store, body, "【场景】她在厨房煮面【预想】她会端来一碗热汤", config=make_config(strip_body=True))
    assert r.completion_text == "<pc_instr>气息还没匀。</pc_instr>\n<pc_tts>嗯。</pc_tts>"
    assert SD.load_digest(store, UMO_A)["scene"] == "她在厨房煮面"
    probe = read_probe(store)
    assert (probe["digest_source"], probe["stripped"], probe["strip_skipped"]) == ("reasoning", 2, 0)
    assert probe["marker_in_text"] is True and probe["violation_turns"] == 1

def test_t21_reasoning_incomplete_marker_fails_closed(store):
    """d) 思考里缺段（只有场景没有预想）⇒ fail-closed，旧值逐字保留、discard=marker_missing。"""
    SD.reset_state()
    bind(store, UMO_A)
    put_row(store, UMO_A, "旧场景", "旧预想")
    r = run_response(store, "正文没有标记。", "【场景】只有场景没有预想")
    assert r.completion_text == "正文没有标记。"
    row = SD.load_digest(store, UMO_A)
    assert row["scene"] == "旧场景" and row["forecast"] == "旧预想"
    assert read_probe(store)["discard"] == "marker_missing"

def test_t23_default_instruction_template_verbatim(store):
    """v62/v64：默认中文四段固定标记；{turns} 换 lookback；缺键回落默认、显式留空不注入；可自定义。"""
    SD.reset_state()
    text = SD.instruction_text(make_config(), UMO_A)  # scene 无该键 ⇒ 缺键分支
    assert text == DEFAULT_TEXT and "instruction_template" not in make_config()["scene"]
    for mark in ("【场景】", "【意愿】", "【做法】", "【预想】"):
        assert mark in text
    assert "system-reminder" not in text and "resonning" not in text
    SD.reset_state()
    assert "最近 9 轮对话" in SD.instruction_text(make_config(lookback_turns=9), UMO_A)
    SD.reset_state()
    assert SD.instruction_text(make_config(instruction_template=""), UMO_A) == ""  # 显式空 ⇒ 不注入
    assert SD.instruction_text(make_config(instruction_template="   "), UMO_A) == ""  # 显式空白同义
    cfg = make_config(instruction_template="最近 {turns} 轮：先写 [Scenario]，再写 [Anticipation]。")
    assert SD.instruction_text(cfg, UMO_A) == "最近 6 轮：先写 [Scenario]，再写 [Anticipation]。"
    run_collect(store, UMO_A, "【场景】她在厨房煮面【预想】她会端来一碗热汤", config=cfg)
    assert read_probe(store)["instr_custom"] is True
    SD.reset_state()
    run_collect(store, UMO_A, "【场景】她在厨房煮面【预想】她会端来一碗热汤")
    assert read_probe(store)["instr_custom"] is False

def test_t25_english_markers_parse_store_and_keep_200_chars(store):
    """v56/v63：英文方括号可解析落库；两段各 200 字完整保留，各 300 字在旧 400 预算下各裁到 200。"""
    SD.reset_state()
    diag = run_collect(store, UMO_A, "[Scenario] She is cooking. [Anticipation] She will ask him.")
    assert diag["written"] is True
    row = SD.load_digest(store, UMO_A)
    assert row["scene"] == "She is cooking." and row["forecast"] == "She will ask him."
    probe = read_probe(store)
    assert probe["marker_scene"] is True and probe["marker_forecast"] is True
    SD.reset_state()
    scene, forecast = "场" * 200, "预" * 200
    parsed = SD.extract_digest("[Scenario]" + scene + "[Anticipation]" + forecast, make_config())
    assert parsed["scene"] == scene and parsed["forecast"] == forecast
    assert len(parsed["scene"]) == 200 and len(parsed["forecast"]) == 200
    parsed = SD.extract_digest("[Scenario]" + "场" * 300 + "[Anticipation]" + "预" * 300,
                               make_config(digest_max_chars=400))
    assert len(parsed["scene"]) == 200 and len(parsed["forecast"]) == 200

def test_t27_reasoning_beyond_scan_is_too_long(store):
    """v56：too_long 兜底仍在（标记落在扫描窗口之外 ⇒ 不覆盖旧值）。"""
    SD.reset_state()
    diag = run_collect(store, UMO_A, "【场景】旧【预想】旧" + "无关思考。" * 300,
                       config=make_config(max_reasoning_scan_chars=1000))
    assert diag["written"] is False and diag["reason"] == "no_markers"
    assert read_probe(store)["discard"] == "too_long"

def test_t28_marker_case_insensitive_and_body_violation(store):
    """v57：英文标记大小写不敏感；旧中文形态仍可解析；正文出现英文标记同样记违约。"""
    SD.reset_state()
    parsed = SD.extract_digest("[scenario] 她刚洗完澡 [ANTICIPATION] 她会问他要不要看电影", make_config())
    assert parsed["scene"] == "她刚洗完澡" and parsed["forecast"] == "她会问他要不要看电影"
    assert SD.extract_digest("【场景】甲【预想】乙", make_config())["scene"] == "甲"
    SD.reset_state()
    bind(store, UMO_A)
    diag = run_collect(store, UMO_A, "[SCENARIO] 她在厨房煮面 [Anticipation] 她会端来一碗热汤")
    assert diag["written"] is True
    assert read_probe(store)["marker_scene"] is True and read_probe(store)["marker_forecast"] is True
    SD.reset_state()
    run_response(store, "正文：[Scenario] 场景；[Anticipation] 预想。", "没有标记。")
    probe = read_probe(store)
    assert probe["marker_in_text"] is True and probe["discard"] == "reasoning_no_marker"

def test_t29_three_segments_parse_store_and_extend(store):
    """v57：三段齐全解析落库；apply_context 扩展段含意图；探针 marker_intent/intent_len。"""
    SD.reset_state()
    diag = run_collect(store, UMO_A, "[Scenario] 她在厨房煮面 [Willingness/Intent] 该主动一点 [Anticipation] 她会端汤")
    assert diag["written"] is True and SD.load_digest(store, UMO_A)["intent"] == "该主动一点"
    probe = read_probe(store)
    assert probe["marker_intent"] is True and probe["intent_len"] > 0
    query, state_line, _ = SD.apply_context("原话", store, make_config(), UMO_A)
    assert "该主动一点" in query and "该主动一点" in state_line and len(state_line) <= 150
    for marker in ("[Willingness / Intent]", "[Willingness]", "[Intent]", "【意愿】", "【主动程度】"):
        got = SD.extract_digest("[Scenario] 甲 " + marker + " 乙 [Anticipation] 丙", make_config())
        assert got["intent"] == "乙"

def test_t30_missing_intent_ok_and_old_two_segments_compat(store):
    """v57：缺第三段不 fail-closed（intent 空串）；旧【场景】/【预想】两段仍解析成功。"""
    SD.reset_state()
    diag = run_collect(store, UMO_A, "[Scenario] 她在厨房煮面 [Anticipation] 她会端汤")
    assert diag["written"] is True and diag["intent_len"] == 0 and SD.load_digest(store, UMO_A)["intent"] == ""
    parsed = SD.extract_digest("思考【场景】她在厨房煮面【预想】她会端汤", make_config())
    assert (parsed["scene"], parsed["forecast"], parsed["intent"]) == ("她在厨房煮面", "她会端汤", "")
    SD.reset_state()
    assert run_collect(store, UMO_A, "【场景】她在厨房煮面【预想】她会端汤")["written"] is True

def test_t31_control_tag_truncates_all_segments(store):
    """v57：三段遇到 <pc_ 控制标签立即截断（forecast 脏数据根因修复）。"""
    SD.reset_state()
    text = ("[Scenario] 她在厨房煮面 <pc_tts>[喘息]</pc_tts> [Willingness/Intent] 该主动 "
            "<pc_instr>气息未匀</pc_instr> [Anticipation] 她会端汤 <pc_tts>嗯</pc_tts>")
    parsed = SD.extract_digest(text, make_config())
    assert (parsed["scene"], parsed["intent"], parsed["forecast"]) == ("她在厨房煮面", "该主动", "她会端汤")
    SD.reset_state()
    run_collect(store, UMO_A, "[Scenario] 她在厨房煮面 [Anticipation] 她会端汤 <pc_tts>嗯</pc_tts>")
    assert SD.load_digest(store, UMO_A)["forecast"] == "她会端汤"

def test_t32_ensure_table_adds_intent_column_to_old_db(tmp_path):
    """v57：老库无 intent 列 ⇒ ensure_table 原地补列，不重建、旧两段仍可读。"""
    import sqlite3
    from contextlib import contextmanager
    conn = sqlite3.connect(str(tmp_path / "digest.db"))
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE window_digests (umo TEXT PRIMARY KEY, scene TEXT NOT NULL DEFAULT '', "
                 "forecast TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'none', turns_seen INTEGER "
                 "NOT NULL DEFAULT 0, created_ts TEXT NOT NULL, updated_ts TEXT NOT NULL)")
    conn.execute("INSERT INTO window_digests VALUES(?,?,?,?,?,?,?)",
                 (UMO_A, "旧场景", "旧预想", "cot", 1, now_iso(), now_iso()))
    @contextmanager
    def transaction():
        yield conn
    fake = SimpleNamespace(_conn=conn, transaction=transaction)
    SD.ensure_table(fake)
    SD.ensure_table(fake)  # 幂等：重复调用不抛错
    cols = {row[1] for row in conn.execute("PRAGMA table_info(window_digests)")}
    row = dict(conn.execute("SELECT * FROM window_digests WHERE umo=?", (UMO_A,)).fetchone())
    assert "intent" in cols and row["scene"] == "旧场景" and row["intent"] == ""
    conn.close()
