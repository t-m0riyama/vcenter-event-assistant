"""ホストごとのマウントの状態のジョブ（Issue #562 の PR E1、計画書 2.9）。

- キーは ``storage.mount``。``moid`` はホスト、要素はデータストアの moid。保存は Issue #564 の
  ``apply_entity_states`` に、このキーの規則（``STORAGE_MOUNT_RULES``）だけを渡す。VM とホストの
  ジョブ（600 秒の同期）の規則には入れないので、互いのキーの行を消さない。
- 300 秒ごと（``storage_mount_interval_seconds``）の、600 秒の同期とは別のジョブである。読み取りは
  ジョブ専用のスレッドで、vCenter ごとのロック（``services.inventory._locks``）を持たずに行う。
  保存のトランザクションのときだけロックを取る（計画書 2.3・2.5 の「保存のときのロック」）。
- 停止のときは新しい読み取りを始めない（``shutdown_storage_mount_reads``）。実行中の 1 回は待たずに
  捨てる。停止の待ち（合計 75 秒）は増やさない。
- ログと収集の状態には、moid・件数・例外の型の名前だけを出す（データストアと NFS の名前は出さない）。
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime
from threading import Thread
from time import monotonic
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.connection import connect_vcenter, disconnect
from vcenter_event_assistant.collectors.storage_mounts import (
    StorageMountRead,
    read_storage_mounts,
)
from vcenter_event_assistant.collectors.storage_paths import (
    MOUNT_HASH_FIELDS,
    mount_value,
)
from vcenter_event_assistant.db.models import (
    InventoryEntityState,
    InventoryStorageSyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.mocks.mock_inventory import mock_storage_mounts
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services.entity_state import (
    EntityStateObservation,
    ObservedEntity,
    StateKeyRule,
    apply_entity_states,
)
from vcenter_event_assistant.services.inventory import (
    EntityStateReadMissing,
    InventoryReadsClosed,
    InventoryReadStillRunning,
    InventoryReadTimeout,
)
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

STORAGE_MOUNT_KEY = "storage.mount"
STORAGE_MOUNT_RULES = {
    STORAGE_MOUNT_KEY: StateKeyRule(
        elements=True,
        entity_types=frozenset({"HostSystem"}),
        # vmknic_active は値に持つが比べない（計画書 2.9）。比べない項目だけの変化は、変化の行を
        # 作らずに今の値を新しくする。
        hash_fields=MOUNT_HASH_FIELDS,
        refresh_value=True,
    ),
}
_CONNECTED = "connected"
# マウントの数の目安。超えても記録は続け、警告に件数を残す（設定にはしない。計画書 2.9 の見積もり）。
MOUNT_WARN_COUNT = 50_000

# vCenter ごとの読み取りのスレッド。前の回のスレッドが生きている間は、次の読み取りを始めない
# （応答の来ない要求は接続の時間切れまで返らない）。停止の後も、止まったスレッドの数えに残す。
_reads: dict[UUID, Thread] = {}
_reads_closed = False


def storage_mount_enabled(settings: Settings) -> bool:
    """ジョブが動く設定か（スケジューラ・インベントリの同期・マウントの記録がすべて有効）。"""
    return (
        settings.scheduler_enabled
        and settings.inventory_sync_enabled
        and settings.storage_mount_enabled
    )


def start_storage_mount_reads() -> None:
    """アプリの起動時に、マウントの読み取りを受け付ける。"""
    global _reads_closed
    _reads_closed = False


def shutdown_storage_mount_reads() -> None:
    """新しい読み取りの受付を閉じる。実行中のデーモンスレッドは終了を待たない。"""
    global _reads_closed
    _reads_closed = True


def _read_timeout(settings: Settings) -> float:
    # 次の回の始まりを超えて読み続けない（計画書 2.5 の「止められない呼び出し」）。
    return float(min(settings.inventory_sync_timeout_seconds, settings.storage_mount_interval_seconds))


def read_vcenter_mounts(vcenter: VCenter, settings: Settings, *, deadline: float) -> StorageMountRead:
    """接続から切断までを、呼び出したスレッドで行う（ジョブは専用のスレッドから呼ぶ）。"""
    si = connect_vcenter(
        host=vcenter.host,
        protocol=vcenter.protocol,
        port=vcenter.port,
        username=vcenter.username,
        password=vcenter.password,
        verify_ssl=vcenter.verify_ssl,
        proxy_url=settings.vcenter_http_proxy,
        ca_bundle_path=settings.vcenter_ca_bundle,
        http_connection_timeout=_read_timeout(settings),
    )
    try:
        return read_storage_mounts(
            si.RetrieveContent(), deadline=deadline, timeout_error=InventoryReadTimeout
        )
    finally:
        try:
            disconnect(si)
        except Exception as exc:
            logger.warning(
                "storage mount disconnect failed vcenter_id=%s: %s", vcenter.id, inventory._failure_text(exc)
            )


async def _read_in_thread(vcenter: VCenter, settings: Settings) -> StorageMountRead:
    if _reads_closed:
        raise InventoryReadsClosed
    running = _reads.get(vcenter.id)
    if running is not None:
        if running.is_alive():
            raise InventoryReadStillRunning
        _reads.pop(vcenter.id, None)

    timeout = _read_timeout(settings)
    future: Future[StorageMountRead] = Future()
    future.set_running_or_notify_cancel()
    deadline = monotonic() + timeout

    def run() -> None:
        try:
            future.set_result(read_vcenter_mounts(vcenter, settings, deadline=deadline))
        except BaseException as exc:
            future.set_exception(exc)

    thread = Thread(target=run, name=f"storage-mount-{vcenter.id}", daemon=True)
    _reads[vcenter.id] = thread
    thread.start()
    try:
        async with asyncio.timeout(timeout):
            # 取り消し（停止）のときは待たずに抜ける。スレッドの結果は捨てる。
            return await asyncio.wrap_future(future)
    except TimeoutError:
        if future.done():
            raise
        raise InventoryReadTimeout from None


@dataclass(frozen=True, slots=True)
class StorageMountResult:
    """1 回の読み取りと保存の件数（実機での確かめに使う。名前は持たない）。"""

    hosts: int
    disconnected_hosts: int
    datastores: int
    unreadable_datastores: int
    inaccessible_datastores: int
    mounts: int
    error: str | None = None


def _counts(read: StorageMountRead, error: str | None = None) -> StorageMountResult:
    return StorageMountResult(
        hosts=len(read.hosts),
        disconnected_hosts=sum(h.connection != _CONNECTED for h in read.hosts.values()),
        datastores=len(read.datastores),
        unreadable_datastores=sum(not d.readable for d in read.datastores.values()),
        inaccessible_datastores=sum(d.accessible is False for d in read.datastores.values()),
        mounts=sum(len(d.mounts) for d in read.datastores.values()),
        error=error,
    )


async def persist_storage_mounts(
    session: AsyncSession, vcenter_id: UUID, read: StorageMountRead
) -> None:
    """マウントの読み取りを保存し、成功を ``mount_*`` の列に記録する。

    vCenter ごとのロックの内側で、ほかの保存とは別の ``session_scope`` で呼ぶ。

    - 接続していないホスト（接続の状態を読めなかったホストを含む）は、キーごと持ち越す。
    - 読めなかったデータストア（パスが missingSet）と ``mountInfo`` の無いマウントは、その要素
      だけを持ち越す（値も ``verified_at`` も変えない）。同じホストのほかの要素は記録する。
    - ``Datastore.host`` から消えたマウントは、``removed`` の行を書いて消す。
    - vCenter から消えたホストの行は、今の保存の規則のとおり消すだけにする。
    - ``mount_instance_uuid`` が変わったら、``storage.mount`` の行だけを消してやり直す。
    """
    state = await session.get(InventoryStorageSyncState, vcenter_id)
    if state is None:
        state = InventoryStorageSyncState(vcenter_id=vcenter_id)
        session.add(state)
    reset = (
        state.mount_instance_uuid is not None
        and state.mount_instance_uuid != read.instance_uuid
    )
    table = InventoryEntityState.__table__
    existing: dict[tuple[str, str], Any] = {}
    if not reset:
        existing = {
            (row.moid, row.element): row
            for row in await session.execute(
                select(
                    table.c.id,
                    table.c.moid,
                    table.c.element,
                    table.c.value,
                    table.c.verified_at,
                    table.c.entity_name,
                ).where(
                    table.c.vcenter_id == vcenter_id, table.c.key == STORAGE_MOUNT_KEY
                )
            )
        }
    if not read.hosts and (existing or any(d.mounts for d in read.datastores.values())):
        # ホストが 0 台の応答を成功にすると、今の値がすべて消える。
        raise EntityStateReadMissing
    # ホストは返ったのにデータストアが 0 件（権限の欠け・応答の欠け）。前回の行があれば 1 回目は
    # 持ち越し、2 回続いたら記録する（ZERO_GUARDED_KEYS の held と同じ考え方）。
    empty_held = bool(
        read.hosts and not read.datastores and existing and not state.mount_empty_held
    )

    entities: dict[str, ObservedEntity] = {}
    for moid, host in read.hosts.items():
        entity = ObservedEntity("HostSystem", host.name)
        if host.connection != _CONNECTED or empty_held:
            # vCenter の見え方が古いかもしれないので、値を変えない（計画書 2.9）。
            entity.carry_over.add(STORAGE_MOUNT_KEY)
        entities[moid] = entity

    # マウントの一覧には出るのにホストの応答に無いホスト（応答の不整合）。前回の行があれば、
    # 黙って消さずに持ち越す（600 秒の同期の carry_over_unreported と同じ考え方）。
    names = {moid: row.entity_name for (moid, _), row in existing.items()}
    unreported = {
        mount.host
        for datastore in read.datastores.values()
        for mount in datastore.mounts
        if mount.host not in entities and mount.host in names
    }
    for moid in sorted(unreported):
        entities[moid] = ObservedEntity("HostSystem", names[moid], carry_over={STORAGE_MOUNT_KEY})

    def recording(moid: str) -> ObservedEntity | None:
        entity = entities.get(moid)
        return None if entity is None or STORAGE_MOUNT_KEY in entity.carry_over else entity

    unread: set[tuple[str, str]] = set()
    missing_info = 0
    unreadable = {ds for ds, d in read.datastores.items() if not d.readable}
    for ds, datastore in read.datastores.items():
        if not datastore.readable:
            continue
        for mount in datastore.mounts:
            entity = recording(mount.host)
            # 読んだホストに無いマウント（応答の間に足されたホスト）は、次の回に記録する。
            if entity is None:
                continue
            if not mount.info:
                missing_info += 1
                unread.add((mount.host, ds))
                continue
            entity.values[STORAGE_MOUNT_KEY, ds] = mount_value(
                mount, datastore_type=datastore.datastore_type
            )
    unread.update(key for key in existing if key[1] in unreadable)

    # 要素ごとの持ち越し: 前の値をそのまま観測に入れ（比べる項目が同じなので変化の行は書かない）、
    # 保存の後に verified_at を前の値に戻す。キーごとの持ち越し（carry_over）はホストの全要素を止めるため。
    restore: list[dict[str, Any]] = []
    for host_moid, ds in sorted(unread):
        old = existing.get((host_moid, ds))
        target = recording(host_moid)
        if old is None or target is None:
            continue
        target.values[STORAGE_MOUNT_KEY, ds] = dict(old.value)
        restore.append({"row_id": old.id, "verified_at": as_utc(old.verified_at)})

    warnings: list[str] = []
    if empty_held:
        warnings.append(
            "ホストは返りましたがデータストアが 0 件でした。前回の値を引き継ぎました"
            "（2 回続いたら記録します）。"
        )
    if unreported:
        warnings.append(
            f"マウントの一覧に出たのにホストの応答に無いホストが {len(unreported)} 台あり、"
            "前回の値を引き継ぎました。"
        )
    total_mounts = sum(len(d.mounts) for d in read.datastores.values())
    if total_mounts > MOUNT_WARN_COUNT:
        warnings.append(
            f"マウントが {total_mounts} 件あり、目安の {MOUNT_WARN_COUNT} 件を超えました。"
            "応答と保存が大きくなるので、STORAGE_MOUNT_INTERVAL_SECONDS を延ばすことを検討してください。"
        )
    if unreadable:
        warnings.append(
            f"マウントの状態を読めなかったデータストアが {len(unreadable)} 件あり、前回の値を引き継ぎました。"
        )
    if missing_info:
        warnings.append(
            f"マウントの情報が返らなかったマウントが {missing_info} 件あり、前回の値を引き継ぎました。"
        )
    observation = EntityStateObservation(
        read.instance_uuid, read.started_at, read.observed_at, entities, warnings
    )
    result = await apply_entity_states(
        session, vcenter_id, observation, STORAGE_MOUNT_RULES, reset=reset
    )
    if restore:
        await session.execute(
            update(table)
            .where(table.c.id == bindparam("row_id"))
            .values(verified_at=bindparam("verified_at")),
            restore,
        )

    started_at = as_utc(read.started_at)
    success_at = as_utc(read.observed_at)
    if state.mount_last_success_at is not None:
        success_at = max(success_at, as_utc(state.mount_last_success_at))
    if reset or state.mount_first_success_at is None:
        state.mount_first_success_at = success_at
    state.mount_instance_uuid = read.instance_uuid
    # 最後に成功した観測の読み始め。持ち越しの判定に使うので、成功のときだけ書く。
    state.mount_last_started_at = started_at
    state.mount_last_success_at = success_at
    # この回に値を書いたマウントの数（要素ごとの持ち越しを含み、キーごとに持ち越したホスト〔切断中・
    # 応答に無い〕のマウントは数えない）。データストアが 0 件で持ち越した回は前回の数のまま。
    if not empty_held:
        state.mount_object_count = sum(len(entity.values) for entity in entities.values())
    state.mount_empty_held = empty_held
    all_warnings = [*result.warnings, *observation.warnings]
    if all_warnings:
        state.mount_last_warning = " ".join(all_warnings)
        state.mount_last_warning_at = success_at


async def record_storage_mount_failure(
    settings: Settings, vcenter_id: UUID, exc: Exception
) -> str:
    """失敗を ``mount_*`` の列だけに残す。文言は例外の型の名前と定型句だけ。"""
    error = inventory._failure_text(exc)
    try:
        async with session_scope(settings=settings) as session:
            if await session.get(VCenter, vcenter_id) is None:
                logger.warning("storage mount target deleted vcenter_id=%s: %s", vcenter_id, error)
                return error
            state = await session.get(InventoryStorageSyncState, vcenter_id)
            if state is None:
                state = InventoryStorageSyncState(vcenter_id=vcenter_id)
                session.add(state)
            state.mount_last_failure_at = utcnow()
            state.mount_last_error = error
    except Exception as record_error:
        logger.warning(
            "storage mount failure record failed vcenter_id=%s: %s (sync failure: %s)",
            vcenter_id,
            inventory._failure_text(record_error),
            error,
        )
        return error
    logger.warning("storage mount sync failed vcenter_id=%s: %s", vcenter_id, error)
    return error


async def sync_storage_mounts_once(
    settings: Settings, vcenter: VCenter, *, now: datetime | None = None
) -> StorageMountResult | None:
    """1 つの vCenter のマウントを読み、保存する。失敗は ``mount_*`` に記録し、件数に入れて返す。

    実機での確かめにも使う（返すのは件数と例外の型の名前だけ）。読み取りの前に失敗したときは
    件数を 0 にして返す。
    """
    read: StorageMountRead | None = None
    try:
        if settings.mock_mode:
            read = mock_storage_mounts(now or utcnow(), vcenter_name=vcenter.name)
        else:
            read = await _read_in_thread(vcenter, settings)
        lock = inventory._locks.setdefault(vcenter.id, asyncio.Lock())
        async with lock:
            async with session_scope(settings=settings) as session:
                await persist_storage_mounts(session, vcenter.id, read)
    except Exception as exc:
        error = await record_storage_mount_failure(settings, vcenter.id, exc)
        if read is None:
            return StorageMountResult(0, 0, 0, 0, 0, 0, error=error)
        return _counts(read, error)
    result = _counts(read)
    logger.info(
        "storage mount sync vcenter_id=%s hosts=%d disconnected=%d datastores=%d unreadable=%d "
        "inaccessible=%d mounts=%d",
        vcenter.id,
        result.hosts,
        result.disconnected_hosts,
        result.datastores,
        result.unreadable_datastores,
        result.inaccessible_datastores,
        result.mounts,
    )
    return result


async def sync_storage_mounts(settings: Settings) -> None:
    """有効な vCenter を順に読み、失敗したときも次の vCenter へ進む（スケジューラのジョブ）。"""
    if not (settings.inventory_sync_enabled and settings.storage_mount_enabled):
        return
    try:
        async with session_scope(settings=settings) as session:
            targets = (
                await session.scalars(
                    select(VCenter).where(VCenter.is_enabled.is_(True)).order_by(VCenter.name)
                )
            ).all()
        for vcenter in targets:
            await sync_storage_mounts_once(settings, vcenter)
    except Exception as exc:
        # トレースバックは出さない（例外の本文に名前が入り得るため。型の名前と定型句だけ）。
        logger.warning("storage mount sync job failed: %s", inventory._failure_text(exc))

