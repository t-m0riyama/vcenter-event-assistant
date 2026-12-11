"""発火時の材料（Issue #577）を調査資料の出力に入れる（PR E2）。

自動のスナップショットの材料を、タイムラインの出力（報告書・``evidence.json``）とインシデントの出力
（報告書・``evidence/<ID>.json``）に入れる。報告書は「何も無かった」と読ませない文を、状態と節ごとに書く。
"""

from __future__ import annotations

import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import pytest

from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import alert_evidence, alert_evidence_report, incident_export
from vcenter_event_assistant.services.alert_evidence_report import EvidenceSource, evidence_lines, trigger_lines

UTC = ZoneInfo("UTC")
FIRED = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
FROM = FIRED - timedelta(hours=1)
TO = FIRED + timedelta(minutes=15)
CAPTURED = FIRED + timedelta(minutes=2, seconds=5)
NOT_NOTHING = "何も無かったという意味ではありません"


def _source(**fields: Any) -> EvidenceSource:
    values: dict[str, Any] = {
        "snapshot_id": uuid.UUID(int=1), "capture_status": "complete", "capture_error": None, "fired_at": FIRED,
        "deadline_at": FIRED + timedelta(hours=24), "evidence_payload": _payload(), "requested_from": FROM,
        "from_time": FROM, "to_time": TO,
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
        "top_vms": {"status": "collected", "data": {"is_host": True, "metrics": [{"vms": [{}, {}]}]}},
        "alarm_intervals": {"status": "collected", "data": {
            "items": [{}], "total": 1, "truncated": False, "observations": [{"status": "ready"}]}},
        "detection_records": {"status": "collected", "data": {
            "recording": {"recording": True, "recorded_since": FROM.isoformat(), "reason": None},
            "note": alert_evidence.RECORD_LAG_NOTE, "total": 2, "truncated": False, "records": [{}, {}]}},
        "omitted": [],
    }
    payload.update(sections)
    return payload


def _text(source: EvidenceSource) -> str:
    return "\n".join(evidence_lines(source, UTC))


# ---- 書式 ---------------------------------------------------------------------------------------


def test_section_labels_cover_every_section_of_the_capture():
    """出力の節の名前は、材料を集める側の節（``alert_evidence.SECTIONS``）と同じ順で、同じものだけ。"""
    assert tuple(alert_evidence_report.SECTION_LABELS) == alert_evidence.SECTIONS


def test_complete_writes_both_times_and_counts_of_each_section():
    text = _text(_source())
    assert "- 材料の状態: 材料とタイムラインを集めました。" in text
    assert "- 発火の時刻: 2026/11/01 06:00:00 +00:00" in text
    assert "- 材料を集めた時刻: 2026/11/01 06:02:05 +00:00" in text
    assert "- 実行中のタスク: 集めた時点（2026/11/01 06:02:05 +00:00）の値で 2 件。vCenter のタスクの観測: ` ready `" in text
    assert "- 対象の今の状態: 集めた時点（2026/11/01 06:02:05 +00:00）の値で 3 項目" in text
    assert "- 対象の状態の変化: 1 件（全 1 件、新しい順）" in text
    assert "- マウントの状態: マウント 1 件（全 1 件）、変化 0 件（全 0 件、新しい順）" in text
    assert "- 影響範囲: 関係のある対象 5 件（記録の状態: ` ok `）" in text
    assert "- 負荷の高い VM: 指標 1 個、VM 2 件" in text
    assert "- アラームの区間: 1 件（全 1 件）" in text
    assert "- 検知の記録: 2 件（全 2 件）" in text
    assert alert_evidence.RECORD_LAG_NOTE in text
    assert "- 期間: 2026/11/01 05:00:00 +00:00 ～ 2026/11/01 06:15:00 +00:00（求めた期間のとおり）" in text
    assert "遅れ" not in text


def test_late_capture_writes_the_delay():
    text = _text(_source(evidence_payload=_payload(late={"delay_seconds": 905})))
    assert "- 材料を集めた時刻: 2026/11/01 06:02:05 +00:00（発火の 905 秒後。予定より遅れて集めました）" in text


def test_narrowed_period_writes_requested_and_collected_periods():
    narrowed = FIRED - timedelta(minutes=30)
    text = _text(_source(from_time=narrowed))
    assert "- 求めた期間: 2026/11/01 05:00:00 +00:00 ～ 2026/11/01 06:15:00 +00:00" in text
    assert (
        "- 集めた期間: 2026/11/01 05:30:00 +00:00 ～ 2026/11/01 06:15:00 +00:00"
        "（行数の上限のため、始まりを狭めました。求めた期間の全部は見ていません）"
    ) in text
    assert "求めた期間のとおり" not in text


