"""Event listing API."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from vcenter_event_assistant.api.auth_deps import RequireOperator, RequireViewer
from vcenter_event_assistant.api.datetime_utils import to_utc
from vcenter_event_assistant.api.schemas.base import UtcDateTime
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.query_validation import OptionalEntityMoidQuery
from vcenter_event_assistant.api.schemas import (
    EventDetailRead,
    EventListResponse,
    EventListRow,
    EventRateBucket,
    EventRateSeriesResponse,
    EventRead,
    EventTypesResponse,
    EventUserCommentPatch,
)
from vcenter_event_assistant.db.models import EventRecord
from vcenter_event_assistant.services.event_repository import (
    event_rate_bucket_count,
    get_event_rate_series,
)
from vcenter_event_assistant.services.entity_event_filter import entity_event_match, entity_match_column
from vcenter_event_assistant.services.incidents import fits_integer_id
from vcenter_event_assistant.services.event_type_guide_attach import attach_type_guides_to_event_reads
from vcenter_event_assistant.services.sql_like import contains_case_insensitive as _contains_case_insensitive
from vcenter_event_assistant.settings import Settings

router = APIRouter(prefix="/events", tags=["events"])


def _strip_query(s: str | None) -> str | None:
    if s is None:
        return None
    t = s.strip()
    return t if t else None


@router.get("/event-types", dependencies=[RequireViewer], response_model=EventTypesResponse)
async def list_event_types(
    session: AsyncSession = Depends(get_session),
    vcenter_id: uuid.UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> EventTypesResponse:
    conditions: list[ColumnElement[bool]] = []
    if vcenter_id is not None:
        conditions.append(EventRecord.vcenter_id == vcenter_id)
    q = select(EventRecord.event_type).group_by(EventRecord.event_type).order_by(
        func.max(EventRecord.occurred_at).desc()
    )
    if conditions:
        q = q.where(*conditions)
    q = q.limit(limit)
    res = await session.execute(q)
    types = [str(r[0]) for r in res.all()]
    return EventTypesResponse(event_types=types)


@router.get("/rate-series", dependencies=[RequireViewer], response_model=EventRateSeriesResponse)
async def event_rate_series(
    *,
    session: AsyncSession = Depends(get_session),
    event_type: str = Query(..., min_length=1, max_length=512),
    # 必須の日時は既定値の無い Annotated にする。`UtcDateTime = Query(...)` と書くと型の検証が外れて、
    # UTC に直せない値が 500 になる。`Annotated[...] = ...` は OpenAPI で任意扱いになる。
    from_time: Annotated[UtcDateTime, Query(alias="from")],
    to_time: Annotated[UtcDateTime, Query(alias="to")],
    bucket_seconds: int | None = Query(default=None, ge=60, le=86400),
    vcenter_id: uuid.UUID | None = None,
    settings: Settings = Depends(get_app_settings),
) -> EventRateSeriesResponse:
    ft = to_utc(from_time)
    tt = to_utc(to_time)
    if ft >= tt:
        raise HTTPException(status_code=400, detail="期間の開始は終了より前にしてください。")

    b = bucket_seconds if bucket_seconds is not None else settings.perf_sample_interval_seconds

    bucket_count = event_rate_bucket_count(ft, tt, b)
    if bucket_count > settings.event_rate_max_buckets:
        raise HTTPException(
            status_code=422,
            detail=(
                f"bucket count {bucket_count} exceeds maximum "
                f"{settings.event_rate_max_buckets}; narrow the time range or "
                "increase bucket_seconds"
            ),
        )

    buckets_data = await get_event_rate_series(
        session=session,
        event_type=event_type,
        from_time=ft,
        to_time=tt,
        bucket_seconds=b,
        vcenter_id=vcenter_id,
    )
    
    buckets = [EventRateBucket(**b_data) for b_data in buckets_data]
    return EventRateSeriesResponse(bucket_seconds=b, buckets=buckets)


@router.get("", dependencies=[RequireViewer], response_model=EventListResponse)
async def list_events(
    session: AsyncSession = Depends(get_session),
    vcenter_id: uuid.UUID | None = None,
    from_time: UtcDateTime | None = Query(default=None, alias="from"),
    to_time: UtcDateTime | None = Query(default=None, alias="to"),
    min_score: int | None = Query(default=None, ge=0, le=100),
    event_type_contains: str | None = Query(default=None),
    severity_contains: str | None = Query(default=None),
    message_contains: str | None = Query(default=None),
    comment_contains: str | None = Query(default=None),
    entity_contains: str | None = Query(default=None),
    entity_moid: OptionalEntityMoidQuery = None,
    entity: str | None = Query(default=None, max_length=1024),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> EventListResponse:
    """イベントの一覧（新しい順）。

    ``entity_moid`` を渡すと、その対象を主な対象か関連する対象に持つイベントに絞り、各行に ``entity_match`` を付ける
    （Issue #553。条件はタイムラインと同じ ``services/entity_event_filter.py``）。moid は vCenter の中でしか一意で
    ないので ``vcenter_id`` が必要（無ければ 422）。そのときだけ期間の終わりを含まない（``[from, to)``。タイムラインと
    同じ）。渡さないときの終わりを含む（``<= to``）既存の挙動は変えない。
    ``entity``（対象の名前）は ``entity_moid`` と一緒に渡し、moid の無い古い行を名前の完全一致（大文字と小文字を
    区別しない）で拾う。タイムラインの ``entity`` と同じ意味で、タイムラインの条件を写した一覧がタイムラインと
    同じイベントを出すために使う（PR #632 の指摘）。名前の部分一致は ``entity_contains``。
    """
    if entity_moid is not None and vcenter_id is None:
        raise HTTPException(status_code=422, detail="対象の moid（entity_moid）で絞るときは、vCenter（vcenter_id）も指定してください。")
    rescue_name = _strip_query(entity)
    if rescue_name is not None and entity_moid is None:
        raise HTTPException(status_code=422, detail="対象の名前（entity）は、対象の moid（entity_moid）と一緒に指定してください。")
    conditions = []
    if vcenter_id is not None:
        conditions.append(EventRecord.vcenter_id == vcenter_id)
    if from_time is not None:
        conditions.append(EventRecord.occurred_at >= to_utc(from_time))
    if to_time is not None:
        end = to_utc(to_time)
        conditions.append(EventRecord.occurred_at < end if entity_moid is not None else EventRecord.occurred_at <= end)
    moid_match = entity_event_match(vcenter_id, entity_moid, rescue_name)
    if moid_match is not None:
        conditions.append(moid_match)
    if min_score is not None:
        conditions.append(EventRecord.notable_score >= min_score)

    et = _strip_query(event_type_contains)
    if et is not None:
        conditions.append(_contains_case_insensitive(EventRecord.event_type, et))
    sv = _strip_query(severity_contains)
    if sv is not None:
        conditions.append(_contains_case_insensitive(EventRecord.severity, sv))
    msg = _strip_query(message_contains)
    if msg is not None:
        conditions.append(_contains_case_insensitive(EventRecord.message, msg))
    cm = _strip_query(comment_contains)
    if cm is not None:
        conditions.append(_contains_case_insensitive(EventRecord.user_comment, cm))
    en = _strip_query(entity_contains)
    if en is not None:
        conditions.append(_contains_case_insensitive(EventRecord.entity_name, en))

    count_q = select(func.count()).select_from(EventRecord)
    if conditions:
        count_q = count_q.where(*conditions)
    total = int((await session.execute(count_q)).scalar_one() or 0)

    match_column = entity_match_column(vcenter_id, entity_moid, rescue_name)
    q = select(EventRecord) if match_column is None else select(EventRecord, match_column)
    if conditions:
        q = q.where(*conditions)
    # 同じ時刻の行の順を決める（ページの境目で行が重なったり抜けたりしないように）
    q = q.order_by(EventRecord.occurred_at.desc(), EventRecord.id.desc()).offset(offset).limit(limit)
    res = await session.execute(q)
    if match_column is None:
        pairs = [(record, None) for record in res.scalars().all()]
    else:
        pairs = [(row[0], row[1]) for row in res.all()]
    reads = await attach_type_guides_to_event_reads(session, [record for record, _ in pairs])
    # entity_match は moid で絞ったときだけ入り、None の行は鍵ごと出ない（EventListRow）
    items = [
        EventListRow.model_validate({**read.model_dump(), "entity_match": match})
        for read, (_, match) in zip(reads, pairs, strict=True)
    ]

    return EventListResponse(
        items=items,
        total=total,
    )


@router.get("/{event_id}", dependencies=[RequireViewer], response_model=EventDetailRead)
async def get_event(
    event_id: int,
    session: AsyncSession = Depends(get_session),
) -> EventDetailRead:
    """1 件のイベントを、引数と fault の型を含めて返す。"""
    # 列の範囲外の ID は DB に問い合わせると失敗するので、存在しない ID として扱う。
    row = await session.get(EventRecord, event_id) if fits_integer_id(session, event_id) else None
    if row is None:
        raise HTTPException(status_code=404, detail="event not found")
    return EventDetailRead.model_validate(row)


@router.patch("/{event_id}", dependencies=[RequireOperator], response_model=EventRead)
async def patch_event_comment(
    event_id: int,
    body: EventUserCommentPatch,
    session: AsyncSession = Depends(get_session),
) -> EventRead:
    row = await session.get(EventRecord, event_id)
    if row is None:
        raise HTTPException(status_code=404, detail="event not found")
    row.user_comment = body.user_comment
    await session.flush()
    await session.refresh(row)
    # 応答の前にコミットする。get_session のコミットは応答を送った後に走るため、
    # 画面が応答を受けた直後に始めた一覧の取得が、保存前のメモを読むことがある。
    await session.commit()
    return EventRead.model_validate(row)
