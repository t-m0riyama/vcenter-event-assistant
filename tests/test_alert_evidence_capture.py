"""発火時の材料の軽い行（Issue #577 の PR D）。作る条件・上限・失敗の切り離し・保持期間。

材料を集めるルールは DB に直接入れて作る（API の受け付けは PR E1c。そちらは ``test_alert_evidence_rules_api.py``・
``test_alert_evidence_api_flow.py``）。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import delete, select, text

from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    Incident,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import NotificationDeliveryOutcome
from vcenter_event_assistant.services.alerting.notification.email_channel import EmailChannel
from vcenter_event_assistant.services.incident_timeline_snapshot import (
    AlertEvidenceTarget,
    add_alert_evidence_capture,
    alert_evidence_target,
    count_alert_evidence_captures,
)
from vcenter_event_assistant.services import incident_timeline_snapshot
from vcenter_event_assistant.services.ingestion import (
    purge_old_incident_timeline_snapshot_results,
    purge_old_incident_timeline_snapshots,
)
from vcenter_event_assistant.settings import Settings, get_settings

T0 = datetime(2026, 3, 22, 12, 0, tzinfo=timezone.utc)
VC = uuid.UUID("11111111-2222-3333-4444-555555555555")

# 今までの自動の行の build_request_payload の項目（材料を集めないルールでは変えない）。
LEGACY_BUILD_KEYS = {
    "from", "to", "top_notable_min_score", "alert_top_n", "include_period_metrics_cpu",
    "include_period_metrics_memory", "include_period_metrics_disk_io", "include_period_metrics_network_io",
}


@pytest.fixture
def smtp_settings():
    return get_settings().model_copy(update={"smtp_host": "smtp.test", "alert_email_to": "ops@example.com"})


@pytest.fixture
def no_smtp_settings():
    return get_settings().model_copy(update={"smtp_host": None, "alert_email_to": None, "mock_mode": False})


async def _seed_firing_rule(*, capture: bool) -> tuple[int, uuid.UUID]:
    config: dict[str, object] = {"metric_key": "cpu", "threshold": 90}
    if capture:
        config["capture_evidence"] = True
    async with session_scope() as session:
        vc = VCenter(name="evidence-vc", host="evidence-vc", username="u", password="p")
        session.add(vc)
        await session.flush()
        rule = AlertRule(name="CPU", rule_type="metric_threshold", config=config)
        session.add(rule)
        session.add(MetricSample(
            vcenter_id=vc.id, sampled_at=datetime.now(timezone.utc), entity_type="HostSystem",
            entity_moid="host-1", entity_name="esxi-01", metric_key="cpu", value=95,
        ))
        await session.flush()
        return rule.id, vc.id


async def _all(model):
    async with session_scope() as session:
        return list((await session.scalars(select(model))).all())


# ---- 対象の絞り方 -------------------------------------------------------------------------------


def test_target_metric_threshold_uses_the_metric_entity() -> None:
    target = alert_evidence_target(
        rule_type="metric_threshold", context_key=f"{VC}:host-1", rule_config={"metric_key": "cpu"}, fired_at=T0,
    )
    assert target == AlertEvidenceTarget(VC, "host-1")


@pytest.mark.parametrize("moid", ["host-1", "@cluster/domain-c8", "@device/naa.600"])
def test_target_event_pattern_narrows_to_the_vcenter_only(moid: str) -> None:
    """障害パターンは moid で絞らない（検知に使ったクラスタのイベントが一覧から消えるため）。"""
    target = alert_evidence_target(
        rule_type="event_pattern", context_key=f"{VC}:{moid}:pdl", rule_config={}, fired_at=T0,
    )
    assert target == AlertEvidenceTarget(VC, None)


@pytest.mark.parametrize(
    ("rule_type", "context_key"),
    [("event_score", "HostConnectionLostEvent"), ("metric_threshold", "legacy"), ("event_pattern", "broken")],
)
def test_target_is_not_narrowed_when_unresolved(rule_type: str, context_key: str) -> None:
    target = alert_evidence_target(rule_type=rule_type, context_key=context_key, rule_config={}, fired_at=T0)
    assert target == AlertEvidenceTarget(None, None)


def test_target_drops_a_moid_too_long_for_the_view_request() -> None:
    target = alert_evidence_target(
        rule_type="metric_threshold", context_key=f"{VC}:{'h' * 257}", rule_config={}, fired_at=T0,
    )
    assert target == AlertEvidenceTarget(VC, None)


# ---- 作る条件（既定はオフ） -----------------------------------------------------------------------


async def test_rule_without_capture_keeps_the_snapshot_as_before(no_smtp_settings) -> None:
    await _seed_firing_rule(capture=False)
    await AlertEvaluator(no_smtp_settings).evaluate_all()
    snapshots = await _all(IncidentTimelineManualSnapshot)
    assert len(snapshots) == 1
    assert snapshots[0].view_request_payload is None
    assert set(snapshots[0].build_request_payload) == LEGACY_BUILD_KEYS
    assert await _all(AlertEvidenceCapture) == []


async def test_rule_with_capture_adds_a_pending_row_when_smtp_is_unset(no_smtp_settings) -> None:
    _, vcenter_id = await _seed_firing_rule(capture=True)
    await AlertEvaluator(no_smtp_settings).evaluate_all()
    (history,) = await _all(AlertHistory)
    (snapshot,) = await _all(IncidentTimelineManualSnapshot)
    (capture,) = await _all(AlertEvidenceCapture)
    assert history.delivery_status == "skipped"
    assert (capture.snapshot_id, capture.alert_history_id) == (snapshot.id, history.id)
    assert (capture.rule_id, capture.context_key) == (history.rule_id, history.context_key)
    assert (capture.capture_status, capture.capture_attempts, capture.capture_error) == ("pending", 0, None)
    assert capture.evidence_payload is None
    assert capture.capture_due_at - capture.fired_at == timedelta(minutes=30)
    assert capture.deadline_at - capture.fired_at == timedelta(hours=6)
    view = snapshot.view_request_payload
    assert view is not None
    assert (view["vcenter_id"], view["entity_moid"]) == (str(vcenter_id), "host-1")
    assert (view["from"], view["to"]) == (
        snapshot.build_request_payload["from"], snapshot.build_request_payload["to"],
    )
    assert snapshot.build_request_payload["vcenter_id"] == str(vcenter_id)


async def test_rule_with_capture_adds_a_pending_row_on_the_first_delivery(smtp_settings) -> None:
    await _seed_firing_rule(capture=True)
    await AlertEvaluator(smtp_settings).evaluate_all()
    assert await _all(AlertEvidenceCapture) == []
    with patch.object(
        EmailChannel, "notify", new=AsyncMock(return_value=NotificationDeliveryOutcome("email", True)),
    ):
        assert (await outbox.deliver_notifications(smtp_settings)).succeeded == 1
    (history,) = await _all(AlertHistory)
    (capture,) = await _all(AlertEvidenceCapture)
    assert (capture.alert_history_id, capture.capture_status) == (history.id, "pending")


async def test_rule_deleted_before_delivery_still_saves_the_snapshot(smtp_settings) -> None:
    """ルールの行を読めないときは材料を集めず、スナップショットは今までどおり作る。"""
    from vcenter_event_assistant.services.alerting.alert_eval_common import PendingAlertNotification

    pending = PendingAlertNotification(
        rule_id=999_999, rule_name="gone", rule_type="metric_threshold", alert_level="warning",
        state="firing", context_key=f"{VC}:host-1", fired_at=T0, resolved_at=None, extra_context={},
    )
    async with session_scope() as session:
        await outbox.save_snapshot(session, pending, smtp_settings, T0, now=T0)
    assert len(await _all(IncidentTimelineManualSnapshot)) == 1
    assert await _all(AlertEvidenceCapture) == []


# ---- 失敗しても通知が出る -------------------------------------------------------------------------


async def _broken_capture(session, **kwargs):
    """材料の行を、flush で落ちる形（CHECK 違反）で書く。外側のトランザクションを壊す失敗にするため。

    flush の失敗はセッションを使えなくするので、内側のセーブポイントが無いと、スナップショットまで消える。
    """
    session.add(AlertEvidenceCapture(
        snapshot_id=kwargs["snapshot"].id, rule_id=kwargs["rule_id"], context_key=kwargs["context_key"],
        capture_status="bogus", fired_at=T0, capture_due_at=T0, deadline_at=T0, capture_attempts=0,
        created_at=T0, updated_at=T0,
    ))
    await session.flush()


async def test_capture_failure_keeps_snapshot_and_history_when_smtp_is_unset(no_smtp_settings, caplog) -> None:
    await _seed_firing_rule(capture=True)
    caplog.set_level(logging.ERROR)
    with patch.object(outbox, "add_alert_evidence_capture", side_effect=_broken_capture):
        summary = await AlertEvaluator(no_smtp_settings).evaluate_all()
    assert summary.firings == 1
    assert len(await _all(AlertHistory)) == 1
    assert len(await _all(IncidentTimelineManualSnapshot)) == 1
    assert await _all(AlertEvidenceCapture) == []
    # ログは例外の型と制約の名前だけ。SQL に送った値（時刻・状態）と元の例外の文は出さない。
    (record,) = [r for r in caplog.records if "evidence capture" in r.getMessage()]
    assert record.exc_info is None
    assert "ck_alert_evidence_captures_status" in record.getMessage()
    assert "IntegrityError" in record.getMessage()
    for value in ("bogus", "2026-03-22", "[parameters", "INSERT"):
        assert value not in caplog.text


async def test_target_failure_keeps_snapshot_and_history(no_smtp_settings) -> None:
    """材料の対象の計算で例外が出ても、材料を集めないだけで、スナップショットと通知の履歴は残す。"""
    await _seed_firing_rule(capture=True)
    with patch.object(outbox, "alert_evidence_target", side_effect=RuntimeError("boom")):
        summary = await AlertEvaluator(no_smtp_settings).evaluate_all()
    assert summary.firings == 1
    assert len(await _all(AlertHistory)) == 1
    (snapshot,) = await _all(IncidentTimelineManualSnapshot)
    assert snapshot.view_request_payload is None
    assert set(snapshot.build_request_payload) == LEGACY_BUILD_KEYS
    assert await _all(AlertEvidenceCapture) == []


async def test_view_request_failure_keeps_snapshot_as_before(no_smtp_settings) -> None:
    """表示の条件を作れないときも、今までと同じスナップショットを残し、材料の行は作らない。"""
    await _seed_firing_rule(capture=True)
    with patch.object(
        incident_timeline_snapshot, "IncidentTimelineViewRequest", side_effect=ValueError("bad view"),
    ):
        summary = await AlertEvaluator(no_smtp_settings).evaluate_all()
    assert summary.firings == 1
    assert len(await _all(AlertHistory)) == 1
    (snapshot,) = await _all(IncidentTimelineManualSnapshot)
    assert snapshot.view_request_payload is None
    assert set(snapshot.build_request_payload) == LEGACY_BUILD_KEYS
    assert await _all(AlertEvidenceCapture) == []


async def test_capture_failure_does_not_prevent_delivery(smtp_settings) -> None:
    await _seed_firing_rule(capture=True)
    await AlertEvaluator(smtp_settings).evaluate_all()
    with (
        patch.object(outbox, "add_alert_evidence_capture", side_effect=_broken_capture),
        patch.object(
            EmailChannel, "notify", new=AsyncMock(return_value=NotificationDeliveryOutcome("email", True)),
        ) as send,
    ):
        assert (await outbox.deliver_notifications(smtp_settings)).succeeded == 1
    assert send.await_count == 1
    (history,) = await _all(AlertHistory)
    assert history.success is True
    assert await _all(AlertNotificationOutbox) == []
    assert len(await _all(IncidentTimelineManualSnapshot)) == 1
    assert await _all(AlertEvidenceCapture) == []


# ---- 上限 -------------------------------------------------------------------------------------


async def _snapshot(session, *, result: bool = False) -> IncidentTimelineManualSnapshot:
    snapshot = IncidentTimelineManualSnapshot(
        from_time=T0, to_time=T0, timestamp_utc=T0, operator_note="auto", build_request_payload={},
        snapshot_kind="auto",
    )
    if result:
        snapshot.result_payload = {"items": []}
    session.add(snapshot)
    await session.flush()
    return snapshot


async def _seed_capture(
    session, *, status: str, created_at: datetime, rule_id: int = 1, key: str = "k",
    evidence: bool = False, result: bool = False,
) -> None:
    row = AlertEvidenceCapture(
        snapshot_id=(await _snapshot(session, result=result)).id, rule_id=rule_id, context_key=key,
        capture_status=status, fired_at=created_at, capture_due_at=created_at, deadline_at=created_at,
        capture_attempts=0, created_at=created_at, updated_at=created_at,
    )
    if evidence:
        row.evidence_payload = {"tasks": []}
    session.add(row)
    await session.flush()


async def _fire(session, settings, now: datetime, *, rule_id: int = 1, key: str = "k") -> AlertEvidenceCapture:
    row = await add_alert_evidence_capture(
        session, snapshot=await _snapshot(session), rule_id=rule_id, context_key=key, fired_at=now,
        alert_history_id=None, settings=settings, now=now,
    )
    await session.flush()
    return row


async def test_fourth_firing_for_the_same_rule_and_key_is_skipped() -> None:
    settings = get_settings()
    async with session_scope() as session:
        statuses = [(await _fire(session, settings, T0 + timedelta(minutes=i))).capture_status for i in range(4)]
        other = await _fire(session, settings, T0 + timedelta(minutes=5), key="other")
        last = (await session.scalars(
            select(AlertEvidenceCapture).order_by(AlertEvidenceCapture.created_at.desc()).where(
                AlertEvidenceCapture.context_key == "k",
            )
        )).first()
    assert statuses == ["pending", "pending", "pending", "skipped"]
    assert other.capture_status == "pending"
    assert last is not None and last.capture_error is not None and "3 件" in last.capture_error


async def test_skipped_and_empty_failed_rows_are_not_counted() -> None:
    settings = get_settings()
    async with session_scope() as session:
        for status in ("skipped", "skipped", "failed", "failed", "pending", "complete"):
            await _seed_capture(session, status=status, created_at=T0 - timedelta(hours=1))
        assert await count_alert_evidence_captures(session, since=T0 - timedelta(hours=24), rule_id=1, context_key="k") == 2
        assert (await _fire(session, settings, T0)).capture_status == "pending"


@pytest.mark.parametrize("material", ["evidence", "result"])
async def test_failed_rows_with_material_are_counted(material: str) -> None:
    settings = get_settings()
    async with session_scope() as session:
        await _seed_capture(session, status="partial", created_at=T0 - timedelta(hours=2))
        await _seed_capture(session, status="complete", created_at=T0 - timedelta(hours=2))
        await _seed_capture(
            session, status="failed", created_at=T0 - timedelta(hours=1),
            evidence=material == "evidence", result=material == "result",
        )
        assert (await _fire(session, settings, T0)).capture_status == "skipped"


async def test_window_reopens_after_24_hours() -> None:
    settings = get_settings()
    async with session_scope() as session:
        for _ in range(3):
            await _seed_capture(session, status="complete", created_at=T0 - timedelta(hours=24, seconds=1))
        assert (await _fire(session, settings, T0)).capture_status == "pending"
        for _ in range(2):
            await _seed_capture(session, status="complete", created_at=T0 - timedelta(hours=23))
        assert (await _fire(session, settings, T0 + timedelta(seconds=1))).capture_status == "skipped"


async def test_overall_limit_uses_the_same_counting() -> None:
    settings = get_settings().model_copy(update={"alert_evidence_max_per_day": 3})
    async with session_scope() as session:
        await _seed_capture(session, status="pending", created_at=T0 - timedelta(hours=1), rule_id=1, key="a")
        await _seed_capture(session, status="failed", created_at=T0 - timedelta(hours=1), rule_id=2, key="b",
                            evidence=True)
        await _seed_capture(session, status="skipped", created_at=T0 - timedelta(hours=1), rule_id=3, key="c")
        await _seed_capture(session, status="failed", created_at=T0 - timedelta(hours=1), rule_id=4, key="d")
        assert (await _fire(session, settings, T0, rule_id=5, key="e")).capture_status == "pending"
        skipped = await _fire(session, settings, T0, rule_id=6, key="f")
    assert skipped.capture_status == "skipped"
    assert skipped.capture_error is not None and "全体" in skipped.capture_error


# ---- 保持期間 ---------------------------------------------------------------------------------


async def _capture_with_history(*, created_at: datetime) -> tuple[uuid.UUID, int]:
    async with session_scope() as session:
        rule = AlertRule(name=f"r-{uuid.uuid4().hex[:6]}", rule_type="event_score", config={})
        session.add(rule)
        await session.flush()
        history = AlertHistory(
            rule_id=rule.id, state="firing", context_key="k", notified_at=created_at, occurred_at=created_at,
            channel="none", delivery_status="skipped",
        )
        session.add(history)
        snapshot = await _snapshot(session)
        snapshot.created_at = created_at
        await session.flush()
        row = AlertEvidenceCapture(
            snapshot_id=snapshot.id, alert_history_id=history.id, rule_id=rule.id, context_key="k",
            capture_status="complete", fired_at=created_at, capture_due_at=created_at, deadline_at=created_at,
            capture_attempts=0, evidence_payload={"tasks": []}, created_at=created_at, updated_at=created_at,
        )
        session.add(row)
        await session.flush()
        return snapshot.id, history.id


async def test_deleting_the_alert_history_keeps_the_capture_and_its_incident_link() -> None:
    snapshot_id, history_id = await _capture_with_history(created_at=T0)
    async with session_scope() as session:
        incident = Incident(
            title="i", status="open", summary="", created_by="t", updated_by="t", created_at=T0, updated_at=T0,
        )
        session.add(incident)
        await session.flush()
        session.add(IncidentSnapshot(incident_id=incident.id, snapshot_id=snapshot_id, added_by="t", added_at=T0))
    async with session_scope() as session:
        await session.execute(delete(AlertHistory).where(AlertHistory.id == history_id))
    (capture,) = await _all(AlertEvidenceCapture)
    assert (capture.snapshot_id, capture.alert_history_id) == (snapshot_id, None)
    assert len(await _all(IncidentSnapshot)) == 1


async def test_deleting_the_snapshot_deletes_the_capture() -> None:
    snapshot_id, _ = await _capture_with_history(created_at=T0)
    async with session_scope() as session:
        await session.execute(delete(IncidentTimelineManualSnapshot).where(
            IncidentTimelineManualSnapshot.id == snapshot_id,
        ))
    assert await _all(AlertEvidenceCapture) == []


async def test_result_retention_clears_unlinked_old_evidence_only() -> None:
    settings = get_settings().model_copy(update={"incident_timeline_snapshot_result_retention_days": 30})
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=31)
    old_unlinked, _ = await _capture_with_history(created_at=old)
    old_linked, _ = await _capture_with_history(created_at=old)
    recent, _ = await _capture_with_history(created_at=now - timedelta(days=1))
    async with session_scope() as session:
        incident = Incident(
            title="i", status="open", summary="", created_by="t", updated_by="t", created_at=now, updated_at=now,
        )
        session.add(incident)
        await session.flush()
        session.add(IncidentSnapshot(incident_id=incident.id, snapshot_id=old_linked, added_by="t", added_at=now))
    async with session_scope() as session:
        await purge_old_incident_timeline_snapshot_results(session, settings=settings)
    async with session_scope() as session:
        rows = {
            row.snapshot_id: row for row in (await session.scalars(select(AlertEvidenceCapture))).all()
        }
        raw = await session.scalar(text(
            "SELECT count(*) FROM alert_evidence_captures WHERE evidence_payload IS NULL"
        ))
    assert rows[old_unlinked].evidence_payload is None
    assert rows[old_unlinked].capture_status == "complete"
    assert rows[old_linked].evidence_payload == {"tasks": []}
    assert rows[recent].evidence_payload == {"tasks": []}
    assert raw == 1


async def test_result_retention_off_keeps_evidence() -> None:
    """保存結果の保持期間が 0（既定）なら、材料も消さない。"""
    await _capture_with_history(created_at=datetime.now(timezone.utc) - timedelta(days=400))
    async with session_scope() as session:
        assert await purge_old_incident_timeline_snapshot_results(session, settings=get_settings()) == 0
    (row,) = await _all(AlertEvidenceCapture)
    assert row.evidence_payload == {"tasks": []}


async def test_snapshot_retention_job_keeps_linked_and_recent_evidence() -> None:
    """スナップショットの保持期間のジョブで、古くて紐付いていない材料の行だけが一緒に消える（CASCADE）。"""
    settings = get_settings().model_copy(update={"incident_timeline_snapshot_retention_days": 90})
    now = datetime.now(timezone.utc)
    old_unlinked, _ = await _capture_with_history(created_at=now - timedelta(days=91))
    old_linked, _ = await _capture_with_history(created_at=now - timedelta(days=91))
    recent, _ = await _capture_with_history(created_at=now - timedelta(days=1))
    async with session_scope() as session:
        incident = Incident(
            title="i", status="open", summary="", created_by="t", updated_by="t", created_at=now, updated_at=now,
        )
        session.add(incident)
        await session.flush()
        session.add(IncidentSnapshot(incident_id=incident.id, snapshot_id=old_linked, added_by="t", added_at=now))
    async with session_scope() as session:
        assert await purge_old_incident_timeline_snapshots(session, settings=settings) == 1
    assert sorted(str(row.snapshot_id) for row in await _all(AlertEvidenceCapture)) == sorted(
        [str(old_linked), str(recent)],
    )
    assert old_unlinked not in {row.id for row in await _all(IncidentTimelineManualSnapshot)}


# 既定の取り込みの間隔（イベント 120 秒・指標 300 秒）では、2 段目の余裕は 360 秒（6 分）。
@pytest.mark.parametrize(("after", "deadline"), [(360, 6), (61, 1), (354, 6), (55, 1)])
def test_evidence_window_rejects_after_not_shorter_than_deadline(after: int, deadline: int) -> None:
    with pytest.raises(ValueError, match="ALERT_EVIDENCE_AFTER_MINUTES"):
        Settings(alert_evidence_after_minutes=after, alert_evidence_deadline_hours=deadline)


@pytest.mark.parametrize(("after", "deadline"), [(353, 6), (30, 1), (53, 1)])
def test_evidence_window_accepts_after_shorter_than_deadline(after: int, deadline: int) -> None:
    settings = Settings(alert_evidence_after_minutes=after, alert_evidence_deadline_hours=deadline)
    assert (settings.alert_evidence_after_minutes, settings.alert_evidence_deadline_hours) == (after, deadline)


@pytest.mark.parametrize(("value", "accepted"), [(-1, False), (0, True), (1, True), (1000, True), (1001, False)])
def test_overall_limit_accepts_zero_to_stop_everything(value: int, accepted: bool) -> None:
    """``ALERT_EVIDENCE_MAX_PER_DAY`` は 0〜1000。0 はすべてを止める（行を作らない）。"""
    if accepted:
        assert Settings(alert_evidence_max_per_day=value).alert_evidence_max_per_day == value
    else:
        with pytest.raises(ValueError, match="alert_evidence_max_per_day"):
            Settings(alert_evidence_max_per_day=value)


def test_evidence_window_counts_the_ingestion_margin() -> None:
    """2 段目の余裕は、イベントと指標の取り込みの間隔の大きいほう + 60 秒。期限の検証にも入る。"""
    with pytest.raises(ValueError, match="ALERT_EVIDENCE_AFTER_MINUTES"):
        Settings(alert_evidence_after_minutes=30, alert_evidence_deadline_hours=1, event_poll_interval_seconds=1741)
    settings = Settings(
        alert_evidence_after_minutes=30, alert_evidence_deadline_hours=1, event_poll_interval_seconds=1739,
    )
    assert settings.alert_evidence_second_stage_margin_seconds == 1799
