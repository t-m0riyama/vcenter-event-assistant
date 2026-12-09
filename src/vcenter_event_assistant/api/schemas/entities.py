"""対象の詳細画面の応答（Issue #553）。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from vcenter_event_assistant.api.schemas.inventory import ImpactStatus


class EntitySummaryTarget(BaseModel):
    moid: str
    entity_type: str | None
    # 構成の記録の名前。記録が無ければ moid（影響範囲の応答と同じ）。
    name: str
    removed_at: datetime | None


class EntitySummaryVCenter(BaseModel):
    id: UUID
    name: str


class EntitySummaryResponse(BaseModel):
    target: EntitySummaryTarget
    vcenter: EntitySummaryVCenter
    # 今の時点の判定（影響範囲の at を省いたときと同じ 6 種類）。
    status: ImpactStatus
    last_success_at: datetime | None
    recorded_since: datetime | None
    # 構成の記録に無い対象の、最新のイベントでの名前。記録があれば null。
    last_seen_name: str | None
