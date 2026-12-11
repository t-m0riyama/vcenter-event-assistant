"""Viewer access to the running and queued vCenter tasks."""

from __future__ import annotations

import base64
import json
import math
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.services.running_tasks import (
    RunningTaskItem,
    TaskVCenterStatus,
    running_task_observations,
)
from vcenter_event_assistant.settings import Settings

router = APIRouter(
    prefix="/tasks/running", tags=["tasks"], dependencies=[RequireViewer]
)
_PAGE_SIZE = 50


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


@router.get("/summary")
async def running_task_summary(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> RunningTaskSummary:
    vcenters, _ = await running_task_observations(session, settings)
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
    vcenters, items = await running_task_observations(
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
