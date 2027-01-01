"""Collect host contention and the most affected VMs from a single vCenter session."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from statistics import fmean
from typing import Any, cast

from pyVmomi import vim, vmodl
from vcenter_event_assistant_plugin_api import MetricDefinition, MetricSampleInput
from vcenter_event_assistant_plugin_api.config import ConfigError, get_float, get_int

from vcenter_event_assistant.collectors import datastore_latency
from vcenter_event_assistant.collectors.host_perf_counters import (
    is_aggregate_perf_instance,
    realtime_interval_id,
    round_metric_value,
)
from vcenter_event_assistant.collectors.perf import host_cpu_usage_pct
from vcenter_event_assistant.collectors.property_specs import property_spec

logger = logging.getLogger(__name__)

_HOST_READY = "host.cpu.ready_pct"
_HOST_MEM_STATE = "host.mem.state"
_HOST_DISK = "host.disk.max_latency_ms"
_VM_READY = "vm.cpu.ready_pct"
_VM_COSTOP = "vm.cpu.costop_pct"
_VM_BALLOON = "vm.mem.balloon_bytes"
_VM_SWAPPED = "vm.mem.swapped_bytes"
_VM_DISK = "vm.disk.latency_ms"

METRIC_DEFINITIONS = (
    MetricDefinition(_HOST_READY, "Host CPU ready", "%", "HostSystem", category="cpu"),
    MetricDefinition(_HOST_MEM_STATE, "Host memory state", "", "HostSystem", category="memory"),
    MetricDefinition(_HOST_DISK, "Host disk max latency", "ms", "HostSystem", category="disk"),
    MetricDefinition(_VM_READY, "VM CPU ready", "%", "VirtualMachine", category="cpu"),
    MetricDefinition(_VM_COSTOP, "VM CPU co-stop", "%", "VirtualMachine", category="cpu"),
    MetricDefinition(_VM_BALLOON, "VM memory balloon", "bytes", "VirtualMachine", category="memory"),
    MetricDefinition(_VM_SWAPPED, "VM memory swapped", "bytes", "VirtualMachine", category="memory"),
    MetricDefinition(_VM_DISK, "VM disk latency", "ms", "VirtualMachine", category="disk"),
    *datastore_latency.METRIC_DEFINITIONS,
)
_DEFINITIONS_BY_KEY = {definition.key: definition for definition in METRIC_DEFINITIONS}

_HOST_PROPERTIES = (
    "name",
    "runtime.connectionState",
    "summary.quickStats",
    "summary.hardware.cpuMhz",
    "hardware.cpuInfo.numCpuCores",
)
_VM_PROPERTIES = (
    "name",
    "runtime.powerState",
    "runtime.host",
    "config.hardware.numCPU",
    "summary.config.template",
)

_HOST_COUNTERS = (
    (_HOST_READY, ("cpu", "ready", "summation"), ""),
    (_HOST_MEM_STATE, ("mem", "state", "latest"), ""),
    (_HOST_DISK, ("disk", "maxTotalLatency", "latest"), ""),
    (_HOST_DISK, ("datastore", "totalReadLatency", "average"), "*"),
    (_HOST_DISK, ("datastore", "totalWriteLatency", "average"), "*"),
)
_VM_COUNTERS = (
    (_VM_READY, ("cpu", "ready", "summation"), ""),
    (_VM_COSTOP, ("cpu", "costop", "summation"), ""),
    (_VM_BALLOON, ("mem", "vmmemctl", "average"), ""),
    (_VM_SWAPPED, ("mem", "swapped", "average"), ""),
    (_VM_DISK, ("virtualDisk", "totalReadLatency", "average"), "*"),
    (_VM_DISK, ("virtualDisk", "totalWriteLatency", "average"), "*"),
)

_Properties = dict[str, Any]
# Counter ID to (output key, requested instance).
_CounterSpecs = dict[int, tuple[str, str]]


def _threshold(config: Mapping[str, Any], key: str, default: float) -> float:
    value = cast(float, get_float(config, key, default, minimum=0))
    if not isfinite(value):
        raise ConfigError(f"config key {key!r} must be finite")
    return value


@dataclass(frozen=True, slots=True)
class _Options:
    cpu_threshold_pct: float
    mem_state_threshold: int
    cpu_ready_threshold_pct: float
    disk_latency_threshold_ms: float
    top_n: int
    window_seconds: int
    datastore_latency: bool

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> _Options:
        mem_state = config.get("mem_state_threshold")
        # get_int accepts floats by truncating them. A memory state is discrete.
        if isinstance(mem_state, float) and not mem_state.is_integer():
            raise ConfigError("config key 'mem_state_threshold' must be an integer")
        return cls(
            cpu_threshold_pct=_threshold(config, "cpu_threshold_pct", 80),
            mem_state_threshold=cast(int, get_int(config, "mem_state_threshold", 2, minimum=0, maximum=4)),
            cpu_ready_threshold_pct=_threshold(config, "cpu_ready_threshold_pct", 5),
            disk_latency_threshold_ms=_threshold(config, "disk_latency_threshold_ms", 20),
            top_n=cast(int, get_int(config, "top_n", 5, minimum=1, maximum=20)),
            window_seconds=cast(int, get_int(config, "window_seconds", 300, minimum=60, maximum=3600)),
            datastore_latency=datastore_latency.enabled(config),
        )


def _is_busy(
    options: _Options, cpu_pct: float, host_values: dict[str, float]
) -> bool:
    ready = host_values.get(_HOST_READY)
    mem_state = host_values.get(_HOST_MEM_STATE)
    disk = host_values.get(_HOST_DISK)
    return (
        round_metric_value("host.cpu.usage_pct", cpu_pct) >= options.cpu_threshold_pct
        or (mem_state is not None and mem_state >= options.mem_state_threshold)
        or (ready is not None and round_metric_value(_HOST_READY, ready) >= options.cpu_ready_threshold_pct)
        or (disk is not None and round_metric_value(_HOST_DISK, disk) >= options.disk_latency_threshold_ms)
    )


def _read_properties(content: vim.ServiceInstanceContent) -> tuple[
    dict[vim.HostSystem, _Properties], dict[vim.VirtualMachine, _Properties]
]:
    hosts: dict[vim.HostSystem, _Properties] = {}
    vms: dict[vim.VirtualMachine, _Properties] = {}
    pc = vmodl.query.PropertyCollector
    collector = content.propertyCollector
    view = content.viewManager.CreateContainerView(
        content.rootFolder, [vim.HostSystem, vim.VirtualMachine], True
    )
    token = None
    failed = False
    try:
        spec = pc.FilterSpec(
            objectSet=[
                pc.ObjectSpec(
                    obj=view,
                    skip=True,
                    selectSet=[
                        pc.TraversalSpec(type=vim.view.ContainerView, path="view", skip=False)
                    ],
                )
            ],
            propSet=[
                property_spec(vim.HostSystem, _HOST_PROPERTIES),
                property_spec(vim.VirtualMachine, _VM_PROPERTIES),
            ],
        )
        page = collector.RetrievePropertiesEx(
            specSet=[spec], options=pc.RetrieveOptions(maxObjects=1000)
        )
        while page is not None:
            token = page.token
            for row in page.objects:
                missing = {prop.path for prop in row.missingSet}
                props = {prop.name: prop.val for prop in row.propSet if prop.name not in missing}
                if isinstance(row.obj, vim.HostSystem):
                    hosts[row.obj] = props
                elif isinstance(row.obj, vim.VirtualMachine):
                    vms[row.obj] = props
            if not token:
                break
            page = collector.ContinueRetrievePropertiesEx(token)
    except BaseException:
        failed = True
        if token:
            with suppress(Exception):
                collector.CancelRetrievePropertiesEx(token)
        raise
    finally:
        try:
            view.Destroy()
        except Exception:
            if not failed:
                raise
    return hosts, vms


@dataclass(frozen=True, slots=True)
class _Vm:
    ref: vim.VirtualMachine
    name: str
    vcpus: int


def _vms_by_host(
    vm_properties: dict[vim.VirtualMachine, _Properties],
) -> dict[str, list[_Vm]]:
    by_host: dict[str, list[_Vm]] = {}
    for vm, props in vm_properties.items():
        host = props.get("runtime.host")
        if host is None:
            continue
        vcpus = props.get("config.hardware.numCPU")
        if (
            props.get("runtime.powerState") == "poweredOn"
            and props.get("summary.config.template") is False
            and vcpus is not None
            and vcpus > 0
        ):
            by_host.setdefault(host._moId, []).append(_Vm(vm, props.get("name") or vm._moId, vcpus))
    return by_host


def _is_readable_host(props: _Properties) -> bool:
    return props.get("runtime.connectionState") == "connected" and all(
        props.get(path) is not None for path in _HOST_PROPERTIES
    )


def _counter_ids(perf: vim.PerformanceManager) -> dict[tuple[str, str, str], int]:
    return {(c.groupInfo.key, c.nameInfo.key, c.rollupType): c.key for c in perf.perfCounter}


def _host_counter_specs(counter_ids: Mapping[tuple[str, str, str], int]) -> _CounterSpecs:
    return {
        counter_ids[counter]: (key, instance)
        for key, counter, instance in _HOST_COUNTERS if counter in counter_ids
    }


def _query_perf(
    perf: vim.PerformanceManager,
    entities: list[vim.ManagedEntity],
    counters: _CounterSpecs,
    interval: int,
    window: int,
    *,
    host_moid: str,
) -> list[Any]:
    if not counters:
        return []
    metric_ids = [
        vim.PerfMetricId(counterId=counter_id, instance=instance)
        for counter_id, (_, instance) in counters.items()
    ]
    max_sample = max(1, window // interval)
    specs = [
        vim.PerfQuerySpec(
            entity=entity,
            intervalId=interval,
            maxSample=max_sample,
            metricId=metric_ids,
        )
        for entity in entities
    ]
    try:
        return list(perf.QueryPerf(querySpec=specs) or [])
    except Exception:
        logger.warning("top VM QueryPerf failed host=%s", host_moid, exc_info=True)
        return []


def _metric_values(
    entity_metrics: Any, counters: _CounterSpecs, interval: int, vcpus: int
) -> dict[str, float]:
    values: dict[str, float] = {}
    for series in entity_metrics.value or []:
        counter = counters.get(series.id.counterId)
        if counter is None:
            continue
        key, requested_instance = counter
        aggregate = is_aggregate_perf_instance(series.id.instance)
        if aggregate != (requested_instance == ""):
            continue
        samples = series.value or []
        # PerformanceManager may return -1 for an unavailable sample.
        if key == _HOST_MEM_STATE:
            valid_samples = [sample for sample in samples if sample in range(5)]
        else:
            valid_samples = [sample for sample in samples if sample >= 0]
        if not valid_samples:
            continue
        if key in {_VM_BALLOON, _VM_SWAPPED}:
            values[key] = valid_samples[-1] * 1024
        elif key in {_HOST_READY, _VM_READY, _VM_COSTOP}:
            if vcpus:
                values[key] = fmean(valid_samples) / (interval * 1000 * vcpus) * 100
        else:
            peak = max(valid_samples)
            values[key] = max(values.get(key, peak), peak)
    return values


def _sample(
    sampled_at: datetime, key: str, moid: str, name: str, value: float
) -> MetricSampleInput:
    return _DEFINITIONS_BY_KEY[key].at(
        sampled_at=sampled_at, entity_moid=moid, entity_name=name,
        value=round_metric_value(key, value),
    )


def _top_vm_samples(
    sampled_at: datetime,
    vm_values: list[tuple[str, str, dict[str, float]]],
    top_n: int,
) -> list[MetricSampleInput]:
    by_key: dict[str, list[tuple[float, str, str]]] = {}
    for moid, name, values in vm_values:
        for key, value in values.items():
            if round_metric_value(key, value) > 0:
                by_key.setdefault(key, []).append((value, moid, name))
    return [
        _sample(sampled_at, key, moid, name, value)
        for key, candidates in by_key.items()
        for value, moid, name in sorted(candidates, key=lambda vm: (-vm[0], vm[1]))[:top_n]
    ]


def sample_host_top_vms(
    si: Any,
    config: Mapping[str, Any],
    *,
    vcenter_id: Any,
    warnings: datastore_latency.RepeatedWarnings,
) -> tuple[MetricSampleInput, ...]:
    options = _Options.from_config(config)
    sampled_at = datetime.now(timezone.utc)
    content = si.RetrieveContent()
    hosts, vm_properties = _read_properties(content)
    if not hosts:
        return ()
    by_host = _vms_by_host(vm_properties)
    perf = content.perfManager
    counter_ids = _counter_ids(perf)
    host_counters = _host_counter_specs(counter_ids)
    vm_counters = {
        counter_ids[counter]: (key, instance)
        for key, counter, instance in _VM_COUNTERS if counter in counter_ids
    }
    datastore_counters = {
        counter_ids[counter]: key
        for key, counter in datastore_latency.COUNTERS
        if options.datastore_latency and counter in counter_ids
    }

    rows: list[MetricSampleInput] = []
    latencies: datastore_latency.Latencies = {}
    busy_hosts: list[tuple[str, int, list[_Vm]]] = []
    for host, props in hosts.items():
        moid = host._moId
        if not _is_readable_host(props):
            continue
        vms = by_host.get(moid, [])
        cpu_pct = host_cpu_usage_pct(
            props["summary.quickStats"].overallCpuUsage,
            props["summary.hardware.cpuMhz"],
            props["hardware.cpuInfo.numCpuCores"],
        )
        interval = realtime_interval_id(perf, host)
        result = _query_perf(
            perf, [host], host_counters, interval, options.window_seconds, host_moid=moid
        )
        vcpus = sum(vm.vcpus for vm in vms)
        host_values = {}
        for entity_metrics in result:
            host_values.update(_metric_values(entity_metrics, host_counters, interval, vcpus))
            datastore_latency.add_latencies(latencies, entity_metrics, datastore_counters)
        rows.extend(
            _sample(sampled_at, key, moid, props["name"], value)
            for key, value in host_values.items()
        )
        if vms and _is_busy(options, cpu_pct, host_values):
            busy_hosts.append((moid, interval, vms))

    for moid, interval, vms in busy_hosts:
        result = _query_perf(
            perf, [vm.ref for vm in vms], vm_counters, interval, options.window_seconds,
            host_moid=moid,
        )
        if not result:
            continue
        by_vm = {vm.ref._moId: vm for vm in vms}
        vm_values = []
        for entity_metrics in result:
            vm = by_vm.get(entity_metrics.entity._moId)
            if vm is not None:
                values = _metric_values(entity_metrics, vm_counters, interval, vm.vcpus)
                vm_values.append((vm.ref._moId, vm.name, values))
        rows.extend(_top_vm_samples(sampled_at, vm_values, options.top_n))
    # 接続を開き直すので、一番最後に読む。失敗しても、コレクタの上限が近くても、ここまでの行は残る。
    rows.extend(datastore_latency.datastore_samples(
        content, latencies, sampled_at=sampled_at, vcenter_id=vcenter_id, warnings=warnings,
    ))
    return tuple(rows)


def sample_mock_host_top_vms(
    config: Mapping[str, Any], *, vcenter_name: str
) -> tuple[MetricSampleInput, ...]:
    from vcenter_event_assistant.mocks.mock_collectors import mock_host_usage_percentages
    from vcenter_event_assistant.mocks.mock_inventory import mock_inventory

    options = _Options.from_config(config)
    sampled_at = datetime.now(timezone.utc)
    observation = mock_inventory(sampled_at, vcenter_name=vcenter_name)
    wobble = (int(sampled_at.timestamp()) // 60) % 20
    cpu_pct, _ = mock_host_usage_percentages(sampled_at)
    rows: list[MetricSampleInput] = []
    by_host: dict[str, list[str]] = {}
    for kind, child, parent in sorted(observation.relations):
        if kind == "vm_host":
            by_host.setdefault(parent, []).append(child)

    hosts = sorted(
        moid for moid, obj in observation.objects.items() if obj.entity_type == "HostSystem"
    )
    for index, host in enumerate(hosts):
        name = observation.objects[host].name or host
        vm_moids = by_host.get(host, [])
        host_values = {_HOST_DISK: 14 + wobble / 10, _HOST_MEM_STATE: 0}
        if vm_moids:
            host_values[_HOST_READY] = (6 if index == 0 else 2) + wobble / 10
        rows.extend(_sample(sampled_at, key, host, name, value) for key, value in host_values.items())
        if not vm_moids or not _is_busy(options, cpu_pct, host_values):
            continue
        vm_values = []
        for rank, moid in enumerate(vm_moids):
            vm_name = observation.objects[moid].name or moid
            values = {
                _VM_READY: 15 / (rank + 1) + wobble / 10,
                _VM_COSTOP: 0.6 + (rank % 4) / 2 + wobble / 100,
                _VM_BALLOON: (128 + wobble) * 1024**2 if rank % 3 == 1 else 0,
                _VM_SWAPPED: (32 + wobble) * 1024**2 if rank % 3 == 1 else 0,
                _VM_DISK: 32 + wobble / 10 if rank % 3 == 2 else 5 + rank,
            }
            vm_values.append((moid, vm_name, values))
        rows.extend(_top_vm_samples(sampled_at, vm_values, options.top_n))
    if options.datastore_latency:
        # ホストの最大遅延は全データストアの最大なので、それを超えない値にする。
        spike = 14 if wobble >= 15 else 6
        datastores = sorted(
            moid for moid, obj in observation.objects.items() if obj.entity_type == "Datastore"
        )
        for index, moid in enumerate(datastores):
            peak = (3 if index == 0 else spike) + wobble / 10
            for definition, value in zip(datastore_latency.METRIC_DEFINITIONS, (peak / 2, peak), strict=True):
                rows.append(_sample(
                    sampled_at, definition.key, moid, observation.objects[moid].name or moid, value,
                ))
    return tuple(rows)
