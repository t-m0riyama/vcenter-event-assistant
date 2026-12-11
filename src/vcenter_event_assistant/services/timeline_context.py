"""タイムラインの結果に足す 3 つ（影響範囲・原因 VM・アラームの区間）を集め、大きさの上限に収める（Issue #578）。

計画書 docs/plans/2026-12-10-detection-history-and-evidence.md の 5.1・5.3・5.5。手動の保存・タイムラインの出力
（PR G1）と、発火時の材料（Issue #577 の PR E1）がこれを呼ぶ。画面の要求（``/view``）では集めない。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.alarms import AlarmObservation
from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineAlarmIntervals,
    IncidentTimelineViewResponse,
    TimelineContextSection,
)
from vcenter_event_assistant.api.schemas.inventory import InventoryImpactResponse, InventoryTopVmsResponse
from vcenter_event_assistant.db.models import VCenter, VCenterAlarmInterval
from vcenter_event_assistant.services.alarm_intervals import interval_item, observation_statuses, severity_rank
from vcenter_event_assistant.services.inventory_impact import get_inventory_impact
from vcenter_event_assistant.services.top_vms import get_top_vms
from vcenter_event_assistant.settings import Settings

# 足す順（上限に収まる節だけを、この順に足す。計画書 5.3）。
SECTION_ORDER: tuple[TimelineContextSection, ...] = ("impact", "top_vms", "alarm_intervals")
ALARM_INTERVAL_LIMIT = 200


@dataclass(frozen=True)
class TimelineContext:
    impact: InventoryImpactResponse | None
    top_vms: InventoryTopVmsResponse | None
    alarm_intervals: IncidentTimelineAlarmIntervals | None


async def collect_timeline_context(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: uuid.UUID | None,
    entity_moid: str | None,
    at: datetime,
    from_time: datetime,
    to_time: datetime,
) -> TimelineContext:
    """影響範囲と原因 VM は moid で絞ったときだけ（原因 VM は対象がホストのときだけ）。区間はいつも集める。"""
    impact = top_vms = None
    if vcenter_id is not None and entity_moid is not None:
        impact = await get_inventory_impact(
            session, settings, vcenter_id=vcenter_id, moid=entity_moid, at=at, from_time=from_time, to_time=to_time
        )
        if impact is not None:
            # LUN のグループは本体では読まないが、入れないことをここでも固定する（計画書 1.8）。
            impact.luns = None
        vms = await get_top_vms(
            session, vcenter_id=vcenter_id, host_moid=entity_moid, from_time=from_time, to_time=to_time
        )
        top_vms = vms if vms is not None and vms.is_host else None
    alarm_intervals = await read_alarm_intervals(
        session, settings, vcenter_id=vcenter_id, entity_moid=entity_moid, from_time=from_time, to_time=to_time
    )
    return TimelineContext(impact=impact, top_vms=top_vms, alarm_intervals=alarm_intervals)


async def read_alarm_intervals(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: uuid.UUID | None,
    entity_moid: str | None,
    from_time: datetime,
    to_time: datetime,
) -> IncidentTimelineAlarmIntervals:
    """``GET /api/alarms/history`` と同じ重なりの条件と並び。1 ページではなく上限の件数まで読む。"""
    model = VCenterAlarmInterval
    scope = [model.triggered_at < to_time, model.last_seen_at >= from_time]
    if vcenter_id is not None:
        scope.append(model.vcenter_id == vcenter_id)
        if entity_moid is not None:
            scope.append(model.entity_moid == entity_moid)
    total = int(await session.scalar(select(func.count()).select_from(model).where(*scope)) or 0)
    rows = (
        await session.execute(
            select(model, VCenter.name)
            .join(VCenter, VCenter.id == model.vcenter_id)
            .where(*scope)
            .order_by(severity_rank(), model.triggered_at.desc(), model.id)
            .limit(ALARM_INTERVAL_LIMIT)
        )
    ).all()
    # 区間が 0 件でも、読んだ範囲の vCenter の観測の状態を残す（観測していなければ「無かった」とは言えない）。
    vcenters = (
        await session.execute(
            select(VCenter.id, VCenter.name)
            .where(*([VCenter.id == vcenter_id] if vcenter_id is not None else []))
            .order_by(VCenter.name, VCenter.id)
        )
    ).all()
    statuses = await observation_statuses(session, settings, {vc_id for vc_id, _ in vcenters})
    observations = [
        AlarmObservation(vcenter_id=vc_id, vcenter_name=name, status=statuses[vc_id])
        for vc_id, name in vcenters
        if vc_id in statuses
    ]
    items = [interval_item(row, name, statuses.get(row.vcenter_id)) for row, name in rows]
    return IncidentTimelineAlarmIntervals(
        items=items, total=total, truncated=total > len(items), observations=observations
    )


def with_timeline_context(result: IncidentTimelineViewResponse, context: TimelineContext) -> IncidentTimelineViewResponse:
    """集めた 3 つを結果に入れる。大きさの判定は経路ごとに ``fit_timeline_context`` で行う。"""
    return result.model_copy(
        update={
            "impact": context.impact,
            "top_vms": context.top_vms,
            "alarm_intervals": context.alarm_intervals,
            "omitted_sections": [],
        }
    )


def fit_timeline_context(
    result: IncidentTimelineViewResponse, fits: Callable[[IncidentTimelineViewResponse], bool]
) -> IncidentTimelineViewResponse | None:
    """足す前の結果が上限を超えるなら None（今と同じ扱いにする）。収まるなら、収まる節だけを足す（計画書 5.3）。

    外した節の名前（``omitted_sections``）も含めて測る。各段では、まだ決めていない節も外したものとして名前を
    入れて測るので、後から名前が増えて上限を超えることは無い。名前さえ入らないとき（数十バイトの帯）は、
    足す前の結果をそのまま返す。4 つの欄は None なら直列化で外れるので、この PR の前と同じ大きさになる。
    ``omitted_sections`` の欄が無い保存は、この機能の前の保存と区別できない（報告書はどちらとも取れる書き方にする）。
    """
    collected = [name for name in SECTION_ORDER if getattr(result, name) is not None]
    # ふつうは全部入りが収まる。そのときは 1 回測るだけにする（全部入りが収まれば足す前の結果も収まる）。
    full = result.model_copy(update={"omitted_sections": []})
    if fits(full):
        return full
    blank: dict[str, object] = {name: None for name in (*SECTION_ORDER, "omitted_sections")}
    base = result.model_copy(update=blank)
    if not fits(base):
        return None
    fitted = base.model_copy(update={"omitted_sections": collected})
    if not fits(fitted):
        return base
    accepted: list[TimelineContextSection] = []
    for name in collected:
        candidate = base.model_copy(
            update={
                **{section: getattr(result, section) for section in (*accepted, name)},
                "omitted_sections": [section for section in collected if section not in accepted and section != name],
            }
        )
        if fits(candidate):
            accepted.append(name)
            fitted = candidate
    return fitted
