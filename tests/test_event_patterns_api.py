"""イベントパターンの定義とタイムラインのハイライトを API で確かめる。"""

from __future__ import annotations

import io
import itertools
import uuid
import zipfile
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

import pytest
from pyVmomi import vim
from sqlalchemy import delete

from vcenter_event_assistant.db.models import (
    EventEntity,
    EventRecord,
    IncidentTimelineManualSnapshot,
    InventoryDatastoreDevice,
    InventoryObject,
    InventoryRelation,
    InventoryStorageSyncState,
    InventorySyncRun,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.event_patterns import group_relations
from vcenter_event_assistant_plugin_api.vmware import event_entities

T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)
LOST = "vim.event.HostConnectionLostEvent"
RECONNECT = "vim.event.HostReconnectionFailedEvent"
APD = "esx.problem.storage.apd.start"
TIMEOUT = "esx.problem.storage.apd.timeout"
PDL_SCSI = "esx.problem.scsi.device.state.permanentloss"
PDL_PSASTOR = "esx.problem.psastor.device.state.permanentloss"
LINK = "esx.problem.net.vmnic.linkstate.down"
HA = "vim.event.DasHostFailedEvent"
RESTART = "vim.event.VmRestartedOnAlternateHostEvent"
MIGRATE = "vim.event.VmFailedMigrateEvent"
_KEYS = itertools.count(1)


def _at(m):
    return T0 + timedelta(minutes=m)


async def _vc(name="vc", vid=None):
    async with session_scope() as session:
        vc = VCenter(id=vid or uuid.uuid4(), name=name, host="h", port=443, username="u", password="p")
        session.add(vc)
        return vc.id


def _entity(moid="host-1", role="host", kind="HostSystem", name="ESXi_One", position=0):
    return dict(entity_moid=moid, role=role, entity_type=kind, entity_name=name, position=position, is_primary=False)


async def _seed(vid, specs):
    async with session_scope() as session:
        events = []
        for minute, event_type, entities, *message in specs:
            event = EventRecord(
                vcenter_id=vid, occurred_at=_at(minute), event_type=event_type,
                vmware_key=next(_KEYS), entity_moid="vm-primary", entity_name="Primary VM",
                message=message[0] if message else "",
                entities=[EventEntity(vcenter_id=vid, **entity) for entity in entities],
            )
            session.add(event)
            events.append(event)
        await session.flush()
        return [e.id for e in events]


