"""Read-only app configuration API schemas."""

from __future__ import annotations

from pydantic import BaseModel


class AlertEvidenceConfig(BaseModel):
    """発火時の材料（Issue #577）の設定。ルールの画面の説明と、全体が止まっていること（``max_per_day`` が 0）を出す。"""

    max_per_day: int
    max_per_key_per_day: int
    before_hours: int
    after_minutes: int
    retention_days: int
    # 結果の保持（INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS）。0 でないと、紐付いていない材料の中身も消える。
    result_retention_days: int


class AppConfigResponse(BaseModel):
    """Read-only retention settings (from environment)."""

    event_retention_days: int
    log_retention_days: int = 7
    metric_retention_days: int
    perf_sample_interval_seconds: int
    chat_web_search_available: bool = False
    chat_attachment_images_available: bool = False
    chat_attachment_max_files: int = 0
    chat_attachment_max_file_bytes: int = 0
    chat_attachment_max_text_chars: int = 0
    mock_mode: bool = False
    diagnostics_enabled: bool = False
    baseline_enabled: bool = False
    baseline_weeks: int = 4
    # Issue #555。available は、機能が有効で、LLM が設定済みで、匿名化が有効のとき真（計画書 7.1）。
    incident_llm_summary_enabled: bool = False
    incident_llm_summary_available: bool = False
    incident_llm_summary_timeout_seconds: float = 0
    alert_evidence: AlertEvidenceConfig | None = None
