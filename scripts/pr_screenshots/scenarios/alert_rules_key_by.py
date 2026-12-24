"""場面 alert-rules-key-by: 設定の「アラート」の、イベントスコアのルールのアラートの分け方（Issue #576 の B3）。

種別ごと（既定）・対象ごとのルールを API で入れる。前の版で残った使えない値は API では入らない（422）ので、DB に直接書く。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx

SCORE: dict[str, Any] = {"threshold": 60, "cooldown_minutes": 10}
RULES: tuple[dict[str, Any], ...] = (
    {"name": "種別ごとのルール", "rule_type": "event_score", "config": SCORE},
    {
        "name": "対象ごとのルール", "rule_type": "event_score",
        "config": {**SCORE, "key_by": "entity", "capture_evidence": True},
    },
    {"name": "前の版の値", "rule_type": "event_score", "config": SCORE},
    {
        "name": "CPU 使用率", "rule_type": "metric_threshold",
        "config": {"metric_key": "host.cpu.usage_pct", "threshold": 90},
    },
)


def seed(client: httpx.Client, db_path: Path) -> None:
    for rule in RULES:
        client.post("/api/alerts/rules", json={"alert_level": "warning", **rule}).raise_for_status()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE alert_rules SET config = ? WHERE name = ?", (json.dumps({**SCORE, "key_by": "host"}), "前の版の値"),
        )
        connection.commit()
    finally:
        connection.close()
