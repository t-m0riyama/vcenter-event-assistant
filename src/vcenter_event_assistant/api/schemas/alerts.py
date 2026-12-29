"""Alert rule and history API schemas."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from math import inf
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, UUID4, model_validator

from vcenter_event_assistant.services.alerting.alert_eval_common import EVENT_PATTERN_GROUPINGS
from vcenter_event_assistant.services.alerting.alert_eval_event_score_config import EVENT_SCORE_KEY_BY
from vcenter_event_assistant.services.alerting.metric_run import MAX_DURATION_MINUTES, METRIC_DURATION_KEYS
from vcenter_event_assistant.services.alerting.notification.webhook_config import (
    WEBHOOK_NOTIFY_PREFIX,
    WebhookFormat,
    is_webhook_name,
)
from vcenter_event_assistant.services.entity_state_judgement import (
    EXPIRY_CONDITIONS,
    MAX_EXPIRY_DAYS,
    SENSOR_CONDITION,
    SENSOR_STAGES,
    STATE_CONDITIONS,
    is_expiry_days,
)
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS


AlertRuleType = Literal["event_score", "metric_threshold", "event_pattern", "entity_state", "baseline_unusual"]
# 状態のアラート（Issue #576 の計画書 2.3）の設定。知らない項目は断る（保存できたのに効かない設定にしない）。
# ``expiry_days`` は期限の条件、``sensor_level`` はセンサーの条件があるときだけ受け付ける。
_ENTITY_STATE_CONFIG_KEYS = {"conditions", "capture_evidence"}
# 平常との比較（同 2.4）の設定。同じく、知らない項目は断る。
_BASELINE_UNUSUAL_CONFIG_KEYS = {"exclude_event_types", "capture_evidence"}
MAX_EXCLUDED_EVENT_TYPES = 200
# 種別の列（``events.event_type``）の長さ。
MAX_EXCLUDED_EVENT_TYPE_CHARS = 512


# 通知先の一覧（Issue #576 の計画書 2.5）。メールと、``webhook:`` に ``ALERT_WEBHOOKS`` の名前を続けたもの。
EMAIL_NOTIFY_TARGET = "email"
# 設定の送り先は 10 件まで。設定から消えた名前も残せるように、余らせる。
MAX_NOTIFY_TARGETS = 20


def _validate_notify_targets(targets: list[str]) -> list[str]:
    """形だけを確かめ、重複を除く。設定に無い名前は断らない（設定から消えた名前を持つルールも、直して保存できるように）。"""
    for target in targets:
        prefix, name = target[:len(WEBHOOK_NOTIFY_PREFIX)], target[len(WEBHOOK_NOTIFY_PREFIX):]
        if target != EMAIL_NOTIFY_TARGET and not (prefix == WEBHOOK_NOTIFY_PREFIX and is_webhook_name(name)):
            raise ValueError('notify_targets must contain only "email" or "webhook:<name>"')
    if len(unique := list(dict.fromkeys(targets))) > MAX_NOTIFY_TARGETS:
        raise ValueError(f"notify_targets must have at most {MAX_NOTIFY_TARGETS} items")
    return unique


NotifyTargets = Annotated[list[str], AfterValidator(_validate_notify_targets)]
# OpenAPI に出る説明。
_NOTIFY_TARGETS_DESCRIPTION = (
    "通知先の一覧（`email` と `webhook:名前`。名前は `GET /api/alerts/webhooks`）。null はメールだけ、[] は送らない"
    "（通知履歴とスナップショットは残す）。`email` を含まない一覧では、発火のメールは届かない。サーバーの設定に無い名前には送らず、"
    "通知履歴に `skipped` と残す。回復は、発火を知らせた先へ送る（変えた後の一覧ではない）。"
)


class AlertWebhookRead(BaseModel):
    """``ALERT_WEBHOOKS`` にある送り先。URL・``secret``・``authorization`` は返さない。"""

    name: str = Field(description="ルールの `notify_targets` には、`webhook:` を付けて入れる")
    format: WebhookFormat


class AlertRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    rule_type: AlertRuleType
    is_enabled: bool = True
    alert_level: Literal["critical", "error", "warning"]
    config: dict = Field(default_factory=dict)
    # 読み込みでは、欄が無ければ今の値を保つ（``model_fields_set`` で見分ける）。
    notify_targets: NotifyTargets | None = Field(default=None, description=_NOTIFY_TARGETS_DESCRIPTION)


def ensure_alert_rule_config_json(config: dict) -> None:
    """DB に保存できる JSON に限る。NaN と Infinity は JSON の数値ではない。"""
    try:
        json.dumps(config, allow_nan=False)
    except ValueError as exc:
        raise ValueError("config numeric values must be finite") from exc


def validate_alert_rule_config(rule_type: str, cfg: dict) -> dict:
    """種類に応じて検証し、保存用の設定を返す。"""
    # 発火時の材料（Issue #577 の計画書 4.6、PR E1c）。どの種類でも集められるので、どれでも受け付ける。真偽だけを
    # 受け付け、省略はオフ。集めるのは True そのもののとき（``alert_rule_captures_evidence``）なので、"true" や 1 を
    # 黙って無効にしないよう断る。
    if "capture_evidence" in cfg and not isinstance(cfg["capture_evidence"], bool):
        raise ValueError("config.capture_evidence must be a boolean")
    # まとめ方（Issue #573 の PR F）は障害パターンのルールだけの設定。ほかの種類では効かないので受け付けない。
    if rule_type != "event_pattern" and "grouping" in cfg:
        raise ValueError("config.grouping is only for event_pattern rules")
    # 続いた時間の条件（Issue #576 の PR A1）はメトリクスのルールだけの設定。まとめ方と同じく、ほかの種類では断る。
    for key in METRIC_DURATION_KEYS:
        if key not in cfg:
            continue
        if rule_type != "metric_threshold":
            raise ValueError(f"config.{key} is only for metric_threshold rules")
        if type(cfg[key]) is not int or not 0 <= cfg[key] <= MAX_DURATION_MINUTES:
            raise ValueError(f"metric_threshold config.{key} must be an integer in 0..{MAX_DURATION_MINUTES}")
    # アラートの分け方（Issue #576 の PR B2b）はイベントスコアのルールだけの設定。省略は種別ごと。
    if "key_by" in cfg:
        if rule_type != "event_score":
            raise ValueError("config.key_by is only for event_score rules")
        if cfg["key_by"] not in EVENT_SCORE_KEY_BY:
            raise ValueError('event_score config.key_by must be "event_type" or "entity"')
    # 状態のアラートの条件（Issue #576 の PR C1b）。
    if rule_type != "entity_state" and "conditions" in cfg:
        raise ValueError("config.conditions is only for entity_state rules")
    if rule_type != "entity_state" and "expiry_days" in cfg:
        raise ValueError("config.expiry_days is only for entity_state rules")
    if rule_type != "entity_state" and "sensor_level" in cfg:
        raise ValueError("config.sensor_level is only for entity_state rules")
    # 平常との比較で除く種別（Issue #576 の PR D1）。
    if rule_type != "baseline_unusual" and "exclude_event_types" in cfg:
        raise ValueError("config.exclude_event_types is only for baseline_unusual rules")
    if rule_type == "metric_threshold":
        if "metric_key" not in cfg or not isinstance(cfg.get("metric_key"), str) or not cfg["metric_key"].strip():
            raise ValueError("metric_threshold config requires non-empty string metric_key")
        if "threshold" not in cfg or not isinstance(cfg.get("threshold"), (int, float)):
            raise ValueError("metric_threshold config requires numeric threshold")
    elif rule_type == "event_score":
        threshold_raw = cfg.get("threshold", cfg.get("min_notable_score", 60))
        if not isinstance(threshold_raw, (int, float)) or not 0 <= threshold_raw <= 100:
            raise ValueError("event_score config requires threshold (or min_notable_score) in 0..100")
        if "cooldown_minutes" in cfg and (
            not isinstance(cfg.get("cooldown_minutes"), (int, float))
            or not 1 <= cfg["cooldown_minutes"] < inf
        ):
            raise ValueError("event_score config.cooldown_minutes must be finite and >= 1 when set")
    elif rule_type == "event_pattern":
        pattern_ids = cfg.get("pattern_ids", [])
        if not isinstance(pattern_ids, list) or any(not isinstance(item, str) for item in pattern_ids):
            raise ValueError("event_pattern config.pattern_ids must be an array of strings")
        known = {pattern.id for pattern in BUILTIN_PATTERNS}
        unknown = sorted(set(pattern_ids) - known)
        if unknown:
            raise ValueError(f"unknown event_pattern pattern_ids: {', '.join(unknown)}")
        cooldown = cfg.get("cooldown_minutes", 10)
        if type(cooldown) is not int or cooldown < 1:
            raise ValueError("event_pattern config.cooldown_minutes must be an integer >= 1")
        # まとめ方（Issue #573 の PR F）。省略は今までどおりホストごと。
        grouping = cfg.get("grouping", "host")
        if not isinstance(grouping, str) or grouping not in EVENT_PATTERN_GROUPINGS:
            raise ValueError('event_pattern config.grouping must be "host" or "shared"')
        if "pattern_ids" in cfg:
            return {**cfg, "pattern_ids": list(dict.fromkeys(pattern_ids))}
    elif rule_type == "entity_state":
        conditions = cfg.get("conditions")
        if not isinstance(conditions, list) or not conditions or any(not isinstance(item, str) for item in conditions):
            raise ValueError("entity_state config.conditions must be a non-empty array of strings")
        unknown = sorted(set(conditions) - set(STATE_CONDITIONS))
        if unknown:
            raise ValueError(f"unknown entity_state conditions: {', '.join(unknown)}")
        allowed = set(_ENTITY_STATE_CONFIG_KEYS)
        if set(conditions) & set(EXPIRY_CONDITIONS):
            allowed.add("expiry_days")
        if SENSOR_CONDITION in conditions:
            allowed.add("sensor_level")
        extra = sorted(set(cfg) - allowed)
        if extra:
            raise ValueError(f"entity_state config does not accept: {', '.join(extra)}")
        if "expiry_days" in cfg and not is_expiry_days(cfg["expiry_days"]):
            raise ValueError(f"entity_state config.expiry_days must be an integer in 1..{MAX_EXPIRY_DAYS}")
        if "sensor_level" in cfg and cfg["sensor_level"] not in SENSOR_STAGES:
            raise ValueError('entity_state config.sensor_level must be "red" or "yellow"')
        return {**cfg, "conditions": list(dict.fromkeys(conditions))}
    elif rule_type == "baseline_unusual":
        extra = sorted(set(cfg) - _BASELINE_UNUSUAL_CONFIG_KEYS)
        if extra:
            raise ValueError(f"baseline_unusual config does not accept: {', '.join(extra)}")
        if "exclude_event_types" in cfg:
            types = cfg["exclude_event_types"]
            if not isinstance(types, list) or any(not isinstance(item, str) or not item.strip() for item in types):
                raise ValueError("baseline_unusual config.exclude_event_types must be an array of non-empty strings")
            if len(types) > MAX_EXCLUDED_EVENT_TYPES or any(len(item.strip()) > MAX_EXCLUDED_EVENT_TYPE_CHARS for item in types):
                raise ValueError(
                    f"baseline_unusual config.exclude_event_types must have at most {MAX_EXCLUDED_EVENT_TYPES} items"
                    f" of at most {MAX_EXCLUDED_EVENT_TYPE_CHARS} characters"
                )
            return {**cfg, "exclude_event_types": list(dict.fromkeys(item.strip() for item in types))}
    return cfg


class AlertRuleUpdate(BaseModel):
    revision: UUID4
    name: str | None = Field(default=None, min_length=1, max_length=255)
    is_enabled: bool | None = None
    alert_level: Literal["critical", "error", "warning"] | None = None
    config: dict | None = None
    # 送らなければ今の値を保ち、null なら既定（メールだけ）に戻す。
    notify_targets: NotifyTargets | None = Field(default=None, description=_NOTIFY_TARGETS_DESCRIPTION)


class AlertRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    rule_type: str
    is_enabled: bool
    alert_level: Literal["critical", "error", "warning"]
    config: dict
    notify_targets: list[str] | None = Field(default=None, description=_NOTIFY_TARGETS_DESCRIPTION)
    created_at: datetime
    revision: UUID4


class AlertRulesImportRequest(BaseModel):
    """一括インポート。``rules`` 内の ``name`` は重複不可。"""

    overwrite_existing: bool = True
    delete_rules_not_in_import: bool = False
    rules: list[AlertRuleCreate]


class AlertRulesImportResponse(BaseModel):
    """インポート適用後のアラートルール件数。"""

    rules_count: int
    # 材料を集める設定（Issue #577 の config.capture_evidence）が、この読み込みで入った・外れたルールの数。
    capture_evidence_enabled: int = 0
    capture_evidence_disabled: int = 0
    # この読み込みで保存した通知先のうち、``ALERT_WEBHOOKS`` に無い名前（``webhook:名前``。名前の順）。
    unknown_notify_targets: list[str] = Field(default_factory=list)


DeliveryStatus = Literal["pending", "retrying", "succeeded", "failed", "skipped"]


class AlertDeliveryRead(BaseModel):
    """1 件の通知の、1 つの通知先への配送の結果。URL・鍵・宛先の欄は無い。"""

    channel: Literal["email", "webhook"]
    destination: str = Field(description="通知先の名前（メールは `email`、Webhook は `ALERT_WEBHOOKS` の名前）")
    status: DeliveryStatus
    deadline_exceeded: bool = Field(
        description="再送の期限を過ぎて打ち切った。`failed` で false なら、再送しない失敗（描画の失敗、再送しない HTTP の応答など）",
    )
    attempt_count: int
    next_attempt_at: datetime | None = None
    error_message: str | None = None


class AlertHistoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    rule_id: int
    rule_name: str | None = None
    rule_type: str = ""
    alert_level: Literal["critical", "error", "warning"]
    state: str
    context_key: str
    notified_at: datetime
    # その状態へ遷移した時刻。再送で進む notified_at と違い、後から変わらない。
    occurred_at: datetime
    # metric_threshold と event_pattern の context_key から取り出す。対象を列に持つ行（Issue #576）は列の値。
    vcenter_id: uuid.UUID | None = None
    entity_moid: str | None = None
    # 解決できないときは None。
    entity_name: str | None = None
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
    # 知らせなかった理由（Issue #576 の計画書 2.6）。rate_limit・cooldown・not_opened・webhook_only。普通の通知ではキーが無い。
    notify_reason: str | None = Field(default=None, exclude_if=lambda value: value is None)
    channel: str = Field(description="`email`・`webhook`・`mock`・`none`（未送信）。配送が 2 つ以上なら `multiple`")
    success: bool | None
    error_message: str | None
    delivery_status: DeliveryStatus = Field(description="配送が 2 つ以上なら、全部のまとめ")
    deadline_exceeded: bool = Field(default=False, description="再送の期限を過ぎて打ち切った配送がある")
    deliveries: list[AlertDeliveryRead] = Field(
        default_factory=list,
        description="通知先ごとの結果（登録の順）。知らせなかった通知と、通知先が空のルール、配送の表を足す前に終わった通知では空",
    )
    attempt_count: int | None = None
    last_attempt_at: datetime | None = None
    next_attempt_at: datetime | None = None
    can_resolve: bool = False
    # 解消しても回復通知を送らない（発火をどこにも知らせていない。Issue #576 の計画書 2.6）。送る行ではキーが無い。
    resolves_silently: bool = Field(default=False, exclude_if=lambda value: not value)
    # 発火時の材料の行（Issue #577 の PR F2a）。通知に結び付いた行が無ければ null・false（再通知・回復の行など）。
    # 理由は材料の行の ``capture_error``（``skipped``・``failed`` の理由。``pending``・``partial`` でも、やり直し中の
    # 行では直近の失敗が入る。理由があることは失敗を意味しない）。
    evidence_snapshot_id: str | None = None
    evidence_status: Literal["pending", "partial", "complete", "failed", "skipped"] | None = None
    evidence_reason: str | None = None
    evidence_saved: bool = Field(
        default=False,
        description="材料の行（evidence_payload）が保存されて残っているか。大きすぎた印（too_large）や、どの節も集めていない行でも trueなので「材料がある」の意味ではない（開いて確かめられる、の意味）。材料そのものは載せない",
    )
    evidence_linkable: bool = Field(default=False, description="インシデントに紐付けられるか（紐付けと同じ条件。結果があるか、材料の行が pending・partial・complete か、材料の行が残っていれば true。skipped と、材料の行の残っていない failed は false）")

    @model_validator(mode="before")
    @classmethod
    def populate_rule_name(cls, v: object) -> object:
        if hasattr(v, "rule") and v.rule:
            v.rule_name = v.rule.name
        return v


class AlertStateResolveRequest(BaseModel):
    """イベントのアラートを手動で解消するリクエスト。"""

    rule_id: int
    context_key: str


# 通知履歴画面の表示件数上限（EVENT_PAGE_SIZES の最大）に合わせる。
MAX_ALERT_HISTORY_BULK_DELETE = 200


class AlertHistoryBulkDeleteRequest(BaseModel):
    """選択した通知履歴行をまとめて削除するリクエスト。"""

    ids: list[int] = Field(min_length=1, max_length=MAX_ALERT_HISTORY_BULK_DELETE)


class AlertHistoryBulkDeleteResponse(BaseModel):
    """実際に削除できた件数（存在しない ID は数えない）。"""

    deleted: int


class AlertHistoryListResponse(BaseModel):
    items: list[AlertHistoryRead]
    total: int
