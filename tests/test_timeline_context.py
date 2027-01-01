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
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from vcenter_event_assistant.api.routes import incident_timeline as route_module
from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineViewRequest as ViewRequest,
)
from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewResponse
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.inventory import InventoryObjectData, InventoryObservation
from vcenter_event_assistant.db.models import (
    EventRecord,
    IncidentTimelineManualSnapshot,
    MetricSample,
    VCenter,
    VCenterAlarmInterval,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import alert_evidence_report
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


def _size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _base_size(payload: dict[str, Any]) -> int:
    """3 つを足す前の結果の大きさ（保存と同じ数え方）。足す前の結果に 4 つの欄は無い（この PR の前と同じ大きさ）。"""
    return _size({key: value for key, value in payload.items() if key not in SECTIONS})


def _names_size(payload: dict[str, Any]) -> int:
    """足す前の結果に、外した 3 つの節の名前だけを入れた大きさ。"""
    base = {key: value for key, value in payload.items() if key not in SECTIONS}
    return _size({**base, "omitted_sections": ["impact", "top_vms", "alarm_intervals"]})


def _section(report: str, heading: str) -> str:
    return report.split(heading, 1)[1].split("\n## ", 1)[0]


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
    assert "impact" not in payload and "top_vms" not in payload
    # moid で絞っていなければ、vCenter の区間をすべて入れる
    assert payload["alarm_intervals"]["total"] == 2
    assert payload["omitted_sections"] == []


@pytest.mark.asyncio
async def test_vm_target_has_impact_but_no_top_vms(client: AsyncClient) -> None:
    vid = await _seed()
    status, payload, _ = await _save(client, _view(vid, entity_moid="vm1"))
    assert status == 201 and payload is not None
    assert payload["impact"]["target"]["entity_type"] == "VirtualMachine"
    assert "top_vms" not in payload
    assert payload["alarm_intervals"]["total"] == 0
    # 区間が 0 件でも、絞った vCenter の観測の状態を残す
    assert [item["vcenter_name"] for item in payload["alarm_intervals"]["observations"]] == ["vc-context"]


@pytest.mark.asyncio
async def test_view_does_not_collect_sections(client: AsyncClient) -> None:
    vid = await _seed()
    response = await client.post("/api/incident-timeline/view", json=_view(vid, entity_moid="h1"))
    assert response.status_code == 200
    # 4 つの欄は直列化で外す。/view の応答のバイト数はこの PR の前と同じ
    assert not set(response.json()) & set(SECTIONS)


def test_four_fields_are_optional_in_openapi() -> None:
    from vcenter_event_assistant.main import create_app

    schemas = create_app().openapi()["components"]["schemas"]
    required = schemas["IncidentTimelineViewResponse"].get("required", [])
    assert not set(required) & set(SECTIONS)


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
    monkeypatch.setattr(route_module, "MAX_SNAPSHOT_RESULT_BYTES", _names_size(payload))
    status, small, _ = await _save(client, _view(vid, entity_moid="h1"))
    assert status == 201 and small is not None
    assert small["omitted_sections"] == ["impact", "top_vms", "alarm_intervals"]
    assert not {"impact", "top_vms", "alarm_intervals"} & set(small)


@pytest.mark.asyncio
async def test_result_at_the_size_before_this_feature_still_saves_and_exports(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """この PR の前の数え方（4 つの欄が無い）でちょうど上限の結果は、今も保存・出力できる（名前さえ入らない境目）。"""
    vid = await _seed()
    _, payload, _ = await _save(client, _view(vid, entity_moid="h1"))
    assert payload is not None
    monkeypatch.setattr(route_module, "MAX_SNAPSHOT_RESULT_BYTES", _base_size(payload))
    status, small, _ = await _save(client, _view(vid, entity_moid="h1"))
    assert status == 201 and small is not None
    assert not set(small) & set(SECTIONS)
    assert _size(small) == _base_size(payload)
    # 保存した結果の報告書は、この機能の前の保存と区別できないことをそのまま書く
    snapshot_id = (await client.get(SAVE)).json()["items"][0]["snapshot_id"]
    md = (await client.get(f"{SAVE}/{snapshot_id}/export", params={"format": "md"})).text
    for heading in ("## 影響範囲", "## 原因の候補の VM", "## 期間のアラーム"):
        assert _section(md, heading).strip() == "この機能の前の保存、または大きさの上限のため入れていません"

    response = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, entity_moid="h1"))
    result = json.loads(_archive(response.content)["result.json"])
    base = export_module._json({key: value for key, value in result.items() if key not in SECTIONS})
    monkeypatch.setattr(export_module, "RESULT_MAX_BYTES", len(base))
    response = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, entity_moid="h1"))
    assert response.status_code == 200, response.text
    files = _archive(response.content)
    assert files["result.json"] == base
    # 今の表示の出力では、無い理由は大きさの上限しかない
    report = files["report.md"].decode("utf-8")
    for heading in ("## 影響範囲", "## 原因の候補の VM", "## 期間のアラーム"):
        assert _section(report, heading).strip() == "大きさの上限のため入れていません"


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

    monkeypatch.setattr(export_module, "RESULT_MAX_BYTES", len(export_module._json(
        {**{k: v for k, v in result.items() if k not in SECTIONS}, "omitted_sections": ["impact", "top_vms", "alarm_intervals"]}
    )))
    response = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, entity_moid="h1"))
    assert response.status_code == 200, response.text
    files = _archive(response.content)
    assert json.loads(files["result.json"])["omitted_sections"] == ["impact", "top_vms", "alarm_intervals"]
    report = files["report.md"].decode("utf-8")
    for heading in ("## 影響範囲", "## 原因の候補の VM", "## 期間のアラーム"):
        section = report.split(heading, 1)[1].split("\n## ", 1)[0]
        assert "大きさの上限のため入れていません" in section

    monkeypatch.setattr(export_module, "RESULT_MAX_BYTES", len(export_module._json(
        {k: v for k, v in result.items() if k not in SECTIONS}
    )) - 1)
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
        assert _section(report, heading).strip() == "対象を vCenter と moid で絞っていないため入れていません"
    # 対象名だけで絞ったとき、アラームは対象で絞っていないことを先頭に書く（画面の注記と同じ）
    alarms = _section(report, "## 期間のアラーム").strip()
    assert alarms.startswith("アラームは対象では絞っていません（vCenter と moid の指定が必要です）。")
    assert "` name-other `" in alarms
    assert "すべての vCenter" not in alarms

    view = {"from": _iso(FROM), "to": _iso(TO), "entity": "esx-1"}
    alarms = _section((await client.post(EXPORT, params={"format": "md"}, json=view)).text, "## 期間のアラーム")
    assert "アラームは対象では絞っていません（vCenter と moid の指定が必要です）。すべての vCenter の区間です。" in alarms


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
        assert _section(response.text, heading).strip() == "この機能の前の保存、または大きさの上限のため入れていません"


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


