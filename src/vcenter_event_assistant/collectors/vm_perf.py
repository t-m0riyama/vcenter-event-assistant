"""Collect host contention and the most affected VMs from a single vCenter session."""

from __future__ import annotations

import logging
import re
from collections import Counter, deque
from collections.abc import Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from statistics import fmean
from time import monotonic
from typing import Any, NamedTuple, cast

from pyVmomi import vim, vmodl
from vcenter_event_assistant_plugin_api import MetricDefinition, MetricSampleInput
from vcenter_event_assistant_plugin_api.config import ConfigError, get_bool, get_float, get_int

from vcenter_event_assistant.collectors import datastore_latency
from vcenter_event_assistant.collectors.connection import RequestDeadline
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

# 常時の取得で、1 回の QueryPerf に入れる VM の数。消えた VM が 1 台あっても、失うのを 1 組に留める
# （実機で測る前の仮の値。docs/plans/2027-01-01-datastore-latency-and-vm-perf.md の 2.7）。
VMS_PER_QUERY = 50

_Properties = dict[str, Any]
# Counter ID to (output key, requested instance).
_CounterSpecs = dict[int, tuple[str, str]]


def _threshold(config: Mapping[str, Any], key: str, default: float) -> float:
    value = cast(float, get_float(config, key, default, minimum=0))
    if not isfinite(value):
        raise ConfigError(f"config key {key!r} must be finite")
    return value


def vm_metrics_enabled(config: Mapping[str, Any]) -> bool:
    return get_bool(config, "vm_metrics_enabled", False)


@dataclass(frozen=True, slots=True)
class _Options:
    cpu_threshold_pct: float
    mem_state_threshold: int
    cpu_ready_threshold_pct: float
    disk_latency_threshold_ms: float
    top_n: int
    window_seconds: int
    datastore_latency: bool
    vm_metrics: bool
    vm_metrics_limit: int
    read_budget_seconds: int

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
            vm_metrics=vm_metrics_enabled(config),
            vm_metrics_limit=cast(int, get_int(config, "vm_metrics_limit", 200, minimum=1, maximum=2000)),
            read_budget_seconds=cast(
                int, get_int(config, "read_budget_seconds", 240, minimum=60, maximum=3600)),
        )


def limits_the_disconnect(config: Mapping[str, Any]) -> bool:
    """切断に上限を付ける回か。接続の前に呼ばれるので、全部のキーを読み、どの誤りもここで分かるようにする。"""
    options = _Options.from_config(config)
    return options.datastore_latency or options.vm_metrics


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


def _moid_order(moid: str) -> tuple[bool, int, str]:
    """末尾の数の小さい順。``vm-1000`` を ``vm-999`` の後に置き、新しい VM が古い VM を押し出さないようにする。"""
    number = re.search(r"[0-9]+\Z", moid)
    return number is None, int(number[0]) if number else 0, moid


def _first_moids(moids: Iterable[str], limit: int) -> list[str]:
    return sorted(moids, key=_moid_order)[:limit]


class _Targets(NamedTuple):
    """常時の取得の対象。``eligible`` は絞る前、``selected`` は絞った後の台数、``unknown`` は対象かが分からない台数。

    ``by_host`` には、選んだ VM のうち、載るホストが分かるものだけが入る。
    """

    by_host: dict[str, list[_Vm]]
    eligible: int
    selected: int
    unknown: int

    @property
    def limited(self) -> bool:
        return self.eligible > self.selected


