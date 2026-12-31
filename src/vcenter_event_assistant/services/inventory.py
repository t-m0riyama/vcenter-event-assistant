"""インベントリの観測を保存し、有効な vCenter を順に収集する。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from threading import Thread
from time import monotonic
from typing import Any
from uuid import UUID
from weakref import WeakValueDictionary

from pyVmomi import vim
from sqlalchemy import bindparam, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.connection import (
    RequestDeadline,
    connect_vcenter,
    disconnect,
)
from vcenter_event_assistant.collectors.dvs_config import (
    DVS_PORTGROUP_TYPE,
    DvsObjectsGone,
    DvsReadMissing,
    DvsReadTimeout,
    read_dvs_config,
)
from vcenter_event_assistant.collectors.inventory import (
    InventoryObservation,
    read_inventory,
)
from vcenter_event_assistant.collectors.inventory_config import (
    ConfigBaseline,
    ConfigObservation,
    ConfigReadTimeout,
    read_inventory_config,
)
from vcenter_event_assistant.collectors.entity_state import (
    EntityStateReadTimeout,
    HostCertificateRead,
    HostReadOutcome,
    HostSensorRead,
    HostTimeRead,
    StateRead,
    VCenterRead,
    apply_host_read,
    apply_vcenter_read,
    carry_over_unreported,
    connected_hosts,
    is_vcenter_read,
    read_entity_states,
)
from vcenter_event_assistant.collectors.pnic_state import (
    PnicReadMissing,
    PnicReadTimeout,
    read_host_pnics,
)
from vcenter_event_assistant.db.models import (
    InventoryConfigDiff,
    InventoryDatastoreDevice,
    InventoryEntityStateChange,
    InventoryObject,
    InventoryRelation,
    InventorySyncRun,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.mocks.mock_inventory import (
    mock_dvs_config,
    mock_entity_states,
    mock_host_pnics,
    mock_inventory,
    mock_inventory_config,
)
from vcenter_event_assistant.plugins.runtime import _safe_error
from vcenter_event_assistant.services.entity_state import (
    ENTITY_STATE_RULES,
    VCENTER_ENTITY_TYPE,
    VCENTER_MOID,
    EntityStateObservation,
    ensure_vcenter_entity,
    persist_entity_states,
    read_times,
)
from vcenter_event_assistant.services.inventory_config import (
    config_baselines,
    has_dvs_config,
    persist_dvs_config,
    persist_inventory_config,
)
from vcenter_event_assistant.services.pnic_state import persist_host_pnics
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

_locks: WeakValueDictionary[UUID, asyncio.Lock] = WeakValueDictionary()
_WORKER_COUNT = 2
_reads_closed = False
_CONFIG_DEADLINE_FRACTION = 0.8
# 状態の読み取りの取り分（計画書 2.4 の 5）。構成の締め切り（読み始めから 8 割）の内側で、
# 関係の読み取りの直後に、この割合だけを使う。構成は状態が使った残りで読む。
_STATE_DEADLINE_FRACTION = 0.2
# 追加の読み取り（ホストのセンサーなど。HostStateRead）の上限（Issue #561 のレビュー）。構成の後に
# 読むので、構成の読み始めは遅れない。1 つの読み取りは、読み始めから全体の 2 割まで、かつ全体の
# 読み始めから 95% の時刻まで（保存の側が待つ期限 expires の手前で止める）。
_HOST_READ_FRACTION = 0.2
_HOST_READ_END_FRACTION = 0.95
# 最後に切り離して読むもの（TailRead）の 1 つ分の上限。既存の読み取りが使い残した時間だけを使う。
_TAIL_READ_FRACTION = 0.1
# 最後の読み取りがある回の、切断（ログアウト）の全体の上限。0.95T の後の残り（0.05T）と、この秒数の短い方。
_TAIL_DISCONNECT_FRACTION = 0.05
_TAIL_DISCONNECT_SECONDS = 5.0
# 停止の取り消しを受けたとき、受け取り済みの基本の観測の保存に使う上限（秒）。スケジューラが
# 取り消した後に待つ時間（jobs/scheduler.py の _CANCEL_GRACE_SECONDS、5 秒）の内に収める。
_CANCEL_SAVE_SECONDS = 4.0
# 状態の読み取りが 0 件でも、関係の読み取りでこの種類が見えていたら失敗にする。
_STATE_ENTITY_TYPES = frozenset({"HostSystem", "VirtualMachine"})


class _ConfigFuture(Future[ConfigObservation | None]):
    # 構成の結果を受け取った後も、切断中はスレッド枠を空けない。
    thread: Thread

    def __init__(self) -> None:
        super().__init__()
        # 切断まで終わったら結果が入る。
        self.finished: Future[None] = Future()
        self.finished.set_running_or_notify_cancel()


_reads: dict[UUID, _ConfigFuture] = {}
# 追加の読み取りで失敗したホストと、その時刻（vCenter と読み取りの名前ごと）。次の回の読む順で、
# 前回読めた時刻の代わりに使い、失敗したホストが毎回先頭を塞がないようにする。プロセスの中だけで
# 覚える（再起動の後の最初の回は、失敗したホストをもう一度先に試す）。移行は足さない。
_host_read_failures: dict[tuple[UUID, str], dict[str, datetime]] = {}
# 最後に失敗してからこの時間が過ぎたホストは忘れ、普通の読む順に戻す（上限の取り分で読み直せない
# 回が続いても、一時的な失敗のホストを後回しにし続けない）。失敗し続けるホストは時刻が新しくなり続ける。
HOST_READ_SUSPECT_TTL = timedelta(hours=1)


@dataclass
class _StateFutures:
    """状態の結果。基本の観測と、追加の読み取りごとの結果を別に待つ（Issue #561 のレビュー）。"""

    base: Future[EntityStateObservation | None] = field(default_factory=Future)
    extras: list[tuple[StateRead, Future[HostReadOutcome | None]]] = field(
        default_factory=list
    )


@dataclass(frozen=True)
class TailRead:
    """同期の一番最後に、ほかの記録から切り離して読むもの（Issue #567 の計画書 2.4）。

    既存の読み取りがすべて終わった後に、使い残した時間だけで読み、別のトランザクションで保存する。どんな
    失敗をしても、基本の状態・センサーなど・構成の時間も記録も失わせない。成否は ``prefix`` の列だけに残す。
    """

    timeout_error: type[TimeoutError]
    missing_error: type[Exception]
    # 接続、関係の観測、接続中のホスト（基本の状態を読まなかった・読めなかった・0 件だった回は None）、
    # 締め切り。読み取りのスレッドで呼ぶ。失敗は例外にする。この中の要求は、締め切りの時刻に切られる。
    read: Callable[[Any, InventoryObservation, list[str] | None, float], Any]
    mock: Callable[[InventoryObservation], Any]
    # 例外を投げると保存を巻き戻す。書いたものを残したまま失敗にするときは、その例外を返す。
    persist: Callable[[AsyncSession, UUID, InventoryObservation, Any], Awaitable[Exception | None]]
    # この回に読むか。関係の観測で決める（読み取りのスレッドと、保存の側の両方で呼ぶ）。偽なら要求を送らず、
    # 時間も分け合わず、成否の列にも触れない。
    wanted: Callable[[InventoryObservation], bool] = lambda observation: True
    # 関係の読み取りが失敗した回に、同じ失敗を自分の列にも残すか。
    record_relation_failure: bool = True


