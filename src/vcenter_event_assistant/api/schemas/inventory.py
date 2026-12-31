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


ImpactLunStatus = Literal["ok", "stale", "not_recorded"]


class InventoryImpactLun(BaseModel):
    """データストアに載っている LUN（デバイス）の 1 件。画面では絞り込みにもリンクにもしない。"""

    # 保存した要素（修飾なしはデバイス ID、ホストで区別するデバイスは「ホストの moid/デバイス ID」）。一覧の鍵に使う。
    element: str
    device_id: str
    # ホストで修飾した要素だけ（ローカルのデバイスとは限らない）。名前が記録に無ければ moid を入れる。
    host_moid: str | None
    host_name: str | None


class InventoryImpactLuns(BaseModel):
    """影響範囲の LUN のグループ（Issue #562 の PR G）。

    ``groups`` には入れず、別の欄にする（古い画面の型は ``relation`` の値を固定しているため）。
    記録の始まり・状態は、データストアとデバイスの対応のジョブで決める。
    """

    status: ImpactLunStatus
    recorded_since: datetime | None
    last_success_at: datetime | None
    items: list[InventoryImpactLun]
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
    # データストア・ホスト・VM が起点で、関係を読める状態のときだけ入れる（ほかと、対応の記録が無く記録もしない設定のときは欄ごと返さない）。
    luns: InventoryImpactLuns | None = None


# PDL の照会（Issue #562 の PR D、計画書 2.4）。
DeviceDatastoreStatus = Literal["ok", "stale", "not_recorded", "unknown_device", "host_required"]
DeviceVmStatus = Literal["ok", "stale", "not_recorded"]


class DeviceLookupDatastore(BaseModel):
    """その時点で、デバイスが載っているデータストア（対応の表の 1 行）。"""

    moid: str
    name: str | None
    # shared: 修飾なしの要素に当たった。local: ホストで修飾した要素に当たった。
    scope: Literal["shared", "local"]
    valid_from: datetime
    valid_to: datetime | None


class DeviceLookupVm(BaseModel):
    moid: str
    name: str | None


class DeviceLookupVms(BaseModel):
    items: list[DeviceLookupVm]
    total: int


