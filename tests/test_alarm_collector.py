import asyncio
import io
import json
import os
import sys
import time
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


def read_vcenter_alarms(vc, settings):
    """collect_vcenter でアラームだけを読む（読めなければ AlarmSnapshotError）。"""
    out = []
    alarms.collect_vcenter(
        vc, settings, read_alarms=True, read_tasks=False, task_deadline=None,
        emit=out.append,
    )
    part = out[0]["alarms"]
    if "error" in part:
        exc = alarms.AlarmSnapshotError(part["error"])
        exc.instance_uuid = part["instance_uuid"]
        raise exc
    return alarms.AlarmObservation(**part)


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
    result = read_vcenter_alarms(vc, settings)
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
    assert read_vcenter_alarms(vc, settings).items == []
    connect.reset_mock()
    settings.mock_mode = True
    result = asyncio.run(
        alarms.read_alarms_with_deadline(vc, settings, timeout=5)
    )
    observation = result.alarms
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
        read_vcenter_alarms(vc, settings)
    disconnect.assert_called_once()


def test_pagination_failure_cancels_and_hides_error(monkeypatch):
    _, pc, _, disconnect, vc, settings = setup(
        monkeypatch,
        lambda r: page(row(r, [prop("triggeredAlarmState", [])]), token="next"),
    )
    pc.ContinueRetrievePropertiesEx.side_effect = RuntimeError("secret")
    with pytest.raises(alarms.AlarmSnapshotError, match="Unable to read") as error:
        read_vcenter_alarms(vc, settings)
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
    result = read_vcenter_alarms(vc, settings)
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
        read_vcenter_alarms(vc, settings)
    state = vim.alarm.AlarmState(key="key", overallStatus="red")
    _, _, _, _, vc, settings = setup(
        monkeypatch, lambda r: page(row(r, [prop("triggeredAlarmState", [state])]))
    )
    with pytest.raises(alarms.AlarmSnapshotError):
        read_vcenter_alarms(vc, settings)


def test_other_statuses_are_filtered(monkeypatch):
    state = vim.alarm.AlarmState(key="key", overallStatus="green")
    _, pc, _, _, vc, settings = setup(
        monkeypatch, lambda r: page(row(r, [prop("triggeredAlarmState", [state])]))
    )
    assert read_vcenter_alarms(vc, settings).items == []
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


async def test_alarm_subprocess_runs_in_its_own_session(monkeypatch):
    """端末の Ctrl+C（前面のプロセスグループへの SIGINT）が子に直接届かない。"""
    spawn = asyncio.create_subprocess_exec
    sessions = []

    async def start(executable, *_args, **kwargs):
        child = await spawn(executable, "-c", "import time; time.sleep(60)", **kwargs)
        sessions.append(os.getsid(child.pid) == child.pid)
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
        await alarms.read_alarms_with_deadline(vc, Settings(mock_mode=False), timeout=0.2)
    assert sessions == [True]


def test_alarm_worker_stdout_is_reserved_for_results(monkeypatch, capsys):
    data = {"settings": {}, "vcenter": {"host": "vc.example"}}
    monkeypatch.setattr(sys, "stdin", NS(buffer=io.BytesIO(json.dumps(data).encode())))

    def collect(_vcenter, _settings, *, emit, **_kwargs):
        print("SDK diagnostic")
        emit({"alarms": {"instance_uuid": "test-instance", "items": []}})
        emit({"tasks": None})

    monkeypatch.setattr(alarms, "collect_vcenter", collect)
    alarms._worker_main()
    captured = capsys.readouterr()
    lines = [json.loads(line) for line in captured.out.splitlines()]
    assert lines == [
        {"alarms": {"instance_uuid": "test-instance", "items": []}},
        {"tasks": None},
    ]
    assert "SDK diagnostic" in captured.err


# ---- 実行中のタスク（recentTask）の読み取り ----


