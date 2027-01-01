"""発火時の材料（Issue #577）を調査資料の出力に入れる（PR E2）。

自動のスナップショットの材料を、タイムラインの出力（報告書・``evidence.json``）とインシデントの出力
（報告書・``evidence/<ID>.json``）に入れる。報告書は「何も無かった」と読ませない文を、状態と節ごとに書く。

行は実データの形で作る: ``requested_from`` は 2 段目を終えたとき（``complete``）だけ書かれ、2 段目の前の
スナップショットの期間は 1 段目の期間（発火の 2 時間前から発火の時刻まで）。
"""

from __future__ import annotations

import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertRule,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.jobs import scheduler
from vcenter_event_assistant.services import alert_evidence, alert_evidence_report, incident_export
from vcenter_event_assistant.services.alert_evidence_report import EvidenceSource, evidence_lines, trigger_lines
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import NotificationDeliveryOutcome
from vcenter_event_assistant.services.alerting.notification.email_channel import EmailChannel
from vcenter_event_assistant.settings import get_settings

UTC = ZoneInfo("UTC")
FIRED = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
# 2 段目を終えた行の期間（求めた期間）。
FROM = FIRED - timedelta(hours=1)
TO = FIRED + timedelta(minutes=15)
# 2 段目の前の行の期間（1 段目の期間。自動のスナップショットを作ったときの期間）。
STAGE1_FROM = FIRED - timedelta(hours=2)
STAGE1_TO = FIRED
CAPTURED = FIRED + timedelta(minutes=2, seconds=5)
NOT_NOTHING = "何も無かったという意味ではありません"
STAGE1_PERIOD = (
    "- 1 段目の材料の期間: 2026/11/01 04:00:00 +00:00 ～ 2026/11/01 06:00:00 +00:00（状態の変化とマウントの状態は、"
    "材料を集めた時刻まで。実行中のタスクと今の状態は、集めた時点の値）"
)
NOT_YET = "- タイムラインの期間: タイムライン（2 段目）はまだ集めていません。"
NOT_COLLECTED = "- タイムラインの期間: タイムラインは集めていません。"
ROW_LIMIT = "- タイムラインの期間: 行数の上限のため、期間を狭めても集められませんでした（タイムラインはありません）。"


def _source(**fields: Any) -> EvidenceSource:
    """実データの形の行。``complete`` 以外は ``requested_from`` が無く、期間は 1 段目の期間。"""
    complete = fields.get("capture_status", "complete") == "complete"
    values: dict[str, Any] = {
        "snapshot_id": uuid.UUID(int=1), "capture_status": "complete", "capture_error": None, "fired_at": FIRED,
        "deadline_at": FIRED + timedelta(hours=6), "evidence_payload": _payload(),
        "requested_from": FROM if complete else None,
        "from_time": FROM if complete else STAGE1_FROM, "to_time": TO if complete else STAGE1_TO,
        "has_result": complete,
    }
    values.update(fields)
    return EvidenceSource(**values)


def _recording(status: str = "ok") -> dict[str, Any]:
    return {
        "status": status, "first_success_at": None, "last_started_at": None, "last_success_at": None,
        "last_failure_at": None, "last_error": None, "last_warning": None, "last_warning_at": None,
    }


def _payload(**sections: Any) -> dict[str, Any]:
    """全部の節を集めた材料。``sections`` で節を差し替える。"""
    payload: dict[str, Any] = {
        "schema_version": 1, "fired_at": FIRED.isoformat(), "captured_at": CAPTURED.isoformat(), "late": None,
        "running_tasks": {"status": "collected", "as_of": CAPTURED.isoformat(), "data": {
            "vcenter": {"status": "ready", "truncated": False, "dropped_count": 0}, "items": [{}, {}]}},
        "entity_states": {"status": "collected", "as_of": CAPTURED.isoformat(), "data": {
            **_recording(), "items": [{}, {}, {}]}},
        "state_changes": {"status": "collected", "data": {
            **_recording(), "items": [{}], "total": 1, "next_cursor": None, "order": "newest_first",
            "truncated": False}},
        "storage": {"status": "collected", "data": {"mounts": {
            **_recording(), "mounts": [{}], "mounts_total": 1, "changes": [], "changes_total": 0}}},
        "impact": {"status": "collected", "data": {"status": "ok", "groups": [{"total": 4}, {"total": 1}]}},
        "top_vms": {"status": "collected", "data": {
            "is_host": True, "host_peaks": [{}, {}], "metrics": [{"vms": [{}, {}]}]}},
        "alarm_intervals": {"status": "collected", "data": {
            "items": [{}], "total": 1, "truncated": False, "observations": [{"status": "ready"}]}},
        "detection_records": {"status": "collected", "data": {
            "recording": {"recording": True, "recorded_since": STAGE1_FROM.isoformat(), "reason": None},
            "note": alert_evidence.RECORD_LAG_NOTE, "total": 2, "truncated": False, "records": [{}, {}]}},
        "omitted": [],
    }
    payload.update(sections)
    return payload


