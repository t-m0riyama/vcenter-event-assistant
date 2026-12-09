"""ストレージのパスと LUN の読み取りの共有部品（Issue #562 の PR B）を試験する。"""

import json

from pyVmomi import vim

from vcenter_event_assistant.collectors import storage_paths as sp


def test_paths_match_the_plan():
    # 計画書 2.3・2.5 の読み方。道具（scripts/probe_storage_paths.py）と後続の PR C・E が共有する。
    assert sp.HOST_LIGHT_PATHS == ("config.multipathState",)
    assert sp.HOST_FULL_PATHS == (
        "config.storageDevice.scsiLun",
        "config.storageDevice.multipathInfo",
        "config.storageDevice.hostBusAdapter",
    )
    assert sp.DATASTORE_PATHS == ("name", "summary.type", "summary.accessible", "info", "host")
    assert set(sp.PATH_STATES) <= {str(v) for v in vim.host.MultipathInfo.PathState.values}
    assert sp.MAX_LUN_VALUE_BYTES == 16 * 1024


def test_device_prefix_only_returns_known_prefixes():
    assert sp.device_prefix("naa.600508b1") == "naa."
    assert sp.device_prefix("EUI.0025") == "eui."
    assert sp.device_prefix("t10.ATA_secret") == "t10."
    assert sp.device_prefix("mpx.vmhba32:C0:T0:L0") == "mpx."
    assert sp.device_prefix("vml.0200") == "vml."
    assert sp.device_prefix("secret.naa.1") is None
    assert sp.device_prefix("") is None
    assert sp.device_prefix(None) is None


def test_adapter_name_takes_the_tail_of_the_link_key():
    assert sp.adapter_name("key-vim.host.BlockHba-vmhba1") == "vmhba1"
    assert sp.adapter_name("key-vim.host.FibreChannelHba-vmhba64") == "vmhba64"
    assert sp.adapter_name("vmhba1") is None
    assert sp.adapter_name(None) is None


def test_runtime_path_name_shape():
    assert sp.is_runtime_path_name("vmhba1:C0:T0:L0")
    assert sp.is_runtime_path_name("vmhba64:C2:T13:L255")
    assert not sp.is_runtime_path_name("fc.2000-fc.5006-naa.6006")
    assert not sp.is_runtime_path_name("vmhba1:C0:T0")
    assert not sp.is_runtime_path_name(None)


def test_path_counts_counts_every_enum_value_and_other():
    counts = sp.path_counts(["active", "active", "dead", "weird", None])
    assert counts == {
        "standby": 0,
        "active": 2,
        "disabled": 0,
        "dead": 1,
        "unknown": 0,
        "other": 2,
    }


def _scsi_disk(key, name, *, local=None, state=("ok",)):
    return vim.host.ScsiDisk(
        key=key,
        canonicalName=name,
        lunType="disk",
        localDisk=local,
        operationalState=list(state),
    )


def _path(name, state, adapter="key-vim.host.FibreChannelHba-vmhba2"):
    return vim.host.MultipathInfo.Path(key=f"key-{name}", name=name, pathState=state, adapter=adapter)


def _mp_lun(key, scsi_key, paths, policy="VMW_PSP_RR"):
    return vim.host.MultipathInfo.LogicalUnit(
        key=key,
        id=f"id-{key}",
        lun=scsi_key,
        path=list(paths),
        policy=vim.host.MultipathInfo.LogicalUnitPolicy(policy=policy),
    )


def test_read_luns_joins_multipath_units_with_scsi_luns_by_key():
    shared = _scsi_disk("lun-1", "naa.600a", local=False)
    local = _scsi_disk("lun-2", "t10.local", local=True, state=("ok", "degraded"))
    cdrom = vim.host.ScsiLun(key="lun-3", canonicalName="mpx.vmhba32:C0:T0:L0", lunType="cdrom")
    info = vim.host.MultipathInfo(
        lun=[
            _mp_lun("mp-1", "lun-1", [_path("p1", "active"), _path("p2", "dead")]),
            _mp_lun("mp-2", "lun-2", [_path("p3", "active", "key-vim.host.BlockHba-vmhba0")], "VMW_PSP_FIXED"),
            _mp_lun("mp-9", "lun-missing", [_path("p9", "active")]),
        ]
    )
    luns = sp.read_luns([shared, local, cdrom], info)
    by_key = {lun.key: lun for lun in luns}
    assert set(by_key) == {"lun-1", "lun-2", "lun-3", "lun-missing"}
    first = by_key["lun-1"]
    assert first.canonical_name == "naa.600a"
    assert first.lun_type == "disk"
    assert first.local_disk is False
    assert first.operational == ("ok",)
    assert first.policy == "VMW_PSP_RR"
    assert first.paths == (
        sp.PathReading("p1", "active", "vmhba2"),
        sp.PathReading("p2", "dead", "vmhba2"),
    )
    assert by_key["lun-2"].local_disk is True
    assert by_key["lun-2"].operational == ("ok", "degraded")
    assert by_key["lun-2"].paths[0].adapter == "vmhba0"
    # ScsiDisk でない LUN は localDisk を持たない。マルチパスに無い LUN はパスが 0 本。
    assert by_key["lun-3"].local_disk is None
    assert by_key["lun-3"].lun_type == "cdrom"
    assert by_key["lun-3"].paths == ()
    # scsiLun に無いキーのマルチパスの項目は、LUN の項目を空にして残す（数えるため）。
    assert by_key["lun-missing"].canonical_name is None
    assert by_key["lun-missing"].lun_type is None
    assert sp.read_luns(None, None) == []