async def _host_pnic_tail(settings: Settings, vcenter_id: UUID) -> TailRead | None:
    """物理 NIC のリンクの状態と速度（``host.pnic``）。既定で無効。"""
    if not (settings.inventory_state_enabled and settings.inventory_state_pnic_enabled):
        return None
    return TailRead(
        timeout_error=PnicReadTimeout,
        missing_error=PnicReadMissing,
        read=lambda content, observation, hosts, deadline: read_host_pnics(
            content, hosts, deadline=deadline
        ),
        mock=mock_host_pnics,
        persist=persist_host_pnics,
    )


async def _dvs_config_tail(settings: Settings, vcenter_id: UUID) -> TailRead | None:
    """分散スイッチと分散ポートグループの構成。既定で無効。

    分散ポートグループが 1 つも見えず、保存済みの行も無い回は、何も送らない（計画書 2.1 の「送る条件」）。
    """
    if not (settings.inventory_config_enabled and settings.inventory_config_dvs_enabled):
        return None
    async with session_scope(settings=settings) as session:
        stored = await has_dvs_config(session, vcenter_id)
    return TailRead(
        timeout_error=DvsReadTimeout,
        missing_error=DvsReadMissing,
        read=lambda content, observation, hosts, deadline: read_dvs_config(content, deadline=deadline),
        mock=mock_dvs_config,
        persist=persist_dvs_config,
        wanted=lambda observation: stored or any(
            obj.entity_type == DVS_PORTGROUP_TYPE for obj in observation.objects.values()
        ),
        # 行が無ければ次の回に読むとは限らず、残した失敗を消す成功が来ないことがある。
        record_relation_failure=stored,
    )


# 成否の列の接頭辞（``inventory_sync_states`` の ``{prefix}_last_error`` など。ログの名前にも使う）から、その回の
# 読み取りを用意する関数（無効なら None を返す。同期の始めに vCenter ごとに呼ぶので、DB を読んでよい）への対応。
# 並びの順に読む。
_TAIL_SOURCES: Mapping[str, Callable[[Settings, UUID], Awaitable[TailRead | None]]] = {
    "state_pnic": _host_pnic_tail,
    "config_dvs": _dvs_config_tail,
}


@dataclass(frozen=True)
class _Tail:
    prefix: str
    spec: TailRead
    future: Future[Any] = field(default_factory=Future)


async def _tail_reads(settings: Settings, vcenter_id: UUID) -> list[_Tail]:
    """この回の最後の読み取り。用意に失敗したものは、それだけの失敗として残し、ほかは続ける。"""
    tails = []
    for prefix, prepare in _TAIL_SOURCES.items():
        try:
            spec = await prepare(settings, vcenter_id)
        except Exception as exc:
            await record_entity_state_failure(settings, vcenter_id, exc, prefix=prefix)
            continue
        if spec is not None:
            tails.append(_Tail(prefix, spec))
    return tails


class InventoryReadTimeout(TimeoutError):
    """観測の読み取りがタイムアウトした。"""


class InventoryReadStillRunning(Exception):
    """同じ vCenter の前回の読み取りが残っている。"""


class InventoryWorkerUnavailable(Exception):
    """収集用の専用スレッドに空きがない。"""


class InventoryReadsClosed(Exception):
    """アプリの終了中で新しい読み取りを開始できない。"""


class ConfigReadMissing(Exception):
    """有効な構成読み取りから結果が返らなかった。"""


class EntityStateReadMissing(Exception):
    """有効な状態の読み取りから結果が返らなかった。"""


# 画面の案内は frontend/src/utils/collectionErrorMessage.ts。型を足したら
# tests/test_collection_error_records.py の一覧を書き直し、案内も足す。
_READ_ERRORS = {
    InventoryReadTimeout: "読み取りがタイムアウトしました。",
    ConfigReadTimeout: "構成の読み取りがタイムアウトしました。",
    InventoryReadStillRunning: "前回の読み取りがまだ実行中です。",
    InventoryWorkerUnavailable: "専用スレッドに空きがありません。",
    InventoryReadsClosed: "インベントリの読み取り受付は終了しました。",
    ConfigReadMissing: "構成の読み取り結果を受け取れませんでした。",
    EntityStateReadTimeout: "状態の読み取りがタイムアウトしました。",
    EntityStateReadMissing: "状態の読み取り結果を受け取れませんでした。",
    PnicReadTimeout: "物理 NIC の読み取りの時間が足りませんでした。",
    PnicReadMissing: "物理 NIC の値を 1 台も読めませんでした。",
    DvsReadTimeout: "分散スイッチの読み取りの時間が足りませんでした。",
    DvsReadMissing: "分散スイッチの値を 1 つも読めませんでした。",
    DvsObjectsGone: "前回あった分散スイッチか分散ポートグループが 1 つも返りませんでした。",
}


def start_inventory_reads() -> None:
    """アプリの起動時にインベントリの読み取りを受け付ける。"""
    global _reads_closed
    _reads_closed = False


def shutdown_inventory_reads() -> None:
    """新しい読み取りの受付を閉じる。実行中のデーモンスレッドは終了を待たない。

    再起動後も読み取りスレッドの総数を抑えるため、止まった読み取りの
    数えに使う ``_reads`` は意図して残す。
    """
    global _reads_closed
    _reads_closed = True


