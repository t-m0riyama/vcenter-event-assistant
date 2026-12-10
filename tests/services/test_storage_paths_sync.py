"""LUN とパスのジョブ（full だけ。Issue #562 の PR E2a）を試験する。

ジョブは light の間隔（既定 300 秒）で動き、初めてのホストと、full の間隔（既定 3600 秒）を過ぎた
ホストだけを 1 台ずつ読む。保存は ``apply_entity_states`` に保存の範囲（読んだホストと、
インベントリから消えたホスト）を渡し、範囲の外のホストの行には触れない。
"""

from __future__ import annotations

import copy
import json

import uuid

import asyncio
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import MagicMock, Mock

import pytest
from pyVmomi import vim, vmodl
from sqlalchemy import select

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors import storage_path_light as spl
from vcenter_event_assistant.collectors import storage_path_reads as spr
from vcenter_event_assistant.collectors.storage_path_reads import HostFull, PathHost, StoragePathRead
from vcenter_event_assistant.collectors.storage_path_values import LightStates, host_values
from vcenter_event_assistant.collectors.storage_paths import LunReading, PathReading
from vcenter_event_assistant.db.models import (
    EventEntity,
    EventRecord,
    InventoryDatastoreDevice,
    InventoryEntityState,
    InventoryEntityStateChange,
    InventoryStorageSyncState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.jobs.scheduler import setup_scheduler
from vcenter_event_assistant.mocks.mock_inventory import MOCK_HOST_MOID
from vcenter_event_assistant.services.entity_state import element_id
from vcenter_event_assistant.services import inventory, storage_paths
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings

T0 = datetime(2026, 12, 9, tzinfo=timezone.utc)
PATH, LUN = "storage.path", "storage.lun"
FULL = timedelta(seconds=3600)
# full の時期の判定の余裕（ジョブの間隔の半分）。
SLACK = timedelta(seconds=150)
BOTH_DBS = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    monkeypatch.setattr(storage_paths, "_reads", {})
    monkeypatch.setattr(storage_paths, "_reads_closed", False)
    monkeypatch.setattr(storage_paths, "_retries", {})
    monkeypatch.setattr(storage_paths, "_light_memory", {})


async def add_center(name="test", *, enabled=True):
    async with session_scope() as session:
        center = VCenter(name=name, host="vc.example", username="test", password="test", is_enabled=enabled)
        session.add(center)
    return center


def lun(name="naa.600a", *, paths=(("vmhba2:C0:T0:L1", "active"), ("vmhba3:C0:T0:L1", "active")),
        operational=("ok",), adapter=None, key="lun-1"):
    return LunReading(
        key=key,
        canonical_name=name,
        lun_type="disk",
        local_disk=False,
        operational=tuple(operational),
        policy="VMW_PSP_RR",
        paths=tuple(PathReading(n, s, adapter or n.split(":")[0]) for n, s in paths),
    )


class FakeVCenter:
    """``read_vcenter_paths`` の代わり。``select_due`` を呼び、選ばれたホストだけを読んだことにする。"""

    def __init__(self, hosts=("host-1",), *, instance="instance"):
        self.hosts = {moid: PathHost(f"esx-{moid}", "connected", False) for moid in hosts}
        self.luns = {moid: [lun()] for moid in hosts}
        self.instance = instance
        self.reasons: dict[str, str] = {}
        self.failed: set[str] = set()
        self.start = T0
        self.calls: list[list[str]] = []
        self.light: dict[str, dict[str, str]] = {}
        self.light_broken: set[str] = set()
        self.light_calls: list[list[str]] = []
        # 段ごとの記録（E2a の並びの full と、頼まれた full）。calls は 2 つをつないだもの。
        self.due_calls: list[list[str]] = []
        self.requested_calls: list[list[str]] = []
        self.timeout_after_light = False
        self.slow_light = False
        # select_light が返した並び（この回に full を読むホストを除く前）。
        self.light_selected: list[list[str]] = []
        # 1 回に読める light の台数（時間の配分で残りは読まない）。None なら全部。
        self.light_budget: int | None = None

    def _full(self, read, moids):
        for moid in moids:
            if moid in getattr(self, "unreached", ()):
                read.complete = False
            elif moid in self.failed:
                read.failed_hosts.add(moid)
            elif moid in self.reasons:
                read.full[moid] = HostFull(self.reasons[moid])  # type: ignore[arg-type]
            else:
                read.full[moid] = HostFull("ok", host_values(moid, self.luns[moid]))

    def __call__(
        self, vcenter, settings, *, deadline, select_due, progress=None, select_light=None, select_requested=None
    ):
        read = StoragePathRead(self.instance, self.start, self.start + timedelta(seconds=1), hosts=dict(self.hosts))
        # (a) E2a の並びの full。
        due = list(select_due(self.instance, self.hosts))
        self.due_calls.append(due)
        read.due = list(due)
        self._full(read, due)
        # (b) light（この回に full を読むホストを除く）。light に値を持つホストは読めた、light_broken の
        # ホストは失敗、どちらでもないホストは読まなかった。
        selected = list(select_light(self.instance, self.hosts)) if select_light else []
        self.light_selected.append(selected)
        light_hosts = [m for m in selected if m not in due]
        self.light_calls.append(light_hosts)
        if light_hosts:
            read.light_observed_at = self.start + timedelta(milliseconds=500)
        for index, moid in enumerate(light_hosts):
            if self.light_budget is not None and index >= self.light_budget:
                read.light_skipped.add(moid)
            elif moid in self.light_broken:
                read.light_failed.add(moid)
            elif moid in self.light:
                read.light[moid] = LightStates(states=dict(self.light[moid]))
            else:
                read.light_skipped.add(moid)
        if self.timeout_after_light:
            # light の直後に外側が時間切れになった（take の結果。頼まれた full は選ばれない）。
            read.complete = False
            self.requested_calls.append([])
            self.calls.append(due)
            return read
        # (c) 頼まれた full。slow_light のときは、light が残りを使い切って始められない。
        more = [
            m for m in (select_requested(self.instance, self.hosts, dict(read.light)) if select_requested else [])
            if m not in due
        ]
        self.requested_calls.append(more)
        read.due = [*due, *more]
        if self.slow_light and more:
            read.complete = False
        else:
            self._full(read, more)
        self.calls.append([*due, *more])
        return read


async def run(monkeypatch, center, fake, at, settings=None):
    fake.start = at + getattr(fake, "lag", timedelta(0))
    monkeypatch.setattr(storage_paths, "read_vcenter_paths", fake)
    settings = settings or require_settings()
    return await storage_paths.sync_storage_paths_once(settings, center, now=at)


async def stored(center):
    async with session_scope() as session:
        rows = await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)
        )
        changes = await session.scalars(
            select(InventoryEntityStateChange)
            .where(InventoryEntityStateChange.vcenter_id == center.id)
            .order_by(InventoryEntityStateChange.id)
        )
        return Obj(
            rows={(row.moid, row.key, row.element): row for row in rows},
            changes=list(changes),
            status=await session.get(InventoryStorageSyncState, center.id),
            sync=await session.get(InventorySyncState, center.id),
        )


@BOTH_DBS
async def test_first_run_reads_every_host_and_stores_plan_c_values(monkeypatch, incident_db):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    result = await run(monkeypatch, center, fake, T0)
    assert fake.calls == [["host-1", "host-2"]]
    saved = await stored(center)
    assert saved.rows["host-1", LUN, "naa.600a"].value == {
        "lun_type": "disk", "operational": ["ok"], "policy": "VMW_PSP_RR", "path_count": 2,
    }
    assert saved.rows["host-1", PATH, "vmhba2:C0:T0:L1"].value == {
        "state": "active", "lun": "naa.600a", "adapter": "vmhba2",
    }
    assert len(saved.rows) == 6 and saved.changes == []
    assert {as_utc(r.verified_at) for r in saved.rows.values()} == {T0}
    status = saved.status
    assert status.paths_instance_uuid == "instance"
    assert as_utc(status.paths_last_started_at) == T0
    assert as_utc(status.paths_last_success_at) == T0 + timedelta(seconds=1)
    assert as_utc(status.paths_first_success_at) == T0 + timedelta(seconds=1)
    assert status.paths_full_read_at == {"host-1": T0.isoformat(), "host-2": T0.isoformat()}
    assert status.paths_object_count == 4
    assert status.paths_last_error is None
    assert (result.hosts, result.due_hosts, result.read_hosts, result.luns, result.paths) == (2, 2, 2, 2, 4)
    assert result.states == {"active": 4}
    assert result.shapes == {"runtime": 4}
    # 600 秒の同期の収集の状態には触れない。
    assert saved.sync is None


async def test_hosts_are_read_again_only_after_the_full_interval(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.luns["host-1"] = [lun(paths=(("vmhba2:C0:T0:L1", "dead"), ("vmhba3:C0:T0:L1", "active")))]
    # 時期の判定には、ジョブの間隔の半分の余裕を持たせる（読み始めがジョブの時刻より遅れても、
    # full の間隔に最も近い回で読む）。余裕より前では読まない。
    early = T0 + FULL - SLACK - timedelta(seconds=1)
    result = await run(monkeypatch, center, fake, early)
    assert fake.calls[-1] == [] and result.read_hosts == 0
    saved = await stored(center)
    assert saved.changes == []
    assert as_utc(saved.rows["host-1", PATH, "vmhba2:C0:T0:L1"].verified_at) == T0
    # 読むホストが無い回も成功として記録する（消えたホストの掃除は毎回行う）。
    assert as_utc(saved.status.paths_last_started_at) == early
    await run(monkeypatch, center, fake, T0 + FULL)
    assert fake.calls[-1] == ["host-1"]
    saved = await stored(center)
    (change,) = saved.changes
    assert (change.key, change.element, change.kind) == (PATH, "vmhba2:C0:T0:L1", "change")
    assert as_utc(change.changed_after) == T0


async def test_path_and_lun_changes_are_separate_rows_with_their_own_periods(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    # adapter だけが変わったパスは、変化の行を書かずに今の値を新しくする（refresh_value）。
    fake.luns["host-1"] = [
        LunReading(
            key="lun-1", canonical_name="naa.600a", lun_type="disk", local_disk=False,
            operational=("lostCommunication",), policy="VMW_PSP_RR",
            paths=(
                PathReading("vmhba2:C0:T0:L1", "dead", "vmhba2"),
                PathReading("vmhba3:C0:T0:L1", "active", "vmhba9"),
            ),
        )
    ]
    await run(monkeypatch, center, fake, T0 + FULL)
    saved = await stored(center)
    assert sorted((c.key, c.element) for c in saved.changes) == [
        (LUN, "naa.600a"), (PATH, "vmhba2:C0:T0:L1"),
    ]
    assert {as_utc(c.changed_after) for c in saved.changes} == {T0}
    assert saved.rows["host-1", PATH, "vmhba3:C0:T0:L1"].value["adapter"] == "vmhba9"


@BOTH_DBS
async def test_rows_of_hosts_outside_the_read_are_untouched(monkeypatch, incident_db):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    fake.hosts["host-3"] = PathHost("esx-host-3", "connected", False)
    fake.luns["host-3"] = [lun()]
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=30))
    assert fake.calls[-1] == ["host-3"]
    # host-2 だけ full の時期が来る（host-1 は読んだばかりにする）。
    async with session_scope() as session:
        state = await session.get(InventoryStorageSyncState, center.id)
        state.paths_full_read_at = {**state.paths_full_read_at, "host-1": (T0 + FULL).isoformat()}
    before = await stored(center)
    fake.luns["host-1"] = [lun(paths=())]
    fake.luns["host-2"] = [lun(paths=(("vmhba2:C0:T0:L1", "active"),))]
    await run(monkeypatch, center, fake, T0 + FULL)
    assert fake.calls[-1] == ["host-2"]
    saved = await stored(center)
    for key, row in before.rows.items():
        if key[0] == "host-1":
            assert as_utc(saved.rows[key].verified_at) == as_utc(row.verified_at)
    removed = [(c.moid, c.key, c.element, c.kind) for c in saved.changes]
    assert ("host-2", PATH, "vmhba3:C0:T0:L1", "removed") in removed
    assert all(moid == "host-2" for moid, *_ in removed)