def task_info(key, state, *, queued=None, started=None, **fields):
    base = dict(
        key=key,
        task=vim.Task(key),
        descriptionId="VirtualMachine.clone",
        state=state,
        entity=vim.VirtualMachine("vm-1"),
        entityName="web-01",
        queueTime=queued or datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc),
        startTime=started,
        progress=None,
        cancelable=True,
        cancelled=False,
        reason=vim.TaskReasonUser(userName="alice"),
    )
    base.update(fields)
    return vim.TaskInfo(**base)


def task_rows(infos):
    return page(*[row(info.task, [prop("info", info)]) for info in infos])


def task_content(infos_or_pages, instance="vc-uuid"):
    """recentTask に infos の task を並べた content と、偽の PropertyCollector を返す。"""
    pc = Mock()
    infos = [i for i in infos_or_pages if isinstance(i, vim.TaskInfo)]
    pc.RetrievePropertiesEx.return_value = task_rows(infos)
    content = NS(
        about=NS(instanceUuid=instance),
        taskManager=vim.TaskManager("TaskManager"),
        propertyCollector=pc,
    )
    return content, pc


def test_running_tasks_keep_only_queued_and_running():
    running = vim.TaskInfo.State.running
    infos = [
        task_info("task-1", vim.TaskInfo.State.success, started=at(1)),
        task_info("task-2", running, started=at(2)),
        task_info("task-3", vim.TaskInfo.State.queued, queued=at(3)),
        task_info("task-4", vim.TaskInfo.State.error, started=at(4)),
    ]
    content, pc = task_content(infos)
    result = alarms.read_running_tasks(content)
    assert [i["task_key"] for i in result.items] == ["task-2", "task-3"]
    assert (result.truncated, result.dropped_count) == (False, 0)
    assert pc.RetrievePropertiesEx.call_count == 1


def test_running_task_item_fields_are_copied_in_utc():
    jst = timezone(timedelta(hours=9))
    info = task_info(
        "task-9",
        vim.TaskInfo.State.running,
        queued=datetime(2026, 3, 1, 9, 0, tzinfo=jst),
        started=datetime(2026, 3, 1, 9, 1),  # naive は UTC として扱う
        progress=41,
        parentTaskKey="task-8",
        rootTaskKey="task-7",
    )
    content, _ = task_content([info])
    (item,) = alarms.read_running_tasks(content).items
    assert item == dict(
        task_key="task-9",
        operation="VirtualMachine.clone",
        state="running",
        entity_moid="vm-1",
        entity_type="VirtualMachine",
        entity_name="web-01",
        queued_at="2026-03-01T00:00:00+00:00",
        started_at="2026-03-01T09:01:00+00:00",
        progress=41,
        cancelable=True,
        reason="user",
        user_name="alice",
        parent_task_key="task-8",
        root_task_key="task-7",
    )


def test_running_task_without_optional_values():
    info = task_info(
        "task-5",
        vim.TaskInfo.State.queued,
        entity=None,
        entityName=None,
        reason=vim.TaskReasonSchedule(name="nightly"),
    )
    content, _ = task_content([info])
    (item,) = alarms.read_running_tasks(content).items
    assert item["entity_moid"] is None and item["progress"] is None
    assert item["started_at"] is None and item["user_name"] is None
    assert item["reason"] == "schedule (nightly)"
    assert item["parent_task_key"] is None and item["root_task_key"] is None


def test_running_tasks_cap_keeps_the_oldest_starts():
    queued_old = task_info(
        "task-q", vim.TaskInfo.State.queued, queued=datetime(2026, 1, 1, tzinfo=timezone.utc)
    )
    infos = [queued_old] + [
        task_info(
            f"task-{n:04}",
            vim.TaskInfo.State.running,
            started=datetime(2026, 3, 1, tzinfo=timezone.utc) + timedelta(seconds=n),
        )
        for n in range(520)
    ]
    content, _ = task_content(infos)
    result = alarms.read_running_tasks(content)
    keys = [i["task_key"] for i in result.items]
    assert len(keys) == 500 == alarms.MAX_RUNNING_TASKS
    assert keys[0] == "task-q"  # 待ち行列は待ち始めで並ぶ
    assert keys[-1] == "task-0498"
    assert (result.truncated, result.dropped_count) == (True, 21)


