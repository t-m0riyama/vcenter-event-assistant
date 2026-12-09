"""LUN とパスの full の読み取り（Issue #562 の PR E2a）を試験する。

ホストの一覧は 1 つの要求で読み、full は選んだホストだけを 1 台ずつの要求で読む（計画書 2.5）。
"""

from __future__ import annotations

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl

from vcenter_event_assistant.collectors import storage_path_reads as spr


class ReadTimeout(TimeoutError):
    pass


def raw(ref, props, missing=()):
    return Obj(
        obj=ref,
        propSet=[Obj(name=name, val=val) for name, val in props.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def page(*rows, token=None):
    return Obj(token=token, objects=rows)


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


@pytest.fixture(autouse=True)
def no_view_rpc(monkeypatch):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)


def host(moid, connection="connected", maintenance=False, *, missing=()):
    props = {"name": f"esx-{moid}", "runtime.connectionState": connection, "runtime.inMaintenanceMode": maintenance}
    for path in missing:
        props.pop(path)
    return raw(vim.HostSystem(moid), props, missing)


def storage(moid, *, missing=(), empty=False, quiet=False):
    disk = vim.host.ScsiDisk(
        key="lun-1", canonicalName="naa.600a", lunType="disk", localDisk=False, operationalState=["ok"]
    )
    info = vim.host.MultipathInfo(
        lun=[
            vim.host.MultipathInfo.LogicalUnit(
                key="mp-1",
                id="id-1",
                lun="lun-1",
                path=[
                    vim.host.MultipathInfo.Path(
                        key="k1",
                        name="vmhba2:C0:T0:L1",
                        pathState="active",
                        adapter="key-vim.host.FibreChannelHba-vmhba2",
                    ),
                    vim.host.MultipathInfo.Path(
                        key="k2",
                        name="fc.2000:1000-fc.5000:5001-naa.600a",
                        pathState="dead",
                        adapter="key-vim.host.FibreChannelHba-vmhba3",
                    ),
                ],
                policy=vim.host.MultipathInfo.LogicalUnitPolicy(policy="VMW_PSP_RR"),
            )
        ]
    )
    props = {
        "config.storageDevice.scsiLun": [] if empty else [disk],
        "config.storageDevice.multipathInfo": vim.host.MultipathInfo() if empty else info,
    }
    for path in missing:
        props.pop(path)
    # quiet: 項目が応答に無く、missingSet にも入らない。
    return page(raw(vim.HostSystem(moid), props, () if quiet else missing))


def everything(instance, hosts, light=None):
    return [moid for moid, h in hosts.items() if h.readable]


def read(content, select=everything, **kwargs):
    kwargs.setdefault("deadline", float("inf"))
    kwargs.setdefault("full_deadline", float("inf"))
    return spr.read_storage_paths(content, select_due=select, timeout_error=ReadTimeout, **kwargs)


def test_host_list_is_one_request_and_full_reads_one_host_per_request(serialize_retrieve_call):
    content, collector = pc_content(
        page(host("host-1"), host("host-2")),
        storage("host-1"),
        storage("host-2"),
    )
    result = read(content)
    serialize_retrieve_call(collector)  # 実機に送るときと同じく直列化できる（PR #399）
    overview, *fulls = collector.RetrievePropertiesEx.call_args_list
    (spec,) = overview.kwargs["specSet"]
    assert [list(p.pathSet) for p in spec.propSet] == [list(spr.PATH_HOST_PATHS)]
    assert len(fulls) == 2
    for call, moid in zip(fulls, ("host-1", "host-2"), strict=True):
        (spec,) = call.kwargs["specSet"]
        assert [o.obj._moId for o in spec.objectSet] == [moid]
        (prop,) = spec.propSet
        # E2a で使わない hostBusAdapter（iSCSI のターゲットのアドレスなど）は要求しない。
        assert isinstance(prop.pathSet, list) and list(prop.pathSet) == [
            "config.storageDevice.scsiLun",
            "config.storageDevice.multipathInfo",
        ]
    assert result.instance_uuid == "instance"
    assert result.due == ["host-1", "host-2"]
    full = result.full["host-1"]
    assert full.reason == "ok"
    assert (full.values.luns, full.values.paths) == (1, 2)
    assert result.complete and result.failed == 0


def test_only_selected_hosts_are_read():
    content, collector = pc_content(page(host("host-1"), host("host-2")), storage("host-2"))
    seen = {}

    def select(instance, hosts, light=None):
        seen.update(instance=instance, hosts=dict(hosts))
        return ["host-2"]

    result = read(content, select)
    assert seen["instance"] == "instance" and set(seen["hosts"]) == {"host-1", "host-2"}
    assert collector.RetrievePropertiesEx.call_count == 2
    assert set(result.full) == {"host-2"}


def test_disconnected_maintenance_and_unread_hosts_are_not_readable():
    content, _ = pc_content(
        page(
            host("host-1", "disconnected"),
            host("host-2", maintenance=True),
            host("host-3", missing=["runtime.connectionState"]),
            host("host-4", missing=["runtime.inMaintenanceMode"]),
            host("host-5"),
        ),
        storage("host-5"),
    )
    result = read(content)
    assert {m for m, h in result.hosts.items() if h.readable} == {"host-5"}
    assert result.hosts["host-3"].connection is None


def test_missing_or_empty_storage_device_is_not_recorded():
    content, _ = pc_content(
        page(host("host-1"), host("host-2"), host("host-3")),
        storage("host-1", missing=["config.storageDevice.multipathInfo"]),
        storage("host-2", empty=True),
        page(),  # host-3 は応答に無い（読み取りの間に消えたなど）
    )
    result = read(content)
    assert result.full["host-1"].reason == "missing" and result.full["host-1"].values is None
    assert result.full["host-2"].reason == "empty" and result.full["host-2"].values is None
    assert "host-3" not in result.full


def test_failed_hosts_are_counted_and_the_rest_are_read():
    content, _ = pc_content(
        page(host("host-1"), host("host-2")),
        vmodl.fault.SystemError(reason="secret"),
        storage("host-2"),
    )
    result = read(content)
    assert result.failed == 1 and result.failed_hosts == {"host-1"}
    assert set(result.full) == {"host-2"}


def test_consecutive_failures_with_nothing_read_return_the_host_list():
    # ホストの一覧を読めたら、1 台も読めずに打ち切っても送出しない（消えたホストの掃除と時期の
    # 記録に一覧を使う。レビューの S1）。
    content, _ = pc_content(
        page(host("host-1"), host("host-2"), host("host-3"), host("host-4")),
        *[vmodl.fault.SystemError(reason="secret")] * 3,
    )
    result = read(content)
    assert set(result.hosts) == {"host-1", "host-2", "host-3", "host-4"}
    assert result.full == {} and result.failed_hosts == {"host-1", "host-2", "host-3"}
    assert not result.complete and result.error == "SystemError"


def test_multipath_info_not_returned_with_luns_is_missing():
    # scsiLun だけが返り multipathInfo が返らない（missingSet にも無い）ときは、全パスを消さずに持ち越す。
    content, _ = pc_content(
        page(host("host-1")),
        storage("host-1", missing=["config.storageDevice.multipathInfo"], quiet=True),
    )
    result = read(content)
    assert result.full["host-1"].reason == "missing"


def test_progress_knows_the_host_in_flight_and_ignores_late_pages():
    content, _ = pc_content()
    progress = spr.ReadProgress()
    seen = []
    replies = iter([page(host("host-1"), host("host-2"), host("host-3")), storage("host-1"), None, storage("host-3")])

    def retrieve(*args, **kwargs):
        reply = next(replies)
        if reply is None:
            # host-2 の要求の途中で、呼び出し元が待つのをやめた。
            seen.append(progress.take())
            raise vmodl.fault.SystemError(reason="secret")
        return reply

    content.propertyCollector.RetrievePropertiesEx.side_effect = retrieve
    read(content, progress=progress)
    (taken,) = seen
    # 待つのをやめた時点の結果: host-1 は読めた、host-2 は要求の途中（失敗に数える）、host-3 は残り。
    assert set(taken.full) == {"host-1"}
    assert taken.failed_hosts == {"host-2"}
    assert not taken.complete
    # 待つのをやめた後に届いたページ（host-3）は、共有の結果に足さない。
    assert set(progress.take().full) == {"host-1"}


def test_progress_keeps_hosts_that_failed_before_the_timeout():
    # PR #640 の指摘: 2 台が失敗したあと、3 台目の要求が返らないまま待つのをやめた。
    content, _ = pc_content()
    progress = spr.ReadProgress()
    seen = []
    replies = iter([
        page(*(host(f"host-{i}") for i in range(1, 5))),
        vmodl.fault.SystemError(reason="secret"),
        vmodl.fault.SystemError(reason="secret"),
        None,
    ])

    def retrieve(*args, **kwargs):
        reply = next(replies)
        if reply is None:
            seen.append(progress.take())
            raise vmodl.fault.SystemError(reason="secret")
        if isinstance(reply, Exception):
            raise reply
        return reply

    content.propertyCollector.RetrievePropertiesEx.side_effect = retrieve
    read(content, progress=progress)
    (taken,) = seen
    assert taken.failed_hosts == {"host-1", "host-2", "host-3"}
    assert taken.full == {} and not taken.complete


def test_consecutive_failures_after_some_reads_keep_what_was_read():
    content, _ = pc_content(
        page(*(host(f"host-{i}") for i in range(5))),
        storage("host-0"),
        *[vmodl.fault.SystemError(reason="secret")] * 3,
    )
    result = read(content)
    assert set(result.full) == {"host-0"}
    assert not result.complete and result.error == "SystemError"


def test_full_deadline_stops_starting_new_hosts(monkeypatch):
    content, collector = pc_content(page(host("host-1"), host("host-2")), storage("host-1"))
    ticks = iter([0.0, 100.0])
    monkeypatch.setattr("vcenter_event_assistant.collectors.entity_state.monotonic", lambda: next(ticks))
    result = read(content, full_deadline=50.0)
    assert set(result.full) == {"host-1"}
    assert not result.complete
    assert collector.RetrievePropertiesEx.call_count == 2