# --- レビューの指摘（Issue #578 の PR G1）: 無い理由、0 件の書き方、区間の境界と並び、影響範囲の時点 ---


async def _collected(client: AsyncClient, vid: uuid.UUID, **extra: object) -> IncidentTimelineViewResponse:
    response = await client.post(EXPORT, params={"format": "zip"}, json=_view(vid, **extra))
    assert response.status_code == 200, response.text
    return IncidentTimelineViewResponse.model_validate_json(_archive(response.content)["result.json"])


def _sections(result: IncidentTimelineViewResponse, request: ViewRequest | None, *, saved: bool) -> dict[str, str]:
    text = "\n".join(export_module._context_sections(result, request, ZoneInfo("UTC"), "zip", saved=saved))
    return {heading: _section(text, heading).strip() for heading in ("## 影響範囲", "## 原因の候補の VM", "## 期間のアラーム")}


@pytest.mark.asyncio
async def test_reason_for_missing_impact_and_top_vms(client: AsyncClient) -> None:
    """節が無い理由を取り違えない（種類が分からないものを「ホストではない」と書かない）。"""
    vid = await _seed()
    host = await _collected(client, vid, entity_moid="h1")
    vm = await _collected(client, vid, entity_moid="vm1")
    unknown = await _collected(client, vid, entity_moid="host-unknown")
    request = ViewRequest.model_validate(_view(vid, entity_moid="h1"))
    by_name = ViewRequest.model_validate(_view(vid, entity="esx-1"))
    without: dict[str, object] = {"impact": None, "top_vms": None}
    cases: list[tuple[IncidentTimelineViewResponse, ViewRequest | None, bool, str | None, str | None]] = [
        # (結果, 要求, 保存した結果か, 影響範囲の文, 原因 VM の文)
        (host.model_copy(update={**without, "omitted_sections": None}), request, True,
         "この機能の前の保存、または大きさの上限のため入れていません", None),
        (host.model_copy(update={**without, "omitted_sections": None}), request, False,
         "大きさの上限のため入れていません", None),
        (host.model_copy(update={**without, "omitted_sections": ["impact", "top_vms"]}), request, True,
         "大きさの上限のため入れていません", "大きさの上限のため入れていません"),
        (host.model_copy(update=without), by_name, False,
         "対象を vCenter と moid で絞っていないため入れていません", "対象を vCenter と moid で絞っていないため入れていません"),
        (vm, request, False, None, "対象がホストではないため入れていません"),
        (unknown, request, False, None, "対象の種類が分からないため入れていません"),
        # 影響範囲を大きさの上限で外した結果では、種類が分からない
        (vm.model_copy(update={"impact": None, "omitted_sections": ["impact"]}), request, False,
         "大きさの上限のため入れていません", "対象の種類が分からないため入れていません"),
        # 登録されていない vCenter（どちらも None で返る）
        (host.model_copy(update=without), request, False,
         "入れていません（登録されていない vCenter）", "対象の種類が分からないため入れていません"),
        # 保存した条件が読めない
        (host.model_copy(update=without), None, True,
         "入れていません（保存した条件を読めないため、理由は分かりません）", "対象の種類が分からないため入れていません"),
    ]
    for result, req, saved, impact_text, top_text in cases:
        texts = _sections(result, req, saved=saved)
        if impact_text is not None:
            assert texts["## 影響範囲"] == impact_text, (impact_text, texts)
        if top_text is not None:
            assert texts["## 原因の候補の VM"] == top_text, (top_text, texts)