@BOTH_DBS
async def test_hosts_gone_from_the_inventory_are_purged_even_if_not_due(monkeypatch, incident_db):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    del fake.hosts["host-2"]
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=5))
    assert fake.calls[-1] == []
    saved = await stored(center)
    assert {key[0] for key in saved.rows} == {"host-1"}
    assert saved.changes == []
    assert set(saved.status.paths_full_read_at) == {"host-1"}
    assert saved.status.paths_object_count == 2


async def test_zero_hosts_with_rows_is_a_failure(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.hosts = {}
    result = await run(monkeypatch, center, fake, T0 + FULL)
    saved = await stored(center)
    assert len(saved.rows) == 3
    assert saved.status.paths_last_error.startswith("EntityStateReadMissing")
    assert result.error.startswith("EntityStateReadMissing")


async def test_zero_hosts_of_an_empty_vcenter_is_a_success(monkeypatch):
    center = await add_center()
    await run(monkeypatch, center, FakeVCenter(()), T0)
    saved = await stored(center)
    assert saved.rows == {} and saved.status.paths_last_error is None
    assert saved.status.paths_object_count == 0


@pytest.mark.parametrize("state", [("disconnected", False), ("connected", True), (None, False)])
async def test_unreadable_hosts_are_carried_and_read_first_when_back(monkeypatch, state):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.hosts["host-1"] = PathHost("esx", *state)
    fake.luns["host-1"] = [lun(paths=())]
    await run(monkeypatch, center, fake, T0 + FULL)
    assert fake.calls[-1] == []
    saved = await stored(center)
    assert len(saved.rows) == 3 and {as_utc(r.verified_at) for r in saved.rows.values()} == {T0}
    assert saved.status.paths_full_read_at == {}
    # 戻ったら、full の間隔を待たずに読む。
    fake.hosts["host-1"] = PathHost("esx", "connected", False)
    fake.luns["host-1"] = [lun()]
    await run(monkeypatch, center, fake, T0 + FULL + timedelta(minutes=5))
    assert fake.calls[-1] == ["host-1"]


@pytest.mark.parametrize("reason", ["missing", "empty"])
async def test_missing_or_empty_storage_device_is_carried_and_retried(monkeypatch, reason):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    fake.reasons["host-1"] = reason
    result = await run(monkeypatch, center, fake, T0 + FULL)
    saved = await stored(center)
    assert {as_utc(r.verified_at) for k, r in saved.rows.items() if k[0] == "host-1"} == {T0}
    assert saved.status.paths_full_read_at["host-1"] == T0.isoformat()
    assert saved.status.paths_full_read_at["host-2"] == (T0 + FULL).isoformat()
    assert "1 台" in saved.status.paths_last_warning
    assert result.carried_hosts == 1
    # 次の回に読み直す。
    await run(monkeypatch, center, fake, T0 + FULL + timedelta(minutes=5))
    assert fake.calls[-1] == ["host-1"]


async def test_failed_hosts_are_read_after_the_others_next_time(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2", "host-3"))
    fake.failed = {"host-1"}
    result = await run(monkeypatch, center, fake, T0)
    assert result.failed_hosts == 1
    saved = await stored(center)
    assert set(saved.status.paths_full_read_at) == {"host-2", "host-3"}
    assert "失敗" in saved.status.paths_last_warning
    fake.failed = set()
    fake.hosts["host-0"] = PathHost("esx-0", "connected", False)
    fake.luns["host-0"] = [lun()]
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=5))
    # 初めてのホストの中でも、前の回に失敗したホストは後に回す。
    assert fake.calls[-1] == ["host-0", "host-1"]


async def test_never_read_hosts_come_before_the_oldest_full(monkeypatch):
    hosts = {m: PathHost(m, "connected", False) for m in ("host-a", "host-b", "host-c", "host-new")}
    last = {"host-a": T0, "host-b": T0 - timedelta(minutes=10), "host-c": T0 + timedelta(minutes=30)}
    due = storage_paths.select_due_hosts(
        hosts, last, now=T0 + FULL, full_interval=FULL, interval=timedelta(seconds=300), retries={}
    )
    assert due == ["host-new", "host-b", "host-a"]


async def test_instance_change_resets_only_this_jobs_keys_and_reads_every_host(monkeypatch):
    center = await add_center()
    async with session_scope() as session:
        session.add(InventoryEntityState(
            vcenter_id=center.id, moid="host-1", entity_type="HostSystem", entity_name="esx",
            key="storage.mount", element="datastore-1", format=1, value={"mounted": True},
            value_hash="h", truncated=False, verified_at=T0,
        ))
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    fake.instance = "other"
    fake.luns["host-1"] = [lun(paths=(("vmhba2:C0:T0:L1", "dead"),))]
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=5))
    assert fake.calls[-1] == ["host-1", "host-2"]
    saved = await stored(center)
    assert saved.changes == []
    assert ("host-1", "storage.mount", "datastore-1") in saved.rows
    assert ("host-1", PATH, "vmhba3:C0:T0:L1") not in saved.rows
    assert saved.status.paths_instance_uuid == "other"
    assert as_utc(saved.status.paths_first_success_at) == T0 + timedelta(minutes=5, seconds=1)


