"""VM とホストの状態の確かめの道具（Issue #564 の PR B）を試験する。"""

import importlib.util
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from pyVmomi import vim, vmodl

from scripts import _probe_vcenter
from scripts import probe_entity_state as probe
from vcenter_event_assistant.collectors.entity_state import (
    ENTITY_STATE_PATHS,
    HOST_STATE_PATHS,
    VM_STATE_PATHS,
)
from vcenter_event_assistant.collectors.inventory_config import PropertyRow, read_overview
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings_binding import require_settings

_conftest = importlib.util.spec_from_file_location(
    "collectors_conftest", Path(__file__).parent / "collectors" / "conftest.py"
)
_helpers = importlib.util.module_from_spec(_conftest)
_conftest.loader.exec_module(_helpers)
serialize_retrieve_call = _helpers._serialize_retrieve_call

BOOT = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)


def _tree(name: str, created: datetime, children=()):
    return vim.vm.SnapshotTree(
        snapshot=vim.vm.Snapshot(f"secret-snapshot-{name}"),
        vm=vim.VirtualMachine("secret-vm-ref"),
        name=f"secret-{name}",
        description="secret-description",
        createTime=created,
        state="poweredOff",
        quiesced=False,
        childSnapshotList=list(children),
    )


def _vm(moid, *, missing=(), **props):
    base = {
        "name": f"secret-name-{moid}",
        "summary.config.template": False,
        "runtime.connectionState": "connected",
        "runtime.powerState": "poweredOn",
        "guest.toolsRunningStatus": "guestToolsRunning",
        "guest.toolsVersionStatus2": "guestToolsCurrent",
        "guestHeartbeatStatus": "green",
        "guest.guestState": "running",
    }
    base.update(props)
    values = {k: v for k, v in base.items() if v is not _ABSENT}
    return PropertyRow(vim.VirtualMachine(f"secret-{moid}"), values, set(missing))


def _host(moid, **props):
    base = {
        "name": f"secret-host-{moid}",
        "runtime.connectionState": "connected",
        "runtime.bootTime": BOOT,
        "runtime.inMaintenanceMode": False,
    }
    base.update(props)
    values = {k: v for k, v in base.items() if v is not _ABSENT}
    return PropertyRow(vim.HostSystem(f"secret-{moid}"), values, set())


_ABSENT = object()


def test_shared_paths_match_the_plan_and_the_probe_reads_them():
    assert VM_STATE_PATHS == (
        "name",
        "summary.config.template",
        "runtime.connectionState",
        "runtime.powerState",
        "guest.toolsRunningStatus",
        "guest.toolsVersionStatus2",
        "guestHeartbeatStatus",
        "snapshot",
    )
    assert HOST_STATE_PATHS == (
        "name",
        "runtime.connectionState",
        "runtime.bootTime",
        "runtime.inMaintenanceMode",
        "overallStatus",
    )
    assert ENTITY_STATE_PATHS == {
        vim.VirtualMachine: VM_STATE_PATHS,
        vim.HostSystem: HOST_STATE_PATHS,
        vim.Datastore: ("name", "overallStatus"),
    }
    # 道具は共有の一覧を全部読み、道具だけのパスは別に足す。
    for kind, paths in probe.probe_paths().items():
        assert paths[: len(ENTITY_STATE_PATHS[kind])] == ENTITY_STATE_PATHS[kind]
    assert probe.probe_paths()[vim.VirtualMachine][-1] == "guest.guestState"


def _content():
    collector = Mock()
    collector.RetrievePropertiesEx.return_value = SimpleNamespace(token=None, objects=[])
    view = vim.view.ContainerView("view-1")
    content = SimpleNamespace(
        rootFolder=vim.Folder("group-d1"),
        propertyCollector=collector,
        viewManager=Mock(),
    )
    content.viewManager.CreateContainerView.return_value = view
    return content


def test_the_read_request_serializes_with_every_path(monkeypatch):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)
    content = _content()
    read_overview(content, probe.probe_paths(), deadline=float("inf"))
    xml = serialize_retrieve_call(content.propertyCollector)
    for paths in probe.probe_paths().values():
        for path in paths:
            assert f"<pathSet>{path}</pathSet>".encode() in xml


def test_classify_distinguishes_propset_missingset_absent_none_and_empty():
    ref = vim.VirtualMachine("secret-x")
    row = PropertyRow(
        ref,
        {"a": "v", "b": None, "c": [], "d": "shadowed"},
        {"d", "e"},
    )
    assert probe.classify(row, "a") == "value"
    assert probe.classify(row, "b") == "none"
    assert probe.classify(row, "c") == "empty"
    assert probe.classify(row, "d") == "missing"
    assert probe.classify(row, "e") == "missing"
    assert probe.classify(row, "f") == "absent"
    assert probe.path_stats([row], "a") == (
        "propSet=1 missingSet=0 absent=0 none=0 empty_array=0"
    )
    assert probe.path_stats([row, row], "b") == (
        "propSet=2 missingSet=0 absent=0 none=2 empty_array=0"
    )
    assert probe.path_stats([row], "c") == (
        "propSet=1 missingSet=0 absent=0 none=0 empty_array=1"
    )
    assert probe.path_stats([row], "e") == (
        "propSet=0 missingSet=1 absent=0 none=0 empty_array=0"
    )
    assert probe.path_stats([row], "f") == (
        "propSet=0 missingSet=0 absent=1 none=0 empty_array=0"
    )


def test_count_snapshots_walks_the_tree_and_stops_at_the_depth_limit():
    old = BOOT - timedelta(days=30)
    info = vim.vm.SnapshotInfo(
        rootSnapshotList=[
            _tree("a", old, [_tree("b", BOOT, [_tree("c", BOOT)])]),
            _tree("d", BOOT),
        ]
    )
    assert probe.count_snapshots(info) == (4, False)
    # pyVmomi の SnapshotInfo は空の rootSnapshotList を作れないので、形だけ同じ値で確かめる。
    assert probe.count_snapshots(SimpleNamespace(rootSnapshotList=[])) == (0, False)
    assert probe.count_snapshots(SimpleNamespace(rootSnapshotList=None)) == (0, False)

    deep = _tree("leaf", BOOT)
    for _ in range(probe.MAX_SNAPSHOT_DEPTH + 5):
        deep = _tree("node", BOOT, [deep])
    count, truncated = probe.count_snapshots(
        vim.vm.SnapshotInfo(rootSnapshotList=[deep])
    )
    assert truncated and count == probe.MAX_SNAPSHOT_DEPTH