@pytest.mark.asyncio
async def test_all_zero_vm_values_are_not_reported_as_missing(client: AsyncClient) -> None:
    """VM の値が 0 の行しか無い期間に、発火時の材料と調査資料が「VM の値の記録が無い」と書かない。"""
    vid = await _seed()
    async with session_scope() as session:
        for moid, kind, key in (
            ("vm1", "VirtualMachine", "vm.cpu.ready_pct"), ("h1", "HostSystem", "host.disk.max_latency_ms"),
        ):
            session.add(MetricSample(
                vcenter_id=vid, sampled_at=FROM + timedelta(minutes=20), entity_type=kind, entity_moid=moid,
                entity_name="", metric_key=key, value=0,
            ))
    result = await _collected(client, vid, entity_moid="h1")
    assert result.top_vms is not None
    assert (result.top_vms.metrics, len(result.top_vms.host_peaks)) == ([], 1)
    request = ViewRequest.model_validate(_view(vid, entity_moid="h1"))
    for saved in (True, False):
        text = _sections(result, request, saved=saved)["## 原因の候補の VM"]
        assert "- VM の指標: 0 より大きい値の記録がありません（集めていない場合を含みます）" in text.splitlines()

    # 発火時の材料も同じ関数の結果（top_vms）をそのまま残す
    data = result.top_vms.model_dump(mode="json")
    assert alert_evidence_report._collected("top_vms", {"data": data}, ZoneInfo("UTC")) == (
        "指標 0 個、VM 0 件。ホストの指標の観測: 1 個"
        "（期間に 0 より大きい VM の指標の値が無いため、0 件でも負荷の高い VM が無かったとは限りません）"
    )


@pytest.mark.asyncio
async def test_no_sentence_reads_as_nothing_happened(client: AsyncClient) -> None:
    """0 件の節を「なし」とだけ書かない。観測していないときは、無かったとは言えないと書く。"""
    vid = await _seed()
    report = (await client.post(EXPORT, params={"format": "md"}, json=_view(vid, entity_moid="vm1"))).text
    alarms = _section(report, "## 期間のアラーム")
    # テストの設定ではアラームを観測していない（観測の記録が無い）
    assert "記録された区間はありません（アラームの観測（出力の時点）: ` vc-context ` は" in alarms
    assert "観測していないため、アラームが無かったとは言えません" in alarms
    host_report = (await client.post(EXPORT, params={"format": "md"}, json=_view(vid, entity_moid="h1"))).text
    assert "- ホストの最大値: 記録がありません（集めていない場合を含みます）" in _section(host_report, "## 原因の候補の VM")
    for text in (report, host_report):
        for heading in ("## 影響範囲", "## 原因の候補の VM", "## 期間のアラーム"):
            for line in _section(text, heading).splitlines():
                assert not re.search(r"(^|: )なし$|: 0 件$", line.strip()), (heading, line)
    # 関係の無いグループは「記録された関係はありません」
    assert "記録された関係はありません" in _section(report, "## 影響範囲")

    # 観測が最新なら、注意の文は付けない
    vm = await _collected(client, vid, entity_moid="vm1")
    alarms_model = vm.alarm_intervals
    assert alarms_model is not None and len(alarms_model.observations) == 1
    ready = alarms_model.model_copy(
        update={"observations": [alarms_model.observations[0].model_copy(update={"status": "ready"})]}
    )
    texts = _sections(
        vm.model_copy(update={"alarm_intervals": ready}), ViewRequest.model_validate(_view(vid, entity_moid="vm1")),
        saved=True,
    )
    assert texts["## 期間のアラーム"] == "記録された区間はありません（アラームの観測（保存の時点）: ` vc-context ` は観測中）"


