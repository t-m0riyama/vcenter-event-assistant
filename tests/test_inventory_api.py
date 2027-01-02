"""インベントリの影響範囲と収集状態の HTTP API を検証する。"""

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import event as sql_event
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.inventory import (
    InventoryObjectData,
    InventoryObservation,
)
from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import (
    EventEntity,
    EventRecord,
    InventoryConfigDiff,
    InventoryConfigState,
    InventoryDatastoreDevice,
    InventoryStorageSyncState,
    InventorySyncRun,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.main import create_app
from vcenter_event_assistant.services import storage_mapping
from vcenter_event_assistant.services.inventory import persist_inventory
from vcenter_event_assistant.services.inventory_impact import get_inventory_impact
from vcenter_event_assistant.settings import get_settings

IMPACT = "/api/inventory/impact"
CONFIG_DIFFS = "/api/inventory/config-diffs"
STATUS = "/api/inventory/status"
NOW = utcnow().replace(microsecond=0)
T0 = NOW - timedelta(hours=2)
T1 = T0 + timedelta(minutes=10)
T2 = T1 + timedelta(minutes=10)

OBJECTS = {
    "h1": InventoryObjectData("HostSystem", "esx-1"),
    "h2": InventoryObjectData("HostSystem", "esx-2"),
    "vm": InventoryObjectData("VirtualMachine", "guest"),
    "c1": InventoryObjectData("ClusterComputeResource", "cluster-1"),
    "c2": InventoryObjectData("ClusterComputeResource", "cluster-2"),
    "ds": InventoryObjectData("Datastore", "datastore"),
    "n1": InventoryObjectData("Network", "normal"),
    "n2": InventoryObjectData("DistributedVirtualPortgroup", "distributed"),
    "n3": InventoryObjectData("OpaqueNetwork", "opaque"),
}
RELATIONS = {
    ("vm_host", "vm", "h1"),
    ("host_cluster", "h1", "c1"),
    ("host_cluster", "h2", "c1"),
    ("vm_datastore", "vm", "ds"),
    ("host_datastore", "h1", "ds"),
    *{("vm_network", "vm", net) for net in ("n1", "n2", "n3")},
    *{("host_network", "h1", net) for net in ("n1", "n2", "n3")},
}


@pytest.fixture(params=["sqlite", "postgres"])
async def inventory_session(request, tmp_path):
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'inventory.db'}"
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            if request.param == "postgres":
                await conn.execute(text("DROP SCHEMA public CASCADE"))
                await conn.execute(text("CREATE SCHEMA public"))
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield session
    finally:
        await engine.dispose()


@pytest.fixture
def inventory_settings():
    return get_settings().model_copy(
        update={
            "auth_enabled": False,
            "event_retention_days": 7,
            "scheduler_enabled": True,
            "inventory_sync_enabled": False,
            "inventory_sync_interval_seconds": 600,
            "inventory_sync_timeout_seconds": 90,
        }
    )


@pytest.fixture
async def inventory_client(inventory_session, inventory_settings, open_client):
    app = create_app()

    async def session():
        yield inventory_session

    app.dependency_overrides[get_session] = session
    app.dependency_overrides[get_app_settings] = lambda: inventory_settings
    async with open_client(None, app=app) as client:
        yield client


async def add_center(session, name="inventory", *, enabled=True):
    center = VCenter(
        name=name, host="vc.example", username="u", password="p", is_enabled=enabled
    )
    session.add(center)
    await session.flush()
    return center.id


async def observe(session, vc, at, objects, relations, *, instance="vc"):
    await persist_inventory(
        session,
        vc,
        InventoryObservation(instance, objects, relations, set()),
        observed_at=at,
        started_at=at,
    )
    await session.flush()


async def event_entity(session, vc, at, moid, entity_type, *, key):
    session.add(
        EventRecord(
            vcenter_id=vc,
            occurred_at=at,
            event_type="VmEvent",
            vmware_key=key,
            entities=[
                EventEntity(
                    vcenter_id=vc,
                    entity_moid=moid,
                    entity_type=entity_type,
                    role="vm",
                    position=0,
                    is_primary=True,
                )
            ],
        )
    )
    await session.flush()


async def impact(client, vc, moid, at=None, **params):
    if at is not None:
        params["at"] = at.isoformat()
    return await client.get(
        IMPACT, params={"vcenter_id": str(vc), "entity_moid": moid, **params}
    )


def utc_field(body, key):
    return datetime.fromisoformat(body[key]) if body[key] is not None else None


def groups(body):
    return {
        group["relation"]: [item["moid"] for item in group["items"]]
        for group in body["groups"]
    }


async def test_inventory_impact_groups_by_target_type(
    inventory_client, inventory_session
):
    vc = await add_center(inventory_session)
    await observe(inventory_session, vc, T0, OBJECTS, RELATIONS)
    expected = {
        "h1": {
            "cluster": ["c1"],
            "vms": ["vm"],
            "datastores": ["ds"],
            "networks": ["n2", "n1", "n3"],
        },
        "vm": {
            "hosts": ["h1"],
            "cluster": ["c1"],
            "datastores": ["ds"],
            "networks": ["n2", "n1", "n3"],
        },
        "c1": {"hosts": ["h1", "h2"], "vms": ["vm"]},
        "ds": {"hosts": ["h1"], "vms": ["vm"]},
        **{net: {"hosts": ["h1"], "vms": ["vm"]} for net in ("n1", "n2", "n3")},
    }
    await event_entity(inventory_session, vc, T1, "vm", "Folder", key=1)
    for moid, expected_groups in expected.items():
        response = await impact(inventory_client, vc, moid, T0)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "ok"
        assert body["target"] == {
            "moid": moid,
            "entity_type": OBJECTS[moid].entity_type,
            "name": OBJECTS[moid].name,
        }
        assert groups(body) == expected_groups
        for group in body["groups"]:
            assert group["total"] == len(group["items"])
            for item in group["items"]:
                assert item == {
                    "moid": item["moid"],
                    "entity_type": OBJECTS[item["moid"]].entity_type,
                    "name": OBJECTS[item["moid"]].name,
                    "removed": False,
                }


async def test_inventory_impact_boundaries_ha_and_host_cluster_moves(
    inventory_client, inventory_session
):
    vc = await add_center(inventory_session)
    await observe(inventory_session, vc, T0, OBJECTS, RELATIONS)
    moved_vm = RELATIONS - {("vm_host", "vm", "h1")} | {("vm_host", "vm", "h2")}
    await observe(inventory_session, vc, T1, OBJECTS, moved_vm)
    moved_host = moved_vm - {("host_cluster", "h2", "c1")} | {
        ("host_cluster", "h2", "c2")
    }
    await observe(inventory_session, vc, T2, OBJECTS, moved_host)
    before_ha = T1 - timedelta(microseconds=1)
    assert groups((await impact(inventory_client, vc, "h1", T0)).json())["vms"] == [
        "vm"
    ]
    assert groups((await impact(inventory_client, vc, "h1", before_ha)).json())[
        "vms"
    ] == ["vm"]
    assert groups((await impact(inventory_client, vc, "h1", T1)).json())["vms"] == []
    assert groups((await impact(inventory_client, vc, "h2", T1)).json())["vms"] == [
        "vm"
    ]
    assert groups((await impact(inventory_client, vc, "vm", T1)).json())["cluster"] == [
        "c1"
    ]
    assert groups((await impact(inventory_client, vc, "vm", T2)).json())["cluster"] == [
        "c2"
    ]
    assert groups((await impact(inventory_client, vc, "c1", T1)).json())["vms"] == [
        "vm"
    ]
    assert groups((await impact(inventory_client, vc, "c1", T2)).json())["vms"] == []
    assert groups((await impact(inventory_client, vc, "c2", T2)).json()) == {
        "hosts": ["h2"],
        "vms": ["vm"],
    }


async def test_inventory_impact_status_precedence_and_observations(
    inventory_client, inventory_session
):
    session = inventory_session
    vc = await add_center(session)
    other = await add_center(session, "other")
    empty = await add_center(session, "empty")
    session.add(InventorySyncState(vcenter_id=other, last_error="failed"))
    await event_entity(session, vc, T1, "event-only", "Folder", key=1)
    await event_entity(session, vc, T0, "event-only", "HostSystem", key=2)
    await event_entity(session, other, T2, "event-only", "HostSystem", key=1)
    initial = {key: value for key, value in OBJECTS.items() if key != "h2"}
    await observe(session, vc, T0, initial, {("vm_host", "vm", "h1")})
    late = T0 + timedelta(hours=1)
    await observe(
        session,
        vc,
        late,
        {key: value for key, value in OBJECTS.items() if key != "h1"},
        {("vm_host", "vm", "h2")},
    )

    assert (await impact(inventory_client, uuid4(), "h1")).status_code == 404
    cases = [
        (vc, "event-only", T0 - timedelta(seconds=1), "unsupported_type"),
        (vc, "missing", T0 - timedelta(seconds=1), "not_recorded"),
        (vc, "missing", T0, "unknown_target"),
        (other, "event-only", T0, "not_recorded"),
        (empty, "h1", T0, "not_recorded"),
        (vc, "h2", T0 + timedelta(minutes=21), "absent_at_time"),
        (vc, "h2", late, "ok"),
        (vc, "h1", late, "absent_at_time"),
        (vc, "vm", T0 + timedelta(minutes=20), "ok"),
        (vc, "vm", T0 + timedelta(minutes=20, microseconds=1), "stale"),
    ]
    for center, moid, at, expected in cases:
        response = await impact(inventory_client, center, moid, at)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == expected, (moid, at, body)
        if expected in {"unsupported_type", "not_recorded", "unknown_target"}:
            assert body["groups"] == []
        if expected in {"absent_at_time", "stale"}:
            assert body["groups"]
            assert utc_field(body, "observed_before") == (late if at == late else T0)
            assert utc_field(body, "observed_after") == (None if at == late else late)
        if expected == "stale":
            assert groups(body)["hosts"] == ["h1"]
        if expected == "unsupported_type":
            assert body["target"] == {
                "moid": "event-only",
                "entity_type": "Folder",
                "name": "event-only",
            }

    await event_entity(session, vc, T1, "supported", "HostSystem", key=3)
    assert (await impact(inventory_client, vc, "supported", late)).json()[
        "status"
    ] == "unknown_target"
    run = await session.scalar(
        InventorySyncRun.__table__.select()
        .with_only_columns(InventorySyncRun.id)
        .where(
            InventorySyncRun.vcenter_id == vc,
            InventorySyncRun.observed_at == T0,
        )
    )
    await session.delete(await session.get(InventorySyncRun, run))
    await session.flush()
    missing_prev = (await impact(inventory_client, vc, "vm", T0)).json()
    assert missing_prev["status"] == "stale"
    assert missing_prev["observed_before"] is None
    assert utc_field(missing_prev, "observed_after") == late
    assert groups(missing_prev)["hosts"] == ["h1"]


