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
    MATERIAL_NONE,
    ROW_LIMIT_FAILED,
    TIMELINE_INVALID,
    TIMELINE_TOO_LARGE,
    capture_alert_evidence,
    failure_text,
    second_stage_margin,
    too_large_marker,
)
from vcenter_event_assistant.services.incident_timeline_snapshot import count_alert_evidence_captures
from vcenter_event_assistant.services.incidents import reference_snapshot

REAL_BUILD = alert_evidence.build_incident_timeline_view
MATERIAL = {"captured_at": "x", "omitted": ["storage"], "running_tasks": {"status": "collected", "data": []}}
#: 集めた節の無い材料（event_score で vCenter が分からない行など）。
EMPTY = {"captured_at": "x", "running_tasks": {"status": "not_collected", "reason": "r"}}


async def _partial(now, *, evidence: dict | None = None, **kwargs) -> uuid.UUID:
    capture_id, _ = await _capture(now=now, status="partial", evidence=dict(evidence or MATERIAL), **kwargs)
    return capture_id


async def _snapshot(capture_id: uuid.UUID) -> IncidentTimelineManualSnapshot:
    async with session_scope() as session:
        return (await session.scalars(
            select(IncidentTimelineManualSnapshot)
            .join(AlertEvidenceCapture, AlertEvidenceCapture.snapshot_id == IncidentTimelineManualSnapshot.id)
            .where(AlertEvidenceCapture.id == capture_id)
        )).one()


def _later(now: datetime) -> datetime:
    """``_capture`` の行（発火は ``now`` の 1 分前、``capture_due_at`` は発火の 30 分後）の 2 段目が動く時刻。

    2 段目は ``capture_due_at`` に取り込みの遅れの余裕（``second_stage_margin``）を足した時刻から動く。
    """
    return now + timedelta(minutes=29) + second_stage_margin(_settings()) + timedelta(seconds=1)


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
    summary = await capture_alert_evidence(_settings(), now=_later(now))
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
    assert (_t(snapshot.result_payload["from_utc"]), _t(snapshot.result_payload["to_utc"])) == (
        as_utc(before.from_time), due,
    )
    # 求めた期間は材料の行に残す。狭めていないので、スナップショットの期間と同じ。
    assert (as_utc(row.requested_from), as_utc(row.requested_to)) == (as_utc(before.from_time), due)
    # 2 段目は evidence_payload に書かない（1 段目の材料と、1 段目で外した節の名前はそのまま）。
    assert row.evidence_payload == MATERIAL


async def test_timeline_does_not_shrink_a_later_end() -> None:
    """通知が遅れて期間の終わりが capture_due_at より後なら、そのまま（縮めない）。"""
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    async with session_scope() as session:
        await session.execute(
            update(AlertEvidenceCapture).where(AlertEvidenceCapture.id == capture_id)
            .values(capture_due_at=now - second_stage_margin(_settings()) - timedelta(minutes=1))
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
    await capture_alert_evidence(_settings(), now=_later(now))
    assert [(await _row(i)).capture_status for i in (first, second)] == ["partial", "complete"]


async def test_timeline_skipped_when_the_budget_is_spent() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    ticks = iter([0.0, 31.0])
    summary = await capture_alert_evidence(
        _settings(), now=_later(now), clock=lambda: next(ticks),
    )
    assert summary.second_stage is None
    assert (await _row(capture_id)).capture_status == "partial"


# ---- 失敗の分け方 --------------------------------------------------------------------------------


async def test_busy_slot_is_not_counted() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(503)):
        summary = await capture_alert_evidence(_settings(), now=_later(now))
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
        await capture_alert_evidence(_settings(), now=_later(now))
    row = await _row(capture_id)
    snapshot = await _snapshot(capture_id)
    narrowed_from = row.fired_at - timedelta(minutes=30)
    assert row.capture_status == "complete"
    assert calls[1] == (narrowed_from, row.capture_due_at)
    assert calls[0][0] < narrowed_from
    # スナップショットの期間と条件は、実際に集めた狭い期間にそろえる（全部の期間を見たと読ませない）。
    assert (as_utc(snapshot.from_time), as_utc(snapshot.to_time)) == (narrowed_from, row.capture_due_at)
    assert _t(snapshot.view_request_payload["from"]) == narrowed_from
    assert _t(snapshot.build_request_payload["from"]) == narrowed_from
    assert _t(snapshot.result_payload["from_utc"]) == narrowed_from
    # 求めた期間は行に残り、スナップショットの期間との食い違いで狭めたことが分かる（文は持たない）。
    assert (as_utc(row.requested_from), as_utc(row.requested_to)) == (calls[0][0], row.capture_due_at)
    assert as_utc(row.requested_from) < as_utc(snapshot.from_time)
    assert row.capture_error is None
    assert row.evidence_payload == MATERIAL


