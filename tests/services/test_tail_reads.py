"""同期の一番最後に、ほかの記録から切り離して読む仕組み（``TailRead``）を試験する（Issue #567 の PR C1a）。

規則の正本は ``docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md`` の 2.4・2.6。読むものは PR C1b と D1b で
足すので、ここでは試験用の読み取りを 1 つ載せる。接続の送受信だけを偽の vCenter
（``tests/fixtures/fake_vcenter.py``）に替え、読み取り・スレッド・待ち合わせ・保存は本体のコードを通す。
"""

from __future__ import annotations

import asyncio
import socket
import ssl
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta
from http.client import HTTPException
from threading import Event, Thread
from types import SimpleNamespace as Obj
from typing import Any
from unittest.mock import Mock
from xml.parsers.expat import ExpatError

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from pyVmomi import vim, vmodl
from sqlalchemy import select

from tests.fixtures.fake_vcenter import BASE_PATHS_BEFORE, REQUESTS_BEFORE, FakeVCenter
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors import entity_state, inventory_config
from vcenter_event_assistant.collectors.connection import RequestDeadline, build_ssl_context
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
    timeout_error=TailTimeout, missing_error=TailMissing,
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


def use_tails(monkeypatch, *specs: inventory.TailRead) -> None:
    async def tail_reads(settings: Any, vcenter_id: Any) -> list[Any]:
        return [inventory._Tail("state_pnic", spec) for spec in specs]

    monkeypatch.setattr(inventory, "_tail_reads", tail_reads)


async def run(vcenters: Any, monkeypatch, **settings: Any) -> None:
    """偽の vCenter を順につないで、同期を 1 回流す。止まったら 60 秒で落とす（CI を止めない）。"""
    order = iter(vcenters)
    monkeypatch.setattr(
        inventory, "connect_vcenter", lambda **_: vim.ServiceInstance("ServiceInstance", next(order)))
    await asyncio.wait_for(
        inventory.sync_inventory(require_settings().model_copy(update=settings)), 60)


async def sync(monkeypatch, vcenter: Any, *specs: inventory.TailRead, **settings: Any) -> None:
    use_tails(monkeypatch, *specs)
    await run([vcenter], monkeypatch, **settings)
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
    assert await inventory._tail_reads(require_settings(), center.id) == []
    monkeypatch.setattr(inventory, "RequestDeadline", failing(AssertionError("載せるものが無ければ使わない")))
    vcenter = FakeVCenter()
    await run([vcenter], monkeypatch)
    await join_reader()
    assert vcenter.names() == REQUESTS_BEFORE
    assert vcenter.calls[5][1] == BASE_PATHS_BEFORE
    # 接続を閉じるのは切断のときの 1 回だけで、時間切れは変えない。
    assert vcenter.dropped == [300]
    status = (await stored(center)).status
    assert {value for name, value in vars(status).items() if name.startswith("state_pnic_")} == {None}


async def test_a_tail_read_comes_after_every_other_read_and_changes_nothing_else(center, monkeypatch, caplog):
    fixed_clock(monkeypatch)
    allowed: list[float] = []
    deadline = inventory.RequestDeadline
    monkeypatch.setattr(inventory, "RequestDeadline", lambda stub, seconds: (
        allowed.append(seconds), deadline(stub, seconds))[1])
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
    # 読み取りの全体の上限は 0.1T（T は 300 秒）、切断の全体の上限は 5 秒。元の時間切れの設定は変えない。
    assert allowed == [30.0, 5.0] and set(vcenter.dropped) == {300}
    assert "disconnect" not in caplog.text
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
        pytest.param("response", failing(TimeoutError()), "TailTimeout", id="socket-timeout"),
        pytest.param("response", failing(ConnectionResetError()), "ConnectionResetError", id="connection-reset"),
        pytest.param("response", failing(HTTPException("502")), "HTTPException", id="http-error"),
        pytest.param("response", failing(vim.fault.NotAuthenticated()), "vim.fault.NotAuthenticated",
                     id="session-lost"),
        pytest.param("response", failing(KeyError("x")), "KeyError", id="unreadable-value"),
        pytest.param("response", failing(ExpatError("x")), "ExpatError", id="broken-xml"),
        pytest.param("response", lambda moids: Obj(), "AttributeError", id="response-of-another-shape"),
        pytest.param("response", failing(SystemExit()), "TailMissing", id="system-exit"),
        pytest.param("response", failing(asyncio.CancelledError()), "TailMissing", id="cancelled-error"),
        pytest.param("save", failing(RuntimeError("x")), "RuntimeError", id="save"),
        pytest.param("connection", failing(RuntimeError("x")), "RuntimeError", id="set-the-deadline"),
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
        monkeypatch.setattr(inventory, "RequestDeadline", fail)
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
async def test_a_stalled_tail_read_leaves_the_other_records_saved_first(incident_db, center, monkeypatch, caplog):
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
    monkeypatch.setattr(inventory, "_TAIL_DISCONNECT_SECONDS", 0.1)
    use_tails(monkeypatch, TAIL)
    caplog.set_level("INFO", logger=inventory.__name__)
    try:
        await run([vcenter], monkeypatch)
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
    # 誰も待たなくなった結果を入れても例外にならず、読み取りの後の処理まで進む。
    assert "inventory tail read vcenter_id" in caplog.text and vcenter.names()[-1] == "Logout"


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