async def test_inventory_impact_at_default_offset_and_future(
    inventory_client, inventory_session
):
    vc = await add_center(inventory_session)
    await observe(inventory_session, vc, T0, OBJECTS, RELATIONS)
    offset_time = T0.astimezone(timezone(timedelta(hours=9)))
    assert (
        utc_field((await impact(inventory_client, vc, "vm", offset_time)).json(), "at")
        == T0
    )

    before = utcnow()
    default = (await impact(inventory_client, vc, "vm")).json()
    assert before <= utc_field(default, "at") <= utcnow()
    before = utcnow()
    future = (await impact(inventory_client, vc, "vm", NOW + timedelta(days=2))).json()
    assert before <= utc_field(future, "at") <= utcnow()

    # 最初の成功直後に時計が戻っても、at を省いて直近の構成を参照できる。
    rollback_vc = await add_center(inventory_session, "rollback")
    last_success = NOW + timedelta(days=1)
    await observe(inventory_session, rollback_vc, last_success, OBJECTS, RELATIONS)
    rollback = (await impact(inventory_client, rollback_vc, "vm")).json()
    assert rollback["status"] == "ok"
    assert utc_field(rollback, "at") == last_success
    assert groups(rollback)["hosts"] == ["h1"]

    await observe(inventory_session, vc, last_success, OBJECTS, set())
    future = (await impact(inventory_client, vc, "vm", NOW + timedelta(days=2))).json()
    assert utc_field(future, "at") == last_success
    assert utc_field(future, "observed_before") == last_success
    assert groups(future)["hosts"] == []
    assert (
        await inventory_client.get(
            IMPACT,
            params={
                "vcenter_id": str(vc),
                "entity_moid": "vm",
                "at": "0001-01-01T00:00:00+01:00",
            },
        )
    ).status_code == 422


async def test_inventory_impact_group_and_change_limits(
    inventory_client, inventory_session
):
    vc = await add_center(inventory_session)
    mixed_names = {201: "B", 202: "A", 203: "z", 204: "a"}
    guests = {
        f"vm-{i:03}": InventoryObjectData("VirtualMachine", mixed_names.get(i, "b"))
        for i in reversed(range(205))
    }
    edges = {("vm_host", moid, "h1") for moid in guests}
    await observe(inventory_session, vc, T0, {"h1": OBJECTS["h1"]}, set())
    await observe(inventory_session, vc, T1, {"h1": OBJECTS["h1"], **guests}, edges)
    await observe(inventory_session, vc, T2, {"h1": OBJECTS["h1"]}, set())
    result = (
        await impact(
            inventory_client,
            vc,
            "h1",
            T1,
            **{"from": T0.isoformat(), "to": T2.isoformat()},
        )
    ).json()
    vms = next(group for group in result["groups"] if group["relation"] == "vms")
    assert vms["total"] == 205
    assert [item["moid"] for item in vms["items"]] == ["vm-202", "vm-204", "vm-201"] + [
        f"vm-{i:03}" for i in range(197)
    ]
    assert all(item["removed"] for item in vms["items"])
    changes = result["changes"]
    assert changes["total"] == 410
    assert len(changes["items"]) == 200
    assert all(
        utc_field(item, "at") == T1
        and item["action"] == "opened"
        and item["kind"] == "vm_host"
        for item in changes["items"]
    )


async def test_inventory_impact_changes_trim_retention_and_match_only_target(
    inventory_client, inventory_session
):
    vc = await add_center(inventory_session)
    old = NOW - timedelta(days=8)
    edges = {("vm_host", "vm", "h1"), ("host_cluster", "h2", "c2")}
    await observe(inventory_session, vc, old, OBJECTS, edges)
    await observe(inventory_session, vc, T0, OBJECTS, set())
    await observe(inventory_session, vc, T1, OBJECTS, {("vm_host", "vm", "h2")})
    before = utcnow() - timedelta(days=7)
    bounds = {
        "from": old.isoformat(),
        "to": T1.astimezone(timezone(timedelta(hours=9))).isoformat(),
    }
    body = (await impact(inventory_client, vc, "vm", T1, **bounds)).json()
    assert before <= utc_field(body, "recorded_since") <= utcnow() - timedelta(days=7)
    changes = body["changes"]
    assert changes["total"] == 2
    assert [
        (utc_field(row, "at"), row["kind"], row["action"], row["other"]["moid"])
        for row in changes["items"]
    ] == [(T0, "vm_host", "closed", "h1"), (T1, "vm_host", "opened", "h2")]
    clipped = (
        await impact(
            inventory_client, vc, "vm", T1, **{**bounds, "from": T0.isoformat()}
        )
    ).json()["changes"]
    assert clipped == {"total": 1, "items": [changes["items"][1]]}
    assert utc_field(clipped["items"][0], "at") == T1
    history = (await impact(inventory_client, vc, "vm", old)).json()
    assert history["status"] == "not_recorded"
    assert history["groups"] == []


async def test_inventory_impact_validates_query(inventory_client, inventory_session):
    vc = await add_center(inventory_session)
    assert (await impact(inventory_client, "invalid-uuid", "vm")).status_code == 422
    for bounds in (
        {"from": T0.isoformat()},
        {"to": T1.isoformat()},
        {"from": T1.isoformat(), "to": T0.isoformat()},
    ):
        response = await impact(inventory_client, vc, "vm", **bounds)
        assert response.status_code == 422, response.text
    equal = await impact(
        inventory_client, vc, "vm", **{"from": T0.isoformat(), "to": T0.isoformat()}
    )
    assert equal.status_code == 200
    assert equal.json()["changes"] == {"total": 0, "items": []}


async def test_inventory_impact_uses_moid_for_empty_names(
    inventory_client, inventory_session
):
    vc = await add_center(inventory_session)
    objects = {
        "h1": OBJECTS["h1"],
        "vm-a": InventoryObjectData("VirtualMachine", ""),
        "vm-b": InventoryObjectData("VirtualMachine", "before"),
    }
    edges = {("vm_host", "vm-a", "h1"), ("vm_host", "vm-b", "h1")}
    await observe(inventory_session, vc, T0, objects, edges)
    host = (await impact(inventory_client, vc, "h1", T0)).json()
    vms = next(group for group in host["groups"] if group["relation"] == "vms")
    assert [(item["moid"], item["name"]) for item in vms["items"]] == [
        ("vm-b", "before"),
        ("vm-a", "vm-a"),
    ]
    vm = (await impact(inventory_client, vc, "vm-a", T0)).json()
    assert vm["target"]["name"] == "vm-a"


async def test_inventory_impact_changes_skip_closures_from_previous_instance(
    inventory_client, inventory_session
):
    vc = await add_center(inventory_session)
    await observe(inventory_session, vc, T0, OBJECTS, {("vm_host", "vm", "h1")})
    await observe(
        inventory_session,
        vc,
        T1,
        OBJECTS,
        {("vm_host", "vm", "h2")},
        instance="replacement",
    )
    body = (
        await impact(
            inventory_client,
            vc,
            "vm",
            T1,
            **{"from": T0.isoformat(), "to": T1.isoformat()},
        )
    ).json()
    assert utc_field(body, "recorded_since") == T1
    assert body["changes"] == {"total": 0, "items": []}


