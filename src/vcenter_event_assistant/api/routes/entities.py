"""対象（VM・ホスト・データストア・クラスタ・ネットワーク）の詳細画面の読み取り（Issue #553）。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.schemas.entities import EntitySummaryResponse
from vcenter_event_assistant.services.entity_summary import get_entity_summary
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
    entity_moid: Annotated[str, Query(min_length=1, max_length=256)],
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> EntitySummaryResponse:
    result = await get_entity_summary(
        session, settings, vcenter_id=vcenter_id, moid=entity_moid
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result