def _lines(source: EvidenceSource, **kwargs: Any) -> list[str]:
    return evidence_lines(source, UTC, **kwargs)


def _text(source: EvidenceSource) -> str:
    return "\n".join(_lines(source))


# ---- 書式 ---------------------------------------------------------------------------------------


def test_section_labels_cover_every_section_of_the_capture():
    """出力の節の名前は、材料を集める側の節（``alert_evidence.SECTIONS``）と同じ順で、同じものだけ。"""
    assert tuple(alert_evidence_report.SECTION_LABELS) == alert_evidence.SECTIONS


def test_copied_constants_match_the_collector():
    """書式は集める側を import しないので、形式の版と行数の上限の失敗の文を写している。"""
    assert alert_evidence_report.SCHEMA_VERSION == alert_evidence.SCHEMA_VERSION
    assert alert_evidence_report.ROW_LIMIT_FAILED == alert_evidence.ROW_LIMIT_FAILED


def test_complete_writes_both_times_and_counts_of_each_section():
    lines = _lines(_source())
    assert lines == [
        "- 材料の状態: 材料とタイムラインを集めました。",
        "- 発火の時刻: 2026/11/01 06:00:00 +00:00",
        "- 材料を集めた時刻: 2026/11/01 06:02:05 +00:00",
        "- タイムラインの期間: 2026/11/01 05:00:00 +00:00 ～ 2026/11/01 06:15:00 +00:00（求めた期間のとおり）",
        "- 実行中のタスク: 集めた時点（2026/11/01 06:02:05 +00:00）の値で 2 件。vCenter のタスクの観測: ` ready `",
        "- 対象の今の状態: 集めた時点（2026/11/01 06:02:05 +00:00）の値で 3 項目。状態の収集: ` ok `",
        "- 対象の状態の変化: 1 件（全 1 件、新しい順）",
        "- マウントの状態: マウント 1 件（全 1 件）、変化 0 件（全 0 件、新しい順）",
        "- 影響範囲: 関係のある対象 5 件（記録の状態: ` ok `）",
        "- 負荷の高い VM: 指標 1 個、VM 2 件。ホストの指標の観測: 2 個",
        "- アラームの区間: 1 件（全 1 件）",
        "- 検知の記録: 2 件（全 2 件）。記録を始めた 2026/11/01 04:00:00 +00:00 からの数です（それより前は数えていません）。"
        + alert_evidence.RECORD_LAG_NOTE,
    ]


def test_late_capture_writes_the_delay():
    lines = _lines(_source(evidence_payload=_payload(late={"delay_seconds": 905})))
    assert "- 材料を集めた時刻: 2026/11/01 06:02:05 +00:00（発火の 905 秒後。予定より遅れて集めました）" in lines


def test_narrowed_period_writes_requested_and_collected_periods():
    lines = _lines(_source(from_time=FIRED - timedelta(minutes=30)))
    assert "- タイムラインの求めた期間: 2026/11/01 05:00:00 +00:00 ～ 2026/11/01 06:15:00 +00:00" in lines
    assert (
        "- タイムラインの集めた期間: 2026/11/01 05:30:00 +00:00 ～ 2026/11/01 06:15:00 +00:00"
        "（行数の上限のため、始まりを狭めました。求めた期間の全部は見ていません）"
    ) in lines
    assert "求めた期間のとおり" not in "\n".join(lines)


def test_naive_requested_from_is_compared_as_utc():
    """SQLite から読んだ時刻（タイムゾーンなし）も UTC として比べる（狭めていないものを狭めたと書かない）。"""
    lines = _lines(_source(requested_from=FROM.replace(tzinfo=None)))
    assert "- タイムラインの期間: 2026/11/01 05:00:00 +00:00 ～ 2026/11/01 06:15:00 +00:00（求めた期間のとおり）" in lines


def test_complete_row_without_requested_from_does_not_claim_the_whole_period():
    """PR E1b より前に完了した行だけが「分かりません」になる。"""
    lines = _lines(_source(requested_from=None))
    assert (
        "- タイムラインの期間: 2026/11/01 05:00:00 +00:00 ～ 2026/11/01 06:15:00 +00:00"
        "（求めた期間の始まりが記録されていないため、狭めたかは分かりません）"
    ) in lines


