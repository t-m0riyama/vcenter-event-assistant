"""Public app configuration (non-secret)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings
from vcenter_event_assistant.api.schemas import AppConfigResponse
from vcenter_event_assistant.api.schemas.config import AlertEvidenceConfig
from vcenter_event_assistant.services.chat.chat_web_search import (
    chat_web_search_available,
)
from vcenter_event_assistant.services.llm.llm_profile import (
    chat_provider_supports_images,
    incident_llm_summary_available,
    resolve_llm_profile,
)
from vcenter_event_assistant.settings import Settings

router = APIRouter(prefix="/config", tags=["config"])


@router.get("", dependencies=[RequireViewer], response_model=AppConfigResponse)
async def get_app_config(
    settings: Settings = Depends(get_app_settings),
) -> AppConfigResponse:
    return AppConfigResponse(
        event_retention_days=settings.event_retention_days,
        metric_retention_days=settings.metric_retention_days,
        log_retention_days=settings.log_retention_days,
        perf_sample_interval_seconds=settings.perf_sample_interval_seconds,
        chat_web_search_available=chat_web_search_available(settings),
        chat_attachment_images_available=chat_provider_supports_images(settings),
        chat_attachment_max_files=settings.chat_attachment_max_files,
        chat_attachment_max_file_bytes=settings.chat_attachment_max_file_bytes,
        chat_attachment_max_text_chars=settings.chat_attachment_max_text_chars,
        mock_mode=settings.mock_mode,
        diagnostics_enabled=settings.diagnostics_enabled,
        baseline_enabled=settings.baseline_enabled,
        baseline_weeks=settings.baseline_weeks,
        incident_llm_summary_enabled=settings.incident_llm_summary_enabled,
        incident_llm_summary_available=incident_llm_summary_available(settings),
        incident_llm_summary_timeout_seconds=resolve_llm_profile(settings, purpose="chat").timeout_seconds,
        alert_evidence=AlertEvidenceConfig(
            max_per_day=settings.alert_evidence_max_per_day,
            max_per_key_per_day=settings.alert_evidence_max_per_key_per_day,
            before_hours=settings.alert_snapshot_lookback_hours,
            after_minutes=settings.alert_evidence_after_minutes,
            retention_days=settings.incident_timeline_snapshot_retention_days,
            result_retention_days=settings.incident_timeline_snapshot_result_retention_days,
        ),
    )
