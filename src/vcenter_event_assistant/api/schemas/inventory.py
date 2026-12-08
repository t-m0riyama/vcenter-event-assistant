"""インベントリの影響範囲・構成の差分・収集状態の応答。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, JsonValue, field_validator

from vcenter_event_assistant.api.schemas.base import _normalize_to_utc

ImpactStatus = Literal[
    "unsupported_type",
    "not_recorded",
    "unknown_target",
    "absent_at_time",
    "stale",
    "ok",
]
ImpactRelation = Literal["cluster", "hosts", "vms", "datastores", "networks"]


class InventoryTarget(BaseModel):
    moid: str
    entity_type: str | None
    name: str


class InventoryImpactItem(InventoryTarget):
    removed: bool


class InventoryImpactGroup(BaseModel):
    relation: ImpactRelation
    items: list[InventoryImpactItem]
    total: int


class InventoryChange(BaseModel):
    kind: str
    other: InventoryTarget
    at: datetime
    action: Literal["opened", "closed"]


class InventoryChanges(BaseModel):
    items: list[InventoryChange]
    total: int


class InventoryImpactResponse(BaseModel):
    target: InventoryTarget
    at: datetime
    status: ImpactStatus
    recorded_since: datetime | None
    last_success_at: datetime | None
    observed_before: datetime | None
    observed_after: datetime | None
    groups: list[InventoryImpactGroup]
    changes: InventoryChanges | None = None


class HostMetricPeak(BaseModel):
    metric_key: str
    peak_value: float
    peak_at_utc: datetime


class TopVm(BaseModel):
    vm_moid: str
    name: str
    peak_value: float
    peak_at_utc: datetime
    points: int


class TopVmMetric(BaseModel):
    metric_key: str
    vms: list[TopVm]


class InventoryTopVmsResponse(BaseModel):
    host_moid: str
    is_host: bool
    host_peaks: list[HostMetricPeak]
    metrics: list[TopVmMetric]


class IncidentTimelineConfigDiff(BaseModel):
    id: int
    # 既に保存したスナップショットの差分には対象が含まれない。
    vcenter_id: UUID | None = None
    entity_moid: str | None = None
    entity_name: str | None = None
    category: str
    category_label: str
    element: str | None
    element_label: str | None
    attribute: str | None
    attribute_label: str | None
    old_value: JsonValue
    new_value: JsonValue
    truncated: bool
    changed_after: datetime
    observed_at: datetime


class InventoryConfigDiffResponse(BaseModel):
    target: InventoryTarget
    status: Literal["disabled", "not_recorded", "ok"]
    first_success_at: datetime | None
    recorded_since: datetime | None
    last_success_at: datetime | None
    items: list[IncidentTimelineConfigDiff]
    total: int


class InventoryVCenterStatus(BaseModel):
    vcenter_id: UUID
    vcenter_name: str
    is_enabled: bool
    first_success_at: datetime | None = None
    last_started_at: datetime | None = None
    last_success_at: datetime | None = None
    last_failure_at: datetime | None = None
    last_error: str | None = None
    last_warning: str | None = None
    last_warning_at: datetime | None = None
    object_count: int | None = None
    relation_count: int | None = None
    config_first_success_at: datetime | None = None
    config_last_started_at: datetime | None = None
    config_last_success_at: datetime | None = None
    config_last_failure_at: datetime | None = None
    config_last_error: str | None = None
    config_last_warning: str | None = None
    config_last_warning_at: datetime | None = None
    config_object_count: int | None = None
    config_deferred_count: int | None = None
    state_first_success_at: datetime | None = None
    state_last_started_at: datetime | None = None
    state_last_success_at: datetime | None = None
    state_last_failure_at: datetime | None = None
    state_last_error: str | None = None
    state_last_warning: str | None = None
    state_last_warning_at: datetime | None = None
    state_object_count: int | None = None

    @field_validator(
        "first_success_at",
        "last_started_at",
        "last_success_at",
        "last_failure_at",
        "last_warning_at",
        "config_first_success_at",
        "config_last_started_at",
        "config_last_success_at",
        "config_last_failure_at",
        "config_last_warning_at",
        "state_first_success_at",
        "state_last_started_at",
        "state_last_success_at",
        "state_last_failure_at",
        "state_last_warning_at",
        mode="before",
    )
    @classmethod
    def datetimes_to_utc(cls, value: object) -> datetime | None:
        return None if value is None else _normalize_to_utc(value)


class InventoryStatusResponse(BaseModel):
    enabled: bool
    config_enabled: bool
    state_enabled: bool
    interval_seconds: int
    timeout_seconds: int
    vcenters: list[InventoryVCenterStatus]


class EntityStateRecording(BaseModel):
    """状態の収集の記録（Issue #564）。失敗中かは last_success_at と last_failure_at で判断する。"""

    status: Literal["disabled", "not_recorded", "ok"]
    first_success_at: datetime | None
    # 最後に成功した観測の読み始め。各行の verified_at がこれより前なら持ち越した値。
    last_started_at: datetime | None
    last_success_at: datetime | None
    last_failure_at: datetime | None
    last_error: str | None
    last_warning: str | None
    last_warning_at: datetime | None


