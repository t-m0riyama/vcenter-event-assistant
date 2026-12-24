"""保存する写しと文の、対象と条件（Issue #576 の PR B1c）。

インシデントの通知の写し・調査資料の出力・自動スナップショットのメモと根拠・材料の報告書で、対象を列に持つ行は
「対象 / 条件」を出す。列が NULL の行（今の種類）の出力は、変更の前と 1 文字も変わらないことを、全体の一致で確かめる。
"""

from __future__ import annotations

import csv
import io
import itertools
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from vcenter_event_assistant.db.models import AlertHistory, AlertRule, IncidentTimelineManualSnapshot, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alert_evidence_report import trigger_lines
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    PendingAlertNotification,
    entity_condition_context_key,
)
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import NotificationDeliveryOutcome
from vcenter_event_assistant.services.alerting.notification.email_channel import EmailChannel
from vcenter_event_assistant.services.incident_timeline_snapshot import format_alert_rule_trigger_id
from vcenter_event_assistant.settings import get_settings

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
UTC = ZoneInfo("UTC")
VC = uuid.UUID("9a56aa1d-aec6-47ed-9801-ba7ff31d944c")
EVENT = "vim.event.HostConnectionLostEvent"
OTHER = "vim.event.HostShutdownEvent"
CERTIFICATE = "vcenter_certificate"
# まだ受け付けていない種類（③④）。行は DB に直接作る。
STATE = "entity_state"
BASE_COLUMNS = [
    "occurred_at", "occurred_at_utc_offset", "id", "alert_history_id", "rule_id", "rule_name", "rule_type",
    "alert_level", "state", "context_key", "vcenter_id", "vcenter_name", "entity_moid", "entity_name",
    "source_exists", "added_by", "added_at", "added_at_utc_offset", "time_zone",
]
COPY_KEYS = {
    "id", "incident_id", "alert_history_id", "rule_id", "rule_name", "rule_type", "alert_level", "state", "context_key",
    "occurred_at", "vcenter_id", "vcenter_name", "entity_moid", "entity_name", "added_by", "added_at", "source_exists",
}
_COUNT = itertools.count(1)


async def _history(rule_type: str, key: str, *, label: str | None = None, **target: object) -> int:
    n = next(_COUNT)
    async with session_scope() as session:
        if await session.get(VCenter, VC) is None:
            session.add(VCenter(id=VC, name="vc01", host="h", port=443, username="u", password="p"))
        rule = AlertRule(name=f"rule-{n}", rule_type=rule_type, alert_level="error", config={})
        session.add(rule)
        await session.flush()
        row = AlertHistory(
            rule_id=rule.id, context_key=key, state="firing", resource_label=label, alert_level="error",
            occurred_at=T0, notified_at=T0, channel="none", success=None, **target,
        )
        session.add(row)
        await session.flush()
        return row.id


async def _column_history(moid: str | None, condition: str, *, rule_type: str = "event_score", **target: object) -> int:
    return await _history(
        rule_type, entity_condition_context_key(VC, moid, condition), vcenter_id=VC, entity_moid=moid,
        condition=condition, **target,
    )


async def _incident(client: AsyncClient, *ids: int) -> tuple[str, list[dict]]:
    response = await client.post("/api/incidents", json={
        "title": "t", "alerts": [{"id": i, "occurred_at": "2026-12-01T10:00:00Z"} for i in ids],
    })
    assert response.status_code == 201, response.text
    incident = response.json()["incident"]
    copies = {alert["alert_history_id"]: alert for alert in incident["alerts"]}
    return incident["id"], [copies[i] for i in ids]


async def _export(client: AsyncClient, incident_id: str) -> tuple[list[list[str]], list[str], list[dict], list[dict]]:
    """報告書の通知の表の行（セルごと）、CSV の列、CSV の行、``incident.json`` の通知。"""
    response = await client.get(f"/api/incidents/{incident_id}/export", params={"format": "zip"})
    assert response.status_code == 200, response.text
    with ZipFile(io.BytesIO(response.content)) as archive:
        files = {name: archive.read(name).decode("utf-8-sig") for name in archive.namelist()}
    section = files["report.md"].split("## 紐付けた通知\n", 1)[1].split("\n## ", 1)[0]
    table = [line.strip("| ").split(" | ") for line in section.splitlines() if line.startswith("| ")][2:]
    reader = csv.DictReader(io.StringIO(files["alerts.csv"]))
    rows = list(reader)
    return table, list(reader.fieldnames or []), rows, json.loads(files["incident.json"])["incident"]["alerts"]