async def test_inventory_status_returns_configuration_and_empty_vcenters(
    inventory_client, inventory_session
):
    vc = await add_center(inventory_session)
    empty = await add_center(inventory_session, "empty", enabled=False)
    inventory_session.add(
        InventorySyncState(
            vcenter_id=vc,
            instance_uuid="hidden",
            first_success_at=T0,
            last_started_at=T2,
            last_success_at=T1,
            last_failure_at=T2,
            last_error="failed",
            last_warning="count decreased",
            last_warning_at=T1,
            object_count=10,
            relation_count=7,
            config_instance_uuid="hidden-config",
            config_first_success_at=T0,
            config_last_started_at=T2,
            config_last_success_at=T1,
            config_last_failure_at=T2,
            config_last_error="config failed",
            config_last_warning="config warning",
            config_last_warning_at=T1,
            config_object_count=8,
            config_deferred_count=2,
            state_instance_uuid="hidden-state",
            state_first_success_at=T0,
            state_last_started_at=T2,
            state_last_success_at=T1,
            state_last_failure_at=T2,
            state_last_error="state failed",
            state_last_warning="state warning",
            state_last_warning_at=T1,
            state_object_count=6,
        )
    )
    await inventory_session.flush()
    response = await inventory_client.get(STATUS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert {
        key: body[key] for key in ("enabled", "interval_seconds", "timeout_seconds")
    } == {
        "enabled": False,
        "interval_seconds": 600,
        "timeout_seconds": 90,
    }
    assert body["config_enabled"] is False
    assert body["state_enabled"] is False
    missing, present = body["vcenters"]
    # マウントのジョブの列（Issue #562 の PR E1）は、記録が無いので null。
    # 値は tests/test_entity_state_api.py の test_inventory_status_returns_mount_columns が確かめる。
    mount_columns = {key for key in present if key.startswith("mount_")}
    assert mount_columns == {
        "mount_first_success_at", "mount_last_started_at", "mount_last_success_at", "mount_last_failure_at",
        "mount_last_error", "mount_last_warning", "mount_last_warning_at", "mount_object_count",
    }
    # 対応のジョブの列（Issue #562 の PR C）も、記録が無いので null。
    # 値は tests/test_entity_state_api.py の test_inventory_status_returns_mapping_columns が確かめる。
    mapping_columns = {key for key in present if key.startswith("mapping_")}
    assert mapping_columns == {
        "mapping_first_success_at", "mapping_last_started_at", "mapping_last_success_at",
        "mapping_last_failure_at", "mapping_last_error", "mapping_last_warning", "mapping_last_warning_at",
        "mapping_object_count",
    }
    # LUN とパスのジョブの列（Issue #562 の PR E2a）も、記録が無いので null。
    # 値は tests/test_entity_state_api.py の test_inventory_status_returns_paths_columns が確かめる。
    paths_columns = {key for key in present if key.startswith("paths_")}
    assert paths_columns == {
        "paths_first_success_at", "paths_last_started_at", "paths_last_success_at", "paths_last_failure_at",
        "paths_last_error", "paths_last_warning", "paths_last_warning_at", "paths_object_count",
    }
    # 物理 NIC のリンクの列（Issue #567 の PR C1b）も、記録が無いので null。値は tests/test_entity_state_api.py の
    # test_host_pnic_is_disabled_by_its_own_and_every_parent_setting が確かめる。
    pnic_columns = {key for key in present if key.startswith("state_pnic_")}
    assert len(pnic_columns) == 8
    # 分散スイッチの構成の列（Issue #567 の PR D1b-2）。値は下の test_dvs_status_* が確かめる。
    dvs_columns = {key for key in present if key.startswith("config_dvs_")}
    assert len(dvs_columns) == 9
    # 関係を 1 度も読めていない vCenter では、読む対象があるかも分からない。
    assert (missing.pop("config_dvs_has_targets"), present.pop("config_dvs_has_targets")) == (None, False)
    dvs_columns.remove("config_dvs_has_targets")
    for item in (missing, present):
        assert all(item.pop(key) is None for key in (
            mount_columns | mapping_columns | paths_columns | pnic_columns | dvs_columns))
    times = {
        "first_success_at": T0,
        "last_started_at": T2,
        "last_success_at": T1,
        "last_failure_at": T2,
        "last_warning_at": T1,
    }
    counters = {
        "last_error": "failed",
        "last_warning": "count decreased",
        "object_count": 10,
        "relation_count": 7,
    }
    times.update(
        {f"{prefix}_{key}": at for key, at in times.items() for prefix in ("config", "state")}
    )
    counters.update(
        config_last_error="config failed", config_last_warning="config warning",
        config_object_count=8, config_deferred_count=2,
        state_last_error="state failed", state_last_warning="state warning", state_object_count=6,
    )
    assert missing == {
        "vcenter_id": str(empty),
        "vcenter_name": "empty",
        "is_enabled": False,
        **dict.fromkeys(times),
        **dict.fromkeys(counters),
    }
    assert present == {
        "vcenter_id": str(vc),
        "vcenter_name": "inventory",
        "is_enabled": True,
        **{key: at.isoformat().replace("+00:00", "Z") for key, at in times.items()},
        **counters,
    }


@pytest.mark.parametrize("scheduler_enabled", [False, True])
async def test_inventory_status_enabled_requires_scheduler(
    inventory_client, inventory_settings, scheduler_enabled
):
    inventory_settings.inventory_sync_enabled = True
    inventory_settings.scheduler_enabled = scheduler_enabled
    response = await inventory_client.get(STATUS)
    assert response.status_code == 200
    assert response.json()["enabled"] is scheduler_enabled


async def test_inventory_viewer_and_anonymous_permissions(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
        session.add(
            InventorySyncState(
                vcenter_id=vc, last_error="failed", last_warning="warning"
            )
        )
    assert (await impact(viewer_client, vc, "vm")).status_code == 200
    assert (await impact(anon_client, vc, "vm")).status_code == 401
    assert (await anon_client.get(STATUS)).status_code == 401
    response = await viewer_client.get(STATUS)
    assert response.status_code == 200
    assert response.json()["vcenters"][0]["last_error"] == "failed"
    assert response.json()["vcenters"][0]["last_warning"] == "warning"


@pytest.mark.parametrize("disabled", [
    None, "scheduler_enabled", "inventory_sync_enabled", "inventory_config_enabled",
])
async def test_inventory_status_config_enabled_requires_all_flags(
    inventory_client, inventory_settings, disabled,
):
    inventory_settings.scheduler_enabled = True
    inventory_settings.inventory_sync_enabled = True
    inventory_settings.inventory_config_enabled = True
    if disabled:
        setattr(inventory_settings, disabled, False)
    response = await inventory_client.get(STATUS)
    assert response.status_code == 200
    assert response.json()["config_enabled"] is (disabled is None)


async def config_diffs(client, vc, moid="vm", **params):
    return await client.get(
        CONFIG_DIFFS, params={"vcenter_id": str(vc), "entity_moid": moid, **params}
    )


def config_diff(vc, after, observed, **options):
    return InventoryConfigDiff(**{
        "vcenter_id": vc, "moid": "vm", "entity_type": "VirtualMachine",
        "entity_name": "historical guest", "category": "vm_config", "attribute": "num_cpu",
        "old_value": "2", "new_value": "4", "truncated": False,
        "changed_after": after, "observed_at": observed, **options,
    })


async def test_inventory_config_diff_permissions(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
    assert (await config_diffs(viewer_client, vc)).status_code == 200
    assert (await config_diffs(anon_client, vc)).status_code == 401


async def test_inventory_config_diff_validation(inventory_client, inventory_session):
    vc = await add_center(inventory_session)
    assert (await config_diffs(inventory_client, uuid4())).status_code == 404
    for params in ({}, {"vcenter_id": str(vc)}, {"entity_moid": "vm"}):
        assert (await inventory_client.get(CONFIG_DIFFS, params=params)).status_code == 422
    for moid in ("", "x" * 257):
        assert (await config_diffs(inventory_client, vc, moid)).status_code == 422
    assert (await config_diffs(inventory_client, "invalid")).status_code == 422
    for bounds in (
        {"from": T1.isoformat()},
        {"to": T2.isoformat()},
        {"from": T2.isoformat(), "to": T1.isoformat()},
        {"from": "invalid", "to": T1.isoformat()},
        {"from": T0.isoformat(), "to": "invalid"},
    ):
        assert (await config_diffs(inventory_client, vc, **bounds)).status_code == 422
    equal = {"from": T1.isoformat(), "to": T1.isoformat()}
    assert (await config_diffs(inventory_client, vc, **equal)).status_code == 200


async def test_inventory_config_diff_overlap_and_status(
    inventory_client, inventory_session, inventory_settings, monkeypatch,
):
    from vcenter_event_assistant.services import inventory_config_diffs

    monkeypatch.setattr(inventory_config_diffs, "utcnow", lambda: NOW)
    vc = await add_center(inventory_session)
    other = await add_center(inventory_session, "another")
    inventory_settings.inventory_sync_enabled = True
    inventory_settings.inventory_config_enabled = True
    unrecorded = (await config_diffs(inventory_client, vc)).json()
    assert unrecorded == {
        "target": {"moid": "vm", "entity_type": None, "name": "vm"},
        "status": "not_recorded", "recorded_since": None, "first_success_at": None, "last_success_at": None,
        "items": [], "total": 0, "source": "config", "disabled_by": None, "last_failure_at": None,
    }
    await observe(inventory_session, vc, T0, OBJECTS, RELATIONS)
    state = await inventory_session.get(InventorySyncState, vc)
    outside = NOW - timedelta(days=31)
    state.config_first_success_at = outside
    state.config_last_success_at = T2
    matches = [
        config_diff(vc, T0, T2, attribute="guest_id", old_value='"old"', new_value='"new"'),
        config_diff(vc, T0, T2, attribute="memory_mb", old_value="null", new_value="4096"),
        config_diff(vc, T1, T2 + timedelta(minutes=5), element="nic:4000",
                    element_label="recorded NIC", attribute="network", old_value='"very',
                    new_value='"other"', truncated=True),
    ]
    inventory_session.add_all([
        matches[2], *matches[:2], config_diff(vc, T2, T2, entity_name="latest by ID"),
        config_diff(vc, T0, T1), config_diff(vc, T1, T2, moid="vm-other"),
        config_diff(other, T1, T2), config_diff(vc, outside, outside),
        config_diff(vc, NOW, NOW + timedelta(minutes=1), entity_name="latest observation"),
        config_diff(vc, T0, T1, moid="untracked", entity_name="older observation"),
        config_diff(vc, NOW, NOW + timedelta(minutes=1), moid="untracked", entity_name="latest untracked name"),
    ])
    await inventory_session.flush()
    bounds = {
        "from": T1.astimezone(timezone(timedelta(hours=9))).isoformat(),
        "to": T2.isoformat(),
    }
    body = (await config_diffs(inventory_client, vc, **bounds)).json()
    assert body["target"] == {"moid": "vm", "entity_type": "VirtualMachine", "name": "guest"}
    assert body["status"] == "ok"
    assert utc_field(body, "first_success_at") == outside
    assert utc_field(body, "recorded_since") == NOW - timedelta(days=30)
    assert utc_field(body, "last_success_at") == T2
    assert body["total"] == 3
    assert [row["id"] for row in body["items"]] == [row.id for row in reversed(matches)]
    assert [(row["vcenter_id"], row["entity_moid"]) for row in body["items"]] == [(str(vc), "vm")] * 3
    assert [(row["old_value"], row["new_value"]) for row in body["items"]] == [
        ('"very', '"other"'), (None, 4096), ("old", "new"),
    ]
    assert body["items"][0]["element_label"] == "recorded NIC"
    default = (await config_diffs(inventory_client, vc)).json()
    assert default["total"] == 5
    historical = (await config_diffs(inventory_client, vc, **{
        "from": (outside - timedelta(seconds=1)).isoformat(), "to": T0.isoformat(),
    })).json()
    assert historical["total"] == 1
    state.config_first_success_at = T0
    await observe(inventory_session, vc, T2, {"h1": OBJECTS["h1"]}, set())
    inventory_settings.inventory_config_enabled = False
    disabled = (await config_diffs(inventory_client, vc, **bounds)).json()
    assert disabled["status"] == "disabled"
    assert disabled["items"] == body["items"]
    assert disabled["target"] == {"moid": "vm", "entity_type": "VirtualMachine", "name": "guest"}
    untracked = (await config_diffs(inventory_client, vc, "untracked", **bounds)).json()
    assert untracked["target"] == {
        "moid": "untracked", "entity_type": "VirtualMachine", "name": "latest untracked name",
    }
    assert utc_field(disabled, "recorded_since") == T0


@pytest.mark.parametrize("replacement", [False, True])
async def test_inventory_config_diff_limit_and_pair(inventory_client, inventory_session, replacement):
    vc = await add_center(inventory_session)
    disk = dict(element="disk:2000", attribute=None)
    before = config_diff(vc, T0, T1)
    removed = config_diff(vc, T0, T1, **disk, old_value='{"uuid":"old"}', new_value=None)
    distractor = config_diff(vc, T0, T1, **{**disk, "element": "disk:2001"}, old_value="{}", new_value=None)
    added = config_diff(vc, T0, T1, **disk, old_value=None, new_value='{"uuid":"new"}')
    later = [config_diff(vc, T1, T2) for _ in range(199)]
    wrong_observation = config_diff(
        vc, T0, T1 - timedelta(seconds=1), **disk, old_value="{}", new_value=None,
    )
    wrong_category = config_diff(
        vc, T0, T1, **disk, category="host_vswitch", old_value="{}", new_value=None,
    )
    rows = [
        before, wrong_observation, *([removed] if replacement else []),
        wrong_category, distractor, added, *later,
    ]
    inventory_session.add_all(rows)
    await inventory_session.flush()

    result = (await config_diffs(inventory_client, vc)).json()
    expected = [*reversed(later), added]
    if replacement:
        expected.append(removed)
    assert result["total"] == len(rows)
    assert [item["id"] for item in result["items"]] == [row.id for row in expected]
    assert result["items"][199]["element_label"] == "disk:2000"
    assert result["items"][199]["new_value"] == {"uuid": "new"}


async def test_inventory_config_diff_labels_cover_recorded_attributes(inventory_client, inventory_session):
    vc = await add_center(inventory_session)
    # 計画書の比較項目。実装の辞書から作るとラベルの欠落を検出できない。
    fields = {
        "host_build": "version build",
        "host_vswitch": (
            "mtu uplinks teaming_policy active_nics standby_nics allow_promiscuous mac_changes forged_transmits"
        ),
        "host_portgroup": (
            "vlan_id vswitch teaming_policy active_nics standby_nics allow_promiscuous mac_changes forged_transmits"
        ),
        "cluster_ha": (
            "enabled host_monitoring vm_monitoring admission_control_enabled admission_control_policy "
            "failover_level auto_compute cpu_failover_percent memory_failover_percent failover_hosts "
            "restart_priority isolation_response"
        ),
        "cluster_drs": "enabled default_vm_behavior vmotion_rate",
        "vm_config": (
            "num_cpu cores_per_socket memory_mb hardware_version guest_id cpu_reservation_mhz cpu_limit_mhz "
            "cpu_shares memory_reservation_mb memory_limit_mb memory_shares label uuid capacity_kb thin "
            "disk_mode adapter network start_connected mac_address"
        ),
        "dvs": (
            "mtu uplinks default_vlan default_teaming_policy default_active_uplinks default_standby_uplinks "
            "default_allow_promiscuous default_mac_changes default_forged_transmits default_blocked"
        ),
        "dvs_portgroup": (
            "vlan teaming_policy active_uplinks standby_uplinks allow_promiscuous mac_changes forged_transmits blocked"
        ),
    }
    expected = {(category, attribute) for category, keys in fields.items() for attribute in keys.split()}
    inventory_session.add_all([
        config_diff(vc, T0, T1, category=category, attribute=attribute)
        for category, attribute in sorted(expected)
    ])
    await inventory_session.flush()
    items = (await config_diffs(inventory_client, vc)).json()["items"]
    assert {(row["category"], row["attribute"]) for row in items} == expected
    for row in items:
        assert row["attribute_label"] and row["attribute_label"] != row["attribute"]
        assert row["category_label"] and row["category_label"] != row["category"]
    assert next(row for row in items if row["attribute"] == "uuid")["attribute_label"] == "ディスクの UUID"
    # DVS の既定の値と、DVPG の値の名前は見分けられる。
    labels = {(row["category"], row["attribute"]): row["attribute_label"] for row in items}
    assert labels["dvs", "default_vlan"] == "既定の VLAN" and labels["dvs_portgroup", "vlan"] == "VLAN"


async def test_inventory_config_diff_target_keeps_removed_inventory_object(inventory_client, inventory_session):
    vc = await add_center(inventory_session)
    await observe(inventory_session, vc, T0, OBJECTS, RELATIONS)
    await observe(inventory_session, vc, T1, {"h1": OBJECTS["h1"]}, set())

    response = await config_diffs(inventory_client, vc)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["target"] == {"moid": "vm", "entity_type": "VirtualMachine", "name": "guest"}
    assert body["items"] == [] and body["total"] == 0
    impact_body = (await impact(inventory_client, vc, "vm", T1)).json()
    assert body["target"] == impact_body["target"]


async def test_inventory_config_diff_default_to_uses_later_success(
    inventory_client, inventory_session, monkeypatch,
):
    from vcenter_event_assistant.services import inventory_config_diffs

    monkeypatch.setattr(inventory_config_diffs, "utcnow", lambda: NOW)
    vc = await add_center(inventory_session)
    success_at = NOW + timedelta(minutes=2)
    observed = config_diff(vc, NOW, success_at)
    inventory_session.add_all([
        InventorySyncState(vcenter_id=vc, config_first_success_at=T0, config_last_success_at=success_at),
        observed,
        config_diff(vc, success_at, success_at + timedelta(seconds=1)),
    ])
    await inventory_session.flush()

    body = (await config_diffs(inventory_client, vc)).json()
    assert utc_field(body, "last_success_at") == success_at
    assert [item["id"] for item in body["items"]] == [observed.id]
    assert body["total"] == 1
    explicit = (await config_diffs(inventory_client, vc, **{
        "from": T0.isoformat(), "to": NOW.isoformat(),
    })).json()
    assert explicit["items"] == []


# --- 分散スイッチの構成（Issue #567 の PR D1b-2、計画書 2.3） ---------------------------

DVS_FLAGS = (
    "scheduler_enabled", "inventory_sync_enabled", "inventory_config_enabled", "inventory_config_dvs_enabled",
)


def config_state(vc, **options):
    return InventoryConfigState(**{
        "vcenter_id": vc, "moid": "dvs-1", "category": "dvs", "entity_type": "VmwareDistributedVirtualSwitch",
        "entity_name": "switch-1", "format": 1, "value": {}, "value_hash": "x", "verified_at": T1, **options,
    })


async def dvs_center(session, settings, *, portgroup=True, row=True, **columns):
    """構成の記録は T0 から ok の vCenter。分散スイッチの記録の列は ``config_dvs_`` を付けて入れる。"""
    for flag in DVS_FLAGS:
        setattr(settings, flag, True)
    vc = await add_center(session)
    await observe(session, vc, T0, OBJECTS if portgroup else {"h1": OBJECTS["h1"]}, set())
    state = await session.get(InventorySyncState, vc)
    state.config_instance_uuid = "vc"
    state.config_first_success_at = state.config_last_success_at = T0
    for name, value in columns.items():
        setattr(state, f"config_dvs_{name}", value)
    if row:
        session.add(config_state(vc))
    await session.flush()
    return vc, state


def dvs_recorded(**columns):
    return {"instance_uuid": "vc", "first_success_at": T1, "last_started_at": T1, "last_success_at": T1,
            "object_count": 2, **columns}


def recording(body):
    return tuple(body[key] for key in ("source", "status", "disabled_by")) + tuple(
        body[key] and utc_field(body, key)
        for key in ("first_success_at", "recorded_since", "last_success_at", "last_failure_at"))


@pytest.mark.parametrize("moid", ["n2", "dvs-1"], ids=["portgroup", "switch"])
@pytest.mark.parametrize(("columns", "expected"), [
    ({}, ("not_recorded", None, None, None, None, None)),
    ({"last_failure_at": T2, "last_error": "x"}, ("not_recorded", None, None, None, None, T2)),
    (dvs_recorded(last_failure_at=T2), ("ok", None, T1, T1, T1, T2)),
    (dvs_recorded(last_failure_at=T0), ("ok", None, T1, T1, T1, T0)),
], ids=["never-read", "never-read-and-failing", "failing", "recording"])
async def test_dvs_config_diff_reports_its_own_recording(
    inventory_client, inventory_session, inventory_settings, moid, columns, expected,
):
    """構成の記録が ok でも、分散スイッチと分散ポートグループには自分の記録の状態を返す。"""
    vc, _ = await dvs_center(inventory_session, inventory_settings, **columns)
    other_vc = await add_center(inventory_session, "z-other")
    inventory_session.add(config_state(other_vc, category="vm_config", entity_type="VirtualMachine",
                                       entity_name="same moid in another vCenter", verified_at=T2))
    await inventory_session.flush()
    body = (await config_diffs(inventory_client, vc, moid)).json()
    assert recording(body) == ("dvs", *expected)
    # 差分が 0 件でも、種類と名前が分かる（別の vCenter にある、同じ moid の行は引かない）。
    assert body["target"] == {
        "n2": {"moid": "n2", "entity_type": "DistributedVirtualPortgroup", "name": "distributed"},
        "dvs-1": {"moid": "dvs-1", "entity_type": "VmwareDistributedVirtualSwitch", "name": "switch-1"},
    }[moid]
    assert (body["items"], body["total"]) == ([], 0)
    for other in ("vm", "n1", "unknown"):
        body = (await config_diffs(inventory_client, vc, other)).json()
        assert recording(body) == ("config", "ok", None, T0, T0, T0, None), other


@pytest.mark.parametrize("disabled", [*DVS_FLAGS, "vcenter"])
async def test_dvs_config_diff_names_what_disables_it(
    inventory_client, inventory_session, inventory_settings, disabled,
):
    vc, _ = await dvs_center(inventory_session, inventory_settings, **dvs_recorded())
    if disabled == "vcenter":
        (await inventory_session.get(VCenter, vc)).is_enabled = False
        await inventory_session.flush()
    else:
        setattr(inventory_settings, disabled, False)
    name = disabled if disabled == "vcenter" else disabled.upper()
    body = (await config_diffs(inventory_client, vc, "dvs-1")).json()
    assert recording(body) == ("dvs", "disabled", name, T1, T1, T1, None)
    # ホスト・VM・クラスタの判定は、接続と分散スイッチの設定によらない。
    body = (await config_diffs(inventory_client, vc, "vm")).json()
    shared = disabled in DVS_FLAGS[:3]
    assert recording(body)[:3] == ("config", *(("disabled", name) if shared else ("ok", None)))
    body = (await inventory_client.get(STATUS)).json()
    assert body["dvs_enabled"] is (disabled == "vcenter")


@pytest.mark.parametrize(("disabled", "expected"), [
    (("scheduler_enabled", "inventory_config_dvs_enabled"), "SCHEDULER_ENABLED"),
    (("inventory_sync_enabled", "inventory_config_enabled"), "INVENTORY_SYNC_ENABLED"),
    (("inventory_config_dvs_enabled", "vcenter"), "INVENTORY_CONFIG_DVS_ENABLED"),
    (("inventory_config_enabled", "inventory_config_dvs_enabled", "vcenter"), "INVENTORY_CONFIG_ENABLED"),
], ids=["parent-and-dvs", "two-parents", "dvs-and-connection", "all-three"])
async def test_dvs_config_diff_names_the_outermost_setting_first(
    inventory_client, inventory_session, inventory_settings, disabled, expected,
):
    """親の設定、分散スイッチの設定、接続の順に、1 つだけ返す。"""
    vc, _ = await dvs_center(inventory_session, inventory_settings, **dvs_recorded())
    for flag in disabled:
        if flag == "vcenter":
            (await inventory_session.get(VCenter, vc)).is_enabled = False
        else:
            setattr(inventory_settings, flag, False)
    await inventory_session.flush()
    body = (await config_diffs(inventory_client, vc, "dvs-1")).json()
    assert (body["status"], body["disabled_by"]) == ("disabled", expected)


async def test_dvs_config_diff_returns_vlan_and_teaming_changes(
    inventory_client, inventory_session, inventory_settings,
):
    """受け入れ条件 1。継承の印は、内部の名前でなく文で返す。"""
    vc, _ = await dvs_center(inventory_session, inventory_settings, **dvs_recorded(last_success_at=T2))
    portgroup = dict(moid="n2", entity_type="DistributedVirtualPortgroup", category="dvs_portgroup")
    inventory_session.add_all([
        config_diff(vc, T1, T2, **portgroup, **values) for values in (
            dict(attribute="vlan", old_value='"10"', new_value='"trunk 1-5,10"'),
            dict(attribute="active_uplinks", old_value='"inherited"', new_value='["inherited"]'),
            dict(attribute="active_uplinks", old_value='"inherited"', new_value='["Uplink', truncated=True),
        )
    ] + [
        config_diff(vc, T1, T2, moid="dvs-gone", entity_name="switch-2", category="dvs", attribute="mtu",
                    entity_type="VmwareDistributedVirtualSwitch", old_value="1500", new_value="9000"),
        config_diff(vc, T1, T2, attribute="guest_id", old_value='"inherited"', new_value='"x"'),
    ])
    await inventory_session.flush()
    items = (await config_diffs(inventory_client, vc, "n2")).json()["items"]
    assert [(i["category_label"], i["attribute_label"], i["old_value"], i["new_value"]) for i in items[::-1]] == [
        ("分散ポートグループ", "VLAN", "10", "trunk 1-5,10"),
        # アップリンクの名前と、ほかの種類の同じ文字列は変えない。
        ("分散ポートグループ", "アクティブなアップリンク", "DVS の既定に従う", ["inherited"]),
        ("分散ポートグループ", "アクティブなアップリンク", '"DVS の既定に従う"', '["Uplink'),
    ]
    assert (await config_diffs(inventory_client, vc, "vm")).json()["items"][0]["old_value"] == "inherited"
    # 行も関係の記録も無い DVS は、差分から種類が分かる。
    body = (await config_diffs(inventory_client, vc, "dvs-gone")).json()
    assert (body["source"], body["target"]["name"], body["total"]) == ("dvs", "switch-2", 1)


async def test_dvs_recorded_since_starts_when_it_was_enabled_later(
    inventory_client, inventory_session, inventory_settings, monkeypatch,
):
    from vcenter_event_assistant.services import inventory_config_diffs

    monkeypatch.setattr(inventory_config_diffs, "utcnow", lambda: NOW)
    late = NOW + timedelta(minutes=2)
    vc, state = await dvs_center(inventory_session, inventory_settings, **dvs_recorded(last_success_at=late))
    state.config_first_success_at = NOW - timedelta(days=40)
    inventory_session.add(config_diff(vc, NOW, late, moid="n2", category="dvs_portgroup", attribute="vlan"))
    inventory_session.add(config_diff(vc, NOW + timedelta(seconds=1), late))
    await inventory_session.flush()
    body = (await config_diffs(inventory_client, vc, "n2")).json()
    assert (utc_field(body, "recorded_since"), body["total"]) == (T1, 1)
    # 期間を省いたときの終わりは、それぞれの最後の成功の時刻。
    body = (await config_diffs(inventory_client, vc)).json()
    assert (utc_field(body, "recorded_since"), body["total"]) == (NOW - timedelta(days=30), 0)


async def status_dvs(client):
    (item,) = (await client.get(STATUS)).json()["vcenters"]
    return {key.removeprefix("config_dvs_"): value for key, value in item.items()
            if key.startswith("config_dvs_") and value is not None}


async def test_dvs_status_returns_its_columns_and_hides_a_replaced_vcenter(
    inventory_client, inventory_session, inventory_settings,
):
    vc, state = await dvs_center(inventory_session, inventory_settings, **dvs_recorded(
        last_failure_at=T2, last_error="DvsReadTimeout: x", last_warning="warn", last_warning_at=T1))
    failure = {"last_failure_at": T2.isoformat().replace("+00:00", "Z"), "last_error": "DvsReadTimeout: x",
               "has_targets": True}
    at = T1.isoformat().replace("+00:00", "Z")
    assert (await inventory_client.get(STATUS)).json()["dvs_enabled"] is True
    assert await status_dvs(inventory_client) == {
        **failure, "first_success_at": at, "last_started_at": at, "last_success_at": at,
        "last_warning": "warn", "last_warning_at": at, "object_count": 2,
    }
    # vCenter を作り直したら、① が次に読めるまで、前の vCenter の成功の時刻と警告を出さない。
    state.instance_uuid = "vc-2"
    await inventory_session.flush()
    assert await status_dvs(inventory_client) == failure
    body = (await config_diffs(inventory_client, vc, "n2")).json()
    assert recording(body) == ("dvs", "not_recorded", None, None, None, None, T2)


@pytest.mark.parametrize("portgroup", [True, False],
                         ids=["portgroups-went-away-after-a-timeout", "no-dvs-and-a-failed-preparation"])
async def test_dvs_failure_is_not_reported_when_there_is_nothing_to_read(
    inventory_client, inventory_session, inventory_settings, portgroup,
):
    """分散ポートグループが見えず行も無い vCenter では読まないので、消えない失敗を「失敗中」と出さない。"""
    vc, _ = await dvs_center(inventory_session, inventory_settings, portgroup=portgroup, row=False,
                             last_failure_at=T1, last_error="DvsReadTimeout: x")
    if portgroup:
        assert (await status_dvs(inventory_client)).keys() == {"has_targets", "last_failure_at", "last_error"}
        await observe(inventory_session, vc, T2, {"h1": OBJECTS["h1"]}, set())
        body = (await config_diffs(inventory_client, vc, "n2")).json()
        assert recording(body) == ("dvs", "not_recorded", None, None, None, None, None)
    assert await status_dvs(inventory_client) == {"has_targets": False}
    # ほかの vCenter の分散ポートグループと行を、自分のものと数えない。
    portgroups = await add_center(inventory_session, "x-portgroups")
    await observe(inventory_session, portgroups, T0, OBJECTS, set())
    rows = await add_center(inventory_session, "y-rows")
    await observe(inventory_session, rows, T0, {"h1": OBJECTS["h1"]}, set())
    # 関係を 1 度も読めていない vCenter では、読む対象があるかも分からない。
    unread = await add_center(inventory_session, "z-unread")
    inventory_session.add_all([config_state(rows), InventorySyncState(vcenter_id=unread, last_failure_at=T1)])
    await inventory_session.flush()
    items = (await inventory_client.get(STATUS)).json()["vcenters"]
    assert [item["config_dvs_has_targets"] for item in items] == [False, True, True, None]
    assert items[0]["config_dvs_last_error"] is None


# --- PDL の照会（Issue #562 の PR D、計画書 2.4） ---------------------------------

LOOKUP = "/api/inventory/storage/device-lookup"
LOOKUP_OBJECTS = {
    "h1": InventoryObjectData("HostSystem", "esx-1"),
    "h2": InventoryObjectData("HostSystem", "esx-2"),
    "vm1": InventoryObjectData("VirtualMachine", "guest-1"),
    "vm2": InventoryObjectData("VirtualMachine", "guest-2"),
    "ds1": InventoryObjectData("Datastore", "inventory-ds1"),
    "ds2": InventoryObjectData("Datastore", "inventory-ds2"),
}
LOOKUP_RELATIONS = {
    ("vm_host", "vm1", "h1"),
    ("vm_host", "vm2", "h2"),
    ("vm_datastore", "vm1", "ds1"),
    ("vm_datastore", "vm2", "ds1"),
    ("vm_datastore", "vm2", "ds2"),
}


def mapping(vc, ds, element, valid_from=T0, valid_to=None, *, name=None):
    return InventoryDatastoreDevice(
        vcenter_id=vc, datastore_moid=ds, datastore_name=name, device_element=element,
        disk_name=element.rsplit("/", 1)[-1], valid_from=valid_from, valid_to=valid_to,
        observed_at=valid_to or NOW,
    )


async def lookup_center(
    session, *rows, mapping_since=T0, inventory_at=T0, mapping_success=NOW, objects=LOOKUP_OBJECTS,
    relations=LOOKUP_RELATIONS,
):
    vc = await add_center(session, f"lookup-{uuid4().hex[:8]}")
    if inventory_at is not None:
        await observe(session, vc, inventory_at, objects, relations)
    if mapping_since is not None:
        session.add(InventoryStorageSyncState(
            vcenter_id=vc, mapping_first_success_at=mapping_since, mapping_last_success_at=mapping_success,
        ))
    session.add_all([row(vc) for row in rows])
    await session.flush()
    return vc


async def lookup(client, vc, device_id, at, **params):
    return await client.get(LOOKUP, params={
        "vcenter_id": str(vc), "device_id": device_id, "at": at.isoformat(), **params,
    })


def lookup_body(response):
    assert response.status_code == 200, response.text
    return response.json()


def datastore_moids(body):
    return [(item["moid"], item["scope"]) for item in body["datastores"]]


def vm_moids(body):
    return [item["moid"] for item in body["vms"]["items"]]


async def test_device_lookup_shared_device(inventory_client, inventory_session):
    vc = await lookup_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a", name="stored-ds1"),
    )
    # 大文字と小文字・末尾の区画の番号は、保存と同じ規則でならす。
    body = lookup_body(await lookup(inventory_client, vc, "NAA.600A:1", T1))
    assert body["device_id"] == "naa.600a"
    assert body["datastore_status"] == "ok"
    assert len(body["datastores"]) == 1
    item = body["datastores"][0]
    assert {k: item[k] for k in ("moid", "name", "scope", "valid_to")} == {
        "moid": "ds1", "name": "stored-ds1", "scope": "shared", "valid_to": None,
    }
    assert utc_field(item, "valid_from") == T0
    assert utc_field(body, "datastores_recorded_since") == T0
    assert body["vm_status"] == "ok"
    assert utc_field(body, "vms_recorded_since") == T0
    assert vm_moids(body) == ["vm1", "vm2"]
    assert body["vms"]["items"][0] == {"moid": "vm1", "name": "guest-1"}
    assert body["vms"]["total"] == 2


async def test_device_lookup_name_falls_back_to_inventory(inventory_client, inventory_session):
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds2", "naa.600a"))
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", T1))
    assert body["datastores"][0]["name"] == "inventory-ds2"


async def test_device_lookup_time_boundaries(inventory_client, inventory_session):
    vc = await lookup_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a", T1, T2),
    )
    assert lookup_body(await lookup(inventory_client, vc, "naa.600a", T1))["datastore_status"] == "ok"
    for at in (T1 - timedelta(seconds=1), T2):
        body = lookup_body(await lookup(inventory_client, vc, "naa.600a", at))
        assert body["datastore_status"] == "unknown_device", at
        assert body["datastores"] == []
        # データストアが分からなくても、VM の記録の状態は時点で決める（VM は空）。
        assert body["vm_status"] == "ok"
        assert body["vms"] == {"total": 0, "items": []}


async def test_device_lookup_not_recorded_before_mapping_started(inventory_client, inventory_session):
    vc = await lookup_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a", T0), mapping_since=T1,
    )
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", T1 - timedelta(seconds=1)))
    assert body["datastore_status"] == "not_recorded"
    assert body["datastores"] == []
    assert utc_field(body, "datastores_recorded_since") == T1


