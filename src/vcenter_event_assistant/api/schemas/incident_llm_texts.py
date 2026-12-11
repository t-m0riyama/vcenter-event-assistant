"""LLM が生成した文の応答（Issue #555 の PR C2）。

一覧は要点だけで、本文（``body``）と根拠（``evidence``）は 1 件の取得（``IncidentLlmTextRead``）だけで返す。
``input_sha256`` と ``input_summary`` は応答に出さない。
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue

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
