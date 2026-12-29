"""通知履歴の API が、通知先ごとの結果を返す（Issue #576 の PR E4）。

行は、実際の登録（``enqueue_notification()``）と試行（``start_attempt()``・``record_result()``）で作る。PostgreSQL の側は ``incident_db`` が
``VEA_TEST_POSTGRES_URL`` を読み、無ければ skip。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, event, select, update

from vcenter_event_assistant.db.models import AlertDelivery, AlertHistory, AlertNotificationOutbox, AlertRule
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.alert_eval_common import PendingAlertNotification
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)

NOW = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)
SECRETS = ("CANARY", "TOKEN", "hooks.example.com", "mail-to@example.com", "mail-from@example.com")


@pytest.fixture
def configured():
    return get_settings().model_copy(update={
        "smtp_host": "smtp.test", "alert_email_to": "mail-to@example.com", "alert_email_from": "mail-from@example.com",
        "alert_webhooks": SecretStr(json.dumps([{
            "name": "ops", "url": "https://hooks.example.com/TOKEN", "secret": "S-CANARY", "authorization": "Bearer A-CANARY",
        }])),
    })


async def _register(settings, targets: list[str], *, state: str = "firing", reason: str | None = None) -> dict[str, int]:
    """1 件の通知を登録し、通知先の名前から配送の ID を引く表を返す。"""
    async with session_scope() as session:
        rule = await session.scalar(select(AlertRule))
        if rule is None:
            rule = AlertRule(name="r", rule_type="event_score", alert_level="warning", config={"threshold": 60})
            session.add(rule)
            await session.flush()
        await outbox.enqueue_notification(session, settings, PendingAlertNotification(
            rule_id=rule.id, rule_name="r", rule_type="event_score", alert_level="warning", state=state, context_key="x.y",
            fired_at=NOW, resolved_at=NOW if state == "resolved" else None, extra_context={}, targets=targets,
            notify_reason=reason,
        ))
        newest = select(AlertHistory.id).order_by(AlertHistory.id.desc()).limit(1).scalar_subquery()
        rows = await session.scalars(select(AlertDelivery).where(AlertDelivery.history_id == newest))
        return {row.destination: row.id for row in rows}


async def _attempt(settings, delivery_id: int, result: str, error: str | None = None) -> None:
    attempt = await outbox.start_attempt(delivery_id, settings)
    assert isinstance(attempt, outbox.DeliveryAttempt)
    await outbox.record_result(attempt, settings, result, error)  # type: ignore[arg-type]


async def _expire(settings, delivery_id: int) -> None:
    async with session_scope() as session:
        await session.execute(
            update(AlertNotificationOutbox).where(AlertNotificationOutbox.delivery_id == delivery_id)
            .values(expires_at=outbox.utc_now() - timedelta(seconds=1))
        )
    assert await outbox.start_attempt(delivery_id, settings) == "failed"


async def _history(open_client, role: str = "viewer") -> list[dict]:
    async with open_client(role) as client:
        response = await client.get("/api/alerts/history")
    assert response.status_code == 200, response.text
    assert not [text for text in SECRETS if text in response.text]
    return sorted(response.json()["items"], key=lambda item: item["id"])


async def test_every_target_reports_its_own_result(incident_db, open_client, configured) -> None:
    ids = await _register(configured, ["email", "ops", "gone"])
    await _attempt(configured, ids["email"], "succeeded")
    await _attempt(configured, ids["ops"], "retry", "HTTP 503")
    (item,) = await _history(open_client)
    assert (item["channel"], item["delivery_status"], item["deadline_exceeded"]) == ("multiple", "retrying", False)
    mail, ops, gone = item["deliveries"]
    assert mail == {
        "channel": "email", "destination": "email", "status": "succeeded", "deadline_exceeded": False,
        "attempt_count": 1, "next_attempt_at": None, "error_message": None,
    }
    assert ops.pop("next_attempt_at") is not None
    assert ops == {
        "channel": "webhook", "destination": "ops", "status": "retrying", "deadline_exceeded": False,
        "attempt_count": 1, "error_message": "HTTP 503",
    }
    # まとめの error_message には出ない、一部だけの未送信の理由も読める
    assert (gone["status"], gone["error_message"]) == ("skipped", "送り先 gone が ALERT_WEBHOOKS にありません")
    assert "gone" not in item["error_message"]


async def test_deadline_is_told_apart_from_other_failures(incident_db, open_client, configured) -> None:
    """回数では決められない: 1 回も試みずに期限が来ることも、1 回目で再送しない失敗になることもある。"""
    both = await _register(configured, ["email", "ops"])
    await _expire(configured, both["email"])
    await _attempt(configured, both["ops"], "failed", "HTTP 400")
    alone = await _register(configured, ["ops"])
    await _attempt(configured, alone["ops"], "failed", "HTTP 400")
    expired, refused = await _history(open_client)
    assert expired["error_message"].startswith("email: retry deadline exceeded")  # まとめでは、名前が先に付く
    assert [(d["destination"], d["deadline_exceeded"], d["attempt_count"]) for d in expired["deliveries"]] == [
        ("email", True, 0), ("ops", False, 1),
    ]
    assert (expired["deadline_exceeded"], refused["deadline_exceeded"]) == (True, False)
    assert (refused["channel"], refused["delivery_status"], refused["attempt_count"]) == ("webhook", "failed", 1)


async def test_rows_without_deliveries(incident_db, open_client, configured) -> None:
    await _register(configured, [])
    await _register(configured, ["email"], reason="rate_limit")
    await _register(configured, ["ops"], state="resolved", reason="webhook_only")
    async with session_scope() as session:  # 配送の表を足す前に終わった行
        rule_id = await session.scalar(select(AlertRule.id))
        for attempts, error in ((10, "timed out"), (0, "retry deadline exceeded: x"), (0, "notification rendering failed: x"), (None, "x")):
            session.add(AlertHistory(
                rule_id=rule_id, alert_level="warning", state="firing", context_key="old", channel="email", success=False,
                delivery_status="failed", attempt_count=attempts, error_message=error,
            ))
    empty, limited, webhook_only, *old = await _history(open_client)
    assert (empty["deliveries"], empty["error_message"]) == ([], "ルールの通知先が空のため、送っていません")
    assert (limited["deliveries"], limited["notify_reason"]) == ([], "rate_limit")
    assert ([d["destination"] for d in webhook_only["deliveries"]], webhook_only["notify_reason"]) == (["ops"], "webhook_only")
    assert [(row["deliveries"], row["deadline_exceeded"]) for row in old] == [([], True), ([], True), ([], False), ([], False)]


async def test_a_page_reads_the_deliveries_once(incident_db, open_client, configured) -> None:
    for _ in range(3):
        await _register(configured, ["email", "ops"])
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:
        if "FROM alert_deliveries" in statement:
            statements.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        items = await _history(open_client)
    finally:
        event.remove(Engine, "before_cursor_execute", record)
    assert [len(item["deliveries"]) for item in items] == [2, 2, 2]
    assert len(statements) == 1
