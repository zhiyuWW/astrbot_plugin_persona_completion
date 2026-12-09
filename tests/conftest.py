# -*- coding: utf-8 -*-
"""pytest 公共夹具：项目/AstrBot 源码路径、临时存储、fake event/req/config。"""
import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.expanduser(os.environ.get("ASTRBOT_APP", ""))
for _path in (ROOT, APP):
    if _path and _path not in sys.path:
        sys.path.insert(0, _path)

from core import constants as C  # noqa: E402
from core.models import Entry, content_hash, now_iso  # noqa: E402
from core.store import LibraryStore  # noqa: E402


def make_entry(entry_id="intimate-a0-0001", text="测试正文：一句用于测试的中文内容。", **kw):
    """构造一条合法 Entry（默认字段可被 kw 覆盖）。"""
    data = dict(entry_id=entry_id, type_id="intimate", chapter_id="intimate-a0",
                title="测试标题", text=text, summary=text[:20], content_hash=content_hash(text),
                created_at=now_iso(), updated_at=now_iso())
    data.update(kw)
    return Entry(**data)


@pytest.fixture()
def store(tmp_path):
    """临时库 + 两个内置类型（不触碰 ~/.astrbot）。"""
    db = LibraryStore(str(tmp_path / "library.db"))
    for item in C.BUILTIN_TYPES:
        db.ensure_type(item["type_id"], item["name"], item["description"], item["order"])
    yield db
    db.close()


@pytest.fixture()
def fake_config():
    return {"import_dirs": [], "default_type": "intimate",
            "rebuild": {"threshold": 65, "auto": False}}


@pytest.fixture()
def fake_req():
    return SimpleNamespace(prompt="测试消息", contexts=[], system_prompt="原有系统提示",
                           extra_user_content_parts=[])


@pytest.fixture()
def fake_event():
    return SimpleNamespace(unified_msg_origin="webchat:FriendMessage:abc",
                           message_str="测试消息",
                           get_message_str=lambda: "测试消息",
                           get_sender_id=lambda: "u1")
