"""場面 alert-rules-duration: 設定の「アラート」の、メトリクスのルールの続いた時間の条件（Issue #576 の A2）。

条件つき・条件なしのルールを API で入れる。前の版で残った使えない値は API では入らない（422）ので、DB に直接書く。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx

METRIC: dict[str, Any] = {"metric_key": "host.cpu.usage_pct", "threshold": 90}
RULES: tuple[dict[str, Any], ...] = (
    {"name": "CPU 使用率", "config": {**METRIC, "for_minutes": 10, "resolve_minutes": 5}},
    {"name": "メモリ使用率", "config": {"metric_key": "host.mem.usage_pct", "threshold": 95}},
    {"name": "前の版の値", "config": METRIC},
)


def seed(client: httpx.Client, db_path: Path) -> None:
    for rule in RULES:
        client.post(
            "/api/alerts/rules", json={"rule_type": "metric_threshold", "alert_level": "warning", **rule},
        ).raise_for_status()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE alert_rules SET config = ? WHERE name = ?",
            (json.dumps({**METRIC, "for_minutes": "10"}), "前の版の値"),
        )
        connection.commit()
    finally:
        connection.close()
