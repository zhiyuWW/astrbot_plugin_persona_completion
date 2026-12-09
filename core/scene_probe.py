# -*- coding: utf-8 -*-
"""场景摘要探针（v51，v54 语义）：把每次采集判定写入 kv 单键 scene_diag，供真机运行定位失败原因。

只做观测：不改变采集判定；kv 读/写失败只记 warning，绝不影响主回复链。字段（最后一次 + 累计）：
handled 累计进入采集判定次数 / inject_turns 累计注入尝试次数（injection 侧 +1）/
last_ts / last_umo_sha12（umo 的 sha256 前 12 位，不写明文）/ reasoning_chars /
reasoning_full_len / reasoning_sample（单行化头尾样本，≤2000 字，只落 kv 不打日志；marker_*/missing_segments 仍按完整 reasoning 判定）/
has_plain_scene / has_plain_forecast / think_parts / encrypted_parts / marker_scene / marker_forecast /
marker_intent（v57：第三段标记）/ intent_len（第三段字数）/ marker_approach（v58：第四段标记）/ approach_len（v58：第四段字数）/ instr_turns / instr_custom（v56：用户是否自定义指令模板）/ parse_style / digest_source（v54：reasoning|none，正文不再作摘要来源）/ text_chars /
marker_in_text（正文出现标记 = 违约）/ violation_turns（累计违约轮数）/ strip_body（应急开关）/
stripped / strip_skipped（仅 strip_body 开启时才可能非 0）/
v62 缺段显性化：missing_segments（本轮缺的段名，逗号连接，齐全时空串）/ scene_len / forecast_len /
turns_missing_intent / turns_missing_approach（累计缺段轮数；缺段不 fail-closed，只让缺口可见）/
discard（none|empty_reasoning|encrypted|marker_missing|reasoning_no_marker|echo_block|
window_blocked|too_long|db_error）/ stored。not_invoked 不写入：面板在 handled==0 且 inject_turns>0 时判读为「未被调用」。
"""
from __future__ import annotations

import hashlib
import logging
import re
import time

logger = logging.getLogger("astrbot.plugin.persona_completion")

KEY = "scene_diag"
_SCENE_MARK = re.compile(r"\[\s*Scenario\s*\]|【\s*(?:场景|場景)\s*】|\[\s*(?:场景|場景)\s*\]", re.I)
_FORECAST_MARK = re.compile(r"\[\s*Anticipation\s*\]|【\s*(?:预想|預想)\s*】|\[\s*(?:预想|預想)\s*\]", re.I)
_INTENT_MARK = re.compile(r"\[\s*Willingness\s*/\s*Intent\s*\]|\[\s*Willingness\s*\]|\[\s*Intent\s*\]|"
                          r"【\s*(?:意愿|意願|主动程度|主動程度)\s*】|\[\s*(?:意愿|意願|主动程度|主動程度)\s*\]", re.I)
# v58 第四段标记：[Approach]（容忍空格与大小写）+ 别名 [How] / [做法] / 【做法】
_APPROACH_MARK = re.compile(r"\[\s*Approach\s*\]|\[\s*How\s*\]|【\s*做法\s*】|\[\s*做法\s*\]", re.I)
# v63 推理样本：原文 ≤2000 整段返回；超长时「前 800 + … + 后 1199」，硬上限 2000
# （只落 kv，不进日志；四段各 200 字合计约 800，2000 足够看到四段原文）。
SAMPLE_MAX, SAMPLE_HEAD = 2000, 800
SAMPLE_TAIL = SAMPLE_MAX - SAMPLE_HEAD - 1  # 1199，头 + … + 尾恰好 2000


def sample_text(reasoning) -> str:
    """把原文压成单行（CR/LF/Tab 与连续空白→单个空格）再取头尾样本，硬上限 2000 字。"""
    text = " ".join(str(reasoning or "").split())
    if len(text) <= SAMPLE_MAX:
        return text
    return text[:SAMPLE_HEAD] + "…" + text[-SAMPLE_TAIL:]


def plain_flags(text: str) -> tuple:
    """原文（不区分大小写）是否出现场景 / 预想类字样，与是否加了【】标记无关。"""
    low = str(text or "").lower()
    scene = "场景" in low or "scene" in low
    forecast = "预想" in low or "预测" in low or "forecast" in low
    return scene, forecast