async def test_device_lookup_not_recorded_without_mapping_success(inventory_client, inventory_session):
    # 対応のジョブが一度も成功していない（状態の行が無い・最初の成功が空）。
    vc = await lookup_center(inventory_session, mapping_since=None)
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", T1))
    assert body["datastore_status"] == "not_recorded"
    assert body["datastores_recorded_since"] is None
    other = await lookup_center(inventory_session, mapping_since=None)
    inventory_session.add(InventoryStorageSyncState(vcenter_id=other))
    await inventory_session.flush()
    body = lookup_body(await lookup(inventory_client, other, "naa.600a", T1))
    assert body["datastore_status"] == "not_recorded"


async def test_device_lookup_not_recorded_past_mapping_retention(
    inventory_client, inventory_session, inventory_settings,
):
    # 閉じた対応は保持期間で消えるため、その前の時点は「対応が無い」と言えない。
    inventory_settings.storage_mapping_retention_days = 30
    old = NOW - timedelta(days=40)
    vc = await lookup_center(inventory_session, mapping_since=old)
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", NOW - timedelta(days=31)))
    assert body["datastore_status"] == "not_recorded"
    since = utc_field(body, "datastores_recorded_since")
    assert NOW - timedelta(days=30) <= since <= utcnow() - timedelta(days=30)


