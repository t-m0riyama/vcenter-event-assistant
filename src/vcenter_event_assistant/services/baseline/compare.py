"""タイムラインの期間を、過去の同じ曜日・同じ時間帯と比べる。

今の期間も過去の週も、1 時間単位の集計の表から読む（期間は時間帯の単位に広げる）。生データと集計を混ぜると、
期間の端の時間帯で比べる範囲がそろわず、生データの保持（7 日）より古い期間も比べられないため。
集計のジョブは 10 分ごとなので、今の時間帯の値は最大 10 分ほど遅れる。

- 24 時間以内の期間は時間帯ごとに比べ、項目ごとに外れの最も大きい時間帯を出す。
- 7 日以内の期間は、期間全体の値を、k 週前にずらした同じ期間の値と比べる。
- 7 日を超える期間は、比べる過去が期間と重なるので判定しない。

使える過去の週の決め方:

- イベント種別: 今の期間の時間帯がすべて、その週でも使えること（種別の集計行がない時間帯は 0 とする）。
  - 今の時間帯に記録（``hourly_event_coverage``）のあるコレクタのうち、その週の時間帯より前から記録を始めて
    いたものは、その週の時間帯をすべて取りきっていること（Issue #443）。イベントの収集だけが失敗した時間帯を
    0 件として帯に入れないため。
  - そうしたコレクタが無い時間帯（記録を始める前、範囲を主張しないプラグインだけ）は、その週の時間帯に集計
    （``hourly_coverage``）があること。
  - 後から足したコレクタの種別も、記録を始める前の週と比べる（その週は集計の有無で選ぶので、収集していなかった
    週を 0 件として比べうる）。前から動いていて記録だけを今始めたコレクタと区別できず、除くと展開の直後から
    数週の間、組み込みの種別を判定できなくなるため。
- エラーログ: そのホストの集計行のある時間帯の数が、今の期間以上であること（ログの届いていない週を 0 で埋めない）。
- メトリクス: その系列の集計行があること（平均なので、時間帯が欠けていても偏らない）。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    BaselineBand,
    IncidentTimelineHighlights,
    IncidentTimelineUnusualEventType,
    IncidentTimelineUnusualLogHost,
    IncidentTimelineUnusualMetric,
)
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import (
    EventCollectionSpan,
    EventRecord,
    HourlyCoverage,
    HourlyEventCount,
    HourlyEventCoverage,
    HourlyLogCount,
    HourlyMetricStat,
    MetricSeries,
    VCenter,
)
from vcenter_event_assistant.services.alerting.alert_entity_resolution import chunks
from vcenter_event_assistant.services.baseline.hours import HOUR, hour_start, hour_starts
from vcenter_event_assistant.services.baseline.judge import (
    MIN_WEEKS,
    Band,
    count_is_unusual,
    deviation,
    make_band,
    JUDGED_SUFFIXES,
    metric_direction,
    metric_uses_max,
    shift_weeks,
)
from vcenter_event_assistant.services.baseline.rollup import ROLLUP_INTERVAL_SECONDS
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.services.sql_like import contains_case_insensitive, equals_case_insensitive
from vcenter_event_assistant.settings import Settings

# 7 日を超える期間は判定しない。24 時間以内は時間帯ごとに比べる。
MAX_WINDOW = timedelta(days=7)
PER_HOUR_WINDOW = timedelta(hours=24)
# 一覧に出す件数の上限（保存できる結果の大きさを超えないため）。
LIST_LIMIT = 10
# 今の期間に値のあるメトリクスの系列がこれを超えたら、メトリクスの判定を省く（1 回の表示で読む行を抑えるため。
# 24 時間の期間で 系列数 × 25 時間帯 × (週の数 + 1) 行を読む）。多い環境は BASELINE_METRIC_KEYS で絞る。
MAX_METRIC_SERIES = 2000
_SERIES_BATCH_SIZE = 500


@dataclass(frozen=True)
class WindowPlan:
    """期間を時間帯に分け、過去の週の時間帯と対応させたもの。"""

    # 比べる単位。24 時間以内は時間帯ごと、それより長い期間は期間全体の 1 つ。
    slots: list[list[datetime]]
    # 単位が終わっているか（集計のジョブの遅れも見る）。終わっていない単位は「少ない」を判定しない。
    complete: list[bool]
    per_hour: bool
    # k 週前（k = 0 は今）の時間帯 → 今の時間帯（複数）。夏時間で存在しない時刻になった時間帯は入らない。
    # 夏時間の終わりの日は、今の 2 つの時間帯（1 回目と 2 回目の 01:00）が過去の同じ時間帯に対応する。
    # 今の期間と重なる過去の時間帯（時間帯の単位に広げた 7 日の期間）は入れず、今の値を過去に混ぜない。
    shifted: dict[int, dict[datetime, list[datetime]]]
    slot_of: dict[datetime, int]

    def week_range(self, k: int) -> tuple[datetime, datetime] | None:
        hours = self.shifted[k]
        if not hours:
            return None
        return min(hours), max(hours) + HOUR

    def unmapped_hours(self, k: int) -> list[datetime]:
        """``week_range(k)`` の中で、今の時間帯と対応しない時間帯（夏時間の終わりの 2 回目の時刻など）。"""
        bounds = self.week_range(k)
        if bounds is None:
            return []
        hours = self.shifted[k]
        gaps: list[datetime] = []
        hour = bounds[0]
        while hour < bounds[1]:
            if hour not in hours:
                gaps.append(hour)
            hour += HOUR
        return gaps


def plan_window(
    from_utc: datetime, to_utc: datetime, *, tz: ZoneInfo, weeks: int, now: datetime
) -> WindowPlan | None:
    """期間を時間帯に分ける。まだ始まっていない時間帯は除く。比べる時間帯が無ければ None。"""
    hours = [h for h in hour_starts(from_utc, to_utc, tz) if h < now]
    if not hours:
        return None
    per_hour = as_utc(to_utc) - as_utc(from_utc) <= PER_HOUR_WINDOW
    slots = [[h] for h in hours] if per_hour else [hours]
    lag = timedelta(seconds=ROLLUP_INTERVAL_SECONDS)
    complete = [slot[-1] + HOUR + lag <= now for slot in slots]
    current = set(hours)
    shifted: dict[int, dict[datetime, list[datetime]]] = {0: {h: [h] for h in hours}}
    for k in range(1, weeks + 1):
        mapping: dict[datetime, list[datetime]] = defaultdict(list)
        for h in hours:
            past = shift_weeks(h, k, tz)
            if past is not None and past not in current:
                mapping[past].append(h)
        shifted[k] = dict(mapping)
    slot_of = {h: i for i, slot in enumerate(slots) for h in slot}
    return WindowPlan(slots=slots, complete=complete, per_hour=per_hour, shifted=shifted, slot_of=slot_of)


def _to_band(band: Band) -> BaselineBand:
    return BaselineBand(low=band.low, median=band.median, high=band.high, weeks=band.weeks)


@dataclass
class _Found:
    """1 つの項目の、外れの最も大きい単位。"""

    deviation: float
    slot: int
    value: float
    band: Band
    direction: str = "high"


def _keep_largest(found: dict[Any, _Found], key: Any, candidate: _Found) -> None:
    current = found.get(key)
    if current is None or candidate.deviation > current.deviation:
        found[key] = candidate


class _Comparison:
    """1 回の判定で共通に使う条件。"""

    def __init__(
        self,
        session: AsyncSession,
        plan: WindowPlan,
        *,
        weeks: int,
        vcenter_id: UUID | None,
    ) -> None:
        self.session = session
        self.plan = plan
        self.weeks = weeks
        self.vcenter_id = vcenter_id
        # (vCenter, コレクタ) → 取りきった範囲の記録の始まり。usable_event_weeks で読む。
        self.recorded_since: dict[tuple[UUID, str], datetime] = {}
        # k 週前 → (vCenter, 時間帯) → 取りきったコレクタ（k = 0 は記録のあるコレクタ）。usable_event_weeks で読む。
        self.collected: dict[int, dict[tuple[UUID, datetime], set[str]]] = {}
        # k 週前 → 今の時間帯 → k 週前の時間帯。
        self.past_of: dict[int, dict[datetime, datetime]] = {
            k: {h: past for past, hours in plan.shifted[k].items() for h in hours} for k in plan.shifted
        }

    def slots_of_row(self, k: int, hour: datetime) -> list[int]:
        """k 週前の時間帯の行を足す単位。今の 2 つの時間帯に対応する行は、それぞれに足す。"""
        return [self.plan.slot_of[h] for h in self.current_hours(k, hour)]

    def current_hours(self, k: int, hour: datetime) -> list[datetime]:
        return self.plan.shifted[k].get(as_utc(hour), [])

    def mapped_hours(self, k: int) -> set[datetime]:
        """今の時間帯のうち、k 週前の時間帯と対応の付くもの。"""
        return {h for hours in self.plan.shifted[k].values() for h in hours}

    def hour_of_slot(self, slot: int) -> datetime | None:
        return self.plan.slots[slot][0] if self.plan.per_hour else None

    # --- coverage --------------------------------------------------------------------

    def _where_vcenter(self, query: Any, column: Any) -> Any:
        return query if self.vcenter_id is None else query.where(column == self.vcenter_id)

    async def _read_recorded_since(self) -> None:
        query = self._where_vcenter(
            select(
                EventCollectionSpan.vcenter_id, EventCollectionSpan.collector_id, func.min(EventCollectionSpan.span_start)
            ).group_by(EventCollectionSpan.vcenter_id, EventCollectionSpan.collector_id),
            EventCollectionSpan.vcenter_id,
        )
        self.recorded_since = {
            (vc, collector): as_utc(since) for vc, collector, since in (await self.session.execute(query)).tuples()
        }

    async def usable_event_weeks(self) -> dict[tuple[UUID, int], list[int]]:
        """(vCenter, 単位) ごとに、イベント種別の比較に使える過去の週。今の単位に集計も記録も無ければ入らない。"""
        await self._read_recorded_since()
        # k 週前の時間帯（UTC の時刻のまま）ごとの、集計と、取りきったコレクタ。
        covered: dict[int, set[tuple[UUID, datetime]]] = {}
        collected = self.collected
        for k in range(self.weeks + 1):
            covered[k] = set()
            collected[k] = defaultdict(set)
            bounds = self.plan.week_range(k)
            if bounds is None:
                continue
            query = self._where_vcenter(
                select(HourlyCoverage.vcenter_id, HourlyCoverage.hour_start).where(
                    HourlyCoverage.hour_start >= bounds[0], HourlyCoverage.hour_start < bounds[1]
                ),
                HourlyCoverage.vcenter_id,
            )
            covered[k] = {(vc, as_utc(hour)) for vc, hour in (await self.session.execute(query)).tuples()}
            records = self._where_vcenter(
                select(HourlyEventCoverage.vcenter_id, HourlyEventCoverage.collector_id, HourlyEventCoverage.hour_start)
                .where(HourlyEventCoverage.hour_start >= bounds[0], HourlyEventCoverage.hour_start < bounds[1]),
                HourlyEventCoverage.vcenter_id,
            )
            if k > 0:
                # 今の時間帯は進行中でもよいが、過去の週は時間帯を丸ごと取りきっていること。
                records = records.where(HourlyEventCoverage.complete.is_(True))
            for vc, collector, hour in (await self.session.execute(records)).tuples():
                collected[k][(vc, as_utc(hour))].add(collector)

        def past_hour_usable(vc: UUID, hour: datetime, k: int) -> bool:
            past = self.past_of[k][hour]
            required = [
                collector for collector in collected[0].get((vc, hour), ())
                if (since := self.recorded_since.get((vc, collector))) is not None and since <= past
            ]
            if required:
                done = collected[k].get((vc, past), set())
                return all(collector in done for collector in required)
            # 記録を始める前の時間帯と、範囲を主張しないコレクタだけの時間帯は、集計の有無で決める。
            return (vc, past) in covered[k]

        current_hours: dict[tuple[UUID, int], list[datetime]] = defaultdict(list)
        for vc, hour in covered[0] | set(collected[0]):
            if hour in self.plan.slot_of:
                current_hours[(vc, self.plan.slot_of[hour])].append(hour)
        usable: dict[tuple[UUID, int], list[int]] = {}
        for key, hours in current_hours.items():
            vc = key[0]
            weeks: list[int] = []
            for k in range(1, self.weeks + 1):
                # 今の時間帯のうち、k 週前の時刻が存在するもの（夏時間で存在しない時刻の時間帯は、その週では求めない）。
                needed = [h for h in hours if h in self.past_of[k]]
                if needed and all(past_hour_usable(vc, h, k) for h in needed):
                    weeks.append(k)
            usable[key] = weeks
        return usable

    # --- イベント種別 -----------------------------------------------------------------

    async def event_counts(self) -> dict[int, dict[tuple[UUID, str, int], int]]:
        """k 週前 → (vCenter, 種別, 単位) → 件数。"""
        counts: dict[int, dict[tuple[UUID, str, int], int]] = {}
        for k in range(self.weeks + 1):
            acc: dict[tuple[UUID, str, int], int] = defaultdict(int)
            bounds = self.plan.week_range(k)
            if bounds is not None:
                query = select(
                    HourlyEventCount.vcenter_id, HourlyEventCount.hour_start,
                    HourlyEventCount.event_type, HourlyEventCount.event_count,
                ).where(HourlyEventCount.hour_start >= bounds[0], HourlyEventCount.hour_start < bounds[1])
                if self.vcenter_id is not None:
                    query = query.where(HourlyEventCount.vcenter_id == self.vcenter_id)
                for vc, hour, event_type, count in (await self.session.execute(query)).tuples():
                    for slot in self.slots_of_row(k, hour):
                        acc[(vc, event_type, slot)] += int(count)
            counts[k] = acc
        return counts

    async def unusual_event_types(
        self, usable: dict[tuple[UUID, int], list[int]], exclude: Collection[str]
    ) -> dict[tuple[UUID, str], _Found]:
        counts = await self.event_counts()
        found: dict[tuple[UUID, str], _Found] = {}
        for (vc, event_type, slot), value in counts[0].items():
            if event_type in exclude:
                continue
            weeks = usable.get((vc, slot), [])
            band = make_band([float(counts[k].get((vc, event_type, slot), 0)) for k in weeks])
            if band is None or not count_is_unusual(value, band):
                continue
            _keep_largest(found, (vc, event_type), _Found(deviation(value, band, "high"), slot, value, band))
        return found

    # --- エラーログ -------------------------------------------------------------------

    async def unusual_log_hosts(self, host_filter: ColumnElement[bool] | None) -> dict[tuple[UUID, str], _Found]:
        errors: dict[int, dict[tuple[UUID, str, int], int]] = {}
        present: dict[int, dict[tuple[UUID, str, int], int]] = {}
        # 今の期間で、ホストの集計行のある時間帯。
        current_hours: dict[tuple[UUID, str, int], set[datetime]] = defaultdict(set)
        for k in range(self.weeks + 1):
            err_acc: dict[tuple[UUID, str, int], int] = defaultdict(int)
            hours_acc: dict[tuple[UUID, str, int], int] = defaultdict(int)
            bounds = self.plan.week_range(k)
            if bounds is not None:
                query = select(
                    HourlyLogCount.vcenter_id, HourlyLogCount.hour_start,
                    HourlyLogCount.host, HourlyLogCount.error_count,
                ).where(HourlyLogCount.hour_start >= bounds[0], HourlyLogCount.hour_start < bounds[1])
                if self.vcenter_id is not None:
                    query = query.where(HourlyLogCount.vcenter_id == self.vcenter_id)
                if host_filter is not None:
                    query = query.where(host_filter)
                for vc, hour, host, error_count in (await self.session.execute(query)).tuples():
                    for current in self.current_hours(k, hour):
                        key = (vc, host, self.plan.slot_of[current])
                        err_acc[key] += int(error_count)
                        hours_acc[key] += 1
                        if k == 0:
                            current_hours[key].add(current)
            errors[k] = err_acc
            present[k] = hours_acc
        mapped_hours = {k: self.mapped_hours(k) for k in range(1, self.weeks + 1)}
        found: dict[tuple[UUID, str], _Found] = {}
        for key, value in errors[0].items():
            if value <= 0:
                continue
            past: list[float] = []
            for k in range(1, self.weeks + 1):
                # 過去の週と対応の付く今の時間帯の数だけ、その週にもログが届いていること。
                needed = len(current_hours[key] & mapped_hours[k])
                if needed and present[k].get(key, 0) >= needed:
                    past.append(float(errors[k][key]))
            band = make_band(past)
            if band is None or not count_is_unusual(value, band):
                continue
            vc, host, slot = key
            _keep_largest(found, (vc, host), _Found(deviation(value, band, "high"), slot, value, band))
        return found

    # --- メトリクス -------------------------------------------------------------------

    async def _metric_values(
        self, k: int, series_filter: list[ColumnElement[bool]], series_ids: list[int] | None = None
    ) -> tuple[dict[tuple[int, int], float], dict[int, str]]:
        """(系列, 単位) → 単位の値（平均。``_total`` は最大）と、系列 → 指標のキー。

        ``series_ids`` を渡すと、その系列だけを読む（過去の週は、今の期間に値のある系列だけを読む）。
        """
        bounds = self.plan.week_range(k)
        if bounds is None:
            return {}, {}
        if series_ids is None:
            return await self._metric_values_where(k, bounds, list(series_filter))
        values: dict[tuple[int, int], float] = {}
        keys: dict[int, str] = {}
        for batch in chunks(series_ids, _SERIES_BATCH_SIZE):
            part, part_keys = await self._metric_values_where(
                k, bounds, [*series_filter, HourlyMetricStat.series_id.in_(batch)]
            )
            values.update(part)
            keys.update(part_keys)
        return values, keys

    async def _metric_values_where(
        self, k: int, bounds: tuple[datetime, datetime], clauses: list[ColumnElement[bool]]
    ) -> tuple[dict[tuple[int, int], float], dict[int, str]]:
        in_range = [HourlyMetricStat.hour_start >= bounds[0], HourlyMetricStat.hour_start < bounds[1]]
        sums: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0.0, float("-inf")])
        keys: dict[int, str] = {}
        if self.plan.per_hour:
            query = (
                select(
                    HourlyMetricStat.series_id, MetricSeries.metric_key, HourlyMetricStat.hour_start,
                    HourlyMetricStat.value_sum, HourlyMetricStat.sample_count, HourlyMetricStat.value_max,
                )
                .join(MetricSeries, MetricSeries.id == HourlyMetricStat.series_id)
                .where(*in_range, *clauses)
            )
            for sid, metric_key, hour, value_sum, count, value_max in (await self.session.execute(query)).tuples():
                for slot in self.slots_of_row(k, hour):
                    acc = sums[(sid, slot)]
                    acc[0] += float(value_sum)
                    acc[1] += int(count)
                    acc[2] = max(acc[2], float(value_max))
                    keys[sid] = metric_key
        else:
            # DB で期間全体を足すので、範囲の中で今の時間帯と対応しない時間帯は条件で除く。
            gaps = self.plan.unmapped_hours(k)
            if gaps:
                in_range.append(HourlyMetricStat.hour_start.not_in(gaps))
            query = (
                select(
                    HourlyMetricStat.series_id, MetricSeries.metric_key,
                    func.sum(HourlyMetricStat.value_sum), func.sum(HourlyMetricStat.sample_count),
                    func.max(HourlyMetricStat.value_max),
                )
                .join(MetricSeries, MetricSeries.id == HourlyMetricStat.series_id)
                .where(*in_range, *clauses)
                .group_by(HourlyMetricStat.series_id, MetricSeries.metric_key)
            )
            for sid, metric_key, value_sum, count, value_max in (await self.session.execute(query)).tuples():
                sums[(sid, 0)] = [float(value_sum or 0), float(count or 0), float(value_max)]
                keys[sid] = metric_key
        values: dict[tuple[int, int], float] = {}
        for (sid, slot), (value_sum, count, value_max) in sums.items():
            if metric_uses_max(keys[sid]):
                values[(sid, slot)] = value_max
            elif count > 0:
                values[(sid, slot)] = value_sum / count
        return values, keys

    async def _current_series_ids(self, series_filter: list[ColumnElement[bool]]) -> list[int] | None:
        """今の期間に値のある系列。MAX_METRIC_SERIES を超えたら None（値を読む前に数だけ確かめる）。"""
        bounds = self.plan.week_range(0)
        if bounds is None:
            return []
        query = (
            select(HourlyMetricStat.series_id)
            .join(MetricSeries, MetricSeries.id == HourlyMetricStat.series_id)
            .where(HourlyMetricStat.hour_start >= bounds[0], HourlyMetricStat.hour_start < bounds[1], *series_filter)
            .distinct()
            .order_by(HourlyMetricStat.series_id)
            .limit(MAX_METRIC_SERIES + 1)
        )
        ids = list((await self.session.execute(query)).scalars())
        return None if len(ids) > MAX_METRIC_SERIES else ids

    async def unusual_metrics(self, series_filter: list[ColumnElement[bool]]) -> dict[int, _Found] | None:
        """外れた系列。今の期間に値のある系列が MAX_METRIC_SERIES を超えたら、読む量を抑えるため None を返す。"""
        series_ids = await self._current_series_ids(series_filter)
        if series_ids is None:
            return None
        if not series_ids:
            return {}
        current, keys = await self._metric_values(0, series_filter, series_ids)
        past_values = [
            (await self._metric_values(k, series_filter, series_ids))[0] for k in range(1, self.weeks + 1)
        ]
        found: dict[int, _Found] = {}
        for (sid, slot), value in current.items():
            past = [values[(sid, slot)] for values in past_values if (sid, slot) in values]
            band = make_band(past)
            if band is None:
                continue
            direction = metric_direction(keys[sid], value, band, allow_low=self.plan.complete[slot])
            if direction is None:
                continue
            candidate = _Found(deviation(value, band, direction), slot, value, band, direction)
            _keep_largest(found, sid, candidate)
        return found


def _metric_series_filter(
    *, vcenter_id: UUID | None, entity: str | None, entity_moid: str | None
) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = []
    if vcenter_id is not None:
        clauses.append(MetricSeries.vcenter_id == vcenter_id)
    if entity_moid is not None:
        # NIC・ディスクの系列は「<ホストの moid>:<インスタンス>」の複合 moid を持つ。
        clauses.append(or_(
            MetricSeries.entity_moid == entity_moid,
            MetricSeries.entity_moid.startswith(f"{entity_moid}:", autoescape=True),
        ))
    elif entity:
        clauses.append(contains_case_insensitive(MetricSeries.entity_name, entity))
    # 判定の規則のある接尾辞の指標だけを読む（metric_is_judged と同じ）。
    clauses.append(or_(*(MetricSeries.metric_key.endswith(suffix, autoescape=True) for suffix in JUDGED_SUFFIXES)))
    return clauses


def _log_host_filter(*, entity: str | None, entity_moid: str | None) -> ColumnElement[bool] | None:
    """タイムラインのエラーログと同じく、対象の絞り込みはホスト名に当てる。"""
    if entity:
        match_name = equals_case_insensitive if entity_moid is not None else contains_case_insensitive
        return match_name(HourlyLogCount.host, entity)
    if entity_moid is not None:
        return false()
    return None


def _ranked(found: dict[Any, _Found], sort_key: Any) -> list[tuple[Any, _Found]]:
    return sorted(found.items(), key=lambda item: (-item[1].deviation, sort_key(item[0])))[:LIST_LIMIT]


async def _series_info(session: AsyncSession, ids: list[int]) -> dict[int, MetricSeries]:
    """一覧に出す系列だけ、名前などを読む。"""
    if not ids:
        return {}
    rows = await session.execute(select(MetricSeries).where(MetricSeries.id.in_(ids)))
    return {row.id: row for row in rows.scalars()}


async def _vcenter_names(session: AsyncSession, ids: Iterable[UUID]) -> dict[UUID, str]:
    wanted = set(ids)
    if not wanted:
        return {}
    rows = await session.execute(select(VCenter.id, VCenter.name).where(VCenter.id.in_(wanted)))
    return {vc: name for vc, name in rows.tuples()}


async def collect_baseline_comparison(
    session: AsyncSession,
    highlights: IncidentTimelineHighlights,
    *,
    settings: Settings,
    from_utc: datetime,
    to_utc: datetime,
    vcenter_id: UUID | None,
    entity: str | None,
    entity_moid: str | None,
    sources: Collection[str],
    exclude_event_types: Collection[str] = (),
    now: datetime | None = None,
) -> None:
    """平常との比較を ``highlights`` に書き込む。一覧は判定できたとき（``ok``）だけ埋め、ほかは None のまま。"""
    weeks = settings.baseline_weeks
    highlights.baseline_weeks = weeks
    if not settings.baseline_enabled:
        highlights.baseline_status = "disabled"
        return
    if as_utc(to_utc) - as_utc(from_utc) > MAX_WINDOW:
        highlights.baseline_status = "window_too_long"
        return
    now = as_utc(now) if now is not None else utcnow()
    tz, _ = resolve_digest_timezone(settings)
    retention_start = now - timedelta(days=settings.baseline_retention_days_value())
    plan = plan_window(from_utc, to_utc, tz=tz, weeks=weeks, now=now)
    if plan is not None:
        # 地方時でずらすと、2 週前が夏時間で存在しない時刻のときに判定できない。1 時間の差は影響しないので UTC で比べる。
        if plan.slots[0][0] - timedelta(weeks=MIN_WEEKS) < retention_start:
            highlights.baseline_status = "out_of_range"
            return

    comparison = _Comparison(session, plan, weeks=weeks, vcenter_id=vcenter_id) if plan is not None else None
    usable = await comparison.usable_event_weeks() if comparison is not None else {}
    if usable and max(len(w) for w in usable.values()) < MIN_WEEKS:
        highlights.baseline_status = "warming_up"
        return
    highlights.baseline_status = "ok"

    events: dict[tuple[UUID, str], _Found] = {}
    logs: dict[tuple[UUID, str], _Found] = {}
    metrics: dict[int, _Found] | None = {}
    if comparison is not None:
        if "event" in sources:
            events = await comparison.unusual_event_types(usable, exclude_event_types)
        if "log" in sources:
            logs = await comparison.unusual_log_hosts(_log_host_filter(entity=entity, entity_moid=entity_moid))
        if "metric" in sources:
            metrics = await comparison.unusual_metrics(
                _metric_series_filter(vcenter_id=vcenter_id, entity=entity, entity_moid=entity_moid)
            )

    top_events = _ranked(events, lambda key: (str(key[0]), key[1]))
    top_logs = _ranked(logs, lambda key: (str(key[0]), key[1]))
    top_metrics = _ranked(metrics or {}, lambda sid: sid)
    series = await _series_info(session, [sid for sid, _ in top_metrics])
    names = await _vcenter_names(session, [
        *(key[0] for key, _ in top_events), *(key[0] for key, _ in top_logs),
        *(series[sid].vcenter_id for sid, _ in top_metrics),
    ])

    def hour_of(slot: int) -> datetime | None:
        return comparison.hour_of_slot(slot) if comparison is not None else None

    if "event" in sources:
        highlights.unusual_event_types = [
            IncidentTimelineUnusualEventType(
                vcenter_id=vc, vcenter_name=names.get(vc), event_type=event_type, count=int(f.value),
                band=_to_band(f.band), hour_start_utc=hour_of(f.slot),
            )
            for (vc, event_type), f in top_events
        ]
        highlights.unusual_event_types_total = len(events)
    if "log" in sources:
        highlights.unusual_log_hosts = [
            IncidentTimelineUnusualLogHost(
                vcenter_id=vc, vcenter_name=names.get(vc), host=host, error_count=int(f.value),
                band=_to_band(f.band), hour_start_utc=hour_of(f.slot),
            )
            for (vc, host), f in top_logs
        ]
        highlights.unusual_log_hosts_total = len(logs)
    if "metric" in sources and metrics is None:
        highlights.unusual_metrics_omitted = True
    elif "metric" in sources:
        highlights.unusual_metrics = [
            IncidentTimelineUnusualMetric(
                vcenter_id=series[sid].vcenter_id, vcenter_name=names.get(series[sid].vcenter_id),
                entity_moid=series[sid].entity_moid, entity_name=series[sid].entity_name,
                metric_key=series[sid].metric_key, value=f.value,
                direction="low" if f.direction == "low" else "high",
                band=_to_band(f.band), hour_start_utc=hour_of(f.slot),
            )
            for sid, f in top_metrics
        ]
        highlights.unusual_metrics_total = len(metrics or {})


# --- アラート用（Issue #576 の計画書 2.4） ---------------------------------------------


@dataclass(frozen=True)
class UnusualEventType:
    """平常より多い種別の、外れの最も大きい時間帯。"""

    count: int
    band: Band
    hour_start: datetime


@dataclass(frozen=True)
class UnusualEventTypes:
    """今の時間帯と 1 つ前の時間帯の判定。``found`` に無い種別が「多くない」かは、:meth:`is_usual` で決める。"""

    found: dict[tuple[UUID, str], UnusualEventType]
    # 2 つの時間帯のどちらも、集計と、使える過去の週がある vCenter。
    comparable: frozenset[UUID]
    # 多そうに見えるが、比べられる過去の週が足りない種別。
    undecided: frozenset[tuple[UUID, str]] = frozenset()
    # 取った記録を付けている (vCenter, コレクタ) のうち、2 つの時間帯を取っているものと、記録のあるもの全部。
    covering: frozenset[tuple[UUID, str]] = frozenset()
    recorded: frozenset[tuple[UUID, str]] = frozenset()
    # 止まったもの（無効・外したものを含む）。待っても届かない。
    stopped: frozenset[tuple[UUID, str]] = frozenset()

    def is_usual(self, vcenter_id: UUID, event_type: str, collectors: Collection[str], slow: Collection[str]) -> bool:
        """``found`` に無い種別を「多くない」と言えるか。

        集計（``hourly_coverage``）はメトリクスだけでも付くので、イベントの収集だけが止まった・まだ届いていない時間帯は
        0 件に見える。その種別を出したコレクタ（``collectors``）のうち、動いているものの全部が、今の時間帯を取り始めていて、
        1 つ前の時間帯を取りきっていることを確かめる。動いているものが無ければ言えない。取った範囲を伝えないコレクタは確かめ
        られないので、間隔が長いもの（``slow``）なら言わない。
        """
        if vcenter_id not in self.comparable or (vcenter_id, event_type) in self.undecided:
            return False
        running = {(vcenter_id, collector) for collector in collectors} - self.stopped
        return bool(running) and all(
            key in self.covering if key in self.recorded else key[1] not in slow for key in running
        )


# 取った範囲の終わりが、見る 2 つの時間帯の始まりよりこれ以上（間隔が長いコレクタは、間隔も足した分以上）前なら、止まったと
# みなす。発火中の行を「判定できない」で閉じる期限（``alert_eval_baseline_unusual``）と同じ長さ。短くすると、遅れているだけの
# コレクタの時間帯を 0 件と読む。
_STOPPED_AFTER = timedelta(hours=2)


def _comparable_vcenters(usable: dict[tuple[UUID, int], list[int]], slots: int) -> frozenset[UUID]:
    return frozenset(
        vc for vc in {vc for vc, _ in usable} if all(len(usable.get((vc, slot), [])) >= MIN_WEEKS for slot in range(slots))
    )


async def _coverage_now(
    session: AsyncSession, comparison: _Comparison, hours: list[datetime], interval_of: Callable[[str], timedelta | None],
) -> tuple[frozenset[tuple[UUID, str]], frozenset[tuple[UUID, str]]]:
    """取った記録を付けているコレクタのうち、見る時間帯を取っているものと、止まったもの。"""
    records = await session.execute(
        select(
            HourlyEventCoverage.vcenter_id, HourlyEventCoverage.collector_id, HourlyEventCoverage.hour_start,
            HourlyEventCoverage.complete,
        ).where(HourlyEventCoverage.hour_start.in_(hours))
    )
    collected = {
        (vc, collector, as_utc(hour)) for vc, collector, hour, complete in records.tuples() if complete or as_utc(hour) == hours[-1]
    }
    ends = await session.execute(
        select(EventCollectionSpan.vcenter_id, EventCollectionSpan.collector_id, func.max(EventCollectionSpan.span_end))
        .group_by(EventCollectionSpan.vcenter_id, EventCollectionSpan.collector_id)
    )
    stopped = set()
    for vc, collector, end in ends.tuples():
        interval = interval_of(collector)
        if interval is None or as_utc(end) < hours[0] - _STOPPED_AFTER - (interval if interval > HOUR else timedelta(0)):
            stopped.add((vc, collector))
    # 時間帯の途中で記録を始めたコレクタは、その時間帯を取りきることが無いので、求めない。
    covering = {
        (vc, collector) for (vc, collector), since in comparison.recorded_since.items()
        if all((vc, collector, hour) in collected for hour in hours if since <= hour)
    }
    return frozenset(covering), frozenset(stopped)


async def collectors_of_types(
    session: AsyncSession, types: Collection[tuple[UUID, str]], *, since: datetime,
) -> dict[tuple[UUID, str], set[str]]:
    """``since`` から後に、その種別を出したコレクタ。集計の行はコレクタを持たないので、イベントから読む。"""
    collectors: dict[tuple[UUID, str], set[str]] = {}
    for batch in chunks(sorted({event_type for _, event_type in types}), _SERIES_BATCH_SIZE):
        rows = await session.execute(
            select(EventRecord.vcenter_id, EventRecord.event_type, EventRecord.collector_id)
            .where(EventRecord.event_type.in_(batch), EventRecord.occurred_at >= since)
            .distinct()
        )
        for vc, event_type, collector in rows.tuples():
            collectors.setdefault((vc, event_type), set()).add(collector)
    return collectors


async def _read_once(
    session: AsyncSession, settings: Settings, now: datetime, interval_of: Callable[[str], timedelta | None],
) -> tuple[UnusualEventTypes, tuple[Any, ...]]:
    """1 回分の判定と、判定に使った値の全部。"""
    tz, _ = resolve_digest_timezone(settings)
    # ちょうど正時なら、始まっていない時間帯ではなく、終わったばかりの 2 つを見る。
    current = hour_start(now - timedelta(microseconds=1), tz)
    hours = [current - HOUR, current]
    plan = plan_window(hours[0], now, tz=tz, weeks=settings.baseline_weeks, now=now)
    assert plan is not None and [slot[0] for slot in plan.slots] == hours
    comparison = _Comparison(session, plan, weeks=settings.baseline_weeks, vcenter_id=None)
    usable = await comparison.usable_event_weeks()
    covering, stopped = await _coverage_now(session, comparison, hours, interval_of)
    counts = await comparison.event_counts()

    # 画面と同じ式で多いもの。過去の値は、k 週前 → 件数。
    candidates: list[tuple[UUID, str, int, int, dict[int, int]]] = []
    for (vc, event_type, slot), value in counts[0].items():
        past = {k: counts[k].get((vc, event_type, slot), 0) for k in usable.get((vc, slot), [])}
        band = make_band([float(count) for count in past.values()])
        if band is not None and count_is_unusual(value, band):
            candidates.append((vc, event_type, slot, value, past))
    collectors = await collectors_of_types(
        session, {(vc, kind) for vc, kind, _, _, past in candidates if 0 in past.values()}, since=hours[0],
    )

    def counted(vc: UUID, event_type: str, slot: int, k: int) -> bool:
        """0 件の週が、本当に 0 件だったと言えるか。その種別を出したコレクタの全部が、その時間帯を取りきっていること。"""
        done = comparison.collected[k].get((vc, comparison.past_of[k][hours[slot]]), set())
        sources = collectors.get((vc, event_type))
        return bool(sources) and sources <= done

    found: dict[tuple[UUID, str], _Found] = {}
    undecided: set[tuple[UUID, str]] = set()
    for vc, event_type, slot, value, past in candidates:
        band = make_band([float(count) for k, count in past.items() if count or counted(vc, event_type, slot, k)])
        if band is None:
            undecided.add((vc, event_type))
        elif count_is_unusual(value, band):
            _keep_largest(found, (vc, event_type), _Found(deviation(value, band, "high"), slot, value, band))
    result = UnusualEventTypes(
        {key: UnusualEventType(int(hit.value), hit.band, hours[hit.slot]) for key, hit in found.items()},
        _comparable_vcenters(usable, len(hours)), frozenset(undecided - set(found)),
        covering, frozenset(comparison.recorded_since), stopped,
    )
    return result, (usable, comparison.collected, counts, collectors)


async def read_unusual_event_types(
    session: AsyncSession, settings: Settings, *, now: datetime,
    interval_of: Callable[[str], timedelta | None] = lambda _: timedelta(0),
) -> UnusualEventTypes | None:
    """平常より多いイベント種別を、画面の一覧の上限（``LIST_LIMIT``）で切らずに全部返す。式は画面と同じ。

    窓は今の時間帯と 1 つ前の時間帯。集計は最大 10 分ほど遅れるので、今の時間帯だけでは、終わり際に増えた分を見落とす。
    ``interval_of`` はコレクタの収集の間隔（無効にした・外したものは None）。

    画面と違うのは、0 件の週の選び方。画面は、記録を始める前の週を、集計の有無だけで 0 件とみなす。知らせるには根拠が
    弱いので、その種別を出したコレクタがその時間帯を取りきった記録のある週だけを、0 件として比べる。

    問い合わせは何本もあり、間に集計のジョブが確定すると、古い記録と新しい件数を組み合わせてしまう。使う値を全部、2 回続けて
    同じに読めたときだけ返す。読む間に変わったら None（呼ぶ側が、間をおいてやり直す）。
    """
    now = as_utc(now)
    first = await _read_once(session, settings, now, interval_of)
    return first[0] if await _read_once(session, settings, now, interval_of) == first else None
