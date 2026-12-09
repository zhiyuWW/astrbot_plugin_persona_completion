# -*- coding: utf-8 -*-
"""场景摘要（v62）：只从主回复思考（reasoning）抽「场景/意愿/做法/预想」，扩展召回查询与裁决 state。
v62 裁决：默认指令改中文四段固定标记（缺意愿/做法不 fail-closed，但由探针显性化）；
v54 语义不变：指令只写在思考里、默认不剥离正文（仅应急）；抽不到必需标记即 fail-closed 不覆盖旧值。"""
from __future__ import annotations

import inspect
import logging
import time

from .constants import allowed_window_kinds, get_cfg
from .modes import normalize_mode
from . import scene_marks, scene_probe, scene_text

logger = logging.getLogger("astrbot.plugin.persona_completion")

TABLE = "window_digests"
SOURCE_COT = "cot"
SOURCE_NONE = "none"
DEFAULT_ENABLED = False  # v68：默认关闭——强行注入提示词模板会干扰模型语气、可能漏出思维链
MAX_REASONING_SCAN_CHARS = 20000
# v63：四段各 200 字合计约 800，模块级默认留到 1000（_conf_schema.json 默认必须同步一致）
DIGEST_MAX_CHARS = 1000
QUERY_EXTEND_CHARS = 150
MAX_AGE_TURNS = 18
ECHO_OVERLAP_BLOCK = 0.7
LOOKBACK_TURNS = 6
INSTRUCTION_EVERY_TURNS = 1
_INJECTED_MAX_CHARS = 6000
_STATE_LINE_CHARS = 150
_TEMPLATE_MISSING = object()  # v64：哨兵，区分「配置键缺失」与「键存在但值为空」
DEFAULT_INSTRUCTION = (
    "在思考里写四行内部备注（用户看不到）。以最近 {turns} 轮对话为据，四段必须齐全，缺任意一段即视为本次失败。\n"
    "【场景】现在正在发生什么 / What is happening now\n"
    "【意愿】我要主动到什么程度 / To what extent should I take initiative\n"
    "【做法】我该怎么做才能让他喜欢 / What should I do so that he will like it\n"
    "【预想】接下来会发生什么 / What will happen next\n"
    "每行不超过200字。四行只写在思考里：正文第一句必须是你对他说的话本身，正文里不得出现这些标记；"
    "也不可沿用你此前回复里出现过的两段旧格式——只写【场景】【预想】两段是错的，必须四段。"
)

# 仅内存状态：上一轮实际注入的条目正文、采集诊断、每窗口轮次计数
_LAST_INJECTED: dict = {}
_COLLECT_DIAG: dict = {}
_TURNS: dict = {}
_INSTR_TURNS: dict = {}

# v58：标记正则表与分段抽取拆到 core/scene_marks.py（表驱动，新增一段只需加一行表项）


def reset_state() -> None:
    """清空内存状态（测试与运行期诊断重置用）。"""
    for mapping in (_LAST_INJECTED, _COLLECT_DIAG, _TURNS, _INSTR_TURNS):
        mapping.clear()


def _num(config, key, default, cast=int):
    try:
        return cast(get_cfg(config, "scene." + key, default))
    except (TypeError, ValueError):
        return default


def enabled(config) -> bool:
    """场景摘要总开关（缺键按关闭处理，避免给旧配置凭空加行为）。"""
    return bool(get_cfg(config, "scene.enabled", DEFAULT_ENABLED))


def binding_gate_reason(config, binding):
    """注入对象门禁：返回 skip 原因，None 表示放行（pipeline 与采集侧共用同一实现）。"""
    if not bool(get_cfg(config, "injection.enabled", True)):
        return "skip：注入总开关关闭"
    if binding is None:
        if bool(get_cfg(config, "injection.require_binding", True)):
            return "skip：未配置注入对象"
        return None
    if not bool(getattr(binding, "enabled", True)):
        return "skip：注入对象已停用"
    return "skip：注入模式为 off" if normalize_mode(getattr(binding, "mode", "")) == "off" else None


def window_kind_reason(config, kind: str) -> str:
    """窗口类型门禁：kind 未知默认阻断（显式 allow_unknown_kind 才放行）。"""
    if not kind:
        return "" if bool(get_cfg(config, "injection.allow_unknown_kind", False)) else "window_kind_unknown"
    return "" if kind in allowed_window_kinds(config) else "window_kind_blocked"


