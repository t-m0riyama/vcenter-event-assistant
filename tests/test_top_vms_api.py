"""ホストと VM のピークを、SQLite と PostgreSQL の HTTP API で確かめる。"""

import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import event

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import (
    InventoryObject,
    InventoryRelation,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.inventory_impact import vm_host_intervals

pytestmark = pytest.mark.parametrize(
    "incident_db", ["sqlite", "postgres"], indirect=True
)

TOP_VMS = "/api/inventory/top-vms"
HOST = "host-1"
READY = "vm.cpu.ready_pct"
DISK = "vm.disk.latency_ms"
START = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)
END = START + timedelta(hours=1)


def at(seconds):
    return START + timedelta(seconds=seconds)


def obj(vc, moid, kind="VirtualMachine", name=""):
    return InventoryObject(
        vcenter_id=vc, moid=moid, entity_type=kind, name=name, first_seen_at=at(-600)
    )


def relation(vc, vm, start=-600, end=None, *, host=HOST, kind="vm_host"):
    return InventoryRelation(
        vcenter_id=vc,
        kind=kind,
        child_moid=vm,
        parent_moid=host,
        valid_from=at(start),
        valid_to=at(end) if end is not None else None,
    )


def point(vc, moid, seconds, value, *, key=READY, name="", kind="VirtualMachine"):
    return MetricSample(
        vcenter_id=vc,
        sampled_at=at(seconds),
        entity_type=kind,
        entity_moid=moid,
        entity_name=name,
        metric_key=key,
        value=value,
    )


async def add_center(session, name):
    center = VCenter(name=name, host=f"{name}.example", username="u", password="p")
    session.add(center)
    await session.flush()
    return center.id


@pytest.fixture
async def centers(incident_db):
    async with session_scope() as session:
        vc = await add_center(session, "primary")
        other = await add_center(session, "secondary")
        session.add_all([obj(vc, HOST, "HostSystem"), obj(vc, "host-2", "HostSystem")])
    return vc, other


@pytest.fixture
async def peak_queries(incident_db):
    async with session_scope() as session:
        engine = session.get_bind()
    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "row_number()" in statement:
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield engine.dialect.name, queries
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def assert_earliest_peak_order(query):
    # DB がたまたま古い点から読んでも、時刻の指定を外したことを検出する。
    assert re.search(
        r"ORDER BY metric_samples\.value DESC, metric_samples\.sampled_at(?: ASC)?\)",
        query,
    )


def params(vc, host=HOST, **overrides):
    return {
        "vcenter_id": str(vc),
        "host_moid": host,
        "from": START.isoformat(),
        "to": END.isoformat(),
        **overrides,
    }


async def top(client, vc, host=HOST, **overrides):
    response = await client.get(TOP_VMS, params=params(vc, host, **overrides))
    assert response.status_code == 200, response.text
    return response.json()


def vm_peak(moid, name, value, seconds, points):
    return {
        "vm_moid": moid,
        "name": name,
        "peak_value": value,
        "peak_at_utc": at(seconds).isoformat().replace("+00:00", "Z"),
        "points": points,
    }


def host_peak(key, value, seconds):
    return {
        "metric_key": key,
        "peak_value": value,
        "peak_at_utc": at(seconds).isoformat().replace("+00:00", "Z"),
    }


async def test_vm_host_intervals_overlap(centers):
    vc, other = centers
    async with session_scope() as session:
        session.add_all(
            [
                relation(vc, "vm-ends-at-start", -60, 0),
                relation(vc, "vm-starts-at-end", 3600),
                relation(vc, "vm-empty-interval", 100, 100),
                relation(vc, "vm-left", -90, 100),
                relation(vc, "vm-present", 0),
                relation(vc, "vm-right", 50, 3700),
                relation(vc, "vm-other-host", host="host-2"),
                relation(vc, "vm-other-kind", kind="vm_datastore"),
                relation(other, "vm-other-center"),
            ]
        )
        await session.flush()
        nepal = timezone(timedelta(hours=5, minutes=45))
        rows = await session.execute(
            vm_host_intervals(vc, HOST, START.astimezone(nepal), END)
        )
        assert {
            (moid, as_utc(start), as_utc(end) if end is not None else None)
            for moid, start, end in rows
        } == {
            ("vm-left", at(-90), at(100)),
            ("vm-present", START, None),
            ("vm-right", at(50), at(3700)),
        }