def test_lun_value_has_the_shape_of_the_plan():
    lun = sp.LunReading(
        key="lun-1",
        canonical_name="naa.600a",
        lun_type="disk",
        local_disk=False,
        operational=("ok",),
        policy="VMW_PSP_FIXED",
        paths=(sp.PathReading("vmhba1:C0:T0:L0", "active", "vmhba1"),),
    )
    assert sp.lun_value(lun, full_verified_at="2026-12-08T01:00:00Z") == {
        "lun_type": "disk",
        "operational": ["ok"],
        "policy": "VMW_PSP_FIXED",
        "paths": {"vmhba1:C0:T0:L0": {"state": "active", "adapter": "vmhba1"}},
        "counts": {"standby": 0, "active": 1, "disabled": 0, "dead": 0, "unknown": 0, "other": 0},
        "full_verified_at": "2026-12-08T01:00:00Z",
    }


def _size(value):
    return len(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def test_fit_lun_value_summarizes_in_two_steps_without_truncating():
    # 名前 99 文字のパス 32 本: 値は約 4.7 KB、要約 1 は約 3.5 KB になる。
    paths = tuple(sp.PathReading(f"path-{i:03d}-" + "x" * 90, "active", "vmhba1") for i in range(32))
    lun = sp.LunReading("k", "naa.1", "disk", False, ("ok",), "VMW_PSP_RR", paths)
    value = sp.lun_value(lun, full_verified_at="2026-12-08T01:00:00Z")
    assert 4_000 < _size(value)

    fitted, level = sp.fit_lun_value(value, limit=100_000)
    assert (fitted, level) == (value, 0)

    fitted, level = sp.fit_lun_value(value, limit=4_000)
    assert level == 1
    assert "paths" not in fitted and fitted["paths_omitted"] is True
    assert fitted["path_names"] == sorted(p.name for p in paths)
    assert fitted["counts"] == value["counts"]
    assert _size(fitted) <= 4_000

    fitted, level = sp.fit_lun_value(value, limit=1_000)
    assert level == 2
    assert "paths" not in fitted and "path_names" not in fitted
    assert fitted["path_names_omitted"] is True and fitted["counts"] == value["counts"]


def test_path_states_are_five_fixed_values_not_built_from_pyvmomi():
    # 計画書 2.5 の counts のキー。pyVmomi の版で列挙が増えても、保存の値の形を変えない。
    import ast
    import inspect

    assert sp.PATH_STATES == ("standby", "active", "disabled", "dead", "unknown")
    tree = ast.parse(inspect.getsource(sp))
    assigned = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "PATH_STATES"
    ]
    assert len(assigned) == 1
    literal = assigned[0]
    assert isinstance(literal, ast.Tuple)
    assert all(isinstance(item, ast.Constant) for item in literal.elts)


def test_device_element_qualifies_everything_but_non_local_naa_and_eui():
    # 計画書 2.2 の 1 つの規則（Issue #573 の計画書 3.2 とそろえる）。ホスト側（localDisk）と
    # データストア側（VmfsVolume.local）の両方に同じ関数を当てる。
    assert sp.device_element("naa.600A", host_moid="host-1", local=False) == "naa.600a"
    assert sp.device_element("EUI.0025", host_moid="host-1", local=None) == "eui.0025"
    # naa.・eui. でも、ローカルと分かればホストで修飾する。
    assert sp.device_element("naa.600a", host_moid="host-1", local=True) == "host-1/naa.600a"
    # naa.・eui. 以外は、local が偽でも None でもホストで修飾する。
    for name in ("t10.ATA_X", "mpx.vmhba32:C0:T0:L0", "vml.0200", "other-id"):
        for local in (False, None, True):
            assert sp.device_element(name, host_moid="host-7", local=local) == f"host-7/{name.lower()}"


def test_device_element_gives_the_same_element_from_the_host_and_the_datastore():
    host_side = sp.LunReading("k", "t10.Local", "disk", False, ("ok",), "FIXED", ())
    assert sp.device_element(
        host_side.canonical_name, host_moid="host-1", local=host_side.local_disk
    ) == sp.device_element("t10.Local", host_moid="host-1", local=False)


def _nas(nas_type, remote_host, names=None):
    return vim.host.NasVolume(
        type=nas_type, name="secret", capacity=1, remoteHost=remote_host, remotePath="/secret",
        remoteHostNames=names,
    )


def test_nfs_server_key_lowercases_and_sorts_nfs41_addresses():
    # 同じ NFS サーバーを使うデータストアをまとめる鍵（計画書 2.9）。
    assert sp.nfs_server_key(_nas("NFS", "Filer01.Example")) == "filer01.example"
    assert sp.nfs_server_key(_nas("NFS", "filer01.example")) == "filer01.example"
    assert sp.nfs_server_key(_nas("NFS41", "B.example", ["B.example", "a.Example"])) == (
        "a.example,b.example"
    )
    # NFS 4.1 でも remoteHostNames が無ければ remoteHost を使う。
    assert sp.nfs_server_key(_nas("NFS41", "Filer02", None)) == "filer02"
    assert sp.nfs_server_key(_nas("NFS", "")) is None
    assert sp.nfs_server_key(None) is None
