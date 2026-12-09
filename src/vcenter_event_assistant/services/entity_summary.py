"""対象の詳細画面の見出し（Issue #553 の計画書 5.3）。"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.entities import (
    EntitySummaryResponse,
    EntitySummaryTarget,
    EntitySummaryVCenter,
)
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.services.inventory_impact import resolve_inventory_target
from vcenter_event_assistant.settings import Settings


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
        # 種類と同じ問い合わせで補った名前（resolve_inventory_target。所属の役割の行は使わない）
        last_seen_name=resolved.event_name,
    )
