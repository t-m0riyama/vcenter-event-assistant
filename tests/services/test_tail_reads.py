"""同期の一番最後に、ほかの記録から切り離して読む仕組み（``TailRead``）を試験する（Issue #567 の PR C1a）。

規則の正本は ``docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md`` の 2.4・2.6。読むものは PR C1b と D1b で
足すので、ここでは試験用の読み取りを 1 つ載せる。接続の送受信だけを偽の vCenter
（``tests/fixtures/fake_vcenter.py``）に替え、読み取り・スレッド・待ち合わせ・保存は本体のコードを通す。
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from http.client import HTTPException
from threading import Event
from types import SimpleNamespace as Obj
from typing import Any
from xml.parsers.expat import ExpatError

import pytest
from pyVmomi import SoapAdapter, vim, vmodl
from sqlalchemy import select

from tests.fixtures.fake_vcenter import FakeVCenter
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors import entity_state, inventory_config
from vcenter_event_assistant.db.models import (
    InventoryConfigState,
    InventoryEntityState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.settings_binding import require_settings

REAL_GETADDRINFO = socket.getaddrinfo
PATH = "config.network.pnic"
both_databases = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
# main（9c4dc86b）のコードで、同じ偽の vCenter に送った要求の列。ホスト 2 台、追加の読み取りはすべて有効。
REQUESTS_BEFORE = [
    "RetrieveContent", "CreateContainerView", "RetrievePropertiesEx name", "Destroy",
    "CreateContainerView", "RetrievePropertiesEx name", "Destroy",
    "CreateContainerView", "RetrievePropertiesEx name", "Destroy",
    "RetrievePropertiesEx runtime.healthSystemRuntime",
    "RetrievePropertiesEx configManager.certificateManager", "RetrievePropertiesEx certificateInfo",
    "licenseAssignmentManager", "QueryAssignedLicenses", "licenses",
    "RetrievePropertiesEx configManager.dateTimeSystem", "CurrentTime", "QueryDateTime", "QueryDateTime",
    "RetrieveContent", "Logout",
]
# 同じく main の、基本の状態の要求（6 番目）が読むパス。
BASE_PATHS_BEFORE = (
    "name", "summary.config.template", "runtime.connectionState", "runtime.powerState",
    "guest.toolsRunningStatus", "guest.toolsVersionStatus2", "guestHeartbeatStatus", "snapshot",
    "name", "runtime.connectionState", "runtime.bootTime", "runtime.inMaintenanceMode", "overallStatus",
    "name", "overallStatus",
)


class TailTimeout(TimeoutError):
    pass


class TailMissing(Exception):
    pass


def read_hosts(content: Any, observation: Any, hosts: list[str] | None, deadline: float) -> list[str]:
    """接続中のホストの ``PATH`` を、本物の要求で読む。"""
    if hosts is None:
        raise TailMissing
    found: list[str] = []
    entity_state._read_host_chunk(
        content.propertyCollector, hosts, (PATH,), deadline=deadline,
        on_page=lambda rows: found.extend(row.ref._moId for row in rows),
    )
    return found


async def save_hosts(session: Any, vcenter_id: Any, observation: Any, found: list[str]) -> None:
    state = await session.get(InventorySyncState, vcenter_id)
    state.state_pnic_object_count = len(found)
    state.state_pnic_last_success_at = utcnow()


TAIL = inventory.TailRead(
    prefix="state_pnic", timeout_error=TailTimeout, missing_error=TailMissing,
    read=read_hosts, mock=lambda observation: ["mock"], persist=save_hosts,
)


@pytest.fixture
async def center(monkeypatch):
    monkeypatch.setattr(inventory, "_reads", {})
    monkeypatch.setattr(inventory, "_reads_closed", False)
    async with session_scope() as session:
        row = VCenter(name="vc", host="vc.example", username="u", password="p")
        session.add(row)
    return row


def fixed_clock(monkeypatch) -> list[float]:
    """同期と読み取りが見る時計を、1 つの値に差し替える。"""
    now = [7.0]
    for module in (inventory, entity_state, inventory_config):
        monkeypatch.setattr(module, "monotonic", lambda: now[0])
    return now


async def join_reader() -> None:
    for future in tuple(inventory._reads.values()):
        await asyncio.to_thread(future.thread.join, 60)


async def sync(monkeypatch, vcenter: Any, *tails: inventory.TailRead, **settings: Any) -> None:
    monkeypatch.setattr(inventory, "_tail_reads", lambda settings: list(tails))
    monkeypatch.setattr(
        inventory, "connect_vcenter", lambda **_: vim.ServiceInstance("ServiceInstance", vcenter)
    )
    await inventory.sync_inventory(require_settings().model_copy(update=settings))
    await join_reader()


async def stored(center: VCenter) -> Any:
    async with session_scope() as session:
        rows = await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id))
        config = await session.scalars(
            select(InventoryConfigState).where(InventoryConfigState.vcenter_id == center.id))
        return Obj(
            states={(row.moid, row.key, row.element): row for row in rows},
            config={(row.moid, row.category): row.verified_at for row in config},
            status=await session.get(InventorySyncState, center.id),
        )


def other_columns(status: Any) -> dict[str, Any]:
    """最後の読み取り以外の成否の列。時刻は、入っているかだけを比べる。"""
    return {
        name: isinstance(value, datetime) or value
        for name in status.__table__.columns.keys()
        if not name.startswith("state_pnic_")
        for value in [getattr(status, name)]
    }


async def test_sync_without_tail_reads_sends_the_same_requests_as_before(center, monkeypatch):
    assert inventory._tail_reads(require_settings()) == []
    vcenter = FakeVCenter()
    await sync(monkeypatch, vcenter)
    assert vcenter.names() == REQUESTS_BEFORE
    assert vcenter.calls[5][1] == BASE_PATHS_BEFORE
    # 接続を閉じるのは切断のときの 1 回だけで、時間切れは変えない。
    assert vcenter.dropped == [300]
    status = (await stored(center)).status
    assert {value for name, value in vars(status).items() if name.startswith("state_pnic_")} == {None}


async def test_a_tail_read_comes_after_every_other_read_and_changes_nothing_else(center, monkeypatch):
    fixed_clock(monkeypatch)
    limits: list[tuple[str, float]] = []
    monkeypatch.setattr(inventory, "_log_host_read", lambda vc, read, started, limit, outcome: limits.append(
        (read.name, limit)))
    seen = []
    for tails in ((), (TAIL,)):
        vcenter = FakeVCenter()
        limits.clear()
        await sync(monkeypatch, vcenter, *tails)
        seen.append(([xml for _, paths, xml in vcenter.calls if PATH not in paths], list(limits)))
    # ほかの要求の XML も、センサー・証明書・ライセンス・時刻に渡す時間の上限も同じ。
    assert seen[0] == seen[1] and len(seen[0][1]) == 4
    assert vcenter.names() == [*REQUESTS_BEFORE[:-2], f"RetrievePropertiesEx {PATH}", *REQUESTS_BEFORE[-2:]]
    # 読む前に時間切れを上限（0.1T。T は 300 秒）まで短くし、切断の前に数秒へ直す。
    assert vcenter.dropped == [30.0, inventory._TAIL_DISCONNECT_SECONDS, inventory._TAIL_DISCONNECT_SECONDS]
    status = (await stored(center)).status
    assert status.state_pnic_object_count == 2 and status.state_pnic_last_error is None


def failing(error: BaseException) -> Callable[..., Any]:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise error

    return fail


@pytest.mark.parametrize(
    ("where", "fail", "recorded"),
    [
        pytest.param("response", failing(vmodl.query.InvalidProperty(name="x")),
                     "vmodl.query.InvalidProperty", id="rejected"),
        pytest.param("request", failing(TypeError("x")), "TypeError", id="serialize"),
        pytest.param("response", failing(TimeoutError()), "TimeoutError", id="socket-timeout"),
        pytest.param("response", failing(ConnectionResetError()), "ConnectionResetError", id="connection-reset"),
        pytest.param("response", failing(HTTPException("502")), "HTTPException", id="http-error"),
        pytest.param("response", failing(vim.fault.NotAuthenticated()), "vim.fault.NotAuthenticated",
                     id="session-lost"),
        pytest.param("response", failing(KeyError("x")), "KeyError", id="unreadable-value"),
        pytest.param("response", failing(ExpatError("x")), "ExpatError", id="broken-xml"),
        pytest.param("response", lambda moids: Obj(), "AttributeError", id="response-of-another-shape"),
        pytest.param("response", failing(SystemExit()), "TailMissing", id="reader-thread-dies"),
        pytest.param("save", failing(RuntimeError("x")), "RuntimeError", id="save"),
        pytest.param("connection", failing(RuntimeError("x")), "RuntimeError", id="shorten-timeout"),
    ],
)
@both_databases
async def test_any_tail_failure_keeps_every_other_record(incident_db, center, monkeypatch, where, fail, recorded):
    """最後の読み取りがどう失敗しても、その回の状態・センサー・証明書・ライセンス・時刻・構成を失わない。"""
    vcenter = FakeVCenter()
    await sync(monkeypatch, vcenter, TAIL)
    first = await stored(center)
    assert first.status.state_pnic_last_error is None and first.status.state_pnic_object_count == 2

    vcenter.power = "poweredOff"
    tail = TAIL
    if where == "response":
        vcenter.on_request[PATH] = fail
    elif where == "request":
        # 要求の組み立ての失敗（配列にタプルを渡すなど）は、送る前の例外になる。
        monkeypatch.setattr(entity_state, "property_spec", lambda kind, paths, make=entity_state.property_spec: (
            fail() if tuple(paths) == (PATH,) else make(kind, paths)))
    elif where == "save":
        async def persist(session: Any, vcenter_id: Any, observation: Any, found: Any) -> None:
            await save_hosts(session, vcenter_id, observation, [])
            await session.flush()
            fail()

        tail = replace(TAIL, persist=persist)
    else:
        monkeypatch.setattr(inventory, "limit_socket_timeout", fail)
    await sync(monkeypatch, vcenter, tail)
    after = await stored(center)

    # 状態は新しい値になり、どのキーも構成も読み直されている。
    assert after.states["vm-1", "vm.power", ""].value == {"power_state": "poweredOff"}
    assert {"host.sensor", "host.certificate", "vcenter.license", "host.time"} <= {key for _, key, _ in after.states}
    assert after.states.keys() == first.states.keys() and after.config.keys() == first.config.keys()
    assert all(row.verified_at > first.states[key].verified_at for key, row in after.states.items())
    assert after.config and all(at > first.config[key] for key, at in after.config.items())
    # 関係・状態・構成の成否は、最後の読み取りが読めた回と同じ（警告の文も同じ）。
    assert other_columns(after.status) == other_columns(first.status)
    assert (after.status.last_error, after.status.state_last_error, after.status.config_last_error) == (None,) * 3
    # 失敗は自分の列だけに残る。途中まで書いた値は残らない。
    assert after.status.state_pnic_last_error == f"{recorded}: collector execution failed"
    assert after.status.state_pnic_last_failure_at > after.status.state_pnic_last_success_at
    assert after.status.state_pnic_object_count == 2


@both_databases
async def test_a_stalled_tail_read_leaves_the_other_records_saved_first(incident_db, center, monkeypatch):
    """応答が返らないまま期限が来ても、状態と構成は、その前に保存されている。"""
    vcenter = FakeVCenter()
    entered, release, now = Event(), Event(), fixed_clock(monkeypatch)

    def stall(moids: list[str]) -> None:
        entered.set()
        release.wait(60)

    vcenter.on_request[PATH] = stall
    during: list[Any] = []
    wait = inventory._wait_for_state

    async def wait_past_the_deadline(future: Any, expires: float, *error: Any) -> Any:
        if error:  # 最後の読み取りを待つとき
            assert await asyncio.to_thread(entered.wait, 60)
            during.append(await stored(center))
            now[0] = expires
        return await wait(future, expires, *error)

    monkeypatch.setattr(inventory, "_wait_for_state", wait_past_the_deadline)
    monkeypatch.setattr(inventory, "_tail_reads", lambda settings: [TAIL])
    monkeypatch.setattr(
        inventory, "connect_vcenter", lambda **_: vim.ServiceInstance("ServiceInstance", vcenter))
    try:
        await asyncio.wait_for(inventory.sync_inventory(require_settings()), 60)
        assert not release.is_set() and inventory._reads[center.id].thread.is_alive()
        (saved,) = during
        assert {("vm-1", "vm.power", ""), ("host-1", "host.time", "")} <= saved.states.keys() and saved.config
        assert saved.status.state_last_success_at and saved.status.config_last_success_at
        status = (await stored(center)).status
        assert status.state_pnic_last_error == "TailTimeout: collector execution failed"
        assert (status.state_last_error, status.config_last_error) == (None, None)
    finally:
        release.set()
        await join_reader()


async def test_tail_reads_share_the_remaining_time_and_fail_separately(center, monkeypatch):
    now, limits = fixed_clock(monkeypatch), []

    def read(content: Any, observation: Any, hosts: Any, deadline: float) -> Any:
        limits.append(deadline - 7)
        raise ConnectionResetError

    broken = replace(TAIL, read=read)
    vcenter = FakeVCenter()
    await sync(monkeypatch, vcenter, broken, broken, inventory_sync_timeout_seconds=300)
    # 余っていれば 0.1T。残りが 10 秒なら、先が半分、後ろが 0.95T（285 秒）まで。
    monkeypatch.setattr(inventory, "_log_host_read", lambda *args: now.__setitem__(0, 7 + 275.0))
    now[0] = 7.0
    await sync(monkeypatch, vcenter, broken, broken, inventory_sync_timeout_seconds=300)
    assert limits == [30.0, 30.0, 280.0, 285.0]
    # 先の読み取りの失敗は、後ろに及ばない。
    now[0] = 7.0
    await sync(monkeypatch, vcenter, broken, TAIL, inventory_sync_timeout_seconds=300)
    status = (await stored(center)).status
    assert status.state_pnic_object_count == 2 and status.state_pnic_last_error.startswith("ConnectionReset")


async def test_no_time_left_is_a_failure_without_a_request(center, monkeypatch):
    now = fixed_clock(monkeypatch)
    # 追加の読み取りの最後（時刻）が、0.95T まで使い切る。
    monkeypatch.setattr(inventory, "_log_host_read", lambda vc, read, *args: (
        now.__setitem__(0, 7 + 285.0) if read.name == "time" else None))
    vcenter = FakeVCenter()
    await sync(monkeypatch, vcenter, TAIL, inventory_sync_timeout_seconds=300)
    status = (await stored(center)).status
    assert vcenter.names() == REQUESTS_BEFORE
    assert status.state_pnic_last_error == "TailTimeout: collector execution failed"
    assert (status.state_last_error, status.config_last_error) == (None, None)


async def test_tail_reads_know_whether_the_base_states_were_read(center, monkeypatch):
    seen: list[Any] = []
    spy = replace(TAIL, read=lambda content, observation, hosts, deadline: seen.append(hosts) or [])
    vcenter = FakeVCenter(3)
    vcenter.values["host-2", "runtime.connectionState"] = "disconnected"
    await sync(monkeypatch, vcenter, spy)
    await sync(monkeypatch, vcenter, spy, inventory_state_enabled=False)
    monkeypatch.setattr(inventory, "read_entity_states", failing(RuntimeError("x")))
    await sync(monkeypatch, vcenter, spy)
    assert seen == [["host-1", "host-3"], None, None]
    # 関係の読み取りが失敗した回は読まず、同じ失敗を自分の列にも残す。
    monkeypatch.setattr(inventory, "read_inventory", failing(KeyError("x")))
    await sync(monkeypatch, vcenter, spy)
    status = (await stored(center)).status
    assert len(seen) == 3
    assert status.state_pnic_last_error == status.last_error == "KeyError: collector execution failed"


async def test_mock_mode_saves_the_mock_of_a_tail_read(center, monkeypatch):
    await sync(monkeypatch, None, TAIL, mock_mode=True)
    status = (await stored(center)).status
    assert status.state_pnic_object_count == 1 and status.state_pnic_last_error is None


@pytest.mark.needs_loopback
async def test_reader_thread_ends_when_the_vcenter_stops_answering(center, monkeypatch):
    """応答しない相手（127.0.0.1）でも、短くした時間切れで読み取りと切断が終わり、次の同期を始められる。"""
    # 共通の DNS の差し替え（conftest）は 127.0.0.1 も別の宛先にするので、この試験では元に戻す。
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    receiver = socket.create_server(("127.0.0.1", 0))
    vcenter = FakeVCenter(timeout=600)
    silent = SoapAdapter.SoapStubAdapter(
        "127.0.0.1", -receiver.getsockname()[1], httpConnectionTimeout=600, version="vim.version.v8_0_3_0")
    # 同期の本体が変えた時間切れで、本物の接続を開く。
    silent.schemeArgs = vcenter.schemeArgs
    asked: list[float] = []

    def ask(*args: Any) -> Any:
        asked.append(vcenter.schemeArgs["timeout"])
        return vim.ServiceInstance("ServiceInstance", silent).CurrentTime()

    def stop_answering(moids: list[str]) -> Any:
        # ここから先は、切断の要求（RetrieveContent）にも応答しない。
        vcenter._RetrieveContent = ask  # type: ignore[method-assign]
        return ask()

    vcenter.on_request[PATH] = stop_answering
    monkeypatch.setattr(inventory, "_TAIL_READ_FRACTION", 0.001)
    monkeypatch.setattr(inventory, "_TAIL_DISCONNECT_SECONDS", 0.2)
    try:
        await sync(monkeypatch, vcenter, TAIL)
    finally:
        receiver.close()
    status = (await stored(center)).status
    assert status.state_pnic_last_error == "TimeoutError: collector execution failed"
    assert status.state_last_error is None and status.state_last_success_at is not None
    # 読み取り（0.001T）と切断の、どちらの要求も短い時間切れで終わっている。
    assert asked == [pytest.approx(0.3, abs=0.01), 0.2]
    assert not any(future.thread.is_alive() for future in inventory._reads.values())
