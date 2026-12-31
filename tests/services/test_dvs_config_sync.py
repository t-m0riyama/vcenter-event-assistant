"""分散スイッチの構成の記録を、同期の本体を通して試験する（Issue #567 の PR D1b）。

規則の正本は ``docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md`` の 2.1・2.3・2.6。接続の送受信だけを偽の
vCenter（``tests/fixtures/fake_vcenter.py``）に替え、読み取り・スレッド・待ち合わせ・保存は本体のコードを通す。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timezone
from http.client import HTTPException
from threading import Event
from types import SimpleNamespace as Obj
from typing import Any
from xml.parsers.expat import ExpatError

import pytest
from pyVmomi import vim, vmodl
from sqlalchemy import delete, select, update

from tests.fixtures.dvs_samples import order, setting, switch, teaming, text, unknown_vlan, vlan_id
from tests.fixtures.fake_vcenter import REQUESTS_BEFORE, FakeVCenter
from tests.fixtures.pnic_samples import link, pnic, pnic_array
from vcenter_event_assistant.collectors import entity_state, inventory_config, pnic_state
from vcenter_event_assistant.db.models import (
    InventoryConfigDiff,
    InventoryConfigState,
    InventoryEntityState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services import inventory_config as service
from vcenter_event_assistant.services.inventory_config_diffs import dvs_config_column
from vcenter_event_assistant.settings_binding import require_settings

both_databases = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
PATH = "config.defaultPortConfig"
DVS_REQUESTS = ["CreateContainerView", "RetrievePropertiesEx name", "Destroy"]
GONE = "DvsObjectsGone: 前回あった分散スイッチか分散ポートグループが 1 つも返りませんでした。"
TIMEOUT = "DvsReadTimeout: 分散スイッチの読み取りの時間が足りませんでした。"
DVS, PG1, PG2 = ("dvs-1", "dvs"), ("pg-1", "dvs_portgroup"), ("pg-2", "dvs_portgroup")


@pytest.fixture
async def center(monkeypatch):
    monkeypatch.setattr(inventory, "_reads", {})
    monkeypatch.setattr(inventory, "_reads_closed", False)
    async with session_scope() as session:
        row = VCenter(name="vc", host="vc.example", username="u", password="p")
        session.add(row)
    return row


def with_dvs() -> FakeVCenter:
    vcenter = FakeVCenter()
    vcenter.switches = {"dvs-1": switch()}
    vcenter.portgroups = {"pg-1": setting(False), "pg-2": setting(True)}
    return vcenter


def fixed_clock(monkeypatch) -> list[float]:
    now = [7.0]
    for module in (inventory, entity_state, inventory_config, pnic_state):
        monkeypatch.setattr(module, "monotonic", lambda: now[0])
    return now


async def sync(monkeypatch, vcenter: Any, *, dvs: bool = True, **settings: Any) -> None:
    monkeypatch.setattr(inventory, "connect_vcenter", lambda **_: vim.ServiceInstance("ServiceInstance", vcenter))
    await asyncio.wait_for(inventory.sync_inventory(require_settings().model_copy(
        update={"inventory_config_dvs_enabled": dvs, **settings})), 60)
    for future in tuple(inventory._reads.values()):
        await asyncio.to_thread(future.thread.join, 60)


async def stored(center: VCenter) -> Any:
    async with session_scope() as session:
        rows = {(row.moid, row.category): row for row in await session.scalars(
            select(InventoryConfigState).where(InventoryConfigState.vcenter_id == center.id))}
        diffs = list(await session.scalars(select(InventoryConfigDiff).order_by(InventoryConfigDiff.id)))
        return Obj(
            dvs={key: row for key, row in rows.items() if key[1].startswith("dvs")},
            config={key: row for key, row in rows.items() if not key[1].startswith("dvs")},
            diffs=diffs, status=await session.get(InventorySyncState, center.id))


def result(status: Any, *names: str) -> list[Any]:
    return [getattr(status, f"config_dvs_{name}") for name in names]


def other_columns(status: Any) -> dict[str, Any]:
    """① 以外の成否の列。時刻は、入っているかだけを比べる。"""
    return {name: isinstance(value, datetime) or value for name in status.__table__.columns.keys()
            if not name.startswith("config_dvs_") for value in [getattr(status, name)]}


def failing(error: Exception) -> Callable[..., Any]:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise error

    return fail


@pytest.mark.parametrize("pnic_enabled", [False, True], ids=["alone", "with-pnic"])
async def test_an_environment_without_dvs_costs_nothing(center, monkeypatch, pnic_enabled):
    """受け入れ条件 3: DVS の無い環境では、要求の列も中身も、ほかの読み取りの時間の上限も、接続の開き直しも同じ。"""
    fixed_clock(monkeypatch)
    limits: list[Any] = []
    monkeypatch.setattr(inventory, "_log_host_read", lambda vc, read, started, limit, outcome: limits.append(limit))
    read_pnics = inventory.read_host_pnics
    monkeypatch.setattr(inventory, "read_host_pnics", lambda *args, deadline: (
        limits.append(deadline), read_pnics(*args, deadline=deadline))[1])
    seen = []
    for dvs in (False, True):
        vcenter = FakeVCenter()
        vcenter.values = {(moid, "config.network.pnic"): pnic_array([pnic(now=link(1_000))]) for moid in vcenter.hosts}
        limits.clear()
        await sync(monkeypatch, vcenter, dvs=dvs, inventory_state_pnic_enabled=pnic_enabled)
        seen.append(([xml for *_, xml in vcenter.calls], list(limits), list(vcenter.dropped)))
    assert seen[0] == seen[1] and len(seen[0][1]) == 4 + pnic_enabled
    if not pnic_enabled:
        assert vcenter.names() == REQUESTS_BEFORE and vcenter.dropped == [300]
    status = (await stored(center)).status
    assert {value for name, value in vars(status).items() if name.startswith("config_dvs_")} == {None}


async def test_dvs_is_read_once_after_every_other_read(center, monkeypatch):
    vcenter = with_dvs()
    assert type(require_settings()).model_fields["inventory_config_dvs_enabled"].default is False
    await sync(monkeypatch, vcenter, dvs=False)
    assert vcenter.names() == REQUESTS_BEFORE and (await stored(center)).dvs == {}
    vcenter.calls.clear()
    await sync(monkeypatch, vcenter)
    before = await stored(center)
    assert vcenter.names() == [*REQUESTS_BEFORE[:-2], *DVS_REQUESTS, *REQUESTS_BEFORE[-2:]]
    assert before.dvs.keys() == {DVS, PG1, PG2} and result(before.status, "object_count") == [3]
    # 止めると要求を送らず、行も成否の列も残る。構成の保存も、分散スイッチの行を消さない。
    for settings in ({"dvs": False}, {"inventory_config_enabled": False}):
        vcenter.calls.clear()
        await sync(monkeypatch, vcenter, **settings)
        after = await stored(center)
        assert not any(PATH in paths for _, paths, _ in vcenter.calls)
        assert {key: row.verified_at for key, row in after.dvs.items()} == {
            key: row.verified_at for key, row in before.dvs.items()}
        assert after.status.config_dvs_last_success_at == before.status.config_dvs_last_success_at


@both_databases
async def test_vlan_and_teaming_changes_are_recorded_with_old_and_new_values(incident_db, center, monkeypatch):
    vcenter = with_dvs()
    await sync(monkeypatch, vcenter)
    first = await stored(center)
    assert first.diffs == [] and first.status.config_dvs_first_success_at == first.status.config_dvs_last_success_at
    vcenter.switches = {"dvs-1": switch(maxMtu=9000)}
    vcenter.portgroups["pg-1"] = setting(False, vlan=vlan_id(20), uplinkTeamingPolicy=teaming(
        policy=text("failover_explicit"), uplinkPortOrder=order(["Uplink 2"], ["Uplink 1"])))
    # 構成の読み取りが失敗した回にも、① は保存する。
    monkeypatch.setattr(inventory, "read_inventory_config", failing(RuntimeError("x")))
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert {(diff.moid, diff.entity_name, diff.attribute): (diff.old_value, diff.new_value) for diff in after.diffs} == {
        ("dvs-1", "name-dvs-1", "mtu"): ("1500", "9000"),
        ("pg-1", "name-pg-1", "vlan"): ('"10"', '"20"'),
        ("pg-1", "name-pg-1", "teaming_policy"): ('"loadbalance_srcid"', '"failover_explicit"'),
        ("pg-1", "name-pg-1", "active_uplinks"): ('["Uplink 1"]', '["Uplink 2"]'),
        ("pg-1", "name-pg-1", "standby_uplinks"): ('["Uplink 2"]', '["Uplink 1"]'),
    }
    assert after.status.config_last_error and result(after.status, "last_error", "last_warning") == [None, None]


@pytest.mark.parametrize(("where", "error", "recorded"), [
    pytest.param("response", vmodl.query.InvalidProperty(name="config"), "vmodl.query.InvalidProperty", id="rejected"),
    pytest.param("response", vim.fault.NoPermission(), "vim.fault.NoPermission", id="no-permission"),
    pytest.param("response", TimeoutError(), TIMEOUT, id="socket-timeout"),
    pytest.param("response", TypeError("x"), "TypeError", id="value-of-another-shape"),
    pytest.param("response", ConnectionResetError(), "ConnectionResetError", id="connection-reset"),
    pytest.param("response", HTTPException("502"), "HTTPException", id="http-error"),
    pytest.param("response", ExpatError("x"), "ExpatError", id="broken-xml"),
    pytest.param("response", vim.fault.NotAuthenticated(), "vim.fault.NotAuthenticated", id="session-lost"),
    pytest.param("save", RuntimeError("x"), "RuntimeError", id="save"),
])
@both_databases
async def test_a_dvs_failure_keeps_every_other_record(incident_db, center, monkeypatch, where, error, recorded):
    vcenter = with_dvs()
    await sync(monkeypatch, vcenter)
    first = await stored(center)
    vcenter.portgroups["pg-1"] = setting(False, vlan=vlan_id(20))
    with monkeypatch.context() as broken:
        if where == "response":
            vcenter.on_request[PATH] = failing(error)
        else:
            async def save(*args: Any, real: Any = service._save_values, **kwargs: Any) -> Any:
                saved = await real(*args, **kwargs)
                if "dvs" in args[3]:
                    raise error
                return saved

            broken.setattr(service, "_save_values", save)
        await sync(broken, vcenter)
    after = await stored(center)
    assert after.config.keys() == first.config.keys()
    assert all(row.verified_at > first.config[key].verified_at for key, row in after.config.items())
    assert other_columns(after.status) == other_columns(first.status)
    assert {key: (row.value, row.verified_at) for key, row in after.dvs.items()} == {
        key: (row.value, row.verified_at) for key, row in first.dvs.items()}
    assert after.diffs == [] and after.status.config_dvs_last_error.startswith(recorded)
    assert result(after.status, "last_success_at") == result(first.status, "last_success_at")
    # 次に読めた回の差分の幅は、失敗の前に確かめた時刻から始まる。
    vcenter.on_request = {}
    await sync(monkeypatch, vcenter)
    (diff,) = (await stored(center)).diffs
    assert (diff.attribute, diff.changed_after) == ("vlan", first.dvs[PG1].verified_at)


@pytest.mark.parametrize("error", [
    pytest.param(vmodl.query.InvalidProperty(name="config"), id="rejected"),
    pytest.param(ConnectionResetError(), id="connection-reset"),
])
async def test_a_dvs_failure_keeps_the_physical_nic_links(center, monkeypatch, error):
    vcenter = with_dvs()
    vcenter.values = {(moid, "config.network.pnic"): pnic_array([pnic(now=link(1_000))]) for moid in vcenter.hosts}
    vcenter.on_request[PATH] = failing(error)
    seen, verified = [], []
    for dvs in (False, True):
        await sync(monkeypatch, vcenter, dvs=dvs, inventory_state_pnic_enabled=True)
        async with session_scope() as session:
            rows = list(await session.scalars(
                select(InventoryEntityState).where(InventoryEntityState.key == "host.pnic")))
        status = (await stored(center)).status
        verified.append({row.moid: row.verified_at for row in rows})
        seen.append(({(row.moid, row.element): row.value for row in rows}, other_columns(status)))
        assert (status.config_dvs_last_error is not None) is dvs
    assert seen[0] == seen[1] and len(seen[0][0]) == 2 and seen[1][1]["state_pnic_last_error"] is None
    assert all(verified[1][moid] > at for moid, at in verified[0].items())


@both_databases
async def test_a_stalled_dvs_read_leaves_the_configuration_saved_first(incident_db, center, monkeypatch):
    vcenter = with_dvs()
    entered, release, now = Event(), Event(), fixed_clock(monkeypatch)

    def stall(moids: list[str]) -> None:
        entered.set()
        release.wait(60)

    vcenter.on_request[PATH] = stall
    during, wait = [], inventory._wait_for_state

    async def wait_past_the_deadline(future: Any, expires: float, *error: Any) -> Any:
        if error:  # 最後の読み取りを待つとき
            assert await asyncio.to_thread(entered.wait, 60)
            during.append(await stored(center))
            now[0] = expires
        return await wait(future, expires, *error)

    monkeypatch.setattr(inventory, "_wait_for_state", wait_past_the_deadline)
    record = inventory.record_entity_state_failure

    async def release_after_recording(*args: Any, **kwargs: Any) -> None:
        await record(*args, **kwargs)
        release.set()

    monkeypatch.setattr(inventory, "record_entity_state_failure", release_after_recording)
    await sync(monkeypatch, vcenter)
    (saved,) = during
    assert saved.config and saved.status.config_last_success_at and saved.status.state_last_success_at
    after = await stored(center)
    assert result(after.status, "last_error") == [TIMEOUT] and after.dvs == {} and after.status.config_last_error is None


async def test_no_time_left_is_a_failure_without_a_request(center, monkeypatch):
    now, vcenter = fixed_clock(monkeypatch), with_dvs()
    monkeypatch.setattr(inventory, "_log_host_read", lambda vc, read, *args: (
        now.__setitem__(0, 7 + 285.0) if read.name == "time" else None))
    await sync(monkeypatch, vcenter, inventory_sync_timeout_seconds=300)
    assert vcenter.names() == REQUESTS_BEFORE
    assert result((await stored(center)).status, "last_error") == [TIMEOUT]


@both_databases
async def test_rows_are_held_once_when_nothing_is_returned(incident_db, center, monkeypatch):
    vcenter = with_dvs()
    await sync(monkeypatch, vcenter)
    first = await stored(center)
    # 分散スイッチが 0 件の次の回に、分散ポートグループも 0 件になる。種類ごとに 1 回は残す。
    vcenter.switches = {}
    await sync(monkeypatch, vcenter)
    held = await stored(center)
    assert held.dvs.keys() == first.dvs.keys() and result(held.status, "last_error", "empty_held") == [GONE, "dvs"]
    assert result(held.status, "last_success_at") == result(first.status, "last_success_at")
    vcenter.portgroups, vcenter.calls = {}, []
    await sync(monkeypatch, vcenter)
    held = await stored(center)
    assert held.dvs.keys() == first.dvs.keys() and result(held.status, "empty_held") == ["dvs,dvs_portgroup"]
    # 分散ポートグループが見えなくても、保存済みの行があれば読む。
    assert vcenter.names() == [*REQUESTS_BEFORE[:-2], *DVS_REQUESTS, *REQUESTS_BEFORE[-2:]]
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert after.dvs == {} and after.diffs == [] and after.config
    assert result(after.status, "last_warning", "object_count") == [
        "前回あった分散スイッチか分散ポートグループが 2 回続けて返らなかったため、3 件の記録を消しました。", 0]
    # 行が消えた次の回からは、要求を送らない。
    vcenter.calls = []
    await sync(monkeypatch, vcenter)
    assert vcenter.names() == REQUESTS_BEFORE
    # また現れたら、記録の始まりをやり直す。
    again = with_dvs()
    await sync(monkeypatch, again)
    status = (await stored(center)).status
    assert status.config_dvs_first_success_at == status.config_dvs_last_success_at > first.status.config_dvs_last_success_at


async def test_kinds_that_come_back_are_held_again(center, monkeypatch):
    vcenter = with_dvs()
    await sync(monkeypatch, vcenter)
    for switches, held in (({}, "dvs"), ({"dvs-1": switch()}, None), ({}, "dvs")):
        vcenter.switches = switches
        await sync(monkeypatch, vcenter)
        after = await stored(center)
        assert DVS in after.dvs and result(after.status, "empty_held") == [held]


@pytest.mark.parametrize("returned", [
    pytest.param({}, id="unreadable-round-is-not-the-first-absence"),
    pytest.param({"dvs-1": None}, id="unreadable-round-shows-the-kind-is-back"),
])
async def test_a_round_without_values_never_counts_as_an_absence(center, monkeypatch, returned):
    vcenter = with_dvs()
    await sync(monkeypatch, vcenter)
    readable, unreadable = vcenter.portgroups, dict.fromkeys(vcenter.portgroups)
    if returned:  # 1 回目の 0 件の後に、値は読めないが分散スイッチが戻る。
        vcenter.switches = {}
        await sync(monkeypatch, vcenter)
        assert result((await stored(center)).status, "empty_held") == ["dvs"]
    vcenter.switches, vcenter.portgroups = returned, unreadable
    await sync(monkeypatch, vcenter)
    status = (await stored(center)).status
    assert status.config_dvs_last_error.startswith("DvsReadMissing") and status.config_dvs_empty_held is None
    vcenter.switches, vcenter.portgroups = {}, readable
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert DVS in after.dvs and result(after.status, "last_error", "empty_held") == [GONE, "dvs"]


async def test_portgroups_seen_only_by_the_relations_are_held_and_then_kept(center, monkeypatch):
    vcenter = with_dvs()
    await sync(monkeypatch, vcenter)
    portgroups = vcenter.portgroups
    vcenter.on_request[PATH] = lambda moids: vcenter.portgroups.clear()
    succeeded = []
    for _ in range(3):
        vcenter.portgroups = dict(portgroups)
        before = (await stored(center)).status.config_dvs_last_success_at
        await sync(monkeypatch, vcenter)
        after = await stored(center)
        succeeded.append(after.status.config_dvs_last_success_at > before)
        assert after.dvs.keys() == {DVS, PG1, PG2} and result(after.status, "empty_held") == ["dvs_portgroup"]
    # 1 回目だけ失敗にし、その後は、読めなかった対象として残し続ける。
    assert succeeded == [False, True, True]
    assert after.status.config_dvs_last_warning.startswith("値を読めなかった対象が 2 件ありました")


@both_databases
async def test_only_portgroups_missing_from_both_reads_lose_their_rows(incident_db, center, monkeypatch):
    vcenter = with_dvs()
    vcenter.portgroups |= {f"pg-{index}": setting(False) for index in (3, 4)}
    await sync(monkeypatch, vcenter)
    del vcenter.portgroups["pg-2"]
    vcenter.portgroups["pg-4"] = setting(False, vlan=unknown_vlan(False))
    # pg-3 は、関係の観測には見えて、① の応答には無い。
    vcenter.on_request[PATH] = lambda moids: vcenter.portgroups.pop("pg-3") and None
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert {moid for moid, _ in after.dvs} == {"dvs-1", "pg-1", "pg-3", "pg-4"} and after.diffs == []
    assert result(after.status, "last_error", "last_warning") == [None, (
        "値を読めなかった対象が 2 件ありました（うち知らない型が 1 件）。前回の値があれば残しています。")]


@both_databases
async def test_a_round_without_any_value_is_a_failure(incident_db, center, monkeypatch):
    vcenter = with_dvs()
    vcenter.switches, vcenter.portgroups = {"dvs-1": None}, {"pg-1": None, "pg-2": setting(False, vlan=unknown_vlan(False))}
    for _ in range(2):
        await sync(monkeypatch, vcenter)
        after = await stored(center)
        assert after.dvs == {} and result(after.status, "last_error", "first_success_at", "last_success_at",
                                          "instance_uuid", "last_warning") == [
            "DvsReadMissing: 分散スイッチの、見えた 3 件の値を 1 つも読めませんでした。", None, None, None, None]
    # 1 つでも読めれば成功で、その回が始まりになる。値なしだけでも、数を警告に残す。
    vcenter.portgroups["pg-2"] = setting(True)
    await sync(monkeypatch, vcenter)
    status = (await stored(center)).status
    assert status.config_dvs_first_success_at == status.config_dvs_last_success_at > status.config_dvs_last_failure_at
    assert status.config_dvs_last_warning.startswith("値を読めなかった対象が 2 件ありました（うち知らない型が 0 件）。")


@pytest.mark.parametrize("change", ["replaced-vcenter", "columns-added-again", "rows-deleted-by-an-older-version"])
@both_databases
async def test_the_record_starts_over(incident_db, center, monkeypatch, change):
    vcenter = with_dvs()
    await sync(monkeypatch, vcenter)
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    async with session_scope() as session:
        await session.execute(update(InventorySyncState).values(
            config_dvs_first_success_at=old, config_first_success_at=old,
            **({} if change.startswith("rows") else {
                "config_dvs_instance_uuid": "another" if change == "replaced-vcenter" else None})))
        if change.startswith("rows"):
            await session.execute(delete(InventoryConfigState).where(InventoryConfigState.category.like("dvs%")))
    vcenter.portgroups = {"pg-1": setting(False, vlan=vlan_id(20))}
    await sync(monkeypatch, vcenter)
    after = await stored(center)
    assert after.dvs.keys() == {DVS, PG1} and after.diffs == []
    assert after.status.config_dvs_first_success_at == after.status.config_dvs_last_success_at
    assert after.status.config_first_success_at.replace(tzinfo=timezone.utc) == old


@both_databases
async def test_a_replaced_vcenter_without_dvs_loses_the_old_rows_at_once(incident_db, center, monkeypatch):
    await sync(monkeypatch, with_dvs())
    replaced = FakeVCenter(uuid="vc-2")
    await sync(monkeypatch, replaced)
    after = await stored(center)
    assert after.dvs == {} and after.diffs == []
    assert result(after.status, "instance_uuid", "first_success_at", "last_error", "empty_held") == [
        "vc-2", None, None, None]


async def test_the_success_time_never_goes_back(center, monkeypatch):
    vcenter, ahead = with_dvs(), datetime(2099, 1, 1, tzinfo=timezone.utc)
    await sync(monkeypatch, vcenter)
    async with session_scope() as session:
        await session.execute(update(InventorySyncState).values(config_dvs_last_success_at=ahead))
    await sync(monkeypatch, vcenter)
    assert (await stored(center)).status.config_dvs_last_success_at.replace(tzinfo=timezone.utc) == ahead


async def test_a_vcenter_that_is_no_longer_read_keeps_no_failure(center, monkeypatch):
    """分散スイッチを撤去して行が消えた後は、関係の読み取りの失敗を残さない（読まないので、消す回が来ない）。"""
    vcenter = with_dvs()
    await sync(monkeypatch, vcenter)
    vcenter.switches, vcenter.portgroups = {}, {}
    for _ in range(2):
        await sync(monkeypatch, vcenter)
    before = await stored(center)
    assert before.dvs == {} and before.status.config_dvs_last_success_at > before.status.config_dvs_last_failure_at
    with monkeypatch.context() as broken:
        broken.setattr(inventory, "read_inventory", failing(RuntimeError("x")))
        await sync(broken, vcenter)
    status = (await stored(center)).status
    assert status.last_error == "RuntimeError: collector execution failed"
    names = "last_success_at", "last_failure_at", "last_error"
    assert result(status, *names) == result(before.status, *names)


@both_databases
@pytest.mark.parametrize("case", ["portgroups-went-away-after-a-timeout", "no-dvs-and-a-failed-preparation"])
async def test_a_failure_that_no_success_will_clear_is_hidden_from_readers(incident_db, center, monkeypatch, case):
    """列には失敗が残るが、もう読まない vCenter では、読む側（``dvs_config_column``）が出さない。"""
    async def shown() -> list[Any]:
        async with session_scope() as session:
            return list((await session.execute(select(*map(
                dvs_config_column, ("has_targets", "last_error", "last_failure_at", "last_success_at"))))).one())

    vcenter = with_dvs() if case.startswith("portgroups") else FakeVCenter()
    with monkeypatch.context() as broken:
        if vcenter.portgroups:
            broken.setattr(inventory, "read_dvs_config", failing(inventory.DvsReadTimeout()))
        else:
            broken.setattr(inventory, "has_dvs_config", failing(OSError("x")))
        await sync(broken, vcenter)
    failed = (await stored(center)).status
    assert failed.config_dvs_last_error and failed.config_dvs_last_failure_at
    if vcenter.portgroups:
        assert (await shown())[:2] == [True, TIMEOUT]
    vcenter.switches, vcenter.portgroups = {}, {}
    await sync(monkeypatch, vcenter)
    assert (await stored(center)).status.config_dvs_last_error == failed.config_dvs_last_error
    assert await shown() == [False, None, None, None]


async def test_a_relation_failure_is_recorded_only_with_stored_rows(center, monkeypatch):
    vcenter = with_dvs()
    with monkeypatch.context() as broken:
        broken.setattr(inventory, "read_inventory", failing(RuntimeError("x")))
        await sync(broken, vcenter)
    assert result((await stored(center)).status, "last_error", "last_failure_at") == [None, None]
    await sync(monkeypatch, vcenter)
    monkeypatch.setattr(inventory, "read_inventory", failing(RuntimeError("x")))
    await sync(monkeypatch, vcenter)
    status = (await stored(center)).status
    assert status.config_dvs_last_error == status.last_error == "RuntimeError: collector execution failed"


async def test_mock_mode_records_the_same_portgroups_as_the_relations(center, monkeypatch):
    await sync(monkeypatch, None, dvs=False, mock_mode=True)
    assert (await stored(center)).dvs == {}
    slots = iter((datetime(2026, 12, 31, 0, tzinfo=timezone.utc), datetime(2026, 12, 31, 0, 30, tzinfo=timezone.utc)))
    mock = inventory.mock_dvs_config
    monkeypatch.setattr(inventory, "mock_dvs_config", lambda observation: mock(observation, now=next(slots)))
    for _ in range(2):
        await sync(monkeypatch, None, mock_mode=True)
    after = await stored(center)
    assert after.dvs.keys() == {("dvs-mock-01", "dvs"), ("dvportgroup-mock-02", "dvs_portgroup")}
    assert [(diff.attribute, diff.old_value, diff.new_value) for diff in after.diffs] == [("vlan", '"10"', '"20"')]