def test_running_tasks_with_no_recent_task_is_an_empty_success():
    content, pc = task_content([])
    result = alarms.read_running_tasks(content)
    assert result.items == [] and result.instance_uuid == "vc-uuid"


def _missing_info(task, fault):
    return row(
        task,
        missing=[vmodl.query.PropertyCollector.MissingProperty(path="info", fault=fault)],
    )


def test_running_tasks_skip_a_task_that_vanished_while_reading():
    kept = task_info("task-2", vim.TaskInfo.State.running, started=at(2))
    content, pc = task_content([kept])
    gone = _missing_info(vim.Task("task-1"), vmodl.fault.ManagedObjectNotFound())
    pc.RetrievePropertiesEx.return_value = page(gone, *task_rows([kept]).objects)
    result = alarms.read_running_tasks(content)
    assert [i["task_key"] for i in result.items] == ["task-2"]


def test_running_tasks_fail_when_info_is_unreadable_for_another_reason():
    # 権限不足などで読めなかったタスクを黙って捨てると、不完全な一覧を成功として保存してしまう。
    kept = task_info("task-2", vim.TaskInfo.State.running, started=at(2))
    content, pc = task_content([kept])
    denied = _missing_info(vim.Task("task-1"), vim.fault.NoPermission(privilegeId="System.Read"))
    pc.RetrievePropertiesEx.return_value = page(denied, *task_rows([kept]).objects)
    with pytest.raises(alarms.AlarmSnapshotError, match="Task info is unavailable"):
        alarms.read_running_tasks(content)


def test_running_tasks_none_response_is_an_empty_success():
    # 実機の vCenter 8 は、recentTask が空だと RetrievePropertiesEx に None を返す。
    content, pc = task_content([])
    pc.RetrievePropertiesEx.return_value = None
    result = alarms.read_running_tasks(content)
    assert result.items == [] and result.instance_uuid == "vc-uuid"
    assert (result.truncated, result.dropped_count) == (False, 0)


def test_alarm_read_still_fails_on_a_none_response():
    # アラームは rootFolder が必ず返るので、None は 0 件ではなく失敗のままにする。
    pc = Mock()
    pc.RetrievePropertiesEx.return_value = None
    with pytest.raises(alarms.AlarmSnapshotError, match="response is missing"):
        alarms._retrieve(pc, object())


def test_running_tasks_request_traverses_recent_task_in_one_call():
    content, pc = task_content([task_info("task-1", vim.TaskInfo.State.running, started=at(1))])
    alarms.read_running_tasks(content)
    (call,) = pc.RetrievePropertiesEx.call_args_list
    (spec,) = call.kwargs["specSet"]
    (object_spec,) = spec.objectSet
    assert object_spec.obj == content.taskManager and object_spec.skip is True
    (traversal,) = object_spec.selectSet
    assert traversal.path == "recentTask" and traversal.type is vim.TaskManager


def test_running_task_page_deadline_cancels_the_rest(monkeypatch):
    infos = [task_info("task-1", vim.TaskInfo.State.running, started=at(1))]
    content, pc = task_content(infos)
    clock = [0.0]

    def first_page(**_kwargs):
        clock[0] = 1000.0  # 1 ページ目を読む間に期限を過ぎる
        return page(row(infos[0].task, [prop("info", infos[0])]), token="more")

    pc.RetrievePropertiesEx.side_effect = first_page
    monkeypatch.setattr(alarms.time, "monotonic", lambda: clock[0])
    with pytest.raises(alarms.AlarmSnapshotError):
        alarms.read_running_tasks(content, deadline=500.0)
    pc.ContinueRetrievePropertiesEx.assert_not_called()
    pc.CancelRetrievePropertiesEx.assert_called_once_with("more")


