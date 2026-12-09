"""vcsim の実際の SOAP 経路で、ストレージのジョブの読み取りが通ることを確かめる（Issue #562 の E1・C・E2a）。

計画書 5 章の「vcsim では、読み取りが通ることだけを確かめる」。vcsim のデータストアはローカルの形
（``LocalDatastoreInfo``）で、VMFS のエクステントも NFS の接続先も無いので、対応と ``storage.nfs`` の値は
確かめられない（計画書 1.2）。CI には vcsim が無いので、このファイルは CI では常に skip される。
接続の守り（``connect_vcenter`` の SSRF の検査）はループバックを拒むので、ほかの vcsim のテストと同じく
``SmartConnect`` で直接つなぐ。接続の差し替えのほかは、ジョブの本体のコード（専用のスレッド・読み取り・
保存）を通る。
"""

from __future__ import annotations

import re
import shutil
import ssl
import subprocess
import time
from types import SimpleNamespace as Obj

import pytest
from pyVim.connect import SmartConnect
from sqlalchemy import select

from vcenter_event_assistant.db.models import InventoryEntityState, InventoryStorageSyncState, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import storage_jobs, storage_mapping, storage_mounts, storage_paths
from vcenter_event_assistant.services.storage_mapping import mapping_summary
from vcenter_event_assistant.settings_binding import require_settings

pytestmark = [
    pytest.mark.needs_loopback,
    pytest.mark.skipif(shutil.which("vcsim") is None, reason="vcsim is not installed"),
]


@pytest.fixture(autouse=True)
def _mock_vcenter_host_dns() -> None:
    """共通の DNS の差し替えは socket.getaddrinfo 全体を替えるので、vcsim への接続のために無効にする。"""


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    for module in (storage_mapping, storage_mounts, storage_paths):
        monkeypatch.setattr(module, "_reads", {})
        monkeypatch.setattr(module, "_reads_closed", False)
    monkeypatch.setattr(storage_paths, "_retries", {})
    monkeypatch.setattr(storage_paths, "_light_memory", {})


@pytest.fixture
def vcsim(monkeypatch):
    proc = subprocess.Popen(
        [shutil.which("vcsim"), "-l", "127.0.0.1:0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={"TZ": "UTC", "PATH": "/usr/bin:/bin"},
    )
    try:
        match = None
        deadline = time.monotonic() + 15
        while match is None and time.monotonic() < deadline:
            line = proc.stdout.readline()
            match = re.search(r"GOVC_URL=(https://([^:]+):([^@]+)@127\.0\.0\.1:(\d+)/sdk)", line)
        assert match, "vcsim did not report its URL"
        sim = Obj(user=match[2], pwd=match[3], port=int(match[4]))

        def connect(**kwargs):
            return SmartConnect(
                host="127.0.0.1", port=sim.port, user=sim.user, pwd=sim.pwd,
                sslContext=ssl._create_unverified_context(),
            )

        monkeypatch.setattr(storage_jobs, "connect_vcenter", connect)
        yield sim
    finally:
        proc.terminate()
        proc.wait(timeout=10)


async def add_center():
    async with session_scope() as session:
        center = VCenter(name="vcsim", host="vc.example", username="u", password="p")
        session.add(center)
    return center


async def test_vcsim_mapping_read_succeeds(vcsim):
    center = await add_center()
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 60})
    result = await storage_mapping.sync_storage_mapping_once(settings, center)
    assert result.error is None
    # vcsim のデータストアは読めるが、VMFS でも NFS でもない（ローカルの形）。
    assert result.datastores > 0 and result.vmfs == 0 and result.nfs == 0
    async with session_scope() as session:
        status = await session.get(InventoryStorageSyncState, center.id)
        summary = await mapping_summary(session, center.id)
    assert status.mapping_last_error is None and status.mapping_last_success_at is not None
    assert summary["open_rows"] == 0 and summary["nfs_rows"] == 0


async def test_vcsim_mount_read_succeeds(vcsim):
    center = await add_center()
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 60})
    result = await storage_mounts.sync_storage_mounts_once(settings, center)
    assert result.error is None
    assert result.hosts > 0 and result.datastores > 0 and result.mounts > 0
    async with session_scope() as session:
        status = await session.get(InventoryStorageSyncState, center.id)
        rows = (
            await session.scalars(select(InventoryEntityState).where(InventoryEntityState.key == "storage.mount"))
        ).all()
    assert status.mount_last_error is None and status.mount_last_success_at is not None
    assert rows and all(row.entity_type == "HostSystem" for row in rows)
    assert {"datastore_type", "mounted", "accessible"} <= set(rows[0].value)


async def test_vcsim_paths_full_read_succeeds(vcsim):
    # ホストの一覧と、ホストごとの full（1 台ずつの要求）が、実際の SOAP で通る（PR E2a）。
    center = await add_center()
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 60})
    result = await storage_paths.sync_storage_paths_once(settings, center)
    assert result.error is None
    assert result.hosts > 0 and result.read_hosts == result.due_hosts == result.readable_hosts
    async with session_scope() as session:
        status = await session.get(InventoryStorageSyncState, center.id)
        rows = (
            await session.scalars(
                select(InventoryEntityState).where(InventoryEntityState.key.in_(["storage.path", "storage.lun"]))
            )
        ).all()
    assert status.paths_last_error is None and status.paths_last_success_at is not None
    assert len(status.paths_full_read_at) == result.read_hosts
    # vcsim のホストは disk の LUN を 1 つ（パス 1 本、runtime の形）と、disk でない LUN を持つ。
    assert result.luns > 0 and result.paths > 0 and result.skipped_luns > 0
    assert result.shapes == {"runtime": result.paths}
    assert sum(row.key == "storage.path" for row in rows) == result.paths
    assert sum(row.key == "storage.lun" for row in rows) == result.luns
    # 2 回目は light を実際の SOAP で読む（PR E2b）。vcsim の multipathState はパスを返さない
    # （案 C の前提が崩れる環境）ので、名前の食い違いで full を 1 回だけ要求する。
    again = await storage_paths.sync_storage_paths_once(settings, center)
    assert again.error is None and again.light_hosts == again.readable_hosts
    assert again.light_failed_hosts == 0 and again.due_hosts == again.readable_hosts
    # 3 回目は、full のあとも同じ食い違いなので要求しない（行は消さず、警告に台数）。
    third = await storage_paths.sync_storage_paths_once(settings, center)
    assert third.error is None and third.due_hosts == 0
    assert third.mismatched_hosts == third.readable_hosts
    async with session_scope() as session:
        status = await session.get(InventoryStorageSyncState, center.id)
        count = len(
            (await session.scalars(select(InventoryEntityState).where(InventoryEntityState.key == "storage.path"))).all()
        )
    assert count == result.paths
    assert f"full のあとも食い違うホストが {third.readable_hosts} 台" in status.paths_last_warning
