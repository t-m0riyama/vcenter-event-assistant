"""Collect the latest visible alarm snapshot independently of inventory sync."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.alarms import (
    AlarmObservation,
    AlarmSnapshotError,
    CollectionResult,
    TaskObservation,
    read_alarms_with_deadline,
)
from vcenter_event_assistant.db.models import (
    VCenter,
    VCenterAlarmInterval,
    VCenterAlarmSnapshot,
    VCenterTaskSnapshot,
)
from vcenter_event_assistant.db.session import session_scope
# 間隔は区間の読み方（観測の状態の判定）と共有する。ここからも今までどおり import できるようにする。
from vcenter_event_assistant.services.alarm_intervals import ALARM_INTERVAL_SECONDS as ALARM_INTERVAL_SECONDS
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)
_TIMEOUT_SECONDS = 30
_LEASE_DURATION = timedelta(seconds=60)
_CAPACITY = 2
_CAPACITY_LOCK_KEY = int.from_bytes(b"veaalarm", "big")
CONNECTION_FIELDS = frozenset(
    {"host", "port", "protocol", "username", "password", "verify_ssl", "is_enabled"}
)


async def invalidate_snapshot(session: AsyncSession, vcenter_id: uuid.UUID) -> None:
    snapshot = VCenterAlarmSnapshot
    await session.execute(
        update(snapshot)
        .where(snapshot.vcenter_id == vcenter_id)
        .values(
            generation=snapshot.generation + 1,
            last_attempt_at=None,
            last_success_at=None,
            last_failure_at=None,
            instance_uuid=None,
            snapshot_id=None,
            items=[],
        )
    )
    # 現在値の行を先に更新してから、タスクの一覧と区間を書く（store_alarm_result と同じロック順）。
    tasks = VCenterTaskSnapshot
    await session.execute(
        update(tasks)
        .where(tasks.vcenter_id == vcenter_id)
        .values(
            last_success_at=None,
            last_failure_at=None,
            instance_uuid=None,
            snapshot_id=None,
            items=[],
            truncated=False,
            dropped_count=0,
        )
        .execution_options(synchronize_session=False)
    )
    interval = VCenterAlarmInterval
    await session.execute(
        update(interval)
        .where(interval.vcenter_id == vcenter_id, interval.ended_at.is_(None))
        .values(ended_at=interval.last_seen_at, end_reason="unknown")
        .execution_options(synchronize_session=False)
    )


async def claim_alarm_read(
    session: AsyncSession, vcenter_id: uuid.UUID, attempt_id: uuid.UUID, now: datetime
) -> tuple[VCenter, int] | None:
    # Serialize initialization and configuration changes on both supported databases.
    locked = await session.scalar(
        update(VCenter)
        .where(VCenter.id == vcenter_id, VCenter.is_enabled.is_(True))
        .values(is_enabled=VCenter.is_enabled)
        .returning(VCenter.id)
    )
    if locked is None:
        return None
    model = VCenterAlarmSnapshot
    if session.get_bind().dialect.name == "postgresql":
        # Serialize capacity checks across schedulers, including for different vCenters.
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": _CAPACITY_LOCK_KEY}
        )
    active = await session.scalar(
        select(func.count()).select_from(model).where(model.lease_until > now)
    )
    if active is not None and active >= _CAPACITY:
        return None
    vcenter = await session.get(VCenter, locked, populate_existing=True)
    assert vcenter is not None
    existing = await session.scalar(
        select(model.vcenter_id).where(model.vcenter_id == locked)
    )
    if existing is None:
        session.add(VCenterAlarmSnapshot(vcenter_id=locked))
        await session.flush()
    # タスクの行は現在値の行とは別に確かめる。アラームを収集済みの環境では現在値の行が既にあり、
    # 上の分岐を通らないため。vCenter の行のロックを持っているので、競合しない。
    task_row = await session.scalar(
        select(VCenterTaskSnapshot.vcenter_id).where(
            VCenterTaskSnapshot.vcenter_id == locked
        )
    )
    if task_row is None:
        session.add(VCenterTaskSnapshot(vcenter_id=locked, items=[]))
        await session.flush()
    generation = await session.scalar(
        update(model)
        .where(
            model.vcenter_id == locked,
            or_(model.lease_until.is_(None), model.lease_until <= now),
        )
        .values(
            attempt_id=attempt_id,
            lease_until=now + _LEASE_DURATION,
            last_attempt_at=now,
        )
        .returning(model.generation)
        .execution_options(synchronize_session=False)
    )
    return (vcenter, generation) if generation is not None else None


async def store_alarm_result(
    session: AsyncSession,
    vcenter_id: uuid.UUID,
    attempt_id: uuid.UUID,
    generation: int,
    observation: AlarmObservation | None,
    now: datetime,
    *,
    failed_instance: str | None = None,
    read_alarms: bool = True,
    read_tasks: bool = False,
    tasks: TaskObservation | None = None,
    tasks_failed_instance: str | None = None,
) -> None:
    """取得の結果を書く。アラームとタスクは別々に成否を持つ。

    ``read_alarms`` が False の取得（アラームの収集が無効）では、現在値の一覧と区間に触れない。
    0 件の成功と扱うと、すべての区間が閉じてしまうため。リースの確認だけは行う。
    """
    model = VCenterAlarmSnapshot
    statement = (
        update(model)
        .execution_options(synchronize_session=False)
        .where(
            model.vcenter_id == vcenter_id,
            model.attempt_id == attempt_id,
            model.generation == generation,
            model.lease_until > now,
        )
    )
    if not read_alarms:
        # 列は変えず、リースが有効かだけを確かめる（行のロックも取る）。
        statement = statement.values(lease_until=model.lease_until)
    elif observation is None:
        if failed_instance is not None:
            await session.execute(
                statement.where(model.instance_uuid != failed_instance).values(
                    items=[],
                    instance_uuid=failed_instance,
                    snapshot_id=None,
                    last_success_at=None,
                )
            )
        statement = statement.values(last_failure_at=now)
    else:
        items = sorted(observation.items, key=lambda item: item["alarm_key"])
        fingerprint = hashlib.sha256(
            json.dumps([observation.instance_uuid, items], sort_keys=True).encode()
        ).digest()
        statement = statement.values(
            items=items,
            instance_uuid=observation.instance_uuid,
            snapshot_id=uuid.UUID(bytes=fingerprint[:16]),
            last_success_at=now,
            last_failure_at=None,
        )
    written = await session.scalar(statement.returning(model.vcenter_id))
    if written is None:
        # リースを失った書き込みは、タスクにも区間にも触れない。
        return
    if read_tasks:
        await _store_tasks(session, vcenter_id, tasks, now, tasks_failed_instance)
    # 失敗した取得と、読まなかった取得は、区間に触れない。
    if read_alarms and observation is not None:
        await _sync_intervals(session, vcenter_id, observation, now)


def task_fingerprint(observation: TaskObservation) -> uuid.UUID:
    """一覧の指紋。progress は取得のたびに変わるので含めない。"""
    items = sorted(
        (
            {key: value for key, value in item.items() if key != "progress"}
            for item in observation.items
        ),
        key=lambda item: item["task_key"],
    )
    digest = hashlib.sha256(
        json.dumps(
            [
                observation.instance_uuid,
                items,
                observation.truncated,
                observation.dropped_count,
            ],
            sort_keys=True,
        ).encode()
    ).digest()
    return uuid.UUID(bytes=digest[:16])


async def _store_tasks(
    session: AsyncSession,
    vcenter_id: uuid.UUID,
    observation: TaskObservation | None,
    now: datetime,
    failed_instance: str | None,
) -> None:
    model = VCenterTaskSnapshot
    statement = (
        update(model)
        .execution_options(synchronize_session=False)
        .where(model.vcenter_id == vcenter_id)
    )
    if observation is None:
        if failed_instance is not None:
            await session.execute(
                statement.where(
                    or_(
                        model.instance_uuid.is_(None),
                        model.instance_uuid != failed_instance,
                    )
                ).values(
                    items=[],
                    instance_uuid=failed_instance,
                    snapshot_id=None,
                    last_success_at=None,
                    truncated=False,
                    dropped_count=0,
                )
            )
        await session.execute(statement.values(last_failure_at=now))
        return
    items = sorted(observation.items, key=lambda item: item["task_key"])
    await session.execute(
        statement.values(
            items=items,
            instance_uuid=observation.instance_uuid,
            snapshot_id=task_fingerprint(observation),
            truncated=observation.truncated,
            dropped_count=observation.dropped_count,
            last_success_at=now,
            last_failure_at=None,
        )
    )


def _severity_max(left: str, right: str) -> str:
    return "red" if "red" in (left, right) else right


async def _sync_intervals(
    session: AsyncSession,
    vcenter_id: uuid.UUID,
    observation: AlarmObservation,
    now: datetime,
) -> None:
    """成功した取得の一覧と、開いている区間を alarm_key で突き合わせる。"""
    now = as_utc(now)
    interval = VCenterAlarmInterval
    items = {item["alarm_key"]: item for item in observation.items}
    open_rows = (
        await session.scalars(
            select(interval)
            .where(interval.vcenter_id == vcenter_id, interval.ended_at.is_(None))
            .execution_options(populate_existing=True)
        )
    ).all()
    matched: set[str] = set()
    for row in open_rows:
        item = items.get(row.alarm_key)
        if item is not None and row.instance_uuid == observation.instance_uuid:
            matched.add(row.alarm_key)
            _apply_item(row, item, now)
        elif row.instance_uuid == observation.instance_uuid:
            row.ended_at, row.end_reason = now, "cleared"
        else:
            # vCenter の入れ替え。最後に見えた時刻より後の状態は分からない。
            row.ended_at, row.end_reason = row.last_seen_at, "unknown"
    # 閉じる処理を先に確定し、同じ alarm_key の新しい区間が部分一意索引に当たらないようにする。
    await session.flush()
    for key in sorted(items.keys() - matched):
        item = items[key]
        triggered = as_utc(datetime.fromisoformat(item["triggered_at"]))
        if await _reopen(
            session, vcenter_id, observation.instance_uuid, item, triggered, now
        ):
            continue
        session.add(
            VCenterAlarmInterval(
                vcenter_id=vcenter_id,
                instance_uuid=observation.instance_uuid,
                alarm_key=key,
                alarm_moid=item["alarm_moid"],
                alarm_name=item.get("alarm_name") or "",
                entity_moid=item["entity_moid"],
                entity_type=item["entity_type"],
                entity_name=item.get("entity_name") or "",
                triggered_at=triggered,
                last_triggered_at=triggered,
                first_seen_at=now,
                last_seen_at=now,
                gap_count=0,
                max_severity=item["severity"],
                last_severity=item["severity"],
                acknowledged=item.get("acknowledged"),
            )
        )
    await session.flush()


def _apply_item(row: VCenterAlarmInterval, item: dict[str, Any], now: datetime) -> None:
    row.last_seen_at = now
    row.last_triggered_at = as_utc(datetime.fromisoformat(item["triggered_at"]))
    row.alarm_moid = item["alarm_moid"]
    row.alarm_name = item.get("alarm_name") or row.alarm_name
    row.entity_moid = item["entity_moid"]
    row.entity_type = item["entity_type"]
    row.entity_name = item.get("entity_name") or row.entity_name
    row.last_severity = item["severity"]
    row.max_severity = _severity_max(row.max_severity, item["severity"])
    row.acknowledged = item.get("acknowledged")


async def _reopen(
    session: AsyncSession,
    vcenter_id: uuid.UUID,
    instance_uuid: str,
    item: dict[str, Any],
    triggered: datetime,
    now: datetime,
) -> bool:
    """同じ state.time の閉じた区間があれば開き直す。開き直せなければ False。"""
    interval = VCenterAlarmInterval
    latest = (
        await session.execute(
            select(interval.id, interval.last_triggered_at, interval.max_severity)
            .where(
                interval.vcenter_id == vcenter_id,
                interval.instance_uuid == instance_uuid,
                interval.alarm_key == item["alarm_key"],
                interval.ended_at.is_not(None),
            )
            .order_by(interval.ended_at.desc(), interval.last_seen_at.desc())
            .limit(1)
        )
    ).first()
    if latest is None or as_utc(latest.last_triggered_at) != triggered:
        return False
    reopened = await session.scalar(
        update(interval)
        .where(interval.id == latest.id, interval.ended_at.is_not(None))
        .values(
            ended_at=None,
            end_reason=None,
            last_seen_at=now,
            gap_count=interval.gap_count + 1,
            last_triggered_at=triggered,
            alarm_moid=item["alarm_moid"],
            alarm_name=func.coalesce(
                func.nullif(item.get("alarm_name") or "", ""), interval.alarm_name
            ),
            entity_moid=item["entity_moid"],
            entity_type=item["entity_type"],
            entity_name=func.coalesce(
                func.nullif(item.get("entity_name") or "", ""), interval.entity_name
            ),
            last_severity=item["severity"],
            max_severity=_severity_max(latest.max_severity, item["severity"]),
            acknowledged=item.get("acknowledged"),
        )
        .returning(interval.id)
        .execution_options(synchronize_session=False)
    )
    return reopened is not None


class AlarmPoller:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._slots = asyncio.Semaphore(_CAPACITY)
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._closing = False

    async def poll(self) -> None:
        async with session_scope(self._settings) as session:
            vcenter_ids = (
                await session.scalars(
                    select(VCenter.id)
                    .outerjoin(VCenterAlarmSnapshot)
                    .where(VCenter.is_enabled.is_(True))
                    .order_by(
                        VCenterAlarmSnapshot.last_attempt_at.asc().nulls_first(),
                        VCenter.id,
                    )
                )
            ).all()
        if self._closing:
            return
        for vcenter_id in vcenter_ids:
            if vcenter_id not in self._tasks:
                self._tasks[vcenter_id] = asyncio.create_task(self._collect(vcenter_id))

    async def shutdown(self) -> None:
        self._closing = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _collect(self, vcenter_id: uuid.UUID) -> None:
        try:
            async with self._slots:
                await self._read(vcenter_id)
        except Exception:
            logger.exception(
                "Failed to persist vCenter alarm collection state for %s", vcenter_id
            )
        finally:
            self._tasks.pop(vcenter_id, None)

    async def _read(self, vcenter_id: uuid.UUID) -> None:
        attempt_id = uuid.uuid4()
        async with session_scope(self._settings) as session:
            claim = await claim_alarm_read(session, vcenter_id, attempt_id, utcnow())
        if claim is None:
            return
        vcenter, generation = claim
        model = VCenterAlarmSnapshot
        read_alarms = self._settings.alarms_enabled
        read_tasks = self._settings.running_tasks_enabled
        try:
            result = CollectionResult()
            failed_instance = None
            tasks_failed_instance = None
            failure = None
            try:
                result = await read_alarms_with_deadline(
                    vcenter,
                    self._settings,
                    timeout=_TIMEOUT_SECONDS,
                    read_alarms=read_alarms,
                    read_tasks=read_tasks,
                )
            except TimeoutError:
                failure = "timed out"
            except AlarmSnapshotError as exc:
                failure = f"failed ({exc})"
            except Exception as exc:
                failure = f"worker failed ({type(exc).__name__})"
            if failure is not None:
                logger.warning(
                    "vCenter collection %s for %s", failure, vcenter_id
                )
            if result.alarms_error is not None:
                failed_instance = result.alarms_error.instance_uuid
                logger.warning(
                    "vCenter alarm collection failed for %s (%s)",
                    vcenter_id,
                    result.alarms_error,
                )
            if result.tasks_error is not None:
                tasks_failed_instance = result.tasks_error.instance_uuid
                logger.warning(
                    "vCenter running task collection failed for %s (%s)",
                    vcenter_id,
                    result.tasks_error,
                )
            async with session_scope(self._settings) as session:
                await store_alarm_result(
                    session,
                    vcenter_id,
                    attempt_id,
                    generation,
                    result.alarms,
                    utcnow(),
                    failed_instance=failed_instance,
                    read_alarms=read_alarms,
                    read_tasks=read_tasks,
                    tasks=result.tasks,
                    tasks_failed_instance=tasks_failed_instance,
                )
        finally:
            async with session_scope(self._settings) as session:
                await session.execute(
                    update(model)
                    .where(
                        model.vcenter_id == vcenter_id, model.attempt_id == attempt_id
                    )
                    .values(attempt_id=None, lease_until=None)
                )
