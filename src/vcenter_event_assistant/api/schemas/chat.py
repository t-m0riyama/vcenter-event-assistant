from __future__ import annotations
import base64
import binascii
import re
import uuid
from datetime import datetime
from typing import Annotated, Literal
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from vcenter_event_assistant.api.schemas.base import UtcDateTime
from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineSavedViewRequest,
    IncidentTimelineViewRequest,
    IncidentTimelineViewResponse,
    normalize_time_span,
)
from vcenter_event_assistant.services.chat.chat_incident_timeline import (
    IncidentTimelinePayload,
)
from vcenter_event_assistant.services.llm.llm_anonymization import LLM_TOKEN_RE, MIN_REPLACEABLE_CHARS

# 添付の上限。設定 (CHAT_ATTACHMENT_*) はこの範囲内でのみ絞り込める
MAX_CHAT_ATTACHMENTS = 20
MAX_ATTACHMENT_TEXT_CHARS = 200_000
MAX_ATTACHMENT_IMAGE_BYTES = 10 * 1024 * 1024
# 匿名化に登録する対象の名前の上限。長さは DB の entity_name 列（String(1024)）に合わせる。
MAX_ANONYMIZE_ENTITY_NAMES = 20
MAX_ANONYMIZE_ENTITY_NAME_CHARS = 1024


def _reject_unanonymizable_entity_name(value: str) -> str:
    """置換されない名前（2 文字未満）と、トークンの形を含む名前を断る（受け付けて黙って効かない、を無くす）。"""
    if LLM_TOKEN_RE.search(value):
        raise ValueError("匿名化のトークンの形（__LM_…__）を含む名前は登録できません")
    return value


AnonymizeEntityName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=MIN_REPLACEABLE_CHARS,
        max_length=MAX_ANONYMIZE_ENTITY_NAME_CHARS,
    ),
    AfterValidator(_reject_unanonymizable_entity_name),
]

ALLOWED_ATTACHMENT_IMAGE_MEDIA_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg"},
)

# ディスクとネットワークの閾値は、保存済みスナップショットの build_request_payload に入っているので項目は残す。
_UNUSED_DISK_THRESHOLD_DESCRIPTION = (
    "互換のために受け取るが使わない。ディスク系の指標は値が KB/s（host.disk.usage_kbps は vSphere の "
    "disk.usage.average で単位は KBps）なので、% の閾値を当てられない。"
)
_UNUSED_NETWORK_THRESHOLD_DESCRIPTION = (
    "互換のために受け取るが使わない。ネットワーク系の指標は値が KB/s なので、% の閾値を当てられない。"
)
_UNUSED_ALERT_TOP_N_DESCRIPTION = (
    "互換のために受け取るが使わない。スナップショットを保存すると既定値も含めて build_request_payload に"
    "書き出され、一覧・詳細の応答にも入るので、消すと保存済みの行を読めなくなる。"
)

# ファイル名はプロンプトに埋め込むため、行やコードフェンスを壊す文字を落とす
_UNSAFE_FILENAME_CHARS_RE = re.compile(r"[\x00-\x1f\x7f`]")


def sanitize_attachment_filename(name: str) -> str:
    """プロンプトへ埋め込んでも構造を壊さないファイル名にする。"""
    cleaned = _UNSAFE_FILENAME_CHARS_RE.sub("", name).strip()
    # パス成分は表示に不要（ブラウザは付けないが、API 直叩きを想定）
    cleaned = cleaned.replace("\\", "/").rsplit("/", 1)[-1]
    return cleaned or "attachment"


class ChatMessage(BaseModel):
    """チャット 1 ターン（クライアント送受信・LLM 呼び出しの両方で使用）。"""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=200_000)


