"""デモ用のシードで、平常との比較が働くように過去の週の集計行を入れる。

集計の表は、生データの残る範囲（既定 7 日）しか作れないので、そのままでは約 2 週の間「ならし中」になる。
デモでは、今の時間帯から ``hours`` 時間さかのぼった各時間帯について、1〜``BASELINE_WEEKS`` 週前の
同じ曜日・同じ時刻の集計行（メトリクス・イベント・エラーログ）と、``hourly_coverage``・``hourly_event_coverage`` を直接入れる。
今の時間帯の集計は、集計のジョブが生データから作る。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import (
    HourlyCoverage,
    HourlyEventCount,
    HourlyEventCoverage,
    HourlyLogCount,
    HourlyMetricStat,
    MetricSeries,
)
from vcenter_event_assistant.services.baseline.hours import HOUR, hour_start, hour_starts
from vcenter_event_assistant.services.baseline.judge import shift_weeks
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.settings import Settings

# 1 時間帯に入れる標本の数（5 分間隔で 1 時間）。
_SAMPLES_PER_HOUR = 12


@dataclass(frozen=True)
class DemoMetric:
    """過去の週の、1 つの系列の値。``value(k, hour)`` は k 週前・その時間帯の平均。"""

    entity_moid: str
    entity_name: str
    metric_key: str
    value: Callable[[int, int], float]


async def seed_baseline_history(
    session: AsyncSession,
    settings: Settings,
    vcenter_id: uuid.UUID,
    now: datetime,
    *,
    metrics: Sequence[DemoMetric] = (),
    event_counts: Mapping[str, int] | None = None,
    log_errors: Mapping[str, int] | None = None,
    hours: int = 26,
) -> None:
    """今から ``hours`` 時間前までの各時間帯について、過去の週の集計行を入れる。"""
    tz, _ = resolve_digest_timezone(settings)
    current = list(hour_starts(hour_start(now - timedelta(hours=hours), tz), hour_start(now, tz) + HOUR, tz))
    past: set[tuple[int, datetime]] = set()
    for k in range(1, settings.baseline_weeks + 1):
        for hour in current:
            shifted = shift_weeks(hour, k, tz)
            if shifted is not None:
                past.add((k, shifted))
    if not past:
        return

    series_ids: dict[tuple[str, str], int] = {}
    for metric in metrics:
        series_id = await session.scalar(select(MetricSeries.id).where(
            MetricSeries.vcenter_id == vcenter_id,
            MetricSeries.entity_moid == metric.entity_moid,
            MetricSeries.metric_key == metric.metric_key,
        ))
        if series_id is None:
            row = MetricSeries(
                vcenter_id=vcenter_id, entity_moid=metric.entity_moid, metric_key=metric.metric_key,
                entity_type="HostSystem", entity_name=metric.entity_name, name_hour=min(h for _, h in past),
            )
            session.add(row)
            await session.flush()
            series_id = row.id
        series_ids[(metric.entity_moid, metric.metric_key)] = series_id

    for k, hour in sorted(past):
        local_hour = hour.astimezone(tz).hour
        session.add(HourlyCoverage(vcenter_id=vcenter_id, hour_start=hour))
        # 平常との比較のアラートは、取りきった記録のある週だけを 0 件とみなす。
        session.add(HourlyEventCoverage(
            vcenter_id=vcenter_id, collector_id="builtin.vcenter.events", hour_start=hour, complete=True,
        ))
        for metric in metrics:
            mean = metric.value(k, local_hour)
            session.add(HourlyMetricStat(
                series_id=series_ids[(metric.entity_moid, metric.metric_key)], hour_start=hour,
                sample_count=_SAMPLES_PER_HOUR, value_sum=mean * _SAMPLES_PER_HOUR,
                value_min=mean * 0.9, value_max=mean * 1.1,
            ))
        for event_type, count in (event_counts or {}).items():
            session.add(HourlyEventCount(
                vcenter_id=vcenter_id, hour_start=hour, event_type=event_type, event_count=count + k % 2,
            ))
        for host, errors in (log_errors or {}).items():
            session.add(HourlyLogCount(
                vcenter_id=vcenter_id, hour_start=hour, host=host, log_count=50 + errors,
                warning_count=errors + 2, error_count=errors + k % 2,
            ))
    await session.flush()
