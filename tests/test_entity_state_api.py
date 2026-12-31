"""VM とホストの状態の HTTP API を検証する（Issue #564 PR E）。

構成の差分の API（tests/test_inventory_api.py）と同じ流儀で、SQLite と PostgreSQL の両方で流す。
"""

import base64
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.inventory import InventoryObjectData, InventoryObservation
from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import (
    InventoryEntityState,
    InventoryEntityStateChange,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.main import create_app
from vcenter_event_assistant.services import alert_evidence
from vcenter_event_assistant.services.inventory import persist_inventory
from vcenter_event_assistant.settings import get_settings

STATES = "/api/inventory/entity-states"
CHANGES = "/api/inventory/entity-state-changes"
ATTENTION = "/api/inventory/attention/vms"
STATUS = "/api/inventory/status"
NOW = utcnow().replace(microsecond=0)
T0 = NOW - timedelta(hours=2)
T1 = T0 + timedelta(minutes=10)
T2 = T1 + timedelta(minutes=10)


@pytest.fixture(params=["sqlite", "postgres"])
async def state_session(request, tmp_path):
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'states.db'}"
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
def state_settings():
    return get_settings().model_copy(
        update={
            "auth_enabled": False,
            "scheduler_enabled": True,
            "inventory_sync_enabled": True,
            "inventory_state_enabled": True,
            "inventory_state_retention_days": 30,
            "inventory_state_snapshot_age_days": 7,
        }
    )


@pytest.fixture
async def state_client(state_session, state_settings, open_client):
    app = create_app()

    async def session():
        yield state_session

    app.dependency_overrides[get_session] = session
    app.dependency_overrides[get_app_settings] = lambda: state_settings
    async with open_client(None, app=app) as client:
        yield client


@pytest.fixture
def fixed_now(monkeypatch):
    from vcenter_event_assistant.services import entity_state_views

    monkeypatch.setattr(entity_state_views, "utcnow", lambda: NOW)


async def add_center(session, name="states"):
    center = VCenter(name=name, host="vc.example", username="u", password="p", is_enabled=True)
    session.add(center)
    await session.flush()
    return center.id


async def recorded(session, vc, *, first=T0, started=T2, success=None, **columns):
    state = InventorySyncState(
        vcenter_id=vc,
        state_instance_uuid="vc",
        state_first_success_at=first,
        state_last_started_at=started,
        state_last_success_at=success or started + timedelta(seconds=5),
        **columns,
    )
    session.add(state)
    await session.flush()
    return state


def state_row(vc, moid, key, value, *, verified=T2, entity_type="VirtualMachine", name=None, element=""):
    return InventoryEntityState(
        vcenter_id=vc, moid=moid, entity_type=entity_type, entity_name=name or moid,
        key=key, element=element, format=1, value=value, value_hash=f"{moid}-{key}",
        truncated=False, verified_at=verified,
    )


def vm_rows(
    vc, moid, *, power="poweredOn", running="guestToolsRunning", version="guestToolsCurrent",
    heartbeat="green", snapshots=0, oldest=None, verified=T2, name=None,
):
    """正規化（collectors/entity_state.py）と同じ形の VM の 4 キーを作る。"""
    off = power == "poweredOff"
    return [
        state_row(vc, moid, "vm.power", {"power_state": power}, verified=verified, name=name),
        state_row(vc, moid, "vm.tools", {
            "running": None if off else running, "version": version,
            "reason": "powered_off" if off else (None if running and version else "not_reported"),
        }, verified=verified, name=name),
        state_row(vc, moid, "vm.heartbeat", {
            "status": None if off else heartbeat,
            "reason": "powered_off" if off else (None if heartbeat else "not_reported"),
        }, verified=verified, name=name),
        state_row(vc, moid, "vm.snapshots", {
            "count": snapshots, "oldest_created_at": oldest,
        }, verified=verified, name=name),
    ]


def change_row(vc, after, observed, *, moid="vm", key="vm.snapshots", kind="change", **options):
    return InventoryEntityStateChange(**{
        "vcenter_id": vc, "moid": moid, "entity_type": "VirtualMachine", "entity_name": "guest",
        "key": key, "element": "", "kind": kind,
        "old_value": '{"count":0,"oldest_created_at":null}',
        "new_value": '{"count":1,"oldest_created_at":"2026-11-01T00:00:00Z"}',
        "truncated": False, "occurred_at": None, "changed_after": after, "observed_at": observed,
        **options,
    })


def utc_field(body, key):
    return datetime.fromisoformat(body[key]) if body[key] is not None else None


def iso(at):
    return at.isoformat().replace("+00:00", "Z")


async def get_states(client, vc, moid="vm", **params):
    return await client.get(STATES, params={"vcenter_id": str(vc), "entity_moid": moid, **params})


async def get_changes(client, vc, moid="vm", **params):
    return await client.get(CHANGES, params={"vcenter_id": str(vc), "entity_moid": moid, **params})


async def get_attention(client, vc, **params):
    return await client.get(ATTENTION, params={"vcenter_id": str(vc), **params})


# --- 権限と入力の検証 ---


