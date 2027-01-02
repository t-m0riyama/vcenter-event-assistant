"""検知の過去の回数の API（Issue #574 の PR B）。

正本は ``docs/plans/2026-12-10-detection-history-and-evidence.md`` の 3.5。API は今の時刻で保持期間を見るので、
時刻は今からの相対で作る。読み取りの規則そのものは ``tests/services/test_event_pattern_history_read.py`` にある。
"""

from __future__ import annotations

import base64
import io
import itertools
import json
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from vcenter_event_assistant.db.models import (
    EventEntity,
    EventPatternDetectionRecord,
    EventPatternRecordCursor,
    EventPatternStart,
    EventRecord,
    InventoryObject,
    InventoryRelation,
    InventorySyncRun,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineDetectedPattern,
    IncidentTimelineViewResponse,
    IncidentTimelineDetectedPatternGroup,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.event_patterns import history
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.incident_timeline_export import _highlights
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

URL = "/api/event-patterns/history"
LOST = "vim.event.HostConnectionLostEvent"
FLAPPING = "host-conn-flapping"
BASE = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(days=1)
_KEYS = itertools.count(1)


def _at(minute: float) -> datetime:
    return BASE + timedelta(minutes=minute)


async def _vc() -> uuid.UUID:
    async with session_scope() as session:
        vc = VCenter(id=uuid.uuid4(), name="vc", host="h", port=443, username="u", password="p")
        session.add(vc)
        return vc.id


async def _flap(vid: uuid.UUID, moid: str, *minutes: float) -> None:
    async with session_scope() as session:
        session.add_all(
            EventRecord(
                vcenter_id=vid, occurred_at=_at(m), event_type=LOST, vmware_key=next(_KEYS),
                entities=[EventEntity(
                    vcenter_id=vid, entity_moid=moid, role="host", entity_type="HostSystem",
                    entity_name=f"esx-{moid}", position=0, is_primary=False,
                )],
            )
            for m in minutes
        )


async def _record(vid: uuid.UUID, now_minute: float) -> None:
    async with session_scope() as session:
        await history.record_detections_for_vcenter(session, vid, settings=get_settings(), now=_at(now_minute))
        # 記録の最後の回を今にする（古いとジョブが動いていないとみなされる）。
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None
        cursor.updated_at = datetime.now(timezone.utc)


async def _start_recording(vid: uuid.UUID, minute: float = -600) -> None:
    async with session_scope() as session:
        session.add(EventPatternRecordCursor(
            vcenter_id=vid, last_event_id=0, recorded_since=_at(minute), updated_at=datetime.now(timezone.utc),
        ))
        # 移行で入る形（ハッシュは空）。
        session.add_all(
            EventPatternStart(vcenter_id=vid, pattern_id=p.id, effective_from=_at(minute), started_at=_at(minute))
            for p in BUILTIN_PATTERNS
        )


def _row(vid: uuid.UUID, subject: str, first: float, last: float, **extra) -> EventPatternDetectionRecord:
    values = dict(
        vcenter_id=vid, pattern_id=FLAPPING, unit_kind="entity", subject_key=subject, first_utc=_at(first),
        last_utc=_at(last), event_count=3, max_event_id=1, samples=[], created_at=_at(0), updated_at=_at(0),
    )
    values.update(extra)
    return EventPatternDetectionRecord(**values)


@pytest.mark.asyncio
async def test_timeline_carries_history_on_detections_and_groups_but_not_members(client):
    vid = await _vc()
    async with session_scope() as session:
        session.add(InventorySyncState(vcenter_id=vid, first_success_at=_at(-600)))
        session.add_all(InventorySyncRun(vcenter_id=vid, observed_at=_at(m)) for m in (-600, 0, 200, 400))
        session.add_all(
            InventoryRelation(
                vcenter_id=vid, kind="host_cluster", child_moid=h, parent_moid="domain-c1", valid_from=_at(-600),
            )
            for h in ("host-1", "host-2")
        )
    for start in (0, 200, 400):
        await _flap(vid, "host-1", start, start + 1, start + 2)
        await _flap(vid, "host-2", start + 3, start + 4, start + 5)
        await _record(vid, start + 30)
    response = await client.post("/api/incident-timeline/view", json={
        "from": _at(390).isoformat(), "to": _at(420).isoformat(), "sources": ["event"],
    })
    assert response.status_code == 200
    highlights = response.json()["highlights"]
    flapping = [p for p in highlights["detected_patterns"] if p["pattern_id"] == FLAPPING]
    assert {p["entity_moid"]: p["history"]["count"] for p in flapping} == {"host-1": 2, "host-2": 2}
    [group] = [r["group"] for r in highlights["detected_pattern_rows"]
               if r["kind"] == "group" and r["group"]["pattern_id"] == FLAPPING]
    assert group["history"] == {
        "status": "recorded", "reason": None, "count": 2,
        "last_first_utc": _at(200).isoformat().replace("+00:00", "Z"),
        "last_last_utc": _at(205).isoformat().replace("+00:00", "Z"),
        "recorded_since": _at(30 - 120).isoformat().replace("+00:00", "Z"),
        "window_days": 90,
    }
    assert all(member["history"] is None for member in group["members"])


@pytest.mark.asyncio
async def test_timeline_carries_history_on_a_single_host_detection_row(client):
    """1 台だけの検知は、行の一覧で kind=detection の行になる。その検知にも過去の回数が付く。"""
    vid = await _vc()
    for start in (0, 400):
        await _flap(vid, "host-1", start, start + 1, start + 2)
        await _record(vid, start + 30)
    response = await client.post("/api/incident-timeline/view", json={
        "from": _at(390).isoformat(), "to": _at(420).isoformat(), "sources": ["event"],
    })
    assert response.status_code == 200
    [row] = [r for r in response.json()["highlights"]["detected_pattern_rows"]
             if r["kind"] == "detection" and r["detection"]["pattern_id"] == FLAPPING]
    found = row["detection"]["history"]
    assert (found["status"], found["count"], found["last_first_utc"]) == (
        "recorded", 1, _at(0).isoformat().replace("+00:00", "Z"),
    )


@pytest.mark.asyncio
async def test_timeline_says_not_recorded_while_the_job_is_stopped(client):
    vid = await _vc()
    await _flap(vid, "host-1", 400, 401, 402)
    await _record(vid, 430)
    bind_settings(get_settings().model_copy(update={"detection_record_interval_seconds": 0}))
    response = await client.post("/api/incident-timeline/view", json={
        "from": _at(390).isoformat(), "to": _at(420).isoformat(), "sources": ["event"],
    })
    [found] = [p["history"] for p in response.json()["highlights"]["detected_patterns"]
               if p["pattern_id"] == FLAPPING]
    assert (found["status"], found["reason"], found["count"]) == ("not_recorded", "disabled", None)


@pytest.mark.asyncio
async def test_history_list_says_not_recorded_when_the_job_has_not_run_lately(client):
    """カーソルはあるが、最後の回が間隔の 3 倍（15 分以上）より前なら、ジョブが動いていないとみなす。"""
    vid = await _vc()
    async with session_scope() as session:
        session.add(EventPatternRecordCursor(
            vcenter_id=vid, last_event_id=0, recorded_since=_at(-600),
            updated_at=datetime.now(timezone.utc) - timedelta(minutes=16),
        ))
    body = (await client.get(URL, params={"vcenter_id": str(vid)})).json()
    assert (body["status"], body["reason"]) == ("not_recorded", "stale")


@pytest.mark.asyncio
async def test_history_list_pages_newest_first_and_names_the_subject(client):
    vid = await _vc()
    await _start_recording(vid)
    async with session_scope() as session:
        # 53 行。最後の 2 行は同じ last_utc（id の新しい順に並ぶ）。
        session.add_all(_row(vid, "host-1", m, m + 2) for m in range(0, 510, 10))
        session.add_all([_row(vid, "host-1", 600, 610), _row(vid, "host-1", 605, 610)])
        session.add_all([
            _row(vid, "domain-c1", 0, 5, unit_kind="cluster", member_moids=["host-1", "host-2"]),
            _row(vid, "host-2", 0, 5, name_snapshot="old-esx-2"),
            _row(vid, "host-3", 0, 5),
            InventoryObject(
                vcenter_id=vid, moid="host-1", entity_type="HostSystem", name="esx-now-1", first_seen_at=_at(0),
            ),
        ])
    first = (await client.get(URL, params={"vcenter_id": str(vid), "entity_moid": "host-1"})).json()
    assert first["status"] == "recorded" and first["window_days"] == 90
    # カーソルの recorded_since は確かな下限そのもの（窓を引かない。PR #668）
    assert first["recorded_since"] == _at(-600).isoformat().replace("+00:00", "Z")
    assert len(first["items"]) == 50 and first["next_cursor"]
    assert [i["first_utc"] for i in first["items"][:2]] == [
        _at(605).isoformat().replace("+00:00", "Z"), _at(600).isoformat().replace("+00:00", "Z"),
    ]
    assert {(i["unit_kind"], i["name"], i["title"]) for i in first["items"]} == {
        ("entity", "esx-now-1", "ホストの切断の繰り返し"),
    }
    rest = (await client.get(URL, params={
        "vcenter_id": str(vid), "entity_moid": "host-1", "cursor": first["next_cursor"],
    })).json()
    assert len(rest["items"]) == 3 and rest["next_cursor"] is None
    seen = [i["id"] for i in first["items"] + rest["items"]]
    assert len(set(seen)) == 53
    # 対象で絞らなければまとまりの行も返す。名前は今の名前、無ければ写し、それも無ければ moid。
    everything = (await client.get(URL, params={"vcenter_id": str(vid), "to": _at(5).isoformat()})).json()
    names = {(i["unit_kind"], i["subject_key"]): (i["name"], i["host_count"]) for i in everything["items"]}
    assert names[("cluster", "domain-c1")] == ("domain-c1", 2)
    assert names[("entity", "host-2")] == ("old-esx-2", None)
    assert names[("entity", "host-3")] == ("host-3", None)
    # 期間は重なりで絞る。
    window = (await client.get(URL, params={
        "vcenter_id": str(vid), "entity_moid": "host-1", "from": _at(11).isoformat(), "to": _at(21).isoformat(),
    })).json()
    assert [i["first_utc"] for i in window["items"]] == [
        _at(20).isoformat().replace("+00:00", "Z"), _at(10).isoformat().replace("+00:00", "Z"),
    ]


@pytest.mark.asyncio
async def test_history_list_rejects_bad_input_and_says_not_recorded(client):
    vid = await _vc()
    assert (await client.get(URL, params={"vcenter_id": str(uuid.uuid4())})).status_code == 404
    assert (await client.get(URL, params={"vcenter_id": str(vid), "cursor": "bad"})).status_code == 422
    # UTC に直せない日時・int4 に入らない id のカーソルも 422（500 にしない）。
    for broken in (["0001-01-01T00:00:00+14:00", 1], ["9999-12-31T23:59:59-14:00", 1],
                   ["2026-01-01T00:00:00Z", 2**31], ["2026-01-01T00:00:00Z", 0]):
        cursor = base64.urlsafe_b64encode(json.dumps(broken).encode()).decode()
        assert (await client.get(URL, params={"vcenter_id": str(vid), "cursor": cursor})).status_code == 422, broken
    for name in ("from", "to"):
        assert (await client.get(URL, params={
            "vcenter_id": str(vid), name: "0001-01-01T00:00:00+14:00",
        })).status_code == 422, name
    assert (await client.get(URL, params={"vcenter_id": str(vid), "pattern": "nope"})).status_code == 422
    assert (await client.get(URL, params={
        "vcenter_id": str(vid), "from": _at(10).isoformat(), "to": _at(0).isoformat(),
    })).status_code == 422
    body = (await client.get(URL, params={"vcenter_id": str(vid)})).json()
    assert body == {"status": "not_recorded", "reason": "no_cursor", "recorded_since": None, "window_days": 90,
                    "later_starts": [], "items": [], "next_cursor": None}


@pytest.mark.asyncio
async def test_history_list_tells_the_patterns_whose_recording_started_later(client):
    """vCenter の始まりより遅いパターンだけを挙げる。パターンで絞ると、そのパターンの始まりを返す。"""
    vid = await _vc()
    await _start_recording(vid)
    async with session_scope() as session:
        (await session.get(EventPatternStart, (vid, "pdl"))).started_at = _at(-100)
        (await session.get(EventPatternStart, (vid, "ha-failover"))).started_at = _at(-700)
        (await session.get(EventPatternStart, (vid, "apd-timeout"))).started_at = None
        (await session.get(EventPatternStart, (vid, FLAPPING))).definition_hash = "changed"
    utc = lambda minute: _at(minute).isoformat().replace("+00:00", "Z")  # noqa: E731
    body = (await client.get(URL, params={"vcenter_id": str(vid)})).json()
    assert (body["status"], body["recorded_since"]) == ("recorded", utc(-600))
    assert body["later_starts"] == [
        {"pattern_id": "apd-timeout", "title": "APD のタイムアウト", "recorded_since": None},
        {"pattern_id": FLAPPING, "title": "ホストの切断の繰り返し", "recorded_since": None},
        {"pattern_id": "pdl", "title": "デバイスの恒久的な喪失（PDL）", "recorded_since": utc(-100)},
    ]
    for pattern, expected in (
        ("pdl", ("recorded", None, utc(-100))), ("ha-failover", ("recorded", None, utc(-600))),
        ("apd-timeout", ("not_recorded", "no_cursor", None)),
    ):
        body = (await client.get(URL, params={"vcenter_id": str(vid), "pattern": pattern})).json()
        assert (body["status"], body["reason"], body["recorded_since"]) == expected, pattern
        assert body["later_starts"] == []


@pytest.mark.asyncio
async def test_history_list_is_for_viewers(viewer_client, anon_client):
    vid = await _vc()
    assert (await viewer_client.get(URL, params={"vcenter_id": str(vid)})).status_code == 200
    assert (await anon_client.get(URL, params={"vcenter_id": str(vid)})).status_code == 401
    assert (await viewer_client.post(URL, json={})).status_code == 405


@pytest.mark.asyncio
async def test_saved_snapshot_keeps_the_history_of_the_save_time_and_exports_it_as_json(client):
    """保存した結果の history は保存した時点の値のまま。ZIP の result.json には入り、Markdown には書かない。"""
    vid = await _vc()
    for start in (0, 400):
        await _flap(vid, "host-1", start, start + 1, start + 2)
        await _record(vid, start + 30)
    window = {"from": _at(390).isoformat(), "to": _at(420).isoformat()}
    saved = await client.post("/api/incident-timeline/snapshots/manual", json={
        **window, "timestamp_utc": _at(420).isoformat(), "operator_note": "n",
        "view_request": {**window, "sources": ["event"]},
    })
    assert saved.status_code == 201, saved.text
    url = f"/api/incident-timeline/snapshots/manual/{saved.json()['snapshot_id']}"
    async with session_scope() as session:
        session.add(_row(vid, "host-1", 200, 202))
    detail = (await client.get(url)).json()
    [found] = [p["history"] for p in detail["result"]["highlights"]["detected_patterns"]
               if p["pattern_id"] == FLAPPING]
    assert found["count"] == 1
    archive = await client.get(f"{url}/export", params={"format": "zip", "time_zone": "UTC"})
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        result = json.loads(zf.read("result.json"))
    assert [p["history"]["count"] for p in result["highlights"]["detected_patterns"]
            if p["pattern_id"] == FLAPPING] == [1]
    # Markdown は history を書かない。history のある結果と、history を除いた結果で、出力が同じになる。
    saved_result = IncidentTimelineViewResponse.model_validate(detail["result"])
    assert any(p.history is not None for p in saved_result.highlights.detected_patterns)
    stripped = IncidentTimelineViewResponse.model_validate(_without_history(detail["result"]))
    assert all(p.history is None for p in stripped.highlights.detected_patterns)
    zone = ZoneInfo("UTC")
    assert _highlights(saved_result, zone) == _highlights(stripped, zone)


def _without_history(value):
    if isinstance(value, dict):
        return {k: _without_history(v) for k, v in value.items() if k != "history"}
    if isinstance(value, list):
        return [_without_history(v) for v in value]
    return value


def test_results_saved_before_history_are_still_readable():
    detection = dict(
        pattern_id=FLAPPING, title="t", description="d", level="warning", vcenter_id=str(uuid.uuid4()),
        entity_moid="host-1", first_utc="2026-03-22T00:00:00Z", last_utc="2026-03-22T00:10:00Z",
        event_count=3, event_ids=[1, 2, 3],
    )
    assert IncidentTimelineDetectedPattern.model_validate(detection).history is None
    group = IncidentTimelineDetectedPatternGroup.model_validate(dict(
        group_id="g", pattern_id=FLAPPING, title="t", description="d", level="warning",
        vcenter_id=detection["vcenter_id"], scope={"kind": "cluster", "moid": "domain-c1"}, host_count=2,
        first_utc=detection["first_utc"], last_utc=detection["last_utc"], event_count=6,
        members=[detection], members_total=2,
    ))
    assert group.history is None