async def test_row_limit_after_narrowing_fails_and_keeps_material() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(422)) as build:
        summary = await capture_alert_evidence(_settings(), now=_later(now))
    assert build.await_count == 2
    assert summary.second_stage == "failed"
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error, row.capture_attempts) == (
        "failed", failure_text(ROW_LIMIT_FAILED, True), 0,
    )
    assert "1 段目の材料は残しています" in row.capture_error
    assert row.evidence_payload == MATERIAL
    assert (row.requested_from, row.requested_to) == (None, None)
    assert (await _snapshot(capture_id)).result_payload is None


async def test_row_limit_without_material_says_so_and_is_not_counted() -> None:
    """event_score で vCenter が分からない行（集めた節が無い）が 2 回とも 422 なら、「残しています」と書かない。"""
    now = _now()
    capture_id = await _partial(now, vcenter_id=None, rule_type="event_score", evidence=EMPTY)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(422)):
        await capture_alert_evidence(_settings(), now=_later(now))
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error, row.evidence_payload) == (
        "failed", failure_text(ROW_LIMIT_FAILED, False), None,
    )
    assert "残しています" not in row.capture_error and MATERIAL_NONE in row.capture_error
    async with session_scope() as session:
        assert await count_alert_evidence_captures(session, since=now - timedelta(hours=1)) == 0


async def test_bad_request_fails_at_once() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(400)):
        await capture_alert_evidence(_settings(), now=_later(now))
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error, row.capture_attempts) == (
        "failed", failure_text(TIMELINE_INVALID, True), 0,
    )
    assert row.evidence_payload == MATERIAL


async def test_too_large_result_is_not_saved_and_keeps_material() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with patch.object(alert_evidence, "MAX_SNAPSHOT_RESULT_BYTES", 10):
        await capture_alert_evidence(_settings(), now=_later(now))
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error) == ("failed", failure_text(TIMELINE_TOO_LARGE, True))
    assert row.evidence_payload == MATERIAL
    snapshot = await _snapshot(capture_id)
    assert snapshot.result_payload is None
    assert as_utc(snapshot.to_time) == now  # 保存しないときは期間も変えない


async def test_other_failures_are_counted_and_fail_on_the_third(caplog) -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None, context_key="secret-key")
    caplog.set_level(logging.WARNING)
    later = _later(now)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=RuntimeError("secret-value")):
        for expected in ("partial", "partial", "failed"):
            assert (await capture_alert_evidence(_settings(), now=later)).second_stage == "retry"
            row = await _row(capture_id)
            assert row.capture_status == expected
            if expected == "partial":
                assert row.capture_error == "2 段目（タイムライン）の収集に失敗しました（RuntimeError）。"
    row = await _row(capture_id)
    assert row.capture_attempts == 3
    assert row.capture_error == failure_text("失敗: 2 段目（タイムライン）の収集に失敗しました（RuntimeError）。", True)
    assert row.evidence_payload == MATERIAL
    assert "secret" not in caplog.text and "RuntimeError" in caplog.text


async def test_complete_row_never_keeps_an_error_text() -> None:
    """``capture_error`` は ``failed``・``skipped`` の理由だけ。途中の失敗の文も、``complete`` にするときに消す。"""
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    later = _later(now)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=RuntimeError("x")):
        await capture_alert_evidence(_settings(), now=later)
    assert (await _row(capture_id)).capture_error is not None
    assert (await capture_alert_evidence(_settings(), now=later)).second_stage == "complete"
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error, row.capture_attempts) == ("complete", None, 1)


async def test_third_failure_without_material_clears_the_payload() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None, evidence=EMPTY)
    later = _later(now)
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=RuntimeError("x")):
        for _ in range(2):
            await capture_alert_evidence(_settings(), now=later)
            assert (await _row(capture_id)).evidence_payload == EMPTY
        await capture_alert_evidence(_settings(), now=later)
    row = await _row(capture_id)
    assert (row.capture_status, row.evidence_payload) == ("failed", None)
    assert row.capture_error is not None and MATERIAL_NONE in row.capture_error


async def test_database_locked_in_the_second_stage_is_not_counted() -> None:
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.ext.asyncio import AsyncSession

    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    real = AsyncSession.execute

    async def execute(self, statement, *args, **kwargs):
        if getattr(statement, "is_update", False):
            raise OperationalError("UPDATE", {}, Exception("database is locked"))
        return await real(self, statement, *args, **kwargs)

    with patch.object(AsyncSession, "execute", execute):
        for _ in range(3):
            assert (await capture_alert_evidence(_settings(), now=_later(now))).second_stage == "retry"
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.capture_error) == ("partial", 0, None)
    assert row.evidence_payload == MATERIAL


async def test_cancellation_is_not_counted() -> None:
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    with (
        patch.object(alert_evidence, "build_incident_timeline_view", side_effect=asyncio.CancelledError()),
        pytest.raises(asyncio.CancelledError),
    ):
        await capture_alert_evidence(_settings(), now=_later(now))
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
        await capture_alert_evidence(_settings(), now=_later(now))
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


