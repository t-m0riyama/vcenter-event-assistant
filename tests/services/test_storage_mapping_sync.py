"""データストアと LUN の対応のジョブ（3600 秒）を試験する（Issue #562 の PR C）。

読み取りはジョブ専用のスレッドで、vCenter ごとのロックを持たずに行う。保存のトランザクションの
ときだけ ``inventory._locks[vcenter_id]`` を取る（計画書 2.3 の「保存のときのロック」）。
マウントのジョブ（PR E1）とは別のスレッドの表と接続を使う。
"""

from __future__ import annotations

import asyncio
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import select

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.storage_mapping import (
    MappingDatastore,
    StorageMappingRead,
)
from vcenter_event_assistant.db.models import (
    InventoryDatastoreDevice,
    InventoryEntityState,
    InventoryStorageSyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.jobs.scheduler import setup_scheduler
from vcenter_event_assistant.mocks.mock_inventory import MOCK_HOST_MOID, MOCK_SHARED_DEVICE
from vcenter_event_assistant.services import inventory, storage_mapping, storage_mounts
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings

T0 = datetime(2026, 12, 9, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    monkeypatch.setattr(storage_mapping, "_reads", {})
    monkeypatch.setattr(storage_mapping, "_reads_closed", False)
    monkeypatch.setattr(storage_mounts, "_reads", {})
    monkeypatch.setattr(storage_mounts, "_reads_closed", False)


async def add_center(name="test", *, enabled=True):
    async with session_scope() as session:
        center = VCenter(name=name, host="vc.example", username="test", password="test", is_enabled=enabled)
        session.add(center)
    return center


def observed(start=None):
    start = start or datetime.now(timezone.utc)
    return StorageMappingRead(
        instance_uuid="instance",
        started_at=start,
        observed_at=start + timedelta(seconds=1),
        datastores={
            "datastore-1": MappingDatastore(
                "ds", "VMFS", True, True, "vmfs", vmfs_present=True, devices={"naa.1": "naa.1"}
            )
        },
        forms=Counter(),
    )


async def stored(center):
    async with session_scope() as session:
        devices = list(
            await session.scalars(
                select(InventoryDatastoreDevice).where(InventoryDatastoreDevice.vcenter_id == center.id)
            )
        )
        states = list(
            await session.scalars(
                select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)
            )
        )
        return Obj(
            devices=devices,
            states=states,
            status=await session.get(InventoryStorageSyncState, center.id),
        )


async def drain():
    for module in (storage_mapping, storage_mounts):
        for thread in tuple(module._reads.values()):
            await asyncio.to_thread(thread.join, 5)


async def test_job_reads_in_a_thread_and_saves_every_enabled_vcenter(monkeypatch):
    center = await add_center()
    await add_center("off", enabled=False)
    calls = []

    def read(vcenter, settings, *, deadline):
        calls.append((vcenter.name, threading.current_thread() is not threading.main_thread()))
        return observed()

    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", read)
    await storage_mapping.sync_storage_mapping(require_settings())
    assert calls == [("test", True)]
    saved = await stored(center)
    assert [(d.datastore_moid, d.device_element) for d in saved.devices] == [("datastore-1", "naa.1")]
    assert saved.status.mapping_last_success_at is not None
    # マウントのジョブの収集の状態には書かない。
    assert saved.status.mount_last_success_at is None


async def test_read_does_not_hold_the_lock_and_save_waits_for_it(monkeypatch):
    center = await add_center()
    read_started = threading.Event()
    locked_while_reading = []
    lock = inventory._locks.setdefault(center.id, asyncio.Lock())

    def read(vcenter, settings, *, deadline):
        locked_while_reading.append(lock.locked())
        read_started.set()
        return observed()

    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", read)
    await lock.acquire()
    try:
        task = asyncio.create_task(storage_mapping.sync_storage_mapping(require_settings()))
        assert await asyncio.to_thread(read_started.wait, 5)
        await asyncio.sleep(0.1)
        assert not task.done()
        assert (await stored(center)).devices == []
    finally:
        lock.release()
    await asyncio.wait_for(task, 5)
    assert locked_while_reading == [True]
    assert len((await stored(center)).devices) == 1


async def test_mount_and_mapping_reads_run_at_the_same_time(monkeypatch):
    # 同じ時刻に走っても、互いの読み取り（接続）を待たない。保存だけがロックを取り合う。
    from vcenter_event_assistant.collectors.storage_mounts import (
        MountDatastore,
        MountHost,
        StorageMountRead,
    )
    from vcenter_event_assistant.collectors.storage_paths import MountReading

    center = await add_center()
    mount_started = threading.Event()
    mapping_started = threading.Event()

    def mount_read(*args, **kwargs):
        mount_started.set()
        # 対応の読み取りが始まるまで返らない。待ち合わせが成り立てば、2 つは同時に読んでいる。
        assert mapping_started.wait(5)
        now = datetime.now(timezone.utc)
        reading = MountReading("host-1", True, True, True, None, "readWrite", None, False, None, None)
        return StorageMountRead(
            "instance",
            now,
            now,
            hosts={"host-1": MountHost("esx", "connected")},
            datastores={"datastore-1": MountDatastore("VMFS", True, True, [reading])},
        )

    def mapping_read(*args, **kwargs):
        mapping_started.set()
        assert mount_started.wait(5)
        return observed()

    monkeypatch.setattr(storage_mounts, "read_vcenter_mounts", mount_read)
    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", mapping_read)
    settings = require_settings()
    await asyncio.wait_for(
        asyncio.gather(
            storage_mounts.sync_storage_mounts(settings),
            storage_mapping.sync_storage_mapping(settings),
        ),
        10,
    )
    saved = await stored(center)
    assert saved.status.mount_last_error is None and saved.status.mapping_last_error is None
    assert saved.status.mount_last_success_at is not None
    assert saved.status.mapping_last_success_at is not None
    assert len(saved.devices) == 1
    assert {s.key for s in saved.states} == {"storage.mount"}


async def test_failure_is_recorded_with_the_type_name_only(monkeypatch):
    center = await add_center()
    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", lambda *a, **k: observed())
    await storage_mapping.sync_storage_mapping(require_settings())
    before = await stored(center)

    def fail(*args, **kwargs):
        raise RuntimeError("nfs nas.example:/export/secret naa.600 failed")

    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", fail)
    await storage_mapping.sync_storage_mapping(require_settings())
    after = await stored(center)
    assert after.status.mapping_last_error == "RuntimeError: collector execution failed"
    assert after.status.mapping_last_failure_at is not None
    assert after.status.mapping_last_success_at == before.status.mapping_last_success_at
    assert after.status.mount_last_error is None
    assert [d.valid_to for d in after.devices] == [None]


async def test_job_failure_logs_the_type_name_without_the_message(monkeypatch, caplog):
    def broken(settings):
        raise RuntimeError("secret-datastore-name")

    monkeypatch.setattr(storage_mapping.storage_jobs, "enabled_vcenters", broken)
    with caplog.at_level("WARNING", logger=storage_mapping.logger.name):
        await storage_mapping.sync_storage_mapping(require_settings())
    (record,) = [r for r in caplog.records if "storage mapping sync job failed" in r.getMessage()]
    assert record.exc_info is None and "RuntimeError" in record.getMessage()
    assert "secret" not in caplog.text


async def test_success_log_has_counts_only(monkeypatch, caplog):
    await add_center()
    read = observed()
    read.datastores["datastore-1"].name = "secret-ds-name"
    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", lambda *a, **k: read)
    with caplog.at_level("INFO", logger=storage_mapping.logger.name):
        await storage_mapping.sync_storage_mapping(require_settings())
    assert "storage mapping sync vcenter_id=" in caplog.text
    assert "secret" not in caplog.text and "naa." not in caplog.text


async def test_timeout_is_recorded_and_the_running_read_blocks_the_next_one(monkeypatch):
    center = await add_center()
    release = threading.Event()
    calls = []

    def slow(*args, **kwargs):
        calls.append(1)
        release.wait(5)
        return observed()

    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", slow)
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 0.1})
    try:
        await asyncio.wait_for(storage_mapping.sync_storage_mapping(settings), 5)
        assert (await stored(center)).status.mapping_last_error == (
            "InventoryReadTimeout: 読み取りがタイムアウトしました。"
        )
        await asyncio.wait_for(storage_mapping.sync_storage_mapping(settings), 5)
        assert (await stored(center)).status.mapping_last_error == (
            "InventoryReadStillRunning: 前回の読み取りがまだ実行中です。"
        )
        assert calls == [1]
    finally:
        release.set()
        await drain()
    assert (await stored(center)).devices == []


