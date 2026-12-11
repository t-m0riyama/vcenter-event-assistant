"""LLM が生成した文の応答（Issue #555 の PR C2）。

一覧は要点だけで、本文（``body``）と根拠（``evidence``）は 1 件の取得（``IncidentLlmTextRead``）だけで返す。
``input_summary`` は応答に出さない。``input_sha256`` は送った材料の SHA-256（材料そのものではない）で、応答が
届かなかった生成の文を、画面がプレビューの指紋と照らして見分けるために要点にも入れる（PR E2a-0）。
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from vcenter_event_assistant.api.schemas.base import UtcDateTime
from vcenter_event_assistant.services.incidents import IncidentStatus

# 表の検査制約（db/models.py の INCIDENT_LLM_KINDS・INCIDENT_LLM_TARGET_SCOPES）と同じ値。テストで一致を固定する。
IncidentLlmKind = Literal["investigation_summary", "incident_summary_draft", "report_draft"]
IncidentLlmTargetScope = Literal["all", "linked"]


class IncidentLlmTextSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    incident_id: UUID
    kind: IncidentLlmKind
    target_scope: IncidentLlmTargetScope
    period_from: UtcDateTime
    period_to: UtcDateTime
    generated_by: str
    generated_at: UtcDateTime
    input_sha256: str


class IncidentLlmTextRead(IncidentLlmTextSummary):
    body: dict[str, JsonValue]
    evidence: list[dict[str, JsonValue]]
    provider: str
    model: str
    estimated_input_tokens: int
    output_chars: int


class IncidentLlmTextListResponse(BaseModel):
    items: list[IncidentLlmTextSummary]


class IncidentLlmTextAcrossItem(IncidentLlmTextSummary):
    incident_title: str
    incident_status: IncidentStatus


class IncidentLlmTextAcrossPage(BaseModel):
    items: list[IncidentLlmTextAcrossItem]
    next_cursor: str | None


class IncidentLlmPreviewRequest(BaseModel):
    """プレビューの要求（PR D1。計画書 4.1）。期間は送らない（インシデントから決める）。"""

    model_config = ConfigDict(extra="forbid")

    kind: IncidentLlmKind
    target_scope: IncidentLlmTargetScope = "all"


class IncidentLlmTokenMapItem(BaseModel):
    """トークンと元の名前の対応（画面に出すだけで、LLM には送らない。計画書 13.12）。"""

    token: str
    original: str


class IncidentLlmPreviewTarget(BaseModel):
    vcenter_id: UUID
    entity_moid: str
    entity_name: str | None


class IncidentLlmOmittedSection(BaseModel):
    """行数の上限（422）で省いた区画。"""

    vcenter_id: UUID | None
    entity_moid: str | None


class IncidentLlmPreviewResponse(BaseModel):
    """``payload`` は一時保存した送る構造と同じ値。``input_sha256`` はその正規化した JSON の SHA-256。"""

    preview_id: UUID
    kind: IncidentLlmKind
    target_scope: IncidentLlmTargetScope
    payload: dict[str, JsonValue]
    token_map: list[IncidentLlmTokenMapItem]
    not_sent_fields: dict[str, list[str]]
    input_sha256: str
    period_from: UtcDateTime
    period_to: UtcDateTime
    period_clipped_from: UtcDateTime | None
    vcenters: list[UUID]
    vcenters_dropped: list[UUID]
    targets: list[IncidentLlmPreviewTarget]
    targets_dropped: list[IncidentLlmPreviewTarget]
    unidentified_copies: int
    omitted_sections: list[IncidentLlmOmittedSection]
    unreadable_saved_results: int
    #: 発火時の材料の行のある自動のスナップショットで、結果があるのに渡さなかった数（Issue #577 の PR E1b）。
    excluded_alert_evidence_results: int = 0
    copies_only: bool
    estimated_input_tokens: int
    max_input_tokens: int
    token_trimmed: dict[str, int]
    expires_at: UtcDateTime
    #: 応答を作ったときのサーバーの時刻。画面は ``expires_at`` との差で残り時間を数え、端末の時計のずれを除く。
    server_time: UtcDateTime


class IncidentLlmGenerateResponse(IncidentLlmTextRead):
    """生成の応答（PR D2b）。保存した 1 件に、出力の項目のうち保存しなかった数を足す（保存はしない）。"""

    dropped_sentences: int


class IncidentLlmGenerateRequest(BaseModel):
    """生成の要求（PR D2b。計画書 4.2）。プレビューで受け取った ``preview_id`` と ``input_sha256`` だけを送る。"""

    model_config = ConfigDict(extra="forbid")

    preview_id: UUID
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