def test_naive_requested_from_is_compared_as_utc():
    """SQLite から読んだ時刻（タイムゾーンなし）も UTC として比べる（狭めていないものを狭めたと書かない）。"""
    text = _text(_source(requested_from=FROM.replace(tzinfo=None)))
    assert "（求めた期間のとおり）" in text


def test_unknown_requested_from_does_not_claim_the_whole_period():
    text = _text(_source(requested_from=None))
    assert "求めた期間の始まりが記録されていないため、狭めたかは分かりません" in text
    assert "求めた期間のとおり" not in text


@pytest.mark.parametrize(("status", "error", "expected"), [
    ("pending", None, f"- 材料の状態: 集めています。この出力の時点で、材料はまだありません（{NOT_NOTHING}）。"),
    ("partial", None, "- 材料の状態: 1 段目の材料を集めました。タイムライン（2 段目）はまだ集めています。"),
    ("skipped", "上限: 材料は全体で 24 時間に 200 件まで",
     f"- 材料の状態: 集めていません。理由: ` 上限: 材料は全体で 24 時間に 200 件まで `（{NOT_NOTHING}）。"),
])
def test_each_status_has_its_own_sentence(status, error, expected):
    payload = _payload() if status == "partial" else None
    text = _text(_source(capture_status=status, capture_error=error, evidence_payload=payload))
    assert expected in text


def test_failed_with_material_keeps_the_sections():
    error = alert_evidence.failure_text(alert_evidence.ROW_LIMIT_FAILED, True)
    text = _text(_source(capture_status="failed", capture_error=error))
    assert "- 材料の状態: 集めきれませんでした（失敗）。理由: `" in text
    assert "集めた部分の材料を、下の節に書きます。" in text
    assert "- 実行中のタスク: 集めた時点" in text


def test_failed_without_material_is_not_read_as_nothing():
    """pending のまま紐付けた行が、後で材料の無い failed になったとき（期限切れ）。"""
    text = _text(_source(capture_status="failed", capture_error=alert_evidence.EXPIRED_EMPTY, evidence_payload=None))
    assert "- 材料の状態: 集めきれませんでした（失敗）。" in text
    assert f"この行に材料はありません（{NOT_NOTHING}）。" in text
    assert "下の節に書きます" not in text  # 理由の文（EXPIRED_EMPTY）にも同じ文があるので、逆側も見る
    assert "実行中のタスク" not in text


def test_payload_removed_by_retention_is_not_read_as_nothing():
    text = _text(_source(evidence_payload=None))
    assert f"材料は残っていません（保持期間を過ぎて消したか、集められなかったため。{NOT_NOTHING}）。" in text


def test_too_large_marker_says_it_was_not_saved():
    text = _text(_source(capture_status="failed", evidence_payload=alert_evidence.too_large_marker()))
    assert f"材料が大きさの上限（8 MiB）を超えたため、保存していません（{NOT_NOTHING}）。" in text
    assert "実行中のタスク" not in text


def test_section_states_are_written_with_their_reasons():
    payload = _payload(
        running_tasks=alert_evidence.not_collected(alert_evidence.NO_VCENTER),
        impact={"status": "failed", "reason": "集める処理が失敗しました（OperationalError）。", "transient": True},
        top_vms=alert_evidence.not_collected(alert_evidence.TOO_LARGE),
        omitted=["top_vms"],
    )
    payload.pop("alarm_intervals")
    text = _text(_source(evidence_payload=payload))
    assert f"- 実行中のタスク: 集めていません。理由: ` {alert_evidence.NO_VCENTER} `" in text
    assert "- 影響範囲: 集める処理が失敗しました。理由: ` 集める処理が失敗しました（OperationalError）。 `" in text
    assert "（一時的な DB の失敗のまま、ほかの節で進めました）" in text
    assert "- 大きさの上限（8 MiB）のため外した節: 負荷の高い VM" in text
    assert f"- アラームの区間: 記録がありません（{NOT_NOTHING}）。" in text