def test_summary_reports_returns_by_state_and_hides_names_and_moids(capsys):
    snapshots = vim.vm.SnapshotInfo(
        rootSnapshotList=[_tree("a", BOOT, [_tree("b", BOOT)])]
    )
    rows = [
        _vm("on", snapshot=snapshots),
        # 電源が切れた VM。ハートビートは gray、Tools は動いていない。
        _vm(
            "off",
            **{
                "runtime.powerState": "poweredOff",
                "guestHeartbeatStatus": "gray",
                "guest.toolsRunningStatus": "guestToolsNotRunning",
                "snapshot": _ABSENT,
            },
        ),
        # 親の guest が未設定: 入れ子のパスも返らない。
        _vm(
            "noguest",
            **{
                "runtime.powerState": "poweredOff",
                "guest.toolsRunningStatus": _ABSENT,
                "guest.toolsVersionStatus2": _ABSENT,
                "guest.guestState": _ABSENT,
                "guestHeartbeatStatus": None,
                "snapshot": None,
            },
        ),
        # 権限などで読めなかった。
        _vm(
            "denied",
            missing={"guestHeartbeatStatus", "snapshot"},
            **{
                "runtime.connectionState": "disconnected",
                "guestHeartbeatStatus": _ABSENT,
                "snapshot": _ABSENT,
            },
        ),
        # 見知らぬ値は other にまとめる（そのまま出さない）。
        _vm(
            "odd",
            **{
                "runtime.powerState": "suspended",
                "guestHeartbeatStatus": "secret-odd-status",
                "guest.toolsVersionStatus2": "secret-odd-version",
                "snapshot": SimpleNamespace(rootSnapshotList=[]),
            },
        ),
        _vm("template", **{"summary.config.template": True}),
        _host("h1"),
        _host(
            "h2",
            **{
                "runtime.connectionState": "notResponding",
                "runtime.bootTime": None,
                "runtime.inMaintenanceMode": True,
            },
        ),
    ]
    sample = probe.summarize(rows, probe.probe_paths())
    probe.report("read1", rows, sample)
    out = capsys.readouterr().out
    assert "secret" not in out
    lines = set(out.splitlines())

    assert "read1 VirtualMachine templates=1" in lines
    assert (
        "read1 VirtualMachine snapshot propSet=3 missingSet=1 absent=1 none=1 empty_array=0"
        in lines
    )
    assert (
        "read1 VirtualMachine guestHeartbeatStatus propSet=4 missingSet=1 absent=0 none=1 empty_array=0"
        in lines
    )
    assert (
        "read1 HostSystem runtime.bootTime propSet=2 missingSet=0 absent=0 none=1 empty_array=0"
        in lines
    )
    assert "read1 vm connection=connected power=poweredOn heartbeat=green count=1" in lines
    assert "read1 vm connection=connected power=poweredOff heartbeat=gray count=1" in lines
    assert "read1 vm connection=connected power=poweredOff heartbeat=none count=1" in lines
    assert "read1 vm connection=disconnected power=poweredOn heartbeat=missing count=1" in lines
    assert "read1 vm connection=connected power=suspended heartbeat=other count=1" in lines
    assert (
        "read1 vm connection=connected power=poweredOff tools_running=guestToolsNotRunning count=1"
        in lines
    )
    assert "read1 tools_version=guestToolsCurrent count=3" in lines
    assert (
        "read1 vm connection=connected power=poweredOff guest_state=absent count=1"
        in lines
    )
    assert "read1 vm connection=connected power=poweredOn guest_state=running count=1" in lines
    assert "read1 tools_version=absent count=1" in lines
    assert "read1 tools_version=other count=1" in lines
    assert (
        "read1 nested guest.guestState=absent guest.toolsRunningStatus=absent count=1"
        in lines
    )
    assert (
        "read1 nested guest.guestState=value guest.toolsRunningStatus=value count=4"
        in lines
    )
    assert "read1 snapshot connection=connected returned=value count=1" in lines
    assert "read1 snapshot connection=connected returned=zero_nodes count=1" in lines
    assert "read1 snapshot connection=connected returned=absent count=1" in lines
    assert "read1 snapshot connection=connected returned=none count=1" in lines
    assert "read1 snapshot connection=disconnected returned=missing count=1" in lines
    assert "read1 snapshot vms_with=1 snapshots_total=2 max_per_vm=2 depth_truncated=0" in lines
    assert (
        "read1 host connection=connected maintenance=false boot_time=value count=1" in lines
    )
    assert (
        "read1 host connection=notResponding maintenance=true boot_time=none count=1"
        in lines
    )


def _summarize(rows):
    return probe.summarize(rows, probe.probe_paths())


