"""Metric time series API schemas."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, field_validator

from vcenter_event_assistant.api.schemas.base import UtcDateTime, _normalize_to_utc


class MetricPoint(BaseModel):
    """Metric sample: ``sampled_at`` is normalized to UTC so JSON uses ``Z`` (JS parses as UTC)."""

    sampled_at: datetime
    value: float
    entity_name: str
    entity_moid: str
    metric_key: str
    vcenter_id: uuid.UUID
    collector_id: str

    @field_validator("sampled_at", mode="before")
    @classmethod
    def sampled_at_to_utc(cls, v: object) -> datetime:
        return _normalize_to_utc(v)


class MetricDefinitionRead(BaseModel):
    collector_id: str
    key: str
    display_name: str
    unit: str
    entity_type: str
    series_mode: str
    category: str
    description: str


class MetricCatalogResponse(BaseModel):
    metrics: list[MetricDefinitionRead]


class MetricSeriesResponse(BaseModel):
    """Paginated metric samples: ``total`` matches filters before ``limit``; ``points`` is capped."""

    points: list[MetricPoint]
    total: int


class MetricKeysResponse(BaseModel):
    """Distinct ``metric_key`` values present in stored samples (optionally scoped to one vCenter)."""

    metric_keys: list[str]


class MetricBaselinePoint(BaseModel):
    """1 つの時間帯の平常の帯。``hour_start`` は時間帯の始まり（UTC）。"""

    hour_start: UtcDateTime
    low: float
    median: float
    high: float
    weeks: int


class MetricBaselineResponse(BaseModel):
    """グラフの平常の帯。帯を作れない時間帯（使える週が 2 つ未満）は ``points`` に入らない。"""

    enabled: bool
    weeks: int
    points: list[MetricBaselinePoint]