def test_zero_rows_write_the_observation_state():
    payload = _payload(
        running_tasks={"status": "collected", "as_of": CAPTURED.isoformat(), "data": {
            "vcenter": {"status": "stale", "truncated": True, "dropped_count": 3}, "items": []}},
        entity_states={"status": "collected", "as_of": CAPTURED.isoformat(), "data": {
            **_recording("not_recorded"), "items": []}},
        state_changes={"status": "collected", "data": {
            **_recording(), "items": [{}] * 2, "total": 9, "next_cursor": "c", "order": "newest_first",
            "truncated": True}},
        alarm_intervals={"status": "collected", "data": {
            "items": [], "total": 0, "truncated": False, "observations": [{"status": "failed"}]}},
        detection_records={"status": "collected", "data": {
            "recording": {"recording": None, "reason": alert_evidence.NO_RECORDING_STATE},
            "note": alert_evidence.RECORD_LAG_NOTE, "total": 0, "truncated": False, "records": []}},
    )
    text = _text(_source(evidence_payload=payload))
    assert "の値で 0 件。vCenter のタスクの観測: ` stale `（観測が ready ではないため、0 件でもタスクが無かったとは限りません）" in text
    assert "上限で切りました（ほかに 3 件）" in text
    assert "の値で 0 項目。状態の収集: ` not_recorded `（ok ではないため、項目が無くても状態が無いとは限りません）" in text
    assert "- 対象の状態の変化: 2 件（全 9 件、新しい順）。上限で切ったため、古い 7 件は入れていません" in text
    assert "- アラームの区間: 0 件（全 0 件）。観測の状態: ` failed `（ready ではないため、0 件でも区間が無かったとは限りません）" in text
    assert f"記録の状態: ` {alert_evidence.NO_RECORDING_STATE} `" in text


def test_trigger_lines_are_sanitized():
    trigger = {
        "trigger_type": "alert_rule", "rule_id": 7, "rule_name": "ルール`|\n![x](https://evil.example)",
        "context_key": "host-1", "state": "firing", "fired_at_utc": "2026-11-01T06:00:00Z",
        "details": "x" * 300,
    }
    lines = trigger_lines(trigger, UTC)
    text = "\n".join(lines)
    assert "- ルール: `` ルール`｜ ![x](https://evil.example) ``（ID 7）" in text
    assert "- 対象の鍵: ` host-1 `" in text
    assert "- 発火の時刻: 2026/11/01 06:00:00 +00:00" in text
    assert "- 詳細: ` " + "x" * 200 + "… `" in text
    assert all("\n" not in line for line in lines)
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
    *, status: str = "complete", result: bool = True, payload: dict[str, Any] | None = None,
    error: str | None = None, from_time: datetime = FROM, fired: datetime = FIRED, capture: bool = True,
) -> uuid.UUID:
    sid = uuid.uuid4()
    async with session_scope() as session:
        session.add(IncidentTimelineManualSnapshot(
            id=sid, from_time=from_time, to_time=TO, timestamp_utc=fired, created_at=fired,
            operator_note=f"自動スナップショット: {RULE_NAME} (host-1)", snapshot_kind="auto",
            trigger_id=f"alert_rule:1:{sid}", build_request_payload={},
            result_payload=_result() if result else None,
            trigger_evidence={
                "trigger_type": "alert_rule", "rule_id": 1, "rule_name": RULE_NAME, "context_key": "host-1",
                "state": "firing", "fired_at_utc": fired.isoformat(), "details": "CPU 95%",
            },
        ))
        await session.flush()
        if capture:
            session.add(AlertEvidenceCapture(
                snapshot_id=sid, rule_id=1, context_key="host-1", capture_status=status, fired_at=fired,
                capture_due_at=fired + timedelta(minutes=2), deadline_at=fired + timedelta(hours=24),
                capture_attempts=0, capture_error=error, evidence_payload=payload, requested_from=FROM,
                created_at=fired, updated_at=fired,
            ))
    return sid


