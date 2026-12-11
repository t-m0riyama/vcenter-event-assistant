"""発火時の材料を集めるジョブ（Issue #577 の PR E1a）の SQL を、PostgreSQL でも流す。

ジョブの SQL（``case`` で 3 回目に ``failed`` にする回数の ``+1``、JSON の列への ``null()``、読んでから状態の条件
付きで更新する形）は方言で書き方が変わりうる。CI の PostgreSQL の手順が ``-k postgres`` で流す（``incident_db``
が ``VEA_TEST_POSTGRES_URL`` を読み、無ければ skip）。SQLite の側は通常のテストでも流れる。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine

from vcenter_event_assistant.db.models import AlertEvidenceCapture, AlertRule, IncidentTimelineManualSnapshot
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import alert_evidence
from vcenter_event_assistant.services.alert_evidence import EXPIRED_EMPTY, EXPIRED_PARTIAL, capture_alert_evidence
from vcenter_event_assistant.services.incident_timeline_snapshot import count_alert_evidence_captures
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)

KEPT = {"captured_at": "x", "running_tasks": {"status": "collected", "data": {}}}
EMPTY = {"captured_at": "x", "running_tasks": {"status": "not_collected", "reason": "r"}}


def _settings():
    return get_settings().model_copy(update={"scheduler_enabled": True, "running_tasks_enabled": True})


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


async def _capture(
    *, now: datetime, status: str = "pending", deadline_hours: int = 6, evidence: dict | None = None,
) -> uuid.UUID:
    fired = now - timedelta(minutes=1)
    async with session_scope() as session:
        rule = AlertRule(name=f"r-{uuid.uuid4()}", rule_type="event_score", config={"capture_evidence": True})
        session.add(rule)
        await session.flush()
        snapshot = IncidentTimelineManualSnapshot(
            from_time=fired - timedelta(hours=2), to_time=now, timestamp_utc=fired, operator_note="auto",
            build_request_payload={}, snapshot_kind="auto",
            view_request_payload={"from": (fired - timedelta(hours=2)).isoformat(), "to": now.isoformat()},
        )
        session.add(snapshot)
        await session.flush()
        row = AlertEvidenceCapture(
            snapshot_id=snapshot.id, rule_id=rule.id, rule_type="event_score", context_key="vim.event.X",
            capture_status=status,
            fired_at=fired, capture_due_at=fired + timedelta(minutes=30),
            deadline_at=fired + timedelta(hours=deadline_hours), capture_attempts=0, created_at=now, updated_at=now,
        )
        if evidence is not None:
            row.evidence_payload = evidence
        session.add(row)
        await session.flush()
        return row.id


async def _row(capture_id: uuid.UUID) -> AlertEvidenceCapture:
    async with session_scope() as session:
        return (await session.scalars(select(AlertEvidenceCapture).where(AlertEvidenceCapture.id == capture_id))).one()


async def test_empty_run_only_reads_postgres(incident_db) -> None:
    statements: list[str] = []

    def listen(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.split()[0].upper())

    event.listen(Engine, "before_cursor_execute", listen)
    try:
        summary = await capture_alert_evidence(_settings(), now=_now())
    finally:
        event.remove(Engine, "before_cursor_execute", listen)
    assert (summary.expired, summary.first_stage, summary.failed) == (0, 0, 0)
    assert statements and set(statements) == {"SELECT"}


async def test_expiry_keeps_material_and_clears_empty_material_postgres(incident_db) -> None:
    now = _now()
    kept = await _capture(now=now, status="partial", deadline_hours=0, evidence=KEPT)
    empty = await _capture(now=now, status="partial", deadline_hours=0, evidence=EMPTY)
    bare = await _capture(now=now, deadline_hours=0)

    summary = await capture_alert_evidence(_settings(), now=now)

    assert summary.expired == 3
    row = await _row(kept)
    assert (row.capture_status, row.capture_error, row.evidence_payload) == ("failed", EXPIRED_PARTIAL, KEPT)
    for capture_id in (empty, bare):
        row = await _row(capture_id)
        assert (row.capture_status, row.capture_error, row.evidence_payload) == ("failed", EXPIRED_EMPTY, None)
    # 理由だけの材料は SQL の NULL になり、上限に数えない（材料の残る 1 件だけを数える）。
    async with session_scope() as session:
        assert await count_alert_evidence_captures(session, since=now - timedelta(hours=1)) == 1


async def test_first_stage_saves_only_pending_rows_postgres(incident_db) -> None:
    now = _now()
    pending = await _capture(now=now)
    closed = await _capture(now=now)
    real = alert_evidence.collect_first_stage

    async def close_then_collect(settings, work, **kwargs):
        if work.capture_id == closed:
            async with session_scope() as session:
                (await session.get(AlertEvidenceCapture, closed)).capture_status = "failed"
        return await real(settings, work, **kwargs)

    with patch.object(alert_evidence, "collect_first_stage", side_effect=close_then_collect):
        summary = await capture_alert_evidence(_settings(), now=now)

    assert (summary.first_stage, summary.failed) == (1, 0)
    row = await _row(pending)
    assert row.capture_status == "partial"
    assert row.evidence_payload["schema_version"] == alert_evidence.SCHEMA_VERSION
    row = await _row(closed)
    assert (row.capture_status, row.evidence_payload) == ("failed", None)


async def test_row_failures_count_up_and_fail_on_the_third_postgres(incident_db) -> None:
    now = _now()
    capture_id = await _capture(now=now)
    with patch.object(alert_evidence, "collect_first_stage", side_effect=RuntimeError("x")):
        for expected in (1, 2):
            await capture_alert_evidence(_settings(), now=now)
            row = await _row(capture_id)
            assert (row.capture_status, row.capture_attempts) == ("pending", expected)
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts) == ("failed", 3)
    assert row.capture_error == alert_evidence.failure_text("失敗: 1 段目の収集に失敗しました（RuntimeError）。", False)
