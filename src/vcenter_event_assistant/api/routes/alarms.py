"""Viewer access to the most recent vCenter alarm observations."""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.api.schemas.incident_timeline_view import normalize_time_span
from vcenter_event_assistant.db.models import (
    VCenter,
    VCenterAlarmInterval,
    VCenterAlarmSnapshot,
)
from vcenter_event_assistant.services.alarms import ALARM_INTERVAL_SECONDS
from vcenter_event_assistant.settings import Settings

router = APIRouter(prefix="/alarms", tags=["alarms"], dependencies=[RequireViewer])
ObservationStatus = Literal["disabled", "pending", "failed", "stale", "ready"]
_PAGE_SIZE = 50


class AlarmItem(BaseModel):
    vcenter_id: uuid.UUID
    alarm_key: str
    alarm_name: str | None
    alarm_moid: str
    entity_name: str | None
    entity_moid: str
    entity_type: str
    severity: Literal["red", "yellow"]
    triggered_at: datetime
    acknowledged: bool | None


class VCenterStatus(BaseModel):
    vcenter_id: uuid.UUID
    vcenter_name: str
    status: ObservationStatus
    last_success_at: datetime | None
    red_count: int | None
    yellow_count: int | None


class AlarmSummary(BaseModel):
    status: Literal["disabled", "unavailable", "partial", "ready"]
    red_count: int
    yellow_count: int
    vcenters: list[VCenterStatus]


class AlarmPage(BaseModel):
    vcenters: list[VCenterStatus]
    items: list[AlarmItem]
    next_cursor: str | None


def _status(
    enabled: bool, failed: bool, last_success: datetime | None, now: datetime
) -> ObservationStatus:
    if not enabled:
        return "disabled"
    if failed:
        return "failed"
    if last_success is None:
        return "pending"
    if now - last_success > timedelta(seconds=2 * ALARM_INTERVAL_SECONDS):
        return "stale"
    return "ready"


async def _observations(
    session: AsyncSession,
    settings: Settings,
    vcenter_id: uuid.UUID | None = None,
    entity_moid: str | None = None,
) -> tuple[list[VCenterStatus], list[AlarmItem], list[tuple[str, str, str]]]:
    model = VCenterAlarmSnapshot
    statement = (
        select(VCenter.id, VCenter.name, VCenter.is_enabled, model)
        .outerjoin(model)
        .order_by(VCenter.name, VCenter.id)
    )
    if vcenter_id is not None:
        statement = statement.where(VCenter.id == vcenter_id)
    rows = (await session.execute(statement)).all()
    now = utcnow()
    summaries = []
    items: list[AlarmItem] = []
    version = []
    for vc_id, name, enabled, snapshot in rows:
        last_success = (
            as_utc(snapshot.last_success_at)
            if snapshot and snapshot.last_success_at
            else None
        )
        status = _status(
            settings.scheduler_enabled and settings.alarms_enabled and enabled,
            bool(snapshot and snapshot.last_failure_at),
            last_success,
            now,
        )
        has_result = (
            snapshot is not None and last_success is not None and status != "disabled"
        )
        current = (
            [
                item
                for item in snapshot.items
                if entity_moid is None or item["entity_moid"] == entity_moid
            ]
            if has_result
            else []
        )
        red = sum(item["severity"] == "red" for item in current)
        summaries.append(
            VCenterStatus(
                vcenter_id=vc_id,
                vcenter_name=name,
                status=status,
                last_success_at=last_success,
                red_count=red if has_result else None,
                yellow_count=len(current) - red if has_result else None,
            )
        )
        items.extend(AlarmItem(vcenter_id=vc_id, **item) for item in current)
        version.append(
            (str(vc_id), status, str(snapshot.snapshot_id) if has_result else "")
        )
    return summaries, items, version