def _files(content: bytes) -> dict[str, bytes]:
    with ZipFile(io.BytesIO(content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _section(report: str, name: str) -> str:
    return report.split(f"## {name}\n", 1)[1].split("\n## ", 1)[0]


async def test_auto_snapshot_with_result_is_exported_with_its_evidence(viewer_client):
    payload = _payload()
    sid = await _auto_snapshot(payload=payload, from_time=FIRED - timedelta(minutes=30))
    url = f"{MANUAL}/{sid}/export"
    report = (await viewer_client.get(url, params={"format": "md"})).text
    headings = [line for line in report.splitlines() if line.startswith("## ")]
    assert headings[:4] == ["## 条件", "## アラートの根拠", "## 発火時の材料", "## メモ"]
    assert f"- ルール: ` {RULE_NAME} `（ID 1）" in _section(report, "アラートの根拠")
    evidence = _section(report, "発火時の材料")
    assert "- 材料の状態: 材料とタイムラインを集めました。" in evidence
    assert "求めた期間の全部は見ていません" in evidence
    assert "材料の全体は、ZIP の出力の evidence.json に入れます" in evidence

    files = _files((await viewer_client.get(url, params={"format": "zip"})).content)
    assert list(files) == ["report.md", "items.csv", "overview.csv", "result.json", "conditions.json", "evidence.json"]
    document = json.loads(files["evidence.json"])
    assert document["evidence"] == payload
    assert (document["snapshot_id"], document["capture_status"], document["narrowed"]) == (str(sid), "complete", True)
    assert document["requested_from"] == "2026-11-01T05:00:00Z"
    assert document["from_time"] == "2026-11-01T05:30:00Z"


async def test_auto_snapshot_without_capture_row_writes_only_the_trigger(viewer_client):
    sid = await _auto_snapshot(capture=False)
    url = f"{MANUAL}/{sid}/export"
    report = (await viewer_client.get(url, params={"format": "md"})).text
    assert "## アラートの根拠" in report
    assert "## 発火時の材料" not in report
    assert "evidence.json" not in _files((await viewer_client.get(url, params={"format": "zip"})).content)


@pytest.mark.parametrize("status", ["pending", "partial", "failed"])
async def test_auto_snapshot_without_result_is_still_409(viewer_client, status):
    """材料だけの行は、タイムラインの出力には出せない（インシデントの出力で材料を出す）。"""
    sid = await _auto_snapshot(status=status, result=False, payload=_payload())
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
    return incident_id


async def test_incident_export_writes_the_evidence_of_each_state(client, viewer_client):
    rows = {
        "pending": await _auto_snapshot(status="pending", result=False),
        "partial": await _auto_snapshot(status="partial", result=False, payload=_payload()),
        "failed": await _auto_snapshot(
            status="failed", result=False, error=alert_evidence.EXPIRED_EMPTY,
        ),
        "skipped": await _auto_snapshot(status="skipped", result=False, error="上限: テスト"),
        "complete": await _auto_snapshot(payload=_payload()),
    }
    incident_id = await _incident(client, *rows.values())
    report = (await viewer_client.get(f"{INCIDENTS}/{incident_id}/export", params={"format": "md"})).text
    section = _section(report, "紐付けたスナップショット")
    for status, sid in rows.items():
        part = section.split(f"### 発火時の材料（` {sid} `）\n", 1)[1].split("\n### ", 1)[0]
        assert f"- ルール: ` {RULE_NAME} `（ID 1）" in part, status
    assert "集めています。この出力の時点で、材料はまだありません" in section
    assert "タイムライン（2 段目）はまだ集めています" in section
    assert f"この行に材料はありません（{NOT_NOTHING}）" in section
    assert "集めていません。理由: ` 上限: テスト `" in section
    assert "材料とタイムラインを集めました" in section

    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    names = sorted(name for name in files if name.startswith("evidence/"))
    assert names == sorted(f"evidence/{sid}.json" for sid in rows.values())
    assert json.loads(files[f"evidence/{rows['complete']}.json"])["evidence"] == _payload()
    summary = json.loads(files["incident.json"])["alert_evidence"]
    assert summary["limit_bytes"] == incident_export.EVIDENCE_LIMIT
    assert all(entry["included"] for entry in summary["snapshots"])


async def test_incident_export_leaves_out_evidence_over_the_limit(client, viewer_client, monkeypatch):
    """合計の上限を超える分は、新しい発火から順に入れ、入れなかったものを報告書と incident.json に書く。"""
    older = await _auto_snapshot(payload=_payload(), fired=FIRED - timedelta(minutes=10))
    newer = await _auto_snapshot(payload=_payload())
    size = len(json.dumps(alert_evidence_report.evidence_document(_source(
        snapshot_id=newer, evidence_payload=_payload())), ensure_ascii=False).encode("utf-8"))
    monkeypatch.setattr(incident_export, "EVIDENCE_LIMIT", size + 100)
    incident_id = await _incident(client, older, newer)
    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    assert f"evidence/{newer}.json" in files
    assert f"evidence/{older}.json" not in files
    report = files["report.md"].decode()
    assert f"材料のファイルは合計の上限（{size + 100} バイト）のため、次の 1 件を ZIP に入れていません: ` {older} `" in report
    entries = {entry["snapshot_id"]: entry["included"] for entry in json.loads(
        files["incident.json"])["alert_evidence"]["snapshots"]}
    assert entries == {str(newer): True, str(older): False}


async def test_incident_export_without_auto_snapshots_has_no_evidence(client, viewer_client):
    incident_id = await _incident(client)
    files = _files((await viewer_client.get(
        f"{INCIDENTS}/{incident_id}/export", params={"format": "zip"})).content)
    assert not [name for name in files if name.startswith("evidence/")]
    assert "alert_evidence" not in json.loads(files["incident.json"])
    assert "### 発火時の材料" not in files["report.md"].decode()