def _vm_targets(vm_properties: dict[vim.VirtualMachine, _Properties], limit: int) -> _Targets:
    """電源が入っていてテンプレートでない VM を、上限まで選ぶ。

    ホストの切断や vMotion で対象が入れ替わらないよう、値を読めるか（ホストと vCPU の数）は選んだ後で見る。
    """
    eligible: dict[str, tuple[vim.VirtualMachine, _Properties]] = {}
    unknown = 0
    for vm, props in vm_properties.items():
        power, template = props.get("runtime.powerState"), props.get("summary.config.template")
        if power not in (None, "poweredOn") or template:
            continue
        if power is None or template is None:
            unknown += 1
        else:
            eligible[vm._moId] = (vm, props)
    by_host: dict[str, list[_Vm]] = {}
    selected = _first_moids(eligible, limit)
    for moid in selected:
        vm, props = eligible[moid]
        host = props.get("runtime.host")
        if host is not None:
            # vCPU の数が 0 なら、CPU Ready だけを作らない。
            by_host.setdefault(host._moId, []).append(
                _Vm(vm, props.get("name") or moid, props.get("config.hardware.numCPU") or 0))
    return _Targets(by_host, len(eligible), len(selected), unknown)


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


def _vm_counter_specs(counter_ids: Mapping[tuple[str, str, str], int]) -> _CounterSpecs:
    return {
        counter_ids[counter]: (key, instance)
        for key, counter, instance in _VM_COUNTERS if counter in counter_ids
    }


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


def _request_perf(
    perf: vim.PerformanceManager,
    entities: list[vim.ManagedEntity],
    counters: _CounterSpecs,
    interval: int,
    window: int,
) -> list[Any]:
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
    return list(perf.QueryPerf(querySpec=specs) or [])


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
    try:
        return _request_perf(perf, entities, counters, interval, window)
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


def _vm_values(
    result: list[Any], vms: list[_Vm], counters: _CounterSpecs, interval: int
) -> Iterator[tuple[_Vm, dict[str, float]]]:
    by_vm = {vm.ref._moId: vm for vm in vms}
    for entity_metrics in result:
        vm = by_vm.get(entity_metrics.entity._moId)
        if vm is not None:
            yield vm, _metric_values(entity_metrics, counters, interval, vm.vcpus)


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


class _HostVms(NamedTuple):
    """VM を読むホスト。``vms`` は上位の候補で、高負荷のときだけ使う。"""

    moid: str
    interval: int
    busy: bool
    vms: list[_Vm]


class _Group(NamedTuple):
    """1 回の QueryPerf で読む VM。"""

    host: _HostVms
    counters: _CounterSpecs
    vms: list[_Vm]


class Reading(NamedTuple):
    """1 回の収集の行と、対象の VM の一部を読まなかったか。

    コレクタのインスタンスは複数の vCenter が並行に使うので、印は戻り値で渡す。
    """

    rows: tuple[MetricSampleInput, ...]
    truncated: bool


def _vm_groups(
    hosts: list[_HostVms], targets: dict[str, list[_Vm]], counters: _CounterSpecs, size: int | None = None
) -> list[_Group]:
    """高負荷のホストを先に、moid の順で組に分ける。打ち切ったときに、上位の記録を失いにくくする。

    ``size`` は組の大きさで、確かめの道具だけが渡す。
    """
    size = size or VMS_PER_QUERY
    always = {key: spec for key, spec in counters.items() if spec[0] != _VM_COSTOP}
    groups: list[_Group] = []
    for host in sorted(hosts, key=lambda host: (not host.busy, _moid_order(host.moid))):
        found = [*targets.get(host.moid, []), *(host.vms if host.busy else [])]
        members = {vm.ref._moId: vm for vm in found}
        vms = [members[moid] for moid in sorted(members, key=_moid_order)]
        wanted = counters if host.busy else always
        if wanted:
            groups.extend(
                _Group(host, wanted, vms[start:start + size])
                for start in range(0, len(vms), size))
    return groups


def _read_groups(
    perf: vim.PerformanceManager, groups: list[_Group], window: int, end: float
) -> tuple[list[tuple[_Group, list[Any]]], list[_Group], Counter[str]]:
    """``end`` までに読めた組の結果と、時間が無くて読まなかった組と、失敗した組の例外の型を返す。"""
    results: list[tuple[_Group, list[Any]]] = []
    pending = deque(groups)
    errors: Counter[str] = Counter()
    seconds = end - monotonic()
    if not groups or seconds <= 0:
        return results, groups, errors
    try:
        with RequestDeadline(perf._stub, seconds):
            while pending and monotonic() < end:
                group = pending[0]
                try:
                    result = _request_perf(
                        perf, [vm.ref for vm in group.vms], group.counters, group.host.interval, window)
                except Exception as exc:
                    if monotonic() >= end:
                        break
                    errors[type(exc).__name__] += 1
                else:
                    results.append((group, result))
                pending.popleft()
    except Exception as exc:
        # 守りの側の失敗で、先に読めた行を失わせない。
        errors[type(exc).__name__] += 1
        if monotonic() < end:
            pending.clear()
    return results, list(pending), errors