async def test_no_new_read_after_shutdown(monkeypatch):
    center = await add_center()
    read = Mock(return_value=observed())
    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", read)
    storage_mapping.shutdown_storage_mapping_reads()
    await storage_mapping.sync_storage_mapping(require_settings())
    read.assert_not_called()
    assert (await stored(center)).status.mapping_last_error.startswith("InventoryReadsClosed")
    storage_mapping.start_storage_mapping_reads()
    await storage_mapping.sync_storage_mapping(require_settings())
    read.assert_called_once()


async def test_cancelled_read_is_not_saved(monkeypatch):
    center = await add_center()
    release = threading.Event()
    started = threading.Event()

    def slow(*args, **kwargs):
        started.set()
        release.wait(5)
        return observed()

    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", slow)
    task = asyncio.create_task(storage_mapping.sync_storage_mapping(require_settings()))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await drain()
    assert (await stored(center)).devices == []


@pytest.mark.parametrize("update", [{"storage_mapping_enabled": False}, {"inventory_sync_enabled": False}])
async def test_disabled_job_reads_nothing(monkeypatch, update):
    center = await add_center()
    read = Mock(return_value=observed())
    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", read)
    await storage_mapping.sync_storage_mapping(require_settings().model_copy(update=update))
    read.assert_not_called()
    assert (await stored(center)).status is None