def read_vcenter_inventory(
    vcenter: VCenter,
    settings: Settings,
    *,
    after_relations: Callable[[InventoryObservation, datetime, object], None]
    | None = None,
    disconnect_limit: Callable[[], float | None] | None = None,
) -> InventoryObservation:
    """接続から切断までを専用スレッドで実行する。``disconnect_limit`` は、切断の全体の上限の秒数を返す。"""
    si = connect_vcenter(
        host=vcenter.host,
        protocol=vcenter.protocol,
        port=vcenter.port,
        username=vcenter.username,
        password=vcenter.password,
        verify_ssl=vcenter.verify_ssl,
        proxy_url=settings.vcenter_http_proxy,
        ca_bundle_path=settings.vcenter_ca_bundle,
        http_connection_timeout=settings.inventory_sync_timeout_seconds,
    )
    try:
        content = si.RetrieveContent()
        observation = read_inventory(content)
        observed_at = utcnow()
        if after_relations is not None:
            after_relations(observation, observed_at, content)
        return observation
    finally:
        disconnect_seconds = None if disconnect_limit is None else disconnect_limit()
        disconnect_started = monotonic()
        try:
            with (
                nullcontext()
                if disconnect_seconds is None
                else RequestDeadline(si._stub, disconnect_seconds)
            ):
                disconnect(si)
        except Exception as exc:
            logger.warning(
                "inventory disconnect failed vcenter_id=%s: %s",
                vcenter.id,
                _safe_error(exc),
            )
        else:
            # pyVim の Disconnect は中の例外を捨てるので、ログアウトが切れたことは経過で見分ける。
            if (
                disconnect_seconds is not None
                and monotonic() - disconnect_started >= disconnect_seconds
            ):
                logger.warning(
                    "inventory disconnect timed out vcenter_id=%s limit_seconds=%.1f",
                    vcenter.id,
                    disconnect_seconds,
                )


async def persist_inventory(
    session: AsyncSession,
    vcenter_id: UUID,
    observation: InventoryObservation,
    *,
    observed_at: datetime,
    started_at: datetime,
) -> None:
    """管理対象・関係・観測時刻・収集状態を呼び出し元のトランザクションで更新する。"""
    state = await session.get(InventorySyncState, vcenter_id)
    if state is None:
        state = InventorySyncState(vcenter_id=vcenter_id)
        session.add(state)
    t = as_utc(observed_at)
    if state.last_success_at is not None:
        t = max(t, as_utc(state.last_success_at))
    reset = (
        state.instance_uuid is not None
        and state.instance_uuid != observation.instance_uuid
    )
    objects = observation.objects
    relations = InventoryRelation.__table__
    open_filter = (relations.c.vcenter_id == vcenter_id, relations.c.valid_to.is_(None))
    if reset:
        logger.warning(
            "inventory instance changed vcenter_id=%s old_instance_uuid=%s new_instance_uuid=%s",
            vcenter_id,
            state.instance_uuid,
            observation.instance_uuid,
        )
        await session.execute(update(relations).where(*open_filter).values(valid_to=t))
        await session.execute(
            update(InventoryObject)
            .where(
                InventoryObject.vcenter_id == vcenter_id,
                InventoryObject.removed_at.is_(None),
            )
            .values(removed_at=t)
        )
        existing = {}
    else:
        rows = await session.execute(
            select(
                relations.c.id,
                relations.c.kind,
                relations.c.child_moid,
                relations.c.parent_moid,
            ).where(*open_filter)
        )
        existing = {
            (kind, child, parent): row_id for row_id, kind, child, parent in rows
        }

    current = observation.relations | {
        (kind, child, parent)
        for kind, child, parent in existing
        if (kind, child) in observation.carry_over
        and child in objects
        and parent in objects
    }
    if closed := existing.keys() - current:
        await session.execute(
            update(relations)
            .where(
                relations.c.id == bindparam("relation_id"),
                relations.c.valid_to.is_(None),
            )
            .values(valid_to=t),
            [{"relation_id": existing[edge]} for edge in closed],
        )
    if opened := current - existing.keys():
        await session.execute(
            insert(relations),
            [
                dict(
                    vcenter_id=vcenter_id,
                    kind=kind,
                    child_moid=child,
                    parent_moid=parent,
                    valid_from=t,
                )
                for kind, child, parent in opened
            ],
        )

    stored = {
        obj.moid: obj
        for obj in await session.scalars(
            select(InventoryObject).where(InventoryObject.vcenter_id == vcenter_id)
        )
    }
    for moid, data in objects.items():
        obj = stored.pop(moid, None)
        if obj is None:
            session.add(
                InventoryObject(
                    vcenter_id=vcenter_id,
                    moid=moid,
                    name=data.name if data.name is not None else moid,
                    entity_type=data.entity_type,
                    first_seen_at=t,
                )
            )
        else:
            if data.name is not None:
                obj.name = data.name
            obj.entity_type = data.entity_type
            # 前の vCenter でしか見えていなかった対象が、後の観測で戻ることもある。
            if reset or (
                obj.removed_at is not None
                and state.first_success_at is not None
                and as_utc(obj.first_seen_at) < as_utc(state.first_success_at)
            ):
                obj.first_seen_at = t
            obj.removed_at = None
    for obj in stored.values():
        if obj.removed_at is None:
            obj.removed_at = t

    if state.object_count and len(objects) * 2 <= state.object_count:
        state.last_warning = f"管理対象が前回の {state.object_count} 件から {len(objects)} 件に減りました。"
        state.last_warning_at = t
    if reset or state.first_success_at is None:
        state.first_success_at = t
    state.instance_uuid = observation.instance_uuid
    state.last_started_at = as_utc(started_at)
    state.last_success_at = t
    state.object_count = len(objects)
    state.relation_count = len(current)
    session.add(InventorySyncRun(vcenter_id=vcenter_id, observed_at=t))


def _failure_text(exc: Exception) -> str:
    detail = _READ_ERRORS.get(type(exc))
    if isinstance(exc, DvsReadMissing) and exc.args:
        detail = f"分散スイッチの、見えた {exc.args[0]} 件の値を 1 つも読めませんでした。"
    return f"{type(exc).__name__}: {detail}" if detail else _safe_error(exc)


async def record_entity_state_failure(
    settings: Settings, vcenter_id: UUID, exc: Exception, *, prefix: str = "state"
) -> None:
    """状態の読み取り・保存の失敗を ``state_*`` の列だけに残す（Issue #564）。

    最後に切り離して読むもの（``TailRead``）の失敗は、``prefix`` を渡して自分の列だけに残す。
    関係と構成の列には触れない。``state_last_started_at`` は最後に成功した観測の
    読み始めの時刻なので、失敗では書かない。
    """
    error = _failure_text(exc)
    try:
        async with session_scope(settings=settings) as session:
            if await session.get(VCenter, vcenter_id) is None:
                logger.warning(
                    "inventory %s target deleted vcenter_id=%s: %s", prefix, vcenter_id, error
                )
                return
            state = await session.get(InventorySyncState, vcenter_id)
            if state is None:
                state = InventorySyncState(vcenter_id=vcenter_id)
                session.add(state)
            for name, value in (("last_failure_at", utcnow()), ("last_error", error)):
                # 無い列の名前への setattr は黙って通るので、先に列があることを確かめる。
                getattr(InventorySyncState, f"{prefix}_{name}")
                setattr(state, f"{prefix}_{name}", value)
    except Exception as record_error:
        logger.warning(
            "inventory %s failure record failed vcenter_id=%s: %s (sync failure: %s)",
            prefix,
            vcenter_id,
            _safe_error(record_error),
            error,
        )
        return
    logger.warning("inventory %s sync failed vcenter_id=%s: %s", prefix, vcenter_id, error)