def test_compare_counts_changes_split_by_power_change(capsys):
    before = [
        _vm("flicker"),
        _vm("stopped"),
        _vm("snap"),
        _vm("gone"),
        _host("h1"),
        _host("h2"),
        _host("h3"),
        _host("h4"),
        _host("h-gone"),
    ]
    after = [
        _vm("flicker", guestHeartbeatStatus="gray"),
        _vm(
            "stopped",
            **{
                "runtime.powerState": "poweredOff",
                "guestHeartbeatStatus": "gray",
                "guest.toolsRunningStatus": "guestToolsNotRunning",
            },
        ),
        _vm(
            "snap",
            snapshot=vim.vm.SnapshotInfo(rootSnapshotList=[_tree("a", BOOT)]),
        ),
        _vm("new"),
        _host("h1", **{"runtime.bootTime": BOOT + timedelta(seconds=2)}),
        _host("h2", **{"runtime.bootTime": BOOT + timedelta(hours=1)}),
        _host("h3", **{"runtime.inMaintenanceMode": True}),
        # 値が None になった: 値どうしの変化ではなく、返り方の変化として数える。
        _host("h4", **{"runtime.bootTime": None}),
        _host("h-new"),
    ]
    probe.compare_all([_summarize(before), _summarize(after)])
    out = capsys.readouterr().out
    assert "secret" not in out
    lines = set(out.splitlines())
    assert (
        "read1->read2 compared vms=3 hosts=4 vms_only_before=1 vms_only_after=1"
        " hosts_only_before=1 hosts_only_after=1"
    ) in lines
    assert "read1->read2 changed vm.power count=1" in lines
    assert "read1->read2 changed vm.heartbeat power_changed=no count=1" in lines
    assert "read1->read2 changed vm.heartbeat power_changed=yes count=1" in lines
    assert "read1->read2 changed vm.tools.running power_changed=yes count=1" in lines
    assert "read1->read2 changed vm.tools.running power_changed=no count=0" in lines
    assert "read1->read2 changed vm.tools.version power_changed=no count=0" in lines
    assert "read1->read2 changed vm.snapshots count=1" in lines
    assert (
        "read1->read2 transition vm.heartbeat power_changed=no green->gray count=1"
        in lines
    )
    assert (
        "read1->read2 transition vm.heartbeat power_changed=yes green->gray count=1"
        in lines
    )
    assert "read1->read2 changed host.boot.value count=2" in lines
    assert "read1->read2 changed host.boot.returned count=1" in lines
    assert "read1->read2 host.boot diff_seconds max=3600 values=2,3600" in lines
    assert "read1->read2 changed host.maintenance count=1" in lines
    assert "read1->read2 changed host.connection count=0" in lines
    # 2 回だけでは戻りを数えられない。
    assert "reverted windows=0" in lines


def test_reads_count_reverts_and_collect_every_adjacent_boot_diff(capsys):
    def reads(heartbeat, power, version, boots):
        return _summarize(
            [
                _vm("flicker", guestHeartbeatStatus=heartbeat[0]),
                _vm(
                    "cycled",
                    **{
                        "runtime.powerState": power,
                        "guestHeartbeatStatus": heartbeat[1],
                    },
                ),
                _vm("upgrade", **{"guest.toolsVersionStatus2": version}),
                _vm("stays", guestHeartbeatStatus=heartbeat[2]),
                _host("h1", **{"runtime.bootTime": boots[0]}),
                _host("h2", **{"runtime.bootTime": boots[1]}),
            ]
        )

    samples = [
        reads(
            ("green", "green", "green"),
            "poweredOn",
            "guestToolsCurrent",
            (BOOT, BOOT),
        ),
        reads(
            ("gray", "gray", "red"),
            "poweredOff",
            "guestToolsNeedUpgrade",
            (BOOT + timedelta(seconds=2), None),
        ),
        reads(
            ("green", "green", "red"),
            "poweredOn",
            "guestToolsCurrent",
            (BOOT + timedelta(seconds=5), BOOT),
        ),
    ]
    probe.compare_all(samples)
    out = capsys.readouterr().out
    assert "secret" not in out
    lines = set(out.splitlines())
    assert "read2->read3 changed vm.heartbeat power_changed=no count=1" in lines
    assert "reverted windows=1" in lines
    assert "reverted vm.heartbeat power_changed=no count=1" in lines
    assert "reverted vm.heartbeat power_changed=yes count=1" in lines
    assert "reverted vm.tools.version power_changed=no count=1" in lines
    assert "reverted vm.tools.running power_changed=no count=0" in lines
    assert "adjacent host.boot diff_seconds max=3 values=2,3" in lines
    assert "read1->read2 changed host.boot.returned count=1" in lines
    assert "first_last read1->read3 changed host.boot.value count=1" in lines
    assert "first_last read1->read3 changed host.boot.returned count=0" in lines
    assert "first_last read1->read3 host.boot diff_seconds max=5 values=5" in lines


def test_rejected_paths_are_reported_as_not_read(capsys):
    paths = {
        vim.VirtualMachine: tuple(
            p
            for p in probe.probe_paths()[vim.VirtualMachine]
            if p not in {"guestHeartbeatStatus", "snapshot"}
        ),
        vim.HostSystem: tuple(
            p for p in probe.probe_paths()[vim.HostSystem] if p != "runtime.bootTime"
        ),
    }
    rows = [
        _vm("a", **{"guestHeartbeatStatus": _ABSENT, "snapshot": _ABSENT}),
        _host("h", **{"runtime.bootTime": _ABSENT}),
    ]
    sample = probe.summarize(rows, paths)
    probe.report("read1", rows, sample)
    lines = set(capsys.readouterr().out.splitlines())
    assert "read1 VirtualMachine guestHeartbeatStatus not_read" in lines
    assert "read1 VirtualMachine snapshot not_read" in lines
    assert "read1 HostSystem runtime.bootTime not_read" in lines
    assert (
        "read1 vm connection=connected power=poweredOn heartbeat=not_read count=1"
        in lines
    )
    assert "read1 snapshot connection=connected returned=not_read count=1" in lines
    assert (
        "read1 host connection=connected maintenance=false boot_time=not_read count=1"
        in lines
    )
    assert not any(
        "heartbeat=absent" in line or "returned=absent" in line for line in lines
    )
    assert not any("boot_time=absent" in line for line in lines)


def test_known_values_come_from_the_pyvmomi_enums():
    assert "guestToolsBlacklisted" in probe._KNOWN["guest.toolsVersionStatus2"]
    assert probe._KNOWN["runtime.powerState"] == {
        "poweredOn",
        "poweredOff",
        "suspended",
    }
    assert probe._KNOWN["guestHeartbeatStatus"] == {"gray", "green", "yellow", "red"}


