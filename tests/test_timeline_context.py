"""タイムラインの結果に足す 3 つ（影響範囲・原因 VM・アラームの区間）と、8 MiB の上限の扱い（Issue #578 の PR G1）。

計画書 docs/plans/2026-12-10-detection-history-and-evidence.md の 5.1・5.3・6 章の「8 MiB」。
時刻は今からの相対の値にし、日付が変わっても同じに動くようにする。
"""

from __future__ import annotations

import io
import itertools
import json
import re
import uuid
from datetime import timedelta
from typing import Any
from zipfile import ZipFile

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from vcenter_event_assistant.api.routes import incident_timeline as route_module
from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewResponse
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.inventory import InventoryObjectData, InventoryObservation
from vcenter_event_assistant.db.models import (
    EventRecord,
    IncidentTimelineManualSnapshot,
    VCenter,
    VCenterAlarmInterval,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import incident_timeline_export as export_module
from vcenter_event_assistant.services.inventory import persist_inventory
from vcenter_event_assistant.services.timeline_context import (
    ALARM_INTERVAL_LIMIT,
    collect_timeline_context,
    fit_timeline_context,
)
from vcenter_event_assistant.settings_binding import require_settings

NOW = utcnow().replace(microsecond=0)
FROM = NOW - timedelta(hours=2)
TO = NOW - timedelta(minutes=10)
SAVE = "/api/incident-timeline/snapshots/manual"
EXPORT = "/api/incident-timeline/export"
SECTIONS = ("impact", "top_vms", "alarm_intervals", "omitted_sections")
_keys = itertools.count(1)


def _iso(value: Any) -> str:
    return value.isoformat().replace("+00:00", "Z")


async def _seed() -> uuid.UUID:
    """ホスト h1（クラスタ c1、VM vm1 が載る）、h1 のイベントとアラームの区間、別の対象の区間。"""
    async with session_scope() as session:
        vc = VCenter(name="vc-context", host="h", port=443, username="u", password="p")
        session.add(vc)
        await session.flush()
        objects = {
            "h1": InventoryObjectData("HostSystem", "esx-1"),
            "vm1": InventoryObjectData("VirtualMachine", "guest-1"),
            "c1": InventoryObjectData("ClusterComputeResource", "cluster-1"),
        }
        relations = {("vm_host", "vm1", "h1"), ("host_cluster", "h1", "c1")}
        observed = FROM - timedelta(minutes=30)
        await persist_inventory(
            session, vc.id, InventoryObservation("vc", objects, relations, set()), observed_at=observed, started_at=observed
        )
        session.add(EventRecord(
            vcenter_id=vc.id, occurred_at=FROM + timedelta(minutes=20), event_type="HostEvent", message="m",
            entity_name="esx-1", entity_type="HostSystem", entity_moid="h1", notable_score=50, vmware_key=next(_keys),
        ))
        session.add_all([_interval(vc.id, "h1", minutes=30), _interval(vc.id, "other", minutes=40)])
        return vc.id


def _interval(vid: uuid.UUID, moid: str, *, minutes: int, severity: str = "red") -> VCenterAlarmInterval:
    at = FROM + timedelta(minutes=minutes)
    return VCenterAlarmInterval(
        id=uuid.uuid4(), vcenter_id=vid, instance_uuid="inst", alarm_key=f"k-{uuid.uuid4()}", alarm_moid="alarm-1",
        alarm_name="Host CPU usage", entity_moid=moid, entity_type="HostSystem", entity_name=f"name-{moid}",
        triggered_at=at, last_triggered_at=at, first_seen_at=at, last_seen_at=at + timedelta(minutes=5),
        ended_at=None, end_reason=None, gap_count=0, max_severity=severity, last_severity=severity, acknowledged=False,
    )


def _view(vid: uuid.UUID, **extra: object) -> dict[str, object]:
    return {"from": _iso(FROM), "to": _iso(TO), "vcenter_id": str(vid), **extra}


async def _save(client: AsyncClient, view: dict[str, object]) -> tuple[int, dict[str, Any] | None, dict[str, Any] | None]:
    body = {"from": view["from"], "to": view["to"], "timestamp_utc": _iso(NOW), "operator_note": "g1", "view_request": view}
    response = await client.post(SAVE, json=body)
    if response.status_code != 201:
        return response.status_code, None, None
    async with session_scope() as session:
        row = await session.get(IncidentTimelineManualSnapshot, uuid.UUID(response.json()["snapshot_id"]))
        assert row is not None
        return response.status_code, row.result_payload, row.view_request_payload


def _base_size(payload: dict[str, Any]) -> int:
    """3 つを足す前の結果の大きさ（保存と同じ数え方。足す前の結果では 4 つの欄は null）。"""
    base = {**payload, **dict.fromkeys(SECTIONS)}
    return len(json.dumps(base, ensure_ascii=False).encode("utf-8"))


def _archive(content: bytes) -> dict[str, bytes]:
    with ZipFile(io.BytesIO(content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


@pytest.mark.asyncio
async def test_saved_result_has_three_sections_for_host_moid(client: AsyncClient) -> None:
    vid = await _seed()
    status, payload, view_payload = await _save(client, _view(vid, entity_moid="h1"))
    assert status == 201
    assert payload is not None and view_payload is not None

    impact = payload["impact"]
    assert impact["target"] == {"moid": "h1", "entity_type": "HostSystem", "name": "esx-1"}
    groups = {group["relation"]: [item["moid"] for item in group["items"]] for group in impact["groups"]}
    assert groups["cluster"] == ["c1"] and groups["vms"] == ["vm1"]
    # LUN のグループは本体からは読まない（LLM と調査資料の出力に渡さない）
    assert impact.get("luns") is None
    assert payload["top_vms"]["is_host"] is True
    alarms = payload["alarm_intervals"]
    assert [item["entity_moid"] for item in alarms["items"]] == ["h1"]
    assert (alarms["total"], alarms["truncated"]) == (1, False)
    assert re.search(r"(Z|\+00:00)$", alarms["items"][0]["triggered_at"])
    assert payload["omitted_sections"] == []
    # 集める指定は保存した要求に残さない（開き直したときの自動更新を重くしない）
    assert not set(view_payload) & {*SECTIONS, "collect_context"}

    # 保存した結果は応答の型で読める
    snapshot_id = (await client.get(SAVE)).json()["items"][0]["snapshot_id"]
    detail = (await client.get(f"{SAVE}/{snapshot_id}")).json()
    assert detail["result"]["alarm_intervals"]["total"] == 1


@pytest.mark.asyncio
async def test_entity_name_only_has_no_impact_and_no_top_vms(client: AsyncClient) -> None:
    vid = await _seed()
    status, payload, _ = await _save(client, _view(vid, entity="esx-1"))
    assert status == 201 and payload is not None
    assert payload["impact"] is None and payload["top_vms"] is None
    # moid で絞っていなければ、vCenter の区間をすべて入れる
    assert payload["alarm_intervals"]["total"] == 2
    assert payload["omitted_sections"] == []


@pytest.mark.asyncio
async def test_vm_target_has_impact_but_no_top_vms(client: AsyncClient) -> None:
    vid = await _seed()
    status, payload, _ = await _save(client, _view(vid, entity_moid="vm1"))
    assert status == 201 and payload is not None
    assert payload["impact"]["target"]["entity_type"] == "VirtualMachine"
    assert payload["top_vms"] is None
    assert payload["alarm_intervals"]["total"] == 0


@pytest.mark.asyncio
async def test_view_does_not_collect_sections(client: AsyncClient) -> None:
    vid = await _seed()
    response = await client.post("/api/incident-timeline/view", json=_view(vid, entity_moid="h1"))
    assert response.status_code == 200
    assert all(response.json()[name] is None for name in SECTIONS)


@pytest.mark.asyncio
async def test_alarm_intervals_are_capped_with_total(client: AsyncClient) -> None:
    vid = await _seed()
    async with session_scope() as session:
        session.add_all(
            _interval(vid, "h1", minutes=1 + index % 60, severity="yellow") for index in range(ALARM_INTERVAL_LIMIT)
        )
    async with session_scope() as session:
        context = await collect_timeline_context(
            session, require_settings(), vcenter_id=vid, entity_moid="h1", at=TO, from_time=FROM, to_time=TO
        )
    alarms = context.alarm_intervals
    assert alarms is not None
    assert len(alarms.items) == ALARM_INTERVAL_LIMIT
    assert (alarms.total, alarms.truncated) == (ALARM_INTERVAL_LIMIT + 1, True)
    # 重大を先に並べる
    assert alarms.items[0].max_severity == "red"


@pytest.mark.asyncio
async def test_sections_that_do_not_fit_are_omitted_and_save_still_succeeds(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    vid = await _seed()
    _, payload, _ = await _save(client, _view(vid, entity_moid="h1"))
    assert payload is not None
    # 外した節の名前は入り、どの節も入らない大きさ
    monkeypatch.setattr(route_module, "MAX_SNAPSHOT_RESULT_BYTES", _base_size(payload) + 40)
    status, small, _ = await _save(client, _view(vid, entity_moid="h1"))
    assert status == 201 and small is not None
    assert small["omitted_sections"] == ["impact", "top_vms", "alarm_intervals"]
    assert small["impact"] is None and small["top_vms"] is None and small["alarm_intervals"] is None


@pytest.mark.asyncio
async def test_result_over_limit_before_sections_is_413_as_before(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    vid = await _seed()
    _, payload, _ = await _save(client, _view(vid, entity_moid="h1"))
    assert payload is not None
    monkeypatch.setattr(route_module, "MAX_SNAPSHOT_RESULT_BYTES", _base_size(payload) - 1)
    status, _, _ = await _save(client, _view(vid, entity_moid="h1"))
    assert status == 413
    async with session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(IncidentTimelineManualSnapshot)) == 1


@pytest.mark.asyncio
async def test_current_export_omits_sections_over_limit_and_notes_it(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    vid = await _seed()
    response = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, entity_moid="h1"))
    assert response.status_code == 200, response.text
    result = json.loads(_archive(response.content)["result.json"])
    assert result["alarm_intervals"]["total"] == 1

    monkeypatch.setattr(export_module, "RESULT_MAX_BYTES", _base_size(result) + 40)
    response = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, entity_moid="h1"))
    assert response.status_code == 200, response.text
    files = _archive(response.content)
    assert json.loads(files["result.json"])["omitted_sections"] == ["impact", "top_vms", "alarm_intervals"]
    report = files["report.md"].decode("utf-8")
    for heading in ("## 影響範囲", "## 原因の候補の VM", "## 期間のアラーム"):
        section = report.split(heading, 1)[1].split("\n## ", 1)[0]
        assert "大きさの上限のため入れていません" in section

    monkeypatch.setattr(export_module, "RESULT_MAX_BYTES", _base_size(result) - 1)
    response = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, entity_moid="h1"))
    assert response.status_code == 413


