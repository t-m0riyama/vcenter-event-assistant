"""アラームの区間を読む規則。``GET /api/alarms/history`` とタイムラインの結果（Issue #578）で共有する。

pyVmomi を読む収集（``services.alarms``）とは分け、タイムラインの集計から import しても収集の依存を引かない。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.alarms import AlarmIntervalItem, IntervalState
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import VCenter, VCenterAlarmInterval, VCenterAlarmSnapshot
from vcenter_event_assistant.settings import Settings

ALARM_INTERVAL_SECONDS = 120
ObservationStatus = Literal["disabled", "pending", "failed", "stale", "ready"]


def observation_status(
    enabled: bool, failed: bool, last_success: datetime | None, now: datetime
) -> ObservationStatus:
    if not enabled:
        return "disabled"
    if failed:
        return "failed"
    if last_success is None:
        return "pending"
    if now - last_success > timedelta(seconds=2 * ALARM_INTERVAL_SECONDS):
        return "stale"
    return "ready"


def severity_rank():
    """重大を先に並べる順位（重大 0、警告 1）。"""
    return case((VCenterAlarmInterval.max_severity == "red", 0), else_=1)


async def observation_statuses(
    session: AsyncSession, settings: Settings, vcenter_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, ObservationStatus]:
    """vCenter ごとのアラームの観測の状態（開いている区間を open と言い切れるかに使う）。"""
    if not vcenter_ids:
        return {}
    rows = await session.execute(
        select(VCenter.id, VCenter.is_enabled, VCenterAlarmSnapshot.last_success_at, VCenterAlarmSnapshot.last_failure_at)
        .outerjoin(VCenterAlarmSnapshot, VCenterAlarmSnapshot.vcenter_id == VCenter.id)
        .where(VCenter.id.in_(vcenter_ids))
    )
    now = utcnow()
    return {
        vc_id: observation_status(
            settings.scheduler_enabled and settings.alarms_enabled and enabled,
            failure is not None,
            as_utc(success) if success is not None else None,
            now,
        )
        for vc_id, enabled, success, failure in rows.all()
    }


def interval_item(
    row: VCenterAlarmInterval, vcenter_name: str, status: ObservationStatus | None
) -> AlarmIntervalItem:
    """区間の行を応答の 1 件にする。開いている区間は、観測が ready のときだけ open にする。"""
    if row.ended_at is not None:
        state: IntervalState = "cleared" if row.end_reason == "cleared" else "unknown"
    else:
        state = "open" if status == "ready" else "open_unknown"
    return AlarmIntervalItem(
        id=row.id,
        vcenter_id=row.vcenter_id,
        vcenter_name=vcenter_name,
        alarm_key=row.alarm_key,
        alarm_name=row.alarm_name,
        alarm_moid=row.alarm_moid,
        entity_name=row.entity_name,
        entity_moid=row.entity_moid,
        entity_type=row.entity_type,
        triggered_at=as_utc(row.triggered_at),
        last_triggered_at=as_utc(row.last_triggered_at),
        first_seen_at=as_utc(row.first_seen_at),
        last_seen_at=as_utc(row.last_seen_at),
        ended_at=as_utc(row.ended_at) if row.ended_at else None,
        end_reason=row.end_reason,
        gap_count=row.gap_count,
        max_severity=row.max_severity,
        last_severity=row.last_severity,
        acknowledged=row.acknowledged,
        state=state,
    )