async def _record_failure(
    settings: Settings,
    vcenter_id: UUID,
    started_at: datetime,
    exc: Exception,
    *,
    relations: bool = True,
) -> None:
    error = _failure_text(exc)
    try:
        async with session_scope(settings=settings) as session:
            if await session.get(VCenter, vcenter_id) is None:
                logger.warning(
                    "inventory sync target deleted vcenter_id=%s: %s", vcenter_id, error
                )
                return
            state = await session.get(InventorySyncState, vcenter_id)
            if state is None:
                state = InventorySyncState(vcenter_id=vcenter_id)
                session.add(state)
            failed_at = utcnow()
            if relations:
                state.last_started_at = started_at
                state.last_failure_at = failed_at
                state.last_error = error
            if settings.inventory_config_enabled:
                state.config_last_failure_at = failed_at
                state.config_last_error = error
            # 関係の読み取りが失敗した回は、状態も読めていない（同じ接続で読むため）。
            if relations and settings.inventory_state_enabled:
                state.state_last_failure_at = failed_at
                state.state_last_error = error
    except Exception as record_error:
        # 削除が失敗記録と重なった場合も外部キーが状態の再作成を防ぐ。
        logger.warning(
            "inventory failure record failed vcenter_id=%s: %s (sync failure: %s)",
            vcenter_id,
            _safe_error(record_error),
            error,
        )
        return
    logger.warning(
        "%s vcenter_id=%s: %s",
        "inventory sync failed" if relations else "inventory config sync failed",
        vcenter_id,
        error,
    )


def _log_state_read(
    vcenter_id: UUID,
    started: float,
    share_deadline: float,
    *,
    states: EntityStateObservation | None = None,
    error: BaseException | None = None,
) -> None:
    """状態の読み取りにかかった秒数と件数を残す（取り分との比べ合わせに使う）。"""
    elapsed = monotonic() - started
    share = share_deadline - started
    if error is not None:
        logger.info(
            "inventory state read failed vcenter_id=%s elapsed_seconds=%.1f "
            "share_seconds=%.1f error=%s",
            vcenter_id,
            elapsed,
            share,
            type(error).__name__,
        )
        return
    assert states is not None
    kinds = [entity.entity_type for entity in states.entities.values()]
    logger.info(
        "inventory state read vcenter_id=%s elapsed_seconds=%.1f share_seconds=%.1f "
        "vms=%d hosts=%d datastores=%d",
        vcenter_id,
        elapsed,
        share,
        kinds.count("VirtualMachine"),
        kinds.count("HostSystem"),
        kinds.count("Datastore"),
    )


def _log_host_read(
    vcenter_id: UUID,
    read: StateRead,
    started: float,
    limit: float,
    outcome: HostReadOutcome,
) -> None:
    """追加の読み取り（センサーなど）にかかった秒数と件数を残す（上限との比べ合わせに使う）。"""
    logger.info(
        "inventory host read vcenter_id=%s read=%s elapsed_seconds=%.1f limit_seconds=%.1f "
        "hosts=%d read_hosts=%d elements=%d",
        vcenter_id,
        read.name,
        monotonic() - started,
        limit - started,
        outcome.hosts,
        len(outcome.patches),
        outcome.elements,
    )


