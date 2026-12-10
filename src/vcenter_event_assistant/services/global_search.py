"""ヘッダーの横断検索（Issue #552）。対象（インベントリ）・イベント種別・インシデントを 1 つの語で探す。

権限はロールだけで決まり（viewer は全 vCenter のインベントリ・種別・インシデントを読める）、ここで返すのは
viewer が既存の API（``/api/entities/summary``・``/api/event-type-guides``・``/api/events/event-types``・
``/api/incidents``）で読めるものだけにする。

並びはどのグループも「完全一致 → 前方一致 → 部分一致」で、同じ順位は名前。文字列の並びは DB の照合順序に
頼らない（PostgreSQL は ``COLLATE "C"``、SQLite は ``BINARY``）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.search import (
    SearchEntity,
    SearchEntityGroup,
    SearchEventType,
    SearchEventTypeGroup,
    SearchIncident,
    SearchIncidentGroup,
    SearchResponse,
)
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventTypeGuide, Incident, InventoryObject, VCenter
from vcenter_event_assistant.services.sql_like import (
    contains_case_insensitive,
    equals_case_insensitive,
    escape_like_metachars,
)

# 検索語の長さ（前後の空白を除いた文字数）。1 文字は候補が多すぎて役に立たないので受け付けない。
QUERY_MIN_LENGTH = 2
QUERY_MAX_LENGTH = 100
DEFAULT_GROUP_LIMIT = 8
MAX_GROUP_LIMIT = 20

# 対象の詳細画面とタイムラインの対象になる種類（Issue #553 の計画書 1.1 の 7 つ）。フォルダなどは出さない。
SEARCHABLE_ENTITY_TYPES = (
    "VirtualMachine",
    "HostSystem",
    "Datastore",
    "ClusterComputeResource",
    "Network",
    "DistributedVirtualPortgroup",
    "OpaqueNetwork",
)

# 保存済みのイベントの種別を、種別の索引を飛ばして読む（loose index scan）。種別の数だけ索引を引くので、
# イベントの行数によらず速い（GROUP BY は全行を読む。計測は Issue #552 の PR の説明）。異常に種別が多いときの上限付き。
_DISTINCT_EVENT_TYPES_LIMIT = 5000
_DISTINCT_EVENT_TYPES_SQL = text(
    """
    WITH RECURSIVE seen(event_type, n) AS (
        SELECT (SELECT min(event_type) FROM events), 1
        UNION ALL
        SELECT (SELECT min(e.event_type) FROM events e WHERE e.event_type > seen.event_type), seen.n + 1
        FROM seen
        WHERE seen.event_type IS NOT NULL AND seen.n < :limit
    )
    SELECT event_type FROM seen WHERE event_type IS NOT NULL
    """
)


def _collation(session: AsyncSession) -> str:
    return "C" if session.get_bind().dialect.name == "postgresql" else "BINARY"


async def search_all(
    session: AsyncSession,
    query: str,
    *,
    limit: int,
    entity_types: Sequence[str] | None = None,
) -> SearchResponse:
    """``query`` は前後の空白を除いて検証済みの語。``limit`` はグループごとの上限。

    ``entity_types`` は検証済みの ``SEARCHABLE_ENTITY_TYPES`` の部分。渡すと対象をその種類だけから探す
    （上限と ``total`` もその種類で数える）。種別とインシデントは変えない。
    """
    return SearchResponse(
        query=query,
        entities=await _search_entities(
            session, query, limit, SEARCHABLE_ENTITY_TYPES if entity_types is None else entity_types
        ),
        event_types=await _search_event_types(session, query, limit),
        incidents=await _search_incidents(session, query, limit),
    )


async def _search_entities(
    session: AsyncSession, query: str, limit: int, entity_types: Sequence[str]
) -> SearchEntityGroup:
    collation = _collation(session)
    name = func.coalesce(func.nullif(InventoryObject.name, ""), InventoryObject.moid)
    sort_name = name.collate(collation)
    moid_matches = equals_case_insensitive(InventoryObject.moid, query)
    rank = case(
        (or_(moid_matches, equals_case_insensitive(name, query)), 0),
        (name.ilike(f"{escape_like_metachars(query)}%", escape="\\"), 1),
        else_=2,
    )
    rows = (
        await session.execute(
            select(
                InventoryObject.vcenter_id,
                VCenter.name,
                InventoryObject.moid,
                InventoryObject.entity_type,
                name,
                InventoryObject.removed_at,
                func.count().over(),
            )
            .join(VCenter, VCenter.id == InventoryObject.vcenter_id)
            .where(
                InventoryObject.entity_type.in_(entity_types),
                or_(contains_case_insensitive(name, query), moid_matches),
            )
            # 消えた対象は、同じ順位の今ある対象の後ろに置く。同じ名前は vCenter の名前で並べる
            .order_by(
                rank,
                case((InventoryObject.removed_at.is_(None), 0), else_=1),
                func.lower(sort_name),
                sort_name,
                VCenter.name.collate(collation),
                InventoryObject.moid.collate(collation),
                InventoryObject.vcenter_id,
            )
            .limit(limit)
        )
    ).all()
    return SearchEntityGroup(
        items=[
            SearchEntity(
                vcenter_id=row[0],
                vcenter_name=row[1],
                moid=row[2],
                entity_type=row[3],
                name=row[4],
                removed_at=as_utc(row[5]) if row[5] is not None else None,
            )
            for row in rows
        ],
        total=rows[0][6] if rows else 0,
    )


@dataclass(frozen=True, slots=True)
class _TypeCandidate:
    event_type: str
    description: str | None


def _rank_event_type(candidate: _TypeCandidate, needle: str) -> int | None:
    name = candidate.event_type.casefold()
    if name == needle:
        return 0
    if name.startswith(needle):
        return 1
    if needle in name:
        return 2
    if candidate.description is not None and needle in candidate.description.casefold():
        return 3
    return None


async def _search_event_types(session: AsyncSession, query: str, limit: int) -> SearchEventTypeGroup:
    """種別ガイド（説明つき）と、保存済みのイベントに出た種別。種別の数は多くても数千なので、絞り込みは Python で行う
    （大文字と小文字の扱いが SQLite と PostgreSQL で変わらない）。"""
    candidates: dict[str, _TypeCandidate] = {}
    guides = await session.execute(select(EventTypeGuide.event_type, EventTypeGuide.general_meaning))
    for event_type, meaning in guides.tuples():
        description = meaning.strip() if meaning else ""
        candidates[event_type] = _TypeCandidate(event_type, description or None)
    seen: Sequence[str | None] = (
        await session.scalars(_DISTINCT_EVENT_TYPES_SQL, {"limit": _DISTINCT_EVENT_TYPES_LIMIT})
    ).all()
    for event_type in seen:
        if event_type and event_type not in candidates:
            candidates[event_type] = _TypeCandidate(event_type, None)

    needle = query.casefold()
    ranked = sorted(
        (
            (rank, candidate)
            for candidate in candidates.values()
            if (rank := _rank_event_type(candidate, needle)) is not None
        ),
        key=lambda pair: (pair[0], pair[1].event_type.casefold(), pair[1].event_type),
    )
    return SearchEventTypeGroup(
        items=[
            SearchEventType(event_type=c.event_type, description=c.description) for _, c in ranked[:limit]
        ],
        total=len(ranked),
    )


async def _search_incidents(session: AsyncSession, query: str, limit: int) -> SearchIncidentGroup:
    collation = _collation(session)
    title = Incident.title.collate(collation)
    rank = case(
        (equals_case_insensitive(Incident.title, query), 0),
        (Incident.title.ilike(f"{escape_like_metachars(query)}%", escape="\\"), 1),
        else_=2,
    )
    rows = (
        await session.execute(
            select(Incident.id, Incident.title, Incident.status, Incident.updated_at, func.count().over())
            .where(contains_case_insensitive(Incident.title, query))
            # 同じ順位では未解決（open・monitoring）を先にする
            .order_by(
                rank,
                case((Incident.status == "resolved", 1), else_=0),
                func.lower(title),
                title,
                Incident.id,
            )
            .limit(limit)
        )
    ).all()
    return SearchIncidentGroup(
        items=[
            SearchIncident(id=row[0], title=row[1], status=row[2], updated_at=as_utc(row[3]))
            for row in rows
        ],
        total=rows[0][4] if rows else 0,
    )