async def test_mass_change_warning_counts_paths(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    names = [f"vmhba2:C0:T{i}:L1" for i in range(20)]
    fake.luns["host-1"] = [lun(paths=[(n, "active") for n in names])]
    await run(monkeypatch, center, fake, T0)
    fake.luns["host-1"] = [lun(paths=[(n, "dead") for n in names])]
    await run(monkeypatch, center, fake, T0 + FULL)
    saved = await stored(center)
    assert "ストレージのパスの状態が、比べた 20 本のパスのうち 20 本で変わりました" in saved.status.paths_last_warning


async def test_rescan_renaming_many_paths_writes_one_summary(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    fake.luns["host-1"] = [lun(paths=[(f"vmhba2:C0:T{i}:L1", "active") for i in range(25)])]
    await run(monkeypatch, center, fake, T0)
    fake.luns["host-1"] = [lun(paths=[(f"vmhba4:C0:T{i}:L1", "active") for i in range(25)])]
    await run(monkeypatch, center, fake, T0 + FULL)
    saved = await stored(center)
    kinds = [(c.key, c.kind) for c in saved.changes]
    assert kinds == [(PATH, "summary")]


async def test_long_path_names_are_hashed(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    long = "iqn." + "x" * 600
    fake.luns["host-1"] = [lun(paths=[(long, "active")], adapter="vmhba64")]
    await run(monkeypatch, center, fake, T0)
    saved = await stored(center)
    (row,) = [r for k, r in saved.rows.items() if k[1] == PATH]
    assert len(row.element) == 32 and row.value["element"] == long


async def test_logs_have_counts_only(monkeypatch, caplog):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    fake.luns["host-1"] = [lun("naa.secretdevice", paths=[("iqn.secret-target:1", "active")], adapter="vmhba64")]
    with caplog.at_level("INFO", logger=storage_paths.logger.name):
        await run(monkeypatch, center, fake, T0)
    assert "storage paths sync" in caplog.text
    assert "secret" not in caplog.text and "esx-" not in caplog.text


async def test_failure_is_recorded_with_the_type_name_only(monkeypatch):
    center = await add_center()
    await run(monkeypatch, center, FakeVCenter(("host-1",)), T0)

    def fail(*args, **kwargs):
        raise RuntimeError("path iqn.secret at 10.0.0.1 failed")

    monkeypatch.setattr(storage_paths, "read_vcenter_paths", fail)
    result = await storage_paths.sync_storage_paths_once(require_settings(), center, now=T0 + FULL)
    saved = await stored(center)
    assert saved.status.paths_last_error == "RuntimeError: collector execution failed"
    assert result.error == "RuntimeError: collector execution failed"
    assert as_utc(saved.status.paths_last_success_at) == T0 + timedelta(seconds=1)


async def drain():
    for thread in tuple(storage_paths._reads.values()):
        await asyncio.to_thread(thread.join, 5)


async def test_read_does_not_hold_the_lock_and_save_runs_inside_it(monkeypatch):
    center = await add_center()
    lock = inventory._locks.setdefault(center.id, asyncio.Lock())
    fake = FakeVCenter(("host-1",))
    locked_while_reading = []
    persist = storage_paths.persist_storage_paths
    locked_while_saving = []

    def read(vcenter, settings, *, deadline, select_due, progress=None, select_light=None, select_requested=None):
        locked_while_reading.append(lock.locked())
        return fake(vcenter, settings, deadline=deadline, select_due=select_due)

    async def check(session, vcenter_id, observed, **kwargs):
        locked_while_saving.append(lock.locked())
        return await persist(session, vcenter_id, observed, **kwargs)

    monkeypatch.setattr(storage_paths, "read_vcenter_paths", read)
    monkeypatch.setattr(storage_paths, "persist_storage_paths", check)
    await lock.acquire()
    task = asyncio.create_task(storage_paths.sync_storage_paths(require_settings().model_copy(
        update={"storage_paths_enabled": True})))
    try:
        await asyncio.sleep(0.2)
        assert not task.done()
    finally:
        lock.release()
    await asyncio.wait_for(task, 5)
    await drain()
    assert locked_while_reading == [True] and locked_while_saving == [True]
    assert (await stored(center)).rows


async def test_timeout_and_still_running_are_recorded(monkeypatch):
    center = await add_center()
    release = threading.Event()
    calls = []

    def slow(*args, **kwargs):
        calls.append(1)
        release.wait(5)
        raise RuntimeError("late")

    monkeypatch.setattr(storage_paths, "read_vcenter_paths", slow)
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.1})
    try:
        await storage_paths.sync_storage_paths_once(settings, center)
        assert (await stored(center)).status.paths_last_error.startswith("InventoryReadTimeout")
        await storage_paths.sync_storage_paths_once(settings, center)
        assert (await stored(center)).status.paths_last_error.startswith("InventoryReadStillRunning")
        assert calls == [1]
    finally:
        release.set()
        await drain()


async def test_no_new_read_after_shutdown(monkeypatch):
    center = await add_center()
    read = Mock()
    monkeypatch.setattr(storage_paths, "read_vcenter_paths", read)
    storage_paths.shutdown_storage_path_reads()
    await storage_paths.sync_storage_paths_once(require_settings(), center)
    read.assert_not_called()
    assert (await stored(center)).status.paths_last_error.startswith("InventoryReadsClosed")
    storage_paths.start_storage_path_reads()
    assert storage_paths._reads_closed is False


def test_full_deadline_leaves_room_for_the_last_host():
    settings = require_settings().model_copy(
        update={"inventory_sync_timeout_seconds": 300, "storage_paths_interval_seconds": 300}
    )
    assert storage_paths._read_timeout(settings) == 300
    assert storage_paths._full_deadline(1000.0, settings) == 940.0
    small = settings.model_copy(update={"inventory_sync_timeout_seconds": 60})
    assert storage_paths._full_deadline(1000.0, small) == 970.0


async def test_job_reads_enabled_vcenters_only_when_enabled(monkeypatch):
    center = await add_center()
    await add_center("off", enabled=False)
    fake = FakeVCenter(("host-1",))
    monkeypatch.setattr(storage_paths, "read_vcenter_paths", fake)
    # 既定で無効。
    await storage_paths.sync_storage_paths(require_settings())
    assert fake.calls == []
    await storage_paths.sync_storage_paths(require_settings().model_copy(update={"storage_paths_enabled": True}))
    await drain()
    assert len(fake.calls) == 1
    assert (await stored(center)).rows


async def test_job_forgets_records_of_deleted_and_disabled_vcenters(monkeypatch):
    # 削除・無効にした vCenter の再試行と light の記録を、ジョブの回ごとに外す（辞書が増え続けない）。
    center = await add_center()
    off = await add_center("off", enabled=False)
    gone = uuid.uuid4()
    for table, value in ((storage_paths._retries, {}), (storage_paths._light_memory, storage_paths.LightMemory())):
        table[off.id] = value
        table[gone] = value
    fake = FakeVCenter(("host-1",))
    monkeypatch.setattr(storage_paths, "read_vcenter_paths", fake)
    await storage_paths.sync_storage_paths(require_settings().model_copy(update={"storage_paths_enabled": True}))
    await drain()
    assert set(storage_paths._retries) == {center.id}
    assert set(storage_paths._light_memory) == {center.id}


async def test_mock_mode_records_shared_and_local_luns(monkeypatch):
    center = await add_center()
    read = Mock()
    monkeypatch.setattr(storage_paths, "read_vcenter_paths", read)
    settings = require_settings().model_copy(update={"mock_mode": True})
    result = await storage_paths.sync_storage_paths_once(settings, center)
    read.assert_not_called()
    saved = await stored(center)
    luns = {k[2] for k in saved.rows if k[0] == MOCK_HOST_MOID and k[1] == LUN}
    assert len(luns) == 3
    assert sum(1 for k in saved.rows if k[0] == MOCK_HOST_MOID and k[1] == PATH) == 5
    assert any(e.startswith(f"{MOCK_HOST_MOID}/") for e in luns)
    assert result.error is None


def test_settings_defaults_and_enabled_conditions():
    settings = Settings()
    assert settings.storage_paths_enabled is False
    assert settings.storage_paths_interval_seconds == 300
    assert settings.storage_paths_full_interval_seconds == 3600
    with pytest.raises(ValueError):
        Settings(storage_paths_interval_seconds=59)
    with pytest.raises(ValueError):
        Settings(storage_paths_full_interval_seconds=299)
    on = {"scheduler_enabled": True, "inventory_sync_enabled": True, "storage_paths_enabled": True}
    assert storage_paths.storage_paths_enabled(Settings(**on))
    for name in on:
        assert not storage_paths.storage_paths_enabled(Settings(**{**on, name: False}))


async def test_scheduler_adds_the_paths_job_only_when_enabled():
    app = MagicMock()
    scheduler = setup_scheduler(app, Settings(scheduler_enabled=True))
    try:
        assert scheduler.get_job("storage_paths_sync") is None
    finally:
        scheduler.shutdown(wait=False)
    scheduler = setup_scheduler(app, Settings(scheduler_enabled=True, storage_paths_enabled=True))
    try:
        job = scheduler.get_job("storage_paths_sync")
        assert job is not None
        assert job.trigger.interval.total_seconds() == 300
        assert job.max_instances == 1 and job.coalesce is True
    finally:
        scheduler.shutdown(wait=False)


# --- レビューの指摘（S1・M1〜M3）への対応 -------------------------------------------------


def raw(ref, props, missing=()):
    return Obj(
        obj=ref,
        propSet=[Obj(name=name, val=val) for name, val in props.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def raw_storage(moid):
    disk = vim.host.ScsiDisk(
        key="lun-1", canonicalName="naa.600a", lunType="disk", localDisk=False, operationalState=["ok"]
    )
    path = vim.host.MultipathInfo.Path(
        key="k1", name="vmhba2:C0:T0:L1", pathState="active", adapter="key-vim.host.FibreChannelHba-vmhba2"
    )
    info = vim.host.MultipathInfo(
        lun=[vim.host.MultipathInfo.LogicalUnit(key="mp-1", id="id-1", lun="lun-1", path=[path])]
    )
    props = {"config.storageDevice.scsiLun": [disk], "config.storageDevice.multipathInfo": info}
    return raw(vim.HostSystem(moid), props)


class PyVmomiVCenter:
    """本物の ``read_storage_paths``（``read_host_pages`` の打ち切りの規則を含む）に渡す偽の応答。

    ``failing`` のホストの full は、毎回 ``SystemError`` になる。
    """

    def __init__(self, hosts, failing=()):
        self.hosts = list(hosts)
        self.failing = set(failing)
        self.requested: list[str] = []
        self.light_requested: list[list[str]] = []
        # light の要求が失敗する・返らないホスト（どれかを含む要求ごと）。
        self.light_failing: set[str] = set()
        self.light_blocking: set[str] = set()
        # 要求が返らない（時間切れ）ホストと、それを返す合図。
        self.blocking: set[str] = set()
        self.release = threading.Event()

    def retrieve(self, *args, **kwargs):
        (spec,) = kwargs["specSet"]
        obj = spec.objectSet[0].obj
        if isinstance(obj, vim.view.ContainerView):
            props = {"runtime.connectionState": "connected", "runtime.inMaintenanceMode": False}
            return Obj(token=None, objects=[
                raw(vim.HostSystem(m), {"name": f"esx-{m}", **props}) for m in self.hosts
            ])
        if "config.multipathState" in spec.propSet[0].pathSet:
            # light（PR E2b）: raw_storage と同じパスの名前と状態を返す。
            state = vim.host.MultipathStateInfo(
                path=[vim.host.MultipathStateInfo.Path(name="vmhba2:C0:T0:L1", pathState="active")]
            )
            moids = [o.obj._moId for o in spec.objectSet]
            self.light_requested.append(moids)
            if self.light_blocking & set(moids):
                self.release.wait(5)
                raise vmodl.fault.SystemError(reason="secret")
            if self.light_failing & set(moids):
                raise vmodl.fault.SystemError(reason="secret")
            return Obj(token=None, objects=[
                raw(o.obj, {"config.multipathState": state}) for o in spec.objectSet
            ])
        moid = obj._moId
        self.requested.append(moid)
        if moid in self.blocking:
            self.release.wait(5)
            raise vmodl.fault.SystemError(reason="secret")
        if moid in self.failing:
            raise vmodl.fault.SystemError(reason="secret")
        return Obj(token=None, objects=[raw_storage(moid)])

    def __call__(
        self, vcenter, settings, *, deadline, select_due, progress=None, select_light=None, select_requested=None
    ):
        collector = Mock()
        collector.RetrievePropertiesEx.side_effect = self.retrieve
        view_manager = Mock()
        view_manager.CreateContainerView.return_value = vim.view.ContainerView("view-1")
        content = Obj(
            rootFolder=vim.Folder("folder-1"),
            propertyCollector=collector,
            viewManager=view_manager,
            about=Obj(instanceUuid="instance"),
        )
        kwargs = {"progress": progress} if progress is not None else {}
        return spr.read_storage_paths(
            content, select_due=select_due, deadline=deadline, full_deadline=deadline,
            timeout_error=TimeoutError, select_light=select_light, select_requested=select_requested, **kwargs,
        )


async def run_real(monkeypatch, center, fake, at, settings=None):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.utcnow", lambda: at)
    monkeypatch.setattr("vcenter_event_assistant.collectors.storage_path_reads.utcnow", lambda: at)
    monkeypatch.setattr(storage_paths, "read_vcenter_paths", fake)
    fake.requested.clear()
    fake.light_requested.clear()
    try:
        result = await storage_paths.sync_storage_paths_once(settings or require_settings(), center, now=at)
    finally:
        fake.release.set()
        await drain()
    return result


async def test_hosts_failed_before_a_timeout_are_retried_after_the_others(monkeypatch):
    # PR #640 の指摘: 2 台が失敗し、3 台目の要求が時間の上限まで返らない。
    center = await add_center()
    fake = PyVmomiVCenter(["host-1", "host-2", "host-3", "host-4"], failing={"host-1", "host-2"})
    fake.blocking = {"host-3"}
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.3})
    result = await run_real(monkeypatch, center, fake, T0, settings)
    assert fake.requested == ["host-1", "host-2", "host-3"]
    assert result.failed_hosts == 3 and not result.complete
    assert set(storage_paths._retries[center.id]) == {"host-1", "host-2", "host-3"}

    # 次の回は、まだ読んでいない host-4 を先に、失敗した 3 台を後ろに読む。
    fake.failing, fake.blocking = set(), set()
    fake.release = threading.Event()
    await run_real(monkeypatch, center, fake, T0 + timedelta(minutes=5))
    assert fake.requested == ["host-4", "host-1", "host-2", "host-3"]
    assert storage_paths._retries[center.id] == {}


@BOTH_DBS
async def test_hosts_that_always_fail_do_not_stop_the_healthy_ones(monkeypatch, incident_db):
    # レビューの再現: host-1・2 を読んだあと、毎回 SystemError になる host-3〜5 を足す。
    center = await add_center()
    fake = PyVmomiVCenter(["host-1", "host-2"])
    await run_real(monkeypatch, center, fake, T0)
    fake.hosts += ["host-3", "host-4", "host-5"]
    fake.failing = {"host-3", "host-4", "host-5"}
    at = T0 + timedelta(minutes=5)
    result = await run_real(monkeypatch, center, fake, at)
    # 3 台続けて失敗して打ち切っても、ホストの一覧を読めた回は成功として記録する。
    assert fake.requested == ["host-3", "host-4", "host-5"]
    assert result.error is None and result.failed_hosts == 3
    saved = await stored(center)
    assert saved.status.paths_last_error is None
    assert as_utc(saved.status.paths_last_success_at) == at
    assert "full を読めていないホストが 3 台" in saved.status.paths_last_warning

    # host-2 がインベントリから消えた。読むホストが失敗だけの回でも、消えたホストの行は消す。
    fake.hosts.remove("host-2")
    at = T0 + timedelta(minutes=10)
    await run_real(monkeypatch, center, fake, at)
    saved = await stored(center)
    assert {key[0] for key in saved.rows} == {"host-1"}
    assert set(saved.status.paths_full_read_at) == {"host-1"}
    assert as_utc(saved.status.paths_last_success_at) == at

    # full の時期が来た健全なホストは、失敗の続くホストより先に、期限どおりに読む。
    at = T0 + FULL
    await run_real(monkeypatch, center, fake, at)
    assert fake.requested[0] == "host-1"
    saved = await stored(center)
    assert saved.status.paths_full_read_at["host-1"] == at.isoformat()
    assert as_utc(saved.rows["host-1", PATH, "vmhba2:C0:T0:L1"].verified_at) == at
    assert as_utc(saved.status.paths_last_success_at) == at
    assert saved.status.paths_last_error is None


def test_due_order_is_never_read_then_expired_then_failing():
    hosts = {m: PathHost(m, "connected", False) for m in ("a-new", "b-old", "c-fail", "d-fail")}
    now = T0 + FULL
    retries = {
        "c-fail": storage_paths.HostRetry(1, now - timedelta(minutes=5)),
        "d-fail": storage_paths.HostRetry(1, now - timedelta(minutes=10)),
    }
    due = storage_paths.select_due_hosts(
        hosts, {"b-old": T0}, now=now, full_interval=FULL, interval=timedelta(seconds=300), retries=retries
    )
    # 失敗の続くホストは両方の組より後ろで、試した時刻の古い順（打ち切りで残ったホストも回ってくる）。
    assert due == ["a-new", "b-old", "d-fail", "c-fail"]


def test_retry_delay_grows_with_failures_and_is_capped_by_the_full_interval():
    interval = timedelta(seconds=300)
    delays = [storage_paths.retry_delay(n, interval=interval, full_interval=FULL) for n in range(1, 7)]
    assert delays == [
        timedelta(seconds=300), timedelta(seconds=600), timedelta(seconds=1200),
        timedelta(seconds=2400), FULL, FULL,
    ]


def test_retry_delay_stays_capped_however_long_a_host_keeps_failing():
    """失敗が何日続いても上限のまま。倍にした値が timedelta に収まらなくなっても例外にしない（PR #640 の指摘）。"""
    interval = timedelta(seconds=300)
    for count in (40, 41, 500, 10_000, 10**9):
        assert storage_paths.retry_delay(count, interval=interval, full_interval=FULL) == FULL


async def test_failing_host_is_retried_less_often_and_cleared_on_success(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    fake.failed = {"host-1"}
    tried = []
    for m in (0, 5, 10, 15, 20, 25, 30, 35):
        await run(monkeypatch, center, fake, T0 + timedelta(minutes=m))
        tried.append(fake.calls[-1] == ["host-1"])
    # 1 回目の失敗の後は 5 分、2 回目の後は 10 分、3 回目の後は 20 分あける。
    assert tried == [True, True, False, True, False, False, False, True]
    assert storage_paths._retries[center.id]["host-1"].count == 4
    fake.failed = set()
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=75))
    assert fake.calls[-1] == ["host-1"]
    assert "host-1" not in storage_paths._retries.get(center.id, {})


