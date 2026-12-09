"""VM とホストの状態の保存・保持期間・収集の状態を試験する（Issue #564 の PR C）。"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.config_values import value_hash
from vcenter_event_assistant.collectors.entity_state import (
    EntityStateReadTimeout,
    normalize_health_runtime,
)
from vcenter_event_assistant.db.models import (
    InventoryConfigDiff,
    InventoryConfigState,
    InventoryEntityState,
    InventoryEntityStateChange,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.jobs.scheduler import purge_retention
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services.entity_state import (
    ENTITY_STATE_RULES,
    EntityStateObservation,
    ObservedEntity,
    StateKeyRule,
    _fit,
    apply_entity_states,
    persist_entity_states,
)
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings

T0 = datetime(2026, 12, 8, tzinfo=timezone.utc)
T1 = T0 + timedelta(minutes=10)
T2 = T1 + timedelta(minutes=10)
T3 = T2 + timedelta(minutes=10)
BOOT = "2026-12-01T03:00:00Z"
SENSORS_UNAVAILABLE = {
    "available": False,
    "runtime": True,
    "numeric_sensors": 0,
    "hardware_elements": None,
    "dropped": 0,
    "non_hardware_sensors": 0,
}


async def add_center(name="test"):
    async with session_scope() as session:
        center = VCenter(name=name, host="vc.example", username="test", password="test")
        session.add(center)
    return center


def vm(power="poweredOn", *, snapshots=0, name="vm", carry=(), extra=None):
    values = {
        ("vm.power", ""): {"power_state": power},
        ("vm.tools", ""): {"running": "guestToolsRunning", "version": "guestToolsCurrent"},
        ("vm.heartbeat", ""): {"status": "green"},
        ("vm.snapshots", ""): {"count": snapshots, "oldest_created_at": None},
    }
    values.update(extra or {})
    for key in carry:
        values.pop((key, ""), None)
    return ObservedEntity("VirtualMachine", name, values, set(carry))


TIME_OK = {
    "skew_seconds": 0.06, "round_trip_seconds": 0.05, "uncertainty_seconds": 0.03,
    "exceeds": False, "threshold_seconds": 30,
}
NTP_OK = {
    "protocol": "ntp", "servers": ["ntp.example.com"], "server_count": 1,
    "running": True, "policy": "on", "ptp_running": None,
}


def host(boot=BOOT, *, maintenance=False, connection="connected", carry=(), sensors=None, certificate=None):
    values = {
        ("host.boot", ""): {"boot_time": boot},
        ("host.maintenance", ""): {"in_maintenance": maintenance},
        ("host.connection", ""): {"connection_state": connection},
        ("host.overall_status", ""): {"status": "green"},
        ("host.sensors", ""): SENSORS_UNAVAILABLE,
        ("host.time", ""): TIME_OK,
        ("host.ntp", ""): NTP_OK,
    }
    values.update(sensors or {})
    # 証明書（Issue #565）は、渡したときだけ値にし、ほかは持ち越す（行の数を変えない）。
    carried = set(carry)
    if certificate is not None:
        values["host.certificate", ""] = certificate
    else:
        carried.add("host.certificate")
    for key in carry:
        values.pop((key, ""), None)
        for value_key in [k for k in values if k[0] == key]:
            values.pop(value_key)
    return ObservedEntity("HostSystem", "esx", values, carried)


def observe(start, entities, *, instance="instance", end=None, warnings=()):
    return EntityStateObservation(
        instance,
        start,
        end or start + timedelta(seconds=1),
        entities,
        list(warnings),
    )


async def save(center, observation):
    async with session_scope() as session:
        await persist_entity_states(session, center.id, observation)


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
        status = await session.get(InventorySyncState, center.id)
        return (
            {(row.moid, row.key, row.element): row for row in rows},
            list(changes),
            status,
        )


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_first_sync_and_new_vm_create_rows_without_changes(incident_db):
    center = await add_center()
    await save(center, observe(T0, {"vm-1": vm(), "host-1": host()}))
    rows, changes, status = await stored(center)
    # VM の 4 キーと、ホストの 7 キー（センサーの要素は無い。時刻と NTP を含む）。
    assert len(rows) == 11 and changes == []
    assert rows[("vm-1", "vm.power", "")].value == {"power_state": "poweredOn"}
    assert rows[("vm-1", "vm.power", "")].entity_type == "VirtualMachine"
    assert all(as_utc(row.verified_at) == T0 and not row.truncated for row in rows.values())
    assert status.state_instance_uuid == "instance"
    assert as_utc(status.state_first_success_at) == T0 + timedelta(seconds=1)
    assert as_utc(status.state_last_started_at) == T0
    assert status.state_object_count == 2

    await save(center, observe(T1, {"vm-1": vm(), "vm-2": vm(), "host-1": host()}))
    rows, changes, _ = await stored(center)
    assert len(rows) == 15 and changes == []
    assert as_utc(rows[("vm-2", "vm.power", "")].verified_at) == T1
    assert as_utc(rows[("vm-1", "vm.power", "")].verified_at) == T1


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_changed_value_writes_one_change_and_same_value_writes_none(incident_db):
    center = await add_center()
    await save(center, observe(T0, {"vm-1": vm(snapshots=1)}))
    await save(center, observe(T1, {"vm-1": vm(snapshots=1)}))
    rows, changes, _ = await stored(center)
    assert changes == []
    assert len(rows) == 4

    # 最後のスナップショットを消すと 1 から 0 への変化が残る（3.3）。
    await save(center, observe(T2, {"vm-1": vm(snapshots=0, name="renamed")}, end=T2 + timedelta(seconds=5)))
    rows, (change,), _ = await stored(center)
    assert (change.moid, change.key, change.element, change.kind) == ("vm-1", "vm.snapshots", "", "change")
    assert json.loads(change.old_value) == {"count": 1, "oldest_created_at": None}
    assert json.loads(change.new_value) == {"count": 0, "oldest_created_at": None}
    assert as_utc(change.changed_after) == T1
    assert as_utc(change.observed_at) == T2 + timedelta(seconds=5)
    assert change.occurred_at is None and change.truncated is False
    assert (change.entity_type, change.entity_name) == ("VirtualMachine", "renamed")
    assert rows[("vm-1", "vm.snapshots", "")].value["count"] == 0
    assert rows[("vm-1", "vm.power", "")].entity_name == "renamed"


async def test_carried_over_key_keeps_value_and_verified_at_until_read_again():
    center = await add_center()
    await save(center, observe(T0, {"vm-1": vm()}))
    await save(center, observe(T1, {"vm-1": vm(carry=("vm.heartbeat",))}))
    rows, changes, _ = await stored(center)
    assert changes == []
    assert as_utc(rows[("vm-1", "vm.heartbeat", "")].verified_at) == T0
    assert as_utc(rows[("vm-1", "vm.power", "")].verified_at) == T1

    await save(
        center,
        observe(T2, {"vm-1": vm(extra={("vm.heartbeat", ""): {"status": "red"}})}),
    )
    _, (change,), _ = await stored(center)
    assert change.key == "vm.heartbeat"
    # 再び読めた回の変化の幅は、持ち越しの前に確かめた時刻から始まる（3.3）。
    assert as_utc(change.changed_after) == T0


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_disconnected_host_boot_is_carried_and_reboot_after_reconnect(incident_db):
    center = await add_center()
    await save(center, observe(T0, {"host-1": host()}))
    await save(
        center,
        observe(T1, {"host-1": host(connection="notResponding", carry=("host.boot", "host.maintenance"))}),
    )
    rows, changes, _ = await stored(center)
    assert changes == []  # host.connection は履歴に残さない
    assert rows[("host-1", "host.connection", "")].value == {"connection_state": "notResponding"}
    assert as_utc(rows[("host-1", "host.boot", "")].verified_at) == T0

    await save(center, observe(T2, {"host-1": host(boot="2026-12-08T00:15:00Z")}))
    rows, (change,), _ = await stored(center)
    assert change.kind == "reboot" and change.key == "host.boot"
    assert as_utc(change.occurred_at) == datetime(2026, 12, 8, 0, 15, tzinfo=timezone.utc)
    assert as_utc(change.changed_after) == T0
    assert json.loads(change.new_value) == {"boot_time": "2026-12-08T00:15:00Z"}
    assert rows[("host-1", "host.boot", "")].value == {"boot_time": "2026-12-08T00:15:00Z"}


@pytest.mark.parametrize(
    ("seconds", "reboot"), [(59, False), (60, True), (61, True), (-59, False)]
)
async def test_boot_time_within_sixty_seconds_is_not_a_change(seconds, reboot):
    center = await add_center()
    await save(center, observe(T0, {"host-1": host()}))
    moved = datetime(2026, 12, 1, 3, tzinfo=timezone.utc) + timedelta(seconds=seconds)
    await save(center, observe(T1, {"host-1": host(boot=moved.isoformat().replace("+00:00", "Z"))}))
    rows, changes, status = await stored(center)
    row = rows[("host-1", "host.boot", "")]
    assert as_utc(row.verified_at) == T1
    if reboot:
        (change,) = changes
        assert change.kind == "reboot" and as_utc(change.occurred_at) == moved
        assert row.value == {"boot_time": moved.isoformat().replace("+00:00", "Z")}
    else:
        assert changes == []
        assert row.value == {"boot_time": BOOT}
        assert status.state_last_warning is None


async def test_boot_time_going_back_replaces_value_without_a_change_and_warns():
    center = await add_center()
    await save(center, observe(T0, {"host-1": host()}))
    await save(center, observe(T1, {"host-1": host(boot="2026-12-01T02:00:00Z")}))
    rows, changes, status = await stored(center)
    assert changes == []
    assert rows[("host-1", "host.boot", "")].value == {"boot_time": "2026-12-01T02:00:00Z"}
    assert "起動時刻" in status.state_last_warning
    assert as_utc(status.state_last_warning_at) == T1 + timedelta(seconds=1)


async def test_unknown_boot_time_falls_back_to_a_plain_change():
    center = await add_center()
    await save(center, observe(T0, {"host-1": host(boot=None)}))
    await save(center, observe(T1, {"host-1": host()}))
    _, (change,), _ = await stored(center)
    assert change.kind == "change" and change.occurred_at is None


async def test_vm_power_and_maintenance_are_kept_in_history():
    center = await add_center()
    await save(center, observe(T0, {"vm-1": vm(), "host-1": host()}))
    await save(center, observe(T1, {"vm-1": vm("poweredOff"), "host-1": host(maintenance=True)}))
    _, changes, _ = await stored(center)
    assert sorted(change.key for change in changes) == ["host.maintenance", "vm.power"]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_vanished_element_is_removed_and_recorded_for_history_keys(incident_db):
    center = await add_center()
    rules = {
        "test.sensor": StateKeyRule(elements=True),
        "test.quiet": StateKeyRule(elements=True, history=False),
    }

    def entity(*elements):
        values = {}
        for element in elements:
            values[("test.sensor", element)] = {"health": "green"}
            values[("test.quiet", element)] = {"reading": 1}
        return ObservedEntity("HostSystem", "esx", values)

    async def apply(start, entities):
        async with session_scope() as session:
            return await apply_entity_states(
                session, center.id, observe(start, entities), rules, reset=False
            )

    await apply(T0, {"host-1": entity("a", "b")})
    await apply(T1, {"host-1": entity("a")})
    rows, (removed,), _ = await stored(center)
    assert set(rows) == {("host-1", "test.sensor", "a"), ("host-1", "test.quiet", "a")}
    assert (removed.key, removed.element, removed.kind) == ("test.sensor", "b", "removed")
    assert json.loads(removed.old_value) == {"health": "green"}
    assert removed.new_value is None
    assert as_utc(removed.changed_after) == T0

    # 対象が持ち越しなら、要素が見えなくても消さない。
    held = ObservedEntity("HostSystem", "esx", {}, {"test.sensor", "test.quiet"})
    await apply(T2, {"host-1": held})
    rows, changes, _ = await stored(center)
    assert len(rows) == 2 and len(changes) == 1

    # 対象そのものが見えなくなったら、行だけを消す。
    await apply(T3, {})
    rows, changes, _ = await stored(center)
    assert rows == {} and len(changes) == 1


# --- 保存の範囲（moids。Issue #562 の PR E2a） ---

SCOPED_RULES = {"test.path": StateKeyRule(elements=True, removal_summary_over=2)}


def _paths(*elements, state="active"):
    return ObservedEntity(
        "HostSystem", "esx", {("test.path", element): {"state": state} for element in elements}
    )


async def _apply_scoped(center, start, entities, *, moids=None, reset=False):
    async with session_scope() as session:
        if moids is None:
            return await apply_entity_states(
                session, center.id, observe(start, entities), SCOPED_RULES, reset=reset
            )
        return await apply_entity_states(
            session, center.id, observe(start, entities), SCOPED_RULES, reset=reset, moids=moids
        )


def _row_snapshot(rows, moid):
    return {
        key: (row.value, row.value_hash, as_utc(row.verified_at), row.entity_name)
        for key, row in rows.items()
        if key[0] == moid
    }


def _change_snapshot(changes, moid):
    return [
        (c.id, c.kind, c.element, c.old_value, c.new_value, as_utc(c.observed_at))
        for c in changes
        if c.moid == moid
    ]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_without_scope_rows_of_hosts_missing_from_the_observation_are_deleted(incident_db):
    # 範囲を渡さない既存の呼び出し（関係・構成・状態・マウント・NFS）の挙動を固定する。
    center = await add_center()
    await _apply_scoped(center, T0, {"host-1": _paths("a"), "host-2": _paths("b")})
    await _apply_scoped(center, T1, {"host-1": _paths("a")})
    rows, changes, _ = await stored(center)
    assert set(rows) == {("host-1", "test.path", "a")}
    assert changes == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_scope_leaves_rows_changes_and_summaries_outside_untouched(incident_db):
    center = await add_center()
    await _apply_scoped(
        center, T0, {"host-1": _paths("a", "b"), "host-2": _paths("a", "b", "c", "d")}
    )
    # host-2 は 3 つの要素が消えて要約の行、残った a は状態が変わって変化の行になる。
    await _apply_scoped(center, T1, {"host-1": _paths("a", "b"), "host-2": _paths("a", state="dead")})
    rows, changes, _ = await stored(center)
    assert sorted(c.kind for c in changes if c.moid == "host-2") == ["change", "summary"]
    before_rows = _row_snapshot(rows, "host-2")
    before_changes = _change_snapshot(changes, "host-2")

    # host-1 だけを範囲にした観測。host-2 は観測に無いが、範囲の外なので消さない。
    await _apply_scoped(center, T2, {"host-1": _paths("a")}, moids={"host-1"})
    rows, changes, _ = await stored(center)
    assert _row_snapshot(rows, "host-2") == before_rows
    assert _change_snapshot(changes, "host-2") == before_changes
    # 範囲の中で消えた要素は removed になる。
    assert set(rows) - set(before_rows) == {("host-1", "test.path", "a")}
    (removed,) = [c for c in changes if c.moid == "host-1"]
    assert (removed.kind, removed.element, removed.new_value) == ("removed", "b", None)
    assert as_utc(removed.changed_after) == T1


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_scope_member_missing_from_the_observation_is_deleted_without_changes(incident_db):
    # 範囲に入れて観測に入れない対象（インベントリから消えたホスト）は、行だけを消す。
    center = await add_center()
    await _apply_scoped(center, T0, {"host-1": _paths("a"), "host-2": _paths("b"), "host-3": _paths("c")})
    await _apply_scoped(center, T1, {"host-1": _paths("a")}, moids={"host-1", "host-2"})
    rows, changes, _ = await stored(center)
    assert set(rows) == {("host-1", "test.path", "a"), ("host-3", "test.path", "c")}
    assert changes == []


async def test_scope_rejects_entities_outside_it():
    center = await add_center()
    with pytest.raises(ValueError, match="範囲"):
        await _apply_scoped(center, T0, {"host-1": _paths("a")}, moids={"host-2"})


async def test_scope_loads_more_hosts_than_one_batch():
    center = await add_center()
    hosts = {f"host-{i}": _paths("a") for i in range(1100)}
    await _apply_scoped(center, T0, hosts)
    hosts = {moid: _paths("a", state="dead") for moid in hosts}
    result = await _apply_scoped(center, T1, hosts, moids=set(hosts))
    assert result.changed["test.path"] == 1100


async def test_reset_with_scope_deletes_every_row_of_the_keys():
    # vCenter の入れ替わり（reset）は範囲によらず、渡した規則のキーの行をすべて消す。
    center = await add_center()
    await _foreign_rows(center)
    await _apply_scoped(center, T0, {"host-1": _paths("a"), "host-2": _paths("b")})
    await _apply_scoped(center, T1, {"host-1": _paths("a")}, moids={"host-1"}, reset=True)
    rows, changes, _ = await stored(center)
    assert set(rows) == {("host-1", "test.path", "a"), ("host-1", "storage.lun", "naa.1")}
    assert changes == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_keep_unseen_leaves_unobserved_elements_and_others_still_remove(incident_db):
    # light の観測（Issue #562 の PR E2b）: 観測に無い要素を消さず、要約の行も書かない。
    # keep_unseen を持たない対象は、同じ呼び出しの中でも今までどおり removed になる。
    center = await add_center()
    await _apply_scoped(center, T0, {"host-1": _paths("a", "b", "c", "d"), "host-2": _paths("a", "b")})
    rows, _, _ = await stored(center)
    before = {key: row.verified_at for key, row in rows.items() if key[1:] != ("test.path", "a")}

    light = _paths("a", state="dead")
    light.keep_unseen = {"test.path"}
    await _apply_scoped(center, T1, {"host-1": light, "host-2": _paths("a")}, moids={"host-1", "host-2"})
    rows, changes, _ = await stored(center)
    assert {key for key in rows if key[0] == "host-1"} == {("host-1", "test.path", e) for e in "abcd"}
    for element in "bcd":
        key = ("host-1", "test.path", element)
        assert rows[key].verified_at == before[key]
    assert as_utc(rows["host-1", "test.path", "a"].verified_at) == T1
    assert sorted((c.moid, c.kind, c.element) for c in changes) == [
        ("host-1", "change", "a"),
        ("host-2", "removed", "b"),
    ]


def test_keep_unseen_defaults_to_empty():
    assert ObservedEntity("HostSystem", "esx").keep_unseen == set()


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_value_over_the_key_limit_is_summarized_and_change_text_is_cut(incident_db):
    center = await add_center()
    rules = {
        "test.big": StateKeyRule(
            elements=True,
            max_value_bytes=16 * 1024,
            summarize=lambda value: {"path_count": len(value["paths"])},
        ),
        "test.small": StateKeyRule(),
    }

    async def apply(start, big, small):
        entity = ObservedEntity(
            "HostSystem",
            "esx",
            {("test.big", "lun"): {"paths": big}, ("test.small", ""): {"text": small}},
        )
        async with session_scope() as session:
            await apply_entity_states(
                session, center.id, observe(start, {"host-1": entity}), rules, reset=False
            )

    await apply(T0, ["p" * 100] * 10, "a")
    rows, _, _ = await stored(center)
    assert rows[("host-1", "test.big", "lun")].truncated is False

    huge = ["p" * 100] * 200  # 20 KB を超える
    await apply(T1, huge, "b" * 2000)
    rows, changes, _ = await stored(center)
    big = rows[("host-1", "test.big", "lun")]
    assert big.truncated is True and big.value == {"path_count": 200}
    small = rows[("host-1", "test.small", "")]
    # 1,024 バイトの上限は既定の要約に置き換わる。今の値の JSON は切り詰めない。
    assert small.truncated is True
    assert small.value == {
        "truncated": True,
        "bytes": len(json.dumps({"text": "b" * 2000}, separators=(",", ":"))),
        "hash": value_hash({"text": "b" * 2000})[:16],
    }
    assert small.value_hash == value_hash({"text": "b" * 2000})
    by_key = {change.key: change for change in changes}
    assert by_key["test.big"].truncated is True
    assert json.loads(by_key["test.big"].new_value) == {"path_count": 200}
    assert by_key["test.small"].truncated is True
    assert len(by_key["test.small"].new_value) <= 1024

    # 要約の中身が変わっても、元の値のハッシュで変化に気づく。
    await apply(T2, huge[:-1] + ["q" * 100], "b" * 2000)
    _, changes, _ = await stored(center)
    assert [change.key for change in changes].count("test.big") == 2

    await apply(T3, ["p"], "c")
    rows, _, _ = await stored(center)
    assert rows[("host-1", "test.big", "lun")].truncated is False
    assert rows[("host-1", "test.big", "lun")].value == {"paths": ["p"]}
    assert rows[("host-1", "test.small", "")].truncated is False


async def test_raising_the_key_limit_restores_the_full_value_without_a_change():
    center = await add_center()
    entity = ObservedEntity("HostSystem", "esx", {("test.big", ""): {"text": "a" * 2000}})
    for t, limit in ((T0, 1024), (T1, 16 * 1024)):
        async with session_scope() as session:
            await apply_entity_states(
                session,
                center.id,
                observe(t, {"host-1": entity}),
                {"test.big": StateKeyRule(max_value_bytes=limit)},
                reset=False,
            )
    rows, changes, _ = await stored(center)
    row = rows[("host-1", "test.big", "")]
    assert row.truncated is False and row.value == {"text": "a" * 2000}
    assert changes == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_long_element_is_replaced_with_the_hash_prefix(incident_db):
    center = await add_center()
    element = "x" * 513
    rules = {"test.sensor": StateKeyRule(elements=True)}
    entity = ObservedEntity("HostSystem", "esx", {("test.sensor", element): {"health": "green"}})
    async with session_scope() as session:
        await apply_entity_states(
            session, center.id, observe(T0, {"host-1": entity}), rules, reset=False
        )
    rows, _, _ = await stored(center)
    ((moid, key, stored_element), row), = rows.items()
    assert stored_element == hashlib.sha256(element.encode()).hexdigest()[:32]
    assert row.value == {"health": "green", "element": element}

    exact = "y" * 512
    entity = ObservedEntity("HostSystem", "esx", {("test.sensor", exact): {"health": "green"}})
    async with session_scope() as session:
        await apply_entity_states(
            session, center.id, observe(T1, {"host-1": entity}), rules, reset=False
        )
    rows, _, _ = await stored(center)
    assert set(rows) == {("host-1", "test.sensor", exact)}


async def _foreign_rows(center):
    async with session_scope() as session:
        session.add(
            InventoryEntityState(
                vcenter_id=center.id,
                moid="host-1",
                entity_type="HostSystem",
                entity_name="esx",
                key="storage.lun",
                element="naa.1",
                format=1,
                value={"paths": []},
                value_hash="h",
                truncated=False,
                verified_at=T0,
            )
        )
        session.add(
            InventoryConfigState(
                vcenter_id=center.id,
                moid="host-1",
                category="host_build",
                entity_type="HostSystem",
                entity_name="esx",
                format=1,
                value={"build": "1"},
                value_hash="h",
                verified_at=T0,
            )
        )


async def _foreign_counts(center):
    async with session_scope() as session:
        lun = await session.scalar(
            select(InventoryEntityState.id).where(InventoryEntityState.key == "storage.lun")
        )
        config = await session.scalar(select(InventoryConfigState.id))
        return lun is not None, config is not None


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_instance_change_resets_only_this_jobs_keys(incident_db):
    center = await add_center()
    await _foreign_rows(center)
    await save(center, observe(T0, {"vm-1": vm(snapshots=1), "host-1": host()}))
    await save(center, observe(T1, {"vm-1": vm(snapshots=0), "host-1": host()}, instance="other"))
    rows, changes, status = await stored(center)
    assert changes == []  # 入れ替わった後は初回と同じ
    assert as_utc(rows[("vm-1", "vm.snapshots", "")].verified_at) == T1
    assert ("host-1", "storage.lun", "naa.1") in rows
    assert await _foreign_counts(center) == (True, True)
    assert status.state_instance_uuid == "other"
    assert as_utc(status.state_first_success_at) == T1 + timedelta(seconds=1)


async def test_removing_entities_and_elements_leaves_other_keys():
    center = await add_center()
    await _foreign_rows(center)
    await save(center, observe(T0, {"vm-1": vm(), "host-1": host()}))
    await save(center, observe(T1, {}))
    rows, changes, _ = await stored(center)
    assert set(rows) == {("host-1", "storage.lun", "naa.1")}
    assert changes == []
    assert await _foreign_counts(center) == (True, True)


async def test_cleared_key_removes_the_row_without_a_change():
    center = await add_center()
    await save(center, observe(T0, {"host-1": host()}))
    entity = host()
    del entity.values[("host.connection", "")]
    entity.cleared.add("host.connection")
    await save(center, observe(T1, {"host-1": entity}, warnings=["host.connection を読めませんでした。"]))
    rows, changes, status = await stored(center)
    assert ("host-1", "host.connection", "") not in rows
    assert changes == []  # host.connection は履歴に残さない
    assert "host.connection を読めませんでした。" in status.state_last_warning


async def test_mass_change_warning_is_counted_per_key():
    center = await add_center()
    vms = {f"vm-{i}": vm() for i in range(20)}
    await save(center, observe(T0, vms))
    off = {
        moid: vm("poweredOff", extra={("vm.heartbeat", ""): {"status": "gray", "reason": "powered_off"}})
        if i < 10
        else vm()
        for i, moid in enumerate(vms)
    }
    await save(center, observe(T1, off))
    _, _, status = await stored(center)
    assert "vm.power の状態が比較した 20 件のうち 10 件で変わりました。" in status.state_last_warning
    assert "vm.heartbeat の状態が比較した 20 件のうち 10 件で変わりました。" in status.state_last_warning
    assert "vm.tools" not in status.state_last_warning


async def test_success_does_not_touch_config_or_relation_status():
    center = await add_center()
    async with session_scope() as session:
        session.add(
            InventorySyncState(
                vcenter_id=center.id,
                last_success_at=T0,
                config_last_success_at=T0,
                config_last_error="kept",
            )
        )
    await save(center, observe(T1, {"vm-1": vm()}))
    _, _, status = await stored(center)
    assert as_utc(status.last_success_at) == T0
    assert as_utc(status.config_last_success_at) == T0
    assert status.config_last_error == "kept"
    assert status.config_first_success_at is None and status.config_instance_uuid is None
    assert as_utc(status.state_last_success_at) == T1 + timedelta(seconds=1)


async def test_failure_record_writes_only_state_columns_and_keeps_started_at():
    center = await add_center()
    await save(center, observe(T0, {"vm-1": vm()}))
    settings = require_settings()
    await inventory.record_entity_state_failure(settings, center.id, EntityStateReadTimeout())
    _, _, status = await stored(center)
    assert status.state_last_error == (
        "EntityStateReadTimeout: 状態の読み取りがタイムアウトしました。"
    )
    assert status.state_last_failure_at is not None
    # 失敗しても、最後に成功した観測の読み始めの時刻は動かない（持ち越しの判定に使う）。
    assert as_utc(status.state_last_started_at) == T0
    assert as_utc(status.state_last_success_at) == T0 + timedelta(seconds=1)
    assert status.last_failure_at is None and status.last_error is None
    assert status.config_last_failure_at is None and status.config_last_error is None


async def test_failure_record_for_a_deleted_vcenter_does_not_recreate_status():
    center = await add_center()
    async with session_scope() as session:
        await session.execute(delete(VCenter).where(VCenter.id == center.id))
    await inventory.record_entity_state_failure(
        require_settings(), center.id, inventory.EntityStateReadMissing()
    )
    _, _, status = await stored(center)
    assert status is None


async def test_deleting_the_vcenter_removes_states_and_changes():
    center = await add_center()
    await save(center, observe(T0, {"vm-1": vm()}))
    await save(center, observe(T1, {"vm-1": vm("poweredOff")}))
    async with session_scope() as session:
        await session.execute(delete(VCenter).where(VCenter.id == center.id))
    rows, changes, _ = await stored(center)
    assert rows == {} and changes == []


@pytest.mark.parametrize("retention_days", [1, 30])
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_state_retention_removes_only_old_state_changes(
    monkeypatch, retention_days, incident_db
):
    center = await add_center()
    cutoff = T3 - timedelta(days=retention_days)
    older = cutoff - timedelta(microseconds=1)
    start = older - timedelta(days=1)
    await save(center, observe(start, {"vm-1": vm("poweredOn")}, end=start))
    await save(center, observe(older, {"vm-1": vm("poweredOff")}, end=older))
    await save(center, observe(cutoff, {"vm-1": vm("poweredOn")}, end=cutoff))
    async with session_scope() as session:
        session.add(
            InventoryConfigDiff(
                vcenter_id=center.id,
                moid="vm-1",
                category="vm_config",
                entity_type="VirtualMachine",
                entity_name="vm",
                truncated=False,
                changed_after=start,
                observed_at=older,
            )
        )
    monkeypatch.setattr(inventory, "utcnow", lambda: T3)
    settings = require_settings().model_copy(
        update={
            "event_retention_days": 7,
            "inventory_config_retention_days": 3650,
            "inventory_state_enabled": False,
            "inventory_state_retention_days": retention_days,
        }
    )
    await purge_retention(settings)
    rows, (change,), _ = await stored(center)
    assert as_utc(change.observed_at) == cutoff
    assert len(rows) == 4
    async with session_scope() as session:
        assert await session.scalar(select(InventoryConfigDiff.id)) is not None


async def test_change_period_check_constraint():
    from sqlalchemy.exc import IntegrityError

    center = await add_center()
    with pytest.raises(IntegrityError):
        async with session_scope() as session:
            session.add(
                InventoryEntityStateChange(
                    vcenter_id=center.id,
                    moid="vm-1",
                    entity_type="VirtualMachine",
                    entity_name="vm",
                    key="vm.power",
                    element="",
                    kind="change",
                    truncated=False,
                    changed_after=T1,
                    observed_at=T0,
                )
            )


def test_rules_cover_the_keys_and_which_skip_history():
    assert set(ENTITY_STATE_RULES) == {
        "vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots",
        "host.boot", "host.maintenance", "host.connection",
        "host.overall_status", "host.sensors", "host.sensor", "host.hardware_status",
        "host.time", "host.ntp", "host.certificate",
        "vcenter.license", "vcenter.licenses", "vcenter.certificate",
        "datastore.overall_status",
    }
    assert {key for key, rule in ENTITY_STATE_RULES.items() if not rule.history} == {
        "host.connection", "host.sensors", "vcenter.licenses"
    }
    assert {key for key, rule in ENTITY_STATE_RULES.items() if rule.compare != "hash"} == {
        "host.boot"
    }
    assert all(rule.max_value_bytes == 1024 for rule in ENTITY_STATE_RULES.values())
    assert {key for key, rule in ENTITY_STATE_RULES.items() if rule.elements} == {
        "host.sensor", "host.hardware_status", "vcenter.license"
    }
    host_keys = (
        "host.boot", "host.maintenance", "host.connection",
        "host.overall_status", "host.sensors", "host.sensor", "host.hardware_status",
        "host.time", "host.ntp", "host.certificate",
    )
    assert {
        key: rule.entity_types for key, rule in ENTITY_STATE_RULES.items()
    } == {
        **dict.fromkeys(("vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots"), frozenset({"VirtualMachine"})),
        **dict.fromkeys(host_keys, frozenset({"HostSystem"})),
        **dict.fromkeys(
            ("vcenter.license", "vcenter.licenses", "vcenter.certificate"), frozenset({"ServiceInstance"})
        ),
        "datastore.overall_status": frozenset({"Datastore"}),
    }


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_service_instance_rows_survive_observations_without_it(incident_db):
    """vCenter 単位の行（ServiceInstance）は、観測に対象が無くても「見えない対象」として消さない。"""
    center = await add_center()
    vc = ObservedEntity("ServiceInstance", "vc", {
        ("vcenter.license", "host-1"): {"license_name": "Evaluation Mode", "expires_at": None},
        ("vcenter.licenses", ""): {"assignments": 1},
        ("vcenter.certificate", ""): {"not_after": "2028-01-01T00:00:00Z", "source": "tls_peer"},
    })
    await save(center, observe(T0, {"host-1": host(), "ServiceInstance": vc}))
    await save(center, observe(T1, {"host-1": host()}))
    rows, changes, status = await stored(center)
    kept = {key for moid, key, _ in rows if moid == "ServiceInstance"}
    assert kept == {"vcenter.license", "vcenter.licenses", "vcenter.certificate"}
    assert all(as_utc(rows[k].verified_at) == T0 for k in rows if k[0] == "ServiceInstance")
    assert changes == [] and status.state_object_count == 1
    # 割り当てが 0 件の回が 2 回続くと removed の行を作る（履歴に残すキー。1 回目は持ち越す）。
    await save(center, observe(T2, {"host-1": host(), "ServiceInstance": zero_licenses()}))
    await save(center, observe(T3, {"host-1": host(), "ServiceInstance": zero_licenses()}))
    rows, changes, _ = await stored(center)
    assert ("ServiceInstance", "vcenter.license", "host-1") not in rows
    assert [(c.kind, c.key, c.element) for c in changes] == [("removed", "vcenter.license", "host-1")]


def licenses_entity(*elements):
    values = {
        ("vcenter.license", element): {"license_name": "Evaluation Mode", "expires_at": None}
        for element in elements
    }
    values["vcenter.licenses", ""] = {"assignments": len(elements)}
    return ObservedEntity("ServiceInstance", "vc", values, carry_over={"vcenter.certificate"})


def zero_licenses():
    """割り当てが 0 件で返った回（VCenterRead と同じく vcenter.license を観測し、要素は無い）。"""
    return licenses_entity()


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_zero_license_assignments_are_carried_once_then_recorded(incident_db):
    """割り当てが 0 件の回は 1 回だけ前回の値を持ち越し、2 回続いたら消す（レビュー E）。"""
    center = await add_center()
    await save(center, observe(T0, {"ServiceInstance": licenses_entity("instance", "host-1")}))
    await save(center, observe(T1, {"ServiceInstance": zero_licenses()}))
    rows, changes, status = await stored(center)
    assert {e for (m, k, e) in rows if k == "vcenter.license"} == {"instance", "host-1"}
    assert all(as_utc(rows[k].verified_at) == T0 for k in rows if k[1] == "vcenter.license")
    assert rows["ServiceInstance", "vcenter.licenses", ""].value["held"] == ["vcenter.license"]
    assert changes == []
    assert "ライセンスの割り当てが 0 件で返った" in status.state_last_warning

    await save(center, observe(T2, {"ServiceInstance": zero_licenses()}))
    rows, changes, _ = await stored(center)
    assert not [k for k in rows if k[1] == "vcenter.license"]
    assert sorted((c.kind, c.element) for c in changes) == [("removed", "host-1"), ("removed", "instance")]
    assert "held" not in rows["ServiceInstance", "vcenter.licenses", ""].value


async def test_zero_license_assignments_recover_without_changes_and_survive_a_failed_read():
    center = await add_center()
    await save(center, observe(T0, {"ServiceInstance": licenses_entity("host-1")}))
    await save(center, observe(T1, {"ServiceInstance": zero_licenses()}))
    # 読めなかった回（まとめも持ち越し）が挟まっても、印は残る。
    failed = ObservedEntity("ServiceInstance", "vc", {}, carry_over={"vcenter.license", "vcenter.licenses",
                                                                     "vcenter.certificate"})
    await save(center, observe(T2, {"ServiceInstance": failed}))
    rows, _, _ = await stored(center)
    assert rows["ServiceInstance", "vcenter.licenses", ""].value["held"] == ["vcenter.license"]
    # 戻った回は変化を作らず、印も消える。
    await save(center, observe(T3, {"ServiceInstance": licenses_entity("host-1")}))
    rows, changes, _ = await stored(center)
    assert changes == []
    assert ("ServiceInstance", "vcenter.license", "host-1") in rows
    assert "held" not in rows["ServiceInstance", "vcenter.licenses", ""].value


async def test_first_zero_license_reading_without_rows_records_nothing_to_hold():
    center = await add_center()
    await save(center, observe(T0, {"ServiceInstance": zero_licenses()}))
    rows, changes, status = await stored(center)
    assert "held" not in rows["ServiceInstance", "vcenter.licenses", ""].value
    assert changes == [] and "0 件" not in (status.state_last_warning or "")


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_host_certificate_history_on_status_or_expiry_change(incident_db):
    center = await add_center()
    good = {"not_after": "2027-01-01T00:00:00Z", "status": "good"}
    await save(center, observe(T0, {"host-1": host(certificate=good)}))
    await save(center, observe(T1, {"host-1": host(certificate=good)}))
    await save(center, observe(T2, {"host-1": host(certificate={**good, "status": "expiring"})}))
    await save(center, observe(T3, {"host-1": host(certificate={"not_after": "2028-01-01T00:00:00Z", "status": "good"})}))
    rows, changes, _ = await stored(center)
    assert [(c.key, json.loads(c.new_value)["status"]) for c in changes] == [
        ("host.certificate", "expiring"), ("host.certificate", "good"),
    ]
    assert rows[("host-1", "host.certificate", "")].value["not_after"] == "2028-01-01T00:00:00Z"


def test_state_settings_defaults_and_lower_bound():
    assert Settings.model_fields["inventory_state_enabled"].default is True
    assert Settings.model_fields["inventory_state_sensors_enabled"].default is True
    assert Settings.model_fields["inventory_state_time_enabled"].default is True
    assert Settings.model_fields["inventory_state_time_skew_seconds"].default == 30
    assert Settings(inventory_state_time_skew_seconds=1).inventory_state_time_skew_seconds == 1
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        Settings(inventory_state_time_skew_seconds=0)
    assert Settings.model_fields["inventory_state_expiry_enabled"].default is True
    assert Settings.model_fields["inventory_state_expiry_warn_days"].default == 30
    assert Settings(inventory_state_expiry_warn_days=3650).inventory_state_expiry_warn_days == 3650
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        Settings(inventory_state_expiry_warn_days=0)
    with pytest.raises(ValueError, match="less than or equal to 3650"):
        Settings(inventory_state_expiry_warn_days=3651)
    assert Settings.model_fields["inventory_state_retention_days"].default == 30
    assert Settings(inventory_state_retention_days=1).inventory_state_retention_days == 1
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        Settings(inventory_state_retention_days=0)


def _broken(change):
    entity = vm()
    change(entity)
    return entity


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda e: e.values.pop(("vm.tools", "")), "vm.tools"),
        (lambda e: e.carry_over.add("vm.power"), "vm.power"),
        (lambda e: e.carry_over.add("storage.lun"), "storage.lun"),
        (lambda e: e.cleared.add("storage.lun"), "storage.lun"),
        (lambda e: e.cleared.add("vm.power"), "vm.power"),
        (lambda e: e.values.update({("vm.power", "x"): {"power_state": "poweredOn"}}), "vm.power"),
        (lambda e: e.values.update({("storage.lun", ""): {}}), "storage.lun"),
        (lambda e: e.values.update({("host.boot", ""): {"boot_time": None}}), "host.boot"),
        (lambda e: e.carry_over.add("host.boot"), "host.boot"),
    ],
)
async def test_every_key_must_be_observed_carried_or_cleared(change, message):
    center = await add_center()
    await save(center, observe(T0, {"vm-1": vm()}))
    with pytest.raises(ValueError, match=message.replace(".", r"\.")):
        await save(center, observe(T1, {"vm-1": _broken(change)}))
    rows, changes, status = await stored(center)
    assert len(rows) == 4 and changes == []
    assert as_utc(status.state_last_started_at) == T0


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_reset_keeps_the_change_history(incident_db):
    center = await add_center()
    await save(center, observe(T0, {"vm-1": vm()}))
    await save(center, observe(T1, {"vm-1": vm("poweredOff")}))
    await save(center, observe(T2, {"vm-1": vm("poweredOn")}, instance="other"))
    rows, (change,), _ = await stored(center)
    assert change.key == "vm.power" and as_utc(change.changed_after) == T0
    assert rows[("vm-1", "vm.power", "")].value == {"power_state": "poweredOn"}


async def test_default_summary_keeps_the_element_and_tells_same_sized_values_apart():
    center = await add_center()
    rules = {"test.big": StateKeyRule(elements=True)}
    element = "z" * 600

    async def apply(start, text):
        entity = ObservedEntity("HostSystem", "esx", {("test.big", element): {"text": text}})
        async with session_scope() as session:
            await apply_entity_states(
                session, center.id, observe(start, {"host-1": entity}), rules, reset=False
            )

    await apply(T0, "a" * 2000)
    await apply(T1, "b" * 2000)
    rows, (change,), _ = await stored(center)
    (row,) = rows.values()
    assert row.value["element"] == element[:128] and row.value["element_truncated"] is True
    assert row.value["truncated"] is True
    assert change.old_value != change.new_value


@pytest.mark.parametrize("length", [600, 10_000])
async def test_default_summary_stays_within_the_value_limit(length):
    # 長い要素を値に写しても、要約は上限（既定 1,024 バイト）を超えない。
    center = await add_center()
    rules = {"test.big": StateKeyRule(elements=True)}
    element = "あ" * length
    entity = ObservedEntity("HostSystem", "esx", {("test.big", element): {"text": "a" * 2000}})
    async with session_scope() as session:
        await apply_entity_states(
            session, center.id, observe(T0, {"host-1": entity}), rules, reset=False
        )
    rows, _, _ = await stored(center)
    (row,) = rows.values()
    assert row.truncated is True
    assert len(json.dumps(row.value, ensure_ascii=False).encode("utf-8")) <= 1024


# --- ホストのセンサーと overallStatus（Issue #561） -----------------------------


def sensor_value(health="green", reading=4500, name="CPU1 Temp"):
    return {
        "name": name,
        "type": "temperature",
        "health": health,
        "reading": reading,
        "unit_modifier": -2,
        "base_units": "Degrees C",
        "rate_units": None,
    }


def sensors_available(count):
    return {
        "available": True,
        "runtime": True,
        "numeric_sensors": count,
        "hardware_elements": None,
        "dropped": 0,
    }


def sensor_host(readings, *, health=None, carry=(), overall="green"):
    """``readings`` は要素ごとの読み値。``health`` で要素ごとの状態を上書きする。"""
    health = health or {}
    values = {
        ("host.sensor", element): sensor_value(health.get(element, "green"), reading)
        for element, reading in readings.items()
    }
    values[("host.sensors", "")] = sensors_available(len(readings))
    entity = host(sensors=values, carry=carry)
    entity.values["host.overall_status", ""] = {"status": overall}
    return entity


async def sensor_rows(center):
    rows, changes, status = await stored(center)
    return (
        {element: row for (_, key, element), row in rows.items() if key == "host.sensor"},
        [change for change in changes if change.key == "host.sensor"],
        status,
    )


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_sensor_state_change_writes_one_change_and_reading_only_changes_write_none(incident_db):
    center = await add_center()
    await save(center, observe(T0, {"host-1": sensor_host({"a": 4500, "b": 3000})}))
    rows, changes, _ = await sensor_rows(center)
    assert set(rows) == {"a", "b"} and changes == []

    # 読み値だけが変わった: 変化の行は無く、今の値は新しい読み値になる。
    await save(center, observe(T1, {"host-1": sensor_host({"a": 4600, "b": 3100})}))
    rows, changes, status = await sensor_rows(center)
    assert changes == []
    assert rows["a"].value["reading"] == 4600 and rows["b"].value["reading"] == 3100
    assert as_utc(rows["a"].verified_at) == T1
    # 値のハッシュは状態だけから作る。
    assert rows["a"].value_hash == value_hash({"health": "green"})
    assert status.state_last_warning is None

    # 状態が変わった: その要素だけ変化の行が 1 つ（その時点の読み値も残る）。
    await save(center, observe(T2, {"host-1": sensor_host({"a": 7000, "b": 3100}, health={"a": "red"})}))
    rows, (change,), _ = await sensor_rows(center)
    assert (change.element, change.kind) == ("a", "change")
    assert json.loads(change.old_value) == sensor_value("green", 4600)
    assert json.loads(change.new_value) == sensor_value("red", 7000)
    assert as_utc(change.changed_after) == T1
    assert rows["a"].value["health"] == "red"


async def test_many_reading_changes_do_not_warn_about_mass_changes():
    center = await add_center()
    readings = {f"s{i}": 100 for i in range(40)}
    await save(center, observe(T0, {"host-1": sensor_host(readings)}))
    await save(center, observe(T1, {"host-1": sensor_host(dict.fromkeys(readings, 200))}))
    _, changes, status = await sensor_rows(center)
    assert changes == [] and status.state_last_warning is None


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_sensors_appearing_and_vanishing(incident_db):
    center = await add_center()
    await save(center, observe(T0, {"host-1": sensor_host({"a": 1, "b": 2})}))
    # 増えた要素は変化を作らず、消えた要素は removed を 1 つ作る。
    await save(center, observe(T1, {"host-1": sensor_host({"a": 1, "c": 3})}))
    rows, (removed,), _ = await sensor_rows(center)
    assert set(rows) == {"a", "c"}
    assert (removed.element, removed.kind) == ("b", "removed")
    assert json.loads(removed.old_value) == sensor_value("green", 2)


async def test_mass_removal_of_sensors_writes_one_summary_row():
    center = await add_center()
    many = {f"s{i}": i for i in range(30)}
    await save(center, observe(T0, {"host-1": sensor_host(many)}))
    # ID の付け方が変わった（ESXi の更新など）: 30 件の removed ではなく、要約の 1 行にする。
    renamed = {f"id:{i}": i for i in range(30)}
    await save(center, observe(T1, {"host-1": sensor_host(renamed)}))
    rows, (summary,), _ = await sensor_rows(center)
    assert set(rows) == set(renamed)
    assert summary.kind == "summary" and summary.element == ""
    assert summary.old_value is None
    assert json.loads(summary.new_value) == {"removed": 30}
    assert as_utc(summary.changed_after) == T0


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_host_without_sensor_information_is_recorded_and_old_sensors_are_carried(incident_db):
    center = await add_center()
    # 初めから情報が無いホスト: 失敗にならず、要約の行だけが記録される（受け入れ条件 3）。
    await save(center, observe(T0, {"host-2": host(carry=("host.sensor", "host.hardware_status"))}))
    rows, changes, status = await stored(center)
    assert rows["host-2", "host.sensors", ""].value == SENSORS_UNAVAILABLE
    assert not any(key in {"host.sensor", "host.hardware_status"} for _, key, _ in rows)
    assert changes == [] and status.state_last_error is None

    # センサーがあったホストが一時的に 0 件になった（再起動の直後など）: 行を消さず、持ち越す。
    await save(center, observe(T1, {"host-1": sensor_host({"a": 1, "b": 2})}))
    await save(
        center,
        observe(T2, {"host-1": host(carry=("host.sensor", "host.hardware_status"))}),
    )
    rows, changes, _ = await sensor_rows(center)
    assert set(rows) == {"a", "b"} and changes == []
    assert all(as_utc(row.verified_at) == T1 for row in rows.values())
    all_rows, _, _ = await stored(center)
    assert all_rows["host-1", "host.sensors", ""].value == SENSORS_UNAVAILABLE


async def test_disconnected_host_carries_sensors_and_overall_status():
    center = await add_center()
    await save(center, observe(T0, {"host-1": sensor_host({"a": 1}, overall="green")}))
    carried = (
        "host.boot", "host.maintenance", "host.overall_status",
        "host.sensors", "host.sensor", "host.hardware_status",
    )
    await save(center, observe(T1, {"host-1": host(connection="disconnected", carry=carried)}))
    rows, changes, _ = await stored(center)
    assert rows["host-1", "host.sensor", "a"].value == sensor_value("green", 1)
    assert rows["host-1", "host.overall_status", ""].value == {"status": "green"}
    assert as_utc(rows["host-1", "host.sensor", "a"].verified_at) == T0
    assert changes == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_overall_status_changes_are_kept_for_hosts_and_datastores(incident_db):
    center = await add_center()

    def datastore(status):
        return ObservedEntity("Datastore", "ds", {("datastore.overall_status", ""): {"status": status}})

    await save(center, observe(T0, {"host-1": sensor_host({}, overall="green"), "ds-1": datastore("green")}))
    await save(center, observe(T1, {"host-1": sensor_host({}, overall="yellow"), "ds-1": datastore("red")}))
    _, changes, status = await stored(center)
    assert {(c.moid, c.key, c.kind) for c in changes} == {
        ("host-1", "host.overall_status", "change"),
        ("ds-1", "datastore.overall_status", "change"),
    }
    by_key = {c.key: c for c in changes}
    assert json.loads(by_key["datastore.overall_status"].new_value) == {"status": "red"}
    assert by_key["datastore.overall_status"].entity_type == "Datastore"
    # 収集の状態の件数は、これまでどおり VM とホストだけを数える（画面の「VM とホスト N 件」）。
    assert status.state_object_count == 1


async def test_first_sync_with_sensors_creates_no_changes():
    center = await add_center()
    await save(center, observe(T0, {"host-1": sensor_host({"a": 1}, health={"a": "red"})}))
    _, changes, _ = await stored(center)
    assert changes == []


# --- レビューの指摘（9445dbf5 の後） ---------------------------------------------------


def _runtime(sensors=(), hardware=()):
    """正規化だけを通す偽の healthSystemRuntime（制御文字は SOAP を通らないため）。"""
    return SimpleNamespace(
        systemHealthInfo=SimpleNamespace(numericSensorInfo=list(sensors)),
        hardwareStatusInfo=SimpleNamespace(
            memoryStatusInfo=list(hardware), cpuStatusInfo=[], storageStatusInfo=[]
        )
        if hardware
        else None,
    )


def _sensor(name, *, health="green", base="Degrees C", kind="temperature", reading=1):
    return SimpleNamespace(
        name=name, sensorType=kind, id=None, sensorNumber=None, currentReading=reading,
        unitModifier=0, baseUnits=base, rateUnits=None, healthState=SimpleNamespace(key=health),
    )


def normalized_host(runtime):
    """``normalize_health_runtime`` の結果を、接続中のホストの観測にする。"""
    health = normalize_health_runtime(runtime)
    values = {("host.sensors", ""): health.summary}
    carry = []
    for key, elements in (("host.sensor", health.sensors), ("host.hardware_status", health.hardware)):
        if elements is None:
            carry.append(key)
            continue
        values.update(((key, element), value) for element, value in elements.items())
    return host(sensors=values, carry=carry)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_names_with_nul_and_control_characters_are_saved(incident_db):
    center = await add_center()
    runtime = _runtime(
        [_sensor("CPU\x00 1\x1fTemp", base="Deg\x00rees", health="re\x00d")],
        [SimpleNamespace(name="DIMM\x00A1", status=SimpleNamespace(key="Gre\x7fen"))],
    )
    await save(center, observe(T0, {"host-1": normalized_host(runtime)}))
    rows, _, status = await stored(center)
    assert rows["host-1", "host.sensor", "temperature/CPU 1Temp"].value["health"] == "red"
    assert rows["host-1", "host.hardware_status", "memory/DIMMA1"].value["status"] == "green"
    assert status.state_last_error is None


async def test_duplicates_in_reverse_order_write_no_changes():
    center = await add_center()
    fans = [
        _sensor("Fan 1", kind="fan", base="RPM", health="red"),
        _sensor("Fan 1", kind="fan", base="RPM", health="green"),
    ]
    await save(center, observe(T0, {"host-1": normalized_host(_runtime(fans))}))
    await save(center, observe(T1, {"host-1": normalized_host(_runtime(list(reversed(fans))))}))
    await save(center, observe(T2, {"host-1": normalized_host(_runtime(fans))}))
    rows, changes, _ = await sensor_rows(center)
    assert set(rows) == {"fan/Fan 1", "fan/Fan 1#2"}
    assert changes == []


@pytest.mark.parametrize(
    ("key", "value", "field"),
    [
        (
            "host.sensor",
            {"name": "温" * 200, "type": "temperature", "health": "red", "reading": 1,
             "unit_modifier": 0, "base_units": "度" * 200, "rate_units": "秒" * 200},
            "health",
        ),
        ("host.hardware_status", {"category": "memory", "name": "温" * 400, "status": "yellow"}, "status"),
    ],
)
def test_large_element_values_keep_their_state_in_the_summary(key, value, field):
    rule = ENTITY_STATE_RULES[key]
    stored_value, truncated = _fit(rule, value, rule.digest(value))
    assert truncated is True
    assert stored_value[field] == value[field]
    assert len(json.dumps(stored_value, ensure_ascii=False).encode("utf-8")) <= 1024


@pytest.mark.parametrize(("removed", "summary"), [(20, False), (21, True)])
@pytest.mark.parametrize("key", ["host.sensor", "host.hardware_status"])
async def test_removal_summary_starts_above_twenty(removed, summary, key):
    center = await add_center()
    if key == "host.sensor":
        def entity(names):
            return sensor_host(dict.fromkeys(names, 1))
    else:
        def entity(names):
            values = {
                ("host.hardware_status", name): {"category": "memory", "name": name, "status": "green"}
                for name in names
            }
            values["host.sensors", ""] = sensors_available(0)
            return host(sensors=values, carry=("host.sensor",))

    # 残す要素は、消える要素より多くする（半分未満への急な減りは 1 回持ち越すため）。
    keep = [f"keep{i}" for i in range(25)]
    gone = [f"gone{i}" for i in range(removed)]
    await save(center, observe(T0, {"host-1": entity(keep + gone)}))
    await save(center, observe(T1, {"host-1": entity(keep)}))
    rows, changes, _ = await stored(center)
    assert {element for (_, k, element) in rows if k == key} == set(keep)
    changes = [change for change in changes if change.key == key]
    if summary:
        (change,) = changes
        assert (change.kind, change.element) == ("summary", "")
        assert json.loads(change.new_value) == {"removed": removed}
    else:
        assert len(changes) == removed and {c.kind for c in changes} == {"removed"}


# 要素の急な減り（応答の欠け。レビュー 1-3）: 前回の半分未満に減ったら 1 回だけ持ち越し、
# 2 回続いたら記録する。


def hardware_host(names):
    values = {
        ("host.hardware_status", name): {"category": "memory", "name": name, "status": "green"}
        for name in names
    }
    values["host.sensors", ""] = sensors_available(0)
    return host(sensors=values, carry=("host.sensor",))


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_a_sudden_drop_is_carried_once_and_recovers_without_changes(incident_db):
    center = await add_center()
    full = {f"s{i}": i for i in range(200)}
    partial = {f"s{i}": i for i in range(15)}
    await save(center, observe(T0, {"host-1": sensor_host(full)}))
    await save(center, observe(T1, {"host-1": sensor_host(partial)}))
    rows, changes, status = await sensor_rows(center)
    assert set(rows) == set(full) and changes == []
    assert all(as_utc(row.verified_at) == T0 for row in rows.values())
    all_rows, _, _ = await stored(center)
    assert all_rows["host-1", "host.sensors", ""].value["held"] == ["host.sensor"]
    assert "前回の半分未満に減ったホストが 1 台あり" in status.state_last_warning

    await save(center, observe(T2, {"host-1": sensor_host(full)}))
    rows, changes, _ = await sensor_rows(center)
    assert set(rows) == set(full) and changes == []
    all_rows, all_changes, _ = await stored(center)
    assert "held" not in all_rows["host-1", "host.sensors", ""].value
    assert all_changes == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_a_drop_seen_twice_in_a_row_is_recorded(incident_db):
    center = await add_center()
    full = {f"s{i}": i for i in range(200)}
    partial = {f"s{i}": i for i in range(15)}
    await save(center, observe(T0, {"host-1": sensor_host(full)}))
    await save(center, observe(T1, {"host-1": sensor_host(partial)}))
    await save(center, observe(T2, {"host-1": sensor_host(partial)}))
    rows, (summary,), _ = await sensor_rows(center)
    assert set(rows) == set(partial)
    assert summary.kind == "summary" and json.loads(summary.new_value) == {"removed": 185}
    all_rows, _, _ = await stored(center)
    assert "held" not in all_rows["host-1", "host.sensors", ""].value


async def test_hardware_status_drops_are_carried_once_too():
    center = await add_center()
    full = [f"DIMM {i}" for i in range(40)]
    await save(center, observe(T0, {"host-1": hardware_host(full)}))
    await save(center, observe(T1, {"host-1": hardware_host(full[:3])}))
    rows, changes, _ = await stored(center)
    assert {e for (_, k, e) in rows if k == "host.hardware_status"} == set(full)
    assert changes == []
    assert rows["host-1", "host.sensors", ""].value["held"] == ["host.hardware_status"]


async def test_small_counts_and_drops_to_half_are_not_held():
    center = await add_center()
    # 前回が 10 件未満なら持ち越さない（3 → 1 のような小さい減りは、そのまま記録する）。
    await save(center, observe(T0, {"host-1": sensor_host({"a": 1, "b": 2, "c": 3})}))
    await save(center, observe(T1, {"host-1": sensor_host({"a": 1})}))
    rows, changes, _ = await sensor_rows(center)
    assert set(rows) == {"a"} and len(changes) == 2
    # ちょうど半分は急な減りにしない。
    other = await add_center("other")
    await save(other, observe(T0, {"host-1": sensor_host({f"s{i}": i for i in range(20)})}))
    await save(other, observe(T1, {"host-1": sensor_host({f"s{i}": i for i in range(10)})}))
    rows, changes, _ = await sensor_rows(other)
    assert len(rows) == 10 and len(changes) == 10


async def test_drops_are_not_held_when_the_instance_changes():
    center = await add_center()
    await save(center, observe(T0, {"host-1": sensor_host({f"s{i}": i for i in range(200)})}))
    await save(center, observe(T1, {"host-1": sensor_host({"s0": 0})}, instance="rebuilt"))
    rows, changes, _ = await sensor_rows(center)
    assert set(rows) == {"s0"} and changes == []


async def test_held_marker_does_not_count_as_a_mass_change_of_host_sensors():
    """``held`` の付け外しは ``host.sensors`` の変化に数えない（20 台以上が同時に持ち越す回も）。"""
    center = await add_center()
    full = {f"s{i}": i for i in range(200)}
    partial = {f"s{i}": i for i in range(15)}
    hosts = [f"host-{i:02d}" for i in range(25)]
    await save(center, observe(T0, {moid: sensor_host(full) for moid in hosts}))
    await save(center, observe(T1, {moid: sensor_host(partial) for moid in hosts}))
    _, _, status = await stored(center)
    assert "前回の半分未満に減ったホストが 25 台あり" in status.state_last_warning
    assert "host.sensors の状態が" not in status.state_last_warning
    rows, _, _ = await stored(center)
    assert all(rows[moid, "host.sensors", ""].value["held"] == ["host.sensor"] for moid in hosts)
    # 回復の回も、印が外れるだけで大量の変化にしない。
    await save(center, observe(T2, {moid: sensor_host(full) for moid in hosts}))
    rows, changes, status = await stored(center)
    assert all("held" not in rows[moid, "host.sensors", ""].value for moid in hosts)
    assert changes == []
    assert status.state_last_warning is None or "host.sensors の状態が" not in status.state_last_warning