async def _read_with_timeout(
    vcenter: VCenter,
    settings: Settings,
    baseline_uuid: str | None = None,
    baselines: dict[str, ConfigBaseline] | None = None,
    host_reads: Sequence[StateRead] = (),
    tails: Sequence[_Tail] = (),
) -> tuple[
    InventoryObservation,
    datetime,
    _ConfigFuture,
    _StateFutures,
    float,
]:
    """関係・状態・構成・追加の読み取りを、同じ専用スレッドと接続で順に読む。

    関係の結果を待って返し、状態と構成の ``Future`` は呼び出し元が関係を保存した後に待つ。
    スレッドは構成の ``Future`` が持ち、``_reads`` の枠はスレッドが生きている間は空けない。

    時間の割り振り（T は ``inventory_sync_timeout_seconds``、読み始めを 0 とする）:

    - 状態（基本の観測）は関係の直後に読む。取り分（``_STATE_DEADLINE_FRACTION``、0.2T）は
      ページの間の打ち切りに使い、読み終えた結果は構成の締め切り（0.8T）の内なら捨てない。
    - 構成は状態の後に、締め切り 0.8T で読む。構成に使える時間は ``0.8T − 関係 − 状態`` で、
      追加の読み取りでは減らない。
    - 追加の読み取り（``host_reads``。時刻・センサーなど）は構成の後に、1 つずつ、読み始めから
      0.2T まで、0.95T までの残りをまだ読んでいない読み取りの数で等分した時間まで、かつ 0.95T
      までに打ち切る。対象のホストは読み取りごとに ``connected_hosts(base, read.keys)``。vCenter
      単位の読み取り（``is_vcenter_read``。ライセンスと TLS の証明書）は、基本の観測の
      ``ServiceInstance`` がそのキーを持ち越していれば、接続中のホストが 0 台でも読み、関係の観測の
      moid と種類を渡す。保存の側は 1.0T（``expires``）まで待ち、間に合わなければ
      そのキーを持ち越して警告に残す。構成が無効なら状態の直後に読む。
    - ``tails``（``TailRead``）のうち、この回に読むもの（``wanted``）は、そのすべての後に読む。上限は、読み始めから 0.1T
      （``_TAIL_READ_FRACTION``）と、0.95T までの残りをまだ読んでいない ``tails`` の数で割った時間の短い方。
      残りが無ければ読まない。上限の時刻に接続を切り（``RequestDeadline``）、切断にも上限を付けるので、
      返らない応答や遅く届き続ける応答でスレッドを残さない。
    """
    if _reads_closed:
        raise InventoryReadsClosed
    for vcenter_id, pending in tuple(_reads.items()):
        if not pending.thread.is_alive():
            _reads.pop(vcenter_id, None)
    if vcenter.id in _reads:
        raise InventoryReadStillRunning
    if len(_reads) >= _WORKER_COUNT:
        raise InventoryWorkerUnavailable

    relation_future: Future[tuple[InventoryObservation, datetime]] = Future()
    states = _StateFutures(
        extras=[(read, Future()) for read in host_reads]
        if settings.inventory_state_enabled
        else []
    )
    state_future = states.base
    config_future = _ConfigFuture()
    # 非同期側のタイムアウトで、実行中の読み取り結果は取り消さない。
    relation_future.set_running_or_notify_cancel()
    state_future.set_running_or_notify_cancel()
    for _, extra in states.extras:
        extra.set_running_or_notify_cancel()
    for tail in tails:
        # 待つ側の時間切れで取り消されると、後から結果を入れるときに例外になり、次の読み取りが飛ぶ。
        tail.future.set_running_or_notify_cancel()
    config_future.set_running_or_notify_cancel()
    started = monotonic()
    timeout = settings.inventory_sync_timeout_seconds
    expires = started + timeout

    def read() -> None:
        deadline = (
            monotonic()
            + settings.inventory_sync_timeout_seconds * _CONFIG_DEADLINE_FRACTION
        )

        # この回に読む ``tails``。関係の観測で決まる。
        wanted_tails: list[_Tail] = []

        def publish(
            observation: InventoryObservation, observed_at: datetime, content: object
        ) -> None:
            relation_future.set_result((observation, observed_at))
            wanted_tails.extend(tail for tail in tails if tail.spec.wanted(observation))
            hosts: dict[str, list[str]] = {}
            tail_hosts: list[str] | None = None
            entities: dict[str, dict[str, str]] = {}
            if settings.inventory_state_enabled:
                # 構成より前に読む。構成の段 2 が締め切りを使い切っても、状態は先に読める。
                state_started = monotonic()
                share_deadline = min(
                    state_started
                    + settings.inventory_sync_timeout_seconds
                    * _STATE_DEADLINE_FRACTION,
                    deadline,
                )
                try:
                    base = read_entity_states(
                        content,
                        share_deadline=share_deadline,
                        deadline=deadline,
                    )
                except BaseException as exc:
                    _log_state_read(
                        vcenter.id, state_started, share_deadline, error=exc
                    )
                    state_future.set_exception(exc)
                else:
                    _log_state_read(
                        vcenter.id, state_started, share_deadline, states=base
                    )
                    # 公開した後の観測は保存の側のもの。追加の読み取りの対象は先に写しておく。
                    hosts = {
                        host_read.name: connected_hosts(base, host_read.keys)
                        for host_read, _ in states.extras
                        if not is_vcenter_read(host_read)
                    }
                    if wanted_tails and not _no_base_states(base, observation):
                        tail_hosts = connected_hosts(base, ())
                    vcenter_entity = base.entities.get(VCENTER_MOID)
                    entities = {
                        host_read.name: {
                            moid: obj.entity_type for moid, obj in observation.objects.items()
                        }
                        for host_read, _ in states.extras
                        if is_vcenter_read(host_read)
                        and vcenter_entity is not None
                        and vcenter_entity.entity_type == VCENTER_ENTITY_TYPE
                        and set(host_read.keys) <= vcenter_entity.carry_over
                    }
                    state_future.set_result(base)
            pending = []
            for host_read, extra in states.extras:
                if hosts.get(host_read.name) or host_read.name in entities:
                    pending.append((host_read, extra))
                else:
                    # 状態を読めなかった回と、接続中のホストが無い回は追加の読み取りをしない。構成の
                    # 前に埋めて、保存の側が構成を待たずに状態を保存できるようにする。
                    extra.set_result(None)
            if settings.inventory_config_enabled:
                read_config(observation, content)
            # 追加の読み取りは構成の後（構成の読み始めを遅らせない）。前の読み取り（センサー）が
            # 時間を使い切って後の読み取り（時刻）が飢えないよう、0.95T までの残りを、まだ読んでいない
            # 読み取りの数で等分した時間も上限にする（Issue #565）。
            end = started + timeout * _HOST_READ_END_FRACTION
            for index, (host_read, extra) in enumerate(pending):
                host_started = monotonic()
                limit = min(
                    host_started + timeout * _HOST_READ_FRACTION,
                    host_started + max(0.0, end - host_started) / (len(pending) - index),
                    end,
                )
                try:
                    if is_vcenter_read(host_read):
                        outcome = host_read.read(
                            content, entities[host_read.name], deadline=limit
                        )
                    else:
                        outcome = host_read.read(
                            content, hosts[host_read.name], deadline=limit
                        )
                except BaseException as exc:
                    extra.set_exception(exc)
                else:
                    _log_host_read(vcenter.id, host_read, host_started, limit, outcome)
                    _remember_host_read_failures(
                        vcenter.id, host_read.name, outcome, forget_key=host_read.forget_key
                    )
                    extra.set_result(outcome)
            if wanted_tails:
                read_tails(content, observation, tail_hosts)

        def read_tails(
            content: Any, observation: InventoryObservation, hosts: list[str] | None
        ) -> None:
            end = started + timeout * _HOST_READ_END_FRACTION
            for index, tail in enumerate(wanted_tails):
                tail_started = monotonic()
                limit = min(
                    tail_started + timeout * _TAIL_READ_FRACTION,
                    tail_started + (end - tail_started) / (len(wanted_tails) - index),
                )
                try:
                    if limit <= tail_started:
                        raise tail.spec.timeout_error
                    with RequestDeadline(content.propertyCollector._stub, limit - tail_started):
                        result = tail.spec.read(content, observation, hosts, limit)
                except TimeoutError as exc:
                    # fault の本文はホスト名や moid を含むので、もとの例外も型の名前だけを残す。
                    logger.info(
                        "inventory tail read timed out vcenter_id=%s read=%s error=%s",
                        vcenter.id,
                        tail.prefix,
                        type(exc.__cause__ or exc.__context__ or exc).__name__,
                    )
                    known = isinstance(exc, tail.spec.timeout_error)
                    tail.future.set_exception(exc if known else tail.spec.timeout_error())
                except Exception as exc:
                    tail.future.set_exception(exc)
                except BaseException as exc:
                    # そのまま渡すと、待つ側の except Exception を抜けて、残りの vCenter の同期まで止まる。
                    logger.warning(
                        "inventory tail read aborted read=%s error=%s", tail.prefix, type(exc).__name__
                    )
                    tail.future.set_exception(tail.spec.missing_error())
                else:
                    tail.future.set_result(result)
                logger.info(
                    "inventory tail read vcenter_id=%s read=%s elapsed_seconds=%.1f limit_seconds=%.1f",
                    vcenter.id,
                    tail.prefix,
                    monotonic() - tail_started,
                    max(0.0, limit - tail_started),
                )

        def read_config(observation: InventoryObservation, content: object) -> None:
            try:
                config = read_inventory_config(
                    content,
                    vcenter.id,
                    (baselines or {})
                    if baseline_uuid == observation.instance_uuid
                    else {},
                    deadline=deadline,
                )
                if monotonic() >= expires:
                    raise ConfigReadTimeout
            except BaseException as exc:
                config_future.set_exception(exc)
            else:
                config_future.set_result(config)

        # 切断が返らずにスレッドが残ると、次の回か、同じ回の別の vCenter の読み取りの枠が足りなくなる。
        # 上限を付けると接続を開き直すので、読むものが無い回には付けない。関係の読み取りが失敗した回は、読むかが
        # 決まっていないので付ける。
        disconnect_limit: dict[str, Any] = (
            {"disconnect_limit": lambda: min(_TAIL_DISCONNECT_SECONDS, timeout * _TAIL_DISCONNECT_FRACTION)
             if wanted_tails or not relation_future.done() else None}
            if tails
            else {}
        )
        try:
            observation = read_vcenter_inventory(
                vcenter,
                settings,
                after_relations=publish,
                **disconnect_limit,
            )
            if not relation_future.done():
                relation_future.set_result((observation, utcnow()))
        except BaseException as exc:
            if not relation_future.done():
                relation_future.set_exception(exc)
        finally:
            if not state_future.done():
                state_future.set_result(None)
            for unfinished in (*(extra for _, extra in states.extras), *(tail.future for tail in tails)):
                if not unfinished.done():
                    unfinished.set_result(None)
            if not config_future.done():
                config_future.set_result(None)
            config_future.finished.set_result(None)

    config_future.thread = Thread(
        target=read, name=f"inventory-{vcenter.id}", daemon=True
    )
    config_future.thread.start()
    _reads[vcenter.id] = config_future
    try:
        async with asyncio.timeout(max(0, expires - monotonic())):
            observation, observed_at = await asyncio.wrap_future(relation_future)
        return observation, observed_at, config_future, states, expires
    except TimeoutError as exc:
        raise InventoryReadTimeout from exc
    except vim.fault.HostConnectFault as exc:
        # pyVmomi は最初の RetrieveContent のソケット例外を接続障害で包む。
        if isinstance(exc.__context__, TimeoutError):
            raise InventoryReadTimeout from exc
        raise


