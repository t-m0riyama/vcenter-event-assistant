#!/usr/bin/env python3
"""LUN とパスのジョブ（Issue #562 の PR E2）の保存の量と時間を、合成のデータで測る（PR E3）。

vCenter にはつながない。``storage_paths.read_vcenter_paths`` を合成のホストを返す関数に差し替え、
本体の ``sync_storage_paths_once`` を回す。読み取りの時間（vCenter の応答）は含まない。
既定は使い捨ての SQLite（一時ディレクトリ。終わったら消す）。PostgreSQL では測らない。

段ごとに、ジョブ全体・保存済みのハッシュの読み込みとイベントの問い合わせ（``_load_schedule``）・
保存（``persist_storage_paths``）の秒数と、今の値・変化の行の数を JSON で 1 行ずつ出す。

    uv run python scripts/measure_storage_paths.py --hosts 500 --paths 16 100 400 800
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

T0 = datetime(2026, 12, 10, tzinfo=UTC)
PATHS_PER_LUN = 4


def _luns(moid: str, paths: int, flapping: set[str], flip: bool) -> list[Any]:
    from vcenter_event_assistant.collectors.storage_paths import LunReading, PathReading

    luns = []
    for index in range(max(1, paths // PATHS_PER_LUN)):
        readings = []
        for path in range(PATHS_PER_LUN):
            name = f"vmhba{path}:C0:T{index}:L0"
            # "*" は全ホストの全パス（ファブリックの障害のように一斉に落ちる場合）。
            dead = flip and ("*" in flapping or f"{moid}/{name}" in flapping)
            readings.append(PathReading(name, "dead" if dead else "active", f"vmhba{path}"))
        # LUN の状態はパスに合わせる（全部 dead なら通信を失い、一部なら縮退。LUN の変化の行も測る）。
        dead_paths = sum(r.state == "dead" for r in readings)
        operational = ("lostCommunication",) if dead_paths == len(readings) else ("degraded",) if dead_paths else ("ok",)
        luns.append(
            LunReading(
                key=f"lun-{index}",
                canonical_name=f"naa.{index:032x}",
                lun_type="disk",
                local_disk=False,
                operational=operational,
                policy="VMW_PSP_RR",
                paths=tuple(readings),
            )
        )
    return luns


class SyntheticVCenter:
    """合成のホストを返す読み取り。(a) の full、(b) の light、(c) の頼まれた full を、本体と同じ順に呼ぶ。"""

    def __init__(self, hosts: int, paths: int) -> None:
        from vcenter_event_assistant.collectors.storage_path_reads import PathHost

        self.paths = paths
        self.hosts = {f"host-{i}": PathHost(f"esx-{i}", "connected", False) for i in range(hosts)}
        self.flapping: set[str] = set()
        self.flip = False
        self.start = T0

    def _full(self, read: Any, moids: list[str]) -> None:
        from vcenter_event_assistant.collectors.storage_path_reads import HostFull
        from vcenter_event_assistant.collectors.storage_path_values import host_values

        for moid in moids:
            read.full[moid] = HostFull("ok", host_values(moid, _luns(moid, self.paths, self.flapping, self.flip)))

    def __call__(self, vcenter, settings, *, deadline, select_due, progress=None, select_light=None, select_requested=None):
        from vcenter_event_assistant.collectors.storage_path_reads import StoragePathRead
        from vcenter_event_assistant.collectors.storage_path_values import LightStates

        read = StoragePathRead("instance", self.start, self.start + timedelta(seconds=1), hosts=dict(self.hosts))
        due = list(select_due("instance", self.hosts))
        read.due = list(due)
        self._full(read, due)
        for moid in [m for m in (select_light("instance", self.hosts) if select_light else []) if m not in due]:
            states = {
                path.name: path.state
                for lun in _luns(moid, self.paths, self.flapping, self.flip)
                for path in lun.paths
            }
            read.light[moid] = LightStates(states=states)
        read.light_observed_at = self.start + timedelta(milliseconds=500)
        more = [m for m in (select_requested("instance", self.hosts, dict(read.light)) if select_requested else []) if m not in due]
        read.due = [*due, *more]
        self._full(read, more)
        return read


class Timer:
    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}

    def wrap(self, name: str, func: Callable[..., Any]) -> Callable[..., Any]:
        async def timed(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            try:
                return await func(*args, **kwargs)
            finally:
                self.seconds[name] = self.seconds.get(name, 0.0) + time.perf_counter() - started

        return timed


async def _counts(center_id: Any) -> dict[str, int]:
    from sqlalchemy import func, select

    from vcenter_event_assistant.db.models import InventoryEntityState, InventoryEntityStateChange
    from vcenter_event_assistant.db.session import session_scope

    async with session_scope() as session:
        rows = await session.scalar(
            select(func.count()).select_from(InventoryEntityState).where(InventoryEntityState.vcenter_id == center_id)
        )
        grouped = await session.execute(
            select(InventoryEntityStateChange.key, func.count())
            .where(InventoryEntityStateChange.vcenter_id == center_id)
            .group_by(InventoryEntityStateChange.key)
        )
        changes: dict[str, int] = {str(key): int(count) for key, count in grouped.all()}
    return {
        "state_rows": int(rows or 0),
        "change_rows": int(sum(changes.values())),
        "lun_change_rows": int(changes.get("storage.lun", 0)),
    }


async def _seed_mappings(center_id: Any, hosts: list[str], paths: int) -> int:
    """データストアの対応（PR C の表）に、共有の LUN 全部と、ホストごとのローカルのデバイス 1 つを入れる。"""
    from sqlalchemy import insert

    from vcenter_event_assistant.db.models import InventoryDatastoreDevice
    from vcenter_event_assistant.db.session import session_scope

    rows = [
        dict(
            vcenter_id=center_id, datastore_moid=f"datastore-{index}", datastore_name="ds",
            device_element=f"naa.{index:032x}", disk_name=f"naa.{index:032x}",
            valid_from=T0 - timedelta(days=1), observed_at=T0 - timedelta(days=1),
        )
        for index in range(max(1, paths // PATHS_PER_LUN))
    ] + [
        dict(
            vcenter_id=center_id, datastore_moid=f"local-{moid}", datastore_name="ds",
            device_element=f"{moid}/mpx.vmhba32:c0:t0:l0", disk_name="mpx.vmhba32:C0:T0:L0",
            valid_from=T0 - timedelta(days=1), observed_at=T0 - timedelta(days=1),
        )
        for moid in hosts
    ]
    async with session_scope() as session:
        for start in range(0, len(rows), 5000):
            await session.execute(insert(InventoryDatastoreDevice), rows[start : start + 5000])
    return len(rows)


async def _seed_events(center_id: Any, count: int, storage_share: float, hosts: list[str]) -> None:
    from sqlalchemy import insert, select

    from vcenter_event_assistant.db.models import EventEntity, EventRecord
    from vcenter_event_assistant.db.session import session_scope
    from vcenter_event_assistant.services.storage_paths import STORAGE_EVENT_TYPES

    storage_types = sorted(STORAGE_EVENT_TYPES)
    every = max(1, round(1 / storage_share)) if storage_share > 0 else 0
    async with session_scope() as session:
        rows = []
        for i in range(count):
            storage = every and i % every == 0
            rows.append(
                dict(
                    vcenter_id=center_id,
                    occurred_at=T0 - timedelta(seconds=i * 3),
                    event_type=storage_types[i % len(storage_types)] if storage else "vim.event.UserLoginSessionEvent",
                    vmware_key=i + 1,
                )
            )
        for start in range(0, len(rows), 5000):
            await session.execute(insert(EventRecord), rows[start : start + 5000])
        ids = list(await session.scalars(select(EventRecord.id).where(EventRecord.vcenter_id == center_id)))
        entities = [
            dict(
                event_id=event_id, vcenter_id=center_id, role="host", position=0, is_primary=True,
                entity_type="HostSystem", entity_moid=hosts[n % len(hosts)], entity_name="esx",
            )
            for n, event_id in enumerate(ids)
        ]
        for start in range(0, len(entities), 5000):
            await session.execute(insert(EventEntity), entities[start : start + 5000])


async def measure(hosts: int, paths: int, *, events: int, flapping_hosts: int) -> list[dict[str, Any]]:
    from typing import cast

    from sqlalchemy import CursorResult, delete

    from vcenter_event_assistant.db.models import InventoryEntityStateChange, VCenter
    from vcenter_event_assistant.db.session import session_scope
    from vcenter_event_assistant.services import storage_paths
    from vcenter_event_assistant.settings_binding import require_settings

    settings = require_settings()
    async with session_scope() as session:
        center = VCenter(name=f"measure-{hosts}-{paths}", host="vc.invalid", username="u", password="p")
        session.add(center)
    fake = SyntheticVCenter(hosts, paths)
    timer = Timer()
    # 本体の関数を差し替える（測るためだけ）。
    setattr(storage_paths, "read_vcenter_paths", fake)
    for key, name in (
        ("load_schedule", "_load_schedule"),
        ("persist", "persist_storage_paths"),
        ("event_hosts", "_event_hosts"),
        ("local_mismatches", "_local_mismatches"),
        ("unread_changes", "_unread_changes"),
    ):
        setattr(storage_paths, name, timer.wrap(key, getattr(storage_paths, name)))
    await _seed_events(center.id, events, 0.01, sorted(fake.hosts))
    mappings = await _seed_mappings(center.id, sorted(fake.hosts), paths)
    interval = timedelta(seconds=settings.storage_paths_interval_seconds)
    full_interval = timedelta(seconds=settings.storage_paths_full_interval_seconds)
    results: list[dict[str, Any]] = []

    async def step(name: str, at: datetime, *, restart: bool = False) -> None:
        timer.seconds.clear()
        before = await _counts(center.id)
        fake.start = at
        if restart:
            # 再起動を模す（プロセスの中の記録を消す。次の回は保存済みの変化の行から要求を作り直す）。
            storage_paths._light_memory.pop(center.id, None)
        started = time.perf_counter()
        result = await storage_paths.sync_storage_paths_once(settings, center, now=at)
        total = time.perf_counter() - started
        after = await _counts(center.id)
        results.append(
            dict(
                step=name, hosts=hosts, paths_per_host=paths, events=events,
                total_s=round(total, 3),
                load_schedule_s=round(timer.seconds.get("load_schedule", 0.0), 3),
                event_hosts_s=round(timer.seconds.get("event_hosts", 0.0), 3),
                persist_s=round(timer.seconds.get("persist", 0.0), 3),
                local_mismatches_s=round(timer.seconds.get("local_mismatches", 0.0), 3),
                unread_changes_s=round(timer.seconds.get("unread_changes", 0.0), 3),
                mappings=mappings, local_mismatched_luns=result.local_mismatched_luns,
                full_hosts=result.read_hosts, light_hosts=result.light_hosts,
                requested_hosts=result.requested_hosts, throttled_hosts=result.throttled_hosts, error=result.error,
                state_rows=after["state_rows"],
                new_change_rows=after["change_rows"] - before["change_rows"],
                new_lun_change_rows=after["lun_change_rows"] - before["lun_change_rows"],
            )
        )
        print(json.dumps(results[-1]), flush=True)

    await step("first_full", T0)
    await step("light_no_change", T0 + interval)
    fake.flapping = {f"host-{i}/vmhba0:C0:T0:L0" for i in range(flapping_hosts)}
    fake.flip = True
    await step("light_flap_down", T0 + 2 * interval)
    fake.flip = False
    await step("light_flap_up", T0 + 3 * interval)
    fake.flapping = set()
    await step("full_expired", T0 + full_interval + interval)
    # 全ホストの全パスが一斉に dead になり（light の変化と、上限までの (c) の full）、要求を読み切るまで回す。
    # そのあと一斉に戻り、また読み切るまで回す（backlog の段の数が、全ホストの full が済むまでの回数）。
    fake.flapping, fake.flip = {"*"}, True
    at = T0 + full_interval + 2 * interval
    for name, flip in (("mass_down", True), ("mass_up", False)):
        fake.flip = flip
        await step(name, at)
        for count in range(30):
            if not results[-1]["requested_hosts"]:
                break
            at += interval
            # 落ちた直後の次の回は、再起動の直後として回す（変化の行から要求を作り直す重さを測る）。
            restart = name == "mass_down" and count == 0
            await step(f"{name}_restart" if restart else f"{name}_backlog", at, restart=restart)
        at += interval
    fake.flapping = set()
    for moid in sorted(fake.hosts)[: hosts // 2]:
        del fake.hosts[moid]
    await step("half_hosts_vanished", at)
    started = time.perf_counter()
    async with session_scope() as session:
        deleted = await session.execute(
            delete(InventoryEntityStateChange).where(InventoryEntityStateChange.observed_at < at)
        )
    results.append(dict(step="retention_delete", hosts=hosts, paths_per_host=paths, total_s=round(time.perf_counter() - started, 3), deleted_change_rows=cast(CursorResult[Any], deleted).rowcount))
    print(json.dumps(results[-1]), flush=True)
    return results


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hosts", type=int, default=500)
    parser.add_argument("--paths", type=int, nargs="+", default=[16, 100, 400, 800])
    parser.add_argument("--events", type=int, default=20000, help="保存済みのイベントの件数（1%% が PDL・APD）")
    parser.add_argument("--flapping-hosts", type=int, default=50, help="パス 1 本の状態が回ごとに変わるホストの台数")
    args = parser.parse_args()

    from cryptography.fernet import Fernet

    for paths in args.paths:
        with tempfile.TemporaryDirectory() as directory:
            os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(directory) / 'measure.db'}"
            os.environ["VEA_SECRET_KEY"] = Fernet.generate_key().decode()
            # 作業ツリーの .env（MOCK_MODE など）に引かれないようにする。
            os.environ["VEA_SETTINGS_IGNORE_DOTENV"] = "1"
            from vcenter_event_assistant.db.session import init_db, reset_db
            from vcenter_event_assistant.settings import get_settings
            from vcenter_event_assistant.settings_binding import bind_settings

            get_settings.cache_clear()
            bind_settings(get_settings())
            await reset_db()
            await init_db()
            try:
                await measure(args.hosts, paths, events=args.events, flapping_hosts=min(args.flapping_hosts, args.hosts))
            finally:
                await reset_db()


if __name__ == "__main__":
    asyncio.run(main())