async def test_vm_host_intervals_empty_range_needs_no_table(centers):
    vc, _ = centers
    async with session_scope() as session:
        for start in (at(20), at(21)):
            intervals = vm_host_intervals(vc, HOST, start, at(20))
            assert intervals.get_final_froms() == []
            assert (await session.execute(intervals)).all() == []


async def test_top_vms_counts_only_time_on_host(client, centers):
    vc, _ = centers
    async with session_scope() as session:
        session.add_all(
            [
                relation(vc, "vm-moves", -600, 1800),
                relation(vc, "vm-moves", 1800, host="host-2"),
                relation(vc, "vm-arrives", 30),
                relation(vc, "vm-returns", -600, 100),
                relation(vc, "vm-returns", 200, 300),
                # 重なる確定区間があっても、同じ点を二重に数えない。
                relation(vc, "vm-returns", 225, 275),
                point(vc, "vm-moves", -1, 99),
                point(vc, "vm-moves", 0, 7),
                point(vc, "vm-moves", 1799, 6),
                point(vc, "vm-moves", 1800, 98),
                point(vc, "vm-moves", 1801, 97),
                point(vc, "vm-arrives", 29, 96),
                point(vc, "vm-arrives", 30, 5),
                point(vc, "vm-arrives", 3600, 95),
                point(vc, "vm-returns", 50, 1),
                point(vc, "vm-returns", 150, 94),
                point(vc, "vm-returns", 250, 3),
            ]
        )

    # 01:30 が二度現れる日に、両端のオフセットを区別する。
    body = await top(
        client,
        vc,
        **{"from": "2026-11-01T01:30:00-04:00", "to": "2026-11-01T01:30:00-05:00"},
    )
    assert body == {
        "host_moid": HOST,
        "is_host": True,
        "host_peaks": [],
        "metrics": [
            {
                "metric_key": READY,
                "vms": [
                    vm_peak("vm-moves", "vm-moves", 7, 0, 2),
                    vm_peak("vm-arrives", "vm-arrives", 5, 30, 1),
                    vm_peak("vm-returns", "vm-returns", 3, 250, 2),
                ],
            }
        ],
    }
    body = await top(client, vc, "host-2")
    assert body["metrics"] == [
        {
            "metric_key": READY,
            "vms": [
                vm_peak("vm-moves", "vm-moves", 98, 1800, 2),
            ],
        }
    ]


async def test_top_vms_filters_rows_and_resolves_names(client, centers):
    vc, other = centers
    async with session_scope() as session:
        session.add_all(
            [
                obj(vc, "vm-inventory", name="inventory name"),
                obj(vc, "vm-blank"),
                obj(other, "vm-missing", name="another vCenter's name"),
                relation(vc, "vm-inventory"),
                relation(vc, "vm-blank"),
                relation(vc, "vm-missing"),
                relation(other, "vm-in-other-center"),
                relation(vc, "vm-on-other-host", host="host-2"),
                relation(vc, "vm-wrong-kind", kind="vm_datastore"),
                point(vc, "vm-inventory", 300, 10, name="sample name"),
                point(vc, "vm-blank", 300, 8),
                point(vc, "vm-blank", 200, 7, name="z older sample name"),
                point(vc, "vm-blank", 400, 4, key=DISK, name="A disk sample name"),
                point(
                    vc, "vm-blank", 3600, 100, name="zz outside the requested period"
                ),
                point(vc, "vm-missing", 300, 6),
                point(vc, "vm-missing", 301, 100, kind="HostSystem"),
                point(vc, "vm-missing", 300, 100, key="host.cpu.ready_pct"),
                point(vc, "vm-missing", 300, 100, key="VM.cpu.ready_pct"),
                point(vc, "vm-missing", 300, 100, key="vmx.cpu.ready_pct"),
                point(
                    vc, "vm-missing", 300, 100, key="vm.custom", name="untracked name"
                ),
                point(other, "vm-missing", 300, 100),
                point(vc, "vm-in-other-center", 300, 100),
                point(vc, "vm-on-other-host", 300, 100),
                point(vc, "vm-wrong-kind", 300, 100),
            ]
        )

    body = await top(client, vc)
    assert body["metrics"] == [
        {
            "metric_key": READY,
            "vms": [
                vm_peak("vm-inventory", "inventory name", 10, 300, 1),
                vm_peak("vm-blank", "z older sample name", 8, 300, 2),
                vm_peak("vm-missing", "vm-missing", 6, 300, 1),
            ],
        },
        {
            "metric_key": DISK,
            "vms": [vm_peak("vm-blank", "z older sample name", 4, 400, 1)],
        },
    ]


