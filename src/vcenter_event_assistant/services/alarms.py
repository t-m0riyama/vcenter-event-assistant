"""Collect the latest visible alarm snapshot independently of inventory sync."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.alarms import (
    AlarmObservation,
    AlarmSnapshotError,
    read_alarms_with_deadline,
)
from vcenter_event_assistant.db.models import VCenter, VCenterAlarmSnapshot
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)
ALARM_INTERVAL_SECONDS = 120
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
) -> None:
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
    if observation is None:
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
    await session.execute(statement)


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
        try:
            observation = None
            failed_instance = None
            try:
                observation = await read_alarms_with_deadline(
                    vcenter, self._settings, timeout=_TIMEOUT_SECONDS
                )
            except TimeoutError:
                logger.warning("vCenter alarm collection timed out for %s", vcenter_id)
            except AlarmSnapshotError as exc:
                failed_instance = exc.instance_uuid
                logger.warning(
                    "vCenter alarm collection failed for %s (%s)", vcenter_id, exc
                )
            except Exception as exc:
                logger.warning(
                    "vCenter alarm worker failed for %s (%s)",
                    vcenter_id,
                    type(exc).__name__,
                )
            async with session_scope(self._settings) as session:
                await store_alarm_result(
                    session,
                    vcenter_id,
                    attempt_id,
                    generation,
                    observation,
                    utcnow(),
                    failed_instance=failed_instance,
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