async def _wait_for_config(
    future: Future[ConfigObservation | None],
    expires: float,
) -> ConfigObservation | None:
    if future.done():
        return future.result()
    timeout = asyncio.timeout(max(0, expires - monotonic()))
    try:
        async with timeout:
            return await asyncio.wrap_future(future)
    except TimeoutError as exc:
        if timeout.expired():
            raise ConfigReadTimeout from exc
        raise


async def _wait_for_state[T](
    future: Future[T],
    expires: float,
    timeout_error: type[TimeoutError] = EntityStateReadTimeout,
) -> T:
    """状態（か、最後に切り離して読むもの）の結果を、全体の期限（``expires``）までの残りの時間だけ待つ。"""
    if future.done():
        return future.result()
    timeout = asyncio.timeout(max(0, expires - monotonic()))
    try:
        async with timeout:
            return await asyncio.wrap_future(future)
    except TimeoutError as exc:
        if timeout.expired():
            raise timeout_error from exc
        raise


def _remember_host_read_failures(
    vcenter_id: UUID,
    name: str,
    outcome: HostReadOutcome,
    *,
    forget_key: str | None = None,
) -> None:
    """失敗したホストの時刻を覚え、読めたホストは忘れる（読み取りのスレッドで呼ぶ）。

    ``forget_key`` があれば、そのキーが patch にあるホストだけを忘れる（時刻の読み取りは NTP だけ
    読めた回があり、その回は ``host.time`` の ``verified_at`` が進まないので、忘れると次の回に健全な
    ホストの先頭に来てほかを待たせる）。
    """
    failures = dict(_host_read_failures.get((vcenter_id, name), {}))
    for moid, patch in outcome.patches.items():
        if forget_key is None or forget_key in patch.keys:
            failures.pop(moid, None)
    for moid in (*outcome.failed, *outcome.deferred):
        failures[moid] = outcome.finished_at
    _host_read_failures[vcenter_id, name] = failures


def _check_host_read(outcome: HostReadOutcome, entity_type: str = "HostSystem") -> None:
    """追加の読み取りの値が、``entity_type`` のキーの規則に合うかを確かめる（合わなければ ValueError）。

    保存の段（``_check``）で失敗すると基本の観測ごと失敗になるので、先にその読み取りだけを外す。
    vCenter 単位の読み取りは ``entity_type`` に ``ServiceInstance`` を渡す。
    """
    for moid, patch in outcome.patches.items():
        for key in patch.keys:
            rule = ENTITY_STATE_RULES.get(key)
            if rule is None or not rule.applies_to(entity_type):
                raise ValueError(f"{entity_type} の規則に無い状態のキーです: {key}（{moid}）")
        for key, element in patch.values:
            rule = ENTITY_STATE_RULES.get(key)
            if rule is None or not rule.applies_to(entity_type):
                raise ValueError(f"{entity_type} の規則に無い状態のキーです: {key}（{moid}）")
            if rule.elements and element == "":
                raise ValueError(f"要素を持つキーの要素が空です: {key}（{moid}）")
            if not rule.elements and element != "":
                raise ValueError(f"要素を持たないキーに要素があります: {key}（{moid}）")


async def _merge_host_reads(
    states: EntityStateObservation, futures: _StateFutures, expires: float
) -> None:
    """追加の読み取りの結果を、全体の期限までの残りの時間だけ待って基本の観測に合わせる。

    間に合わない・失敗した読み取りは、そのキーを持ち越したまま（基本の観測が持ち越しにしている）
    警告に残す。基本の観測は成功のまま保存する。
    """
    for host_read, future in futures.extras:
        try:
            if future.done():
                outcome = future.result()
            else:
                async with asyncio.timeout(max(0, expires - monotonic())):
                    outcome = await asyncio.wrap_future(future)
        except TimeoutError:
            states.warnings.append(
                f"{host_read.label}の読み取りが時間内に終わらなかったため、"
                "前回の値を引き継ぎました。"
            )
            continue
        except Exception as exc:
            states.warnings.append(
                f"{host_read.label}を読めませんでした（{type(exc).__name__.rsplit('.', 1)[-1]}）。"
                "前回の値を引き継ぎました。"
            )
            continue
        if outcome is None:
            continue
        try:
            if is_vcenter_read(host_read):
                _check_host_read(outcome, VCENTER_ENTITY_TYPE)
                apply_vcenter_read(states, outcome)
            else:
                _check_host_read(outcome)
                apply_host_read(states, outcome)
        except Exception as exc:
            logger.warning("host read merge failed read=%s", host_read.name, exc_info=True)
            states.warnings.append(
                f"{host_read.label}の結果を観測に合わせられませんでした"
                f"（{type(exc).__name__}）。前回の値を引き継ぎました。"
            )


def _no_base_states(states: EntityStateObservation, observation: InventoryObservation) -> bool:
    """関係では VM かホストが見えたのに、基本の状態には 1 つも無い（読めなかった回とみなす）。"""
    return not any(
        entity.entity_type in _STATE_ENTITY_TYPES for entity in states.entities.values()
    ) and any(obj.entity_type in _STATE_ENTITY_TYPES for obj in observation.objects.values())


