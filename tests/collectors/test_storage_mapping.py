"""データストアと LUN の対応・NFS の接続先の読み取りと正規化を試験する（Issue #562 の PR C）。

規則の正本は ``docs/plans/2026-12-08-storage-paths.md`` の 2.2・2.3・2.9 と 5 章の C である。
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim

from vcenter_event_assistant.collectors import storage_paths as sp
from vcenter_event_assistant.collectors.config_values import encode
from vcenter_event_assistant.collectors.inventory_config import PropertyRow
from vcenter_event_assistant.collectors.storage_mapping import (
    MAX_DISK_NAME,
    STORAGE_MAPPING_PATHS,
    disk_device,
    nfs_value,
    normalize_storage_mapping,
    read_storage_mapping,
)

NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


class ReadTimeout(TimeoutError):
    pass


def mount(host):
    return vim.Datastore.HostMount(
        key=vim.HostSystem(host),
        mountInfo=vim.host.MountInfo(path="/vmfs/volumes/secret", accessMode="readWrite"),
    )


def vmfs_info(*disks, local=False, volume=True):
    vmfs = (
        vim.host.VmfsVolume(
            name="secret-volume",
            local=local,
            extent=[vim.host.ScsiDisk.Partition(diskName=d, partition=1) for d in disks],
        )
        if volume
        else None
    )
    return vim.host.VmfsDatastoreInfo(name="secret-ds", url="ds:///secret", vmfs=vmfs)


def nas_info(**nas):
    nas.setdefault("remoteHost", "NFS-Server.example")
    nas.setdefault("remotePath", "/export/secret")
    nas.setdefault("type", "NFS")
    nas.setdefault("name", "secret-nas")
    return vim.host.NasDatastoreInfo(name="secret-ds", url="ds:///secret", nas=vim.host.NasVolume(**nas))


def ds_row(moid="datastore-1", *, kind="VMFS", info=None, accessible=True, hosts=("host-1",), missing=(), name="ds-a"):
    props = {
        "name": name,
        "summary.type": kind,
        "summary.accessible": accessible,
        "info": info if info is not None else vmfs_info("naa.600A"),
        "host": [mount(h) for h in hosts],
    }
    for path in missing:
        props.pop(path, None)
    return PropertyRow(vim.Datastore(moid), props, set(missing))


def normalize(*rows):
    return normalize_storage_mapping(rows, instance_uuid="instance", started_at=NOW, observed_at=NOW)


def test_paths_are_the_probe_datastore_paths():
    # 道具（PR B）が実機で拒まれないことを確かめたパスを読む（計画書 1.5・2.3）。派生型のパスは使わない。
    assert STORAGE_MAPPING_PATHS == {vim.Datastore: sp.DATASTORE_PATHS}
    assert sp.DATASTORE_PATHS == ("name", "summary.type", "summary.accessible", "info", "host")


@pytest.mark.parametrize(
    ("disk", "expected"),
    [
        ("naa.600A", ("naa.600A", "exact")),
        ("NAA.600A", ("NAA.600A", "exact")),
        ("t10.ATA_disk", ("t10.ATA_disk", "exact")),
        # 区画の番号の付いた形（実機では確かめていない）。番号を除いてデバイス ID にし、件数を警告に数える。
        ("naa.600A:3", ("naa.600A", "partition")),
        # mpx. も末尾の番号だけを外す（L0 は数字だけではないので外れない）。E2 の canonicalName と同じ形。
        ("mpx.vmhba0:C0:T0:L0:1", ("mpx.vmhba0:C0:T0:L0", "partition")),
        ("mpx.vmhba0:C0:T0:L0", ("mpx.vmhba0:C0:T0:L0", "exact")),
        # 既知の接頭辞でない形も対応にする（ホストで修飾される）。件数を警告に数える。
        ("weird-disk", ("weird-disk", "other")),
        ("", (None, "empty")),
        (None, (None, "empty")),
    ],
)
def test_disk_name_rules(disk, expected):
    assert disk_device(disk) == expected


def test_shared_device_is_one_unqualified_lowercase_element():
    read = normalize(ds_row(info=vmfs_info("NAA.600A"), hosts=("host-1", "host-2")))
    ds = read.datastores["datastore-1"]
    assert ds.readable and ds.kind == "vmfs" and ds.vmfs_present
    assert ds.devices == {"naa.600a": "NAA.600A"}


@pytest.mark.parametrize("local", [False, None])
def test_naa_and_eui_without_local_true_are_shared(local):
    info = vmfs_info("eui.0011", local=local)
    if local is None:
        info.vmfs.local = None
    read = normalize(ds_row(info=info))
    assert read.datastores["datastore-1"].devices == {"eui.0011": "eui.0011"}


def test_local_volume_is_qualified_by_each_mounting_host():
    # local が真なら naa. でもホストで修飾し、マウントしているホストごとに要素を作る（計画書 2.2）。
    read = normalize(ds_row(info=vmfs_info("naa.600A", local=True), hosts=("host-1", "host-2")))
    assert read.datastores["datastore-1"].devices == {
        "host-1/naa.600a": "naa.600A",
        "host-2/naa.600a": "naa.600A",
    }


@pytest.mark.parametrize("disk", ["t10.ATA_Disk", "mpx.vmhba0:C0:T0:L0", "vml.0100"])
def test_other_prefixes_are_qualified_regardless_of_local(disk):
    read = normalize(ds_row(info=vmfs_info(disk, local=False)))
    assert read.datastores["datastore-1"].devices == {f"host-1/{disk.lower()}": disk}


def test_element_rule_is_the_shared_device_element():
    # ホスト側（E2）と同じ関数で同じ要素になる（共通の規則）。
    for disk, local in (("naa.1", False), ("naa.1", True), ("t10.x", None), ("eui.2", None)):
        read = normalize(ds_row(info=vmfs_info(disk, local=bool(local))))
        assert set(read.datastores["datastore-1"].devices) == {
            sp.device_element(disk, host_moid="host-1", local=bool(local))
        }


def test_qualified_device_without_mounting_hosts_is_not_mapped():
    read = normalize(ds_row(info=vmfs_info("t10.x"), hosts=()))
    assert read.datastores["datastore-1"].devices == {}
    assert read.forms["no_host"] == 1
    # 要素を作れなかったデータストアは、保存の側が持ち越す（修飾つきの行を閉じない）。
    assert read.datastores["datastore-1"].incomplete is True


def test_shared_device_without_mounting_hosts_is_complete():
    read = normalize(ds_row(info=vmfs_info("naa.1"), hosts=()))
    ds = read.datastores["datastore-1"]
    assert ds.devices == {"naa.1": "naa.1"} and ds.incomplete is False
    assert read.forms["no_host"] == 0


def test_mount_without_a_host_moid_is_skipped_and_counted():
    row = ds_row(info=vmfs_info("t10.x"), hosts=("host-1",))
    # pyVmomi の型は key を必須にするので、応答の欠けを模した物で表す。
    row.props["host"].append(Obj(key=None, mountInfo=vim.host.MountInfo(accessMode="readWrite")))
    read = normalize(row)
    ds = read.datastores["datastore-1"]
    # 空のホストで "/t10.x" の要素を作らない。
    assert ds.devices == {"host-1/t10.x": "t10.x"}
    assert read.forms["no_host"] == 1
    assert ds.incomplete is True


def test_empty_and_odd_disk_names_are_counted():
    read = normalize(ds_row(info=vmfs_info("", "naa.1:2", "odd", "naa.1")))
    ds = read.datastores["datastore-1"]
    # 空は対応にしない。区画の番号の付いた形は番号を除いた形と同じ要素になる。
    assert ds.devices == {"naa.1": "naa.1", "host-1/odd": "odd"}
    assert read.forms == {"empty": 1, "partition": 1, "other": 1}


def test_long_element_is_hashed_and_disk_name_is_cut():
    long = "naa." + "a" * 2000
    read = normalize(ds_row(info=vmfs_info(long)))
    ((element, disk),) = read.datastores["datastore-1"].devices.items()
    assert len(element) == 32 and "/" not in element
    assert disk == long[:MAX_DISK_NAME]


def test_vmfs_without_volume_and_unreadable_paths():
    read = normalize(
        ds_row("datastore-1", info=vmfs_info(volume=False)),
        ds_row("datastore-2", missing=["info"]),
        ds_row("datastore-3", accessible=False),
    )
    assert read.datastores["datastore-1"].kind == "vmfs"
    assert not read.datastores["datastore-1"].vmfs_present
    assert not read.datastores["datastore-2"].readable
    assert read.datastores["datastore-3"].accessible is False


def test_nfs_value_keeps_the_endpoint_and_drops_the_user_name():
    info = nas_info(userName="secret-user", securityType="AUTH_SYS", protocolEndpoint=False)
    read = normalize(ds_row(kind="NFS", info=info))
    ds = read.datastores["datastore-1"]
    assert ds.kind == "nas" and ds.devices == {}
    assert ds.nfs == {
        "type": "NFS",
        "security_type": "AUTH_SYS",
        "protocol_endpoint": False,
        "remote_host": "NFS-Server.example",
        "remote_path": "/export/secret",
        "remote_host_names": None,
        "remote_host_names_count": 0,
        "server_key": "nfs-server.example",
    }
    assert "secret-user" not in repr(ds.nfs)


def test_nfs41_with_several_addresses_uses_the_sorted_names_as_the_key():
    value = nfs_value(
        vim.host.NasVolume(
            type="NFS41",
            remoteHost="B.example",
            remotePath="/x",
            remoteHostNames=["B.example", "a.example"],
            name="n",
        )
    )
    assert value["remote_host_names"] == ["B.example", "a.example"]
    assert value["remote_host_names_count"] == 2
    assert value["server_key"] == "a.example,b.example"


def test_same_server_in_different_case_has_the_same_key():
    a = nfs_value(vim.host.NasVolume(type="NFS", remoteHost="NAS.example", remotePath="/a", name="n"))
    b = nfs_value(vim.host.NasVolume(type="NFS", remoteHost="nas.EXAMPLE", remotePath="/b", name="n"))
    assert a["server_key"] == b["server_key"] == "nas.example"


def test_nfs_text_is_cleaned_and_the_names_are_capped():
    value = nfs_value(
        vim.host.NasVolume(
            type="NFS41",
            remoteHost="h\x00ost" + "x" * 400,
            remotePath="/p\x1f",
            remoteHostNames=[f"n{i}.example" for i in range(40)],
            name="n",
        )
    )
    assert value["remote_host"] == ("host" + "x" * 400)[:255]
    assert value["remote_path"] == "/p"
    assert len(value["remote_host_names"]) == 16
    assert value["remote_host_names_count"] == 40


def test_nfs_without_nas_has_no_value():
    info = vim.host.NasDatastoreInfo(name="secret-ds", url="ds:///secret")
    read = normalize(ds_row(kind="NFS", info=info))
    assert read.datastores["datastore-1"].kind == "nas"
    assert read.datastores["datastore-1"].nfs is None


def test_other_info_types_have_no_mapping():
    info = vim.host.VvolDatastoreInfo(name="secret-ds", url="ds:///secret")
    read = normalize(ds_row(kind="VVOL", info=info))
    ds = read.datastores["datastore-1"]
    assert ds.kind == "other" and ds.devices == {} and ds.nfs is None


def test_value_fits_the_rule_size_after_cleanup():
    value = nfs_value(vim.host.NasVolume(type="NFS", remoteHost="h", remotePath="/p", name="n"))
    assert len(encode(value).encode()) < 1024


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


@pytest.fixture(autouse=True)
def no_view_rpc(monkeypatch):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)


def test_read_is_one_datastore_request(serialize_retrieve_call):
    content, collector = pc_content(
        Obj(
            token=None,
            objects=[
                raw(
                    vim.Datastore("datastore-1"),
                    {
                        "name": "ds",
                        "summary.type": "VMFS",
                        "summary.accessible": True,
                        "info": vmfs_info("naa.1"),
                        "host": [mount("host-1")],
                    },
                )
            ],
        )
    )
    read = read_storage_mapping(content, deadline=float("inf"), timeout_error=ReadTimeout)
    xml = serialize_retrieve_call(collector)
    for path in sp.DATASTORE_PATHS:
        assert f"<pathSet>{path}</pathSet>".encode() in xml
    (call,) = collector.RetrievePropertiesEx.call_args_list
    (spec,) = call.kwargs["specSet"]
    assert {p.type._wsdlName: list(p.pathSet) for p in spec.propSet} == {"Datastore": list(sp.DATASTORE_PATHS)}
    assert all(isinstance(p.pathSet, list) for p in spec.propSet)
    content.viewManager.CreateContainerView.assert_called_once_with(content.rootFolder, [vim.Datastore], True)
    assert read.instance_uuid == "instance"
    assert read.datastores["datastore-1"].devices == {"naa.1": "naa.1"}