@pytest.mark.asyncio
async def test_report_has_three_sections(client: AsyncClient) -> None:
    vid = await _seed()
    response = await client.post(EXPORT, params={"format": "md"}, json=_view(vid, entity_moid="h1"))
    assert response.status_code == 200, response.text
    report = response.text
    assert report.index("## ハイライト") < report.index("## 影響範囲") < report.index("## 原因の候補の VM")
    assert report.index("## 原因の候補の VM") < report.index("## 期間のアラーム") < report.index("## 注目すべき出来事")
    impact = report.split("## 影響範囲", 1)[1].split("\n## ", 1)[0]
    assert "` esx-1 `" in impact and "` cluster-1 `" in impact and "` guest-1 `" in impact
    alarms = report.split("## 期間のアラーム", 1)[1].split("\n## ", 1)[0]
    assert "` Host CPU usage `" in alarms and "` name-h1 `" in alarms

    response = await client.post(EXPORT, params={"format": "md"}, json=_view(vid, entity="esx-1"))
    report = response.text
    for heading in ("## 影響範囲", "## 原因の候補の VM"):
        assert "moid で絞っていない" in report.split(heading, 1)[1].split("\n## ", 1)[0]


@pytest.mark.asyncio
async def test_report_rows_are_capped_at_20(client: AsyncClient) -> None:
    vid = await _seed()
    async with session_scope() as session:
        session.add_all(_interval(vid, "h1", minutes=1 + index, severity="yellow") for index in range(24))
    md = await client.post(EXPORT, params={"format": "md"}, json=_view(vid, entity_moid="h1"))
    alarms = md.text.split("## 期間のアラーム", 1)[1].split("\n## ", 1)[0]
    # 見出しと区切りの 2 行を除いた行の数
    assert alarms.count("\n| ") - 2 == 20
    assert "全 25 件のうち 20 件。全件は ZIP の result.json" in alarms
    zipped = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, entity_moid="h1"))
    report = _archive(zipped.content)["report.md"].decode("utf-8")
    assert "全 25 件のうち 20 件。全件は result.json" in report


