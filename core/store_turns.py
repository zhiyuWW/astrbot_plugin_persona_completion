# -*- coding: utf-8 -*-
"""turn_logs 读写（v66 审计 P1-3）：独立分区模块，避免 core/store.py 超过 400 行。

契约：core/pipeline.py:_record_turn 传入的全部字段都落库（不再静默丢弃）；JSON 列统一
ensure_ascii=False 序列化，读取侧容错反序列化（老行 NULL/空串回退默认值，不抛异常）。
老库补列在 core/store_sections.py:migrate_turn_columns（init_schema 时幂等执行，不重建表）。
`ts` 与既有 `created_at` 语义重叠，只落 `created_at`（写入侧优先取 ts）。
"""
from __future__ import annotations

import json

from .models import now_iso

_JSON_COLUMNS = {"injected": list, "candidate_ids": list, "confidences": dict, "selected": list}


class TurnLogsMixin:
    """turn_logs 写入/读取；由 LibraryStore 混入（依赖其插入、查询与解码方法）。"""

    def record_turn(self, turn: dict) -> int:
        """写一轮注入诊断：pipeline 传入的 17 项字段全量落库（含 status/confidences 等）。"""
        data = dict(
            umo=str(turn.get("umo", "")), kind=str(turn.get("kind", "")),
            query=str(turn.get("query", "")), reason=str(turn.get("reason", "")),
            status=str(turn.get("status", "") or ""),
            recall_source=str(turn.get("recall_source", "") or ""),
            latency_ms=int(turn.get("latency_ms", 0) or 0),
            overall=float(turn.get("overall", 0.0) or 0.0),
            block_chars=int(turn.get("block_chars", 0) or 0),
            should_inject=1 if turn.get("should_inject") else 0,
            degraded=1 if turn.get("degraded") else 0,
            created_at=str(turn.get("created_at") or turn.get("ts") or now_iso()))
        for key, factory in _JSON_COLUMNS.items():
            value = turn.get(key)
            data[key] = json.dumps(factory() if value is None else value, ensure_ascii=False)
        return self._insert("turn_logs", data)

    def list_turns(self, limit: int = 50) -> list[dict]:
        """读最近 turn_logs；JSON 列反序列化，老行 NULL/空串一律回退默认值。"""
        rows = self._rows("SELECT * FROM turn_logs ORDER BY log_id DESC LIMIT ?", (int(limit),))
        return self._decode(rows, {key: factory() for key, factory in _JSON_COLUMNS.items()},
                            bool_keys=("degraded", "should_inject"))