class DeviceLookupResponse(BaseModel):
    vcenter_id: UUID
    # 照会に使ったデバイス ID（小文字にし、末尾の区画の番号を外したもの）。
    device_id: str
    host_moid: str | None
    at: datetime
    datastore_status: DeviceDatastoreStatus
    datastores_recorded_since: datetime | None
    # 対応のジョブの最後の成功（mapping_last_success_at）。at がこれ＋間隔の 2 倍より後なら stale。
    datastores_last_success_at: datetime | None
    datastores: list[DeviceLookupDatastore]
    vm_status: DeviceVmStatus
    vms_recorded_since: datetime | None
    vms: DeviceLookupVms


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
    # どの記録の状態か。dvs は分散スイッチと分散ポートグループ（Issue #567。別に読むので、成否も別に持つ）。
    source: Literal["config", "dvs"]
    status: Literal["disabled", "not_recorded", "ok"]
    # 無効にしている設定の名前（環境変数の名前）。vCenter の接続なら vcenter。
    disabled_by: str | None
    first_success_at: datetime | None
    recorded_since: datetime | None
    last_success_at: datetime | None
    # last_success_at より新しければ、前回の値のまま。
    last_failure_at: datetime | None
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
    # 分散スイッチの構成（Issue #567）。has_targets が false なら、読む対象が無いので読んでいない。
    config_dvs_has_targets: bool | None = None
    config_dvs_first_success_at: datetime | None = None
    config_dvs_last_started_at: datetime | None = None
    config_dvs_last_success_at: datetime | None = None
    config_dvs_last_failure_at: datetime | None = None
    config_dvs_last_error: str | None = None
    config_dvs_last_warning: str | None = None
    config_dvs_last_warning_at: datetime | None = None
    config_dvs_object_count: int | None = None
    state_first_success_at: datetime | None = None
    state_last_started_at: datetime | None = None
    state_last_success_at: datetime | None = None
    state_last_failure_at: datetime | None = None
    state_last_error: str | None = None
    state_last_warning: str | None = None
    state_last_warning_at: datetime | None = None
    state_object_count: int | None = None
    # 物理 NIC のリンクの読み取り（Issue #567）。
    state_pnic_first_success_at: datetime | None = None
    state_pnic_last_started_at: datetime | None = None
    state_pnic_last_success_at: datetime | None = None
    state_pnic_last_failure_at: datetime | None = None
    state_pnic_last_error: str | None = None
    state_pnic_last_warning: str | None = None
    state_pnic_last_warning_at: datetime | None = None
    state_pnic_object_count: int | None = None
    # ホストごとのマウントの状態のジョブ（Issue #562 の PR E1）。
    mount_first_success_at: datetime | None = None
    mount_last_started_at: datetime | None = None
    mount_last_success_at: datetime | None = None
    mount_last_failure_at: datetime | None = None
    mount_last_error: str | None = None
    mount_last_warning: str | None = None
    mount_last_warning_at: datetime | None = None
    mount_object_count: int | None = None
    # データストアと LUN の対応・NFS の接続先のジョブ（Issue #562 の PR C）。
    mapping_first_success_at: datetime | None = None
    mapping_last_started_at: datetime | None = None
    mapping_last_success_at: datetime | None = None
    mapping_last_failure_at: datetime | None = None
    mapping_last_error: str | None = None
    mapping_last_warning: str | None = None
    mapping_last_warning_at: datetime | None = None
    mapping_object_count: int | None = None
    # LUN とパスのジョブ（Issue #562 の PR E2a）。ホストごとの full の時刻は返さない。
    paths_first_success_at: datetime | None = None
    paths_last_started_at: datetime | None = None
    paths_last_success_at: datetime | None = None
    paths_last_failure_at: datetime | None = None
    paths_last_error: str | None = None
    paths_last_warning: str | None = None
    paths_last_warning_at: datetime | None = None
    paths_object_count: int | None = None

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
        "config_dvs_first_success_at",
        "config_dvs_last_started_at",
        "config_dvs_last_success_at",
        "config_dvs_last_failure_at",
        "config_dvs_last_warning_at",
        "state_first_success_at",
        "state_last_started_at",
        "state_last_success_at",
        "state_last_failure_at",
        "state_last_warning_at",
        "state_pnic_first_success_at",
        "state_pnic_last_started_at",
        "state_pnic_last_success_at",
        "state_pnic_last_failure_at",
        "state_pnic_last_warning_at",
        "mount_first_success_at",
        "mount_last_started_at",
        "mount_last_success_at",
        "mount_last_failure_at",
        "mount_last_warning_at",
        "mapping_first_success_at",
        "mapping_last_started_at",
        "mapping_last_success_at",
        "mapping_last_failure_at",
        "mapping_last_warning_at",
        "paths_first_success_at",
        "paths_last_started_at",
        "paths_last_success_at",
        "paths_last_failure_at",
        "paths_last_warning_at",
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
    # 物理 NIC のリンクの記録（Issue #567）の有効。既定で無効。
    pnic_enabled: bool = False
    # 分散スイッチの構成の記録（Issue #567）の有効。既定で無効。
    dvs_enabled: bool = False
    # マウントの状態のジョブ（Issue #562 の PR E1）の有効と間隔。
    mount_enabled: bool = False
    mount_interval_seconds: int = 300
    # データストアと LUN の対応のジョブ（Issue #562 の PR C）の有効と間隔。
    mapping_enabled: bool = False
    mapping_interval_seconds: int = 3600
    # LUN とパスのジョブ（Issue #562 の PR E2a）の有効と間隔。既定で無効。
    paths_enabled: bool = False
    paths_interval_seconds: int = 300
    paths_full_interval_seconds: int = 3600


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
# mount_inaccessible は、マウントしていて届かないデータストアがある（Issue #562 の PR F1a。storage.mount）。
HostAttentionReason = Literal["time_skew", "ntp_no_servers", "ntp_not_running", "mount_inaccessible"]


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
    # マウントしていて届かない（mounted が真で accessible が偽）データストアの数。名前は入れない。
    inaccessible_mount_count: int = 0
    # host.time・host.ntp と、届かないマウントの行のうち最も古い verified_at。持ち越しは、マウントの行は
    # マウントのジョブの記録（mount_last_started_at）で判定する。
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


