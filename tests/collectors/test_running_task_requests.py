"""実行中のタスクの読み取りの要求を、実機に送るときと同じく直列化できることを確かめる。"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import Mock

from pyVmomi import vim, vmodl

from vcenter_event_assistant.collectors import alarms


def test_running_task_request_serializes_whole_filter_spec(serialize_retrieve_call):
    tasks = [vim.Task("task-1"), vim.Task("task-2")]
    info = vim.TaskInfo(
        key="task-1",
        task=tasks[0],
        descriptionId="VirtualMachine.clone",
        state=vim.TaskInfo.State.running,
        startTime=datetime(2026, 3, 1, tzinfo=timezone.utc),
    )
    pc = Mock()
    pc.RetrievePropertiesEx.return_value = NS(
        objects=[
            vmodl.query.PropertyCollector.ObjectContent(
                obj=tasks[0],
                propSet=[vmodl.DynamicProperty(name="info", val=info)],
                missingSet=[],
            )
        ],
        token=None,
    )
    content = NS(
        about=NS(instanceUuid="u"),
        taskManager=vim.TaskManager("TaskManager"),
        propertyCollector=pc,
    )
    result = alarms.read_running_tasks(content)
    assert [item["task_key"] for item in result.items] == ["task-1"]
    xml = serialize_retrieve_call(pc)
    assert b"<pathSet>info</pathSet>" in xml
    assert b"<path>recentTask</path>" in xml  # taskManager から recentTask をたどる