async def test_entity_state_routes_require_viewer(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
    for path, params in (
        (STATES, {"entity_moid": "vm"}),
        (CHANGES, {"entity_moid": "vm"}),
        (ATTENTION, {}),
    ):
        query = {"vcenter_id": str(vc), **params}
        assert (await viewer_client.get(path, params=query)).status_code == 200, path
        assert (await anon_client.get(path, params=query)).status_code == 401, path


async def test_entity_state_routes_validate_query_and_unknown_vcenter(state_client, state_session):
    vc = await add_center(state_session)
    assert (await get_states(state_client, uuid4())).status_code == 404
    assert (await get_changes(state_client, uuid4())).status_code == 404
    assert (await get_attention(state_client, uuid4())).status_code == 404
    for path in (STATES, CHANGES):
        for params in ({}, {"vcenter_id": str(vc)}, {"entity_moid": "vm"}):
            assert (await state_client.get(path, params=params)).status_code == 422, (path, params)
        for moid in ("", "x" * 257):
            query = {"vcenter_id": str(vc), "entity_moid": moid}
            assert (await state_client.get(path, params=query)).status_code == 422
    assert (await state_client.get(ATTENTION)).status_code == 422
    assert (await get_attention(state_client, "invalid")).status_code == 422
    assert (await get_attention(state_client, vc, reason="unknown")).status_code == 422
    for bounds in (
        {"from": T1.isoformat()},
        {"to": T2.isoformat()},
        {"from": T2.isoformat(), "to": T1.isoformat()},
        {"from": "invalid", "to": T1.isoformat()},
    ):
        assert (await get_changes(state_client, vc, **bounds)).status_code == 422
    equal = {"from": T1.isoformat(), "to": T1.isoformat()}
    assert (await get_changes(state_client, vc, **equal)).status_code == 200
    for cursor in ("!!", base64.urlsafe_b64encode(b"[1]").decode(), "x" * 4097,
                   base64.urlsafe_b64encode(b'["not a time", 1]').decode()):
        assert (await get_changes(state_client, vc, cursor=cursor)).status_code == 422, cursor
        assert (await get_attention(state_client, vc, cursor=cursor)).status_code == 422, cursor
    # DB の整数に入らない id、UTC に直すと範囲を外れる時刻は、500 ではなく 422 にする。
    for position in (
        [T1.isoformat(), 10**30],
        [T1.isoformat(), 2**31],
        [T1.isoformat(), 0],
        [T1.isoformat(), -1],
        ["0001-01-01T00:00:00+14:00", 1],
        ["9999-12-31T23:59:59-14:00", 1],
    ):
        cursor = base64.urlsafe_b64encode(json.dumps(position).encode()).decode()
        assert (await get_changes(state_client, vc, cursor=cursor)).status_code == 422, position


# --- 対象の今の状態 ---


async def test_entity_states_not_recorded_and_disabled(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    body = (await get_states(state_client, vc)).json()
    assert body == {
        "target": {"moid": "vm", "entity_type": None, "name": "vm"},
        "status": "not_recorded",
        "first_success_at": None, "last_started_at": None, "last_success_at": None,
        "last_failure_at": None, "last_error": None, "last_warning": None, "last_warning_at": None,
        "items": [],
    }
    state_settings.inventory_state_enabled = False
    assert (await get_states(state_client, vc)).json()["status"] == "disabled"
    state_settings.inventory_state_enabled = True
    state_settings.scheduler_enabled = False
    assert (await get_states(state_client, vc)).json()["status"] == "disabled"


async def test_entity_state_apis_report_disabled_for_a_disabled_vcenter(state_client, state_session):
    """接続を無効にした vCenter は収集されないので、値が止まっていることを status で伝える。"""
    vc = await add_center(state_session)
    state_session.add(state_row(vc, "vm", "vm.power", {"power_state": "poweredOn"}))
    await recorded(state_session, vc, first=T1, started=T2)
    await state_session.commit()
    assert (await get_states(state_client, vc)).json()["status"] == "ok"
    center = await state_session.get(VCenter, vc)
    center.is_enabled = False
    await state_session.commit()
    for call in (get_states, get_changes, get_attention):
        body = (await call(state_client, vc)).json()
        assert body["status"] == "disabled", call.__name__
    assert len((await get_states(state_client, vc)).json()["items"]) == 1


async def test_attention_vm_name_and_order_do_not_depend_on_row_order(state_client, state_session):
    """持ち越したキーの行に古い名前が残っていても、最後に確かめた行の名前を使う。"""
    vc = await add_center(state_session)
    await recorded(state_session, vc, first=T1, started=T2)
    old = T1
    state_session.add_all([
        state_row(vc, "vm-1", "vm.heartbeat", {"status": "red", "reason": None}, verified=old, name="old-name"),
        state_row(vc, "vm-1", "vm.power", {"power_state": "poweredOn"}, verified=T2, name="new-name"),
        state_row(vc, "vm-1", "vm.snapshots", {"count": 0, "oldest_created_at": None}, verified=old, name="old-name"),
        state_row(vc, "vm-1", "vm.tools", {"running": "guestToolsRunning", "version": "guestToolsCurrent",
                                           "reason": None}, verified=old, name="old-name"),
    ])
    await state_session.commit()
    item = (await get_attention(state_client, vc)).json()["items"][0]
    assert item["entity_name"] == "new-name"
    assert (await get_states(state_client, vc, moid="vm-1")).json()["target"]["name"] == "new-name"


async def test_entity_states_return_values_carry_over_and_failure(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    other = await add_center(state_session, "other")
    success = T2 + timedelta(seconds=5)
    await recorded(
        state_session, vc, success=success, state_last_failure_at=T2 + timedelta(minutes=10),
        state_last_error="EntityStateReadTimeout: 状態の読み取りがタイムアウトしました。",
        state_last_warning="warn", state_last_warning_at=success,
    )
    rows = vm_rows(vc, "vm", name="guest", snapshots=2, oldest="2026-11-01T01:00:00Z")
    # 持ち越した行（verified_at が最後に成功した観測の読み始めより前）。
    rows[2].verified_at = T1
    state_session.add_all([
        *rows,
        state_row(vc, "h1", "host.boot", {"boot_time": "2026-12-01T03:00:00Z"}, entity_type="HostSystem"),
        # ほかのジョブのキーは返さない（対象の名前を引くときは使うので、名前は同じ対象の行に揃える）。
        state_row(vc, "vm", "storage.lun", {"x": 1}, element="naa.1", name="guest"),
        *vm_rows(other, "vm"),
    ])
    await state_session.flush()

    body = (await get_states(state_client, vc)).json()
    assert body["target"] == {"moid": "vm", "entity_type": "VirtualMachine", "name": "guest"}
    assert body["status"] == "ok"
    assert utc_field(body, "first_success_at") == T0
    assert utc_field(body, "last_started_at") == T2
    assert utc_field(body, "last_success_at") == success
    assert utc_field(body, "last_failure_at") == T2 + timedelta(minutes=10)
    assert body["last_error"].startswith("EntityStateReadTimeout")
    assert body["last_warning"] == "warn"
    assert [item["key"] for item in body["items"]] == ["vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots"]
    by_key = {item["key"]: item for item in body["items"]}
    assert by_key["vm.snapshots"] == {
        "key": "vm.snapshots", "key_label": "スナップショット", "element": "",
        "value": {"count": 2, "oldest_created_at": "2026-11-01T01:00:00Z"},
        "truncated": False, "verified_at": iso(T2), "carried_over": False,
    }
    # 読み始めの時刻は最後の成功（完了）より前でも、持ち越しではない。
    assert by_key["vm.power"]["carried_over"] is False
    assert by_key["vm.heartbeat"]["carried_over"] is True
    assert by_key["vm.heartbeat"]["verified_at"] == iso(T1)

    host = (await get_states(state_client, vc, "h1")).json()
    assert host["target"] == {"moid": "h1", "entity_type": "HostSystem", "name": "h1"}
    assert [item["key_label"] for item in host["items"]] == ["ホストの起動時刻"]

    # 無効にしても、残っている値と最後の成功の時刻を返す。
    state_settings.inventory_state_enabled = False
    disabled = (await get_states(state_client, vc)).json()
    assert disabled["status"] == "disabled"
    assert disabled["items"] == body["items"]
    assert utc_field(disabled, "last_success_at") == success


# --- 変化の一覧 ---


async def test_entity_state_changes_overlap_status_and_values(state_client, state_session, state_settings, fixed_now):
    vc = await add_center(state_session)
    other = await add_center(state_session, "other")
    unrecorded = (await get_changes(state_client, vc)).json()
    assert unrecorded["status"] == "not_recorded"
    assert unrecorded["recorded_since"] is None
    assert unrecorded["items"] == [] and unrecorded["total"] == 0
    assert unrecorded["next_cursor"] is None

    outside = NOW - timedelta(days=31)
    await recorded(state_session, vc, first=outside, success=T2)
    reboot = change_row(
        vc, T1, T2 + timedelta(minutes=5), moid="vm", key="host.boot", kind="reboot",
        old_value='{"boot_time":"2026-11-01T03:00:00Z"}', new_value='{"boot_time":"2026-12-01T03:00:00Z"}',
        occurred_at=datetime(2026, 12, 1, 3, tzinfo=timezone.utc),
    )
    truncated = change_row(vc, T0, T2, old_value='{"count":', new_value='{"count":2', truncated=True)
    plain = change_row(vc, T0, T2)
    state_session.add_all([
        plain, truncated, reboot,
        change_row(vc, T0, T1),  # 期間の始まりの境界（observed_at == from）は含めない
        change_row(vc, T2, T2 + timedelta(seconds=1)),  # 期間の終わりの境界（changed_after == to）は含めない
        change_row(vc, T1, T2, moid="vm-other"),
        change_row(other, T1, T2),
        change_row(vc, outside, outside),
        change_row(vc, T1, T2, key="storage.lun"),  # ほかのジョブのキー
    ])
    await state_session.flush()

    bounds = {"from": T1.astimezone(timezone(timedelta(hours=9))).isoformat(), "to": T2.isoformat()}
    body = (await get_changes(state_client, vc, **bounds)).json()
    assert body["status"] == "ok"
    assert utc_field(body, "first_success_at") == outside
    assert utc_field(body, "recorded_since") == NOW - timedelta(days=30)
    assert utc_field(body, "last_success_at") == T2
    assert body["total"] == 3
    assert [item["id"] for item in body["items"]] == [reboot.id, truncated.id, plain.id]
    first = body["items"][0]
    assert first == {
        "id": reboot.id, "vcenter_id": str(vc), "entity_moid": "vm", "entity_type": "VirtualMachine",
        "entity_name": "guest", "key": "host.boot", "key_label": "ホストの起動時刻", "element": "",
        "kind": "reboot",
        "old_value": {"boot_time": "2026-11-01T03:00:00Z"}, "new_value": {"boot_time": "2026-12-01T03:00:00Z"},
        "truncated": False, "occurred_at": "2026-12-01T03:00:00Z",
        "changed_after": iso(T1), "observed_at": iso(T2 + timedelta(minutes=5)),
    }
    assert (body["items"][1]["old_value"], body["items"][1]["new_value"]) == ('{"count":', '{"count":2')
    assert body["items"][2]["new_value"] == {"count": 1, "oldest_created_at": "2026-11-01T00:00:00Z"}

    # 既定の期間は保持期間の始まりから最後の成功（または今）まで。
    default = (await get_changes(state_client, vc)).json()
    assert default["total"] == 5
    historical = (await get_changes(state_client, vc, **{
        "from": (outside - timedelta(seconds=1)).isoformat(), "to": T0.isoformat(),
    })).json()
    assert historical["total"] == 1

    state_settings.inventory_state_enabled = False
    disabled = (await get_changes(state_client, vc, **bounds)).json()
    assert disabled["status"] == "disabled"
    assert disabled["items"] == body["items"]


async def test_entity_state_changes_page_with_cursor(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    rows = [change_row(vc, T0, T1 + timedelta(seconds=index % 7)) for index in range(205)]
    state_session.add_all(rows)
    await state_session.flush()
    expected = [row.id for row in sorted(rows, key=lambda row: (row.observed_at, row.id), reverse=True)]

    first = (await get_changes(state_client, vc)).json()
    assert first["total"] == 205
    assert len(first["items"]) == 200
    assert first["next_cursor"]
    second = (await get_changes(state_client, vc, cursor=first["next_cursor"])).json()
    assert second["total"] == 205
    assert second["next_cursor"] is None
    assert [item["id"] for item in first["items"] + second["items"]] == expected


# --- 要注意の VM ---


async def attention_fixture(session, vc):
    old = (NOW - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = (NOW - timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [
        *vm_rows(vc, "vm-ok", name="a-ok"),
        *vm_rows(vc, "vm-red", name="b-red", heartbeat="red"),
        *vm_rows(vc, "vm-yellow", name="c-yellow", heartbeat="yellow"),
        *vm_rows(vc, "vm-gray", name="d-gray", heartbeat="gray", running="guestToolsRunning"),
        *vm_rows(vc, "vm-unreported", name="e-unreported", heartbeat=None),
        *vm_rows(vc, "vm-tools", name="f-tools", running="guestToolsNotRunning", heartbeat="gray"),
        *vm_rows(vc, "vm-notools", name="g-notools", running="guestToolsNotRunning",
                 version="guestToolsNotInstalled", heartbeat="gray"),
        *vm_rows(vc, "vm-outdated", name="h-outdated", version="guestToolsNeedUpgrade"),
        # 電源が切れた VM は、Tools とハートビートの理由に入れない。古いスナップショットは拾う。
        *vm_rows(vc, "vm-off", name="i-off", power="poweredOff", version="guestToolsNotInstalled",
                 snapshots=1, oldest=old),
        *vm_rows(vc, "vm-off-recent", name="j-off-recent", power="poweredOff", snapshots=1, oldest=recent),
        # 一時停止した VM は、ハートビートが gray のまま（reason は null）で記録される。
        *vm_rows(vc, "vm-suspended", name="k-suspended", power="suspended", heartbeat="gray",
                 running="guestToolsNotRunning"),
        *vm_rows(vc, "vm-carried", name="l-carried", heartbeat="red", snapshots=3, oldest=old, verified=T1),
    ]
    session.add_all(rows)
    # 電源の行が無い VM は、電源が入っているとはみなさない。
    session.add(state_row(vc, "vm-nopower", "vm.heartbeat", {"status": "red", "reason": None}, name="m-nopower"))
    session.add(state_row(vc, "h1", "host.boot", {"boot_time": "2026-12-01T03:00:00Z"}, entity_type="HostSystem"))
    await session.flush()
    return old


async def test_attention_vms_conditions(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    other = await add_center(state_session, "other")
    await recorded(state_session, vc)
    old = await attention_fixture(state_session, vc)
    state_session.add_all(vm_rows(other, "vm-other-red", heartbeat="red"))
    await state_session.flush()

    body = (await get_attention(state_client, vc)).json()
    assert body["status"] == "ok"
    assert body["snapshot_age_days"] == 7
    reasons = {item["entity_moid"]: item["reasons"] for item in body["items"]}
    assert reasons == {
        "vm-red": ["heartbeat_red"],
        "vm-tools": ["tools_not_running"],
        "vm-notools": ["tools_not_installed"],
        "vm-off": ["snapshot_old"],
        "vm-carried": ["heartbeat_red", "snapshot_old"],
    }
    assert [item["entity_name"] for item in body["items"]] == ["b-red", "f-tools", "g-notools", "i-off", "l-carried"]
    assert body["total"] == 5
    assert body["counts"] == {
        "tools_not_running": 1, "tools_not_installed": 1, "heartbeat_red": 2, "snapshot_old": 2,
    }
    carried = next(item for item in body["items"] if item["entity_moid"] == "vm-carried")
    assert carried == {
        "vcenter_id": str(vc), "entity_moid": "vm-carried", "entity_name": "l-carried",
        "reasons": ["heartbeat_red", "snapshot_old"],
        "power_state": "poweredOn", "tools_running": "guestToolsRunning", "tools_version": "guestToolsCurrent",
        "heartbeat_status": "red", "snapshot_count": 3, "snapshot_oldest_created_at": old,
        "verified_at": iso(T1), "carried_over": True,
    }
    off = next(item for item in body["items"] if item["entity_moid"] == "vm-off")
    assert (off["power_state"], off["heartbeat_status"], off["carried_over"]) == ("poweredOff", None, False)

    red = (await get_attention(state_client, vc, reason="heartbeat_red")).json()
    assert [item["entity_moid"] for item in red["items"]] == ["vm-red", "vm-carried"]
    assert red["total"] == 2
    assert red["counts"] == body["counts"]


async def test_attention_vms_snapshot_age_uses_setting(state_client, state_session, state_settings, fixed_now):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    await attention_fixture(state_session, vc)
    state_settings.inventory_state_snapshot_age_days = 5
    body = (await get_attention(state_client, vc, reason="snapshot_old")).json()
    assert body["snapshot_age_days"] == 5
    assert [item["entity_moid"] for item in body["items"]] == ["vm-off", "vm-off-recent", "vm-carried"]


async def test_attention_vms_status_and_paging(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    empty = (await get_attention(state_client, vc)).json()
    assert empty["status"] == "not_recorded"
    assert empty["items"] == [] and empty["total"] == 0 and empty["next_cursor"] is None
    assert empty["counts"] == {"tools_not_running": 0, "tools_not_installed": 0, "heartbeat_red": 0, "snapshot_old": 0}

    await recorded(state_session, vc)
    for index in range(203):
        state_session.add_all(vm_rows(vc, f"vm-{index:03d}", name="same name", heartbeat="red"))
    await state_session.flush()
    first = (await get_attention(state_client, vc)).json()
    assert first["total"] == 203
    assert len(first["items"]) == 200
    second = (await get_attention(state_client, vc, cursor=first["next_cursor"])).json()
    assert second["next_cursor"] is None
    moids = [item["entity_moid"] for item in first["items"] + second["items"]]
    assert moids == [f"vm-{index:03d}" for index in range(203)]

    state_settings.inventory_state_enabled = False
    assert (await get_attention(state_client, vc)).json()["status"] == "disabled"


async def test_attention_vms_from_persisted_observation(state_client, state_session, fixed_now):
    """保存の関数（persist_entity_states）で書いた行を、API がそのまま読めること。"""
    from vcenter_event_assistant.services.entity_state import (
        EntityStateObservation,
        ObservedEntity,
        persist_entity_states,
    )

    vc = await add_center(state_session)
    await persist_inventory(
        state_session, vc,
        InventoryObservation("vc", {"vm": InventoryObjectData("VirtualMachine", "guest")}, set(), set()),
        observed_at=T0, started_at=T0,
    )
    observation = EntityStateObservation("vc", T1, T1 + timedelta(seconds=3), {
        "vm": ObservedEntity("VirtualMachine", "guest", {
            ("vm.power", ""): {"power_state": "poweredOn"},
            ("vm.tools", ""): {"running": "guestToolsNotRunning", "version": "guestToolsCurrent", "reason": None},
            ("vm.heartbeat", ""): {"status": "gray", "reason": None},
            ("vm.snapshots", ""): {"count": 0, "oldest_created_at": None},
        }),
    })
    await persist_entity_states(state_session, vc, observation)
    await state_session.flush()

    body = (await get_attention(state_client, vc)).json()
    assert [(item["entity_moid"], item["reasons"], item["carried_over"]) for item in body["items"]] == [
        ("vm", ["tools_not_running"], False),
    ]
    assert utc_field(body, "last_started_at") == T1
    states = (await get_states(state_client, vc)).json()
    assert {item["carried_over"] for item in states["items"]} == {False}


# --- 収集の状態 ---


async def test_inventory_status_returns_state_columns(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    await recorded(
        state_session, vc, success=T2 + timedelta(seconds=5),
        state_last_failure_at=T1, state_last_error="EntityStateReadMissing: x",
        state_last_warning="warn", state_last_warning_at=T2, state_object_count=23,
    )
    body = (await state_client.get(STATUS)).json()
    assert body["state_enabled"] is True
    item = body["vcenters"][0]
    assert {key: item[key] for key in item if key.startswith("state_") and not key.startswith("state_pnic_")} == {
        "state_first_success_at": iso(T0),
        "state_last_started_at": iso(T2),
        "state_last_success_at": iso(T2 + timedelta(seconds=5)),
        "state_last_failure_at": iso(T1),
        "state_last_error": "EntityStateReadMissing: x",
        "state_last_warning": "warn",
        "state_last_warning_at": iso(T2),
        "state_object_count": 23,
    }
    for flag in ("scheduler_enabled", "inventory_sync_enabled", "inventory_state_enabled"):
        setattr(state_settings, flag, False)
        assert (await state_client.get(STATUS)).json()["state_enabled"] is False, flag
        setattr(state_settings, flag, True)


def test_cursor_round_trip_is_urlsafe():
    from vcenter_event_assistant.services.entity_state_views import decode_cursor, encode_cursor

    cursor = encode_cursor(["名前/+?", "vm-1"])
    assert "+" not in cursor and "/" not in cursor
    assert decode_cursor(cursor, (str, str)) == ["名前/+?", "vm-1"]
    assert json.loads(base64.urlsafe_b64decode(cursor)) == ["名前/+?", "vm-1"]


# --- ハードウェアの状態とセンサー（Issue #561） ---


async def test_sensor_keys_have_labels_and_can_be_filtered_by_key(state_client, state_session):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    sensor = {
        "name": "Fan 1", "type": "fan", "health": "yellow", "reading": 5400,
        "unit_modifier": 0, "base_units": "RPM", "rate_units": None,
    }
    state_session.add_all([
        state_row(vc, "h1", "host.boot", {"boot_time": "2026-12-01T03:00:00Z"}, entity_type="HostSystem"),
        state_row(vc, "h1", "host.overall_status", {"status": "yellow"}, entity_type="HostSystem"),
        state_row(vc, "h1", "host.sensors", {
            "available": True, "runtime": True, "numeric_sensors": 2, "hardware_elements": 1, "dropped": 0,
        }, entity_type="HostSystem"),
        state_row(vc, "h1", "host.sensor", sensor, entity_type="HostSystem", element="id:0.29.0.1"),
        state_row(vc, "h1", "host.sensor", {**sensor, "name": "Fan 2", "health": "green"},
                  entity_type="HostSystem", element="id:0.29.0.2"),
        state_row(vc, "h1", "host.hardware_status", {"category": "cpu", "name": "CPU 1", "status": "green"},
                  entity_type="HostSystem", element="cpu/CPU 1"),
        state_row(vc, "ds1", "datastore.overall_status", {"status": "red"}, entity_type="Datastore"),
    ])
    await state_session.flush()

    # key を渡さないときは要素の無いキーだけ（ホストごとに数百あるセンサーの要素は返さない）。
    host = (await get_states(state_client, vc, "h1")).json()
    assert [(item["key"], item["key_label"], item["element"]) for item in host["items"]] == [
        ("host.boot", "ホストの起動時刻", ""),
        ("host.overall_status", "ホストの全体の状態", ""),
        ("host.sensors", "センサーの取得結果", ""),
    ]

    only = (await get_states(state_client, vc, "h1", key="host.sensor")).json()
    assert [(item["key_label"], item["element"]) for item in only["items"]] == [
        ("センサー", "id:0.29.0.1"), ("センサー", "id:0.29.0.2"),
    ]
    assert only["items"][0]["value"] == sensor
    hardware = (await get_states(state_client, vc, "h1", key="host.hardware_status")).json()
    assert [(item["key_label"], item["element"]) for item in hardware["items"]] == [
        ("ハードウェアの状態", "cpu/CPU 1")
    ]
    assert only["target"]["entity_type"] == "HostSystem"
    assert (await get_states(state_client, vc, "h1", key="vm.power")).json()["items"] == []

    datastore = (await get_states(state_client, vc, "ds1")).json()
    assert [(item["key_label"], item["value"]) for item in datastore["items"]] == [
        ("データストアの全体の状態", {"status": "red"})
    ]

    # storage.path・storage.lun（Issue #562 の PR E2a）は、画面の PR F2 まで返さない。
    for key in ("unknown.key", "", "x" * 65, "storage.lun", "storage.path"):
        assert (await get_states(state_client, vc, "h1", key=key)).status_code == 422, key


async def test_sensor_key_filter_requires_viewer(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
    query = {"vcenter_id": str(vc), "entity_moid": "h1", "key": "host.sensor"}
    assert (await viewer_client.get(STATES, params=query)).status_code == 200
    assert (await anon_client.get(STATES, params=query)).status_code == 401


async def test_sensor_removal_summary_is_listed_as_a_change(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    state_session.add(change_row(
        vc, T1, T2, moid="h1", key="host.sensor", kind="summary",
        entity_type="HostSystem", old_value=None, new_value='{"removed":25}',
    ))
    await state_session.flush()
    (item,) = (await get_changes(state_client, vc, "h1")).json()["items"]
    assert (item["key_label"], item["kind"], item["element"]) == ("センサー", "summary", "")
    assert item["old_value"] is None and item["new_value"] == {"removed": 25}


async def test_state_changes_can_be_filtered_by_key(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    state_session.add_all([
        change_row(vc, T1, T2, moid="h1", key="host.sensor", entity_type="HostSystem",
                   element="id:1", old_value='{"health":"green"}', new_value='{"health":"red"}'),
        change_row(vc, T1, T2, moid="h1", key="host.overall_status", entity_type="HostSystem",
                   old_value='{"status":"green"}', new_value='{"status":"red"}'),
    ])
    await state_session.flush()
    every = (await get_changes(state_client, vc, "h1")).json()["items"]
    assert {item["key"] for item in every} == {"host.sensor", "host.overall_status"}
    only = (await get_changes(state_client, vc, "h1", key="host.sensor")).json()["items"]
    assert [(item["key"], item["element"]) for item in only] == [("host.sensor", "id:1")]
    # storage.path・storage.lun（Issue #562 の PR E2a）の変化も、画面の PR F2 まで返さない。
    for key in ("unknown.key", "", "x" * 65, "storage.path", "storage.lun"):
        assert (await get_changes(state_client, vc, "h1", key=key)).status_code == 422, key


# --- ホストの時刻と NTP（Issue #565） ---

HOST_ATTENTION = "/api/inventory/attention/hosts"
ATTENTION_HOSTS_BEFORE_C1A = Path(__file__).parent / "fixtures" / "attention_hosts_before_c1a.txt"


async def get_host_attention(client, vc, **params):
    return await client.get(HOST_ATTENTION, params={"vcenter_id": str(vc), **params})


def host_time_rows(
    vc, moid, *, skew=0.06, exceeds=False, servers=("ntp1",), running=True, protocol="ntp",
    ptp_running=None, verified=T2, name=None, ntp=True, time=True,
):
    rows = []
    if time:
        rows.append(state_row(vc, moid, "host.time", {
            "skew_seconds": skew, "round_trip_seconds": 0.05, "uncertainty_seconds": 0.03,
            "exceeds": exceeds, "threshold_seconds": 30,
        }, verified=verified, entity_type="HostSystem", name=name))
    if ntp:
        rows.append(state_row(vc, moid, "host.ntp", {
            "protocol": protocol,
            "servers": None if servers is None else list(servers),
            "server_count": None if servers is None else len(servers),
            "running": running, "policy": "on" if running else "off", "ptp_running": ptp_running,
        }, verified=verified, entity_type="HostSystem", name=name))
    return rows


async def test_host_time_keys_have_labels_and_can_be_filtered(state_client, state_session):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    state_session.add_all(host_time_rows(vc, "h1", skew=42.0, exceeds=True))
    await state_session.flush()
    body = (await get_states(state_client, vc, "h1")).json()
    assert [(item["key"], item["key_label"]) for item in body["items"]] == [
        ("host.time", "ホストの時刻の差"), ("host.ntp", "NTP の設定"),
    ]
    only = (await get_states(state_client, vc, "h1", key="host.time")).json()
    (item,) = only["items"]
    assert item["value"]["skew_seconds"] == 42.0 and item["value"]["exceeds"] is True


async def test_attention_hosts_requires_viewer(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
    query = {"vcenter_id": str(vc)}
    assert (await viewer_client.get(HOST_ATTENTION, params=query)).status_code == 200
    assert (await anon_client.get(HOST_ATTENTION, params=query)).status_code == 401


async def test_attention_hosts_validates_query(state_client, state_session):
    vc = await add_center(state_session)
    assert (await get_host_attention(state_client, uuid4())).status_code == 404
    assert (await state_client.get(HOST_ATTENTION)).status_code == 422
    assert (await get_host_attention(state_client, "invalid")).status_code == 422
    # VM の理由は、ホストの一覧では受け付けない。
    for reason in ("unknown", "heartbeat_red"):
        assert (await get_host_attention(state_client, vc, reason=reason)).status_code == 422
    for cursor in ("!!", base64.urlsafe_b64encode(b"[1]").decode(), "x" * 4097):
        assert (await get_host_attention(state_client, vc, cursor=cursor)).status_code == 422, cursor


async def test_attention_hosts_conditions(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    other = await add_center(state_session, "other")
    await recorded(state_session, vc)
    state_session.add_all([
        *host_time_rows(vc, "h-ok", name="a-ok"),
        *host_time_rows(vc, "h-skew", name="b-skew", skew=-45.5, exceeds=True),
        *host_time_rows(vc, "h-noserver", name="c-noserver", servers=()),
        *host_time_rows(vc, "h-stopped", name="d-stopped", running=False),
        # PTP で合わせているホストは、NTP のサーバーが空でもサービスが止まっていても要注意にしない。
        *host_time_rows(vc, "h-ptp", name="e-ptp", servers=(), running=False, protocol="ptp"),
        *host_time_rows(vc, "h-ptpd", name="f-ptpd", servers=(), running=False, protocol=None,
                        ptp_running=True),
        # サーバーが不明（dateTimeInfo を返さない）なら、サーバーが無いとはみなさない。
        *host_time_rows(vc, "h-unknown", name="g-unknown", servers=None, running=False),
        # 前回の値を引き継いだホストも、記録した値で判定し、持ち越しの印を付ける。
        *host_time_rows(vc, "h-carried", name="h-carried", skew=50.0, exceeds=True, servers=(),
                        verified=T1),
        # 時刻を読めていない（行が無い）ホストは、NTP の理由だけで判定する。
        *host_time_rows(vc, "h-ntponly", name="i-ntponly", time=False, running=False),
        # VM の行は混ぜない。
        *vm_rows(vc, "vm-red", heartbeat="red"),
    ])
    state_session.add_all(host_time_rows(other, "h-other", skew=99.0, exceeds=True))
    await state_session.flush()

    body = (await get_host_attention(state_client, vc)).json()
    assert body["status"] == "ok"
    assert body["time_skew_seconds"] == 30
    reasons = {item["entity_moid"]: item["reasons"] for item in body["items"]}
    assert reasons == {
        "h-skew": ["time_skew"],
        "h-noserver": ["ntp_no_servers"],
        "h-stopped": ["ntp_not_running"],
        "h-carried": ["time_skew", "ntp_no_servers"],
        "h-ntponly": ["ntp_not_running"],
    }
    assert [item["entity_name"] for item in body["items"]] == [
        "b-skew", "c-noserver", "d-stopped", "h-carried", "i-ntponly",
    ]
    assert body["total"] == 5
    assert body["counts"] == {"time_skew": 2, "ntp_no_servers": 2, "ntp_not_running": 2, "mount_inaccessible": 0}
    carried = next(item for item in body["items"] if item["entity_moid"] == "h-carried")
    assert carried == {
        "vcenter_id": str(vc), "entity_moid": "h-carried", "entity_name": "h-carried",
        "reasons": ["time_skew", "ntp_no_servers"],
        "skew_seconds": 50.0, "threshold_seconds": 30, "time_exceeds": True,
        "ntp_protocol": "ntp", "ntp_servers": [], "ntp_server_count": 0,
        "ntp_running": True, "ntp_policy": "on", "ptp_running": None,
        "inaccessible_mount_count": 0,
        "verified_at": iso(T1), "carried_over": True,
    }
    ntponly = next(item for item in body["items"] if item["entity_moid"] == "h-ntponly")
    assert ntponly["skew_seconds"] is None and ntponly["time_exceeds"] is None
    assert ntponly["ntp_servers"] == ["ntp1"] and ntponly["carried_over"] is False

    skew = (await get_host_attention(state_client, vc, reason="time_skew")).json()
    assert [item["entity_moid"] for item in skew["items"]] == ["h-skew", "h-carried"]
    assert skew["total"] == 2 and skew["counts"] == body["counts"]

    state_settings.inventory_state_time_skew_seconds = 60
    # 判定は記録した値（読んだときのしきい値で決めた exceeds）で行い、設定は次の読み取りから効く。
    assert (await get_host_attention(state_client, vc)).json()["time_skew_seconds"] == 60
    assert len((await get_host_attention(state_client, vc, reason="time_skew")).json()["items"]) == 2


async def test_attention_hosts_status_and_paging(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    empty = (await get_host_attention(state_client, vc)).json()
    assert empty["status"] == "not_recorded"
    assert empty["items"] == [] and empty["total"] == 0 and empty["next_cursor"] is None
    assert empty["counts"] == {"time_skew": 0, "ntp_no_servers": 0, "ntp_not_running": 0, "mount_inaccessible": 0}

    await recorded(state_session, vc)
    for index in range(203):
        state_session.add_all(host_time_rows(vc, f"h-{index:03d}", name="same", skew=40.0, exceeds=True))
    await state_session.flush()
    first = (await get_host_attention(state_client, vc)).json()
    assert first["total"] == 203 and len(first["items"]) == 200
    second = (await get_host_attention(state_client, vc, cursor=first["next_cursor"])).json()
    assert second["next_cursor"] is None
    moids = [item["entity_moid"] for item in first["items"] + second["items"]]
    assert moids == [f"h-{index:03d}" for index in range(203)]

    state_settings.inventory_state_enabled = False
    assert (await get_host_attention(state_client, vc)).json()["status"] == "disabled"


async def test_attention_hosts_from_persisted_observation(state_client, state_session):
    """保存の関数で書いた行（host.time・host.ntp）を、API がそのまま読めること。"""
    from vcenter_event_assistant.services.entity_state import (
        EntityStateObservation,
        ObservedEntity,
        persist_entity_states,
    )

    vc = await add_center(state_session)
    await persist_inventory(
        state_session, vc,
        InventoryObservation("vc", {"host": InventoryObjectData("HostSystem", "esx")}, set(), set()),
        observed_at=T0, started_at=T0,
    )
    values = {row.key: row.value for row in host_time_rows(vc, "host", skew=31.5, exceeds=True)}
    observation = EntityStateObservation("vc", T1, T1 + timedelta(seconds=3), {
        "host": ObservedEntity("HostSystem", "esx", {
            ("host.boot", ""): {"boot_time": "2026-12-01T03:00:00Z"},
            ("host.maintenance", ""): {"in_maintenance": False},
            ("host.connection", ""): {"connection_state": "connected"},
            ("host.overall_status", ""): {"status": "green"},
            ("host.time", ""): values["host.time"],
            ("host.ntp", ""): values["host.ntp"],
        }, carry_over={"host.sensors", "host.sensor", "host.hardware_status", "host.certificate"}),
    })
    await persist_entity_states(state_session, vc, observation)
    await state_session.flush()
    body = (await get_host_attention(state_client, vc)).json()
    assert [(item["entity_moid"], item["reasons"], item["carried_over"]) for item in body["items"]] == [
        ("host", ["time_skew"], False),
    ]


async def test_attention_hosts_keep_ntp_reasons_when_the_value_is_summarized(state_client, state_session):
    """長い NTP サーバーの名前で値が要約（``servers: null``）になっても、件数で NTP の理由を付ける。"""
    from vcenter_event_assistant.services.entity_state import (
        EntityStateObservation,
        ObservedEntity,
        persist_entity_states,
    )

    vc = await add_center(state_session)
    await persist_inventory(
        state_session, vc,
        InventoryObservation("vc", {"host": InventoryObjectData("HostSystem", "esx")}, set(), set()),
        observed_at=T0, started_at=T0,
    )
    values = {row.key: row.value for row in host_time_rows(vc, "host", skew=1.0, exceeds=False)}
    servers = [f"ntp{i:02d}." + "x" * 48 + ".example.com" for i in range(16)]
    assert all(len(name) >= 60 for name in servers)
    ntp = {"protocol": "ntp", "servers": servers, "server_count": 16, "running": False,
           "policy": "on", "ptp_running": False}
    observation = EntityStateObservation("vc", T1, T1 + timedelta(seconds=3), {
        "host": ObservedEntity("HostSystem", "esx", {
            ("host.boot", ""): {"boot_time": "2026-12-01T03:00:00Z"},
            ("host.maintenance", ""): {"in_maintenance": False},
            ("host.connection", ""): {"connection_state": "connected"},
            ("host.overall_status", ""): {"status": "green"},
            ("host.time", ""): values["host.time"],
            ("host.ntp", ""): ntp,
        }, carry_over={"host.sensors", "host.sensor", "host.hardware_status", "host.certificate"}),
    })
    await persist_entity_states(state_session, vc, observation)
    await state_session.flush()
    body = (await get_host_attention(state_client, vc)).json()
    (item,) = body["items"]
    # 値は要約になり、サーバーの一覧は落ちて件数だけが残る。
    assert item["ntp_servers"] is None and item["ntp_server_count"] == 16
    assert item["reasons"] == ["ntp_not_running"]


# --- 証明書とライセンスの期限（Issue #565 の 2 つ目の PR） ---

EXPIRATIONS = "/api/inventory/attention/expirations"


def cert_row(vc, moid, not_after, *, status="good", verified=T2, name=None):
    return state_row(vc, moid, "host.certificate", {"not_after": not_after, "status": status},
                     verified=verified, entity_type="HostSystem", name=name)


def license_row(vc, element, expires_at, *, target="host", entity_name="esx", evaluation=True,
                verified=T2, license_name="Evaluation Mode", expiration=None):
    return state_row(vc, "ServiceInstance", "vcenter.license", {
        "license_name": license_name, "edition_key": "eval" if evaluation else "esx.std",
        "evaluation": evaluation, "target": target, "entity_name": entity_name,
        "expires_at": expires_at,
        "expiration": expiration or ("date" if expires_at else "none"),
    }, verified=verified, entity_type="ServiceInstance", name="ServiceInstance", element=element)


def vc_cert_row(vc, not_after, *, verified=T2):
    return state_row(vc, "ServiceInstance", "vcenter.certificate",
                     {"not_after": not_after, "source": "tls_peer"},
                     verified=verified, entity_type="ServiceInstance", name="ServiceInstance")


def days(n, **extra):
    return iso(NOW + timedelta(days=n, **extra))


def test_expiry_state_boundaries():
    from vcenter_event_assistant.services.entity_state_views import expiry_state

    now = datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc)
    # ちょうど 30 日後は「近い」に入り、30 日と 1 秒後は入らない。
    assert expiry_state(now + timedelta(days=30), now, 30) == (30, "expiring")
    assert expiry_state(now + timedelta(days=30, seconds=1), now, 30) == (30, None)
    # 今日のうちに切れる（まだ切れていない）は残り 0 日。切れた時刻ちょうどもまだ有効（notAfter まで）。
    assert expiry_state(now + timedelta(hours=5), now, 30) == (0, "expiring")
    assert expiry_state(now, now, 30) == (0, "expiring")
    # 切れた 1 秒後から負。翌日（24 時間後）も -1 で、24 時間と 1 秒で -2。
    assert expiry_state(now - timedelta(seconds=1), now, 30) == (-1, "expired")
    assert expiry_state(now - timedelta(days=1), now, 30) == (-1, "expired")
    assert expiry_state(now - timedelta(days=1, seconds=1), now, 30) == (-2, "expired")
    # うるう年: 2028-02-28 から 2028-03-01 は 2 日（2 月 29 日を数える）。
    leap = datetime(2028, 2, 28, tzinfo=timezone.utc)
    assert expiry_state(datetime(2028, 3, 1, tzinfo=timezone.utc), leap, 1) == (2, None)
    assert expiry_state(datetime(2028, 3, 1, tzinfo=timezone.utc), leap, 2) == (2, "expiring")
    # 時刻帯の違いは UTC に直して比べる（暦日ではなく 24 時間の区切り）。
    tokyo = timezone(timedelta(hours=9))
    assert expiry_state(datetime(2026, 12, 10, 3, 0, tzinfo=tokyo), now, 30) == (0, "expiring")
    assert expiry_state(datetime(2026, 12, 10, 12, 0, tzinfo=tokyo), now, 30) == (1, "expiring")


async def test_expirations_requires_viewer(viewer_client, anon_client):
    assert (await viewer_client.get(EXPIRATIONS)).status_code == 200
    assert (await anon_client.get(EXPIRATIONS)).status_code == 401


async def test_expirations_validates_query(state_client, state_session, state_settings):
    await add_center(state_session)
    assert (await state_client.get(EXPIRATIONS, params={"vcenter_id": str(uuid4())})).status_code == 404
    assert (await state_client.get(EXPIRATIONS, params={"vcenter_id": "invalid"})).status_code == 422
    for value in ("0", "-1", "3651", "x"):
        assert (await state_client.get(EXPIRATIONS, params={"days": value})).status_code == 422, value
    assert (await state_client.get(EXPIRATIONS, params={"days": "3650"})).status_code == 200
    assert (await state_client.get(EXPIRATIONS, params={"kind": "unknown"})).status_code == 422
    for cursor in ("!!", base64.urlsafe_b64encode(b"[1]").decode(), "x" * 4097,
                   base64.urlsafe_b64encode(b'["a", "b", "c", "d", "e"]').decode(),
                   base64.urlsafe_b64encode(b'["2027-01-01T00:00:00Z", "license", "c", "d", 1]').decode(),
                   base64.urlsafe_b64encode(b'["9999-12-31T23:59:59-14:00", "license", "c", "d", ""]').decode()):
        assert (await state_client.get(EXPIRATIONS, params={"cursor": cursor})).status_code == 422, cursor


async def test_expirations_conditions_across_vcenters(state_client, state_session, state_settings, fixed_now):
    vc = await add_center(state_session, "a-vc")
    other = await add_center(state_session, "b-vc")
    await recorded(state_session, vc)
    await recorded(state_session, other)
    state_session.add_all([
        cert_row(vc, "h-ok", days(400), name="esx-ok"),
        cert_row(vc, "h-soon", days(10), status="expiring", name="esx-soon"),
        cert_row(vc, "h-30", days(30), name="esx-30"),
        cert_row(vc, "h-31", days(30, seconds=1), name="esx-31"),
        cert_row(vc, "h-gone", days(-3), status="expired", name="esx-gone", verified=T1),
        cert_row(vc, "h-unknown", None, status="unknown", name="esx-unknown"),
        license_row(vc, "host-1", days(5), entity_name="esx01"),
        license_row(vc, "instance", None, target="vcenter", entity_name="vcsa", evaluation=False,
                    license_name="vCenter Standard"),
        license_row(vc, "host-x", None, expiration="unreadable"),
        vc_cert_row(vc, days(20)),
        # VM の行やほかのキーは混ぜない。
        *vm_rows(vc, "vm-1"),
        cert_row(other, "h-other", days(-1, hours=-1), status="expired", name="esx-other"),
    ])
    await state_session.flush()

    body = (await state_client.get(EXPIRATIONS)).json()
    assert body["warn_days"] == 30 and body["expiry_enabled"] is True
    assert body["evaluated_at"] == iso(NOW)
    order = [(item["kind"], item["vcenter_name"], item["entity_moid"], item["element"]) for item in body["items"]]
    assert order == [
        ("host_certificate", "a-vc", "h-gone", ""),
        ("host_certificate", "b-vc", "h-other", ""),
        ("license", "a-vc", "ServiceInstance", "host-1"),
        ("host_certificate", "a-vc", "h-soon", ""),
        ("vcenter_certificate", "a-vc", "ServiceInstance", ""),
        ("host_certificate", "a-vc", "h-30", ""),
    ]
    assert body["total"] == 6 and body["next_cursor"] is None
    assert body["counts"] == {"host_certificate": 4, "license": 1, "vcenter_certificate": 1}
    assert body["state_counts"] == {"expiring": 4, "expired": 2}
    gone = body["items"][0]
    assert gone == {
        "kind": "host_certificate", "state": "expired", "vcenter_id": str(vc), "vcenter_name": "a-vc",
        "entity_moid": "h-gone", "entity_type": "HostSystem", "entity_name": "esx-gone", "element": "",
        "expires_at": days(-3), "days_left": -3, "certificate_status": "expired",
        "license_name": None, "edition_key": None, "evaluation": None,
        "assignee_kind": None, "assignee_name": None,
        "verified_at": iso(T1), "carried_over": True,
    }
    lic = body["items"][2]
    assert lic["state"] == "expiring" and lic["days_left"] == 5
    assert lic["license_name"] == "Evaluation Mode" and lic["evaluation"] is True
    assert lic["assignee_kind"] == "host" and lic["assignee_name"] == "esx01"
    assert lic["entity_name"] == "a-vc" and lic["certificate_status"] is None
    assert body["items"][1]["days_left"] == -2
    assert [(c["vcenter_name"], c["status"]) for c in body["vcenters"]] == [("a-vc", "ok"), ("b-vc", "ok")]

    only = (await state_client.get(EXPIRATIONS, params={"vcenter_id": str(other)})).json()
    assert [item["entity_moid"] for item in only["items"]] == ["h-other"]
    assert [c["vcenter_name"] for c in only["vcenters"]] == ["b-vc"]

    licenses = (await state_client.get(EXPIRATIONS, params={"kind": "license"})).json()
    assert [item["element"] for item in licenses["items"]] == ["host-1"]
    assert licenses["total"] == 1 and licenses["counts"] == body["counts"]
    # state_counts も counts と同じく kind で絞る前（レビュー F）。total は絞った後の件数。
    assert licenses["state_counts"] == body["state_counts"]

    wide = (await state_client.get(EXPIRATIONS, params={"days": 400})).json()
    assert wide["warn_days"] == 400 and wide["total"] == 8

    state_settings.inventory_state_expiry_warn_days = 5
    narrow = (await state_client.get(EXPIRATIONS)).json()
    assert narrow["warn_days"] == 5 and narrow["total"] == 3


async def test_expirations_list_host_certificates_without_not_after_by_vcenter_status(
    state_client, state_session, fixed_now
):
    """notAfter が無く vCenter の status が expired・expiring のホストの証明書は、期限を不明として出す。

    取りこぼさないため（レビュー）。期限のある項目より前に並べ、days を狭めても出す。
    notAfter のある証明書の判定には status を使わない（残りが警告の日数より長ければ出さない）。
    """
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    state_session.add_all([
        cert_row(vc, "h-dated", days(5), name="esx-dated"),
        cert_row(vc, "h-x", None, status="expired", name="esx-x"),
        cert_row(vc, "h-y", None, status="expiring", name="esx-y"),
        cert_row(vc, "h-unknown", None, status="unknown", name="esx-unknown"),
        cert_row(vc, "h-good", None, status="good", name="esx-good"),
        cert_row(vc, "h-none", None, status=None, name="esx-none"),
        # vCenter が expiring と言っていても、残りが警告の日数より長ければ出さない。
        cert_row(vc, "h-long", days(200), status="expiring", name="esx-long"),
    ])
    await state_session.flush()
    body = (await state_client.get(EXPIRATIONS)).json()
    assert [(i["entity_moid"], i["state"], i["expires_at"], i["days_left"]) for i in body["items"]] == [
        ("h-x", "expired", None, None),
        ("h-y", "expiring", None, None),
        ("h-dated", "expiring", days(5), 5),
    ]
    assert body["state_counts"] == {"expired": 1, "expiring": 2}
    assert body["items"][0]["certificate_status"] == "expired"
    narrow = (await state_client.get(EXPIRATIONS, params={"days": 1})).json()
    assert [i["entity_moid"] for i in narrow["items"]] == ["h-x", "h-y"]


async def test_expirations_paging_across_unknown_expiry(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    for index in range(200):
        state_session.add(cert_row(vc, f"h-{index:03d}", None, status="expired", name="same"))
    state_session.add(cert_row(vc, "h-dated", days(1), name="dated"))
    await state_session.flush()
    first = (await state_client.get(EXPIRATIONS)).json()
    assert len(first["items"]) == 200 and first["next_cursor"]
    second = (await state_client.get(EXPIRATIONS, params={"cursor": first["next_cursor"]})).json()
    assert [i["entity_moid"] for i in second["items"]] == ["h-dated"] and second["next_cursor"] is None


async def test_expirations_paging_and_status(state_client, state_session, state_settings, fixed_now):
    vc = await add_center(state_session)
    empty = (await state_client.get(EXPIRATIONS)).json()
    assert empty["items"] == [] and empty["total"] == 0 and empty["next_cursor"] is None
    assert empty["vcenters"][0]["status"] == "not_recorded"
    await recorded(state_session, vc)
    for index in range(203):
        state_session.add(cert_row(vc, f"h-{index:03d}", days(1), name="same"))
    await state_session.flush()
    first = (await state_client.get(EXPIRATIONS)).json()
    assert first["total"] == 203 and len(first["items"]) == 200
    second = (await state_client.get(EXPIRATIONS, params={"cursor": first["next_cursor"]})).json()
    assert second["next_cursor"] is None
    moids = [item["entity_moid"] for item in first["items"] + second["items"]]
    assert moids == [f"h-{index:03d}" for index in range(203)]

    state_settings.inventory_state_expiry_enabled = False
    disabled = (await state_client.get(EXPIRATIONS)).json()
    assert disabled["expiry_enabled"] is False and disabled["total"] == 203
    state_settings.inventory_state_enabled = False
    assert (await state_client.get(EXPIRATIONS)).json()["vcenters"][0]["status"] == "disabled"


async def test_expirations_never_return_license_keys_from_persisted_rows(state_client, state_session, fixed_now):
    """保存の関数で書いた ServiceInstance の行を API が読めること（キーの文字列は入らない）。"""
    from pyVmomi import vim

    from vcenter_event_assistant.collectors.entity_state import normalize_license_assignments
    from vcenter_event_assistant.services.entity_state import (
        EntityStateObservation,
        ObservedEntity,
        persist_entity_states,
    )

    vc = await add_center(state_session)
    info = vim.LicenseManager.LicenseInfo(
        licenseKey="ZZZZZ-SECRET", editionKey="eval", name="Evaluation Mode", total=0, used=1,
        properties=[vim.KeyAnyValue(key="expirationDate", value=NOW + timedelta(days=3, hours=1))],
        labels=[vim.KeyValue(key="k", value="SECRET-LABEL")],
    )
    reading = normalize_license_assignments(
        [vim.LicenseAssignmentManager.LicenseAssignment(
            entityId="host-1", entityDisplayName="esx01", assignedLicense=info)],
        instance_uuid="vc", entity_types={"host-1": "HostSystem"},
    )
    observation = EntityStateObservation("vc", T1, T1 + timedelta(seconds=3), {
        "ServiceInstance": ObservedEntity("ServiceInstance", "states", {
            **{("vcenter.license", element): value for element, value in reading.values.items()},
            ("vcenter.licenses", ""): reading.summary,
        }, carry_over={"vcenter.certificate"}),
    })
    await persist_entity_states(state_session, vc, observation)
    await state_session.flush()
    response = await state_client.get(EXPIRATIONS)
    assert "SECRET" not in response.text
    (item,) = response.json()["items"]
    assert (item["kind"], item["element"], item["days_left"]) == ("license", "host-1", 3)
    rows = (await state_session.execute(text("SELECT * FROM inventory_entity_states"))).all()
    assert rows and "SECRET" not in repr(rows)


# --- ホストごとのマウントの状態（Issue #562 の PR E1） ---


async def pnic_recorded(session, vc, *, started=T2):
    """基本の状態は T2 に、物理 NIC のリンク（Issue #567 の PR C1b）は別に読めた vCenter。"""
    return await recorded(
        session, vc, instance_uuid="vc", state_pnic_instance_uuid="vc", state_pnic_first_success_at=T1,
        state_pnic_last_started_at=started, state_pnic_last_success_at=started + timedelta(seconds=5),
        state_pnic_last_failure_at=T0, state_pnic_last_error="PnicReadTimeout: x",
        state_pnic_last_warning="warn", state_pnic_last_warning_at=T1, state_pnic_object_count=4,
    )


async def test_host_pnic_is_returned_only_by_key_with_its_own_recording(
    state_client, state_session, state_settings, fixed_now
):
    vc = await add_center(state_session)
    state_settings.inventory_state_pnic_enabled = True
    link = {"link": "up", "speed_mb": 1000, "duplex": True}
    state_session.add_all([
        state_row(vc, "h1", "host.boot", {"boot_time": "x"}, entity_type="HostSystem"),
        state_row(vc, "h1", "host.pnic", link, verified=T2, entity_type="HostSystem", element="vmnic0"),
        state_row(vc, "h1", "host.pnic", link, verified=T1, entity_type="HostSystem", element="vmnic1"),
        change_row(vc, T1, T2, moid="h1", key="host.pnic", entity_type="HostSystem", element="vmnic0",
                   old_value='{"speed_mb":10000}', new_value='{"speed_mb":1000}'),
        change_row(vc, T1, T2, moid="h1", key="host.overall_status", entity_type="HostSystem",
                   old_value='{"status":"green"}', new_value='{"status":"red"}'),
    ])
    await state_session.flush()
    assert (await get_states(state_client, vc, "h1", key="host.pnic")).json()["status"] == "not_recorded"
    await pnic_recorded(state_session, vc)
    # key を省いた一覧と、発火時の材料（調査資料の ZIP にも入る）には出さない。
    assert [i["key"] for i in (await get_states(state_client, vc, "h1")).json()["items"]] == ["host.boot"]
    plain = (await get_changes(state_client, vc, "h1")).json()
    assert ([i["key"] for i in plain["items"]], plain["total"]) == (["host.overall_status"], 1)
    work = alert_evidence._Work(uuid4(), 1, T1, T2, T0, T2, alert_evidence.EvidenceSubject(vc, "h1", None))
    states = await alert_evidence._entity_states(state_session, state_settings, work, NOW)
    changes = await alert_evidence._state_changes(state_session, state_settings, work, NOW)
    assert "host.boot" in json.dumps(states) and "host.overall_status" in json.dumps(changes)
    assert "pnic" not in json.dumps([states, changes]) and "vmnic" not in json.dumps([states, changes])

    body = (await get_states(state_client, vc, "h1", key="host.pnic")).json()
    assert (body["status"], body["first_success_at"], body["last_started_at"], body["last_error"]) == (
        "ok", iso(T1), iso(T2), "PnicReadTimeout: x")
    assert [(i["key_label"], i["element"], i["value"], i["carried_over"]) for i in body["items"]] == [
        ("物理 NIC のリンク", "vmnic0", link, False), ("物理 NIC のリンク", "vmnic1", link, True)]
    body = (await get_changes(state_client, vc, "h1", key="host.pnic")).json()
    assert [(i["element"], i["old_value"], i["new_value"]) for i in body["items"]] == [
        ("vmnic0", {"speed_mb": 10000}, {"speed_mb": 1000})]
    assert body["recorded_since"] == iso(T1)


async def test_host_pnic_is_disabled_by_its_own_and_every_parent_setting(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    state = await pnic_recorded(state_session, vc)
    # 既定で無効。基本の状態は記録中のまま。
    assert (await get_states(state_client, vc, "h1", key="host.pnic")).json()["status"] == "disabled"
    assert (await get_states(state_client, vc, "h1")).json()["status"] == "ok"
    body = (await state_client.get(STATUS)).json()
    assert body["pnic_enabled"] is False
    assert {key: found for key, found in body["vcenters"][0].items() if key.startswith("state_pnic_")} == {
        "state_pnic_first_success_at": iso(T1), "state_pnic_last_started_at": iso(T2),
        "state_pnic_last_success_at": iso(T2 + timedelta(seconds=5)), "state_pnic_last_failure_at": iso(T0),
        "state_pnic_last_error": "PnicReadTimeout: x", "state_pnic_last_warning": "warn",
        "state_pnic_last_warning_at": iso(T1), "state_pnic_object_count": 4,
    }
    # vCenter を作り直したら、読めた回が来るまで、前の vCenter の成功の記録を出さない（失敗は残す）。
    state.instance_uuid = "vc-2"
    await state_session.flush()
    replaced = (await state_client.get(STATUS)).json()["vcenters"][0]
    assert {key for key in replaced if key.startswith("state_pnic_") and replaced[key] is not None} == {
        "state_pnic_last_failure_at", "state_pnic_last_error"}
    state_settings.inventory_state_pnic_enabled = True
    assert (await state_client.get(STATUS)).json()["pnic_enabled"] is True
    for flag in ("scheduler_enabled", "inventory_sync_enabled", "inventory_state_enabled"):
        setattr(state_settings, flag, False)
        assert (await state_client.get(STATUS)).json()["pnic_enabled"] is False, flag
        assert (await get_states(state_client, vc, "h1", key="host.pnic")).json()["status"] == "disabled", flag
        setattr(state_settings, flag, True)


async def mount_recorded(session, vc, *, first=T0, started=T2, success=None, **columns):
    from vcenter_event_assistant.db.models import InventoryStorageSyncState

    state = InventoryStorageSyncState(
        vcenter_id=vc,
        mount_instance_uuid="vc",
        mount_first_success_at=first,
        mount_last_started_at=started,
        mount_last_success_at=success or started + timedelta(seconds=5),
        **columns,
    )
    session.add(state)
    await session.flush()
    return state


def mount_row(vc, moid, datastore, *, accessible=True, mounted=True, verified=T2, name="esx-1",
              datastore_type="NFS"):
    return state_row(
        vc, moid, "storage.mount", {
            "datastore_type": datastore_type, "mounted": mounted, "accessible": accessible,
            "inaccessible_reason": None if accessible is not False else "AllPathsDown_Start",
            "access_mode": "readWrite", "mount_failed_reason": None, "vmknic_active": False,
        }, verified=verified, entity_type="HostSystem", name=name, element=datastore,
    )


async def test_storage_mount_is_read_by_key_with_its_own_recording(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    # VM とホストのジョブの記録と、マウントのジョブの記録は別の時刻を持つ。
    await recorded(state_session, vc, started=T1)
    await mount_recorded(state_session, vc, started=T2, mount_last_warning="mount warning", mount_last_warning_at=T2)
    state_session.add_all([
        state_row(vc, "h1", "host.connection", {"connection_state": "connected"}, verified=T1, entity_type="HostSystem"),
        mount_row(vc, "h1", "datastore-1", verified=T2),
        mount_row(vc, "h1", "datastore-2", verified=T1),
    ])
    await state_session.flush()

    # key を渡さないときは、マウントの要素を返さない（要素を持つキー）。
    plain = (await get_states(state_client, vc, "h1")).json()
    assert [item["key"] for item in plain["items"]] == ["host.connection"]
    assert plain["items"][0]["carried_over"] is False

    body = (await get_states(state_client, vc, "h1", key="storage.mount")).json()
    assert body["status"] == "ok"
    assert body["last_started_at"] == iso(T2)
    assert body["last_warning"] == "mount warning"
    assert [(i["key"], i["key_label"], i["element"], i["carried_over"]) for i in body["items"]] == [
        ("storage.mount", "データストアのマウント", "datastore-1", False),
        ("storage.mount", "データストアのマウント", "datastore-2", True),
    ]
    assert body["items"][0]["value"]["datastore_type"] == "NFS"

    state_settings.storage_mount_enabled = False
    assert (await get_states(state_client, vc, "h1", key="storage.mount")).json()["status"] == "disabled"
    # VM とホストのジョブの記録は、マウントの設定に左右されない。
    assert (await get_states(state_client, vc, "h1")).json()["status"] == "ok"
    state_settings.storage_mount_enabled = True


async def test_storage_mount_not_recorded_and_target_name(state_client, state_session):
    vc = await add_center(state_session)
    state_session.add(mount_row(vc, "h1", "datastore-1"))
    await state_session.flush()
    body = (await get_states(state_client, vc, "h1", key="storage.mount")).json()
    assert body["status"] == "not_recorded"
    # 関係の記録が無いホストも、マウントの行に写した名前を使う。
    assert body["target"] == {"moid": "h1", "entity_type": "HostSystem", "name": "esx-1"}


async def test_storage_mount_changes_are_listed_only_by_key(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    await mount_recorded(state_session, vc)
    state_session.add_all([
        change_row(vc, T1, T2, moid="h1", key="storage.mount", entity_type="HostSystem", element="datastore-1",
                   old_value='{"accessible":true}', new_value='{"accessible":false}'),
        change_row(vc, T1, T2, moid="h1", key="host.overall_status", entity_type="HostSystem",
                   old_value='{"status":"green"}', new_value='{"status":"red"}'),
    ])
    await state_session.flush()
    every = (await get_changes(state_client, vc, "h1")).json()["items"]
    assert {item["key"] for item in every} == {"host.overall_status"}
    body = (await get_changes(state_client, vc, "h1", key="storage.mount")).json()
    assert [(i["key"], i["element"], i["new_value"]) for i in body["items"]] == [
        ("storage.mount", "datastore-1", {"accessible": False}),
    ]
    assert body["first_success_at"] == iso(T0)


async def test_inventory_status_returns_mount_columns(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    await mount_recorded(
        state_session, vc, success=T2 + timedelta(seconds=5),
        mount_last_failure_at=T1, mount_last_error="InventoryReadTimeout: x",
        mount_last_warning="warn", mount_last_warning_at=T2, mount_object_count=7,
    )
    body = (await state_client.get(STATUS)).json()
    assert body["mount_enabled"] is True
    assert body["mount_interval_seconds"] == state_settings.storage_mount_interval_seconds
    item = body["vcenters"][0]
    assert {key: item[key] for key in item if key.startswith("mount_")} == {
        "mount_first_success_at": iso(T0),
        "mount_last_started_at": iso(T2),
        "mount_last_success_at": iso(T2 + timedelta(seconds=5)),
        "mount_last_failure_at": iso(T1),
        "mount_last_error": "InventoryReadTimeout: x",
        "mount_last_warning": "warn",
        "mount_last_warning_at": iso(T2),
        "mount_object_count": 7,
    }
    for flag in ("scheduler_enabled", "inventory_sync_enabled", "storage_mount_enabled"):
        setattr(state_settings, flag, False)
        assert (await state_client.get(STATUS)).json()["mount_enabled"] is False, flag
        setattr(state_settings, flag, True)


# --- 届かないマウントの要注意のホストと、マウントの照会（Issue #562 の PR F1a） ---


async def test_attention_hosts_mount_inaccessible(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    other = await add_center(state_session, "other")
    # VM とホストのジョブ（T1 に読み始め）と、マウントのジョブ（T2 に読み始め）は別の時刻を持つ。
    await recorded(state_session, vc, started=T1)
    await mount_recorded(state_session, vc, started=T2)
    state_session.add_all([
        # 時刻の差と、届かないマウント 2 つ。
        *host_time_rows(vc, "h-both", name="a-both", skew=40.0, exceeds=True, verified=T1),
        mount_row(vc, "h-both", "datastore-1", accessible=False, name="a-both"),
        mount_row(vc, "h-both", "datastore-2", accessible=False, name="a-both"),
        mount_row(vc, "h-both", "datastore-3", name="a-both"),
        # マウントの行しか無いホストも、マウントの行の名前で出す（名前が行ごとに違えば、行の並びに依らず小さいほう）。
        mount_row(vc, "h-mount", "datastore-0", accessible=False, name="z-mount"),
        mount_row(vc, "h-mount", "datastore-1", accessible=False, name="b-mount"),
        # マウントの記録の読み始めより前に確かめた値（持ち越し）。VM とホストのジョブの時刻では持ち越しでない。
        mount_row(vc, "h-carried", "datastore-1", accessible=False, name="c-carried", verified=T1),
        # マウントしていない・到達が分からない・届くものは、要注意にしない。
        mount_row(vc, "h-unmounted", "datastore-1", accessible=False, mounted=False, name="d-unmounted"),
        mount_row(vc, "h-unknown", "datastore-1", accessible=None, name="e-unknown"),
        mount_row(vc, "h-mounted-unknown", "datastore-1", accessible=False, mounted=None, name="f-unknown"),
        mount_row(vc, "h-ok", "datastore-1", name="g-ok"),
        # 値に mounted・accessible のキーが無い行は数えない（JSON の値で絞っても欠けたキーは偽にも真にもならない）。
        state_row(vc, "h-nokeys", "storage.mount", {"datastore_type": "NFS"}, verified=T2,
                  entity_type="HostSystem", name="i-nokeys", element="datastore-1"),
        # VMFS のマウントも同じ条件で数える。
        mount_row(vc, "h-vmfs", "datastore-9", accessible=False, name="h-vmfs", datastore_type="VMFS"),
    ])
    state_session.add(mount_row(other, "h-other", "datastore-1", accessible=False))
    await state_session.flush()

    body = (await get_host_attention(state_client, vc)).json()
    reasons = {item["entity_moid"]: item["reasons"] for item in body["items"]}
    assert reasons == {
        "h-both": ["time_skew", "mount_inaccessible"],
        "h-mount": ["mount_inaccessible"],
        "h-carried": ["mount_inaccessible"],
        "h-vmfs": ["mount_inaccessible"],
    }
    assert [item["entity_name"] for item in body["items"]] == ["a-both", "b-mount", "c-carried", "h-vmfs"]
    assert body["counts"] == {"time_skew": 1, "ntp_no_servers": 0, "ntp_not_running": 0, "mount_inaccessible": 4}
    items = {item["entity_moid"]: item for item in body["items"]}
    assert items["h-both"]["inaccessible_mount_count"] == 2
    assert items["h-both"]["carried_over"] is False
    assert items["h-both"]["skew_seconds"] == 40.0
    mount_only = items["h-mount"]
    assert mount_only["inaccessible_mount_count"] == 2 and mount_only["carried_over"] is False
    assert mount_only["skew_seconds"] is None and mount_only["ntp_servers"] is None
    assert mount_only["verified_at"] == iso(T2)
    # 持ち越しは、マウントの記録の読み始め（mount_last_started_at）で判定する。
    assert items["h-carried"]["carried_over"] is True
    # 理由と項目に、データストアの名前も moid も入れない（件数だけ）。
    assert "datastore" not in json.dumps(body)

    only = (await get_host_attention(state_client, vc, reason="mount_inaccessible")).json()
    assert [item["entity_moid"] for item in only["items"]] == ["h-both", "h-mount", "h-carried", "h-vmfs"]

    # マウントの記録を止めているときは、古い値で要注意にしない。
    state_settings.storage_mount_enabled = False
    body = (await get_host_attention(state_client, vc)).json()
    assert {item["entity_moid"]: item["reasons"] for item in body["items"]} == {"h-both": ["time_skew"]}
    assert body["counts"]["mount_inaccessible"] == 0
    state_settings.storage_mount_enabled = True

    # 接続を無効にした vCenter でも、止まった古い値で要注意にしない（マウントの記録の状態が disabled）。
    center = await state_session.get(VCenter, vc)
    center.is_enabled = False
    await state_session.flush()
    body = (await get_host_attention(state_client, vc)).json()
    assert {item["entity_moid"]: item["reasons"] for item in body["items"]} == {"h-both": ["time_skew"]}
    assert body["counts"]["mount_inaccessible"] == 0


async def test_attention_hosts_mount_only_hosts_page_with_cursor(state_client, state_session, monkeypatch):
    """マウントの行しか無いホストも、状態の行のホストと同じ並びでカーソルをまたぐ（重複も欠けも無い）。"""
    from vcenter_event_assistant.services import entity_state_views

    monkeypatch.setattr(entity_state_views, "PAGE_SIZE", 2)
    vc = await add_center(state_session)
    await recorded(state_session, vc, started=T1)
    await mount_recorded(state_session, vc, started=T2)
    state_session.add_all([
        *host_time_rows(vc, "h-a", name="a", skew=40.0, exceeds=True, verified=T1),
        mount_row(vc, "h-b", "datastore-1", accessible=False, name="b"),
        *host_time_rows(vc, "h-c", name="c", skew=40.0, exceeds=True, verified=T1),
        mount_row(vc, "h-d", "datastore-1", accessible=False, name="d"),
        *host_time_rows(vc, "h-e", name="e", skew=40.0, exceeds=True, verified=T1),
    ])
    await state_session.flush()

    seen: list[str] = []
    cursor = None
    while True:
        params = {"cursor": cursor} if cursor else {}
        body = (await get_host_attention(state_client, vc, **params)).json()
        assert body["total"] == 5
        seen += [item["entity_moid"] for item in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == ["h-a", "h-b", "h-c", "h-d", "h-e"]

    skew = (await get_host_attention(state_client, vc, reason="time_skew")).json()
    assert skew["total"] == 3
    assert [item["entity_moid"] for item in skew["items"]] == ["h-a", "h-c"]


async def test_attention_hosts_response_is_unchanged_from_before_c1a(state_client, state_session, state_settings):
    """応答の本文が、判定を 3 つの値に分ける前（Issue #576 の PR C1a の前）の出力と 1 文字も違わない。

    ``tests/fixtures/attention_hosts_before_c1a.txt`` は、変更の前のコードの出力（1 行目が項目のほか、続く行が
    1 項目ずつ）。vCenter の ID と時刻だけを記号に置き換える。
    """
    vc = await add_center(state_session)
    sync = await recorded(state_session, vc, started=T2)
    summarized = {"protocol": "ntp", "servers": None, "server_count": 16, "running": False,
                  "policy": "on", "ptp_running": False}
    state_session.add_all([
        *host_time_rows(vc, "h01"),
        *host_time_rows(vc, "h02", skew=-45.5, exceeds=True),
        *host_time_rows(vc, "h03", skew=50.0, exceeds=True, servers=(), verified=T1),
        *host_time_rows(vc, "h04", exceeds=None, running=False),
        *host_time_rows(vc, "h05", servers=None, running=False),
        *host_time_rows(vc, "h06", servers=(), running=None),
        *host_time_rows(vc, "h07", running=None),
        *host_time_rows(vc, "h08", skew=40.0, exceeds=True, servers=(), running=False, protocol="ptp"),
        *host_time_rows(vc, "h09", servers=(), running=False, protocol=None, ptp_running=True),
        *host_time_rows(vc, "h10", time=False, servers=(), protocol=None),
        *host_time_rows(vc, "h11", ntp=False, skew=31.0, exceeds=True),
        state_row(vc, "h12", "host.ntp", summarized, entity_type="HostSystem"),
        state_row(vc, "h13", "host.time", {}, entity_type="HostSystem"),
        state_row(vc, "h13", "host.ntp", {}, entity_type="HostSystem"),
        mount_row(vc, "h01", "datastore-1", accessible=False, name="h01"),
        mount_row(vc, "h01", "datastore-2", accessible=None, name="h01"),
        mount_row(vc, "h02", "datastore-1", name="h02"),
        mount_row(vc, "h14", "datastore-1", accessible=False, name="h14", verified=T1),
        mount_row(vc, "h15", "datastore-1", accessible=None, name="h15"),
        mount_row(vc, "h16", "datastore-1", accessible=False, mounted=False, name="h16"),
    ])
    await state_session.flush()

    lines: list[str] = []

    async def capture(title, **params):
        response = await get_host_attention(state_client, vc, **params)
        assert response.status_code == 200
        text_body = response.text.replace(str(vc), "<vc>")
        for name, at in (("T0", T0), ("T1", T1), ("T2", T2), ("T2+5", T2 + timedelta(seconds=5))):
            text_body = text_body.replace(iso(at), f"<{name}>")
        lines.append(f"# {title}")
        lines.extend(text_body.replace('{"vcenter_id"', '\n{"vcenter_id"').splitlines())

    # マウントのジョブがまだ成功していないのに、マウントの行がある。
    await capture("mount not recorded")
    await mount_recorded(state_session, vc, started=T2)
    await capture("all")
    for reason in ("time_skew", "ntp_no_servers", "ntp_not_running", "mount_inaccessible"):
        await capture(reason, reason=reason)
    state_settings.storage_mount_enabled = False
    await capture("mount disabled")
    # 状態の記録を止めても、時刻と NTP の理由は古い値から出る（マウントだけ出ない）。
    state_settings.inventory_state_enabled = False
    await capture("state disabled")
    state_settings.inventory_state_enabled = state_settings.storage_mount_enabled = True
    sync.state_first_success_at = None
    await state_session.flush()
    await capture("state not recorded")

    assert "\n".join(lines) + "\n" == ATTENTION_HOSTS_BEFORE_C1A.read_text(encoding="utf-8")


async def test_attention_hosts_mounts_agree_with_the_judgement(state_client, state_session, state_settings):
    """一覧は届かない行を SQL の JSON の式で絞る。Python の判定（judge_mount_row）と、全部の値で同じになる。"""
    from vcenter_event_assistant.services.entity_state_judgement import (
        StateJudgement,
        judge_mount_inaccessible,
        judge_mount_row,
    )

    vc = await add_center(state_session)
    values = {}
    for m_index, mounted in enumerate((True, False, None, "missing")):
        for a_index, accessible in enumerate((True, False, None, "missing")):
            fields = {"mounted": mounted, "accessible": accessible}
            values[f"h-{m_index}{a_index}"] = {k: v for k, v in fields.items() if v != "missing"}
    state_session.add_all([
        state_row(vc, moid, "storage.mount", value, entity_type="HostSystem", element="datastore-1")
        for moid, value in values.items()
    ])
    await state_session.flush()

    async def agrees(recording):
        body = (await get_host_attention(state_client, vc)).json()
        listed = {item["entity_moid"] for item in body["items"]}
        rows = {moid: judge_mount_row(value) for moid, value in values.items()}
        assert listed == {
            moid for moid, row in rows.items()
            if judge_mount_inaccessible(
                recording,
                vcenter_rows=len(rows),
                inaccessible=int(row is StateJudgement.MET),
                unknown=int(row is StateJudgement.UNKNOWN),
            ) is StateJudgement.MET
        }
        return listed

    assert await agrees("not_recorded") == {"h-01"}
    await mount_recorded(state_session, vc)
    assert await agrees("ok") == {"h-01"}
    state_settings.storage_mount_enabled = False
    assert await agrees("disabled") == set()


MOUNTS = "/api/inventory/storage/mounts"


async def get_mounts(client, vc, **params):
    return await client.get(MOUNTS, params={"vcenter_id": str(vc), **params})


async def mounts_center(session):
    """ホスト 2 台・データストア 2 つのマウントと、その変化。データストアの名前は関係の記録から引く。"""
    vc = await add_center(session)
    await persist_inventory(
        session, vc,
        InventoryObservation("vc", {
            "h1": InventoryObjectData("HostSystem", "esx-1"),
            "h2": InventoryObjectData("HostSystem", "esx-2"),
            "datastore-1": InventoryObjectData("Datastore", "nfs-a"),
            "datastore-2": InventoryObjectData("Datastore", "vmfs-b"),
        }, set(), set()),
        observed_at=T0, started_at=T0,
    )
    await mount_recorded(session, vc, started=T2)
    session.add_all([
        mount_row(vc, "h1", "datastore-1", accessible=False, name="esx-1"),
        mount_row(vc, "h1", "datastore-2", name="esx-1", datastore_type="VMFS"),
        mount_row(vc, "h2", "datastore-1", name="esx-2", verified=T1),
        # 関係の記録に無いデータストアは moid を名前にする。
        mount_row(vc, "h2", "datastore-9", name="esx-2"),
        # マウントでないキーは混ぜない。
        state_row(vc, "h1", "host.connection", {"connection_state": "connected"}, entity_type="HostSystem"),
    ])
    mount_change = {"moid": "h1", "key": "storage.mount", "entity_type": "HostSystem", "entity_name": "esx-1"}
    session.add_all([
        change_row(vc, T0, T1, element="datastore-1", **mount_change,
                   old_value='{"mounted":true,"accessible":true}', new_value='{"mounted":true,"accessible":false}'),
        change_row(vc, T1, T2, element="datastore-2", **mount_change,
                   old_value=None, new_value='{"mounted":true,"accessible":true}'),
        change_row(vc, T1, T2, moid="h2", key="storage.mount", entity_type="HostSystem", entity_name="esx-2",
                   element="datastore-1", kind="removed",
                   old_value='{"mounted":true,"accessible":true}', new_value=None),
        change_row(vc, T1, T2, moid="h1", key="host.overall_status", entity_type="HostSystem", entity_name="esx-1"),
    ])
    await session.flush()
    return vc


async def test_storage_mounts_same_time_changes_are_newest_id_first(state_client, state_session):
    """同じ観測の時刻の変化は、id の降順（後に書いた行が先）に並ぶ。"""
    vc = await mounts_center(state_session)
    mount_change = {"moid": "h1", "key": "storage.mount", "entity_type": "HostSystem", "entity_name": "esx-1"}
    first = change_row(vc, T2, NOW, element="datastore-1", **mount_change,
                       old_value='{"mounted":true,"accessible":false}', new_value='{"mounted":true,"accessible":true}')
    state_session.add(first)
    await state_session.flush()
    second = change_row(vc, T2, NOW, element="datastore-2", **mount_change,
                        old_value='{"mounted":true,"accessible":true}', new_value='{"mounted":false,"accessible":true}')
    state_session.add(second)
    await state_session.flush()
    body = (await get_mounts(state_client, vc, host_moid="h1")).json()
    assert second.id > first.id
    assert [c["id"] for c in body["changes"][:2]] == [second.id, first.id]


async def test_storage_mounts_requires_viewer(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
    query = {"vcenter_id": str(vc), "host_moid": "h1"}
    assert (await viewer_client.get(MOUNTS, params=query)).status_code == 200
    assert (await anon_client.get(MOUNTS, params=query)).status_code == 401


async def test_storage_mounts_validates_query(state_client, state_session):
    vc = await add_center(state_session)
    assert (await get_mounts(state_client, uuid4(), host_moid="h1")).status_code == 404
    # ホストかデータストアのどちらか 1 つを渡す。
    assert (await get_mounts(state_client, vc)).status_code == 422
    assert (await get_mounts(state_client, vc, host_moid="h1", datastore_moid="datastore-1")).status_code == 422
    for bad in ("h\x00", "h\x1f", "h\x7f", "", "x" * 257):
        assert (await get_mounts(state_client, vc, host_moid=bad)).status_code == 422, repr(bad)
        assert (await get_mounts(state_client, vc, datastore_moid=bad)).status_code == 422, repr(bad)
    assert (await get_mounts(state_client, vc, host_moid="h1", **{"from": iso(T0)})).status_code == 422
    assert (await get_mounts(state_client, vc, host_moid="h1", **{"from": iso(T2), "to": iso(T0)})).status_code == 422


async def test_storage_mounts_by_datastore(state_client, state_session, fixed_now):
    vc = await mounts_center(state_session)
    body = (await get_mounts(
        state_client, vc, datastore_moid="datastore-1", **{"from": iso(T0), "to": iso(NOW)},
    )).json()
    assert body["status"] == "ok" and body["last_started_at"] == iso(T2)
    assert body["target"] == {"moid": "datastore-1", "entity_type": "Datastore", "name": "nfs-a"}
    assert body["recorded_since"] == iso(T0)
    # どのホストがマウントしているか（ホストの名前の順）。持ち越しはマウントの記録の時刻で判定する。
    assert [
        (m["host_moid"], m["host_name"], m["datastore_moid"], m["datastore_name"], m["mounted"], m["accessible"],
         m["inaccessible_reason"], m["datastore_type"], m["carried_over"])
        for m in body["mounts"]
    ] == [
        ("h1", "esx-1", "datastore-1", "nfs-a", True, False, "AllPathsDown_Start", "NFS", False),
        ("h2", "esx-2", "datastore-1", "nfs-a", True, True, None, "NFS", True),
    ]
    assert body["mounts_total"] == 2
    # 期間中の変化（新しい順）。ホストの名前は変化の行に写した名前。
    assert [
        (c["host_moid"], c["host_name"], c["datastore_name"], c["kind"], c["old_value"], c["new_value"])
        for c in body["changes"]
    ] == [
        ("h2", "esx-2", "nfs-a", "removed", {"mounted": True, "accessible": True}, None),
        ("h1", "esx-1", "nfs-a", "change", {"mounted": True, "accessible": True},
         {"mounted": True, "accessible": False}),
    ]
    assert body["changes_total"] == 2
    assert body["changes"][0]["observed_at"] == iso(T2) and body["changes"][0]["changed_after"] == iso(T1)


async def test_storage_mounts_by_host(state_client, state_session, fixed_now):
    vc = await mounts_center(state_session)
    body = (await get_mounts(state_client, vc, host_moid="h1", **{"from": iso(T0), "to": iso(NOW)})).json()
    assert body["target"] == {"moid": "h1", "entity_type": "HostSystem", "name": "esx-1"}
    # データストアの名前の順。
    assert [(m["datastore_moid"], m["datastore_name"], m["accessible"]) for m in body["mounts"]] == [
        ("datastore-1", "nfs-a", False), ("datastore-2", "vmfs-b", True),
    ]
    assert [(c["datastore_moid"], c["datastore_name"], c["kind"]) for c in body["changes"]] == [
        ("datastore-2", "vmfs-b", "change"), ("datastore-1", "nfs-a", "change"),
    ]
    other = (await get_mounts(state_client, vc, host_moid="h2")).json()
    # 関係の記録に無いデータストアは moid を名前にし、名前の順に並べる。
    assert [(m["datastore_moid"], m["datastore_name"]) for m in other["mounts"]] == [
        ("datastore-9", "datastore-9"), ("datastore-1", "nfs-a"),
    ]
    # 期間を渡さないときは、保持期間の内の変化を返す。
    assert [c["kind"] for c in other["changes"]] == ["removed"]
    # 期間の外の変化は返さない（幅が重なるものだけ）。
    late = (await get_mounts(
        state_client, vc, host_moid="h1", **{"from": iso(T2), "to": iso(NOW)},
    )).json()
    assert late["changes"] == [] and late["changes_total"] == 0
    early = (await get_mounts(
        state_client, vc, host_moid="h1", **{"from": iso(T0), "to": iso(T1)},
    )).json()
    assert [c["datastore_moid"] for c in early["changes"]] == ["datastore-1"]


async def test_storage_mounts_status(state_client, state_session, state_settings, fixed_now):
    vc = await add_center(state_session)
    empty = (await get_mounts(state_client, vc, datastore_moid="datastore-1")).json()
    assert empty["status"] == "not_recorded" and empty["recorded_since"] is None
    assert empty["mounts"] == [] and empty["changes"] == []
    assert empty["mounts_total"] == 0 and empty["changes_total"] == 0
    # 記録の無いデータストアは、moid を名前にする。
    assert empty["target"] == {"moid": "datastore-1", "entity_type": None, "name": "datastore-1"}
    state_settings.storage_mount_enabled = False
    assert (await get_mounts(state_client, vc, datastore_moid="datastore-1")).json()["status"] == "disabled"
    state_settings.storage_mount_enabled = True


async def test_storage_mounts_limit_and_total(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    await mount_recorded(state_session, vc)
    for index in range(203):
        state_session.add(mount_row(vc, f"h{index:03d}", "datastore-1", name=f"esx-{index:03d}"))
        state_session.add(change_row(
            vc, T1, T1 + timedelta(seconds=index + 1), moid=f"h{index:03d}", key="storage.mount",
            entity_type="HostSystem", entity_name=f"esx-{index:03d}", element="datastore-1",
            old_value='{"accessible":true}', new_value='{"accessible":false}',
        ))
    await state_session.flush()
    body = (await get_mounts(state_client, vc, datastore_moid="datastore-1")).json()
    assert body["mounts_total"] == 203 and len(body["mounts"]) == 200
    assert body["mounts"][0]["host_name"] == "esx-000"
    assert body["changes_total"] == 203 and len(body["changes"]) == 200
    assert body["changes"][0]["host_moid"] == "h202"


async def test_storage_mounts_query_count_does_not_grow(state_client, state_session, fixed_now):
    from sqlalchemy import event

    vc = await mounts_center(state_session)
    statements: list[str] = []
    engine = state_session.bind.sync_engine

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        await get_mounts(state_client, vc, datastore_moid="datastore-1")
        few = len(statements)
        statements.clear()
        await get_mounts(state_client, vc, host_moid="h1")
        few_host = len(statements)
        for index in range(30):
            state_session.add(mount_row(vc, f"hx{index}", "datastore-1", name=f"x{index}"))
            state_session.add(mount_row(vc, "h1", f"datastore-x{index}"))
        await state_session.flush()
        statements.clear()
        await get_mounts(state_client, vc, datastore_moid="datastore-1")
        assert len(statements) == few
        statements.clear()
        await get_mounts(state_client, vc, host_moid="h1")
        assert len(statements) == few_host
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_storage_mount_queries_use_element_indexes(state_client, state_session, fixed_now):
    """データストアで引く問い合わせ（今の状態と変化）が、要素の索引を使う（SQLite）。

    届かないマウントの問い合わせ（JSON の値で絞る）は、どの索引でもマウントの行をすべて見るので、計画は固定しない。
    """
    from sqlalchemy import event

    if state_session.bind.dialect.name != "sqlite":
        pytest.skip("EXPLAIN QUERY PLAN は SQLite だけで確かめる")
    vc = await mounts_center(state_session)
    captured: list[tuple[str, object]] = []
    engine = state_session.bind.sync_engine

    def record(_conn, _cursor, statement, parameters, *_args):
        if "storage.mount" in str(parameters) or "element" in statement:
            captured.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", record)
    try:
        await get_mounts(state_client, vc, datastore_moid="datastore-1", **{"from": iso(T0), "to": iso(NOW)})
    finally:
        event.remove(engine, "before_cursor_execute", record)
    connection = await state_session.connection()
    plans: dict[str, list[str]] = {}
    for statement, parameters in captured:
        if "FROM inventory_entity_state" not in statement:
            continue
        if "datastore-1" not in str(parameters):
            continue
        raw = await connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)
        plans[statement] = [row[-1] for row in raw.fetchall()]
    used = " ".join(" ".join(plan) for plan in plans.values())
    assert "ix_inventory_entity_states_key_element" in used, plans
    assert "ix_inventory_entity_state_changes_key_element" in used, plans


# --- NFS の接続先（Issue #562 の PR C） ---


async def mapping_recorded(session, vc, *, first=T0, started=T2, success=None, **columns):
    from vcenter_event_assistant.db.models import InventoryStorageSyncState

    state = InventoryStorageSyncState(
        vcenter_id=vc,
        mapping_instance_uuid="vc",
        mapping_first_success_at=first,
        mapping_last_started_at=started,
        mapping_last_success_at=success or started + timedelta(seconds=5),
        **columns,
    )
    session.add(state)
    await session.flush()
    return state


def nfs_row(vc, moid, *, verified=T2):
    return state_row(
        vc, moid, "storage.nfs", {
            "type": "NFS", "security_type": None, "protocol_endpoint": False,
            "remote_host": "nas.example", "remote_path": "/export/a",
            "remote_host_names": None, "remote_host_names_count": 0, "server_key": "nas.example",
        }, verified=verified, entity_type="Datastore", name="nfs-1",
    )


async def test_storage_nfs_is_read_by_key_with_the_mapping_recording(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    await recorded(state_session, vc, started=T1)
    await mapping_recorded(
        state_session, vc, started=T2, mapping_last_warning="mapping warning", mapping_last_warning_at=T2
    )
    state_session.add(nfs_row(vc, "datastore-9"))
    await state_session.flush()

    # key を渡さないときは返さない（ストレージのキーは key で指定したときだけ）。
    assert (await get_states(state_client, vc, "datastore-9")).json()["items"] == []
    body = (await get_states(state_client, vc, "datastore-9", key="storage.nfs")).json()
    assert body["status"] == "ok"
    assert body["last_started_at"] == iso(T2)
    assert body["last_warning"] == "mapping warning"
    assert [(i["key"], i["key_label"], i["carried_over"]) for i in body["items"]] == [
        ("storage.nfs", "NFS の接続先", False),
    ]
    # 接続先はそのまま返す（viewer 以上、計画書 8.3 の N3）。
    assert body["items"][0]["value"]["remote_host"] == "nas.example"
    assert body["target"] == {"moid": "datastore-9", "entity_type": "Datastore", "name": "nfs-1"}

    state_settings.storage_mapping_enabled = False
    disabled = (await get_states(state_client, vc, "datastore-9", key="storage.nfs")).json()
    assert disabled["status"] == "disabled"
    state_settings.storage_mapping_enabled = True


async def test_storage_nfs_changes_are_listed_only_by_key(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    await mapping_recorded(state_session, vc)
    state_session.add(
        change_row(vc, T1, T2, moid="datastore-9", key="storage.nfs", entity_type="Datastore",
                   old_value='{"remote_host":"a"}', new_value='{"remote_host":"b"}'),
    )
    await state_session.flush()
    assert (await get_changes(state_client, vc, "datastore-9")).json()["items"] == []
    body = (await get_changes(state_client, vc, "datastore-9", key="storage.nfs")).json()
    assert [(i["key"], i["new_value"]) for i in body["items"]] == [("storage.nfs", {"remote_host": "b"})]
    assert body["first_success_at"] == iso(T0)


async def test_storage_nfs_requires_viewer(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
    for path in (STATES, CHANGES):
        query = {"vcenter_id": str(vc), "entity_moid": "datastore-9", "key": "storage.nfs"}
        assert (await viewer_client.get(path, params=query)).status_code == 200, path
        assert (await anon_client.get(path, params=query)).status_code == 401, path


async def test_inventory_status_returns_mapping_columns(state_client, state_session, state_settings):
    vc = await add_center(state_session)
    await mapping_recorded(
        state_session, vc, success=T2 + timedelta(seconds=5),
        mapping_last_failure_at=T1, mapping_last_error="InventoryReadTimeout: x",
        mapping_last_warning="warn", mapping_last_warning_at=T2, mapping_object_count=4,
    )
    body = (await state_client.get(STATUS)).json()
    assert body["mapping_enabled"] is True
    assert body["mapping_interval_seconds"] == state_settings.storage_mapping_interval_seconds
    item = body["vcenters"][0]
    assert {key: item[key] for key in item if key.startswith("mapping_")} == {
        "mapping_first_success_at": iso(T0),
        "mapping_last_started_at": iso(T2),
        "mapping_last_success_at": iso(T2 + timedelta(seconds=5)),
        "mapping_last_failure_at": iso(T1),
        "mapping_last_error": "InventoryReadTimeout: x",
        "mapping_last_warning": "warn",
        "mapping_last_warning_at": iso(T2),
        "mapping_object_count": 4,
    }
    for flag in ("scheduler_enabled", "inventory_sync_enabled", "storage_mapping_enabled"):
        setattr(state_settings, flag, False)
        assert (await state_client.get(STATUS)).json()["mapping_enabled"] is False, flag
        setattr(state_settings, flag, True)


async def test_inventory_status_returns_paths_columns(state_client, state_session, state_settings):
    # LUN とパスのジョブ（Issue #562 の PR E2a）。ホストごとの full の時刻（paths_full_read_at）と
    # instance UUID は返さない。
    from vcenter_event_assistant.db.models import InventoryStorageSyncState

    vc = await add_center(state_session)
    state_session.add(InventoryStorageSyncState(
        vcenter_id=vc, paths_instance_uuid="hidden", paths_first_success_at=T0,
        paths_last_started_at=T2, paths_last_success_at=T2 + timedelta(seconds=5),
        paths_last_failure_at=T1, paths_last_error="InventoryReadTimeout: x",
        paths_last_warning="warn", paths_last_warning_at=T2, paths_object_count=12,
        paths_full_read_at={"host-1": T2.isoformat()},
    ))
    await state_session.flush()
    state_settings.storage_paths_enabled = False
    body = (await state_client.get(STATUS)).json()
    # 既定で無効。
    assert body["paths_enabled"] is False
    assert body["paths_interval_seconds"] == state_settings.storage_paths_interval_seconds
    assert body["paths_full_interval_seconds"] == state_settings.storage_paths_full_interval_seconds
    item = body["vcenters"][0]
    assert {key: item[key] for key in item if key.startswith("paths_")} == {
        "paths_first_success_at": iso(T0),
        "paths_last_started_at": iso(T2),
        "paths_last_success_at": iso(T2 + timedelta(seconds=5)),
        "paths_last_failure_at": iso(T1),
        "paths_last_error": "InventoryReadTimeout: x",
        "paths_last_warning": "warn",
        "paths_last_warning_at": iso(T2),
        "paths_object_count": 12,
    }
    flags = ("scheduler_enabled", "inventory_sync_enabled", "storage_paths_enabled")
    for flag in flags:
        setattr(state_settings, flag, True)
    assert (await state_client.get(STATUS)).json()["paths_enabled"] is True
    for flag in flags:
        setattr(state_settings, flag, False)
        assert (await state_client.get(STATUS)).json()["paths_enabled"] is False, flag
        setattr(state_settings, flag, True)


# --- 要素で引く（Issue #553 の PR G。ホストの詳細画面が、そのホストに割り当てたライセンスだけを読む） ---


async def test_entity_states_can_be_filtered_by_element(state_client, state_session, fixed_now):
    """``element`` を ``key`` と一緒に渡すと、その要素の行だけを返す（ほかのホスト・クラスタの割り当ては返さない）。"""
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    state_session.add_all([
        license_row(vc, "host-10", "2027-01-01T00:00:00Z", entity_name="esx-10"),
        license_row(vc, "host-11", "2027-02-01T00:00:00Z", entity_name="esx-11"),
        license_row(vc, "domain-c1", None, target="cluster", entity_name="cl01"),
    ])
    await state_session.flush()

    response = await get_states(state_client, vc, "ServiceInstance", key="vcenter.license", element="host-10")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert [(item["key"], item["key_label"], item["element"]) for item in body["items"]] == [
        ("vcenter.license", "ライセンス", "host-10"),
    ]
    assert body["items"][0]["value"]["expires_at"] == "2027-01-01T00:00:00Z"
    # 割り当てが無いホストは空（404 にしない）
    empty = await get_states(state_client, vc, "ServiceInstance", key="vcenter.license", element="host-99")
    assert empty.status_code == 200 and empty.json()["items"] == []
    # 要素は key と一緒のときだけ。長さも確かめる
    assert (await get_states(state_client, vc, "ServiceInstance", element="host-10")).status_code == 422
    for element in ("", "x" * 513):
        assert (await get_states(
            state_client, vc, "ServiceInstance", key="vcenter.license", element=element,
        )).status_code == 422, len(element)


async def test_entity_state_element_rejects_control_characters(state_client, state_session):
    """``element`` も moid と同じく、C0 の制御文字と DEL を 422 にする（NUL は PostgreSQL で 500 になる）。"""
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    for element in ("host\x00-10", "host\x1f", "host\x7f"):
        response = await get_states(state_client, vc, "ServiceInstance", key="vcenter.license", element=element)
        assert response.status_code == 422, repr(element)
    # 512 文字ちょうどは受け付ける（列の長さ）
    response = await get_states(state_client, vc, "ServiceInstance", key="vcenter.license", element="x" * 512)
    assert response.status_code == 200, response.text


async def test_entity_state_element_only_narrows_the_rows_of_the_key(state_client, state_session):
    """``element`` は ``key`` の行を絞るだけで、キーごとに返す範囲（公開の範囲）を広げない。

    - 要素を持つキー（センサー・マウント・NFS の接続先）でも、``key`` だけで返す行の部分集合になる。
    - 要素の無いキーに、別のキーの要素の名前を渡しても、別のキーの行（NFS の接続先など）は返らない。
    - ``key`` 無しの ``element`` は 422（要素を持つキーの行を、``key`` を指定せずに引けない）。
    """
    vc = await add_center(state_session)
    await recorded(state_session, vc)
    await mount_recorded(state_session, vc, started=T2)
    state_session.add_all([
        state_row(vc, "h1", "host.connection", {"connection_state": "connected"}, entity_type="HostSystem"),
        state_row(vc, "h1", "host.sensor", {"health": "green"}, entity_type="HostSystem", element="sensor-a"),
        state_row(vc, "h1", "host.sensor", {"health": "red"}, entity_type="HostSystem", element="datastore-1"),
        mount_row(vc, "h1", "datastore-1"),
        mount_row(vc, "h1", "datastore-2"),
        state_row(vc, "h1", "storage.nfs", {"remote_host": "nfs.example", "remote_path": "/export"},
                  entity_type="HostSystem", element="datastore-1"),
    ])
    await state_session.flush()

    for key in ("host.connection", "host.sensor", "storage.mount", "storage.nfs"):
        whole = (await get_states(state_client, vc, "h1", key=key)).json()
        for element in ("sensor-a", "datastore-1", "datastore-2", "absent"):
            narrowed = await get_states(state_client, vc, "h1", key=key, element=element)
            assert narrowed.status_code == 200, (key, element, narrowed.text)
            body = narrowed.json()
            assert body["items"] == [item for item in whole["items"] if item["element"] == element], (key, element)
            assert {item["key"] for item in body["items"]} <= {key}
            # 収集の状態（どの記録の時刻か）は、key だけのときと同じ
            assert {k: v for k, v in body.items() if k != "items"} == {
                k: v for k, v in whole.items() if k != "items"
            }, (key, element)
    # 要素の無いキーに NFS の要素の名前を渡しても、NFS の接続先は返らない
    plain = (await get_states(state_client, vc, "h1", key="host.connection", element="datastore-1")).json()
    assert plain["items"] == []
    assert "nfs.example" not in json.dumps(plain)
    # key 無しの element は 422
    assert (await get_states(state_client, vc, "h1", element="datastore-1")).status_code == 422


async def test_entity_states_without_element_keep_the_same_query(state_client, state_session):
    """``element`` を渡さない既存の呼び出しは、SQL に要素の条件を足さない（応答・索引の使い方が変わらない）。

    ``element`` を渡したときは、一意の制約（vcenter_id・moid・key・element）の 4 列をすべて等号か IN で指定する
    （既存の索引の先頭からの一致で引ける）。
    """
    from sqlalchemy import event

    vc = await add_center(state_session)
    await recorded(state_session, vc)
    state_session.add_all([
        state_row(vc, "h1", "host.connection", {"connection_state": "connected"}, entity_type="HostSystem"),
        license_row(vc, "h1", "2027-01-01T00:00:00Z"),
    ])
    await state_session.flush()

    import re

    calls: list[list[str]] = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "FROM inventory_entity_states" in statement and "WHERE" in statement:
            calls[-1].append(statement.split("WHERE", 1)[1])

    async def read(moid, **params):
        calls.append([])
        return (await get_states(state_client, vc, moid, **params)).json()

    def condition(column):
        return re.compile(rf'inventory_entity_states\."?{column}"? (=|IN)')

    engine = state_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        plain = await read("h1")
        keyed = await read("h1", key="host.connection")
        narrowed = await read("ServiceInstance", key="vcenter.license", element="h1")
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert [item["key"] for item in plain["items"]] == ["host.connection"]
    assert [item["key"] for item in keyed["items"]] == ["host.connection"]
    assert [item["element"] for item in narrowed["items"]] == ["h1"]
    assert all(calls), calls
    # element を渡さない呼び出しは、どの問い合わせにも要素の条件が無い（今までと同じ SQL）
    for where in calls[0] + calls[1]:
        assert not condition("element").search(where), where
    # element を渡すと、行を読む問い合わせが一意の制約の 4 列をすべて指定する
    assert any(all(condition(column).search(where) for column in ("vcenter_id", "moid", "key", "element"))
               for where in calls[2]), calls[2]


# --- ホストのパスと LUN（Issue #562 の PR F2。storage.path・storage.lun） ---

PATHS = "/api/inventory/storage/paths"
# 名前の形が vmhbaN:CN:TN:LN でないパス（iSCSI の UID の形）。API に返してはいけない。
# full の間隔（既定 3600 秒）とジョブの間隔の和より新しい full の時刻。
RECENT = NOW - timedelta(minutes=10)
IQN_PATH = "iqn.1998-01.com.vmware:esx-secret-01-0123,iqn.2001-05.com.example:target-SECRET,t,1-naa.600b"


async def get_paths(client, vc, **params):
    return await client.get(PATHS, params={"vcenter_id": str(vc), **params})


async def paths_recorded(session, vc, *, first=T0, started=T2, full=None, **columns):
    from vcenter_event_assistant.db.models import InventoryStorageSyncState

    state = InventoryStorageSyncState(
        vcenter_id=vc,
        paths_instance_uuid="vc",
        paths_first_success_at=first,
        paths_last_started_at=started,
        paths_last_success_at=started + timedelta(seconds=5),
        paths_full_read_at={moid: at.isoformat() for moid, at in (full or {}).items()},
        **columns,
    )
    session.add(state)
    await session.flush()
    return state


def lun_row(vc, element, *, operational=("ok",), policy="VMW_PSP_RR", path_count=2, verified=T2, moid="h1"):
    return state_row(
        vc, moid, "storage.lun",
        {"lun_type": "disk", "operational": list(operational), "policy": policy, "path_count": path_count},
        verified=verified, entity_type="HostSystem", name="esx-1", element=element,
    )


def path_row(vc, name, lun, *, state="active", adapter="vmhba1", verified=T2, moid="h1"):
    return state_row(
        vc, moid, "storage.path", {"state": state, "lun": lun, "adapter": adapter},
        verified=verified, entity_type="HostSystem", name="esx-1", element=name,
    )


def path_change(vc, after, observed, element, old, new, *, key="storage.path", kind="change", **options):
    return change_row(
        vc, after, observed, moid="h1", key=key, entity_type="HostSystem", entity_name="esx-1",
        element=element, kind=kind,
        old_value=None if old is None else json.dumps(old), new_value=None if new is None else json.dumps(new),
        **options,
    )


async def paths_center(session):
    """ホスト h1 の LUN 2 つ（共有とホストで区別するデバイス）・パス 3 本と、その変化。"""
    vc = await add_center(session)
    await persist_inventory(
        session, vc,
        InventoryObservation("vc", {"h1": InventoryObjectData("HostSystem", "esx-1")}, set(), set()),
        observed_at=T0, started_at=T0,
    )
    await paths_recorded(session, vc, full={"h1": RECENT})
    light = T2 + timedelta(minutes=1)
    session.add_all([
        lun_row(vc, "naa.600a"),
        lun_row(vc, "h1/t10.local1", policy="VMW_PSP_FIXED", path_count=1),
        path_row(vc, "vmhba1:C0:T0:L1", "naa.600a", verified=light),
        path_row(vc, "vmhba2:C0:T1:L1", "naa.600a", state="dead", adapter="vmhba2"),
        path_row(vc, IQN_PATH, "h1/t10.local1", adapter="vmhba64"),
        # パスでないキー・ほかのホストの行は混ぜない。
        state_row(vc, "h1", "storage.mount", {"mounted": True}, entity_type="HostSystem", element="datastore-1"),
        path_row(vc, "vmhba1:C0:T0:L9", "naa.600z", moid="h2"),
    ])
    session.add_all([
        path_change(vc, T0, T1, "vmhba2:C0:T1:L1",
                    {"state": "active", "lun": "naa.600a", "adapter": "vmhba2"},
                    {"state": "dead", "lun": "naa.600a", "adapter": "vmhba2"}),
        path_change(vc, T0, T1 + timedelta(minutes=1), IQN_PATH,
                    {"state": "active", "lun": "h1/t10.local1", "adapter": "vmhba64"},
                    {"state": "dead", "lun": "h1/t10.local1", "adapter": "vmhba64"}),
        path_change(vc, T1, T2, "vmhba3:C0:T0:L1",
                    {"state": "active", "lun": "naa.600a", "adapter": "vmhba3"}, None, kind="removed"),
        path_change(vc, T1, T2 + timedelta(minutes=1), "", None, {"removed": 25}, kind="summary"),
        path_change(vc, T0, T1 + timedelta(minutes=2), "naa.600a",
                    {"lun_type": "disk", "operational": ["ok"], "policy": "VMW_PSP_RR", "path_count": 2},
                    {"lun_type": "disk", "operational": ["lostCommunication"], "policy": "VMW_PSP_RR",
                     "path_count": 1},
                    key="storage.lun"),
        # 切り詰めた値（要約に元の要素＝パスの名前の先頭が残る）は、中身を返さない。
        change_row(vc, T0, T1 + timedelta(minutes=3), moid="h1", key="storage.path", entity_type="HostSystem",
                   entity_name="esx-1", element="vmhba1:C0:T0:L1",
                   old_value=f'{{"truncated":true,"element":"{IQN_PATH[:60]}"', new_value="{}", truncated=True),
        # アダプターが vmhbaN の形でない値（接続先の名前を含みうる）は、アダプターを返さない。
        path_change(vc, T0, T1 - timedelta(seconds=30), "vmhba5:C0:T0:L1",
                    {"state": "active", "lun": "naa.600a", "adapter": "iqn.2001-05.com.example:SECRET-hba"},
                    {"state": "dead", "lun": "naa.600a", "adapter": "iqn.2001-05.com.example:SECRET-hba"}),
        # パスと LUN でない変化は混ぜない。
        change_row(vc, T0, T1, moid="h1", key="storage.mount", entity_type="HostSystem", entity_name="esx-1",
                   element="datastore-1"),
    ])
    await session.flush()
    return vc


async def test_storage_paths_requires_viewer(viewer_client, anon_client):
    async with session_scope() as session:
        vc = await add_center(session)
    query = {"vcenter_id": str(vc), "host_moid": "h1"}
    assert (await viewer_client.get(PATHS, params=query)).status_code == 200
    assert (await anon_client.get(PATHS, params=query)).status_code == 401


async def test_storage_paths_validates_query(state_client, state_session):
    vc = await add_center(state_session)
    assert (await get_paths(state_client, uuid4(), host_moid="h1")).status_code == 404
    assert (await get_paths(state_client, vc)).status_code == 422
    for bad in ("h\x00", "h\x1f", "h\x7f", "", "x" * 257):
        assert (await get_paths(state_client, vc, host_moid=bad)).status_code == 422, repr(bad)
    assert (await get_paths(state_client, vc, host_moid="h1", **{"from": iso(T0)})).status_code == 422
    assert (await get_paths(state_client, vc, host_moid="h1", **{"from": iso(T2), "to": iso(T0)})).status_code == 422


async def test_storage_paths_by_host(state_client, state_session, state_settings, fixed_now):
    state_settings.storage_paths_enabled = True
    vc = await paths_center(state_session)
    response = await get_paths(state_client, vc, host_moid="h1", **{"from": iso(T0), "to": iso(NOW)})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok" and body["last_started_at"] == iso(T2)
    assert body["target"] == {"moid": "h1", "entity_type": "HostSystem", "name": "esx-1"}
    assert body["recorded_since"] == iso(T0)
    # LUN はデバイス ID の順。ホストで区別するデバイスは、要素のホストの部分を外して印を付ける。
    assert [
        (lun["device_id"], lun["host_scoped"], lun["operational"], lun["policy"], lun["path_count"],
         lun["path_states"])
        for lun in body["luns"]
    ] == [
        ("naa.600a", False, ["ok"], "VMW_PSP_RR", 2, {"active": 1, "dead": 1}),
        ("t10.local1", True, ["ok"], "VMW_PSP_FIXED", 1, {"active": 1}),
    ]
    assert body["luns_total"] == 2 and body["paths_total"] == 3
    # 名前の形が vmhbaN:CN:TN:LN でないパスの本数（名前は返さない）。
    assert body["hidden_path_names"] == 1
    # 新しさ: LUN とパスの一覧（full）はホストごとの full の時刻、パスの状態は行の verified_at の最新
    # （light で新しくなった行を含む）。
    assert body["full_read_at"] == iso(RECENT) and body["full_status"] == "ok"
    assert body["paths_verified_at"] == iso(T2 + timedelta(minutes=1))
    assert body["full_interval_seconds"] == state_settings.storage_paths_full_interval_seconds
    # 変化は新しい順。パスと LUN のキーだけ。名前の形が runtime でないパスは名前を返さず、アダプターだけ。
    assert [
        (c["key"], c["kind"], c["path_name"], c["adapter"], c["device_id"], c["host_scoped"], c["old_value"],
         c["new_value"])
        for c in body["changes"]
    ] == [
        ("path", "summary", None, None, None, False, None, {"removed": 25}),
        ("path", "removed", "vmhba3:C0:T0:L1", "vmhba3", "naa.600a", False, {"state": "active"}, None),
        ("path", "change", "vmhba1:C0:T0:L1", None, None, False, None, None),
        ("lun", "change", None, None, "naa.600a", False,
         {"operational": ["ok"], "policy": "VMW_PSP_RR", "path_count": 2},
         {"operational": ["lostCommunication"], "policy": "VMW_PSP_RR", "path_count": 1}),
        ("path", "change", None, "vmhba64", "t10.local1", True, {"state": "active"}, {"state": "dead"}),
        ("path", "change", "vmhba2:C0:T1:L1", "vmhba2", "naa.600a", False,
         {"state": "active"}, {"state": "dead"}),
        ("path", "change", "vmhba5:C0:T0:L1", None, "naa.600a", False, {"state": "active"}, {"state": "dead"}),
    ]
    assert body["changes"][2]["truncated"] is True
    assert body["changes_total"] == 7
    assert body["hidden_change_names"] == 1
    # 名前の形が runtime でないパスの名前（IQN・ターゲット）は、応答のどこにも入らない。
    assert "iqn" not in response.text.lower() and "SECRET" not in response.text
    # 期間の外の変化は返さない（幅が重なるものだけ）。
    late = (await get_paths(state_client, vc, host_moid="h1", **{"from": iso(T2 + timedelta(minutes=5)),
                                                                  "to": iso(NOW)})).json()
    assert late["changes"] == [] and late["changes_total"] == 0 and late["hidden_change_names"] == 0
    state_settings.storage_paths_enabled = False


async def test_storage_paths_status_and_full_freshness(state_client, state_session, state_settings, fixed_now):
    state_settings.storage_paths_enabled = True
    vc = await add_center(state_session)
    empty = (await get_paths(state_client, vc, host_moid="h1")).json()
    assert empty["status"] == "not_recorded" and empty["recorded_since"] is None
    assert empty["full_status"] == "not_read" and empty["full_read_at"] is None
    assert empty["luns"] == [] and empty["changes"] == [] and empty["paths_verified_at"] is None
    assert (empty["luns_total"], empty["paths_total"], empty["changes_total"]) == (0, 0, 0)
    await paths_recorded(state_session, vc, full={"h1": T0 - timedelta(minutes=1), "h3": RECENT})
    state_session.add_all([
        lun_row(vc, "naa.1", moid="h1"), path_row(vc, "vmhba1:C0:T0:L1", "naa.1", moid="h1"),
        lun_row(vc, "naa.2", moid="h2"), path_row(vc, "vmhba1:C0:T0:L2", "naa.2", moid="h2"),
    ])
    await state_session.flush()
    # full の時刻が full の間隔とジョブの間隔の和より古い。
    delayed = (await get_paths(state_client, vc, host_moid="h1")).json()
    assert delayed["full_status"] == "delayed" and delayed["full_read_at"] == iso(T0 - timedelta(minutes=1))
    # 行があるのに full の時刻が無い（接続中でメンテナンスモードでないと確かめられなかったホスト）。
    skipped = (await get_paths(state_client, vc, host_moid="h2")).json()
    assert skipped["full_status"] == "skipped" and skipped["full_read_at"] is None
    assert [lun["device_id"] for lun in skipped["luns"]] == ["naa.2"]
    assert (await get_paths(state_client, vc, host_moid="h3")).json()["full_status"] == "ok"
    state_settings.storage_paths_enabled = False
    assert (await get_paths(state_client, vc, host_moid="h1")).json()["status"] == "disabled"


async def test_storage_paths_limit_and_total(state_client, state_session, fixed_now):
    vc = await add_center(state_session)
    await paths_recorded(state_session, vc, full={"h1": T2})
    for index in range(203):
        state_session.add(lun_row(vc, f"naa.{index:03d}"))
        state_session.add(path_change(
            vc, T1, T1 + timedelta(seconds=index + 1), f"vmhba1:C0:T0:L{index}",
            {"state": "active", "lun": f"naa.{index:03d}", "adapter": "vmhba1"},
            {"state": "dead", "lun": f"naa.{index:03d}", "adapter": "vmhba1"},
        ))
    await state_session.flush()
    body = (await get_paths(state_client, vc, host_moid="h1")).json()
    assert body["luns_total"] == 203 and len(body["luns"]) == 200
    assert body["luns"][0]["device_id"] == "naa.000"
    assert body["changes_total"] == 203 and len(body["changes"]) == 200
    assert body["changes"][0]["path_name"] == "vmhba1:C0:T0:L202"


async def test_storage_paths_query_count_does_not_grow(state_client, state_session, fixed_now):
    from sqlalchemy import event

    vc = await paths_center(state_session)
    statements: list[str] = []
    engine = state_session.bind.sync_engine

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        await get_paths(state_client, vc, host_moid="h1")
        few = len(statements)
        for index in range(30):
            state_session.add(lun_row(vc, f"naa.x{index}"))
            state_session.add(path_row(vc, f"vmhba9:C0:T0:L{index}", f"naa.x{index}"))
        await state_session.flush()
        statements.clear()
        await get_paths(state_client, vc, host_moid="h1")
        assert len(statements) == few
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_storage_paths_full_status_boundary():
    """full の時刻の新しさのしきい値は、full の間隔とジョブの間隔の和（ちょうどは ok）。"""
    from types import SimpleNamespace

    from vcenter_event_assistant.services.entity_state_views import _full_status

    settings = SimpleNamespace(storage_paths_full_interval_seconds=3600, storage_paths_interval_seconds=300)
    limit = timedelta(seconds=3900)
    assert _full_status(NOW - limit, True, NOW, settings) == "ok"
    assert _full_status(NOW - limit - timedelta(seconds=1), True, NOW, settings) == "delayed"
    # full の間隔だけを過ぎても、ジョブの間隔の分は待つ。
    assert _full_status(NOW - timedelta(seconds=3601), True, NOW, settings) == "ok"
    assert _full_status(None, True, NOW, settings) == "skipped"
    assert _full_status(None, False, NOW, settings) == "not_read"


def test_storage_paths_adapter_and_device_shapes():
    """アダプターは vmhbaN だけ、デバイス ID は接頭辞（naa・eui・t10・mpx・vml）と形が合うものだけを返す。"""
    from vcenter_event_assistant.services.entity_state_views import _adapter, _device

    assert _adapter({"adapter": "vmhba64"}) == "vmhba64"
    for bad in ("vmhba1:iqn.2001-05.com.example:SECRET", "xvmhba1", "vmhba", "vmhba1 ", None, 1):
        assert _adapter({"adapter": bad}) is None, bad
    assert _device("naa.600a") == ("naa.600a", False)
    assert _device("h1/t10.local1") == ("t10.local1", True)
    assert _device("h1/MPX.vmhba0:C0:T0:L0") == ("MPX.vmhba0:C0:T0:L0", True)
    for bad in ("a/b/c", "h1/naa.1/x", "iqn.1998-01.com.example:SECRET", "h1/iqn.1998-01.com.example:SECRET",
                "naa.", "naa.x y", "/naa.1", "", None, "naa." + "1" * 200):
        assert _device(bad) == (None, False), bad


async def test_storage_paths_hides_unexpected_device_ids(state_client, state_session, fixed_now):
    """デバイス ID の形でない LUN の要素・パスの lun は返さずに数える（守りを重ねる）。"""
    vc = await add_center(state_session)
    await paths_recorded(state_session, vc, full={"h1": RECENT})
    state_session.add_all([
        lun_row(vc, "naa.1"),
        lun_row(vc, "iqn.1998-01.com.example:SECRET-lun"),
        lun_row(vc, "a/b/c"),
        path_row(vc, "vmhba1:C0:T0:L1", "naa.1"),
        path_change(vc, T0, T1, "vmhba1:C0:T0:L2",
                    {"state": "active", "lun": "iqn.1998-01.com.example:SECRET-lun", "adapter": "vmhba1"},
                    {"state": "dead", "lun": "iqn.1998-01.com.example:SECRET-lun", "adapter": "vmhba1"}),
        path_change(vc, T0, T1 + timedelta(minutes=1), "a/b/c",
                    {"operational": ["ok"]}, {"operational": ["off"]}, key="storage.lun"),
        path_change(vc, T0, T1 + timedelta(minutes=2), "naa.1",
                    {"operational": ["ok"]}, {"operational": ["off"]}, key="storage.lun"),
    ])
    await state_session.flush()
    response = await get_paths(state_client, vc, host_moid="h1", **{"from": iso(T0), "to": iso(NOW)})
    body = response.json()
    assert [lun["device_id"] for lun in body["luns"]] == ["naa.1"]
    assert body["luns_total"] == 1 and body["hidden_luns"] == 2
    assert [c["device_id"] for c in body["changes"]] == ["naa.1", None, None]
    assert body["hidden_change_devices"] == 2
    assert "SECRET" not in response.text and "a/b/c" not in response.text
    assert body["summary_over"] == 20


async def test_storage_paths_change_window_edges(state_client, state_session, fixed_now):
    """期間の端: 期間の始まりちょうどに観測した行と、終わりちょうどより後に変わりえた行は返さない。"""
    vc = await add_center(state_session)
    await paths_recorded(state_session, vc, full={"h1": RECENT})

    def at_edge(name, after, observed):
        return path_change(vc, after, observed, name,
                           {"state": "active", "lun": "naa.1", "adapter": "vmhba1"},
                           {"state": "dead", "lun": "naa.1", "adapter": "vmhba1"})

    second = timedelta(seconds=1)
    state_session.add_all([
        at_edge("vmhba1:C0:T0:L1", T0 - timedelta(minutes=5), T0),  # 観測が始まりちょうど
        at_edge("vmhba1:C0:T0:L2", T0 - timedelta(minutes=5), T0 + second),  # 始まりの直後
        at_edge("vmhba1:C0:T0:L3", T2, T2 + timedelta(minutes=5)),  # 変わりえた時刻が終わりちょうど
        at_edge("vmhba1:C0:T0:L4", T2 - second, T2 + timedelta(minutes=5)),  # 終わりの直前
    ])
    await state_session.flush()
    body = (await get_paths(state_client, vc, host_moid="h1", **{"from": iso(T0), "to": iso(T2)})).json()
    assert sorted(c["path_name"] for c in body["changes"]) == ["vmhba1:C0:T0:L2", "vmhba1:C0:T0:L4"]
    assert body["changes_total"] == 2


async def test_storage_paths_target_name_from_path_rows(state_client, state_session, fixed_now):
    """インベントリに無いホストでも、パスの行に写した名前を使う（moid にしない）。"""
    vc = await add_center(state_session)
    await paths_recorded(state_session, vc, full={"h1": RECENT})
    state_session.add(path_row(vc, "vmhba1:C0:T0:L1", "naa.1"))
    await state_session.flush()
    body = (await get_paths(state_client, vc, host_moid="h1")).json()
    assert body["target"] == {"moid": "h1", "entity_type": "HostSystem", "name": "esx-1"}