async def test_device_lookup_datastore_ok_but_vms_not_recorded(inventory_client, inventory_session):
    # 関係の同期の最初の成功より前の時点では、データストアは分かっても VM は分からない。
    vc = await lookup_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a", T0), inventory_at=T2,
    )
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", T1))
    assert body["datastore_status"] == "ok"
    assert body["vm_status"] == "not_recorded"
    assert utc_field(body, "vms_recorded_since") == T2
    assert body["vms"] == {"total": 0, "items": []}


async def test_device_lookup_vms_not_recorded_past_event_retention(
    inventory_client, inventory_session, inventory_settings,
):
    inventory_settings.event_retention_days = 7
    old = NOW - timedelta(days=10)
    vc = await lookup_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a", old),
        mapping_since=old, inventory_at=old,
    )
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", NOW - timedelta(days=8)))
    assert body["datastore_status"] == "ok"
    assert body["vm_status"] == "not_recorded"


async def test_device_lookup_local_device_needs_host(inventory_client, inventory_session):
    vc = await lookup_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "h1/mpx.vmhba0:c0:t0:l0"),
    )
    # mpx の L0 は区画の番号ではないので外さない。
    with_host = lookup_body(await lookup(
        inventory_client, vc, "mpx.vmhba0:C0:T0:L0", T1, host_moid="h1",
    ))
    assert with_host["datastore_status"] == "ok"
    assert datastore_moids(with_host) == [("ds1", "local")]
    without = lookup_body(await lookup(inventory_client, vc, "mpx.vmhba0:C0:T0:L0", T1))
    assert without["datastore_status"] == "host_required"
    assert without["datastores"] == [] and without["vms"]["items"] == []
    other_host = lookup_body(await lookup(
        inventory_client, vc, "mpx.vmhba0:C0:T0:L0", T1, host_moid="h2",
    ))
    assert other_host["datastore_status"] == "unknown_device"