async def _save_entity_states(
    settings: Settings,
    vcenter: VCenter,
    observation: InventoryObservation,
    started_at: datetime,
    futures: _StateFutures | None,
    expires: float,
) -> None:
    """状態を待って、関係とは別のトランザクションで保存する。失敗は状態の列だけに残す。

    基本の観測を待った後に、追加の読み取り（センサーなど）を全体の期限まで待って合わせる。
    ``futures`` が None なのはモックモードのときだけである。
    """
    try:
        if settings.mock_mode:
            states = mock_entity_states(
                started_at, observation=observation, vcenter_name=vcenter.name
            )
        else:
            assert futures is not None
            states = await _wait_for_state(futures.base, expires)
        if states is None:
            raise EntityStateReadMissing
        # vCenter 単位の対象（ServiceInstance）の名前は、登録した vCenter の名前にする。
        ensure_vcenter_entity(states, vcenter.name)
        if _no_base_states(states, observation):
            # 関係では VM かホストが見えたのに 0 件だった観測を成功にすると、今の値がすべて消える。
            # データストアだけの応答も同じ（VM とホストが応答に無かったものとして持ち越され、
            # すべてのホストの接続の状態が消える）。
            raise EntityStateReadMissing
        if futures is not None:
            try:
                await _merge_host_reads(states, futures, expires)
            except asyncio.CancelledError:
                # 停止の取り消し: 追加の読み取りは待たず（そのキーは持ち越しのまま）、受け取り済みの
                # 基本の観測だけを短い時間に限って保存してから、取り消しを伝える。
                states.warnings.append(
                    "停止のため、追加の読み取り（センサーなど）を待たずに保存しました。"
                    "前回の値を引き継ぎました。"
                )
                await _save_states_on_cancel(settings, vcenter, observation, states)
                raise
        # 一部だけ漏れた対象は、行を消さずに持ち越す（関係と状態は別の要求で読むため）。
        carry_over_unreported(states, observation.objects)
        async with session_scope(settings=settings) as session:
            await persist_entity_states(session, vcenter.id, states)
    except Exception as exc:
        await record_entity_state_failure(settings, vcenter.id, exc)


async def _save_states_on_cancel(
    settings: Settings,
    vcenter: VCenter,
    observation: InventoryObservation,
    states: EntityStateObservation,
) -> None:
    """取り消しの後に、基本の観測を ``_CANCEL_SAVE_SECONDS`` まで保存する。間に合わなければ捨てる。

    保存は ``asyncio.shield`` で守り、もう一度取り消されたり時間を過ぎたりしたら、保存も取り消して
    待つのをやめる（停止の合計の時間の決まりを壊さない）。
    """

    async def save() -> None:
        carry_over_unreported(states, observation.objects)
        async with session_scope(settings=settings) as session:
            await persist_entity_states(session, vcenter.id, states)

    saving = asyncio.ensure_future(save())
    try:
        await asyncio.wait_for(asyncio.shield(saving), _CANCEL_SAVE_SECONDS)
    except (asyncio.CancelledError, TimeoutError):
        # 間に合わなければ捨てる（停止の後に保存が走り続けないよう、保存も取り消す）。
        saving.cancel()
        logger.warning(
            "inventory state save on cancel did not finish vcenter_id=%s", vcenter.id
        )
    except Exception as exc:
        logger.warning(
            "inventory state save on cancel failed vcenter_id=%s: %s",
            vcenter.id,
            _safe_error(exc),
        )


async def _save_config(
    settings: Settings,
    vcenter: VCenter,
    observation: InventoryObservation,
    started_at: datetime,
    future: _ConfigFuture | None,
    expires: float,
    *,
    config_setup_error: Exception | None,
    baselines: dict[str, ConfigBaseline],
) -> None:
    """構成を待って、関係とは別のトランザクションで保存する。失敗は構成の列だけに残す。"""
    try:
        if config_setup_error is not None:
            raise config_setup_error
        if settings.mock_mode:
            config = mock_inventory_config(
                started_at,
                observation=observation,
                vcenter_name=vcenter.name,
                baselines=baselines,
            )
        else:
            assert future is not None
            config = await _wait_for_config(future, expires)
        if config is None:
            raise ConfigReadMissing
        async with session_scope(settings=settings) as session:
            await persist_inventory_config(session, vcenter.id, config)
    except Exception as exc:
        await _record_failure(settings, vcenter.id, started_at, exc, relations=False)


async def _save_tail(
    settings: Settings,
    vcenter: VCenter,
    observation: InventoryObservation,
    tail: _Tail,
    expires: float,
) -> None:
    """最後の読み取りを待って、別のトランザクションで保存する。失敗は自分の列だけに残す。"""
    try:
        if settings.mock_mode:
            result = tail.spec.mock(observation)
        else:
            result = await _wait_for_state(tail.future, expires, tail.spec.timeout_error)
        if result is None:
            raise tail.spec.missing_error
        async with session_scope(settings=settings) as session:
            failure = await tail.spec.persist(session, vcenter.id, observation, result)
        if failure is not None:
            raise failure
    except Exception as exc:
        await record_entity_state_failure(settings, vcenter.id, exc, prefix=tail.prefix)


async def _wait_for_disconnect(future: _ConfigFuture) -> None:
    """切断が終わるのを、その上限まで待つ。次の vCenter の読み取りの枠（``_WORKER_COUNT``）を空けるため。"""
    with suppress(TimeoutError):
        # 締め切りで切られた後の片付けの分だけ、長く待つ。
        async with asyncio.timeout(_TAIL_DISCONNECT_SECONDS + 1):
            await asyncio.wrap_future(future.finished)


async def sync_inventory(settings: Settings) -> None:
    """有効な vCenter を順に観測し、失敗したときも次の vCenter へ進む。"""
    if not settings.inventory_sync_enabled:
        return

    try:
        await _sync_enabled_vcenters(settings)
    except Exception:
        logger.exception("inventory sync job failed")


async def _read_order(
    settings: Settings, vcenter_id: UUID, name: str, key: str
) -> tuple[dict[str, datetime], frozenset[str]]:
    """追加の読み取りの読む順に使う、前回読めた時刻（``key`` の ``verified_at``）と前回失敗したホスト。"""
    try:
        async with session_scope(settings=settings) as session:
            last_read = await read_times(session, vcenter_id, key)
    except Exception as exc:
        # 読む順が決まらないだけなので、名前の順で読む。
        logger.warning(
            "inventory host read order unavailable vcenter_id=%s read=%s: %s",
            vcenter_id,
            name,
            _safe_error(exc),
        )
        last_read = {}
    # 前回失敗したホストは、失敗した時刻を読んだ時刻とみなして後に回す。
    # 最後に失敗してから HOST_READ_SUSPECT_TTL が過ぎたホストは忘れる（読み取りの名前ごと）。
    remembered = (vcenter_id, name)
    cutoff = datetime.now(timezone.utc) - HOST_READ_SUSPECT_TTL
    tried = {
        moid: failed_at
        for moid, failed_at in _host_read_failures.get(remembered, {}).items()
        if as_utc(failed_at) >= cutoff
    }
    if remembered in _host_read_failures:
        _host_read_failures[remembered] = tried
    for moid, failed_at in tried.items():
        read_at = last_read.get(moid)
        if read_at is None or as_utc(read_at) < as_utc(failed_at):
            last_read[moid] = failed_at
    return last_read, frozenset(tried)