@pytest.mark.asyncio
async def test_old_saved_result_without_sections_still_exports(client: AsyncClient) -> None:
    vid = await _seed()
    view = await client.post("/api/incident-timeline/view", json=_view(vid, entity_moid="h1"))
    old = {key: value for key, value in view.json().items() if key not in SECTIONS}
    sid = uuid.uuid4()
    async with session_scope() as session:
        session.add(IncidentTimelineManualSnapshot(
            id=sid, from_time=FROM, to_time=TO, timestamp_utc=NOW, operator_note="old",
            build_request_payload={"from": _iso(FROM), "to": _iso(TO)},
            view_request_payload=_view(vid, entity_moid="h1"), result_payload=old,
        ))
    response = await client.get(f"{SAVE}/{sid}/export", params={"format": "md"})
    assert response.status_code == 200, response.text
    for heading in ("## 影響範囲", "## 原因の候補の VM", "## 期間のアラーム"):
        assert "この機能の前に保存した結果" in response.text.split(heading, 1)[1].split("\n## ", 1)[0]


@pytest.mark.asyncio
async def test_fit_counts_the_names_of_omitted_sections(client: AsyncClient) -> None:
    """外した節の名前の分も含めて測る。先に足した節が、後から足す名前で上限を超えないこと。"""
    vid = await _seed()
    response = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, entity_moid="h1"))
    full = IncidentTimelineViewResponse.model_validate_json(_archive(response.content)["result.json"])

    def size(result: IncidentTimelineViewResponse) -> int:
        return len(json.dumps(result.model_dump(mode="json"), ensure_ascii=False).encode("utf-8"))

    only_impact = full.model_copy(
        update={"top_vms": None, "alarm_intervals": None, "omitted_sections": ["top_vms", "alarm_intervals"]}
    )
    limit = size(only_impact)
    fitted = fit_timeline_context(full, lambda result: size(result) <= limit)
    assert fitted is not None
    assert fitted.impact is not None and fitted.omitted_sections == ["top_vms", "alarm_intervals"]
    assert size(fitted) <= limit

    fitted = fit_timeline_context(full, lambda result: size(result) <= limit - 1)
    assert fitted is not None
    assert fitted.impact is None and size(fitted) <= limit - 1