def collect(monkeypatch, content, **kwargs):
    si = Mock()
    si.RetrieveContent.return_value = content
    monkeypatch.setattr(alarms, "connect_vcenter", Mock(return_value=si))
    monkeypatch.setattr(alarms, "disconnect", Mock())
    out = []
    vc = NS(host="vc", protocol="https", port=443, username="u", password="p", verify_ssl=True)
    alarms.collect_vcenter(
        vc,
        NS(vcenter_http_proxy=None, vcenter_ca_bundle=None),
        read_alarms=kwargs.get("read_alarms", True),
        read_tasks=kwargs.get("read_tasks", True),
        task_deadline=kwargs.get("task_deadline"),
        emit=out.append,
    )
    return out


def combined_content(alarm_rows, task_infos):
    """アラームの読み取り（1 回目）とタスクの読み取り（2 回目）を返す content。"""
    root = vim.Folder("group-d1")
    pc = Mock()
    pc.RetrievePropertiesEx.side_effect = [alarm_rows(root), task_rows(task_infos)]
    return NS(
        rootFolder=root,
        about=NS(instanceUuid="vc-uuid"),
        taskManager=vim.TaskManager("TaskManager"),
        propertyCollector=pc,
    )


def test_collect_reads_alarms_then_tasks_on_one_connection(monkeypatch):
    infos = [task_info("task-1", vim.TaskInfo.State.running, started=at(1))]
    content = combined_content(
        lambda r: page(row(r, [prop("triggeredAlarmState", [])])), infos
    )
    out = collect(monkeypatch, content)
    assert out[0] == {"alarms": {"instance_uuid": "vc-uuid", "items": []}}
    assert out[1]["tasks"]["items"][0]["task_key"] == "task-1"
    assert alarms.connect_vcenter.call_count == 1


def test_collect_task_failure_does_not_fail_alarms(monkeypatch):
    content = combined_content(
        lambda r: page(row(r, [prop("triggeredAlarmState", [])])), []
    )
    content.propertyCollector.RetrievePropertiesEx.side_effect = [
        page(row(content.rootFolder, [prop("triggeredAlarmState", [])])),
        RuntimeError("secret detail"),
    ]
    out = collect(monkeypatch, content)
    assert out[0]["alarms"]["items"] == []
    assert out[1]["tasks"] == {
        "error": "Unable to read vCenter running tasks",
        "instance_uuid": "vc-uuid",
    }


def test_collect_alarm_failure_does_not_fail_tasks(monkeypatch):
    infos = [task_info("task-1", vim.TaskInfo.State.running, started=at(1))]
    content = combined_content(lambda r: page(row(r)), infos)  # triggeredAlarmState が無い
    out = collect(monkeypatch, content)
    assert out[0]["alarms"]["error"] == "Alarm snapshot property is missing or malformed"
    assert out[1]["tasks"]["items"][0]["task_key"] == "task-1"


def test_collect_task_deadline_fails_only_the_tasks(monkeypatch):
    infos = [task_info("task-1", vim.TaskInfo.State.running, started=at(1))]
    content = combined_content(
        lambda r: page(row(r, [prop("triggeredAlarmState", [])])), infos
    )
    out = collect(monkeypatch, content, task_deadline=time.monotonic() - 1)
    assert out[0]["alarms"]["items"] == []
    assert "error" in out[1]["tasks"]
    # 期限を超えたら、タスクの要求は送らない。
    assert content.propertyCollector.RetrievePropertiesEx.call_count == 1


def test_collect_reads_only_the_enabled_side(monkeypatch):
    infos = [task_info("task-1", vim.TaskInfo.State.running, started=at(1))]
    content = combined_content(lambda r: page(row(r)), infos)
    content.propertyCollector.RetrievePropertiesEx.side_effect = [task_rows(infos)]
    out = collect(monkeypatch, content, read_alarms=False)
    assert out[0] == {"alarms": None}
    assert out[1]["tasks"]["items"][0]["task_key"] == "task-1"
    content = combined_content(
        lambda r: page(row(r, [prop("triggeredAlarmState", [])])), infos
    )
    out = collect(monkeypatch, content, read_tasks=False)
    assert out[1] == {"tasks": None}
    assert content.propertyCollector.RetrievePropertiesEx.call_count == 1