def _always_on_samples(
    perf: vim.PerformanceManager,
    groups: list[_Group],
    targets: dict[str, list[_Vm]],
    options: _Options,
    *,
    end: float,
    sampled_at: datetime,
    vcenter_id: Any,
    warnings: datastore_latency.RepeatedWarnings,
) -> Reading:
    """対象の VM の 4 つの指標の行（0 も残す）と、まだ無い ``(moid, キー)`` の上位の行。"""
    results, skipped, errors = _read_groups(perf, groups, options.window_seconds, end)
    always = {vm.ref._moId for vms in targets.values() for vm in vms}
    rows: list[MetricSampleInput] = []
    ranked: dict[str, list[tuple[str, str, dict[str, float]]]] = {}
    for group, result in results:
        for vm, values in _vm_values(result, group.vms, group.counters, group.host.interval):
            moid = vm.ref._moId
            if moid in always:
                rows.extend(
                    _sample(sampled_at, key, moid, vm.name, value)
                    for key, value in values.items() if key != _VM_COSTOP)
            if group.host.busy and vm.vcpus:
                ranked.setdefault(group.host.moid, []).append((moid, vm.name, values))
    recorded = {(row.entity_moid, row.metric_key) for row in rows}
    for candidates in ranked.values():
        rows.extend(
            row for row in _top_vm_samples(sampled_at, candidates, options.top_n)
            if (row.entity_moid, row.metric_key) not in recorded)

    budget, query = (vcenter_id, "vm budget"), (vcenter_id, "vm query")
    if skipped:
        # 読めた数は毎回変わるので、打ち切りの警告は数では比べない。
        if level := warnings.level(budget, "stopped"):
            logger.log(
                level, "VM metrics stopped by the time budget vcenter_id=%s read=%d skipped=%d", vcenter_id,
                sum(len(group.vms) for group, _ in results), sum(len(group.vms) for group in skipped))
    if errors:
        if level := warnings.level(query, tuple(sorted(errors.items()))):
            logger.log(
                level, "VM metrics QueryPerf failed vcenter_id=%s failed=%d queries=%d error=%s",
                vcenter_id, sum(errors.values()), len(groups), ",".join(sorted(errors)))
    # 1 組も読めなかった回や、打ち切った回は、残りがどうなるかが分からないので、戻ったとはしない。
    if results and not skipped:
        if level := warnings.level(budget, None):
            logger.log(level, "VM metrics finished within the time budget again vcenter_id=%s", vcenter_id)
        if not errors and (level := warnings.level(query, None)):
            logger.log(level, "VM metrics QueryPerf recovered vcenter_id=%s", vcenter_id)
    return Reading(tuple(rows), bool(skipped))


def _log_targets(
    targets: _Targets, limit: int, vcenter_id: Any, warnings: datastore_latency.RepeatedWarnings
) -> None:
    # 台数は電源の入切で揺れるので、数では比べず、始まったときと 24 時間ごとに出す。
    for problem, started, ended in (
        (targets.limited, "limited", "no longer limited"),
        (targets.unknown > 0, "targets unknown", "targets known again"),
    ):
        if level := warnings.level((vcenter_id, started), problem or None):
            logger.log(
                level, "VM metrics %s vcenter_id=%s eligible=%d limit=%d unknown=%d",
                started if problem else ended, vcenter_id, targets.eligible, limit, targets.unknown)