def extract_digest(reasoning, config=None):
    """从 reasoning 尾部按 scene_marks.SEGMENTS 抽四段；scene+forecast 都非空才返回 dict。

    v58：顺序为 Scenario → Willingness/Intent → Approach → Anticipation；intent/approach 为可
    选段，缺失存空串、不 fail-closed（旧两段/三段输出继续成功）；四段遇 <pc_ 控制标签立即截断。
    """
    scan = max(1, _num(config, "max_reasoning_scan_chars", MAX_REASONING_SCAN_CHARS))
    budget = max(40, _num(config, "digest_max_chars", DIGEST_MAX_CHARS))
    return scene_marks.extract(reasoning, scan, budget)


def _bigrams(text) -> set:
    clean = "".join(ch for ch in str(text or "") if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    return {clean[i:i + 2] for i in range(len(clean) - 1)} if len(clean) >= 2 else set()


def echo_overlap(digest_text, injected_text) -> float:
    """digest 的 bigram 有多大比例也出现在注入正文里（0~1）。"""
    digest, injected = _bigrams(digest_text), _bigrams(injected_text)
    if not digest or not injected:
        return 0.0
    return len(digest & injected) / float(len(digest))


def remember_injection(store, umo, injected_ids) -> None:
    """记录本窗口上一轮实际注入的条目正文（仅内存，供回显去污染；不新增存储）。"""
    try:
        ids = [str(item) for item in (injected_ids or []) if str(item)]
        if not umo or store is None or not ids:
            if umo:
                _LAST_INJECTED.pop(str(umo), None)
            return
        texts = [text for text in (str(getattr(store.get_entry(eid), "text", "") or "") for eid in ids[:8]) if text]
        if texts:
            _LAST_INJECTED[str(umo)] = " ".join(texts)[:_INJECTED_MAX_CHARS]
        else:
            _LAST_INJECTED.pop(str(umo), None)
    except Exception as exc:  # noqa: BLE001 - 记录失败不影响注入
        logger.warning("[persona_completion] 注入正文记忆失败（已忽略）：%s", exc)


def last_injected(umo) -> str:
    """上一轮实际注入的条目正文（仅内存；v74 推理增强用它做防自我强化比对）。"""
    return _LAST_INJECTED.get(str(umo or ""), "")


def ensure_table(store) -> None:
    """老库兜底建表（正常路径由 core.models.init_schema 建）。"""
    conn = getattr(store, "_conn", None)
    if conn is None:
        return
    with store.transaction():
        conn.execute("CREATE TABLE IF NOT EXISTS %s (umo TEXT PRIMARY KEY, scene TEXT NOT NULL "
                     "DEFAULT '', forecast TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT "
                     "'none', turns_seen INTEGER NOT NULL DEFAULT 0, created_ts TEXT NOT NULL, "
                     "updated_ts TEXT NOT NULL, intent TEXT NOT NULL DEFAULT '', approach TEXT NOT "
                     "NULL DEFAULT '')" % TABLE)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(%s)" % TABLE)}
        for column in ("intent", "approach"):  # v57/v58 老库补列（已有则跳过；不重建表、不丢数据）
            if column in cols:
                continue
            try:
                conn.execute("ALTER TABLE %s ADD COLUMN %s TEXT NOT NULL DEFAULT ''" % (TABLE, column))
            except Exception:  # noqa: BLE001 - 补列失败不影响读路径
                pass


def load_digest(store, umo, ensure=True):
    """单行主键查询；失败返回 None（读路径绝不抛错、不做任何外部调用）。ensure=False 为只读分支：不建表、不发起写事务。"""
    try:
        if ensure: ensure_table(store)
        row = store._one("SELECT * FROM %s WHERE umo=?" % TABLE, (umo,))
        return dict(row) if row else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[persona_completion] 场景摘要读取失败（已忽略）：%s", exc)
        return None


def _upsert(store, umo, parsed) -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    turns = max(1, int(_TURNS.get(umo, 0) or 0))
    with store.transaction():
        store._conn.execute(
            "INSERT INTO %s(umo,scene,forecast,intent,approach,source,turns_seen,created_ts,updated_ts) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(umo) DO UPDATE SET scene=excluded.scene, "
            "forecast=excluded.forecast, intent=excluded.intent, approach=excluded.approach, "
            "source=excluded.source, turns_seen=max(%s.turns_seen+1, excluded.turns_seen), "
            "updated_ts=excluded.updated_ts" % (TABLE, TABLE),
            (umo, parsed["scene"], parsed["forecast"], parsed["intent"], parsed["approach"],
             SOURCE_COT, turns, now, now))


def _has_encrypted_think(resp) -> bool:
    """加密思考（ThinkPart.encrypted 非空而 think 空）→ 不可读，不覆盖。"""
    chain = getattr(resp, "result_chain", None)
    parts = getattr(chain, "chain", None)
    if parts is None and isinstance(chain, (list, tuple)):
        parts = chain
    for part in list(parts or []):
        encrypted = part.get("encrypted") if isinstance(part, dict) else getattr(part, "encrypted", None)
        think = part.get("think") if isinstance(part, dict) else getattr(part, "think", None)
        if encrypted and not str(think or "").strip():
            return True
    return False


def _finish(store, umo, resp, diag, discard, stored, reasoning=None):
    """统一出口：内存诊断 + kv 探针（所有分支都留痕）；reasoning 原样交给探针取样。"""
    _COLLECT_DIAG[str(umo)] = dict(diag)
    scene_probe.write(store, umo, resp, discard, stored, reasoning, diag)
    return diag


def collect(store, config, umo, kind, resp, binding, visible=None):
    """采集一次思考 → window_digests（fail-closed：每个分支都写探针 discard）。

    v54：摘要只从 reasoning 抽；可见正文不再作摘要来源，只用于违约诊断（marker_in_text）。
    """
    reasoning = str(getattr(resp, "reasoning_content", "") or "")
    body = scene_text.visible_text(resp) if visible is None else str(visible or "")
    diag = {"scene_source": SOURCE_NONE, "reasoning_len": 0, "echo_blocked": 0,
            "digest_len": 0, "written": False, "reason": "disabled",
            "parse_style": "none", "digest_source": "none", "text_chars": len(body),
            "marker_in_text": scene_marks.has_marker(body),
            "strip_body": bool(get_cfg(config, "scene.strip_body", False))}
    diag["instr_custom"] = str(get_cfg(config, "scene.instruction_template", "") or "").strip() not in ("", DEFAULT_INSTRUCTION)
    if not enabled(config) or store is None or not umo:
        return _finish(store, umo, resp, diag, "window_blocked", False, reasoning)
    gate = binding_gate_reason(config, binding) or window_kind_reason(config, kind)
    if gate:
        diag["reason"] = gate
        return _finish(store, umo, resp, diag, "window_blocked", False, reasoning)
    diag["reasoning_len"] = len(reasoning)
    if _has_encrypted_think(resp):
        diag["reason"] = "encrypted_think"
        return _finish(store, umo, resp, diag, "encrypted", False, reasoning)
    if not reasoning.strip():
        diag["reason"] = "empty_reasoning"
        return _finish(store, umo, resp, diag, "empty_reasoning", False, reasoning)
    parsed = extract_digest(reasoning, config)
    if parsed is None:
        scan = max(1, _num(config, "max_reasoning_scan_chars", MAX_REASONING_SCAN_CHARS))
        if len(reasoning) > scan:
            diag["reason"] = "no_markers"
            return _finish(store, umo, resp, diag, "too_long", False, reasoning)
        if diag["marker_in_text"]:  # 正文有标记而思考里没有：v54 新原因码，不覆盖旧值
            diag["reason"] = "reasoning_no_marker"
            return _finish(store, umo, resp, diag, "reasoning_no_marker", False, reasoning)
        diag["reason"] = "no_markers"
        return _finish(store, umo, resp, diag, "marker_missing", False, reasoning)
    diag.update(parse_style=parsed["parse_style"], digest_source="reasoning",
                intent_len=len(parsed["intent"]), approach_len=len(parsed["approach"]),
                scene_len=len(parsed["scene"]), forecast_len=len(parsed["forecast"]))
    text = "【场景】%s【预想】%s【意愿】%s【做法】%s" % (parsed["scene"], parsed["forecast"],
                                                    parsed["intent"], parsed["approach"])
    overlap = echo_overlap(text, _LAST_INJECTED.get(str(umo), ""))
    diag["echo_overlap"] = round(overlap, 3)
    if overlap >= float(_num(config, "echo_overlap_block", ECHO_OVERLAP_BLOCK, float)):
        diag.update(echo_blocked=1, reason="echo")
        return _finish(store, umo, resp, diag, "echo_block", False, reasoning)
    try:
        ensure_table(store)
        _upsert(store, umo, parsed)
    except Exception as exc:  # noqa: BLE001 - 采集失败绝不影响主回复
        logger.warning("[persona_completion] 场景摘要落库失败（已忽略）：%s", exc)
        diag["reason"] = "store_error"
        return _finish(store, umo, resp, diag, "db_error", False, reasoning)
    diag.update(scene_source=SOURCE_COT, written=True, reason="ok", digest_len=len(text))
    return _finish(store, umo, resp, diag, "none", True, reasoning)


async def _resolve_window(plugin, umo: str) -> dict:
    pipeline = getattr(plugin, "pipeline", None)
    resolver = getattr(pipeline, "window_resolver", None) if pipeline is not None else None
    if not callable(resolver):
        return {"umo": umo}
    try:
        value = resolver(umo)
        if inspect.isawaitable(value):
            value = await value
        if value is None:
            return {"umo": umo}
        return dict(value) if isinstance(value, dict) else {"umo": umo, "kind": str(getattr(value, "kind", "") or "")}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[persona_completion] 场景摘要窗口解析失败（按未知窗口处理）：%s", exc)
        return {"umo": umo}


def _strip_body(store, config, resp, body, diag) -> None:
    """可选应急剥离：仅 scene.strip_body=true 时删正文两行（v54 默认关闭，不做剥离）。"""
    if not diag.get("marker_in_text") or not bool(get_cfg(config, "scene.strip_body", False)):
        return
    parsed = extract_digest(body, config) if body else None
    if parsed is None:
        return
    removed, skipped = scene_text.strip_resp(resp, body, parsed["starts"])
    scene_probe.note_strip(store, removed, skipped)


async def on_response(plugin, event, resp) -> None:
    """on_llm_response 入口：异常只记 warning，绝不影响主回复链（宿主 hook 抛错会伤主链路）。"""
    try:
        store, config = getattr(plugin, "store", None), getattr(plugin, "config", None) or {}
        umo = getattr(event, "unified_msg_origin", None) or getattr(event, "umo", None)
        umo = str(umo or "")
        if store is None or not umo:
            return
        window = await _resolve_window(plugin, umo)
        kind = str((window or {}).get("kind", "") or "").strip().lower()
        getter = getattr(store, "get_target", None)
        binding = getter(umo) if callable(getter) else None
        body = scene_text.visible_text(resp)
        diag = collect(store, config, umo, kind, resp, binding, visible=body)
        _strip_body(store, config, resp, body, diag)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[persona_completion] 场景摘要采集失败（已忽略）：%s", exc)


def _extension_text(scene: str, forecast: str, intent: str, approach: str, limit: int) -> str:
    """≤limit 的扩展段：超长优先保留预想、意愿、做法，再取场景尾部。"""
    parts = [("【预想】" + scene_marks.clip_sentence(forecast, max(1, limit - len("【预想】"))))[:limit]]
    for label, value in (("【意愿】", intent), ("【做法】", approach)):
        room = max(0, limit - sum(len(part) for part in parts) - len(label))
        if value and room > 0:
            parts.append((label + scene_marks.clip_sentence(value, room))[:room + len(label)])
    run, room = "".join(parts), limit - sum(len(part) for part in parts) - len("【场景】")
    return run[:limit] if room <= 0 else "【场景】" + scene[-room:] + run


def apply_context(query, store, config, umo):
    """读 digest 扩展召回查询；返回 (query, state_line, diag)，不满足条件时 query 逐字不变。"""
    base = str(query or "")
    diag = {"scene_source": SOURCE_NONE, "digest_age_turns": 0, "digest_len": 0,
            "reasoning_len": 0, "echo_blocked": 0}
    if not enabled(config) or store is None or not umo:
        return base, "", diag
    umo = str(umo)
    _TURNS[umo] = int(_TURNS.get(umo, 0) or 0) + 1
    row = load_digest(store, umo)
    collected = _COLLECT_DIAG.get(umo) or {}
    diag["reasoning_len"] = int(collected.get("reasoning_len") or 0)
    diag["echo_blocked"] = int(collected.get("echo_blocked") or 0)
    if not row:
        return base, "", diag
    scene, forecast = str(row.get("scene") or ""), str(row.get("forecast") or "")
    intent, approach = str(row.get("intent") or ""), str(row.get("approach") or "")
    source, seen = str(row.get("source") or SOURCE_NONE), int(row.get("turns_seen") or 0)
    age = max(0, int(_TURNS[umo]) - seen)
    diag.update(scene_source=source, digest_age_turns=age,
                digest_len=len(scene) + len(forecast) + len(intent) + len(approach))
    if source != SOURCE_COT or seen <= 0 or not scene or not forecast:
        return base, "", diag
    if age > _num(config, "max_age_turns", MAX_AGE_TURNS):
        return base, "", diag
    limit = max(20, _num(config, "query_extend_chars", QUERY_EXTEND_CHARS))
    extension = _extension_text(scene, forecast, intent, approach, limit)
    if not extension:
        return base, "", diag
    return (base + "\n" + extension if base else extension), extension[:_STATE_LINE_CHARS], diag


def stored_extension(store, config, umo):
    """v75 只读扩展：读 window_digests 并拼 <=150 字扩展段（不改写行数据、不发起写事务、不产 marker）。

    与 apply_context 区别：不看 scene.enabled，供 reasoning 后缀为空时兜底；走 load_digest(ensure=False)
    只读分支，表缺失/任何异常均 fail-open 返回空串；返回 (extension, diag)，无行/过期时为空串。
    """
    diag = {"scene_source": SOURCE_NONE, "digest_age_turns": 0, "extension_chars": 0}
    if store is None or not umo:
        return "", diag
    key = str(umo)
    _TURNS[key] = int(_TURNS.get(key, 0) or 0) + 1
    row = load_digest(store, key, ensure=False)
    if not row:
        return "", diag
    scene, forecast = str(row.get("scene") or ""), str(row.get("forecast") or "")
    intent, approach = str(row.get("intent") or ""), str(row.get("approach") or "")
    source, seen = str(row.get("source") or SOURCE_NONE), int(row.get("turns_seen") or 0)
    age = max(0, int(_TURNS[key]) - seen)
    diag.update(scene_source=source, digest_age_turns=age)
    if source != SOURCE_COT or seen <= 0 or not scene or not forecast:
        return "", diag
    if age > _num(config, "max_age_turns", MAX_AGE_TURNS):
        return "", diag
    extension = _extension_text(scene, forecast, intent, approach, QUERY_EXTEND_CHARS)
    diag["extension_chars"] = len(extension)
    return extension, diag


def template_setting(config):
    """用户配置的模板原文（strip 后）：None=键缺失（调用方回退默认），str=显式值（可能空串）。"""
    raw = get_cfg(config, "scene.instruction_template", _TEMPLATE_MISSING)
    return None if raw is _TEMPLATE_MISSING else str(raw or "").strip()


def instruction_text(config, umo) -> str:
    """读 scene.instruction_template（{turns} 换为回溯轮数）。

    v64 分流：配置键**缺失** ⇒ 回退 DEFAULT_INSTRUCTION（老配置向后兼容）；键**存在但值为空/
    纯空白** ⇒ 视为用户主动不用模板，返回空串（注入侧据此跳过该 part，见 core/injection.py:131）。"""
    if not enabled(config) or not umo:
        return ""
    every = max(1, _num(config, "instruction_every_turns", INSTRUCTION_EVERY_TURNS))
    if every > 1 and int(_TURNS.get(str(umo), 0) or 0) % every != 0:
        return ""
    lookback = max(1, _num(config, "lookback_turns", LOOKBACK_TURNS))
    _INSTR_TURNS[str(umo)] = int(_INSTR_TURNS.get(str(umo), 0) or 0) + 1
    template = template_setting(config)
    if template is None:
        template = DEFAULT_INSTRUCTION
    return template.replace("{turns}", str(lookback))
