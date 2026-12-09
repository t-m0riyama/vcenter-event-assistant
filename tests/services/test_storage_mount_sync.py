"""マウントの状態のジョブ（300 秒）を試験する（Issue #562 の PR E1）。

読み取りはジョブ専用のスレッドで、vCenter ごとのロックを持たずに行う。保存のトランザクションの
ときだけ ``inventory._locks[vcenter_id]`` を取る（計画書 2.3・2.5 の「保存のときのロック」）。
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import select

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.storage_mounts import (
    MountDatastore,
    MountHost,
    StorageMountRead,
)
from vcenter_event_assistant.collectors.storage_paths import MountReading
from vcenter_event_assistant.db.models import (
    InventoryEntityState,
    InventoryEntityStateChange,
    InventoryStorageSyncState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.jobs.scheduler import setup_scheduler
from vcenter_event_assistant.mocks.mock_inventory import (
    MOCK_HOST_MOID,
    mock_storage_mounts,
)
from vcenter_event_assistant.services import inventory, storage_mounts
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings

T0 = datetime(2026, 12, 9, tzinfo=timezone.utc)
KEY = "storage.mount"


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    monkeypatch.setattr(storage_mounts, "_reads", {})
    monkeypatch.setattr(storage_mounts, "_reads_closed", False)


async def add_center(name="test", *, enabled=True):
    async with session_scope() as session:
        center = VCenter(name=name, host="vc.example", username="test", password="test", is_enabled=enabled)
        session.add(center)
    return center


def mount(host="host-1", *, accessible=True):
    return MountReading(
        host=host,
        info=True,
        mounted=True,
        accessible=accessible,
        inaccessible_reason=None,
        access_mode="readWrite",
        mount_failed_reason=None,
        vmknic_name=True,
        vmknic_active=False,
        tcp_connections=1,
    )


def observed(start=None, *, hosts=None, datastores=None, instance="instance"):
    start = start or datetime.now(timezone.utc)
    return StorageMountRead(
        instance_uuid=instance,
        started_at=start,
        observed_at=start + timedelta(seconds=1),
        hosts={"host-1": MountHost("esx", "connected")} if hosts is None else hosts,
        datastores={"datastore-1": MountDatastore("NFS", True, True, [mount()])}
        if datastores is None
        else datastores,
    )


async def stored(center):
    async with session_scope() as session:
        rows = await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)
        )
        changes = await session.scalars(
            select(InventoryEntityStateChange).where(InventoryEntityStateChange.vcenter_id == center.id)
        )
        return Obj(
            rows={(row.moid, row.key, row.element): row for row in rows},
            changes=list(changes),
            status=await session.get(InventoryStorageSyncState, center.id),
            sync=await session.get(InventorySyncState, center.id),
        )


async def drain():
    for thread in tuple(storage_mounts._reads.values()):
        await asyncio.to_thread(thread.join, 5)


async def test_job_reads_and_saves_every_enabled_vcenter(monkeypatch):
    center = await add_center()
    await add_center("off", enabled=False)
    calls = []

    def read(vcenter, settings, *, deadline):
        calls.append((vcenter.name, threading.current_thread() is not threading.main_thread()))
        return observed()

    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", read)
    await storage_mounts.sync_storage_mounts(require_settings())
    await drain()
    # 読み取りは専用のスレッドで行い、無効な vCenter は読まない。
    assert calls == [("test", True)]
    saved = await stored(center)
    assert set(saved.rows) == {("host-1", KEY, "datastore-1")}
    assert saved.status.mount_last_success_at is not None
    assert saved.status.mount_last_error is None
    # 600 秒の同期の収集の状態には触れない。
    assert saved.sync is None


async def test_job_failure_logs_the_type_name_without_the_message(monkeypatch, caplog):
    def broken(**kwargs):
        raise RuntimeError("secret-datastore-name")

    monkeypatch.setattr(storage_mounts, "session_scope", broken)
    with caplog.at_level("WARNING", logger=storage_mounts.logger.name):
        await storage_mounts.sync_storage_mounts(require_settings())
    records = [r for r in caplog.records if "storage mount sync job failed" in r.getMessage()]
    assert len(records) == 1
    assert records[0].levelname == "WARNING"
    assert records[0].exc_info is None
    assert "RuntimeError" in records[0].getMessage()
    assert "secret-datastore-name" not in caplog.text


async def test_read_does_not_hold_the_lock_and_save_waits_for_it(monkeypatch):
    center = await add_center()
    read_started = threading.Event()
    locked_while_reading = []
    lock = inventory._locks.setdefault(center.id, asyncio.Lock())

    def read(vcenter, settings, *, deadline):
        locked_while_reading.append(lock.locked())
        read_started.set()
        return observed()

    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", read)
    # 600 秒の同期が読み取りの間ロックを持っている状況。
    await lock.acquire()
    try:
        task = asyncio.create_task(storage_mounts.sync_storage_mounts(require_settings()))
        assert await asyncio.to_thread(read_started.wait, 5)
        # 読み取りはロックを待たずに進む。保存はロックが空くまで待つ。
        await asyncio.sleep(0.1)
        assert not task.done()
        assert (await stored(center)).rows == {}
    finally:
        lock.release()
    await asyncio.wait_for(task, 5)
    assert locked_while_reading == [True]
    assert set((await stored(center)).rows) == {("host-1", KEY, "datastore-1")}


async def test_save_runs_inside_the_vcenter_lock(monkeypatch):
    center = await add_center()
    persist = storage_mounts.persist_storage_mounts
    locked = []

    async def check(session, vcenter_id, read):
        locked.append(inventory._locks[vcenter_id].locked())
        await persist(session, vcenter_id, read)

    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", lambda *a, **k: observed())
    monkeypatch.setattr(storage_mounts, "persist_storage_mounts", check)
    await storage_mounts.sync_storage_mounts(require_settings())
    assert locked == [True]
    assert (await stored(center)).rows


async def test_verified_at_is_the_read_start(monkeypatch):
    center = await add_center()
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", lambda *a, **k: observed(T0))
    await storage_mounts.sync_storage_mounts(require_settings())
    saved = await stored(center)
    assert as_utc(saved.rows["host-1", KEY, "datastore-1"].verified_at) == T0
    assert as_utc(saved.status.mount_last_started_at) == T0


async def test_failure_is_recorded_with_the_type_name_only(monkeypatch):
    center = await add_center()
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", lambda *a, **k: observed())
    await storage_mounts.sync_storage_mounts(require_settings())
    before = await stored(center)

    def fail(*args, **kwargs):
        raise RuntimeError("datastore secret-nfs at 10.0.0.1:/export failed")

    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", fail)
    await storage_mounts.sync_storage_mounts(require_settings())
    after = await stored(center)
    assert after.status.mount_last_error == "RuntimeError: collector execution failed"
    assert "secret" not in after.status.mount_last_error
    assert after.status.mount_last_failure_at is not None
    # 今の値と成功の時刻は前のまま。
    assert after.status.mount_last_success_at == before.status.mount_last_success_at
    row = after.rows["host-1", KEY, "datastore-1"]
    assert row.verified_at == before.rows["host-1", KEY, "datastore-1"].verified_at


async def test_empty_read_is_a_failure_when_rows_exist(monkeypatch):
    center = await add_center()
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", lambda *a, **k: observed())
    await storage_mounts.sync_storage_mounts(require_settings())
    # ホストが 0 台の応答を成功にすると、今の値がすべて消える。
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", lambda *a, **k: observed(hosts={}, datastores={}))
    await storage_mounts.sync_storage_mounts(require_settings())
    saved = await stored(center)
    assert set(saved.rows) == {("host-1", KEY, "datastore-1")}
    assert saved.status.mount_last_error.startswith("EntityStateReadMissing")


async def test_empty_read_of_an_empty_vcenter_is_a_success(monkeypatch):
    center = await add_center()
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", lambda *a, **k: observed(hosts={}, datastores={}))
    await storage_mounts.sync_storage_mounts(require_settings())
    saved = await stored(center)
    assert saved.rows == {} and saved.status.mount_last_error is None
    assert saved.status.mount_object_count == 0


async def test_timeout_is_recorded_and_the_running_read_blocks_the_next_one(monkeypatch):
    center = await add_center()
    release = threading.Event()
    calls = []

    def slow(*args, **kwargs):
        calls.append(1)
        release.wait(5)
        return observed()

    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", slow)
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.1})
    try:
        await asyncio.wait_for(storage_mounts.sync_storage_mounts(settings), 5)
        saved = await stored(center)
        assert saved.status.mount_last_error == "InventoryReadTimeout: 読み取りがタイムアウトしました。"
        # 前のスレッドが生きている間は、新しい読み取りを始めない。
        await asyncio.wait_for(storage_mounts.sync_storage_mounts(settings), 5)
        saved = await stored(center)
        assert saved.status.mount_last_error == "InventoryReadStillRunning: 前回の読み取りがまだ実行中です。"
        assert calls == [1]
    finally:
        release.set()
        await drain()
    # 捨てた読み取りの結果は保存しない。
    assert (await stored(center)).rows == {}


async def test_no_new_read_after_shutdown(monkeypatch):
    center = await add_center()
    read = Mock(return_value=observed())
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", read)
    storage_mounts.shutdown_storage_mount_reads()
    await storage_mounts.sync_storage_mounts(require_settings())
    read.assert_not_called()
    saved = await stored(center)
    assert saved.status.mount_last_error.startswith("InventoryReadsClosed")
    storage_mounts.start_storage_mount_reads()
    await storage_mounts.sync_storage_mounts(require_settings())
    read.assert_called_once()


async def test_cancelled_read_is_not_saved(monkeypatch):
    center = await add_center()
    release = threading.Event()
    started = threading.Event()

    def slow(*args, **kwargs):
        started.set()
        release.wait(5)
        return observed()

    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", slow)
    task = asyncio.create_task(storage_mounts.sync_storage_mounts(require_settings()))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        # 停止のときスケジューラが取り消す。実行中の 1 回は待たずに捨てる（停止の待ちを増やさない）。
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await drain()
    assert (await stored(center)).rows == {}


@pytest.mark.parametrize(
    "update",
    [{"storage_mount_enabled": False}, {"inventory_sync_enabled": False}],
)
async def test_disabled_job_reads_nothing(monkeypatch, update):
    center = await add_center()
    read = Mock(return_value=observed())
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", read)
    await storage_mounts.sync_storage_mounts(require_settings().model_copy(update=update))
    read.assert_not_called()
    assert (await stored(center)).status is None


async def test_mock_mode_records_mock_mounts(monkeypatch):
    center = await add_center()
    read = Mock()
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", read)
    settings = require_settings().model_copy(update={"mock_mode": True})
    await storage_mounts.sync_storage_mounts(settings)
    read.assert_not_called()
    saved = await stored(center)
    assert (MOCK_HOST_MOID, KEY, "datastore-mock-01") in saved.rows
    types = {row.value["datastore_type"] for row in saved.rows.values()}
    assert types == {"VMFS", "NFS"}
    assert saved.status.mount_last_success_at is not None


def test_mock_mounts_change_with_the_slot():
    # 模擬のモードでも変化の行が出るよう、時間の枠ごとに NFS の到達を切り替える。
    from vcenter_event_assistant.mocks.mock_inventory import MOCK_INVENTORY_SLOT_SECONDS

    first = mock_storage_mounts(T0)
    second = mock_storage_mounts(T0 + timedelta(seconds=MOCK_INVENTORY_SLOT_SECONDS))

    def values(read):
        return {
            (m.host, ds): m.accessible for ds, d in read.datastores.items() for m in d.mounts
        }

    assert values(first) != values(second)
    assert set(values(first)) == set(values(second))


async def test_once_reads_one_vcenter_and_returns_counts(monkeypatch):
    center = await add_center()
    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", lambda *a, **k: observed())
    result = await storage_mounts.sync_storage_mounts_once(require_settings(), center)
    assert result.hosts == 1 and result.datastores == 1 and result.mounts == 1
    assert result.error is None
    assert set((await stored(center)).rows) == {("host-1", KEY, "datastore-1")}


async def test_scheduler_adds_the_mount_job_only_when_enabled():
    app = MagicMock()
    scheduler = setup_scheduler(app, Settings(scheduler_enabled=True))
    try:
        job = scheduler.get_job("storage_mount_sync")
        assert job is not None
        assert job.trigger.interval.total_seconds() == 300
        assert job.max_instances == 1 and job.coalesce is True
        assert job.misfire_grace_time == 150
    finally:
        scheduler.shutdown(wait=False)
    for update in ({"storage_mount_enabled": False}, {"inventory_sync_enabled": False}):
        scheduler = setup_scheduler(app, Settings(scheduler_enabled=True, **update))
        try:
            assert scheduler.get_job("storage_mount_sync") is None
        finally:
            scheduler.shutdown(wait=False)


def test_interval_has_a_lower_bound():
    assert Settings().storage_mount_enabled is True
    assert Settings().storage_mount_interval_seconds == 300
    assert Settings(storage_mount_interval_seconds=60).storage_mount_interval_seconds == 60
    with pytest.raises(ValueError):
        Settings(storage_mount_interval_seconds=59)