@pytest.mark.parametrize("state", [("disconnected", False), ("connected", True)])
async def test_retries_are_forgotten_while_a_host_is_unreadable(monkeypatch, state):
    # PR #640 の指摘: 失敗を重ねたホストが切断・メンテナンスモードに入り、戻った次の回に読む。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    fake.failed = {"host-1"}
    for m in (0, 5, 15, 35):
        await run(monkeypatch, center, fake, T0 + timedelta(minutes=m))
        assert fake.calls[-1] == ["host-1"]
    assert storage_paths._retries[center.id]["host-1"].count == 4
    fake.hosts["host-1"] = PathHost("esx-host-1", *state)
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=40))
    assert fake.calls[-1] == []
    assert storage_paths._retries[center.id] == {}
    fake.hosts["host-1"] = PathHost("esx-host-1", "connected", False)
    fake.failed = set()
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=45))
    assert fake.calls[-1] == ["host-1"]


async def test_unreached_hosts_keep_their_retry_record_and_full_time(monkeypatch):
    # 打ち切り・時間の上限で要求を始めなかったホストは、再試行の記録も full の時期も変えない。
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    fake.failed = {"host-2"}
    await run(monkeypatch, center, fake, T0)
    before = storage_paths._retries[center.id]["host-2"]
    fake.failed, fake.unreached = set(), {"host-1", "host-2"}
    await run(monkeypatch, center, fake, T0 + FULL)
    assert fake.calls[-1] == ["host-1", "host-2"]
    assert storage_paths._retries[center.id] == {"host-2": before}
    saved = await stored(center)
    assert saved.status.paths_full_read_at == {"host-1": T0.isoformat()}


async def test_retries_of_the_old_vcenter_are_forgotten_on_reset(monkeypatch):
    # 入れ替わった vCenter で同じ moid のホストを、前の vCenter の失敗で後ろに回さない。
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    fake.failed = {"host-2"}
    await run(monkeypatch, center, fake, T0)
    assert set(storage_paths._retries[center.id]) == {"host-2"}
    fake.instance, fake.failed = "other", set()
    fake.unreached = {"host-2"}  # 時間の上限で始めなかった
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=5))
    assert storage_paths._retries[center.id] == {}


async def test_retries_of_hosts_gone_from_the_inventory_are_forgotten(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    fake.failed = {"host-2"}
    await run(monkeypatch, center, fake, T0)
    assert "host-2" in storage_paths._retries[center.id]
    del fake.hosts["host-2"]
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=5))
    assert "host-2" not in storage_paths._retries.get(center.id, {})


async def test_full_interval_is_kept_when_the_read_starts_after_the_job(monkeypatch):
    # 読み始め（verified_at・paths_full_read_at）がジョブの時刻より数秒遅れても、12 回目の回で読む。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    fake.lag = timedelta(seconds=10)
    interval = timedelta(seconds=300)
    for n in range(13):
        await run(monkeypatch, center, fake, T0 + n * interval)
    assert [i for i, due in enumerate(fake.calls) if due] == [0, 12]


async def test_host_without_luns_and_without_rows_is_read_as_zero(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    fake.reasons["host-1"] = "empty"
    result = await run(monkeypatch, center, fake, T0)
    saved = await stored(center)
    assert set(saved.status.paths_full_read_at) == {"host-1", "host-2"}
    assert saved.status.paths_last_warning is None
    assert result.carried_hosts == 0 and result.read_hosts == 2
    await run(monkeypatch, center, fake, T0 + timedelta(minutes=5))
    assert fake.calls[-1] == []


@pytest.mark.parametrize("reason", ["missing", "empty"])
async def test_carried_hosts_are_retried_less_often(monkeypatch, reason):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.reasons["host-1"] = reason
    tried = []
    for m in (60, 65, 70, 75):
        await run(monkeypatch, center, fake, T0 + timedelta(minutes=m))
        tried.append(fake.calls[-1] == ["host-1"])
    assert tried == [True, True, False, True]
    saved = await stored(center)
    assert len(saved.rows) == 3


async def test_timeout_keeps_the_hosts_read_before_it(monkeypatch):
    center = await add_center()
    release = threading.Event()

    def read(vcenter, settings, *, deadline, select_due, progress=None, select_light=None, select_requested=None):
        hosts = {m: PathHost(m, "connected", False) for m in ("host-1", "host-2", "host-3")}
        result = StoragePathRead("instance", T0, T0, hosts=hosts, due=list(select_due("instance", hosts)))
        progress.start(result)
        progress.requesting(["host-1"])
        progress.add("host-1", HostFull("ok", host_values("host-1", [lun()])))
        progress.requesting(["host-2"])
        release.wait(5)  # host-2 の要求が返らない
        progress.add("host-2", HostFull("ok", host_values("host-2", [lun()])))
        return result

    monkeypatch.setattr(storage_paths, "read_vcenter_paths", read)
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.2})
    try:
        result = await storage_paths.sync_storage_paths_once(settings, center, now=T0)
    finally:
        release.set()
        await drain()
    saved = await stored(center)
    # 読めたホストは保存し、返らなかった 1 台を失敗に、残りを次の回に回す。
    assert {key[0] for key in saved.rows} == {"host-1"}
    assert set(saved.status.paths_full_read_at) == {"host-1"}
    assert saved.status.paths_last_error is None
    assert result.failed_hosts == 1 and not result.complete
    assert set(storage_paths._retries[center.id]) == {"host-2"}
    assert "次の回に回しました（時間の上限）" in saved.status.paths_last_warning


# --- 案 C の前提の確かめ（PR E2b）---------------------------------------------------------


def test_compare_light_and_full_reads_through_the_connection(monkeypatch):
    settings = require_settings()
    center = Obj(id="center")
    seen = {}

    def connected(vcenter, given, *, timeout, label, read):
        seen.update(vcenter=vcenter, settings=given, timeout=timeout, label=label)
        return read("content")

    def compare(content, *, deadline, timeout_error, host_moid=None):
        seen.update(content=content, host_moid=host_moid, timeout_error=timeout_error)
        return spl.PathNameComparison(hosts=1, readable_hosts=1, light="ok", full="ok", matched=2)

    monkeypatch.setattr(storage_paths.storage_jobs, "read_with_connection", connected)
    monkeypatch.setattr(storage_paths, "compare_path_names", compare)
    result = storage_paths.compare_light_and_full(center, settings, host_moid="host-9")
    assert result.matched == 2
    assert seen == {
        "vcenter": center,
        "settings": settings,
        "timeout": storage_paths._read_timeout(settings),
        "label": "storage paths compare",
        "content": "content",
        "host_moid": "host-9",
        "timeout_error": inventory.InventoryReadTimeout,
    }


# --- light の読み取りと、full を要求する条件（PR E2b）--------------------------------------------

P1, P2 = "vmhba2:C0:T0:L1", "vmhba3:C0:T0:L1"
FIVE = timedelta(minutes=5)


def path_changes(saved):
    return [(c.moid, c.kind, c.element, c.new_value) for c in saved.changes if c.key == PATH]


@BOTH_DBS
async def test_light_records_a_state_change_at_once_and_keeps_lun_and_adapter(monkeypatch, incident_db):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    # light で状態が変わった。full は要求されるが、この回は失敗する。
    fake.light["host-1"] = {P1: "dead", P2: "active"}
    fake.failed = {"host-1"}
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.light_calls[-1] == ["host-1"] and fake.calls[-1] == ["host-1"]
    saved = await stored(center)
    (change,) = [c for c in saved.changes if c.key == PATH]
    assert (change.element, as_utc(change.observed_at), as_utc(change.changed_after)) == (
        P1, T0 + FIVE + timedelta(seconds=1), T0,
    )
    assert saved.rows["host-1", PATH, P1].value == {"state": "dead", "lun": "naa.600a", "adapter": "vmhba2"}
    assert as_utc(saved.rows["host-1", PATH, P2].verified_at) == T0 + FIVE
    # LUN の行は light では確かめない（持ち越し）。full の時期も進まない。
    assert as_utc(saved.rows["host-1", LUN, "naa.600a"].verified_at) == T0
    assert saved.status.paths_full_read_at == {"host-1": T0.isoformat()}
    assert (result.light_hosts, result.light_changed_hosts) == (1, 1)

    # 読み直しの full が同じ状態を読んでも、変化の行は二重にならない。adapter が変わっても行にしない。
    fake.failed = set()
    fake.luns["host-1"] = [lun(paths=((P1, "dead"), (P2, "active")), adapter="vmhba9")]
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.calls[-1] == ["host-1"]
    saved = await stored(center)
    assert len(path_changes(saved)) == 1
    assert saved.rows["host-1", PATH, P1].value["adapter"] == "vmhba9"
    assert as_utc(saved.rows["host-1", LUN, "naa.600a"].verified_at) == T0 + 2 * FIVE


async def test_light_records_paths_whose_names_are_stored_as_a_hash(monkeypatch):
    # 512 文字を超える名前は、要素が sha256 の接頭辞になる。light でも同じ要素で引いて記録する。
    long = "iqn.1998-01.com.vmware:" + "x" * 600
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    fake.luns["host-1"] = [lun(paths=((long, "active"),))]
    await run(monkeypatch, center, fake, T0)
    element = element_id(long)
    assert element != long and ("host-1", PATH, element) in (await stored(center)).rows
    fake.light["host-1"] = {long: "dead"}
    fake.failed = {"host-1"}
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    saved = await stored(center)
    assert saved.rows["host-1", PATH, element].value["state"] == "dead"
    assert [change[:3] for change in path_changes(saved)] == [("host-1", "change", element)]
    assert result.light_changed_hosts == 1


