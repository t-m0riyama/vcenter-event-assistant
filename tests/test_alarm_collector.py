import asyncio
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl

from vcenter_event_assistant.collectors import alarms
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings import Settings


def prop(name, val):
    return vmodl.DynamicProperty(
        name=name,
        val=vim.alarm.AlarmState.Array(val)
        if name == "triggeredAlarmState" and isinstance(val, list)
        else val,
    )


def row(obj, props=(), missing=()):
    return vmodl.query.PropertyCollector.ObjectContent(
        obj=obj, propSet=list(props), missingSet=list(missing)
    )


def page(*rows, token=None):
    return NS(objects=list(rows), token=token)


def setup(monkeypatch, first, *later):
    root = vim.Folder("group-d1")
    pc = Mock()
    pc.RetrievePropertiesEx.side_effect = [first(root), *later]
    content = NS(
        rootFolder=root, about=NS(instanceUuid="vc-uuid"), propertyCollector=pc
    )
    si = Mock()
    si.RetrieveContent.return_value = content
    connect = Mock(return_value=si)
    disconnect = Mock()
    monkeypatch.setattr(alarms, "connect_vcenter", connect)
    monkeypatch.setattr(alarms, "disconnect", disconnect)
    vc = NS(
        host="vc",
        protocol="https",
        port=443,
        username="u",
        password="p",
        verify_ssl=True,
    )
    settings = NS(mock_mode=False, vcenter_http_proxy=None, vcenter_ca_bundle=None)
    return root, pc, connect, disconnect, vc, settings


def test_snapshot_pagination_names_and_dedup(monkeypatch):
    alarm = vim.alarm.Alarm("alarm-1")
    entity = vim.VirtualMachine("vm-1")
    state = vim.alarm.AlarmState(
        key="key-1",
        alarm=alarm,
        entity=entity,
        overallStatus="red",
        time=datetime(2024, 1, 1, tzinfo=timezone(timedelta(hours=9))),
        acknowledged=False,
    )
    names = page(
        row(alarm, [prop("info.name", "CPU")]), row(entity, [prop("name", "VM")])
    )
    root, pc, connect, disconnect, vc, settings = setup(
        monkeypatch,
        lambda r: page(
            row(r, [prop("triggeredAlarmState", [state, state])]), token="next"
        ),
        names,
    )
    pc.ContinueRetrievePropertiesEx.return_value = page()
    result = alarms.read_vcenter_alarms(vc, settings)
    assert result.instance_uuid == "vc-uuid"
    assert result.items == [
        dict(
            alarm_key="key-1",
            alarm_name="CPU",
            alarm_moid="alarm-1",
            entity_name="VM",
            entity_moid="vm-1",
            entity_type="VirtualMachine",
            severity="red",
            triggered_at="2023-12-31T15:00:00+00:00",
            acknowledged=False,
        )
    ]
    assert connect.call_args.kwargs["http_connection_timeout"] == 30
    assert pc.RetrievePropertiesEx.call_count == 2
    pc.ContinueRetrievePropertiesEx.assert_called_once_with("next")
    disconnect.assert_called_once()


def test_empty_and_mock(monkeypatch):
    _, _, connect, _, vc, settings = setup(
        monkeypatch, lambda r: page(row(r, [prop("triggeredAlarmState", [])]))
    )
    assert alarms.read_vcenter_alarms(vc, settings).items == []
    connect.reset_mock()
    settings.mock_mode = True
    observation = alarms.read_vcenter_alarms(vc, settings)
    assert observation.instance_uuid == "mock-vcenter"
    assert {item["alarm_key"] for item in observation.items} >= {
        "mock-1.host-1",
        "mock-2.vm-1",
    }
    connect.assert_not_called()


def at(minute, second=0):
    return datetime(2026, 3, 1, 0, minute, second, tzinfo=timezone.utc)


def by_key(now):
    return {item["alarm_key"]: item for item in alarms.mock_alarm_items(now)}


def test_mock_alarms_are_deterministic_and_use_screenshot_targets():
    assert alarms.mock_alarm_items(at(3)) == alarms.mock_alarm_items(at(3))
    items = by_key(at(3))
    assert {i["severity"] for i in items.values()} == {"red", "yellow"}
    assert items["mock-1.host-1"]["entity_moid"] == "host-9001"
    assert items["mock-1.host-1"]["entity_name"] == "demo-esxi-01"
    assert items["mock-2.vm-1"]["entity_moid"] == "vm-9001"


def test_mock_alarm_flaps_every_ten_minutes_with_new_state_time():
    # 2026-03-01T00:00Z は 600 秒の倍数。前半の 5 分だけ出る。
    first = by_key(at(1))["mock-3.vm-2"]
    assert "mock-3.vm-2" not in by_key(at(6))
    second = by_key(at(11))["mock-3.vm-2"]
    assert by_key(at(4))["mock-3.vm-2"]["triggered_at"] == first["triggered_at"]
    assert second["triggered_at"] != first["triggered_at"]