async def _host_reads(settings: Settings, vcenter_id: UUID) -> list[StateRead]:
    """有効な追加の読み取り。前回読めた時刻（読む順に使う）を先に読んでおく。

    センサー → 証明書 → vCenter（ライセンスと TLS の証明書。Issue #565 の 2 つ目）→ 時刻の順に読む。
    時刻の ``QueryDateTime`` は途中で止められず、応答が無いとソケットの時間切れまで返らないので、
    最後に置いて、止まったときの巻き添えを時刻だけにする。``QueryAssignedLicenses`` も止められないが
    vCenter ごとに 1 回なので、ホストごとに呼ぶ時刻より前に置く。0.95T までの残りを読み取りの数で
    等分した時間も上限にするので、先の読み取りが使い切って後の読み取りが飢えることはない。
    """
    if not settings.inventory_state_enabled:
        return []
    reads: list[StateRead] = []
    if settings.inventory_state_sensors_enabled:
        last_read, suspect = await _read_order(
            settings, vcenter_id, "sensors", "host.sensors"
        )
        reads.append(HostSensorRead(last_read=last_read, suspect=suspect))
    if settings.inventory_state_expiry_enabled:
        last_read, suspect = await _read_order(
            settings, vcenter_id, "certificate", "host.certificate"
        )
        reads.append(HostCertificateRead(last_read=last_read, suspect=suspect))
        reads.append(VCenterRead())
    if settings.inventory_state_time_enabled:
        last_read, suspect = await _read_order(settings, vcenter_id, "time", "host.time")
        reads.append(
            HostTimeRead(
                threshold_seconds=settings.inventory_state_time_skew_seconds,
                last_read=last_read,
                suspect=suspect,
            )
        )
    return reads


async def _sync_enabled_vcenters(settings: Settings) -> None:
    async with session_scope(settings=settings) as session:
        targets = (
            await session.scalars(
                select(VCenter)
                .where(VCenter.is_enabled.is_(True))
                .order_by(VCenter.name)
            )
        ).all()

    for vcenter in targets:
        lock = _locks.setdefault(vcenter.id, asyncio.Lock())
        async with lock:
            started_at = utcnow()
            try:
                baseline_uuid = None
                baselines: dict[str, ConfigBaseline] = {}
                if settings.inventory_config_enabled:
                    async with session_scope(settings=settings) as session:
                        baseline_uuid, baselines = await config_baselines(
                            session, vcenter.id
                        )
            except Exception as exc:
                # 構成の準備だけが失敗しても、関係の読み取りと保存は続ける。
                config_setup_error = exc
                read_settings = settings.model_copy(
                    update={"inventory_config_enabled": False}
                )
            else:
                config_setup_error = None
                read_settings = settings

            future = None
            state_futures = None
            tails = await _tail_reads(settings, vcenter.id)
            expires = 0.0
            try:
                if settings.mock_mode:
                    observation = mock_inventory(started_at, vcenter_name=vcenter.name)
                    observed_at = utcnow()
                else:
                    (
                        observation,
                        observed_at,
                        future,
                        state_futures,
                        expires,
                    ) = await _read_with_timeout(
                        vcenter,
                        read_settings,
                        baseline_uuid,
                        baselines,
                        await _host_reads(settings, vcenter.id),
                        tails,
                    )
                async with session_scope(settings=settings) as session:
                    await persist_inventory(
                        session,
                        vcenter.id,
                        observation,
                        observed_at=observed_at,
                        started_at=started_at,
                    )
            except Exception as exc:
                await _record_failure(settings, vcenter.id, started_at, exc)
                for tail in tails:
                    if tail.spec.record_relation_failure:
                        await record_entity_state_failure(settings, vcenter.id, exc, prefix=tail.prefix)
                continue
            tails = [tail for tail in tails if tail.spec.wanted(observation)]

            try:
                # 関係を保存した後に、状態、構成の順に待つ。状態の失敗は構成を止めない。
                if settings.inventory_state_enabled:
                    await _save_entity_states(
                        settings,
                        vcenter,
                        observation,
                        started_at,
                        state_futures,
                        expires,
                    )
                if settings.inventory_config_enabled:
                    await _save_config(
                        settings,
                        vcenter,
                        observation,
                        started_at,
                        future,
                        expires,
                        config_setup_error=config_setup_error,
                        baselines=baselines
                        if baseline_uuid == observation.instance_uuid
                        else {},
                    )
                # 最後の読み取りは、ほかの保存がすべて終わってから待つ。
                for tail in tails:
                    await _save_tail(settings, vcenter, observation, tail, expires)
            finally:
                if future is not None and not future.thread.is_alive():
                    _reads.pop(vcenter.id, None)
        # ロックの外で待つ。持ったままだと、ストレージのジョブの保存がその分だけ遅れる。同期のジョブは
        # 重ねて動かない（max_instances=1）ので、待つ間に同じ vCenter の次の読み取りは始まらない。
        if tails and future is not None:
            await _wait_for_disconnect(future)


async def purge_old_inventory(session: AsyncSession, *, settings: Settings) -> None:
    """保持期間を過ぎた関係、管理対象、観測時刻、構成の差分、状態の変化、閉じたデータストアの対応を削除する。

    状態の今の値は時刻では消さない（対象・要素が見えなくなったときと vCenter の削除で消える）。
    """
    now = utcnow()
    cutoff = now - timedelta(days=settings.event_retention_days)
    await session.execute(
        delete(InventoryRelation).where(InventoryRelation.valid_to < cutoff)
    )
    await session.execute(
        delete(InventoryObject).where(InventoryObject.removed_at < cutoff)
    )
    await session.execute(
        delete(InventorySyncRun).where(InventorySyncRun.observed_at < cutoff)
    )
    config_cutoff = now - timedelta(days=settings.inventory_config_retention_days)
    await session.execute(
        delete(InventoryConfigDiff).where(
            InventoryConfigDiff.observed_at < config_cutoff
        )
    )
    # 閉じたデータストアと LUN の対応（Issue #562 の PR C）。開いた行は時刻では消さない。
    mapping_cutoff = now - timedelta(days=settings.storage_mapping_retention_days)
    await session.execute(
        delete(InventoryDatastoreDevice).where(InventoryDatastoreDevice.valid_to < mapping_cutoff)
    )
    state_cutoff = now - timedelta(days=settings.inventory_state_retention_days)
    await session.execute(
        delete(InventoryEntityStateChange).where(
            InventoryEntityStateChange.observed_at < state_cutoff
        )
    )
