"""ヘッダーの横断検索の応答（Issue #552）。

各項目は、画面が開く先（タイムライン・対象の詳細・イベント一覧・インシデントの詳細）を作るのに要る値だけを持つ。
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class SearchEntity(BaseModel):
    vcenter_id: UUID
    # 同じ名前の対象が複数の vCenter にあるときに見分けるための vCenter の名前。
    vcenter_name: str
    moid: str
    entity_type: str
    # 構成の記録の名前。空なら moid。
    name: str
    # 今のインベントリに無い（消えた）対象は、消えた時刻。今ある対象は null。
    removed_at: datetime | None


class SearchEventType(BaseModel):
    event_type: str
    # イベント種別ガイドの「一般的な意味」。ガイドが無ければ null。
    description: str | None


class SearchIncident(BaseModel):
    id: UUID
    title: str
    status: Literal["open", "monitoring", "resolved"]
    updated_at: datetime


class SearchEntityGroup(BaseModel):
    items: list[SearchEntity]
    # 上限で切る前の件数。
    total: int


class SearchEventTypeGroup(BaseModel):
    items: list[SearchEventType]
    total: int


class SearchIncidentGroup(BaseModel):
    items: list[SearchIncident]
    total: int


class SearchResponse(BaseModel):
    # 前後の空白を除いた検索語。
    query: str
    entities: SearchEntityGroup
    event_types: SearchEventTypeGroup
    incidents: SearchIncidentGroup
