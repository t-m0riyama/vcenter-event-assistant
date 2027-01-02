"""発火時の材料を集めるジョブの 1 段目と期限（Issue #577 の PR E1a）。

材料を集めるルールは API がまだ断るので、行は DB に直接入れて作る。時刻は実行の ``now`` を渡して決める。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, OperationalError

from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertRule,
    EventPatternDetectionRecord,
    EventPatternRecordCursor,
    EventPatternStart,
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
    expire_overdue_captures,
    fit_evidence,
    has_material,
)
from vcenter_event_assistant.services.incident_timeline_snapshot import count_alert_evidence_captures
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
            snapshot_id=snapshot.id, rule_id=rule.id, rule_type=rule_type, context_key=context_key, capture_status=status,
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
    assert payload["schema_version"] == alert_evidence.SCHEMA_VERSION
    assert payload["captured_at"] == now.isoformat()
    assert payload["fired_at"] == (now - timedelta(minutes=1)).isoformat()
    assert payload["late"] is None
    assert payload["omitted"] == []
    tasks = payload["running_tasks"]
    assert tasks["status"] == "collected"
    assert [item["task_key"] for item in tasks["data"]["items"]] == ["task-1"]
    assert tasks["data"]["vcenter"]["status"] == "ready"
    # 今の値（実行中のタスク・今の状態）は、集めた時点の値であることを as_of で示す。
    assert tasks["as_of"] == now.isoformat()
    assert payload["entity_states"]["as_of"] == now.isoformat()
    assert "context" not in payload
    for name in ("entity_states", "state_changes", "impact", "alarm_intervals"):
        assert payload[name]["status"] == "collected", name
    assert payload["state_changes"]["data"]["order"] == "newest_first"
    assert payload["state_changes"]["data"]["truncated"] is False
    # 対象の種類が分からない（在庫に無い）ので、ストレージは集めない（専用の理由を書く）。
    assert payload["storage"] == {"status": "not_collected", "reason": alert_evidence.NO_ENTITY_TYPE}
    assert payload["top_vms"] == {"status": "not_collected", "reason": alert_evidence.NOT_HOST}
    assert payload["detection_records"] == {"status": "not_collected", "reason": alert_evidence.NOT_PATTERN}
    # 区間は 0 件でも観測の状態を持つ（「無かった」と読ませない）。
    assert payload["alarm_intervals"]["data"]["observations"][0]["vcenter_id"] == str(vcenter_id)


async def test_first_stage_without_vcenter_states_why_nothing_was_collected() -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, rule_type="event_score", context_key="vim.event.X", vcenter_id=None)
    await capture_alert_evidence(_settings(), now=now)
    payload = (await _row(capture_id)).evidence_payload
    for name in ("running_tasks", "impact", "top_vms", "alarm_intervals"):
        assert payload[name] == {"status": "not_collected", "reason": alert_evidence.NO_VCENTER}, name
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
            ("host-9", "naa.0", fired),  # 発火と同じ時刻に始まった記録は入れる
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
    assert section["data"]["total"] == 3
    assert [r["device_key"] for r in section["data"]["records"]] == ["naa.0", "naa.1", ""]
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
    # 3 回目（failed）の文は、材料の有無の文にそろえる（1 段目の行には材料が無い）。
    assert row.capture_error == (
        "失敗: 1 段目の収集に失敗しました（RuntimeError）。この行に材料はありません（何も無かったという意味ではありません）。"
    )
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


KEPT = {"captured_at": "x", "running_tasks": {"status": "collected", "data": {}}}


async def test_expiry_runs_before_collecting_and_keeps_partial_material() -> None:
    now = _now()
    overdue_pending, _ = await _capture(now=now, vcenter_id=None, deadline_hours=0)
    overdue_partial, _ = await _capture(
        now=now, vcenter_id=None, status="partial", deadline_hours=0, evidence=KEPT,
    )
    on_time, _ = await _capture(now=now, vcenter_id=None)
    summary = await capture_alert_evidence(_settings(), now=now)
    assert (summary.expired, summary.first_stage) == (2, 1)
    first = await _row(overdue_pending)
    assert (first.capture_status, first.capture_error, first.evidence_payload) == ("failed", EXPIRED_EMPTY, None)
    second = await _row(overdue_partial)
    assert (second.capture_status, second.capture_error) == ("failed", EXPIRED_PARTIAL)
    assert second.evidence_payload == KEPT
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


# ---- レビューの指摘（PR E1a） ----------------------------------------------------------------------


def _statements(kind: str | None = None) -> tuple[list[str], object]:
    statements: list[str] = []

    def listen(conn, cursor, statement, parameters, context, executemany):
        verb = statement.split()[0].upper()
        if kind is None or verb == kind:
            statements.append(verb)

    return statements, listen


async def test_empty_run_only_reads() -> None:
    """期限切れも pending も無い回は読むだけ（0 行の UPDATE でも SQLite は書き込みのロックを取る）。"""
    statements, listen = _statements()
    event.listen(Engine, "before_cursor_execute", listen)
    try:
        summary = await capture_alert_evidence(_settings(), now=_now())
    finally:
        event.remove(Engine, "before_cursor_execute", listen)
    assert (summary.expired, summary.first_stage, summary.failed) == (0, 0, 0)
    assert statements and set(statements) == {"SELECT"}


async def test_expiry_writes_only_the_matching_rows() -> None:
    now = _now()
    overdue, _ = await _capture(now=now, vcenter_id=None, status="partial", deadline_hours=0, evidence=KEPT)
    statements, listen = _statements("UPDATE")
    event.listen(Engine, "before_cursor_execute", listen)
    try:
        assert (await capture_alert_evidence(_settings(), now=now)).expired == 1
    finally:
        event.remove(Engine, "before_cursor_execute", listen)
    assert len(statements) == 1
    assert (await _row(overdue)).capture_status == "failed"


async def test_deadline_equal_to_now_expires() -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None, deadline_hours=0)
    # deadline_at は fired_at（now の 1 分前）。ちょうど期限の時刻でも閉じる。
    await capture_alert_evidence(_settings(), now=now - timedelta(minutes=1))
    assert (await _row(capture_id)).capture_status == "failed"


async def test_expiry_without_collected_sections_drops_the_payload_and_is_not_counted() -> None:
    now = _now()
    empty = {"captured_at": "x", "running_tasks": {"status": "not_collected", "reason": "r"}}
    capture_id, _ = await _capture(now=now, vcenter_id=None, status="partial", deadline_hours=0, evidence=empty)
    await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error, row.evidence_payload) == ("failed", EXPIRED_EMPTY, None)
    assert "残しています" not in EXPIRED_EMPTY
    async with session_scope() as session:
        assert await count_alert_evidence_captures(session, since=now - timedelta(hours=1)) == 0


#: 節が読む関数（検知の記録は、このルールでは集めないので入れない）。
SECTION_SOURCES = (
    "running_task_observations", "get_entity_states", "get_entity_state_changes", "get_inventory_impact",
    "get_top_vms", "read_alarm_intervals",
)


def _fail_all_sections() -> ExitStack:
    stack = ExitStack()
    for name in SECTION_SOURCES:
        stack.enter_context(patch.object(alert_evidence, name, side_effect=RuntimeError("down")))
    return stack


async def test_all_sections_failed_counts_as_a_row_failure() -> None:
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-1")
    with _fail_all_sections():
        summary = await capture_alert_evidence(_settings(), now=now)
        assert (summary.first_stage, summary.failed) == (0, 1)
        row = await _row(capture_id)
        assert (row.capture_status, row.capture_attempts, row.evidence_payload) == ("pending", 1, None)
        assert row.capture_error == "1 段目の収集に失敗しました（AllSectionsFailed）。"
        for _ in range(2):
            await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.evidence_payload) == ("failed", 3, None)
    async with session_scope() as session:
        assert await count_alert_evidence_captures(session, since=now - timedelta(hours=1)) == 0


class _PgLockError(Exception):
    """asyncpg の例外の形（``sqlstate`` を持つ）。"""

    sqlstate = "55P03"


def _sqlite_locked() -> Exception:
    return OperationalError("SELECT secret-value", {"p": "secret-value"}, Exception("database is locked"))


def _pg_locked() -> Exception:
    return DBAPIError("SELECT secret-value", {"p": "secret-value"}, _PgLockError("lock timeout"))


TRANSIENT_FORMS = pytest.mark.parametrize("make", [_sqlite_locked, _pg_locked], ids=["sqlite", "postgres"])


def _fail_sections(make, names=SECTION_SOURCES) -> ExitStack:
    stack = ExitStack()
    for name in names:
        stack.enter_context(patch.object(alert_evidence, name, side_effect=make()))
    return stack


@TRANSIENT_FORMS
async def test_transient_sections_are_not_counted(make, caplog) -> None:
    """節の読み取りがロックに当たっただけなら、何回でも数えず ``pending`` のまま次の回に回す。"""
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-1")
    caplog.set_level(logging.WARNING)
    with _fail_sections(make):
        for later in (now, now + timedelta(minutes=31), now + timedelta(hours=1)):
            summary = await capture_alert_evidence(_settings(), now=later)
            assert summary.first_stage == 0
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.capture_error, row.evidence_payload) == (
        "pending", 0, None, None,
    )
    assert "secret" not in caplog.text


@TRANSIENT_FORMS
async def test_some_transient_sections_defer_before_capture_due_at(make) -> None:
    """一部の節だけがロックに当たっても、``capture_due_at`` の前はその回を保存せず、取り直す機会を残す。"""
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-1")
    with _fail_sections(make, ["get_inventory_impact"]):
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.evidence_payload) == ("pending", 0, None)
    await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert row.capture_status == "partial"
    assert row.evidence_payload["impact"]["status"] == "collected"


@TRANSIENT_FORMS
async def test_some_transient_sections_move_to_partial_after_capture_due_at(make) -> None:
    """``capture_due_at`` を過ぎてもロックが続くなら、集められた節だけで ``partial`` に進める（2 段目を止めない）。"""
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-1")
    with _fail_sections(make, ["get_inventory_impact"]):
        summary = await capture_alert_evidence(_settings(), now=now + timedelta(minutes=31))
    assert summary.first_stage == 1
    row = await _row(capture_id)
    # 同じ回で 2 段目も動きうる（E1b）ので、1 段目を越えたことだけを見る。
    assert row.capture_status in ("partial", "complete") and row.capture_attempts == 0
    impact = row.evidence_payload["impact"]
    assert impact["status"] == "failed" and impact["transient"] is True
    assert "secret" not in impact["reason"]
    assert row.evidence_payload["running_tasks"]["status"] == "collected"


@TRANSIENT_FORMS
@pytest.mark.parametrize("minutes", [0, 31])
async def test_transient_mixed_with_other_failures_is_not_counted(make, minutes) -> None:
    """集めた節が無く、ロックの節と一時的でない失敗の節が混ざるときも、ロックが解ければ取れるので数えない。"""
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-1")
    with _fail_all_sections(), _fail_sections(make, ["get_inventory_impact"]):
        await capture_alert_evidence(_settings(), now=now + timedelta(minutes=minutes))
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.evidence_payload) == ("pending", 0, None)


async def test_some_sections_failed_still_moves_to_partial() -> None:
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-1")
    with patch.object(alert_evidence, "get_inventory_impact", side_effect=RuntimeError("x")):
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert row.capture_status == "partial"
    assert row.evidence_payload["impact"]["status"] == "failed"


async def test_alarm_intervals_stay_within_the_vcenter_of_the_key() -> None:
    """障害パターンのデバイスの鍵（対象なし）でも、区間はその vCenter だけ。ほかの vCenter は入れない。"""
    now = _now()
    vcenter_id = await _vcenter()
    async with session_scope() as session:
        session.add(VCenter(name="other-vc", host="other-vc", username="u", password="p"))
    capture_id, _ = await _capture(
        now=now, rule_type="event_pattern", context_key=f"{vcenter_id}:@device/naa.1:pdl", vcenter_id=vcenter_id,
    )
    await capture_alert_evidence(_settings(), now=now)
    payload = (await _row(capture_id)).evidence_payload
    observations = payload["alarm_intervals"]["data"]["observations"]
    assert [o["vcenter_id"] for o in observations] == [str(vcenter_id)]
    assert payload["impact"] == {"status": "not_collected", "reason": alert_evidence.NO_ENTITY}
    assert payload["top_vms"] == {"status": "not_collected", "reason": alert_evidence.NO_ENTITY}


async def test_unknown_vcenter_collects_no_alarm_intervals() -> None:
    now = _now()
    await _vcenter()
    capture_id, _ = await _capture(now=now, rule_type="event_score", context_key="vim.event.X", vcenter_id=None)
    with patch.object(alert_evidence, "read_alarm_intervals", wraps=alert_evidence.read_alarm_intervals) as read:
        await capture_alert_evidence(_settings(), now=now)
    read.assert_not_called()
    payload = (await _row(capture_id)).evidence_payload
    assert payload["alarm_intervals"] == {"status": "not_collected", "reason": alert_evidence.NO_VCENTER}


async def test_deleted_vcenter_is_stated() -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=uuid.uuid4(), entity_moid="host-1")
    await capture_alert_evidence(_settings(), now=now)
    payload = (await _row(capture_id)).evidence_payload
    for name in ("running_tasks", "entity_states", "state_changes", "impact", "top_vms", "alarm_intervals"):
        assert payload[name] == {"status": "not_collected", "reason": alert_evidence.VCENTER_GONE}, name


async def test_impact_is_taken_at_the_fire_time_and_state_changes_up_to_now() -> None:
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(now=now, vcenter_id=vcenter_id, entity_moid="host-1")
    later = now + timedelta(minutes=10)
    with (
        patch.object(alert_evidence, "get_inventory_impact", wraps=alert_evidence.get_inventory_impact) as impact,
        patch.object(
            alert_evidence, "get_entity_state_changes", wraps=alert_evidence.get_entity_state_changes,
        ) as changes,
    ):
        await capture_alert_evidence(_settings(), now=later)
    assert impact.await_args.kwargs["at"] == now - timedelta(minutes=1)
    # スナップショットの to は now。集めたのは 10 分後なので、変化はそこまで読む。
    assert changes.await_args.kwargs["to_time"] == later
    assert (await _row(capture_id)).capture_status == "partial"


async def test_late_collection_is_marked_and_captured_at_is_per_row() -> None:
    now = _now()
    first, _ = await _capture(now=now, vcenter_id=None, created_offset=0)
    second, _ = await _capture(now=now, vcenter_id=None, created_offset=1)
    late = now + timedelta(minutes=40)  # capture_due_at（発火の 30 分後）を過ぎている
    # 3 つ目からは 2 段目の行の時刻（2 段目もこの実行で動く）。
    times = iter([late, late + timedelta(seconds=7), *[late + timedelta(seconds=9)] * 3])
    await capture_alert_evidence(_settings(), now=late, wallclock=lambda: next(times))
    a = (await _row(first)).evidence_payload
    b = (await _row(second)).evidence_payload
    assert a["captured_at"] == late.isoformat()
    assert b["captured_at"] == (late + timedelta(seconds=7)).isoformat()
    assert a["late"] == {"delay_seconds": 41 * 60}


async def test_row_closed_while_collecting_is_left_alone() -> None:
    """読んだあとに閉じられた行は上書きしない（保存の WHERE pending）。数にも入れない。"""
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)
    real = alert_evidence.collect_first_stage

    async def close_then_collect(*args, **kwargs):
        async with session_scope() as session:
            row = await session.get(AlertEvidenceCapture, capture_id)
            row.capture_status = "failed"
        return await real(*args, **kwargs)

    with patch.object(alert_evidence, "collect_first_stage", side_effect=close_then_collect):
        summary = await capture_alert_evidence(_settings(), now=now)
    assert (summary.first_stage, summary.failed) == (0, 0)
    row = await _row(capture_id)
    assert (row.capture_status, row.evidence_payload) == ("failed", None)


async def test_failure_count_leaves_a_closed_row_alone() -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)

    async def close_then_fail(*args, **kwargs):
        async with session_scope() as session:
            row = await session.get(AlertEvidenceCapture, capture_id)
            row.capture_status = "complete"
        raise RuntimeError("x")

    with patch.object(alert_evidence, "collect_first_stage", side_effect=close_then_fail):
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.capture_error) == ("complete", 0, None)


async def test_database_locked_is_not_counted() -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)
    locked = OperationalError("UPDATE", None, Exception("database is locked"))
    with patch.object(alert_evidence, "_save_first_stage", side_effect=locked):
        for _ in range(3):
            await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.capture_error) == ("pending", 0, None)


async def test_database_locked_from_the_real_update_is_not_counted(caplog) -> None:
    """本物の書き込みの経路（文の失敗を作り直す前）で、ロックを一時的な失敗と見分ける。値はログに出さない。"""
    from sqlalchemy.ext.asyncio import AsyncSession

    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)
    real = AsyncSession.execute

    async def execute(self, statement, *args, **kwargs):
        if getattr(statement, "is_update", False):
            raise OperationalError("UPDATE secret-value", {"p": "secret-value"}, Exception("database is locked"))
        return await real(self, statement, *args, **kwargs)

    caplog.set_level(logging.WARNING)
    with patch.object(AsyncSession, "execute", execute):
        for _ in range(3):
            assert (await capture_alert_evidence(_settings(), now=now)).failed == 1
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts, row.capture_error) == ("pending", 0, None)
    assert "error=TransientDatabaseError" in caplog.text
    assert "secret-value" not in caplog.text


async def test_other_database_errors_from_the_real_update_are_counted_without_values(caplog) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)
    real = AsyncSession.execute
    calls = {"n": 0}

    async def execute(self, statement, *args, **kwargs):
        if getattr(statement, "is_update", False) and calls["n"] == 0:
            calls["n"] += 1
            raise OperationalError("UPDATE secret-value", {"p": "secret-value"}, Exception("disk I/O error"))
        return await real(self, statement, *args, **kwargs)

    caplog.set_level(logging.WARNING)
    with patch.object(AsyncSession, "execute", execute):
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_attempts) == ("pending", 1)
    assert "secret-value" not in caplog.text and "secret-value" not in (row.capture_error or "")


async def test_logs_name_the_chained_exceptions(caplog) -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)

    def boom(*args, **kwargs):
        try:
            raise OSError("secret-value")
        except OSError as exc:
            raise RuntimeError("secret-value") from exc

    caplog.set_level(logging.WARNING)
    with patch.object(alert_evidence, "collect_first_stage", side_effect=boom):
        await capture_alert_evidence(_settings(), now=now)
    assert f"capture_id={capture_id}" in caplog.text
    assert "error=RuntimeError<-OSError" in caplog.text
    assert "secret-value" not in caplog.text


async def test_too_large_after_dropping_everything_is_not_saved() -> None:
    now = _now()
    capture_id, _ = await _capture(now=now, vcenter_id=None)
    with patch.object(alert_evidence, "EVIDENCE_MAX_BYTES", 10):
        await capture_alert_evidence(_settings(), now=now)
    row = await _row(capture_id)
    # 材料は保存せず、NULL ではなく小さな印を残す（保持期間の掃除で消した行と見分けるため）。
    # capture_error は failed・skipped の理由だけなので、ここには書かない。
    assert row.capture_status == "partial"
    assert row.evidence_payload == {
        "schema_version": 1, "too_large": True, "omitted": list(alert_evidence.SECTIONS),
    }
    assert row.capture_error is None
    assert not has_material(row.evidence_payload)
    # 期限切れでは「材料なし」の側の文になり、上限に数えない。
    async with session_scope() as session:
        await expire_overdue_captures(session, now=now + timedelta(hours=7))
    row = await _row(capture_id)
    assert (row.capture_status, row.capture_error, row.evidence_payload) == ("failed", EXPIRED_EMPTY, None)
    async with session_scope() as session:
        assert await count_alert_evidence_captures(session, since=now - timedelta(hours=1)) == 0


def test_fit_keeps_running_tasks_to_the_last() -> None:
    big = {"status": "collected", "data": "x" * 1000}
    payload = {"fired_at": "f", **{name: dict(big) for name in alert_evidence.SECTIONS}}
    fitted = fit_evidence(payload, 2500)
    assert fitted is not None
    assert fitted["omitted"] == list(alert_evidence.DROP_ORDER[:-1])
    assert fitted["running_tasks"] == big
    assert alert_evidence.DROP_ORDER[-2:] == ("alarm_intervals", "running_tasks")
    assert fit_evidence(payload, 500) is None


async def test_detection_records_carry_the_recording_start_of_that_pattern() -> None:
    """記録の始まりは、vCenter ではなくそのパターンのもの（後から足した・上限で省いたパターンは遅い）。"""
    now = _now()
    vcenter_id = await _vcenter()
    async with session_scope() as session:
        session.add(EventPatternRecordCursor(
            vcenter_id=vcenter_id, last_event_id=0, recorded_since=now - timedelta(days=3), updated_at=now,
        ))
        session.add(EventPatternStart(
            vcenter_id=vcenter_id, pattern_id="pdl", effective_from=now, started_at=now - timedelta(days=1),
        ))
    found = {}
    for pattern in ("pdl", "apd-timeout"):
        capture_id, _ = await _capture(
            now=now, rule_type="event_pattern", context_key=f"{vcenter_id}:host-9:{pattern}", vcenter_id=vcenter_id,
        )
        await capture_alert_evidence(_settings(), now=now)
        found[pattern] = (await _row(capture_id)).evidence_payload["detection_records"]["data"]["recording"]
    since = (now - timedelta(days=1)).isoformat()
    assert found["pdl"] == {"recording": True, "recorded_since": since, "reason": None}
    assert found["apd-timeout"] == {"recording": False, "recorded_since": None, "reason": "no_cursor"}


async def test_detection_records_without_recording_state_say_why() -> None:
    now = _now()
    vcenter_id = await _vcenter()
    capture_id, _ = await _capture(
        now=now, rule_type="event_pattern", context_key=f"{vcenter_id}:host-9:apd", vcenter_id=vcenter_id,
    )

    async def none(*args, **kwargs):
        return {}

    with patch.object(alert_evidence, "pattern_recording_states", side_effect=none):
        await capture_alert_evidence(_settings(), now=now)
    data = (await _row(capture_id)).evidence_payload["detection_records"]["data"]
    assert data["recording"] == {"recording": None, "reason": alert_evidence.NO_RECORDING_STATE}
    assert data["note"] == alert_evidence.RECORD_LAG_NOTE


def test_services_do_not_import_routes() -> None:
    services = Path(alert_evidence.__file__).parent
    for name in ("alert_evidence.py", "running_tasks.py"):
        assert "vcenter_event_assistant.api.routes" not in (services / name).read_text(encoding="utf-8"), name