@pytest.mark.parametrize(("status", "error", "payload", "expected"), [
    ("pending", None, None, [
        f"- 材料の状態: 集めています。この出力の時点で、材料はまだありません（{NOT_NOTHING}）。",
        "- 発火の時刻: 2026/11/01 06:00:00 +00:00", NOT_YET,
    ]),
    ("partial", None, _payload(), [
        "- 材料の状態: 1 段目の材料を集めました。タイムライン（2 段目）はまだ集めています。",
        "- 発火の時刻: 2026/11/01 06:00:00 +00:00", "- 材料を集めた時刻: 2026/11/01 06:02:05 +00:00",
        NOT_YET, STAGE1_PERIOD,
    ]),
    ("failed", alert_evidence.EXPIRED_PARTIAL, _payload(), [
        f"- 材料の状態: 集めきれませんでした（失敗）。理由: ` {alert_evidence.EXPIRED_PARTIAL} `。"
        "集めた部分の材料を、下の節に書きます。",
        "- 発火の時刻: 2026/11/01 06:00:00 +00:00", "- 材料を集めた時刻: 2026/11/01 06:02:05 +00:00",
        NOT_COLLECTED, STAGE1_PERIOD,
    ]),
    ("failed", alert_evidence.failure_text(alert_evidence.ROW_LIMIT_FAILED, True), _payload(), [
        "- 材料の状態: 集めきれませんでした（失敗）。理由: "
        f"` {alert_evidence.failure_text(alert_evidence.ROW_LIMIT_FAILED, True)} `。集めた部分の材料を、下の節に書きます。",
        "- 発火の時刻: 2026/11/01 06:00:00 +00:00", "- 材料を集めた時刻: 2026/11/01 06:02:05 +00:00",
        ROW_LIMIT, STAGE1_PERIOD,
    ]),
    ("failed", alert_evidence.EXPIRED_EMPTY, None, [
        f"- 材料の状態: 集めきれませんでした（失敗）。理由: ` {alert_evidence.EXPIRED_EMPTY} `。"
        f"この行に材料はありません（{NOT_NOTHING}）。",
        "- 発火の時刻: 2026/11/01 06:00:00 +00:00", NOT_COLLECTED,
    ]),
    ("skipped", "上限: 材料は全体で 24 時間に 50 件まで", None, [
        f"- 材料の状態: 集めていません。理由: ` 上限: 材料は全体で 24 時間に 50 件まで `（{NOT_NOTHING}）。",
        "- 発火の時刻: 2026/11/01 06:00:00 +00:00", NOT_COLLECTED,
    ]),
])
def test_rows_before_the_second_stage_do_not_read_as_a_collected_timeline(status, error, payload, expected):
    """2 段目を終えていない行（``requested_from`` が無い）は、狭めたかを言わず、タイムラインを集めたと読ませない。"""
    lines = _lines(_source(capture_status=status, capture_error=error, evidence_payload=payload))
    assert lines[:len(expected)] == expected
    text = "\n".join(lines)
    assert "狭めたかは分かりません" not in text
    assert "求めた期間" not in text
    if payload is None:
        assert len(lines) == len(expected)
        assert "1 段目の材料の期間" not in text
    else:
        assert "- 実行中のタスク: 集めた時点（2026/11/01 06:02:05 +00:00）の値で 2 件。vCenter のタスクの観測: ` ready `" in lines
    document = alert_evidence_report.evidence_document(_source(capture_status=status, evidence_payload=payload))
    assert (document["timeline_collected"], document["narrowed"], document["requested_from"]) == (False, None, None)


@pytest.mark.parametrize("status", ["pending", "partial"])
def test_retrying_row_writes_the_previous_failure(status):
    error = "集める処理が失敗しました（OperationalError）。"
    payload = _payload() if status == "partial" else None
    first = _lines(_source(capture_status=status, capture_error=error, evidence_payload=payload))[0]
    assert first.endswith(f"前の試みは失敗しました（理由: ` {error} `）。")
    assert "前の試み" not in _lines(_source(capture_status=status, evidence_payload=payload))[0]


@pytest.mark.parametrize(("payload", "has_result", "expected"), [
    (None, False, f"- 材料の状態: 材料とタイムラインを集めましたが、どちらも今は残っていません（{NOT_NOTHING}）。"),
    (None, True, "- 材料の状態: 材料とタイムラインを集めました。材料は今は残っていません。"),
    (_payload(), False, "- 材料の状態: 材料とタイムラインを集めました。タイムラインの結果は今は残っていません。"),
])
def test_complete_row_says_what_is_left(payload, has_result, expected):
    lines = _lines(_source(evidence_payload=payload, has_result=has_result))
    assert lines[0] == expected
    if payload is None:
        assert lines[-1] == f"- 材料は残っていません（{NOT_NOTHING}）。"


def test_unknown_schema_version_does_not_summarize_the_sections():
    payload = _payload(schema_version=2)
    lines = _lines(_source(evidence_payload=payload), document="evidence/x.json")
    assert lines[-1] == (
        "- この出力が知らない形式（schema_version ` 2 `）の材料です。節の要約は書きません。"
        f"全体は evidence/x.json を見てください（{NOT_NOTHING}）。"
    )
    assert "実行中のタスク" not in "\n".join(lines)
    assert _lines(_source(capture_status="failed", capture_error="x", evidence_payload=payload))[0] == (
        "- 材料の状態: 集めきれませんでした（失敗）。理由: ` x `。この出力が知らない形式の材料が残っています。"
    )