async def test_device_lookup_naa_stored_as_local(inventory_client, inventory_session):
    # 接頭辞が naa. でも、VmfsVolume.local が真ならホストで修飾して保存している（計画書 2.2）。
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds2", "h2/naa.10ca1"))
    body = lookup_body(await lookup(inventory_client, vc, "naa.10CA1", T1, host_moid="h2"))
    assert datastore_moids(body) == [("ds2", "local")]
    assert vm_moids(body) == ["vm2"]
    without = lookup_body(await lookup(inventory_client, vc, "naa.10ca1", T1))
    assert without["datastore_status"] == "host_required"


async def test_device_lookup_host_required_only_when_open_at_time(inventory_client, inventory_session):
    vc = await lookup_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "h1/naa.10ca1", T0, T1),
    )
    body = lookup_body(await lookup(inventory_client, vc, "naa.10ca1", T2))
    assert body["datastore_status"] == "unknown_device"


async def test_device_lookup_suffix_search_escapes_wildcards(inventory_client, inventory_session):
    # t10. の ID は「_」を含む。LIKE の 1 文字の任意に当たってはいけない。
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", "h1/t10.ataxb"))
    body = lookup_body(await lookup(inventory_client, vc, "t10.ATA_B", T1))
    assert body["datastore_status"] == "unknown_device"
    exact = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", "h1/t10.ata_b"))
    body = lookup_body(await lookup(inventory_client, exact, "t10.ATA_B", T1))
    assert body["datastore_status"] == "host_required"


async def test_device_lookup_narrows_vms_by_host(inventory_client, inventory_session):
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a"))
    assert vm_moids(lookup_body(await lookup(inventory_client, vc, "naa.600a", T1))) == ["vm1", "vm2"]
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", T1, host_moid="h1"))
    assert body["host_moid"] == "h1"
    assert datastore_moids(body) == [("ds1", "shared")]
    assert vm_moids(body) == ["vm1"]


async def test_device_lookup_vm_limit(inventory_client, inventory_session, monkeypatch):
    from vcenter_event_assistant.services import storage_mapping

    monkeypatch.setattr(storage_mapping, "LOOKUP_VM_LIMIT", 1)
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a"))
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", T1))
    assert body["vms"] == {"total": 2, "items": [{"moid": "vm1", "name": "guest-1"}]}


async def test_device_lookup_does_not_cross_vcenters(inventory_client, inventory_session):
    vc = await lookup_center(inventory_session)
    await lookup_center(
        inventory_session,
        lambda other: mapping(other, "ds1", "naa.600a"),
        lambda other: mapping(other, "ds1", "h1/mpx.vmhba0:c0:t0:l0"),
    )
    assert lookup_body(await lookup(inventory_client, vc, "naa.600a", T1))["datastore_status"] == "unknown_device"
    body = lookup_body(await lookup(inventory_client, vc, "mpx.vmhba0:C0:T0:L0", T1))
    assert body["datastore_status"] == "unknown_device"


async def test_device_lookup_both_candidates_hit(inventory_client, inventory_session, caplog):
    vc = await lookup_center(
        inventory_session,
        lambda vc: mapping(vc, "ds1", "naa.d0b1e"),
        lambda vc: mapping(vc, "ds2", "h1/naa.d0b1e"),
    )
    with caplog.at_level("WARNING"):
        body = lookup_body(await lookup(inventory_client, vc, "naa.d0b1e", T1, host_moid="h1"))
    assert body["datastore_status"] == "ok"
    assert sorted(datastore_moids(body)) == [("ds1", "shared"), ("ds2", "local")]
    # vCenter の ID（乱数の UUID）は、装置の ID の文字列を偶然含みうるので除いて見る。
    messages = [r.getMessage().replace(str(vc), "") for r in caplog.records if r.levelname == "WARNING"]
    assert messages and all("d0b1e" not in m and "inventory-ds" not in m for m in messages)


async def test_device_lookup_validation(inventory_client, inventory_session):
    vc = await add_center(inventory_session)
    assert (await lookup(inventory_client, uuid4(), "naa.600a", T1)).status_code == 404
    base = {"vcenter_id": str(vc), "device_id": "naa.600a", "at": T1.isoformat()}
    for missing in base:
        params = {k: v for k, v in base.items() if k != missing}
        assert (await inventory_client.get(LOOKUP, params=params)).status_code == 422, missing
    for params in (
        {"device_id": ""}, {"device_id": "x" * 1025}, {"host_moid": ""}, {"host_moid": "h" * 257},
        # 検知と同じデバイス ID の形（DEVICE_ID_PATTERN）だけを受け付ける。「/」で別のホストの行に届かない。
        {"device_id": "h1/naa.600a"}, {"device_id": "naa.600a\x00"}, {"device_id": "x" * 129},
        {"device_id": "naa.600a%"}, {"device_id": "naa.600a\\"}, {"host_moid": "a/b"},
    ):
        assert (await inventory_client.get(LOOKUP, params={**base, **params})).status_code == 422, params


async def test_device_lookup_qualified_device_id_cannot_reach_other_host(inventory_client, inventory_session):
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", "h9/naa.10ca1"))
    for params in ({}, {"host_moid": "h1"}):
        response = await lookup(inventory_client, vc, "h9/naa.10ca1", T1, **params)
        assert response.status_code == 422, params


async def test_device_lookup_service_rejects_malformed_ids(inventory_session, inventory_settings):
    from vcenter_event_assistant.services.storage_mapping import lookup_storage_device

    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", "h9/naa.10ca1"))
    for device_id, host_moid in (("h9/naa.10ca1", None), ("naa.10ca1", "a/b"), ("x" * 129, None)):
        with pytest.raises(ValueError):
            await lookup_storage_device(
                inventory_session, inventory_settings, vcenter_id=vc, device_id=device_id, at=T1,
                host_moid=host_moid,
            )