async def test_light_change_requests_full_in_the_same_run(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": {P1: "dead", P2: "active"}, "host-2": {P1: "active", P2: "active"}}
    fake.luns["host-1"] = [lun(paths=((P1, "dead"), (P2, "active")))]
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.light_calls[-1] == ["host-1", "host-2"] and fake.calls[-1] == ["host-1"]
    saved = await stored(center)
    assert [change[:3] for change in path_changes(saved)] == [("host-1", "change", P1)]
    # 変わらないホストは full を読まず、パスの verified_at だけが進む。
    assert as_utc(saved.rows["host-2", PATH, P1].verified_at) == T0 + FIVE
    assert as_utc(saved.rows["host-2", LUN, "naa.600a"].verified_at) == T0
    assert result.read_hosts == 1


async def test_light_name_mismatch_requests_one_full_then_is_suppressed(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    # light に P2 が無く、full に無い名前がある（full は P1・P2 のまま）。
    fake.light["host-1"] = {P1: "active", "vmhba9:C0:T0:L1": "active"}
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.calls[-1] == ["host-1"]
    for n in range(2, 6):
        result = await run(monkeypatch, center, fake, T0 + n * FIVE)
        assert fake.calls[-1] == []
        assert result.mismatched_hosts == 1
    saved = await stored(center)
    # 行は作らず・消さない。両方にある名前は light で確かめる。
    assert {key[2] for key in saved.rows if key[1] == PATH} == {P1, P2}
    assert as_utc(saved.rows["host-1", PATH, P1].verified_at) == T0 + 5 * FIVE
    assert as_utc(saved.rows["host-1", PATH, P2].verified_at) == T0 + FIVE
    assert saved.changes == []
    assert "full のあとも食い違うホストが 1 台" in saved.status.paths_last_warning
    memory = storage_paths._light_memory[center.id]
    assert set(memory.after_full) == {"host-1"} and memory.requests == {}
    # 名前がそろえば、記録を外す。
    fake.light["host-1"] = {P1: "active", P2: "active"}
    await run(monkeypatch, center, fake, T0 + 6 * FIVE)
    assert storage_paths._light_memory[center.id].after_full == {}


async def test_paths_of_unrecorded_luns_are_not_a_mismatch(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    cdrom = LunReading(
        key="lun-2", canonical_name="mpx.vmhba64:C0:T0:L0", lun_type="cdrom", local_disk=True,
        operational=("ok",), policy=None, paths=(PathReading("vmhba64:C0:T0:L0", "active", "vmhba64"),),
    )
    fake.luns["host-1"] = [lun(), cdrom]
    await run(monkeypatch, center, fake, T0)
    fake.light["host-1"] = {P1: "active", P2: "active", "vmhba64:C0:T0:L0": "active"}
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.calls[-1] == [] and result.mismatched_hosts == 0


async def test_light_failure_does_not_touch_full_timing_or_retries(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.light_broken = {"host-1"}
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.calls[-1] == [] and result.light_failed_hosts == 1
    assert storage_paths._retries[center.id] == {}
    saved = await stored(center)
    assert saved.status.paths_full_read_at == {"host-1": T0.isoformat()}
    assert all(as_utc(row.verified_at) == T0 for row in saved.rows.values())
    assert "light の読み取りに失敗したホストが 1 台" in saved.status.paths_last_warning


async def test_unserved_light_request_is_kept_until_a_full_is_read(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.light["host-1"] = {P1: "dead", P2: "active"}
    fake.unreached = {"host-1"}  # 時間の上限で full を始めなかった
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert set(storage_paths._light_memory[center.id].requests) == {"host-1"}
    # 次の回の light は保存済みの値（dead）と同じでも、残った要求で full を読む。
    fake.unreached = set()
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.calls[-1] == ["host-1"]
    assert storage_paths._light_memory[center.id].requests == {}


async def test_light_memory_of_vanished_hosts_and_old_vcenters_is_dropped(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": {P1: "active", "x": "active"}, "host-2": {P1: "active", "x": "active"}}
    fake.unreached = {"host-1", "host-2"}
    await run(monkeypatch, center, fake, T0 + FIVE)
    memory = storage_paths._light_memory[center.id]
    assert set(memory.requests) == {"host-1", "host-2"}
    del fake.hosts["host-2"]
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    memory = storage_paths._light_memory[center.id]
    assert "host-2" not in memory.requests and "host-2" not in memory.ignored
    fake.instance = "other"
    await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    memory = storage_paths._light_memory[center.id]
    assert set(memory.requests) <= {"host-1"} and "host-2" not in memory.after_full


async def test_light_failure_records_are_dropped_with_vanished_and_unreadable_hosts(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2", "host-3"))
    await run(monkeypatch, center, fake, T0)
    fake.light_broken = {"host-1", "host-2", "host-3"}
    await run(monkeypatch, center, fake, T0 + FIVE)
    memory = storage_paths._light_memory[center.id]
    assert memory.light_failed_at == dict.fromkeys(("host-1", "host-2", "host-3"), T0 + FIVE)
    # 失敗が続いても、時刻を書き換えるだけで増えない（回数は持たない）。
    for n in range(2, 10):
        await run(monkeypatch, center, fake, T0 + n * FIVE)
    assert len(memory.light_failed_at) == 3 and memory.light_failed_at["host-1"] == T0 + 9 * FIVE
    del fake.hosts["host-2"]
    fake.hosts["host-3"] = PathHost("esx-host-3", "disconnected", False)
    fake.light_broken = set()
    fake.light = {"host-1": {P1: "active", P2: "active"}}
    await run(monkeypatch, center, fake, T0 + 10 * FIVE)
    # 読めたホスト・消えたホスト・読めない状態のホストの記録は外す。
    assert memory.light_failed_at == {}


async def test_reset_forgets_every_light_record_of_the_old_vcenter(monkeypatch):
    # M12: 入れ替わった vCenter に同じ moid のホストがあっても、前の vCenter の記録を使わない。
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": {P1: "dead", P2: "active"}, "host-2": {P1: "active", "x": "active"}}
    fake.unreached = {"host-1", "host-2"}
    await run(monkeypatch, center, fake, T0 + FIVE)
    fake.unreached = set()
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    fake.light, fake.light_broken = {}, {"host-1"}
    await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    memory = storage_paths._light_memory[center.id]
    assert memory.after_full and memory.ignored and memory.light_failed_at
    fake.instance, fake.light_broken = "other", set()
    await run(monkeypatch, center, fake, T0 + 4 * FIVE)
    assert fake.light_calls[-1] == [] and fake.due_calls[-1] == ["host-1", "host-2"]
    assert memory.requests == {} and memory.after_full == {} and memory.light_failed_at == {}
    # ignored は新しい vCenter の full の結果だけ。
    assert memory.ignored == {"host-1": frozenset(), "host-2": frozenset()}


def test_requested_hosts_come_after_expired_and_before_failing():
    hosts = {m: PathHost(m, "connected", False) for m in ("a-new", "b-old", "c-req", "d-fail", "e-req")}
    now = T0 + FULL
    due = storage_paths.select_due_hosts(
        hosts,
        {"b-old": T0, "c-req": now, "d-fail": T0, "e-req": now},
        now=now,
        full_interval=FULL,
        interval=timedelta(seconds=300),
        retries={"d-fail": storage_paths.HostRetry(1, now - timedelta(minutes=10))},
        requested={"e-req": now - timedelta(minutes=2), "c-req": now - timedelta(minutes=1), "d-fail": now},
    )
    # 要求は、初めて・期限の来たホストの後ろ（E2a の並びを飢えさせない）。失敗の続くホストは
    # 要求があっても読み直しの間隔に従う。
    assert due == ["a-new", "b-old", "e-req", "c-req", "d-fail"]


async def add_event(center, event_type, host_moid, at, *, role="host"):
    async with session_scope() as session:
        event = EventRecord(
            vcenter_id=center.id, occurred_at=at, event_type=event_type, vmware_key=hash((event_type, at, host_moid)) % 10**6,
        )
        session.add(event)
        await session.flush()
        session.add(EventEntity(
            event_id=event.id, vcenter_id=center.id, role=role, position=0, is_primary=True,
            entity_type="HostSystem", entity_moid=host_moid, entity_name="esx",
        ))


@BOTH_DBS
async def test_pdl_and_apd_events_after_the_last_full_request_a_full(monkeypatch, incident_db):
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2", "host-3"))
    await run(monkeypatch, center, fake, T0)
    await add_event(center, "esx.problem.scsi.device.state.permanentloss", "host-1", T0 + timedelta(minutes=2))
    await add_event(center, "esx.problem.storage.apd.start", "host-2", T0 + timedelta(minutes=3))
    # 対象でない種類・full より前の出来事・ホストでない役割は数えない。
    await add_event(center, "vim.event.HostConnectionLostEvent", "host-3", T0 + timedelta(minutes=2))
    await add_event(center, "esx.problem.storage.apd.start", "host-3", T0 - timedelta(minutes=1))
    await add_event(center, "esx.problem.storage.apd.start", "host-3", T0 + timedelta(minutes=2), role="vm")
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.calls[-1] == ["host-1", "host-2"] and result.event_hosts == 2
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.calls[-1] == []


# --- レビューの指摘（S1・N2・N3 ほか）------------------------------------------------------------


async def test_request_left_by_a_slow_light_is_read_before_the_light_next_run(monkeypatch):
    # S1 (a): light が残りを使い切って頼まれた full を始められなくても、次の回は light の前（E2a の
    # 並び）で読む。light が毎回遅くても、要求は 1 回待つだけ。
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": {P1: "dead", P2: "active"}, "host-2": {P1: "active", P2: "active"}}
    fake.luns["host-1"] = [lun(paths=((P1, "dead"), (P2, "active")))]
    fake.slow_light = True
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.due_calls[-1] == [] and fake.requested_calls[-1] == ["host-1"]
    assert result.read_hosts == 0 and result.requested_hosts == 1
    saved = await stored(center)
    assert "full を読めなかったホストが 1 台" in saved.status.paths_last_warning
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-1"] and fake.light_calls[-1] == ["host-2"]
    assert storage_paths._light_memory[center.id].requests == {}


async def test_light_change_seen_before_a_timeout_requests_a_full_next_run(monkeypatch):
    # light の途中の時間切れで見つけた変化: 変化の行を記録し、full の要求を持ち越す。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": {P1: "dead", P2: "active"}}
    fake.timeout_after_light = True
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    saved = await stored(center)
    assert [change[:3] for change in path_changes(saved)] == [("host-1", "change", P1)]
    assert result.light_changed_hosts == 1 and set(storage_paths._light_memory[center.id].requests) == {"host-1"}
    # 次の回の light は保存済みと同じ（dead）でも、持ち越した要求で full を読む。
    fake.timeout_after_light = False
    fake.luns["host-1"] = [lun(paths=((P1, "dead"), (P2, "active")))]
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-1"]
    assert len(path_changes(await stored(center))) == 1


async def test_light_order_puts_failed_hosts_last_and_unread_hosts_first(monkeypatch):
    # S1 (c)・N1: moid の順で先頭の 3 台が失敗して打ち切っても、次の回は読まなかったホストを先に、
    # 失敗したホストを後ろに読む。
    center = await add_center()
    moids = [f"host-{i:02d}" for i in range(1, 24)]
    fake = PyVmomiVCenter(moids)
    await run_real(monkeypatch, center, fake, T0)
    fake.light_failing = {"host-01", "host-02", "host-03"}
    result = await run_real(monkeypatch, center, fake, T0 + FIVE)
    assert fake.light_requested == [moids[:20], ["host-01"], ["host-02"], ["host-03"]]
    assert (result.light_failed_hosts, result.light_skipped_hosts) == (3, 20)
    saved = await stored(center)
    assert "light の読み取りに失敗したホストが 3 台" in saved.status.paths_last_warning
    assert "light を読まなかったホストが 20 台" in saved.status.paths_last_warning
    fake.light_failing = set()
    result = await run_real(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.light_requested == [moids[3:], moids[:3]]
    assert result.light_hosts == 23 and storage_paths._light_memory[center.id].light_failed_at == {}


async def test_timeout_during_the_light_is_saved_with_the_due_full_and_light_failures(monkeypatch):
    # S1 (d): E2a の並びの full を読んだあと、light の要求が上限まで返らない。読めた full を保存し、
    # 要求中だった light のホストを失敗に数えて警告に残し、次の回は後ろに回す。
    center = await add_center()
    fake = PyVmomiVCenter(["host-1", "host-2", "host-3"])
    await run_real(monkeypatch, center, fake, T0)
    fake.hosts.append("host-0")
    fake.light_blocking = {"host-2"}
    fake.release = threading.Event()  # 1 回目の後始末で合図が立っている
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.3})
    result = await run_real(monkeypatch, center, fake, T0 + FIVE, settings)
    # 時間切れの後も読み取りのスレッドは 1 台ずつの読み直しを続けるので、最初の要求だけを見る。
    assert fake.requested == ["host-0"] and fake.light_requested[0] == ["host-1", "host-2", "host-3"]
    assert result.read_hosts == 1 and not result.complete
    assert result.light_failed_hosts == 3 and result.light_hosts == 0
    saved = await stored(center)
    assert saved.status.paths_last_error is None
    assert "light の読み取りに失敗したホストが 3 台" in saved.status.paths_last_warning
    assert set(saved.status.paths_full_read_at) == {"host-0", "host-1", "host-2", "host-3"}
    memory = storage_paths._light_memory[center.id]
    assert set(memory.light_failed_at) == {"host-1", "host-2", "host-3"}
    fake.light_blocking = set()
    fake.release = threading.Event()
    await run_real(monkeypatch, center, fake, T0 + 2 * FIVE)
    # host-0 は記録が無いので先、失敗した 3 台はその後ろ。
    assert fake.light_requested == [["host-0", "host-1", "host-2", "host-3"]]
    assert memory.light_failed_at == {}


async def test_timeout_before_any_full_is_saved_as_a_success_with_the_unread_count(monkeypatch):
    # S1 (d): full が 1 台も読めなかった回も、一覧を読めていれば成功として記録し、未読の台数を残す。
    center = await add_center()
    fake = PyVmomiVCenter(["host-1", "host-2"])
    fake.blocking = {"host-1"}
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.3})
    result = await run_real(monkeypatch, center, fake, T0, settings)
    assert result.read_hosts == 0 and result.due_hosts == 2 and not result.complete
    saved = await stored(center)
    assert saved.status.paths_last_success_at is not None and saved.status.paths_last_error is None
    assert "full を読めなかったホストが 1 台" in saved.status.paths_last_warning
    assert "full の読み取りに失敗したホストが 1 台" in saved.status.paths_last_warning


async def test_light_is_not_read_when_the_vcenter_was_replaced(monkeypatch):
    # N3: instanceUuid が変わった回は、前の vCenter の full の時期で light を選ばない。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.instance = "other"
    fake.light = {"host-1": {P1: "dead", P2: "active"}}
    await run(monkeypatch, center, fake, T0 + FIVE)
    # 入れ替わりの回は全ホストが「初めて」で full に並ぶので、light の選択そのものも空であることを見る。
    assert fake.light_selected[-1] == [] and fake.light_calls[-1] == [] and fake.due_calls[-1] == ["host-1"]
    assert fake.requested_calls[-1] == []


async def test_events_of_another_vcenter_do_not_request_a_full(monkeypatch):
    # N2: 別の vCenter の、同じ moid のホストの PDL は、この vCenter の full を頼まない。
    center = await add_center()
    other = await add_center("other")
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    await add_event(other, "esx.problem.scsi.device.state.permanentloss", "host-1", T0 + timedelta(minutes=2))
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.calls[-1] == [] and result.event_hosts == 0


async def test_future_events_do_not_request_a_full(monkeypatch):
    # 時計のずれで今より先の時刻のイベントは、合図に数えない（毎回 full になるのを防ぐ）。
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    later = T0 + FIVE + timedelta(hours=1)
    await add_event(center, "esx.problem.storage.apd.timeout", "host-1", later)
    await add_event(center, "esx.problem.storage.apd.timeout", "host-2", later)
    await add_event(center, "esx.problem.storage.apd.start", "host-2", T0 + timedelta(minutes=2))
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    # host-2 は、未来の行に隠れずに、正しい時刻のイベントで頼む。
    assert fake.due_calls[-1] == ["host-2"] and result.event_hosts == 1


# --- PR #643 の Codex の指摘 ---------------------------------------------------------------------


@BOTH_DBS
async def test_light_change_is_kept_when_the_requested_full_of_the_same_run_sees_a_recovery(
    monkeypatch, incident_db
):
    # 指摘 1: light が active → dead を見て (c) の full を頼み、その full が active に戻っていた。
    # light の変化を先に保存してから full を当てるので、障害と回復の 2 行が時刻の順に残る。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": {P1: "dead", P2: "active"}}
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-1"] and result.read_hosts == 1
    saved = await stored(center)
    changes = [c for c in saved.changes if c.key == PATH]
    assert [(c.element, json.loads(c.new_value)["state"]) for c in changes] == [(P1, "dead"), (P1, "active")]
    assert as_utc(changes[0].observed_at) == T0 + FIVE + timedelta(milliseconds=500)
    assert as_utc(changes[1].observed_at) == T0 + FIVE + timedelta(seconds=1)
    assert as_utc(changes[0].changed_after) == T0 and as_utc(changes[1].changed_after) == T0 + FIVE
    assert saved.rows["host-1", PATH, P1].value["state"] == "active"
    assert result.light_changed_hosts == 1


async def test_light_and_requested_full_with_the_same_state_make_one_change_row(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": {P1: "dead", P2: "active"}}
    fake.luns["host-1"] = [lun(paths=((P1, "dead"), (P2, "active")))]
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-1"]
    changes = path_changes(await stored(center))
    assert [(c[2], json.loads(c[3])["state"]) for c in changes] == [(P1, "dead")]


async def test_light_is_not_applied_to_hosts_whose_full_was_read_before_the_light(monkeypatch):
    # 順序の (a) で full を読んだホストは light を読まないので、light の値は保存に混ざらない。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": {P1: "dead", P2: "active"}}
    await run(monkeypatch, center, fake, T0 + FULL)
    assert fake.due_calls[-1] == ["host-1"] and fake.light_calls[-1] == []
    assert path_changes(await stored(center)) == []


async def test_light_reads_every_host_in_turn_when_only_part_fits_in_a_run(monkeypatch):
    # 指摘 2: 60 台のうち 1 回に 20 台しか読めない配分でも、3 回で全ホストを 1 回ずつ読む
    # （最後に light を読めた時刻の古い順。読まなかったホストを覚えて先に読む）。
    center = await add_center()
    moids = [f"host-{i:02d}" for i in range(1, 61)]
    fake = FakeVCenter(moids)
    await run(monkeypatch, center, fake, T0)
    fake.light = {m: {P1: "active", P2: "active"} for m in moids}
    fake.light_budget = 20
    read: list[str] = []
    for n in (1, 2, 3):
        result = await run(monkeypatch, center, fake, T0 + n * FIVE)
        assert result.light_hosts == 20 and result.light_skipped_hosts == 40
        read += fake.light_calls[-1][:20]
    assert sorted(read) == moids
    # 4 回目は、いちばん前に読んだ最初の 20 台に戻る。
    await run(monkeypatch, center, fake, T0 + 4 * FIVE)
    assert fake.light_calls[-1][:20] == read[:20]
    assert len(storage_paths._light_memory[center.id].light_read_at) == 60
    # 消えたホストと読めないホストの記録は外す（記録はホストの数で頭打ち）。
    for moid in moids[50:]:
        del fake.hosts[moid]
    fake.hosts["host-01"] = PathHost("esx-host-01", "connected", True)
    await run(monkeypatch, center, fake, T0 + 5 * FIVE)
    assert set(storage_paths._light_memory[center.id].light_read_at) == set(moids[1:50])


async def test_hosts_left_by_a_light_abort_are_read_before_the_hosts_read_last_time(monkeypatch):
    # 打ち切りで読まなかったホストも、前の回に読めたホストより先に読む（失敗したホストは後ろ）。
    center = await add_center()
    moids = [f"host-{i:02d}" for i in range(1, 44)]
    fake = PyVmomiVCenter(moids)
    await run_real(monkeypatch, center, fake, T0)
    fake.light_failing = {"host-21", "host-22", "host-23"}
    await run_real(monkeypatch, center, fake, T0 + FIVE)
    assert fake.light_requested == [moids[:20], moids[20:40], ["host-21"], ["host-22"], ["host-23"]]
    fake.light_failing = set()
    await run_real(monkeypatch, center, fake, T0 + 2 * FIVE)
    # 読まなかった 20 台（host-24〜43）→ 前の回に読めた 20 台 → 失敗した 3 台。
    assert fake.light_requested == [moids[23:43], moids[:20], moids[20:23]]


async def test_a_host_whose_full_was_read_waits_behind_hosts_not_read_for_longer(monkeypatch):
    # full でもパスの状態を読んだので、そのホストの light は、長く読んでいないホストより後にする。
    center = await add_center()
    moids = ["host-01", "host-02", "host-03"]
    fake = FakeVCenter(moids)
    await run(monkeypatch, center, fake, T0)
    fake.light = {m: {P1: "active", P2: "active"} for m in moids}
    fake.light_budget = 1
    await add_event(center, "esx.problem.scsi.device.state.permanentloss", "host-03", T0 + timedelta(minutes=2))
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.due_calls[-1] == ["host-03"] and fake.light_calls[-1][:1] == ["host-01"]
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.light_selected[-1] == ["host-02", "host-01", "host-03"]


# --- PR E3: ばたつくパスの full の要求の抑え -------------------------------------------------------

DOWN, UP = {P1: "dead", P2: "active"}, {P1: "active", P2: "active"}


def flap(fake, moid, state):
    """light と full の両方で、ホストのパス P1 を state にする（dead のとき LUN は degraded）。"""
    fake.light[moid] = DOWN if state == "dead" else UP
    fake.luns[moid] = [
        lun(paths=((P1, state), (P2, "active")), operational=("degraded",) if state == "dead" else ("ok",))
    ]


def lun_states(saved, moid="host-1"):
    return [json.loads(c.new_value)["operational"] for c in saved.changes if c.key == LUN and c.moid == moid]


async def test_one_drop_and_recovery_read_a_full_both_times(monkeypatch):
    # 1 回落ちて戻っただけなら、落ちた回と戻った回の両方で full を読み、LUN の状態を遅らせない。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    flap(fake, "host-1", "dead")
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-1"] and result.throttled_hosts == 0
    flap(fake, "host-1", "active")
    result = await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.requested_calls[-1] == ["host-1"] and result.throttled_hosts == 0
    assert lun_states(await stored(center))[-2:] == [["degraded"], ["ok"]]


async def test_third_change_within_the_window_is_deferred_and_every_change_is_recorded(monkeypatch):
    # 最短の間隔（既定 15 分）の窓の中で、light の状態の変化で頼む full はホストごとに 2 回まで。
    # 3 回目は見送るが、パスの変化の行は抑えずに記録し、見送った台数を警告に残す。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    flap(fake, "host-1", "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    flap(fake, "host-1", "active")
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    flap(fake, "host-1", "dead")
    result = await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.requested_calls[-1] == [] and result.throttled_hosts == 1
    assert result.light_changed_hosts == 1
    saved = await stored(center)
    assert [json.loads(c[3])["state"] for c in path_changes(saved)] == ["dead", "active", "dead"]
    assert "full を見送ったホストが 1 台" in saved.status.paths_last_warning


async def test_deferred_full_is_read_once_in_the_first_run_after_the_window_opens(monkeypatch):
    # 見送ったまま状態が落ち着いたホストも、窓が明けた最初の回に 1 回 full を読み、最後の状態の LUN を確かめる
    # （full の間隔まで LUN を読まないままにしない）。読んだら、それ以上は頼まない。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    for index, state in enumerate(("dead", "active", "dead"), start=1):
        flap(fake, "host-1", state)
        await run(monkeypatch, center, fake, T0 + index * FIVE)
    assert lun_states(await stored(center))[-1] == ["ok"]
    # 窓の中（T0+5 分・T0+10 分に頼んだ 2 回がまだ窓の内）は読まない。
    await run(monkeypatch, center, fake, T0 + 3 * FIVE + timedelta(minutes=2))
    assert fake.due_calls[-1] == [] and fake.requested_calls[-1] == []
    # T0+5 分の要求が窓から外れた最初の回に、(a) で 1 回読む。
    await run(monkeypatch, center, fake, T0 + 4 * FIVE)
    assert fake.due_calls[-1] == ["host-1"]
    assert lun_states(await stored(center))[-1] == ["degraded"]
    await run(monkeypatch, center, fake, T0 + 5 * FIVE)
    assert fake.due_calls[-1] == [] and fake.requested_calls[-1] == []
    assert storage_paths._light_memory[center.id].deferred == {}


async def test_change_is_asked_for_a_full_again_once_the_window_has_room(monkeypatch):
    # 窓の中の要求が 2 回に満たなくなれば、状態の変化でまた頼む（最後に頼んでから 15 分は待たない）。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    flap(fake, "host-1", "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    flap(fake, "host-1", "active")
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    flap(fake, "host-1", "dead")
    result = await run(monkeypatch, center, fake, T0 + 4 * FIVE)
    assert fake.requested_calls[-1] == ["host-1"] and result.throttled_hosts == 0


async def test_full_request_window_is_per_host(monkeypatch):
    # 1 台がばたついても、ほかのホストの状態の変化はすぐに full を頼む。
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    for index, state in enumerate(("dead", "active"), start=1):
        flap(fake, "host-1", state)
        await run(monkeypatch, center, fake, T0 + index * FIVE)
    flap(fake, "host-1", "dead")
    flap(fake, "host-2", "dead")
    result = await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.requested_calls[-1] == ["host-2"] and result.throttled_hosts == 1


async def test_name_mismatch_is_not_throttled_by_the_state_change_interval(monkeypatch):
    # 名前の食い違い（パスの追加・削除）は、状態の変化の間隔に関わらず頼む（同じ食い違いの抑えは E2b のまま）。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": DOWN}
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-1"]
    fake.light = {"host-1": {**UP, "vmhba4:C0:T0:L1": "active"}}
    result = await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.requested_calls[-1] == ["host-1"] and result.throttled_hosts == 0


async def test_event_request_is_not_throttled_by_the_state_change_interval(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    fake.light = {"host-1": DOWN}
    await run(monkeypatch, center, fake, T0 + FIVE)
    await add_event(center, "esx.problem.storage.apd.start", "host-1", T0 + FIVE + timedelta(minutes=2))
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-1"]


async def test_full_request_window_record_is_bounded_and_dropped_with_the_host(monkeypatch):
    # 記録はホストごとに時刻 2 つまで（ばたつきが続いても増えない）。消えた・読めないホストの記録は外す。
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    for index in range(1, 7):
        flap(fake, "host-1", "dead" if index % 2 else "active")
        flap(fake, "host-2", "dead" if index % 2 else "active")
        await run(monkeypatch, center, fake, T0 + index * FIVE)
    memory = storage_paths._light_memory[center.id]
    assert set(memory.change_requested_at) == {"host-1", "host-2"}
    assert all(len(times) <= 2 for times in memory.change_requested_at.values())
    assert set(memory.deferred) == {"host-1", "host-2"}
    del fake.hosts["host-2"]
    fake.hosts["host-1"] = PathHost("esx-host-1", "connected", True)
    await run(monkeypatch, center, fake, T0 + 9 * FIVE)
    assert memory.change_requested_at == {} and memory.deferred == {}


async def test_minimum_full_request_interval_follows_the_settings():
    settings = Settings(storage_paths_interval_seconds=600, storage_paths_full_interval_seconds=1200)
    # full の間隔の 4 分の 1 と、ジョブの間隔の大きいほう。
    assert storage_paths.change_full_interval(settings) == timedelta(seconds=600)
    assert storage_paths.change_full_interval(Settings()) == timedelta(minutes=15)


# --- PR E3: localDisk（ホスト）と local（データストア）の不一致 --------------------------------------


async def add_mapping(center, element, *, datastore="datastore-1", closed=False):
    async with session_scope() as session:
        session.add(InventoryDatastoreDevice(
            vcenter_id=center.id, datastore_moid=datastore, datastore_name="ds", device_element=element,
            disk_name=element.split("/")[-1], valid_from=T0 - FULL, valid_to=T0 - FIVE if closed else None,
            observed_at=T0 - FULL,
        ))


def disk(name, *, local, key):
    return LunReading(
        key=key, canonical_name=name, lun_type="disk", local_disk=local, operational=("ok",),
        policy="VMW_PSP_RR", paths=((PathReading(f"vmhba2:C0:T0:{key}", "active", "vmhba2")),),
    )


@BOTH_DBS
async def test_luns_whose_local_flag_disagrees_with_the_datastore_mapping_are_counted(monkeypatch, incident_db):
    # ホストは localDisk=True（修飾つきの要素）、データストアは local=False（修飾なし）と見た LUN と、
    # その逆の LUN を数え、件数だけを警告に残す（デバイス ID は出さない）。
    center = await add_center()
    await add_mapping(center, "naa.6000a")  # ホストはローカル、データストアは共有 → 不一致
    await add_mapping(center, "host-1/naa.6000b")  # ホストは共有、データストアはローカル → 不一致
    await add_mapping(center, "naa.6000c")  # どちらも共有 → 一致
    await add_mapping(center, "host-2/naa.6000d")  # ほかのホストのローカル → 数えない
    await add_mapping(center, "naa.6000e", closed=True)  # 閉じた対応 → 数えない
    await add_mapping(center, "host-1/mpx.vmhba0:c0:t0:l0")  # naa・eui 以外は常に修飾 → 数えない
    fake = FakeVCenter(("host-1",))
    fake.luns["host-1"] = [
        disk("naa.6000A", local=True, key="L1"),
        disk("naa.6000B", local=False, key="L2"),
        disk("naa.6000C", local=False, key="L3"),
        disk("naa.6000D", local=False, key="L4"),
        disk("naa.6000E", local=True, key="L5"),
        disk("mpx.vmhba0:C0:T0:L0", local=True, key="L6"),
    ]
    result = await run(monkeypatch, center, fake, T0)
    assert result.local_mismatched_luns == 2
    warning = (await stored(center)).status.paths_last_warning
    assert "共有かローカルかの判定が、データストアの対応と食い違う LUN が、ホストごとに数えて 2 個" in warning
    assert "naa." not in warning


async def test_no_local_mismatch_warning_without_a_mapping(monkeypatch):
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    fake.luns["host-1"] = [disk("naa.6000a", local=True, key="L1")]
    result = await run(monkeypatch, center, fake, T0)
    assert result.local_mismatched_luns == 0
    assert (await stored(center)).status.paths_last_warning is None


async def test_local_mismatch_is_counted_only_for_hosts_read_by_full_in_the_run(monkeypatch):
    # light だけの回は LUN を読まないので数えない（前の回の件数を引き継がない）。
    center = await add_center()
    await add_mapping(center, "naa.6000a")
    fake = FakeVCenter(("host-1",))
    fake.luns["host-1"] = [disk("naa.6000a", local=True, key="L1")]
    assert (await run(monkeypatch, center, fake, T0)).local_mismatched_luns == 1
    fake.light = {"host-1": {"vmhba2:C0:T0:L1": "active"}}
    assert (await run(monkeypatch, center, fake, T0 + FIVE)).local_mismatched_luns == 0


async def test_full_request_window_allows_the_read_to_start_a_little_after_the_job(monkeypatch):
    # 記録は読み始めの時刻（ジョブの時刻より遅れる）なので、判定にジョブの間隔の半分の余裕を持たせる。
    # 余裕が無いと、最初の要求が窓から外れるちょうどの回に頼めず、1 回分（5 分）遅れる。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    fake.lag = timedelta(seconds=10)
    await run(monkeypatch, center, fake, T0)
    flap(fake, "host-1", "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    flap(fake, "host-1", "active")
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.requested_calls[-1] == ["host-1"]
    flap(fake, "host-1", "dead")
    await run(monkeypatch, center, fake, T0 + 4 * FIVE)
    assert fake.requested_calls[-1] == ["host-1"]


async def test_host_asked_for_a_full_by_a_name_mismatch_is_not_counted_as_throttled(monkeypatch):
    # 状態の変化では見送る窓の内でも、名前の食い違いで full を頼んだホストは「見送った」に数えない。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    for index, state in enumerate(("dead", "active"), start=1):
        flap(fake, "host-1", state)
        await run(monkeypatch, center, fake, T0 + index * FIVE)
    fake.light = {"host-1": {**DOWN, "vmhba4:C0:T0:L1": "active"}}
    result = await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.requested_calls[-1] == ["host-1"] and result.throttled_hosts == 0
    assert "見送った" not in ((await stored(center)).status.paths_last_warning or "")
    assert storage_paths._light_memory[center.id].deferred == {}


# --- PR E3: 1 回に要求で読む full の台数の上限 ------------------------------------------------------


async def test_requested_fulls_are_capped_per_run_and_the_rest_are_read_in_later_runs(monkeypatch):
    # 一斉の変化でも、パスの変化は light でその回に全部記録し、要求で読む full だけを 1 回あたりの上限で区切る。
    # 超えた分は持ち越し、次の回の (a) で要求の古い順に同じ上限で読む。溜まっている台数は警告に出す。
    monkeypatch.setattr(storage_paths, "REQUESTED_FULLS_PER_RUN", 2)
    center = await add_center()
    hosts = tuple(f"host-{i}" for i in range(1, 6))
    fake = FakeVCenter(hosts)
    await run(monkeypatch, center, fake, T0)
    for moid in hosts:
        flap(fake, moid, "dead")
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-1", "host-2"] and result.requested_hosts == 3
    saved = await stored(center)
    assert len(path_changes(saved)) == 5
    assert "まだ読んでいないホストが 3 台" in saved.status.paths_last_warning
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-3", "host-4"] and fake.requested_calls[-1] == []
    result = await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.due_calls[-1] == ["host-5"] and result.requested_hosts == 0
    saved = await stored(center)
    assert all(lun_states(saved, moid)[-1] == ["degraded"] for moid in hosts)


async def test_carried_requests_read_in_the_run_leave_less_room_for_new_requests(monkeypatch):
    # 持ち越した要求を (a) で読んだ回は、その台数だけ (c) で読む台数を減らす（合わせて上限まで）。
    monkeypatch.setattr(storage_paths, "REQUESTED_FULLS_PER_RUN", 2)
    center = await add_center()
    hosts = tuple(f"host-{i}" for i in range(1, 6))
    fake = FakeVCenter(hosts)
    await run(monkeypatch, center, fake, T0)
    for moid in hosts[:3]:
        flap(fake, moid, "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-1", "host-2"]
    flap(fake, "host-4", "dead")
    flap(fake, "host-5", "dead")
    result = await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-3"] and fake.requested_calls[-1] == ["host-4"]
    assert result.requested_hosts == 1


def test_cap_on_carried_requests_does_not_hold_back_new_or_expired_hosts():
    # 上限は要求で読むホストだけに掛ける。初めてのホスト・期限の来たホストは E2a の決定のまま全部読む。
    hosts = {m: PathHost(m, "connected", False) for m in ("a-new", "b-new", "c-old", "d-req", "e-req", "f-req")}
    now = T0 + FULL
    due = storage_paths.select_due_hosts(
        hosts,
        {"c-old": T0, "d-req": now, "e-req": now, "f-req": now},
        now=now,
        full_interval=FULL,
        interval=timedelta(seconds=300),
        retries={},
        requested={"d-req": now - timedelta(minutes=3), "e-req": now - timedelta(minutes=2), "f-req": now},
        requested_limit=2,
    )
    assert due == ["a-new", "b-new", "c-old", "d-req", "e-req"]


def test_requested_fulls_per_run_and_fulls_per_window_are_fixed_constants():
    assert storage_paths.REQUESTED_FULLS_PER_RUN == 50
    assert storage_paths.CHANGE_FULLS_PER_WINDOW == 2


# --- PR E3 のレビュー: イベントの要求の並び・再起動・見送りの並び・食い違いの数え方 ------------------


async def add_events(center, event_type, host_moids, at):
    async with session_scope() as session:
        for index, moid in enumerate(host_moids):
            event = EventRecord(vcenter_id=center.id, occurred_at=at, event_type=event_type, vmware_key=900000 + index)
            session.add(event)
            await session.flush()
            session.add(EventEntity(
                event_id=event.id, vcenter_id=center.id, role="host", position=0, is_primary=True,
                entity_type="HostSystem", entity_moid=moid, entity_name="esx",
            ))


async def test_event_host_is_read_next_run_even_when_carried_requests_fill_the_cap(monkeypatch):
    # PDL・APD のイベントは障害の合図なので、持ち越しの要求より先に読む（持ち越しが上限を埋め続けても押し出されない）。
    monkeypatch.setattr(storage_paths, "REQUESTED_FULLS_PER_RUN", 2)
    center = await add_center()
    hosts = tuple(f"host-{i}" for i in range(1, 7))
    fake = FakeVCenter(hosts)
    await run(monkeypatch, center, fake, T0)
    for moid in hosts[:4]:
        flap(fake, moid, "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-1", "host-2"]
    await add_event(center, "esx.problem.storage.apd.start", "host-6", T0 + FIVE + timedelta(minutes=2))
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-6", "host-3"]
    await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.due_calls[-1] == ["host-4"]


async def test_event_hosts_are_read_oldest_event_first_and_carried_requests_are_not_starved(monkeypatch):
    # イベントのホストどうしはイベントの時刻の古い順。full を読めば合図が消えるので、列は進み、持ち越しも読む。
    monkeypatch.setattr(storage_paths, "REQUESTED_FULLS_PER_RUN", 2)
    center = await add_center()
    hosts = tuple(f"host-{i}" for i in range(1, 6))
    fake = FakeVCenter(hosts)
    await run(monkeypatch, center, fake, T0)
    for moid in ("host-3", "host-4", "host-5"):
        flap(fake, moid, "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-3", "host-4"]
    pdl = "esx.problem.scsi.device.state.permanentloss"
    await add_event(center, pdl, "host-2", T0 + FIVE + timedelta(minutes=1))
    await add_event(center, pdl, "host-1", T0 + FIVE + timedelta(minutes=2))
    await add_event(center, pdl, "host-3", T0 + FIVE + timedelta(minutes=3))
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-2", "host-1"]
    await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.due_calls[-1] == ["host-3", "host-5"]
    result = await run(monkeypatch, center, fake, T0 + 4 * FIVE)
    assert fake.due_calls[-1] == [] and result.requested_hosts == 0


async def test_mass_pdl_on_every_host_finishes_in_the_same_number_of_runs(monkeypatch):
    # 500 台の一斉の PDL: 1 回 50 台ずつ、10 回で全台を 1 回ずつ読む（イベントを先にしても回数は変わらない）。
    center = await add_center()
    hosts = tuple(f"host-{i:03d}" for i in range(500))
    fake = FakeVCenter(hosts)
    await run(monkeypatch, center, fake, T0)
    await add_events(center, "esx.problem.scsi.device.state.permanentloss", hosts, T0 + timedelta(minutes=2))
    read: list[str] = []
    for index in range(1, 12):
        await run(monkeypatch, center, fake, T0 + index * FIVE)
        if not fake.due_calls[-1]:
            break
        read += fake.due_calls[-1]
    assert index == 11 and sorted(read) == sorted(hosts)


async def test_restart_requests_a_full_for_hosts_whose_path_change_has_no_full_after_it(monkeypatch):
    # 再起動で持ち越しと見送りの記録が消えても、保存済みの変化の行と full の時刻から、変化のあとに full を
    # 読めていないホストを要求に戻す（同じ回の (c) で full を読んだホストは戻さない）。
    monkeypatch.setattr(storage_paths, "REQUESTED_FULLS_PER_RUN", 1)
    center = await add_center()
    hosts = ("host-1", "host-2", "host-3")
    fake = FakeVCenter(hosts)
    await run(monkeypatch, center, fake, T0)
    for moid in hosts:
        flap(fake, moid, "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.requested_calls[-1] == ["host-1"]
    storage_paths._light_memory.clear()
    result = await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-2"]
    assert set(storage_paths._light_memory[center.id].requests) == {"host-3"} and result.requested_hosts == 1
    await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.due_calls[-1] == ["host-3"]


async def test_no_restart_request_without_a_restart(monkeypatch):
    # 再起動でない回は、変化の行を読み直さない（プロセスの中の記録だけを使う）。
    center = await add_center()
    fake = FakeVCenter(("host-1",))
    await run(monkeypatch, center, fake, T0)
    flap(fake, "host-1", "dead")
    fake.reasons["host-1"] = "missing"
    await run(monkeypatch, center, fake, T0 + FIVE)
    storage_paths._retries.clear()
    storage_paths._light_memory[center.id].requests.clear()
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == []


async def test_deferred_hosts_are_read_oldest_first_and_a_new_change_keeps_the_older_time(monkeypatch):
    # 窓が明けた見送りは、見送った時刻の古い順。上限で待つあいだに再び変わって要求の時刻が新しくなっても、
    # 古いほうの時刻で並べる（並びが下がらない）。
    monkeypatch.setattr(storage_paths, "REQUESTED_FULLS_PER_RUN", 1)
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2", "host-3"))
    await run(monkeypatch, center, fake, T0)
    memory = storage_paths._light_memory[center.id]
    memory.deferred.update({"host-2": T0 + timedelta(minutes=1), "host-1": T0 + timedelta(minutes=2)})
    await run(monkeypatch, center, fake, T0 + FIVE)
    assert fake.due_calls[-1] == ["host-2"]
    memory.deferred.update({"host-3": T0 + timedelta(minutes=1)})
    memory.requests.update({"host-3": T0 + 2 * FIVE})
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-3"]


async def test_local_mismatch_ignores_mappings_of_another_vcenter(monkeypatch):
    center = await add_center()
    other = await add_center("other")
    await add_mapping(other, "naa.6000a")
    fake = FakeVCenter(("host-1",))
    fake.luns["host-1"] = [disk("naa.6000a", local=True, key="L1")]
    assert (await run(monkeypatch, center, fake, T0)).local_mismatched_luns == 0


async def test_local_mismatch_does_not_count_luns_whose_local_disk_is_unknown(monkeypatch):
    # ホストの localDisk が None（分からない）の LUN は、食い違いに数えない（毎回の警告にしない）。
    center = await add_center()
    await add_mapping(center, "host-1/naa.6000a")
    await add_mapping(center, "host-1/naa.6000b")
    fake = FakeVCenter(("host-1",))
    fake.luns["host-1"] = [disk("naa.6000a", local=None, key="L1"), disk("naa.6000b", local=False, key="L2")]
    assert (await run(monkeypatch, center, fake, T0)).local_mismatched_luns == 1


async def test_local_mismatch_counts_each_host_lun_once(monkeypatch):
    # 数える単位は「ホストごとの LUN」（同じ共有の LUN を 2 台のホストがローカルと見たら 2）。
    center = await add_center()
    await add_mapping(center, "naa.6000a")
    fake = FakeVCenter(("host-1", "host-2"))
    fake.luns["host-1"] = [disk("naa.6000a", local=True, key="L1")]
    fake.luns["host-2"] = [disk("naa.6000a", local=True, key="L1")]
    result = await run(monkeypatch, center, fake, T0)
    assert result.local_mismatched_luns == 2
    assert "ホストごとに数えて 2 個" in (await stored(center)).status.paths_last_warning


def break_save_after_persist(monkeypatch):
    """保存（``persist_storage_paths``）を最後まで走らせてから失敗させる（書き込みは巻き戻る。commit の失敗を模す）。"""
    original = storage_paths.storage_jobs.save_under_lock

    async def save(settings, vcenter_id, persist):
        async def broken(session):
            await persist(session)
            raise RuntimeError("commit failed")

        return await original(settings, vcenter_id, broken)

    monkeypatch.setattr(storage_paths.storage_jobs, "save_under_lock", save)
    return lambda: monkeypatch.setattr(storage_paths.storage_jobs, "save_under_lock", original)


@pytest.mark.parametrize("failure", ["load", "read", "save"])
async def test_restart_requests_are_rebuilt_when_the_first_run_after_the_restart_fails(monkeypatch, failure):
    # 再起動のあとの最初の回が失敗したら（時期の読み込み・vCenter の読み取り・保存のどこでも）、
    # 次の回にもう一度、変化の行から要求を起こし直す（記憶だけが「起こし直した」ことにならない）。
    monkeypatch.setattr(storage_paths, "REQUESTED_FULLS_PER_RUN", 1)
    center = await add_center()
    hosts = ("host-1", "host-2", "host-3")
    fake = FakeVCenter(hosts)
    await run(monkeypatch, center, fake, T0)
    for moid in hosts:
        flap(fake, moid, "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    storage_paths._light_memory.clear()
    load = storage_paths._load_schedule

    async def broken_load(*args, **kwargs):
        raise RuntimeError("db")

    def broken_read(*args, **kwargs):
        raise RuntimeError("vcenter")

    if failure == "load":
        monkeypatch.setattr(storage_paths, "_load_schedule", broken_load)
        result = await run(monkeypatch, center, fake, T0 + 2 * FIVE)
        monkeypatch.setattr(storage_paths, "_load_schedule", load)
    elif failure == "read":
        monkeypatch.setattr(storage_paths, "read_vcenter_paths", broken_read)
        result = await storage_paths.sync_storage_paths_once(require_settings(), center, now=T0 + 2 * FIVE)
    else:
        restore = break_save_after_persist(monkeypatch)
        result = await run(monkeypatch, center, fake, T0 + 2 * FIVE)
        restore()
    assert result.error
    await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.due_calls[-1] == ["host-2"]
    assert set(storage_paths._light_memory[center.id].requests) == {"host-3"}


async def test_restart_requests_are_not_rebuilt_after_the_first_successful_run(monkeypatch):
    # 再起動のあとの最初の回が成功したら、次の回からは変化の行を読み直さない。
    monkeypatch.setattr(storage_paths, "REQUESTED_FULLS_PER_RUN", 1)
    center = await add_center()
    hosts = ("host-1", "host-2", "host-3")
    fake = FakeVCenter(hosts)
    await run(monkeypatch, center, fake, T0)
    for moid in hosts:
        flap(fake, moid, "dead")
    await run(monkeypatch, center, fake, T0 + FIVE)
    storage_paths._light_memory.clear()
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert fake.due_calls[-1] == ["host-2"]
    storage_paths._light_memory[center.id].requests.clear()
    await run(monkeypatch, center, fake, T0 + 3 * FIVE)
    assert fake.due_calls[-1] == []


async def test_a_failed_save_does_not_advance_the_light_memory_or_the_retries(monkeypatch):
    # 保存が失敗して DB が巻き戻ったら、プロセスの中の記録（要求・見送り・窓の回数・再試行）も進めない。
    # 次の回は、読んだことにならなかった要求と変化を、もう一度読む。
    center = await add_center()
    fake = FakeVCenter(("host-1", "host-2"))
    await run(monkeypatch, center, fake, T0)
    memory = storage_paths._light_memory[center.id]
    memory.requests["host-1"] = T0 + timedelta(minutes=1)
    flap(fake, "host-2", "dead")
    fake.hosts["host-3"] = PathHost("esx-host-3", "connected", False)
    fake.luns["host-3"] = [lun()]
    fake.failed = {"host-3"}
    before = copy.deepcopy(memory.tables())
    retries = dict(storage_paths._retries[center.id])
    restore = break_save_after_persist(monkeypatch)
    result = await run(monkeypatch, center, fake, T0 + FIVE)
    restore()
    assert result.error
    assert fake.due_calls[-1] == ["host-3", "host-1"] and fake.requested_calls[-1] == ["host-2"]
    assert memory.tables() == before and storage_paths._retries[center.id] == retries
    fake.failed = set()
    await run(monkeypatch, center, fake, T0 + 2 * FIVE)
    assert sorted(fake.due_calls[-1]) == ["host-1", "host-3"] and fake.requested_calls[-1] == ["host-2"]
