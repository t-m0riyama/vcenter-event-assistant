"""ホストごとのマウントの状態の読み取りと正規化を試験する（Issue #562 の PR E1）。

規則の正本は ``docs/plans/2026-12-08-storage-paths.md`` の 2.9 と 5 章の E1 である。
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
from vcenter_event_assistant.collectors.storage_mounts import (
    STORAGE_MOUNT_PATHS,
    normalize_storage_mounts,
    read_storage_mounts,
)

NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


class ReadTimeout(TimeoutError):
    pass


def mount(host, **info):
    info.setdefault("accessMode", "readWrite")
    return vim.Datastore.HostMount(
        key=vim.HostSystem(host),
        mountInfo=vim.host.MountInfo(path="/vmfs/volumes/secret-mount", **info),
    )


def nfs_mount(host, **info):
    defaults = dict(
        mounted=True,
        accessible=True,
        vmknicName="vmk-secret",
        vmknicActive=False,
        numTcpConnections=1,
    )
    return mount(host, **{**defaults, **info})


def ds_row(moid="datastore-1", *, kind="NFS", accessible=True, mounts=(), missing=(), drop=()):
    props = {"summary.type": kind, "summary.accessible": accessible, "host": list(mounts)}
    for path in (*missing, *drop):
        props.pop(path, None)
    return PropertyRow(vim.Datastore(moid), props, set(missing))


def host_row(moid="host-1", connection="connected", *, name="esx-secret", missing=()):
    props = {"name": name, "runtime.connectionState": connection}
    for path in missing:
        props.pop(path, None)
    return PropertyRow(vim.HostSystem(moid), props, set(missing))


def normalize(*rows):
    return normalize_storage_mounts(rows, instance_uuid="instance", started_at=NOW, observed_at=NOW)


def test_paths_are_a_subset_of_the_probe_datastore_paths():
    # 道具（PR B）が実機で拒まれないことを確かめたパスだけを読む（計画書 1.5）。info と name は読まない。
    assert sp.MOUNT_DATASTORE_PATHS == ("summary.type", "summary.accessible", "host")
    assert set(sp.MOUNT_DATASTORE_PATHS) <= set(sp.DATASTORE_PATHS)
    assert sp.MOUNT_HOST_PATHS == ("name", "runtime.connectionState")
    assert STORAGE_MOUNT_PATHS == {
        vim.HostSystem: sp.MOUNT_HOST_PATHS,
        vim.Datastore: sp.MOUNT_DATASTORE_PATHS,
    }
    # 比べる項目（計画書 2.9・8.3 の N2）。vmknic_active と TCP の接続の数は比べない。
    assert sp.MOUNT_HASH_FIELDS == (
        "datastore_type",
        "mounted",
        "accessible",
        "inaccessible_reason",
        "access_mode",
        "mount_failed_reason",
    )


def test_mount_value_matches_the_plan_and_drops_names_and_connections():
    (reading,) = sp.read_mounts([nfs_mount("host-1")])
    value = sp.mount_value(reading, datastore_type="NFS")
    # 検証用の実機の NFS のマウントの値（計画書 1.5・2.9）。
    assert value == {
        "datastore_type": "NFS",
        "mounted": True,
        "accessible": True,
        "inaccessible_reason": None,
        "access_mode": "readWrite",
        "mount_failed_reason": None,
        "vmknic_active": False,
    }
    # vmknicName（環境の名前）・numTcpConnections・path は値に入れない。
    assert "secret" not in repr(value)
    assert "tcp" not in repr(value).lower()


def test_old_versions_without_the_fields_become_null():
    # MountInfo の項目は版ごとに足された（計画書 1.4）。返らなければ null で記録する。
    (reading,) = sp.read_mounts([mount("host-1")])
    value = sp.mount_value(reading, datastore_type="VMFS")
    assert value == {
        "datastore_type": "VMFS",
        "mounted": None,
        "accessible": None,
        "inaccessible_reason": None,
        "access_mode": "readWrite",
        "mount_failed_reason": None,
        "vmknic_active": None,
    }


def test_values_outside_the_enums_are_kept_as_text_with_a_length_limit():
    # 列挙に無い値（後の版で足された理由など）は、そのまま残す。制御文字を除き、64 文字で切る。
    reading = sp.MountReading(
        host="host-1",
        info=True,
        mounted=True,
        accessible=False,
        inaccessible_reason="NewReason\x00" + "x" * 100,
        access_mode="readWrite",
        mount_failed_reason="SOMETHING_NEW",
        vmknic_name=False,
        vmknic_active=None,
        tcp_connections=None,
    )
    value = sp.mount_value(reading, datastore_type="NFS42" * 20)
    assert value["inaccessible_reason"] == ("NewReason" + "x" * 100)[:64]
    assert value["mount_failed_reason"] == "SOMETHING_NEW"
    assert value["datastore_type"] == ("NFS42" * 20)[:64]
    assert len(encode(value).encode()) <= 1024


def test_read_mounts_keeps_the_probe_fields():
    readings = sp.read_mounts(
        [
            nfs_mount("host-1", numTcpConnections=4, vmknicActive=True),
            # mountInfo は必須の項目だが、応答の欠けに備えて無い形も読む。
            Obj(key=vim.HostSystem("host-2"), mountInfo=None),
        ]
    )
    assert readings[0].host == "host-1"
    assert readings[0].info and readings[0].vmknic_name and readings[0].vmknic_active is True
    assert readings[0].tcp_connections == 4
    assert readings[1].host == "host-2" and not readings[1].info


def test_normalize_groups_mounts_by_datastore_and_reads_hosts():
    read = normalize(
        host_row("host-1"),
        host_row("host-2", "disconnected"),
        ds_row("datastore-1", mounts=[nfs_mount("host-1"), nfs_mount("host-2")]),
        ds_row("datastore-2", kind="VMFS", mounts=[mount("host-1", mounted=True, accessible=True)]),
    )
    assert read.instance_uuid == "instance"
    assert read.started_at == NOW and read.observed_at == NOW
    assert {moid: (h.name, h.connection) for moid, h in read.hosts.items()} == {
        "host-1": ("esx-secret", "connected"),
        "host-2": ("esx-secret", "disconnected"),
    }
    assert read.datastores["datastore-1"].readable
    assert read.datastores["datastore-1"].datastore_type == "NFS"
    assert read.datastores["datastore-1"].accessible is True
    assert [m.host for m in read.datastores["datastore-1"].mounts] == ["host-1", "host-2"]
    assert read.datastores["datastore-2"].datastore_type == "VMFS"


@pytest.mark.parametrize("path", sp.MOUNT_DATASTORE_PATHS)
def test_datastore_with_a_missing_path_is_unreadable(path):
    # missingSet に入ったデータストアは読めなかったものとして、保存の側が持ち越す。
    read = normalize(host_row(), ds_row(mounts=[nfs_mount("host-1")], missing=[path]))
    assert not read.datastores["datastore-1"].readable


def test_host_absent_from_the_propset_means_no_mounts():
    # propSet に host が無い（missingSet でもない）のは、マウントが 0 件の応答として扱う（計画書 11 章の未確認）。
    read = normalize(host_row(), ds_row(drop=["host"]))
    assert read.datastores["datastore-1"].readable
    assert read.datastores["datastore-1"].mounts == []


def test_unread_connection_is_none():
    read = normalize(host_row(missing=["runtime.connectionState"]))
    assert read.hosts["host-1"].connection is None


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


def test_read_is_one_request_for_hosts_and_datastores(serialize_retrieve_call):
    # データストアの数に比例する 1 つの要求（ホストごとの呼び出しにしない）。PR #399 の注意で直列化する。
    content, collector = pc_content(
        page(
            raw(vim.HostSystem("host-1"), {"name": "esx", "runtime.connectionState": "connected"}),
            raw(
                vim.Datastore("datastore-1"),
                {"summary.type": "NFS", "summary.accessible": True, "host": [nfs_mount("host-1")]},
            ),
        )
    )
    read = read_storage_mounts(content, deadline=float("inf"), timeout_error=ReadTimeout)
    xml = serialize_retrieve_call(collector)
    for path in (*sp.MOUNT_HOST_PATHS, *sp.MOUNT_DATASTORE_PATHS):
        assert f"<pathSet>{path}</pathSet>".encode() in xml
    (call,) = collector.RetrievePropertiesEx.call_args_list
    (spec,) = call.kwargs["specSet"]
    assert {p.type._wsdlName: list(p.pathSet) for p in spec.propSet} == {
        "HostSystem": list(sp.MOUNT_HOST_PATHS),
        "Datastore": list(sp.MOUNT_DATASTORE_PATHS),
    }
    assert all(isinstance(p.pathSet, list) for p in spec.propSet)
    content.viewManager.CreateContainerView.assert_called_once_with(
        content.rootFolder, [vim.HostSystem, vim.Datastore], True
    )
    assert read.instance_uuid == "instance"
    assert set(read.hosts) == {"host-1"} and set(read.datastores) == {"datastore-1"}


def test_read_is_cut_between_pages_after_the_deadline(monkeypatch):
    content, collector = pc_content(
        page(raw(vim.HostSystem("host-1"), {"runtime.connectionState": "connected"}), token="next")
    )
    ticks = iter([5.0, 10.0])
    monkeypatch.setattr(
        "vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: next(ticks)
    )
    with pytest.raises(ReadTimeout):
        read_storage_mounts(content, deadline=10.0, timeout_error=ReadTimeout)
    collector.CancelRetrievePropertiesEx.assert_called_once_with("next")
