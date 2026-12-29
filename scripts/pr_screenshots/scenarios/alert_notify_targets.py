"""場面 alert-notify-targets: ルールの通知先と、通知履歴の通知先ごとの結果（Issue #576 の PR E4）。

送り先は、モックのモードなので送らない。通知履歴の行は、評価と配送を流さずに DB に直接書く。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx

LONG_NAME = "very-long-webhook-name-for-the-operations-team-in-tokyo-0123456789"[:64]
SERVER_ENV = {
    "ALERT_WEBHOOKS": json.dumps([
        {"name": "ops", "url": "https://hooks.example.com/demo-ops"},
        {"name": "teams-infra", "url": "https://hooks.example.com/demo-teams", "format": "teams"},
        {"name": LONG_NAME, "url": "https://hooks.example.com/demo-long", "format": "slack"},
    ]),
}
_LONG_CONDITION = [f"vim.event.VeryLongEventTypeNameForTheLayoutCheck{number:02d}" for number in range(12)]
RULES: tuple[dict[str, Any], ...] = (
    {"name": "通知先が未設定のルール", "rule_type": "event_score", "config": {"threshold": 60}},
    {"name": "両方に送るルール", "rule_type": "event_score", "config": {"threshold": 60}, "notify_targets": ["email", "webhook:ops"]},
    {
        "name": "Webhook だけのルール", "rule_type": "baseline_unusual", "config": {"exclude_event_types": _LONG_CONDITION},
        "notify_targets": ["webhook:teams-infra", f"webhook:{LONG_NAME}"],
    },
    {"name": "設定に無い送り先のルール", "rule_type": "event_score", "config": {"threshold": 60}, "notify_targets": ["email", "webhook:old-ops"]},
    {"name": "通知先が空のルール", "rule_type": "event_score", "config": {"threshold": 60}, "notify_targets": []},
)

_NEXT = "2026-12-22 03:10:00.000000"
_EXPIRED = "retry deadline exceeded: "
# (状態, 理由, まとめの channel・状態・回数・理由の文, 配送〔channel, 名前, 状態, 回数, 次回, 理由の文〕)
HISTORY: tuple[tuple[str, str | None, tuple[str, str, int, str | None], tuple[tuple[Any, ...], ...]], ...] = (
    ("firing", None, ("email", "succeeded", 1, None), (("email", "email", "succeeded", 1, None, None),)),
    ("firing", None, ("multiple", "succeeded", 1, None), (
        ("email", "email", "succeeded", 1, None, None), ("webhook", "ops", "succeeded", 1, None, None))),
    ("firing", None, ("multiple", "retrying", 3, "ops: HTTP 503"), (
        ("email", "email", "succeeded", 1, None, None), ("webhook", "ops", "retrying", 3, _NEXT, "HTTP 503"))),
    ("firing", None, ("multiple", "failed", 9, f"email: {_EXPIRED}timed out\n{LONG_NAME}: HTTP 400"), (
        ("email", "email", "failed", 9, None, f"{_EXPIRED}timed out"),
        ("webhook", LONG_NAME, "failed", 1, None, "HTTP 400"),
        ("webhook", "old-ops", "skipped", 0, None, "送り先 old-ops が ALERT_WEBHOOKS にありません"))),
    ("firing", None, ("webhook", "failed", 1, "HTTP 400"), (("webhook", "ops", "failed", 1, None, "HTTP 400"),)),
    ("firing", None, ("none", "skipped", 0, "smtp not configured: SMTP_HOST is not set"), (
        ("email", "email", "skipped", 0, None, "smtp not configured: SMTP_HOST is not set"),)),
    ("firing", None, ("none", "skipped", 0, "ルールの通知先が空のため、送っていません"), ()),
    ("resolved", "webhook_only", ("webhook", "succeeded", 1, None), (("webhook", "ops", "succeeded", 1, None, None),)),
    ("firing", "webhook_only", ("webhook", "pending", 0, None), (("webhook", "ops", "pending", 0, _NEXT, None),)),
    ("firing", "rate_limit", ("none", "skipped", 0, None), ()),
    ("resolved", None, ("email", "succeeded", 1, None), (("email", "email", "succeeded", 1, None, None),)),
)


def seed(client: httpx.Client, db_path: Path) -> None:
    rule_ids = []
    for rule in RULES:
        response = client.post("/api/alerts/rules", json={"alert_level": "warning", **rule})
        response.raise_for_status()
        rule_ids.append(response.json()["id"])
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("DELETE FROM alert_history")
        for number, (state, reason, (channel, status, attempts, error), deliveries) in enumerate(HISTORY):
            at = f"2026-12-22 03:00:{59 - number:02d}.000000"
            success = {"succeeded": 1, "failed": 0, "retrying": 0}.get(status)
            history_id = connection.execute(
                "INSERT INTO alert_history (rule_id, alert_level, state, context_key, notified_at, occurred_at, registered_at,"
                " channel, success, error_message, delivery_status, attempt_count, notify_reason)"
                " VALUES (?, 'warning', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rule_ids[1], state, f"demo.event.Type{number:02d}", at, at, at, channel, success, error, status, attempts, reason),
            ).lastrowid
            connection.executemany(
                "INSERT INTO alert_deliveries (history_id, channel, is_mock, destination, status, attempt_count,"
                " next_attempt_at, error_message) VALUES (?, ?, 0, ?, ?, ?, ?, ?)",
                [(history_id, *delivery) for delivery in deliveries],
            )
        connection.commit()
    finally:
        connection.close()