async def test_top_vms_ignores_zero_values(client, centers):
    """0 の行は、一覧・点の数・ピークのどれにも入らない。ホストのピークは 0 も返す。"""
    vc, _ = centers
    async with session_scope() as session:
        session.add_all(
            [
                relation(vc, "vm-busy"),
                relation(vc, "vm-idle"),
                point(vc, "vm-busy", 100, 0),
                point(vc, "vm-busy", 200, 3),
                point(vc, "vm-busy", 300, 0),
                point(vc, "vm-busy", 400, 2),
                point(vc, "vm-idle", 100, 0),
                # すべて 0 の指標は出さない。
                point(vc, "vm-busy", 100, 0, key=DISK),
                point(vc, "vm-idle", 100, 0, key=DISK),
                point(vc, HOST, 100, 0, key="host.disk.max_latency_ms", kind="HostSystem"),
            ]
        )

    body = await top(client, vc, limit=20)
    assert body["metrics"] == [
        {"metric_key": READY, "vms": [vm_peak("vm-busy", "vm-busy", 3, 200, 2)]}
    ]
    assert body["host_peaks"] == [host_peak("host.disk.max_latency_ms", 0, 100)]


async def test_top_vms_peak_time_is_earliest_tie_on_host(client, centers):
    """同じ最大値が離れていた間や期間の外、別の種類の行にもあるとき、所属中の最も早い時刻を返す。"""
    vc, other = centers
    async with session_scope() as session:
        session.add_all(
            [
                relation(vc, "vm-returns", -600, 100),
                relation(vc, "vm-returns", 100, 300, host="host-2"),
                relation(vc, "vm-returns", 300),
                # 重なる区間があっても、時刻の候補は増えない。
                relation(vc, "vm-returns", 350, 900),
                point(vc, "vm-returns", -1, 9),
                point(vc, "vm-returns", 50, 4),
                point(vc, "vm-returns", 60, 9, kind="HostSystem"),
                point(vc, "vm-returns", 70, 9, key=DISK),
                point(other, "vm-returns", 80, 9),
                point(vc, "vm-returns", 200, 9),
                point(vc, "vm-returns", 500, 9),
                point(vc, "vm-returns", 400, 9),
            ]
        )

    body = await top(client, vc)
    assert body["metrics"] == [
        {
            "metric_key": READY,
            "vms": [vm_peak("vm-returns", "vm-returns", 9, 400, 3)],
        },
        {
            "metric_key": DISK,
            "vms": [vm_peak("vm-returns", "vm-returns", 9, 70, 1)],
        },
    ]
    body = await top(client, vc, "host-2")
    assert body["metrics"] == [
        {"metric_key": READY, "vms": [vm_peak("vm-returns", "vm-returns", 9, 200, 1)]}
    ]