class EntityStateItem(BaseModel):
    key: str
    key_label: str
    element: str
    value: JsonValue
    truncated: bool
    verified_at: datetime
    carried_over: bool


class EntityStatesResponse(EntityStateRecording):
    target: InventoryTarget
    items: list[EntityStateItem]


class EntityStateChangeItem(BaseModel):
    id: int
    vcenter_id: UUID
    entity_moid: str
    entity_type: str
    entity_name: str
    key: str
    key_label: str
    element: str
    kind: Literal["change", "reboot", "removed", "summary"]
    old_value: JsonValue
    new_value: JsonValue
    truncated: bool
    # 再起動の時刻（ホストの時計）。changed_after・observed_at はアプリの時計。
    occurred_at: datetime | None
    changed_after: datetime
    observed_at: datetime


class EntityStateChangesResponse(EntityStateRecording):
    target: InventoryTarget
    recorded_since: datetime | None
    items: list[EntityStateChangeItem]
    total: int
    next_cursor: str | None


AttentionReason = Literal["tools_not_running", "tools_not_installed", "heartbeat_red", "snapshot_old"]


class VmAttentionItem(BaseModel):
    vcenter_id: UUID
    entity_moid: str
    entity_name: str
    reasons: list[AttentionReason]
    power_state: str | None
    tools_running: str | None
    tools_version: str | None
    heartbeat_status: str | None
    snapshot_count: int | None
    snapshot_oldest_created_at: str | None
    # VM の 4 キーのうち最も古い verified_at。
    verified_at: datetime
    carried_over: bool


class VmAttentionResponse(EntityStateRecording):
    snapshot_age_days: int
    # 理由ごとの VM の数（reason で絞る前）。
    counts: dict[AttentionReason, int]
    items: list[VmAttentionItem]
    total: int
    next_cursor: str | None


# 要注意のホストの理由（Issue #565）。並びは画面と API の表示の順。センサー（Issue #561）などの
# ホストの理由は、この列挙に足す。証明書・ライセンスの期限（Issue #565 の 2 つ目の PR）は vCenter 単位の
# 対象なので、ここには足さず別の一覧（案: GET /api/inventory/attention/expirations）にする。
HostAttentionReason = Literal["time_skew", "ntp_no_servers", "ntp_not_running"]


class HostAttentionItem(BaseModel):
    vcenter_id: UUID
    entity_moid: str
    entity_name: str
    reasons: list[HostAttentionReason]
    # host.time の記録した値（読めていないホストは None）。差は正ならホストが進んでいる。
    skew_seconds: float | None
    # 判定に使ったしきい値（読んだときの INVENTORY_STATE_TIME_SKEW_SECONDS）と、その結果。
    threshold_seconds: int | None
    time_exceeds: bool | None
    # host.ntp の記録した値。サーバーは構成の差分と同じく、viewer 以上の API にだけ返す（LLM には渡さない）。
    ntp_protocol: str | None
    ntp_servers: list[str] | None
    ntp_server_count: int | None
    ntp_running: bool | None
    ntp_policy: str | None
    ptp_running: bool | None
    # host.time と host.ntp のうち最も古い verified_at。
    verified_at: datetime
    carried_over: bool


class HostAttentionResponse(EntityStateRecording):
    # 今の設定（INVENTORY_STATE_TIME_SKEW_SECONDS）。判定は記録した exceeds で行う。
    time_skew_seconds: int
    # 理由ごとのホストの数（reason で絞る前）。
    counts: dict[HostAttentionReason, int]
    items: list[HostAttentionItem]
    total: int
    next_cursor: str | None
