"""発火時の材料を集めるジョブの 1 段目と期限（Issue #577 の PR E1a）。

材料を集めるルールは API がまだ断るので、行は DB に直接入れて作る。時刻は実行の ``now`` を渡して決める。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import select

from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertRule,
    EventPatternDetectionRecord,
    InventoryObject,
    IncidentTimelineManualSnapshot,
    VCenter,
    VCenterTaskSnapshot,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import alert_evidence
from vcenter_event_assistant.services.alert_evidence import (
    EXPIRED_EMPTY,
    EXPIRED_PARTIAL,
    EvidenceSubject,
    RecordKeyPrefix,
    capture_alert_evidence,
    evidence_subject,
    fit_evidence,
)
from vcenter_event_assistant.settings import get_settings

VC = uuid.UUID("11111111-2222-3333-4444-555555555555")


def _settings():
    return get_settings().model_copy(update={"scheduler_enabled": True, "running_tasks_enabled": True})


def _now() -> datetime:
    # 実行中のタスクの観測の古さは今の時刻で決まるので、今の近くで動かす（日付には依存しない）。
    return datetime.now(timezone.utc).replace(microsecond=0)


async def _vcenter() -> uuid.UUID:
    async with session_scope() as session:
        vc = VCenter(name="evidence-vc", host="evidence-vc", username="u", password="p")
        session.add(vc)
        await session.flush()
        return vc.id


async def _capture(
    *, now: datetime, rule_type: str = "metric_threshold", context_key: str = "k", vcenter_id: uuid.UUID | None,
    entity_moid: str | None = None, status: str = "pending", created_offset: int = 0, deadline_hours: int = 6,
    attempts: int = 0, evidence: dict | None = None,
) -> tuple[uuid.UUID, int]:
    fired = now - timedelta(minutes=1)
    async with session_scope() as session:
        rule = AlertRule(name=f"r-{uuid.uuid4()}", rule_type=rule_type, config={"capture_evidence": True})
        session.add(rule)
        await session.flush()
        view: dict[str, object] = {
            "from": (fired - timedelta(hours=2)).isoformat(), "to": now.isoformat(), "anchor": fired.isoformat(),
        }
        if vcenter_id is not None:
            view["vcenter_id"] = str(vcenter_id)
        if entity_moid is not None:
            view["entity_moid"] = entity_moid
        snapshot = IncidentTimelineManualSnapshot(
            from_time=fired - timedelta(hours=2), to_time=now, timestamp_utc=fired, operator_note="auto",
            build_request_payload={}, snapshot_kind="auto", view_request_payload=view,
        )
        session.add(snapshot)
        await session.flush()
        row = AlertEvidenceCapture(
            snapshot_id=snapshot.id, rule_id=rule.id, context_key=context_key, capture_status=status,
            fired_at=fired, capture_due_at=fired + timedelta(minutes=30),
            deadline_at=fired + timedelta(hours=deadline_hours), capture_attempts=attempts,
            created_at=now + timedelta(seconds=created_offset), updated_at=now,
        )
        if evidence is not None:
            row.evidence_payload = evidence
        session.add(row)
        await session.flush()
        return row.id, rule.id


async def _row(capture_id: uuid.UUID) -> AlertEvidenceCapture:
    async with session_scope() as session:
        return (await session.scalars(select(AlertEvidenceCapture).where(AlertEvidenceCapture.id == capture_id))).one()


# ---- 対象 ---------------------------------------------------------------------------------------


def test_subject_metric_uses_the_timeline_target() -> None:
    assert evidence_subject(
        rule_type="metric_threshold", context_key="x", view_vcenter_id=VC, view_entity_moid="host-1",
    ) == EvidenceSubject(VC, "host-1", None)


@pytest.mark.parametrize(
    ("moid", "entity", "record"),
    [
        ("host-9", "host-9", RecordKeyPrefix(VC, "apd", "entity", "host-9")),
        ("@cluster/domain-c8", "domain-c8", RecordKeyPrefix(VC, "apd", "cluster", "domain-c8")),
        ("@device/naa.6000:1", None, RecordKeyPrefix(VC, "apd", "device", "naa.6000:1")),
        ("@unknown", None, None),
    ],
)
def test_subject_event_pattern_follows_the_key(moid: str, entity: str | None, record) -> None:
    """タイムラインは vCenter だけで絞るが（4.6）、状態と影響範囲は鍵の対象で集める。"""
    subject = evidence_subject(
        rule_type="event_pattern", context_key=f"{VC}:{moid}:apd", view_vcenter_id=VC, view_entity_moid=None,
    )
    assert subject == EvidenceSubject(VC, entity, record)


@pytest.mark.parametrize("rule_type", ["event_score", None])
def test_subject_other_rules_keep_only_the_vcenter(rule_type) -> None:
    assert evidence_subject(
        rule_type=rule_type, context_key="vim.event.HostConnectionLostEvent", view_vcenter_id=None,
        view_entity_moid=None,
    ) == EvidenceSubject(None, None, None)


# ---- 1 段目 -------------------------------------------------------------------------------------


async def test_first_stage_collects_sections_and_moves_to_partial() -> None:
    now = _now()
    vcenter_id = await _vcenter()
    async with session_scope() as session:
        session.add(VCenterTaskSnapshot(
            vcenter_id=vcenter_id, last_success_at=now - timedelta(seconds=30), items=[{
                "task_key": "task-1", "operation": "vim.VirtualMachine.powerOn", "state": "running",
                "entity_moid": "vm-1", "reason": "user",
            }], truncated=False, dropped_count=0,
        ))
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-1")

    summary = await capture_alert_evidence(_settings(), now=now)

    assert (summary.first_stage, summary.failed, summary.expired) == (1, 0, 0)
    row = await _row(capture_id)
    assert row.capture_status == "partial"
    payload = row.evidence_payload
    assert payload["captured_at"] == now.isoformat()
    assert payload["fired_at"] == (now - timedelta(minutes=1)).isoformat()
    assert payload["omitted"] == []
    tasks = payload["running_tasks"]
    assert tasks["status"] == "collected"
    assert [item["task_key"] for item in tasks["data"]["items"]] == ["task-1"]
    assert tasks["data"]["vcenter"]["status"] == "ready"
    for name in ("entity_states", "state_changes", "context"):
        assert payload[name]["status"] == "collected", name
    # 対象の種類が分からない（インベントリに無い）ので、ストレージは集めない（理由を書く）。
    assert payload["storage"] == {"status": "not_collected", "reason": alert_evidence.NOT_STORAGE}
    assert payload["detection_records"] == {"status": "not_collected", "reason": alert_evidence.NOT_PATTERN}
    # 区間は 0 件でも観測の状態を持つ（「無かった」と読ませない）。
    assert payload["context"]["data"]["alarm_intervals"]["observations"][0]["vcenter_id"] == str(vcenter_id)


async def test_first_stage_without_vcenter_states_why_nothing_was_collected() -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, rule_type="event_score", context_key="vim.event.X", vcenter_id=None)
    await capture_alert_evidence(_settings(), now=now)
    payload = (await _row(capture_id)).evidence_payload
    assert payload["running_tasks"] == {"status": "not_collected", "reason": alert_evidence.NO_VCENTER}
    for name in ("entity_states", "state_changes", "storage"):
        assert payload[name] == {"status": "not_collected", "reason": alert_evidence.NO_ENTITY}, name
    assert "何も無かったという意味ではありません" in alert_evidence.NO_VCENTER


async def test_first_stage_reads_detection_records_of_the_same_key() -> None:
    now = _now()
    vcenter_id = await _vcenter()
    fired = now - timedelta(minutes=1)
    async with session_scope() as session:
        for subject, device, first in (
            ("host-9", "", fired - timedelta(days=3)),
            ("host-9", "naa.1", fired - timedelta(days=1)),
            ("host-9", "", fired + timedelta(minutes=5)),  # 発火より後に始まった記録は入れない
            ("host-8", "", fired - timedelta(days=2)),  # 別の対象
        ):
            session.add(EventPatternDetectionRecord(
                vcenter_id=vcenter_id, pattern_id="apd", unit_kind="entity", subject_key=subject,
                device_key=device, first_utc=first, last_utc=first + timedelta(minutes=1), event_count=2, max_event_id=1, samples=[], created_at=now, updated_at=now,
            ))
    capture_id, _ = await _capture(
        now=now, rule_type="event_pattern", context_key=f"{vcenter_id}:host-9:apd", vcenter_id=vcenter_id,
    )
    await capture_alert_evidence(_settings(), now=now)
    section = (await _row(capture_id)).evidence_payload["detection_records"]
    assert section["status"] == "collected"
    assert section["data"]["total"] == 2
    assert [r["device_key"] for r in section["data"]["records"]] == ["naa.1", ""]
    assert section["data"]["recording"]["recording"] is False


@pytest.mark.parametrize("entity_type", ["HostSystem", "Datastore"])
async def test_storage_keeps_mounts_only(entity_type: str) -> None:
    """マウントの状態だけを残し、LUN とパス・NFS の接続先は読まない（材料は調査資料の出力に入るため）。"""
    now = _now()
    vcenter_id = await _vcenter()
    async with session_scope() as session:
        session.add(InventoryObject(
            vcenter_id=vcenter_id, moid="obj-1", entity_type=entity_type, name="obj", first_seen_at=now,
        ))
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="obj-1")
    with patch.object(alert_evidence, "get_storage_mounts", wraps=alert_evidence.get_storage_mounts) as mounts:
        await capture_alert_evidence(_settings(), now=now)
    storage = (await _row(capture_id)).evidence_payload["storage"]
    assert storage["status"] == "collected"
    assert set(storage["data"]) == {"mounts"}
    host = entity_type == "HostSystem"
    assert mounts.await_args.kwargs["host_moid"] == ("obj-1" if host else None)
    assert mounts.await_args.kwargs["datastore_moid"] == (None if host else "obj-1")
    assert not hasattr(alert_evidence, "get_storage_paths")


async def test_first_stage_takes_five_oldest_pending_rows() -> None:
    now = _now()
    ids = [(await _capture(now=now, vcenter_id=None, created_offset=-i))[0] for i in range(7)]
    others = [
        (await _capture(now=now, vcenter_id=None, status=status, created_offset=-100))[0]
        for status in ("partial", "complete", "skipped")
    ]
    summary = await capture_alert_evidence(_settings(), now=now)
    assert summary.first_stage == 5
    statuses = [(await _row(capture_id)).capture_status for capture_id in ids]
    assert statuses == ["pending", "pending", "partial", "partial", "partial", "partial", "partial"]
    assert [(await _row(capture_id)).capture_status for capture_id in others] == ["partial", "complete", "skipped"]


async def test_run_stops_when_the_time_budget_is_used() -> None:
    now = _now()
    ids = [(await _capture(now=now, vcenter_id=None, created_offset=i))[0] for i in range(3)]
    ticks = iter([0.0, 0.0, 31.0, 31.0, 31.0])
    summary = await capture_alert_evidence(_settings(), now=now, clock=lambda: next(ticks))
    assert summary.first_stage == 1
    assert [(await _row(capture_id)).capture_status for capture_id in ids] == ["partial", "pending", "pending"]


# ---- 失敗 ---------------------------------------------------------------------------------------


async def test_section_failure_stays_in_the_section(caplog) -> None:
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-secret-moid")
    caplog.set_level(logging.WARNING)
    with patch.object(alert_evidence, "get_entity_states", side_effect=RuntimeError("host-secret-moid")):
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert row.capture_status == "partial"
    assert row.evidence_payload["entity_states"] == {
        "status": "failed", "reason": "集める処理が失敗しました（RuntimeError）。",
    }
    assert row.evidence_payload["running_tasks"]["status"] == "collected"
    assert "host-secret-moid" not in caplog.text
    assert str(vcenter_id) not in caplog.text


async def test_row_failure_counts_attempts_and_fails_on_the_third(caplog) -> None:
    now = _now()
    capture_id, rule_id = await _capture(
        now=now, vcenter_id=VC, entity_moid="host-secret-moid", context_key=f"{VC}:host-secret-moid",
    )
    caplog.set_level(logging.WARNING)
    with patch.object(alert_evidence, "collect_first_stage", side_effect=RuntimeError(f"{VC}:host-secret-moid")):
        for expected in (1, 2):
            assert (await capture_alert_evidence(_settings(), now=now)).failed == 1
            row = await _row(capture_id)
            assert (row.capture_status, row.capture_attempts) == ("pending", expected)
            assert row.capture_error == "1 段目の収集に失敗しました（RuntimeError）。"
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.evidence_payload) == ("failed", 3, None)
    assert f"capture_id={capture_id} rule_id={rule_id} error=RuntimeError" in caplog.text
    assert "host-secret-moid" not in caplog.text
    assert str(VC) not in caplog.text


async def test_cancellation_is_not_counted() -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)
    with (
        patch.object(alert_evidence, "collect_first_stage", side_effect=asyncio.CancelledError()),
        pytest.raises(asyncio.CancelledError),
    ):
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.capture_error) == ("pending", 0, None)


async def test_save_failure_keeps_values_out_of_the_error(caplog) -> None:
    """書き込みの失敗（DB の文に値が入りうる）も、型の名前だけを残す。"""
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)
    caplog.set_level(logging.WARNING)
    with patch.object(alert_evidence, "fit_evidence", return_value={"bad": object()}):
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts) == ("pending", 1)
    assert row.capture_error is not None and row.capture_error.startswith("1 段目の収集に失敗しました（")
    assert "[parameters" not in caplog.text and "object at 0x" not in caplog.text


# ---- 期限 ---------------------------------------------------------------------------------------


async def test_expiry_runs_before_collecting_and_keeps_partial_material() -> None:
    now = _now()
    overdue_pending, _ = await _capture(now=now, vcenter_id=None, deadline_hours=0)
    overdue_partial, _ = await _capture(
        now=now, vcenter_id=None, status="partial", deadline_hours=0, evidence={"captured_at": "x"},
    )
    on_time, _ = await _capture(now=now, vcenter_id=None)
    summary = await capture_alert_evidence(_settings(), now=now)
    assert (summary.expired, summary.first_stage) == (2, 1)
    first = await _row(overdue_pending)
    assert (first.capture_status, first.capture_error, first.evidence_payload) == ("failed", EXPIRED_EMPTY, None)
    second = await _row(overdue_partial)
    assert (second.capture_status, second.capture_error) == ("failed", EXPIRED_PARTIAL)
    assert second.evidence_payload == {"captured_at": "x"}
    assert (await _row(on_time)).capture_status == "partial"
    assert "何も無かったという意味ではありません" in EXPIRED_EMPTY


async def test_rows_before_the_deadline_are_kept_even_if_late() -> None:
    """期限の前なら遅れても集める。``capture_due_at`` も過ぎていれば、同じ回で 2 段目まで進む（PR E1b）。"""
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None, deadline_hours=1)
    later = now + timedelta(minutes=58)
    summary = await capture_alert_evidence(_settings(), now=later)
    assert (summary.first_stage, summary.second_stage) == (1, "complete")
    row = await _row(capture_id)
    assert row.capture_status == "complete"
    assert row.evidence_payload["captured_at"] == later.isoformat()


# ---- 大きさ -------------------------------------------------------------------------------------


def test_fit_drops_state_sections_first_and_names_them() -> None:
    big = {"status": "collected", "data": "x" * 1000}
    payload = {
        "fired_at": "f", "captured_at": "c", "running_tasks": dict(big), "entity_states": dict(big),
        "state_changes": dict(big), "storage": dict(big), "context": dict(big),
        "detection_records": {"status": "not_collected", "reason": "r"},
    }
    fitted = fit_evidence(payload, 3000)
    assert fitted["omitted"] == ["state_changes", "storage", "entity_states"]
    assert fitted["state_changes"] == {"status": "not_collected", "reason": alert_evidence.TOO_LARGE}
    assert fitted["running_tasks"] == big
    assert alert_evidence.evidence_size(fitted) <= 3000
    assert fit_evidence(payload, 10**6)["omitted"] == []
