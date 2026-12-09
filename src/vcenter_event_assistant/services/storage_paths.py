"""LUN とパスのジョブ（Issue #562 の PR E2a、計画書 2.5 の案 C。full の読み取りだけ）。

- キーは ``storage.path`` と ``storage.lun``（名前・値の形・規則は ``collectors/storage_path_values.py``）。
  保存は ``apply_entity_states`` に、この 2 つのキーの規則だけを渡す。
- ジョブは light の間隔（``storage_paths_interval_seconds``、既定 300 秒）で動く。毎回ホストの一覧を
  読み、初めてのホストと、最後の full から ``storage_paths_full_interval_seconds``（既定 3600 秒）が
  過ぎたホストだけを 1 台ずつ読む。light の読み取り（``config.multipathState``）は PR E2b で足す。
  それまでは、変化の記録の細かさは full の間隔になる。
- 保存の範囲は、この回に読めたホストと、インベントリから消えたホストだけにする。範囲の外の
  ホストの行・変化の行には触れない。消えたホストの行は、このジョブが毎回、行だけを消す
  （変化の行は書かない）。full の時期が来ないホストの行も残らない。
- 接続していない・メンテナンスモード・状態を読めないホストは読まず、行を変えない。
  ``paths_full_read_at`` からは外し、戻ったら full の間隔を待たずに読む。
- ``config.storageDevice`` が missingSet・LUN が 0 件のホストは、行を変えずに持ち越し、次の回に
  読み直す。前の回に失敗したホストは、1 時間は後に回す。
- 読み取りはジョブ専用のスレッドで、vCenter ごとのロックを持たずに行い、保存のときだけ取る。
  停止のときは新しい読み取りを始めず、実行中の 1 回は待たずに捨てる（停止の待ちは増やさない）。
- ログと収集の状態には、件数と例外の型の名前だけを出す（パスの名前・デバイス ID・ホスト名は出さない）。
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from threading import Thread
from uuid import UUID

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.storage_path_reads import (
    PathHost,
    StoragePathRead,
    read_storage_paths,
)
from vcenter_event_assistant.collectors.storage_path_values import (
    STORAGE_LUN_KEY,
    STORAGE_PATH_KEY,
    STORAGE_PATH_RULES,
    path_name_shape,
)
from vcenter_event_assistant.db.models import (
    InventoryEntityState,
    InventoryStorageSyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.mocks.mock_inventory import mock_storage_paths
from vcenter_event_assistant.services import inventory, storage_jobs
from vcenter_event_assistant.services.entity_state import (
    EntityStateObservation,
    ObservedEntity,
    apply_entity_states,
)
from vcenter_event_assistant.services.inventory import (
    HOST_READ_SUSPECT_TTL,
    EntityStateReadMissing,
    InventoryReadTimeout,
)
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

# 実行中の 1 台の要求に残す時間の上限（秒）。次のホストの要求は、締め切りのこの時間前までに始める。
FULL_READ_RESERVE_SECONDS = 60.0
# 大量の変化の警告（Issue #564 の計画と同じしきい値）。
_WARNING_MIN_COMPARED = 20

_reads: dict[UUID, Thread] = {}
_reads_closed = False
# vCenter ごとの、前の回に full が失敗したホストと時刻（HOST_READ_SUSPECT_TTL の間、後に回す）。
_failed_hosts: dict[UUID, dict[str, datetime]] = {}


def storage_paths_enabled(settings: Settings) -> bool:
    """ジョブが動く設定か（スケジューラ・インベントリの同期・パスの記録がすべて有効）。"""
    return (
        settings.scheduler_enabled
        and settings.inventory_sync_enabled
        and settings.storage_paths_enabled
    )


def start_storage_path_reads() -> None:
    """アプリの起動時に、パスの読み取りを受け付ける。"""
    global _reads_closed
    _reads_closed = False


def shutdown_storage_path_reads() -> None:
    """新しい読み取りの受付を閉じる。実行中のデーモンスレッドは終了を待たない。"""
    global _reads_closed
    _reads_closed = True


def _read_timeout(settings: Settings) -> float:
    # 次の回の始まりを超えて読み続けない（計画書 2.5 の「止められない呼び出し」）。
    return float(min(settings.inventory_sync_timeout_seconds, settings.storage_paths_interval_seconds))


def _full_deadline(deadline: float, settings: Settings) -> float:
    """次のホストの要求を始めてよい最後の時刻。実行中の 1 台が締め切りの内に終わる余裕を残す。"""
    return deadline - min(FULL_READ_RESERVE_SECONDS, _read_timeout(settings) / 2)


def select_due_hosts(
    hosts: Mapping[str, PathHost],
    last_full: Mapping[str, datetime],
    *,
    now: datetime,
    full_interval: timedelta,
    failed: Mapping[str, datetime],
) -> list[str]:
    """full を読むホストの並び。初めてのホスト（moid の順）、最後の full の古い順。

    前の回に失敗したホスト（``failed``）は、それぞれの群の後ろに回す。
    """
    readable = sorted(moid for moid, host in hosts.items() if host.readable)
    never = [moid for moid in readable if moid not in last_full]
    expired = [
        moid
        for _, moid in sorted(
            (as_utc(last_full[moid]), moid)
            for moid in readable
            if moid in last_full and now - as_utc(last_full[moid]) >= full_interval
        )
    ]
    return [
        moid
        for group in (never, expired)
        for moid in sorted(group, key=lambda m: m in failed)
    ]


def read_vcenter_paths(
    vcenter: VCenter,
    settings: Settings,
    *,
    deadline: float,
    select_due: Callable[[str, Mapping[str, PathHost]], list[str]],
) -> StoragePathRead:
    """接続から切断までを、呼び出したスレッドで行う（ジョブは専用のスレッドから呼ぶ）。"""
    return storage_jobs.read_with_connection(
        vcenter,
        settings,
        timeout=_read_timeout(settings),
        label="storage paths",
        read=lambda content: read_storage_paths(
            content,
            select_due=select_due,
            deadline=deadline,
            full_deadline=_full_deadline(deadline, settings),
            timeout_error=InventoryReadTimeout,
        ),
    )


@dataclass(slots=True)
class StoragePathResult:
    """1 回の読み取りと保存の件数（実機での確かめに使う。名前・デバイス ID は持たない）。"""

    hosts: int = 0
    readable_hosts: int = 0
    due_hosts: int = 0
    read_hosts: int = 0
    # config.storageDevice が missingSet か、LUN が 0 件で持ち越したホスト。
    carried_hosts: int = 0
    failed_hosts: int = 0
    luns: int = 0
    paths: int = 0
    skipped_luns: int = 0
    duplicate_paths: int = 0
    # パスの状態の分布と、パスの名前の形（runtime・接頭辞・other）の分布。
    states: dict[str, int] = field(default_factory=dict)
    shapes: dict[str, int] = field(default_factory=dict)
    complete: bool = True
    error: str | None = None


def _counts(read: StoragePathRead, error: str | None = None) -> StoragePathResult:
    values = [full.values for full in read.full.values() if full.values is not None]
    states: Counter[str] = Counter()
    shapes: Counter[str] = Counter()
    for host in values:
        for (key, element), value in host.values.items():
            if key == STORAGE_PATH_KEY:
                state = value.get("state")
                states[state if isinstance(state, str) else "none"] += 1
                shapes[path_name_shape(element)] += 1
    return StoragePathResult(
        hosts=len(read.hosts),
        readable_hosts=sum(host.readable for host in read.hosts.values()),
        due_hosts=len(read.due),
        read_hosts=len(values),
        carried_hosts=sum(full.values is None for full in read.full.values()),
        failed_hosts=read.failed,
        luns=sum(v.luns for v in values),
        paths=sum(v.paths for v in values),
        skipped_luns=sum(v.skipped_luns for v in values),
        duplicate_paths=sum(v.duplicate_paths for v in values),
        states=dict(states),
        shapes=dict(shapes),
        complete=read.complete,
        error=error,
    )


def _last_full(state: InventoryStorageSyncState | None) -> dict[str, datetime]:
    raw = (state.paths_full_read_at if state is not None else None) or {}
    result: dict[str, datetime] = {}
    for moid, text in raw.items():
        try:
            result[str(moid)] = as_utc(datetime.fromisoformat(str(text)))
        except ValueError:
            continue
    return result


async def persist_storage_paths(
    session: AsyncSession, vcenter_id: UUID, read: StoragePathRead
) -> None:
    """読めたホストの値と、消えたホストの掃除を保存し、成功を ``paths_*`` の列に記録する。

    vCenter ごとのロックの内側で、ほかの保存とは別の ``session_scope`` で呼ぶ。
    """
    state = await session.get(InventoryStorageSyncState, vcenter_id)
    if state is None:
        state = InventoryStorageSyncState(vcenter_id=vcenter_id)
        session.add(state)
    reset = (
        state.paths_instance_uuid is not None
        and state.paths_instance_uuid != read.instance_uuid
    )
    table = InventoryEntityState.__table__
    keys = list(STORAGE_PATH_RULES)
    stored: set[str] = set()
    if not reset:
        stored = set(
            await session.scalars(
                select(distinct(table.c.moid)).where(
                    table.c.vcenter_id == vcenter_id, table.c.key.in_(keys)
                )
            )
        )
    if not read.hosts and stored:
        # ホストが 0 台の応答を成功にすると、すべてのホストの行が消える。
        raise EntityStateReadMissing
    vanished = stored - set(read.hosts)

    entities: dict[str, ObservedEntity] = {}
    carried = 0
    for moid, full in read.full.items():
        if full.values is None:
            carried += 1
            continue
        entities[moid] = ObservedEntity(
            "HostSystem", read.hosts[moid].name if moid in read.hosts else None, full.values.values
        )
    observation = EntityStateObservation(
        read.instance_uuid, read.started_at, read.observed_at, entities, []
    )
    result = await apply_entity_states(
        session,
        vcenter_id,
        observation,
        STORAGE_PATH_RULES,
        reset=reset,
        moids=set(entities) | vanished,
    )

    started_at = as_utc(read.started_at)
    last_full = {} if reset else _last_full(state)
    last_full.update(dict.fromkeys(entities, started_at))
    # 消えたホストと、読めない状態のホスト（戻ったらすぐ読む）を外す。
    state.paths_full_read_at = {
        moid: at.isoformat()
        for moid, at in sorted(last_full.items())
        if moid in read.hosts and read.hosts[moid].readable
    }

    warnings: list[str] = []
    compared, changed = result.compared[STORAGE_PATH_KEY], result.changed[STORAGE_PATH_KEY]
    if compared >= _WARNING_MIN_COMPARED and changed * 2 >= compared:
        warnings.append(
            f"ストレージのパスの状態が、比べた {compared} 本のパスのうち {changed} 本で変わりました。"
        )
    compared, changed = result.compared[STORAGE_LUN_KEY], result.changed[STORAGE_LUN_KEY]
    if compared >= _WARNING_MIN_COMPARED and changed * 2 >= compared:
        warnings.append(f"LUN の状態が、比べた {compared} 個の LUN のうち {changed} 個で変わりました。")
    if carried:
        warnings.append(
            f"LUN とパスの情報が返らなかったホストが {carried} 台あり、前回の値を引き継ぎました"
            "（次の回に読み直します）。"
        )
    if read.failed:
        warnings.append(f"full の読み取りに失敗したホストが {read.failed} 台ありました。")
    unread = len(read.due) - len(read.full) - read.failed
    if not read.complete and unread > 0:
        reason = f"（{read.error}）" if read.error else "（時間の上限）"
        warnings.append(f"full を読めなかったホストが {unread} 台あり、次の回に回しました{reason}。")

    success_at = as_utc(read.observed_at)
    if state.paths_last_success_at is not None:
        success_at = max(success_at, as_utc(state.paths_last_success_at))
    if reset or state.paths_first_success_at is None:
        state.paths_first_success_at = success_at
    state.paths_instance_uuid = read.instance_uuid
    # 最後に成功した回の読み始め。ホストごとの新しさは paths_full_read_at で見る。
    state.paths_last_started_at = started_at
    state.paths_last_success_at = success_at
    state.paths_object_count = await session.scalar(
        select(func.count()).where(table.c.vcenter_id == vcenter_id, table.c.key == STORAGE_PATH_KEY)
    )
    if warnings:
        state.paths_last_warning = " ".join(warnings)
        state.paths_last_warning_at = success_at


async def record_storage_paths_failure(settings: Settings, vcenter_id: UUID, exc: Exception) -> str:
    """失敗を ``paths_*`` の列だけに残す。文言は例外の型の名前と定型句だけ。"""
    return await storage_jobs.record_failure(
        settings, vcenter_id, exc, prefix="paths", label="storage paths"
    )


async def _load_schedule(settings: Settings, vcenter_id: UUID) -> tuple[str | None, dict[str, datetime]]:
    async with session_scope(settings=settings) as session:
        state = await session.get(InventoryStorageSyncState, vcenter_id)
        return (state.paths_instance_uuid if state is not None else None), _last_full(state)


def _remember_failures(vcenter_id: UUID, read: StoragePathRead, now: datetime) -> None:
    cutoff = now - HOST_READ_SUSPECT_TTL
    failures = {
        moid: at for moid, at in _failed_hosts.get(vcenter_id, {}).items() if at >= cutoff and moid not in read.full
    }
    failures.update(dict.fromkeys(read.failed_hosts, now))
    _failed_hosts[vcenter_id] = failures


async def sync_storage_paths_once(
    settings: Settings, vcenter: VCenter, *, now: datetime | None = None
) -> StoragePathResult:
    """1 つの vCenter の、時期が来たホストの full を読み、保存する。失敗は ``paths_*`` に記録する。

    実機での確かめにも使う（返すのは件数・分布・例外の型の名前だけ）。``storage_paths_enabled`` は
    見ない（呼んだら読む）。
    """
    read: StoragePathRead | None = None
    at = as_utc(now) if now is not None else utcnow()
    try:
        instance, last_full = await _load_schedule(settings, vcenter.id)
        cutoff = at - HOST_READ_SUSPECT_TTL
        failed = {m: t for m, t in _failed_hosts.get(vcenter.id, {}).items() if t >= cutoff}
        full_interval = timedelta(seconds=settings.storage_paths_full_interval_seconds)

        def select_due(instance_uuid: str, hosts: Mapping[str, PathHost]) -> list[str]:
            known = last_full if instance is None or instance == instance_uuid else {}
            return select_due_hosts(hosts, known, now=at, full_interval=full_interval, failed=failed)

        if settings.mock_mode:
            read = mock_storage_paths(at, vcenter_name=vcenter.name, select_due=select_due)
        else:
            read = await storage_jobs.read_in_thread(
                _reads,
                closed=_reads_closed,
                vcenter_id=vcenter.id,
                timeout=_read_timeout(settings),
                name=f"storage-paths-{vcenter.id}",
                read=lambda deadline: read_vcenter_paths(
                    vcenter, settings, deadline=deadline, select_due=select_due
                ),
            )
        _remember_failures(vcenter.id, read, at)
        observed = read
        await storage_jobs.save_under_lock(
            settings, vcenter.id, lambda session: persist_storage_paths(session, vcenter.id, observed)
        )
    except Exception as exc:
        error = await record_storage_paths_failure(settings, vcenter.id, exc)
        return _counts(read, error) if read is not None else StoragePathResult(error=error)
    result = _counts(read)
    logger.info(
        "storage paths sync vcenter_id=%s hosts=%d due=%d read=%d carried=%d failed=%d luns=%d "
        "paths=%d complete=%s",
        vcenter.id,
        result.hosts,
        result.due_hosts,
        result.read_hosts,
        result.carried_hosts,
        result.failed_hosts,
        result.luns,
        result.paths,
        result.complete,
    )
    return result


async def sync_storage_paths(settings: Settings) -> None:
    """有効な vCenter を順に読み、失敗したときも次の vCenter へ進む（スケジューラのジョブ）。"""
    if not (settings.inventory_sync_enabled and settings.storage_paths_enabled):
        return
    try:
        for vcenter in await storage_jobs.enabled_vcenters(settings):
            await sync_storage_paths_once(settings, vcenter)
    except Exception as exc:
        # トレースバックは出さない（例外の本文に名前が入り得るため。型の名前と定型句だけ）。
        logger.warning("storage paths sync job failed: %s", inventory._failure_text(exc))