async def test_an_unwanted_tail_read_costs_nothing(center, monkeypatch, caplog):
    """関係の観測で読まないと決まった回は、要求も接続の開き直しも切断の待ちも無く、時間も分け合わない。"""
    now, limits = fixed_clock(monkeypatch), []
    unwanted = replace(TAIL, read=failing(AssertionError("読まない")), wanted=lambda observation: False)
    following = replace(TAIL, read=lambda content, observation, hosts, deadline: limits.append(deadline - 7) or [])
    waited, wait = [], inventory._wait_for_disconnect

    async def spy(future: Any) -> None:
        waited.append(future)
        await wait(future)

    monkeypatch.setattr(inventory, "_wait_for_disconnect", spy)
    vcenter = FakeVCenter()
    caplog.set_level("INFO", logger=inventory.__name__)
    await sync(monkeypatch, vcenter, unwanted)
    assert vcenter.names() == REQUESTS_BEFORE and vcenter.dropped == [300] and waited == []
    assert "tail read" not in caplog.text
    status = (await stored(center)).status
    assert {value for name, value in vars(status).items() if name.startswith("state_pnic_")} == {None}
    # 残りが 10 秒でも、読む 1 つが全部を使う。
    monkeypatch.setattr(inventory, "_log_host_read", lambda *args: now.__setitem__(0, 7 + 275.0))
    await sync(monkeypatch, FakeVCenter(), unwanted, following, inventory_sync_timeout_seconds=300)
    assert limits == [285.0] and len(waited) == 1


async def test_a_relation_failure_is_recorded_only_where_asked(center, monkeypatch):
    monkeypatch.setattr(inventory, "read_inventory", failing(KeyError("x")))
    await sync(monkeypatch, FakeVCenter(), replace(TAIL, record_relation_failure=False))
    status = (await stored(center)).status
    assert status.last_error and status.state_pnic_last_error is None and status.state_pnic_last_failure_at is None


async def test_the_disconnect_is_limited_even_after_a_relation_failure(center, monkeypatch):
    """読むかが決まる前に失敗した回も、遅い切断でスレッドを残さない。"""
    allowed: list[float] = []
    deadline = inventory.RequestDeadline
    monkeypatch.setattr(inventory, "RequestDeadline", lambda stub, seconds: (
        allowed.append(seconds), deadline(stub, seconds))[1])
    monkeypatch.setattr(inventory, "read_inventory", failing(KeyError("x")))
    await sync(monkeypatch, FakeVCenter(), TAIL)
    assert allowed == [5.0]


async def test_a_failure_returned_by_the_save_keeps_what_was_saved(center, monkeypatch):
    async def persist(*args: Any) -> Exception:
        await save_hosts(*args)
        return TailMissing()

    await sync(monkeypatch, FakeVCenter(), replace(TAIL, persist=persist))
    status = (await stored(center)).status
    assert status.state_pnic_object_count == 2
    assert status.state_pnic_last_error == "TailMissing: collector execution failed"


async def test_mock_mode_saves_the_mock_of_a_tail_read(center, monkeypatch):
    await sync(monkeypatch, None, TAIL, mock_mode=True)
    status = (await stored(center)).status
    assert status.state_pnic_object_count == 1 and status.state_pnic_last_error is None


def raise_after_the_deadline(fault: Exception, deadline: float) -> None:
    for _ in range(6000):
        if inventory.monotonic() > deadline:
            raise fault
        Event().wait(0.01)


def raise_in_a_cleanup_cut_by_the_deadline(fault: Exception, deadline: float) -> None:
    try:
        raise fault
    finally:
        raise TimeoutError


