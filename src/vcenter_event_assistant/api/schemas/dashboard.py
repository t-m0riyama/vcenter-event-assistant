"""Dashboard summary API schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from vcenter_event_assistant.api.schemas.base import _normalize_to_utc
from vcenter_event_assistant.api.schemas.events import EventRead, EventTypeGuideSnippet


class HighCpuHostRow(BaseModel):
    """Dashboard summary row: ``sampled_at`` is normalized to UTC so JSON uses ``Z`` (JS parses as UTC)."""

    vcenter_id: str
    vcenter_label: str = Field(
        description=(
            "表示用（登録時の表示名 VCenter.name。空のときは vcenter_id 短縮。接続 host は使わない）"
        )
    )
    entity_name: str
    entity_moid: str
    value: float
    sampled_at: datetime

    @field_validator("sampled_at", mode="before")
    @classmethod
    def sampled_at_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class HighMemHostRow(BaseModel):
    """Dashboard summary row for peak host memory usage (same shape as CPU row; separate schema type)."""

    vcenter_id: str
    vcenter_label: str = Field(
        description=(
            "表示用（登録時の表示名 VCenter.name。空のときは vcenter_id 短縮。接続 host は使わない）"
        )
    )
    entity_name: str
    entity_moid: str
    value: float
    sampled_at: datetime

    @field_validator("sampled_at", mode="before")
    @classmethod
    def sampled_at_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class EventTypeCountRow(BaseModel):
    """Event type bucket: ``event_count`` is occurrences in the dashboard window (e.g. last 24h)."""

    event_type: str
    event_count: int
    max_notable_score: int
    type_guide: EventTypeGuideSnippet | None = None


class NewFiredAlertRow(BaseModel):
    """基準より後に発火したアラート（通知履歴の発火の行）。対象は通知履歴と同じ関数で解決する。"""

    id: int
    rule_id: int
    rule_name: str | None
    rule_type: str
    alert_level: str
    context_key: str
    occurred_at: datetime
    vcenter_id: str | None = None
    entity_moid: str | None = None
    entity_name: str | None = None
    scope_name: str | None = None
    # 対象を列に持つ行（Issue #576）だけに入る、通知に出した表記と、イベントの種別か条件の ID。値の無い行ではキーごと無い。
    target_label: str | None = Field(default=None, exclude_if=lambda value: value is None)
    condition: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("occurred_at", mode="before")
    @classmethod
    def occurred_at_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class NewFiredAlerts(BaseModel):
    total: int = Field(description="基準の id より後の発火の行の数")
    items: list[NewFiredAlertRow] = Field(description="新しい順の先頭の行")


class NewRedAlarmRow(BaseModel):
    """基準の時刻より後に初めて見えた、開いている重大のアラームの区間。"""

    id: uuid.UUID
    vcenter_id: uuid.UUID
    alarm_name: str
    entity_name: str
    entity_moid: str
    triggered_at: datetime
    first_seen_at: datetime

    @field_validator("triggered_at", "first_seen_at", mode="before")
    @classmethod
    def times_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class NewRedAlarmMark(BaseModel):
    """新しい重大アラームの区間の id と、初めて見た時刻。"""

    id: uuid.UUID
    first_seen_at: datetime

    @field_validator("first_seen_at", mode="before")
    @classmethod
    def seen_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class NewRedAlarms(BaseModel):
    total: int
    items: list[NewRedAlarmRow]
    marks: list[NewRedAlarmMark] = Field(
        default_factory=list,
        description="当てはまる区間の id と初めて見た時刻を、新しい順に 500 件まで（items より多い）。"
        "画面が遡った幅の中で見た区間を id で除くのに使う",
    )


class DashboardAttention(BaseModel):
    """タブのアテンションドット用の軽量サマリ（カウントのみ）。

    新しいアラートの知らせ（Issue #556）のため、最新の発火の id と最新のアラームの時刻も返す。
    基準（``fired_after_id``〔と任意の ``fired_after_at``〕・``red_alarms_after``）を渡したときだけ、それより後の行を返す。
    """

    notable_events_last_24h: int = Field(
        description="直近24h の要注意イベント件数（notable_score >= 40）"
    )
    firing_alerts: int = Field(description="有効なルールで現在 firing 状態のアラート数")
    latest_fired_history_id: int | None = Field(
        default=None, description="通知履歴の発火の行（再通知の間隔の中で知らせなかった行と、Webhook にだけ伝えた行を除く）の最大の id（行が無ければ null）"
    )
    latest_alarm_seen_at: datetime | None = Field(
        default=None, description="アラームの区間を初めて見た時刻の最大（アプリの時計。区間が無ければ null）"
    )
    latest_fired_occurred_at: datetime | None = Field(
        default=None,
        description="通知履歴の発火の行の発火の時刻の最大（アプリの時計。行が無ければ null）。"
        "``fired_after_at`` に渡すと、消した行の id が使い回されたときも新しい発火を数える",
    )
    new_fired: NewFiredAlerts | None = None
    new_red_alarms: NewRedAlarms | None = None

    @field_validator("latest_alarm_seen_at", "latest_fired_occurred_at", mode="before")
    @classmethod
    def latest_alarm_seen_at_to_utc(cls, v: object) -> datetime | None:
        return None if v is None else _normalize_to_utc(v)


class DashboardSummary(BaseModel):
    vcenter_count: int
    events_last_24h: int
    notable_events_last_24h: int
    events_last_24h_hourly: list[int] = Field(
        default_factory=list,
        description="直近24h の時間別イベント件数（スパークライン用、24 要素・先頭が最古）",
    )
    notable_events_last_24h_hourly: list[int] = Field(
        default_factory=list,
        description="直近24h の時間別要注意イベント件数（notable_score >= 40、24 要素・先頭が最古）",
    )
    top_notable_events: list[EventRead]
    high_cpu_hosts: list[HighCpuHostRow]
    high_mem_hosts: list[HighMemHostRow]
    top_event_types_24h: list[EventTypeCountRow]


class DashboardFiringAlertRow(BaseModel):
    """発火中のアラート 1 件（概要の「対処が必要なもの」）。対象は通知履歴と同じ規則で解決する。"""

    rule_id: int
    rule_name: str
    rule_type: str
    alert_level: str = Field(description="critical / error / warning")
    context_key: str
    fired_at: datetime
    vcenter_id: uuid.UUID | None = Field(description="イベントの種別だけを鍵にする event_score のアラートは vCenter にまたがるので null")
    vcenter_name: str | None
    entity_moid: str | None
    entity_name: str | None
    # 共通の対象の鍵（Issue #573 の PR F の ``grouping: "shared"``）のときだけ入る。そのとき entity_moid・entity_name は
    # null。scope_kind は cluster / device、scope_value はクラスタの moid かデバイス ID、scope_name は表示名。
    scope_kind: Literal["cluster", "device"] | None = None
    scope_value: str | None = None
    scope_name: str | None = None
    # 対象を列に持つ行（Issue #576）だけに入る。target_label は通知に出した表記、condition はイベントの種別か条件の ID、
    # stage は段。値の無い行では、応答にキーごと入れない（今の種類の応答を変えないため）。
    target_label: str | None = Field(default=None, exclude_if=lambda value: value is None)
    condition: str | None = Field(default=None, exclude_if=lambda value: value is None)
    stage: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("fired_at", mode="before")
    @classmethod
    def fired_at_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class DashboardFiringAlerts(BaseModel):
    total: int = Field(description="有効なルールで発火中のアラートの数（/api/dashboard/attention の firing_alerts と同じ）")
    enabled_rule_count: int = Field(description="有効なアラートルールの数。0 のときは何も確かめていない")
    items: list[DashboardFiringAlertRow] = Field(description="重大度の高い順、同じ重大度では新しい順の先頭 3 件")


class DashboardDetectedPatternGroupSummary(BaseModel):
    """行がまとまり（Issue #573）のときの要約。2 台以上のホストの同じパターンの検知を、共通の対象でまとめたもの。"""

    scope_kind: Literal["cluster", "device"]
    scope_moid: str | None = Field(default=None, description="クラスタの moid（scope_kind が cluster のとき）")
    scope_name: str | None = Field(default=None, description="クラスタの名前（scope_kind が cluster のとき）")
    device_id: str | None = Field(default=None, description="デバイス ID（scope_kind が device のとき）")
    host_count: int = Field(ge=2, description="相異なるホストの数")
    first_utc: datetime = Field(description="メンバーの最初の時刻の最小")
    last_utc: datetime = Field(description="メンバーの最後の時刻の最大")
    event_count: int = Field(description="メンバーのイベントの件数の合計")

    @field_validator("first_utc", "last_utc", mode="before")
    @classmethod
    def times_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class DashboardDetectedPatternRow(BaseModel):
    """直近 24 時間に検知した障害パターン 1 行。単独の検知か、まとまり（``group`` がある）。

    まとまりの行でも、検知の項目（``entity_moid`` など）には代表のメンバーの値を入れる（古い画面のため）。
    """

    pattern_id: str
    title: str
    level: str = Field(description="critical / error / warning")
    vcenter_id: uuid.UUID
    vcenter_name: str | None
    entity_moid: str
    entity_name: str | None
    entity_type: str | None
    first_utc: datetime
    last_utc: datetime
    event_count: int
    device_id: str | None = None
    group: DashboardDetectedPatternGroupSummary | None = Field(
        default=None, description="行がまとまりのときの要約（Issue #573 の PR D）。単独の検知なら None",
    )

    @field_validator("first_utc", "last_utc", mode="before")
    @classmethod
    def times_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class DashboardDetectedPatterns(BaseModel):
    total: int = Field(description="直近 24 時間に検知した数（全 vCenter。ホストごとの検知で数える）")
    rows_total: int | None = Field(
        default=None, description="まとまりを 1 件と数えた行の数（Issue #573 の PR D）。items はこの行の先頭 3 件",
    )
    pattern_count: int = Field(description="判定に使った組み込みのパターンの数")
    omitted_patterns: list[str] = Field(description="行数の上限を超えて判定を省いたパターンの ID")
    evaluated_at: datetime = Field(description="判定した時刻。短い間は同じ判定を返す")
    items: list[DashboardDetectedPatternRow] = Field(description="レベルの高い順、新しい順の先頭 3 行（まとまりは 1 行）")

    @field_validator("evaluated_at", mode="before")
    @classmethod
    def evaluated_at_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)
