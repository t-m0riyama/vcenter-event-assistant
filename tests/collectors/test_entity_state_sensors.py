"""ホストのセンサーと overallStatus の読み取りと正規化を試験する（Issue #561）。

規則の正本は ``docs/plans/2026-12-08-entity-state.md`` の 3.7 である。pyVmomi の値は、本物の型で
組み立て、SOAP に直列化してから読み戻したもので正規化する（PR #399 の注意。偽のオブジェクトでは
属性の名前の誤りや配列の型の誤りを拾えない）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import SoapAdapter, vim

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
    carry_over_unreported,
    merge_health_rows,
    normalize_entity_states,
    normalize_health_runtime,
    read_entity_states,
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
        "unlisted_types": 0,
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
        "unlisted_types": 0,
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
        "unlisted_types": 0,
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
        "センサーの読み取りが取り分の時間を超えたため、2 台のホストは前回の値を引き継ぎました。"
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


def pc_content(main_pages, sensor_pages=None, *, continue_pages=()):
    collector = Mock()
    side = list(main_pages)
    if sensor_pages is not None:
        side.append(sensor_pages)
    collector.RetrievePropertiesEx.side_effect = side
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


def test_sensor_request_is_separate_paged_and_serializes(serialize_retrieve_call, monkeypatch):
    value = runtime([sensor(sensor_id="1")])
    content, collector = pc_content(
        [page(raw(vim.HostSystem("host-1"), main_props()), raw(vim.Datastore("ds-1"), {"name": "d", "overallStatus": "green"}))],
        page(raw(vim.HostSystem("host-1"), {HEALTH: value})),
    )
    monkeypatch.setattr(reader, "utcnow", lambda: NOW)
    observation = read_entity_states(
        content, share_deadline=float("inf"), deadline=float("inf"), sensors=True
    )
    xml = serialize_retrieve_call(collector)
    assert f"<pathSet>{HEALTH}</pathSet>".encode() in xml
    main, health = collector.RetrievePropertiesEx.call_args_list
    (spec,) = health.kwargs["specSet"]
    assert [(p.type._wsdlName, list(p.pathSet)) for p in spec.propSet] == [("HostSystem", [HEALTH])]
    assert all(isinstance(p.pathSet, list) for p in spec.propSet)
    assert health.kwargs["options"].maxObjects == reader.SENSOR_PAGE_SIZE
    (main_spec,) = main.kwargs["specSet"]
    assert {p.type._wsdlName for p in main_spec.propSet} == {"VirtualMachine", "HostSystem", "Datastore"}
    host = observation.entities["host-1"]
    assert host.values["host.sensor", "id:1"]["health"] == "green"
    assert observation.entities["ds-1"].values == {("datastore.overall_status", ""): {"status": "green"}}
    assert observation.warnings == []


def test_sensors_disabled_makes_one_request_and_carries_sensor_keys():
    content, collector = pc_content([page(raw(vim.HostSystem("host-1"), main_props()))])
    observation = read_entity_states(content, share_deadline=float("inf"), deadline=float("inf"), sensors=False)
    assert collector.RetrievePropertiesEx.call_count == 1
    assert set(HOST_SENSOR_KEYS) <= observation.entities["host-1"].carry_over
    assert observation.warnings == []


def test_sensor_read_failure_keeps_the_observation_and_warns():
    content, collector = pc_content([page(raw(vim.HostSystem("host-1"), main_props()))])
    collector.RetrievePropertiesEx.side_effect = [
        page(raw(vim.HostSystem("host-1"), main_props())),
        vim.fault.NoPermission(),
    ]
    observation = read_entity_states(content, share_deadline=float("inf"), deadline=float("inf"), sensors=True)
    host = observation.entities["host-1"]
    assert host.values["host.boot", ""] == {"boot_time": "2026-12-08T00:00:00Z"}
    assert set(HOST_SENSOR_KEYS) <= host.carry_over
    assert observation.warnings == ["ホストのセンサーを読めませんでした（NoPermission）。前回の値を引き継ぎました。"]


def test_sensor_read_is_cut_between_pages_and_keeps_what_was_read(monkeypatch):
    content, collector = pc_content(
        [page(raw(vim.HostSystem("host-1"), main_props()), raw(vim.HostSystem("host-2"), main_props()))],
        page(raw(vim.HostSystem("host-1"), {HEALTH: runtime([sensor()])}), token="next"),
    )
    ticks = iter([0.0, 1.0, 2.0, 50.0])
    monkeypatch.setattr(reader, "monotonic", lambda: next(ticks))
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: 0.0)
    observation = read_entity_states(content, share_deadline=10.0, deadline=100.0, sensors=True)
    collector.CancelRetrievePropertiesEx.assert_called_once_with("next")
    assert "host.sensors" not in observation.entities["host-1"].carry_over
    assert "host.sensors" in observation.entities["host-2"].carry_over
    assert observation.warnings == [
        "センサーの読み取りが取り分の時間を超えたため、1 台のホストは前回の値を引き継ぎました。"
    ]


def test_sensor_read_is_skipped_when_the_share_is_already_used(monkeypatch):
    content, collector = pc_content([page(raw(vim.HostSystem("host-1"), main_props()))])
    ticks = iter([0.0, 5.0, 20.0])
    monkeypatch.setattr(reader, "monotonic", lambda: next(ticks))
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: 0.0)
    observation = read_entity_states(content, share_deadline=10.0, deadline=100.0, sensors=True)
    assert collector.RetrievePropertiesEx.call_count == 1
    assert set(HOST_SENSOR_KEYS) <= observation.entities["host-1"].carry_over
    assert observation.warnings == [
        "センサーの読み取りが取り分の時間を超えたため、1 台のホストは前回の値を引き継ぎました。"
    ]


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
    assert reader.SENSOR_TYPES == frozenset(SENSOR_TYPE_ENUM)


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


def test_types_outside_the_enum_are_counted_not_recorded():
    health = normalize_health_runtime(
        runtime(
            [
                sensor("vmw-ahci 2.0", kind="Software Components"),
                sensor("CPU", kind="Processors"),
                sensor("Fan 1", kind="fan", base="RPM"),
            ]
        )
    )
    assert list(health.sensors) == ["fan/Fan 1"]
    assert health.summary["unlisted_types"] == 2
    assert health.summary["numeric_sensors"] == 3
    assert health.summary["available"] is True


def test_a_host_returning_only_software_components_has_no_information():
    health = normalize_health_runtime(
        runtime([sensor("vmw-ahci 2.0", kind="Software Components")], hardware=False)
    )
    assert health.sensors is None and health.hardware is None
    assert health.summary["available"] is False
    assert health.summary["unlisted_types"] == 1


def test_duplicates_are_logged_not_warned(caplog):
    observation = normalize(host_row())
    with caplog.at_level("INFO", logger=reader.__name__):
        merge_health_rows(
            observation, [health_row("host-1", runtime([sensor("x"), sensor("x")]))], complete=True
        )
    assert observation.warnings == []
    assert any("duplicates=1" in record.getMessage() for record in caplog.records)