# --- インシデントの写しと、調査資料の出力 -------------------------------------------------


async def test_copies_of_the_current_kinds_are_unchanged(client: AsyncClient) -> None:
    ids = [
        await _history("event_score", EVENT),
        # 鍵から vCenter と moid を取れるが、名前を引けない行。今までどおり鍵を出す（moid には替えない）。
        await _history("metric_threshold", f"{VC}:host-1"),
        await _history("event_pattern", f"{VC}:host-2:apd"),
        await _history("event_pattern", f"{VC}:@cluster/domain-c1:apd", label="クラスタ cl01（ホスト 3 台）"),
    ]
    incident_id, copies = await _incident(client, *ids)
    assert all(set(copy) == COPY_KEYS for copy in copies)
    table, columns, rows, exported = await _export(client, incident_id)
    assert [cells[6] for cells in table] == [
        f"` {EVENT} `", f"` {VC}:host-1 `", f"` {VC}:host-2:apd `", "` クラスタ cl01（ホスト 3 台） `",
    ]
    assert columns == BASE_COLUMNS
    assert [row["context_key"] for row in rows] == [copy["context_key"] for copy in copies]
    assert all(set(alert) == COPY_KEYS for alert in exported)


async def test_copies_keep_the_condition_and_the_stage(client: AsyncClient) -> None:
    ids = [
        await _column_history("host-1", EVENT, entity_name="esx01", label="esx01（vc01）"),
        await _column_history("host-1", OTHER, entity_name="esx01", label="esx01（vc01）"),
        await _column_history("host-2", EVENT, label="host-2（vc01）"),
        await _column_history(None, CERTIFICATE, rule_type=STATE, label="vc01 の証明書", stage="near"),
        # 長い対象の名前でも、条件は切られない
        await _column_history("host-3", EVENT, entity_name="長" * 1000),
        await _history("event_score", EVENT),
    ]
    incident_id, copies = await _incident(client, *ids)
    assert [(copy.get("condition"), copy.get("stage")) for copy in copies] == [
        (EVENT, None), (OTHER, None), (EVENT, None), (CERTIFICATE, "near"), (EVENT, None), (None, None),
    ]
    # 値の無い欄はキーごと無い
    assert set(copies[0]) == COPY_KEYS | {"condition"} and set(copies[3]) == COPY_KEYS | {"condition", "stage"}
    assert set(copies[5]) == COPY_KEYS

    table, columns, rows, exported = await _export(client, incident_id)
    assert [cells[6] for cells in table] == [
        f"` esx01 ` / ` {EVENT} `", f"` esx01 ` / ` {OTHER} `", f"` host-2 ` / ` {EVENT} `",
        f"` vc01 の証明書 ` / ` {CERTIFICATE} `", f"` {'長' * 200}… ` / ` {EVENT} `", f"` {EVENT} `",
    ]
    assert not any(str(VC) in cell for cells in table for cell in cells)
    # CSV の列は、値のある行が 1 つでもあるインシデントだけで増える
    assert columns == [*BASE_COLUMNS[:14], "condition", "stage", *BASE_COLUMNS[14:]]
    assert [(row["condition"], row["stage"]) for row in rows] == [
        (copy.get("condition") or "", copy.get("stage") or "") for copy in copies
    ]
    assert exported == copies


# --- 自動スナップショットのメモと根拠 -----------------------------------------------------

BASE_EVIDENCE = {"trigger_type", "rule_id", "rule_name", "context_key", "state", "fired_at_utc", "details"}