def test_collect_connect_failure_fails_both(monkeypatch):
    monkeypatch.setattr(alarms, "connect_vcenter", Mock(side_effect=RuntimeError("x")))
    vc = NS(host="vc", protocol="https", port=443, username="u", password="p", verify_ssl=True)
    out = []
    alarms.collect_vcenter(
        vc,
        NS(vcenter_http_proxy=None, vcenter_ca_bundle=None),
        read_alarms=True,
        read_tasks=True,
        task_deadline=None,
        emit=out.append,
    )
    assert "error" in out[0]["alarms"] and "error" in out[1]["tasks"]


# ---- 親プロセスの読み取り（子プロセスを偽の台本に置き換える） ----


def scripted_child(monkeypatch, script):
    spawn = asyncio.create_subprocess_exec

    async def start(executable, *_args, **kwargs):
        return await spawn(executable, "-c", script, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)


VC = VCenter(
    host="vc.example", port=443, protocol="https", username="u", password="p", verify_ssl=True
)
ALARM_LINE = json.dumps({"alarms": {"instance_uuid": "i", "items": [{"alarm_key": "k"}]}})
TASK_LINE = json.dumps(
    {"tasks": {"instance_uuid": "i", "items": [], "truncated": True, "dropped_count": 3}}
)


async def test_parent_keeps_alarms_when_tasks_are_late(monkeypatch):
    scripted_child(
        monkeypatch,
        f"import sys,time; print({ALARM_LINE!r}); sys.stdout.flush(); time.sleep(60)",
    )
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=1.0, read_tasks=True
    )
    assert result.alarms.items == [{"alarm_key": "k"}]
    assert result.alarms_error is None
    assert result.tasks is None and "timed out" in str(result.tasks_error)


async def test_parent_reads_lines_longer_than_the_default_stream_limit(monkeypatch):
    # 500 件のタスクの 1 行は 64 KiB を超える。既定の StreamReader の上限では readline が失敗する。
    big = {
        "tasks": {
            "instance_uuid": "i",
            "items": [{"task_key": f"task-{n}", "pad": "x" * 400} for n in range(600)],
            "truncated": False,
            "dropped_count": 0,
        }
    }
    line = json.dumps(big)
    assert len(line) > 64 * 1024 * 2
    # 大きな行は子の中で組み立てる。台本に埋め込むとコマンドの引数が長くなりすぎ、
    # Linux では 1 引数の上限（128 KiB）に当たって起動できない。
    scripted_child(
        monkeypatch,
        "import json; "
        f"print({ALARM_LINE!r}); "
        'print(json.dumps({"tasks": {"instance_uuid": "i", '
        '"items": [{"task_key": f"task-{n}", "pad": "x" * 400} for n in range(600)], '
        '"truncated": False, "dropped_count": 0}}))',
    )
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=10, read_tasks=True
    )
    assert result.alarms is not None and len(result.tasks.items) == 600


async def test_parent_reads_both_lines(monkeypatch):
    scripted_child(
        monkeypatch,
        f"print({ALARM_LINE!r}); print({TASK_LINE!r})",
    )
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=5, read_tasks=True
    )
    assert result.alarms.instance_uuid == "i"
    assert (result.tasks.truncated, result.tasks.dropped_count) == (True, 3)
    assert result.tasks_error is None


async def test_parent_alarm_error_does_not_hide_tasks(monkeypatch):
    error = json.dumps({"alarms": {"error": "boom", "instance_uuid": "i"}})
    scripted_child(monkeypatch, f"print({error!r}); print({TASK_LINE!r})")
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=5, read_tasks=True
    )
    assert result.alarms is None and str(result.alarms_error) == "boom"
    assert result.alarms_error.instance_uuid == "i"
    assert result.tasks is not None


async def test_parent_task_error_does_not_hide_alarms(monkeypatch):
    error = json.dumps({"tasks": {"error": "nope", "instance_uuid": "i"}})
    scripted_child(monkeypatch, f"print({ALARM_LINE!r}); print({error!r})")
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=5, read_tasks=True
    )
    assert result.alarms is not None
    assert str(result.tasks_error) == "nope" and result.tasks is None