async def test_mock_mode_records_shared_and_local_devices_and_nfs(monkeypatch):
    center = await add_center()
    read = Mock()
    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", read)
    await storage_mapping.sync_storage_mapping(require_settings().model_copy(update={"mock_mode": True}))
    read.assert_not_called()
    saved = await stored(center)
    elements = {d.device_element for d in saved.devices}
    assert MOCK_SHARED_DEVICE in elements
    assert f"{MOCK_HOST_MOID}/mpx.vmhba0:c0:t0:l0" in elements
    (nfs,) = saved.states
    assert (nfs.moid, nfs.key) == ("datastore-mock-02", "storage.nfs")
    assert nfs.value["server_key"] == "nfs-mock.example"


async def test_once_returns_counts(monkeypatch):
    center = await add_center()
    monkeypatch.setattr(storage_mapping, "read_vcenter_mapping", lambda *a, **k: observed(T0))
    result = await storage_mapping.sync_storage_mapping_once(require_settings(), center)
    assert (result.datastores, result.vmfs, result.nfs, result.devices, result.error) == (1, 1, 0, 1, None)
    saved = await stored(center)
    assert as_utc(saved.devices[0].valid_from) == T0


async def test_scheduler_adds_the_mapping_job_only_when_enabled():
    app = MagicMock()
    scheduler = setup_scheduler(app, Settings(scheduler_enabled=True))
    try:
        job = scheduler.get_job("storage_mapping_sync")
        assert job is not None
        assert job.trigger.interval.total_seconds() == 3600
        assert job.max_instances == 1 and job.coalesce is True
    finally:
        scheduler.shutdown(wait=False)
    for update in ({"storage_mapping_enabled": False}, {"inventory_sync_enabled": False}):
        scheduler = setup_scheduler(app, Settings(scheduler_enabled=True, **update))
        try:
            assert scheduler.get_job("storage_mapping_sync") is None
        finally:
            scheduler.shutdown(wait=False)


def test_settings_defaults_and_bounds():
    settings = Settings()
    assert settings.storage_mapping_enabled is True
    assert settings.storage_mapping_interval_seconds == 3600
    assert settings.storage_mapping_retention_days == 30
    assert Settings(storage_mapping_interval_seconds=300).storage_mapping_interval_seconds == 300
    with pytest.raises(ValueError):
        Settings(storage_mapping_interval_seconds=299)
