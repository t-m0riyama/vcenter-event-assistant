"""LUN とパスの light の読み取り（Issue #562 の PR E2b）を試験する。

案 C の前提（light のパスの名前の集合が、full のパスの名前の集合と一致する）を実機で確かめる関数
``compare_path_names`` は、1 台のホストの light と full を読み、件数と名前の形の分布だけを返す。
"""

from __future__ import annotations

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl

from vcenter_event_assistant.collectors import storage_path_light as spl


class ReadTimeout(TimeoutError):
    pass


def raw(ref, props, missing=()):
    return Obj(
        obj=ref,
        propSet=[Obj(name=name, val=val) for name, val in props.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def page(*rows):
    return Obj(token=None, objects=rows)


@pytest.fixture(autouse=True)
def no_view_rpc(monkeypatch):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)


def pc_content(*replies):
    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = list(replies)
    view_manager = Mock()
    view_manager.CreateContainerView.return_value = vim.view.ContainerView("view-1")
    content = Obj(
        rootFolder=vim.Folder("folder-1"),
        propertyCollector=collector,
        viewManager=view_manager,
        about=Obj(instanceUuid="instance"),
    )
    return content, collector


def host(moid, connection="connected", maintenance=False):
    props = {"name": f"esx-{moid}", "runtime.connectionState": connection, "runtime.inMaintenanceMode": maintenance}
    return raw(vim.HostSystem(moid), props)


def state_info(*paths):
    return vim.host.MultipathStateInfo(
        path=[vim.host.MultipathStateInfo.Path(name=name, pathState=state) for name, state in paths]
    )


def light(moid, *paths, missing=False):
    if missing:
        return page(raw(vim.HostSystem(moid), {}, ["config.multipathState"]))
    return page(raw(vim.HostSystem(moid), {"config.multipathState": state_info(*paths)}))


def full(moid, luns):
    """luns: [(canonicalName, lunType, [(path name, state)])]"""
    scsi = []
    mps = []
    for index, (name, lun_type, paths) in enumerate(luns):
        key = f"lun-{index}"
        cls = vim.host.ScsiDisk if lun_type == "disk" else vim.host.ScsiLun
        scsi.append(cls(key=key, canonicalName=name, lunType=lun_type, operationalState=["ok"]))
        mps.append(
            vim.host.MultipathInfo.LogicalUnit(
                key=f"mp-{index}",
                id=f"id-{index}",
                lun=key,
                path=[
                    vim.host.MultipathInfo.Path(
                        key=f"k-{index}-{n}", name=p, pathState=s, adapter="key-vim.host.FibreChannelHba-vmhba2"
                    )
                    for n, (p, s) in enumerate(paths)
                ],
            )
        )
    props = {
        "config.storageDevice.scsiLun": scsi,
        "config.storageDevice.multipathInfo": vim.host.MultipathInfo(lun=mps),
    }
    return page(raw(vim.HostSystem(moid), props))


def test_light_states_are_names_and_states_only():
    result = spl.light_states(state_info(("vmhba2:C0:T0:L1", "active"), ("", "dead"), ("vmhba2:C0:T0:L1", "dead")))
    assert result.states == {"vmhba2:C0:T0:L1": "active"}
    assert (result.unnamed, result.duplicate) == (1, 1)
    assert spl.light_states(None).states == {}


def test_light_states_cut_unknown_texts():
    result = spl.light_states(state_info(("p", "weird\x00" + "x" * 100)))
    assert len(result.states["p"]) == 64 and "\x00" not in result.states["p"]


def test_compare_reads_one_host_light_and_full_and_returns_counts_only(serialize_retrieve_call):
    names = ["vmhba2:C0:T0:L1", "fc.2000:1000-fc.5000:5001-naa.600a", "vmhba64:C0:T0:L0"]
    content, collector = pc_content(
        page(host("host-2"), host("host-1"), host("host-3", "disconnected")),
        light("host-1", (names[0], "active"), (names[1], "dead"), (names[2], "active"), ("iqn.x:1-naa.700", "active")),
        full(
            "host-1",
            [
                ("naa.600a", "disk", [(names[0], "active"), (names[1], "active")]),
                ("mpx.vmhba64:C0:T0:L0", "cdrom", [(names[2], "active")]),
                ("naa.800", "disk", [("sas.1-sas.2-naa.800", "active")]),
            ],
        ),
    )
    result = spl.compare_path_names(content, deadline=float("inf"), timeout_error=ReadTimeout)
    serialize_retrieve_call(collector)  # 実機に送るときと同じく直列化できる（PR #399）
    _, light_call, full_call = collector.RetrievePropertiesEx.call_args_list
    for call, paths in (
        (light_call, ["config.multipathState"]),
        (full_call, ["config.storageDevice.scsiLun", "config.storageDevice.multipathInfo"]),
    ):
        (spec,) = call.kwargs["specSet"]
        # 読めるホストのうち moid の順で最初の 1 台だけを、1 台ずつの要求で読む。
        assert [o.obj._moId for o in spec.objectSet] == ["host-1"]
        (prop,) = spec.propSet
        assert isinstance(prop.pathSet, list) and list(prop.pathSet) == paths
    assert (result.hosts, result.readable_hosts) == (3, 2)
    assert (result.light, result.full) == ("ok", "ok")
    assert (result.light_paths, result.full_paths) == (4, 4)
    assert (result.matched, result.light_only, result.full_only) == (3, 1, 1)
    # 一致した名前のうち、状態が違う数（読む時刻の差でも起きる）。
    assert result.state_differs == 1
    # full の側で disk でない LUN のパス（E2a は記録しない）。
    assert result.full_non_disk_paths == 1
    assert result.light_shapes == {"runtime": 2, "fc": 1, "iqn": 1}
    assert result.full_shapes == {"runtime": 2, "fc": 1, "sas": 1}
    assert result.error is None
    text = repr(result)
    for secret in ("naa.600a", "fc.2000", "esx-", "host-1", "vmhba2:C0"):
        assert secret not in text


def test_compare_reads_the_given_host():
    content, collector = pc_content(
        page(host("host-1"), host("host-2")),
        light("host-2", ("p", "active")),
        full("host-2", [("naa.1", "disk", [("p", "active")])]),
    )
    result = spl.compare_path_names(content, host_moid="host-2", deadline=float("inf"), timeout_error=ReadTimeout)
    assert (result.matched, result.light_only, result.full_only) == (1, 0, 0)


def test_compare_reports_missing_and_failed_reads_by_type_name():
    content, _ = pc_content(
        page(host("host-1")),
        light("host-1", missing=True),
        vmodl.fault.SystemError(reason="secret 10.0.0.1"),
    )
    result = spl.compare_path_names(content, deadline=float("inf"), timeout_error=ReadTimeout)
    assert result.light == "missing" and result.full == "failed"
    assert result.error == "SystemError"
    assert "secret" not in repr(result)


def test_compare_without_a_readable_host():
    content, collector = pc_content(page(host("host-1", "disconnected")))
    result = spl.compare_path_names(content, deadline=float("inf"), timeout_error=ReadTimeout)
    assert (result.light, result.full) == ("not_read", "not_read")
    assert collector.RetrievePropertiesEx.call_count == 1
