"""ストレージの状態のジョブ（Issue #562 の E1・C）が共有する部品。

- 読み取りはジョブ専用のデーモンスレッドで、vCenter ごとのロックを持たずに行う（``read_in_thread``）。
  前の回のスレッドが生きている間は次の回を始めず、停止の後は新しい読み取りを始めない。ジョブごとに
  自分のスレッドの表を持つので、マウントと対応のジョブは互いの読み取りを待たない。
- 接続から切断までは呼び出したスレッドで行う（``read_with_connection``）。ジョブごとに別の接続を使う。
- 保存のトランザクションのときだけ ``services.inventory._locks`` を取る（``save_under_lock``）。
- 失敗は ``inventory_storage_sync_states`` の ``{prefix}_last_failure_at``・``{prefix}_last_error`` だけに
  残し、文言は例外の型の名前と定型句だけにする（``record_failure``）。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from threading import Thread
from time import monotonic
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.connection import connect_vcenter, disconnect
from vcenter_event_assistant.db.models import InventoryStorageSyncState, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services.inventory import (
    InventoryReadsClosed,
    InventoryReadStillRunning,
    InventoryReadTimeout,
)
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

T = TypeVar("T")


def read_with_connection(
    vcenter: VCenter,
    settings: Settings,
    *,
    timeout: float,
    label: str,
    read: Callable[[Any], T],
) -> T:
    """接続し、``read(content)`` を呼び、切断する。呼び出したスレッドで行う。"""
    si = connect_vcenter(
        host=vcenter.host,
        protocol=vcenter.protocol,
        port=vcenter.port,
        username=vcenter.username,
        password=vcenter.password,
        verify_ssl=vcenter.verify_ssl,
        proxy_url=settings.vcenter_http_proxy,
        ca_bundle_path=settings.vcenter_ca_bundle,
        http_connection_timeout=timeout,
    )
    try:
        return read(si.RetrieveContent())
    finally:
        try:
            disconnect(si)
        except Exception as exc:
            logger.warning(
                "%s disconnect failed vcenter_id=%s: %s", label, vcenter.id, inventory._failure_text(exc)
            )


async def read_in_thread(
    reads: dict[UUID, Thread],
    *,
    closed: bool,
    vcenter_id: UUID,
    timeout: float,
    name: str,
    read: Callable[[float], T],
) -> T:
    """``read(deadline)`` を専用のデーモンスレッドで呼び、``timeout`` 秒まで待つ。

    ``reads`` はジョブごとのスレッドの表。前の回のスレッドが生きていれば ``InventoryReadStillRunning``、
    停止の後（``closed``）は ``InventoryReadsClosed``、時間切れは ``InventoryReadTimeout``。
    取り消し（停止）のときは待たずに抜け、スレッドの結果は捨てる。
    """
    if closed:
        raise InventoryReadsClosed
    running = reads.get(vcenter_id)
    if running is not None:
        if running.is_alive():
            raise InventoryReadStillRunning
        reads.pop(vcenter_id, None)

    future: Future[T] = Future()
    future.set_running_or_notify_cancel()
    deadline = monotonic() + timeout

    def run() -> None:
        try:
            future.set_result(read(deadline))
        except BaseException as exc:
            future.set_exception(exc)

    thread = Thread(target=run, name=name, daemon=True)
    reads[vcenter_id] = thread
    thread.start()
    try:
        async with asyncio.timeout(timeout):
            return await asyncio.wrap_future(future)
    except TimeoutError:
        if future.done():
            raise
        raise InventoryReadTimeout from None


async def save_under_lock(
    settings: Settings, vcenter_id: UUID, persist: Callable[[AsyncSession], Awaitable[T]]
) -> T:
    """vCenter ごとのロックの内側で、ほかの保存とは別の ``session_scope`` で保存し、その結果を返す。"""
    lock = inventory._locks.setdefault(vcenter_id, asyncio.Lock())
    async with lock:
        async with session_scope(settings=settings) as session:
            return await persist(session)


async def record_failure(
    settings: Settings, vcenter_id: UUID, exc: Exception, *, prefix: str, label: str
) -> str:
    """失敗を ``{prefix}_last_failure_at``・``{prefix}_last_error`` だけに残す。文言は型の名前と定型句だけ。"""
    error = inventory._failure_text(exc)
    try:
        async with session_scope(settings=settings) as session:
            if await session.get(VCenter, vcenter_id) is None:
                logger.warning("%s target deleted vcenter_id=%s: %s", label, vcenter_id, error)
                return error
            state = await session.get(InventoryStorageSyncState, vcenter_id)
            if state is None:
                state = InventoryStorageSyncState(vcenter_id=vcenter_id)
                session.add(state)
            setattr(state, f"{prefix}_last_failure_at", utcnow())
            setattr(state, f"{prefix}_last_error", error)
    except Exception as record_error:
        logger.warning(
            "%s failure record failed vcenter_id=%s: %s (sync failure: %s)",
            label,
            vcenter_id,
            inventory._failure_text(record_error),
            error,
        )
        return error
    logger.warning("%s sync failed vcenter_id=%s: %s", label, vcenter_id, error)
    return error


async def enabled_vcenters(settings: Settings) -> list[VCenter]:
    """接続を有効にしている vCenter を名前の順に返す。"""
    async with session_scope(settings=settings) as session:
        return list(
            (
                await session.scalars(
                    select(VCenter).where(VCenter.is_enabled.is_(True)).order_by(VCenter.name)
                )
            ).all()
        )