class StorageMountItem(BaseModel):
    """ホストごとのマウントの今の状態（``storage.mount`` の 1 行。Issue #562 の PR F1a）。"""

    host_moid: str
    host_name: str
    datastore_moid: str
    # 関係の記録に無いデータストアは moid。
    datastore_name: str
    datastore_type: str | None
    mounted: bool | None
    accessible: bool | None
    inaccessible_reason: str | None
    verified_at: datetime
    carried_over: bool


class StorageMountChangeItem(BaseModel):
    id: int
    host_moid: str
    host_name: str
    datastore_moid: str
    datastore_name: str
    kind: Literal["change", "reboot", "removed", "summary"]
    old_value: JsonValue
    new_value: JsonValue
    truncated: bool
    changed_after: datetime
    observed_at: datetime


class StorageMountsResponse(EntityStateRecording):
    """ホストかデータストアのマウント（今の状態と期間中の変化）。収集の状態はマウントのジョブの記録。"""

    target: InventoryTarget
    recorded_since: datetime | None
    # ホストが起点ならデータストアの名前の順、データストアが起点ならホストの名前の順に、最大 200 件。
    mounts: list[StorageMountItem]
    mounts_total: int
    # 新しい順（observed_at の降順、同じ時刻は id の降順）に最大 200 件。
    changes: list[StorageMountChangeItem]
    changes_total: int


class StoragePathLun(BaseModel):
    """ホストの LUN の今の値（``storage.lun`` の 1 行）と、そのパスの状態ごとの本数（Issue #562 の PR F2）。"""

    device_id: str
    # ホストで修飾した要素（naa.・eui. でないか、ホストがローカルと報告したデバイス）。
    host_scoped: bool
    operational: list[str] | None
    policy: str | None
    path_count: int | None
    # このホストのパスの行を、値の lun で LUN に当てて状態ごとに数えたもの。
    path_states: dict[str, int]
    verified_at: datetime


class StoragePathChangeItem(BaseModel):
    """パスか LUN の変化 1 件。値は状態の項目だけに絞る（パスの名前・接続先は入れない）。"""

    id: int
    # ``storage.path`` の変化は path、``storage.lun`` の変化は lun。
    key: Literal["path", "lun"]
    kind: Literal["change", "reboot", "removed", "summary"]
    # vmhbaN:CN:TN:LN の形（path_name_shape が runtime）の名前だけ。ほかの形（IQN・WWN を含みうる）は None。
    path_name: str | None
    # パスのアダプター（vmhbaN の形だけ）。
    adapter: str | None
    device_id: str | None
    host_scoped: bool
    # パスは {"state"}、LUN は {"operational", "policy", "path_count"}、要約は {"removed"}。切り詰めた値は None。
    old_value: JsonValue
    new_value: JsonValue
    truncated: bool
    changed_after: datetime
    observed_at: datetime


StoragePathFullStatus = Literal["ok", "delayed", "skipped", "not_read"]


