"""状態の読み取りを同期の流れにつないだ形を試験する（Issue #564 の PR D）。

関係の読み取りの直後に、同じスレッドと接続で状態を読み、関係とは別のトランザクションで保存する。
締め切りの取り分は全体の 2 割で、ページの間の打ち切りに使う。状態の失敗は関係と構成の記録を
変えないが、構成に使える時間は状態の読み取りにかかった分だけ減る。
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from threading import Event, current_thread
from time import sleep
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl
from sqlalchemy import select

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors import entity_state as reader_module
from vcenter_event_assistant.collectors.entity_state import EntityStateReadTimeout
from vcenter_event_assistant.collectors.inventory import (
    InventoryObjectData,
    InventoryObservation,
)
from vcenter_event_assistant.collectors.inventory_config import (
    ConfigObservation,
    ConfigReadTimeout,
)
from vcenter_event_assistant.db.models import (
    InventoryConfigState,
    InventoryEntityState,
    InventoryEntityStateChange,
    InventoryRelation,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.mocks.mock_inventory import (
    mock_entity_states,
    mock_inventory,
)
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services.entity_state import (
    EntityStateObservation,
    ObservedEntity,
)
from vcenter_event_assistant.settings_binding import require_settings

T0 = datetime(2026, 12, 8, tzinfo=timezone.utc)
T1 = T0 + timedelta(minutes=10)
SENSORS_UNAVAILABLE = {
    "available": False,
    "runtime": True,
    "numeric_sensors": 0,
    "hardware_elements": None,
    "dropped": 0,
    "non_hardware_sensors": 0,
}
OBJECTS = {
    "vm": InventoryObjectData("VirtualMachine", "vm"),
    "host": InventoryObjectData("HostSystem", "host"),
}


TIME_OK = {
    "skew_seconds": 0.06,
    "round_trip_seconds": 0.05,
    "uncertainty_seconds": 0.03,
    "exceeds": False,
    "threshold_seconds": 30,
}
NTP_OK = {
    "protocol": "ntp",
    "servers": ["ntp.example.com"],
    "server_count": 1,
    "running": True,
    "policy": "on",
    "ptp_running": None,
}


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    monkeypatch.setattr(inventory, "_reads", {})
    monkeypatch.setattr(inventory, "_reads_closed", False)
    # 時刻の読み取り（Issue #565）は、偽の vCenter に要求を足すので、時刻を確かめる試験だけで有効にする。
    monkeypatch.setattr(require_settings(), "inventory_state_time_enabled", False)
    # 証明書とライセンスの期限（Issue #565 の 2 つ目）も同じく、確かめる試験だけで有効にする。
    monkeypatch.setattr(require_settings(), "inventory_state_expiry_enabled", False)


async def add_center(name="test"):
    async with session_scope() as session:
        center = VCenter(name=name, host="vc.example", username="test", password="test")
        session.add(center)
    return center


def states(start=T0, *, power="poweredOn", instance="instance", entities=None):
    if entities is None:
        entities = {
            "vm": ObservedEntity(
                "VirtualMachine",
                "vm",
                {
                    ("vm.power", ""): {"power_state": power},
                    ("vm.tools", ""): {"running": "guestToolsRunning", "version": "guestToolsCurrent", "reason": None},
                    ("vm.heartbeat", ""): {"status": "green", "reason": None},
                    ("vm.snapshots", ""): {"count": 0, "oldest_created_at": None},
                },
            ),
            "host": ObservedEntity(
                "HostSystem",
                "host",
                {
                    ("host.boot", ""): {"boot_time": "2026-12-01T03:00:00Z"},
                    ("host.maintenance", ""): {"in_maintenance": False},
                    ("host.connection", ""): {"connection_state": "connected"},
                    ("host.overall_status", ""): {"status": "green"},
                    ("host.sensors", ""): SENSORS_UNAVAILABLE,
                    ("host.time", ""): TIME_OK,
                    ("host.ntp", ""): NTP_OK,
                },
                carry_over={"host.sensor", "host.hardware_status", "host.certificate"},
            ),
        }
    return EntityStateObservation(instance, start, start + timedelta(seconds=1), entities)


def config(start=None, instance="instance"):
    # 構成の成功の時刻を比べられるよう、既定では今の時刻にする。
    start = start or datetime.now(timezone.utc)
    observation = ConfigObservation(
        instance, start, start + timedelta(seconds=1), "configuration"
    )
    observation.objects["host"] = OBJECTS["host"]
    observation.values["host", "host_build"] = {"version": "8.0", "build": "1"}
    return observation


def wire(monkeypatch, *, state_reader, config_reader=None, instance="instance", objects=None):
    """接続・関係・構成・状態の読み取りを差し替える。スレッドと待ち合わせは本物を使う。"""
    observation = InventoryObservation(
        instance,
        OBJECTS if objects is None else objects,
        {("vm_host", "vm", "host")} if objects is None else set(),
        set(),
    )
    monkeypatch.setattr(inventory, "connect_vcenter", lambda **kwargs: Obj(RetrieveContent=lambda: Obj()))
    monkeypatch.setattr(inventory, "disconnect", Mock())
    monkeypatch.setattr(inventory, "read_inventory", lambda _: observation)
    monkeypatch.setattr(inventory, "read_entity_states", state_reader)
    monkeypatch.setattr(
        inventory,
        "read_inventory_config",
        config_reader or (lambda *args, **kwargs: config(instance=instance)),
    )
    return observation


async def stored(center):
    async with session_scope() as session:
        rows = await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)
        )
        changes = await session.scalars(
            select(InventoryEntityStateChange)
            .where(InventoryEntityStateChange.vcenter_id == center.id)
            .order_by(InventoryEntityStateChange.id)
        )
        config_rows = await session.scalars(
            select(InventoryConfigState).where(InventoryConfigState.vcenter_id == center.id)
        )
        relations = await session.scalars(
            select(InventoryRelation).where(InventoryRelation.vcenter_id == center.id)
        )
        return Obj(
            rows={(row.moid, row.key): row for row in rows},
            changes=list(changes),
            config={(row.moid, row.category) for row in config_rows},
            relations=list(relations),
            status=await session.get(InventorySyncState, center.id),
        )


async def drain():
    for future in tuple(inventory._reads.values()):
        await asyncio.to_thread(future.thread.join, 5)


async def test_states_are_read_after_relations_and_saved_with_relations_and_config(monkeypatch):
    center = await add_center()
    order = []

    def read_states(content, **_):
        order.append("state")
        return states()

    def read_config(*args, **kwargs):
        order.append("config")
        return config()

    wire(monkeypatch, state_reader=read_states, config_reader=read_config)
    await inventory.sync_inventory(require_settings())
    saved = await stored(center)
    assert order == ["state", "config"]
    assert len(saved.rows) == 11 and not saved.changes
    assert saved.relations and saved.config == {("host", "host_build")}
    assert saved.status.state_last_success_at is not None
    assert saved.status.state_last_failure_at is None
    assert saved.status.state_object_count == 2
    assert saved.status.last_success_at is not None and saved.status.config_last_error is None


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (vmodl.query.InvalidProperty(name="private"), "vmodl.query.InvalidProperty: collector execution failed"),
        (EntityStateReadTimeout(), "EntityStateReadTimeout: 状態の読み取りがタイムアウトしました。"),
    ],
)
async def test_state_failure_keeps_relations_config_and_previous_states(monkeypatch, failure, expected):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: states())
    await inventory.sync_inventory(require_settings())
    before = await stored(center)

    def fail(content, **_):
        raise failure

    wire(monkeypatch, state_reader=fail)
    await inventory.sync_inventory(require_settings())
    after = await stored(center)
    assert after.status.state_last_error == expected
    assert after.status.state_last_failure_at is not None
    # 状態の今の値は前の観測のまま（verified_at も動かない）。成功の時刻も変わらない。
    assert {key: as_utc(row.verified_at) for key, row in after.rows.items()} == {
        key: as_utc(row.verified_at) for key, row in before.rows.items()
    }
    assert after.status.state_last_success_at == before.status.state_last_success_at
    assert after.status.state_last_started_at == before.status.state_last_started_at
    # 関係と構成は成功として記録される。
    assert after.status.last_success_at > before.status.last_success_at
    assert after.status.last_error is None and after.status.last_failure_at is None
    assert after.status.config_last_error is None
    assert after.status.config_last_success_at > before.status.config_last_success_at


async def test_state_deadline_is_twenty_percent_and_config_deadline_is_unchanged(monkeypatch):
    await add_center()
    seen = {}
    monkeypatch.setattr(inventory, "monotonic", lambda: 7.0)

    def read_states(content, *, share_deadline, deadline):
        seen["state"] = (share_deadline, deadline)
        return states()

    def read_config(*args, deadline, **kwargs):
        seen["config"] = deadline
        return config()

    wire(monkeypatch, state_reader=read_states, config_reader=read_config)
    for timeout in (300, 125):
        seen.clear()
        await inventory.sync_inventory(
            require_settings().model_copy(update={"inventory_sync_timeout_seconds": timeout})
        )
        # 取り分はページの間の打ち切りに、構成の締め切りは読み終えた結果を捨てる判定に使う。
        assert seen == {
            "state": (7.0 + timeout * 0.2, 7.0 + timeout * 0.8),
            "config": 7.0 + timeout * 0.8,
        }


async def test_state_share_is_capped_by_the_config_deadline(monkeypatch):
    await add_center()
    seen = []
    worker_calls = []

    def monotonic():
        # 読み取りのスレッドでは、読み始め（構成の締め切りの計算）が 0 秒、状態の読み始めが
        # 関係の読み取りに 230 秒かかった後。非同期の側は 0 秒のまま。
        if not current_thread().name.startswith("inventory-"):
            return 0.0
        worker_calls.append(True)
        return 0.0 if len(worker_calls) == 1 else 230.0

    monkeypatch.setattr(inventory, "monotonic", monotonic)

    def read_states(content, *, share_deadline, deadline):
        seen.append((share_deadline, deadline))
        return states()

    wire(monkeypatch, state_reader=read_states)
    await inventory.sync_inventory(
        require_settings().model_copy(update={"inventory_sync_timeout_seconds": 300})
    )
    assert seen == [(240.0, 240.0)]


async def test_states_are_saved_even_when_config_exhausts_the_deadline(monkeypatch):
    center = await add_center()
    release = Event()

    def slow_config(*args, **kwargs):
        release.wait(5)
        raise ConfigReadTimeout

    wire(monkeypatch, state_reader=lambda content, **_: states(), config_reader=slow_config)
    try:
        await asyncio.wait_for(
            inventory.sync_inventory(
                require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.3})
            ),
            5,
        )
        saved = await stored(center)
        assert len(saved.rows) == 11
        assert saved.status.state_last_error is None and saved.status.state_last_success_at is not None
        # 接続中のホストでセンサーを持ち越していない（読む対象が無い）ので、構成を待たずに保存し、
        # 読んでいないセンサーの時間切れの警告を出さない。
        assert saved.status.state_last_warning is None
        assert saved.status.config_last_error == "ConfigReadTimeout: 構成の読み取りがタイムアウトしました。"
        assert saved.status.last_success_at is not None
    finally:
        release.set()
        await drain()


async def test_stalled_state_read_times_out_states_and_config_but_keeps_relations(monkeypatch):
    center = await add_center()
    release = Event()
    config_reads = []

    def slow_states(content, **_):
        release.wait(5)
        return states()

    def read_config(*args, **kwargs):
        config_reads.append(True)
        return config()

    wire(monkeypatch, state_reader=slow_states, config_reader=read_config)
    try:
        await asyncio.wait_for(
            inventory.sync_inventory(
                require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.3})
            ),
            5,
        )
        saved = await stored(center)
        assert saved.status.last_success_at is not None
        assert saved.status.state_last_error == "EntityStateReadTimeout: 状態の読み取りがタイムアウトしました。"
        assert not saved.rows
        # 状態と構成は同じスレッドで順に読む。状態の要求が応答しないまま止まると、その回の構成も
        # 時間切れになる（結び付きを書き留める。構成の時間は状態が使った分だけ減る）。
        assert saved.status.config_last_error == "ConfigReadTimeout: 構成の読み取りがタイムアウトしました。"
        # スレッドが残っている間は枠を空けない。
        assert inventory._reads[center.id].thread.is_alive()
    finally:
        release.set()
        await drain()
    # 残ったスレッドは、状態を読み終えると構成も読む（結果は誰も待たない）。
    assert config_reads == [True]


async def test_disabled_states_are_neither_read_nor_saved(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: states())
    await inventory.sync_inventory(require_settings())
    before = await stored(center)

    reader = Mock(side_effect=AssertionError("無効なら読まない"))
    wire(monkeypatch, state_reader=reader)
    await inventory.sync_inventory(require_settings().model_copy(update={"inventory_state_enabled": False}))
    reader.assert_not_called()
    after = await stored(center)
    assert after.rows.keys() == before.rows.keys()
    assert {key: as_utc(row.verified_at) for key, row in after.rows.items()} == {
        key: as_utc(row.verified_at) for key, row in before.rows.items()
    }
    for column in ("state_last_success_at", "state_last_started_at", "state_last_failure_at", "state_last_error"):
        assert getattr(after.status, column) == getattr(before.status, column), column
    assert after.status.config_last_success_at > before.status.config_last_success_at

    # 関係の読み取りが失敗しても、無効なら状態の列には書かない。
    monkeypatch.setattr(inventory, "read_inventory", Mock(side_effect=RuntimeError("private")))
    await inventory.sync_inventory(require_settings().model_copy(update={"inventory_state_enabled": False}))
    failed = await stored(center)
    assert failed.status.last_error == "RuntimeError: collector execution failed"
    assert failed.status.state_last_error is None and failed.status.state_last_failure_at is None


async def test_states_are_read_when_config_is_disabled_and_skipped_when_both_are(monkeypatch):
    center = await add_center()
    read_config = Mock(side_effect=AssertionError("構成は無効"))
    read_states = Mock(return_value=states())
    wire(monkeypatch, state_reader=read_states, config_reader=read_config)
    settings = require_settings().model_copy(update={"inventory_config_enabled": False})
    await inventory.sync_inventory(settings)
    read_config.assert_not_called()
    read_states.assert_called_once()
    saved = await stored(center)
    assert len(saved.rows) == 11 and not saved.config
    assert saved.status.config_last_error is None

    read_states.reset_mock()
    await inventory.sync_inventory(settings.model_copy(update={"inventory_state_enabled": False}))
    read_states.assert_not_called()
    read_config.assert_not_called()
    assert (await stored(center)).status.last_success_at > saved.status.last_success_at


async def test_relation_failure_records_state_failure_when_enabled(monkeypatch):
    center = await add_center()
    read_states = Mock()
    wire(monkeypatch, state_reader=read_states)
    monkeypatch.setattr(inventory, "read_inventory", Mock(side_effect=RuntimeError("private")))
    await inventory.sync_inventory(require_settings())
    read_states.assert_not_called()
    saved = await stored(center)
    assert saved.status.state_last_error == "RuntimeError: collector execution failed"
    assert saved.status.state_last_failure_at == saved.status.last_failure_at
    assert saved.status.state_last_started_at is None


async def test_states_are_saved_inside_the_vcenter_lock_in_their_own_transaction(monkeypatch):
    center = await add_center()
    persist = inventory.persist_entity_states
    locked = []

    async def check_lock_then_fail(session, vcenter_id, observation):
        locked.append(inventory._locks[vcenter_id].locked())
        await persist(session, vcenter_id, observation)
        await session.flush()
        raise RuntimeError("private")

    wire(monkeypatch, state_reader=lambda content, **_: states())
    monkeypatch.setattr(inventory, "persist_entity_states", check_lock_then_fail)
    await inventory.sync_inventory(require_settings())
    saved = await stored(center)
    assert locked == [True]
    # 状態の保存の失敗は、状態の書き込みだけを巻き戻す。関係と構成は残る。
    assert not saved.rows
    assert saved.relations and saved.config
    assert saved.status.state_last_error == "RuntimeError: collector execution failed"
    assert saved.status.state_last_success_at is None
    assert saved.status.last_success_at is not None and saved.status.last_error is None


async def test_empty_state_read_is_a_failure_when_relations_saw_vms_or_hosts(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: states())
    await inventory.sync_inventory(require_settings())

    wire(monkeypatch, state_reader=lambda content, **_: states(entities={}))
    await inventory.sync_inventory(require_settings())
    saved = await stored(center)
    assert len(saved.rows) == 11
    assert saved.status.state_last_error == "EntityStateReadMissing: 状態の読み取り結果を受け取れませんでした。"


async def test_state_read_with_only_datastores_is_a_failure_when_relations_saw_vms_or_hosts(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: states())
    await inventory.sync_inventory(require_settings())
    before = await stored(center)

    datastore_only = {
        "ds": ObservedEntity("Datastore", "ds", {("datastore.overall_status", ""): {"status": "green"}})
    }
    wire(monkeypatch, state_reader=lambda content, **_: states(T1, entities=datastore_only))
    await inventory.sync_inventory(require_settings())
    saved = await stored(center)
    # 成功にすると、VM とホストは「応答に無かった」として持ち越され、ホストの接続の状態が消える。
    assert saved.rows.keys() == before.rows.keys()
    assert ("host", "host.connection") in saved.rows
    assert saved.status.state_last_error == "EntityStateReadMissing: 状態の読み取り結果を受け取れませんでした。"


async def test_empty_state_read_succeeds_for_a_vcenter_without_vms_and_hosts(monkeypatch):
    center = await add_center()
    wire(
        monkeypatch,
        state_reader=lambda content, **_: states(entities={}),
        objects={"ds": InventoryObjectData("Datastore", "ds")},
    )
    await inventory.sync_inventory(require_settings())
    saved = await stored(center)
    assert not saved.rows
    assert saved.status.state_last_error is None
    assert saved.status.state_object_count == 0


async def test_missing_state_result_is_recorded(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: None)
    await inventory.sync_inventory(require_settings())
    saved = await stored(center)
    assert saved.status.state_last_error == "EntityStateReadMissing: 状態の読み取り結果を受け取れませんでした。"


async def test_instance_change_resets_states_without_changes(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: states(T0, power="poweredOn"))
    await inventory.sync_inventory(require_settings())

    wire(
        monkeypatch,
        state_reader=lambda content, **_: states(T1, power="poweredOff", instance="rebuilt"),
        instance="rebuilt",
    )
    await inventory.sync_inventory(require_settings())
    saved = await stored(center)
    assert saved.rows["vm", "vm.power"].value == {"power_state": "poweredOff"}
    assert not saved.changes
    assert saved.status.state_instance_uuid == "rebuilt"
    assert saved.status.instance_uuid == "rebuilt"
    assert as_utc(saved.status.state_first_success_at) == T1 + timedelta(seconds=1)


async def test_power_change_between_syncs_writes_a_change(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: states(T0))
    await inventory.sync_inventory(require_settings())
    wire(monkeypatch, state_reader=lambda content, **_: states(T1, power="poweredOff"))
    await inventory.sync_inventory(require_settings())
    (change,) = (await stored(center)).changes
    assert (change.key, change.kind) == ("vm.power", "change")
    assert json.loads(change.new_value) == {"power_state": "poweredOff"}
    assert as_utc(change.changed_after) == T0


async def test_mock_mode_saves_states_and_changes_at_the_slot_boundary(monkeypatch):
    center = await add_center()
    settings = require_settings().model_copy(update={"mock_mode": True})
    connect = Mock(side_effect=AssertionError("モックは接続しない"))
    monkeypatch.setattr(inventory, "connect_vcenter", connect)
    monkeypatch.setattr(inventory, "utcnow", lambda: T0)
    await inventory.sync_inventory(settings)
    saved = await stored(center)
    relations = mock_inventory(T0)
    vms = [moid for moid, obj in relations.objects.items() if obj.entity_type == "VirtualMachine"]
    hosts = [moid for moid, obj in relations.objects.items() if obj.entity_type == "HostSystem"]
    datastores = [moid for moid, obj in relations.objects.items() if obj.entity_type == "Datastore"]
    async with session_scope() as session:
        count = len((await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)
        )).all())
    # ホストは 8 キー（時刻・NTP・証明書を含む。Issue #565）。1 台目だけがセンサー 3 つとハードウェアの
    # 状態 2 つを持つ（Issue #561）。vCenter は割り当て 2 件・要約・TLS の証明書の 4 行。
    assert count == len(vms) * 4 + len(hosts) * 8 + 5 + len(datastores) + 4
    assert not saved.changes and saved.status.state_last_success_at is not None
    assert saved.status.state_object_count == len(vms) + len(hosts)

    monkeypatch.setattr(inventory, "utcnow", lambda: T0 + timedelta(minutes=30))
    await inventory.sync_inventory(settings)
    changes = (await stored(center)).changes
    assert {change.key for change in changes} == {
        "vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots", "host.sensor"
    }
    assert {change.moid for change in changes} == {"vm-mock-02", hosts[0]}
    (fan,) = [change for change in changes if change.key == "host.sensor"]
    assert json.loads(fan.old_value)["health"] == "green"
    assert json.loads(fan.new_value)["health"] == "yellow"
    connect.assert_not_called()


def test_mock_states_follow_the_relation_targets_and_normalized_shapes():
    relations = mock_inventory(T0)
    observation = mock_entity_states(T0, observation=relations)
    assert observation.instance_uuid == relations.instance_uuid
    assert set(observation.entities) == {
        moid
        for moid, obj in relations.objects.items()
        if obj.entity_type in {"VirtualMachine", "HostSystem", "Datastore"}
    } | {reader_module.VCENTER_MOID}
    later = mock_entity_states(T0 + timedelta(minutes=30), observation=relations)
    # vCenter の値は 30 分では変わらない（評価版の期限は基準の日の 0 時 + 20 日）。
    vc = observation.entities[reader_module.VCENTER_MOID]
    assert vc.values == later.entities[reader_module.VCENTER_MOID].values
    assert all("license_key" not in v and "licenseKey" not in v for v in vc.values.values())
    anchored = mock_entity_states(T0, observation=relations, license_anchor=T0).entities[reader_module.VCENTER_MOID]
    dated = [v for (key, _), v in anchored.values.items() if key == "vcenter.license" and v["expires_at"]]
    assert [v["expires_at"] for v in dated] == ["2026-12-28T00:00:00Z"]
    off = later.entities["vm-mock-02"].values
    assert off["vm.power", ""] == {"power_state": "poweredOff"}
    assert off["vm.heartbeat", ""] == {"status": None, "reason": "powered_off"}
    assert off["vm.tools", ""] == {"running": None, "version": "guestToolsCurrent", "reason": "powered_off"}
    on = observation.entities["vm-mock-02"].values
    assert on["vm.heartbeat", ""] == {"status": "green", "reason": None}
    assert on["vm.tools", ""] == {"running": "guestToolsRunning", "version": "guestToolsCurrent", "reason": None}
    assert off["vm.snapshots", ""]["count"] == 1
    # 3 台目の VM は、時刻によらず Tools が動いていない（要注意の VM の API の例）。
    for current in (observation, later):
        stopped = current.entities["vm-mock-03"].values
        assert stopped["vm.power", ""] == {"power_state": "poweredOn"}
        assert stopped["vm.tools", ""] == {"running": "guestToolsNotRunning", "version": "guestToolsCurrent", "reason": None}
        assert stopped["vm.heartbeat", ""] == {"status": "gray", "reason": None}


def test_mock_license_expiry_does_not_move_across_utc_midnight():
    """読んだ時刻の間に UTC の 0 時が入っても、評価版の期限は同じ（レビュー A）。

    期限を「読んだ日の 0 時 + 20 日」にしていたので、23:50 と 00:20 の回で 1 日ずれ、
    変化の行が増えてシードのテストが落ちていた。
    """
    before = datetime(2026, 12, 8, 23, 50, tzinfo=timezone.utc)
    after = before + timedelta(minutes=30)
    relations = mock_inventory(before)
    first = mock_entity_states(before, observation=relations).entities[reader_module.VCENTER_MOID]
    second = mock_entity_states(after, observation=relations).entities[reader_module.VCENTER_MOID]
    assert first.values == second.values
    # 基準を渡せば、読んだ時刻に依らずその日から決まる。
    pinned = [
        mock_entity_states(at, observation=relations, license_anchor=before).entities[reader_module.VCENTER_MOID]
        for at in (before, after, after + timedelta(days=3))
    ]
    assert pinned[0].values == pinned[1].values == pinned[2].values


async def test_state_reply_past_its_share_inside_the_deadline_is_saved_with_a_warning(monkeypatch):
    """取り分（2 割）を超えても全体の締め切りの内に読み終えた結果は捨てない（PR D のレビュー）。"""
    center = await add_center()
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    collector = Mock()

    def slow_page(**kwargs):
        # 取り分は 1 秒 × 0.2 = 0.2 秒。1 ページの応答に 0.4 秒かかる（全体の締め切り 0.8 秒の内）。
        sleep(0.4)
        return Obj(
            token=None,
            objects=[
                Obj(
                    obj=vim.HostSystem("host"),
                    propSet=[
                        Obj(name="name", val="host"),
                        Obj(name="runtime.connectionState", val="connected"),
                        Obj(name="runtime.bootTime", val=T0),
                        Obj(name="runtime.inMaintenanceMode", val=False),
                    ],
                    missingSet=[],
                )
            ],
        )

    collector.RetrievePropertiesEx.side_effect = slow_page
    view_manager = Mock()
    view_manager.CreateContainerView.return_value = vim.view.ContainerView("view-1")
    content = Obj(
        rootFolder=vim.Folder("folder-1"),
        propertyCollector=collector,
        viewManager=view_manager,
        about=Obj(instanceUuid="instance"),
    )
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)
    monkeypatch.setattr(inventory, "connect_vcenter", lambda **kwargs: Obj(RetrieveContent=lambda: content))
    # センサー（追加の読み取り）は下のテストで確かめる。ここでは基本の観測だけを読む。
    settings = require_settings().model_copy(
        update={
            "inventory_sync_timeout_seconds": 1.0,
            "inventory_config_enabled": False,
            "inventory_state_sensors_enabled": False,
        }
    )
    await asyncio.wait_for(inventory.sync_inventory(settings), 5)
    saved = await stored(center)
    assert saved.status.state_last_error is None
    assert saved.status.state_last_success_at is not None
    assert ("host", "host.boot") in saved.rows
    # 関係では見えた VM は状態の応答に無いので、前回の値を引き継いだ（今の行は無い）。
    assert re.search(
        r"状態の読み取りに 0\.[4-7] 秒かかりました（取り分は 0\.2 秒）。",
        saved.status.state_last_warning,
    ), saved.status.state_last_warning
    assert "VM が 1 台あり" in saved.status.state_last_warning
    assert collector.RetrievePropertiesEx.call_count == 1


async def test_state_read_logs_seconds_and_counts(monkeypatch, caplog):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: states())
    with caplog.at_level(logging.INFO, logger=inventory.__name__):
        await inventory.sync_inventory(require_settings())
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("inventory state read ")]
    assert re.fullmatch(
        rf"inventory state read vcenter_id={center.id} elapsed_seconds=\d+\.\d share_seconds=\d+\.\d "
        r"vms=1 hosts=1 datastores=0",
        line,
    ), line


async def test_state_read_failure_logs_seconds(monkeypatch, caplog):
    center = await add_center()

    def fail(content, **_):
        raise EntityStateReadTimeout

    wire(monkeypatch, state_reader=fail)
    with caplog.at_level(logging.INFO, logger=inventory.__name__):
        await inventory.sync_inventory(require_settings())
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("inventory state read failed")]
    assert re.fullmatch(
        rf"inventory state read failed vcenter_id={center.id} elapsed_seconds=\d+\.\d share_seconds=\d+\.\d "
        r"error=EntityStateReadTimeout",
        line,
    ), line


async def test_targets_missing_from_the_state_reply_keep_their_rows(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=lambda content, **_: states())
    await inventory.sync_inventory(require_settings())
    before = await stored(center)

    def only_vm(content, **_):
        observation = states(T1)
        del observation.entities["host"]
        return observation

    wire(monkeypatch, state_reader=only_vm)
    await inventory.sync_inventory(require_settings())
    after = await stored(center)
    # ホストの行は消さずに引き継ぐ。接続の状態だけは規則どおり消す（読めなかったものとして）。
    kept = {
        ("host", "host.boot"), ("host", "host.maintenance"), ("host", "host.overall_status"),
        ("host", "host.sensors"), ("host", "host.time"), ("host", "host.ntp"),
    }
    assert {key for key in after.rows if key[0] == "host"} == kept
    for key in kept:
        assert as_utc(after.rows[key].verified_at) == as_utc(before.rows[key].verified_at)
    assert after.status.state_last_error is None
    assert "ホストが 1 台あり" in after.status.state_last_warning


# --- ホストのセンサー（Issue #561）。本物の読み取り・正規化・保存を通す --------------


def _sensor_content(monkeypatch, health_pages):
    """VM とホストの状態の要求（1 回目）と、センサーの要求（2 回目以降）に答える偽の vCenter。"""

    def prop(name, val):
        return Obj(name=name, val=val)

    main = Obj(
        token=None,
        objects=[
            Obj(
                obj=vim.HostSystem("host"),
                propSet=[
                    prop("name", "host"),
                    prop("runtime.connectionState", "connected"),
                    prop("runtime.bootTime", T0),
                    prop("runtime.inMaintenanceMode", False),
                    prop("overallStatus", "yellow"),
                ],
                missingSet=[],
            ),
            Obj(
                obj=vim.VirtualMachine("vm"),
                propSet=[
                    prop("name", "vm"),
                    prop("summary.config.template", False),
                    prop("runtime.connectionState", "connected"),
                    prop("runtime.powerState", "poweredOn"),
                    prop("guest.toolsRunningStatus", "guestToolsRunning"),
                    prop("guest.toolsVersionStatus2", "guestToolsCurrent"),
                    prop("guestHeartbeatStatus", "green"),
                ],
                missingSet=[],
            ),
        ],
    )
    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = [main, *health_pages]
    view_manager = Mock()
    view_manager.CreateContainerView.return_value = vim.view.ContainerView("view-1")
    content = Obj(
        rootFolder=vim.Folder("folder-1"),
        propertyCollector=collector,
        viewManager=view_manager,
        about=Obj(instanceUuid="instance"),
    )
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)
    monkeypatch.setattr(inventory, "connect_vcenter", lambda **kwargs: Obj(RetrieveContent=lambda: content))
    return collector


def _health_page(health="green", reading=4500):
    sensor = vim.host.NumericSensorInfo(
        name="CPU1 Temp",
        healthState=vim.ElementDescription(key=health, label="L", summary="S"),
        currentReading=reading,
        unitModifier=-2,
        baseUnits="Degrees C",
        sensorType="temperature",
        id="0.32.0.1",
    )
    value = vim.host.HealthStatusSystem.Runtime(
        systemHealthInfo=vim.host.SystemHealthInfo(numericSensorInfo=[sensor]),
    )
    return Obj(
        token=None,
        objects=[
            Obj(
                obj=vim.HostSystem("host"),
                propSet=[Obj(name="runtime.healthSystemRuntime", val=value)],
                missingSet=[],
            )
        ],
    )


async def _all_rows(center):
    async with session_scope() as session:
        rows = await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)
        )
        return {(row.moid, row.key, row.element): row for row in rows}


async def test_sync_reads_sensors_and_overall_status_and_keeps_only_state_changes(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    settings = require_settings().model_copy(update={"inventory_config_enabled": False})
    collector = _sensor_content(monkeypatch, [_health_page("green", 4500)])
    await inventory.sync_inventory(settings)
    rows = await _all_rows(center)
    assert rows["host", "host.overall_status", ""].value == {"status": "yellow"}
    assert rows["host", "host.sensor", "id:0.32.0.1"].value["reading"] == 4500
    assert rows["host", "host.sensors", ""].value["available"] is True
    assert collector.RetrievePropertiesEx.call_count == 2

    # 読み値だけが変わった回は、変化の行を作らずに今の値だけを新しくする。
    _sensor_content(monkeypatch, [_health_page("green", 4700)])
    await inventory.sync_inventory(settings)
    rows = await _all_rows(center)
    assert rows["host", "host.sensor", "id:0.32.0.1"].value["reading"] == 4700
    assert (await stored(center)).changes == []

    # 状態が変わった回は、変化の行が 1 つ。
    _sensor_content(monkeypatch, [_health_page("red", 9000)])
    await inventory.sync_inventory(settings)
    (change,) = (await stored(center)).changes
    assert (change.key, change.element) == ("host.sensor", "id:0.32.0.1")
    assert json.loads(change.new_value)["health"] == "red"
    status = (await stored(center)).status
    assert status.state_last_error is None and status.state_last_warning is None


async def test_sync_records_a_host_without_sensor_information_as_success(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    settings = require_settings().model_copy(update={"inventory_config_enabled": False})
    empty = Obj(
        token=None,
        objects=[
            Obj(
                obj=vim.HostSystem("host"),
                propSet=[
                    Obj(
                        name="runtime.healthSystemRuntime",
                        val=vim.host.HealthStatusSystem.Runtime(
                            systemHealthInfo=vim.host.SystemHealthInfo(numericSensorInfo=[])
                        ),
                    )
                ],
                missingSet=[],
            )
        ],
    )
    _sensor_content(monkeypatch, [empty])
    await inventory.sync_inventory(settings)
    rows = await _all_rows(center)
    assert rows["host", "host.sensors", ""].value == SENSORS_UNAVAILABLE
    assert not any(key in {"host.sensor", "host.hardware_status"} for _, key, _ in rows)
    status = (await stored(center)).status
    assert status.state_last_error is None and status.state_last_warning is None


async def test_sync_with_sensors_disabled_makes_no_sensor_request(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    settings = require_settings().model_copy(
        update={"inventory_config_enabled": False, "inventory_state_sensors_enabled": False}
    )
    collector = _sensor_content(monkeypatch, [])
    await inventory.sync_inventory(settings)
    assert collector.RetrievePropertiesEx.call_count == 1
    rows = await _all_rows(center)
    assert rows["host", "host.overall_status", ""].value == {"status": "yellow"}
    assert not any(key.startswith("host.sensor") for _, key, _ in rows)
    assert (await stored(center)).status.state_last_error is None


async def test_sync_sensor_failure_is_a_warning_not_a_state_failure(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    settings = require_settings().model_copy(update={"inventory_config_enabled": False})
    _sensor_content(monkeypatch, [vmodl.query.InvalidProperty(name="runtime.healthSystemRuntime")])
    await inventory.sync_inventory(settings)
    saved = await stored(center)
    assert saved.status.state_last_error is None
    assert ("host", "host.boot") in saved.rows
    # 1 台だけの要求の失敗は、そのホストの失敗として持ち越す（次の回は後に回す）。
    assert "センサーを読めなかったホストが 1 台あり（InvalidProperty）" in saved.status.state_last_warning


# --- 追加の読み取りの分離（Issue #561 のレビュー 3-1・3-2） ---------------------------


async def test_sensors_are_read_after_config_and_logged(monkeypatch, caplog):
    center = await add_center()
    order = []
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    collector = _sensor_content(monkeypatch, [_health_page("green", 4500)])
    base = collector.RetrievePropertiesEx.side_effect

    def retrieve(**kwargs):
        (spec,) = kwargs["specSet"]
        order.append("sensors" if spec.propSet[0].pathSet == ["runtime.healthSystemRuntime"] else "state")
        return next(base)

    collector.RetrievePropertiesEx.side_effect = retrieve

    def read_config(*args, **kwargs):
        order.append("config")
        return config()

    monkeypatch.setattr(inventory, "read_inventory_config", read_config)
    with caplog.at_level(logging.INFO, logger=inventory.__name__):
        await inventory.sync_inventory(require_settings())
    assert order == ["state", "config", "sensors"]
    rows = await _all_rows(center)
    assert rows["host", "host.sensor", "id:0.32.0.1"].value["reading"] == 4500
    saved = await stored(center)
    assert saved.status.state_last_error is None and saved.status.config_last_error is None
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("inventory host read ")]
    assert re.fullmatch(
        rf"inventory host read vcenter_id={center.id} read=sensors elapsed_seconds=\d+\.\d "
        r"limit_seconds=\d+\.\d hosts=1 read_hosts=1 elements=1",
        line,
    ), line


async def test_vm_states_are_saved_when_the_second_sensor_page_waits_past_the_deadline(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    first = _health_page("green", 4500)
    first.token = "next"
    collector = _sensor_content(monkeypatch, [first])
    release = Event()

    def stalled(token):
        release.wait(5)
        return _health_page("green", 4500)

    collector.ContinueRetrievePropertiesEx.side_effect = stalled
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.5})
    try:
        await asyncio.wait_for(inventory.sync_inventory(settings), 5)
        saved = await stored(center)
        rows = await _all_rows(center)
        # 基本の観測（VM とホストの状態）は保存し、センサーのキーは持ち越す（初回なので行は無い）。
        assert rows["vm", "vm.power", ""].value == {"power_state": "poweredOn"}
        assert rows["host", "host.overall_status", ""].value == {"status": "yellow"}
        assert not any(key.startswith("host.sensor") for _, key, _ in rows)
        assert saved.status.state_last_error is None
        assert "ホストのセンサーの読み取りが時間内に終わらなかったため、前回の値を引き継ぎました。" in (
            saved.status.state_last_warning
        )
        # 構成はセンサーより前に読むので、失敗しない。
        assert saved.status.config_last_error is None
        assert saved.config == {("host", "host_build")}
        assert saved.status.last_error is None
    finally:
        release.set()
        await drain()


async def test_sensor_limit_is_twenty_percent_from_its_start_and_before_ninety_five_percent(monkeypatch):
    await add_center()
    seen = []

    class Recorder:
        name = "sensors"
        label = "ホストのセンサー"
        forget_key = None
        keys = ("host.sensors", "host.sensor", "host.hardware_status")

        def read(self, content, hosts, *, deadline):
            seen.append((list(hosts), deadline))
            return reader_module.SensorPages(hosts).outcome(complete=True)

    def base(content, **_):
        observation = states()
        host = observation.entities["host"]
        del host.values["host.sensors", ""]
        host.carry_over.add("host.sensors")
        return observation

    monkeypatch.setattr(inventory, "monotonic", lambda: 7.0)
    monkeypatch.setattr(inventory, "HostSensorRead", lambda **kwargs: Recorder())
    wire(monkeypatch, state_reader=base)
    await inventory.sync_inventory(
        require_settings().model_copy(update={"inventory_sync_timeout_seconds": 100})
    )
    # 状態の観測で接続中のホストだけを読む。
    assert seen == [(["host"], 7.0 + 100 * 0.2)]
    # 読み始めが遅く 2 割が 95% を超えるときは、95% で止める（保存の側が待つ期限の手前）。
    seen.clear()
    monkeypatch.setattr(inventory, "_HOST_READ_FRACTION", 2.0)
    await inventory.sync_inventory(
        require_settings().model_copy(update={"inventory_sync_timeout_seconds": 100})
    )
    assert seen == [(["host"], 7.0 + 100 * 0.95)]


async def test_sensors_start_from_hosts_not_read_last_time(monkeypatch):
    center = await add_center()
    seen = []
    real = inventory.HostSensorRead

    def capture(**kwargs):
        seen.append(dict(kwargs["last_read"]))
        return real(**kwargs)

    monkeypatch.setattr(inventory, "HostSensorRead", capture)
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    settings = require_settings().model_copy(update={"inventory_config_enabled": False})
    _sensor_content(monkeypatch, [_health_page("green", 4500)])
    await inventory.sync_inventory(settings)
    rows = await _all_rows(center)
    # 読めたホストの host.sensors の verified_at が、次の回の読む順に渡る。
    _sensor_content(monkeypatch, [_health_page("green", 4500)])
    await inventory.sync_inventory(settings)
    assert seen[0] == {}
    assert seen[1] == {"host": as_utc(rows["host", "host.sensors", ""].verified_at)}


async def test_vm_states_are_saved_when_config_and_sensors_run_up_to_the_deadline(monkeypatch):
    """構成が期限の近くまでかかり、センサーも止まった回: 基本の観測は保存し、センサーは持ち越す。

    保存の側は期限（1.0T）を過ぎてから保存するが、保存そのものは打ち切らない。
    """
    center = await add_center()
    release = Event()
    stall = False
    patch_values = {
        ("host.sensors", ""): {**SENSORS_UNAVAILABLE, "available": True, "numeric_sensors": 1},
        ("host.sensor", "fan/Fan 1"): {"name": "Fan 1", "type": "fan", "health": "green"},
    }

    class Sensors:
        name = "sensors"
        label = "ホストのセンサー"
        forget_key = None
        keys = ("host.sensors", "host.sensor", "host.hardware_status")

        def read(self, content, hosts, *, deadline):
            if stall:
                release.wait(5)
            return reader_module.HostReadOutcome(
                {
                    moid: reader_module.HostPatch(frozenset(self.keys), patch_values)
                    for moid in hosts
                },
                (),
                datetime.now(timezone.utc),
                len(hosts),
                1,
            )

    def base(content, **_):
        observation = states(start=datetime.now(timezone.utc), power="poweredOff" if stall else "poweredOn")
        host = observation.entities["host"]
        del host.values["host.sensors", ""]
        host.carry_over.add("host.sensors")
        return observation

    def slow_config(*args, **kwargs):
        if stall:
            # 構成に T の半分を使う（締め切り 0.8T まで 0.9 秒の余裕）。センサーはその後に始まり、
            # 期限を越える。
            sleep(1.5)
        return config()

    monkeypatch.setattr(inventory, "HostSensorRead", lambda **kwargs: Sensors())
    wire(monkeypatch, state_reader=base, config_reader=slow_config)
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 3})
    await asyncio.wait_for(inventory.sync_inventory(settings), 10)
    rows = await _all_rows(center)
    assert rows["host", "host.sensor", "fan/Fan 1"].value["health"] == "green"
    first_verified = rows["host", "host.sensor", "fan/Fan 1"].verified_at

    stall = True
    try:
        await asyncio.wait_for(inventory.sync_inventory(settings), 10)
        saved = await stored(center)
        rows = await _all_rows(center)
        # 基本の観測（VM の電源）は保存した。
        assert rows["vm", "vm.power", ""].value == {"power_state": "poweredOff"}
        assert saved.status.state_last_error is None
        # センサーは前回の値を持ち越し（verified_at は進まない）、警告を残す。
        assert rows["host", "host.sensor", "fan/Fan 1"].verified_at == first_verified
        assert "ホストのセンサーの読み取りが時間内に終わらなかったため、前回の値を引き継ぎました。" in (
            saved.status.state_last_warning
        )
        assert saved.status.config_last_error is None
    finally:
        release.set()
        await drain()



def two_host_base(content, **_):
    """接続中のホスト 2 台（h00・h01）が、センサーのキーをすべて持ち越す基本の観測。"""
    observation = states(start=datetime.now(timezone.utc))
    template = observation.entities.pop("host")
    for moid in ("h00", "h01"):
        values = {k: v for k, v in template.values.items() if k != ("host.sensors", "")}
        observation.entities[moid] = reader_module.ObservedEntity(
            "HostSystem", moid, values, carry_over={"host.sensors", "host.sensor", "host.hardware_status"}
        )
    return observation


async def test_a_host_that_failed_is_read_last_next_time(monkeypatch):
    """失敗したホストは次の回の先頭を塞がない（試した時刻で後に回す。プロセスの中だけで覚える）。"""
    await add_center()
    orders = []

    suspects = []

    class Recorder(reader_module.HostSensorRead):
        def read(self, content, hosts, *, deadline):
            order = self.order(hosts)
            orders.append(order)
            suspects.append(self.suspect)
            # 毎回、先頭のホストが失敗する（h00 が壊れている）。
            failed = ("h00",) if "h00" in order else ()
            return reader_module.HostReadOutcome(
                {}, (), datetime.now(timezone.utc), len(hosts), 0, failed=failed
            )

    monkeypatch.setattr(inventory, "_host_read_failures", {})
    monkeypatch.setattr(inventory, "HostSensorRead", Recorder)
    wire(monkeypatch, state_reader=two_host_base, objects={})
    await inventory.sync_inventory(require_settings())
    await inventory.sync_inventory(require_settings())
    assert orders == [["h00", "h01"], ["h01", "h00"]]
    assert suspects == [frozenset(), frozenset({"h00"})]


@pytest.mark.parametrize(
    "bad",
    [
        {("host.sensors", "x"): {"available": True}},  # 要素を持たないキーに要素
        {("host.sensor", ""): {"health": "green"}},  # 要素を持つキーに空の要素
        {("vm.power", ""): {"power_state": "poweredOn"}},  # ホストに無いキー
    ],
    ids=["element-on-plain-key", "empty-element", "not-a-host-key"],
)
async def test_an_invalid_host_read_is_skipped_with_a_warning(monkeypatch, bad):
    center = await add_center()

    class Bad:
        name = "bad"
        label = "誤った読み取り"
        forget_key = None
        keys = ("host.sensors", "host.sensor", "host.hardware_status")

        def read(self, content, hosts, *, deadline):
            keys = frozenset({key for key, _ in bad})
            return reader_module.HostReadOutcome(
                {moid: reader_module.HostPatch(keys, bad) for moid in hosts},
                (), datetime.now(timezone.utc), len(hosts), 0,
            )

    def base(content, **_):
        observation = states()
        host = observation.entities["host"]
        del host.values["host.sensors", ""]
        host.carry_over.add("host.sensors")
        return observation

    monkeypatch.setattr(inventory, "HostSensorRead", lambda **kwargs: Bad())
    wire(monkeypatch, state_reader=base)
    await inventory.sync_inventory(require_settings())
    saved = await stored(center)
    assert saved.status.state_last_error is None
    assert saved.rows["vm", "vm.power"].value == {"power_state": "poweredOn"}
    assert "誤った読み取りの結果を観測に合わせられませんでした" in saved.status.state_last_warning


async def test_cancelling_while_waiting_for_host_reads_still_saves_the_base_observation(monkeypatch):
    center = await add_center()
    release = Event()

    def slow_config(*args, **kwargs):
        release.wait(5)
        return config()

    def base(content, **_):
        observation = states()
        host = observation.entities["host"]
        del host.values["host.sensors", ""]
        host.carry_over.add("host.sensors")
        return observation

    wire(monkeypatch, state_reader=base, config_reader=slow_config)
    task = asyncio.create_task(
        inventory.sync_inventory(
            require_settings().model_copy(update={"inventory_sync_timeout_seconds": 3})
        )
    )
    try:
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        saved = await stored(center)
        # 受け取り済みの基本の観測は、短い時間に限って保存してから取り消しを伝える。
        assert saved.rows["vm", "vm.power"].value == {"power_state": "poweredOn"}
        assert saved.status.state_last_success_at is not None
        assert "停止のため" in saved.status.state_last_warning
    finally:
        release.set()
        await drain()


# --- ホストの時刻と NTP（Issue #565） -----------------------------------------------


def _time_page():
    info = vim.host.DateTimeInfo(
        ntpConfig=vim.host.NtpConfig(server=["ntp.example.com"]), systemClockProtocol="ntp"
    )
    service = vim.host.ServiceInfo(
        service=[
            vim.host.Service(key="ntpd", label="NTP", required=False, uninstallable=False,
                             running=True, policy="on")
        ]
    )
    return Obj(
        token=None,
        objects=[
            Obj(
                obj=vim.HostSystem("host"),
                propSet=[
                    Obj(name="configManager.dateTimeSystem", val=vim.host.DateTimeSystem("dts-host")),
                    Obj(name="config.dateTimeInfo", val=info),
                    Obj(name="config.service", val=service),
                ],
                missingSet=[],
            )
        ],
    )


def _clocks(monkeypatch, *, skew=0.0):
    calls = []

    def current_time(self):
        calls.append("CurrentTime")
        return datetime.now(timezone.utc)

    def query(self):
        calls.append(("QueryDateTime", self._moId))
        return datetime.now(timezone.utc) + timedelta(seconds=skew)

    monkeypatch.setattr(vim.ServiceInstance, "CurrentTime", current_time)
    monkeypatch.setattr(vim.host.DateTimeSystem, "QueryDateTime", query)
    return calls


async def test_time_is_read_last_after_config_and_sensors(monkeypatch, caplog):
    """止まりうる時刻の問い合わせ（QueryDateTime）を最後に読み、止まったときの巻き添えを時刻だけにする。"""
    center = await add_center()
    order = []
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    collector = _sensor_content(monkeypatch, [_health_page("green", 4500), _time_page()])
    base = collector.RetrievePropertiesEx.side_effect
    calls = _clocks(monkeypatch, skew=42.0)

    def retrieve(**kwargs):
        (spec,) = kwargs["specSet"]
        paths = spec.propSet[0].pathSet
        assert isinstance(paths, list)
        order.append(
            "sensors" if paths == ["runtime.healthSystemRuntime"]
            else "time" if "config.dateTimeInfo" in paths
            else "state"
        )
        return next(base)

    collector.RetrievePropertiesEx.side_effect = retrieve

    def read_config(*args, **kwargs):
        order.append("config")
        return config()

    monkeypatch.setattr(inventory, "read_inventory_config", read_config)
    settings = require_settings().model_copy(update={"inventory_state_time_enabled": True})
    with caplog.at_level(logging.INFO, logger=inventory.__name__):
        await inventory.sync_inventory(settings)
    assert order == ["state", "config", "sensors", "time"]
    assert calls == ["CurrentTime", ("QueryDateTime", "dts-host")]
    rows = await _all_rows(center)
    time_value = rows["host", "host.time", ""].value
    assert time_value["exceeds"] is True and 41 < time_value["skew_seconds"] < 43
    assert rows["host", "host.ntp", ""].value["servers"] == ["ntp.example.com"]
    assert rows["host", "host.sensor", "id:0.32.0.1"].value["reading"] == 4500
    saved = await stored(center)
    assert saved.status.state_last_error is None and saved.status.state_last_warning is None
    names = [
        re.search(r" read=(\w+) ", r.getMessage()).group(1)
        for r in caplog.records
        if r.getMessage().startswith("inventory host read ")
    ]
    assert names == ["sensors", "time"]


async def test_time_disabled_makes_no_time_request(monkeypatch):
    center = await add_center()
    wire(monkeypatch, state_reader=reader_module.read_entity_states)
    settings = require_settings().model_copy(
        update={"inventory_config_enabled": False, "inventory_state_sensors_enabled": False}
    )
    collector = _sensor_content(monkeypatch, [])
    calls = _clocks(monkeypatch)
    await inventory.sync_inventory(settings)
    assert collector.RetrievePropertiesEx.call_count == 1 and calls == []
    rows = await _all_rows(center)
    assert not any(key in ("host.time", "host.ntp") for _, key, _ in rows)
    assert (await stored(center)).status.state_last_error is None


async def test_host_read_limits_split_the_rest_so_sensors_cannot_starve_time(monkeypatch):
    """前の読み取り（センサー）が時間を使い切らないよう、0.95T までの残りを読み取りの数で等分した時間も
    上限にする。"""
    await add_center()
    seen = []

    def recorder(name, keys):
        class Recorder:
            label = name
            forget_key = None

            def read(self, content, hosts, *, deadline):
                seen.append((name, list(hosts), deadline))
                return reader_module.HostReadOutcome({}, (), datetime.now(timezone.utc), len(hosts), 0)

        Recorder.name = name
        Recorder.keys = keys
        return Recorder()

    def base(content, **_):
        observation = states()
        host = observation.entities["host"]
        for key in ("host.sensors", "host.time", "host.ntp"):
            del host.values[key, ""]
            host.carry_over.add(key)
        return observation

    monkeypatch.setattr(inventory, "monotonic", lambda: 7.0)
    monkeypatch.setattr(
        inventory, "HostTimeRead", lambda **kwargs: recorder("time", ("host.time", "host.ntp"))
    )
    monkeypatch.setattr(
        inventory,
        "HostSensorRead",
        lambda **kwargs: recorder("sensors", ("host.sensors", "host.sensor", "host.hardware_status")),
    )
    wire(monkeypatch, state_reader=base)
    settings = require_settings().model_copy(
        update={"inventory_sync_timeout_seconds": 100, "inventory_state_time_enabled": True}
    )
    await inventory.sync_inventory(settings)
    # 既定では 2 割（20 秒）が先に効く。
    assert seen == [("sensors", ["host"], 7.0 + 20), ("time", ["host"], 7.0 + 20)]
    seen.clear()
    # 2 割が大きいときは、センサーは 95 秒の半分まで、時刻は残り（時計が進まないので 95 秒）まで。
    monkeypatch.setattr(inventory, "_HOST_READ_FRACTION", 2.0)
    await inventory.sync_inventory(settings)
    assert seen == [("sensors", ["host"], 7.0 + 95 / 2), ("time", ["host"], 7.0 + 95)]


async def test_each_host_read_gets_the_hosts_that_carry_its_keys(monkeypatch):
    await add_center()
    seen = {}

    class Time(reader_module.HostTimeRead):
        def read(self, content, hosts, *, deadline):
            seen["time"] = list(hosts)
            return reader_module.HostReadOutcome({}, (), datetime.now(timezone.utc), len(hosts), 0)

    def base(content, **_):
        # センサーは読めた値があり（持ち越さない）、時刻だけを持ち越すホスト。
        observation = states()
        host = observation.entities["host"]
        for key in ("host.time", "host.ntp"):
            del host.values[key, ""]
            host.carry_over.add(key)
        return observation

    sensors = Mock()
    sensors.name = "sensors"
    sensors.keys = ("host.sensors", "host.sensor", "host.hardware_status")
    monkeypatch.setattr(inventory, "HostTimeRead", Time)
    monkeypatch.setattr(inventory, "HostSensorRead", lambda **kwargs: sensors)
    wire(monkeypatch, state_reader=base)
    await inventory.sync_inventory(
        require_settings().model_copy(update={"inventory_state_time_enabled": True})
    )
    assert seen == {"time": ["host"]}
    sensors.read.assert_not_called()


async def test_a_slow_or_failed_time_host_is_read_last_next_time(monkeypatch):
    await add_center()
    suspects = []

    class Recorder(reader_module.HostTimeRead):
        def read(self, content, hosts, *, deadline):
            suspects.append((self.suspect, self.threshold_seconds, self.order(hosts)))
            return reader_module.HostReadOutcome(
                {}, (), datetime.now(timezone.utc), len(hosts), 0, failed=("h01",), deferred=("h00",)
            )

    def base(content, **_):
        observation = two_host_base(content)
        for entity in observation.entities.values():
            if entity.entity_type == "HostSystem":
                for key in ("host.time", "host.ntp"):
                    entity.values.pop((key, ""), None)
                    entity.carry_over.add(key)
        return observation

    monkeypatch.setattr(inventory, "_host_read_failures", {})
    monkeypatch.setattr(inventory, "HostTimeRead", Recorder)
    wire(monkeypatch, state_reader=base, objects={})
    settings = require_settings().model_copy(
        update={
            "inventory_state_time_enabled": True,
            "inventory_state_sensors_enabled": False,
            "inventory_state_time_skew_seconds": 12,
        }
    )
    await inventory.sync_inventory(settings)
    await inventory.sync_inventory(settings)
    assert suspects[0] == (frozenset(), 12, ["h00", "h01"])
    assert suspects[1][0] == frozenset({"h00", "h01"})
    # センサーの失敗の記憶とは分ける。
    assert set(inventory._host_read_failures) == {(next(iter(inventory._host_read_failures))[0], "time")}


async def test_remembered_failures_are_forgotten_when_read_or_old(monkeypatch):
    """失敗したホストは、読めたら忘れ、最後に失敗してから一定の時間が過ぎても忘れる。"""
    center = await add_center()
    now = datetime.now(timezone.utc)
    old = now - inventory.HOST_READ_SUSPECT_TTL - timedelta(minutes=1)
    monkeypatch.setattr(
        inventory,
        "_host_read_failures",
        {(center.id, "sensors"): {"old": old, "new": now, "read": now}},
    )
    inventory._remember_host_read_failures(
        center.id,
        "sensors",
        reader_module.HostReadOutcome(
            {"read": reader_module.HostPatch(frozenset(), {})}, (), now, 3, 0
        ),
    )
    (read,) = await inventory._host_reads(require_settings(), center.id)
    assert read.suspect == frozenset({"new"})
    assert inventory._host_read_failures[center.id, "sensors"] == {"new": now}


async def test_remembered_time_failures_are_forgotten_separately_from_sensors(monkeypatch):
    """時刻の失敗・遅かったホストの記憶にも 1 時間の忘却が効き、センサーの記憶とは混ざらない。"""
    center = await add_center()
    now = datetime.now(timezone.utc)
    old = now - inventory.HOST_READ_SUSPECT_TTL - timedelta(minutes=1)
    monkeypatch.setattr(
        inventory,
        "_host_read_failures",
        {(center.id, "time"): {"old": old, "slow": now}, (center.id, "sensors"): {"s": now}},
    )
    settings = require_settings().model_copy(
        update={"inventory_state_time_enabled": True, "inventory_state_sensors_enabled": False}
    )
    (read,) = await inventory._host_reads(settings, center.id)
    assert read.name == "time" and read.suspect == frozenset({"slow"})
    assert inventory._host_read_failures[center.id, "time"] == {"slow": now}
    assert inventory._host_read_failures[center.id, "sensors"] == {"s": now}


# --- 証明書とライセンスの期限（Issue #565 の 2 つ目の PR） -------------------------------


async def test_host_reads_order_puts_stall_prone_time_last():
    """センサー → 証明書 → vCenter（ライセンス）→ 時刻。止まりやすい QueryDateTime を最後に置く。"""
    center = await add_center()
    settings = require_settings().model_copy(
        update={"inventory_state_time_enabled": True, "inventory_state_expiry_enabled": True}
    )
    reads = await inventory._host_reads(settings, center.id)
    assert [read.name for read in reads] == ["sensors", "certificate", "vcenter", "time"]
    assert [reader_module.is_vcenter_read(read) for read in reads] == [False, False, True, False]
    off = await inventory._host_reads(
        settings.model_copy(update={"inventory_state_expiry_enabled": False}), center.id
    )
    assert [read.name for read in off] == ["sensors", "time"]


def _recorder(seen, name, keys, *, scope=None):
    class Recorder:
        label = name
        forget_key = None

        def read(self, content, targets, *, deadline):
            seen.append((name, targets if isinstance(targets, dict) else list(targets), deadline))
            return reader_module.HostReadOutcome({}, (), datetime.now(timezone.utc), len(targets), 0)

    Recorder.name = name
    Recorder.keys = keys
    if scope is not None:
        Recorder.scope = scope
    return Recorder()


def _carry_extras(content, **_):
    observation = states()
    host = observation.entities["host"]
    for key in ("host.sensors", "host.time", "host.ntp"):
        del host.values[key, ""]
        host.carry_over.add(key)
    observation.entities[reader_module.VCENTER_MOID] = reader_module.ObservedEntity(
        "ServiceInstance", None, carry_over=set(reader_module.VCENTER_KEYS)
    )
    return observation


def _four_reads(monkeypatch, seen):
    monkeypatch.setattr(
        inventory, "HostSensorRead",
        lambda **kwargs: _recorder(seen, "sensors", ("host.sensors", "host.sensor", "host.hardware_status")),
    )
    monkeypatch.setattr(
        inventory, "HostCertificateRead", lambda **kwargs: _recorder(seen, "certificate", ("host.certificate",))
    )
    monkeypatch.setattr(
        inventory, "VCenterRead",
        lambda **kwargs: _recorder(seen, "vcenter", reader_module.VCENTER_KEYS, scope="vcenter"),
    )
    monkeypatch.setattr(
        inventory, "HostTimeRead", lambda **kwargs: _recorder(seen, "time", ("host.time", "host.ntp"))
    )


async def test_four_host_read_limits_still_split_the_rest_equally(monkeypatch):
    """読み取りが 4 つでも、上限は min(読み始め + 0.2T, 読み始め + 残り ÷ まだ読んでいない数, 0.95T)。"""
    await add_center()
    seen = []
    _four_reads(monkeypatch, seen)
    now = [7.0]
    monkeypatch.setattr(inventory, "monotonic", lambda: now[0])
    wire(monkeypatch, state_reader=_carry_extras)
    settings = require_settings().model_copy(
        update={
            "inventory_sync_timeout_seconds": 100,
            "inventory_state_time_enabled": True,
            "inventory_state_expiry_enabled": True,
        }
    )
    await inventory.sync_inventory(settings)
    # 既定では 2 割（20 秒）が先に効く。vCenter の読み取りには、関係の観測の moid と種類を渡す。
    assert seen == [
        ("sensors", ["host"], 27.0),
        ("certificate", ["host"], 27.0),
        ("vcenter", {"vm": "VirtualMachine", "host": "HostSystem"}, 27.0),
        ("time", ["host"], 27.0),
    ]
    seen.clear()
    # 2 割が大きいときは、95 秒を 4・3・2・1 で割る（時計が進まないので）。
    monkeypatch.setattr(inventory, "_HOST_READ_FRACTION", 2.0)
    await inventory.sync_inventory(settings)
    assert [deadline for _, _, deadline in seen] == [7 + 95 / 4, 7 + 95 / 3, 7 + 95 / 2, 7 + 95]
    seen.clear()
    # 構成が 0.8T（80 秒）まで使った回は、残り 15 秒を等分する（センサー 3.75 秒、時刻は 0.95T まで）。
    monkeypatch.setattr(inventory, "_HOST_READ_FRACTION", 0.2)

    def slow_config(*args, **kwargs):
        now[0] = 87.0
        return config()

    monkeypatch.setattr(inventory, "read_inventory_config", slow_config)
    now[0] = 7.0
    await inventory.sync_inventory(settings)
    assert [deadline for _, _, deadline in seen] == [87 + 15 / 4, 87 + 15 / 3, 87 + 15 / 2, 102.0]


async def test_vcenter_read_runs_without_connected_hosts(monkeypatch):
    """接続中のホストが 0 台の vCenter でも、vCenter 単位の読み取りはする。"""
    await add_center()
    seen = []
    _four_reads(monkeypatch, seen)

    def base(content, **_):
        observation = _carry_extras(content)
        del observation.entities["host"]
        return observation

    wire(monkeypatch, state_reader=base, objects={"vm": OBJECTS["vm"]})
    await inventory.sync_inventory(
        require_settings().model_copy(update={"inventory_state_expiry_enabled": True})
    )
    assert [name for name, _, _ in seen] == ["vcenter"]


async def test_sync_saves_certificate_and_license_rows_with_the_vcenter_name(monkeypatch):
    center = await add_center("vc-name")
    until = datetime(2027, 1, 1, tzinfo=timezone.utc)

    class Certificates(reader_module.HostCertificateRead):
        def read(self, content, hosts, *, deadline):
            values = {("host.certificate", ""): {"not_after": "2027-01-01T00:00:00Z", "status": "good"}}
            return reader_module.HostReadOutcome(
                {"host": reader_module.HostPatch(frozenset({"host.certificate"}), values)},
                (), datetime.now(timezone.utc), 1, 0,
            )

    class Licenses(reader_module.VCenterRead):
        def read(self, content, entities, *, deadline):
            values = {
                ("vcenter.license", "host"): {"license_name": "Evaluation Mode", "edition_key": "eval",
                                              "evaluation": True, "target": "host", "entity_name": "esx",
                                              "expires_at": reader_module.utc_text(until), "expiration": "date"},
                ("vcenter.licenses", ""): {"assignments": 1},
            }
            return reader_module.HostReadOutcome(
                {reader_module.VCENTER_MOID: reader_module.HostPatch(
                    frozenset({"vcenter.license", "vcenter.licenses"}), values)},
                ("vCenter の TLS の証明書を読めませんでした（テスト）。",), datetime.now(timezone.utc), 1, 1,
            )

    monkeypatch.setattr(inventory, "HostCertificateRead", Certificates)
    monkeypatch.setattr(inventory, "VCenterRead", Licenses)

    def base(content, **_):
        observation = states()
        observation.entities[reader_module.VCENTER_MOID] = reader_module.ObservedEntity(
            "ServiceInstance", None, carry_over=set(reader_module.VCENTER_KEYS)
        )
        return observation

    wire(monkeypatch, state_reader=base)
    settings = require_settings().model_copy(
        update={"inventory_state_expiry_enabled": True, "inventory_state_sensors_enabled": False}
    )
    await inventory.sync_inventory(settings)
    rows = await _all_rows(center)
    assert rows["host", "host.certificate", ""].value["not_after"] == "2027-01-01T00:00:00Z"
    lic = rows[reader_module.VCENTER_MOID, "vcenter.license", "host"]
    assert lic.entity_type == "ServiceInstance" and lic.entity_name == "vc-name"
    assert (reader_module.VCENTER_MOID, "vcenter.certificate", "") not in rows
    saved = await stored(center)
    assert "TLS" in saved.status.state_last_warning
    assert saved.status.state_object_count == 2

    # 無効にした回は読まず、記録した行を残す（持ち越し）。
    monkeypatch.setattr(inventory, "HostCertificateRead", Mock(side_effect=AssertionError))
    monkeypatch.setattr(inventory, "VCenterRead", Mock(side_effect=AssertionError))
    await inventory.sync_inventory(settings.model_copy(update={"inventory_state_expiry_enabled": False}))
    kept = await _all_rows(center)
    assert kept["host", "host.certificate", ""].verified_at == rows["host", "host.certificate", ""].verified_at
    assert (reader_module.VCENTER_MOID, "vcenter.license", "host") in kept


async def test_vcenter_read_with_a_host_key_is_dropped_with_a_warning(monkeypatch):
    """vCenter の読み取りがホストのキーを返したら、その読み取りだけを外して警告にする。"""
    center = await add_center()

    class Broken(reader_module.VCenterRead):
        def read(self, content, entities, *, deadline):
            values = {("host.certificate", ""): {"not_after": None, "status": "good"}}
            return reader_module.HostReadOutcome(
                {reader_module.VCENTER_MOID: reader_module.HostPatch(frozenset({"host.certificate"}), values)},
                (), datetime.now(timezone.utc), 1, 0,
            )

    monkeypatch.setattr(inventory, "VCenterRead", Broken)
    monkeypatch.setattr(inventory, "HostCertificateRead", lambda **kwargs: _recorder([], "certificate", ("host.certificate",)))
    wire(monkeypatch, state_reader=_carry_extras)
    await inventory.sync_inventory(
        require_settings().model_copy(update={"inventory_state_expiry_enabled": True,
                                              "inventory_state_sensors_enabled": False})
    )
    saved = await stored(center)
    assert saved.status.state_last_error is None
    assert "合わせられませんでした" in saved.status.state_last_warning
