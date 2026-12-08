"""VM とホストの状態の読み取りと正規化を試験する（Issue #564 の PR D）。

規則の正本は ``docs/plans/2026-12-08-entity-state.md`` の 3.1〜3.3 と 9 章の実機の結果である。
"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim

from vcenter_event_assistant.collectors import entity_state as reader
from vcenter_event_assistant.collectors.entity_state import (
    ENTITY_STATE_PATHS,
    HOST_STATE_PATHS,
    carry_over_unreported,
    VM_STATE_PATHS,
    EntityStateReadTimeout,
    normalize_entity_states,
    read_entity_states,
)
from vcenter_event_assistant.collectors.inventory import InventoryObjectData
from vcenter_event_assistant.collectors.inventory_config import PropertyRow
from vcenter_event_assistant.db.models import InventoryEntityState, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.entity_state import (
    ENTITY_STATE_RULES,
    _boot_time,
    persist_entity_states,
)

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
JST = timezone(timedelta(hours=9))
VM_KEYS = {"vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots"}
HOST_SENSOR_KEYS = {"host.sensors", "host.sensor", "host.hardware_status"}
HOST_EXTRA_KEYS = {"host.time", "host.ntp", *HOST_SENSOR_KEYS, "host.certificate"}
HOST_KEYS = {"host.boot", "host.maintenance", "host.connection", "host.overall_status", *HOST_EXTRA_KEYS}


def tree(created, *children):
    return Obj(createTime=created, childSnapshotList=list(children))


def vm_props(**overrides):
    props = {
        "name": "vm",
        "summary.config.template": False,
        "runtime.connectionState": "connected",
        "runtime.powerState": "poweredOn",
        "guest.toolsRunningStatus": "guestToolsRunning",
        "guest.toolsVersionStatus2": "guestToolsCurrent",
        "guestHeartbeatStatus": "green",
    }
    props.update(overrides)
    return props


def host_props(**overrides):
    props = {
        "name": "esx",
        "runtime.connectionState": "connected",
        "runtime.bootTime": datetime(2026, 12, 1, 3, tzinfo=timezone.utc),
        "runtime.inMaintenanceMode": False,
        "overallStatus": "green",
    }
    props.update(overrides)
    return props


def vm_row(moid="vm-1", missing=(), drop=(), **overrides):
    props = vm_props(**overrides)
    for path in (*missing, *drop):
        props.pop(path, None)
    return PropertyRow(vim.VirtualMachine(moid), props, set(missing))


def host_row(moid="host-1", missing=(), drop=(), **overrides):
    props = host_props(**overrides)
    for path in (*missing, *drop):
        props.pop(path, None)
    return PropertyRow(vim.HostSystem(moid), props, set(missing))


def normalize(*rows):
    return normalize_entity_states(
        rows, instance_uuid="instance", started_at=NOW, observed_at=NOW
    )


def entity_of(row):
    return normalize(row).entities[row.ref._moId]


def assert_exactly_one_set(entity, keys):
    """PR C の検証（値・持ち越し・消去のちょうど 1 つ）を先に確かめる。"""
    values = {key for key, _ in entity.values}
    assert values | entity.carry_over | entity.cleared == keys
    assert not values & entity.carry_over
    assert not values & entity.cleared
    assert not entity.carry_over & entity.cleared


def test_paths_match_the_plan_and_the_probe():
    assert ENTITY_STATE_PATHS == {
        vim.VirtualMachine: VM_STATE_PATHS,
        vim.HostSystem: HOST_STATE_PATHS,
        vim.Datastore: ("name", "overallStatus"),
    }
    assert "snapshot" in VM_STATE_PATHS and "guestHeartbeatStatus" in VM_STATE_PATHS


def test_connected_powered_on_vm_and_host_are_recorded_as_read():
    vm = entity_of(vm_row())
    assert vm.entity_type == "VirtualMachine" and vm.name == "vm"
    assert vm.values == {
        ("vm.power", ""): {"power_state": "poweredOn"},
        ("vm.tools", ""): {"running": "guestToolsRunning", "version": "guestToolsCurrent", "reason": None},
        ("vm.heartbeat", ""): {"status": "green", "reason": None},
        ("vm.snapshots", ""): {"count": 0, "oldest_created_at": None},
    }
    assert not vm.carry_over and not vm.cleared
    host = entity_of(host_row())
    assert host.values == {
        ("host.boot", ""): {"boot_time": "2026-12-01T03:00:00Z"},
        ("host.maintenance", ""): {"in_maintenance": False},
        ("host.connection", ""): {"connection_state": "connected"},
        ("host.overall_status", ""): {"status": "green"},
    }
    # センサーは別の要求で読む。読む前は持ち越しで始まる（Issue #561）。
    assert host.carry_over == HOST_EXTRA_KEYS and not host.cleared


def test_pyvmomi_enum_values_become_plain_strings():
    vm = entity_of(
        vm_row(
            **{
                "runtime.powerState": vim.VirtualMachine.PowerState.poweredOn,
                "runtime.connectionState": vim.VirtualMachine.ConnectionState.connected,
                "guestHeartbeatStatus": vim.ManagedEntity.Status.yellow,
            }
        )
    )
    power = vm.values["vm.power", ""]["power_state"]
    assert power == "poweredOn" and type(power) is str
    assert type(vm.values["vm.heartbeat", ""]["status"]) is str


# 計画書 3.3 の表。電源が入って接続している VM と、接続しているホストで、1 つのパスだけを変える。
# 期待は、キーの値（dict）か "carry"（持ち越し）か "cleared"（消去）。
_TABLE = [
    # vm.power（runtime.powerState）: どの場合も持ち越す。ハートビートと Tools も電源で決まるので持ち越す。
    ("vm", "runtime.powerState", "absent", {"vm.power": "carry", "vm.tools": "carry", "vm.heartbeat": "carry"}),
    ("vm", "runtime.powerState", "missing", {"vm.power": "carry", "vm.tools": "carry", "vm.heartbeat": "carry"}),
    ("vm", "runtime.powerState", "none", {"vm.power": "carry", "vm.tools": "carry", "vm.heartbeat": "carry"}),
    # vm.tools: 未設定と None は値を null にして reason = not_reported、missingSet は持ち越す。
    # 2 つのパスのどちらでも同じ。
    ("vm", "guest.toolsRunningStatus", "absent", {"vm.tools": {"running": None, "version": "guestToolsCurrent", "reason": "not_reported"}}),
    ("vm", "guest.toolsRunningStatus", "missing", {"vm.tools": "carry"}),
    ("vm", "guest.toolsRunningStatus", "none", {"vm.tools": {"running": None, "version": "guestToolsCurrent", "reason": "not_reported"}}),
    ("vm", "guest.toolsVersionStatus2", "absent", {"vm.tools": {"running": "guestToolsRunning", "version": None, "reason": "not_reported"}}),
    ("vm", "guest.toolsVersionStatus2", "missing", {"vm.tools": "carry"}),
    ("vm", "guest.toolsVersionStatus2", "none", {"vm.tools": {"running": "guestToolsRunning", "version": None, "reason": "not_reported"}}),
    # vm.heartbeat: 電源が入っていれば、未設定と None は not_reported、missingSet は持ち越す。
    ("vm", "guestHeartbeatStatus", "absent", {"vm.heartbeat": {"status": None, "reason": "not_reported"}}),
    ("vm", "guestHeartbeatStatus", "missing", {"vm.heartbeat": "carry"}),
    ("vm", "guestHeartbeatStatus", "none", {"vm.heartbeat": {"status": None, "reason": "not_reported"}}),
    # vm.snapshots: 未設定と None は 0 件（実機ではスナップショットが無い VM は propSet に無い）。
    ("vm", "snapshot", "absent", {"vm.snapshots": {"count": 0, "oldest_created_at": None}}),
    ("vm", "snapshot", "missing", {"vm.snapshots": "carry"}),
    ("vm", "snapshot", "none", {"vm.snapshots": {"count": 0, "oldest_created_at": None}}),
    # host.boot: どの場合も持ち越す。
    ("host", "runtime.bootTime", "absent", {"host.boot": "carry"}),
    ("host", "runtime.bootTime", "missing", {"host.boot": "carry"}),
    ("host", "runtime.bootTime", "none", {"host.boot": "carry"}),
    # host.maintenance: どの場合も持ち越す。
    ("host", "runtime.inMaintenanceMode", "absent", {"host.maintenance": "carry"}),
    ("host", "runtime.inMaintenanceMode", "missing", {"host.maintenance": "carry"}),
    ("host", "runtime.inMaintenanceMode", "none", {"host.maintenance": "carry"}),
    # host.connection: 持ち越さない。今の値を消し（cleared）、警告を残す。接続が分からないので、
    # ほかのキーは接続していない対象と同じく持ち越す。
    ("host", "runtime.connectionState", "absent", {"host.connection": "cleared", "host.boot": "carry", "host.maintenance": "carry", "host.overall_status": "carry"}),
    ("host", "runtime.connectionState", "missing", {"host.connection": "cleared", "host.boot": "carry", "host.maintenance": "carry", "host.overall_status": "carry"}),
    ("host", "runtime.connectionState", "none", {"host.connection": "cleared", "host.boot": "carry", "host.maintenance": "carry", "host.overall_status": "carry"}),
]


def _row_with(kind, path, how):
    make = vm_row if kind == "vm" else host_row
    if how == "absent":
        return make(drop=[path])
    if how == "missing":
        return make(missing=[path])
    return make(**{path: None})


@pytest.mark.parametrize(("kind", "path", "how", "expected"), _TABLE)
def test_prop_set_absent_missing_set_and_none_follow_the_table(kind, path, how, expected):
    row = _row_with(kind, path, how)
    observation = normalize(row)
    entity = observation.entities[row.ref._moId]
    assert_exactly_one_set(entity, VM_KEYS if kind == "vm" else HOST_KEYS)
    baseline = entity_of(vm_row() if kind == "vm" else host_row())
    for key in (VM_KEYS if kind == "vm" else HOST_KEYS):
        want = expected.get(key)
        if want == "carry":
            assert key in entity.carry_over, key
        elif want == "cleared":
            assert key in entity.cleared, key
        elif want is not None:
            assert entity.values[key, ""] == want, key
        elif key in baseline.carry_over:
            # センサーのキーは、別の要求で読むまで持ち越し（Issue #561）。
            assert key in entity.carry_over, key
        else:
            # 表で触れていないキーは、ふつうの値のまま。
            assert entity.values[key, ""] == baseline.values[key, ""], key
    assert bool(observation.warnings) == (path == "runtime.connectionState")
    if path == "runtime.connectionState":
        assert observation.warnings == ["接続の状態を読めなかったホストが 1 台ありました。"]


@pytest.mark.parametrize("heartbeat", ["gray", "absent", None])
@pytest.mark.parametrize("running", ["guestToolsNotRunning", "absent", None])
def test_powered_off_vm_is_recorded_as_powered_off_whatever_vcenter_returns(heartbeat, running):
    drop = [
        path
        for path, value in (("guestHeartbeatStatus", heartbeat), ("guest.toolsRunningStatus", running))
        if value == "absent"
    ]
    overrides = {
        path: value
        for path, value in (("guestHeartbeatStatus", heartbeat), ("guest.toolsRunningStatus", running))
        if value != "absent"
    }
    vm = entity_of(
        vm_row(
            drop=drop,
            **{
                "runtime.powerState": "poweredOff",
                "guest.toolsVersionStatus2": "guestToolsUnmanaged",
                **overrides,
            },
        )
    )
    assert vm.values["vm.power", ""] == {"power_state": "poweredOff"}
    assert vm.values["vm.heartbeat", ""] == {"status": None, "reason": "powered_off"}
    # Tools の版は電源が切れても意味があるので、読んだ値のまま残す（計画書 9 章）。
    assert vm.values["vm.tools", ""] == {
        "running": None,
        "version": "guestToolsUnmanaged",
        "reason": "powered_off",
    }


@pytest.mark.parametrize(
    "missing",
    [
        ["guestHeartbeatStatus"],
        ["guest.toolsRunningStatus"],
        ["guestHeartbeatStatus", "guest.toolsRunningStatus"],
    ],
)
def test_powered_off_vm_records_powered_off_even_when_heartbeat_or_running_is_unreadable(missing):
    # 電源オフと分かっていれば、ハートビートと Tools の動作は読まなくても決まる（持ち越さない）。
    vm = entity_of(
        vm_row(
            missing=missing,
            **{"runtime.powerState": "poweredOff", "guest.toolsVersionStatus2": "guestToolsCurrent"},
        )
    )
    assert not vm.carry_over
    assert vm.values["vm.heartbeat", ""] == {"status": None, "reason": "powered_off"}
    assert vm.values["vm.tools", ""] == {
        "running": None,
        "version": "guestToolsCurrent",
        "reason": "powered_off",
    }


@pytest.mark.parametrize("how", ["missing", "absent", "none"])
def test_powered_off_vm_without_a_readable_tools_version_records_null(how):
    # 版の missingSet は持ち越せない（電源の理由で記録するため）ので null にする。
    vm = entity_of(
        vm_row(
            missing=["guest.toolsVersionStatus2"] if how == "missing" else [],
            drop=["guest.toolsVersionStatus2"] if how == "absent" else [],
            **{"runtime.powerState": "poweredOff"},
            **({"guest.toolsVersionStatus2": None} if how == "none" else {}),
        )
    )
    assert not vm.carry_over
    assert vm.values["vm.tools", ""] == {"running": None, "version": None, "reason": "powered_off"}


def test_suspended_vm_is_not_treated_as_powered_off():
    vm = entity_of(vm_row(**{"runtime.powerState": "suspended", "guestHeartbeatStatus": "gray"}))
    assert vm.values["vm.heartbeat", ""] == {"status": "gray", "reason": None}
    assert vm.values["vm.tools", ""]["reason"] is None


@pytest.mark.parametrize("power", ["poweredOn", "poweredOff", "suspended"])
@pytest.mark.parametrize("how", ["value", "absent", "none"])
def test_heartbeat_and_tools_values_always_have_the_same_keys(power, how):
    overrides = {"runtime.powerState": power}
    row = vm_row(**overrides)
    for path in ("guestHeartbeatStatus", "guest.toolsRunningStatus", "guest.toolsVersionStatus2"):
        if how == "absent":
            row.props.pop(path)
        elif how == "none":
            row.props[path] = None
    vm = entity_of(row)
    heartbeat = vm.values["vm.heartbeat", ""]
    tools = vm.values["vm.tools", ""]
    assert set(heartbeat) == {"status", "reason"}
    assert set(tools) == {"running", "version", "reason"}
    # 「読めない」は値の欄に文字列を入れず、null と理由で表す。
    assert "not_reported" not in {heartbeat["status"], tools["running"], tools["version"]}
    if how != "value" or power == "poweredOff":
        assert heartbeat["reason"] in {"not_reported", "powered_off"}
        assert tools["reason"] in {"not_reported", "powered_off"}
    else:
        assert heartbeat["reason"] is None and tools["reason"] is None


@pytest.mark.parametrize("connection", ["disconnected", "orphaned", "inaccessible", None, "missing"])
def test_disconnected_vm_carries_every_key(connection):
    if connection == "missing":
        row = vm_row(missing=["runtime.connectionState"])
    else:
        row = vm_row(**{"runtime.connectionState": connection, "snapshot": None})
    vm = entity_of(row)
    assert vm.carry_over == VM_KEYS and not vm.values and not vm.cleared


@pytest.mark.parametrize("connection", ["disconnected", "notResponding"])
def test_disconnected_host_carries_all_but_the_connection(connection):
    host = entity_of(host_row(**{"runtime.connectionState": connection, "runtime.bootTime": None}))
    assert host.values == {("host.connection", ""): {"connection_state": connection}}
    assert host.carry_over == HOST_KEYS - {"host.connection"}
    assert not host.cleared


def test_snapshot_tree_counts_nested_nodes_and_finds_the_oldest_in_utc():
    jst = datetime(2026, 11, 1, 10, 0, 0, 123456, tzinfo=JST)  # = 01:00:00Z
    info = Obj(
        rootSnapshotList=[
            tree(
                datetime(2026, 11, 20, tzinfo=timezone.utc),
                tree(datetime(2026, 11, 21, tzinfo=timezone.utc), tree(jst)),
                tree(None),
            ),
            tree(datetime(2026, 11, 5, tzinfo=timezone.utc)),
        ]
    )
    vm = entity_of(vm_row(snapshot=info))
    assert vm.values["vm.snapshots", ""] == {
        "count": 5,
        "oldest_created_at": "2026-11-01T01:00:00Z",
    }


def test_single_snapshot_and_empty_root_list():
    one = entity_of(vm_row(snapshot=Obj(rootSnapshotList=[tree(datetime(2026, 12, 1, tzinfo=timezone.utc))])))
    assert one.values["vm.snapshots", ""] == {
        "count": 1,
        "oldest_created_at": "2026-12-01T00:00:00Z",
    }
    empty = entity_of(vm_row(snapshot=Obj(rootSnapshotList=[])))
    assert empty.values["vm.snapshots", ""] == {"count": 0, "oldest_created_at": None}


def test_snapshot_tree_deeper_than_the_limit_is_cut_and_warned():
    node = tree(datetime(2026, 12, 1, tzinfo=timezone.utc))
    for _ in range(reader.MAX_SNAPSHOT_DEPTH):
        node = tree(datetime(2026, 12, 2, tzinfo=timezone.utc), node)
    observation = normalize(vm_row(snapshot=Obj(rootSnapshotList=[node])))
    snapshots = observation.entities["vm-1"].values["vm.snapshots", ""]
    assert snapshots["count"] == reader.MAX_SNAPSHOT_DEPTH
    assert snapshots["oldest_created_at"] == "2026-12-02T00:00:00Z"
    assert observation.warnings == [
        "スナップショットの木が 64 段を超えた VM が 1 台あり、超えた分は数えませんでした。"
    ]


def test_templates_and_other_types_are_not_entities():
    observation = normalize(
        vm_row("template-1", **{"summary.config.template": True}),
        vm_row("vm-1", drop=["summary.config.template"]),
        PropertyRow(vim.Network("net-1"), {"name": "net"}, set()),
    )
    assert set(observation.entities) - {"ServiceInstance"} == {"vm-1"}


def test_missing_name_is_passed_as_none():
    assert entity_of(vm_row(missing=["name"])).name is None
    assert entity_of(host_row(drop=["name"])).name is None


def test_boot_time_is_utc_seconds_and_round_trips_through_the_saver():
    boot = datetime(2026, 12, 1, 12, 0, 59, 987654, tzinfo=JST)
    host = entity_of(host_row(**{"runtime.bootTime": boot}))
    text = host.values["host.boot", ""]["boot_time"]
    assert text == "2026-12-01T03:00:59Z"
    # 保存の側が読めないと、再起動の判定が黙って普通の変化になる。
    assert _boot_time({"boot_time": text}) == boot.replace(microsecond=0)
    naive = entity_of(host_row(**{"runtime.bootTime": datetime(2026, 12, 1, 3)}))
    assert naive.values["host.boot", ""] == {"boot_time": "2026-12-01T03:00:00Z"}


def _every_variant():
    """パスごとの返り方（値・未設定・missingSet・None）を、電源と接続の状態と組み合わせる。"""
    rows = []
    hows = ("value", "absent", "missing", "none")
    vm_paths = [p for p in VM_STATE_PATHS if p not in {"name", "summary.config.template"}]
    for index, (path, how, power, connection) in enumerate(
        itertools.product(
            vm_paths, hows, ("poweredOn", "poweredOff", "suspended"), ("connected", "disconnected")
        )
    ):
        overrides = {"runtime.powerState": power, "runtime.connectionState": connection}
        if path == "snapshot":
            overrides["snapshot"] = Obj(rootSnapshotList=[tree(NOW)])
        row = vm_row(f"vm-{index}", **overrides)
        if how == "absent":
            row.props.pop(path, None)
        elif how == "missing":
            row.props.pop(path, None)
            row.missing.add(path)
        elif how == "none":
            row.props[path] = None
        rows.append(row)
    for index, (path, how, connection) in enumerate(
        itertools.product(
            [p for p in HOST_STATE_PATHS if p != "name"], hows, ("connected", "disconnected")
        )
    ):
        row = host_row(f"host-{index}", **{"runtime.connectionState": connection})
        if how == "absent":
            row.props.pop(path, None)
        elif how == "missing":
            row.props.pop(path, None)
            row.missing.add(path)
        elif how == "none":
            row.props[path] = None
        rows.append(row)
    return rows


async def test_every_normalized_variant_is_accepted_by_the_saver():
    rows = _every_variant()
    observation = normalize(*rows)
    assert len(observation.entities) == len(rows) + 1  # vCenter 単位の対象（ServiceInstance）
    for entity in observation.entities.values():
        keys = {
            key for key, rule in ENTITY_STATE_RULES.items() if rule.applies_to(entity.entity_type)
        }
        assert_exactly_one_set(entity, keys)
    async with session_scope() as session:
        center = VCenter(name="variants", host="vc.example", username="u", password="p")
        session.add(center)
        await session.flush()
        # 2 回保存する（2 回目は既存の行との比べ合わせと持ち越しを通る）。
        await persist_entity_states(session, center.id, observation)
        await session.flush()
        await persist_entity_states(session, center.id, normalize(*rows))
        await session.flush()
        stored = await session.scalar(
            InventoryEntityState.__table__.select()
            .with_only_columns(InventoryEntityState.__table__.c.id)
            .limit(1)
        )
        assert stored is not None


def raw(ref, props, missing=()):
    return Obj(
        obj=ref,
        propSet=[Obj(name=name, val=val) for name, val in props.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def pc_content(*pages):
    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = list(pages)
    view_manager = Mock()
    view_manager.CreateContainerView.return_value = vim.view.ContainerView("view-1")
    content = Obj(
        rootFolder=vim.Folder("folder-1"),
        propertyCollector=collector,
        viewManager=view_manager,
        about=Obj(instanceUuid="instance"),
    )
    return content, collector


def page(*rows, token=None):
    return Obj(token=token, objects=rows)


@pytest.fixture(autouse=True)
def no_view_rpc(monkeypatch):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)


def test_read_serializes_the_request_with_the_shared_paths(serialize_retrieve_call, monkeypatch):
    content, collector = pc_content(
        page(
            raw(vim.VirtualMachine("vm-1"), vm_props(), missing=["snapshot"]),
            raw(vim.HostSystem("host-1"), host_props()),
        )
    )
    monkeypatch.setattr(reader, "utcnow", lambda: NOW)
    observation = read_entity_states(content, share_deadline=float("inf"), deadline=float("inf"))
    xml = serialize_retrieve_call(collector)
    for path in (*VM_STATE_PATHS, *HOST_STATE_PATHS):
        assert f"<pathSet>{path}</pathSet>".encode() in xml
    (call,) = collector.RetrievePropertiesEx.call_args_list
    (spec,) = call.kwargs["specSet"]
    assert {p.type._wsdlName: list(p.pathSet) for p in spec.propSet} == {
        "VirtualMachine": list(VM_STATE_PATHS),
        "HostSystem": list(HOST_STATE_PATHS),
        "Datastore": ["name", "overallStatus"],
    }
    assert all(isinstance(p.pathSet, list) for p in spec.propSet)
    content.viewManager.CreateContainerView.assert_called_once_with(
        content.rootFolder, [vim.VirtualMachine, vim.HostSystem, vim.Datastore], True
    )
    assert observation.instance_uuid == "instance"
    assert observation.observed_at == NOW
    assert set(observation.entities) - {"ServiceInstance"} == {"vm-1", "host-1"}
    assert "vm.snapshots" in observation.entities["vm-1"].carry_over


def test_read_is_cut_between_pages_after_its_share(monkeypatch):
    # 取り分はページの間の打ち切りに使う。途中までの観測は失敗にする。
    content, collector = pc_content(page(raw(vim.HostSystem("host-1"), host_props()), token="next"))
    ticks = iter([5.0, 10.0])
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: next(ticks))
    with pytest.raises(EntityStateReadTimeout):
        read_entity_states(content, share_deadline=10.0, deadline=100.0)
    collector.CancelRetrievePropertiesEx.assert_called_once_with("next")


def test_read_past_its_share_but_inside_the_deadline_is_kept_with_a_warning(monkeypatch):
    # 1 ページの応答が遅く、読み終えたときに取り分（10 秒）を過ぎていたが、全体の締め切りの内。
    content, _ = pc_content(page(raw(vim.HostSystem("host-1"), host_props())))
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: 5.0)
    ticks = iter([0.0, 25.0])
    monkeypatch.setattr(reader, "monotonic", lambda: next(ticks))
    observation = read_entity_states(content, share_deadline=10.0, deadline=100.0)
    assert set(observation.entities) - {"ServiceInstance"} == {"host-1"}
    assert observation.warnings == ["状態の読み取りに 25.0 秒かかりました（取り分は 10.0 秒）。"]


def test_read_inside_its_share_has_no_warning(monkeypatch):
    content, _ = pc_content(page(raw(vim.HostSystem("host-1"), host_props())))
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: 0.0)
    ticks = iter([0.0, 4.0])
    monkeypatch.setattr(reader, "monotonic", lambda: next(ticks))
    assert read_entity_states(content, share_deadline=10.0, deadline=100.0).warnings == []


def test_read_finished_after_the_deadline_is_a_timeout(monkeypatch):
    content, _ = pc_content(page(raw(vim.HostSystem("host-1"), host_props())))
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: 5.0)
    ticks = iter([0.0, 100.0])
    monkeypatch.setattr(reader, "monotonic", lambda: next(ticks))
    with pytest.raises(EntityStateReadTimeout):
        read_entity_states(content, share_deadline=10.0, deadline=100.0)


def test_targets_seen_by_relations_but_missing_from_the_state_reply_are_carried():
    observation = normalize(vm_row("vm-1"), host_row("host-1"))
    objects = {
        "vm-1": InventoryObjectData("VirtualMachine", "vm"),
        "vm-2": InventoryObjectData("VirtualMachine", "vm2"),
        "host-1": InventoryObjectData("HostSystem", "esx"),
        "host-2": InventoryObjectData("HostSystem", "esx2"),
        "ds-1": InventoryObjectData("Datastore", "ds"),
    }
    carry_over_unreported(observation, objects)
    # データストアも持ち越す（overallStatus。Issue #561）が、数えず警告にも出さない。
    assert set(observation.entities) - {"ServiceInstance"} == {"vm-1", "vm-2", "host-1", "host-2", "ds-1"}
    assert observation.entities["ds-1"].carry_over == {"datastore.overall_status"}
    vm = observation.entities["vm-2"]
    assert (vm.entity_type, vm.name) == ("VirtualMachine", "vm2")
    assert vm.carry_over == VM_KEYS and not vm.values and not vm.cleared
    host = observation.entities["host-2"]
    assert (host.entity_type, host.name) == ("HostSystem", "esx2")
    assert host.carry_over == HOST_KEYS - {"host.connection"}
    assert host.cleared == {"host.connection"} and not host.values
    assert observation.warnings == [
        "関係の読み取りでは見えたのに状態の応答に無かった VM が 1 台、ホストが 1 台あり、"
        "前回の値を引き継ぎました（ホストの接続の状態は消しました）。"
    ]
    # 応答にあった対象は変えない。
    assert observation.entities["vm-1"].values == entity_of(vm_row("vm-1")).values


def test_nothing_is_added_when_every_relation_target_is_in_the_reply():
    observation = normalize(vm_row("vm-1"))
    carry_over_unreported(observation, {"vm-1": InventoryObjectData("VirtualMachine", "vm")})
    assert set(observation.entities) - {"ServiceInstance"} == {"vm-1"} and observation.warnings == []
    only_vms = normalize(vm_row("vm-1"))
    carry_over_unreported(only_vms, {"vm-2": InventoryObjectData("VirtualMachine", "vm2")})
    assert only_vms.warnings == [
        "関係の読み取りでは見えたのに状態の応答に無かった VM が 1 台あり、前回の値を引き継ぎました。"
    ]