async def test_top_vms_name_comes_from_metrics_outside_the_top(client, centers):
    """上位に入らない指標の行からも名前を選び、所属中でない行の名前は使わない。"""
    vc, _ = centers
    async with session_scope() as session:
        session.add_all(
            [
                relation(vc, "vm-a", 0, 1800),
                relation(vc, "vm-b"),
                point(vc, "vm-a", 100, 10, name="a name"),
                point(vc, "vm-a", 100, 1, key=DISK, name="b name"),
                point(vc, "vm-a", 2000, 1, key=DISK, name="z name after leaving"),
                point(vc, "vm-b", 100, 5),
                point(vc, "vm-b", 100, 5, key=DISK),
            ]
        )

    body = await top(client, vc, limit=1)
    assert body["metrics"] == [
        {"metric_key": READY, "vms": [vm_peak("vm-a", "b name", 10, 100, 1)]},
        {"metric_key": DISK, "vms": [vm_peak("vm-b", "vm-b", 5, 100, 1)]},
    ]


async def test_top_vms_ranks_and_limits_each_metric(client, centers, peak_queries):
    vc, _ = centers
    regular = [f"vm-{i:02}" for i in range(21)]
    async with session_scope() as session:
        session.add_all([relation(vc, vm) for vm in [*regular, "vm-a", "vm-Z"]])
        for i, moid in enumerate(regular):
            session.add_all(
                [point(vc, moid, 100, 40 - i), point(vc, moid, 100, i, key=DISK)]
            )
        session.add_all(
            [
                point(vc, "vm-a", 100, 100),
                point(vc, "vm-Z", 600, 100),
                point(vc, "vm-Z", 500, 100),
                point(vc, "vm-Z", 700, 1),
            ]
        )

    body = await top(client, vc)
    assert [m["metric_key"] for m in body["metrics"]] == [READY, DISK]
    ready, disk = (metric["vms"] for metric in body["metrics"])
    assert [vm["vm_moid"] for vm in ready] == ["vm-Z", "vm-a", *regular[:3]]
    assert ready[0] == vm_peak("vm-Z", "vm-Z", 100, 500, 3)
    assert [vm["vm_moid"] for vm in disk] == regular[:-6:-1]

    dialect, queries = peak_queries
    vm_query = next(query for query in queries if "vm_rank" in query)
    assert_earliest_peak_order(vm_query)
    collation = "C" if dialect == "postgresql" else "BINARY"
    # 既定の照合順序とたまたま同じ環境でも、同点を切る順序の指定を確かめる。
    assert re.search(
        rf'\.peak_value DESC, \w+\.vm_moid COLLATE "?{collation}"?(?: ASC)?\)', vm_query
    )

    body = await top(client, vc, limit=1)
    assert [[vm["vm_moid"] for vm in m["vms"]] for m in body["metrics"]] == [
        ["vm-Z"],
        [regular[-1]],
    ]
    body = await top(client, vc, limit=20)
    assert [[vm["vm_moid"] for vm in m["vms"]] for m in body["metrics"]] == [
        ["vm-Z", "vm-a", *regular[:18]],
        regular[:0:-1],
    ]
    for limit in (0, 21):
        response = await client.get(TOP_VMS, params=params(vc, limit=limit))
        assert response.status_code == 422


