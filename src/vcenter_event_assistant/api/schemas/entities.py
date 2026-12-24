"""対象の詳細画面の応答（Issue #553）。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from vcenter_event_assistant.api.schemas.base import _normalize_to_utc
from vcenter_event_assistant.api.schemas.incidents import IncidentListItem, IncidentRead
from vcenter_event_assistant.api.schemas.inventory import ImpactStatus
from vcenter_event_assistant.services.incidents import IncidentPage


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


class EntityAlertRow(BaseModel):
    """対象の発火中のアラート 1 件。列は概要の発火中のアラート（``DashboardFiringAlertRow``）の中に収める。"""

    rule_id: int
    rule_name: str
    rule_type: str
    alert_level: str = Field(description="critical / error / warning")
    context_key: str
    fired_at: datetime
    # 対象を列に持つ行（Issue #576）だけに入る。イベントの種別か条件の ID と、段。値の無い行ではキーごと無い。
    condition: str | None = Field(default=None, exclude_if=lambda value: value is None)
    stage: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("fired_at", mode="before")
    @classmethod
    def fired_at_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class EntityAlertsResponse(BaseModel):
    enabled_rule_count: int = Field(description="有効なアラートルールの数。0 のときは何も確かめていない")
    items: list[EntityAlertRow] = Field(description="発火の新しい順、同じなら状態の行の順")


class EntityIncidentItem(IncidentListItem):
    """インシデントの一覧の行（``GET /api/incidents`` と同じ項目）に、この対象に一致した写しの数を足したもの。"""

    entity_event_count: int
    entity_alert_count: int


class EntityIncidentsResponse(BaseModel):
    items: list[EntityIncidentItem]
    total: int

    @classmethod
    def from_page(cls, page: IncidentPage) -> "EntityIncidentsResponse":
        return cls(
            items=[
                EntityIncidentItem(
                    **IncidentRead.model_validate(row.incident).model_dump(),
                    event_count=row.event_count,
                    alert_count=row.alert_count,
                    snapshot_count=row.snapshot_count,
                    log_count=row.log_count,
                    entity_event_count=row.entity_event_count or 0,
                    entity_alert_count=row.entity_alert_count or 0,
                )
                for row in page.items
            ],
            total=page.total,
        )
