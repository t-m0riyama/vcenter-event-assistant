"""vCenter ごとの実行中・待ちのタスクの観測（ルートと、発火時の材料（Issue #577）で共有する）。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import VCenter, VCenterTaskSnapshot
from vcenter_event_assistant.services.alarm_intervals import ObservationStatus
from vcenter_event_assistant.services.alarm_intervals import observation_status as _status
from vcenter_event_assistant.settings import Settings

# 待ち行列で 10 分続くのは閾値に関係なく異常なので、設定にしない。
_QUEUED_LONG = timedelta(minutes=10)


class RunningTaskItem(BaseModel):
    vcenter_id: uuid.UUID
    task_key: str
    operation: str
    state: Literal["queued", "running"]
    entity_moid: str | None = None
    entity_type: str | None = None
    entity_name: str | None = None
    queued_at: datetime | None = None
    started_at: datetime | None = None
    progress: int | None = None
    cancelable: bool | None = None
    reason: str
    user_name: str | None = None
    parent_task_key: str | None = None
    root_task_key: str | None = None
    # 応答のときに決める。保存しないので、閾値を変えるとすぐ反映される。
    is_long: bool


class TaskVCenterStatus(BaseModel):
    vcenter_id: uuid.UUID
    vcenter_name: str
    status: ObservationStatus
    last_success_at: datetime | None
    running_count: int | None
    queued_count: int | None
    long_count: int | None
    truncated: bool
    dropped_count: int


def _is_long(item: dict, now: datetime, running_limit: timedelta) -> bool:
    if item.get("state") == "running":
        at, limit = item.get("started_at"), running_limit
    else:
        at, limit = item.get("queued_at"), _QUEUED_LONG
    return bool(at) and now - as_utc(datetime.fromisoformat(at)) > limit


async def running_task_observations(
    session: AsyncSession,
    settings: Settings,
    vcenter_id: uuid.UUID | None = None,
    entity_moid: str | None = None,
    long_at: datetime | None = None,
) -> tuple[list[TaskVCenterStatus], list[RunningTaskItem]]:
    model = VCenterTaskSnapshot
    statement = (
        select(VCenter.id, VCenter.name, VCenter.is_enabled, model)
        .outerjoin(model)
        .order_by(VCenter.name, VCenter.id)
    )
    if vcenter_id is not None:
        statement = statement.where(VCenter.id == vcenter_id)
    rows = (await session.execute(statement)).all()
    now = utcnow()
    # 長時間の判定の時刻。ページの続きでは 1 ページ目の時刻を使う。状態（stale）は常に今で決める。
    long_now = long_at or now
    running_limit = timedelta(minutes=settings.running_task_long_minutes)
    summaries: list[TaskVCenterStatus] = []
    items: list[RunningTaskItem] = []
    for vc_id, name, enabled, snapshot in rows:
        last_success = (
            as_utc(snapshot.last_success_at)
            if snapshot and snapshot.last_success_at
            else None
        )
        status = _status(
            settings.scheduler_enabled and settings.running_tasks_enabled and enabled,
            bool(snapshot and snapshot.last_failure_at),
            last_success,
            now,
        )
        has_result = (
            snapshot is not None and last_success is not None and status != "disabled"
        )
        current = (
            [
                RunningTaskItem(
                    vcenter_id=vc_id,
                    is_long=_is_long(item, long_now, running_limit),
                    **item,
                )
                for item in snapshot.items
                if entity_moid is None or item.get("entity_moid") == entity_moid
            ]
            if has_result and snapshot is not None
            else []
        )
        running = sum(item.state == "running" for item in current)
        summaries.append(
            TaskVCenterStatus(
                vcenter_id=vc_id,
                vcenter_name=name,
                status=status,
                last_success_at=last_success,
                running_count=running if has_result else None,
                queued_count=len(current) - running if has_result else None,
                long_count=sum(item.is_long for item in current) if has_result else None,
                truncated=bool(has_result and snapshot and snapshot.truncated),
                dropped_count=(
                    int(snapshot.dropped_count or 0) if has_result and snapshot else 0
                ),
            )
        )
        items.extend(current)
    return summaries, items
