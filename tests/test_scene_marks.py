# -*- coding: utf-8 -*-
"""v58 场景摘要四段（[Approach]）测试：表驱动解析、缺段兼容、别名、老库补列、控制标签截断。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from core import scene_digest as SD
from core import scene_marks as SM
from core import scene_probe as SP
from core.models import TargetBinding, now_iso
from core.store import LibraryStore

ROOT = Path(__file__).resolve().parent.parent
UMO = "webchat:FriendMessage:v58-window"


def make_config(**scene):
    config = {"injection": {"enabled": True, "require_binding": True,
                            "allowed_window_kinds": ["private"]},
              "scene": {"enabled": True, "strip_body": False}}
    config["scene"].update(scene)
    return config


def run_collect(store, reasoning, umo=UMO, config=None):
    """绑定注入对象后采集一次 reasoning；返回采集诊断。"""
    store.upsert_target(TargetBinding(umo=umo, enabled=True, mode="inject",
                                      allowed_types=["intimate"]))
    return SD.collect(store, config or make_config(), umo, "private",
                      SimpleNamespace(reasoning_content=reasoning, result_chain=None),
                      store.get_target(umo))


def old_db(path):
    """造一个 v56 老库（window_digests 只有 scene/forecast，无 intent/approach 列）。"""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE window_digests (umo TEXT PRIMARY KEY, scene TEXT NOT NULL DEFAULT '', "
                 "forecast TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'none', turns_seen "
                 "INTEGER NOT NULL DEFAULT 0, created_ts TEXT NOT NULL, updated_ts TEXT NOT NULL)")
    conn.execute("INSERT INTO window_digests VALUES(?,?,?,?,?,?,?)",
                 (UMO, "旧场景", "旧预想", "cot", 1, now_iso(), now_iso()))
    conn.commit()
    return conn


def test_four_segments_parse_store_probe_and_extend(store):
    """① 四段齐全 → scene/intent/approach/forecast 全落库，探针与召回扩展都带第四段。"""
    SD.reset_state()
    diag = run_collect(store, "[Scenario] 她在厨房煮面 [Willingness/Intent] 该主动一点 "
                              "[Approach] 先夸她厨艺 [Anticipation] 她会端来一碗汤")
    assert diag["written"] is True and diag["reason"] == "ok"
    row = SD.load_digest(store, UMO)
    assert (row["scene"], row["intent"], row["approach"], row["forecast"]) == (
        "她在厨房煮面", "该主动一点", "先夸她厨艺", "她会端来一碗汤")
    probe = SP.load(store)
    assert probe["marker_approach"] is True and probe["approach_len"] > 0
    assert probe["marker_intent"] is True and probe["intent_len"] > 0
    query, state_line, _ = SD.apply_context("原话", store, make_config(), UMO)
    assert "先夸她厨艺" in query and "先夸她厨艺" in state_line and len(state_line) <= 150
    assert [name for name, _regex, _required in SM.SEGMENTS] == ["scene", "intent", "approach", "forecast"]


def test_missing_optional_segments_stored_empty(store):
    """② 缺 intent 或缺 approach 都不 fail-closed：缺的存空串，另一段照常解析。"""
    SD.reset_state()
    for text, intent, approach in (
            ("[Scenario] 甲 [Approach] 乙 [Anticipation] 丙", "", "乙"),
            ("[Scenario] 甲 [Willingness/Intent] 乙 [Anticipation] 丙", "乙", ""),
            ("[Scenario] 甲 [Anticipation] 丙", "", "")):
        diag = run_collect(store, text)
        assert diag["written"] is True and diag["reason"] == "ok", text
        row = SD.load_digest(store, UMO)
        assert (row["scene"], row["forecast"]) == ("甲", "丙")
        assert (row["intent"], row["approach"]) == (intent, approach), text
        assert diag["intent_len"] == len(intent) and diag["approach_len"] == len(approach)


def test_old_two_segment_output_still_parses(store):
    """③ 旧【场景】/【预想】两段输出仍成功，intent/approach 为空串（向后兼容）。"""
    SD.reset_state()
    assert run_collect(store, "【场景】她在厨房煮面【预想】她会端来一碗汤")["written"] is True
    assert SD.load_digest(store, UMO)["approach"] == ""
    parsed = SD.extract_digest("【场景】甲【预想】乙", make_config())
    assert (parsed["scene"], parsed["forecast"], parsed["intent"], parsed["approach"]) == (
        "甲", "乙", "", "")


def test_approach_aliases_case_and_fullwidth(store):
    """④ [Approach] 别名：大小写、内部空格、[做法]、【做法】、[How] 都能解析。"""
    for marker in ("[Approach]", "[approach]", "[ APPROACH ]", "[做法]", "【做法】", "[How]", "**做法**"):
        parsed = SD.extract_digest("[Scenario] 甲 " + marker + " 乙 [Anticipation] 丙", make_config())
        assert parsed is not None and parsed["approach"] == "乙", marker
    SD.reset_state()
    assert run_collect(store, "[Scenario] 甲 [做法] 乙 [Anticipation] 丙")["written"] is True
    assert SD.load_digest(store, UMO)["approach"] == "乙"


def test_control_tag_truncates_approach_and_forecast(store):
    """⑤ 四段遇 <pc_ 控制标签立即截断（v57 的 forecast 脏数据修复对第四段同样生效）。"""
    SD.reset_state()
    text = ("[Scenario] 她在厨房煮面 <pc_tts>嗯</pc_tts> [Willingness/Intent] 该主动 "
            "[Approach] 先夸她 <pc_instr>气息未匀</pc_instr> [Anticipation] 她会端汤 <pc_tts>嗯</pc_tts>")
    parsed = SD.extract_digest(text, make_config())
    assert (parsed["scene"], parsed["intent"], parsed["approach"], parsed["forecast"]) == (
        "她在厨房煮面", "该主动", "先夸她", "她会端汤")
    assert run_collect(store, text)["written"] is True
    assert SD.load_digest(store, UMO)["forecast"] == "她会端汤"


def test_old_db_approach_column_added_idempotent(tmp_path):
    """⑥ 老库无 approach 列：ensure_table 与 migrate_schema_columns 都原地补列、幂等、不丢数据。"""
    conn = old_db(tmp_path / "ensure.db")

    @contextmanager
    def transaction():
        yield conn
    fake = SimpleNamespace(_conn=conn, transaction=transaction)
    SD.ensure_table(fake)
    SD.ensure_table(fake)  # 幂等：重复调用不抛错
    cols = {row[1] for row in conn.execute("PRAGMA table_info(window_digests)")}
    row = dict(conn.execute("SELECT * FROM window_digests WHERE umo=?", (UMO,)).fetchone())
    assert {"intent", "approach"} <= cols
    assert (row["scene"], row["intent"], row["approach"]) == ("旧场景", "", "")
    conn.close()

    path = tmp_path / "migrate.db"
    old_db(path).close()
    store = LibraryStore(str(path))
    store.migrate_schema_columns()  # 重复执行幂等
    cols = {row[1] for row in store._rows("PRAGMA table_info(window_digests)")}
    assert {"intent", "approach"} <= cols
    kept = store._one("SELECT scene, approach FROM window_digests WHERE umo=?", (UMO,))
    assert kept["scene"] == "旧场景" and kept["approach"] == ""
    store.close()


def test_default_instruction_matches_schema_verbatim(store):
    """v74：scene 配置组已从 schema 删除（标记协议废弃），旧模块常量暂留待清理。"""
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert "scene" not in schema
    assert schema["reasoning"]["items"]["enabled"]["default"] is False
    assert SD.DEFAULT_INSTRUCTION  # 旧模块暂留源码树，不再接线
    assert "【场景】" in SD.DEFAULT_INSTRUCTION
