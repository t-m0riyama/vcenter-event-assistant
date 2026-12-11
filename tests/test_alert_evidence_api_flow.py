"""API で材料を集める設定にしたルールの、発火から ``complete`` まで（Issue #577 の PR E1c）。

E1b の端から端までのテスト（DB に直接ルールを入れる）を、ルールの API の入口からに替えた版。無効に戻した後・
上限・漏れも、API で作ったルールで確かめる。SQLite と PostgreSQL の両方で流す（PostgreSQL は CI の
``-k postgres``。``incident_db`` が ``VEA_TEST_POSTGRES_URL`` を読み、無ければ skip）。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    IncidentTimelineManualSnapshot,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.jobs import scheduler
from vcenter_event_assistant.services import alert_evidence
from vcenter_event_assistant.services.alert_evidence import second_stage_margin
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import PendingAlertNotification
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import NotificationDeliveryOutcome
from vcenter_event_assistant.services.alerting.notification.email_channel import EmailChannel
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)

CANARY = "CANARY-EVIDENCE-7f3a"


def _settings(**update_):
    return get_settings().model_copy(update={
        "smtp_host": "smtp.test", "alert_email_to": "ops@example.com",
        "scheduler_enabled": True, "running_tasks_enabled": True, **update_,
    })


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


async def _vcenter() -> uuid.UUID:
    async with session_scope() as session:
        vc = VCenter(name="flow-vc", host="flow-vc", username="u", password="p")
        session.add(vc)
        await session.flush()
        session.add(MetricSample(
            vcenter_id=vc.id, sampled_at=datetime.now(timezone.utc), entity_type="HostSystem",
            entity_moid="host-1", entity_name="esxi-01", metric_key="cpu", value=95,
        ))
        return vc.id


async def _api_rule(client: AsyncClient, rule_type: str = "metric_threshold", **config) -> dict:
    base = {
        "metric_threshold": {"metric_key": "cpu", "threshold": 90},
        "event_pattern": {"pattern_ids": ["pdl"]},
        "event_score": {"threshold": 60},
    }[rule_type]
    response = await client.post("/api/alerts/rules", json={
        "name": f"Flow {rule_type}", "rule_type": rule_type, "alert_level": "critical",
        "config": {**base, "capture_evidence": True, **config},
    })
    assert response.status_code == 201, response.text
    return response.json()


def _pending(rule: dict, context_key: str, fired_at: datetime) -> PendingAlertNotification:
    return PendingAlertNotification(
        rule_id=rule["id"], rule_name=rule["name"], rule_type=rule["rule_type"], alert_level="critical",
        state="firing", context_key=context_key, fired_at=fired_at, resolved_at=None, extra_context={},
    )


async def _fire(settings, rule: dict, context_key: str, fired_at: datetime) -> None:
    """配信の経路（``_deliver_one`` の初回・SMTP が無いときの登録）が呼ぶのと同じ保存を呼ぶ。"""
    async with session_scope() as session:
        await outbox.save_snapshot(session, _pending(rule, context_key, fired_at), settings, fired_at, now=fired_at)


async def _captures() -> list[AlertEvidenceCapture]:
    async with session_scope() as session:
        return list((await session.scalars(select(AlertEvidenceCapture).order_by(AlertEvidenceCapture.fired_at))).all())


async def _run_job(settings, at: datetime) -> None:
    with patch.object(alert_evidence, "utcnow", return_value=at):
        await scheduler.collect_alert_evidence(settings)


def _sent():
    return patch.object(EmailChannel, "notify", new=AsyncMock(return_value=NotificationDeliveryOutcome("email", True)))


async def test_rule_created_through_the_api_runs_to_complete(client: AsyncClient, caplog) -> None:
    settings = _settings()
    await _vcenter()
    rule = await _api_rule(client)
    await AlertEvaluator(settings).evaluate_all()
    with _sent() as send:
        assert (await outbox.deliver_notifications(settings)).succeeded == 1
    assert send.await_count == 1
    (capture,) = await _captures()
    assert (capture.rule_id, capture.capture_status) == (rule["id"], "pending")

    await _run_job(settings, as_utc(capture.fired_at))
    (capture,) = await _captures()
    assert capture.capture_status == "partial"
    # 材料に目印を入れ、応答・監査・ログのどこにも出ないことを最後に見る。
    async with session_scope() as session:
        await session.execute(
            update(AlertEvidenceCapture).values(evidence_payload={**capture.evidence_payload, "marker": CANARY})
        )
    caplog.set_level(logging.DEBUG)

    due = as_utc(capture.capture_due_at)
    await _run_job(settings, due + second_stage_margin(settings))
    (capture,) = await _captures()
    assert (capture.capture_status, capture.capture_error) == ("complete", None)
    async with session_scope() as session:
        (snapshot,) = (await session.scalars(select(IncidentTimelineManualSnapshot))).all()
    assert snapshot.result_payload is not None
    assert snapshot.view_request_payload["entity_moid"] == "host-1"

    # evidence_payload を返す API はまだ無い（E2・F）。ルール・通知履歴・スナップショットの一覧と詳細に出ない。
    for path in (
        "/api/alerts/rules",
        "/api/alerts/history",
        "/api/incident-timeline/snapshots/manual",
        f"/api/incident-timeline/snapshots/manual/{snapshot.id}",
    ):
        response = await client.get(path)
        assert response.status_code == 200, path
        assert CANARY not in response.text and "evidence_payload" not in response.text, path
    assert CANARY not in caplog.text


@pytest.mark.parametrize(
    ("rule_type", "context_key"),
    [
        ("metric_threshold", "{vc}:host-1"),
        ("event_pattern", "{vc}:host-1:pdl"),
        ("event_score", "HostConnectionLostEvent"),
    ],
)
async def test_every_rule_type_gets_a_pending_row(client: AsyncClient, rule_type: str, context_key: str) -> None:
    """受け付けた種類は、どれも発火で材料の行ができる（黙って受けて何も集めない、にはしない）。"""
    vc = await _vcenter()
    rule = await _api_rule(client, rule_type)
    await _fire(_settings(), rule, context_key.format(vc=vc), _now())
    (capture,) = await _captures()
    assert (capture.rule_id, capture.capture_status) == (rule["id"], "pending")


async def test_turning_it_off_stops_new_rows_and_finishes_the_open_one(client: AsyncClient) -> None:
    """無効に戻すと新しい行は作らない。集めている途中の行は、最後まで集める（ジョブはルールの設定を見ない）。"""
    settings = _settings()
    vc = await _vcenter()
    rule = await _api_rule(client)
    first = _now() - timedelta(minutes=5)
    await _fire(settings, rule, f"{vc}:host-1", first)
    off = await client.patch(f"/api/alerts/rules/{rule['id']}", json={
        "revision": rule["revision"], "config": {**rule["config"], "capture_evidence": False},
    })
    assert off.status_code == 200
    await _fire(settings, rule, f"{vc}:host-1", first + timedelta(minutes=1))
    async with session_scope() as session:
        assert len((await session.scalars(select(IncidentTimelineManualSnapshot))).all()) == 2
    (capture,) = await _captures()

    await _run_job(settings, as_utc(capture.fired_at))
    await _run_job(settings, as_utc(capture.capture_due_at) + second_stage_margin(settings))
    (capture,) = await _captures()
    assert capture.capture_status == "complete"

    # 消したルールの途中の行も同じ（行はルールに外部キーを持たない）。
    on = await client.patch(f"/api/alerts/rules/{rule['id']}", json={
        "revision": off.json()["revision"], "config": {**rule["config"], "capture_evidence": True},
    })
    await _fire(settings, on.json(), f"{vc}:host-1", first + timedelta(minutes=2))
    assert (await client.delete(f"/api/alerts/rules/{rule['id']}")).status_code == 204
    latest = (await _captures())[-1]
    await _run_job(settings, as_utc(latest.fired_at))
    assert (await _captures())[-1].capture_status == "partial"


async def test_limits_apply_to_rules_set_through_the_api(client: AsyncClient) -> None:
    """PR D の上限（ルールと鍵ごとに 1 日 3 件、全体で 1 日の件数）が、API で有効にしたルールにも効く。"""
    vc = await _vcenter()
    rule = await _api_rule(client)
    start = _now() - timedelta(hours=1)
    for minute in range(4):
        await _fire(_settings(), rule, f"{vc}:host-1", start + timedelta(minutes=minute))
    assert [c.capture_status for c in await _captures()] == ["pending", "pending", "pending", "skipped"]

    overall = _settings(alert_evidence_max_per_day=3)
    await _fire(overall, rule, f"{vc}:host-2", start + timedelta(minutes=10))
    last = (await _captures())[-1]
    assert last.capture_status == "skipped"
    assert last.capture_error is not None and "全体" in last.capture_error


async def _named_rule(client: AsyncClient, name: str, rule_type: str = "metric_threshold", **config) -> dict:
    base = {
        "metric_threshold": {"metric_key": "cpu", "threshold": 90},
        "event_pattern": {"pattern_ids": ["pdl"]},
        "event_score": {"threshold": 60},
    }[rule_type]
    response = await client.post("/api/alerts/rules", json={
        "name": name, "rule_type": rule_type, "alert_level": "critical", "config": {**base, **config},
    })
    assert response.status_code == 201, response.text
    return response.json()


async def test_limit_of_a_deleted_rule_does_not_apply_to_a_new_rule(client: AsyncClient) -> None:
    """消したルールの行は、作り直したルールの上限に数えない（SQLite はルールの ID を使い回すことがある）。"""
    vc = await _vcenter()
    old = await _named_rule(client, "Old", capture_evidence=True)
    start = _now() - timedelta(minutes=30)
    for minute in range(3):
        await _fire(_settings(), old, f"{vc}:host-1", start + timedelta(minutes=minute))
    assert (await client.delete(f"/api/alerts/rules/{old['id']}")).status_code == 204
    new = await _named_rule(client, "New", capture_evidence=True)
    await _fire(_settings(), new, f"{vc}:host-1", start + timedelta(minutes=10))
    latest = (await _captures())[-1]
    assert (latest.capture_status, latest.capture_error) == ("pending", None)


async def test_open_row_of_a_deleted_rule_keeps_its_rule_type(client: AsyncClient) -> None:
    """消したルールの途中の行は、作った時点の種類で集める（同じ ID の別の種類のルールの種類を使わない）。"""
    settings = _settings()
    vc = await _vcenter()
    old = await _named_rule(client, "OldPattern", "event_pattern", capture_evidence=True)
    fired = _now()
    await _fire(settings, old, f"{vc}:host-1:pdl", fired)
    assert (await client.delete(f"/api/alerts/rules/{old['id']}")).status_code == 204
    await _named_rule(client, "NewMetric")
    await _run_job(settings, fired)
    (capture,) = await _captures()
    assert capture.rule_type == "event_pattern"
    assert capture.capture_status == "partial"
    # 障害パターンのときだけ集める節。種類を取り違えると「障害パターンのルールのときだけ」の理由になる。
    assert capture.evidence_payload["detection_records"].get("reason") != alert_evidence.NOT_PATTERN


async def test_zero_overall_limit_creates_no_rows_and_finishes_open_ones(client: AsyncClient) -> None:
    """``ALERT_EVIDENCE_MAX_PER_DAY=0`` は全体を止める: 行を作らない（skipped も作らない）。途中の行は最後まで集める。"""
    vc = await _vcenter()
    rule = await _api_rule(client)
    fired = _now() - timedelta(minutes=5)
    await _fire(_settings(), rule, f"{vc}:host-1", fired)
    stopped = _settings(alert_evidence_max_per_day=0)
    await _fire(stopped, rule, f"{vc}:host-1", fired + timedelta(minutes=1))
    async with session_scope() as session:
        assert len((await session.scalars(select(IncidentTimelineManualSnapshot))).all()) == 2
    (capture,) = await _captures()
    await _run_job(stopped, as_utc(capture.fired_at))
    assert (await _captures())[0].capture_status == "partial"