async def test_parent_does_not_wait_for_a_second_line_when_tasks_are_off(monkeypatch):
    scripted_child(
        monkeypatch,
        f"import sys,time; print({ALARM_LINE!r}); sys.stdout.flush(); time.sleep(60)",
    )
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=1.0
    )
    assert result.alarms is not None and result.tasks_error is None


async def test_parent_tasks_only_reads_no_alarms(monkeypatch):
    scripted_child(
        monkeypatch, f"print('{{\"alarms\": null}}'); print({TASK_LINE!r})"
    )
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=5, read_alarms=False, read_tasks=True
    )
    assert result.alarms is None and result.alarms_error is None
    assert result.tasks is not None


async def test_parent_child_exit_without_output_is_an_error(monkeypatch):
    scripted_child(monkeypatch, "import sys; sys.exit(1)")
    with pytest.raises(alarms.AlarmSnapshotError):
        await alarms.read_alarms_with_deadline(
            VC, Settings(mock_mode=False), timeout=5, read_tasks=True
        )


async def test_mock_mode_returns_mock_tasks():
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=True), timeout=5, read_tasks=True
    )
    assert {i["task_key"] for i in result.tasks.items} == {"task-9001", "task-9002", "task-9003"}
    assert result.alarms is not None
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=True), timeout=5, read_alarms=False
    )
    assert result.alarms is None and result.tasks is None


def test_mock_running_tasks_are_deterministic():
    now = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
    items = alarms.mock_running_tasks(now)
    assert items == alarms.mock_running_tasks(now)
    assert [(i["state"], i["entity_moid"]) for i in items] == [
        ("running", "vm-9001"),
        ("running", "vm-9002"),
        ("queued", "host-9001"),
    ]
    started = [datetime.fromisoformat(i["started_at"]) for i in items[:2]]
    assert now - started[0] > timedelta(minutes=30) > now - started[1]
    assert items[2]["started_at"] is None
    assert all(i["task_key"] and i["operation"] for i in items)


def test_running_tasks_retry_once_when_a_task_vanishes_between_reads():
    # 消えたタスクがあると、要求全体が ManagedObjectNotFound になることがある（vcsim で確認）。
    info = task_info("task-2", vim.TaskInfo.State.running, started=at(1))
    content, pc = task_content([info])
    pc.RetrievePropertiesEx.side_effect = [
        vmodl.fault.ManagedObjectNotFound(obj=vim.Task("task-1")),
        task_rows([info]),
    ]
    result = alarms.read_running_tasks(content)
    assert [i["task_key"] for i in result.items] == ["task-2"]
    assert pc.RetrievePropertiesEx.call_count == 2
    # 2 回続けて消えたら失敗にする。
    pc.RetrievePropertiesEx.side_effect = vmodl.fault.ManagedObjectNotFound(
        obj=vim.Task("task-1")
    )
    with pytest.raises(vmodl.fault.ManagedObjectNotFound):
        alarms.read_running_tasks(content)


@pytest.mark.parametrize("read_tasks", [False, True])
def test_collect_disconnects_before_the_last_line(monkeypatch, read_tasks):
    # 親は最後の行を読んだら子を待つが、期限で kill もする。kill されると disconnect が走らず
    # セッションが残るので、最後の行より前に disconnect を済ませる。
    infos = [task_info("task-1", vim.TaskInfo.State.running, started=at(1))]
    alarm_page = lambda r: page(row(r, [prop("triggeredAlarmState", [])]))  # noqa: E731
    content = combined_content(alarm_page, infos)
    si = Mock()
    si.RetrieveContent.return_value = content
    monkeypatch.setattr(alarms, "connect_vcenter", Mock(return_value=si))
    disconnect = Mock()
    monkeypatch.setattr(alarms, "disconnect", disconnect)
    seen = []
    vc = NS(host="vc", protocol="https", port=443, username="u", password="p", verify_ssl=True)
    alarms.collect_vcenter(
        vc,
        NS(vcenter_http_proxy=None, vcenter_ca_bundle=None),
        read_alarms=True,
        read_tasks=read_tasks,
        task_deadline=None,
        emit=lambda message: seen.append((list(message)[0], disconnect.call_count)),
    )
    if read_tasks:
        assert seen == [("alarms", 0), ("tasks", 1)]
    else:
        assert seen == [("alarms", 1), ("tasks", 1)]
    disconnect.assert_called_once()