def test_too_large_marker_says_it_was_not_saved():
    lines = _lines(_source(capture_status="failed", evidence_payload=alert_evidence.too_large_marker()))
    assert lines[-1] == f"- 材料が大きさの上限（8 MiB）を超えたため、保存していません（{NOT_NOTHING}）。"
    assert "実行中のタスク" not in "\n".join(lines)


def test_section_states_are_written_with_their_reasons():
    payload = _payload(
        running_tasks=alert_evidence.not_collected(alert_evidence.NO_VCENTER),
        impact={"status": "failed", "reason": "集める処理が失敗しました（OperationalError）。", "transient": True},
        top_vms=alert_evidence.not_collected(alert_evidence.TOO_LARGE),
        omitted=["top_vms"],
    )
    payload.pop("alarm_intervals")
    lines = _lines(_source(evidence_payload=payload))
    assert f"- 実行中のタスク: 集めていません。理由: ` {alert_evidence.NO_VCENTER} `" in lines
    assert (
        "- 影響範囲: 集める処理が失敗しました。理由: ` 集める処理が失敗しました（OperationalError）。 `"
        "（一時的な DB の失敗のまま、ほかの節で進めました）"
    ) in lines
    assert "- 大きさの上限（8 MiB）のため外した節: 負荷の高い VM" in lines
    assert f"- アラームの区間: 記録がありません（{NOT_NOTHING}）。" in lines


def test_zero_rows_write_the_observation_state():
    payload = _payload(
        running_tasks={"status": "collected", "as_of": CAPTURED.isoformat(), "data": {
            "vcenter": {"status": "stale", "truncated": True, "dropped_count": 3}, "items": []}},
        entity_states={"status": "collected", "as_of": CAPTURED.isoformat(), "data": {
            **_recording("not_recorded"), "items": []}},
        state_changes={"status": "collected", "data": {
            **_recording(), "items": [{}] * 2, "total": 9, "next_cursor": "c", "order": "newest_first",
            "truncated": True}},
        impact={"status": "collected", "data": {"status": "stale", "groups": []}},
        top_vms={"status": "collected", "data": {"is_host": True, "host_peaks": [], "metrics": []}},
        alarm_intervals={"status": "collected", "data": {
            "items": [], "total": 0, "truncated": False, "observations": [{"status": "failed"}, {"status": "ready"}]}},
        detection_records={"status": "collected", "data": {
            "recording": {"recording": None, "reason": alert_evidence.NO_RECORDING_STATE},
            "note": alert_evidence.RECORD_LAG_NOTE, "total": 0, "truncated": False, "records": []}},
    )
    lines = _lines(_source(evidence_payload=payload))
    assert (
        "- 実行中のタスク: 集めた時点（2026/11/01 06:02:05 +00:00）の値で 0 件。vCenter のタスクの観測: ` stale `"
        "（観測が ready ではないため、0 件でもタスクが無かったとは限りません）。上限で切りました（ほかに 3 件）"
    ) in lines
    assert (
        "- 対象の今の状態: 集めた時点（2026/11/01 06:02:05 +00:00）の値で 0 項目。状態の収集: ` not_recorded `"
        "（ok ではないため、項目が無くても状態が無いとは限りません）"
    ) in lines
    assert "- 対象の状態の変化: 2 件（全 9 件、新しい順）。上限で切ったため、古い 7 件は入れていません" in lines
    assert (
        "- 影響範囲: 関係のある対象 0 件（記録の状態: ` stale `）。ok ではないため、0 件でも関係のある対象が無いとは限りません"
    ) in lines
    assert (
        "- 負荷の高い VM: 指標 0 個、VM 0 件。ホストの指標の観測: 0 個"
        "（期間に 0 より大きい VM の指標の値が無いため、0 件でも負荷の高い VM が無かったとは限りません）"
    ) in lines
    assert (
        "- アラームの区間: 0 件（全 0 件）。観測の状態: ` failed `（ready ではないため、0 件でも区間が無かったとは限りません）"
    ) in lines
    assert (
        f"- 検知の記録: 0 件（全 0 件）。記録の状態: ` {alert_evidence.NO_RECORDING_STATE} `。"
        "記録を始めた時刻が残っていないため、いつからの数かは分かりません。" + alert_evidence.RECORD_LAG_NOTE
    ) in lines


def test_trigger_lines_are_sanitized():
    trigger = {
        "trigger_type": "alert_rule", "rule_id": 7, "rule_name": "ルール`|\n![x](https://evil.example)",
        "context_key": "host-1", "state": "firing", "fired_at_utc": "2026-11-01T06:00:00Z",
        "details": "x" * 300,
    }
    lines = trigger_lines(trigger, UTC)
    assert lines == [
        "- ルール: `` ルール`｜ ![x](https://evil.example) ``（ID 7）",
        "- 対象の鍵: ` host-1 `",
        "- 状態: ` firing `",
        "- 発火の時刻: 2026/11/01 06:00:00 +00:00",
        "- 詳細: ` " + "x" * 200 + "… `",
    ]
    assert trigger_lines(None, UTC) == ["記録がありません。"]


