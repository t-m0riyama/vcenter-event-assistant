"""物理 NIC のリンクの記録（``host.pnic``）を、同期の本体を通して試験する（Issue #567 の PR C1b）。

規則の正本は ``docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md`` の 2.4・2.6。接続の送受信だけを偽の
vCenter（``tests/fixtures/fake_vcenter.py``）に替え、読み取り・スレッド・待ち合わせ・保存は本体のコードを通す。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import datetime, timezone
from http.client import HTTPException
from threading import Event
from types import SimpleNamespace as Obj
from typing import Any
from xml.parsers.expat import ExpatError

import pytest
from pyVmomi import vim, vmodl
from sqlalchemy import select, update

from tests.fixtures.fake_vcenter import BASE_PATHS_BEFORE, REQUESTS_BEFORE, FakeVCenter
from tests.fixtures.pnic_samples import link, pnic, pnic_array, value
from vcenter_event_assistant.db.models import (
    InventoryConfigState,
    InventoryEntityState,
    InventoryEntityStateChange,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.collectors import entity_state, inventory_config
from vcenter_event_assistant.collectors import pnic_state as collector
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services import pnic_state as service
from vcenter_event_assistant.services.entity_state_views import get_entity_states
from vcenter_event_assistant.settings_binding import require_settings

both_databases = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
PNIC = "config.network.pnic"
TIMEOUT_TEXT = "PnicReadTimeout: 物理 NIC の読み取りの時間が足りませんでした。"
MISSING_TEXT = "PnicReadMissing: 物理 NIC の値を 1 台も読めませんでした。"


@pytest.fixture
async def center(monkeypatch):
    monkeypatch.setattr(inventory, "_reads", {})
    monkeypatch.setattr(inventory, "_reads_closed", False)
    async with session_scope() as session:
        row = VCenter(name="vc", host="vc.example", username="u", password="p")
        session.add(row)
    return row


def fixed_clock(monkeypatch) -> list[float]:
    """同期と読み取りのすべてが見る時計を、1 つの値に差し替える。"""
    now = [7.0]
    for module in (inventory, collector, entity_state, inventory_config):
        monkeypatch.setattr(module, "monotonic", lambda: now[0])
    return now


async def sync(monkeypatch, vcenter: Any, *, pnic_enabled: bool = True, **settings: Any) -> None:
    monkeypatch.setattr(
        inventory, "connect_vcenter", lambda **_: vim.ServiceInstance("ServiceInstance", vcenter)
    )
    await inventory.sync_inventory(require_settings().model_copy(
        update={"inventory_state_pnic_enabled": pnic_enabled, **settings}
    ))
    for future in tuple(inventory._reads.values()):
        await asyncio.to_thread(future.thread.join, 60)


async def stored(center: VCenter) -> Any:
    async with session_scope() as session:
        rows = list(await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)))
        changes = await session.scalars(
            select(InventoryEntityStateChange).where(InventoryEntityStateChange.vcenter_id == center.id)
            .order_by(InventoryEntityStateChange.id))
        config = await session.scalars(
            select(InventoryConfigState).where(InventoryConfigState.vcenter_id == center.id))
        return Obj(
            pnic={(row.moid, row.element): row for row in rows if row.key == "host.pnic"},
            base={(row.moid, row.key, row.element): row for row in rows if row.key != "host.pnic"},
            changes=[row for row in changes if row.key == "host.pnic"],
            config={(row.moid, row.category): row.verified_at for row in config},
            status=await session.get(InventorySyncState, center.id),
        )


async def shown(center: VCenter, moid: str = "host-1") -> Any:
    """API が ``key=host.pnic`` で返すもの。"""
    settings = require_settings().model_copy(update={
        "scheduler_enabled": True, "inventory_sync_enabled": True, "inventory_state_pnic_enabled": True})
    async with session_scope() as session:
        return await get_entity_states(session, settings, vcenter_id=center.id, moid=moid, key="host.pnic")


def set_nics(vcenter: FakeVCenter, nics: dict[str, list[Any]]) -> None:
    """ホストごとの物理 NIC。渡さなかったホストは、propSet に値が無い。"""
    vcenter.values = {(moid, PNIC): pnic_array(found) for moid, found in nics.items()}


def one_nic(vcenter: FakeVCenter, now: Any, **kwargs: Any) -> None:
    set_nics(vcenter, {moid: [pnic(now=now, **kwargs)] for moid in vcenter.hosts})


def pnic_requests(vcenter: FakeVCenter) -> int:
    return sum(PNIC in paths for _, paths, _ in vcenter.calls)


def columns(status: Any, *prefixes: str) -> dict[str, Any]:
    """成否の列。時刻は、入っているかだけを比べる。"""
    return {
        name: isinstance(found, datetime) or found
        for name in status.__table__.columns.keys()
        if name.startswith(prefixes) and not name.startswith("state_pnic_")
        for found in [getattr(status, name)]
    }


async def test_disabled_sync_sends_the_same_requests_as_before(center, monkeypatch):
    vcenter = FakeVCenter()
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    before = await stored(center)
    vcenter.calls.clear()
    vcenter.dropped.clear()
    assert type(require_settings()).model_fields["inventory_state_pnic_enabled"].default is False
    await sync(monkeypatch, vcenter, pnic_enabled=False)
    after = await stored(center)
    assert vcenter.names() == REQUESTS_BEFORE
    assert vcenter.calls[5][1] == BASE_PATHS_BEFORE
    # 接続を閉じるのは切断のときの 1 回だけで、時間切れは変えない。
    assert vcenter.dropped == [300]
    # 無効の間は、行も成否の列もそのまま残る。
    assert after.pnic.keys() == before.pnic.keys() == {("host-1", "vmnic0"), ("host-2", "vmnic0")}
    assert after.pnic["host-1", "vmnic0"].verified_at == before.pnic["host-1", "vmnic0"].verified_at
    assert after.status.state_pnic_last_success_at == before.status.state_pnic_last_success_at


async def test_enabling_adds_one_request_after_every_other_read(center, monkeypatch):
    seen: dict[bool, Any] = {}
    fixed_clock(monkeypatch)
    limits: list[tuple[str, float]] = []
    log = inventory._log_host_read
    monkeypatch.setattr(inventory, "_log_host_read", lambda vc, read, started, limit, outcome: (
        limits.append((read.name, limit)), log(vc, read, started, limit, outcome)))
    for enabled in (False, True):
        vcenter = FakeVCenter()
        one_nic(vcenter, link(10_000))
        limits.clear()
        await sync(monkeypatch, vcenter, pnic_enabled=enabled)
        saved = await stored(center)
        assert bool(saved.pnic) is enabled
        assert enabled or {found for name, found in vars(saved.status).items() if name.startswith("state_pnic_")} == {None}
        seen[enabled] = ([xml for _, paths, xml in vcenter.calls if PNIC not in paths], list(limits))
    # ほかの要求の XML も、センサーなどに渡す時間の上限も同じ。
    assert seen[True] == seen[False] and len(seen[True][1]) == 4
    assert vcenter.names() == [*REQUESTS_BEFORE[:-2], f"RetrievePropertiesEx {PNIC}", *REQUESTS_BEFORE[-2:]]


def assert_other_records_are_fresh(first: Any, after: Any) -> None:
    """② のほかの記録が、2 回目（VM の電源が切れた）に新しくなり、成否の列が ② の読めた 1 回目と変わらない。"""
    # 基本の状態は新しい値になり、どのキーも構成も読み直されている。
    assert after.base["vm-1", "vm.power", ""].value == {"power_state": "poweredOff"}
    assert {"host.sensor", "host.certificate", "vcenter.license", "host.time"} <= {key for _, key, _ in after.base}
    assert after.base.keys() == first.base.keys() and after.config.keys() == first.config.keys()
    assert all(row.verified_at > first.base[key].verified_at for key, row in after.base.items())
    assert all(at > first.config[key] for key, at in after.config.items())
    # state_* と config_* の成否は、② が読めた回と同じ（警告の文も同じ）。
    assert columns(after.status, "state_", "config_") == columns(first.status, "state_", "config_")
    assert after.status.state_last_error is None and after.status.config_last_error is None


def failing(error: Exception) -> Callable[..., Any]:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise error

    return fail


@pytest.mark.parametrize(
    ("where", "fail", "text"),
    [
        pytest.param("response", failing(vmodl.query.InvalidProperty(name="pnic")),
                     "vmodl.query.InvalidProperty: collector execution failed", id="rejected"),
        pytest.param("request", failing(TypeError("x")), "TypeError: collector execution failed", id="serialize"),
        pytest.param("response", failing(TimeoutError()), TIMEOUT_TEXT, id="socket-timeout"),
        pytest.param("response", failing(ConnectionResetError()),
                     "ConnectionResetError: collector execution failed", id="connection-reset"),
        pytest.param("response", failing(HTTPException("502")), "HTTPException: collector execution failed",
                     id="http-error"),
        pytest.param("response", failing(vim.fault.NotAuthenticated()),
                     "vim.fault.NotAuthenticated: collector execution failed", id="session-lost"),
        pytest.param("response", failing(TypeError("x")), "TypeError: collector execution failed",
                     id="type-error-in-response"),
        pytest.param("response", failing(KeyError("x")), "KeyError: collector execution failed",
                     id="key-error-in-response"),
        pytest.param("response", failing(ExpatError("x")), "ExpatError: collector execution failed",
                     id="broken-xml"),
        pytest.param("response", lambda moids: Obj(), "AttributeError: collector execution failed",
                     id="response-of-another-shape"),
        pytest.param("save", failing(RuntimeError("x")), "RuntimeError: collector execution failed", id="save"),
    ],
)
@both_databases
async def test_any_pnic_failure_keeps_every_other_record(incident_db, center, monkeypatch, where, fail, text):
    """② がどう失敗しても、その回の基本の状態・センサー・証明書・ライセンス・時刻・構成を失わない（2.4）。"""
    vcenter = FakeVCenter()
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    first = await stored(center)
    assert first.status.state_pnic_last_error is None and len(first.pnic) == 2

    vcenter.power = "poweredOff"
    one_nic(vcenter, link(1_000))
    if where == "response":
        vcenter.on_request[PNIC] = fail
    elif where == "request":
        # 要求の組み立ての失敗（配列にタプルを渡すなど）は、送る前の例外になる。
        monkeypatch.setattr(entity_state, "property_spec", lambda kind, paths, make=entity_state.property_spec: (
            fail() if tuple(paths) == (PNIC,) else make(kind, paths)))
    else:
        async def save(*args: Any, apply: Any = service.apply_entity_states, **kwargs: Any) -> Any:
            await apply(*args, **kwargs)
            fail()

        monkeypatch.setattr(service, "apply_entity_states", save)
    await sync(monkeypatch, vcenter)
    after = await stored(center)

    assert_other_records_are_fresh(first, after)
    # ② の行は前回のまま。変化も removed も無く、失敗は自分の列だけに残る。
    assert {key: (row.value, row.verified_at) for key, row in after.pnic.items()} == {
        key: (row.value, row.verified_at) for key, row in first.pnic.items()}
    assert after.changes == []
    assert after.status.state_pnic_last_error == text
    assert after.status.state_pnic_last_failure_at > after.status.state_pnic_last_success_at
    assert after.status.state_pnic_last_success_at == first.status.state_pnic_last_success_at


@both_databases
async def test_stalled_pnic_read_leaves_the_other_records_saved_first(incident_db, center, monkeypatch):
    """② の応答が返らないまま期限が来る。基本の状態と構成は、その前に保存されている。"""
    vcenter = FakeVCenter()
    entered, release, now = Event(), Event(), fixed_clock(monkeypatch)

    def stall(moids: list[str]) -> None:
        entered.set()
        release.wait(60)

    vcenter.on_request[PNIC] = stall
    saved_first: list[Any] = []
    wait = inventory._wait_for_state

    async def wait_after_the_deadline(future: Any, expires: float, *error: Any) -> Any:
        if error:
            assert await asyncio.to_thread(entered.wait, 60)
            saved_first.append(await stored(center))
            now[0] = expires
        return await wait(future, expires, *error)

    monkeypatch.setattr(inventory, "_wait_for_state", wait_after_the_deadline)
    monkeypatch.setattr(inventory, "_TAIL_DISCONNECT_SECONDS", 0.1)
    settings = require_settings().model_copy(update={"inventory_state_pnic_enabled": True})
    monkeypatch.setattr(
        inventory, "connect_vcenter", lambda **_: vim.ServiceInstance("ServiceInstance", vcenter))
    try:
        await asyncio.wait_for(inventory.sync_inventory(settings), 60)
        (during,) = saved_first
        assert ("vm-1", "vm.power", "") in during.base and ("host-1", "host.time", "") in during.base
        assert during.config and during.status.state_last_success_at and during.status.config_last_success_at
        assert not release.is_set() and inventory._reads[center.id].thread.is_alive()
        after = await stored(center)
        assert after.status.state_pnic_last_error == TIMEOUT_TEXT
        assert after.status.state_last_error is None and after.status.config_last_error is None
    finally:
        release.set()
        for future in tuple(inventory._reads.values()):
            await asyncio.to_thread(future.thread.join, 60)


@pytest.mark.parametrize(
    ("fail", "requested", "updated", "reason"),
    [
        pytest.param(failing(KeyError("x")), 3, {"host-1", "host-3"}, "KeyError", id="broken-batch-is-skipped"),
        pytest.param(failing(ConnectionResetError()), 2, {"host-1"}, "ConnectionResetError",
                     id="lost-connection-stops"),
        pytest.param(failing(vmodl.query.InvalidProperty()), 2, {"host-1"}, "InvalidProperty",
                     id="rejection-stops"),
        pytest.param(failing(HTTPException("502")), 2, {"host-1"}, "HTTPException", id="http-error-stops"),
        pytest.param(failing(vim.fault.NotAuthenticated()), 2, {"host-1"}, "NotAuthenticated",
                     id="lost-session-stops"),
        pytest.param("late", 2, {"host-1", "host-2"}, "PnicReadTimeout", id="slow-response-uses-up-the-time"),
        pytest.param("cut", 2, {"host-1"}, "PnicReadTimeout", id="large-response-is-cut-at-the-deadline"),
    ],
)
async def test_readable_batches_are_saved(center, monkeypatch, fail, requested, updated, reason):
    monkeypatch.setattr(collector, "PNIC_BATCH_SIZE", 1)
    now = fixed_clock(monkeypatch)
    vcenter = FakeVCenter(3)
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    first = await stored(center)
    vcenter.power = "poweredOff"
    one_nic(vcenter, link(1_000))

    def second(moids: list[str]) -> Any:
        if fail == "late":
            now[0] += 20  # 上限は 0.1T の 30 秒。2 組目の応答を受け取る間に過ぎる。
            return None
        if moids != ["host-2"]:
            return None
        if fail == "cut":
            now[0] += 30  # 上限で切られた接続の例外は、形がさまざまである。
            raise ExpatError("no element found")
        return fail()

    vcenter.on_request[PNIC] = second
    before = pnic_requests(vcenter)
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert_other_records_are_fresh(first, after)
    assert pnic_requests(vcenter) - before == requested
    assert {moid for (moid, _), row in after.pnic.items() if row.value["speed_mb"] == 1_000} == updated
    assert len(after.pnic) == 3 and {change.kind for change in after.changes} == {"change"}
    # 読めなかったホストの値は、API で「前回の値のまま」と分かる。
    assert {moid for moid in vcenter.hosts for item in (await shown(center, moid)).items
            if not item.carried_over} == updated
    assert after.status.state_pnic_object_count == len(updated)
    assert after.status.state_pnic_last_warning_at == after.status.state_pnic_last_success_at
    assert after.status.state_pnic_last_error is None
    assert after.status.state_pnic_last_warning == (
        f"物理 NIC を読めなかったホストが {3 - len(updated)} 台あり、前回の値を引き継ぎました（{reason}）。")


async def test_one_undecodable_host_does_not_cost_the_others_in_a_small_environment(center, monkeypatch, caplog):
    """100 台以下の環境は 1 組なので、1 台の異常で毎回すべてを失わないようにする。理由は型の名前だけを残す。"""
    vcenter = FakeVCenter(5)
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    first = await stored(center)
    vcenter.power = "poweredOff"
    one_nic(vcenter, link(1_000))
    fault = vmodl.fault.SystemError(msg="secret-message", reason="esx-secret host-4")
    vcenter.on_request[PNIC] = lambda moids: failing(fault)() if "host-4" in moids else None
    caplog.set_level("DEBUG")
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert_other_records_are_fresh(first, after)
    assert {moid: row.value["speed_mb"] for (moid, _), row in after.pnic.items()} == {
        "host-1": 1_000, "host-2": 1_000, "host-3": 1_000, "host-4": 10_000, "host-5": 1_000}
    assert after.status.state_pnic_last_error is None
    assert after.status.state_pnic_last_warning == (
        "物理 NIC を読めなかったホストが 1 台あり、前回の値を引き継ぎました（SystemError）。")
    assert "secret" not in caplog.text


async def test_no_time_left_is_a_pnic_failure_without_a_request(center, monkeypatch):
    now = fixed_clock(monkeypatch)
    monkeypatch.setattr(inventory, "_log_host_read", lambda *args: now.__setitem__(0, 7 + 285.0))
    vcenter = FakeVCenter()
    await sync(monkeypatch, vcenter, inventory_sync_timeout_seconds=300)
    after = await stored(center)
    assert pnic_requests(vcenter) == 0
    assert after.status.state_pnic_last_error == TIMEOUT_TEXT
    assert after.status.state_last_error is None and after.status.config_last_error is None


async def test_failed_relations_or_base_states_are_recorded_as_pnic_failures(center, monkeypatch):
    vcenter = FakeVCenter()
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    vcenter.on_request["overallStatus"] = failing(vmodl.fault.SystemError())
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert pnic_requests(vcenter) == 1 and len(after.pnic) == 2
    assert after.status.state_pnic_last_error == MISSING_TEXT
    monkeypatch.setattr(inventory, "read_inventory", failing(RuntimeError("x")))
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert after.status.state_pnic_last_error == after.status.last_error
    assert after.status.last_error == "RuntimeError: collector execution failed"


async def test_hosts_that_are_all_disconnected_are_carried_over_without_a_failure(center, monkeypatch):
    vcenter = FakeVCenter()
    vcenter.disconnected = set(vcenter.hosts)
    await sync(monkeypatch, vcenter)
    # 1 度も読めていない間は「まだ読めていない」のまま。
    status = (await stored(center)).status
    assert (status.state_pnic_last_started_at, status.state_pnic_last_success_at, status.state_pnic_last_error) == (
        None, None, None)
    vcenter.disconnected = set()
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    before = await stored(center)
    vcenter.disconnected = set(vcenter.hosts)
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert pnic_requests(vcenter) == 1 and len(after.pnic) == 2 and after.changes == []
    # 読めた時刻は進めない。前回の値のままだと分かる（verified_at が、最後の読み始めより前になる）。
    assert after.status.state_pnic_last_success_at == before.status.state_pnic_last_success_at
    assert after.pnic["host-1", "vmnic0"].verified_at == before.pnic["host-1", "vmnic0"].verified_at
    assert after.status.state_pnic_last_started_at > after.pnic["host-1", "vmnic0"].verified_at


@both_databases
async def test_link_changes_are_recorded_with_old_and_new_values(incident_db, center, monkeypatch):
    vcenter = FakeVCenter(1)
    seen = []
    for now, extra in (
        (link(10_000), {}),
        (link(10_000), {"configured": link(10_000), "valid": (link(25_000),)}),  # 比べない項目だけ
        (link(1_000), {}), (link(1_000, False), {}), (None, {}), (link(1_000), {}),
    ):
        one_nic(vcenter, now, **extra)
        await sync(monkeypatch, vcenter)
        saved = await stored(center)
        seen.append((len(saved.changes), saved.pnic["host-1", "vmnic0"].value))
    assert seen == [
        (0, value(10_000)),
        (0, value(10_000, configured_speed_mb=10_000, configured_duplex=True, max_speed_mb=25_000)),
        (1, value(1_000)), (2, value(1_000, False)), (3, value(None)), (4, value(1_000)),
    ]
    change = saved.changes[0]
    assert (change.moid, change.entity_name, change.element, change.kind) == (
        "host-1", "name-host-1", "vmnic0", "change")
    # 受け入れ条件 2: 10,000 から 1,000 への変化が、前後の値を持つ 1 行になる。
    assert (json.loads(change.old_value)["speed_mb"], json.loads(change.new_value)["speed_mb"]) == (10_000, 1_000)
    assert saved.status.state_pnic_object_count == 1


@both_databases
async def test_only_hosts_and_nics_that_are_gone_lose_their_rows(incident_db, center, monkeypatch):
    vcenter = FakeVCenter(6)
    set_nics(vcenter, {moid: [pnic("vmnic0", link(10_000)), pnic("vmnic1")] for moid in vcenter.hosts})
    await sync(monkeypatch, vcenter)
    assert len((await stored(center)).pnic) == 12
    vcenter.disconnected = {"host-2"}
    # host-3 は値が無い、host-4 は空の配列、host-5 は装置名が無い。host-1 は vmnic1 が消えた。
    set_nics(vcenter, {"host-1": [pnic("vmnic0\x00", link(10_000))], "host-4": [], "host-5": [pnic("")],
                       "host-6": [pnic()]})
    vcenter.hosts.remove("host-6")
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert set(after.pnic) == {("host-1", "vmnic0"), *(
        (f"host-{index}", nic) for index in range(2, 6) for nic in ("vmnic0", "vmnic1"))}
    assert [(change.moid, change.element, change.kind) for change in after.changes] == [
        ("host-1", "vmnic1", "removed")]
    assert "3 台あり" in after.status.state_pnic_last_warning


@pytest.mark.parametrize("stored_uuid", ["another", None], ids=["replaced-vcenter", "columns-added-again"])
@both_databases
async def test_rows_of_another_vcenter_are_not_compared(incident_db, center, monkeypatch, stored_uuid):
    """vCenter の作り直しと、移行を戻してもう一度上げた後（列は空、行は残る）は、記録をやり直す。"""
    vcenter = FakeVCenter()
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    async with session_scope() as session:
        await session.execute(update(InventorySyncState).values(
            state_pnic_instance_uuid=stored_uuid, state_pnic_first_success_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    vcenter.hosts.pop()
    one_nic(vcenter, link(1_000))
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert after.changes == [] and set(after.pnic) == {("host-1", "vmnic0")}
    assert after.status.state_pnic_instance_uuid == "vc-1"
    assert after.status.state_pnic_first_success_at == after.status.state_pnic_last_success_at


@pytest.mark.parametrize("later", ["no-connected-host", "read-fails"])
@both_databases
async def test_a_replaced_vcenter_never_shows_the_old_links(incident_db, center, monkeypatch, later):
    """moid は作り直した vCenter でも同じになりうる。読めた回が来るまで、前の vCenter の速度を今の値にしない。"""
    vcenter = FakeVCenter()
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    assert [item.value["speed_mb"] for item in (await shown(center)).items] == [10_000]
    vcenter.uuid = "vc-2"
    if later == "no-connected-host":
        vcenter.disconnected = set(vcenter.hosts)
    else:
        vcenter.on_request[PNIC] = failing(vmodl.query.InvalidProperty())
    for _ in range(2):
        await sync(monkeypatch, vcenter)
        found = await shown(center)
        assert (found.status, found.items, found.first_success_at, found.last_started_at, found.last_success_at) == (
            "not_recorded", [], None, None, None)
        assert (found.last_failure_at is not None) is (later == "read-fails")
    # 読めたら、新しい vCenter の記録として始まる。
    vcenter.disconnected, vcenter.on_request = set(), {}
    one_nic(vcenter, link(1_000))
    await sync(monkeypatch, vcenter)
    found = await shown(center)
    assert (found.status, [item.value["speed_mb"] for item in found.items]) == ("ok", [1_000])
    assert found.first_success_at == found.last_success_at and (await stored(center)).changes == []


async def test_links_are_not_read_while_the_state_recording_is_disabled(center, monkeypatch):
    vcenter = FakeVCenter()
    await sync(monkeypatch, vcenter, inventory_state_enabled=False)
    status = (await stored(center)).status
    assert pnic_requests(vcenter) == 0 and status.state_pnic_last_error is None


async def test_a_mass_change_is_warned_and_the_success_time_never_goes_back(center, monkeypatch):
    vcenter = FakeVCenter(20)
    one_nic(vcenter, link(10_000))
    await sync(monkeypatch, vcenter)
    ahead = datetime(2099, 1, 1, tzinfo=timezone.utc)
    async with session_scope() as session:
        await session.execute(update(InventorySyncState).values(state_pnic_last_success_at=ahead))
    one_nic(vcenter, link(1_000))
    await sync(monkeypatch, vcenter)
    status = (await stored(center)).status
    assert status.state_pnic_last_warning == "host.pnic の状態が比較した 20 件のうち 20 件で変わりました。"
    assert status.state_pnic_last_success_at.replace(tzinfo=timezone.utc) == ahead


async def test_mock_mode_records_links_without_changes(center, monkeypatch):
    await sync(monkeypatch, None, mock_mode=True, pnic_enabled=False)
    assert (await stored(center)).pnic == {}
    for _ in range(2):
        await sync(monkeypatch, None, mock_mode=True)
    after = await stored(center)
    assert {row.value["link"] for row in after.pnic.values()} == {"up", "down"} and after.changes == []