class ChatAttachment(BaseModel):
    """送信ターンに添付された 1 ファイル（サーバには保存しない）。

    抽出はクライアント側で済ませて渡す規約:
    テキストは ``text`` に文字列、画像は ``data_base64`` に縮小済みの base64。
    """

    kind: Literal["text", "image"]
    filename: str = Field(min_length=1, max_length=255)
    media_type: str = Field(min_length=1, max_length=100)
    text: str | None = Field(
        default=None,
        max_length=MAX_ATTACHMENT_TEXT_CHARS,
        description="kind='text' のときの本文",
    )
    data_base64: str | None = Field(
        default=None,
        description="kind='image' のときの base64（データ URL 接頭辞なし）",
    )
    truncated: bool = Field(
        default=False,
        description="クライアント側で文字数上限により切り詰めたか",
    )

    @model_validator(mode="after")
    def validate_payload(self) -> ChatAttachment:
        self.filename = sanitize_attachment_filename(self.filename)
        if self.kind == "text":
            if self.data_base64 is not None:
                raise ValueError("kind='text' に data_base64 は指定できません")
            if not self.text:
                raise ValueError("kind='text' には text が必要です")
            return self

        if self.text is not None:
            raise ValueError("kind='image' に text は指定できません")
        if not self.data_base64:
            raise ValueError("kind='image' には data_base64 が必要です")
        if self.media_type not in ALLOWED_ATTACHMENT_IMAGE_MEDIA_TYPES:
            allowed = ", ".join(sorted(ALLOWED_ATTACHMENT_IMAGE_MEDIA_TYPES))
            raise ValueError(f"対応していない画像形式です（対応: {allowed}）")
        try:
            raw = base64.b64decode(self.data_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("data_base64 が base64 として不正です") from exc
        if len(raw) > MAX_ATTACHMENT_IMAGE_BYTES:
            limit_mb = MAX_ATTACHMENT_IMAGE_BYTES // (1024 * 1024)
            raise ValueError(f"画像が大きすぎます（上限 {limit_mb}MB）")
        return self

    def data_url(self) -> str:
        """マルチモーダル入力用のデータ URL（``kind='image'`` のみ）。"""
        return f"data:{self.media_type};base64,{self.data_base64}"


class ChatRequest(BaseModel):
    """期間指定チャット。JSON では ``from`` / ``to`` キー（クエリと同様の別名）。"""

    model_config = ConfigDict(populate_by_name=True)

    from_time: datetime = Field(alias="from")
    to_time: datetime = Field(alias="to")
    messages: list[ChatMessage] = Field(min_length=1)
    attachments: list[ChatAttachment] = Field(
        default_factory=list,
        max_length=MAX_CHAT_ATTACHMENTS,
        description=(
            "この送信ターンにのみ添付されるファイル。保存はされず、"
            "以降のターンには引き継がれない"
        ),
    )
    vcenter_id: uuid.UUID | None = None
    anonymize_entity_names: list[AnonymizeEntityName] = Field(
        default_factory=list,
        max_length=MAX_ANONYMIZE_ENTITY_NAMES,
        description=(
            "匿名化が有効なとき、会話の本文で対象としてトークンにする名前（「この出来事を説明させる」の"
            "下書きの対象など、期間の集計に出ないことがある名前）。綴りが一致した箇所だけを置き換え（大文字と小文字は"
            "区別する）、本文に無い名前は何も変えない。2 文字未満の名前と、トークンの形（__LM_…__）を含む名前は断る"
        ),
    )
    top_notable_min_score: int = Field(default=1, ge=0, le=100)
    include_period_metrics_cpu: bool = Field(
        default=False,
        description="真のとき期間内 CPU 使用率をバケット平均で LLM コンテキストに含める（追加 DB クエリ）",
    )
    include_period_metrics_memory: bool = Field(
        default=False,
        description="真のとき期間内メモリ使用率をバケット平均で含める",
    )
    include_period_metrics_disk_io: bool = Field(
        default=False,
        description="真のとき期間内ディスク IO 系メトリクスをバケット平均で含める",
    )
    include_period_metrics_network_io: bool = Field(
        default=False,
        description="真のとき期間内ネットワーク IO 系メトリクスをバケット平均で含める",
    )
    metric_threshold_cpu_pct: float | None = Field(default=None, ge=0, le=100)
    metric_threshold_memory_pct: float | None = Field(default=None, ge=0, le=100)
    metric_threshold_disk_pct: float | None = Field(
        default=None, ge=0, le=100, description=_UNUSED_DISK_THRESHOLD_DESCRIPTION
    )
    metric_threshold_network_pct: float | None = Field(
        default=None, ge=0, le=100, description=_UNUSED_NETWORK_THRESHOLD_DESCRIPTION
    )
    include_research: bool = Field(
        default=True,
        description=(
            "真のとき、期間内の高スコア event_type の WEB 調査キャッシュを"
            "応答末尾に定型ブロックで付記する（キャッシュがなければ何も付かない）"
        ),
    )
    enable_web_search: bool = Field(
        default=False,
        description=(
            "真のとき、このメッセージの応答生成で LLM に WEB 検索ツールを許可する。"
            "検索プロバイダ未構成では無視される（検索なしで応答）"
        ),
    )
    web_search_scope: Literal["incidents", "vsphere_ops", "vmware_ecosystem"] = Field(
        default="vmware_ecosystem",
        description=(
            "WEB 検索ツールの対象範囲。"
            "enable_web_search が偽、または検索プロバイダ未構成のときは無視される。"
        ),
    )
    web_search_aggressiveness: Literal["conservative", "balanced", "aggressive"] = Field(
        default="balanced",
        description=(
            "WEB 検索をどの程度積極的に使うかの指針。"
            "enable_web_search が偽、または検索プロバイダ未構成のときは無視される。"
        ),
    )

    @model_validator(mode="after")
    def last_message_is_user(self) -> ChatRequest:
        if self.messages[-1].role != "user":
            raise ValueError("最後のメッセージは user である必要があります")
        return self

    @model_validator(mode="after")
    def validate_time_span(self) -> ChatRequest:
        self.from_time, self.to_time = normalize_time_span(self.from_time, self.to_time)
        return self


class IncidentTimelineGraphCapturedRange(BaseModel):
    """グラフ表示に用いた期間（ビューポート）の任意スナップショット。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    # 画面は一覧を末尾 Z 必須のスキーマで読むので、UTC に揃える（保存済みの行も読むときに揃う）。
    # 表示範囲の値なので、from < to や幅の上限は検査しない。
    from_time: UtcDateTime = Field(alias="from")
    to_time: UtcDateTime = Field(alias="to")


class IncidentTimelineGraphContext(BaseModel):
    """手動スナップショットに付与するメトリクス再生用メタデータ（すべて任意）。"""

    model_config = ConfigDict(extra="forbid")

    metric_key: str | None = Field(default=None, max_length=512)
    chart_event_type: str | None = Field(default=None, max_length=512)
    marker_timestamp_utc: UtcDateTime | None = None
    vcenter_id: uuid.UUID | None = None
    captured_range: IncidentTimelineGraphCapturedRange | None = None


class IncidentTimelineBuildRequest(BaseModel):
    """手動・自動のスナップショットに保存する、タイムラインの条件（``build_request_payload``）。

    このモデルで集計する経路はもう無い（集計は ``POST /api/incident-timeline/view`` が
    ``IncidentTimelineViewRequest`` で行う）。画面がここから読むのは ``vcenter_id`` と、グラフの再生で
    ``graph_context`` に期間が無いときの予備の ``from`` / ``to`` だけ。
    保存済みの行を一覧・詳細の API で読むために残しており、``extra="forbid"`` なので、
    保存済みの行に入っている項目は使わなくなっても消さない。
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    from_time: datetime = Field(alias="from")
    to_time: datetime = Field(alias="to")
    vcenter_id: uuid.UUID | None = None
    top_notable_min_score: int = Field(default=1, ge=0, le=100)
    alert_top_n: int = Field(default=3, ge=1, le=20, description=_UNUSED_ALERT_TOP_N_DESCRIPTION)
    include_period_metrics_cpu: bool = Field(
        default=False, description="保存した条件として残すだけで、集計には使わない（CPU 使用率を含めるかどうか）"
    )
    include_period_metrics_memory: bool = Field(
        default=False, description="保存した条件として残すだけで、集計には使わない（メモリ使用率を含めるかどうか）"
    )
    include_period_metrics_disk_io: bool = Field(
        default=False, description="保存した条件として残すだけで、集計には使わない（ディスク IO を含めるかどうか）"
    )
    include_period_metrics_network_io: bool = Field(
        default=False,
        description="保存した条件として残すだけで、集計には使わない（ネットワーク IO を含めるかどうか）",
    )
    metric_threshold_cpu_pct: float | None = Field(default=None, ge=0, le=100)
    metric_threshold_memory_pct: float | None = Field(default=None, ge=0, le=100)
    metric_threshold_disk_pct: float | None = Field(
        default=None, ge=0, le=100, description=_UNUSED_DISK_THRESHOLD_DESCRIPTION
    )
    metric_threshold_network_pct: float | None = Field(
        default=None, ge=0, le=100, description=_UNUSED_NETWORK_THRESHOLD_DESCRIPTION
    )

    @model_validator(mode="after")
    def validate_time_span(self) -> IncidentTimelineBuildRequest:
        self.from_time, self.to_time = normalize_time_span(self.from_time, self.to_time)
        return self


class IncidentTimelineManualSnapshotCreateRequest(BaseModel):
    """手動スナップショット保存リクエスト。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    from_time: datetime = Field(alias="from")
    to_time: datetime = Field(alias="to")
    # UTC に直せない値は保存の前に 422 にする（保存した後の応答の組み立てで 500 にしない）。
    timestamp_utc: UtcDateTime
    operator_note: str = Field(min_length=1, max_length=10_000)
    build_request_payload: IncidentTimelineBuildRequest | None = None
    graph_context: IncidentTimelineGraphContext | None = None
    view_request: IncidentTimelineViewRequest | None = Field(
        default=None,
        description=(
            "指定すると、サーバ側で POST /api/incident-timeline/view と同じ集計を実行し、"
            "リクエストと結果を保存する（結果はクライアントから送れない）。このとき from / to は view_request の値で上書きする。"
        ),
    )

    @model_validator(mode="after")
    def validate_time_range(self) -> IncidentTimelineManualSnapshotCreateRequest:
        # view_request や build_request_payload の有無にかかわらず、外側の from/to にも 90 日の上限を当てる
        self.from_time, self.to_time = normalize_time_span(self.from_time, self.to_time)
        note = self.operator_note.strip()
        if note == "":
            raise ValueError("operator_note は空白のみを許可しません")
        self.operator_note = note
        return self


class IncidentTimelineManualSnapshotCreateResponse(BaseModel):
    """手動スナップショット保存レスポンス。"""

    snapshot_id: str
    operator_note: str
    timestamp_utc: datetime
    build_request_payload: IncidentTimelineBuildRequest
    snapshot_kind: Literal["manual", "auto"] = "manual"
    trigger_id: str | None = None
    graph_context: IncidentTimelineGraphContext | None = None
    created_at: datetime | None = Field(default=None, description="サーバが保存した日時（UTC）。timestamp_utc は利用者側の値")


class IncidentTimelineManualSnapshotListItem(BaseModel):
    """手動スナップショット一覧の1件。"""

    model_config = ConfigDict(populate_by_name=True)

    snapshot_id: str
    from_time: datetime = Field(alias="from")
    to_time: datetime = Field(alias="to")
    operator_note: str
    timestamp_utc: datetime
    build_request_payload: IncidentTimelineBuildRequest
    snapshot_kind: Literal["manual", "auto"] = "manual"
    trigger_id: str | None = None
    trigger_evidence: dict[str, object] | None = None
    graph_context: IncidentTimelineGraphContext | None = None
    has_result: bool = Field(default=False, description="保存時点の view の結果を持つか（結果そのものは載せない）")
    view_request: IncidentTimelineSavedViewRequest | None = None
    created_at: datetime | None = Field(default=None, description="サーバが保存した日時（UTC）")
    # 発火時の材料の行（Issue #577 の PR F2a）。材料の行の無いスナップショットは null・false。
    capture_status: Literal["pending", "partial", "complete", "failed", "skipped"] | None = None
    capture_error: str | None = Field(
        default=None,
        description="材料の行の理由（skipped・failed の理由。pending・partial でも、やり直し中の直近の失敗が入る）",
    )
    evidence_saved: bool = Field(
        default=False,
        description="材料の行（evidence_payload）が保存されて残っているか。大きすぎた印（too_large）や、どの節も集めていない行でも trueなので「材料がある」の意味ではない（開いて確かめられる、の意味）。材料そのものは載せない",
    )
    linkable: bool = Field(default=False, description="インシデントに紐付けられるか（紐付けと同じ条件。結果があるか、材料の行が pending・partial・complete か、材料の行が残っていれば true。skipped と、材料の行の残っていない failed は false）")


class AlertEvidenceView(BaseModel):
    """発火時の材料を画面で読む応答（PR F2a）。``lines`` は報告書（PR E2）と同じ書式の行。"""

    snapshot_id: str
    capture_status: Literal["pending", "partial", "complete", "failed", "skipped"]
    capture_error: str | None
    fired_at: datetime
    captured_at: datetime | None = Field(description="1 段目の材料を集めた時刻。材料が無い・形式を知らないときは null")
    timeline_collected: bool = Field(description="2 段目（タイムライン）を集め終えたか")
    narrowed: bool | None = Field(description="2 段目で期間の始まりを狭めたか。言えないときは null")
    has_result: bool
    has_material: bool = Field(description="集めた節（status が collected）が 1 つでもあるか（報告書と同じ定義）")
    lines: list[str] = Field(
        description=(
            "報告書の「発火時の材料」と同じ行。各行は Markdown の箇条書きの 1 行（先頭が「- 」）で、値はコードスパン"
            "で囲む。画面は安全化した GFM の部品で描く（HTML として挿入しない）"
        ),
    )
    running_tasks: dict[str, object] | None = Field(description="実行中のタスクの節（状態・理由・集めた時点・値）")
    entity_states: dict[str, object] | None = Field(description="対象の今の状態の節（状態・理由・集めた時点・値）")


class IncidentTimelineManualSnapshotDetail(IncidentTimelineManualSnapshotListItem):
    """手動スナップショット 1 件の詳細。保存時点の結果を持つ。"""

    result: IncidentTimelineViewResponse | None = Field(
        default=None,
        description="保存時点の view の結果。無い・保存時のスキーマと合わない場合は None（has_result も false）",
    )


class IncidentTimelineManualSnapshotListResponse(BaseModel):
    """手動スナップショット一覧レスポンス。"""

    items: list[IncidentTimelineManualSnapshotListItem]
    total: int
    limit: int
    offset: int


class ChatLlmContextMeta(BaseModel):
    """チャット LLM 直前のコンテキスト統計（トークン予算・JSON 切り詰めの確認用）。"""

    json_truncated: bool = Field(
        description="マージ済み JSON がトークン上限のため切り詰められたか"
    )
    estimated_input_tokens: int = Field(
        description="tiktoken cl100k_base による入力全体の推定トークン数（Gemini 公式値とは一致しない場合あり）"
    )
    max_input_tokens: int = Field(
        description="設定上の上限（LLM_CHAT_MAX_INPUT_TOKENS）"
    )
    message_turns: int = Field(description="上限適用後の会話ターン数")
    attachment_count: int = Field(
        default=0, description="LLM に渡した添付ファイル数（無視した分を除く）"
    )
    attachment_text_chars: int = Field(
        default=0, description="LLM に渡した添付テキストの文字数（切り詰め後）"
    )
    attachment_truncated: bool = Field(
        default=False, description="添付テキストがトークン上限のため切り詰められたか"
    )
    attachments_dropped_reason: str | None = Field(
        default=None,
        description="添付の一部を渡せなかった理由（例: プロバイダが画像非対応）",
    )


class TriggerEvidence(BaseModel):
    """監査説明に用いるトリガー根拠の最小情報。"""

    trigger_type: str = Field(
        min_length=1,
        max_length=128,
        description="根拠の種別（例: alert_rule / timeline_item）",
    )
    summary: str = Field(
        min_length=1,
        max_length=4000,
        description="回答を生成した直接根拠の要約文",
    )
    source_id: str | None = Field(
        default=None,
        description="関連ルールやエンティティの識別子（未特定時は null）",
    )


class ChatResponse(BaseModel):
    """チャット API の応答。LLM 失敗時は ``assistant_content`` が空で ``error`` に理由。"""

    assistant_content: str
    error: str | None = None
    llm_context: ChatLlmContextMeta | None = Field(
        default=None,
        description="LLM を呼んだ直前のコンテキスト統計。API キーが空でスキップしたときは None。",
    )
    created_at: datetime | None = Field(
        default=None,
        description="応答時刻",
    )
    latency_ms: int | None = Field(
        default=None,
        description="最初の一文字が生成されるまでの時間(ms)",
    )
    token_per_sec: float | None = Field(
        default=None,
        description="トークン生成速度",
    )
    trigger_evidence: TriggerEvidence | None = Field(
        default=None,
        description="回答のトリガー根拠。旧保存データとの互換のため省略/ null を許容。",
    )


class ChatPreviewResponse(BaseModel):
    """チャット用プロンプトのプレビュー応答。"""

    context_block: str
    conversation: list[ChatMessage]
    llm_context: ChatLlmContextMeta | None
    incident_timeline: IncidentTimelinePayload | None = None