def test_mock_alarm_changes_severity_and_state_time():
    seen = [by_key(at(m)).get("mock-4.host-2") for m in (1, 11, 21, 35)]
    assert [s and s["severity"] for s in seen] == ["yellow", "red", "yellow", None]
    times = [s["triggered_at"] for s in seen[:3]]
    assert len(set(times)) == 3
    assert by_key(at(5))["mock-4.host-2"]["triggered_at"] == times[0]


@pytest.mark.parametrize(
    "first",
    [
        lambda r: page(),
        lambda r: page(row(r)),
        lambda r: page(row(r, [prop("triggeredAlarmState", None)])),
    ],
)
def test_missing_snapshot_fails(monkeypatch, first):
    _, _, _, disconnect, vc, settings = setup(monkeypatch, first)
    with pytest.raises(alarms.AlarmSnapshotError):
        alarms.read_vcenter_alarms(vc, settings)
    disconnect.assert_called_once()


def test_pagination_failure_cancels_and_hides_error(monkeypatch):
    _, pc, _, disconnect, vc, settings = setup(
        monkeypatch,
        lambda r: page(row(r, [prop("triggeredAlarmState", [])]), token="next"),
    )
    pc.ContinueRetrievePropertiesEx.side_effect = RuntimeError("secret")
    with pytest.raises(alarms.AlarmSnapshotError, match="Unable to read") as error:
        alarms.read_vcenter_alarms(vc, settings)
    assert "secret" not in str(error.value)
    pc.CancelRetrievePropertiesEx.assert_called_once_with("next")
    disconnect.assert_called_once()


def test_name_failure_is_optional(monkeypatch):
    state = vim.alarm.AlarmState(
        key="key",
        alarm=vim.alarm.Alarm("a"),
        entity=vim.HostSystem("h"),
        overallStatus="yellow",
        time=datetime(2024, 1, 1),
    )
    _, pc, _, _, vc, settings = setup(
        monkeypatch,
        lambda r: page(row(r, [prop("triggeredAlarmState", [state])])),
        RuntimeError("unavailable"),
    )
    result = alarms.read_vcenter_alarms(vc, settings)
    assert result.items[0]["severity"] == "yellow"
    assert result.items[0]["alarm_name"] is None
    assert result.items[0]["entity_name"] is None


def test_missing_set_and_malformed_state_fail(monkeypatch):
    missing = vmodl.query.PropertyCollector.MissingProperty(
        path="triggeredAlarmState", fault=vmodl.MethodFault()
    )
    _, _, _, _, vc, settings = setup(
        monkeypatch, lambda r: page(row(r, missing=[missing]))
    )
    with pytest.raises(alarms.AlarmSnapshotError):
        alarms.read_vcenter_alarms(vc, settings)
    state = vim.alarm.AlarmState(key="key", overallStatus="red")
    _, _, _, _, vc, settings = setup(
        monkeypatch, lambda r: page(row(r, [prop("triggeredAlarmState", [state])]))
    )
    with pytest.raises(alarms.AlarmSnapshotError):
        alarms.read_vcenter_alarms(vc, settings)


def test_other_statuses_are_filtered(monkeypatch):
    state = vim.alarm.AlarmState(key="key", overallStatus="green")
    _, pc, _, _, vc, settings = setup(
        monkeypatch, lambda r: page(row(r, [prop("triggeredAlarmState", [state])]))
    )
    assert alarms.read_vcenter_alarms(vc, settings).items == []
    assert pc.RetrievePropertiesEx.call_count == 1


async def test_alarm_subprocess_is_reaped_when_sdk_blocks(monkeypatch):
    spawn = asyncio.create_subprocess_exec
    children = []

    async def start(executable, *_args, **kwargs):
        child = await spawn(executable, "-c", "import time; time.sleep(60)", **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    vc = VCenter(
        host="vc.example",
        port=443,
        protocol="https",
        username="u",
        password="p",
        verify_ssl=True,
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            alarms.read_alarms_with_deadline(
                vc, Settings(mock_mode=False), timeout=0.2
            ),
            timeout=5,
        )
    assert len(children) == 1
    assert children[0].returncode is not None


def test_alarm_worker_stdout_is_reserved_for_snapshot(monkeypatch, capsys):
    data = {"settings": {}, "vcenter": {"host": "vc.example"}}
    monkeypatch.setattr(sys, "stdin", NS(buffer=io.BytesIO(json.dumps(data).encode())))

    def read(_vcenter, _settings):
        print("SDK diagnostic")
        return alarms.AlarmObservation("test-instance", [])

    monkeypatch.setattr(alarms, "read_vcenter_alarms", read)
    alarms._worker_main()
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"instance_uuid": "test-instance", "items": []}
    assert "SDK diagnostic" in captured.err
