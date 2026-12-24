"""保存する写しと文の、対象と条件（Issue #576 の PR B1c）。

インシデントの通知の写し・調査資料の出力・自動スナップショットのメモと根拠・材料の報告書で、対象を列に持つ行は
「対象 / 条件」を出す。列が NULL の行（今の種類）は、写し・報告書の通知の表・CSV・メモ・根拠・根拠の文を丸ごと比べ、
変更の前と 1 文字も変わらないことを確かめる。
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
    cluster = "クラスタ cl01（ホスト 3 台）"
    expected = [
        # 種類、鍵、vCenter の有無、moid、名前、報告書の対象
        ("event_score", EVENT, False, None, None, EVENT),
        ("metric_threshold", f"{VC}:host-1", True, "host-1", None, f"{VC}:host-1"),
        ("event_pattern", f"{VC}:host-2:apd", True, "host-2", None, f"{VC}:host-2:apd"),
        ("event_pattern", f"{VC}:@cluster/domain-c1:apd", True, None, cluster, cluster),
    ]
    added = copies[0]["added_at"]
    assert copies == [
        {
            "id": copy["id"], "incident_id": incident_id, "alert_history_id": source, "rule_id": copy["rule_id"],
            "rule_name": copy["rule_name"], "rule_type": rule_type, "alert_level": "error", "state": "firing",
            "context_key": key, "occurred_at": "2026-12-01T10:00:00Z", "vcenter_id": str(VC) if known else None,
            "vcenter_name": "vc01" if known else None, "entity_moid": moid, "entity_name": name,
            "added_by": copies[0]["added_by"], "added_at": added, "source_exists": True,
        }
        for copy, source, (rule_type, key, known, moid, name, _) in zip(copies, ids, expected, strict=True)
    ]
    table, columns, rows, exported = await _export(client, incident_id)
    assert table == [
        [
            "2026/12/01 10:00:00 +00:00", f"` {copy['rule_name']} `", f"` {copy['rule_type']} `", "` error `",
            "` firing `", "` vc01 `" if known else "-", f"` {shown} `", "あり",
        ]
        for copy, (_, _, known, _, _, shown) in zip(copies, expected, strict=True)
    ]
    assert columns == BASE_COLUMNS
    times = {"occurred_at", "added_at"}
    assert [{k: v for k, v in row.items() if k.removesuffix("_utc_offset") not in times} for row in rows] == [
        {k: "true" if v is True else "" if v is None else str(v)
         for k, v in copy.items() if k not in times | {"incident_id"}} | {"time_zone": "UTC"}
        for copy in copies
    ]
    assert {(row["occurred_at"], row["occurred_at_utc_offset"], row["added_at_utc_offset"]) for row in rows} == {
        ("2026/12/01 10:00:00", "+00:00", "+00:00"),
    }
    assert exported == copies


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


async def test_copies_with_only_one_of_the_columns_do_not_show_the_key(client: AsyncClient) -> None:
    """②③④ の行は vCenter と条件の両方を持つ約束だが、片方だけでも、出せる値があれば UUID を含む鍵にしない。"""
    key = f"{VC}:host-1:x"
    ids = [
        await _history(STATE, key, vcenter_id=VC, entity_moid="host-1", entity_name="esx01"),
        await _history(STATE, key, vcenter_id=VC, entity_moid="host-1", label="host-1（vc01）"),
        await _history(STATE, key, vcenter_id=VC, label="vc01 の証明書"),
        await _history(STATE, key, condition=CERTIFICATE),
        # 計画書に書いた限界: 出せる値が 1 つも無ければ、鍵のまま
        await _history(STATE, key, vcenter_id=VC),
    ]
    incident_id, copies = await _incident(client, *ids)
    # moid があれば表記は写さない（タイムラインのリンクが名前としても使うため）。moid を名前の代わりにする
    assert [(copy["entity_moid"], copy["entity_name"]) for copy in copies] == [
        ("host-1", "esx01"), ("host-1", "host-1"), (None, "vc01 の証明書"), (None, None), (None, None),
    ]
    table, *_ = await _export(client, incident_id)
    assert [cells[6] for cells in table] == [
        "` esx01 `", "` host-1 `", "` vc01 の証明書 `", f"` {CERTIFICATE} `", f"` {key} `",
    ]


async def test_csv_has_the_columns_when_only_the_stage_is_set(client: AsyncClient) -> None:
    source = await _history(STATE, f"{VC}:host-1:x", vcenter_id=VC, entity_moid="host-1", stage="near")
    incident_id, [copy] = await _incident(client, source)
    assert set(copy) == COPY_KEYS | {"stage"}
    _, columns, [row], _ = await _export(client, incident_id)
    assert columns == [*BASE_COLUMNS[:14], "condition", "stage", *BASE_COLUMNS[14:]]
    assert (row["condition"], row["stage"]) == ("", "near")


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
    evidence = snapshot.trigger_evidence
    fired = snapshot.timestamp_utc.replace(tzinfo=timezone.utc)
    assert evidence == {
        "trigger_type": "alert_rule", "rule_id": 1, "rule_name": "切断", "context_key": key, "state": "firing",
        "fired_at_utc": fired.isoformat().replace("+00:00", "Z"), "details": "d",
    }
    assert trigger_lines(evidence, UTC) == [
        "- ルール: ` 切断 `（ID 1）", f"- 対象の鍵: ` {key} `", "- 状態: ` firing `",
        f"- 発火の時刻: {fired:%Y/%m/%d %H:%M:%S} +00:00", "- 詳細: ` d `",
    ]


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


@pytest.mark.parametrize("delivery", [False, True])
@pytest.mark.parametrize(("label", "target", "text"), [
    ("esx01（vc01）", {"vcenter_id": VC, "entity_moid": "host-1"}, "esx01（vc01）"),
    (None, {"vcenter_id": VC, "entity_moid": "host-1"}, "host-1"),
    (None, {"condition": EVENT}, EVENT),
    ("esx01", {"condition": EVENT}, f"esx01 / {EVENT}"),
    # 計画書に書いた限界: 出せる値が 1 つも無ければ、鍵のまま
    (None, {"vcenter_id": VC}, f"{VC}:host-1:x"),
])
async def test_snapshot_text_with_only_one_of_the_columns(
    client: AsyncClient, label: str | None, target: dict[str, object], text: str, delivery: bool,
) -> None:
    snapshot = await _snapshot(f"{VC}:host-1:x", rule_type=STATE, label=label, delivery=delivery, **target)
    assert snapshot.operator_note == f"自動スナップショット: 切断 ({text})"
    assert _target_line(snapshot) == "- 対象の鍵: " + " / ".join(f"` {part} `" for part in text.split(" / "))


def test_report_cuts_the_label_and_the_condition_separately() -> None:
    lines = trigger_lines({"context_key": "k", "target_label": "長" * 300, "condition": "a|b\nc"}, UTC)
    assert lines[1] == f"- 対象の鍵: ` {'長' * 200}… ` / ` a｜b c `"
    # 形の崩れた値は使わず、鍵を出す
    assert trigger_lines({"context_key": "k", "target_label": None, "condition": ""}, UTC)[1] == "- 対象の鍵: ` k `"
