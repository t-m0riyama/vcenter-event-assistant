"""場面 alert-rules-grouping: 設定の「アラート」の、障害パターンのルールの通知のまとめ方（Issue #573）。

まとめ方の無い障害パターンのルール（前からあるルールの形）と、まとめて通知するルールを API で入れる。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

RULES: tuple[dict[str, Any], ...] = (
    {
        "name": "ストレージの障害", "rule_type": "event_pattern", "alert_level": "critical",
        "config": {"pattern_ids": ["pdl", "apd-timeout"], "cooldown_minutes": 10},
    },
    {
        "name": "ストレージの障害（まとめて通知）", "rule_type": "event_pattern", "alert_level": "critical",
        "config": {"pattern_ids": ["pdl"], "cooldown_minutes": 10, "grouping": "shared"},
    },
    {
        "name": "高スコアのイベント", "rule_type": "event_score", "alert_level": "warning",
        "config": {"threshold": 60, "cooldown_minutes": 10},
    },
)


def seed(client: httpx.Client, _db_path: Path) -> None:
    for rule in RULES:
        config = rule["config"]
        # 変更の前の画面（まとめ方の無い版）と比べるときは、サーバーも前の版なので grouping を外して入れる。
        response = client.post("/api/alerts/rules", json=rule)
        if response.status_code == 422 and "grouping" in config:
            stripped = {k: v for k, v in config.items() if k != "grouping"}
            response = client.post("/api/alerts/rules", json={**rule, "config": stripped})
        response.raise_for_status()
