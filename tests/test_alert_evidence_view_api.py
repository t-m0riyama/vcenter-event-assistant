"""発火時の材料を画面で読む API（Issue #577 の PR F2a。計画書 4.8）。

- 通知履歴の行に、材料の行のスナップショットの ID・状態・理由・材料の有無を足す（材料そのものは読まない）。
- スナップショットの一覧の項目に、材料の行の状態・理由・材料の有無を足す。
- 材料を読む API（``GET /api/incident-timeline/snapshots/manual/{id}/evidence``）は、報告書（PR E2）と同じ書式の行と、
  実行中のタスクと対象の状態の節を返す。
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import update

from tests.test_alert_evidence_export import (
    FIRED,
    INCIDENTS,
    NOT_COLLECTED,
    NOT_YET,
    UTC,
    _auto_snapshot,
    _evidence_part,
    _incident,
    _payload,
    _source,
)
from vcenter_event_assistant.db.models import AlertEvidenceCapture, AlertHistory, AlertRule
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import alert_evidence
from vcenter_event_assistant.services.alert_evidence_report import evidence_lines

HISTORY = "/api/alerts/history"
MANUAL = "/api/incident-timeline/snapshots/manual"


async def _history(sid: uuid.UUID | None = None, *, minutes: int = 0) -> int:
    """通知履歴の行。``sid`` を渡すと、その材料の行を通知に結び付ける。"""
    async with session_scope() as session:
        rule = AlertRule(name=f"r-{uuid.uuid4().hex[:6]}", rule_type="event_score", config={})
        session.add(rule)
        await session.flush()
        at = FIRED + timedelta(minutes=minutes)
        history = AlertHistory(
            rule_id=rule.id, state="firing", context_key="host-1", notified_at=at, occurred_at=at,
            channel="none", delivery_status="skipped",
        )
        session.add(history)
        await session.flush()
        if sid is not None:
            await session.execute(
                update(AlertEvidenceCapture).where(AlertEvidenceCapture.snapshot_id == sid)
                .values(alert_history_id=history.id)
            )
        return history.id


def _by_id(items: list[dict], key: str, value: object) -> dict:
    (item,) = [item for item in items if item[key] == value]
    return item


# ---- 通知履歴 -------------------------------------------------------------------------------------


async def test_alert_history_rows_carry_the_evidence_state(viewer_client):
    complete = await _auto_snapshot(payload=_payload())
    failed_empty = await _auto_snapshot(status="failed", error=alert_evidence.EXPIRED_EMPTY)
    failed_partial = await _auto_snapshot(status="failed", error=alert_evidence.EXPIRED_PARTIAL, payload=_payload())
    skipped = await _auto_snapshot(status="skipped", error="上限: テスト")
    rows = {
        "complete": await _history(complete, minutes=1),
        "failed_empty": await _history(failed_empty, minutes=2),
        "failed_partial": await _history(failed_partial, minutes=3),
        "skipped": await _history(skipped, minutes=4),
        "none": await _history(minutes=5),
    }
    items = (await viewer_client.get(HISTORY)).json()["items"]
    fields = ("evidence_snapshot_id", "evidence_status", "evidence_reason", "evidence_has_material")
    got = {name: tuple(_by_id(items, "id", hid)[f] for f in fields) for name, hid in rows.items()}
    assert got == {
        "complete": (str(complete), "complete", None, True),
        "failed_empty": (str(failed_empty), "failed", alert_evidence.EXPIRED_EMPTY, False),
        "failed_partial": (str(failed_partial), "failed", alert_evidence.EXPIRED_PARTIAL, True),
        "skipped": (str(skipped), "skipped", "上限: テスト", False),
        "none": (None, None, None, False),
    }


async def test_alert_history_reads_only_the_rows_of_the_page(viewer_client):
    """ページの外の通知の材料の行を混ぜない（ページの ID で絞る）。"""
    first = await _auto_snapshot(payload=_payload())
    second = await _auto_snapshot(payload=_payload())
    older = await _history(first, minutes=1)
    newer = await _history(second, minutes=2)
    items = (await viewer_client.get(HISTORY, params={"limit": 1})).json()["items"]
    assert [(item["id"], item["evidence_snapshot_id"]) for item in items] == [(newer, str(second))]
    items = (await viewer_client.get(HISTORY, params={"limit": 1, "offset": 1})).json()["items"]
    assert [(item["id"], item["evidence_snapshot_id"]) for item in items] == [(older, str(first))]


# ---- スナップショットの一覧と詳細 -----------------------------------------------------------------


async def test_snapshot_list_and_detail_carry_the_capture_state(viewer_client):
    rows = {
        "pending": await _auto_snapshot(status="pending"),
        "partial": await _auto_snapshot(status="partial", payload=_payload()),
        "skipped": await _auto_snapshot(status="skipped", error="上限: テスト"),
        "complete": await _auto_snapshot(payload=_payload()),
        "no_capture": await _auto_snapshot(capture=False),
    }
    items = (await viewer_client.get(MANUAL, params={"limit": 100})).json()["items"]
    fields = ("capture_status", "capture_error", "has_evidence")
    got = {name: tuple(_by_id(items, "snapshot_id", str(sid))[f] for f in fields) for name, sid in rows.items()}
    assert got == {
        "pending": ("pending", None, False),
        "partial": ("partial", None, True),
        "skipped": ("skipped", "上限: テスト", False),
        "complete": ("complete", None, True),
        "no_capture": (None, None, False),
    }
    detail = (await viewer_client.get(f"{MANUAL}/{rows['skipped']}")).json()
    assert (detail["capture_status"], detail["capture_error"], detail["has_evidence"]) == ("skipped", "上限: テスト", False)


# ---- 材料を読む API ------------------------------------------------------------------------------


async def test_evidence_endpoint_returns_the_report_lines_and_the_state_sections(viewer_client):
    payload = _payload()
    sid = await _auto_snapshot(status="partial", payload=payload)
    body = (await viewer_client.get(f"{MANUAL}/{sid}/evidence", params={"time_zone": "UTC"})).json()
    expected = evidence_lines(_source(
        snapshot_id=sid, capture_status="partial", evidence_payload=payload, has_result=False,
    ), UTC, document="調査資料の出力（ZIP）")
    assert body["lines"] == expected
    assert NOT_YET in body["lines"]
    assert body["snapshot_id"] == str(sid)
    assert (body["capture_status"], body["capture_error"]) == ("partial", None)
    assert (body["timeline_collected"], body["narrowed"], body["has_result"], body["has_material"]) == (
        False, None, False, True)
    assert body["fired_at"] == "2026-11-01T06:00:00Z"
    assert body["captured_at"] == "2026-11-01T06:02:05Z"
    assert body["running_tasks"] == payload["running_tasks"]
    assert body["entity_states"] == payload["entity_states"]
    # 画面で使わない節（状態の変化・影響範囲など）は返さない。全体は調査資料の出力で読む。
    assert set(body) == {
        "snapshot_id", "capture_status", "capture_error", "fired_at", "captured_at", "timeline_collected",
        "narrowed", "has_result", "has_material", "lines", "running_tasks", "entity_states",
    }


async def test_evidence_endpoint_writes_times_in_the_requested_zone(viewer_client):
    sid = await _auto_snapshot(payload=_payload())
    body = (await viewer_client.get(f"{MANUAL}/{sid}/evidence", params={"time_zone": "Asia/Tokyo"})).json()
    assert body["lines"][1:3] == [
        "- 発火の時刻: 2026/11/01 15:00:00 +09:00", "- 材料を集めた時刻: 2026/11/01 15:02:05 +09:00",
    ]


@pytest.mark.parametrize("status", ["failed", "skipped"])
async def test_evidence_endpoint_for_rows_without_material(viewer_client, status):
    """材料の無い行も 200 で状態と理由を返す（skipped の理由は、どの出力にも出ないため画面で見せる）。"""
    error = alert_evidence.EXPIRED_EMPTY if status == "failed" else "上限: テスト"
    sid = await _auto_snapshot(status=status, error=error)
    body = (await viewer_client.get(f"{MANUAL}/{sid}/evidence")).json()
    assert (body["capture_status"], body["capture_error"], body["has_material"]) == (status, error, False)
    assert (body["captured_at"], body["running_tasks"], body["entity_states"]) == (None, None, None)
    assert NOT_COLLECTED in body["lines"]


async def test_evidence_endpoint_points_unknown_schema_to_the_export(viewer_client):
    sid = await _auto_snapshot(payload=_payload(schema_version=2))
    body = (await viewer_client.get(f"{MANUAL}/{sid}/evidence")).json()
    assert body["lines"][-1].endswith("全体は 調査資料の出力（ZIP） を見てください（何も無かったという意味ではありません）。")
    assert (body["captured_at"], body["running_tasks"], body["entity_states"]) == (None, None, None)


async def test_evidence_endpoint_matches_the_incident_report(client, viewer_client):
    """画面の行は、インシデントの報告書の材料の行と同じ文（同じ書式から作る）。"""
    sid = await _auto_snapshot(status="failed", error=alert_evidence.EXPIRED_PARTIAL, payload=_payload())
    incident_id = await _incident(client, sid)
    report = (await viewer_client.get(f"{INCIDENTS}/{incident_id}/export", params={"format": "md"})).text
    part = _evidence_part(report, sid)
    lines = (await viewer_client.get(f"{MANUAL}/{sid}/evidence")).json()["lines"]
    start = part.index(lines[0])
    assert part[start:start + len(lines)] == lines


async def test_evidence_endpoint_is_404_without_a_capture_row(viewer_client):
    sid = await _auto_snapshot(capture=False)
    response = await viewer_client.get(f"{MANUAL}/{sid}/evidence")
    assert response.status_code == 404
    assert response.headers["x-vea-error-code"] == "snapshot_evidence_missing"
    assert (await viewer_client.get(f"{MANUAL}/{uuid.uuid4()}/evidence")).status_code == 404
    assert (await viewer_client.get(f"{MANUAL}/not-a-uuid/evidence")).status_code == 404


async def test_evidence_endpoint_rejects_an_unknown_time_zone(viewer_client):
    sid = await _auto_snapshot(payload=_payload())
    response = await viewer_client.get(f"{MANUAL}/{sid}/evidence", params={"time_zone": "Nowhere/City"})
    assert response.status_code == 422
