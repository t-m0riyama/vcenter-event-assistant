"""アラームの区間の 1 件の型。``GET /api/alarms/history`` とタイムラインの結果（Issue #578）で共有する。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

IntervalState = Literal["open", "open_unknown", "cleared", "unknown"]
ObservationStatus = Literal["disabled", "pending", "failed", "stale", "ready"]


class AlarmObservation(BaseModel):
    """vCenter ごとのアラームの観測の状態（区間が無いことを「アラームが無かった」と読ませないために残す）。"""

    vcenter_id: uuid.UUID
    vcenter_name: str
    status: ObservationStatus


class AlarmIntervalItem(BaseModel):
    id: uuid.UUID
    vcenter_id: uuid.UUID
    vcenter_name: str
    alarm_key: str
    alarm_name: str
    alarm_moid: str
    entity_name: str
    entity_moid: str
    entity_type: str
    triggered_at: datetime
    last_triggered_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime
    ended_at: datetime | None
    end_reason: Literal["cleared", "unknown"] | None
    gap_count: int
    max_severity: Literal["red", "yellow"]
    last_severity: Literal["red", "yellow"]
    acknowledged: bool | None
    state: IntervalState