class StoragePathsResponse(EntityStateRecording):
    """ホストのパスと LUN（今の値と期間中の変化）。収集の状態は LUN とパスのジョブの記録（paths_*）。"""

    target: InventoryTarget
    recorded_since: datetime | None
    full_interval_seconds: int
    # このホストの LUN とパスの一覧（full）を最後に読み始めた時刻（paths_full_read_at）。
    full_read_at: datetime | None
    # ok / delayed（full の間隔とジョブの間隔の和より古い）/ skipped（行があるのに full の時刻が無い。
    # 接続中でメンテナンスモードでないと確かめられなかったホスト）/ not_read（行も full の時刻も無い）。
    full_status: StoragePathFullStatus
    # パスの状態を最後に確かめた時刻（パスの行の verified_at の最新。light はパスの状態だけを確かめる）。
    paths_verified_at: datetime | None
    # デバイス ID の順に最大 200 件。
    luns: list[StoragePathLun]
    luns_total: int
    paths_total: int
    # 今の行のうち、名前の形が runtime でないパスの本数（名前は返さない）。
    hidden_path_names: int
    # 新しい順（observed_at の降順、同じ時刻は id の降順）に最大 200 件。
    changes: list[StoragePathChangeItem]
    changes_total: int
    # changes のうち、名前を返さなかったパスの変化の数。
    hidden_change_names: int
    # 今の LUN の行のうち、デバイス ID の形でないため返さなかった数（luns_total には入れない）。
    hidden_luns: int
    # changes のうち、デバイス ID の形でないため device_id を返さなかった変化の数。
    hidden_change_devices: int
    # 一度に消えた要素がこの数を超えると、要約の 1 行（kind が summary）にまとめる。
    summary_over: int


# 証明書とライセンスの期限（Issue #565 の 2 つ目。計画書 3.9）。
ExpirationKind = Literal["host_certificate", "license", "vcenter_certificate"]
ExpirationState = Literal["expiring", "expired"]


class ExpirationItem(BaseModel):
    kind: ExpirationKind
    # 要求の時刻で判定した結果（保存した値ではない）。
    state: ExpirationState
    vcenter_id: UUID
    vcenter_name: str
    # ホストの証明書はホストの moid、ライセンスと vCenter の証明書は ServiceInstance。
    entity_moid: str
    entity_type: str
    # ServiceInstance の行は vCenter の名前。
    entity_name: str
    # ライセンスは割り当て先の entityId（vCenter は instanceUuid、ホスト・クラスタは moid）。ほかは空。
    element: str
    # 期限。ホストの証明書で notAfter が無く、vCenter の status が expired・expiring のときだけ null
    # （期限は不明。state は vCenter の判定を使い、期限のある項目より前に並べる）。
    expires_at: datetime | None
    # 期限までの日数（24 時間の区切りで切り捨て。切れた後は負）。expires_at が null なら null。
    days_left: int | None
    # ホストの証明書の、vCenter が判定した status（読んだときの値）。一覧に入れるかの判定には、
    # notAfter が無いときのほかは使わない（判定は notAfter と警告の日数で行う）。
    certificate_status: str | None
    license_name: str | None
    edition_key: str | None
    evaluation: bool | None
    assignee_kind: str | None
    assignee_name: str | None
    verified_at: datetime
    carried_over: bool


class ExpirationRecording(EntityStateRecording):
    vcenter_id: UUID
    vcenter_name: str


class ExpirationsResponse(BaseModel):
    # 判定に使った日数（days を渡さなければ INVENTORY_STATE_EXPIRY_WARN_DAYS）。
    warn_days: int
    # INVENTORY_STATE_EXPIRY_ENABLED。無効の間は記録した値を返し続ける（読まないだけ）。
    expiry_enabled: bool
    # 判定に使った時刻。
    evaluated_at: datetime
    # 種類ごとの件数（kind で絞る前。vcenter_id と days は当てた後）。
    counts: dict[ExpirationKind, int]
    # 状態ごとの件数（counts と同じく kind で絞る前）。
    state_counts: dict[ExpirationState, int]
    items: list[ExpirationItem]
    # kind で絞った後の件数（items のページをまたいだ合計）。
    total: int
    next_cursor: str | None
    # 対象の vCenter ごとの収集の記録（名前の順）。
    vcenters: list[ExpirationRecording]