def raise_at_once(fault: Exception, deadline: float) -> None:
    raise fault


@pytest.mark.parametrize(
    "fail", [raise_at_once, raise_after_the_deadline, raise_in_a_cleanup_cut_by_the_deadline],
    ids=lambda fail: fail.__name__)
async def test_logs_name_the_fault_but_never_its_contents(center, monkeypatch, caplog, fail):
    """fault の本文・対象・権限の名前は、ホスト名や moid を含むので、型の名前だけを残す。"""
    fault = vim.fault.NoPermission(
        msg="secret-message", object=vim.HostSystem("host-77", None), privilegeId="Secret.Privilege")
    monkeypatch.setattr(inventory, "_TAIL_READ_FRACTION", 0.001)
    caplog.set_level("DEBUG")
    await sync(monkeypatch, FakeVCenter(), replace(TAIL, read=lambda *args: fail(fault, args[-1])))
    assert "vim.fault.NoPermission" in caplog.text
    for secret in ("secret-message", "host-77", "Secret.Privilege"):
        assert secret not in caplog.text
    recorded = "vim.fault.NoPermission" if fail is raise_at_once else "TailTimeout"
    assert (await stored(center)).status.state_pnic_last_error == f"{recorded}: collector execution failed"


async def test_the_wait_for_the_disconnect_does_not_hold_the_vcenter_lock(center, monkeypatch):
    """ロックを持ったまま待つと、ストレージのジョブの保存（``save_under_lock``）がその分だけ遅れる。"""
    held, wait = [], inventory._wait_for_disconnect

    async def spy(future: Any) -> None:
        held.append(inventory._locks[center.id].locked())
        await wait(future)

    monkeypatch.setattr(inventory, "_wait_for_disconnect", spy)
    await sync(monkeypatch, FakeVCenter(), TAIL)
    assert held == [False]


async def test_an_aborted_tail_read_does_not_skip_the_next_one(center, monkeypatch):
    seen: list[str] = []
    aborted = replace(TAIL, read=failing(SystemExit()))
    following = replace(TAIL, read=lambda *args: seen.append("read") or ["host-1"])
    vcenter = FakeVCenter()
    await sync(monkeypatch, vcenter, aborted, following)
    status = (await stored(center)).status
    assert seen == ["read"] and status.state_pnic_object_count == 1
    assert status.state_pnic_last_error == "TailMissing: collector execution failed"
    assert vcenter.names()[-1] == "Logout"


async def test_the_reader_thread_never_leaves_a_tail_read_unanswered(center, monkeypatch):
    monkeypatch.setattr(inventory, "_log_host_read", failing(RuntimeError("x")))
    await sync(monkeypatch, FakeVCenter(), TAIL)
    status = (await stored(center)).status
    assert status.state_pnic_last_error == "TailMissing: collector execution failed"
    assert (status.state_last_error, status.config_last_error) == (None, None)


async def test_base_states_without_any_object_are_not_zero_connected_hosts(center, monkeypatch):
    seen: list[Any] = []
    spy = replace(TAIL, read=lambda content, observation, hosts, deadline: seen.append(hosts) or [])
    vcenter = FakeVCenter()
    vcenter.values = {(moid, "runtime.connectionState"): "disconnected" for moid in vcenter.hosts}
    await sync(monkeypatch, vcenter, spy)
    # 関係では見えたのに基本の状態が 0 件の回は、状態も失敗になる。接続中のホストが 0 台とは区別する。
    vcenter.on_request["overallStatus"] = lambda moids: Obj(token=None, objects=[])
    await sync(monkeypatch, vcenter, spy)
    assert seen == [[], None]
    assert (await stored(center)).status.state_last_error.startswith("EntityStateReadMissing")


async def test_a_failed_preparation_is_a_failure_of_that_tail_read_only(center, monkeypatch, caplog):
    """用意（D1b は保存済みの行を DB から読む）が失敗しても、同期とほかの読み取りは続く。"""
    prepared: list[Any] = []

    async def broken(settings: Any, vcenter_id: Any) -> Any:
        raise LookupError

    async def disabled(settings: Any, vcenter_id: Any) -> Any:
        return None

    async def ready(settings: Any, vcenter_id: Any) -> Any:
        prepared.append(vcenter_id)
        return replace(TAIL, persist=save_nothing)

    async def save_nothing(*args: Any) -> None:
        prepared.append("saved")

    monkeypatch.setattr(
        inventory, "_TAIL_SOURCES", {"state_pnic": broken, "disabled": disabled, "no_such_column": ready})
    await run([FakeVCenter()], monkeypatch)
    await join_reader()
    status = (await stored(center)).status
    assert status.state_pnic_last_error == "LookupError: collector execution failed"
    assert (status.last_error, status.state_last_error, status.config_last_error) == (None,) * 3
    assert prepared == [center.id, "saved"]
    # 列の無い接頭辞の失敗は、黙って消えずにログに残る。
    await inventory.record_entity_state_failure(
        require_settings(), center.id, LookupError(), prefix="no_such_column")
    assert "inventory no_such_column failure record failed" in caplog.text