@pytest.mark.asyncio
async def test_alarm_state_column_says_when_it_was_judged(client: AsyncClient) -> None:
    vid = await _seed()
    current = (await client.post(EXPORT, params={"format": "md"}, json=_view(vid, entity_moid="h1"))).text
    assert "| 状態（出力の時点） |" in _section(current, "## 期間のアラーム")
    await _save(client, _view(vid, entity_moid="h1"))
    snapshot_id = (await client.get(SAVE)).json()["items"][0]["snapshot_id"]
    saved = (await client.get(f"{SAVE}/{snapshot_id}/export", params={"format": "md"})).text
    assert "| 状態（保存の時点） |" in _section(saved, "## 期間のアラーム")


@pytest.mark.asyncio
async def test_alarm_intervals_overlap_boundary_and_order(client: AsyncClient) -> None:
    """期間の始まりちょうどに最後に確認した区間も入る。同じ重大度の中は発生の新しい順。"""
    vid = await _seed()
    edge = _interval(vid, "h1", minutes=-30, severity="yellow")
    edge.last_seen_at = FROM
    before = _interval(vid, "h1", minutes=-30, severity="yellow")
    before.last_seen_at = FROM - timedelta(seconds=1)
    async with session_scope() as session:
        session.add_all([edge, before, _interval(vid, "h1", minutes=50, severity="yellow")])
    async with session_scope() as session:
        context = await collect_timeline_context(
            session, require_settings(), vcenter_id=vid, entity_moid="h1", at=TO, from_time=FROM, to_time=TO
        )
    alarms = context.alarm_intervals
    assert alarms is not None
    ids = {item.id for item in alarms.items}
    assert edge.id in ids and before.id not in ids
    yellow = [item.triggered_at for item in alarms.items if item.max_severity == "yellow"]
    assert len(yellow) == 2 and yellow[0] > yellow[1]


@pytest.mark.asyncio
async def test_impact_time_is_anchor_then_first_signal_then_start(client: AsyncClient) -> None:
    """影響範囲の時点は、起点、最初の兆候、期間の始まりの順に選ぶ（期間の終わりではない）。"""
    vid = await _seed()
    # 期間の途中で vm1 がホスト h1 から外れる。時点によって VM のグループが変わる
    moved = FROM + timedelta(minutes=70)
    objects = {
        "h1": InventoryObjectData("HostSystem", "esx-1"),
        "vm1": InventoryObjectData("VirtualMachine", "guest-1"),
        "c1": InventoryObjectData("ClusterComputeResource", "cluster-1"),
    }
    async with session_scope() as session:
        await persist_inventory(
            session, vid, InventoryObservation("vc", objects, {("host_cluster", "h1", "c1")}, set()),
            observed_at=moved, started_at=moved,
        )

    def vms(result: IncidentTimelineViewResponse) -> list[str]:
        assert result.impact is not None
        return [
            item.moid for group in result.impact.groups if group.relation == "vms" for item in group.items
            if not item.removed
        ]

    anchor = FROM + timedelta(minutes=10)
    with_anchor = await _collected(client, vid, entity_moid="h1", anchor=_iso(anchor))
    assert with_anchor.impact is not None and with_anchor.impact.at == anchor
    assert vms(with_anchor) == ["vm1"]
    # 期間の終わりでは vm1 は外れている（時点で結果が変わることの確かめ）
    async with session_scope() as session:
        at_end = await collect_timeline_context(
            session, require_settings(), vcenter_id=vid, entity_moid="h1", at=TO, from_time=FROM, to_time=TO
        )
    assert at_end.impact is not None and "vm1" not in [
        item.moid for group in at_end.impact.groups if group.relation == "vms" for item in group.items
        if not item.removed
    ]

    signal = await _collected(client, vid, entity_moid="h1")
    first = signal.highlights.first_signal
    assert first is not None and signal.impact is not None and signal.impact.at == first.timestamp_utc
    assert vms(signal) == ["vm1"]

    quiet = await _collected(client, vid, entity_moid="c1")
    assert quiet.highlights.first_signal is None and quiet.impact is not None and quiet.impact.at == FROM
