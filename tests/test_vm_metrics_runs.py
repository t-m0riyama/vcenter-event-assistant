"""VM の常時の取得を、実行の履歴・切断・「負荷の高い VM」まで通す（Issue #563 の PR V2）。"""

from __future__ import annotations

import socket
from datetime import datetime, timedelta, timezone
from threading import Timer
from typing import Any

import pytest
from sqlalchemy import select

from tests.fixtures.perf_vcenter import PerfVCenter, many
from tests.fixtures.slow_receiver import REAL_GETADDRINFO, Receiver
from tests.test_collector_disconnect import HOST_AND_VM_ROWS, add_vcenter, run, stored
from vcenter_event_assistant.collectors import datastore_latency
from vcenter_event_assistant.db.models import CollectorRun, InventoryObject, InventoryRelation
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins.builtin import HostTopVmCollector
from vcenter_event_assistant.services.top_vms import get_top_vms

ON = {"vm_metrics_enabled": "true"}


async def history(vcenter_id: Any) -> list[tuple[str, bool]]:
    async with session_scope() as session:
        rows = await session.scalars(
            select(CollectorRun).where(CollectorRun.vcenter_id == vcenter_id).order_by(CollectorRun.id))
        return [(row.status, row.truncated) for row in rows]


async def test_the_limit_is_recorded_in_the_run_history(monkeypatch):
    vcenter_id, plugin = await add_vcenter("vc"), HostTopVmCollector()
    for limit in ("59", "60"):
        result = await run(monkeypatch, plugin, vcenter_id, many(), ON | {"vm_metrics_limit": limit})
        assert result.status == "ok"
    assert await history(vcenter_id) == [("ok", True), ("ok", False)]


@pytest.mark.parametrize("config", [
    {"vm_metrics_enabled": "maybe"}, {"vm_metrics_limit": "0"}, {"read_budget_seconds": "1"}, {"top_n": "0"},
], ids=lambda config: next(iter(config)))
async def test_a_bad_setting_fails_before_connecting(monkeypatch, config):
    connected: list[Any] = []
    vcenter_id, stub = await add_vcenter("vc"), PerfVCenter()
    setting = monkeypatch.setattr
    monkeypatch.setattr = lambda module, name, connect: setting(
        module, name, lambda **params: connected.append(1) or connect(**params))
    result = await run(monkeypatch, HostTopVmCollector(), vcenter_id, stub, config)
    assert (result.status, connected, stub.calls) == ("failed", [], [])
    assert result.error.startswith("ConfigError")


@pytest.mark.needs_loopback
async def test_a_vcenter_silent_from_the_vm_query_on_still_leaves_the_host_rows(monkeypatch, caplog):
    """VM の問い合わせから後（ログアウトも）が黙っても、データストアを止めた設定のまま、上限の中で終わる。"""
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    monkeypatch.setattr(datastore_latency, "DISCONNECT_SECONDS", 0.5)
    monkeypatch.setattr(datastore_latency, "MARGIN_SECONDS", 5.5)
    receiver = Receiver("silent", None)
    watchdog = Timer(30, receiver.close)  # 守りが効かないとスレッドが戻らないので、受け側を閉じて落とす
    watchdog.daemon = True
    watchdog.start()
    vcenter_id = await add_vcenter("vc")
    try:
        result = await run(
            monkeypatch, HostTopVmCollector(), vcenter_id,
            PerfVCenter(port=receiver.port, hang_at=("QueryStats", 3)),
            ON | {"datastore_latency_enabled": "false"}, timeout=8)
        assert not receiver.closed.is_set()
    finally:
        watchdog.cancel()
        receiver.close()
    assert (result.status, await history(vcenter_id)) == ("ok", [("ok", True)])
    assert await stored(vcenter_id) == {key: value for key, value in HOST_AND_VM_ROWS.items() if "host" in key[0]}
    assert f"vcenter_id={vcenter_id} limit_seconds=0.5" in caplog.text


async def test_the_recorded_rows_do_not_change_the_top_vms_of_a_busy_host(monkeypatch):
    """常時の行（0 を含む）が入っても、「負荷の高い VM」の一覧は、無効のときと同じ。"""
    now, found = datetime.now(timezone.utc), []
    for name, config in (("off", {}), ("on", ON)):
        vcenter_id = await add_vcenter(name)
        assert (await run(monkeypatch, HostTopVmCollector(), vcenter_id, many(), config)).status == "ok"
        async with session_scope() as session:
            session.add(InventoryObject(
                vcenter_id=vcenter_id, moid="host-1", entity_type="HostSystem", name="h", first_seen_at=now))
            session.add_all(InventoryRelation(
                vcenter_id=vcenter_id, kind="vm_host", child_moid=f"vm-{i}", parent_moid="host-1",
                valid_from=now - timedelta(hours=1)) for i in range(1, 56))
        async with session_scope() as session:
            top = await get_top_vms(
                session, vcenter_id=vcenter_id, host_moid="host-1",
                from_time=now - timedelta(hours=1), to_time=now + timedelta(hours=1))
        found.append([
            (metric.metric_key, [(vm.vm_moid, vm.name, vm.peak_value, vm.points) for vm in metric.vms])
            for metric in top.metrics])
        rows = await stored(vcenter_id)
        assert (0 in {value for (moid, _), value in rows.items() if moid.startswith("vm-")}) == (name == "on")
    assert found[0] == found[1] and len(found[0]) == 5
