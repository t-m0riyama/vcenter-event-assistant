"""Run the top-VM collector against paged properties and PerformanceManager responses."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock

import pytest
from pyVmomi import SoapAdapter, vim, vmodl
from vcenter_event_assistant_plugin_api import CollectionContext, VCenterTarget
from vcenter_event_assistant_plugin_api.config import ConfigError

from vcenter_event_assistant.collectors import vm_perf
from vcenter_event_assistant.mocks.mock_collectors import MOCK_HOST_MOID, MOCK_VM_MOID
from vcenter_event_assistant.mocks.mock_inventory import mock_inventory
from vcenter_event_assistant.plugins.builtin import HostTopVmCollector

PC = vmodl.query.PropertyCollector
READY, DISK, COSTOP, BALLOON, SWAPPED, READ, WRITE, MEM_STATE, DS_READ, DS_WRITE = range(1, 11)
COUNTERS = {
    READY: ("cpu", "ready", "summation"),
    DISK: ("disk", "maxTotalLatency", "latest"),
    COSTOP: ("cpu", "costop", "summation"),
    BALLOON: ("mem", "vmmemctl", "average"),
    SWAPPED: ("mem", "swapped", "average"),
    READ: ("virtualDisk", "totalReadLatency", "average"),
    WRITE: ("virtualDisk", "totalWriteLatency", "average"),
    MEM_STATE: ("mem", "state", "latest"),
    DS_READ: ("datastore", "totalReadLatency", "average"),
    DS_WRITE: ("datastore", "totalWriteLatency", "average"),
}


def _context(config=None):
    return CollectionContext(
        target=VCenterTarget(1, "mock-vc", "vc.example", "https", 443, "user", True),
        config=config or {},
        previous_cursor=None,
        open_vcenter_connection=Mock(side_effect=AssertionError("unexpected connection")),
    )


def _properties(ref, props, missing=()):
    return PC.ObjectContent(
        obj=ref,
        propSet=[vmodl.DynamicProperty(name=path, val=value) for path, value in props.items()],
        missingSet=[
            PC.MissingProperty(path=path, fault=vim.fault.NoPermission()) for path in missing
        ],
    )


def _series(counter_id, *samples, instance=""):
    return SimpleNamespace(id=vim.PerfMetricId(counterId=counter_id, instance=instance), value=samples)


def _values(rows):
    return {(row.entity_moid, row.metric_key): row.value for row in rows}


def _vm_rows(rows):
    return [row for row in rows if row.entity_type == "VirtualMachine"]


class FakeVCenter:
    def __init__(self):
        self.stub = Mock()
        self.stub.InvokeAccessor.side_effect = AssertionError("read a live attribute")
        self.hosts = []
        self.vms = []
        self.datastores = []
        self.view = Mock(spec=vim.view.ContainerView)
        self.pc = Mock()
        self.responses = {}
        self.intervals = {}
        self.counters = [
            SimpleNamespace(
                key=key, groupInfo=SimpleNamespace(key=group),
                nameInfo=SimpleNamespace(key=name), rollupType=rollup,
            )
            for key, (group, name, rollup) in COUNTERS.items()
        ]
        self.perf = Mock()
        self.read_counters = PropertyMock(side_effect=lambda: self.counters)
        type(self.perf).perfCounter = self.read_counters
        self.perf.QueryPerfProviderSummary.side_effect = self._provider
        self.perf.QueryPerf.side_effect = self._query
        self.content = SimpleNamespace(
            viewManager=Mock(CreateContainerView=Mock(return_value=self.view)),
            rootFolder=vim.Folder("root"),
            propertyCollector=self.pc,
            perfManager=self.perf,
        )
        self.si = Mock(RetrieveContent=Mock(return_value=self.content))

    def host(
        self, moid, *, cpu=400, mem=256, memory_mib=1024, cpu_mhz=1000,
        connection="connected", missing=(), interval=20,
    ):
        host = vim.HostSystem(moid, self.stub)
        self.hosts.append(_properties(host, {
            "name": f"ESXi {moid}",
            "runtime.connectionState": connection,
            "summary.quickStats": vim.host.Summary.QuickStats(
                overallCpuUsage=cpu, overallMemoryUsage=mem,
            ),
            "summary.hardware.cpuMhz": cpu_mhz,
            "hardware.cpuInfo.numCpuCores": 2,
            "hardware.memorySize": memory_mib * 1024**2,
        }, missing))
        self.intervals[moid] = interval
        return host

    def vm(self, moid, host, *, vcpus=2, power="poweredOn", template=False):
        vm = vim.VirtualMachine(moid, self.stub)
        self.vms.append(_properties(vm, {
            "name": f"VM {moid}",
            "runtime.host": host,
            "runtime.powerState": power,
            "summary.config.template": template,
            "config.hardware.numCPU": vcpus,
        }))
        return vm

    def datastore(self, moid, identifier):
        self.datastores.append(_properties(vim.Datastore(moid, self.stub), {
            "name": f"DS {moid}", "summary.url": f"ds:///vmfs/volumes/{identifier}/",
        }))

    def _retrieve(self, *, specSet, options):
        if specSet[0].propSet[0].type is vim.Datastore:
            if isinstance(self.datastores, Exception):
                raise self.datastores
            return SimpleNamespace(token=None, objects=self.datastores)
        return SimpleNamespace(token="next", objects=self.vms)

    def _provider(self, host):
        interval = self.intervals[host._moId]
        if isinstance(interval, Exception):
            raise interval
        return None if interval is None else SimpleNamespace(refreshRate=interval)

    def _query(self, *, querySpec):
        results = []
        for spec in querySpec:
            response = self.responses.get(spec.entity._moId, [])
            if isinstance(response, Exception):
                raise response
            requested = {metric.counterId for metric in spec.metricId}
            results.append(SimpleNamespace(
                entity=spec.entity,
                value=[series for series in response if series.id.counterId in requested],
                # vCenter's clock is deliberately far from the collector's clock.
                sampleInfo=[SimpleNamespace(timestamp=datetime(2030, 1, 1, tzinfo=timezone.utc))],
            ))
        return results

    def set_pages(self):
        # Start with VMs: host membership must work even when hosts arrive later.
        self.pc.RetrievePropertiesEx.side_effect = self._retrieve
        self.pc.ContinueRetrievePropertiesEx.return_value = SimpleNamespace(token=None, objects=self.hosts)

    def collect(self, config=None):
        self.set_pages()
        return HostTopVmCollector().sample(self.si, _context(config))

    def query_groups(self):
        return [
            tuple(spec.entity._moId for spec in call.kwargs["querySpec"])
            for call in self.perf.QueryPerf.call_args_list
        ]


@pytest.fixture
def vc():
    return FakeVCenter()


def test_paged_properties_and_host_and_vm_queries_serialize(vc, serialize_retrieve_call):
    first = vc.host("host-1", cpu=1600, interval=30)
    second = vc.host("host-2", cpu=1600, interval=60)
    vc.vm("vm-1", first)
    vc.vm("vm-2", first)
    vc.vm("vm-3", second)
    vc.vm("vm-4", second)
    vc.collect({"window_seconds": "350"})

    vc.si.RetrieveContent.assert_called_once_with()
    vc.content.viewManager.CreateContainerView.assert_called_once_with(
        vc.content.rootFolder, [vim.HostSystem, vim.VirtualMachine], True,
    )
    vc.pc.RetrievePropertiesEx.assert_called_once()
    vc.pc.ContinueRetrievePropertiesEx.assert_called_once_with("next")
    vc.view.Destroy.assert_called_once_with()
    vc.stub.InvokeAccessor.assert_not_called()
    xml = serialize_retrieve_call(vc.pc)
    assert b'<obj type="ContainerView">view-1</obj>' in xml
    assert b"<path>view</path>" in xml
    assert b"<maxObjects>1000</maxObjects>" in xml
    (retrieve_spec,) = vc.pc.RetrievePropertiesEx.call_args.kwargs["specSet"]
    assert {prop.type: set(prop.pathSet) for prop in retrieve_spec.propSet} == {
        vim.HostSystem: {
            "name", "runtime.connectionState", "summary.quickStats", "summary.hardware.cpuMhz",
            "hardware.cpuInfo.numCpuCores",
        },
        vim.VirtualMachine: {
            "name", "runtime.powerState", "runtime.host", "config.hardware.numCPU",
            "summary.config.template",
        },
    }

    assert vc.query_groups() == [
        ("host-1",), ("host-2",), ("vm-1", "vm-2"), ("vm-3", "vm-4"),
    ]
    assert [call.args for call in vc.perf.QueryPerfProviderSummary.call_args_list] == [
        (first,), (second,),
    ]
    vc.read_counters.assert_called_once_with()
    vc.perf.QueryAvailablePerfMetric.assert_not_called()
    for call, interval, max_sample in zip(
        vc.perf.QueryPerf.call_args_list, [30, 60, 30, 60], [11, 5, 11, 5], strict=True,
    ):
        assert isinstance(call.kwargs["querySpec"], list)
        for spec in call.kwargs["querySpec"]:
            xml = SoapAdapter.Serialize(spec)
            assert f"<intervalId>{interval}</intervalId>".encode() in xml
            assert f"<maxSample>{max_sample}</maxSample>".encode() in xml
            assert f'<entity type="{spec.entity._wsdlName}">{spec.entity._moId}</entity>'.encode() in xml
            assert b"<startTime>" not in xml and b"<endTime>" not in xml
            expected = (
                {READY: "", DISK: "", MEM_STATE: "", DS_READ: "*", DS_WRITE: "*"}
                if isinstance(spec.entity, vim.HostSystem)
                else {READY: "", COSTOP: "", BALLOON: "", SWAPPED: "", READ: "*", WRITE: "*"}
            )
            assert {m.counterId: m.instance for m in spec.metricId} == expected
            for counter_id, instance in expected.items():
                assert (
                    f"<metricId><counterId>{counter_id}</counterId>"
                    f"<instance>{instance}</instance></metricId>"
                ).encode() in xml


def test_property_failure_cancels_token_and_destroys_view(vc):
    vc.set_pages()
    vc.pc.ContinueRetrievePropertiesEx.side_effect = RuntimeError("page failed")
    vc.view.Destroy.side_effect = RuntimeError("destroy failed")

    with pytest.raises(RuntimeError, match="page failed"):
        HostTopVmCollector().sample(vc.si, _context())

    vc.pc.CancelRetrievePropertiesEx.assert_called_once_with("next")
    vc.view.Destroy.assert_called_once_with()
    vc.perf.QueryPerf.assert_not_called()


def test_view_destroy_failure_propagates_after_successful_property_read(vc):
    host = vc.host("host-1")
    vc.vm("vm-1", host)
    vc.view.Destroy.side_effect = RuntimeError("destroy failed")

    with pytest.raises(RuntimeError, match="destroy failed"):
        vc.collect()

    vc.pc.ContinueRetrievePropertiesEx.assert_called_once_with("next")
    vc.pc.CancelRetrievePropertiesEx.assert_not_called()
    vc.view.Destroy.assert_called_once_with()
    vc.perf.QueryPerf.assert_not_called()


def test_none_property_result_finishes_without_reading_performance_counters(vc):
    vc.pc.RetrievePropertiesEx.return_value = None

    assert HostTopVmCollector().sample(vc.si, _context()) == ()
    vc.pc.ContinueRetrievePropertiesEx.assert_not_called()
    vc.view.Destroy.assert_called_once_with()
    vc.read_counters.assert_not_called()
    vc.perf.QueryPerf.assert_not_called()


def test_conversions_preserve_units_and_use_collection_time(vc):
    host = vc.host("host-1", interval=30)
    vc.vm("vm-1", host, vcpus=3)
    vc.vm("vm-2", host, vcpus=1)
    vc.responses["host-1"] = [
        _series(READY, 4600, 8025, -1), _series(READY, 99999, instance="0"),
        _series(DISK, 15, 22.567, 4),
    ]
    vc.responses["vm-1"] = [
        _series(READY, 1000, 2000, -1), _series(READY, 99999, instance="0"),
        _series(COSTOP, 1111, 3334),
        _series(BALLOON, 99, 7, -1), _series(SWAPPED, 100, 12, -1, -1),
        _series(READ, 1, 12.571, 4, instance="scsi0:0"),
        _series(WRITE, 9, 13.456, 0, instance="scsi0:1"),
        _series(WRITE, 30, instance=""),
    ]
    vc.responses["vm-2"] = [
        _series(READY, 1200, 1800),
        _series(READ, 18.374, 5, instance="scsi0:2"),
        _series(WRITE, 4, 1, instance="scsi0:2"),
    ]
    before = datetime.now(timezone.utc)
    rows = vc.collect()
    assert len({row.sampled_at for row in rows}) == 1
    assert before <= rows[0].sampled_at <= datetime.now(timezone.utc)
    assert len(rows) == 9
    assert _values(rows) == {
        ("host-1", "host.cpu.ready_pct"): 5.26,
        ("host-1", "host.disk.max_latency_ms"): 22.57,
        ("vm-1", "vm.cpu.ready_pct"): 1.67,
        ("vm-1", "vm.cpu.costop_pct"): 2.47,
        ("vm-1", "vm.mem.balloon_bytes"): 7168,
        ("vm-1", "vm.mem.swapped_bytes"): 12288,
        ("vm-1", "vm.disk.latency_ms"): 13.46,
        ("vm-2", "vm.cpu.ready_pct"): 5,
        ("vm-2", "vm.disk.latency_ms"): 18.37,
    }
    assert {row.entity_name for row in rows if row.entity_moid == "vm-1"} == {"VM vm-1"}


@pytest.mark.parametrize("condition", ["cpu", "ready", "disk"])
@pytest.mark.parametrize("at_threshold", [False, True])
@pytest.mark.parametrize("configured", [False, True])
def test_each_threshold_is_inclusive_and_independent(vc, condition, at_threshold, configured):
    # At default thresholds the raw CPU value gives 80%, Ready gives
    # 5% on two vCPUs, and disk gives 20 ms. The custom thresholds are higher.
    cpu, ready, disk = 400, 100, 3
    below = 0 if at_threshold else 1
    if condition == "cpu":
        cpu = (1800 if configured else 1600) - below
    elif condition == "ready":
        ready = (3000 if configured else 2000) - 4 * below
    else:
        disk = (25 if configured else 20) - below
    config = {}
    if configured:
        config = {
            "cpu_threshold_pct": "90",
            "cpu_ready_threshold_pct": "7.5", "disk_latency_threshold_ms": "25",
        }
    host = vc.host("host-1", cpu=cpu)
    vc.vm("vm-1", host)
    vc.responses["host-1"] = [_series(READY, ready), _series(DISK, disk, 0)]
    vc.responses["vm-1"] = [_series(SWAPPED, 9)]
    rows = vc.collect(config)

    expected_ready = (
        (7.5 if configured else 5) - 0.01 * below if condition == "ready" else 0.25
    )
    assert _values(rows)[("host-1", "host.cpu.ready_pct")] == expected_ready
    assert _values(rows)[("host-1", "host.disk.max_latency_ms")] == disk
    assert vc.query_groups() == ([("host-1",), ("vm-1",)] if at_threshold else [("host-1",)])
    assert _values(_vm_rows(rows)) == ({("vm-1", "vm.mem.swapped_bytes"): 9216} if at_threshold else {})


@pytest.mark.parametrize("condition", ["cpu", "ready", "disk"])
def test_busy_thresholds_use_the_rounded_display_values(vc, condition):
    # CPU reaches 79.998%, Ready 4.9975%, or disk 19.999 ms.
    host = vc.host(
        "host-1", cpu=39999 if condition == "cpu" else 400,
        cpu_mhz=25000,
    )
    vc.vm("vm-1", host)
    vc.responses["host-1"] = [
        _series(READY, 1999 if condition == "ready" else 100),
        _series(DISK, 19.999 if condition == "disk" else 3),
    ]
    vc.responses["vm-1"] = [_series(SWAPPED, 9)]

    assert _values(vc.collect()) == {
        ("host-1", "host.cpu.ready_pct"): 5 if condition == "ready" else 0.25,
        ("host-1", "host.disk.max_latency_ms"): 20 if condition == "disk" else 3,
        ("vm-1", "vm.mem.swapped_bytes"): 9216,
    }
    assert vc.query_groups() == [("host-1",), ("vm-1",)]


@pytest.mark.parametrize(
    ("config", "worst", "busy"),
    [({}, 0, False), ({}, 1, False), ({}, 2, True),
     ({"mem_state_threshold": "4"}, 3, False), ({"mem_state_threshold": "4"}, 4, True),
     ({"mem_state_threshold": "0"}, 0, True)],
)
def test_memory_pressure_uses_worst_state_even_at_94_percent_usage(vc, config, worst, busy):
    host = vc.host("host-1", mem=940, memory_mib=1000)
    vc.vm("vm-1", host)
    vc.responses["host-1"] = [_series(MEM_STATE, worst, 0, -1, 5), _series(MEM_STATE, 4, instance="0")]
    vc.responses["vm-1"] = [_series(BALLOON, 4)]

    rows = vc.collect(config)
    state_row = next(r for r in rows if r.metric_key == "host.mem.state")
    assert state_row.entity_moid == "host-1"
    assert state_row.value == worst
    assert state_row.value == int(state_row.value)
    assert vc.query_groups() == ([("host-1",), ("vm-1",)] if busy else [("host-1",)])
    assert _values(_vm_rows(rows)) == ({("vm-1", "vm.mem.balloon_bytes"): 4096} if busy else {})


@pytest.mark.parametrize(
    ("local_disk", "datastore_read", "datastore_write", "expected"),
    [(0, 46, 27, 46), (0, 19, 27, 27), (50, 46, 27, 50)],
)
def test_host_disk_uses_worst_latency_across_windows_and_datastores(
    vc, local_disk, datastore_read, datastore_write, expected,
):
    host = vc.host("host-1")
    vc.vm("vm-1", host)
    vc.responses["host-1"] = [
        _series(DISK, local_disk, 0),
        _series(DS_READ, datastore_read, 3, instance="nfs-1"),
        _series(DS_READ, 8, 12, instance="nfs-2"),
        _series(DS_WRITE, 10, 12, instance="nfs-1"),
        _series(DS_WRITE, datastore_write, 3, instance="nfs-2"),
    ]
    vc.responses["vm-1"] = [_series(BALLOON, 4)]

    vc.datastore("datastore-1", "nfs-1")
    vc.datastore("datastore-2", "nfs-2")
    host_and_vm = {
        ("host-1", "host.disk.max_latency_ms"): expected,
        ("vm-1", "vm.mem.balloon_bytes"): 4096,
    }

    assert _values(vc.collect()) == host_and_vm | {
        ("datastore-1", "datastore.latency.read_ms"): datastore_read,
        ("datastore-1", "datastore.latency.write_ms"): 12,
        ("datastore-2", "datastore.latency.read_ms"): 12,
        ("datastore-2", "datastore.latency.write_ms"): datastore_write,
    }
    assert vc.query_groups() == [("host-1",), ("vm-1",)]
    host_spec = vc.perf.QueryPerf.call_args_list[0].kwargs["querySpec"][0]
    assert {m.counterId: m.instance for m in host_spec.metricId if m.counterId in {DISK, DS_READ, DS_WRITE}} == {
        DISK: "", DS_READ: "*", DS_WRITE: "*",
    }
    # 設定で止めても、データストアの要求が失敗しても、ホストと VM の行と高負荷の判定は同じ。
    vc.perf.QueryPerf.reset_mock()
    assert _values(vc.collect({"datastore_latency_enabled": "false"})) == host_and_vm
    vc.datastores = vmodl.query.InvalidProperty(name="summary.url")
    assert _values(vc.collect()) == host_and_vm
    assert vc.query_groups() == [("host-1",), ("vm-1",)] * 2


def test_datastore_latency_ignores_disconnected_and_failed_hosts(vc):
    vc.datastore("datastore-1", "nfs-1")
    for moid, connection in [("host-1", "connected"), ("host-2", "disconnected"), ("host-3", "connected")]:
        vc.host(moid, connection=connection)
        vc.responses[moid] = [_series(DS_READ, 90, instance="nfs-1")]
    vc.responses["host-1"] = [_series(DS_READ, 4, instance="nfs-1")]
    vc.responses["host-3"] = vmodl.fault.ManagedObjectNotFound()

    assert _values(vc.collect()) == {
        ("host-1", "host.disk.max_latency_ms"): 4, ("datastore-1", "datastore.latency.read_ms"): 4,
    }
    # 1 台も読めなければ、0 ではなく、行が無い。
    vc.responses["host-1"] = vmodl.fault.ManagedObjectNotFound()
    assert vc.collect() == ()


def test_missing_mem_state_does_not_use_memory_usage_or_block_other_conditions(vc):
    quiet = vc.host("host-quiet", mem=940, memory_mib=1000)
    busy = vc.host("host-busy", mem=940, memory_mib=1000)
    vc.vm("vm-quiet", quiet)
    vc.vm("vm-busy", busy)
    vc.counters[:] = [c for c in vc.counters if c.key != MEM_STATE]
    vc.responses["host-busy"] = [_series(READY, 2200)]
    vc.responses["vm-busy"] = [_series(BALLOON, 4)]

    assert _values(vc.collect({"mem_state_threshold": "0"})) == {
        ("host-busy", "host.cpu.ready_pct"): 5.5,
        ("vm-busy", "vm.mem.balloon_bytes"): 4096,
    }
    assert vc.query_groups() == [("host-quiet",), ("host-busy",), ("vm-busy",)]


def test_host_ready_counts_only_eligible_vcpus_and_disk_survives_without_them(vc):
    active = vc.host("host-active")
    idle = vc.host("host-idle", cpu=1600)
    vc.vm("vm-active-1", active, vcpus=2)
    vc.vm("vm-active-2", active, vcpus=6)
    vc.vm("vm-off", active, vcpus=8, power="poweredOff")
    vc.vm("vm-template", active, vcpus=8, template=True)
    vc.vm("vm-idle", idle, power="poweredOff")
    vc.responses["host-active"] = [_series(READY, 6000, 10000), _series(DISK, 8)]
    vc.responses["host-idle"] = [_series(READY, 8000), _series(DISK, 9)]
    for moid in ("vm-active-1", "vm-active-2", "vm-off", "vm-template", "vm-idle"):
        vc.responses[moid] = [_series(READY, 2000)]

    rows = vc.collect()

    assert vc.query_groups() == [
        ("host-active",), ("host-idle",), ("vm-active-1", "vm-active-2"),
    ]
    assert _values(rows) == {
        ("host-active", "host.cpu.ready_pct"): 5,
        ("host-active", "host.disk.max_latency_ms"): 8,
        ("host-idle", "host.disk.max_latency_ms"): 9,
        ("vm-active-1", "vm.cpu.ready_pct"): 5,
        ("vm-active-2", "vm.cpu.ready_pct"): 1.67,
    }


def test_only_connected_readable_hosts_report_disk_even_without_vms(vc):
    disconnected = vc.host("host-disconnected", cpu=1600, connection="disconnected")
    empty = vc.host("host-empty", cpu=1600)
    unreadable = vc.host("host-unreadable", cpu=1600, missing=("summary.quickStats",))
    vc.vm("vm-disconnected", disconnected)
    vc.vm("vm-unreadable", unreadable)
    vc.responses["host-empty"] = [_series(READY, 8000), _series(DISK, 23, 8), _series(MEM_STATE, 2)]

    assert _values(vc.collect()) == {
        ("host-empty", "host.disk.max_latency_ms"): 23,
        ("host-empty", "host.mem.state"): 2,
    }
    vc.perf.QueryPerfProviderSummary.assert_called_once_with(empty)
    assert vc.query_groups() == [("host-empty",)]


def test_top_n_by_host_and_metric_uses_moid_order_and_omits_zero(vc):
    first = vc.host("host-1", cpu=1600)
    second = vc.host("host-2", cpu=1600)
    for moid, balloon, swapped in [
        ("vm-3", 2, 8), ("vm-2", 2, 0), ("vm-1", 3, 0), ("vm-4", 1, 0),
    ]:
        vc.vm(moid, first)
        vc.responses[moid] = [_series(BALLOON, balloon), _series(SWAPPED, swapped)]
    for moid, balloon in [("vm-6", 16), ("vm-5", 16), ("vm-7", 14)]:
        vc.vm(moid, second)
        vc.responses[moid] = [_series(BALLOON, balloon), _series(SWAPPED, 0)]

    rows = vc.collect({"top_n": "2"})

    assert [(r.entity_moid, r.value) for r in rows if r.metric_key == "vm.mem.balloon_bytes"] == [
        ("vm-1", 3072), ("vm-2", 2048), ("vm-5", 16384), ("vm-6", 16384),
    ]
    assert [(r.entity_moid, r.value) for r in rows if r.metric_key == "vm.mem.swapped_bytes"] == [
        ("vm-3", 8192),
    ]


def test_vm_ready_that_rounds_to_zero_is_omitted(vc):
    host = vc.host("host-1", cpu=1600)
    vc.vm("vm-1", host, vcpus=2)
    vc.vm("vm-2", host, vcpus=2)
    vc.responses["vm-1"] = [_series(READY, 1)]
    vc.responses["vm-2"] = [_series(READY, 4)]

    assert _values(_vm_rows(vc.collect())) == {("vm-2", "vm.cpu.ready_pct"): 0.01}


@pytest.mark.parametrize("failed_entity", ["host-1", "vm-1"])
def test_failed_query_is_isolated_to_one_host(vc, caplog, failed_entity):
    for index in (1, 2):
        host = vc.host(f"host-{index}", cpu=1600)
        vc.vm(f"vm-{index}", host)
        vc.responses[host._moId] = [_series(DISK, 8)]
        vc.responses[f"vm-{index}"] = [_series(READY, 1200)]
    vc.responses[failed_entity] = vmodl.fault.ManagedObjectNotFound()

    rows = vc.collect()

    expected = {("vm-2", "vm.cpu.ready_pct"): 3, ("host-2", "host.disk.max_latency_ms"): 8}
    if failed_entity == "vm-1":
        expected["host-1", "host.disk.max_latency_ms"] = 8
    else:
        expected["vm-1", "vm.cpu.ready_pct"] = 3
    assert _values(rows) == expected
    assert "QueryPerf failed host=host-1" in caplog.text
    assert vc.query_groups() == [("host-1",), ("host-2",), ("vm-1",), ("vm-2",)]


@pytest.mark.parametrize("interval", [RuntimeError("provider unavailable"), None, 0])
def test_provider_fallback_is_20_seconds_with_15_samples(vc, interval):
    host = vc.host("host-1", cpu=1600, interval=interval)
    vc.vm("vm-1", host)
    vc.responses["host-1"] = [_series(READY, 2000)]
    vc.responses["vm-1"] = [_series(READY, 2400)]

    assert _values(vc.collect()) == {
        ("host-1", "host.cpu.ready_pct"): 5, ("vm-1", "vm.cpu.ready_pct"): 6,
    }
    assert vc.query_groups() == [("host-1",), ("vm-1",)]
    vc.perf.QueryPerfProviderSummary.assert_called_once_with(host)
    assert [
        (spec.intervalId, spec.maxSample)
        for call in vc.perf.QueryPerf.call_args_list for spec in call.kwargs["querySpec"]
    ] == [(20, 15), (20, 15)]


def test_missing_counters_and_unavailable_samples_leave_other_metrics(vc):
    host = vc.host("host-1", cpu=1600)
    vc.vm("vm-1", host)
    vc.counters[:] = [c for c in vc.counters if c.key not in {READY, BALLOON, WRITE}]
    vc.responses["host-1"] = [_series(DISK, 16), _series(READY, 2000)]
    vc.responses["vm-1"] = [
        _series(SWAPPED, 7, -1), _series(COSTOP, -1), _series(BALLOON, 2),
        _series(READ, 9, 5, instance="scsi0:0"), _series(WRITE, 45, instance="scsi0:1"),
    ]

    assert _values(vc.collect()) == {
        ("host-1", "host.disk.max_latency_ms"): 16,
        ("vm-1", "vm.mem.swapped_bytes"): 7168,
        ("vm-1", "vm.disk.latency_ms"): 9,
    }
    assert [
        {metric.counterId for metric in call.kwargs["querySpec"][0].metricId}
        for call in vc.perf.QueryPerf.call_args_list
    ] == [{DISK, MEM_STATE, DS_READ, DS_WRITE}, {SWAPPED, COSTOP, READ}]


def test_missing_host_counters_still_allow_quickstats_to_trigger_vm_collection(vc):
    host = vc.host("host-1", cpu=1600)
    vc.vm("vm-1", host)
    vc.counters[:] = [c for c in vc.counters if c.key == BALLOON]
    vc.responses["vm-1"] = [_series(BALLOON, 4)]

    assert _values(vc.collect()) == {("vm-1", "vm.mem.balloon_bytes"): 4096}
    assert vc.query_groups() == [("vm-1",)]


def test_absent_host_counters_do_not_trigger_zero_thresholds(vc):
    host = vc.host("host-1")
    vc.vm("vm-1", host)

    assert vc.collect({"cpu_ready_threshold_pct": "0", "disk_latency_threshold_ms": "0"}) == ()
    assert vc.query_groups() == [("host-1",)]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("top_n", "0"), ("top_n", "21"), ("window_seconds", "59"), ("window_seconds", "3601"),
        ("mem_state_threshold", "-1"), ("mem_state_threshold", "5"),
        ("mem_state_threshold", "1.5"), ("mem_state_threshold", 1.5),
    ],
)
def test_out_of_range_config_fails_before_reading_vcenter(vc, key, value):
    with pytest.raises(ConfigError, match=key):
        vc.collect({key: value})
    vc.si.RetrieveContent.assert_not_called()


@pytest.mark.parametrize("key", [
    "cpu_threshold_pct", "cpu_ready_threshold_pct", "disk_latency_threshold_ms",
])
@pytest.mark.parametrize("value", ["-0.1", "NaN", "inf", "-inf"])
def test_threshold_requires_a_nonnegative_finite_number(vc, key, value):
    with pytest.raises(ConfigError, match=key):
        vc.collect({key: value})
    vc.si.RetrieveContent.assert_not_called()


@pytest.mark.parametrize("path", ["docs/userguide/plugins.md", ".env.example"])
def test_window_configuration_docs_explain_cap_for_long_intervals(path):
    doc = (Path(__file__).resolve().parents[2] / path).read_text(encoding="utf-8")
    assert "実行間隔が 3600 秒を超える場合は 3600 秒にする" in doc


@pytest.mark.parametrize(
    ("top_n", "window", "interval", "expected_count", "expected_samples"),
    [(1, 60, 60, 1, 1), (1, 60, 90, 1, 1), (20, 3600, 20, 20, 180)],
)
def test_inclusive_config_bounds_control_query_size_and_output(
    vc, top_n, window, interval, expected_count, expected_samples,
):
    host = vc.host("host-1", cpu=1600, interval=interval)
    for index in range(21):
        moid = f"vm-{index:02}"
        vc.vm(moid, host)
        vc.responses[moid] = [_series(BALLOON, 1)]

    rows = vc.collect({"top_n": str(top_n), "window_seconds": str(window)})

    assert len(_vm_rows(rows)) == expected_count
    assert [
        {spec.maxSample for spec in call.kwargs["querySpec"]}
        for call in vc.perf.QueryPerf.call_args_list
    ] == [{expected_samples}, {expected_samples}]


def test_mock_reports_disk_and_memory_state_for_host_without_vms(monkeypatch):
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    monkeypatch.setattr(vm_perf, "datetime", SimpleNamespace(now=lambda _: now))
    observation = mock_inventory(now)
    empty_host = "host-mock-empty"
    observation.objects[empty_host] = observation.objects[MOCK_HOST_MOID]
    monkeypatch.setattr(
        "vcenter_event_assistant.mocks.mock_inventory.mock_inventory",
        lambda *args, **kwargs: observation,
    )

    rows = HostTopVmCollector().sample_mock(_context({"cpu_threshold_pct": "0"}))

    assert _values(row for row in rows if row.entity_moid == empty_host) == {
        (empty_host, "host.disk.max_latency_ms"): 14,
        (empty_host, "host.mem.state"): 0,
    }
    assert _vm_rows(rows)


def test_mock_uses_the_same_thresholds_ranking_and_vm_host_relationships(monkeypatch):
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    monkeypatch.setattr(vm_perf, "datetime", SimpleNamespace(now=lambda _: now))
    collector = HostTopVmCollector()

    rows = collector.sample_mock(_context())
    host_rows = [row for row in rows if row.entity_type == "HostSystem"]
    assert _values(host_rows) == {
        (MOCK_HOST_MOID, "host.cpu.ready_pct"): 6, (MOCK_HOST_MOID, "host.disk.max_latency_ms"): 14,
        ("host-mock-02", "host.cpu.ready_pct"): 2, ("host-mock-02", "host.disk.max_latency_ms"): 14,
        (MOCK_HOST_MOID, "host.mem.state"): 0,
        ("host-mock-02", "host.mem.state"): 0,
    }
    inventory = mock_inventory(now)
    home = {child: parent for kind, child, parent in inventory.relations if kind == "vm_host"}
    assert sum(parent == MOCK_HOST_MOID for parent in home.values()) >= 6
    assert {home[row.entity_moid] for row in _vm_rows(rows)} == {MOCK_HOST_MOID}
    assert MOCK_VM_MOID in {row.entity_moid for row in _vm_rows(rows)}
    assert {row.metric_key for row in _vm_rows(rows)} == set(COLLECTED_VM_KEYS)
    assert [row.metric_key for row in _vm_rows(rows)].count("vm.cpu.ready_pct") == 5
    datastore_rows = [row for row in rows if row.entity_type == "Datastore"]
    assert _values(datastore_rows).keys() == {
        (moid, f"datastore.latency.{kind}_ms")
        for moid in ("datastore-mock-01", "datastore-mock-02") for kind in ("read", "write")
    }
    quiet = _context({"cpu_ready_threshold_pct": "8"})
    assert _values(collector.sample_mock(quiet)) == _values([*host_rows, *datastore_rows])
    off = _context({"datastore_latency_enabled": "false"})
    assert _values(collector.sample_mock(off)) == _values([*host_rows, *_vm_rows(rows)])

    initial_values = _values(rows)
    now += timedelta(minutes=1)
    assert _values(collector.sample_mock(_context())) != initial_values
    now += timedelta(minutes=29)
    assert ("vm_host", MOCK_VM_MOID, "host-mock-02") in mock_inventory(now).relations
    after_move = collector.sample_mock(_context())
    assert MOCK_VM_MOID not in {row.entity_moid for row in _vm_rows(after_move)}
    # With the Ready threshold lowered, the moving VM is selected on its new host.
    both_hosts = collector.sample_mock(_context({"cpu_ready_threshold_pct": "2", "top_n": "1"}))
    assert {r.entity_moid for r in both_hosts if r.metric_key == "vm.cpu.ready_pct"} == {
        "vm-mock-03", MOCK_VM_MOID,
    }


def test_mock_datastore_latency_spikes_but_never_exceeds_the_host_maximum(monkeypatch):
    peaks = {"datastore-mock-01": [], "datastore-mock-02": []}
    for minute in range(20):
        now = datetime(2026, 12, 3, 0, minute, tzinfo=timezone.utc)
        monkeypatch.setattr(vm_perf, "datetime", SimpleNamespace(now=lambda _, now=now: now))
        rows = HostTopVmCollector().sample_mock(_context())
        host_peak = max(row.value for row in rows if row.metric_key == "host.disk.max_latency_ms")
        for moid, values in peaks.items():
            values.append(max(row.value for row in rows if row.entity_moid == moid))
            assert values[-1] <= host_peak
    assert max(peaks["datastore-mock-01"]) < 5
    assert min(peaks["datastore-mock-02"]) < 8 and max(peaks["datastore-mock-02"]) > 14


COLLECTED_VM_KEYS = (
    "vm.cpu.ready_pct", "vm.cpu.costop_pct", "vm.mem.balloon_bytes",
    "vm.mem.swapped_bytes", "vm.disk.latency_ms",
)
