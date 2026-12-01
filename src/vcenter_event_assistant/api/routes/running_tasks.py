"""Viewer access to the running and queued vCenter tasks."""

from __future__ import annotations

import base64
import json
import math
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.routes.alarms import ObservationStatus, _status
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import VCenter, VCenterTaskSnapshot
from vcenter_event_assistant.settings import Settings

router = APIRouter(
    prefix="/tasks/running", tags=["tasks"], dependencies=[RequireViewer]
)
_PAGE_SIZE = 50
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


class RunningTaskSummary(BaseModel):
    status: Literal["disabled", "unavailable", "partial", "ready"]
    running_count: int
    queued_count: int
    long_count: int
    vcenters: list[TaskVCenterStatus]


class RunningTaskPage(BaseModel):
    vcenters: list[TaskVCenterStatus]
    items: list[RunningTaskItem]
    next_cursor: str | None


def _is_long(item: dict, now: datetime, running_limit: timedelta) -> bool:
    if item.get("state") == "running":
        at, limit = item.get("started_at"), running_limit
    else:
        at, limit = item.get("queued_at"), _QUEUED_LONG
    return bool(at) and now - as_utc(datetime.fromisoformat(at)) > limit


async def _observations(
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


@router.get("/summary")
async def running_task_summary(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> RunningTaskSummary:
    vcenters, _ = await _observations(session, settings)
    ready = [row for row in vcenters if row.status == "ready"]
    enabled = [row for row in vcenters if row.status != "disabled"]
    if not settings.scheduler_enabled or not settings.running_tasks_enabled:
        status = "disabled"
    elif not ready:
        status = "unavailable"
    elif len(ready) < len(enabled):
        status = "partial"
    else:
        status = "ready"
    return RunningTaskSummary(
        status=status,
        running_count=sum(row.running_count or 0 for row in ready),
        queued_count=sum(row.queued_count or 0 for row in ready),
        long_count=sum(row.long_count or 0 for row in ready),
        vcenters=vcenters,
    )


def _start(item: RunningTaskItem) -> float:
    at = item.started_at if item.state == "running" else item.queued_at
    return as_utc(at).timestamp() if at is not None else float("inf")


GroupKey = tuple[int, float, str, str]


def _groups(
    items: list[RunningTaskItem],
) -> list[tuple[GroupKey, list[RunningTaskItem]]]:
    """親ごとのまとまりに分け、並びの鍵の順に返す。

    まとまりの鍵は (vcenter_id, root_task_key または自分の task_key)。別の vCenter に同じキーが
    あっても混ざらない。並びの鍵は (長時間を含まない, まとまりの最古の開始, vcenter_id, 根のキー)。
    まとまりの中は開始の古い順。
    """
    grouped: dict[tuple[str, str], list[RunningTaskItem]] = {}
    for item in items:
        key = (str(item.vcenter_id), item.root_task_key or item.task_key)
        grouped.setdefault(key, []).append(item)
    ordered: list[tuple[GroupKey, list[RunningTaskItem]]] = []
    for (vcenter, root), members in grouped.items():
        members.sort(key=lambda item: (_start(item), item.task_key))
        sort_key: GroupKey = (
            0 if any(item.is_long for item in members) else 1,
            min(_start(item) for item in members),
            vcenter,
            root,
        )
        ordered.append((sort_key, members))
    ordered.sort(key=lambda entry: entry[0])
    return ordered


def _encode_cursor(as_of: datetime, key: GroupKey) -> str:
    rank, start, vcenter, root = key
    # 開始が無いまとまり（inf）は JSON にできないので null にする。
    payload = [as_of.isoformat(), rank, None if start == float("inf") else start, vcenter, root]
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, GroupKey]:
    try:
        position = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(position, list) or len(position) != 5:
            raise ValueError
        as_of, rank, start, vcenter, root = position
        if (
            rank not in (0, 1)
            or isinstance(rank, bool)
            or not (start is None or isinstance(start, (int, float)))
            or isinstance(start, bool)
            or not isinstance(vcenter, str)
            or not isinstance(root, str)
        ):
            raise ValueError
        start_value = float("inf") if start is None else float(start)
        if start is not None and not math.isfinite(start_value):
            raise ValueError
        return as_utc(datetime.fromisoformat(as_of)), (rank, start_value, vcenter, root)
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise HTTPException(422, "Invalid running task cursor") from exc


@router.get("")
async def running_tasks(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    vcenter_id: uuid.UUID | None = None,
    entity_moid: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
) -> RunningTaskPage:
    """実行中・待ち行列のタスクを、親ごとのまとまりで返す。

    ページはまとまりの境で切る（1 ページ 50 件を目安に、大きなまとまりははみ出す）。カーソルは
    1 ページ目の判定の時刻と、最後に返したまとまりの並びの鍵を持つ。続きは、その鍵より後のまとまりから
    返す（keyset）ので、位置のタスクが終わっても 409 にならない。長時間の判定は 1 ページ目の時刻で
    行うので、ページの間に長時間へ変わったまとまりが飛ばされない。``entity_moid`` で絞ったときは、
    絞った後の一覧でまとまりを作る。
    """
    if entity_moid is not None and vcenter_id is None:
        raise HTTPException(422, "vcenter_id is required with entity_moid")
    after: GroupKey | None = None
    as_of = utcnow()
    if cursor is not None:
        as_of, after = _decode_cursor(cursor)
    vcenters, items = await _observations(
        session, settings, vcenter_id, entity_moid, long_at=as_of
    )
    if vcenter_id is not None and not vcenters:
        raise HTTPException(404, "vCenter not found")
    groups = _groups(items)
    if after is not None:
        groups = [entry for entry in groups if entry[0] > after]
    page: list[RunningTaskItem] = []
    used = 0
    last_key: GroupKey | None = None
    while used < len(groups) and len(page) < _PAGE_SIZE:
        last_key, members = groups[used]
        page.extend(members)
        used += 1
    next_cursor = None
    if used < len(groups) and last_key is not None:
        next_cursor = _encode_cursor(as_of, last_key)
    return RunningTaskPage(vcenters=vcenters, items=page, next_cursor=next_cursor)