# ---- タイムラインの出力 ---------------------------------------------------------------------------

MANUAL = "/api/incident-timeline/snapshots/manual"
RULE_NAME = "CPU の高い状態"


def _result() -> dict[str, Any]:
    return {
        "from_utc": FROM.isoformat(), "to_utc": TO.isoformat(), "anchor_utc": FIRED.isoformat(), "bucket_seconds": 60,
        "overview": [], "items": [], "truncated": False, "total_items": 0, "highlights": {},
    }


async def _auto_snapshot(
    *, status: str = "complete", result: bool | None = None, payload: dict[str, Any] | None = None,
    error: str | None = None, from_time: datetime | None = None, fired: datetime = FIRED, capture: bool = True,
) -> uuid.UUID:
    """実データの形の自動のスナップショット。``complete`` だけが結果と ``requested_from`` を持ち、期間は 2 段目の期間。"""
    complete = status == "complete"
    sid = uuid.uuid4()
    async with session_scope() as session:
        session.add(IncidentTimelineManualSnapshot(
            id=sid, from_time=from_time or (FROM if complete else STAGE1_FROM), to_time=TO if complete else STAGE1_TO,
            timestamp_utc=fired, created_at=fired,
            operator_note=f"自動スナップショット: {RULE_NAME} (host-1)", snapshot_kind="auto",
            trigger_id=f"alert_rule:1:{sid}", build_request_payload={},
            # 結果の無い行は列を渡さない（本体と同じく SQL の NULL。None を渡すと JSON の null が入る）。
            **({"result_payload": _result()} if (complete if result is None else result) else {}),
            trigger_evidence={
                "trigger_type": "alert_rule", "rule_id": 1, "rule_name": RULE_NAME, "context_key": "host-1",
                "state": "firing", "fired_at_utc": fired.isoformat(), "details": "CPU 95%",
            },
        ))
        await session.flush()
        if capture:
            session.add(AlertEvidenceCapture(
                snapshot_id=sid, rule_id=1, context_key="host-1", capture_status=status, fired_at=fired,
                capture_due_at=fired + timedelta(minutes=2), deadline_at=fired + timedelta(hours=6),
                capture_attempts=0, capture_error=error, evidence_payload=payload,
                requested_from=FROM if complete else None, created_at=fired, updated_at=fired,
            ))
    return sid


