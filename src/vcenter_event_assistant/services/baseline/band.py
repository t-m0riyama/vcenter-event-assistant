"""グラフに重ねる平常の帯（1 つの系列の、時間帯ごとの帯）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.metrics import MetricBaselinePoint, MetricBaselineResponse
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import HourlyMetricStat, MetricSeries
from vcenter_event_assistant.services.baseline.hours import HOUR, hour_starts
from vcenter_event_assistant.services.baseline.judge import make_band, metric_uses_max, shift_weeks
from vcenter_event_assistant.services.baseline.rollup import metric_key_is_aggregated
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.settings import Settings

# 帯を求める期間の上限。
MAX_BAND_SPAN = timedelta(days=31)


async def metric_baseline_band(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    entity_moid: str,
    metric_key: str,
    from_utc: datetime,
    to_utc: datetime,
) -> MetricBaselineResponse:
    """``[from_utc, to_utc)`` に重なる時間帯ごとに、過去の同じ曜日・同じ時間帯の値から帯を作る。

    時間帯の値は、タイムラインの判定と同じく平均（``_total`` は最大）。

    ``aggregated`` は、指標が ``BASELINE_METRIC_KEYS`` の対象かを伝えるだけで、帯の計算は変えない
    （対象から外す前の集計が残っていれば、今までどおり帯を返す。Issue #553 の PR E）。
    """
    weeks = settings.baseline_weeks
    aggregated = metric_key_is_aggregated(settings, metric_key)
    if not settings.baseline_enabled:
        return MetricBaselineResponse(enabled=False, weeks=weeks, points=[], aggregated=aggregated)
    series_id = await session.scalar(select(MetricSeries.id).where(
        MetricSeries.vcenter_id == vcenter_id,
        MetricSeries.entity_moid == entity_moid,
        MetricSeries.metric_key == metric_key,
    ))
    if series_id is None:
        return MetricBaselineResponse(enabled=True, weeks=weeks, points=[], aggregated=aggregated)
    tz, _ = resolve_digest_timezone(settings)
    hours = list(hour_starts(from_utc, to_utc, tz))
    if not hours:
        return MetricBaselineResponse(enabled=True, weeks=weeks, points=[], aggregated=aggregated)
    # 夏時間をまたいでも足りるよう、1 時間多く読む。
    start = hours[0] - timedelta(weeks=weeks) - HOUR
    rows = await session.execute(
        select(
            HourlyMetricStat.hour_start, HourlyMetricStat.value_sum,
            HourlyMetricStat.sample_count, HourlyMetricStat.value_max,
        ).where(
            HourlyMetricStat.series_id == series_id,
            HourlyMetricStat.hour_start >= start,
            HourlyMetricStat.hour_start < hours[-1],
        )
    )
    use_max = metric_uses_max(metric_key)
    values: dict[datetime, float] = {}
    for hour, value_sum, count, value_max in rows.tuples():
        if use_max:
            values[as_utc(hour)] = float(value_max)
        elif count:
            values[as_utc(hour)] = float(value_sum) / int(count)
    points: list[MetricBaselinePoint] = []
    for hour in hours:
        past = [
            values[shifted]
            for k in range(1, weeks + 1)
            if (shifted := shift_weeks(hour, k, tz)) is not None and shifted in values
        ]
        band = make_band(past)
        if band is not None:
            points.append(MetricBaselinePoint(
                hour_start=hour, low=band.low, median=band.median, high=band.high, weeks=band.weeks,
            ))
    return MetricBaselineResponse(enabled=True, weeks=weeks, points=points, aggregated=aggregated)