# ---- レビューで足した確かめ（PR E1b） -------------------------------------------------------------


async def test_second_stage_waits_for_the_ingestion_margin() -> None:
    """2 段目は ``capture_due_at`` + 余裕（取り込みの間隔の大きいほう + 60 秒）の時刻から動く。境界は含む。"""
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    due = as_utc((await _row(capture_id)).capture_due_at)
    margin = second_stage_margin(_settings())
    assert margin == timedelta(seconds=max(
        _settings().event_poll_interval_seconds, _settings().perf_sample_interval_seconds,
    ) + 60)
    before = await capture_alert_evidence(_settings(), now=due + margin - timedelta(seconds=1))
    assert before.second_stage is None
    assert (await _row(capture_id)).capture_status == "partial"
    at = await capture_alert_evidence(_settings(), now=due + margin)
    assert at.second_stage == "complete"
    # 期間の終わりは capture_due_at のまま（余裕の分は延ばさない）。
    assert as_utc((await _snapshot(capture_id)).to_time) == due


async def test_row_that_cannot_be_narrowed_fails_without_a_second_query() -> None:
    """元の始まりが発火の 30 分前より後なら、狭められない。広げずに、集計を 1 回だけ呼んで失敗にする。"""
    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    row = await _row(capture_id)
    start = as_utc(row.fired_at) - timedelta(minutes=10)
    async with session_scope() as session:
        snapshot = await session.get(IncidentTimelineManualSnapshot, row.snapshot_id)
        assert snapshot is not None
        snapshot.from_time = start
        snapshot.view_request_payload = {**snapshot.view_request_payload, "from": start.isoformat()}
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(422)) as build:
        await capture_alert_evidence(_settings(), now=_later(now))
    assert build.await_count == 1
    assert build.await_args is not None
    assert as_utc(build.await_args.args[1].from_time) == start
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error) == ("failed", failure_text(ROW_LIMIT_FAILED, True))


async def test_lock_on_the_first_write_of_the_second_stage_is_not_counted() -> None:
    """2 段目の最初の書き込みだけがロックに当たったら、数えずに次の回へ（数える書き込みは通る状態で確かめる）。"""
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.ext.asyncio import AsyncSession

    now = _now()
    capture_id = await _partial(now, vcenter_id=None)
    real = AsyncSession.execute
    failed: list[bool] = []

    async def execute(self, statement, *args, **kwargs):
        if getattr(statement, "is_update", False) and not failed:
            failed.append(True)
            raise OperationalError("UPDATE secret-value", {"p": "secret-value"}, Exception("database is locked"))
        return await real(self, statement, *args, **kwargs)

    with patch.object(AsyncSession, "execute", execute):
        assert (await capture_alert_evidence(_settings(), now=_later(now))).second_stage == "retry"
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.capture_error) == ("partial", 0, None)
    assert (await capture_alert_evidence(_settings(), now=_later(now))).second_stage == "complete"


async def test_sub_second_times_line_up_in_every_period_field() -> None:
    """発火の時刻に秒未満が付いていても、4 つの欄・求めた期間・結果の期間を秒にそろえて一致させる。"""
    now = _now() + timedelta(microseconds=654_321)
    capture_id = await _partial(now, vcenter_id=None)
    await capture_alert_evidence(_settings(), now=_later(now))
    row = await _row(capture_id)
    snapshot = await _snapshot(capture_id)
    assert row.capture_status == "complete"
    starts = {
        as_utc(snapshot.from_time), _t(snapshot.view_request_payload["from"]),
        _t(snapshot.build_request_payload["from"]), as_utc(row.requested_from),
        _t(snapshot.result_payload["from_utc"]),
    }
    ends = {
        as_utc(snapshot.to_time), _t(snapshot.view_request_payload["to"]), _t(snapshot.build_request_payload["to"]),
        as_utc(row.requested_to), _t(snapshot.result_payload["to_utc"]),
    }
    assert len(starts) == 1 and len(ends) == 1, (starts, ends)
    assert next(iter(starts)).microsecond == 0 and next(iter(ends)).microsecond == 0


async def test_too_large_marker_stays_on_complete_and_counts_as_no_material() -> None:
    """1 段目が大きすぎた印は、complete でも残る。2 段目の失敗では「材料なし」の側の文になり、印は消す。"""
    now = _now()
    kept = await _partial(now, vcenter_id=None, evidence=too_large_marker())
    await capture_alert_evidence(_settings(), now=_later(now))
    row = await _row(kept)
    assert (row.capture_status, row.capture_error, row.evidence_payload) == ("complete", None, too_large_marker())

    failing = await _partial(now, vcenter_id=None, evidence=too_large_marker())
    with patch.object(alert_evidence, "build_incident_timeline_view", side_effect=_raising(400)):
        await capture_alert_evidence(_settings(), now=_later(now))
    row = await _row(failing)
    assert (row.capture_status, row.capture_error, row.evidence_payload) == (
        "failed", failure_text(TIMELINE_INVALID, False), None,
    )
