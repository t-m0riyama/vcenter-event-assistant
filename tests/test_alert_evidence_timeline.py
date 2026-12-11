"""発火時の材料の 2 段目（タイムライン）と紐付けの条件（Issue #577 の PR E1b）。

行は DB に直接入れて作る（``tests/test_alert_evidence_job.py`` の部品）。時刻は実行の ``now`` を渡して決める。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from tests.test_alert_evidence_job import _capture, _now, _row, _settings, _vcenter
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import AlertEvidenceCapture, IncidentSnapshot, IncidentTimelineManualSnapshot
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import alert_evidence
from vcenter_event_assistant.services.alert_evidence import (
    NARROW_BEFORE,
    ROW_LIMIT_FAILED,
    ROW_LIMIT_NARROWED,
    TIMELINE_INVALID,
    TIMELINE_TOO_LARGE,
    capture_alert_evidence,
)
from vcenter_event_assistant.services.incidents import reference_snapshot

REAL_BUILD = alert_evidence.build_incident_timeline_view
MATERIAL = {"captured_at": "x", "omitted": ["storage"], "running_tasks": {"status": "collected", "data": []}}


async def _partial(now, **kwargs) -> uuid.UUID:
    capture_id, _ = await _capture(now=now, status="partial", evidence=dict(MATERIAL), **kwargs)
    return capture_id


async def _snapshot(capture_id: uuid.UUID) -> IncidentTimelineManualSnapshot:
    async with session_scope() as session:
        return (await session.scalars(
            select(IncidentTimelineManualSnapshot)
            .join(AlertEvidenceCapture, AlertEvidenceCapture.snapshot_id == IncidentTimelineManualSnapshot.id)
            .where(AlertEvidenceCapture.id == capture_id)
        )).one()


def _t(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _raising(status_code: int):
    async def build(*args, **kwargs):
        raise HTTPException(status_code=status_code, detail="x")

    return build


# ---- 移りと期間 ---------------------------------------------------------------------------------


async def test_timeline_waits_for_capture_due_at() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    summary = await capture_alert_evidence(_settings(), now=now + timedelta(minutes=28))
    assert summary.second_stage is None
    assert (await _row(capture_id)).capture_status == "partial"
    assert (await _snapshot(capture_id)).result_payload is None


async def test_timeline_completes_and_extends_the_period_to_capture_due_at() -> None:
    now = _now()
    vcenter_id = await _vcenter()
    capture_id = await _partial(now, vcenter_id=vcenter_id, entity_moid="host-1")
    before = await _snapshot(capture_id)
    summary = await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    assert summary.second_stage == "complete"
    row = await _row(capture_id)
    snapshot = await _snapshot(capture_id)
    assert (row.capture_status, row.capture_error, row.capture_attempts) == ("complete", None, 0)
    due = row.capture_due_at
    # 期間の終わりは capture_due_at まで延び、始まりは変えない。対象の絞り方（view_request_payload）は残る。
    assert (as_utc(snapshot.from_time), as_utc(snapshot.to_time)) == (as_utc(before.from_time), due)
    view = snapshot.view_request_payload
    assert (_t(view["from"]), _t(view["to"])) == (as_utc(before.from_time), due)
    assert (view["vcenter_id"], view["entity_moid"], _t(view["anchor"])) == (
        str(vcenter_id), "host-1", _t(before.view_request_payload["anchor"]),
    )
    assert (snapshot.build_request_payload["from"], snapshot.build_request_payload["to"]) == (view["from"], view["to"])
    # 結果は手動の保存と同じ形で、アラームの区間（Issue #578 の 3 つ）も入る。
    assert snapshot.result_payload is not None and "alarm_intervals" in snapshot.result_payload
    timeline = row.evidence_payload["timeline"]
    assert timeline == {"status": "collected", "data": {
        "requested": {"from": view["from"], "to": view["to"]}, "collected": {"from": view["from"], "to": view["to"]},
        "narrowed": False,
    }}
    # 1 段目の材料と、1 段目で外した節の名前は残す。
    assert row.evidence_payload["running_tasks"] == MATERIAL["running_tasks"]
    assert row.evidence_payload["omitted"] == ["storage"]


async def test_timeline_does_not_shrink_a_later_end() -> None:
    """通知が遅れて期間の終わりが capture_due_at より後なら、そのまま（縮めない）。"""
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    async with session_scope() as session:
        await session.execute(
            update(AlertEvidenceCapture).where(AlertEvidenceCapture.id == capture_id)
            .values(capture_due_at=now - timedelta(minutes=1))
        )
    await capture_alert_evidence(_settings(), now=now)
    snapshot = await _snapshot(capture_id)
    assert (await _row(capture_id)).capture_status == "complete"
    assert as_utc(snapshot.to_time) == now


async def test_only_one_timeline_per_run_oldest_due_first() -> None:
    now = _now()
    first = await _partial(now, vcenter_id=None)
    second = await _partial(now, vcenter_id=None)
    async with session_scope() as session:
        await session.execute(
            update(AlertEvidenceCapture).where(AlertEvidenceCapture.id == second)
            .values(capture_due_at=now - timedelta(minutes=5))
        )
    await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    assert [(await _row(i)).capture_status for i in (first, second)] == ["partial", "complete"]


async def test_timeline_skipped_when_the_budget_is_spent() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    ticks = iter([0.0, 31.0])
    summary = await capture_alert_evidence(
        _settings(), now=now + timedelta(minutes=31), clock=lambda: next(ticks),
    )
    assert summary.second_stage is None
    assert (await _row(capture_id)).capture_status == "partial"


# ---- 失敗の分け方 --------------------------------------------------------------------------------


async def test_busy_slot_is_not_counted() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(503)):
        summary = await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    assert summary.second_stage == "busy"
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.capture_error) == ("partial", 0, None)


async def test_row_limit_narrows_once_and_records_both_periods() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    calls = []

    async def build(session, view, **kwargs):
        calls.append((view.from_time, view.to_time))
        if len(calls) == 1:
            raise HTTPException(status_code=422, detail="rows")
        return await REAL_BUILD(session, view, **kwargs)

    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=build):
        await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    row = await _row(capture_id)
    snapshot = await _snapshot(capture_id)
    narrowed_from = row.fired_at - NARROW_BEFORE
    assert row.capture_status == "complete"
    assert calls[1] == (narrowed_from, row.capture_due_at)
    assert calls[0][0] < narrowed_from
    # スナップショットの期間と条件は、実際に集めた狭い期間にそろえる（全部の期間を見たと読ませない）。
    assert (as_utc(snapshot.from_time), as_utc(snapshot.to_time)) == (narrowed_from, row.capture_due_at)
    assert _t(snapshot.view_request_payload["from"]) == narrowed_from
    assert _t(snapshot.build_request_payload["from"]) == narrowed_from
    data = row.evidence_payload["timeline"]["data"]
    assert data["narrowed"] is True and data["reason"] == ROW_LIMIT_NARROWED
    assert data["requested"]["from"] == calls[0][0].isoformat()
    assert data["collected"] == {"from": narrowed_from.isoformat(), "to": row.capture_due_at.isoformat()}


async def test_row_limit_after_narrowing_fails_and_keeps_material() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(422)) as build:
        summary = await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    assert build.await_count == 2
    assert summary.second_stage == "failed"
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error, row.capture_attempts) == ("failed", ROW_LIMIT_FAILED, 0)
    assert row.evidence_payload["running_tasks"] == MATERIAL["running_tasks"]
    assert row.evidence_payload["timeline"] == {"status": "failed", "reason": ROW_LIMIT_FAILED}
    assert (await _snapshot(capture_id)).result_payload is None


async def test_bad_request_fails_at_once() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(400)):
        await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error, row.capture_attempts) == ("failed", TIMELINE_INVALID, 0)


async def test_too_large_result_is_not_saved_and_keeps_material() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with patch.object(alert_evidence, "MAX_SNAPSHOT_RESULT_BYTES", 10):
        await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error) == ("failed", TIMELINE_TOO_LARGE)
    assert row.evidence_payload["running_tasks"] == MATERIAL["running_tasks"]
    snapshot = await _snapshot(capture_id)
    assert snapshot.result_payload is None
    assert as_utc(snapshot.to_time) == now  # 保存しないときは期間も変えない


async def test_other_failures_are_counted_and_fail_on_the_third(caplog) -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None, context_key="secret-key")
    caplog.set_level(logging.WARNING)
    later = now + timedelta(minutes=31)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=RuntimeError("secret-value")):
        for expected in ("partial", "partial", "failed"):
            assert (await capture_alert_evidence(_settings(), now=later)).second_stage == "retry"
            assert (await _row(capture_id)).capture_status == expected
    row = await _row(capture_id)
    assert row.capture_attempts == 3
    assert row.capture_error == "2 段目（タイムライン）の収集に失敗しました（RuntimeError）。"
    assert row.evidence_payload == MATERIAL
    assert "secret" not in caplog.text and "RuntimeError" in caplog.text


async def test_cancellation_is_not_counted() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with (
        patch.object(alert_evidence, "build_incident_timeline_view", side_effect=asyncio.CancelledError()),
        pytest.raises(asyncio.CancelledError),
    ):
        await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts) == ("partial", 0)


async def test_row_closed_while_collecting_leaves_the_snapshot_untouched() -> None:
    """集めている間に期限切れで閉じられたら、結果は書かない（状態を条件にした書き込み）。"""
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)

    async def build(session, view, **kwargs):
        result = await REAL_BUILD(session, view, **kwargs)
        async with session_scope() as other:
            await other.execute(
                update(AlertEvidenceCapture).where(AlertEvidenceCapture.id == capture_id).values(capture_status="failed")
            )
        return result

    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=build):
        await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    assert (await _row(capture_id)).capture_status == "failed"
    snapshot = await _snapshot(capture_id)
    assert (snapshot.result_payload, as_utc(snapshot.to_time)) == (None, now)


# ---- 紐付けの条件 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "material", "expected"),
    [
        ("pending", False, "added"),
        ("partial", True, "added"),
        ("complete", True, "added"),
        ("failed", True, "added"),
        ("failed", False, "no_result"),
        ("skipped", False, "no_result"),
    ],
)
async def test_reference_accepts_rows_with_material_or_in_progress(status, material, expected) -> None:
    now = _now()
    capture_id, _ = await _capture(
        now=now, vcenter_id=None, status=status, evidence=dict(MATERIAL) if material else None,
    )
    snapshot_id = (await _snapshot(capture_id)).id
    async with session_scope() as session:
        outcome = await reference_snapshot(session, snapshot_id)
    assert (outcome if isinstance(outcome, str) else "added") == expected
    if expected == "added":
        assert isinstance(outcome, IncidentSnapshot) and outcome.snapshot_id == snapshot_id


async def test_reference_keeps_the_old_rules_without_a_capture_row() -> None:
    now = _now()
    async with session_scope() as session:
        empty = IncidentTimelineManualSnapshot(
            from_time=now - timedelta(hours=1), to_time=now, timestamp_utc=now, operator_note="auto",
            build_request_payload={}, snapshot_kind="auto",
        )
        saved = IncidentTimelineManualSnapshot(
            from_time=now - timedelta(hours=1), to_time=now, timestamp_utc=now, operator_note="manual",
            build_request_payload={}, result_payload={"items": []},
        )
        session.add_all([empty, saved])
        await session.flush()
        assert await reference_snapshot(session, empty.id) == "no_result"
        assert isinstance(await reference_snapshot(session, saved.id), IncidentSnapshot)
        assert await reference_snapshot(session, uuid.uuid4()) == "not_found"
