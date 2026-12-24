"""場面 alert-rules-entity-state: 設定の「アラート」の、状態と期限のルールの条件と日数（Issue #576 の C3）。

時刻・NTP・マウントのルールと、期限のルールを API で入れる。版を戻したときなどに残りうる使えない値は API では入らない
（422）ので、DB に直接書く。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx

EXPIRY: dict[str, Any] = {"conditions": ["host_certificate", "vcenter_certificate", "license"], "expiry_days": 60}
RULES: tuple[dict[str, Any], ...] = (
    {"name": "時刻とマウント", "rule_type": "entity_state", "config": {"conditions": ["time_skew", "mount_inaccessible"]}},
    {"name": "証明書とライセンス", "rule_type": "entity_state", "config": {**EXPIRY, "capture_evidence": True}},
    {
        "name": "全部の条件", "rule_type": "entity_state", "is_enabled": False,
        "config": {
            "conditions": ["time_skew", "ntp_no_servers", "ntp_not_running", "mount_inaccessible", *EXPIRY["conditions"]],
            "expiry_days": 60,
        },
    },
    {"name": "使えない値", "rule_type": "entity_state", "config": EXPIRY},
    {"name": "スコア", "rule_type": "event_score", "config": {"threshold": 60, "cooldown_minutes": 10}},
    {
        "name": "CPU 使用率", "rule_type": "metric_threshold",
        "config": {"metric_key": "host.cpu.usage_pct", "threshold": 90},
    },
)


def seed(client: httpx.Client, db_path: Path) -> None:
    for rule in RULES:
        client.post("/api/alerts/rules", json={"alert_level": "warning", **rule}).raise_for_status()
    unusable = {"conditions": ["license", "future_condition"], "expiry_days": "30"}
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("UPDATE alert_rules SET config = ? WHERE name = ?", (json.dumps(unusable), "使えない値"))
        connection.commit()
    finally:
        connection.close()
