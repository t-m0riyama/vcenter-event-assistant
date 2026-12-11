"""発火時の材料の端から端まで（Issue #577 の PR E1b）。SQLite と PostgreSQL の両方で流す。

ルールを材料を集める形にし（DB に直接入れる。API の入口からの版は ``test_alert_evidence_api_flow.py``）、評価 → 配信 → 1 段目 → 2 段目 →
``complete`` までを、本体のコードの経路で通す。CI の PostgreSQL の手順が ``-k postgres`` で流す（``incident_db``
が ``VEA_TEST_POSTGRES_URL`` を読み、無ければ skip）。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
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
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import NotificationDeliveryOutcome
from vcenter_event_assistant.services.alerting.notification.email_channel import EmailChannel
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)


def _settings():
    return get_settings().model_copy(update={
        "smtp_host": "smtp.test", "alert_email_to": "ops@example.com",
        "scheduler_enabled": True, "running_tasks_enabled": True,
    })


async def _seed() -> None:
    async with session_scope() as session:
        vc = VCenter(name="e2e-vc", host="e2e-vc", username="u", password="p")
        session.add(vc)
        await session.flush()
        session.add(AlertRule(
            name="CPU", rule_type="metric_threshold",
            config={"metric_key": "cpu", "threshold": 90, "capture_evidence": True},
        ))
        session.add(MetricSample(
            vcenter_id=vc.id, sampled_at=datetime.now(timezone.utc), entity_type="HostSystem",
            entity_moid="host-1", entity_name="esxi-01", metric_key="cpu", value=95,
        ))


async def _one(model):
    async with session_scope() as session:
        (row,) = (await session.scalars(select(model))).all()
        return row


def _sent():
    return patch.object(EmailChannel, "notify", new=AsyncMock(return_value=NotificationDeliveryOutcome("email", True)))


async def test_firing_to_complete(incident_db) -> None:
    settings = _settings()
    await _seed()
    await AlertEvaluator(settings).evaluate_all()
    pending = outbox.pending_from_outbox(await _one(AlertNotificationOutbox))
    # 配信は材料を待たない（材料のジョブを呼ばずに、すぐ送れる）。
    with _sent() as send, patch.object(alert_evidence, "capture_alert_evidence", side_effect=AssertionError):
        assert (await outbox.deliver_notifications(settings)).succeeded == 1
    assert send.await_count == 1
    capture = await _one(AlertEvidenceCapture)
    assert capture.capture_status == "pending"

    # ジョブの関数（スケジューラが 60 秒ごとに呼ぶもの）を通す。時刻はジョブが読む今の時刻を差し替えて進める。
    with patch.object(alert_evidence, "utcnow", return_value=as_utc(capture.fired_at)):
        await scheduler.collect_alert_evidence(settings)
    capture = await _one(AlertEvidenceCapture)
    assert capture.capture_status == "partial"
    assert capture.evidence_payload is not None and capture.evidence_payload["schema_version"] == 1
    material = capture.evidence_payload

    due = as_utc(capture.capture_due_at)
    with patch.object(alert_evidence, "utcnow", return_value=due + second_stage_margin(settings)):
        await scheduler.collect_alert_evidence(settings)
    capture = await _one(AlertEvidenceCapture)
    snapshot = await _one(IncidentTimelineManualSnapshot)
    assert (capture.capture_status, capture.capture_error, capture.capture_attempts) == ("complete", None, 0)
    assert capture.evidence_payload == material  # 2 段目は材料に書かない
    # 期間は秒にそろえる（発火の時刻には秒未満が付く）。終わりは capture_due_at（余裕の分は延ばさない）。
    assert as_utc(capture.requested_to) == due.replace(microsecond=0) == as_utc(snapshot.to_time)
    assert as_utc(capture.requested_from) == as_utc(snapshot.from_time)
    assert snapshot.result_payload is not None
    assert snapshot.view_request_payload["entity_moid"] == "host-1"
    assert (await _one(AlertHistory)).success is True
    # 期間を延ばした後に同じ発火でスナップショットを保存し直しても、1 件のまま（重複の判定は期間で比べない）。
    later = due + timedelta(minutes=2)
    async with session_scope() as session:
        await outbox.save_snapshot(session, pending, settings, outbox.transition_time(pending, later), now=later)
    assert (await _one(IncidentTimelineManualSnapshot)).id == snapshot.id
    assert (await _one(AlertEvidenceCapture)).capture_status == "complete"


async def test_broken_evidence_job_does_not_stop_notifications(incident_db, caplog) -> None:
    """材料のジョブが落ちても、評価と配信は今までどおり（ジョブは例外の型の名前だけを残して終わる）。"""
    settings = _settings()
    await _seed()
    caplog.set_level(logging.ERROR)
    with patch.object(scheduler, "capture_alert_evidence", side_effect=RuntimeError("secret-value")):
        await scheduler.collect_alert_evidence(settings)
    assert "RuntimeError" in caplog.text and "secret" not in caplog.text
    await AlertEvaluator(settings).evaluate_all()
    with (
        _sent() as send,
        patch.object(alert_evidence, "collect_first_stage", side_effect=RuntimeError("x")),
    ):
        assert (await outbox.deliver_notifications(settings)).succeeded == 1
        await scheduler.collect_alert_evidence(settings)
    assert send.await_count == 1
    assert (await _one(AlertHistory)).success is True
    capture = await _one(AlertEvidenceCapture)
    assert (capture.capture_status, capture.capture_attempts) == ("pending", 1)