def _files(content: bytes) -> dict[str, bytes]:
    with ZipFile(io.BytesIO(content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _section(report: str, name: str) -> str:
    return report.split(f"## {name}\n", 1)[1].split("\n## ", 1)[0]


def _evidence_part(report: str, sid: uuid.UUID) -> list[str]:
    return report.split(f"### 発火時の材料（` {sid} `）\n", 1)[1].split("\n### ", 1)[0].split("\n## ", 1)[0].splitlines()


async def test_auto_snapshot_with_result_is_exported_with_its_evidence(viewer_client):
    payload = _payload()
    sid = await _auto_snapshot(payload=payload, from_time=FIRED - timedelta(minutes=30))
    url = f"{MANUAL}/{sid}/export"
    report = (await viewer_client.get(url, params={"format": "md"})).text
    headings = [line for line in report.splitlines() if line.startswith("## ")]
    assert headings[:4] == ["## 条件", "## アラートの根拠", "## 発火時の材料", "## メモ"]
    assert f"- ルール: ` {RULE_NAME} `（ID 1）" in _section(report, "アラートの根拠").splitlines()
    evidence = _section(report, "発火時の材料").splitlines()
    assert "- 材料の状態: 材料とタイムラインを集めました。" in evidence
    assert (
        "- タイムラインの集めた期間: 2026/11/01 05:30:00 +00:00 ～ 2026/11/01 06:15:00 +00:00"
        "（行数の上限のため、始まりを狭めました。求めた期間の全部は見ていません）"
    ) in evidence
    assert "- 材料の全体は、ZIP の出力の evidence.json に入れます（報告書には件数と時刻だけを書きます）。" in evidence

    files = _files((await viewer_client.get(url, params={"format": "zip"})).content)
    assert list(files) == ["report.md", "items.csv", "overview.csv", "result.json", "conditions.json", "evidence.json"]
    document = json.loads(files["evidence.json"])
    assert document["evidence"] == payload
    assert (document["snapshot_id"], document["capture_status"], document["narrowed"]) == (str(sid), "complete", True)
    assert document["timeline_collected"] is True
    assert document["requested_from"] == "2026-11-01T05:00:00Z"
    assert document["from_time"] == "2026-11-01T05:30:00Z"


async def test_auto_snapshot_without_capture_row_writes_only_the_trigger(viewer_client):
    sid = await _auto_snapshot(capture=False)
    url = f"{MANUAL}/{sid}/export"
    report = (await viewer_client.get(url, params={"format": "md"})).text
    assert "## アラートの根拠" in report.splitlines()
    assert "## 発火時の材料" not in report
    assert "evidence.json" not in _files((await viewer_client.get(url, params={"format": "zip"})).content)


@pytest.mark.parametrize("status", ["pending", "partial", "failed"])
async def test_auto_snapshot_without_result_is_still_409(viewer_client, status):
    """材料だけの行は、タイムラインの出力には出せない（インシデントの出力で材料を出す）。"""
    sid = await _auto_snapshot(status=status, payload=_payload())
    response = await viewer_client.get(f"{MANUAL}/{sid}/export", params={"format": "md"})
    assert response.status_code == 409
    assert response.headers["x-vea-error-code"] == "snapshot_result_missing"


async def test_manual_snapshot_has_no_evidence_sections(viewer_client):
    sid = uuid.uuid4()
    async with session_scope() as session:
        session.add(IncidentTimelineManualSnapshot(
            id=sid, from_time=FROM, to_time=TO, timestamp_utc=FROM, created_at=TO, operator_note="手動",
            result_payload=_result(),
        ))
    report = (await viewer_client.get(f"{MANUAL}/{sid}/export", params={"format": "md"})).text
    assert "## アラートの根拠" not in report
    assert "## 発火時の材料" not in report


# ---- インシデントの出力 ---------------------------------------------------------------------------

INCIDENTS = "/api/incidents"


async def _incident(client, *snapshot_ids: uuid.UUID) -> str:
    response = await client.post(INCIDENTS, json={"title": "発火の調査"})
    assert response.status_code == 201, response.text
    incident_id = response.json()["incident"]["id"]
    async with session_scope() as session:
        for sid in snapshot_ids:
            session.add(IncidentSnapshot(
                incident_id=uuid.UUID(incident_id), snapshot_id=sid, added_by="u", added_at=FIRED,
            ))
            await session.flush()  # 紐付けの ID の順（報告書の並び）を、渡した順にする
    return incident_id


async def test_incident_export_writes_the_evidence_of_each_state(client, viewer_client):
    rows = {
        "pending": await _auto_snapshot(status="pending"),
        "partial": await _auto_snapshot(status="partial", payload=_payload()),
        "failed": await _auto_snapshot(status="failed", error=alert_evidence.EXPIRED_EMPTY),
        "skipped": await _auto_snapshot(status="skipped", error="上限: テスト"),
        "complete": await _auto_snapshot(payload=_payload()),
    }
    incident_id = await _incident(client, *rows.values())
    report = (await viewer_client.get(f"{INCIDENTS}/{incident_id}/export", params={"format": "md"})).text
    section = _section(report, "紐付けたスナップショット")
    parts = {status: _evidence_part(section, sid) for status, sid in rows.items()}
    for status, part in parts.items():
        assert f"- ルール: ` {RULE_NAME} `（ID 1）" in part, status
    assert f"- 材料の状態: 集めています。この出力の時点で、材料はまだありません（{NOT_NOTHING}）。" in parts["pending"]
    assert NOT_YET in parts["pending"]
    assert "- 材料の状態: 1 段目の材料を集めました。タイムライン（2 段目）はまだ集めています。" in parts["partial"]
    assert [NOT_YET, STAGE1_PERIOD] == [line for line in parts["partial"] if "期間" in line]
    assert NOT_COLLECTED in parts["failed"]
    assert NOT_COLLECTED in parts["skipped"]
    assert "- 材料の状態: 材料とタイムラインを集めました。" in parts["complete"]
    assert "- タイムラインは、このスナップショットの調査資料の出力で出せます。" in parts["complete"]
    for status in ("pending", "partial", "failed", "skipped"):
        assert "- タイムラインは、このスナップショットの調査資料の出力で出せます。" not in parts[status], status
        assert not [line for line in parts[status] if "狭めたか" in line or "求めた期間" in line], status

    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    names = sorted(name for name in files if name.startswith("evidence/"))
    assert names == sorted(f"evidence/{sid}.json" for sid in rows.values())
    assert json.loads(files[f"evidence/{rows['complete']}.json"])["evidence"] == _payload()
    summary = json.loads(files["incident.json"])["alert_evidence"]
    assert summary["limit_bytes"] == incident_export.EVIDENCE_LIMIT
    assert [entry["snapshot_id"] for entry in summary["snapshots"]] == [str(sid) for sid in rows.values()]
    assert all(entry["included"] for entry in summary["snapshots"])


async def test_incident_export_leaves_out_evidence_over_the_limit(client, viewer_client, monkeypatch):
    """合計の上限を超える分は、新しい発火から順に入れ、入れなかったものを紐付けた順で報告書と incident.json に書く。"""
    oldest = await _auto_snapshot(payload=_payload(), fired=FIRED - timedelta(minutes=20))
    newest = await _auto_snapshot(payload=_payload())
    older = await _auto_snapshot(payload=_payload(), fired=FIRED - timedelta(minutes=10))
    size = len(json.dumps(alert_evidence_report.evidence_document(_source(
        snapshot_id=newest, evidence_payload=_payload())), ensure_ascii=False).encode("utf-8"))
    monkeypatch.setattr(incident_export, "EVIDENCE_LIMIT", size + 100)
    incident_id = await _incident(client, older, newest, oldest)
    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    assert sorted(name for name in files if name.startswith("evidence/")) == [f"evidence/{newest}.json"]
    report = files["report.md"].decode()
    assert (
        f"材料のファイルは合計の上限（{size + 100} バイト）のため、次の 2 件を ZIP に入れていません: "
        f"` {older} `、` {oldest} `"
    ) in report.splitlines()
    # 入れなかったものも、報告書には節の要約を書く。
    assert "- 実行中のタスク: 集めた時点（2026/11/01 06:02:05 +00:00）の値で 2 件。vCenter のタスクの観測: ` ready `" in (
        _evidence_part(report, oldest)
    )
    entries = [(entry["snapshot_id"], entry["included"]) for entry in json.loads(
        files["incident.json"])["alert_evidence"]["snapshots"]]
    assert entries == [(str(older), False), (str(newest), True), (str(oldest), False)]


async def test_incident_export_reads_only_its_own_evidence(client, viewer_client):
    """ほかのインシデントに紐付けた材料の行を混ぜない。"""
    mine = await _auto_snapshot(payload=_payload())
    other = await _auto_snapshot(status="partial", payload=_payload())
    incident_id = await _incident(client, mine)
    await _incident(client, other)
    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    assert [name for name in files if name.startswith("evidence/")] == [f"evidence/{mine}.json"]
    summary = json.loads(files["incident.json"])["alert_evidence"]["snapshots"]
    assert [entry["snapshot_id"] for entry in summary] == [str(mine)]
    assert str(other) not in files["report.md"].decode()


async def test_incident_export_writes_the_trigger_of_auto_snapshots_without_capture_rows(client, viewer_client):
    """材料を保存しない設定のルールの発火（材料の行が無い）も、アラートの根拠を書く。"""
    sid = await _auto_snapshot(capture=False)
    incident_id = await _incident(client, sid)
    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    part = _evidence_part(files["report.md"].decode(), sid)
    assert f"- ルール: ` {RULE_NAME} `（ID 1）" in part
    assert "材料: このスナップショットには材料の行がありません（材料を保存する設定ではなかった発火など）。" in part
    assert not [name for name in files if name.startswith("evidence/")]
    assert "alert_evidence" not in json.loads(files["incident.json"])


async def test_incident_export_without_auto_snapshots_has_no_evidence(client, viewer_client):
    incident_id = await _incident(client)
    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    assert not [name for name in files if name.startswith("evidence/")]
    assert "alert_evidence" not in json.loads(files["incident.json"])
    assert "### 発火時の材料" not in files["report.md"].decode()


# ---- 本体の経路 -----------------------------------------------------------------------------------


async def test_real_flow_writes_each_stage(client, viewer_client):
    """発火 → 紐付け → 1 段目 → 2 段目を本体のコードで進め、各段のインシデントの出力を確かめる。"""
    settings = get_settings().model_copy(update={
        "smtp_host": "smtp.test", "alert_email_to": "ops@example.com",
        "scheduler_enabled": True, "running_tasks_enabled": True,
    })
    async with session_scope() as session:
        vc = VCenter(name="flow-vc", host="flow-vc", username="u", password="p")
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
    await AlertEvaluator(settings).evaluate_all()
    with patch.object(EmailChannel, "notify", new=AsyncMock(return_value=NotificationDeliveryOutcome("email", True))):
        await outbox.deliver_notifications(settings)

    async def capture() -> AlertEvidenceCapture:
        async with session_scope() as session:
            (row,) = (await session.scalars(select(AlertEvidenceCapture))).all()
            return row

    sid = (await capture()).snapshot_id
    response = await client.post(INCIDENTS, json={"title": "経路"})
    incident_id = response.json()["incident"]["id"]
    link = await client.post(f"{INCIDENTS}/{incident_id}/snapshots", json={"snapshot_ids": [str(sid)]})
    assert link.status_code < 300, link.text

    async def part() -> list[str]:
        report = (await viewer_client.get(f"{INCIDENTS}/{incident_id}/export", params={"format": "md"})).text
        return _evidence_part(report, sid)

    def periods(lines: list[str]) -> list[str]:
        return [line.split(":", 1)[0] for line in lines if "期間" in line.split(":", 1)[0]]

    pending = await part()
    assert pending[pending.index("材料:") + 2].startswith("- 材料の状態: 集めています。")
    assert NOT_YET in pending
    assert periods(pending) == ["- タイムラインの期間"]

    row = await capture()
    with patch.object(alert_evidence, "utcnow", return_value=as_utc(row.fired_at)):
        await scheduler.collect_alert_evidence(settings)
    assert (await capture()).capture_status == "partial"
    partial = await part()
    assert "- 材料の状態: 1 段目の材料を集めました。タイムライン（2 段目）はまだ集めています。" in partial
    assert NOT_YET in partial
    assert periods(partial) == ["- タイムラインの期間", "- 1 段目の材料の期間"]
    assert not [line for line in partial if "狭めたか" in line]

    row = await capture()
    later = as_utc(row.capture_due_at) + alert_evidence.second_stage_margin(settings)
    with patch.object(alert_evidence, "utcnow", return_value=later):
        await scheduler.collect_alert_evidence(settings)
    done = await capture()
    assert done.capture_status == "complete"
    assert done.requested_from is not None
    complete = await part()
    assert "- 材料の状態: 材料とタイムラインを集めました。" in complete
    assert [line for line in complete if line.startswith("- タイムラインの期間: ")][0].endswith("（求めた期間のとおり）")
    assert periods(complete) == ["- タイムラインの期間"]
    assert "- タイムラインは、このスナップショットの調査資料の出力で出せます。" in complete

    # 画面の API（PR F2a）: 通知履歴の発火の行が材料の行を指し、画面の行は報告書の行と同じ文。
    history = (await viewer_client.get("/api/alerts/history")).json()["items"]
    firing = [item for item in history if item["state"] == "firing"]
    assert [(item["evidence_snapshot_id"], item["evidence_status"], item["evidence_saved"])
            for item in firing] == [(str(sid), "complete", True)]
    view = (await viewer_client.get(f"/api/incident-timeline/snapshots/manual/{sid}/evidence")).json()
    start = complete.index(view["lines"][0])
    assert complete[start:start + len(view["lines"])] == view["lines"]
    assert view["running_tasks"]["status"] == "collected"
    assert (view["timeline_collected"], view["narrowed"], view["has_result"]) == (True, False, True)


# ---- 変異で見つけた抜けの確認 ---------------------------------------------------------------------


def test_only_complete_rows_are_compared_for_narrowing():
    """``requested_from`` は 2 段目を終えたときだけ書かれるが、ほかの状態の行に値があっても比べない（防御）。"""
    source = _source(capture_status="failed", evidence_payload=_payload(), requested_from=FROM)
    assert alert_evidence_report.narrowed(source) is None
    assert not [line for line in _lines(source) if "狭め" in line or "求めた期間" in line]


async def test_read_triggers_without_capture_leaves_out_rows_with_capture():
    with_capture = await _auto_snapshot(payload=_payload())
    without = await _auto_snapshot(capture=False)
    async with session_scope() as session:
        triggers = await alert_evidence_report.read_triggers_without_capture(session, [with_capture, without])
    assert list(triggers) == [without]
    assert triggers[without]["rule_name"] == RULE_NAME


async def test_incident_export_says_when_the_timeline_result_is_gone(client, viewer_client):
    """完了の行で結果が消えていれば、タイムラインを出せるとは書かない。"""
    sid = await _auto_snapshot(payload=_payload(), result=False)
    incident_id = await _incident(client, sid)
    report = (await viewer_client.get(f"{INCIDENTS}/{incident_id}/export", params={"format": "md"})).text
    part = _evidence_part(report, sid)
    assert "- 材料の状態: 材料とタイムラインを集めました。タイムラインの結果は今は残っていません。" in part
    assert "- タイムラインは、このスナップショットの調査資料の出力で出せます。" not in part


async def test_incident_export_points_unknown_schema_to_its_own_file(client, viewer_client):
    sid = await _auto_snapshot(payload=_payload(schema_version=2))
    incident_id = await _incident(client, sid)
    report = (await viewer_client.get(f"{INCIDENTS}/{incident_id}/export", params={"format": "md"})).text
    assert (
        "- この出力が知らない形式（schema_version ` 2 `）の材料です。節の要約は書きません。"
        f"全体は evidence/{sid}.json を見てください（{NOT_NOTHING}）。"
    ) in _evidence_part(report, sid)


async def test_other_incidents_evidence_does_not_use_up_the_limit(client, viewer_client, monkeypatch):
    """ほかのインシデントの新しい発火の材料が、このインシデントの上限を使わない。"""
    mine = await _auto_snapshot(payload=_payload(), fired=FIRED - timedelta(minutes=10))
    other = await _auto_snapshot(payload=_payload())
    size = len(json.dumps(alert_evidence_report.evidence_document(_source(
        snapshot_id=mine, evidence_payload=_payload())), ensure_ascii=False).encode("utf-8"))
    monkeypatch.setattr(incident_export, "EVIDENCE_LIMIT", size + 100)
    incident_id = await _incident(client, mine)
    await _incident(client, other)
    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    assert [name for name in files if name.startswith("evidence/")] == [f"evidence/{mine}.json"]
    assert [(entry["snapshot_id"], entry["included"]) for entry in json.loads(
        files["incident.json"])["alert_evidence"]["snapshots"]] == [(str(mine), True)]
