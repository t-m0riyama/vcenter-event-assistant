"""1 時間単位の集計のジョブと保持。

印の付いた時間帯だけを、生データから数え直す。印ごとに「印の version を読む → 数え直す → version が
変わっていなければ印を消す」を 1 つのトランザクションで行うので、途中で止まっても印は残る。
数え直しの最中にコミットされた書き込みは version を進めているので、印は消えずに次の回で数え直される。
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, case, delete, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import (
    BaselineDirtyHour,
    BaselineRollupState,
    EventCollectionSpan,
    EventRecord,
    HourlyCoverage,
    HourlyEventCount,
    HourlyEventCoverage,
    HourlyLogCount,
    HourlyMetricStat,
    LogRecord,
    MetricSample,
    MetricSeries,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.baseline.dirty import SOURCES, Source, upsert_dirty_hours
from vcenter_event_assistant.services.baseline.hours import HOUR, hour_starts, sub_hour_offset_seconds
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.services.log_patterns.severity import WARNING_RANK, severity_rank_sql
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

ROLLUP_INTERVAL_SECONDS = 600
ROLLUP_STATE_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"VEA baseline rollup state").digest()[:8], "big", signed=True
)
_STATE_ID = 1
# エラー以上（タイムラインの「エラーログ」と同じ。error / err / critical / fatal / panic など）。
_ERROR_RANK = WARNING_RANK + 1
# 集計するメトリクスの対象の種別。VM のメトリクス（案 4）は範囲外。
_METRIC_ENTITY_TYPE = "HostSystem"


def _postgres(session: AsyncSession) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _retention_days(settings: Settings, source: Source) -> int:
    if source == "event":
        return settings.event_retention_days
    if source == "metric":
        return settings.metric_retention_days
    return settings.log_retention_days


def freeze_boundary(settings: Settings, source: Source, now: datetime) -> datetime:
    """これより前に始まる時間帯は、生データが掃除で消え始めているので数え直さない。"""
    return now - timedelta(days=_retention_days(settings, source)) + timedelta(hours=settings.purge_interval_hours)


async def rollup_hourly(settings: Settings) -> None:
    """スケジューラから呼ぶ集計のジョブ。"""
    try:
        recounted = await run_rollup(settings)
        if recounted:
            logger.info("baseline rollup recounted hours=%s", recounted)
    except Exception:
        logger.exception("baseline rollup failed")


async def run_rollup(settings: Settings, *, now: datetime | None = None) -> int:
    """印の付いた時間帯を数え直し、数え直した数を返す。"""
    if not settings.baseline_enabled:
        return 0
    now = as_utc(now) if now is not None else utcnow()
    tz, tz_name = resolve_digest_timezone(settings)
    if not await _prepare_state(settings, tz, tz_name, now):
        return 0
    async with session_scope(settings=settings) as session:
        keys = (await session.execute(
            select(BaselineDirtyHour.vcenter_id, BaselineDirtyHour.source, BaselineDirtyHour.hour_start)
            .order_by(BaselineDirtyHour.hour_start, BaselineDirtyHour.source)
        )).all()
    # 1 回のジョブでは、始めた時点の印だけを処理する。処理中に付いた印は次の回で数え直す。
    recounted = 0
    for vcenter_id, source, hour in keys:
        try:
            recounted += await _recount_marked(settings, vcenter_id, source, as_utc(hour), now)
        except Exception:
            logger.exception(
                "baseline recount failed vcenter_id=%s source=%s hour_start=%s", vcenter_id, source, hour
            )
    return recounted


async def _prepare_state(settings: Settings, tz: ZoneInfo, tz_name: str, now: datetime) -> bool:
    """最初の回とタイムゾーンを変えたときに、生データの残る範囲の時間帯へ印を付ける。"""
    async with session_scope(settings=settings) as session:
        if _postgres(session):
            acquired = await session.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": ROLLUP_STATE_LOCK_KEY}
            )
            if not acquired:
                logger.info("skipping baseline rollup: another instance is preparing the state")
                return False
        state = await session.get(BaselineRollupState, _STATE_ID)
        if state is not None and state.timezone == tz_name:
            return True
        if state is not None and _same_hour_boundary(state.timezone, tz, now):
            state.timezone = tz_name
            return True
        if state is not None:
            # 時間帯の区切りがずれるので、作った集計は比べられない。ならし期間からやり直す。
            logger.warning(
                "baseline hour boundaries changed timezone=%s -> %s; rebuilding rollups", state.timezone, tz_name
            )
            await _delete_all_rollups(session)
        else:
            state = BaselineRollupState(id=_STATE_ID, timezone=tz_name, started_at=now)
            session.add(state)
        state.timezone = tz_name
        state.started_at = now
        vcenter_ids = (await session.scalars(select(VCenter.id))).all()
        await upsert_dirty_hours(session, (
            (vcenter_id, source, hour)
            for vcenter_id in vcenter_ids
            for source in SOURCES
            for hour in hour_starts(freeze_boundary(settings, source, now), now + HOUR, tz)
        ))
    return True


def _same_hour_boundary(previous: str, tz: ZoneInfo, now: datetime) -> bool:
    try:
        previous_tz = ZoneInfo(previous)
    except (KeyError, ValueError):
        return False
    return sub_hour_offset_seconds(previous_tz, now) == sub_hour_offset_seconds(tz, now)


async def _delete_all_rollups(session: AsyncSession) -> None:
    # 取りきった範囲（event_collection_spans）は UTC の事実なので残し、数え直す時間帯の記録をそこから作り直す。
    for model in (
        HourlyMetricStat, MetricSeries, HourlyEventCount, HourlyLogCount, HourlyCoverage, HourlyEventCoverage,
        BaselineDirtyHour,
    ):
        await session.execute(delete(model))


async def _recount_marked(
    settings: Settings, vcenter_id: UUID, source: Source, hour: datetime, now: datetime
) -> int:
    """1 つの印を処理する。数え直したら 1 を返す。"""
    key = (
        BaselineDirtyHour.vcenter_id == vcenter_id,
        BaselineDirtyHour.source == source,
        BaselineDirtyHour.hour_start == hour,
    )
    async with session_scope(settings=settings) as session:
        query = select(BaselineDirtyHour.version).where(*key)
        if _postgres(session):
            # 書き込み中のトランザクションが印をロックしていれば、次の回に回す。別のインスタンスとも重ならない。
            query = query.with_for_update(skip_locked=True)
        version = await session.scalar(query)
        if version is None:
            return 0
        recounted = 0
        if hour >= freeze_boundary(settings, source, now):
            if source == "event":
                await _recount_events(session, vcenter_id, hour)
            elif source == "metric":
                await _recount_metrics(session, settings, vcenter_id, hour)
            else:
                await _recount_logs(session, vcenter_id, hour)
            recounted = 1
        await session.execute(delete(BaselineDirtyHour).where(*key, BaselineDirtyHour.version == version))
        return recounted


async def _recount_events(session: AsyncSession, vcenter_id: UUID, hour: datetime) -> None:
    end = hour + HOUR
    await session.execute(delete(HourlyEventCount).where(
        HourlyEventCount.vcenter_id == vcenter_id, HourlyEventCount.hour_start == hour,
    ))
    rows = (await session.execute(
        select(EventRecord.event_type, func.count())
        .where(EventRecord.vcenter_id == vcenter_id, EventRecord.occurred_at >= hour, EventRecord.occurred_at < end)
        .group_by(EventRecord.event_type)
    )).all()
    if rows:
        await session.execute(HourlyEventCount.__table__.insert(), [
            {"vcenter_id": vcenter_id, "hour_start": hour, "event_type": event_type, "event_count": count}
            for event_type, count in rows
        ])
    await _refresh_coverage(session, vcenter_id, hour)
    await _refresh_event_coverage(session, vcenter_id, hour)


async def _refresh_event_coverage(session: AsyncSession, vcenter_id: UUID, hour: datetime) -> None:
    """コレクタごとに、その時間帯のイベントを取っていたかを記録する（Issue #443）。

    ``complete`` は、1 つの範囲が時間帯を丸ごと含むか（続いた範囲は 1 行にまとまる）。行は消さず、
    ``complete`` は下げない。範囲の行が置き換わった後に古い時間帯を数え直しても、記録を失わないため。
    数え直せない古い時間帯（``freeze_boundary`` より前）には書かないので、長い失敗の後に取り直した
    時間帯は「0 件」ではなく「記録が無い」になる。
    """
    end = hour + HOUR
    rows = (await session.execute(
        select(EventCollectionSpan.collector_id, EventCollectionSpan.span_start, EventCollectionSpan.span_end)
        .where(
            EventCollectionSpan.vcenter_id == vcenter_id,
            EventCollectionSpan.span_start < end,
            EventCollectionSpan.span_end > hour,
        )
    )).all()
    complete: dict[str, bool] = {}
    for collector_id, span_start, span_end in rows:
        whole = as_utc(span_start) <= hour and as_utc(span_end) >= end
        complete[collector_id] = complete.get(collector_id, False) or whole
    if not complete:
        return
    insert = pg_insert if _postgres(session) else sqlite_insert
    stmt = insert(HourlyEventCoverage)
    stmt = stmt.on_conflict_do_update(
        index_elements=["vcenter_id", "collector_id", "hour_start"],
        set_={"complete": or_(HourlyEventCoverage.complete, stmt.excluded.complete)},
    )
    # 行のロックの順を揃える（複数のインスタンスが同じ時間帯を数え直すとき）。
    await session.execute(stmt, [
        {"vcenter_id": vcenter_id, "collector_id": collector_id, "hour_start": hour, "complete": whole}
        for collector_id, whole in sorted(complete.items())
    ])


def metric_key_condition(
    settings: Settings, column: ColumnElement[str] | None = None,
) -> ColumnElement[bool]:
    """集計の対象の指標の条件（``BASELINE_METRIC_KEYS``。末尾 * は前方一致、ほかは完全一致）。

    ``column`` は指標のキーの列（既定は ``MetricSample.metric_key``）。判定を Python で行う
    ``metric_key_is_aggregated`` と同じ規則にする（テストで両方を比べる）。
    """
    key = MetricSample.metric_key if column is None else column
    conditions: list[ColumnElement[bool]] = []
    for pattern in settings.baseline_metric_key_patterns():
        if pattern.endswith("*"):
            conditions.append(key.startswith(pattern[:-1], autoescape=True))
        else:
            conditions.append(key == pattern)
    return or_(*conditions)


def metric_key_is_aggregated(settings: Settings, metric_key: str) -> bool:
    """指標が平常の帯の集計の対象か（``metric_key_condition`` と同じ規則）。帯の応答の ``aggregated`` に使う。"""
    return any(
        metric_key.startswith(pattern[:-1]) if pattern.endswith("*") else metric_key == pattern
        for pattern in settings.baseline_metric_key_patterns()
    )


async def _recount_metrics(session: AsyncSession, settings: Settings, vcenter_id: UUID, hour: datetime) -> None:
    end = hour + HOUR
    await session.execute(delete(HourlyMetricStat).where(
        HourlyMetricStat.hour_start == hour,
        HourlyMetricStat.series_id.in_(select(MetricSeries.id).where(MetricSeries.vcenter_id == vcenter_id)),
    ))
    rows = (await session.execute(
        select(
            MetricSample.entity_moid,
            MetricSample.metric_key,
            func.max(MetricSample.entity_name),
            func.count(),
            func.sum(MetricSample.value),
            func.min(MetricSample.value),
            func.max(MetricSample.value),
        )
        .where(
            MetricSample.vcenter_id == vcenter_id,
            MetricSample.sampled_at >= hour,
            MetricSample.sampled_at < end,
            MetricSample.entity_type == _METRIC_ENTITY_TYPE,
            metric_key_condition(settings),
        )
        .group_by(MetricSample.entity_moid, MetricSample.metric_key)
        # 系列の行をロックする順を揃え、複数のインスタンスが同じ vCenter を数え直すときのデッドロックを避ける。
        .order_by(MetricSample.entity_moid, MetricSample.metric_key)
    )).all()
    insert = pg_insert if _postgres(session) else sqlite_insert
    stats = []
    for entity_moid, metric_key, entity_name, count, total, low, high in rows:
        upsert = insert(MetricSeries).values(
            vcenter_id=vcenter_id,
            entity_moid=entity_moid,
            metric_key=metric_key,
            entity_type=_METRIC_ENTITY_TYPE,
            entity_name=entity_name or "",
            name_hour=hour,
        )
        newer = upsert.excluded.name_hour >= MetricSeries.name_hour
        upsert = upsert.on_conflict_do_update(
            index_elements=["vcenter_id", "entity_moid", "metric_key"],
            set_={
                "entity_name": case((newer, upsert.excluded.entity_name), else_=MetricSeries.entity_name),
                "name_hour": case((newer, upsert.excluded.name_hour), else_=MetricSeries.name_hour),
            },
        ).returning(MetricSeries.id)
        series_id = await session.scalar(upsert)
        stats.append({
            "series_id": series_id,
            "hour_start": hour,
            "sample_count": count,
            "value_sum": float(total),
            "value_min": float(low),
            "value_max": float(high),
        })
    if stats:
        await session.execute(HourlyMetricStat.__table__.insert(), stats)
    await _refresh_coverage(session, vcenter_id, hour)


async def _recount_logs(session: AsyncSession, vcenter_id: UUID, hour: datetime) -> None:
    end = hour + HOUR
    await session.execute(delete(HourlyLogCount).where(
        HourlyLogCount.vcenter_id == vcenter_id, HourlyLogCount.hour_start == hour,
    ))
    # 取り込みとタイムラインの索引（ix_log_records_vcenter_severity_norm_effective）と同じ式で揃える。
    rank = severity_rank_sql(func.lower(func.trim(LogRecord.severity)))
    rows = (await session.execute(
        select(
            LogRecord.host,
            func.count(),
            func.sum(case((rank >= WARNING_RANK, 1), else_=0)),
            func.sum(case((rank >= _ERROR_RANK, 1), else_=0)),
        )
        .where(LogRecord.vcenter_id == vcenter_id, LogRecord.effective_at >= hour, LogRecord.effective_at < end)
        .group_by(LogRecord.host)
    )).all()
    if rows:
        await session.execute(HourlyLogCount.__table__.insert(), [
            {
                "vcenter_id": vcenter_id,
                "hour_start": hour,
                "host": host,
                "log_count": count,
                "warning_count": int(warnings or 0),
                "error_count": int(errors or 0),
            }
            for host, count, warnings, errors in rows
        ])


async def _refresh_coverage(session: AsyncSession, vcenter_id: UUID, hour: datetime) -> None:
    """イベントかメトリクスが 1 件以上あれば、その時間帯は収集していたとみなす。"""
    end = hour + HOUR
    collected = await session.scalar(select(
        exists().where(
            EventRecord.vcenter_id == vcenter_id, EventRecord.occurred_at >= hour, EventRecord.occurred_at < end,
        )
    )) or await session.scalar(select(
        exists().where(
            MetricSample.vcenter_id == vcenter_id, MetricSample.sampled_at >= hour, MetricSample.sampled_at < end,
        )
    ))
    if collected:
        insert = pg_insert if _postgres(session) else sqlite_insert
        await session.execute(
            insert(HourlyCoverage).values(vcenter_id=vcenter_id, hour_start=hour).on_conflict_do_nothing()
        )
    else:
        await session.execute(delete(HourlyCoverage).where(
            HourlyCoverage.vcenter_id == vcenter_id, HourlyCoverage.hour_start == hour,
        ))


async def purge_old_baseline(session: AsyncSession, *, settings: Settings, now: datetime | None = None) -> int:
    """保持期間を過ぎた集計と印を消す。``BASELINE_ENABLED=false`` でも消す。"""
    now = as_utc(now) if now is not None else utcnow()
    cutoff = now - timedelta(days=settings.baseline_retention_days_value())
    deleted = 0
    for model in (
        HourlyMetricStat, HourlyEventCount, HourlyLogCount, HourlyCoverage, HourlyEventCoverage, BaselineDirtyHour,
    ):
        result = await session.execute(delete(model).where(model.hour_start < cutoff))
        deleted += result.rowcount or 0
    # コレクタごとに最も古い範囲は残す。消すと記録の始まり（平常時との比較で、その週より前から記録して
    # いたか）が後ろへ動き、長い切れ目の時間帯が「記録の前」として集計の有無の判定に戻ってしまう。
    earlier = aliased(EventCollectionSpan)
    has_earlier = exists().where(
        earlier.vcenter_id == EventCollectionSpan.vcenter_id,
        earlier.collector_id == EventCollectionSpan.collector_id,
        earlier.span_start < EventCollectionSpan.span_start,
    )
    result = await session.execute(
        delete(EventCollectionSpan).where(EventCollectionSpan.span_end < cutoff, has_earlier)
    )
    deleted += result.rowcount or 0
    # 集計行の残っていない系列を消す。数え直し中の系列は行がロックされているので飛ばす（PostgreSQL）。
    # 飛ばさないと、数え直しのコミットを待った後に古いスナップショットで「集計行がない」と判断し、
    # 入れたばかりの集計行ごと消してしまう。
    orphans = (
        select(MetricSeries.id)
        .where(~exists().where(HourlyMetricStat.series_id == MetricSeries.id))
        .with_for_update(skip_locked=True)
    )
    await session.execute(delete(MetricSeries).where(MetricSeries.id.in_(orphans.scalar_subquery())))
    return deleted