async def _snapshot(
    key: str, *, rule_type: str = "event_score", label: str | None = None, delivery: bool = False, **target: object,
) -> IncidentTimelineManualSnapshot:
    """発火の通知を登録して作られた自動スナップショット。``delivery`` は送信待ちの JSON から作る経路。"""
    async with session_scope() as session:
        rule = AlertRule(name="切断", rule_type=rule_type, config={})
        session.add(rule)
        await session.flush()
        rule_id = rule.id
    settings = get_settings().model_copy(update={
        "smtp_host": "smtp.example" if delivery else None, "alert_email_to": "to@example.com" if delivery else None,
        "alert_email_from": "from@example.com", "mock_mode": False,
    })
    extra = {"details": "d"} | ({"resource_label": label} if label is not None else {})
    async with session_scope() as session:
        await outbox.enqueue_notification(session, settings, PendingAlertNotification(
            rule_id=rule_id, rule_name="切断", rule_type=rule_type, alert_level="error", state="firing",
            context_key=key, fired_at=datetime.now(timezone.utc) - timedelta(minutes=1), resolved_at=None,
            extra_context=extra, **target,
        ))
    if delivery:
        sent = NotificationDeliveryOutcome("email", True)
        with patch.object(EmailChannel, "notify", new=AsyncMock(return_value=sent)):
            await outbox.deliver_notifications(settings)
    async with session_scope() as session:
        return (await session.scalars(select(IncidentTimelineManualSnapshot))).one()


def _target_line(snapshot: IncidentTimelineManualSnapshot) -> str:
    return trigger_lines(snapshot.trigger_evidence, UTC)[1]


@pytest.mark.parametrize("delivery", [False, True])
@pytest.mark.parametrize(("rule_type", "key", "label"), [
    ("event_score", EVENT, None),
    ("metric_threshold", f"{VC}:host-1", None),
    ("event_pattern", f"{VC}:host-1:apd", None),
    # 共通の対象の鍵は表記を持つが、メモと根拠は今までどおり鍵のまま
    ("event_pattern", f"{VC}:@cluster/domain-c1:apd", "クラスタ cl01（ホスト 3 台）"),
])
async def test_snapshot_text_of_the_current_kinds_is_unchanged(
    client: AsyncClient, rule_type: str, key: str, label: str | None, delivery: bool,
) -> None:
    snapshot = await _snapshot(key, rule_type=rule_type, label=label, delivery=delivery)
    assert snapshot.operator_note == f"自動スナップショット: 切断 ({key})"
    assert set(snapshot.trigger_evidence) == BASE_EVIDENCE
    assert snapshot.trigger_evidence["context_key"] == key
    assert _target_line(snapshot) == f"- 対象の鍵: ` {key} `"


@pytest.mark.parametrize("delivery", [False, True])
@pytest.mark.parametrize(("label", "name", "moid", "text"), [
    ("esx01（vc01）", "esx01", "host-1", "esx01（vc01）"),
    (None, "esx01", "host-1", "esx01"),
    (None, None, "host-1", "host-1"),
    (None, None, None, None),
])
async def test_snapshot_text_names_the_target_and_the_condition(
    client: AsyncClient, label: str | None, name: str | None, moid: str | None, text: str | None, delivery: bool,
) -> None:
    key = entity_condition_context_key(VC, moid, EVENT)
    snapshot = await _snapshot(
        key, label=label, delivery=delivery, vcenter_id=VC, entity_moid=moid, entity_name=name, condition=EVENT,
    )
    assert snapshot.operator_note == f"自動スナップショット: 切断 ({f'{text} / ' if text else ''}{EVENT})"
    evidence = snapshot.trigger_evidence
    assert set(evidence) == BASE_EVIDENCE | {"condition"} | ({"target_label"} if text else set())
    assert (evidence.get("target_label"), evidence["condition"]) == (text, EVENT)
    # 重複の判定に使う trigger_id と、根拠の鍵は変えない
    assert evidence["context_key"] == key
    assert snapshot.trigger_id == format_alert_rule_trigger_id(rule_id=evidence["rule_id"], context_key=key)
    assert _target_line(snapshot) == f"- 対象の鍵: {f'` {text} ` / ' if text else ''}` {EVENT} `"


def test_report_cuts_the_label_and_the_condition_separately() -> None:
    lines = trigger_lines({"context_key": "k", "target_label": "長" * 300, "condition": "a|b\nc"}, UTC)
    assert lines[1] == f"- 対象の鍵: ` {'長' * 200}… ` / ` a｜b c `"
    # 形の崩れた値は使わず、鍵を出す
    assert trigger_lines({"context_key": "k", "target_label": None, "condition": ""}, UTC)[1] == "- 対象の鍵: ` k `"