def test_every_tail_source_has_its_result_columns():
    assert list(inventory._TAIL_SOURCES) == ["state_pnic", "config_dvs"]
    for prefix in inventory._TAIL_SOURCES:
        assert {f"{prefix}_last_failure_at", f"{prefix}_last_error"} <= set(InventorySyncState.__table__.columns.keys())


# --- 締め切り（127.0.0.1 の受け側と、pyVmomi の本物の接続の経路） ---


class Receiver:
    """応答の仕方の悪い受け側。``silent`` は何も返さず、ほかは終わらない応答を少しずつ送り続ける。

    ``dribble-status`` は最初の行、``dribble-body`` は本文、``dribble-tls`` は TLS の握手の途中で遅くなる。
    """

    def __init__(self, mode: str, context: ssl.SSLContext | None) -> None:
        self.mode, self.context = mode, context
        self.closed = Event()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with suppress(OSError):
            while True:
                conn, _ = self.server.accept()
                Thread(target=self._answer, args=(conn,), daemon=True).start()

    def _answer(self, conn: Any) -> None:
        with suppress(OSError):
            if self.mode == "dribble-tls":
                conn.recv(65536)
                # 長さ 16 KB の握手のレコードの、頭だけを送って続きを遅らせる。
                conn.sendall(b"\x16\x03\x03\x40\x00\x02\x00\x3f\xfc")
            elif self.context is not None:
                conn = self.context.wrap_socket(conn, server_side=True)
            if self.mode != "dribble-tls":
                conn.recv(65536)
            if self.mode == "dribble-body":
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/xml\r\n\r\n<")
            while not self.closed.wait(0.02):
                if self.mode != "silent":
                    conn.sendall(b"a")
        conn.close()

    def close(self) -> None:
        self.closed.set()
        self.server.close()


@pytest.fixture(scope="module")
def tls(tmp_path_factory) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """自己署名の証明書の、受け側と、検証しないつなぐ側の設定。"""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "vc.example")])
    now = utcnow()
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256()))
    path = tmp_path_factory.mktemp("tls") / "server.pem"
    path.write_bytes(certificate.public_bytes(Encoding.PEM) + key.private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(path)
    return server, build_ssl_context(verify_ssl=False)


@pytest.fixture
def receiver(request, monkeypatch, tls):
    scheme, mode = request.param.split(":")
    # 共通の DNS の差し替え（conftest）は 127.0.0.1 も別の宛先にするので、ここでは元に戻す。
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    found = Receiver(mode, tls[0] if scheme == "https" else None)
    found.fake = lambda: FakeVCenter(timeout=600, port=found.port, context=tls[1] if scheme == "https" else None)
    yield found
    found.close()


SLOW = ["http:silent", "http:dribble-status", "http:dribble-body", "https:silent", "https:dribble-tls",
        "https:dribble-status", "https:dribble-body"]


@pytest.mark.needs_loopback
@pytest.mark.parametrize("receiver", SLOW, indirect=True)
async def test_a_request_and_its_cleanup_end_at_one_deadline(receiver, monkeypatch):
    """締め切りは要求ごとではなく全体にかかる。過ぎた後の要求は、接続を開かずに時間切れになる。

    pyVmomi の中の作り（``scheme`` で接続を開く、``DropConnections``）に頼るので、版が上がって効かなくなると、
    この試験が 60 秒で落ちる。
    """
    vcenter = receiver.fake()
    vcenter.wire = True
    scheme, opened, connect = vcenter.scheme, [], socket.create_connection
    monkeypatch.setattr(socket, "create_connection", lambda *args: opened.append(args) or connect(*args))
    looked_up: list[Any] = []
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args, **kw: looked_up.append(args) or REAL_GETADDRINFO(*args, **kw))

    def ask() -> None:
        with RequestDeadline(vcenter, 0.5):
            try:
                vim.ServiceInstance("ServiceInstance", vcenter).CurrentTime()
            finally:
                # つなぐ途中の接続は切れないので、つなぐ時間切れ自体を残りの時間にする。
                assert len(opened) == 1 and 0 < opened[0][1] <= 0.5
                opened.clear()
                looked_up.clear()
                for _ in range(3):  # 失敗の後の片付けの要求（View の破棄など）
                    with pytest.raises(TimeoutError):
                        vim.ServiceInstance("ServiceInstance", vcenter).CurrentTime()

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(asyncio.to_thread(ask), 60)
    # 途中で止められないホスト名の問い合わせも、締め切りの後には始めない。
    assert opened == [] and looked_up == []
    # 抜けた後は、元の開き方と時間切れに戻り、溜めた接続も残らない。
    assert vcenter.scheme is scheme and vcenter.schemeArgs["timeout"] == 600 and vcenter.pool == []


