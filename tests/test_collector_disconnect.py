"""コレクタの切断の上限（``plugins/runtime.py``。Issue #563 の PR D1）。"""

from __future__ import annotations

import asyncio
import logging
import socket
from threading import Timer
from typing import Any

import pytest
from pyVmomi import vim
from sqlalchemy import select

from tests.fixtures.perf_vcenter import DATASTORE_REQUESTS, REQUESTS_BEFORE, PerfVCenter
from tests.fixtures.slow_receiver import REAL_GETADDRINFO, Receiver
from vcenter_event_assistant.collectors import datastore_latency
from vcenter_event_assistant.db.models import MetricSample, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins import runtime
from vcenter_event_assistant.plugins.builtin import HostTopVmCollector, builtin_collectors
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import CollectorRegistration
from vcenter_event_assistant.settings_binding import require_settings

HOST_AND_VM_ROWS = {
    ("host-1", "host.disk.max_latency_ms"): 9, ("host-2", "host.disk.max_latency_ms"): 7,
    ("host-1", "host.cpu.ready_pct"): 5, ("vm-1", "vm.cpu.ready_pct"): 5,
}
DATASTORE_ROWS = {
    ("datastore-1", "datastore.latency.read_ms"): 7, ("datastore-1", "datastore.latency.write_ms"): 9,
}