async def test_device_lookup_accepts_long_t10_id(inventory_client, inventory_session):
    # 実機のローカルの LUN は t10. だった（計画書 1.5）。下線と製品名を含む形が通ること。
    device = "t10.ATA_____Samsung_SSD_860_EVO_500GB_______________S3Z1NB0K123456X_____"
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", f"h1/{device.lower()}"))
    body = lookup_body(await lookup(inventory_client, vc, device, T1, host_moid="h1"))
    assert datastore_moids(body) == [("ds1", "local")]


async def test_device_lookup_vm_order_matches_impact(inventory_client, inventory_session, monkeypatch):
    from vcenter_event_assistant.services import storage_mapping

    monkeypatch.setattr(storage_mapping, "LOOKUP_VM_LIMIT", 1)
    objects = {
        **LOOKUP_OBJECTS,
        "vm1": InventoryObjectData("VirtualMachine", "Zeta"),
        "vm2": InventoryObjectData("VirtualMachine", "alpha"),
    }
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a"), objects=objects)
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", T1))
    assert body["vms"] == {"total": 2, "items": [{"moid": "vm2", "name": "alpha"}]}


async def test_device_lookup_stale_when_mapping_job_stopped(
    inventory_client, inventory_session, inventory_settings,
):
    inventory_settings.storage_mapping_interval_seconds = 3600
    vc = await lookup_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a"), mapping_success=T0,
    )
    within = lookup_body(await lookup(inventory_client, vc, "naa.600a", T0 + timedelta(hours=2)))
    assert within["datastore_status"] == "ok"
    assert utc_field(within, "datastores_last_success_at") == T0
    late = T0 + timedelta(hours=2, seconds=1)
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", late))
    # 開いた行は返すが、確かでないと分かる状態にする。
    assert body["datastore_status"] == "stale"
    assert datastore_moids(body) == [("ds1", "shared")]
    unknown = lookup_body(await lookup(inventory_client, vc, "naa.dead", late))
    assert unknown["datastore_status"] == "stale"
    assert unknown["datastores"] == []
    never = await lookup_center(inventory_session, mapping_success=None)
    assert lookup_body(await lookup(inventory_client, never, "naa.600a", T1))["datastore_status"] == "stale"


