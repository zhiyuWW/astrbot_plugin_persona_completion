# -*- coding: utf-8 -*-
"""失败可见性回归：tidy 异常详情、统一错误信封、降级标记、诊断持久化、前端契约。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import rebuild_full as R  # noqa: E402
from core import tidy_progress as TP  # noqa: E402
from core import tidy as T  # noqa: E402
from core.panel_api import PanelApi  # noqa: E402
from conftest import make_entry  # noqa: E402

PAGES = ROOT / "pages" / "persona_completion"
TEXT_A = "高度重复的第一人称回忆片段：她说雨夜一起走回家，路灯把影子拉得很长很长，风也很轻。"
TEXT_B = "高度重复的第一人称回忆片段：她说雨夜一起走回家，路灯把影子拉得很长很长，雨也很轻。"


class _HttpError(RuntimeError):
    def __init__(self, message="System One endpoint returned HTTP 422", status=422):
        super().__init__(message)
        self.status_code = status


class _FailingDecision:
    async def ask(self, _questions, _state=None):
        raise _HttpError()


def _docs():
    return [{"source_file": "a.md", "type_id": "intimate",
             "entries": [make_entry(entry_id="intimate-a-0001", text=TEXT_A, chapter_id="intimate-a"),
                         make_entry(entry_id="intimate-a-0002", text=TEXT_B, chapter_id="intimate-a")],
             "chapters": [{"chapter_id": "intimate-a", "title": "章", "order": 0,
                           "sections": [{"section_id": "intimate-a-s1", "title": "节", "sort_order": 0}]}]}]


def _routes(store, monkeypatch, run_full, tmp_path="/tmp"):
    monkeypatch.setattr(R, "run_full", run_full)
    plugin = SimpleNamespace(
        store=store, logger=None, data_dir=str(tmp_path), context=None,
        config={"source": {"import_dirs": []}, "advanced": {"panel_user_ids": "alice"}})
    return PanelApi(plugin)


def test_tidy_captures_http_status_and_request_scale():
    plan = asyncio.run(T.semantic_plan(_FailingDecision(), _docs(), {}))
    diag = plan["diagnostics"]
    assert plan["mode"] == "none" and diag["degraded"] is True
    detail = diag["errors_detail"][0]
    assert detail["status_code"] == "422" and "HTTP 422" in detail["message"]
    assert diag["prompt_chars"] > 0 and diag["prompt_bytes"] >= diag["prompt_chars"]
    assert diag["pairs"] > 0 and diag["batches"] == 1


def test_failure_diagnostic_persists_request_scale(store):
    info = R.failure_info(_HttpError(), extra={"candidates": 400, "prompt_bytes": 116655})
    R.record_diag(store, info)
    loaded = R.load_health(store)
    assert loaded["ok"] is False and loaded["status_code"] == "422"
    assert loaded["candidates"] == 400 and loaded["prompt_bytes"] == 116655
    assert loaded["advice"]


def _wait_idle(store):
    async def _wait():
        for _ in range(300):
            if not TP.busy(store):
                return
            await asyncio.sleep(0)
    asyncio.run(_wait())


def test_rebuild_route_background_failure_marks_progress(store, monkeypatch):
    """v32 起重建是后台任务：POST 立即返回 started，失败写进 kv 进度而不是 HTTP 500。"""
    TP.reset()

    async def _boom(*_args, **_kwargs):
        raise _HttpError()

    routes = _routes(store, monkeypatch, _boom)
    payload = asyncio.run(routes.api_rebuild_full(SimpleNamespace(username="alice")))
    assert payload["ok"] is True and payload["data"]["started"] is True
    assert payload["data"]["progress"]["running"] is True
    _wait_idle(store)
    progress = TP.view(store)
    assert progress["running"] is False and progress["phase"] == "failed"
    assert "422" in progress["error"] and progress["phase_label"] == "失败"


def test_rebuild_route_marks_soft_degrade(store, monkeypatch):
    async def _degraded(*_args, **_kwargs):
        return {"summary": {"semantic": "none", "files": 1, "note": "已降级为机械路径",
                            "tidy": {"degrade_code": "error",
                                     "degrade_reason": "decision provider 部分批次调用失败（1 批），已跳过",
                                     "provider": "decision", "model": "NeoHorse-Jev-4B",
                                     "batches": 1, "pairs": 3, "candidates_unique": 400,
                                     "errors_detail": [{"status_code": "422"}]}},
                "proposal": {"ops": 0, "proposal_id": "prop-d"}}

    TP.reset()
    routes = _routes(store, monkeypatch, _degraded)
    payload = asyncio.run(routes.api_rebuild_full(SimpleNamespace(username="alice")))
    assert payload["ok"] is True and payload["data"]["started"] is True
    _wait_idle(store)
    progress = TP.view(store)
    assert progress["phase"] == "done" and progress["degraded"] is True
    assert progress["proposal_id"] == "prop-d"


def test_tidy_list_route_exposes_health(store, monkeypatch):
    R.record_diag(store, R.failure_info(_HttpError()))
    routes = _routes(store, monkeypatch, _noop)
    payload = asyncio.run(routes.api_tidy_list(SimpleNamespace()))
    assert payload["ok"] is True
    assert payload["data"]["health"]["status_code"] == "422"


async def _noop(*_args, **_kwargs):
    return {}


def test_run_full_timeout_records_diagnostic(store, monkeypatch):
    async def _slow(*_args, **_kwargs):
        await asyncio.sleep(0.2)
        return {}

    monkeypatch.setattr(R, "_pipeline", _slow)
    monkeypatch.setattr(R, "_REBUILD_MAX_SECONDS", 0.01)  # v34：看门狗总硬顶（非停滞阈值）
    with pytest.raises(RuntimeError):
        asyncio.run(R.run_full(store, []))
    health = R.load_health(store)
    assert health["stage"] == "timeout" and health["ok"] is False


def test_visibility_flags_degraded():
    view = R.visibility({"semantic": "none", "tidy": {"degrade_reason": "x", "provider": "decision"}})
    assert view["degraded"] is True and view["ok"] is False
    assert R.visibility({"semantic": "blueprint"})["ok"] is True


@pytest.mark.parametrize("view_file,needles", [
    ("full.js", ["finally", "setBusy(false)", "生成重建方案失败", "未产出可用语义方案", "方案未生成"]),
    ("tidy.js", ["degradeBanner", "部分批次超时", "未降级", "方案未生成"]),
    ("diagnostics.js", ["failureHtml", "上次整理失败原因"]),
])
def test_frontend_failure_visibility_contract(view_file, needles):
    text = (PAGES / "views" / view_file).read_text(encoding="utf-8")
    for needle in needles:
        assert needle in text, "%s 缺少失败可见性契约：%s" % (view_file, needle)
