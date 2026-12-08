"""ホストのセンサーと overallStatus の読み取りと正規化を試験する（Issue #561）。

規則の正本は ``docs/plans/2026-12-08-entity-state.md`` の 3.7 である。pyVmomi の値は、本物の型で
組み立て、SOAP に直列化してから読み戻したもので正規化する（PR #399 の注意。偽のオブジェクトでは
属性の名前の誤りや配列の型の誤りを拾えない）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import SoapAdapter, vim, vmodl

from vcenter_event_assistant.collectors import entity_state as reader
from vcenter_event_assistant.collectors.entity_state import (
    DATASTORE_STATE_PATHS,
    ENTITY_STATE_PATHS,
    HOST_SENSOR_KEYS,
    HOST_SENSOR_PATHS,
    HOST_STATE_PATHS,
    MAX_ELEMENTS_PER_KEY,
    MAX_SENSOR_NAME_LENGTH,
    VM_STATE_PATHS,
    HostPatch,
    HostReadOutcome,
    HostSensorRead,
    SensorPages,
    apply_host_read,
    carry_over_unreported,
    connected_hosts,
    health_patch,
    normalize_entity_states,
    normalize_health_runtime,
    read_entity_states,
    read_health_rows,
)
from vcenter_event_assistant.collectors.inventory import InventoryObjectData
from vcenter_event_assistant.collectors.inventory_config import PropertyRow
from vcenter_event_assistant.services.entity_state import ENTITY_STATE_RULES

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
HEALTH = "runtime.healthSystemRuntime"
HOST_KEYS = {
    "host.boot",
    "host.maintenance",
    "host.connection",
    "host.overall_status",
    *HOST_SENSOR_KEYS,
    # Issue #565: 時刻と NTP も、切断中のホストでは持ち越す。
    "host.time",
    "host.ntp",
    # Issue #565 の 2 つ目: 証明書も持ち越す。
    "host.certificate",
}


def desc(key):
    return vim.ElementDescription(key=key, label=f"label-{key}", summary=f"summary-{key}")


def sensor(name="CPU1 Temp", *, health="green", reading=4500, modifier=-2, base="Degrees C",
           rate=None, kind="temperature", sensor_id=None, number=None):
    return vim.host.NumericSensorInfo(
        name=name,
        healthState=desc(health) if health is not None else None,
        currentReading=reading,
        unitModifier=modifier,
        baseUnits=base,
        rateUnits=rate,
        sensorType=kind,
        id=sensor_id,
        sensorNumber=number,
        timeStamp="2026-12-08T00:00:00Z",
        fru=vim.host.Fru(
            type="board", partName="p", partNumber="n", manufacturer="m", serialNumber="SECRET-SERIAL"
        ),
    )


def element(name, status="Green"):
    return vim.host.HardwareStatusInfo.HardwareElementInfo(name=name, status=desc(status))


def storage(name, status="Green"):
    return vim.host.HardwareStatusInfo.StorageStatusInfo(
        name=name,
        status=desc(status),
        operationalInfo=[
            vim.host.HardwareStatusInfo.StorageStatusInfo.OperationalInfo(
                property="Serial", value="SECRET-WWN"
            )
        ],
    )


def runtime(sensors=None, *, memory=None, cpu=None, disks=None, hardware=True):
    """本物の型で組み立て、SOAP に直列化して読み戻す（実機の応答と同じ型・配列になる）。"""
    info = None
    if hardware and (memory is not None or cpu is not None or disks is not None):
        info = vim.host.HardwareStatusInfo(
            memoryStatusInfo=list(memory or []),
            cpuStatusInfo=list(cpu or []),
            storageStatusInfo=list(disks or []),
        )
    value = vim.host.HealthStatusSystem.Runtime(
        systemHealthInfo=(
            vim.host.SystemHealthInfo(numericSensorInfo=list(sensors))
            if sensors is not None
            else None
        ),
        hardwareStatusInfo=info,
    )
    # 版を指定しないと古い版（2.5）で直列化され、版 11 で入った id などが落ちる。実機は交渉した版で返す。
    xml = SoapAdapter.Serialize(value, version="vim.version.v8_0_3_0")
    return SoapAdapter.Deserialize(xml, vim.host.HealthStatusSystem.Runtime)


def test_old_api_versions_do_not_carry_the_sensor_id():
    # ESXi の版によって id が無い（版 11 より前）。その形も同じ正規化を通る。
    old = SoapAdapter.Deserialize(
        SoapAdapter.Serialize(vim.host.HealthStatusSystem.Runtime(
            systemHealthInfo=vim.host.SystemHealthInfo(numericSensorInfo=[sensor(sensor_id="7")])
        )),
        vim.host.HealthStatusSystem.Runtime,
    )
    health = normalize_health_runtime(old)
    assert list(health.sensors) == ["temperature/CPU1 Temp"]


def host_row(moid="host-1", **overrides):
    props = {
        "name": "esx",
        "runtime.connectionState": "connected",
        "runtime.bootTime": datetime(2026, 12, 1, 3, tzinfo=timezone.utc),
        "runtime.inMaintenanceMode": False,
        "overallStatus": "green",
    }
    props.update(overrides)
    missing = {path for path, value in overrides.items() if value is _MISSING}
    props = {k: v for k, v in props.items() if v is not _MISSING and v is not _ABSENT}
    return PropertyRow(vim.HostSystem(moid), props, missing)


def health_row(moid="host-1", value=None, *, missing=False, absent=False):
    props = {} if absent or missing else {HEALTH: value}
    return PropertyRow(vim.HostSystem(moid), props, {HEALTH} if missing else set())


_MISSING = object()
_ABSENT = object()


def merge_health_rows(observation, rows, *, complete):
    """読んだ行を、本体と同じ経路（ページごとの正規化と、保存の側での合流）で観測に合わせる。"""
    pages = SensorPages(connected_hosts(observation, HOST_SENSOR_KEYS))
    pages.add(rows)
    apply_host_read(observation, pages.outcome(complete=complete))


def normalize(*rows):
    return normalize_entity_states(rows, instance_uuid="instance", started_at=NOW, observed_at=NOW)


def assert_exactly_one_set(entity):
    keys = {key for key, rule in ENTITY_STATE_RULES.items() if rule.applies_to(entity.entity_type)}
    values = {key for key, _ in entity.values}
    assert values | entity.carry_over | entity.cleared == keys
    assert not values & entity.carry_over and not values & entity.cleared
    assert not entity.carry_over & entity.cleared


# --- パスと規則 ---------------------------------------------------------------


def test_paths_include_overall_status_and_the_datastore_and_sensors_are_a_separate_request():
    assert ENTITY_STATE_PATHS == {
        vim.VirtualMachine: VM_STATE_PATHS,
        vim.HostSystem: HOST_STATE_PATHS,
        vim.Datastore: DATASTORE_STATE_PATHS,
    }
    assert "overallStatus" in HOST_STATE_PATHS
    assert DATASTORE_STATE_PATHS == ("name", "overallStatus")
    assert HOST_SENSOR_PATHS == ("runtime.healthSystemRuntime",)
    # 重い healthSystemRuntime は、VM とホストの状態の要求に入れない。
    assert HEALTH not in HOST_STATE_PATHS


def test_rules_for_the_new_keys():
    rules = ENTITY_STATE_RULES
    assert rules["host.overall_status"].history and not rules["host.overall_status"].elements
    assert rules["datastore.overall_status"].applies_to("Datastore")
    assert not rules["datastore.overall_status"].applies_to("HostSystem")
    assert not rules["host.sensors"].history and not rules["host.sensors"].elements
    sensor_rule = rules["host.sensor"]
    assert sensor_rule.elements and sensor_rule.history
    assert sensor_rule.hash_fields == ("health",) and sensor_rule.refresh_value
    hardware = rules["host.hardware_status"]
    assert hardware.elements and hardware.history and hardware.hash_fields == ("status",)


# --- センサーの正規化 ---------------------------------------------------------


def test_numeric_sensor_becomes_state_and_raw_reading_without_label_timestamp_or_fru():
    health = normalize_health_runtime(
        runtime([sensor(sensor_id="0.32.0.1", rate="per second", health="Yellow")])
    )
    assert health.sensors == {
        "id:0.32.0.1": {
            "name": "CPU1 Temp",
            "type": "temperature",
            "health": "yellow",
            "reading": 4500,
            "unit_modifier": -2,
            "base_units": "Degrees C",
            "rate_units": "per second",
        }
    }
    text = repr(health)
    for hidden in ("label-", "summary-", "SECRET", "2026-12-08T00:00:00Z"):
        assert hidden not in text


def test_sensor_without_id_uses_type_and_name_and_duplicates_get_a_number():
    health = normalize_health_runtime(
        runtime(
            [
                sensor("Fan 1", kind="fan", base="RPM", modifier=0, reading=5000),
                sensor("Fan 1", kind="fan", base="RPM", modifier=0, reading=5100),
                sensor("Fan 1", kind="fan", base="RPM", modifier=0, reading=5200),
                sensor("Fan 1", kind="temperature"),
            ]
        )
    )
    assert list(health.sensors) == ["fan/Fan 1", "fan/Fan 1#2", "fan/Fan 1#3", "temperature/Fan 1"]
    assert [v["reading"] for v in list(health.sensors.values())[:3]] == [5000, 5100, 5200]
    assert health.duplicates == 2


def test_duplicate_ids_are_numbered_too():
    health = normalize_health_runtime(
        runtime([sensor("a", sensor_id="7"), sensor("b", sensor_id="7")])
    )
    assert list(health.sensors) == ["id:7", "id:7#2"]
    assert health.duplicates == 1


def test_long_names_are_cut_before_making_the_element_and_the_value_stays_small():
    long_name = "温" * 2000
    health = normalize_health_runtime(runtime([sensor(long_name, kind="temperature")]))
    ((element_id, value),) = health.sensors.items()
    assert len(value["name"]) == MAX_SENSOR_NAME_LENGTH
    assert len(element_id) <= 512
    # 要約（_too_large）に入ると状態（health）が今の値から消えるので、上限の内に収める。
    from vcenter_event_assistant.collectors.config_values import encode

    assert len(encode(value).encode("utf-8")) <= 1024


@pytest.mark.parametrize("key, expected", [("green", "green"), ("Red", "red"), ("Unknown", "unknown"),
                                            ("Sensor-Odd", "sensor-odd")])
def test_health_key_is_lowercased_and_unknown_keys_are_kept(key, expected):
    health = normalize_health_runtime(runtime([sensor(health=key)]))
    assert next(iter(health.sensors.values()))["health"] == expected


def test_missing_health_state_is_null():
    health = normalize_health_runtime(runtime([sensor(health=None)]))
    assert next(iter(health.sensors.values()))["health"] is None


def test_reading_is_kept_as_reported_including_zero_and_negative():
    health = normalize_health_runtime(runtime([sensor("a", reading=0), sensor("b", reading=-5, modifier=1)]))
    assert [v["reading"] for v in health.sensors.values()] == [0, -5]
    assert [v["unit_modifier"] for v in health.sensors.values()] == [-2, 1]


def test_hardware_status_elements_are_category_and_name_without_operational_info():
    health = normalize_health_runtime(
        runtime(
            [sensor()],
            memory=[element("DIMM A1", "Green")],
            cpu=[element("CPU 1", "Yellow")],
            disks=[storage("Disk 0", "Red")],
        )
    )
    assert health.hardware == {
        "memory/DIMM A1": {"category": "memory", "name": "DIMM A1", "status": "green"},
        "cpu/CPU 1": {"category": "cpu", "name": "CPU 1", "status": "yellow"},
        "storage/Disk 0": {"category": "storage", "name": "Disk 0", "status": "red"},
    }
    assert "SECRET" not in repr(health)


def test_summary_counts_and_elements_cap():
    many = [sensor(f"s{i}") for i in range(MAX_ELEMENTS_PER_KEY + 5)]
    health = normalize_health_runtime(runtime(many, memory=[element("DIMM")]))
    assert len(health.sensors) == MAX_ELEMENTS_PER_KEY
    assert health.dropped == 5
    assert health.summary == {
        "available": True,
        "runtime": True,
        "numeric_sensors": MAX_ELEMENTS_PER_KEY + 5,
        "hardware_elements": 1,
        "dropped": 5,
        "non_hardware_sensors": 0,
    }


def test_no_runtime_means_no_information():
    health = normalize_health_runtime(None)
    assert health.sensors is None and health.hardware is None
    assert health.summary == {
        "available": False,
        "runtime": False,
        "numeric_sensors": None,
        "hardware_elements": None,
        "dropped": 0,
        "non_hardware_sensors": 0,
    }


def test_runtime_with_zero_sensors_and_no_hardware_status_is_not_available():
    # 実機（物理マシン）で観測した形: healthSystemRuntime は返るが数値のセンサーは 0 件、
    # hardwareStatusInfo は無い。
    health = normalize_health_runtime(runtime([], hardware=False))
    assert health.sensors is None and health.hardware is None
    assert health.summary == {
        "available": False,
        "runtime": True,
        "numeric_sensors": 0,
        "hardware_elements": None,
        "dropped": 0,
        "non_hardware_sensors": 0,
    }


def test_runtime_without_system_health_info_but_with_hardware_status():
    health = normalize_health_runtime(runtime(None, cpu=[element("CPU 1")]))
    assert health.sensors is None
    assert list(health.hardware) == ["cpu/CPU 1"]
    assert health.summary["available"] is True
    assert health.summary["numeric_sensors"] is None


# --- 観測への合流 -------------------------------------------------------------


def test_connected_host_starts_with_sensor_keys_carried_and_records_overall_status():
    host = normalize(host_row()).entities["host-1"]
    assert host.values["host.overall_status", ""] == {"status": "green"}
    assert set(HOST_SENSOR_KEYS) <= host.carry_over
    assert_exactly_one_set(host)


@pytest.mark.parametrize("how", ["missing", "absent", "none"])
def test_unreadable_overall_status_is_carried(how):
    value = {"missing": _MISSING, "absent": _ABSENT, "none": None}[how]
    host = normalize(host_row(overallStatus=value)).entities["host-1"]
    assert "host.overall_status" in host.carry_over
    assert_exactly_one_set(host)


def test_disconnected_host_carries_overall_status_and_sensors():
    host = normalize(host_row(**{"runtime.connectionState": "disconnected"})).entities["host-1"]
    assert host.values == {("host.connection", ""): {"connection_state": "disconnected"}}
    assert host.carry_over == HOST_KEYS - {"host.connection"}
    assert_exactly_one_set(host)


def test_datastore_overall_status_is_recorded_and_unreadable_is_carried():
    observation = normalize(
        PropertyRow(vim.Datastore("ds-1"), {"name": "ds", "overallStatus": "yellow"}, set()),
        PropertyRow(vim.Datastore("ds-2"), {"name": "ds2"}, {"overallStatus"}),
        PropertyRow(vim.Datastore("ds-3"), {"name": "ds3", "overallStatus": None}, set()),
    )
    ds1, ds2, ds3 = (observation.entities[m] for m in ("ds-1", "ds-2", "ds-3"))
    assert ds1.entity_type == "Datastore" and ds1.name == "ds"
    assert ds1.values == {("datastore.overall_status", ""): {"status": "yellow"}}
    assert ds2.carry_over == {"datastore.overall_status"} and not ds2.values
    assert ds3.carry_over == {"datastore.overall_status"}
    for entity in (ds1, ds2, ds3):
        assert_exactly_one_set(entity)


def test_merge_records_sensors_for_read_hosts():
    observation = normalize(host_row("host-1"), host_row("host-2"))
    merge_health_rows(
        observation,
        [health_row("host-1", runtime([sensor(sensor_id="1")], cpu=[element("CPU 1")]))],
        complete=True,
    )
    host = observation.entities["host-1"]
    assert host.values["host.sensor", "id:1"]["health"] == "green"
    assert host.values["host.hardware_status", "cpu/CPU 1"]["status"] == "green"
    assert host.values["host.sensors", ""]["available"] is True
    assert not set(HOST_SENSOR_KEYS) & host.carry_over
    # 応答に無かったホストは持ち越す。
    assert set(HOST_SENSOR_KEYS) <= observation.entities["host-2"].carry_over
    for entity in observation.entities.values():
        assert_exactly_one_set(entity)
    assert observation.warnings == ["センサーの応答に無かったホストが 1 台あり、前回の値を引き継ぎました。"]


def test_host_without_information_is_recorded_and_its_elements_carried_without_a_warning():
    # 物理マシンでも起こる普通の経路なので、毎回の警告にはしない（受け入れ条件 3）。
    observation = normalize(host_row())
    merge_health_rows(observation, [health_row("host-1", runtime([], hardware=False))], complete=True)
    host = observation.entities["host-1"]
    assert host.values["host.sensors", ""]["available"] is False
    assert {"host.sensor", "host.hardware_status"} <= host.carry_over
    assert observation.warnings == []
    assert_exactly_one_set(host)


@pytest.mark.parametrize("how", ["none", "absent"])
def test_host_returning_no_runtime_is_recorded_as_not_available(how):
    observation = normalize(host_row())
    row = health_row("host-1", None, absent=how == "absent")
    merge_health_rows(observation, [row], complete=True)
    host = observation.entities["host-1"]
    assert host.values["host.sensors", ""]["runtime"] is False
    assert {"host.sensor", "host.hardware_status"} <= host.carry_over


def test_missing_set_carries_every_sensor_key():
    observation = normalize(host_row())
    merge_health_rows(observation, [health_row("host-1", missing=True)], complete=True)
    host = observation.entities["host-1"]
    assert set(HOST_SENSOR_KEYS) <= host.carry_over
    assert not any(key in HOST_SENSOR_KEYS for key, _ in host.values)


def test_disconnected_hosts_are_not_merged():
    observation = normalize(host_row(**{"runtime.connectionState": "notResponding"}))
    merge_health_rows(observation, [health_row("host-1", runtime([sensor()]))], complete=True)
    host = observation.entities["host-1"]
    assert set(HOST_SENSOR_KEYS) <= host.carry_over
    assert observation.warnings == []


def test_incomplete_read_carries_the_rest_and_warns():
    observation = normalize(host_row("host-1"), host_row("host-2"), host_row("host-3"))
    merge_health_rows(observation, [health_row("host-1", runtime([sensor()]))], complete=False)
    assert "host.sensors" not in observation.entities["host-1"].carry_over
    assert observation.warnings == [
        "センサーの読み取りが上限の時間を超えたため、2 台のホストは前回の値を引き継ぎました"
        "（次の回はこれらのホストから読みます）。"
    ]


def test_duplicates_and_dropped_are_warned():
    observation = normalize(host_row())
    many = [sensor("x") for _ in range(3)] + [sensor(f"s{i}") for i in range(MAX_ELEMENTS_PER_KEY)]
    merge_health_rows(observation, [health_row("host-1", runtime(many))], complete=True)
    # 重複は警告にしない（ログだけ）。上限を超えた分は警告に残す。
    assert observation.warnings == [
        f"1 台のホストで要素の数が上限（{MAX_ELEMENTS_PER_KEY}）を超え、3 件を記録しませんでした。",
    ]


def test_carry_over_unreported_includes_datastores_and_new_host_keys():
    observation = normalize()
    carry_over_unreported(
        observation,
        {
            "host-1": InventoryObjectData("HostSystem", "esx"),
            "ds-1": InventoryObjectData("Datastore", "ds"),
        },
    )
    host = observation.entities["host-1"]
    assert host.carry_over == HOST_KEYS - {"host.connection"}
    assert observation.entities["ds-1"].carry_over == {"datastore.overall_status"}
    for entity in observation.entities.values():
        assert_exactly_one_set(entity)


# --- 読み取り -----------------------------------------------------------------


def raw(ref, props, missing=()):
    return Obj(
        obj=ref,
        propSet=[Obj(name=name, val=val) for name, val in props.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def page(*rows, token=None):
    return Obj(token=token, objects=rows)


def pc_content(pages, *, continue_pages=()):
    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = list(pages)
    collector.ContinueRetrievePropertiesEx.side_effect = list(continue_pages)
    view_manager = Mock()
    view_manager.CreateContainerView.return_value = vim.view.ContainerView("view-1")
    content = Obj(
        rootFolder=vim.Folder("folder-1"),
        propertyCollector=collector,
        viewManager=view_manager,
        about=Obj(instanceUuid="instance"),
    )
    return content, collector


@pytest.fixture(autouse=True)
def no_view_rpc(monkeypatch):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)


def main_props():
    return {
        "name": "esx",
        "runtime.connectionState": "connected",
        "runtime.bootTime": NOW,
        "runtime.inMaintenanceMode": False,
        "overallStatus": "green",
    }


def requested(call):
    """1 回の要求で明示したホストの moid（並びの順）。"""
    (spec,) = call.kwargs["specSet"]
    return [object_spec.obj._moId for object_spec in spec.objectSet]


def sensor_page(*moids, token=None):
    return page(*(raw(vim.HostSystem(moid), {HEALTH: runtime([sensor(sensor_id="1")])}) for moid in moids),
                token=token)


def test_base_read_is_one_request_without_sensors_and_carries_sensor_keys():
    content, collector = pc_content(
        [page(raw(vim.HostSystem("host-1"), main_props()),
              raw(vim.Datastore("ds-1"), {"name": "d", "overallStatus": "green"}))]
    )
    observation = read_entity_states(content, share_deadline=float("inf"), deadline=float("inf"))
    assert collector.RetrievePropertiesEx.call_count == 1
    (main_spec,) = collector.RetrievePropertiesEx.call_args.kwargs["specSet"]
    assert {p.type._wsdlName for p in main_spec.propSet} == {"VirtualMachine", "HostSystem", "Datastore"}
    assert set(HOST_SENSOR_KEYS) <= observation.entities["host-1"].carry_over
    assert observation.entities["ds-1"].values == {("datastore.overall_status", ""): {"status": "green"}}
    assert observation.warnings == []
    assert connected_hosts(observation, HOST_SENSOR_KEYS) == ["host-1"]


def test_sensor_request_names_the_hosts_pages_and_serializes(serialize_retrieve_call, monkeypatch):
    content, collector = pc_content([sensor_page("host-1")])
    monkeypatch.setattr(reader, "utcnow", lambda: NOW)
    outcome = HostSensorRead().read(content, ["host-1"], deadline=float("inf"))
    xml = serialize_retrieve_call(collector)
    assert f"<pathSet>{HEALTH}</pathSet>".encode() in xml
    (call,) = collector.RetrievePropertiesEx.call_args_list
    (spec,) = call.kwargs["specSet"]
    assert [(p.type._wsdlName, list(p.pathSet)) for p in spec.propSet] == [("HostSystem", [HEALTH])]
    assert all(isinstance(p.pathSet, list) for p in spec.propSet)
    assert requested(call) == ["host-1"]
    assert call.kwargs["options"].maxObjects == reader.SENSOR_PAGE_SIZE
    # 基本の観測とは別の要求なので、ContainerView は作らない。
    content.viewManager.CreateContainerView.assert_not_called()
    assert outcome.warnings == () and outcome.finished_at == NOW
    assert outcome.hosts == 1 and outcome.elements == 1
    patch = outcome.patches["host-1"]
    assert patch.keys == {"host.sensors", "host.sensor"}
    assert patch.values["host.sensor", "id:1"]["health"] == "green"


def test_apply_moves_keys_from_carry_over_to_values_and_advances_observed_at():
    observation = normalize(host_row("host-1"), host_row("host-2"))
    later = NOW + timedelta(seconds=30)
    outcome = HostReadOutcome(
        patches={"host-1": health_patch(normalize_health_runtime(runtime([sensor(sensor_id="1")])))},
        warnings=("w",),
        finished_at=later,
        hosts=2,
        elements=1,
    )
    apply_host_read(observation, outcome)
    assert observation.entities["host-1"].values["host.sensor", "id:1"]["health"] == "green"
    assert "host.sensors" not in observation.entities["host-1"].carry_over
    assert set(HOST_SENSOR_KEYS) <= observation.entities["host-2"].carry_over
    assert observation.warnings == ["w"] and observation.observed_at == later
    for entity in observation.entities.values():
        assert_exactly_one_set(entity)


def test_apply_checks_every_patch_before_changing_anything():
    observation = normalize(host_row("host-1"), host_row("host-2"))
    good = health_patch(normalize_health_runtime(runtime([sensor(sensor_id="1")])))
    bad = HostPatch(frozenset({"host.sensors"}), {("host.sensors", ""): {}, ("host.boot", ""): {}})
    with pytest.raises(ValueError):
        apply_host_read(
            observation,
            HostReadOutcome({"host-1": good, "host-2": bad}, (), NOW, 2, 1),
        )
    for moid in ("host-1", "host-2"):
        assert set(HOST_SENSOR_KEYS) <= observation.entities[moid].carry_over
    assert not any(key == "host.sensor" for key, _ in observation.entities["host-1"].values)


def test_sensor_read_failure_returns_a_warning_and_keeps_what_was_read():
    hosts = [f"host-{i:02d}" for i in range(25)]
    content, collector = pc_content([sensor_page(*hosts[:20])] + [vim.fault.NoPermission()] * 4)
    outcome = HostSensorRead().read(content, hosts, deadline=float("inf"))
    assert set(outcome.patches) == set(hosts[:20])
    # 2 ページ目の失敗の後、1 台ずつの読み直しが 3 台続けて失敗したので打ち切った。
    assert outcome.failed == tuple(hosts[20:23])
    assert outcome.warnings == (
        "ホストのセンサーを読めませんでした（NoPermission）。2 台のホストは前回の値を引き継ぎました。",
        "センサーを読めなかったホストが 3 台あり（NoPermission）、前回の値を引き継ぎました"
        "（次の回は後に回します）。",
    )


def test_sensor_read_is_cut_between_requests_and_keeps_what_was_read(monkeypatch):
    hosts = [f"host-{i:02d}" for i in range(25)]
    content, collector = pc_content([sensor_page(*hosts[:20]), sensor_page(*hosts[20:])])
    ticks = iter([0.0, 50.0])
    monkeypatch.setattr(reader, "monotonic", lambda: next(ticks))
    outcome = HostSensorRead().read(content, hosts, deadline=10.0)
    assert collector.RetrievePropertiesEx.call_count == 1
    assert set(outcome.patches) == set(hosts[:20])
    assert outcome.warnings == (
        "センサーの読み取りが上限の時間を超えたため、5 台のホストは前回の値を引き継ぎました"
        "（次の回はこれらのホストから読みます）。",
    )


def test_sensor_read_is_cut_inside_a_paged_reply(monkeypatch):
    content, collector = pc_content([sensor_page("host-1", token="next")])
    ticks = iter([0.0, 50.0])
    monkeypatch.setattr(reader, "monotonic", lambda: next(ticks))
    outcome = HostSensorRead().read(content, ["host-1", "host-2"], deadline=10.0)
    collector.CancelRetrievePropertiesEx.assert_called_once_with("next")
    assert set(outcome.patches) == {"host-1"}
    assert "1 台のホストは前回の値を引き継ぎました" in outcome.warnings[0]


def test_sensor_read_is_skipped_when_the_limit_is_already_used(monkeypatch):
    content, collector = pc_content([])
    monkeypatch.setattr(reader, "monotonic", lambda: 20.0)
    outcome = HostSensorRead().read(content, ["host-1"], deadline=10.0)
    collector.RetrievePropertiesEx.assert_not_called()
    assert outcome.patches == {}
    assert "1 台のホストは前回の値を引き継ぎました" in outcome.warnings[0]


def test_each_request_is_normalized_as_it_arrives(monkeypatch):
    hosts = [f"host-{i:02d}" for i in range(25)]
    content, collector = pc_content([sensor_page(*hosts[:20]), sensor_page(*hosts[20:])])
    sizes = []
    real_add = reader.SensorPages.add

    def add(self, rows):
        rows = list(rows)
        sizes.append(len(rows))
        real_add(self, rows)

    monkeypatch.setattr(reader.SensorPages, "add", add)
    outcome = HostSensorRead().read(content, hosts, deadline=float("inf"))
    assert sizes == [20, 5]
    assert [requested(call) for call in collector.RetrievePropertiesEx.call_args_list] == [hosts[:20], hosts[20:]]
    assert len(outcome.patches) == 25


def test_hosts_are_read_from_the_oldest_read_and_unread_hosts_first():
    last = {
        "host-a": NOW,
        "host-b": NOW - timedelta(hours=1),
        "host-c": NOW + timedelta(minutes=5),
    }
    order = HostSensorRead(last_read=last).order(["host-a", "host-b", "host-c", "host-new"])
    assert order == ["host-new", "host-b", "host-a", "host-c"]
    content, collector = pc_content([sensor_page("host-new", "host-b", "host-a", "host-c")])
    HostSensorRead(last_read=last).read(content, ["host-a", "host-b", "host-c", "host-new"], deadline=float("inf"))
    assert requested(collector.RetrievePropertiesEx.call_args) == order


def test_hosts_left_over_by_a_cut_are_read_first_next_time(monkeypatch):
    # 1 回目は 20 台で上限を超えた。読めたホストの時刻だけが進むので、2 回目は残りの 5 台から読む。
    hosts = [f"host-{i:02d}" for i in range(25)]
    first_read = dict.fromkeys(hosts[:20], NOW)
    content, collector = pc_content([sensor_page(*hosts[20:], *hosts[:15])])
    HostSensorRead(last_read=first_read).read(content, hosts, deadline=float("inf"))
    assert requested(collector.RetrievePropertiesEx.call_args_list[0])[:5] == hosts[20:]


def test_a_host_removed_after_the_relations_read_is_dropped_and_the_request_retried():
    content, collector = pc_content(
        [vmodl.fault.ManagedObjectNotFound(obj=vim.HostSystem("host-gone")), sensor_page("host-1")]
    )
    outcome = HostSensorRead().read(content, ["host-1", "host-gone"], deadline=float("inf"))
    first, second = collector.RetrievePropertiesEx.call_args_list
    assert requested(first) == ["host-1", "host-gone"] and requested(second) == ["host-1"]
    assert set(outcome.patches) == {"host-1"}
    # 応答に無かったホストと同じく持ち越す。
    assert outcome.warnings == ("センサーの応答に無かったホストが 1 台あり、前回の値を引き継ぎました。",)


def test_not_found_for_an_object_outside_the_request_is_a_failure():
    content, collector = pc_content([vmodl.fault.ManagedObjectNotFound(obj=vim.HostSystem("other"))])
    outcome = HostSensorRead().read(content, ["host-1"], deadline=float("inf"))
    # 1 台だけの要求なので、読み直さずにそのホストの失敗にする。
    assert collector.RetrievePropertiesEx.call_count == 1
    assert outcome.failed == ("host-1",)
    assert outcome.warnings == (
        "センサーを読めなかったホストが 1 台あり（ManagedObjectNotFound）、前回の値を引き継ぎました"
        "（次の回は後に回します）。",
    )


def test_a_normalization_failure_leaves_that_host_carried_with_a_warning(monkeypatch):
    content, _ = pc_content([sensor_page("host-1", "host-2")])
    real = reader.normalize_health_runtime
    calls = iter([RuntimeError("boom"), None])

    def flaky(value):
        error = next(calls)
        if error is not None:
            raise error
        return real(value)

    monkeypatch.setattr(reader, "normalize_health_runtime", flaky)
    outcome = HostSensorRead().read(content, ["host-1", "host-2"], deadline=float("inf"))
    assert set(outcome.patches) == {"host-2"}
    assert outcome.warnings == ("センサーの値を正規化できなかったホストが 1 台あり、前回の値を引き継ぎました。",)


def test_probe_reader_returns_every_row():
    content, _ = pc_content([sensor_page("host-1", "host-2")])
    rows, complete = read_health_rows(content, ["host-1", "host-2"], deadline=float("inf"))
    assert complete and [row.ref._moId for row in rows] == ["host-1", "host-2"]


# --- レビューの指摘（9445dbf5 の後） ---------------------------------------------------

# pyVmomi の vim.host.NumericSensorInfo.SensorType の値（.venv で確かめた 13 個）。
SENSOR_TYPE_ENUM = {
    "fan", "power", "temperature", "voltage", "other", "processor", "memory", "storage",
    "systemBoard", "battery", "bios", "cable", "watchdog",
}
_C0_OR_DEL = {chr(code) for code in range(0x20)} | {"\x7f"}


def plain_sensor(name, *, kind="temperature", health="green", base="Degrees C", rate="\x01x",
                 number=None, reading=1):
    """制御文字は SOAP（XML 1.0）を通らないので、正規化だけを確かめる偽の値を使う。"""
    return Obj(
        name=name, sensorType=kind, id=None, sensorNumber=number, currentReading=reading,
        unitModifier=0, baseUnits=base, rateUnits=rate, healthState=Obj(key=health),
    )


def plain_runtime(sensors=(), hardware=()):
    return Obj(
        systemHealthInfo=Obj(numericSensorInfo=list(sensors)),
        hardwareStatusInfo=Obj(memoryStatusInfo=list(hardware), cpuStatusInfo=[], storageStatusInfo=[])
        if hardware else None,
    )


def test_sensor_type_enum_is_the_one_in_pyvmomi():
    assert set(vim.host.NumericSensorInfo.SensorType.values) == SENSOR_TYPE_ENUM
    # 外すのは、ハードウェアでないと分かっている種類だけ（小文字で持つ）。
    assert reader.NON_HARDWARE_SENSOR_TYPES == frozenset({"software components"})


def test_control_characters_are_removed_from_every_text():
    health = normalize_health_runtime(
        plain_runtime(
            [plain_sensor("CPU\x00 1\x1f\x7fTemp", base="Deg\x00rees", health="Gr\x00een")],
            [Obj(name="DIMM\x00A1\n", status=Obj(key="Ye\x7fllow"))],
        )
    )
    ((element, value),) = health.sensors.items()
    assert element == "temperature/CPU 1Temp"
    assert value["name"] == "CPU 1Temp"
    assert value["base_units"] == "Degrees" and value["rate_units"] == "x"
    assert value["health"] == "green"
    ((hw_element, hw_value),) = health.hardware.items()
    assert hw_element == "memory/DIMMA1" and hw_value["status"] == "yellow"
    texts = [element, hw_element, *(v for v in [*value.values(), *hw_value.values()] if isinstance(v, str))]
    assert not any(set(text) & _C0_OR_DEL for text in texts)


def test_duplicate_numbering_and_the_cap_do_not_depend_on_the_response_order():
    items = [
        plain_sensor("Fan 1", kind="fan", health="red", base="RPM"),
        plain_sensor("Fan 1", kind="fan", health="green", base="RPM"),
        plain_sensor("Fan 1", kind="fan", health="green", base="Percent"),
        plain_sensor("Fan 2", kind="fan", number=7, reading=70),
        plain_sensor("Fan 2", kind="fan", number=3, reading=30),
    ]
    forward = normalize_health_runtime(plain_runtime(items))
    backward = normalize_health_runtime(plain_runtime(list(reversed(items))))
    assert forward.sensors == backward.sensors
    # 番号（sensorNumber）、単位、状態の順で並べてから番号を付ける。
    assert {e: (v["base_units"], v["health"]) for e, v in forward.sensors.items()} == {
        "fan/Fan 1": ("Percent", "green"),
        "fan/Fan 1#2": ("RPM", "green"),
        "fan/Fan 1#3": ("RPM", "red"),
        "fan/Fan 2": ("Degrees C", "green"),
        "fan/Fan 2#2": ("Degrees C", "green"),
    }
    assert forward.sensors["fan/Fan 2"]["reading"] == 30
    many = [plain_sensor(f"s{i:04d}") for i in range(MAX_ELEMENTS_PER_KEY + 5)]
    kept = normalize_health_runtime(plain_runtime(many)).sensors
    assert kept.keys() == normalize_health_runtime(plain_runtime(list(reversed(many)))).sensors.keys()
    assert "temperature/s0000" in kept and f"temperature/s{MAX_ELEMENTS_PER_KEY + 4:04d}" not in kept


def test_hardware_numbering_does_not_depend_on_the_response_order():
    items = [Obj(name="DIMM", status=Obj(key="Red")), Obj(name="DIMM", status=Obj(key="Green"))]
    forward = normalize_health_runtime(plain_runtime(hardware=items)).hardware
    backward = normalize_health_runtime(plain_runtime(hardware=list(reversed(items)))).hardware
    assert forward == backward
    assert forward["memory/DIMM"]["status"] == "green" and forward["memory/DIMM#2"]["status"] == "red"


def test_only_known_non_hardware_types_are_excluded():
    health = normalize_health_runtime(
        runtime(
            [
                sensor("vmw-ahci 2.0", kind="Software Components"),
                # 前後の空白と大文字小文字は比べるときだけそろえる。
                sensor("vmw-nvme 1.0", kind="  software COMPONENTS "),
                # 列挙値に無い種類でも、ハードウェアでないと分かっていなければ記録する（vcsim の値）。
                sensor("CPU1", kind="Processors"),
                sensor("System Board 1", kind="system"),
                sensor("Fan 1", kind="fan", base="RPM"),
            ]
        )
    )
    assert sorted(health.sensors) == ["Processors/CPU1", "fan/Fan 1", "system/System Board 1"]
    # 種類の文字列はそのまま保存する。
    assert health.sensors["Processors/CPU1"]["type"] == "Processors"
    assert health.summary["non_hardware_sensors"] == 2
    # numeric_sensors は外した分も含めた数。
    assert health.summary["numeric_sensors"] == 5
    assert health.summary["available"] is True


def test_type_outside_the_enum_is_cut_like_other_texts():
    health = normalize_health_runtime(
        plain_runtime([plain_sensor("X", kind="Proc\x00essors" + "y" * 300)])
    )
    ((element, value),) = health.sensors.items()
    assert value["type"] == ("Processors" + "y" * 300)[:200]
    assert element == f"{value['type']}/X"


def test_a_host_returning_only_software_components_has_no_information():
    health = normalize_health_runtime(
        runtime([sensor("vmw-ahci 2.0", kind="Software Components")], hardware=False)
    )
    assert health.sensors is None and health.hardware is None
    assert health.summary["available"] is False
    assert health.summary["non_hardware_sensors"] == 1


def test_duplicates_are_logged_not_warned(caplog):
    observation = normalize(host_row())
    with caplog.at_level("INFO", logger=reader.__name__):
        merge_health_rows(
            observation, [health_row("host-1", runtime([sensor("x"), sensor("x")]))], complete=True
        )
    assert observation.warnings == []
    assert any("duplicates=1" in record.getMessage() for record in caplog.records)


# --- 2 回目のレビュー: 1 台の異常でほかのホストを読めなくしない -----------------------------


def failing_collector(bad, *, everything=False):
    """``bad`` を含む要求だけ SystemError にする（``everything`` ならすべての要求）。"""
    collector = Mock()

    def retrieve(specSet, options):
        moids = [spec.obj._moId for spec in specSet[0].objectSet]
        if everything or bad & set(moids):
            raise vmodl.fault.SystemError(reason="x")
        return sensor_page(*moids)

    collector.RetrievePropertiesEx.side_effect = retrieve
    return Obj(propertyCollector=collector), collector


def test_a_failing_page_is_read_again_one_host_at_a_time():
    hosts = [f"h{i:02d}" for i in range(25)]
    content, collector = failing_collector({"h00"})
    outcome = HostSensorRead().read(content, hosts, deadline=float("inf"))
    # ほかの 24 台は値になり、悪い 1 台だけを持ち越す。
    assert set(outcome.patches) == set(hosts) - {"h00"}
    assert outcome.failed == ("h00",)
    assert outcome.warnings == (
        "センサーを読めなかったホストが 1 台あり（SystemError）、前回の値を引き継ぎました"
        "（次の回は後に回します）。",
    )
    calls = [requested(call) for call in collector.RetrievePropertiesEx.call_args_list]
    # 1 ページ目（20 台）の失敗の後、1 台ずつ読み直し、2 ページ目（5 台）はまとめて読む。
    assert calls[0] == hosts[:20]
    assert calls[1:21] == [[moid] for moid in hosts[:20]]
    assert calls[21:] == [hosts[20:]]


def test_a_failure_of_every_request_stops_after_a_few_single_reads():
    hosts = [f"h{i:02d}" for i in range(45)]
    content, collector = failing_collector(set(), everything=True)
    outcome = HostSensorRead().read(content, hosts, deadline=float("inf"))
    # 接続そのものの失敗は、1 台ずつの読み直しで時間を使い切らない（続けて 3 台失敗したら打ち切る）。
    assert collector.RetrievePropertiesEx.call_count == 1 + reader.HOST_READ_MAX_CONSECUTIVE_FAILURES
    assert outcome.patches == {}
    assert outcome.failed == ("h00", "h01", "h02")
    assert outcome.warnings == (
        "ホストのセンサーを読めませんでした（SystemError）。42 台のホストは前回の値を引き継ぎました。",
        "センサーを読めなかったホストが 3 台あり（SystemError）、前回の値を引き継ぎました"
        "（次の回は後に回します）。",
    )


def test_single_reads_stop_at_the_limit(monkeypatch):
    hosts = [f"h{i:02d}" for i in range(5)]
    content, collector = failing_collector({"h00"})
    now = [0.0]
    retrieve = collector.RetrievePropertiesEx.side_effect

    def slow(specSet, options):
        moids = [spec.obj._moId for spec in specSet[0].objectSet]
        result = retrieve(specSet, options)
        if moids == ["h01"]:
            now[0] = 10.0  # h01 を読み終えたところで上限を過ぎる。
        return result

    collector.RetrievePropertiesEx.side_effect = slow
    monkeypatch.setattr(reader, "monotonic", lambda: now[0])
    outcome = HostSensorRead().read(content, hosts, deadline=5.0)
    assert set(outcome.patches) == {"h01"}
    # 失敗した要求に入っていて読み直せなかった 3 台も、試したホストとして返す（次の回は後に回す）。
    assert outcome.failed == ("h00", "h02", "h03", "h04")
    assert outcome.warnings == (
        "センサーを読めなかったホストが 4 台あり（SystemError）、前回の値を引き継ぎました"
        "（次の回は後に回します）。",
    )



def test_a_slow_failure_marks_the_whole_request_tried_and_isolates_it_next_time(monkeypatch):
    """要求の失敗の時点で上限を過ぎ、1 台ずつ読み直せなかったホストも、試したホストとして返す。

    次の回は、前回失敗したホスト（``suspect``）を、健全なホストの要求の後に 1 台ずつ読む
    （壊れたホストが、ほかの 19 台と同じ要求に入って毎回まとめて失敗しないようにする）。
    """
    hosts = [f"h{i:02d}" for i in range(25)]
    content, collector = failing_collector({"h00"})
    now = [0.0]
    retrieve = collector.RetrievePropertiesEx.side_effect

    def slow(specSet, options):
        moids = [spec.obj._moId for spec in specSet[0].objectSet]
        if "h00" in moids and len(moids) > 1:
            now[0] = 10.0  # 応答を待つ間に上限を過ぎてから失敗する（ソケットの時間切れなど）。
        return retrieve(specSet, options)

    collector.RetrievePropertiesEx.side_effect = slow
    monkeypatch.setattr(reader, "monotonic", lambda: now[0])
    first = HostSensorRead().read(content, hosts, deadline=5.0)
    assert first.patches == {}
    assert set(first.failed) == set(hosts[:20])

    content, collector = failing_collector({"h00"})
    second = HostSensorRead(suspect=frozenset(first.failed)).read(
        content, hosts, deadline=float("inf")
    )
    calls = [requested(call) for call in collector.RetrievePropertiesEx.call_args_list]
    # 健全なホストを先にまとめて読み、前回失敗したホストは 1 台ずつ読む。
    assert calls == [hosts[20:]] + [[moid] for moid in hosts[:20]]
    assert set(second.patches) == set(hosts) - {"h00"}
    assert second.failed == ("h00",)



def ticking_collector(monkeypatch, broken=frozenset()):
    """要求ごとに時計を 1 進める collector（健全なホストの読み取りで上限を使い切る環境）。"""
    content, collector = failing_collector(set(broken))
    now = [0.0]
    retrieve = collector.RetrievePropertiesEx.side_effect

    def tick(specSet, options):
        now[0] += 1.0
        return retrieve(specSet, options)

    collector.RetrievePropertiesEx.side_effect = tick
    monkeypatch.setattr(reader, "monotonic", lambda: now[0])
    return content, collector


def test_suspects_are_read_even_when_healthy_hosts_use_up_the_limit(monkeypatch):
    """健全なホストが上限を使い切る回でも、前回失敗したホストには上限の取り分を残して読む。"""
    healthy = [f"h{i:03d}" for i in range(100)]
    content, collector = ticking_collector(monkeypatch)
    outcome = HostSensorRead(suspect=frozenset({"s0"})).read(
        content, healthy + ["s0"], deadline=4.0
    )
    calls = [requested(call) for call in collector.RetrievePropertiesEx.call_args_list]
    # 健全なホストは上限の 3/4（3.0）まで、残りの 1/4 で前回失敗したホストを 1 台ずつ読む。
    assert calls == [healthy[0:20], healthy[20:40], healthy[40:60], ["s0"]]
    assert "s0" in outcome.patches
    assert outcome.failed == ()


def test_many_suspects_do_not_starve_healthy_hosts_and_rotate_oldest_first(monkeypatch):
    """前回失敗したホストが多くても健全なホストを先に読み、失敗したホストは古い順に回る。"""
    healthy = [f"h{i:02d}" for i in range(5)]
    suspects = [f"s{i:02d}" for i in range(30)]
    # 失敗した時刻（last_read に混ざる）は、s29 が一番古い。
    last_read = {moid: NOW - timedelta(minutes=i) for i, moid in enumerate(suspects)}
    content, collector = ticking_collector(monkeypatch)
    outcome = HostSensorRead(last_read=last_read, suspect=frozenset(suspects)).read(
        content, healthy + suspects, deadline=4.0
    )
    calls = [requested(call) for call in collector.RetrievePropertiesEx.call_args_list]
    assert calls[0] == healthy
    assert calls[1:] == [["s29"], ["s28"], ["s27"]]
    assert set(outcome.patches) == set(healthy) | {"s29", "s28", "s27"}
