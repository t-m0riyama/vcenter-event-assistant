"""対象（VM・ホスト・データストア・クラスタ・ネットワーク）の詳細画面の読み取り（Issue #553）。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.query_validation import EntityMoidQuery
from vcenter_event_assistant.api.schemas.entities import (
    EntityAlertRow,
    EntityAlertsResponse,
    EntityIncidentsResponse,
    EntitySummaryResponse,
)
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.services.entity_alerts import read_entity_alerts
from vcenter_event_assistant.services.entity_summary import get_entity_summary
from vcenter_event_assistant.services.incidents import list_incidents
from vcenter_event_assistant.settings import Settings

router = APIRouter(prefix="/entities", tags=["entities"])


@router.get(
    "/summary",
    dependencies=[RequireViewer],
    response_model=EntitySummaryResponse,
    description=(
        "対象の詳細画面の見出し。対象の名前・種類・消えた時刻、vCenter の名前、今の時点の記録の状態"
        "（影響範囲と同じ 6 種類）を返す。関係の区分と件数は返さない。構成の記録に無い対象は、"
        "最新のイベントでの名前を last_seen_name に返す。vCenter が無ければ 404。"
    ),
)
async def entity_summary(
    vcenter_id: UUID,
    entity_moid: EntityMoidQuery,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> EntitySummaryResponse:
    result = await get_entity_summary(
        session, settings, vcenter_id=vcenter_id, moid=entity_moid
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/alerts",
    dependencies=[RequireViewer],
    response_model=EntityAlertsResponse,
    description=(
        "対象の発火中のアラート（有効なルールで state が firing のもの。stale は含めない）。"
        "鍵はタイムラインと同じ完全一致（metric の鍵と組み込みのパターンの鍵）で引き、イベントの種別だけを鍵にする "
        "event_score と vCenter の無い旧形式の鍵は含めない。対象を列に持つ行は、種類によらず列の一致で引く。発火の新しい順。有効なルールの数も返す。vCenter が無ければ 404。"
    ),
)
async def entity_alerts(
    vcenter_id: UUID,
    entity_moid: EntityMoidQuery,
    session: AsyncSession = Depends(get_session),
) -> EntityAlertsResponse:
    result = await read_entity_alerts(session, vcenter_id, entity_moid)
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return EntityAlertsResponse(
        enabled_rule_count=result.enabled_rule_count,
        items=[
            EntityAlertRow(
                rule_id=rule.id,
                rule_name=rule.name,
                rule_type=rule.rule_type,
                alert_level=rule.alert_level,
                context_key=state.context_key,
                fired_at=state.fired_at,
                condition=state.condition,
                stage=state.stage,
            )
            for state, rule in result.rows
        ],
    )


@router.get(
    "/incidents",
    dependencies=[RequireViewer],
    response_model=EntityIncidentsResponse,
    description=(
        "対象を写したイベントか通知を紐付けたインシデント（解決済みを含む）。写しの (vcenter_id, entity_moid) の"
        "完全一致で引く（イベントの写しは主な対象だけを持つ）。項目はインシデントの一覧と同じで、この対象に一致した"
        "写しの数（entity_event_count・entity_alert_count）を足す。並びは一覧と同じく更新の新しい順。"
        "vCenter が無ければ 404。"
    ),
)
async def entity_incidents(
    vcenter_id: UUID,
    entity_moid: EntityMoidQuery,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    session: AsyncSession = Depends(get_session),
) -> EntityIncidentsResponse:
    if await session.get(VCenter, vcenter_id) is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    page = await list_incidents(
        session, ["open", "monitoring", "resolved"], None, limit, offset, entity=(vcenter_id, entity_moid)
    )
    return EntityIncidentsResponse.from_page(page)
