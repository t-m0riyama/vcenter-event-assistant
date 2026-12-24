"""Aggregated dashboard data."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.schemas import (
    DashboardSummary,
    EventTypeCountRow,
    HighCpuHostRow,
    HighMemHostRow,
)
from vcenter_event_assistant.api.schemas.dashboard import (
    DashboardAttention,
    DashboardDetectedPatternGroupSummary,
    DashboardDetectedPatternRow,
    DashboardDetectedPatterns,
    DashboardFiringAlertRow,
    DashboardFiringAlerts,
    NewFiredAlertRow,
    NewFiredAlerts,
    NewRedAlarmRow,
    NewRedAlarmMark,
    NewRedAlarms,
)
from vcenter_event_assistant.api.schemas.base import UtcDateTime
from vcenter_event_assistant.db.models import EventRecord, VCenter
from vcenter_event_assistant.services.dashboard_attention import (
    ATTENTION_ROWS_LIMIT,
    count_firing_alerts,
    detected_patterns_last_24h,
    latest_alarm_seen_at,
    latest_fired_history_id,
    latest_fired_occurred_at,
    read_firing_alerts,
    read_new_fired,
    read_new_red_alarms,
)
from vcenter_event_assistant.services.event_patterns.grouping import DetectionGroup, DetectionRow
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.services.vcenter_labels import load_vcenter_labels_map
from vcenter_event_assistant.services.event_type_guide_attach import (
    attach_type_guides_to_event_reads,
    attach_type_guides_to_event_type_count_rows,
)
from vcenter_event_assistant.services.metric_ranking import (
    metric_samples_to_high_host_rows,
    query_top_event_type_buckets,
    query_top_metric_hosts,
)

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

_TOP_EVENT_TYPES_LIMIT = 10


@router.get("/attention", dependencies=[RequireViewer], response_model=DashboardAttention)
async def dashboard_attention(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
    fired_after_id: Annotated[int | None, Query(ge=0)] = None,
    red_alarms_after: Annotated[UtcDateTime | None, Query()] = None,
    fired_after_at: Annotated[UtcDateTime | None, Query()] = None,
) -> DashboardAttention:
    """タブのアテンションドット用の軽量カウント。summary と違い一覧やガイドは返さない。

    画面を開いている間の新しいアラートの知らせ（Issue #556）にも使う。基準を渡したときだけ、
    それより後に発火したアラートと、新しく見えた重大アラームを返す（行は上限まで、件数は全部）。
    発火の基準は ``fired_after_id`` と、任意で ``fired_after_at``（基準を取った応答の
    ``latest_fired_occurred_at``）の組。``fired_after_at`` を併せて渡すと、消した行の id を SQLite が使い回したときも
    数える。
    """
    day_ago = datetime.now(timezone.utc) - timedelta(hours=24)
    notable = await session.execute(
        select(func.count())
        .select_from(EventRecord)
        .where(EventRecord.occurred_at >= day_ago, EventRecord.notable_score >= 40)
    )
    # 返す基準を先に読み、結果はその基準で上から区切る（基準を読んだ後に確定した行は、次の問い合わせで数える）
    fired_upto_id = await latest_fired_history_id(session)
    fired_upto_at = await latest_fired_occurred_at(session)
    alarm_upto = await latest_alarm_seen_at(session, red_alarms_after)
    new_fired = (
        None
        if fired_after_id is None
        else await _new_fired(session, settings, fired_after_id, fired_after_at, fired_upto_id, fired_upto_at)
    )
    new_red_alarms = (
        None if red_alarms_after is None or alarm_upto is None else await _new_red_alarms(session, red_alarms_after, alarm_upto)
    )
    return DashboardAttention(
        notable_events_last_24h=int(notable.scalar_one() or 0),
        firing_alerts=await count_firing_alerts(session),
        latest_fired_history_id=fired_upto_id,
        latest_fired_occurred_at=fired_upto_at,
        latest_alarm_seen_at=alarm_upto,
        new_fired=new_fired,
        new_red_alarms=new_red_alarms,
    )


async def _new_fired(
    session: AsyncSession,
    settings: Settings,
    after_id: int,
    after_at: datetime | None,
    upto_id: int | None,
    upto_at: datetime | None,
) -> NewFiredAlerts:
    fired = await read_new_fired(
        session, after_id, settings.perf_sample_interval_seconds, after_at, upto_id=upto_id, upto_at=upto_at
    )
    return NewFiredAlerts(
        total=fired.total,
        items=[
            NewFiredAlertRow(
                id=item.id,
                rule_id=item.rule_id,
                rule_name=item.rule.name if item.rule else None,
                rule_type=item.rule.rule_type if item.rule else "",
                alert_level=item.alert_level,
                context_key=item.context_key,
                occurred_at=item.occurred_at,
                vcenter_id=str(target.vcenter_id) if target.vcenter_id else None,
                entity_moid=target.entity_moid,
                entity_name=target.entity_name,
                scope_name=target.scope_name,
                target_label=target.target_label,
                condition=item.condition,
            )
            for item, target in fired.rows
        ],
    )


async def _new_red_alarms(session: AsyncSession, after: datetime, upto: datetime) -> NewRedAlarms:
    alarms = await read_new_red_alarms(session, after, upto=upto)
    return NewRedAlarms(
        total=alarms.total,
        items=[
            NewRedAlarmRow(
                id=row.id,
                vcenter_id=row.vcenter_id,
                alarm_name=row.alarm_name,
                entity_name=row.entity_name,
                entity_moid=row.entity_moid,
                triggered_at=row.triggered_at,
                first_seen_at=row.first_seen_at,
            )
            for row in alarms.rows
        ],
        marks=[NewRedAlarmMark(id=row_id, first_seen_at=seen) for row_id, seen in alarms.marks],
    )


# 概要の「対処が必要なもの」（Issue #542）。区画ごとに要求を分け、1 つの区画の失敗（PostgreSQL では
# 失敗した問い合わせのトランザクションは以後使えない）がほかの区画と概要の本体に及ばないようにする。
# タブの印の /attention は、自動更新の設定によらず全タブで 60 秒ごとに呼ぶので、ここには混ぜない。


@router.get("/firing-alerts", dependencies=[RequireViewer], response_model=DashboardFiringAlerts)
async def dashboard_firing_alerts(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> DashboardFiringAlerts:
    """有効なルールで発火中のアラートの数と、重大度の高い順・新しい順の先頭の行。"""
    firing = await read_firing_alerts(session, settings.perf_sample_interval_seconds)
    labels = await load_vcenter_labels_map(
        session, {row.target.vcenter_id for row in firing.rows if row.target.vcenter_id is not None}
    )
    return DashboardFiringAlerts(
        total=firing.total,
        enabled_rule_count=firing.enabled_rule_count,
        items=[
            DashboardFiringAlertRow(
                rule_id=row.rule.id,
                rule_name=row.rule.name,
                rule_type=row.rule.rule_type,
                alert_level=row.rule.alert_level,
                context_key=row.state.context_key,
                fired_at=row.state.fired_at,
                vcenter_id=row.target.vcenter_id,
                vcenter_name=labels.get(row.target.vcenter_id) if row.target.vcenter_id else None,
                entity_moid=row.target.entity_moid,
                entity_name=row.target.entity_name,
                scope_kind=row.target.scope_kind,
                scope_value=row.target.scope_value,
                scope_name=row.target.scope_name,
                target_label=row.target.target_label,
                condition=row.state.condition,
                stage=row.state.stage,
            )
            for row in firing.rows
        ],
    )


@router.get("/detected-patterns", dependencies=[RequireViewer], response_model=DashboardDetectedPatterns)
async def dashboard_detected_patterns(
    session: AsyncSession = Depends(get_session),
) -> DashboardDetectedPatterns:
    """全 vCenter で直近 24 時間に検知した障害パターンの数と、先頭の行。判定は短い間だけ覚えて使い回す。"""
    result = await detected_patterns_last_24h(session)
    # まとまり（Issue #573）を 1 行と数えてから先頭の行に切る。
    kept = result.rows[:ATTENTION_ROWS_LIMIT]
    labels = await load_vcenter_labels_map(session, {row.vcenter_id for row in kept})

    def item(row: DetectionRow) -> DashboardDetectedPatternRow:
        # まとまりの行でも、検知の項目には代表のメンバー（表示の順の先頭）の値を入れる（古い画面のため）。
        d = row.members[0] if isinstance(row, DetectionGroup) else row
        group = None
        if isinstance(row, DetectionGroup):
            cluster = row.scope.kind == "cluster"
            group = DashboardDetectedPatternGroupSummary(
                scope_kind=row.scope.kind,
                scope_moid=row.scope.value if cluster else None,
                scope_name=result.relations.cluster_name(row.vcenter_id, row.scope.value) if cluster else None,
                device_id=row.display_device_id,
                host_count=row.host_count,
                first_utc=row.first_utc,
                last_utc=row.last_utc,
                event_count=row.event_count,
            )
        return DashboardDetectedPatternRow(
            pattern_id=d.pattern.id,
            title=d.pattern.title,
            level=d.pattern.level,
            vcenter_id=d.vcenter_id,
            vcenter_name=labels.get(d.vcenter_id),
            entity_moid=d.entity_moid,
            entity_name=d.entity_name,
            entity_type=d.entity_type,
            first_utc=d.first_utc,
            last_utc=d.last_utc,
            event_count=len(d.event_ids),
            device_id=d.device_id,
            group=group,
        )

    return DashboardDetectedPatterns(
        total=len(result.detections),
        rows_total=len(result.rows),
        pattern_count=result.pattern_count,
        omitted_patterns=result.omitted,
        evaluated_at=result.evaluated_at,
        items=[item(row) for row in kept],
    )


@router.get("/summary", dependencies=[RequireViewer], response_model=DashboardSummary)
async def dashboard_summary(
    session: AsyncSession = Depends(get_session),
    top_notable_min_score: Annotated[
        int,
        Query(
            ge=0,
            le=100,
            description=(
                "概要の要注意イベント（上位）一覧に含める notable_score の下限（0〜100）。"
                "0 は下限なし（スコア 0 も含む）。"
            ),
        ),
    ] = 1,
) -> DashboardSummary:
    now = datetime.now(timezone.utc)
    day_ago = now - timedelta(hours=24)

    vc_count = await session.execute(select(func.count()).select_from(VCenter))
    ev_24 = await session.execute(
        select(func.count()).select_from(EventRecord).where(EventRecord.occurred_at >= day_ago)
    )
    notable_24 = await session.execute(
        select(func.count())
        .select_from(EventRecord)
        .where(EventRecord.occurred_at >= day_ago, EventRecord.notable_score >= 40)
    )

    # 直近24h の時間別件数（概要カードのスパークライン用）。index 0 が最古、23 が直近 1 時間。
    # DB 方言依存の日時関数を避け、occurred_at を取得して Python 側でバケット集計する。
    hourly_q = await session.execute(
        select(EventRecord.occurred_at, EventRecord.notable_score).where(
            EventRecord.occurred_at >= day_ago
        )
    )
    events_hourly = [0] * 24
    notable_hourly = [0] * 24
    for occurred_at, score in hourly_q.all():
        if occurred_at.tzinfo is None:
            occurred_at = occurred_at.replace(tzinfo=timezone.utc)
        idx = min(23, max(0, int((occurred_at - day_ago).total_seconds() // 3600)))
        events_hourly[idx] += 1
        if (score or 0) >= 40:
            notable_hourly[idx] += 1

    # 直近24h の要注意イベント上位。notable_score がクエリ下限未満の行は除外する。
    top_q = await session.execute(
        select(EventRecord)
        .where(
            EventRecord.occurred_at >= day_ago,
            EventRecord.notable_score >= top_notable_min_score,
        )
        .order_by(EventRecord.notable_score.desc(), EventRecord.occurred_at.desc())
        .limit(10)
    )
    top = list(top_q.scalars().all())

    bucket_results = await query_top_event_type_buckets(
        session,
        [EventRecord.occurred_at >= day_ago],
        limit=_TOP_EVENT_TYPES_LIMIT,
    )
    top_event_types = [
        EventTypeCountRow(
            event_type=b.event_type,
            event_count=b.event_count,
            max_notable_score=b.max_notable_score,
        )
        for b in bucket_results
    ]
    top_event_types = await attach_type_guides_to_event_type_count_rows(session, top_event_types)

    cpu_rows = await query_top_metric_hosts(session, "host.cpu.usage_pct", day_ago)
    mem_rows = await query_top_metric_hosts(session, "host.mem.usage_pct", day_ago)

    ids_for_label = {r.vcenter_id for r in cpu_rows} | {r.vcenter_id for r in mem_rows}
    label_map = await load_vcenter_labels_map(session, ids_for_label)

    high_cpu = metric_samples_to_high_host_rows(cpu_rows, label_map, row_class=HighCpuHostRow)
    high_mem = metric_samples_to_high_host_rows(mem_rows, label_map, row_class=HighMemHostRow)

    top_notable_events = await attach_type_guides_to_event_reads(session, top)

    return DashboardSummary(
        vcenter_count=int(vc_count.scalar_one() or 0),
        events_last_24h=int(ev_24.scalar_one() or 0),
        notable_events_last_24h=int(notable_24.scalar_one() or 0),
        events_last_24h_hourly=events_hourly,
        notable_events_last_24h_hourly=notable_hourly,
        top_notable_events=top_notable_events,
        high_cpu_hosts=high_cpu,
        high_mem_hosts=high_mem,
        top_event_types_24h=top_event_types,
    )