def sample_host_top_vms(
    si: Any,
    config: Mapping[str, Any],
    *,
    vcenter_id: Any,
    warnings: datastore_latency.RepeatedWarnings,
) -> Reading:
    started = monotonic()
    options = _Options.from_config(config)
    sampled_at = datetime.now(timezone.utc)
    content = si.RetrieveContent()
    hosts, vm_properties = _read_properties(content)
    targets = _Targets({}, 0, 0, 0)
    limited = False
    if options.vm_metrics:
        targets = _vm_targets(vm_properties, options.vm_metrics_limit)
        limited = targets.limited
        _log_targets(targets, options.vm_metrics_limit, vcenter_id, warnings)
    if not hosts:
        return Reading((), limited)
    by_host = _vms_by_host(vm_properties)
    perf = content.perfManager
    counter_ids = _counter_ids(perf)
    host_counters = _host_counter_specs(counter_ids)
    vm_counters = _vm_counter_specs(counter_ids)
    datastore_counters = {
        counter_ids[counter]: key
        for key, counter in datastore_latency.COUNTERS
        if options.datastore_latency and counter in counter_ids
    }

    rows: list[MetricSampleInput] = []
    latencies: datastore_latency.Latencies = {}
    vm_hosts: list[_HostVms] = []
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
        busy = bool(vms) and _is_busy(options, cpu_pct, host_values)
        if busy or moid in targets.by_host:
            vm_hosts.append(_HostVms(moid, interval, busy, vms))

    read_end: float | None = None
    if options.vm_metrics:
        read_end = started + options.read_budget_seconds
        if (collector_end := datastore_latency.collector_read_end()) is not None:
            read_end = min(read_end, collector_end)
        # 後で読むデータストアの分を残す。上限の短い環境で VM を読めなくならないよう、残りの半分までにする。
        reserved = 0.0
        if latencies:
            reserved = min(datastore_latency.REQUEST_SECONDS, max(0.0, read_end - monotonic()) / 2)
        reading = _always_on_samples(
            perf, _vm_groups(vm_hosts, targets.by_host, vm_counters), targets.by_host, options,
            end=read_end - reserved, sampled_at=sampled_at, vcenter_id=vcenter_id, warnings=warnings,
        )
        rows.extend(reading.rows)
        limited = limited or reading.truncated
    else:
        for host_vms in vm_hosts:
            result = _query_perf(
                perf, [vm.ref for vm in host_vms.vms], vm_counters, host_vms.interval,
                options.window_seconds, host_moid=host_vms.moid,
            )
            vm_values = [
                (vm.ref._moId, vm.name, values)
                for vm, values in _vm_values(result, host_vms.vms, vm_counters, host_vms.interval)
            ]
            rows.extend(_top_vm_samples(sampled_at, vm_values, options.top_n))
    # 接続を開き直すので、一番最後に読む。失敗しても、コレクタの上限が近くても、ここまでの行は残る。
    rows.extend(datastore_latency.datastore_samples(
        content, latencies, sampled_at=sampled_at, vcenter_id=vcenter_id, warnings=warnings, end=read_end,
    ))
    return Reading(tuple(rows), limited)


def sample_mock_host_top_vms(
    config: Mapping[str, Any], *, vcenter_name: str
) -> Reading:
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

    vms = [child for children in by_host.values() for child in children]
    always = set(_first_moids(vms, options.vm_metrics_limit)) if options.vm_metrics else set()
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
        busy = bool(vm_moids) and _is_busy(options, cpu_pct, host_values)
        # 高負荷でないホストの VM は、ホストの値と食い違わないよう低くする。
        scale = 1 if busy else 0.2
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
            if moid in always:
                rows.extend(
                    _sample(sampled_at, key, moid, vm_name, value * scale)
                    for key, value in values.items() if key != _VM_COSTOP)
        if busy:
            rows.extend(
                row for row in _top_vm_samples(sampled_at, vm_values, options.top_n)
                if row.entity_moid not in always or row.metric_key == _VM_COSTOP)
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
    return Reading(tuple(rows), options.vm_metrics and len(vms) > options.vm_metrics_limit)