async def test_device_lookup_vms_stale_when_relations_not_observed(
    inventory_client, inventory_session, inventory_settings,
):
    # 影響範囲と同じ基準: 直前の関係の観測から同期の間隔の 2 倍を超えたら stale。
    inventory_settings.inventory_sync_interval_seconds = 600
    vc = await lookup_center(inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a"))
    body = lookup_body(await lookup(inventory_client, vc, "naa.600a", T0 + timedelta(seconds=1201)))
    assert body["vm_status"] == "stale"
    assert vm_moids(body) == ["vm1", "vm2"]
    ok = lookup_body(await lookup(inventory_client, vc, "naa.600a", T0 + timedelta(seconds=1200)))
    assert ok["vm_status"] == "ok"


async def test_device_lookup_permissions(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
    assert (await lookup(viewer_client, vc, "naa.600a", T1)).status_code == 200
    assert (await lookup(anon_client, vc, "naa.600a", T1)).status_code == 401


# --- 影響範囲の LUN のグループ（Issue #562 の PR G、計画書 2.7） --------------------------

LUN_OBJECTS = {
    **LOOKUP_OBJECTS,
    "c1": InventoryObjectData("ClusterComputeResource", "cluster-1"),
    "n1": InventoryObjectData("Network", "normal"),
}
LUN_RELATIONS = {
    *LOOKUP_RELATIONS,
    ("host_datastore", "h1", "ds1"),
    ("host_datastore", "h2", "ds1"),
    ("host_datastore", "h2", "ds2"),
    ("host_cluster", "h1", "c1"),
    ("host_network", "h1", "n1"),
    ("vm_network", "vm1", "n1"),
}
LOCAL_A = "t10.ata_____disk_a"
LOCAL_B = "t10.ata_____disk_b"
LOCAL_OTHER = "h10/t10.ata_____disk_c"
LUN_ROWS = (
    lambda vc: mapping(vc, "ds1", "naa.600a"),
    lambda vc: mapping(vc, "ds1", f"h1/{LOCAL_A}"),
    lambda vc: mapping(vc, "ds1", f"h2/{LOCAL_B}"),
    # 「h1/」までで前方一致を区切る（h10 の修飾つきの行を h1 のローカルにしない）。
    lambda vc: mapping(vc, "ds1", LOCAL_OTHER),
    lambda vc: mapping(vc, "ds2", "naa.600b"),
)
LUN_KEYS = {"status", "recorded_since", "last_success_at", "items", "total"}
LUN_ITEM_KEYS = {"element", "device_id", "host_moid", "host_name"}


async def lun_center(session, *rows, **options):
    options.setdefault("objects", LUN_OBJECTS)
    options.setdefault("relations", LUN_RELATIONS)
    return await lookup_center(session, *(rows or LUN_ROWS), **options)


async def lun_impact(client, vc, moid, at=T1, **params):
    response = await impact(client, vc, moid, at, **params)
    assert response.status_code == 200, response.text
    return response.json()


def lun_elements(body):
    return [item["element"] for item in body["luns"]["items"]]


def change_summary(body):
    return [
        (item["kind"], item["other"]["moid"], item["action"], utc_field(item, "at"))
        for item in body["changes"]["items"]
    ]


async def test_impact_luns_for_datastore_target(inventory_client, inventory_session):
    vc = await lun_center(inventory_session)
    body = await lun_impact(inventory_client, vc, "ds1")
    luns = body["luns"]
    assert set(luns) == LUN_KEYS
    assert luns["status"] == "ok"
    assert utc_field(luns, "recorded_since") == T0
    assert utc_field(luns, "last_success_at") == NOW
    assert luns["total"] == 4
    # 要素の文字列の順（照合順序によらない）。データストアが起点なら、どのホストのローカルも入れる。
    assert lun_elements(body) == [f"h1/{LOCAL_A}", LOCAL_OTHER, f"h2/{LOCAL_B}", "naa.600a"]
    items = {item["element"]: item for item in luns["items"]}
    assert all(set(item) == LUN_ITEM_KEYS for item in luns["items"])
    assert items["naa.600a"] == {
        "element": "naa.600a", "device_id": "naa.600a", "host_moid": None, "host_name": None,
    }
    assert items[f"h1/{LOCAL_A}"] == {
        "element": f"h1/{LOCAL_A}", "device_id": LOCAL_A, "host_moid": "h1", "host_name": "esx-1",
    }
    # 構成の記録に無いホストは moid で出す（要素をそのまま出さない）。
    assert items[LOCAL_OTHER]["host_name"] == "h10"
    assert items[LOCAL_OTHER]["device_id"] == "t10.ata_____disk_c"
    # 既存のグループは変えない。
    assert groups(body) == {"hosts": ["h1", "h2"], "vms": ["vm1", "vm2"]}


async def test_impact_luns_for_host_target_keep_only_own_local(inventory_client, inventory_session):
    vc = await lun_center(inventory_session)
    h1 = await lun_impact(inventory_client, vc, "h1")
    assert lun_elements(h1) == [f"h1/{LOCAL_A}", "naa.600a"]
    assert h1["luns"]["total"] == 2
    assert groups(h1) == {"cluster": ["c1"], "vms": ["vm1"], "datastores": ["ds1"], "networks": ["n1"]}
    h2 = await lun_impact(inventory_client, vc, "h2")
    assert lun_elements(h2) == [f"h2/{LOCAL_B}", "naa.600a", "naa.600b"]


async def test_impact_luns_host_prefix_escapes_wildcards(inventory_client, inventory_session):
    objects = {
        "h_": InventoryObjectData("HostSystem", "esx-u"),
        "hx": InventoryObjectData("HostSystem", "esx-x"),
        "ds1": InventoryObjectData("Datastore", "ds"),
    }
    vc = await lun_center(
        inventory_session,
        lambda vc: mapping(vc, "ds1", "h_/t10.a"),
        lambda vc: mapping(vc, "ds1", "hx/t10.b"),
        objects=objects,
        relations={("host_datastore", "h_", "ds1"), ("host_datastore", "hx", "ds1")},
    )
    assert lun_elements(await lun_impact(inventory_client, vc, "h_")) == ["h_/t10.a"]


async def test_impact_luns_for_vm_target_keep_local_of_its_host(inventory_client, inventory_session):
    vc = await lun_center(inventory_session)
    vm1 = await lun_impact(inventory_client, vc, "vm1")
    assert lun_elements(vm1) == [f"h1/{LOCAL_A}", "naa.600a"]
    assert groups(vm1) == {"hosts": ["h1"], "cluster": ["c1"], "datastores": ["ds1"], "networks": ["n1"]}
    vm2 = await lun_impact(inventory_client, vc, "vm2")
    assert lun_elements(vm2) == [f"h2/{LOCAL_B}", "naa.600a", "naa.600b"]


async def test_impact_luns_absent_for_cluster_network_and_unresolved(inventory_client, inventory_session):
    vc = await lun_center(inventory_session)
    for moid in ("c1", "n1", "missing"):
        assert "luns" not in await lun_impact(inventory_client, vc, moid), moid
    before = await lun_impact(inventory_client, vc, "ds1", T0 - timedelta(seconds=1))
    assert before["status"] == "not_recorded"
    assert "luns" not in before


async def test_impact_luns_time_boundaries(inventory_client, inventory_session):
    vc = await lun_center(inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a", T1, T2))
    assert lun_elements(await lun_impact(inventory_client, vc, "ds1", T1)) == ["naa.600a"]
    for at in (T1 - timedelta(seconds=1), T2):
        luns = (await lun_impact(inventory_client, vc, "ds1", at))["luns"]
        assert (luns["status"], luns["items"], luns["total"]) == ("ok", [], 0), at


async def test_impact_luns_recorded_since_and_not_recorded(inventory_client, inventory_session):
    vc = await lun_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a", T0), mapping_since=T1,
    )
    early = await lun_impact(inventory_client, vc, "ds1", T1 - timedelta(seconds=1))
    assert early["status"] == "ok"
    assert utc_field(early, "recorded_since") == T0
    # LUN のグループだけ、対応の記録の始まりで判断する（2.7 の G2）。
    assert early["luns"]["status"] == "not_recorded"
    assert (early["luns"]["items"], early["luns"]["total"]) == ([], 0)
    assert utc_field(early["luns"], "recorded_since") == T1
    later = await lun_impact(inventory_client, vc, "ds1", T1)
    assert later["luns"]["status"] == "ok"
    assert utc_field(later["luns"], "recorded_since") == T1
    assert lun_elements(later) == ["naa.600a"]


def enable_mapping_job(settings, enabled=True):
    settings.scheduler_enabled = True
    settings.inventory_sync_enabled = True
    settings.storage_mapping_enabled = enabled


async def test_impact_luns_never_recorded_depends_on_job(
    inventory_client, inventory_session, inventory_settings,
):
    never = await lun_center(inventory_session, mapping_since=None)
    # ジョブが有効で、まだ一度も成功していない: 記録なしと分かる欄を返す。
    enable_mapping_job(inventory_settings)
    luns = (await lun_impact(inventory_client, never, "ds1"))["luns"]
    assert luns == {"status": "not_recorded", "recorded_since": None, "last_success_at": None, "items": [], "total": 0}
    # ジョブが無効で、一度も成功していない: 欄ごと返さない（「LUN（0 件）」と読み違えないため）。
    enable_mapping_job(inventory_settings, enabled=False)
    for moid in ("ds1", "h1", "vm1"):
        assert "luns" not in await lun_impact(inventory_client, never, moid), moid
    # 無効でも、前に記録した対応があれば返す。
    recorded = await lun_center(inventory_session)
    assert lun_elements(await lun_impact(inventory_client, recorded, "h1")) == [f"h1/{LOCAL_A}", "naa.600a"]


async def test_impact_luns_recorded_since_follows_later_relations_start(inventory_client, inventory_session):
    # 関係の記録が対応の記録より後に始まったときは、関係の側の始まりを使う（G2: 遅いほう）。
    vc = await lun_center(inventory_session, inventory_at=T1, mapping_since=T0)
    body = await lun_impact(inventory_client, vc, "h1", T2)
    assert utc_field(body, "recorded_since") == T1
    assert utc_field(body["luns"], "recorded_since") == T1


async def test_impact_luns_for_datastore_absent_at_time(inventory_client, inventory_session):
    vc = await lun_center(inventory_session)
    # T2 に ds2 が見えなくなる（対応の行は閉じていない）。
    objects = {moid: data for moid, data in LUN_OBJECTS.items() if moid != "ds2"}
    relations = {relation for relation in LUN_RELATIONS if "ds2" not in relation}
    await observe(inventory_session, vc, T2, objects, relations)
    body = await lun_impact(inventory_client, vc, "ds2", T2 + timedelta(minutes=5))
    assert body["status"] == "absent_at_time"
    assert lun_elements(body) == ["naa.600b"]


async def test_impact_luns_changes_put_relations_first_at_same_time(inventory_client, inventory_session):
    vc = await lun_center(
        inventory_session,
        lambda vc: mapping(vc, "ds1", "naa.600a", T0, T2),
    )
    objects = {moid: data for moid, data in LUN_OBJECTS.items() if moid != "vm2"}
    relations = {relation for relation in LUN_RELATIONS if "vm2" not in relation}
    await observe(inventory_session, vc, T2, objects, relations)
    params = {"from": T0.isoformat(), "to": NOW.isoformat()}
    body = await lun_impact(inventory_client, vc, "ds1", T2 + timedelta(minutes=5), **params)
    assert change_summary(body) == [
        ("vm_datastore", "vm2", "closed", T2),
        ("datastore_lun", "naa.600a", "closed", T2),
    ]


async def test_impact_luns_stale_when_mapping_job_stopped(
    inventory_client, inventory_session, inventory_settings,
):
    # PDL の照会と同じ基準: 対応のジョブの最後の成功から、間隔の 2 倍を超えたら stale。
    inventory_settings.storage_mapping_interval_seconds = 600
    vc = await lun_center(
        inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a"), mapping_success=T0,
    )
    within = await lun_impact(inventory_client, vc, "ds1", T0 + timedelta(seconds=1200))
    assert within["luns"]["status"] == "ok"
    late = await lun_impact(inventory_client, vc, "ds1", T0 + timedelta(seconds=1201))
    assert late["luns"]["status"] == "stale"
    assert lun_elements(late) == ["naa.600a"]
    assert utc_field(late["luns"], "last_success_at") == T0
    never = await lun_center(inventory_session, lambda vc: mapping(vc, "ds1", "naa.600a"), mapping_success=None)
    assert (await lun_impact(inventory_client, never, "ds1"))["luns"]["status"] == "stale"


async def test_impact_luns_limit_total_and_distinct(inventory_client, inventory_session, monkeypatch):
    monkeypatch.setattr(storage_mapping, "IMPACT_LUN_LIMIT", 2)
    vc = await lun_center(
        inventory_session,
        *(lambda vc, i=i: mapping(vc, "ds1", f"naa.60{i}") for i in (3, 1, 2)),
        # 同じ要素が 2 つのデータストアにあっても、一覧と総数には一度だけ含める。
        lambda vc: mapping(vc, "ds2", "naa.601"),
    )
    body = await lun_impact(inventory_client, vc, "ds1")
    assert lun_elements(body) == ["naa.601", "naa.602"]
    assert body["luns"]["total"] == 3
    h2 = await lun_impact(inventory_client, vc, "h2")
    assert lun_elements(h2) == ["naa.601", "naa.602"]
    assert h2["luns"]["total"] == 3


async def test_impact_luns_changes_merge_for_datastore_target(
    inventory_client, inventory_session, monkeypatch,
):
    late = T2 + timedelta(minutes=1)
    vc = await lun_center(
        inventory_session,
        lambda vc: mapping(vc, "ds1", "naa.600a", T0, T1),
        lambda vc: mapping(vc, "ds1", "naa.600b", T1),
        lambda vc: mapping(vc, "ds1", f"h1/{LOCAL_A}", late),
        lambda vc: mapping(vc, "ds2", "naa.600c", T1),
    )
    # T2 に vm2 が見えなくなる（vm2 と ds1 の関係が閉じる）。
    objects = {moid: data for moid, data in LUN_OBJECTS.items() if moid != "vm2"}
    relations = {relation for relation in LUN_RELATIONS if "vm2" not in relation}
    await observe(inventory_session, vc, T2, objects, relations)
    params = {"from": T0.isoformat(), "to": NOW.isoformat()}
    body = await lun_impact(inventory_client, vc, "ds1", T2 + timedelta(minutes=5), **params)
    expected = [
        ("datastore_lun", "naa.600a", "closed", T1),
        ("datastore_lun", "naa.600b", "opened", T1),
        ("vm_datastore", "vm2", "closed", T2),
        ("datastore_lun", f"h1/{LOCAL_A}", "opened", late),
    ]
    assert change_summary(body) == expected
    assert body["changes"]["total"] == 4
    items = body["changes"]["items"]
    assert items[0]["other"] == {"moid": "naa.600a", "entity_type": "StorageDevice", "name": "naa.600a"}
    # ローカルの要素はそのまま出さず、デバイス ID とホストの名前にする。
    assert items[3]["other"]["name"] == f"{LOCAL_A}（esx-1）"

    # 上限は関係の変化と合わせて数える（時刻の順に並べてから切る）。
    monkeypatch.setattr(storage_mapping, "IMPACT_LUN_LIMIT", 3)
    capped = await lun_impact(inventory_client, vc, "ds1", T2 + timedelta(minutes=5), **params)
    assert change_summary(capped) == expected[:3]
    assert capped["changes"]["total"] == 4

    # データストア以外の起点には、LUN の変化を入れない。
    host = await lun_impact(inventory_client, vc, "h1", T2 + timedelta(minutes=5), **params)
    assert all(kind != "datastore_lun" for kind, *_ in change_summary(host))
    # 期間を渡さなければ、変化の欄そのものを返さない（今までどおり）。
    assert "changes" not in await lun_impact(inventory_client, vc, "ds1", T2 + timedelta(minutes=5))


async def test_impact_luns_changes_start_at_mapping_recorded_since(inventory_client, inventory_session):
    vc = await lun_center(
        inventory_session,
        lambda vc: mapping(vc, "ds1", "naa.600a", T0 + timedelta(minutes=5)),
        lambda vc: mapping(vc, "ds1", "naa.600b", T2),
        mapping_since=T1,
    )
    params = {"from": T0.isoformat(), "to": NOW.isoformat()}
    body = await lun_impact(inventory_client, vc, "ds1", T2 + timedelta(minutes=5), **params)
    # 対応の記録の始まり（T1）より前の行の開始は、変化に数えない。
    assert change_summary(body) == [("datastore_lun", "naa.600b", "opened", T2)]


async def test_impact_luns_are_added_only_by_route(inventory_session, inventory_settings):
    # LUN は影響範囲の API のルートで足す。影響範囲の本体を直接呼ぶ経路には入らない（今はルートだけが呼ぶ）。
    vc = await lun_center(inventory_session)
    result = await get_inventory_impact(
        inventory_session, inventory_settings, vcenter_id=vc, moid="ds1", at=T1, from_time=T0, to_time=T2,
    )
    assert result is not None and result.status == "ok"
    assert result.luns is None
    assert "luns" not in result.model_dump(exclude_unset=True)


async def test_impact_luns_query_count_does_not_grow(inventory_client, inventory_session):
    small = await lun_center(inventory_session, lambda vc: mapping(vc, "ds1", f"h1/{LOCAL_A}"))
    large = await lun_center(
        inventory_session,
        *(lambda vc, i=i: mapping(vc, "ds1", f"h{i % 2 + 1}/t10.disk_{i}") for i in range(8)),
        *(lambda vc, i=i: mapping(vc, "ds1", f"naa.60{i}", T0, T1 + timedelta(minutes=i)) for i in range(5)),
    )
    params = {"from": T0.isoformat(), "to": NOW.isoformat()}
    statements: list[str] = []

    def track(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    counts = {}
    sql_event.listen(Engine, "before_cursor_execute", track)
    try:
        for moid in ("ds1", "h1", "vm1"):
            for size, vc in (("small", small), ("large", large)):
                statements.clear()
                body = await lun_impact(inventory_client, vc, moid, T1, **params)
                assert body["luns"]["total"] > 0, (moid, size)
                counts[moid, size] = len(statements)
    finally:
        sql_event.remove(Engine, "before_cursor_execute", track)
    for moid in ("ds1", "h1", "vm1"):
        assert counts[moid, "small"] == counts[moid, "large"], counts
    # LUN のぶんは、対応のジョブの状態・LUN の一覧・ホストの名前（VM はホストも）・変化（データストアだけ）。
    assert {moid: counts[moid, "large"] for moid in ("ds1", "h1", "vm1")} == {"ds1": 10, "h1": 11, "vm1": 12}