async def test_top_vms_host_peaks_use_only_requested_host_and_period(
    client, centers, peak_queries
):
    vc, other = centers
    usage = "host.cpu.usage_pct"
    memory = "host.mem.state"
    ready = "host.cpu.ready_pct"
    disk = "host.disk.max_latency_ms"
    async with session_scope() as session:
        session.add_all(
            [
                point(center, host, seconds, value, key=key, kind=kind)
                for center, host, seconds, value, key, kind in [
                    (vc, HOST, 600, 90, usage, "HostSystem"),
                    (vc, HOST, 0, 90, usage, "HostSystem"),
                    (vc, HOST, 900, 30, usage, "HostSystem"),
                    (vc, HOST, -1, 100, usage, "HostSystem"),
                    (vc, HOST, 3600, 100, usage, "HostSystem"),
                    (vc, HOST, 300, 100, usage, "VirtualMachine"),
                    (vc, "host-2", 300, 100, usage, "HostSystem"),
                    (other, HOST, 300, 100, usage, "HostSystem"),
                    (vc, HOST, 1500, 3, memory, "HostSystem"),
                    (vc, HOST, 1800, 2, memory, "HostSystem"),
                    (vc, HOST, 3000, 12, ready, "HostSystem"),
                    (vc, HOST, 1500, 9, ready, "HostSystem"),
                    (vc, HOST, 3599, 23, disk, "HostSystem"),
                    (vc, HOST, 300, 100, "host.mem.usage_pct", "HostSystem"),
                    (vc, "host-2", 301, 0, disk, "HostSystem"),
                ]
            ]
        )

    # タイムゾーンなしの開始と 45 分ずれる終了も同じ UTC の範囲になる。
    body = await top(
        client, vc, **{"from": "2026-11-01T05:30:00", "to": "2026-11-01T12:15:00+05:45"}
    )
    assert body["is_host"] is True
    assert body["metrics"] == []
    assert body["host_peaks"] == [
        host_peak(ready, 12, 3000),
        host_peak(usage, 90, 0),
        host_peak(disk, 23, 3599),
        host_peak(memory, 3, 1500),
    ]
    _, queries = peak_queries
    assert_earliest_peak_order(
        next(query for query in queries if "vm_rank" not in query)
    )
    body = await top(client, vc, "host-2")
    assert body["metrics"] == []
    assert body["host_peaks"] == [host_peak(usage, 100, 300), host_peak(disk, 0, 301)]


async def test_top_vms_empty_for_non_hosts_and_hosts_without_samples(client, centers):
    vc, other = centers
    async with session_scope() as session:
        session.add_all([obj(vc, "vm-target"), obj(other, "vm-target", "HostSystem")])
        for moid in ("vm-target", "unknown"):
            session.add_all(
                [
                    relation(vc, "vm-guest", host=moid),
                    point(
                        vc, moid, 300, 90, key="host.cpu.usage_pct", kind="HostSystem"
                    ),
                ]
            )
        session.add(point(vc, "vm-guest", 300, 7))

    for moid in ("vm-target", "unknown"):
        assert await top(client, vc, moid) == {
            "host_moid": moid,
            "is_host": False,
            "host_peaks": [],
            "metrics": [],
        }
    assert await top(client, other) == {
        "host_moid": HOST,
        "is_host": False,
        "host_peaks": [],
        "metrics": [],
    }
    assert await top(client, vc) == {
        "host_moid": HOST,
        "is_host": True,
        "host_peaks": [],
        "metrics": [],
    }


async def test_top_vms_returns_404_for_unknown_vcenter(client, incident_db):
    response = await client.get(TOP_VMS, params=params(uuid4()))
    assert response.status_code == 404
    assert response.json() == {"detail": "vCenter not found"}


async def test_top_vms_validates_period(client, centers):
    vc, _ = centers
    for missing in ("from", "to"):
        query = params(vc)
        del query[missing]
        response = await client.get(TOP_VMS, params=query)
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["query", missing]
    # 文字列の大小ではなく、UTC に直した時刻の順序で判定する。
    response = await client.get(
        TOP_VMS,
        params=params(
            vc, **{"from": "2026-11-01T01:30:00-05:00", "to": "2026-11-01T05:30:00"}
        ),
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "from must not be after to"
    response = await client.get(
        TOP_VMS, params=params(vc, **{"from": "0001-01-01T00:00:00+01:00"})
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "from"]

    async with session_scope() as session:
        session.add_all(
            [
                relation(vc, "vm-guest"),
                point(vc, "vm-guest", 0, 7),
                point(vc, HOST, 0, 90, key="host.cpu.usage_pct", kind="HostSystem"),
            ]
        )
    assert await top(client, vc, to=START.isoformat()) == {
        "host_moid": HOST,
        "is_host": True,
        "host_peaks": [],
        "metrics": [],
    }


async def test_top_vms_viewer_and_anonymous_permissions(
    viewer_client, anon_client, centers
):
    vc, _ = centers
    assert (await viewer_client.get(TOP_VMS, params=params(vc))).status_code == 200
    assert (await anon_client.get(TOP_VMS, params=params(vc))).status_code == 401
