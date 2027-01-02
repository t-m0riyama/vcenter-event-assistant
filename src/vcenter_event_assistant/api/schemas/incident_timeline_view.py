"""タイムライン画面専用 API（``POST /api/incident-timeline/view``）のスキーマ。

チャットの LLM 用集計（``IncidentTimelineBuildRequest`` 系）とは別物で、個々の出来事と
それを辿るための参照（``ref``）を返す。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from vcenter_event_assistant.api.schemas.base import UtcDateTime, to_utc_or_value_error
from vcenter_event_assistant.api.schemas.alarms import AlarmIntervalItem, AlarmObservation
from vcenter_event_assistant.api.schemas.inventory import (
    IncidentTimelineConfigDiff,
    InventoryImpactResponse,
    InventoryTopVmsResponse,
)
from vcenter_event_assistant.services.event_patterns.definitions import PatternLevel, PatternSubject

TimelineSource = Literal["event", "alert", "metric", "log"]
TimelineLevel = Literal["critical", "error", "warning", "info"]

_ALL_SOURCES: tuple[TimelineSource, ...] = ("event", "alert", "metric", "log")
# IncidentTimelineBuildRequest と同じ上限。
_MAX_SPAN = timedelta(days=90)


def _default_sources() -> list[TimelineSource]:
    return list(_ALL_SOURCES)


def normalize_time_span(from_time: datetime, to_time: datetime) -> tuple[datetime, datetime]:
    """期間の from/to を UTC に揃えて検証し、揃えた組を返す（from が to より前で、幅が 90 日以内）。

    タイムゾーンの無い値は UTC とみなす。満たさなければ ``ValueError`` を投げる。
    """
    try:
        ft = to_utc_or_value_error(from_time)
        tt = to_utc_or_value_error(to_time)
    except ValueError as exc:
        # model_validator から呼ぶのでエラーの loc は ["body"] になる。どの項目かを文言で示す。
        raise ValueError("from and to must be within the supported datetime range in UTC") from exc
    if ft >= tt:
        raise ValueError("from must be before to")
    if tt - ft > _MAX_SPAN:
        raise ValueError("time range must not exceed 90 days")
    return ft, tt


class IncidentTimelineViewRequest(BaseModel):
    """タイムライン表示用リクエスト。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    from_time: datetime = Field(alias="from")
    to_time: datetime = Field(alias="to")
    vcenter_id: uuid.UUID | None = None
    entity: str | None = Field(
        default=None,
        max_length=1024,
        description="対象名の部分一致（大文字小文字を区別しない）。moid 指定時は moid の無い行の対象名（完全一致）",
    )
    entity_moid: str | None = Field(default=None, max_length=256, description="対象の moid（vcenter_id が必要）")
    anchor_time: UtcDateTime | None = Field(default=None, alias="anchor")
    min_score: int = Field(default=1, ge=0, le=100)
    sources: list[TimelineSource] = Field(default_factory=_default_sources, min_length=1)
    metric_threshold_cpu_pct: float = Field(default=80.0, ge=0, le=100)
    metric_threshold_memory_pct: float = Field(default=85.0, ge=0, le=100)
    metric_threshold_disk_pct: float = Field(
        default=75.0,
        ge=0,
        le=100,
        description=(
            "互換のために受け取るが使わない。ディスク系の指標は値が KB/s（host.disk.usage_kbps は vSphere の "
            "disk.usage.average で単位は KBps）なので、% の閾値を当てられない。"
        ),
    )
    metric_threshold_network_pct: float = Field(
        default=75.0,
        ge=0,
        le=100,
        description=(
            "互換のために受け取るが使わない。ネットワーク系の指標は値が KB/s なので、% の閾値を当てられない。"
        ),
    )
    item_limit: int = Field(default=500, ge=1, le=1000)

    @field_validator("entity", "entity_moid", mode="before")
    @classmethod
    def _normalize_entity(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("sources")
    @classmethod
    def _dedupe_sources(cls, value: list[TimelineSource]) -> list[TimelineSource]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_time_span(self) -> IncidentTimelineViewRequest:
        if self.entity_moid is not None and self.vcenter_id is None:
            raise ValueError("vcenter_id is required when entity_moid is specified")
        self.from_time, self.to_time = normalize_time_span(self.from_time, self.to_time)
        return self


class IncidentTimelineSavedViewRequest(BaseModel):
    """保存済みスナップショットの ``view_request`` を応答に載せるための読み取り用モデル。

    保存時は ``IncidentTimelineViewRequest`` で厳しく検証するが、読むときは将来の項目の増減や
    範囲の検査の変更で結果ごと読めなくならないよう、未知の項目を無視し、範囲などの検査をしない。
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    from_time: datetime = Field(alias="from")
    to_time: datetime = Field(alias="to")
    vcenter_id: uuid.UUID | None = None
    entity: str | None = None
    entity_moid: str | None = None
    anchor_time: datetime | None = Field(default=None, alias="anchor")
    min_score: int | None = None
    sources: list[str] | None = None
    metric_threshold_cpu_pct: float | None = None
    metric_threshold_memory_pct: float | None = None
    metric_threshold_disk_pct: float | None = None
    metric_threshold_network_pct: float | None = None
    item_limit: int | None = None


class IncidentTimelineItemRef(BaseModel):
    """元レコードへの参照。種別に当てはまらない項目は None。"""

    event_id: int | None = None
    event_type: str | None = None
    alert_history_id: int | None = None
    alert_rule_id: int | None = None
    alert_rule_name: str | None = None
    alert_rule_type: str | None = None
    alert_state: str | None = None
    metric_key: str | None = None
    entity_moid: str | None = None
    # 障害パターンの共通の対象の鍵（Issue #573 の PR F）のアラートの行でだけ入る。そのとき entity_moid は None。
    scope_kind: Literal["cluster", "device"] | None = None
    scope_value: str | None = None
    log_id: int | None = None
    # ログの行（kind="log"）でだけ入る（Issue #569）。この項目より前に保存した結果には無い。
    log_host: str | None = Field(default=None, description="ログを集めたホストの、接続先の表記")
    log_kind: str | None = Field(default=None, description="ログの種類")
    log_link_unused: bool | None = Field(
        default=None,
        description="ホストの対応はあるが、確かめ直すまで使わない表記のログなら真。名前が同じでも、moid のある対象のログとはみなさない",
    )
    # 以下はメトリクスの超過区間（kind="metric"）の行でだけ入る。
    threshold_pct: float | None = Field(default=None, description="当てた閾値（%）")
    peak_value: float | None = Field(default=None, description="期間内の区間のピーク値（%）")
    peak_at_utc: datetime | None = Field(default=None, description="ピークのサンプルの時刻（同じ値なら早いほう）")
    sample_count: int | None = Field(default=None, description="期間内の区間のサンプル数")
    continues_from_before: bool | None = Field(
        default=None, description="期間の開始前から超過が続いているか"
    )
    continues_after: bool | None = Field(
        default=None,
        description=(
            "期間の終わりでも超過が続いているか。系列の期間内の最後のサンプルが閾値以上で、期間の終わり"
            "（to が未来なら現在時刻）から区間をつなぐ間隔の上限以内にあるとき真。期間の後ろのサンプルは読まない"
        ),
    )


class IncidentTimelineViewItem(BaseModel):
    """出来事の一覧の 1 行（個別の出来事、または連続する同種のまとまり）。"""

    id: str = Field(description="レスポンス内で一意（例: event:123, alert:45）")
    kind: TimelineSource
    timestamp_utc: datetime
    end_utc: datetime | None = None
    level: TimelineLevel
    title: str
    detail: str | None = None
    entity_name: str | None = None
    entity_type: str | None = None
    vcenter_id: uuid.UUID | None = None
    vcenter_name: str | None = None
    score: int | None = None
    count: int = Field(default=1, ge=1)
    ref: IncidentTimelineItemRef = Field(default_factory=IncidentTimelineItemRef)
    config_change_kind: str | None = None
    entity_match: Literal["primary", "related", "member"] | None = Field(
        default=None,
        description=(
            "moid で絞ったときのイベントの行だけに入る。primary は主な対象（moid が無い古い行は名前）として一致、"
            "related は主な対象ではなく、関連する対象（子の表 event_entities）として一致。"
            "member はアラームの手掛かりの配下の最初の兆候（member_first_signal）だけに入り、アラームの対象の"
            "クラスタ・データセンターに所属するイベント（Issue #573 の PR E）。"
            "絞り込みが無いとき、名前だけで絞ったとき、イベント以外の行、保存済みの古い結果では None"
        ),
    )


class IncidentTimelineOverviewBucket(BaseModel):
    """俯瞰グラフ 1 本分の件数。"""

    bucket_start_utc: datetime
    event_total: int = Field(ge=0)
    event_notable: int = Field(ge=0)
    alert: int = Field(ge=0)
    metric_breach: int = Field(ge=0)
    log_error: int = Field(ge=0)


class IncidentTimelineTopEntity(BaseModel):
    """出来事の多い対象。vCenter ごとに moid または名前で数える。"""

    entity_name: str
    entity_moid: str | None = None
    entity_type: str | None = None
    vcenter_id: uuid.UUID | None = None
    vcenter_name: str | None = None
    item_count: int
    first_seen_utc: datetime


class IncidentTimelineNewEventType(BaseModel):
    event_type: str
    count: int
    first_seen_utc: datetime
    max_score: int
    member_count: int | None = Field(
        default=None,
        description=(
            "アラームの手掛かりで配下を含めたときだけ入る、count のうち配下の対象のイベントの件数（Issue #573 の PR E）。"
            "count と等しければ配下のイベントだけの種別。配下を含めないとき・タイムライン本体では None"
        ),
    )


class IncidentTimelineDetectionHistory(BaseModel):
    """同じパターン・対象の、今の検知より前の記録の回数（Issue #574 の PR B）。"""

    status: Literal["recorded", "not_recorded"] = Field(
        description="not_recorded は、記録のジョブを止めている・記録がまだ無い・ジョブが動いていない・記録の始まりより"
        "前の検知。このとき count は None で、0 回（初めて）とは読まない",
    )
    reason: Literal["disabled", "no_cursor", "stale", "before_recorded_since"] | None = Field(
        default=None,
        description="not_recorded の理由。disabled は記録のジョブを止めている（間隔 0）、no_cursor はこの vCenter の"
        "記録がまだ無いか、このパターンを今の条件でまだ記録していない、stale は記録の最後の回が間隔の 3 倍（15 分以上）より前、before_recorded_since は検知が"
        "記録の始まりより前に始まった。recorded のときは None",
    )
    count: int | None = Field(
        default=None, ge=0,
        description="recorded_since から今の検知の前（first_utc − 幅より前に終わった行）までの回数。まとまりは、"
        "同じ共通の対象で 2 台以上のまとまりとして記録された回数で、1 台だけで起きた回は数えない",
    )
    last_first_utc: datetime | None = Field(default=None, description="そのうち最も新しい 1 回分の始まり")
    last_last_utc: datetime | None = Field(default=None, description="そのうち最も新しい 1 回分の終わり")
    recorded_since: datetime | None = Field(
        default=None,
        description="回数を数えられる範囲の始まり。これより後に終わった検知はすべて記録した確かな下限（vCenter の"
        "始まりと、このパターンの始まりの遅いほう）と、保持期間の始まりの遅いほう",
    )
    window_days: int | None = Field(default=None, description="記録の保持期間（日）。0（消さない）なら None")


class IncidentTimelineDetectedPattern(BaseModel):
    pattern_id: str
    title: str
    description: str
    level: PatternLevel
    vcenter_id: uuid.UUID
    vcenter_name: str | None = None
    entity_moid: str
    entity_name: str | None = None
    entity_type: str | None = None
    first_utc: datetime
    last_utc: datetime
    event_count: int
    event_ids: list[int]
    subject: PatternSubject | None = None
    device_id: str | None = None
    history: IncidentTimelineDetectionHistory | None = Field(
        default=None,
        description="過去の回数（Issue #574 の PR B）。まとまりのメンバーと、前の結果では None",
    )


class IncidentTimelineDetectedPatternScope(BaseModel):
    """まとまりの共通の対象（Issue #573）。"""

    kind: Literal["cluster", "device"]
    moid: str | None = Field(default=None, description="クラスタの moid（kind が cluster のとき）")
    name: str | None = Field(default=None, description="クラスタの名前（kind が cluster のとき）")
    device_id: str | None = Field(default=None, description="小文字のデバイス ID（kind が device のとき）")


class IncidentTimelineCandidateDatastore(BaseModel):
    moid: str
    name: str


class IncidentTimelineCandidateDatastores(BaseModel):
    """全メンバーがマウントしていたデータストア。原因ではなく候補（Issue #573 の PR B2）。"""

    total: int = Field(ge=0)
    items: list[IncidentTimelineCandidateDatastore] = Field(
        default_factory=list, description="3 件以下のときだけ名前を出す。4 件以上なら空",
    )


class IncidentTimelineDeviceDatastores(BaseModel):
    """デバイスのまとまりの検知の時点に、このデバイスが載っていたデータストア（PR G）。名前は今のもの。"""

    total: int = Field(ge=0)
    items: list[IncidentTimelineCandidateDatastore] = Field(default_factory=list, description="10 件まで")
    stale: bool = Field(
        default=False,
        description="メンバーの検知の時点で、対応のジョブが止まっていた（最後の成功から間隔の 2 倍を超えた）。古い可能性がある",
    )


class IncidentTimelineDetectedPatternGroup(BaseModel):
    """同じパターンの、2 台以上のホストの検知を、共通の対象でまとめたもの。値はまとまり全体のもの。"""

    group_id: str = Field(description="応答の中で行を結ぶための ID。保存せず、first_utc が変わると変わる")
    pattern_id: str
    title: str
    description: str
    level: PatternLevel
    vcenter_id: uuid.UUID
    vcenter_name: str | None = None
    scope: IncidentTimelineDetectedPatternScope
    host_count: int = Field(ge=2, description="相異なるホストの数")
    first_utc: datetime
    last_utc: datetime
    event_count: int = Field(description="メンバーのイベントの件数の合計")
    members: list[IncidentTimelineDetectedPattern] = Field(description="メンバーの検知（表示の順の先頭 50 件）")
    members_total: int
    # 以下は PR B2（クラスタでのまとめ）で足した。B1 で保存した結果でも読めるよう、どれも既定値は None。
    candidate_datastores: IncidentTimelineCandidateDatastores | None = Field(
        default=None, description="クラスタでまとめたストレージのまとまりだけ。全メンバーがマウントしていたデータストア（候補）",
    )
    relations_observed_at: datetime | None = Field(
        default=None,
        description="クラスタの関係の観測の時刻（前の観測が分かったメンバーの、first_utc 以前の最後の観測のうち最も古いもの）。"
        "クラスタでまとめたときだけ。全メンバーの前の観測が保持期間の境目で消えていると None",
    )
    relations_status: Literal["ok", "stale"] | None = Field(
        default=None,
        description="メンバーの first_utc から直前の観測までの間が同期の間隔の 2 倍を超えたメンバーがいれば stale。"
        "観測の時刻が分からないメンバーがいるときも stale。デバイスでまとめたときは None",
    )
    relations_unobserved_hosts: int | None = Field(
        default=None, ge=0,
        description="前の観測が保持期間の境目で消えていて、観測の時刻が分からないホストの数。クラスタでまとめたときだけ",
    )
    # PR G で足した。前の結果でも読めるよう、既定値は None。
    device_datastores: IncidentTimelineDeviceDatastores | None = Field(
        default=None,
        description="デバイスでまとめたときだけ。データストアと LUN の対応の表で、メンバーの first_utc の時点に、"
        "このデバイス（共有と分かったもの）が載っていたデータストア（名前は 10 件まで、total は切る前の数）。"
        "対応が分からないときは None。画面に出し、LLM には Issue #555 の生成でだけ名前を匿名化して渡す。"
        "通知・調査資料の出力・チャット・ダイジェストには渡さない",
    )
    history: IncidentTimelineDetectionHistory | None = Field(
        default=None, description="まとまりの過去の回数（Issue #574 の PR B）。前の結果では None",
    )


class IncidentTimelineDetectedPatternDetectionRow(BaseModel):
    kind: Literal["detection"] = "detection"
    detection: IncidentTimelineDetectedPattern


class IncidentTimelineDetectedPatternGroupRow(BaseModel):
    kind: Literal["group"] = "group"
    group: IncidentTimelineDetectedPatternGroup


IncidentTimelineDetectedPatternRow = Annotated[
    IncidentTimelineDetectedPatternDetectionRow | IncidentTimelineDetectedPatternGroupRow,
    Field(discriminator="kind"),
]


class IncidentTimelineConfigChange(BaseModel):
    """関連するイベントとタスクをまとめた構成変更。"""

    kind: str
    label: str
    first_utc: datetime
    last_utc: datetime
    vcenter_id: uuid.UUID | None = None
    vcenter_name: str | None = None
    entity_name: str | None = None
    entity_moid: str | None = None
    entity_type: str | None = None
    user_names: list[str] = Field(default_factory=list)
    event_types: list[str] = Field(default_factory=list)
    event_count: int = 0
    event_ids: list[int] = Field(default_factory=list)
    diffs: list[IncidentTimelineConfigDiff] | None = None
    diffs_total: int = 0
    diffs_first_success_at: datetime | None = None
    diffs_multiple_targets: bool = False


class IncidentTimelineNewLogPattern(BaseModel):
    vcenter_id: uuid.UUID
    vcenter_name: str
    pattern_key: str
    log_kind: str
    template: str
    count: int
    first_utc: UtcDateTime
    max_severity_rank: int
    hosts: list[str]
    first_seen_at: UtcDateTime
    warning_first_seen_at: UtcDateTime


class IncidentTimelineLogPatternWarmup(BaseModel):
    vcenter_id: uuid.UUID
    vcenter_name: str
    source_id: str | None
    host: str | None
    log_kind: str
    warmup_ends_at: UtcDateTime | None


BaselineStatus = Literal["ok", "warming_up", "disabled", "window_too_long", "out_of_range"]


class BaselineBand(BaseModel):
    """過去の同じ曜日・同じ時間帯の値から作った平常の帯。"""

    low: float
    median: float
    high: float
    weeks: int = Field(description="帯を作るのに使えた過去の週の数")


class IncidentTimelineUnusualEventType(BaseModel):
    """平常より多く出たイベント種別（vCenter 全体で数える）。"""

    vcenter_id: uuid.UUID
    vcenter_name: str | None = None
    event_type: str
    count: int
    band: BaselineBand
    hour_start_utc: UtcDateTime | None = Field(
        default=None, description="外れの大きい時間帯の始まり。期間全体で比べたときは None"
    )


class IncidentTimelineUnusualMetric(BaseModel):
    """平常から外れたホストのメトリクス。"""

    vcenter_id: uuid.UUID
    vcenter_name: str | None = None
    entity_moid: str
    entity_name: str | None = None
    metric_key: str
    value: float
    direction: Literal["high", "low"]
    band: BaselineBand
    hour_start_utc: UtcDateTime | None = None


class IncidentTimelineUnusualLogHost(BaseModel):
    """エラーログが平常より多いホスト。"""

    vcenter_id: uuid.UUID
    vcenter_name: str | None = None
    host: str
    error_count: int
    band: BaselineBand
    hour_start_utc: UtcDateTime | None = None


class IncidentTimelineHighlights(BaseModel):
    first_signal: IncidentTimelineViewItem | None = None
    top_entities: list[IncidentTimelineTopEntity] = Field(default_factory=list)
    new_event_types: list[IncidentTimelineNewEventType] = Field(default_factory=list)
    new_log_patterns: list[IncidentTimelineNewLogPattern] | None = None
    new_log_patterns_total: int = 0
    log_patterns_backfill_pending: bool = False
    log_patterns_warming_up: list[IncidentTimelineLogPatternWarmup] = Field(default_factory=list)
    log_patterns_warming_up_total: int = 0
    new_log_patterns_out_of_retention: bool = Field(
        default=False,
        description="期間の始まりがログの保持期間より前で、行が削除された型は一覧に出ないことがある",
    )
    detected_patterns: list[IncidentTimelineDetectedPattern] = Field(default_factory=list)
    detected_patterns_total: int = 0
    detected_pattern_rows: list[IncidentTimelineDetectedPatternRow] | None = Field(
        default=None,
        description=(
            "単独の検知とまとまり（Issue #573）を 1 行ずつ並べた先頭 20 件。レベルの高い順、行の最後の時刻の新しい順。"
            "None はまとめていない（イベントを取得していない、またはこの項目より前に保存した結果）。"
            "空の配列はまとめた結果が 0 件"
        ),
    )
    detected_pattern_rows_total: int | None = Field(
        default=None, description="単独の検知とまとまりの数の合計。None の意味は detected_pattern_rows と同じ",
    )
    omitted_patterns: list[str] = Field(default_factory=list)
    config_changes: list[IncidentTimelineConfigChange] | None = None
    config_changes_total: int = 0
    config_change_counts: dict[str, int] = Field(default_factory=dict)
    config_changes_truncated: bool = False
    baseline_status: BaselineStatus | None = Field(
        default=None,
        description=(
            "平常との比較の状態。None は判定していない（古いスナップショット）。"
            "warming_up: 使える過去の週が足りない、window_too_long: 期間が 7 日を超える、"
            "out_of_range: 比べる過去が集計の保持期間より古い"
        ),
    )
    baseline_weeks: int | None = Field(default=None, description="平常の範囲の設定（直近 N 週）")
    unusual_event_types: list[IncidentTimelineUnusualEventType] | None = None
    unusual_event_types_total: int = 0
    unusual_metrics: list[IncidentTimelineUnusualMetric] | None = None
    unusual_metrics_total: int = 0
    unusual_metrics_omitted: bool = Field(
        default=False, description="今の期間に値のある系列が多すぎるため、メトリクスの判定を省いた"
    )
    unusual_log_hosts: list[IncidentTimelineUnusualLogHost] | None = None
    unusual_log_hosts_total: int = 0


class IncidentTimelineOmittedSource(BaseModel):
    """一覧から省いた種別と、その理由。"""

    source: Literal["metric", "log"]
    reason: Literal["too_many_rows"] = Field(
        description="too_many_rows: 行数が上限（CONTEXT_AGGREGATION_MAX_ROWS）を超えた"
    )


# ログをどう絞ったか（Issue #569）。``services/log_host_links.py`` が決める。
LogScope = Literal["all", "linked", "name", "none"]
TimelineContextSection = Literal["impact", "top_vms", "alarm_intervals"]


class IncidentTimelineAlarmIntervals(BaseModel):
    """期間に重なるアラームの区間（重大を先、発生の新しい順）。上限で切ったら ``truncated``。"""

    items: list[AlarmIntervalItem]
    total: int
    truncated: bool
    observations: list[AlarmObservation] = Field(
        default_factory=list,
        description="区間を読んだ範囲（絞った vCenter、絞っていなければすべて）のアラームの観測の状態。集めた時点の値",
    )


# サーバーが保存と出力をするときだけ入れる欄（Issue #578）。値が None なら直列化で外し、集めていない結果の
# 大きさと形をこの PR の前と同じにする（保存する結果・出力の result.json・/view の応答のどれでも）。
_CONTEXT_FIELDS = ("impact", "top_vms", "alarm_intervals", "omitted_sections")


class IncidentTimelineViewResponse(BaseModel):
    from_utc: datetime
    to_utc: datetime
    anchor_utc: datetime | None = None
    bucket_seconds: int
    overview: list[IncidentTimelineOverviewBucket]
    items: list[IncidentTimelineViewItem]
    truncated: bool
    total_items: int = Field(description="打ち切り前の件数")
    config_change_items_total: int = 0
    config_change_items_shown: int = 0
    config_change_items_truncated: bool = False
    highlights: IncidentTimelineHighlights
    omitted_sources: list[IncidentTimelineOmittedSource] = Field(
        default_factory=list,
        description=(
            "行数が上限を超えたため、一覧（items）とハイライトから省いた種別（metric / log）。"
            "log の俯瞰の件数（log_error）は返す。metric の俯瞰（metric_breach）は区間を作れないので 0 になり、"
            "実際の件数は分からない。省いていなければ空の配列。"
        ),
    )
    log_scope: LogScope | None = Field(
        default=None,
        description=(
            "ログをどう絞ったか（Issue #569）。all は絞っていない、linked はホストの対応で絞った（対応の無いホストの名前の"
            "完全一致を含む）、name は名前だけで絞った、none は当てるホストが無く集計していない。null はログを読み込んで"
            "いないか、この項目より前に保存した結果"
        ),
    )
    # 以下の 4 つは、サーバーが保存と出力をするときだけ入れる（Issue #578）。None なら直列化で欄ごと外す。
    impact: InventoryImpactResponse | None = Field(
        default=None,
        description="moid で絞ったときの対象の影響範囲（LUN のグループは入れない）。時点は起点、最初の兆候、期間の始まりの順",
    )
    top_vms: InventoryTopVmsResponse | None = Field(
        default=None, description="moid で絞った対象がホストのときの、原因の候補の VM（指標ごとに上位 5 台）"
    )
    alarm_intervals: IncidentTimelineAlarmIntervals | None = Field(
        default=None, description="期間に重なるアラームの区間（vCenter と moid で絞ったときはその対象だけ）"
    )
    omitted_sections: list[TimelineContextSection] | None = Field(
        default=None,
        description=(
            "大きさの上限のため入れなかった節。空の配列は 3 つとも入れた結果。欄が無いのは 3 つを集めていない結果"
            "（/view と、この機能の前の保存）か、外した節の名前さえ上限に収まらなかった保存"
        ),
    )

    # 戻り値の型は書かない（書くと OpenAPI の応答の型が任意の object になる）。
    @model_serializer(mode="wrap")
    def _drop_uncollected_context(self, handler: SerializerFunctionWrapHandler):
        data = handler(self)
        if isinstance(data, dict):
            for name in _CONTEXT_FIELDS:
                if getattr(self, name) is None:
                    data.pop(name, None)
        return data


class IncidentTimelineAlarmCluesRequest(BaseModel):
    """アラーム区間を基準にした手掛かりの要求。窓と対象はサーバーがアラーム区間から決める。"""

    model_config = ConfigDict(extra="forbid")

    alarm_interval_id: uuid.UUID
    min_score: int = Field(default=1, ge=0, le=100)
    sources: list[TimelineSource] = Field(default_factory=_default_sources, min_length=1)
    metric_threshold_cpu_pct: float = Field(default=80.0, ge=0, le=100)
    metric_threshold_memory_pct: float = Field(default=85.0, ge=0, le=100)

    @field_validator("sources")
    @classmethod
    def _dedupe_sources(cls, value: list[TimelineSource]) -> list[TimelineSource]:
        return list(dict.fromkeys(value))


class IncidentTimelineAlarmClues(BaseModel):
    """アラーム区間の発生の前後（窓）に絞った手掛かり。平常との比較・障害パターン・ログの型は含めない。"""

    alarm_interval_id: uuid.UUID
    vcenter_id: uuid.UUID
    alarm_name: str
    entity_moid: str
    entity_name: str
    entity_type: str
    from_utc: datetime = Field(description="窓の始まり（発生の 1 時間前）")
    to_utc: datetime = Field(description="窓の終わり（発生の 30 分後。いまより後なら、いま）")
    anchor_utc: datetime = Field(description="アラームの発生時刻")
    first_signal: IncidentTimelineViewItem | None = None
    new_event_types: list[IncidentTimelineNewEventType] = Field(default_factory=list)
    config_changes: list[IncidentTimelineConfigChange] | None = Field(
        default=None, description="窓の始まりから発生までの構成変更。イベントを種別に含めないときは None"
    )
    config_changes_total: int = 0
    config_change_counts: dict[str, int] = Field(default_factory=dict)
    config_changes_truncated: bool = False
    omitted_sources: list[IncidentTimelineOmittedSource] = Field(default_factory=list)
    log_scope: LogScope | None = Field(default=None, description="ログをどう絞ったか。値は /view と同じ")
    member_scope: Literal["cluster", "datacenter"] | None = Field(
        default=None,
        description=(
            "配下の対象のイベントを含めたときの、アラームの対象の種類（Issue #573 の PR E）。クラスタ"
            "（ClusterComputeResource・ComputeResource）とデータセンターだけ。ほかの対象と、イベントを種別に"
            "含めないときは None"
        ),
    )
    member_entity_types: Literal["hosts", "hosts_and_vms"] | None = Field(
        default=None, description="含めた配下の対象。クラスタはホストと VM、データセンターはホストだけ"
    )
    member_first_signal: IncidentTimelineViewItem | None = Field(
        default=None,
        description="配下のイベントで最初の兆候（entity_match は member）。first_signal はアラームの対象だけで決める",
    )
    member_events_truncated: bool = Field(
        default=False,
        description=(
            "配下のイベントを上限（ALARM_CLUES_MEMBER_EVENT_LIMIT）で切ったか、窓の中のイベントが多すぎて"
            "配下を含めなかったか（member_omitted_reason）。切ったときの新しい種別の件数は切った範囲のもの"
        ),
    )
    member_events_total: int | None = Field(
        default=None,
        description=(
            "窓の中で配下の条件に合うイベントの数（min_score 以上。主な対象がアラームの対象そのもののイベントは除く）。"
            "配下を含めないときは None"
        ),
    )
    member_config_changes_truncated: bool = Field(
        default=False,
        description=(
            "配下の構成変更を上限（CONFIG_CHANGE_MAX_ROWS）で切り、配下の古い構成変更を省いたか。アラームの対象そのものの"
            "構成変更は切らない（config_changes_truncated はアラームの対象の分）"
        ),
    )
    member_omitted_reason: Literal["too_many_events"] | None = Field(
        default=None,
        description="配下を含めなかった理由。too_many_events は窓か直前の同じ長さの期間の vCenter のイベントが多すぎた",
    )