@pytest.fixture(params=["silent", "dribble-body"])
def receiver(request, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    found = Receiver(request.param, None)
    # 守りが効かなくなると、取り消しても戻らない。受け側を閉じて戻し、テストは下の確かめで落とす。
    watchdog = Timer(30, found.close)
    watchdog.daemon = True
    watchdog.start()
    yield found
    watchdog.cancel()
    found.close()


async def add_vcenter(name: str) -> Any:
    async with session_scope() as session:
        row = VCenter(name=name, host="vc.example", username="u", password="p")
        session.add(row)
    return row.id


async def run(monkeypatch, plugin: Any, vcenter_id: Any, stub: Any, config: dict[str, Any] | None = None) -> Any:
    monkeypatch.setattr(
        runtime, "connect_vcenter", lambda **_: vim.ServiceInstance("ServiceInstance", stub))
    registration = CollectorRegistration(
        plugin.manifest.id, plugin, "test", CollectorConfig(True, 300, values=config or {}), "enabled")
    return await runtime.run_collector_for_vcenter(require_settings(), registration, vcenter_id)


async def stored(vcenter_id: Any) -> dict[tuple[str, str], float]:
    async with session_scope() as session:
        rows = await session.scalars(select(MetricSample).where(MetricSample.vcenter_id == vcenter_id))
        return {(row.entity_moid, row.metric_key): row.value for row in rows}


@pytest.mark.needs_loopback
@pytest.mark.parametrize(
    ("hang_at", "read_seconds", "expected"),
    [(("CreateContainerView", 2), 0.5, HOST_AND_VM_ROWS),
     (("RetrieveContent", 2), 30, HOST_AND_VM_ROWS | DATASTORE_ROWS)],
    ids=["datastore-read-and-disconnect", "disconnect-only"],
)
async def test_an_endpoint_that_never_finishes_costs_only_the_datastore_rows(
    monkeypatch, caplog, receiver, hang_at, read_seconds, expected,
):
    """応答が返らなくても、上限で終わって先に取れた行が残り、錠と枠が空いて、別の vCenter が動く。"""
    monkeypatch.setattr(datastore_latency, "REQUEST_SECONDS", read_seconds)
    monkeypatch.setattr(datastore_latency, "DISCONNECT_SECONDS", 0.5)
    monkeypatch.setattr(runtime, "_limiter", asyncio.Semaphore(1))
    plugin = HostTopVmCollector()
    slow, healthy = await add_vcenter("slow"), await add_vcenter("healthy")

    result = await run(monkeypatch, plugin, slow, PerfVCenter(port=receiver.port, hang_at=hang_at))

    assert not receiver.closed.is_set(), "上限で終わらず、見張りが受け側を閉じた"
    assert (result.status, await stored(slow)) == ("ok", expected)
    assert f"vcenter_id={slow} limit_seconds=0.5" in caplog.text
    assert not runtime._locks[plugin.manifest.id, str(slow)].locked()
    monkeypatch.setattr(datastore_latency, "REQUEST_SECONDS", 30)
    for vcenter_id in (healthy, slow):
        assert (await run(monkeypatch, plugin, vcenter_id, PerfVCenter())).status == "ok"
    assert await stored(healthy) == HOST_AND_VM_ROWS | DATASTORE_ROWS


async def test_disabling_the_latency_keeps_the_requests_the_rows_and_the_plain_disconnect(monkeypatch):
    vcenter_id = await add_vcenter("vc")

    def unused(*args: Any) -> Any:
        raise AssertionError("無効の回は接続を開き直さない")

    for module in (runtime, datastore_latency):
        monkeypatch.setattr(module, "RequestDeadline", unused)
    stub = PerfVCenter()
    result = await run(
        monkeypatch, HostTopVmCollector(), vcenter_id, stub, {"datastore_latency_enabled": "false"})

    assert (result.status, await stored(vcenter_id)) == ("ok", HOST_AND_VM_ROWS)
    assert stub.names() == REQUESTS_BEFORE
    assert len(stub.dropped) == 1  # pyVim の Disconnect が閉じる分だけ


async def test_the_datastores_are_read_last_and_the_disconnect_is_limited_by_default(monkeypatch):
    vcenter_id, limits, guard = await add_vcenter("vc"), [], runtime.RequestDeadline
    monkeypatch.setattr(
        runtime, "RequestDeadline", lambda stub, seconds: limits.append(seconds) or guard(stub, seconds))
    monkeypatch.setattr(
        datastore_latency, "RequestDeadline",
        lambda stub, seconds: limits.append(seconds) or guard(stub, seconds))
    stub = PerfVCenter()
    result = await run(monkeypatch, HostTopVmCollector(), vcenter_id, stub)

    assert (result.status, await stored(vcenter_id)) == ("ok", HOST_AND_VM_ROWS | DATASTORE_ROWS)
    assert stub.names() == [*REQUESTS_BEFORE[:-2], *DATASTORE_REQUESTS, *REQUESTS_BEFORE[-2:]]
    assert limits == [30, 5]


def test_only_the_host_top_vm_collector_limits_the_disconnect():
    limited = [c.manifest.id for c in builtin_collectors() if hasattr(c, "disconnect_limit")]
    assert limited == ["builtin.vcenter.host_top_vms"]


async def test_a_disconnect_that_cannot_start_does_not_lose_the_rows(monkeypatch, caplog):
    def broken(*args: Any) -> Any:
        raise RuntimeError("secret-host")

    monkeypatch.setattr(runtime, "RequestDeadline", broken)
    vcenter_id = await add_vcenter("vc")
    assert (await run(monkeypatch, HostTopVmCollector(), vcenter_id, PerfVCenter())).status == "ok"
    assert f"vcenter_id={vcenter_id} error=RuntimeError" in caplog.text
    assert "secret-host" not in caplog.text


async def test_a_bad_switch_value_fails_before_connecting(monkeypatch):
    vcenter_id, stub = await add_vcenter("vc"), PerfVCenter()
    result = await run(
        monkeypatch, HostTopVmCollector(), vcenter_id, stub, {"datastore_latency_enabled": "maybe"})
    assert (result.status, stub.names()) == ("failed", [])
    assert result.error.startswith("ConfigError")


async def test_unmatched_datastores_are_only_counted_in_the_log(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger="vcenter_event_assistant")
    vcenter_id, stub = await add_vcenter("vc"), PerfVCenter()
    stub.values["datastore-1", "summary.url"] = "ds:///vmfs/volumes/another-secret/"
    assert (await run(monkeypatch, HostTopVmCollector(), vcenter_id, stub)).status == "ok"
    assert await stored(vcenter_id) == HOST_AND_VM_ROWS
    assert f"vcenter_id={vcenter_id} instances=1 matched=0 unmatched=1 ambiguous=0" in caplog.text
    assert "secret" not in caplog.text and "datastore-1" not in caplog.text