def test_probe_main_reads_twice_and_prints_no_object_details(monkeypatch, capsys):
    center = VCenter(
        host="secret-host.example",
        username="secret-user",
        password="secret-password",
        protocol="https",
        port=443,
        verify_ssl=True,
    )
    content, connection = object(), Mock()
    connection.RetrieveContent.return_value = content
    connect = Mock(return_value=connection)
    disconnect = Mock()
    pause = Mock()
    settings = require_settings()
    find = Mock(return_value=center)

    async def lookup(name, app_settings):
        return find(name, app_settings)

    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", connect)
    monkeypatch.setattr(probe, "disconnect", disconnect)
    monkeypatch.setattr(probe, "sleep", pause)
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(probe, "get_settings", lambda: settings)
    checked: list[str] = []
    full_reads: list[dict] = []

    def overview(target, paths, **kwargs):
        assert target is content and kwargs == {"deadline": float("inf")}
        if len(paths) == 1:
            kind, attrs = next(iter(paths.items()))
            path = attrs[-1]
            assert attrs == (("name",) if path == "name" else ("name", path))
            checked.append(path)
            if path == "guestHeartbeatStatus":
                raise vmodl.query.InvalidProperty(name="secret-attribute")
            ref = vim.VirtualMachine("secret-vm") if kind is vim.VirtualMachine else (
                vim.HostSystem("secret-h")
            )
            return [PropertyRow(ref, {path: "secret-sample"}, set())], datetime.now(UTC)
        full_reads.append(paths)
        boot = BOOT + timedelta(seconds=len(full_reads))
        return [_vm("a"), _host("h", **{"runtime.bootTime": boot})], datetime.now(UTC)

    monkeypatch.setattr(probe, "read_overview", overview)
    assert probe.main(["secret-vcenter-name"]) == 0
    find.assert_called_once_with("secret-vcenter-name", settings)
    assert connect.call_args.kwargs["host"] == "secret-host.example"
    # 既定は 3 回読み、間の 300 秒は 60 秒ずつ待ち、その間にセッションを保つ。
    assert [c.args for c in pause.call_args_list] == [(60,)] * 10
    assert connection.CurrentTime.call_count == 8
    disconnect.assert_called_once_with(connection)
    assert set(checked) == {
        path for paths in probe.probe_paths().values() for path in paths
    }
    # 拒まれたパスは全体の読み取りから外す。
    assert len(full_reads) == 3
    assert "guestHeartbeatStatus" not in full_reads[0][vim.VirtualMachine]
    assert full_reads[0][vim.HostSystem] == HOST_STATE_PATHS

    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err
    lines = captured.out.splitlines()
    assert "path VirtualMachine guestHeartbeatStatus vmodl.query.InvalidProperty" in lines
    assert (
        "path HostSystem runtime.bootTime ok propSet=1 missingSet=0 absent=0 none=0 empty_array=0"
        in lines
    )
    assert any(line.startswith("read1 seconds=") for line in lines)
    assert any(line.startswith("read1 VirtualMachine objects=1 bytes=") for line in lines)
    assert any(line.startswith("read3 HostSystem objects=1 bytes=") for line in lines)
    assert "read1 VirtualMachine guestHeartbeatStatus not_read" in lines
    assert "read2->read3 changed host.boot.value count=1" in lines
    assert "adjacent host.boot diff_seconds max=1 values=1,1" in lines
    assert "first_last read1->read3 host.boot diff_seconds max=2 values=2" in lines

    pause.reset_mock()
    full_reads.clear()
    argv = ["secret-vcenter-name", "--interval-seconds", "0", "--reads", "2"]
    assert probe.main(argv) == 0
    pause.assert_not_called()
    assert len(full_reads) == 2

    pause.reset_mock()
    full_reads.clear()
    argv = ["secret-vcenter-name", "--interval-seconds", "90", "--reads", "2"]
    assert probe.main(argv) == 0
    assert [c.args for c in pause.call_args_list] == [(60,), (30,)]

    pause.reset_mock()
    full_reads.clear()
    capsys.readouterr()
    assert probe.main(["secret-vcenter-name", "--once"]) == 0
    pause.assert_not_called()
    assert len(full_reads) == 1
    out = capsys.readouterr().out
    assert "read2" not in out and "changed" not in out


def test_probe_rejects_negative_interval_and_too_few_reads(capsys):
    for argv, message in (
        (["x", "--interval-seconds", "-1"], "0 以上"),
        (["x", "--reads", "1"], "2 以上"),
    ):
        try:
            probe.main(argv)
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(f"受け付けた: {argv}")
        assert message in capsys.readouterr().err


def test_help_says_how_long_the_default_takes(capsys):
    try:
        probe.main(["--help"])
    except SystemExit as exc:
        assert exc.code == 0
    assert "10 分" in capsys.readouterr().out


def test_check_paths_stops_on_errors_other_than_rejected_paths(monkeypatch, capsys):
    async def lookup(*_):
        return VCenter(host="hidden", username="hidden", password="hidden")

    connection = Mock()
    disconnect = Mock()
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(
        _probe_vcenter, "connect_vcenter", Mock(return_value=connection)
    )
    monkeypatch.setattr(probe, "disconnect", disconnect)
    monkeypatch.setattr(probe, "sleep", Mock())
    calls = []

    def overview(target, paths, **kwargs):
        calls.append(paths)
        if len(calls) == 2:
            raise vmodl.fault.InvalidType(argument="hidden")
        if len(calls) == 3:
            raise vim.fault.NotAuthenticated()
        return [], datetime.now(UTC)

    monkeypatch.setattr(probe, "read_overview", overview)
    assert probe.main(["hidden"]) == 1
    assert len(calls) == 3
    disconnect.assert_called_once_with(connection)
    captured = capsys.readouterr()
    assert captured.err == "vim.fault.NotAuthenticated\n"
    assert "vmodl.fault.InvalidType" in captured.out
    assert "hidden" not in captured.out + captured.err


def test_probe_prints_only_type_when_connection_fails(monkeypatch, capsys):
    async def lookup(*_):
        return VCenter(host="hidden", username="hidden", password="hidden")

    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(
        _probe_vcenter, "connect_vcenter", Mock(side_effect=OSError("hidden"))
    )
    assert probe.main(["hidden"]) == 1
    assert capsys.readouterr().err == "OSError\n"


def test_probe_reports_missing_vcenter(monkeypatch, capsys):
    async def lookup(*_):
        return None

    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    assert probe.main(["hidden"]) == 1
    err = capsys.readouterr().err
    assert "見つかりません" in err and "hidden" not in err


