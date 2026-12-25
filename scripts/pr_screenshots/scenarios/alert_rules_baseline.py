"""場面 alert-rules-baseline: 設定の「アラート」の、平常との比較のルールの行（Issue #576 の D1・D2）。

ほかの種類の行も、前後で比べるために入れる。平常との比較を受け付けない前の版（422）では、その行だけを入れない。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

RULES: tuple[dict[str, Any], ...] = (
    {"name": "スコア", "rule_type": "event_score", "config": {"threshold": 60, "cooldown_minutes": 10}},
    {
        "name": "CPU 使用率", "rule_type": "metric_threshold",
        "config": {"metric_key": "host.cpu.usage_pct", "threshold": 90},
    },
    {"name": "切断", "rule_type": "event_pattern", "config": {"pattern_ids": ["host-conn-flapping"]}},
    {"name": "証明書", "rule_type": "entity_state", "config": {"conditions": ["host_certificate"], "expiry_days": 60}},
    {"name": "平常より多い種別", "rule_type": "baseline_unusual", "config": {
        "exclude_event_types": ["vim.event.UserLoginSessionEvent", "vim.event.UserLogoutSessionEvent"],
    }},
    # 上限の件数と長さで、はみ出しと横スクロールが出ないことを確かめる。
    {"name": "除く種別が 200 件", "rule_type": "baseline_unusual", "config": {
        "exclude_event_types": [f"com.example.{'x' * 500}", *(f"vim.event.ExcludedEventType{i:03}" for i in range(199))],
        "capture_evidence": True,
    }},
    {"name": "平常より多い種別（除外なし）", "rule_type": "baseline_unusual", "is_enabled": False, "config": {}},
)


def seed(client: httpx.Client, db_path: Path) -> None:
    for rule in RULES:
        response = client.post("/api/alerts/rules", json={"alert_level": "warning", **rule})
        if rule["rule_type"] == "baseline_unusual" and response.status_code == 422:
            continue
        response.raise_for_status()
