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
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import VCenter, VCenterAlarmSnapshot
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