def test_probe_stops_when_no_path_is_readable(monkeypatch, capsys):
    async def lookup(*_):
        return VCenter(host="hidden", username="hidden", password="hidden")

    connection = Mock()
    disconnect = Mock()
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(
        _probe_vcenter, "connect_vcenter", Mock(return_value=connection)
    )
    monkeypatch.setattr(probe, "disconnect", disconnect)
    monkeypatch.setattr(probe, "check_paths", Mock(return_value={}))
    sample = Mock(side_effect=AssertionError("読み取りに進んだ"))
    monkeypatch.setattr(probe, "sample", sample)
    pause = Mock()
    monkeypatch.setattr(probe, "sleep", pause)
    assert probe.main(["hidden"]) == 1
    sample.assert_not_called()
    pause.assert_not_called()
    disconnect.assert_called_once_with(connection)
    assert "1 つも読めなかった" in capsys.readouterr().err


def test_probe_returns_130_on_keyboard_interrupt(monkeypatch, capsys):
    async def lookup(*_):
        return VCenter(host="hidden", username="hidden", password="hidden")

    connection = Mock()
    disconnect = Mock()
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(
        _probe_vcenter, "connect_vcenter", Mock(return_value=connection)
    )
    monkeypatch.setattr(probe, "disconnect", disconnect)
    monkeypatch.setattr(
        probe, "check_paths", Mock(return_value=dict(probe.probe_paths()))
    )
    monkeypatch.setattr(probe, "sample", Mock(return_value=probe.Sample()))
    monkeypatch.setattr(probe, "sleep", Mock(side_effect=KeyboardInterrupt))
    assert probe.main(["hidden"]) == 130
    disconnect.assert_called_once_with(connection)


# --- overallStatus とセンサー（Issue #561） ---


def _datastore(moid, status="green"):
    values = {"name": f"secret-ds-{moid}"}
    if status is not _ABSENT:
        values["overallStatus"] = status
    return PropertyRow(vim.Datastore(f"secret-{moid}"), values, set())


def test_overall_status_of_hosts_and_datastores_is_counted_and_compared(capsys):
    before = [
        _host("h1", overallStatus="green"),
        _host("h2", overallStatus="secret-odd"),
        _datastore("d1"),
        _datastore("d2", _ABSENT),
    ]
    after = [
        _host("h1", overallStatus="red"),
        _host("h2", overallStatus="secret-odd"),
        _datastore("d1", "yellow"),
        _datastore("d2", _ABSENT),
    ]
    first, second = _summarize(before), _summarize(after)
    probe.report("read1", before, first)
    probe.compare(first, second, "read1->read2")
    out = capsys.readouterr().out
    assert "secret" not in out
    lines = set(out.splitlines())
    assert "read1 host overall_status=green count=1" in lines
    assert "read1 host overall_status=other count=1" in lines
    assert "read1 datastore overall_status=green count=1" in lines
    assert "read1 datastore overall_status=absent count=1" in lines
    assert "read1 Datastore overallStatus propSet=1 missingSet=0 absent=1 none=0 empty_array=0" in lines
    assert "read1->read2 changed host.overall_status count=1" in lines
    assert "read1->read2 changed datastore.overall_status count=1 compared=2" in lines


def _sensor(name, *, kind="temperature", health="green", reading=4500, sensor_id=None):
    return vim.host.NumericSensorInfo(
        name=name,
        healthState=vim.ElementDescription(key=health, label="secret-label", summary="secret-summary"),
        currentReading=reading,
        unitModifier=-2,
        baseUnits="Degrees C",
        sensorType=kind,
        id=sensor_id,
    )


def _health_host(moid, sensors=None, hardware=None, *, missing=False, runtime=True):
    if missing:
        return PropertyRow(vim.HostSystem(f"secret-{moid}"), {}, {"runtime.healthSystemRuntime"})
    if not runtime:
        return PropertyRow(vim.HostSystem(f"secret-{moid}"), {"runtime.healthSystemRuntime": None}, set())
    value = vim.host.HealthStatusSystem.Runtime(
        systemHealthInfo=(
            vim.host.SystemHealthInfo(numericSensorInfo=sensors) if sensors is not None else None
        ),
        hardwareStatusInfo=hardware,
    )
    return PropertyRow(vim.HostSystem(f"secret-{moid}"), {"runtime.healthSystemRuntime": value}, set())


def _hardware():
    return vim.host.HardwareStatusInfo(
        memoryStatusInfo=[
            vim.host.HardwareStatusInfo.HardwareElementInfo(
                name="secret-dimm SN12345678",
                status=vim.ElementDescription(key="Green", label="secret", summary="secret"),
            )
        ],
        cpuStatusInfo=[
            vim.host.HardwareStatusInfo.HardwareElementInfo(
                name="secret-cpu",
                status=vim.ElementDescription(key="Yellow", label="secret", summary="secret"),
            )
        ],
    )


def _sensor_rows(fan_health="green", reading=4500):
    return [
        _health_host(
            "full",
            [
                _sensor("secret-cpu temp", reading=reading, sensor_id="0.1"),
                _sensor("secret-fan SN99887766", kind="fan", health=fan_health, sensor_id="0.2"),
                _sensor("secret-dup", kind="other"),
                _sensor("secret-dup", kind="other", health="secret-health"),
                # 除外リストに当たる種類（ソフトウェアの部品の版）。本体は要素にしない。
                _sensor("secret-vib 1.0", kind="Software Components"),
                # 列挙値に無いが記録する種類（vcsim の値）。
                _sensor("secret-cpu0", kind="Processors"),
            ],
            _hardware(),
        ),
        # センサーの情報を返さないホスト（物理マシンでも起こる）。
        _health_host("empty", []),
        _health_host("nosystem", None),
        _health_host("none", runtime=False),
        _health_host("denied", missing=True),
    ]


