"""Collector plugin status and management API schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from vcenter_event_assistant.api.schemas.base import _normalize_to_utc
from vcenter_event_assistant.plugins.config import MAX_COLLECTOR_TIMEOUT_SECONDS


class CollectorRunStatusRead(BaseModel):
    """Latest execution status for one collector and vCenter."""

    vcenter_id: uuid.UUID
    vcenter_name: str
    status: Literal["idle", "running", "ok", "failed"]
    collector_version: str
    last_started_at: datetime | None
    last_success_at: datetime | None
    last_failure_at: datetime | None
    events_inserted: int
    metrics_inserted: int
    logs_inserted: int = 0
    error: str | None

    @field_validator(
        "last_started_at", "last_success_at", "last_failure_at", mode="before"
    )
    @classmethod
    def datetimes_to_utc(cls, value: object) -> datetime | None:
        if value is None:
            return None
        return _normalize_to_utc(value)


class CollectorStatusRead(BaseModel):
    """Installed, configured, or failed collector registration."""

    id: str
    display_name: str | None
    #: マニフェストの説明文。未設定のプラグインと、読み込みに失敗した登録は ``None``。
    description: str | None = None
    configuration_available: bool = False
    source: str
    status: Literal["enabled", "disabled", "failed"]
    error: str | None
    version: str | None
    api_version: int | None
    data_kinds: list[Literal["event", "metric", "log"]]
    interval_seconds: int | None
    timeout_seconds: float | None
    # 環境変数で固定され、DB 設定より優先されるため UI で編集させない共通フィールド。
    env_locked_fields: list[str] = []
    runs: list[CollectorRunStatusRead]


class CollectorStatusListResponse(BaseModel):
    generation: int
    management_enabled: bool = False
    # DB に保存済みだが、まだリロードされておらず稼働中の世代に反映されていない変更がある。
    reload_required: bool = False
    collectors: list[CollectorStatusRead]


class CollectorSettingUpdate(BaseModel):
    """PATCH による部分更新。``None`` のフィールドは変更しない。"""

    enabled: bool | None = None
    interval_seconds: int | None = Field(default=None, ge=10, le=86400)
    timeout_seconds: float | None = Field(default=None, gt=0, le=MAX_COLLECTOR_TIMEOUT_SECONDS)


class InstalledPluginRead(BaseModel):
    """1 つのインストール済み（または進行中・失敗）配布物。"""

    distribution: str
    version: str
    source: Literal["upload", "index", ""]
    origin: str
    status: Literal["installing", "installed", "failed"]
    error: str | None
    installed_at: datetime

    @field_validator("installed_at", mode="before")
    @classmethod
    def installed_at_to_utc(cls, value: object) -> datetime | None:
        return _normalize_to_utc(value)


class InstalledPluginListResponse(BaseModel):
    management_enabled: bool
    index_install_enabled: bool
    plugins: list[InstalledPluginRead]


class PluginInstallRequest(BaseModel):
    """インデックスからの名前指定インストール（アップロードは multipart で受ける）。"""

    requirement: str = Field(min_length=1, max_length=128)


class CollectorReloadResponse(BaseModel):
    generation: int
    jobs_added: list[str]
    jobs_removed: list[str]
    jobs_rescheduled: list[str]
    collectors: list[CollectorStatusRead]


class CollectorRunRead(BaseModel):
    """収集の実行 1 回分の履歴（Issue #571）。"""

    id: int
    collector_id: str
    collector_version: str
    vcenter_id: uuid.UUID
    vcenter_name: str
    started_at: datetime
    finished_at: datetime
    status: Literal["ok", "failed"]
    events_inserted: int
    metrics_inserted: int
    logs_inserted: int
    #: 件数の上限などで取得を途中で切り、情報源に読み残しがあった回。
    #: 上限で対象を絞った回と、時間の予算で打ち切った回も含む。
    truncated: bool
    #: 例外の型の名前（外部プラグインではプラグイン側の型の名前）。成功した回は ``None``。
    error_type: str | None
    #: 最新の結果（``CollectorRunStatusRead.error``）と同じ、秘密の値を含まない要約。
    error: str | None

    @field_validator("started_at", "finished_at", mode="before")
    @classmethod
    def datetimes_to_utc(cls, value: object) -> datetime:
        return _normalize_to_utc(value)


class CollectorRunListResponse(BaseModel):
    items: list[CollectorRunRead]
    total: int


class EventCollectionSpanRead(BaseModel):
    """イベントのコレクタが取りこぼさずに取った範囲 ``[span_start, span_end)``（Issue #443）。

    ``claimed_end`` はコレクタが主張した、アプリの時刻で丸める前の終わり。
    """

    collector_id: str
    vcenter_id: uuid.UUID
    vcenter_name: str
    span_start: datetime
    span_end: datetime
    claimed_end: datetime

    @field_validator("span_start", "span_end", "claimed_end", mode="before")
    @classmethod
    def datetimes_to_utc(cls, value: object) -> datetime:
        return _normalize_to_utc(value)


class EventCollectionSpanListResponse(BaseModel):
    items: list[EventCollectionSpanRead]
    total: int