def load(store) -> dict:
    """读 scene_diag（缺省或读取失败返回空 dict，绝不抛错）。"""
    try:
        value = store.get_kv(KEY, {}) if store is not None else {}
        return dict(value) if isinstance(value, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 探针不可用不影响采集
        logger.warning("[persona_completion] 场景探针读取失败（已忽略）：%s", exc)
        return {}


def _reasoning(resp) -> str:
    return str(getattr(resp, "reasoning_content", "") or "")


def _parts(resp) -> tuple:
    """统计思考部件 / 加密部件数（ThinkPart 可能是对象或 dict）。"""
    chain = getattr(resp, "result_chain", None)
    parts = getattr(chain, "chain", None)
    if parts is None and isinstance(chain, (list, tuple)):
        parts = chain
    think = encrypted = 0
    for part in list(parts or []):
        if isinstance(part, dict):
            think += 1 if str(part.get("think") or "").strip() else 0
            encrypted += 1 if part.get("encrypted") else 0
        else:
            think += 1 if str(getattr(part, "think", "") or "").strip() else 0
            encrypted += 1 if getattr(part, "encrypted", None) else 0
    return think, encrypted


# v62：四段固定顺序（与 core/scene_marks.SEGMENTS 的段名一致）与缺口判定
SEGMENT_NAMES = ("场景", "预想", "意愿", "做法")


def _segment_gaps(reasoning: str, info: dict) -> list:
    """本轮缺哪几段：标记缺失，或已解析出摘要但该段长度为 0；只做观测、不影响采集判定。"""
    parsed = str(info.get("digest_source") or "") == "reasoning"
    flags = (bool(_SCENE_MARK.search(reasoning)), bool(_FORECAST_MARK.search(reasoning)),
             bool(_INTENT_MARK.search(reasoning)), bool(_APPROACH_MARK.search(reasoning)))
    lengths = (int(info.get("scene_len") or 0), int(info.get("forecast_len") or 0),
               int(info.get("intent_len") or 0), int(info.get("approach_len") or 0))
    return [name for name, flag, length in zip(SEGMENT_NAMES, flags, lengths)
            if not flag or (parsed and length <= 0)]


def _instr_turns(umo) -> int:
    """读 scene_digest 的指令计数（内存态；延迟导入避免循环依赖）。"""
    try:
        from . import scene_digest
        counter = getattr(scene_digest, "_INSTR_TURNS", None) or {}
        return int(counter.get(str(umo or ""), 0) or 0)
    except Exception:  # noqa: BLE001 - 探针取值失败不影响采集
        return 0


def write(store, umo, resp, discard, stored, text=None, diag=None) -> None:
    """写一次采集判定：handled 自增，其余字段覆盖为最后一次；失败只记 warning。

    text 是采集侧本轮实际看到的 reasoning 原文；缺省时回落到 resp.reasoning_content。
    diag 是本轮采集诊断（parse_style/digest_source/text_chars/marker_in_text/strip_body）；
    marker_in_text=true 记一次违约（v54：标记应只写在思考里，写进正文即违约）。
    """
    if store is None:
        return
    try:
        state = load(store)
        info = diag or {}
        reasoning = _reasoning(resp) if text is None else str(text or "")
        think, encrypted = _parts(resp)
        has_scene, has_forecast = plain_flags(reasoning)
        gaps = _segment_gaps(reasoning, info)
        state.update(
            handled=int(state.get("handled") or 0) + 1,
            last_ts=time.strftime("%Y-%m-%d %H:%M:%S"),
            last_umo_sha12=hashlib.sha256(str(umo or "").encode("utf-8")).hexdigest()[:12],
            reasoning_chars=len(reasoning), reasoning_full_len=len(reasoning),
            reasoning_sample=sample_text(reasoning),
            has_plain_scene=has_scene, has_plain_forecast=has_forecast,
            think_parts=think, encrypted_parts=encrypted,
            marker_scene=bool(_SCENE_MARK.search(reasoning)),
            marker_forecast=bool(_FORECAST_MARK.search(reasoning)),
            marker_intent=bool(_INTENT_MARK.search(reasoning)),
            intent_len=int(info.get("intent_len") or 0),
            marker_approach=bool(_APPROACH_MARK.search(reasoning)),
            approach_len=int(info.get("approach_len") or 0),
            scene_len=int(info.get("scene_len") or 0),
            forecast_len=int(info.get("forecast_len") or 0),
            missing_segments=",".join(gaps),
            turns_missing_intent=int(state.get("turns_missing_intent") or 0) + (1 if "意愿" in gaps else 0),
            turns_missing_approach=int(state.get("turns_missing_approach") or 0) + (1 if "做法" in gaps else 0),
            discard=str(discard or "none"), stored=bool(stored),
            instr_turns=_instr_turns(umo), instr_custom=bool(info.get("instr_custom")),
            parse_style=str(info.get("parse_style") or "none"),
            digest_source=str(info.get("digest_source") or "none"),
            text_chars=int(info.get("text_chars") or 0),
            marker_in_text=bool(info.get("marker_in_text")),
            stripped=0, strip_skipped=0,
            strip_body=bool(info.get("strip_body")),
            violation_turns=int(state.get("violation_turns") or 0) + (1 if info.get("marker_in_text") else 0))
        store.set_kv(KEY, state)
    except Exception as exc:  # noqa: BLE001 - 探针失败绝不影响主回复
        logger.warning("[persona_completion] 场景探针写入失败（已忽略）：%s", exc)


def note_strip(store, removed, skipped=0) -> None:
    """记录应急删除结果（仅 strip_body=true 时调用）：removed=删掉行数；skipped=1 表示因多组件放弃。"""
    if store is None:
        return
    try:
        state = load(store)
        state.update(stripped=int(removed or 0), strip_skipped=int(skipped or 0))
        store.set_kv(KEY, state)
    except Exception as exc:  # noqa: BLE001 - 探针失败不影响主回复
        logger.warning("[persona_completion] 场景探针删除计数失败（已忽略）：%s", exc)


def bump_inject(store) -> None:
    """每轮注入尝试把 inject_turns +1（读改写；失败吞掉只记 warning）。"""
    if store is None:
        return
    try:
        state = load(store)
        state["inject_turns"] = int(state.get("inject_turns") or 0) + 1
        store.set_kv(KEY, state)
    except Exception as exc:  # noqa: BLE001 - 探针失败绝不影响注入
        logger.warning("[persona_completion] 场景探针注入计数失败（已忽略）：%s", exc)
