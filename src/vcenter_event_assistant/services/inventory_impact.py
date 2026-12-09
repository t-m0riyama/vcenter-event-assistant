"""保存した観測から指定時刻の影響範囲を引く。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import ColumnElement, Select, case, false, func, literal, or_, select, text, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.inventory import (
    ImpactRelation,
    ImpactStatus,
    InventoryChange,
    InventoryChanges,
    InventoryImpactGroup,
    InventoryImpactItem,
    InventoryImpactResponse,
    InventoryTarget,
)
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import (
    EventEntity,
    EventRecord,
    InventoryObject,
    InventoryRelation,
    InventorySyncRun,
    InventorySyncState,
    RELATED_ENTITY_ROLE_PREDICATE,
    VCenter,
)
from vcenter_event_assistant.settings import Settings

_LIMIT = 200

# 起点から見た相手の名前と、相手が子か親かをたどる順序。
type RelationStep = tuple[str, Literal["parent", "child"]]
type GroupPath = tuple[ImpactRelation, tuple[RelationStep, ...]]

_DATASTORE_GROUPS: tuple[GroupPath, ...] = (
    ("hosts", (("host_datastore", "child"),)),
    ("vms", (("vm_datastore", "child"),)),
)
_NETWORK_GROUPS: tuple[GroupPath, ...] = (
    ("hosts", (("host_network", "child"),)),
    ("vms", (("vm_network", "child"),)),
)
_GROUP_PATHS: dict[str, tuple[GroupPath, ...]] = {
    "HostSystem": (
        ("cluster", (("host_cluster", "parent"),)),
        ("vms", (("vm_host", "child"),)),
        ("datastores", (("host_datastore", "parent"),)),
        ("networks", (("host_network", "parent"),)),
    ),
    "VirtualMachine": (
        ("hosts", (("vm_host", "parent"),)),
        ("cluster", (("vm_host", "parent"), ("host_cluster", "parent"))),
        ("datastores", (("vm_datastore", "parent"),)),
        ("networks", (("vm_network", "parent"),)),
    ),
    "ClusterComputeResource": (
        ("hosts", (("host_cluster", "child"),)),
        ("vms", (("host_cluster", "child"), ("vm_host", "child"))),
    ),
    "Datastore": _DATASTORE_GROUPS,
    "Network": _NETWORK_GROUPS,
    "DistributedVirtualPortgroup": _NETWORK_GROUPS,
    "OpaqueNetwork": _NETWORK_GROUPS,
}


def _as_of_status(
    *,
    entity_type: str | None,
    recorded_since: datetime | None,
    target: InventoryObject | None,
    at: datetime,
    prev: datetime | None,
    stale_after: timedelta,
) -> ImpactStatus:
    if entity_type is not None and entity_type not in _GROUP_PATHS:
        return "unsupported_type"
    if recorded_since is None or at < recorded_since:
        return "not_recorded"
    if target is None:
        return "unknown_target"
    if as_utc(target.first_seen_at) > at or (
        target.removed_at is not None and as_utc(target.removed_at) <= at
    ):
        return "absent_at_time"
    if prev is None or at - prev > stale_after:
        return "stale"
    return "ok"


async def _latest_event_identity(
    session: AsyncSession, vcenter_id: UUID, moid: str
) -> tuple[str | None, str | None]:
    """構成の記録に無い対象の種類と名前を、最新のイベントから 1 回の問い合わせで補う。

    子の表（関連する対象）と、主な対象の列（子の表の行が無い古いイベント）を UNION ALL にし、新しい順の 1 行を取る。
    子の表は所属の役割（``MEMBERSHIP_ENTITY_ROLES``）を除き、部分索引 ``ix_event_entities_related_moid`` と同じ
    条件の文字列で引く。所属の行はホストと VM のほぼ全イベントに付くので、クラスタの moid で含めると
    保持期間の全イベントを読んで並べることになる。クラスタ自身のイベントは、主な対象の列で引ける。
    種類の無い行は使わない（名前は同じ行のもの。無ければ None）。
    """
    related = (
        select(
            EventRecord.occurred_at.label("occurred_at"),
            EventRecord.id.label("event_id"),
            EventEntity.entity_type.label("entity_type"),
            EventEntity.entity_name.label("entity_name"),
        )
        .join(EventRecord, EventRecord.id == EventEntity.event_id)
        .where(
            EventEntity.vcenter_id == vcenter_id,
            EventEntity.entity_moid == moid,
            text(RELATED_ENTITY_ROLE_PREDICATE),
            EventEntity.entity_type.is_not(None),
        )
    )
    primary = select(
        EventRecord.occurred_at.label("occurred_at"),
        EventRecord.id.label("event_id"),
        EventRecord.entity_type.label("entity_type"),
        EventRecord.entity_name.label("entity_name"),
    ).where(
        EventRecord.vcenter_id == vcenter_id,
        EventRecord.entity_moid == moid,
        EventRecord.entity_type.is_not(None),
    )
    rows = union_all(related, primary).subquery()
    row = (
        await session.execute(
            select(rows.c.entity_type, rows.c.entity_name)
            .order_by(rows.c.occurred_at.desc(), rows.c.event_id.desc())
            .limit(1)
        )
    ).one_or_none()
    if row is None:
        return None, None
    entity_type, name = row
    return entity_type, (name or None)


async def _surrounding_observations(
    session: AsyncSession, vcenter_id: UUID, at: datetime
) -> tuple[datetime | None, datetime | None]:
    observed_at = InventorySyncRun.observed_at
    in_center = InventorySyncRun.vcenter_id == vcenter_id
    before, after = (
        await session.execute(
            select(
                select(func.max(observed_at))
                .where(in_center, observed_at <= at)
                .scalar_subquery(),
                select(func.min(observed_at))
                .where(in_center, observed_at > at)
                .scalar_subquery(),
            )
        )
    ).one()
    return (
        as_utc(before) if before is not None else None,
        as_utc(after) if after is not None else None,
    )


def _related_moids(
    vcenter_id: UUID,
    at: datetime,
    origin: str | Select[tuple[str]],
    step: RelationStep,
) -> Select[tuple[str]]:
    kind, toward = step
    source, destination = InventoryRelation.child_moid, InventoryRelation.parent_moid
    if toward == "child":
        source, destination = destination, source
    return select(destination).where(
        InventoryRelation.vcenter_id == vcenter_id,
        InventoryRelation.kind == kind,
        source == origin if isinstance(origin, str) else source.in_(origin),
        InventoryRelation.valid_from <= at,
        or_(InventoryRelation.valid_to.is_(None), InventoryRelation.valid_to > at),
    )


def vm_host_intervals(
    vcenter_id: UUID, host_moid: str, from_time: datetime, to_time: datetime
) -> Select[tuple[str, datetime, datetime | None]]:
    """期間 [from_time, to_time) に重なる VM の moid と所属区間を選ぶ。"""
    from_time, to_time = as_utc(from_time), as_utc(to_time)
    start, end = InventoryRelation.valid_from, InventoryRelation.valid_to
    if from_time >= to_time:
        return select(
            literal("").label("vm_moid"),
            literal(None, start.type).label("valid_from"),
            literal(None, end.type).label("valid_to"),
        ).where(false())
    return select(InventoryRelation.child_moid.label("vm_moid"), start, end).where(
        InventoryRelation.vcenter_id == vcenter_id,
        InventoryRelation.kind == "vm_host",
        InventoryRelation.parent_moid == host_moid,
        start < to_time,
        or_(end.is_(None), (end > from_time) & (end > start)),
    )


def name_order(
    session: AsyncSession, name: ColumnElement[str], moid: ColumnElement[str]
) -> tuple[ColumnElement[Any], ...]:
    """名前の順の並べ方。DB の既定の照合順序によらず、同じ名前順で上限を適用する（PDL の照会でも使う）。"""
    collation = "C" if session.get_bind().dialect.name == "postgresql" else "BINARY"
    sort_name = name.collate(collation)
    return func.lower(sort_name), sort_name, moid.collate(collation)


async def _read_group(
    session: AsyncSession, vcenter_id: UUID, moid: str, at: datetime, path: GroupPath
) -> InventoryImpactGroup:
    relation, steps = path
    related = _related_moids(vcenter_id, at, moid, steps[0])
    for step in steps[1:]:
        related = _related_moids(vcenter_id, at, related, step)
    # 同じ相手への経路が複数あっても、一覧と総数には一度だけ含める。
    endpoints = related.distinct().subquery()
    endpoint_moid = endpoints.c[0]
    name = func.coalesce(func.nullif(InventoryObject.name, ""), endpoint_moid)
    rows = (
        await session.execute(
            select(
                endpoint_moid,
                InventoryObject.entity_type,
                name,
                InventoryObject.removed_at,
                func.count().over(),
            )
            .select_from(endpoints)
            .outerjoin(
                InventoryObject,
                (InventoryObject.vcenter_id == vcenter_id)
                & (InventoryObject.moid == endpoint_moid),
            )
            .order_by(*name_order(session, name, endpoint_moid))
            .limit(_LIMIT)
        )
    ).all()
    return InventoryImpactGroup(
        relation=relation,
        total=rows[0][4] if rows else 0,
        items=[
            InventoryImpactItem(
                moid=other_moid,
                entity_type=entity_type,
                name=other_name,
                removed=removed_at is not None,
            )
            for other_moid, entity_type, other_name, removed_at, _ in rows
        ],
    )


async def _read_changes(
    session: AsyncSession,
    vcenter_id: UUID,
    moid: str,
    from_time: datetime,
    to_time: datetime,
) -> InventoryChanges:
    other = case(
        (InventoryRelation.child_moid == moid, InventoryRelation.parent_moid),
        else_=InventoryRelation.child_moid,
    ).label("other_moid")
    incident = select(InventoryRelation.id, InventoryRelation.kind, other).where(
        InventoryRelation.vcenter_id == vcenter_id,
        or_(
            InventoryRelation.child_moid == moid, InventoryRelation.parent_moid == moid
        ),
    )
    opening = InventoryRelation.valid_from
    closing = InventoryRelation.valid_to
    changes = union_all(
        incident.add_columns(opening.label("at"), literal(True).label("opened")).where(
            opening > from_time, opening <= to_time
        ),
        incident.add_columns(closing.label("at"), literal(False).label("opened")).where(
            closing > from_time, closing <= to_time
        ),
    ).subquery()
    name = func.coalesce(func.nullif(InventoryObject.name, ""), changes.c.other_moid)
    rows = (
        await session.execute(
            select(
                changes.c.kind,
                changes.c.other_moid,
                InventoryObject.entity_type,
                name,
                changes.c.at,
                changes.c.opened,
                func.count().over(),
            )
            .select_from(changes)
            .outerjoin(
                InventoryObject,
                (InventoryObject.vcenter_id == vcenter_id)
                & (InventoryObject.moid == changes.c.other_moid),
            )
            .order_by(changes.c.at, changes.c.id, changes.c.opened.desc())
            .limit(_LIMIT)
        )
    ).all()
    return InventoryChanges(
        total=rows[0][6] if rows else 0,
        items=[
            InventoryChange(
                kind=kind,
                other=InventoryTarget(
                    moid=other_moid, entity_type=entity_type, name=other_name
                ),
                at=as_utc(at),
                action="opened" if opened else "closed",
            )
            for kind, other_moid, entity_type, other_name, at, opened, _ in rows
        ],
    )


def relations_recorded_since(
    first_success: datetime | None, settings: Settings, now: datetime
) -> datetime | None:
    """関係の記録の始まり。同期の最初の成功と、イベントの保持期間の始まりの遅いほう。

    関係の閉じた行はイベントの保持期間で消えるため、その前の時点の関係は分からない。PDL の照会の
    ``vm_status`` も同じ規則で決める。
    """
    if first_success is None:
        return None
    return max(as_utc(first_success), now - timedelta(days=settings.event_retention_days))


def relations_stale_after(settings: Settings) -> timedelta:
    """直前の関係の観測からこの幅を超えた時点は ``stale``（影響範囲と PDL の照会で共通）。"""
    return timedelta(seconds=2 * settings.inventory_sync_interval_seconds)


async def relations_observed_before(
    session: AsyncSession, vcenter_id: UUID, at: datetime
) -> datetime | None:
    """``at`` 以前の最後の関係の観測の時刻。"""
    before, _ = await _surrounding_observations(session, vcenter_id, at)
    return before


def related_moids(
    vcenter_id: UUID,
    at: datetime,
    origin: str | Select[tuple[str]],
    step: RelationStep,
) -> Select[tuple[str]]:
    """``at`` の時点で、``origin`` から関係を 1 段たどった moid（PDL の照会でも使う）。"""
    return _related_moids(vcenter_id, at, origin, step)


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """影響範囲と対象の詳細画面の見出しで共通の、対象の解決結果。"""

    vcenter_name: str
    obj: InventoryObject | None
    entity_type: str | None
    # 構成の記録に無い対象（obj が None）だけ、最新のイベントでの名前を入れる。記録がある対象は None
    event_name: str | None
    at: datetime
    status: ImpactStatus
    recorded_since: datetime | None
    last_success_at: datetime | None
    observed_before: datetime | None
    observed_after: datetime | None


async def resolve_inventory_target(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    moid: str,
    at: datetime | None,
) -> ResolvedTarget | None:
    """vCenter・記録の始まり・対象の行・種類（無ければイベントの子の表で補う）・状態を決める。

    None は登録されていない vCenter を表す。``at`` を省くと今（最後の同期が未来ならその時刻）にする。
    """
    center = (
        await session.execute(
            select(
                VCenter.name,
                InventorySyncState.first_success_at,
                InventorySyncState.last_success_at,
            )
            .outerjoin(InventorySyncState, InventorySyncState.vcenter_id == VCenter.id)
            .where(VCenter.id == vcenter_id)
        )
    ).one_or_none()
    if center is None:
        return None

    vcenter_name, first_success, last_success = center
    now = utcnow()
    last_success_at = as_utc(last_success) if last_success is not None else None
    ceiling = max(now, last_success_at or now)
    at = min(at, ceiling) if at is not None else ceiling
    recorded_since = relations_recorded_since(first_success, settings, now)
    obj = await session.scalar(
        select(InventoryObject).where(
            InventoryObject.vcenter_id == vcenter_id, InventoryObject.moid == moid
        )
    )
    if obj is not None:
        entity_type, event_name = obj.entity_type, None
    else:
        entity_type, event_name = await _latest_event_identity(session, vcenter_id, moid)
    prev, next_observation = await _surrounding_observations(session, vcenter_id, at)
    status = _as_of_status(
        entity_type=entity_type,
        recorded_since=recorded_since,
        target=obj,
        at=at,
        prev=prev,
        stale_after=relations_stale_after(settings),
    )
    return ResolvedTarget(
        vcenter_name=vcenter_name,
        obj=obj,
        entity_type=entity_type,
        event_name=event_name,
        at=at,
        status=status,
        recorded_since=recorded_since,
        last_success_at=last_success_at,
        observed_before=prev,
        observed_after=next_observation,
    )


async def get_inventory_impact(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    moid: str,
    at: datetime | None,
    from_time: datetime | None,
    to_time: datetime | None,
) -> InventoryImpactResponse | None:
    """None は登録されていない vCenter を表す。"""
    resolved = await resolve_inventory_target(
        session, settings, vcenter_id=vcenter_id, moid=moid, at=at
    )
    if resolved is None:
        return None
    obj, entity_type, status = resolved.obj, resolved.entity_type, resolved.status
    at, recorded_since = resolved.at, resolved.recorded_since
    groups = []
    if status in {"ok", "stale", "absent_at_time"} and entity_type is not None:
        groups = [
            await _read_group(session, vcenter_id, moid, at, path)
            for path in _GROUP_PATHS[entity_type]
        ]

    result = InventoryImpactResponse(
        target=InventoryTarget(
            moid=moid, entity_type=entity_type, name=(obj.name or moid) if obj else moid
        ),
        at=at,
        status=status,
        recorded_since=recorded_since,
        last_success_at=resolved.last_success_at,
        observed_before=resolved.observed_before,
        observed_after=resolved.observed_after,
        groups=groups,
    )
    if from_time is not None and to_time is not None:
        changes = InventoryChanges(items=[], total=0)
        if recorded_since is not None:
            start = max(from_time, recorded_since)
            if start < to_time:
                changes = await _read_changes(session, vcenter_id, moid, start, to_time)
        result.changes = changes
    return result