async def _view(client, **kwargs):
    response = await client.post("/api/incident-timeline/view", json={
        "from": T0.isoformat(), "to": _at(120).isoformat(), "sources": ["event"], **kwargs,
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_pdl_uses_saved_messages_and_the_requested_range(client):
    vid = await _vc()
    host_rows = [_entity(role="object", kind=None, name=None), _entity()]
    apd = [(1, APD, host_rows), (2, TIMEOUT, host_rows), (4, APD, host_rows)]
    await _seed(vid, apd)
    baseline = (await _view(client))["highlights"]["detected_patterns"]
    assert {d["pattern_id"] for d in baseline} == {"apd-repeated", "apd-timeout"}

    first, second, third, other, unknown_a, unknown_b = await _seed(vid, [
        (-310 / 60, PDL_SCSI, host_rows, "Device naa.a has been removed or is permanently inaccessible"),
        (-200 / 60, PDL_PSASTOR, host_rows, "Device naa.a has been removed or is permanently inaccessible"),
        (50 / 60, PDL_SCSI, host_rows, "Device naa.a has been removed or is permanently inaccessible"),
        (50 / 60, PDL_SCSI, host_rows, "Device naa.b has been removed or is permanently inaccessible"),
        (50 / 60, PDL_SCSI, host_rows, ""),
        (50 / 60, PDL_PSASTOR, host_rows, ""),
    ])
    all_detections = (await _view(client, **{"from": _at(-10).isoformat()}))["highlights"]["detected_patterns"]
    assert [d["event_ids"] for d in all_detections if d["device_id"] == "naa.a"] == [[third], [first, second]]
    detections = (await _view(client))["highlights"]["detected_patterns"]
    assert [d for d in detections if d["pattern_id"] != "pdl"] == baseline
    assert [(d["device_id"], d["event_ids"]) for d in detections if d["subject"] == "device"] == [
        (None, [unknown_a]), (None, [unknown_b]), ("naa.a", [second, third]), ("naa.b", [other]),
    ]


@pytest.mark.asyncio
async def test_pdl_uses_saved_argument_devices(client):
    """本文から ID が取れないとき、保存した引数のデバイス ID で分ける（Issue #570）。"""
    vid = await _vc()
    host_rows = [_entity(role="object", kind=None, name=None), _entity()]
    ids = await _seed(vid, [
        (1, PDL_SCSI, host_rows, "Gerät entfernt"),
        (1.1, PDL_PSASTOR, host_rows, "Gerät entfernt"),
        (1.2, PDL_SCSI, host_rows, "Gerät entfernt"),
    ])
    async with session_scope() as session:
        for event_id, device in zip(ids, ["naa.x", "naa.X", "naa.y"]):
            row = await session.get(EventRecord, event_id)
            row.arguments = {"1": device, "2": "ds1"}
    detections = (await _view(client))["highlights"]["detected_patterns"]
    assert sorted((d["device_id"], d["event_ids"]) for d in detections if d["subject"] == "device") == [
        ("naa.x", ids[:2]), ("naa.y", [ids[2]]),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pattern_id", "types", "minutes", "target", "level"),
    [
        ("host-conn-flapping", [LOST] * 3, [0, 30, 60], _entity(), "error"),
        ("host-reconnect-failed", [LOST, RECONNECT], [0, 30], _entity(), "error"),
        ("apd-timeout", [APD, TIMEOUT], [0, 10], _entity(), "critical"),
        ("apd-repeated", [APD] * 2, [0, 60], _entity(), "error"),
        ("nic-link-flapping", [LINK] * 3, [0, 15, 30], _entity(), "warning"),
        ("ha-failover", [HA, RESTART, "com.vmware.vc.ha.VmRestartedByHAEvent"], [0, 5, 30],
         _entity("domain-c1", "computeResource", "ClusterComputeResource"), "critical"),
        ("ha-failover", ["com.vmware.vc.HA.DasHostFailedEvent", RESTART], [0, 30],
         _entity("domain-c1", "computeResource", "ClusterComputeResource"), "critical"),
        ("vmotion-failures", [MIGRATE] * 3, [0, 30, 60], _entity(), "warning"),
    ],
)
async def test_builtin_event_pattern_detects_real_event_types(client, pattern_id, types, minutes, target, level):
    vid = await _vc()
    ids = await _seed(vid, [(m, t, [target]) for m, t in zip(minutes, types, strict=True)])
    highlights = (await _view(client, min_score=100))["highlights"]
    [detection] = highlights["detected_patterns"]
    assert highlights["detected_patterns_total"] == 1
    assert highlights["omitted_patterns"] == []
    assert detection["pattern_id"] == pattern_id
    assert detection["level"] == level
    assert detection["event_ids"] == ids
    assert detection["event_count"] == len(ids)
    assert detection["vcenter_id"] == str(vid) and detection["vcenter_name"] == "vc"
    assert detection["entity_moid"] == target["entity_moid"]
    assert detection["entity_name"] == target["entity_name"]
    assert detection["entity_type"] == target["entity_type"]
    assert datetime.fromisoformat(detection["first_utc"]) == _at(minutes[0])
    assert datetime.fromisoformat(detection["last_utc"]) == _at(minutes[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shape", [
        "object", "host", "managedObject", "untyped_host", "untyped_vm", "uppercase_prefix", "typed_vm",
        "object_and_named_host",
    ],
)
async def test_event_pattern_uses_eventex_shapes_from_plugin_api(client, shape):
    host = vim.HostSystem("host-1")
    events = {
        "object": vim.event.EventEx(objectId="host-1", objectType=vim.HostSystem),
        "host": vim.event.EventEx(host=vim.event.HostEventArgument(host=host)),
        "managedObject": vim.event.ExtendedEvent(managedObject=host),
        "untyped_host": vim.event.EventEx(objectId="host-1"),
        "untyped_vm": vim.event.EventEx(objectId="vm-1"),
        "uppercase_prefix": vim.event.EventEx(objectId="HOST-1"),
        "typed_vm": vim.event.EventEx(objectId="host-1", objectType=vim.VirtualMachine),
        "object_and_named_host": vim.event.EventEx(
            objectId="host-1", host=vim.event.HostEventArgument(host=host, name="esx01"),
        ),
    }
    rows = [asdict(row) for row in event_entities(events[shape])]
    if shape == "object_and_named_host":
        assert [(row["role"], row["entity_name"], row["entity_type"]) for row in rows] == [
            ("object", None, None), ("host", "esx01", "HostSystem"),
        ]
    vid = await _vc()
    await _seed(vid, [(0, APD, rows), (3, TIMEOUT, rows)])
    found = (await _view(client))["highlights"]["detected_patterns"]
    if shape in ("untyped_vm", "uppercase_prefix", "typed_vm"):
        assert found == []
    elif shape == "object_and_named_host":
        [detection] = found
        assert (detection["pattern_id"], detection["entity_name"], detection["entity_type"], detection["event_count"]) == (
            "apd-timeout", "esx01", "HostSystem", 2,
        )
        assert (await _view(client, entity="esx"))["highlights"]["detected_patterns"] == found
    else:
        assert len(rows) == 1
        assert [row["pattern_id"] for row in found] == ["apd-timeout"]
        assert found[0]["entity_name"] is None
        assert found[0]["entity_type"] == rows[0]["entity_type"]


@pytest.mark.asyncio
async def test_event_pattern_period_and_filters(client):
    vid, other = await _vc(), await _vc("other")
    async with session_scope() as session:
        session.add_all(
            EventRecord(
                vcenter_id=vid, occurred_at=_at(m), event_type=LOST, vmware_key=next(_KEYS),
                entity_moid="host-legacy", entity_name="旧ホスト", entity_type="HostSystem",
            )
            for m in (2, 3, 4)
        )
    ids = await _seed(vid, [
        (-61, LOST, [_entity()]), (-60, LOST, [_entity(name="Old")]), (-25, LOST, [_entity(name="Old")]),
        (0, LOST, [_entity(), _entity(role="object")]), (120, LOST, [_entity()]),
        (-50, LOST, [_entity("host-past")]), (-45, LOST, [_entity("host-past")]),
        (-40, LOST, [_entity("host-past")]),
        *[(m, LOST, [_entity(None), _entity("", role="object")]) for m in (2, 4, 5)],
        (6, LOST, [_entity("host-sparse")]), (7, LOST, [_entity("host-other")]),
        (8, LOST, [_entity("host-sparse")]),
        (6, LOST, [_entity("host-late")]), (65, RECONNECT, [_entity("host-late")]),
        (8, TIMEOUT, [_entity("host-reversed")]), (9, APD, [_entity("host-reversed")]),
        (117, APD, [_entity("host-at-end")]), (120, TIMEOUT, [_entity("host-at-end")]),
        (20, APD, [_entity("host-collapsed")]), (20, APD, [_entity("host-collapsed")]),
        (20, LINK, [_entity("host-collapsed")]), (20, LINK, [_entity("host-collapsed")]),
        (25, LINK, [_entity("host-collapsed")]),
    ])
    await _seed(other, [(9, LOST, [_entity("host-sparse")])] + [(i, LOST, [_entity()]) for i in (0, 5, 10)])
    expected = (await _view(client, vcenter_id=str(vid)))["highlights"]["detected_patterns"]
    assert len(expected) == 1
    assert expected[0]["event_ids"] == ids[1:4]
    assert expected[0]["entity_name"] == "ESXi_One"
    assert (await _view(client, vcenter_id=str(vid)))["highlights"]["detected_patterns"] == expected
    assert (await _view(client, entity="xi_on", vcenter_id=str(vid)))["highlights"]["detected_patterns"] == expected
    assert (await _view(client, entity="Old", vcenter_id=str(vid)))["highlights"]["detected_patterns"] == []
    assert (await _view(client, entity="xi%on"))["highlights"]["detected_patterns"] == []
    by_moid = await _view(client, vcenter_id=str(vid), entity_moid="host-1", entity="missing")
    assert by_moid["highlights"]["detected_patterns"] == expected
    assert by_moid["items"] == []
    assert (await _view(client, sources=["alert"]))["highlights"]["detected_patterns"] == []
    unfiltered = (await _view(client))["highlights"]["detected_patterns"]
    assert [row["vcenter_name"] for row in unfiltered] == ["other", "vc"]


@pytest.mark.asyncio
async def test_event_pattern_sort_and_response_limits(client):
    v1 = await _vc("z-vc", uuid.UUID(int=1))
    v2 = await _vc("a-vc", uuid.UUID(int=2))
    for vid in (v1, v2):
        await _seed(vid, [
            (0, APD, [_entity()]), (5, TIMEOUT, [_entity()]),
            (2, APD, [_entity("host-02")]), (5, TIMEOUT, [_entity("host-02")]),
        ])
    ids = await _seed(v1, [(6 + i, LOST, [_entity()]) for i in range(21)])
    await _seed(v1, [(36, APD, [_entity()]), (46, APD, [_entity()])])
    await _seed(v1, [(m, LOST, [_entity("host-2")]) for m in (30, 38, 46)])
    await _seed(v1, [(m, LINK, [_entity(f"host-{i:02}")]) for i in range(30) for m in (50, 55, 60)])
    top = (await _view(client, item_limit=1))["highlights"]
    assert top["detected_patterns_total"] == 37
    assert len(top["detected_patterns"]) == 20
    assert [(d["pattern_id"], d["vcenter_id"], d["entity_moid"]) for d in top["detected_patterns"][:7]] == [
        ("apd-timeout", str(v1), "host-02"), ("apd-timeout", str(v1), "host-1"),
        ("apd-timeout", str(v2), "host-02"), ("apd-timeout", str(v2), "host-1"),
        ("apd-repeated", str(v1), "host-1"), ("host-conn-flapping", str(v1), "host-2"),
        ("host-conn-flapping", str(v1), "host-1"),
    ]
    assert top["detected_patterns"][6]["event_count"] == 21
    assert top["detected_patterns"][6]["event_ids"] == ids[:20]


@pytest.mark.asyncio
async def test_pdl_splits_vcenters_and_hosts_before_applying_the_response_limit(client):
    v1 = await _vc("vc-one", uuid.UUID(int=1))
    v2 = await _vc("vc-two", uuid.UUID(int=2))
    known_devices = [f"naa.d{i:02d}" for i in range(15)]
    first_ids = await _seed(v1, [
        *((1, PDL_PSASTOR, [_entity()], device) for device in reversed(known_devices)),
        (1, PDL_SCSI, [_entity()], ""),
        (1, PDL_PSASTOR, [_entity(role="object", kind=None)], ""),
        (1, PDL_SCSI, [_entity("host-2")], "naa.d00"),
        (1, PDL_SCSI, [_entity(role="vm")], "naa.outside"),
    ])
    second_ids = await _seed(v2, [
        *((1, PDL_SCSI, [_entity()], device) for device in known_devices[:3]),
        (1, PDL_PSASTOR, [_entity()], ""),
    ])
    highlights = (await _view(client))["highlights"]
    assert highlights["detected_patterns_total"] == 22
    assert [
        (d["vcenter_id"], d["entity_moid"], d["device_id"], d["event_ids"])
        for d in highlights["detected_patterns"]
    ] == [
        (str(v1), "host-1", None, [first_ids[15]]),
        (str(v1), "host-1", None, [first_ids[16]]),
        *((str(v1), "host-1", device, [event_id])
          for device, event_id in zip(known_devices, reversed(first_ids[:15]), strict=True)),
        (str(v1), "host-2", "naa.d00", [first_ids[17]]),
        (str(v2), "host-1", None, [second_ids[3]]),
        (str(v2), "host-1", "naa.d00", [second_ids[0]]),
    ]


@pytest.mark.asyncio
async def test_event_pattern_join_row_limit_omits_only_overflowing_pattern(client):
    vid = await _vc()
    # 5000 件 × 2 役割を読み、同じ対象の 5000 件にまとめる。
    await _seed(vid, [(1, LOST, [_entity(), _entity(role="object")])] * 5000)
    await _seed(vid, [(2, APD, [_entity()]), (3, TIMEOUT, [_entity()])])
    top = (await _view(client, min_score=100))["highlights"]
    assert top["omitted_patterns"] == []
    assert top["detected_patterns"][1]["event_count"] == 5000
    await _seed(vid, [(4, LOST, [_entity()])])
    top = (await _view(client, min_score=100))["highlights"]
    assert top["omitted_patterns"] == ["host-conn-flapping", "host-reconnect-failed"]
    assert [d["pattern_id"] for d in top["detected_patterns"]] == ["apd-timeout"]


@pytest.mark.asyncio
async def test_event_patterns_catalog_is_viewer_read_only(viewer_client, anon_client):
    url = "/api/event-patterns"
    response = await viewer_client.get(url)
    assert response.status_code == 200
    patterns = response.json()
    assert [p["id"] for p in patterns] == [
        "host-conn-flapping", "host-reconnect-failed", "apd-timeout",
        "apd-repeated", "nic-link-flapping", "ha-failover", "vmotion-failures",
        "pdl",
    ]
    assert patterns[0] == {
        "id": "host-conn-flapping", "title": "ホストの切断の繰り返し", "description": patterns[0]["description"],
        "level": "error", "kind": "repeat", "steps": [{"event_types": [LOST]}],
        "within_minutes": 60, "min_count": 3, "subject": None,
    }
    assert patterns[0]["description"]
    assert patterns[2]["steps"] == [{"event_types": [APD]}, {"event_types": [TIMEOUT]}]
    assert patterns[2]["min_count"] is None
    pdl = patterns[-1]
    assert (pdl["kind"], pdl["subject"], pdl["within_minutes"], pdl["min_count"]) == (
        "occurrence", "device", 5, None,
    )
    assert pdl["steps"] == [{"event_types": [PDL_PSASTOR, PDL_SCSI]}]
    assert (await viewer_client.post(url, json={})).status_code == 405
    assert (await anon_client.get(url)).status_code == 401


def _pdl_message(device):
    return f"Device {device} has been removed or is permanently inaccessible"


def _rows(highlights):
    return [
        (row["kind"], row["group"]["scope"]["device_id"] if row["kind"] == "group" else row["detection"]["entity_moid"])
        for row in highlights["detected_pattern_rows"]
    ]


@pytest.mark.asyncio
async def test_pdl_on_sixteen_hosts_is_one_row_and_leaves_room_for_other_patterns(client):
    vid = await _vc("vc-group")
    hosts = [f"host-{i:02}" for i in range(16)]
    pdl_ids = await _seed(vid, [
        (1 + i / 10, PDL_SCSI, [_entity(host, name=f"esx-{host}")], _pdl_message("naa.600A"))
        for i, host in enumerate(hosts)
    ])
    # ほかのパターンの検知 10 件（APD のタイムアウト。PDL より古い）。
    await _seed(vid, [
        spec for i in range(10)
        for spec in ((-30, APD, [_entity(f"host-a{i}")]), (-25, TIMEOUT, [_entity(f"host-a{i}")]))
    ])
    highlights = (await _view(client, **{"from": _at(-60).isoformat()}))["highlights"]

    # 今の項目は変えない（16 + 10 = 26 件のうち 20 件）。
    assert highlights["detected_patterns_total"] == 26
    assert len(highlights["detected_patterns"]) == 20
    assert [d["pattern_id"] for d in highlights["detected_patterns"]][:16] == ["pdl"] * 16

    assert highlights["detected_pattern_rows_total"] == 11
    rows = highlights["detected_pattern_rows"]
    assert [row["kind"] for row in rows] == ["group"] + ["detection"] * 10
    group = rows[0]["group"]
    assert group["pattern_id"] == "pdl"
    assert group["title"] == "デバイスの恒久的な喪失（PDL）"
    assert group["level"] == "critical"
    assert (group["vcenter_id"], group["vcenter_name"]) == (str(vid), "vc-group")
    # 表示は代表のメンバーの元の大小文字（まとめる鍵だけ小文字）。
    assert group["scope"] == {"kind": "device", "moid": None, "name": None, "device_id": "naa.600A"}
    assert group["host_count"] == 16
    assert group["event_count"] == 16
    assert group["members_total"] == 16
    assert len(group["group_id"]) == 16
    assert group["first_utc"] == "2026-03-22T00:01:00Z"
    assert group["last_utc"] == "2026-03-22T00:02:30Z"
    # メンバーは今の検知と同じ形で、ホストごとの検知をたどれる。
    member_by_host = {m["entity_moid"]: m for m in group["members"]}
    assert set(member_by_host) == set(hosts)
    assert member_by_host["host-00"]["event_ids"] == [pdl_ids[0]]
    assert member_by_host["host-00"]["device_id"] == "naa.600A"
    assert member_by_host["host-00"]["entity_name"] == "esx-host-00"
    assert member_by_host["host-00"]["vcenter_name"] == "vc-group"
    assert {row["detection"]["pattern_id"] for row in rows[1:]} == {"apd-timeout"}


@pytest.mark.asyncio
async def test_pattern_rows_limits_and_local_devices(client):
    vid = await _vc("vc-limit")
    # 同じ eui のデバイスの PDL が 55 台。メンバーは 50 件まで、総数を添える。
    await _seed(vid, [
        (1, PDL_PSASTOR, [_entity(f"host-g{i:02}")], _pdl_message("eui.0011")) for i in range(55)
    ])
    # mpx. のデバイス ID はホストをまたいで同じ名前になりうるので、デバイスではまとめない（25 台）。
    # クラスタの関係が無いので、クラスタにも落ちない。
    await _seed(vid, [
        (1, PDL_SCSI, [_entity(f"host-m{i:02}")], _pdl_message("mpx.vmhba1:C0:T0:L0")) for i in range(25)
    ])
    highlights = (await _view(client))["highlights"]
    assert highlights["detected_patterns_total"] == 80
    assert highlights["detected_pattern_rows_total"] == 26
    rows = highlights["detected_pattern_rows"]
    assert len(rows) == 20
    groups = [row["group"] for row in rows if row["kind"] == "group"]
    assert len(groups) == 1
    assert (groups[0]["host_count"], groups[0]["members_total"], len(groups[0]["members"])) == (55, 55, 50)
    singles = [row["detection"] for row in rows if row["kind"] == "detection"]
    assert {d["device_id"] for d in singles} == {"mpx.vmhba1:C0:T0:L0"}


@pytest.mark.asyncio
async def test_group_member_event_ids_are_capped_but_counted(client):
    vid = await _vc()
    # 同じホストで 5 分以内に 25 件の PDL（1 件の検知）と、別のホストの 1 件。
    ids = await _seed(vid, [(1 + i / 10, PDL_SCSI, [_entity("host-1")], _pdl_message("naa.1")) for i in range(25)])
    await _seed(vid, [(2, PDL_SCSI, [_entity("host-2")], _pdl_message("naa.1"))])
    [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
    group = row["group"]
    assert group["event_count"] == 26
    [member] = [m for m in group["members"] if m["entity_moid"] == "host-1"]
    assert (member["event_count"], member["event_ids"]) == (25, ids[:20])


@pytest.mark.asyncio
async def test_pattern_rows_do_not_cross_vcenters_and_follow_name_filter(client):
    v1 = await _vc("vc-one", uuid.UUID(int=1))
    v2 = await _vc("vc-two", uuid.UUID(int=2))
    for vid in (v1, v2):
        await _seed(vid, [(1, PDL_SCSI, [_entity("host-1", name="esx-a")], _pdl_message("naa.1"))])
    highlights = (await _view(client))["highlights"]
    assert _rows(highlights) == [("detection", "host-1"), ("detection", "host-1")]
    await _seed(v1, [(2, PDL_SCSI, [_entity("host-2", name="esx-b")], _pdl_message("naa.1"))])
    highlights = (await _view(client))["highlights"]
    assert sorted(_rows(highlights)) == [("detection", "host-1"), ("group", "naa.1")]
    # 名前で絞ったときは、落としたあとの検知をまとめる。
    filtered = (await _view(client, entity="esx-a"))["highlights"]
    assert _rows(filtered) == [("detection", "host-1"), ("detection", "host-1")]
    assert filtered["detected_pattern_rows_total"] == 2


@pytest.mark.asyncio
async def test_pattern_rows_are_null_when_events_are_not_collected(client):
    vid = await _vc()
    await _seed(vid, [(1, PDL_SCSI, [_entity()], _pdl_message("naa.1"))])
    highlights = (await _view(client, sources=["alert"]))["highlights"]
    assert highlights["detected_pattern_rows"] is None
    assert highlights["detected_pattern_rows_total"] is None


async def _inventory(vid, *, clusters, datastores=None, observed=(-60, -10, 0, 10, 20, 30), first_success=-60):
    """同期の状態・観測・関係（host_cluster と host_datastore）を -60 分から有効として保存する。"""
    async with session_scope() as session:
        session.add(InventorySyncState(vcenter_id=vid, first_success_at=_at(first_success)))
        session.add_all(InventorySyncRun(vcenter_id=vid, observed_at=_at(m)) for m in observed)
        for moid, name in {cluster: f"cl-{cluster}" for cluster in set(clusters.values())}.items():
            session.add(InventoryObject(
                vcenter_id=vid, moid=moid, entity_type="ClusterComputeResource", name=name, first_seen_at=_at(-60),
            ))
        for host, cluster in clusters.items():
            session.add(InventoryRelation(
                vcenter_id=vid, kind="host_cluster", child_moid=host, parent_moid=cluster, valid_from=_at(-60),
            ))
        for host, stores in (datastores or {}).items():
            for ds in stores:
                session.add(InventoryRelation(
                    vcenter_id=vid, kind="host_datastore", child_moid=host, parent_moid=ds, valid_from=_at(-60),
                ))
        for ds in sorted({ds for stores in (datastores or {}).values() for ds in stores}):
            session.add(InventoryObject(
                vcenter_id=vid, moid=ds, entity_type="Datastore", name=f"name-{ds}", first_seen_at=_at(-60),
            ))


def _flapping(host, start=0.0):
    return [(start + m, LOST, [_entity(host, name=f"esx-{host}")]) for m in (0, 5, 10)]


@pytest.mark.asyncio
async def test_cluster_pattern_rows_group_hosts_of_one_cluster(client):
    vid = await _vc("vc-cluster")
    clusters = {"host-1": "domain-c1", "host-2": "domain-c1", "host-3": "domain-c1", "host-4": "domain-c2"}
    await _inventory(vid, clusters=clusters)
    # host-5 はスタンドアロン。host-4 は別のクラスタで 1 台だけ。
    await _seed(vid, [spec for host in ("host-1", "host-2", "host-3", "host-4", "host-5") for spec in _flapping(host)])
    highlights = (await _view(client))["highlights"]

    assert highlights["detected_patterns_total"] == 5
    assert highlights["detected_pattern_rows_total"] == 3
    rows = highlights["detected_pattern_rows"]
    [group] = [row["group"] for row in rows if row["kind"] == "group"]
    assert group["pattern_id"] == "host-conn-flapping"
    assert group["scope"] == {"kind": "cluster", "moid": "domain-c1", "name": "cl-domain-c1", "device_id": None}
    assert group["host_count"] == 3
    assert {m["entity_moid"] for m in group["members"]} == {"host-1", "host-2", "host-3"}
    # 最も古いメンバーの first_utc（0 分）以前の最後の観測。観測の間は 10 分で、stale ではない。
    assert (group["relations_observed_at"], group["relations_status"]) == ("2026-03-22T00:00:00Z", "ok")
    assert group["relations_unobserved_hosts"] == 0
    # 切断はストレージのパターンではないので、候補のデータストアを出さない。
    assert group["candidate_datastores"] is None
    assert sorted(row["detection"]["entity_moid"] for row in rows if row["kind"] == "detection") == ["host-4", "host-5"]


@pytest.mark.asyncio
async def test_storage_rows_fall_back_to_the_cluster_with_candidate_datastores(client):
    vid = await _vc("vc-storage")
    await _inventory(
        vid, clusters={"host-1": "domain-c1", "host-2": "domain-c1", "host-3": "domain-c1"},
        datastores={"host-1": ["ds-a", "ds-b"], "host-2": ["ds-a", "ds-b", "ds-c"], "host-3": ["ds-b", "ds-a"]},
        # 観測が 0 分より前は -60 分だけ（間が空いた）。
        observed=(-60,),
    )
    await _seed(vid, [
        (1 + i, PDL_SCSI, [_entity(host)], _pdl_message("mpx.vmhba1:C0:T0:L0"))
        for i, host in enumerate(("host-1", "host-2", "host-3"))
    ])
    [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
    group = row["group"]
    assert group["scope"]["kind"] == "cluster"
    assert group["candidate_datastores"] == {
        "total": 2, "items": [{"moid": "ds-a", "name": "name-ds-a"}, {"moid": "ds-b", "name": "name-ds-b"}],
    }
    assert (group["relations_observed_at"], group["relations_status"]) == ("2026-03-21T23:00:00Z", "stale")


@pytest.mark.asyncio
async def test_device_groups_have_no_relation_fields_and_old_detections_stay_single(client):
    vid = await _vc("vc-device")
    # 同期の最初の成功は 30 分。それより前の切断は、関係があっても単独のまま。
    await _inventory(vid, clusters={"host-1": "domain-c1", "host-2": "domain-c1"}, first_success=30)
    await _seed(vid, [spec for host in ("host-1", "host-2") for spec in _flapping(host)])
    await _seed(vid, [(1 + i, PDL_SCSI, [_entity(host)], _pdl_message("naa.1")) for i, host in enumerate(("host-1", "host-2"))])
    rows = (await _view(client))["highlights"]["detected_pattern_rows"]
    [group] = [row["group"] for row in rows if row["kind"] == "group"]
    assert group["scope"]["kind"] == "device"
    assert (group["candidate_datastores"], group["relations_observed_at"], group["relations_status"]) == (None, None, None)
    assert group["relations_unobserved_hosts"] is None
    assert sorted(row["detection"]["pattern_id"] for row in rows if row["kind"] == "detection") == ["host-conn-flapping"] * 2


@pytest.mark.asyncio
async def test_apd_on_two_hosts_of_one_cluster_is_one_group(client):
    """受け入れ条件 1 の裏付け: デバイス ID の無い APD は、同じクラスタの 2 台で 1 つのまとまりになる。"""
    vid = await _vc("vc-apd")
    await _inventory(
        vid, clusters={"host-1": "domain-c1", "host-2": "domain-c1"},
        datastores={"host-1": ["ds-a"], "host-2": ["ds-a"]},
    )
    await _seed(vid, [
        spec for i, host in enumerate(("host-1", "host-2"))
        for spec in ((1 + i, APD, [_entity(host)]), (6 + i, TIMEOUT, [_entity(host)]))
    ])
    [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
    group = row["group"]
    assert (group["pattern_id"], group["host_count"]) == ("apd-timeout", 2)
    assert group["scope"] == {"kind": "cluster", "moid": "domain-c1", "name": "cl-domain-c1", "device_id": None}
    assert group["candidate_datastores"] == {"total": 1, "items": [{"moid": "ds-a", "name": "name-ds-a"}]}


@pytest.mark.asyncio
async def test_apd_with_the_same_device_groups_across_clusters_by_device(client):
    """受け入れ条件 1（クラスタをまたぐ場合）: 本文に同じ naa. の ID がある APD は、デバイスでまとまる（PR C）。"""
    vid = await _vc("vc-apd-device")
    await _inventory(vid, clusters={"host-1": "domain-c1", "host-2": "domain-c2"})
    message = "Device naa.600A0001 has entered the All Paths Down state."
    timeout = "Device naa.600a0001 has entered the All Paths Down Timeout state."
    await _seed(vid, [
        spec for i, host in enumerate(("host-1", "host-2"))
        for spec in ((1 + i, APD, [_entity(host)], message), (6 + i, TIMEOUT, [_entity(host)], timeout))
    ])
    view = (await _view(client))["highlights"]
    [row] = view["detected_pattern_rows"]
    group = row["group"]
    assert (group["pattern_id"], group["host_count"]) == ("apd-timeout", 2)
    assert group["scope"] == {"kind": "device", "moid": None, "name": None, "device_id": "naa.600A0001"}
    # デバイスでまとめたので、クラスタの関係の項目は無い。検知の device_id は今どおり PDL だけ。
    assert (group["candidate_datastores"], group["relations_status"]) == (None, None)
    assert {d["device_id"] for d in view["detected_patterns"]} == {None}
    assert {m["device_id"] for m in group["members"]} == {None}


@pytest.mark.asyncio
async def test_apd_with_only_a_local_device_still_groups_by_cluster(client):
    vid = await _vc("vc-apd-mpx")
    await _inventory(vid, clusters={"host-1": "domain-c1", "host-2": "domain-c1"})
    message = "Device mpx.vmhba32:C0:T0:L0 has entered the All Paths Down state."
    await _seed(vid, [
        spec for i, host in enumerate(("host-1", "host-2"))
        for spec in ((1 + i, APD, [_entity(host)], message), (6 + i, TIMEOUT, [_entity(host)], message))
    ])
    [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
    assert row["group"]["scope"]["kind"] == "cluster"
    assert row["group"]["scope"]["moid"] == "domain-c1"



@pytest.mark.asyncio
async def test_apd_alone_on_its_device_groups_by_cluster_with_a_host_without_an_id(client):
    """ESXi の版で本文の形式が混ざっても、同じクラスタの 2 台の APD は B2 のとおりクラスタでまとまる。"""
    vid = await _vc("vc-apd-mixed")
    await _inventory(vid, clusters={"host-1": "domain-c1", "host-2": "domain-c1"})
    with_id = "Device naa.600a0001 has entered the All Paths Down state."
    await _seed(vid, [
        (1, APD, [_entity("host-1")], with_id), (6, TIMEOUT, [_entity("host-1")], with_id),
        (2, APD, [_entity("host-2")], "All paths are down."), (7, TIMEOUT, [_entity("host-2")], "Timeout."),
    ])
    [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
    group = row["group"]
    assert (group["pattern_id"], group["host_count"]) == ("apd-timeout", 2)
    assert group["scope"] == {"kind": "cluster", "moid": "domain-c1", "name": "cl-domain-c1", "device_id": None}


# --- PR G: データストアと LUN の対応の表 ------------------------------------------------------------


@pytest.fixture
def mapping_now(monkeypatch):
    """対応の表の保持期間（既定 30 日）の始まりより後に検知があるよう、読み取りの「いま」を T0 の近くにする。"""
    monkeypatch.setattr(group_relations, "utcnow", lambda: _at(120))


async def _mapping(vid, rows, *, first_success=-60):
    """対応のジョブの最初の成功と、対応の行（要素・データストアの moid・名前）を -60 分から有効として保存する。"""
    async with session_scope() as session:
        session.add(InventoryStorageSyncState(
            vcenter_id=vid, mapping_first_success_at=_at(first_success), mapping_last_success_at=_at(first_success),
        ))
        session.add_all(
            InventoryDatastoreDevice(
                vcenter_id=vid, datastore_moid=moid, datastore_name=name, device_element=element,
                disk_name=element.rsplit("/", 1)[-1], valid_from=_at(-60), observed_at=_at(-60),
            )
            for element, moid, name in rows
        )


@pytest.mark.asyncio
async def test_shared_device_group_shows_its_datastores_on_the_card_only(client, mapping_now):
    """共有と分かったデバイスのまとまりに、データストアの名前を添える。調査資料の出力には入れない（6 章の決定）。"""
    vid = await _vc("vc-mapped-shared")
    await _inventory(vid, clusters={"host-1": "domain-c1", "host-2": "domain-c2"})
    await _mapping(vid, [("naa.600a", "datastore-7", "SharedVolume-7"), ("naa.600a", "datastore-8", "SharedVolume-8")])
    await _seed(vid, [(1 + i, PDL_SCSI, [_entity(host)], _pdl_message("naa.600A")) for i, host in enumerate(("host-1", "host-2"))])
    [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
    group = row["group"]
    assert group["scope"]["kind"] == "device"
    assert group["device_datastores"] == {
        "total": 2,
        "items": [{"moid": "datastore-7", "name": "SharedVolume-7"}, {"moid": "datastore-8", "name": "SharedVolume-8"}],
        "stale": False,
    }
    assert group["candidate_datastores"] is None
    body = {"from": T0.isoformat(), "to": _at(120).isoformat(), "sources": ["event"]}
    md = await client.post("/api/incident-timeline/export", params={"format": "md"}, json=body)
    assert md.status_code == 200, md.text
    assert "naa.600A" in md.text  # まとまり自体は出力に入る
    assert "SharedVolume" not in md.text and "datastore-7" not in md.text
    packed = await client.post("/api/incident-timeline/export", params={"format": "zip"}, json=body)
    assert packed.status_code == 200
    with zipfile.ZipFile(io.BytesIO(packed.content)) as archive:
        contents = b"".join(archive.read(name) for name in archive.namelist())
    assert b"naa.600A" in contents
    assert b"SharedVolume" not in contents and b"datastore-7" not in contents
    # 保存した結果（スナップショット）からの出力でも外す。保存した結果そのものには残る（画面で開くため）。
    sid = uuid.uuid4()
    async with session_scope() as session:
        session.add(IncidentTimelineManualSnapshot(
            id=sid, from_time=T0, to_time=_at(120), timestamp_utc=T0, created_at=_at(120),
            operator_note="note", result_payload=await _view(client),
        ))
    url = f"/api/incident-timeline/snapshots/manual/{sid}/export"
    for fmt in ("md", "zip"):
        saved = await client.get(url, params={"format": fmt})
        assert saved.status_code == 200, saved.text
        if fmt == "zip":
            with zipfile.ZipFile(io.BytesIO(saved.content)) as archive:
                data = b"".join(archive.read(name) for name in archive.namelist())
        else:
            data = saved.content
        assert b"naa.600A" in data
        assert b"SharedVolume" not in data and b"datastore-7" not in data
    detail = (await client.get(f"/api/incident-timeline/snapshots/manual/{sid}")).json()
    [saved_row] = detail["result"]["highlights"]["detected_pattern_rows"]
    assert saved_row["group"]["device_datastores"]["total"] == 2


@pytest.mark.asyncio
async def test_local_device_group_falls_to_the_cluster(client, mapping_now):
    """ホストで修飾した要素に当たったデバイスはローカル。デバイスでまとめず、同じクラスタでまとめる。"""
    vid = await _vc("vc-mapped-local")
    await _inventory(
        vid, clusters={"host-1": "domain-c1", "host-2": "domain-c1"},
        datastores={"host-1": ["ds-a"], "host-2": ["ds-a"]},
    )
    await _mapping(vid, [
        ("host-1/naa.600a", "datastore-l1", "local-1"), ("host-2/naa.600a", "datastore-l2", "local-2"),
    ])
    await _seed(vid, [(1 + i, PDL_SCSI, [_entity(host)], _pdl_message("naa.600a")) for i, host in enumerate(("host-1", "host-2"))])
    [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
    group = row["group"]
    assert group["scope"] == {"kind": "cluster", "moid": "domain-c1", "name": "cl-domain-c1", "device_id": None}
    assert group["device_datastores"] is None
    assert group["candidate_datastores"] == {"total": 1, "items": [{"moid": "ds-a", "name": "name-ds-a"}]}


@pytest.mark.asyncio
async def test_view_follows_a_classification_switch(client, mapping_now):
    """対応の行が共有からローカルへ、さらに行なしへ変わると、カードがデバイス → クラスタ → デバイス（名前なし）になる。"""
    vid = await _vc("vc-mapped-switch")
    await _inventory(vid, clusters={"host-1": "domain-c1", "host-2": "domain-c1"})
    await _mapping(vid, [("naa.600a", "datastore-7", "SharedVolume-7")])
    await _seed(vid, [(1 + i, PDL_SCSI, [_entity(host)], _pdl_message("naa.600a")) for i, host in enumerate(("host-1", "host-2"))])

    async def card():
        [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
        return row["group"]["scope"]["kind"], row["group"]["device_datastores"]

    assert await card() == (
        "device", {"total": 1, "items": [{"moid": "datastore-7", "name": "SharedVolume-7"}], "stale": False},
    )
    async with session_scope() as session:
        await session.execute(delete(InventoryDatastoreDevice).where(InventoryDatastoreDevice.vcenter_id == vid))
        session.add_all(
            InventoryDatastoreDevice(
                vcenter_id=vid, datastore_moid=f"datastore-{host}", datastore_name=f"local-{host}",
                device_element=f"{host}/naa.600a", disk_name="naa.600a", valid_from=_at(-60), observed_at=_at(-60),
            )
            for host in ("host-1", "host-2")
        )
    assert await card() == ("cluster", None)
    async with session_scope() as session:
        await session.execute(delete(InventoryDatastoreDevice).where(InventoryDatastoreDevice.vcenter_id == vid))
    assert await card() == ("device", None)


@pytest.mark.asyncio
async def test_view_is_returned_when_the_grouping_reads_fail(client, mapping_now, monkeypatch):
    """まとめ方の材料（対応の表・クラスタの関係）が読めなくても、ビュー全体は返す（読めた分でまとめる）。"""
    vid = await _vc("vc-mapped-broken")
    await _inventory(vid, clusters={"host-1": "domain-c1", "host-2": "domain-c1"})
    await _mapping(vid, [("host-1/naa.600a", "datastore-1", "local-1"), ("host-2/naa.600a", "datastore-2", "local-2")])
    await _seed(vid, [(1 + i, PDL_SCSI, [_entity(host)], _pdl_message("naa.600a")) for i, host in enumerate(("host-1", "host-2"))])

    async def broken(*args, **kwargs):
        raise RuntimeError("secret")

    monkeypatch.setattr(group_relations, "_read_device_mapping", broken)
    [row] = (await _view(client))["highlights"]["detected_pattern_rows"]
    # 対応の表が読めないので接頭辞の規則（naa. は共有）で、デバイスでまとめる。名前は出さない。
    assert (row["group"]["scope"]["kind"], row["group"]["device_datastores"]) == ("device", None)
    monkeypatch.setattr(group_relations, "_read_clusters", broken)
    rows = (await _view(client))["highlights"]["detected_pattern_rows"]
    assert [r["kind"] for r in rows] == ["group"]
