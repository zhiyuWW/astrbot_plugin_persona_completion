# -*- coding: utf-8 -*-
"""场景摘要标记表与分段抽取（v58）：把「标记正则表 + 按表切段」从 core/scene_digest.py 拆出来。

用途：场景摘要只从主回复思考（reasoning）里按标记抽四段——Scenario / Willingness-Intent /
Approach / Anticipation。标记形态与解析顺序集中在本模块的 SEGMENTS 表里，新增一段只需加
一行表项，主模块不再堆 if/else；scene_digest 只保留落库、注入、探针等流程代码。
约定：scene 与 forecast 为必需段（缺任一即解析失败、不覆盖旧值）；intent / approach 为可选段，
缺失存空串、不 fail-closed（旧两段/三段输出继续可解析）。所有段遇 <pc_ 控制标签立即截断。
无第三方依赖；公开函数只有 clean / clip_sentence / has_marker / extract。
"""
from __future__ import annotations

import re

SENTENCE_ENDS = "。！？!?；;."

# 标记宽容形态：全角/半角方括号、加粗、大小写、内部空格
_SCENE_RE = re.compile(r"\[\s*Scenario\s*\]|【\s*(?:场景|場景)\s*】|\[\s*(?:场景|場景)\s*\]|\*\*\s*(?:场景|場景)\s*\*\*|場景", re.I)
_INTENT_RE = re.compile(r"\[\s*Willingness\s*/\s*Intent\s*\]|\[\s*Willingness\s*\]|\[\s*Intent\s*\]|"
                        r"【\s*(?:意愿|意願|主动程度|主動程度)\s*】|\[\s*(?:意愿|意願|主动程度|主動程度)\s*\]|"
                        r"\*\*\s*(?:意愿|意願|主动程度|主動程度)\s*\*\*", re.I)
# v58 第四段：我该怎么做才能让他喜欢（别名 [How] / [做法] / 【做法】）
_APPROACH_RE = re.compile(r"\[\s*Approach\s*\]|\[\s*How\s*\]|【\s*做法\s*】|\[\s*做法\s*\]|"
                          r"\*\*\s*做法\s*\*\*", re.I)
_FORECAST_RE = re.compile(r"\[\s*Anticipation\s*\]|【\s*(?:预想|預想)\s*】|\[\s*(?:预想|預想)\s*\]|\*\*\s*(?:预想|預想)\s*\*\*|預想", re.I)

# 段名 →（标记正则, 是否必需）；顺序即解析顺序，新增一段只需在此加一行
SEGMENTS = (
    ("scene", _SCENE_RE, True),
    ("intent", _INTENT_RE, False),
    ("approach", _APPROACH_RE, False),
    ("forecast", _FORECAST_RE, True),
)
# forecast 之后残段的截断顺序：v57 语义在前，其后是 v58 新增段（与原 or 链一致再扩一条）
_CUT_ORDER = (_SCENE_RE, _FORECAST_RE, _INTENT_RE, _APPROACH_RE)


def clean(raw) -> str:
    """轻量整理：压空白、去首尾分隔符（不做重清洗，不改写内容）。"""
    value = " ".join(str(raw or "").split())
    return value.strip(" ：:，,。;；、*~—->")


def clip_sentence(text: str, limit: int) -> str:
    """按完整句截断：优先在 limit 内最后一个句末标点处切。"""
    text = str(text or "")
    if limit <= 0 or len(text) <= limit:
        return text
    cut = text[:limit]
    for idx in range(len(cut) - 1, -1, -1):
        if cut[idx] in SENTENCE_ENDS:
            return cut[:idx + 1].strip()
    return cut.strip()


def _cut_control(text: str) -> str:
    """控制标签处截断：<pc_tts>/<pc_instr> 等整块排除（四段都适用）。"""
    idx = str(text or "").find("<pc_")
    return text[:idx] if idx >= 0 else text


def has_marker(text) -> bool:
    """文本里是否出现任一段落标记（含可选段；供违约诊断与解析门禁共用）。"""
    body = str(text or "")
    return any(regex.search(body) for _name, regex, _required in SEGMENTS)


def _split_region(region: str) -> dict:
    """把 scene 与 forecast 之间的正文按表切成 scene/intent/approach（可选段可缺）。"""
    found, pos = [], 0
    for name, regex, required in SEGMENTS:
        if required:
            continue
        match = regex.search(region, pos)
        if match is None:
            continue
        found.append((name, match))
        pos = match.end()
    values = {"scene": region[:found[0][1].start()] if found else region,
              "intent": "", "approach": ""}
    for index, (name, match) in enumerate(found):
        end = found[index + 1][1].start() if index + 1 < len(found) else len(region)
        values[name] = region[match.end():end]
    return values


def _tail_cut(rest: str) -> str:
    """forecast 之后遇到下一个段标记即截断（按 _CUT_ORDER 取第一个命中，保持 v57 语义）。"""
    for regex in _CUT_ORDER:
        match = regex.search(rest)
        if match is not None:
            return rest[:match.start()]
    return rest


def extract(reasoning, scan: int, budget: int):
    """从 reasoning 尾部按 SEGMENTS 表抽四段；scene+forecast 都非空才返回 dict。

    scene 取扫描窗口内最后一个标记，forecast 取其后的第一个标记，intent/approach 在两者之间
    按表查找；缺可选段存空串，不因此 fail-closed（旧两段/三段输出继续成功）。
    四段各自裁剪上限互不影响（v63：budget≥800 按四段均分，否则沿用每段 budget//2）。
    """
    text = str(reasoning or "")
    tail = text[-scan:] if len(text) > scan else text
    scenes = list(_SCENE_RE.finditer(tail))
    if not scenes:
        return None
    scene_match = scenes[-1]
    forecast_match = _FORECAST_RE.search(tail, scene_match.end())
    if forecast_match is None:
        return None
    values = _split_region(tail[scene_match.end():forecast_match.start()])
    values["forecast"] = _tail_cut(tail[forecast_match.end():])
    cleaned = {name: clean(_cut_control(values[name]))
               for name in ("scene", "intent", "approach", "forecast")}
    if not cleaned["scene"] or not cleaned["forecast"]:
        return None
    # v63：四段各自独立上限，不再让靠后的段被前面的段挤占。
    # budget≥800 时按四段均分（每段 ≤ budget//4，四段合计 ≤ budget；默认 1000 ⇒ 每段 250）；
    # 低于 800 沿用 v62 口径每段 ≤ budget//2（四段各 200 字仍能完整保留，向后兼容）。
    seg_cap = max(10, budget // 4) if budget >= 800 else max(10, budget // 2)
    scene = clip_sentence(cleaned["scene"], seg_cap)
    forecast = clip_sentence(cleaned["forecast"], seg_cap)
    intent = clip_sentence(cleaned["intent"], seg_cap)
    approach = clip_sentence(cleaned["approach"], seg_cap)
    if not scene or not forecast:
        return None
    offset = len(text) - len(tail)
    return {"scene": scene, "forecast": forecast, "intent": intent, "approach": approach,
            "reasoning_len": len(text), "parse_style": "bracket",
            "starts": (scene_match.start() + offset, forecast_match.start() + offset)}