@router.get("/summary")
async def alarm_summary(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AlarmSummary:
    vcenters, _, _ = await _observations(session, settings)
    ready = [row for row in vcenters if row.status == "ready"]
    enabled = [row for row in vcenters if row.status != "disabled"]
    if not settings.scheduler_enabled or not settings.alarms_enabled:
        status = "disabled"
    elif not ready:
        status = "unavailable"
    elif len(ready) < len(enabled):
        status = "partial"
    else:
        status = "ready"
    return AlarmSummary(
        status=status,
        red_count=sum(row.red_count or 0 for row in ready),
        yellow_count=sum(row.yellow_count or 0 for row in ready),
        vcenters=vcenters,
    )


@router.get("/active")
async def active_alarms(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    vcenter_id: uuid.UUID | None = None,
    entity_moid: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
) -> AlarmPage:
    if entity_moid is not None and vcenter_id is None:
        raise HTTPException(422, "vcenter_id is required with entity_moid")
    vcenters, items, version = await _observations(
        session, settings, vcenter_id, entity_moid
    )
    if vcenter_id is not None and not vcenters:
        raise HTTPException(404, "vCenter not found")
    signature = hashlib.sha256(
        json.dumps([str(vcenter_id), entity_moid, version]).encode()
    ).hexdigest()
    items.sort(
        key=lambda item: (
            item.severity != "red",
            -item.triggered_at.timestamp(),
            str(item.vcenter_id),
            item.alarm_key,
        )
    )
    start = 0
    if cursor is not None:
        try:
            position = json.loads(
                base64.b64decode(cursor, altchars=b"-_", validate=True)
            )
            if (
                not isinstance(position, list)
                or len(position) != 3
                or not all(isinstance(value, str) for value in position)
            ):
                raise ValueError
            expected, vcenter, key = position
        except ValueError as exc:
            raise HTTPException(422, "Invalid alarm cursor") from exc
        if signature != expected:
            raise HTTPException(409, "Alarm observations changed")
        for index, item in enumerate(items):
            if str(item.vcenter_id) == vcenter and item.alarm_key == key:
                start = index + 1
                break
        else:
            raise HTTPException(422, "Invalid alarm cursor")
    page = items[start : start + _PAGE_SIZE]
    next_cursor = None
    if start + len(page) < len(items):
        last = page[-1]
        next_cursor = base64.urlsafe_b64encode(
            json.dumps([signature, str(last.vcenter_id), last.alarm_key]).encode()
        ).decode()
    return AlarmPage(vcenters=vcenters, items=page, next_cursor=next_cursor)


IntervalState = Literal["open", "open_unknown", "cleared", "unknown"]


class AlarmIntervalItem(BaseModel):
    id: uuid.UUID
    vcenter_id: uuid.UUID
    vcenter_name: str
    alarm_key: str
    alarm_name: str
    alarm_moid: str
    entity_name: str
    entity_moid: str
    entity_type: str
    triggered_at: datetime
    last_triggered_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime
    ended_at: datetime | None
    end_reason: Literal["cleared", "unknown"] | None
    gap_count: int
    max_severity: Literal["red", "yellow"]
    last_severity: Literal["red", "yellow"]
    acknowledged: bool | None
    state: IntervalState


class AlarmHistoryPage(BaseModel):
    items: list[AlarmIntervalItem]
    next_cursor: str | None
    # 期間に重なる区間の数（severity で絞る前）。1 ページ目だけ返し、続きのページでは null。
    red_count: int | None
    yellow_count: int | None


def _severity_rank():
    return case((VCenterAlarmInterval.max_severity == "red", 0), else_=1)


def _decode_history_cursor(cursor: str) -> tuple[int, datetime, uuid.UUID]:
    try:
        position = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(position, list) or len(position) != 3:
            raise ValueError
        rank, at, row_id = position
        if rank not in (0, 1) or isinstance(rank, bool):
            raise ValueError
        return rank, as_utc(datetime.fromisoformat(at)), uuid.UUID(row_id)
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(422, "Invalid alarm cursor") from exc


@router.get("/history")
async def alarm_history(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    from_time: Annotated[datetime, Query(alias="from")],
    to_time: Annotated[datetime, Query(alias="to")],
    vcenter_id: uuid.UUID | None = None,
    entity_moid: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    severity: Literal["red", "yellow"] | None = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
) -> AlarmHistoryPage:
    """期間と重なるアラームの区間を、重大、発生の新しい順に返す。

    重なりの条件は ``triggered_at < to`` かつ ``last_seen_at >= from``。ページを読む間に
    ``max_severity`` が警告から重大に上がった区間は、続きのページで飛ばされることがある
    （取りこぼしは再取得で解消できるため、/active と違い 409 にはしない）。
    """
    if entity_moid is not None and vcenter_id is None:
        raise HTTPException(422, "vcenter_id is required with entity_moid")
    try:
        start, end = normalize_time_span(from_time, to_time)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    model = VCenterAlarmInterval
    scope = [model.triggered_at < end, model.last_seen_at >= start]
    if vcenter_id is not None:
        if await session.get(VCenter, vcenter_id) is None:
            raise HTTPException(404, "vCenter not found")
        scope.append(model.vcenter_id == vcenter_id)
    if entity_moid is not None:
        scope.append(model.entity_moid == entity_moid)

    red_count = yellow_count = None
    if cursor is None:
        rows = await session.execute(
            select(model.max_severity, func.count()).where(*scope).group_by(model.max_severity)
        )
        counts: dict[str, int] = {severity: count for severity, count in rows.all()}
        red_count = counts.get("red", 0)
        yellow_count = counts.get("yellow", 0)

    rank = _severity_rank()
    statement = (
        select(model, VCenter.name)
        .join(VCenter, VCenter.id == model.vcenter_id)
        .where(*scope)
        .order_by(rank, model.triggered_at.desc(), model.id)
        .limit(_PAGE_SIZE + 1)
    )
    if severity is not None:
        statement = statement.where(model.max_severity == severity)
    if cursor is not None:
        c_rank, c_at, c_id = _decode_history_cursor(cursor)
        statement = statement.where(
            or_(
                rank > c_rank,
                and_(
                    rank == c_rank,
                    or_(
                        model.triggered_at < c_at,
                        and_(model.triggered_at == c_at, model.id > c_id),
                    ),
                ),
            )
        )
    rows = (await session.execute(statement)).all()
    more = len(rows) > _PAGE_SIZE
    rows = rows[:_PAGE_SIZE]

    statuses = {
        row.vcenter_id: row.status
        for row in (await _observations(session, settings, vcenter_id))[0]
    }
    items = []
    for row, name in rows:
        if row.ended_at is not None:
            state: IntervalState = "cleared" if row.end_reason == "cleared" else "unknown"
        else:
            state = "open" if statuses.get(row.vcenter_id) == "ready" else "open_unknown"
        items.append(
            AlarmIntervalItem(
                id=row.id,
                vcenter_id=row.vcenter_id,
                vcenter_name=name,
                alarm_key=row.alarm_key,
                alarm_name=row.alarm_name,
                alarm_moid=row.alarm_moid,
                entity_name=row.entity_name,
                entity_moid=row.entity_moid,
                entity_type=row.entity_type,
                triggered_at=as_utc(row.triggered_at),
                last_triggered_at=as_utc(row.last_triggered_at),
                first_seen_at=as_utc(row.first_seen_at),
                last_seen_at=as_utc(row.last_seen_at),
                ended_at=as_utc(row.ended_at) if row.ended_at else None,
                end_reason=row.end_reason,
                gap_count=row.gap_count,
                max_severity=row.max_severity,
                last_severity=row.last_severity,
                acknowledged=row.acknowledged,
                state=state,
            )
        )
    next_cursor = None
    if more:
        last = rows[-1][0]
        next_cursor = base64.urlsafe_b64encode(
            json.dumps(
                [
                    0 if last.max_severity == "red" else 1,
                    as_utc(last.triggered_at).isoformat(),
                    str(last.id),
                ]
            ).encode()
        ).decode()
    return AlarmHistoryPage(
        items=items, next_cursor=next_cursor, red_count=red_count, yellow_count=yellow_count
    )
