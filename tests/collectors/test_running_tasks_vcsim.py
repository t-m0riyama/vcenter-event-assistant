"""vcsim の実際の SOAP 経路で、recentTask から実行中のタスクを読む。

CI には vcsim が無いので、このファイルは CI では常に skip される（手元で vcsim を入れたときだけ流れる）。
拡張機能にタスクの型を登録し、TaskManager.CreateTask で queued のタスクを作り、SetTaskState で running にする。
"""

from __future__ import annotations

import re
import shutil
import ssl
import subprocess
import time
from datetime import datetime, timezone

import pytest
from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim

from vcenter_event_assistant.collectors import alarms

pytestmark = [
    pytest.mark.needs_loopback,
    pytest.mark.skipif(shutil.which("vcsim") is None, reason="vcsim is not installed"),
]


@pytest.fixture(autouse=True)
def _mock_vcenter_host_dns() -> None:
    """共通の DNS の差し替えは socket.getaddrinfo 全体を替えるので、vcsim への接続のために無効にする。"""


@pytest.fixture
def vcsim_content():
    proc = subprocess.Popen(
        [shutil.which("vcsim"), "-l", "127.0.0.1:0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={"TZ": "UTC", "PATH": "/usr/bin:/bin"},
    )
    si = None
    try:
        match = None
        deadline = time.monotonic() + 15
        while match is None and time.monotonic() < deadline:
            line = proc.stdout.readline()
            match = re.search(r"GOVC_URL=https://([^:]+):([^@]+)@127\.0\.0\.1:(\d+)/sdk", line)
        assert match, "vcsim did not report its URL"
        si = SmartConnect(
            host="127.0.0.1",
            port=int(match[3]),
            user=match[1],
            pwd=match[2],
            sslContext=ssl._create_unverified_context(),
        )
        yield si.RetrieveContent()
    finally:
        if si is not None:
            Disconnect(si)
        proc.terminate()
        proc.wait(timeout=10)


def _register_task_type(content, task_id):
    now = datetime.now(timezone.utc)
    content.extensionManager.RegisterExtension(
        vim.Extension(
            key="com.example.vea-test",
            version="1.0",
            description=vim.Description(label="vea test", summary="vea test"),
            lastHeartbeatTime=now,
            taskList=[vim.ExtensionTaskTypeInfo(taskID=task_id)],
        )
    )


def _create_task(content, vm, task_id, **kwargs):
    info = content.taskManager.CreateTask(
        obj=vm, taskTypeId=task_id, initiatedBy="vea-user", cancelable=True, **kwargs
    )
    return info.task, info


def test_vcsim_recent_tasks_are_read_through_the_real_request_path(vcsim_content):
    content = vcsim_content
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.VirtualMachine], True)
    vm = view.view[0]
    _register_task_type(content, "com.example.long")
    task_id = "com.example.long"

    # 完了したタスク（recentTask に残るが、結果から除かれる）。
    done_task, _ = _create_task(content, vm, task_id)
    done_task.SetTaskState("success", None, None)
    # 待ち行列のタスク。
    queued_task, queued_info = _create_task(content, vm, task_id)
    # 実行中のタスク。親と、parentTaskKey を持つ子。
    running_task, running_info = _create_task(content, vm, task_id)
    running_task.SetTaskState("running", None, None)
    child_task, child_info = _create_task(
        content, vm, task_id, parentTaskKey=running_info.key
    )
    child_task.SetTaskState("running", None, None)

    result = alarms.read_running_tasks(content)
    assert result.instance_uuid == content.about.instanceUuid
    by_key = {item["task_key"]: item for item in result.items}
    assert set(by_key) == {queued_info.key, running_info.key, child_info.key}
    assert by_key[queued_info.key]["state"] == "queued"
    assert by_key[queued_info.key]["started_at"] is None
    running = by_key[running_info.key]
    assert running["state"] == "running"
    assert running["entity_moid"] == vm._moId and running["entity_type"] == "VirtualMachine"
    assert running["entity_name"] == (running_info.entityName or None)
    assert running["started_at"].endswith("+00:00")
    assert running["queued_at"].endswith("+00:00")
    assert running["reason"] == "user" and running["user_name"] == running_info.reason.userName
    assert running["operation"] == task_id
    child = by_key[child_info.key]
    # vcsim は CreateTask の parentTaskKey を保存しない（読み戻すと未設定）。親子の写しは
    # tests/test_alarm_collector.py の TaskInfo で確かめる。保存されるようになったら、ここでも確かめる。
    assert child["parent_task_key"] in (None, running_info.key)
    # 完了したタスクは残らない。
    assert all(item["state"] in ("queued", "running") for item in result.items)
    assert content.taskManager.recentTask  # 完了したタスクも recentTask には残っている