def test_sensor_summary_counts_without_names(capsys):
    sample = probe.summarize_sensors(_sensor_rows())
    probe.report_sensors("read1", sample)
    out = capsys.readouterr().out
    assert "secret" not in out
    lines = set(out.splitlines())
    assert "read1 sensors complete=yes hosts=5" in lines
    assert "read1 sensors runtime=value count=3" in lines
    assert "read1 sensors runtime=none count=1" in lines
    assert "read1 sensors runtime=missing count=1" in lines
    assert "read1 sensors system_health_info=value zero=no count=1" in lines
    assert "read1 sensors system_health_info=value zero=yes count=1" in lines
    assert "read1 sensors system_health_info=none zero=yes count=1" in lines
    assert "read1 sensors numeric_per_host min=0 median=0 max=6 total=6" in lines
    assert (
        "read1 sensors with_id=2 without_id=4 duplicates=1 dropped=0"
        " max_name_length=21 serial_like_names=1"
    ) in lines
    assert "read1 sensors type=temperature count=1" in lines
    assert "read1 sensors type=fan count=1" in lines
    assert "read1 sensors type=other count=2" in lines
    assert "read1 sensors type=excluded count=1" in lines
    assert "read1 sensors type=unlisted count=1" in lines
    assert "read1 sensors type_groups enum=4 unlisted=1 excluded=1" in lines
    assert "read1 sensors health=green count=5" in lines
    assert "read1 sensors health=other count=1" in lines
    assert "read1 hardware_status_info present=1 absent=2" in lines
    assert "read1 hardware category=memory status=green count=1" in lines
    assert "read1 hardware category=cpu status=yellow count=1" in lines
    (rows,) = [line for line in lines if line.startswith("read1 rows ")]
    assert rows.startswith("read1 rows elements=7 value_bytes_max=")


def test_sensor_compare_splits_reading_and_health_changes(capsys):
    before = probe.summarize_sensors(_sensor_rows())
    after = probe.summarize_sensors(_sensor_rows(fan_health="red", reading=4600))
    probe.compare_sensors(before, after, "read1->read2")
    assert capsys.readouterr().out.splitlines() == [
        "read1->read2 sensors compared_hosts=5 health_changed=1 reading_only_changed=1"
        " unchanged=5 elements_only_before=0 elements_only_after=0"
    ]


def test_sensor_read_uses_the_paged_request_and_reports_time(monkeypatch, capsys):
    calls = []

    def fake_read(content, hosts, *, deadline):
        calls.append((content, hosts, deadline))
        return _sensor_rows(), True

    monkeypatch.setattr(probe, "read_health_rows", fake_read)
    content = object()
    probe.sample_sensors(content, "read1", ["host-1", "host-2"])
    # 状態の読み取りで接続中だったホストを、明示して読む。
    assert calls == [(content, ["host-1", "host-2"], float("inf"))]
    out = capsys.readouterr().out
    assert "secret" not in out
    assert re.search(r"^read1 sensors seconds=\d+\.\d{3} pages=1 page_size=20 bytes=\d+$", out, re.M)


def test_probe_main_with_sensors_reads_them_each_time_and_compares(monkeypatch, capsys):
    async def lookup(*_):
        return VCenter(host="hidden", username="hidden", password="hidden")

    connection = Mock()
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", Mock(return_value=connection))
    monkeypatch.setattr(probe, "disconnect", Mock())
    monkeypatch.setattr(probe, "check_paths", Mock(return_value=dict(probe.probe_paths())))
    monkeypatch.setattr(probe, "sample", Mock(return_value=probe.Sample()))
    monkeypatch.setattr(probe, "compare_all", Mock())
    reads = iter([_sensor_rows(), _sensor_rows(reading=4700)])
    monkeypatch.setattr(probe, "read_health_rows", lambda content, hosts, *, deadline: (next(reads), True))
    argv = ["hidden", "--interval-seconds", "0", "--reads", "2", "--sensors"]
    assert probe.main(argv) == 0
    out = capsys.readouterr().out
    assert "secret" not in out
    assert "read1->read2 sensors compared_hosts=5 health_changed=0 reading_only_changed=1" in out
    assert any(line.startswith("read2 sensors seconds=") for line in out.splitlines())

    # 既定ではセンサーを読まない。
    monkeypatch.setattr(probe, "read_health_rows", Mock(side_effect=AssertionError))
    assert probe.main(["hidden", "--once"]) == 0


# --- ホストの時刻と NTP（Issue #565） ---


def _time_outcome():
    from vcenter_event_assistant.collectors.entity_state import HostPatch, HostReadOutcome

    def patch(skew=None, *, servers=("secret-ntp.example.com",), running=True, protocol="ntp", rtt=0.05):
        values = {}
        if skew is not None:
            values["host.time", ""] = {
                "skew_seconds": skew, "round_trip_seconds": rtt, "uncertainty_seconds": rtt / 2,
                "exceeds": abs(skew) > 30, "threshold_seconds": 30,
            }
        if servers is not False:
            values["host.ntp", ""] = {
                "protocol": protocol,
                "servers": None if servers is None else list(servers),
                "server_count": None if servers is None else len(servers),
                "running": running,
                "policy": None if running is None else ("on" if running else "secret-policy"),
                "ptp_running": None,
            }
        return HostPatch(frozenset(key for key, _ in values), values)

    return HostReadOutcome(
        patches={
            "secret-host-1": patch(0.06),
            "secret-host-2": patch(-45.5, rtt=0.31, running=False),
            "secret-host-3": patch(2.0, servers=()),
            "secret-host-4": patch(None, servers=None, running=None, protocol=None),
            "secret-host-5": patch(None, servers=("a", "b"), protocol="ptp"),
        },
        warnings=("ホストの時刻を読めなかったホストが 1 台あり（NoPermission）、前回の値を引き継ぎました。",),
        finished_at=datetime(2026, 12, 8, tzinfo=UTC),
        hosts=6,
        elements=0,
        failed=("secret-host-6",),
        deferred=("secret-host-2",),
    )


def test_time_summary_prints_distributions_without_names(capsys):
    probe.report_time("read1", _time_outcome(), seconds=1.234, threshold=30)
    out = capsys.readouterr().out
    assert "secret" not in out
    lines = out.splitlines()
    assert "read1 time hosts=6 time_read=3 ntp_read=5 failed=1 deferred=1 seconds=1.234" in lines
    assert "read1 time skew max_abs=45.50 median_abs=2.00 over_threshold=1 threshold=30" in lines
    assert "read1 time round_trip_max=0.310" in lines
    assert "read1 ntp server_count=0 count=1" in lines
    assert "read1 ntp server_count=1 count=2" in lines
    assert "read1 ntp server_count=2 count=1" in lines
    assert "read1 ntp server_count=unknown count=1" in lines
    assert "read1 ntp running=true count=3" in lines
    assert "read1 ntp running=false count=1" in lines
    assert "read1 ntp running=unknown count=1" in lines
    assert "read1 ntp protocol=ntp count=3" in lines
    assert "read1 ntp protocol=ptp count=1" in lines
    assert "read1 ntp protocol=unknown count=1" in lines
    assert "read1 ntp policy=on count=3" in lines
    assert "read1 ntp policy=other count=1" in lines
    assert "read1 ntp policy=unknown count=1" in lines
    assert "read1 time warning ホストの時刻を読めなかったホストが 1 台あり（NoPermission）、前回の値を引き継ぎました。" in lines