@pytest.mark.parametrize("seconds", [0, -1])
def test_no_time_left_is_a_plain_timeout(seconds):
    vcenter = FakeVCenter()
    vcenter.wire = True
    with pytest.raises(TimeoutError) as caught, RequestDeadline(vcenter, seconds):
        vim.ServiceInstance("ServiceInstance", vcenter).CurrentTime()
    assert caught.type is TimeoutError


def test_connections_kept_from_before_are_not_used_under_the_deadline():
    """溜めてある接続は元の長い時間切れを持ち、締め切りでも切れないので、使わずに閉じる。"""
    vcenter, kept = FakeVCenter(), Mock()
    vcenter.pool = [(kept, 0)]
    with RequestDeadline(vcenter, 60):
        assert vcenter.pool == []
    kept.close.assert_called_once_with()


def test_a_connection_that_cannot_be_copied_is_closed(monkeypatch):
    opened = Mock()
    opened.dup.side_effect = OSError("too many open files")
    monkeypatch.setattr(socket, "create_connection", lambda *args: opened)
    vcenter = FakeVCenter()
    vcenter.wire = True
    with pytest.raises(OSError, match="too many open files"), RequestDeadline(vcenter, 60):
        vim.ServiceInstance("ServiceInstance", vcenter).CurrentTime()
    opened.close.assert_called_once_with()


def test_errors_before_the_deadline_are_left_as_they_are():
    with pytest.raises(KeyError), RequestDeadline(FakeVCenter(), 60):
        raise KeyError


@pytest.mark.needs_loopback
@pytest.mark.parametrize("phase", ["tail-read", "disconnect"])
@pytest.mark.parametrize("receiver", ["http:dribble-body", "https:dribble-body"], indirect=True)
async def test_slow_answers_never_cost_another_vcenter_its_records(center, monkeypatch, caplog, receiver, phase):
    """遅く届き続ける応答でもスレッドが残らず、同じ回の別の vCenter も、次の回も、状態を失わない。"""
    async with session_scope() as session:
        others = [VCenter(name=f"vd-{i}", host="vc.example", username="u", password="p") for i in (1, 2)]
        session.add_all(others)
    vcenters = [receiver.fake() for _ in range(6)]

    def read(content: Any, observation: Any, hosts: Any, deadline: float) -> Any:
        content.propertyCollector._stub.wire = True
        if phase == "tail-read":
            return read_hosts(content, observation, hosts, deadline)
        return ["host-1"]

    use_tails(monkeypatch, replace(TAIL, read=read))
    monkeypatch.setattr(inventory, "_TAIL_READ_FRACTION", 0.01)
    monkeypatch.setattr(inventory, "_TAIL_DISCONNECT_SECONDS", 1.5)
    # 読み取りの枠は 2 つで、vCenter は 3 台。締め切りが効かなければ、T（50 秒）まで待って落ちる。
    settings = {"inventory_sync_timeout_seconds": 50}
    for vcenter_set in (vcenters[:3], vcenters[3:]):
        await run(vcenter_set, monkeypatch, **settings)
        for row in (center, *others):
            status = (await stored(row)).status
            assert (status.last_error, status.state_last_error, status.config_last_error) == (None,) * 3
            assert status.state_last_success_at is not None
            assert status.state_pnic_last_error == (
                "TailTimeout: collector execution failed" if phase == "tail-read" else None)
    await join_reader()
    # pyVim の Disconnect は中の例外を捨てるので、切れたログアウトは警告で分かるようにする。
    for row in (center, *others):
        assert caplog.text.count(
            f"inventory disconnect timed out vcenter_id={row.id} limit_seconds=1.5") == 2
    assert not any(future.thread.is_alive() for future in inventory._reads.values())
