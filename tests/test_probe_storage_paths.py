"""ストレージのパスと LUN の確かめの道具（Issue #562 の PR B）を試験する。

種データの名前・moid・NFS のホスト名とパス・パスの名前・IQN には ``secret`` を、デバイス ID には
``showid`` を入れる。既定ではどちらも出力に出ないこと、``--show-ids`` ではデバイス ID だけが出る
ことを確かめる。
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl

from scripts import _probe_vcenter
from scripts import probe_storage_paths as probe
from vcenter_event_assistant.collectors.storage_paths import (
    DATASTORE_PATHS,
    HOST_FULL_PATHS,
    HOST_LIGHT_PATHS,
)
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings_binding import require_settings

_conftest = importlib.util.spec_from_file_location(
    "collectors_conftest", Path(__file__).parent / "collectors" / "conftest.py"
)
_helpers = importlib.util.module_from_spec(_conftest)
_conftest.loader.exec_module(_helpers)
serialize_retrieve_call = _helpers._serialize_retrieve_call

SHARED = "naa.600showid0001"
LOCAL = "t10.showidlocal"
CDROM = "mpx.vmhba32:C0:T0:L0"
ORPHAN_EXTENT = "naa.600showid0009"
UID_PATH = "fc.secret20000000-fc.secret50060000-" + SHARED
# WWN（整数）と iSCSI の宛先。10 進でも 16 進でも出力に出ないこと。
NODE_WWN = 2305843009213693953
PORT_WWN = 5764607523034234881
ISCSI_ADDRESS = "192.0.2.10:3260"


def _path(name, state, adapter, transport=None):
    return vim.host.MultipathInfo.Path(
        key=f"key-secret-{name}", name=name, pathState=state, adapter=adapter, transport=transport
    )


def _mp_lun(key, scsi_key, paths, policy):
    return vim.host.MultipathInfo.LogicalUnit(
        key=f"secret-{key}",
        id=f"secret-id-{key}",
        lun=scsi_key,
        path=list(paths),
        policy=vim.host.MultipathInfo.LogicalUnitPolicy(policy=policy),
    )


def _host1_props(dead_path_state="dead"):
    scsi = [
        vim.host.ScsiDisk(
            key="lun-1",
            canonicalName=SHARED,
            displayName="secret-display",
            lunType="disk",
            localDisk=False,
            operationalState=["ok"],
        ),
        vim.host.ScsiDisk(
            key="lun-2",
            canonicalName=LOCAL,
            displayName="secret-local-display",
            lunType="disk",
            localDisk=True,
            operationalState=["ok"],
        ),
        vim.host.ScsiLun(
            key="lun-3", canonicalName=CDROM, lunType="cdrom", operationalState=["secret-op"]
        ),
    ]
    iscsi = vim.host.InternetScsiTargetTransport(
        iScsiName="iqn.secret-target", iScsiAlias="secret", address=[ISCSI_ADDRESS]
    )
    fc = vim.host.FibreChannelTargetTransport(nodeWorldWideName=NODE_WWN, portWorldWideName=PORT_WWN)
    info = vim.host.MultipathInfo(
        lun=[
            _mp_lun(
                "mp-1",
                "lun-1",
                [
                    _path("vmhba65:C0:T0:L1", "active", "key-vim.host.InternetScsiHba-vmhba65", iscsi),
                    _path(UID_PATH, dead_path_state, "key-vim.host.FibreChannelHba-vmhba2", fc),
                ],
                "VMW_PSP_RR",
            ),
            _mp_lun(
                "mp-2",
                "lun-2",
                [_path("vmhba0:C0:T0:L0", "active", "key-vim.host.BlockHba-vmhba0")],
                "VMW_PSP_FIXED",
            ),
            _mp_lun(
                "mp-3",
                "lun-3",
                [_path("vmhba32:C0:T0:L0", "secret-weird", "secret-adapter-key")],
                "SECRET_PSP",
            ),
        ]
    )
    light = vim.host.MultipathStateInfo(
        path=[
            vim.host.MultipathStateInfo.Path(name=p.name, pathState=p.pathState)
            for lun in info.lun
            for p in lun.path
        ]
    )
    hbas = [
        vim.host.InternetScsiHba(
            key="key-vim.host.InternetScsiHba-vmhba65", device="vmhba65", iScsiName="iqn.secret-initiator"
        ),
        vim.host.FibreChannelHba(
            key="key-vim.host.FibreChannelHba-vmhba2",
            device="vmhba2",
            nodeWorldWideName=NODE_WWN,
            portWorldWideName=PORT_WWN,
        ),
        vim.host.BlockHba(key="key-vim.host.BlockHba-vmhba0", device="vmhba0"),
    ]
    return {
        "config.multipathState": light,
        "config.storageDevice.scsiLun": scsi,
        "config.storageDevice.multipathInfo": info,
        "config.storageDevice.hostBusAdapter": hbas,
    }


def _mount(host, **info):
    return vim.Datastore.HostMount(
        key=vim.HostSystem(host),
        mountInfo=vim.host.MountInfo(path="/vmfs/volumes/secret-mount", accessMode="readWrite", **info),
    )


def _vmfs_info(name, extents, *, local, present=True):
    volume = (
        vim.host.VmfsVolume(
            name=f"{name}-volume",
            type="VMFS",
            uuid="secret-uuid",
            local=local,
            extent=[vim.host.ScsiDisk.Partition(diskName=d, partition=1) for d in extents],
        )
        if present
        else None
    )
    return vim.host.VmfsDatastoreInfo(name=name, url="ds:///vmfs/volumes/secret-url/", vmfs=volume)


def _datastores():
    nas = vim.host.NasVolume(
        type="NFS41",
        name="secret-nfs-volume",
        remoteHost="secret-nfs.example",
        remotePath="/secret/export",
        remoteHostNames=["secret-nfs-a", "secret-nfs-b"],
        securityType="SEC_KRB5",
        userName="secret-krb-user",
        protocolEndpoint=False,
    )
    return {
        "secret-ds-1": {
            "name": "secret-ds-vmfs",
            "summary.type": "VMFS",
            "summary.accessible": True,
            "info": _vmfs_info("secret-ds-vmfs", [SHARED, ORPHAN_EXTENT], local=False),
            "host": [
                _mount("secret-host-1", mounted=True, accessible=True),
                _mount("secret-host-3", mounted=True, accessible=True),
            ],
        },
        "secret-ds-2": {
            "name": "secret-ds-local",
            "summary.type": "VMFS",
            "summary.accessible": True,
            "info": _vmfs_info("secret-ds-local", [LOCAL], local=True),
            "host": [_mount("secret-host-1", mounted=True, accessible=True)],
        },
        "secret-ds-3": {
            "name": "secret-ds-nfs",
            "summary.type": "NFS41",
            "summary.accessible": True,
            "info": vim.host.NasDatastoreInfo(name="secret-ds-nfs", url="ds:///secret/", nas=nas),
            "host": [
                _mount(
                    "secret-host-1",
                    mounted=True,
                    accessible=True,
                    vmknicName="secret-vmk1",
                    vmknicActive=True,
                    numTcpConnections=4,
                ),
                _mount(
                    "secret-host-3",
                    mounted=True,
                    accessible=False,
                    inaccessibleReason="AllPathsDown_Start",
                ),
            ],
        },
        "secret-ds-4": {
            "name": "secret-ds-gone",
            "summary.type": "VMFS",
            "summary.accessible": False,
            "info": _vmfs_info("secret-ds-gone", [], local=None, present=False),
            "host": [
                _mount(
                    "secret-host-1",
                    mounted=True,
                    accessible=False,
                    inaccessibleReason="PermanentDeviceLoss",
                )
            ],
        },
        "secret-ds-5": {
            "name": "secret-ds-other",
            "summary.type": "secret-fs",
            "summary.accessible": True,
            "info": vim.Datastore.Info(name="secret-ds-other", url="ds:///secret-other/"),
            "host": [],
        },
    }


class FakeVCenter:
    """``RetrievePropertiesEx`` を、要求の objectSet と pathSet で振り分ける偽物。"""

    def __init__(self):
        self.hosts = {
            "secret-host-1": {"runtime.connectionState": "connected", **_host1_props()},
            "secret-host-2": {"runtime.connectionState": "disconnected"},
            "secret-host-3": {"runtime.connectionState": "connected", "config.multipathState": None},
        }
        self.datastores = _datastores()
        self.rejected: set[str] = set()
        # このパスを含む要求は、この例外で拒まれる（InvalidProperty 以外の拒み方）。
        self.rejected_with: dict[str, Exception] = {}
        # この対象のこのパスは、propSet ではなく missingSet に入る。
        self.missing: set[tuple[str, str]] = set()
        # このホストのこのパスを読むと、この例外になる。
        self.failures: dict[tuple[str, str], Exception] = {
            ("secret-host-3", "config.storageDevice.scsiLun"): vim.fault.NoPermission(
                privilegeId="secret-privilege"
            )
        }
        self.collector = Mock()
        self.collector.RetrievePropertiesEx.side_effect = self.retrieve
        self.content = SimpleNamespace(
            rootFolder=vim.Folder("group-d1"),
            propertyCollector=self.collector,
            viewManager=Mock(),
        )
        self.content.viewManager.CreateContainerView.return_value = vim.view.ContainerView("view-1")

    def retrieve(self, specSet, options):
        assert len(specSet) == 1
        spec = specSet[0]
        for prop in spec.propSet:
            assert isinstance(prop.pathSet, list)
        kinds = {prop.type._wsdlName: list(prop.pathSet) for prop in spec.propSet}
        assert len(kinds) == 1
        kind, paths = next(iter(kinds.items()))
        for path in paths:
            if path in self.rejected:
                raise vmodl.query.InvalidProperty(name=path)
            if path in self.rejected_with:
                raise self.rejected_with[path]
        source = self.hosts if kind == "HostSystem" else self.datastores
        targets = [o.obj for o in spec.objectSet]
        if isinstance(targets[0], vim.view.ContainerView):
            moids = list(source)
        else:
            moids = [ref._moId for ref in targets]
        objects = []
        for moid in moids:
            for path in paths:
                if (moid, path) in self.failures:
                    raise self.failures[moid, path]
            values = source[moid]
            ref = vim.HostSystem(moid) if kind == "HostSystem" else vim.Datastore(moid)
            objects.append(
                SimpleNamespace(
                    obj=ref,
                    propSet=[
                        SimpleNamespace(name=path, val=values[path])
                        for path in paths
                        if path in values and (moid, path) not in self.missing
                    ],
                    missingSet=[
                        SimpleNamespace(path=path, fault=vim.fault.NoPermission())
                        for path in paths
                        if (moid, path) in self.missing
                    ],
                )
            )
        return SimpleNamespace(token=None, objects=objects)


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)
    return FakeVCenter()


def _run(monkeypatch, fake, argv, on_sleep=None):
    center = VCenter(
        host="secret-vc.example",
        username="secret-user",
        password="secret-password",
        protocol="https",
        port=443,
        verify_ssl=True,
    )
    connection = Mock()
    connection.RetrieveContent.return_value = fake.content
    settings = require_settings()

    async def lookup(name, app_settings):
        assert name == "secret-vcenter-name" and app_settings is settings
        return center

    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", Mock(return_value=connection))
    monkeypatch.setattr(probe, "disconnect", Mock())
    monkeypatch.setattr(probe, "sleep", on_sleep or Mock())
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(probe, "get_settings", lambda: settings)
    bind = Mock()
    monkeypatch.setattr(probe, "bind_settings", bind)
    code = probe.main(["secret-vcenter-name", *argv])
    bind.assert_called_once_with(settings)
    return code


_WWN_FORMS = tuple(
    form for wwn in (NODE_WWN, PORT_WWN) for form in (str(wwn), f"{wwn:x}", f"{wwn:016x}")
)


def test_once_prints_counts_without_names_ids_or_moids(monkeypatch, fake, capsys):
    assert _run(monkeypatch, fake, ["--once"]) == 0
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "secret" not in text
    assert "showid" not in text
    for value in ("iqn.", "vmhba", "fc.", "ds:///", "/vmfs/", "192.0.2", *_WWN_FORMS):
        assert value not in text
    lines = captured.out.splitlines()
    expected = [
        "read1 hosts total=3 connected=2",
        "read1 hosts connection=connected count=2",
        "read1 hosts connection=disconnected count=1",
        "path HostSystem config.multipathState ok",
        "path HostSystem config.storageDevice.scsiLun ok",
        "path HostSystem config.storageDevice.multipathInfo ok",
        "path HostSystem config.storageDevice.hostBusAdapter ok",
        "path Datastore info ok propSet=5 missingSet=0 absent=0 none=0 empty_array=0",
        "path Datastore host ok propSet=5 missingSet=0 absent=0 none=0 empty_array=1",
        # 10: データストアの種類と、届かないときの info.vmfs。
        "read1 datastore type=NFS41 count=1",
        "read1 datastore type=VMFS count=3",
        "read1 datastore type=other count=1",
        "read1 datastore info=nas count=1",
        "read1 datastore info=other count=1",
        "read1 datastore info=vmfs count=3",
        "read1 datastore accessible=false count=1",
        "read1 datastore accessible=true count=4",
        "read1 vmfs accessible=false volume=absent count=1",
        "read1 vmfs accessible=true volume=present count=2",
        # 4: VmfsVolume.local と、local が真のデータストアのマウントしているホストの台数。
        "read1 vmfs local=false count=1",
        "read1 vmfs local=true count=1",
        "read1 vmfs local=true mounting_hosts=1 count=1",
        # 12〜13: NFS。
        "read1 nfs nas=present count=1",
        "read1 nfs type=NFS41 count=1",
        "read1 nfs remote_host_names=2 count=1",
        "read1 nfs security_type=SEC_KRB5 count=1",
        "read1 nfs protocol_endpoint=false count=1",
        "read1 nfs servers=1 datastores_per_server_max=1",
        "read1 mount datastore=nfs mounted=true accessible=false inaccessible_reason=AllPathsDown_Start count=1",
        "read1 mount datastore=nfs mounted=true accessible=true inaccessible_reason=none count=1",
        "read1 mount datastore=vmfs mounted=true accessible=false inaccessible_reason=PermanentDeviceLoss count=1",
        "read1 mount datastore=vmfs mounted=true accessible=true inaccessible_reason=none count=3",
        "read1 mount datastore=nfs vmknic_name=present vmknic_active=true count=1",
        "read1 mount datastore=nfs vmknic_name=absent vmknic_active=none count=1",
        "read1 mount datastore=nfs tcp_connections none=1 min=4 median=4 max=4",
        "read1 mount summary_accessible=false mounts=1 mounts_accessible_false=1",
        # 1〜2: 受け付けと欠けた値（host-3 の full は NoPermission で読めない）。
        "read1 host light config.multipathState propSet=2 missingSet=0 absent=0 none=1 empty_array=0",
        "read1 host full config.storageDevice.scsiLun propSet=1 missingSet=0 absent=0 none=0 empty_array=0",
        "read1 host read=full failed error=NoPermission count=1",
        # 3: 値の種類。列挙に無い値は other。
        "read1 lun type=cdrom local_disk=not_disk canonical_name=mpx. count=1",
        "read1 lun type=disk local_disk=false canonical_name=naa. count=1",
        "read1 lun type=disk local_disk=true canonical_name=t10. count=1",
        "read1 lun operational=ok count=2",
        "read1 lun operational=other count=1",
        "read1 lun policy=VMW_PSP_FIXED count=1",
        "read1 lun policy=VMW_PSP_RR count=1",
        "read1 lun policy=other count=1",
        "read1 lun satp=absent count=3",
        "read1 lun paths_per_lun min=1 median=1 max=2 total=4",
        # 計画書 2.2 の要素の規則（disk だけ）。naa. で localDisk が偽なら修飾なし、t10. は修飾する。
        "read1 lun element=host count=1",
        "read1 lun element=shared count=1",
        "read1 path full_state=active count=2",
        "read1 path full_state=dead count=1",
        "read1 path full_state=other count=1",
        "read1 path light_state=active count=2",
        "read1 path light_state=dead count=1",
        "read1 path light_state=other count=1",
        "read1 path state_field=absent is_working_path=none count=4",
        # 7: パスの名前の形。
        "read1 path name_shape=runtime count=3",
        "read1 path name_shape=uid:fc count=1",
        "read1 path adapter_key=parsed hba=matched count=3",
        "read1 path adapter_key=unparsed hba=unmatched count=1",
        "read1 path transport=absent count=2",
        "read1 path transport=vim.host.FibreChannelTargetTransport count=1",
        "read1 path transport=vim.host.InternetScsiTargetTransport count=1",
        "read1 hba type=vim.host.BlockHba count=1",
        "read1 hba type=vim.host.FibreChannelHba count=1",
        "read1 hba type=vim.host.InternetScsiHba count=1",
        # 6: light と full の一致。
        "read1 light_full hosts_same=1 hosts_different=0 light_only_paths=0 full_only_paths=0"
        " state_differs=0 light_none=1 light_not_read=0",
        # 4〜5: extent の diskName と canonicalName、localDisk と local。
        # ホスト側とデータストア側で、同じ規則から同じ要素が出るか。
        "read1 extent match=exact local_agreement=agree element=agree count=2",
        "read1 extent match=host_not_read local_agreement=- element=- count=2",
        "read1 extent match=none local_agreement=- element=- count=1",
        "read1 lun value_fit summary0=3 summary1=0 summary2=0 limit=16384",
    ]
    missing = [line for line in expected if line not in lines]
    assert not missing, missing
    # 大きさは JSON にした長さで、SOAP の通信量ではない。名前でそれと分かるようにする。
    assert any(
        line.startswith("read1 datastores seconds=") and " objects=5 json_bytes=" in line
        for line in lines
    )
    for read in ("light", "full"):
        assert any(line.startswith(f"read1 host {read} seconds min=") for line in lines)
        assert any(line.startswith(f"read1 host {read} json_bytes min=") for line in lines)
    assert any(line.startswith("read1 path name_length min=") for line in lines)
    assert any(line.startswith("read1 lun value_json_bytes min=") for line in lines)
    assert not any(" bytes=" in line or " bytes min=" in line for line in lines)
    assert "read2" not in captured.out and "changed" not in captured.out


def test_show_ids_prints_device_ids_only(monkeypatch, fake, capsys):
    assert _run(monkeypatch, fake, ["--once", "--show-ids"]) == 0
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err
    for value in ("iqn.", "fc.", "ds:///", "/vmfs/"):
        assert value not in captured.out
    lines = captured.out.splitlines()
    assert f"read1 device id={SHARED} lun_type=disk hosts=1" in lines
    assert f"read1 device id={LOCAL} lun_type=disk hosts=1" in lines
    assert f"read1 device id={CDROM} lun_type=cdrom hosts=1" in lines
    assert f"read1 device unmatched_extent id={ORPHAN_EXTENT}" in lines


def test_reads_compare_path_states_between_reads(monkeypatch, fake, capsys):
    def flip(seconds):
        fake.hosts["secret-host-1"].update(_host1_props(dead_path_state="active"))
        fake.datastores["secret-ds-4"]["summary.accessible"] = True

    argv = ["--reads", "2", "--interval-seconds", "1"]
    assert _run(monkeypatch, fake, argv, on_sleep=flip) == 0
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err
    assert "showid" not in captured.out
    lines = captured.out.splitlines()
    assert "read1->read2 compared hosts=2 paths=4 paths_only_before=0 paths_only_after=0" in lines
    assert "read1->read2 changed path.state count=1" in lines
    assert "read1->read2 transition path.state dead->active count=1" in lines
    assert "read1->read2 changed lun.operational count=0" in lines
    assert "read1->read2 changed datastore.accessible count=1" in lines
    assert "read1->read2 changed mount.accessible count=0" in lines


def test_rejected_property_is_reported_and_the_rest_continues(monkeypatch, fake, capsys):
    fake.rejected = {"config.multipathState", "summary.type"}
    assert _run(monkeypatch, fake, ["--once"]) == 0
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err
    lines = captured.out.splitlines()
    assert "path HostSystem config.multipathState vmodl.query.InvalidProperty" in lines
    assert "path Datastore summary.type vmodl.query.InvalidProperty" in lines
    assert "read1 host light not_read" in lines
    assert "read1 datastore type=not_read count=5" in lines
    assert "read1 lun type=disk local_disk=false canonical_name=naa. count=1" in lines
    assert "read1 path full_state=dead count=1" in lines
    assert (
        "read1 light_full hosts_same=0 hosts_different=0 light_only_paths=0 full_only_paths=0"
        " state_differs=0 light_none=0 light_not_read=1"
    ) in lines
    # 拒まれたパスは、その後の要求に入れない。
    for call in fake.collector.RetrievePropertiesEx.call_args_list[-4:]:
        for spec in call.kwargs["specSet"]:
            for prop in spec.propSet:
                assert "config.multipathState" not in prop.pathSet
                assert "summary.type" not in prop.pathSet


def test_every_request_serializes_with_list_path_sets(monkeypatch, fake, capsys):
    assert _run(monkeypatch, fake, ["--once"]) == 0
    capsys.readouterr()
    xml = serialize_retrieve_call(fake.collector)
    for path in (*HOST_LIGHT_PATHS, *HOST_FULL_PATHS, *DATASTORE_PATHS):
        assert f"<pathSet>{path}</pathSet>".encode() in xml
    # ホストは 1 台ずつ、moid を明示した要求で読む（全体の読み取りを vCenter の全ホストにしない）。
    for call in fake.collector.RetrievePropertiesEx.call_args_list:
        spec = call.kwargs["specSet"][0]
        paths = spec.propSet[0].pathSet
        if any(path.startswith("config.") for path in paths):
            assert len(spec.objectSet) == 1
            assert isinstance(spec.objectSet[0].obj, vim.HostSystem)


def test_other_errors_while_checking_paths_stop_the_probe(monkeypatch, fake, capsys):
    fake.failures[("secret-host-1", "config.multipathState")] = vim.fault.NoPermission(
        privilegeId="secret-privilege"
    )
    assert _run(monkeypatch, fake, ["--once"]) == 1
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err
    assert captured.err.strip().splitlines()[-1] == "vim.fault.NoPermission"


def test_probe_stops_when_nothing_is_readable(monkeypatch, fake, capsys):
    fake.rejected = set(HOST_LIGHT_PATHS + HOST_FULL_PATHS + DATASTORE_PATHS)
    assert _run(monkeypatch, fake, ["--once"]) == 1
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err
    assert "読めなかった" in captured.err


def test_arguments_follow_the_other_probes(capsys):
    with pytest.raises(SystemExit):
        probe.main(["x", "--interval-seconds", "-1"])
    with pytest.raises(SystemExit):
        probe.main(["x", "--reads", "1"])
    err = capsys.readouterr().err
    assert "--interval-seconds" in err and "--reads" in err


def test_missing_vcenter_and_connection_errors(monkeypatch, fake, capsys):
    settings = require_settings()

    async def none(name, app_settings):
        return None

    monkeypatch.setattr(probe, "get_settings", lambda: settings)
    monkeypatch.setattr(probe, "_find_vcenter", none)
    assert probe.main(["secret-vcenter-name"]) == 1
    assert "見つかりません" in capsys.readouterr().err

    async def found(name, app_settings):
        return VCenter(host="secret-vc.example", username="u", password="p", protocol="https", port=443)

    monkeypatch.setattr(probe, "_find_vcenter", found)
    monkeypatch.setattr(
        _probe_vcenter, "connect_vcenter", Mock(side_effect=OSError("secret-vc.example refused"))
    )
    assert probe.main(["secret-vcenter-name"]) == 1
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err
    assert captured.err.strip() == "OSError"


def test_show_ids_counts_values_without_a_device_prefix_as_other(monkeypatch, fake, capsys):
    # 陽性の対照: DEVICE_ID_PATTERN だけではホスト名や IP アドレスの形も通る。接頭辞も見る。
    scsi = fake.hosts["secret-host-1"]["config.storageDevice.scsiLun"]
    scsi.extend(
        [
            vim.host.ScsiDisk(key="lun-8", canonicalName="esx01.example.local", lunType="disk"),
            vim.host.ScsiDisk(key="lun-9", canonicalName="192.168.0.1", lunType="disk"),
        ]
    )
    assert _run(monkeypatch, fake, ["--once", "--show-ids"]) == 0
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "example.local" not in text and "192.168" not in text
    lines = captured.out.splitlines()
    assert "read1 device id=other count=2" in lines
    assert f"read1 device id={SHARED} lun_type=disk hosts=1" in lines


def test_empty_disk_name_is_absent_not_a_prefix_match(monkeypatch, fake, capsys):
    fake.datastores["secret-ds-2"]["info"] = _vmfs_info("secret-ds-local", [""], local=True)
    assert _run(monkeypatch, fake, ["--once"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "read1 extent match=absent local_agreement=- element=- count=1" in lines
    assert not any(line.startswith("read1 extent match=prefix") for line in lines)


def test_missing_set_is_counted_separately(monkeypatch, fake, capsys):
    fake.missing = {("secret-ds-5", "host"), ("secret-host-3", "config.multipathState")}
    assert _run(monkeypatch, fake, ["--once"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "path Datastore host ok propSet=4 missingSet=1 absent=0 none=0 empty_array=0" in lines
    assert (
        "read1 host light config.multipathState propSet=1 missingSet=1 absent=0 none=0 empty_array=0"
    ) in lines


def test_nfs_datastores_on_the_same_server_are_grouped_case_insensitively(monkeypatch, fake, capsys):
    nas = vim.host.NasVolume(
        type="NFS41",
        name="secret-nfs-volume-2",
        remoteHost="SECRET-NFS.example",
        remotePath="/secret/export2",
        remoteHostNames=["Secret-NFS-B", "secret-nfs-a"],
    )
    fake.datastores["secret-ds-6"] = {
        "name": "secret-ds-nfs-2",
        "summary.type": "NFS41",
        "summary.accessible": True,
        "info": vim.host.NasDatastoreInfo(name="secret-ds-nfs-2", url="ds:///secret2/", nas=nas),
        "host": [],
    }
    assert _run(monkeypatch, fake, ["--once"]) == 0
    captured = capsys.readouterr()
    assert "secret" not in (captured.out + captured.err).lower()
    assert "read1 nfs servers=1 datastores_per_server_max=2" in captured.out.splitlines()


def test_invalid_type_is_also_a_rejected_path(monkeypatch, fake, capsys):
    fake.rejected_with = {"info": vmodl.fault.InvalidType(argument="secret")}
    assert _run(monkeypatch, fake, ["--once"]) == 0
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err
    lines = captured.out.splitlines()
    assert "path Datastore info vmodl.fault.InvalidType" in lines
    assert "read1 datastore info=not_read count=5" in lines
    assert "read1 lun type=disk local_disk=false canonical_name=naa. count=1" in lines