def test_time_summary_without_any_time_read(capsys):
    from vcenter_event_assistant.collectors.entity_state import HostReadOutcome

    empty = HostReadOutcome(patches={}, warnings=(), finished_at=datetime(2026, 12, 8, tzinfo=UTC),
                            hosts=0, elements=0)
    probe.report_time("read1", empty, seconds=0.0, threshold=30)
    lines = capsys.readouterr().out.splitlines()
    assert "read1 time skew max_abs=- median_abs=- over_threshold=0 threshold=30" in lines
    assert "read1 time round_trip_max=-" in lines


def test_time_read_uses_the_same_read_as_the_app(monkeypatch, capsys):
    calls = []

    def fake_read(content, hosts, *, deadline, threshold_seconds):
        calls.append((content, hosts, deadline, threshold_seconds))
        return _time_outcome(), 0.5

    monkeypatch.setattr(probe, "read_time_rows", fake_read)
    content = object()
    probe.sample_time(content, "read1", ["host-1", "host-2"], threshold=45)
    assert calls == [(content, ["host-1", "host-2"], float("inf"), 45)]
    out = capsys.readouterr().out
    assert "secret" not in out
    assert "read1 time hosts=6 time_read=3 ntp_read=5 failed=1 deferred=1 seconds=0.500" in out


def test_probe_main_with_time_reads_once(monkeypatch, capsys):
    async def lookup(*_):
        return VCenter(host="hidden", username="hidden", password="hidden")

    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", Mock(return_value=Mock()))
    monkeypatch.setattr(probe, "disconnect", Mock())
    monkeypatch.setattr(probe, "check_paths", Mock(return_value=dict(probe.probe_paths())))
    monkeypatch.setattr(probe, "sample", Mock(return_value=probe.Sample()))
    reads = []

    def fake_read(content, hosts, *, deadline, threshold_seconds):
        reads.append(threshold_seconds)
        return _time_outcome(), 0.5

    monkeypatch.setattr(probe, "read_time_rows", fake_read)
    assert probe.main(["hidden", "--once", "--time"]) == 0
    out = capsys.readouterr().out
    assert "secret" not in out
    assert reads == [require_settings().inventory_state_time_skew_seconds]
    assert "read1 time hosts=6" in out

    # 既定では時刻を読まない。
    monkeypatch.setattr(probe, "read_time_rows", Mock(side_effect=AssertionError))
    assert probe.main(["hidden", "--once"]) == 0


# --- 証明書とライセンスの期限（Issue #565 の 2 つ目） ---

_EXP_NOW = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)


def _license_content():
    """秘密の文字列（キー・名前・ラベル・表示名・moid）を詰めた vCenter の応答。"""
    def info(key, name, expires=None):
        props = [vim.KeyAnyValue(key="ProductName", value="secret-product")]
        if expires is not None:
            props.append(vim.KeyAnyValue(key="expirationDate", value=expires))
        return vim.LicenseManager.LicenseInfo(
            licenseKey=key, editionKey="eval" if expires else "esx.std", name=name, total=0, used=1,
            properties=props, labels=[vim.KeyValue(key="k", value="secret-label")],
        )

    assignments = [
        vim.LicenseAssignmentManager.LicenseAssignment(
            entityId="secret-uuid", entityDisplayName="secret-vcsa",
            assignedLicense=info("SECRET-KEY-1", "secret-name-1")),
        vim.LicenseAssignmentManager.LicenseAssignment(
            entityId="secret-host-1", entityDisplayName="secret-esx",
            assignedLicense=info("SECRET-KEY-2", "secret-name-2", _EXP_NOW + timedelta(days=12, hours=1))),
        vim.LicenseAssignmentManager.LicenseAssignment(
            entityId="secret-cluster", entityDisplayName="secret-cl",
            assignedLicense=info("SECRET-KEY-3", "secret-name-3", _EXP_NOW + timedelta(days=40))),
    ]
    owned = [info("SECRET-KEY-1", "x"), info("SECRET-KEY-9", "unused")]
    return SimpleNamespace(
        about=SimpleNamespace(instanceUuid="secret-uuid"),
        licenseManager=SimpleNamespace(
            licenseAssignmentManager=SimpleNamespace(QueryAssignedLicenses=lambda: assignments),
            licenses=owned,
        ),
        propertyCollector=SimpleNamespace(_stub=None),
    )


def _certificate_outcome():
    from vcenter_event_assistant.collectors.entity_state import HostPatch, HostReadOutcome

    def patch(not_after, status):
        return HostPatch(frozenset({"host.certificate"}),
                         {("host.certificate", ""): {"not_after": not_after, "status": status}})

    return HostReadOutcome(
        patches={
            "secret-host-1": patch("2027-12-09T03:00:00Z", "good"),
            "secret-host-2": patch("2026-12-29T03:00:00Z", "expiring"),
            "secret-host-3": patch("2026-12-01T00:00:00Z", "expired"),
            "secret-host-4": patch(None, "secret-status"),
        },
        warnings=("証明書（certificateInfo）を読めなかったホストが 1 台あり、前回の値を引き継ぎました"
                  "（読むには Certificate.Manage の権限が要ります）。",),
        finished_at=_EXP_NOW, hosts=5, elements=0, failed=("secret-host-5",),
    )


