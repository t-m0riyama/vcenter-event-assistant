"""対象の詳細画面の見出し（Issue #553 の計画書 5.3）。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.entities import (
    EntitySummaryResponse,
    EntitySummaryTarget,
    EntitySummaryVCenter,
)
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventEntity, EventRecord
from vcenter_event_assistant.services.inventory_impact import resolve_inventory_target
from vcenter_event_assistant.settings import Settings


async def _last_seen_name(session: AsyncSession, vcenter_id: UUID, moid: str) -> str | None:
    """最新のイベントでの対象の名前。

    子の表を先に引く（クラスタやネットワークは関連する対象として出ることが多く、子の表には主な対象の行も
    入る）。子の表の行が無い古いイベントに備えて、無ければ主な対象の列で補う。どちらも
    ``(vcenter_id, entity_moid)`` の索引で引く。
    """
    name = await session.scalar(
        select(EventEntity.entity_name)
        .join(EventRecord, EventRecord.id == EventEntity.event_id)
        .where(
            EventEntity.vcenter_id == vcenter_id,
            EventEntity.entity_moid == moid,
            EventEntity.entity_name.is_not(None),
            EventEntity.entity_name != "",
        )
        .order_by(EventRecord.occurred_at.desc(), EventEntity.id.desc())
        .limit(1)
    )
    if name is not None:
        return name
    return await session.scalar(
        select(EventRecord.entity_name)
        .where(
            EventRecord.vcenter_id == vcenter_id,
            EventRecord.entity_moid == moid,
            EventRecord.entity_name.is_not(None),
            EventRecord.entity_name != "",
        )
        .order_by(EventRecord.occurred_at.desc(), EventRecord.id.desc())
        .limit(1)
    )


async def get_entity_summary(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    moid: str,
) -> EntitySummaryResponse | None:
    """None は登録されていない vCenter を表す。関係の区分も件数も読まない。"""
    resolved = await resolve_inventory_target(
        session, settings, vcenter_id=vcenter_id, moid=moid, at=None
    )
    if resolved is None:
        return None
    obj = resolved.obj
    removed_at = obj.removed_at if obj is not None else None
    return EntitySummaryResponse(
        target=EntitySummaryTarget(
            moid=moid,
            entity_type=resolved.entity_type,
            name=(obj.name or moid) if obj is not None else moid,
            removed_at=as_utc(removed_at) if removed_at is not None else None,
        ),
        vcenter=EntitySummaryVCenter(id=vcenter_id, name=resolved.vcenter_name),
        status=resolved.status,
        last_success_at=resolved.last_success_at,
        recorded_since=resolved.recorded_since,
        last_seen_name=(
            None if obj is not None else await _last_seen_name(session, vcenter_id, moid)
        ),
    )
