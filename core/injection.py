# -*- coding: utf-8 -*-
"""每轮 LLM 请求注入：只走 extra_user_content_parts 临时块，MARKER 幂等。

流程（SPEC §7）：remove_own_parts → pipeline.run → 有内容则 append
TextPart(text=block).mark_as_temp()。绝不修改 req.system_prompt / req.prompt，
任何异常只记 warning，不打断主回复。
"""
from __future__ import annotations

import logging
import time

from .constants import (
    BLOCK_FOOTER,
    BLOCK_HEADER,
    BLOCK_HINT,
    MARKER,
    ON_LLM_REQUEST_PRIORITY,
    get_cfg,
)

from . import catalog_digest, scene_digest, scene_probe

logger = logging.getLogger(__name__)

try:  # AstrBot 运行时提供真实 TextPart；离线单测按需回退到等价桩
    from astrbot.core.agent.message import TextPart as _AstrBotTextPart
except Exception:  # noqa: BLE001
    _AstrBotTextPart = None

PARTS_ATTR = "extra_user_content_parts"
PRIORITY = ON_LLM_REQUEST_PRIORITY


class _TempTextPart:
    """TextPart 的离线兜底桩（仅在 AstrBot 不可导入时使用）。"""

    type = "text"

    def __init__(self, text: str):
        self.text = text
        self._no_save = False

    def mark_as_temp(self):
        self._no_save = True
        return self


def _make_text_part(text: str):
    cls = _AstrBotTextPart or _TempTextPart
    return cls(text=text).mark_as_temp()


def _part_text(part) -> str:
    text = getattr(part, "text", None)
    return text if isinstance(text, str) else ""


def _is_own_part(part) -> bool:
    """只有自己的块才删：文本 part 且含 MARKER。"""
    return _part_text(part).find(MARKER) >= 0


def _extract_block(result) -> str:
    """从 PipelineResult / dict / 字符串里取注入正文。"""
    if result is None:
        return ""
    if isinstance(result, str):
        return result.strip()
    block = result.get("block") if isinstance(result, dict) else getattr(result, "block", "")
    return block.strip() if isinstance(block, str) else ""


def format_block(body: str) -> str:
    """补全 MARKER 外壳；pipeline 若已带 MARKER 则原样使用（防双层包裹）。"""
    raw = body or ""
    if raw.lstrip().startswith(MARKER):
        return raw  # 只有开头就是 MARKER 才视为已带外壳（正文含 MARKER 字样不算）
    body = raw.strip()
    if not body:
        return ""
    return "\n%s\n%s\n%s\n%s\n%s" % (MARKER, BLOCK_HEADER, BLOCK_HINT, body, BLOCK_FOOTER)


class PersonaInjector:
    """把情景提示作为临时内容块注入本轮请求（幂等、失败静默）。"""

    def __init__(self, pipeline, config=None):
        self.pipeline = pipeline
        self.config = config
        self._inflight: set[int] = set()
        self._stats: dict = {
            "injected": [], "chars": 0, "latency_ms": 0, "degraded": False,
            "reason": "", "removed": 0, "umo": "", "at": "", "catalog_chars": 0,
        }

    async def on_llm_request(self, event, req) -> None:
        """AstrBot on_llm_request 钩子入口；同一 event 并发时只跑一次。"""
        key = id(event) if event is not None else None
        if key is not None and key in self._inflight:
            logger.debug("同一事件已有注入在跑，跳过本次")
            return
        if key is not None:
            self._inflight.add(key)
        try:
            await self._inject(event, req)
        except Exception as exc:  # noqa: BLE001 - 注入失败不得打断主回复
            logger.warning("我来教你怎样开口注入失败（已忽略）：%s", exc)
            self._update_stats(degraded=True, reason=str(exc))
        finally:
            if key is not None:
                self._inflight.discard(key)

    async def _inject(self, event, req) -> None:
        started = time.monotonic()
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        scene_probe.bump_inject(getattr(self.pipeline, "store", None))  # v51 探针：注入侧计数
        # 先删后判：即便总开关关闭，也要清掉上一次残留的自有块（幂等）
        removed = self.remove_own_parts(req)
        if not get_cfg(self.config, "injection.enabled", True):
            self._update_stats(injected=[], chars=0, removed=removed, umo=umo,
                               latency_ms=int((time.monotonic() - started) * 1000),
                               degraded=False, reason="注入总开关关闭", catalog_chars=0)
            return
        result = await self.pipeline.run(event, req)
        block = format_block(_extract_block(result))
        if block:
            self._append_part(req, block)
            if not any(_is_own_part(part) for part in (getattr(req, PARTS_ATTR, None) or [])):
                logger.warning("注入块写入后丢失（可能被其它插件清理），本轮未生效")
        scene_line = scene_digest.instruction_text(self.config, umo)
        if scene_line:
            self._append_part(req, scene_line)
        catalog = catalog_digest.build(getattr(self.pipeline, "store", None), self.config, umo)
        if catalog:  # v61：授权种类目录，独立预算/独立门控，裸临时 part 不包 MARKER
            self._append_part(req, catalog)
        self._stats = {
            "injected": list(getattr(result, "injected", []) or []) if result is not None else [],
            "chars": len(block),
            "latency_ms": int((time.monotonic() - started) * 1000),
            "degraded": bool(getattr(result, "degraded", False)),
            "reason": str(getattr(result, "reason", "") or ""),
            "removed": removed,
            "umo": umo,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "catalog_chars": len(catalog),
        }

    def remove_own_parts(self, req) -> int:
        """删除 extra_user_content_parts 中含 MARKER 的 part，返回删除数量。"""
        parts = getattr(req, PARTS_ATTR, None)
        if not parts:
            return 0
        kept = [part for part in parts if not _is_own_part(part)]
        removed = len(parts) - len(kept)
        if not removed:
            return 0
        try:
            setattr(req, PARTS_ATTR, kept)
        except Exception:  # noqa: BLE001 - 极端情况下退化为原地清理
            del parts[:]
            parts.extend(kept)
        return removed

    def _append_part(self, req, text: str) -> None:
        parts = getattr(req, PARTS_ATTR, None)
        if parts is None:
            parts = []
            try:
                setattr(req, PARTS_ATTR, parts)
            except Exception:  # noqa: BLE001
                logger.warning("请求对象不支持 extra_user_content_parts，跳过注入")
                return
        if any(_part_text(part) == text for part in parts):  # v66 P1-5：同文本临时块去重
            return
        parts.append(_make_text_part(text))

    def _update_stats(self, **kwargs) -> None:
        self._stats.update(kwargs)
        self._stats["at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    def debug_stats(self) -> dict:
        """最近一次注入的结果（供 /panel/diagnostics 使用）。"""
        return dict(self._stats)