def test_collect_disconnects_even_when_the_task_read_times_out(monkeypatch):
    infos = [task_info("task-1", vim.TaskInfo.State.running, started=at(1))]
    content = combined_content(
        lambda r: page(row(r, [prop("triggeredAlarmState", [])])), infos
    )
    si = Mock()
    si.RetrieveContent.return_value = content
    monkeypatch.setattr(alarms, "connect_vcenter", Mock(return_value=si))
    disconnect = Mock()
    monkeypatch.setattr(alarms, "disconnect", disconnect)
    seen = []
    vc = NS(host="vc", protocol="https", port=443, username="u", password="p", verify_ssl=True)
    alarms.collect_vcenter(
        vc,
        NS(vcenter_http_proxy=None, vcenter_ca_bundle=None),
        read_alarms=True,
        read_tasks=True,
        task_deadline=time.monotonic() - 1,
        emit=lambda message: seen.append((message, disconnect.call_count)),
    )
    assert "error" in seen[1][0]["tasks"] and seen[1][1] == 1


@pytest.mark.parametrize("read_tasks", [False, True])
async def test_parent_waits_for_the_child_cleanup_after_the_last_line(
    monkeypatch, tmp_path, read_tasks
):
    marker = tmp_path / "cleaned"
    last = TASK_LINE if read_tasks else ALARM_LINE
    first_lines = f"print({ALARM_LINE!r}); " if read_tasks else ""
    # 最後の行を書いたあとの後始末（子の終了処理）。親が待たずに kill すると、印が残らない。
    scripted_child(
        monkeypatch,
        f"import sys,time; {first_lines}print({last!r}); sys.stdout.flush(); "
        f"time.sleep(0.5); open({str(marker)!r}, 'w').write('x')",
    )
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=10, read_tasks=read_tasks
    )
    assert result.alarms is not None
    assert marker.exists()


async def test_parent_kills_a_child_that_outlives_the_deadline(monkeypatch):
    scripted_child(
        monkeypatch,
        f"import sys,time; print({ALARM_LINE!r}); sys.stdout.flush(); time.sleep(60)",
    )
    started = time.monotonic()
    result = await alarms.read_alarms_with_deadline(
        VC, Settings(mock_mode=False), timeout=1.0
    )
    assert result.alarms is not None and time.monotonic() - started < 5


async def test_parent_malformed_task_response_keeps_the_alarms(monkeypatch):
    for bad in ('{"tasks": {"instance_uuid": "i"}}', '{"tasks": "oops"}', "not json"):
        scripted_child(monkeypatch, f"print({ALARM_LINE!r}); print({bad!r})")
        result = await alarms.read_alarms_with_deadline(
            VC, Settings(mock_mode=False), timeout=5, read_tasks=True
        )
        assert result.alarms is not None and result.tasks is None
        assert "malformed" in str(result.tasks_error)


@pytest.mark.parametrize("bad", ["not json", '{"alarms": "oops"}', '{"alarms": {"items": []}}'])
async def test_parent_malformed_alarm_response_is_a_typed_error(monkeypatch, bad):
    scripted_child(monkeypatch, f"print({bad!r})")
    with pytest.raises(alarms.AlarmSnapshotError, match="malformed"):
        await alarms.read_alarms_with_deadline(
            VC, Settings(mock_mode=False), timeout=5, read_tasks=True
        )


async def test_parent_alarm_line_over_the_limit_is_a_typed_error(monkeypatch):
    monkeypatch.setattr(alarms, "_RESPONSE_LINE_LIMIT", 1024)
    scripted_child(monkeypatch, "print('x' * 5000)")
    with pytest.raises(alarms.AlarmSnapshotError, match="malformed"):
        await alarms.read_alarms_with_deadline(
            VC, Settings(mock_mode=False), timeout=5
        )
