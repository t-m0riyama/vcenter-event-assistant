"""Host quick-stats based performance samples (blocking)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from vcenter_event_assistant_plugin_api import vmware

from vcenter_event_assistant.collectors.connection import connect_vcenter, disconnect
from vcenter_event_assistant.collectors.datastore_metrics import sample_datastore_metrics_blocking
from vcenter_event_assistant.collectors.host_perf_counters import collect_host_perf_metric_rows

logger = logging.getLogger(__name__)


# plugin-api 側のヘルパへ委譲する。ラッパ関数の形を保っているのは、
# `tests/test_perf_sampling.py` がこのモジュール属性をドット文字列で差し替えるため。
#
# ここで `connected_only` を使ってはならない。切断ホストの除外は呼び出し側の
# `_host_metrics` が行っており、両方でやると二重適用になる。


def _iter_hosts(si) -> list[Any]:
    return vmware.iter_hosts(si, connected_only=False)


def _host_is_connected(host) -> bool:
    return vmware.host_is_connected(host)


def host_cpu_usage_pct(used_mhz: int | None, cpu_mhz: int | None, num_cores: int) -> float:
    total_mhz = float(cpu_mhz or 0) * float(num_cores)
    return float(used_mhz or 0) / total_mhz * 100.0 if total_mhz else 0.0


def host_usage_percentages(
    qs: Any, cpu_mhz: int | None, num_cores: int, memory_bytes: int | None
) -> tuple[float, float]:
    mem_mb_used = float(qs.overallMemoryUsage or 0)
    mem_total_mb = float(memory_bytes or 0) / (1024 * 1024)
    cpu_pct = host_cpu_usage_pct(qs.overallCpuUsage, cpu_mhz, num_cores)
    mem_pct = (mem_mb_used / mem_total_mb * 100.0) if mem_total_mb else 0.0
    return cpu_pct, mem_pct


def _host_metrics(host) -> list[dict[str, Any]]:
    if not _host_is_connected(host):
        return []
    qs = host.summary.quickStats
    if qs is None:
        return []
    hw = host.summary.hardware
    num_cores = host.hardware.cpuInfo.numCpuCores if host.hardware.cpuInfo else 1
    cpu_pct, mem_pct = host_usage_percentages(qs, hw.cpuMhz, num_cores, host.hardware.memorySize)

    moid = host._moId
    name = host.name
    now = datetime.now(timezone.utc)
    samples = [
        {
            "sampled_at": now,
            "entity_type": "HostSystem",
            "entity_moid": moid,
            "entity_name": name,
            "metric_key": "host.cpu.usage_pct",
            "value": round(cpu_pct, 2),
        },
        {
            "sampled_at": now,
            "entity_type": "HostSystem",
            "entity_moid": moid,
            "entity_name": name,
            "metric_key": "host.mem.usage_pct",
            "value": round(mem_pct, 2),
        },
    ]
    return samples


def sample_hosts_blocking(
    *,
    host: str,
    protocol: str = "https",
    port: int,
    username: str,
    password: str,
    proxy_url: str | None = None,
    verify_ssl: bool = False,
    ca_bundle_path: str | None = None,
) -> list[dict[str, Any]]:
    """Return flattened metric sample dicts for all hosts and datastores."""
    si = connect_vcenter(
        host=host,
        protocol=protocol,
        port=port,
        username=username,
        password=password,
        proxy_url=proxy_url,
        verify_ssl=verify_ssl,
        ca_bundle_path=ca_bundle_path,
    )
    try:
        rows = sample_host_quickstats_from_connection_blocking(si)
        rows.extend(sample_host_performance_from_connection_blocking(si))
        try:
            rows.extend(sample_datastore_metrics_blocking(si))
        except Exception:
            logger.exception("datastore metric sampling failed")
        return rows
    finally:
        disconnect(si)


def sample_host_quickstats_from_connection_blocking(si: Any) -> list[dict[str, Any]]:
    """Collect only host quickStats metrics from an existing session."""
    rows: list[dict[str, Any]] = []
    for host in _iter_hosts(si):
        try:
            rows.extend(_host_metrics(host))
        except Exception:
            logger.exception("host quickStats sampling failed host=%s", getattr(host, "name", host))
    return rows


def sample_host_performance_from_connection_blocking(si: Any) -> list[dict[str, Any]]:
    """Collect only PerformanceManager metrics from an existing session."""
    rows: list[dict[str, Any]] = []
    for host in _iter_hosts(si):
        try:
            if _host_is_connected(host):
                rows.extend(collect_host_perf_metric_rows(si, host))
        except Exception:
            logger.exception("host performance sampling failed host=%s", getattr(host, "name", host))
    return rows