def test_expiration_summary_prints_counts_and_key_names_only(capsys):
    from vcenter_event_assistant.collectors.entity_state import VCenterRead

    content = _license_content()
    entities = {"secret-host-1": "HostSystem", "secret-cluster": "ClusterComputeResource"}
    seen = []

    def query(target):
        seen.extend(target.licenseManager.licenseAssignmentManager.QueryAssignedLicenses())
        return seen

    vcenter = VCenterRead(query_licenses=query).read(content, entities, deadline=float("inf"))
    sample = probe.ExpirationSample(
        certificates=_certificate_outcome(), vcenter=vcenter,
        property_keys=frozenset({"ProductName", "expirationDate"}), assignments=3, seconds=0.25,
    )
    probe.report_expirations("read1", sample, now=_EXP_NOW)
    out = capsys.readouterr().out
    assert "secret" not in out.lower() and "SECRET" not in out
    lines = out.splitlines()
    assert "read1 expirations hosts=5 certificates_read=4 failed=1 seconds=0.250" in lines
    assert "read1 certificate days_left min=-9 median=20 within_30=2 expired=1 without_not_after=1" in lines
    assert "read1 certificate status=good count=1" in lines
    assert "read1 certificate status=other count=1" in lines
    assert "read1 license assignments=3 recorded=3 dated=2 min_days_left=12 evaluation=2" in lines
    assert "read1 license target=vcenter count=1" in lines
    assert "read1 license target=host count=1" in lines
    assert "read1 license target=cluster count=1" in lines
    assert "read1 license expiration=none count=1" in lines
    assert "read1 license unassigned=1" in lines
    assert "read1 license property_keys count=2 names=ProductName,expirationDate" in lines
    assert "read1 vcenter_certificate read=false days_left=-" in lines
    assert any(line.startswith("read1 expirations warning 証明書（certificateInfo）") for line in lines)
    assert any("TLS" in line for line in lines)


def test_expiration_read_uses_the_app_reads_and_relation_types(monkeypatch, capsys):
    calls = []
    content = _license_content()

    def fake_inventory(target):
        assert target is content
        return SimpleNamespace(objects={
            "secret-host-1": SimpleNamespace(entity_type="HostSystem"),
            "secret-cluster": SimpleNamespace(entity_type="ClusterComputeResource"),
        })

    real = probe.read_expiration_rows

    def spy(target, hosts, entities, *, deadline):
        calls.append((hosts, entities, deadline))
        return real(target, hosts, entities, deadline=deadline)

    monkeypatch.setattr(probe, "read_inventory", fake_inventory)
    monkeypatch.setattr(probe, "read_expiration_rows", spy)
    result = probe.sample_expirations(content, "read1", [])
    assert calls == [([], {"secret-host-1": "HostSystem", "secret-cluster": "ClusterComputeResource"},
                      float("inf"))]
    assert result.assignments == 3
    assert result.property_keys == frozenset({"ProductName", "expirationDate"})
    out = capsys.readouterr().out
    assert "secret" not in out.lower() and "SECRET" not in out
    assert "read1 license assignments=3 recorded=3 dated=2" in out
    assert "read1 license target=cluster count=1" in out
    # 評価版の判定の確かめ（レビュー C）。本体と同じ読み取りの生の割り当てから集計する。
    lines = out.splitlines()
    assert "read1 license edition eval=2 other=1 contains_eval=2" in lines
    assert "read1 license property name=ProductName types=str sides=license" in lines
    assert "read1 license property name=expirationDate types=datetime sides=license" in lines
    assert "read1 license property_evaluation true=0 false=0 other_types=-" in lines


def test_expiration_summary_prints_the_evaluation_profile_without_values(capsys):
    """editionKey と Evaluation の値そのものは出さず、件数と型の名前だけを出す（レビュー C）。"""
    from vcenter_event_assistant.collectors.entity_state import (
        HostReadOutcome,
        license_property_profile,
    )

    def assign(entity_id, edition, evaluation, *, side_props=()):
        return vim.LicenseAssignmentManager.LicenseAssignment(
            entityId=entity_id, entityDisplayName="secret-name",
            assignedLicense=vim.LicenseManager.LicenseInfo(
                licenseKey="SECRET-KEY", editionKey=edition, name="secret-license", total=0, used=1,
                properties=[vim.KeyAnyValue(key="Evaluation", value=evaluation)],
            ),
            properties=list(side_props),
        )

    assignments = [
        assign("secret-1", "secret-eval-edition", True),
        assign("secret-2", "eval", False),
        assign("secret-3", "secret-std", "secret-text",
               side_props=[vim.KeyAnyValue(key="expirationHours", value=500)]),
    ]
    empty = HostReadOutcome(patches={}, warnings=(), finished_at=_EXP_NOW, hosts=0, elements=0)
    sample = probe.ExpirationSample(
        certificates=empty, vcenter=empty, property_keys=frozenset({"Evaluation", "expirationHours"}),
        assignments=3, seconds=0.1, profile=license_property_profile(assignments),
    )
    probe.report_expirations("read1", sample, now=_EXP_NOW)
    out = capsys.readouterr().out
    assert "secret" not in out.lower() and "SECRET" not in out
    lines = out.splitlines()
    assert "read1 license edition eval=1 other=2 contains_eval=2" in lines
    assert "read1 license property name=Evaluation types=bool,str sides=license" in lines
    assert "read1 license property name=expirationHours types=int sides=assignment" in lines
    assert "read1 license property_evaluation true=1 false=1 other_types=str:1" in lines


def test_probe_main_with_expirations_reads_once(monkeypatch, capsys):
    async def lookup(*_):
        return VCenter(host="hidden", username="hidden", password="hidden")

    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", Mock(return_value=Mock()))
    monkeypatch.setattr(probe, "disconnect", Mock())
    monkeypatch.setattr(probe, "check_paths", Mock(return_value=dict(probe.probe_paths())))
    monkeypatch.setattr(probe, "sample", Mock(return_value=probe.Sample()))
    monkeypatch.setattr(probe, "_wait", Mock())
    reads = []
    monkeypatch.setattr(probe, "sample_expirations", lambda content, label, hosts: reads.append(label))
    assert probe.main(["hidden", "--once", "--expirations"]) == 0
    assert reads == ["read1"]
    # 回数を指定しても、期限は最初の 1 回だけ読む。
    reads.clear()
    assert probe.main(["hidden", "--reads", "2", "--interval-seconds", "0", "--expirations"]) == 0
    assert reads == ["read1"]
    # 既定では読まない。
    reads.clear()
    assert probe.main(["hidden", "--once"]) == 0
    assert reads == []
