"""組み込みの障害パターンの一覧と、検知の記録の一覧。"""

import base64
import binascii
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.query_validation import OptionalEntityMoidQuery
from vcenter_event_assistant.api.schemas.base import UtcDateTime, to_utc_or_value_error
from vcenter_event_assistant.api.schemas.diagnostics import ProcedureRead
from vcenter_event_assistant.api.schemas.event_patterns import (
    DetectionHistoryPage,
    DetectionRecordRead,
    EventPatternRead,
    EventPatternStepRead,
    LaterStartRead,
)
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import EventPatternDetectionRecord, InventoryObject, VCenter
from vcenter_event_assistant.services.event_patterns.catalog import read_pattern_catalog
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS, EventPattern
from vcenter_event_assistant.services.event_patterns.history import pattern_recording_states, recording_states
from vcenter_event_assistant.settings import Settings

router = APIRouter(prefix="/event-patterns", tags=["event-patterns"])


@router.get("", dependencies=[RequireViewer], response_model=list[EventPatternRead])
async def list_event_patterns(session: AsyncSession = Depends(get_session)) -> list[EventPatternRead]:
    return [
        EventPatternRead(
            id=pattern.id,
            title=pattern.title,
            description=pattern.description,
            level=pattern.level,
            kind=pattern.kind,
            steps=[EventPatternStepRead(event_types=sorted(step.event_types)) for step in pattern.steps],
            within_minutes=pattern.within_minutes,
            min_count=pattern.min_count,
            subject=pattern.subject,
        )
        for pattern in (await read_pattern_catalog(session)).active
    ]


@router.get("/procedures", dependencies=[RequireViewer])
async def list_event_pattern_procedures() -> list[ProcedureRead]:
    # 手順は組み込みのパターンにだけある。
    return [ProcedureRead.from_pattern(pattern) for pattern in BUILTIN_PATTERNS]


_HISTORY_PAGE_SIZE = 50


@router.get("/history", dependencies=[RequireViewer], response_model=DetectionHistoryPage)
async def list_detection_history(
    vcenter_id: UUID,
    entity_moid: OptionalEntityMoidQuery = None,
    pattern: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    from_time: Annotated[UtcDateTime | None, Query(alias="from")] = None,
    to_time: Annotated[UtcDateTime | None, Query(alias="to")] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> DetectionHistoryPage:
    """検知の記録を終わりの新しい順に 50 件ずつ返す（Issue #574 の PR B）。

    ``entity_moid`` を渡したときは、そのホストの検知の単位の行だけ（まとまりは見本が 20 台までで漏れるため）。
    期間は 1 回分との重なりで絞る。
    """
    catalog = await read_pattern_catalog(session)
    known = catalog.known
    if pattern is not None and pattern not in known:
        raise HTTPException(status_code=422, detail="unknown pattern")
    if from_time is not None and to_time is not None and from_time > to_time:
        raise HTTPException(status_code=422, detail="from must not be after to")
    position = _decode_cursor(cursor) if cursor is not None else None
    if await session.get(VCenter, vcenter_id) is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    now = utcnow()
    later: list[LaterStartRead] = []
    if pattern is not None:
        state = (await pattern_recording_states(
            session, [vcenter_id], {pattern: known[pattern]}, settings=settings, now=now,
        ))[vcenter_id, pattern]
    else:
        state = (await recording_states(session, [vcenter_id], settings=settings, now=now))[vcenter_id]
        if state.recorded_since is not None:
            by_pattern = await pattern_recording_states(
                session, [vcenter_id], {p.id: p for p in catalog.active}, settings=settings, now=now,
            )
            later = [
                LaterStartRead(pattern_id=pid, title=known[pid].title, recorded_since=found.recorded_since)
                for (_, pid), found in sorted(by_pattern.items(), key=lambda item: item[0][1])
                if found.recorded_since is None or found.recorded_since > state.recorded_since
            ]

    record = EventPatternDetectionRecord
    stmt = select(record).where(record.vcenter_id == vcenter_id)
    if entity_moid is not None:
        stmt = stmt.where(record.unit_kind == "entity", record.subject_key == entity_moid)
    if pattern is not None:
        stmt = stmt.where(record.pattern_id == pattern)
    if from_time is not None:
        stmt = stmt.where(record.last_utc >= from_time)
    if to_time is not None:
        stmt = stmt.where(record.first_utc <= to_time)
    if position is not None:
        stmt = stmt.where(or_(
            record.last_utc < position[0], and_(record.last_utc == position[0], record.id < position[1]),
        ))
    rows = list((await session.scalars(
        stmt.order_by(record.last_utc.desc(), record.id.desc()).limit(_HISTORY_PAGE_SIZE + 1)
    )).all())
    page = rows[:_HISTORY_PAGE_SIZE]
    moids = sorted({r.subject_key for r in page if r.unit_kind != "device"})
    names: dict[str, str] = dict((await session.execute(
        select(InventoryObject.moid, InventoryObject.name)
        .where(InventoryObject.vcenter_id == vcenter_id, InventoryObject.moid.in_(moids))
    )).all()) if moids else {}
    last = page[-1] if len(rows) > _HISTORY_PAGE_SIZE else None
    return DetectionHistoryPage(
        status="recorded" if state.recording else "not_recorded",
        reason=state.reason,
        recorded_since=state.recorded_since,
        window_days=state.window_days,
        later_starts=later,
        items=[_record_read(r, names, known) for r in page],
        next_cursor=_encode_cursor(as_utc(last.last_utc), last.id) if last is not None else None,
    )


def _encode_cursor(last_utc: datetime, row_id: int) -> str:
    """ほかの一覧と同じ形（URL に使える base64 の JSON の配列）。"""
    return base64.urlsafe_b64encode(json.dumps([last_utc.isoformat(), row_id]).encode()).decode()


# 行の id は int4。入らない値は問い合わせの前に拒む（状態の一覧の API のカーソルと同じ上限）。
_MAX_ROW_ID = 2**31 - 1


def _decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        at, row_id = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(at, str) or not isinstance(row_id, int) or isinstance(row_id, bool):
            raise ValueError(cursor)
        if not 1 <= row_id <= _MAX_ROW_ID:
            raise ValueError(cursor)
        # UTC に直せない日時（0001-01-01T00:00:00+14:00 など）は OverflowError を ValueError にして 422。
        return to_utc_or_value_error(datetime.fromisoformat(at)), row_id
    except (binascii.Error, ValueError, TypeError, UnicodeDecodeError, RecursionError) as exc:
        raise HTTPException(status_code=422, detail="Invalid detection history cursor") from exc


def _record_read(
    row: EventPatternDetectionRecord, names: Mapping[str, str], patterns: Mapping[str, EventPattern],
) -> DetectionRecordRead:
    known = patterns.get(row.pattern_id)
    return DetectionRecordRead(
        id=row.id,
        pattern_id=row.pattern_id,
        title=known.title if known else row.pattern_id,
        level=known.level if known else None,
        unit_kind=row.unit_kind,
        subject_key=row.subject_key,
        device_id=row.device_key or None,
        entity_type=row.entity_type,
        name=names.get(row.subject_key) or row.name_snapshot or row.subject_key,
        first_utc=as_utc(row.first_utc),
        last_utc=as_utc(row.last_utc),
        event_count=row.event_count,
        host_count=len(row.member_moids) if row.member_moids is not None else None,
        host_overflow=row.member_overflow,
    )
