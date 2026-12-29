"""平常の帯の作り方と外れの判定（純粋関数と、集計の表を読む判定）を検証する。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineHighlights
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db import session as db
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
from vcenter_event_assistant.services.baseline.compare import collect_baseline_comparison, plan_window
from vcenter_event_assistant.services.log_host_links import LogHostReadLinks
from vcenter_event_assistant.services.baseline import compare
from vcenter_event_assistant.services.baseline.hours import hour_start, hour_starts
from vcenter_event_assistant.services.baseline.judge import (
    Band,
    count_is_unusual,
    make_band,
    metric_direction,
    shift_weeks,
)
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings

TOKYO = ZoneInfo("Asia/Tokyo")
NEW_YORK = ZoneInfo("America/New_York")
# 2026-11-24（火）12:10 JST。今の時間帯は 12:00 JST（03:00 UTC）から。
NOW = datetime(2026, 11, 24, 3, 10, tzinfo=timezone.utc)
HOUR0 = datetime(2026, 11, 24, 3, tzinfo=timezone.utc)
H = timedelta(hours=1)
W = timedelta(weeks=1)
ALL = ("event", "metric", "log")


def make_settings(**overrides) -> Settings:
    return Settings(**{"digest_display_timezone": "Asia/Tokyo", **overrides})


# --- 純粋関数 --------------------------------------------------------------------------


def test_make_band_needs_two_weeks() -> None:
    assert make_band([3.0]) is None
    assert make_band([4.0, 1.0, 3.0]) == Band(low=1.0, median=3.0, high=4.0, weeks=3)


def test_shift_weeks_skips_nonexistent_time_and_uses_first_of_repeated() -> None:
    # 2026-03-15 02:00 EDT の 1 週前は 2026-03-08 02:00 で、夏時間の始まりで存在しない。
    assert shift_weeks(datetime(2026, 3, 15, 6, tzinfo=timezone.utc), 1, NEW_YORK) is None
    # 2026-11-08 01:00 EST の 1 週前は 2026-11-01 01:00 で 2 回あり、1 回目（EDT、05:00 UTC）を使う。
    assert shift_weeks(datetime(2026, 11, 8, 6, tzinfo=timezone.utc), 1, NEW_YORK) == datetime(
        2026, 11, 1, 5, tzinfo=timezone.utc
    )
    assert shift_weeks(HOUR0, 2, TOKYO) == HOUR0 - 2 * W


def test_count_rule_ignores_small_counts_over_zero_history() -> None:
    zero = Band(0, 0, 0, 4)
    assert not count_is_unusual(4, zero)
    assert count_is_unusual(5, zero)
    ten = Band(10, 10, 10, 4)
    assert not count_is_unusual(19, ten)
    assert count_is_unusual(20, ten)


def test_metric_rules_by_suffix() -> None:
    band = Band(20.0, 30.0, 40.0, 4)
    assert metric_direction("host.cpu.usage_pct", 50.0, band, allow_low=True) is None
    assert metric_direction("host.cpu.usage_pct", 50.1, band, allow_low=True) == "high"
    assert metric_direction("host.cpu.usage_pct", 0.0, band, allow_low=True) is None

    kbps = Band(5000.0, 6000.0, 8000.0, 4)
    assert metric_direction("host.net.bytes_rx_kbps", 16001.0, kbps, allow_low=True) == "high"
    assert metric_direction("host.net.bytes_rx_kbps", 2000.0, kbps, allow_low=True) == "low"
    assert metric_direction("host.net.bytes_rx_kbps", 2000.0, kbps, allow_low=False) is None
    # 比率を超えても、差が小さければ出さない。
    small = Band(100.0, 150.0, 200.0, 4)
    assert metric_direction("host.net.bytes_rx_kbps", 900.0, small, allow_low=True) is None

    zero = Band(0.0, 0.0, 0.0, 4)
    assert metric_direction("host.net.errors_rx_total", 9.0, zero, allow_low=True) is None
    assert metric_direction("host.net.errors_rx_total", 10.0, zero, allow_low=True) == "high"
    assert metric_direction("datastore.space.used_bytes", 1e12, zero, allow_low=True) is None


def test_plan_window_per_hour_and_multi_day() -> None:
    plan = plan_window(HOUR0 - 2 * H, NOW, tz=TOKYO, weeks=4, now=NOW)
    assert plan is not None and plan.per_hour
    assert [slot[0] for slot in plan.slots] == [HOUR0 - 2 * H, HOUR0 - H, HOUR0]
    assert plan.complete == [True, True, False]
    assert plan.shifted[2][HOUR0 - 2 * W] == [HOUR0]

    long = plan_window(NOW - timedelta(days=3), NOW, tz=TOKYO, weeks=4, now=NOW)
    assert long is not None and not long.per_hour
    assert len(long.slots) == 1 and len(long.slots[0]) == 73
    assert plan_window(NOW + H, NOW + 2 * H, tz=TOKYO, weeks=4, now=NOW) is None


# --- 集計の表を読む判定 ----------------------------------------------------------------


@pytest.fixture
async def vc():
    async with db.session_scope() as session:
        row = VCenter(name="Test VC", host="vc.example", username="u", password="p")
        session.add(row)
        await session.flush()
    return row.id


async def add(*rows) -> None:
    async with db.session_scope() as session:
        session.add_all(rows)


async def cover(vcenter_id, hours) -> None:
    await add(*(HourlyCoverage(vcenter_id=vcenter_id, hour_start=h) for h in hours))


EVENTS = "builtin.vcenter.events"
TASKS = "builtin.vcenter.tasks"


async def recording(vcenter_id, collector: str, since: datetime) -> None:
    """コレクタが ``since`` から取りきった範囲を記録していたことにする（Issue #443）。"""
    await add(EventCollectionSpan(
        vcenter_id=vcenter_id, collector_id=collector, span_start=since, span_end=NOW, claimed_end=NOW,
    ))


async def collected(vcenter_id, collector: str, hours, *, complete: bool = True) -> None:
    await add(*(
        HourlyEventCoverage(vcenter_id=vcenter_id, collector_id=collector, hour_start=h, complete=complete)
        for h in hours
    ))


def count(vcenter_id, hour: datetime, event_type: str, n: int) -> HourlyEventCount:
    return HourlyEventCount(vcenter_id=vcenter_id, hour_start=hour, event_type=event_type, event_count=n)


def raw_event(vcenter_id, hour: datetime, event_type: str, collector: str, key: int) -> EventRecord:
    return EventRecord(
        vcenter_id=vcenter_id, collector_id=collector, occurred_at=hour + timedelta(minutes=5), event_type=event_type,
        message="m", entity_name="esx01", entity_type="HostSystem", notable_score=10, vmware_key=key,
    )


async def series(vcenter_id, moid: str, key: str, name: str = "esx01") -> int:
    async with db.session_scope() as session:
        row = MetricSeries(
            vcenter_id=vcenter_id, entity_moid=moid, metric_key=key, entity_type="HostSystem",
            entity_name=name, name_hour=HOUR0,
        )
        session.add(row)
        await session.flush()
        return row.id


def stat(series_id: int, hour: datetime, mean: float, *, peak: float | None = None, n: int = 12) -> HourlyMetricStat:
    return HourlyMetricStat(
        series_id=series_id, hour_start=hour, sample_count=n, value_sum=mean * n,
        value_min=mean, value_max=mean if peak is None else peak,
    )


async def judge(
    vcenter_id, from_utc: datetime, to_utc: datetime = NOW, *, settings: Settings | None = None, **kwargs
) -> IncidentTimelineHighlights:
    highlights = IncidentTimelineHighlights()
    entity, moid = kwargs.pop("entity", None), kwargs.pop("entity_moid", None)
    async with db.session_scope() as session:
        await collect_baseline_comparison(
            session, highlights, settings=settings or make_settings(), from_utc=from_utc, to_utc=to_utc,
            vcenter_id=kwargs.pop("vcenter_filter", vcenter_id), entity=entity,
            entity_moid=moid, log_filter=LogHostReadLinks().narrow(vcenter_id=vcenter_id, entity=entity, entity_moid=moid),
            sources=kwargs.pop("sources", ALL),
            exclude_event_types=kwargs.pop("exclude", ()), now=kwargs.pop("now", NOW),
        )
    assert not kwargs
    return highlights


def weeks_back(hour: datetime, weeks=(1, 2, 3, 4)) -> list[datetime]:
    return [hour - k * W for k in weeks]


async def test_event_types_over_normal_are_listed_with_band_and_hour(vc) -> None:
    hour = HOUR0 - H
    await cover(vc, [HOUR0 - 2 * H, hour, HOUR0, *weeks_back(HOUR0 - 2 * H), *weeks_back(hour), *weeks_back(HOUR0)])
    past_a = [1, 2, 1, 3]
    await add(
        *(HourlyEventCount(vcenter_id=vc, hour_start=h, event_type="A", event_count=c)
          for h, c in zip(weeks_back(hour), past_a)),
        HourlyEventCount(vcenter_id=vc, hour_start=hour, event_type="A", event_count=10),
        *(HourlyEventCount(vcenter_id=vc, hour_start=h, event_type="B", event_count=5) for h in weeks_back(hour)),
        HourlyEventCount(vcenter_id=vc, hour_start=hour, event_type="B", event_count=8),
        # 初めて出た種別（new_event_types）に出るものは除く。
        HourlyEventCount(vcenter_id=vc, hour_start=hour, event_type="NEW", event_count=50),
    )
    result = await judge(vc, HOUR0 - 2 * H, exclude={"NEW"})
    assert result.baseline_status == "ok"
    assert result.baseline_weeks == 4
    assert [i.event_type for i in result.unusual_event_types or []] == ["A"]
    item = result.unusual_event_types[0]
    assert (item.count, item.vcenter_name, item.hour_start_utc) == (10, "Test VC", hour)
    assert (item.band.low, item.band.median, item.band.high, item.band.weeks) == (1, 1.5, 3, 4)
    assert result.unusual_event_types_total == 1
    assert result.unusual_metrics == [] and result.unusual_log_hosts == []


async def test_weeks_without_coverage_are_not_used_and_missing_rows_count_as_zero(vc) -> None:
    """収集の記録が無いとき、coverage のある週は、種別の集計行が無ければ 0 件として使う。

    coverage はイベント（どのコレクタのものでも）かメトリクスが届けば付くので、記録が無いと、イベントの 0 件と、
    イベントの収集だけが失敗した時間帯は区別できない（Issue #439）。記録を始める前の時間帯と、範囲を主張しない
    プラグインだけの時間帯は、この判定に戻る。記録のある時間帯は、下の ``test_*_record_*`` のテストで確かめる（Issue #443）。
    """
    hour = HOUR0 - H
    # 4 週前は集計が無い（収集していない）。1〜3 週前は集計があり、種別 A は 0 件。
    await cover(vc, [hour, *weeks_back(hour, (1, 2, 3))])
    await add(
        HourlyEventCount(vcenter_id=vc, hour_start=hour - 4 * W, event_type="A", event_count=40),
        HourlyEventCount(vcenter_id=vc, hour_start=hour, event_type="A", event_count=6),
    )
    result = await judge(vc, hour, hour + H)
    [item] = result.unusual_event_types or []
    assert (item.band.low, item.band.high, item.band.weeks) == (0, 0, 3)


async def test_one_covered_week_is_warming_up(vc) -> None:
    hour = HOUR0 - H
    await cover(vc, [hour, hour - W])
    await add(HourlyEventCount(vcenter_id=vc, hour_start=hour, event_type="A", event_count=99))
    result = await judge(vc, hour, hour + H)
    assert result.baseline_status == "warming_up"
    assert result.unusual_event_types is None


async def test_no_data_in_window_is_ok_with_empty_lists(vc) -> None:
    result = await judge(vc, HOUR0 - 2 * H)
    assert result.baseline_status == "ok"
    assert result.unusual_event_types == []


@pytest.mark.parametrize(
    ("overrides", "start", "end", "status"),
    [
        ({"baseline_enabled": False}, HOUR0 - H, NOW, "disabled"),
        ({}, NOW - timedelta(days=7, seconds=1), NOW, "window_too_long"),
        # 保持期間（既定 58 日）より古い過去と比べることになる。
        ({}, NOW - timedelta(days=50), NOW - timedelta(days=49), "out_of_range"),
    ],
)
async def test_status_when_not_judged(vc, overrides, start, end, status) -> None:
    result = await judge(vc, start, end, settings=make_settings(**overrides))
    assert result.baseline_status == status
    assert result.unusual_event_types is None and result.unusual_metrics is None


async def test_log_hosts_use_only_weeks_with_logs(vc) -> None:
    hour = HOUR0 - H
    await cover(vc, [hour, *weeks_back(hour)])

    def logs(host, h, errors):
        return HourlyLogCount(vcenter_id=vc, hour_start=h, host=host, log_count=100, warning_count=0,
                              error_count=errors)

    await add(
        # esx01: 2 週だけログが届いていた（ほかの週は 0 で埋めない）。
        logs("esx01", hour - W, 1), logs("esx01", hour - 3 * W, 2), logs("esx01", hour, 30),
        # esx02: 今の時間帯にしか無い（後から足したホスト）。判定しない。
        logs("esx02", hour, 99),
        # esx03: 平常どおり。
        *(logs("esx03", h, 20) for h in weeks_back(hour)), logs("esx03", hour, 21),
    )
    result = await judge(vc, hour, hour + H)
    [item] = result.unusual_log_hosts or []
    assert (item.host, item.error_count, item.band.weeks, item.band.high) == ("esx01", 30, 2, 2)

    filtered = await judge(vc, hour, hour + H, entity="ESX03")
    assert filtered.unusual_log_hosts == []
    assert [i.host for i in (await judge(vc, hour, hour + H, entity="esx0")).unusual_log_hosts or []] == ["esx01"]


async def test_log_host_zero_errors_counts_but_uncollected_weeks_are_dropped(vc) -> None:
    """エラー 0 件でもログが届いた週は 0 として数え、ログが届いていない週は 0 で埋めない（Issue #439）。

    vCenter 全体の coverage は 4 週ともあり、どのホストにも同じ条件にする。区別はホストの集計行の有無だけで付く。
    """
    hour = HOUR0 - H
    await cover(vc, [hour, *weeks_back(hour)])

    def info_only(host, h):
        # 情報レベルのログだけが届いた時間帯（log_count > 0、error_count = 0）。
        return HourlyLogCount(vcenter_id=vc, hour_start=h, host=host, log_count=100, warning_count=0, error_count=0)

    await add(
        # esx-a: 4 週とも観測済みでエラーは 0 件。0 件の週を有効なサンプルとして数える。
        *(info_only("esx-a", h) for h in weeks_back(hour)), _logs(vc, "esx-a", hour, 8),
        # esx-b: 3・4 週前は未収集（集計行なし）。0 で埋めると帯が (0, 1, 2, 4) になる。
        *(_logs(vc, "esx-b", h, 2) for h in weeks_back(hour, (1, 2))), _logs(vc, "esx-b", hour, 10),
        # esx-c: 未収集の週を除けば平常どおり。0 で埋めると帯が [6, 6, 0, 0]（中央値 3）になり、多いと出てしまう。
        *(_logs(vc, "esx-c", h, 6) for h in weeks_back(hour, (1, 2))), _logs(vc, "esx-c", hour, 10),
    )
    result = await judge(vc, hour, hour + H)
    found = {item.host: item for item in result.unusual_log_hosts or []}
    assert set(found) == {"esx-a", "esx-b"}
    assert result.unusual_log_hosts_total == 2
    bands = {host: (i.band.low, i.band.median, i.band.high, i.band.weeks) for host, i in found.items()}
    assert bands == {"esx-a": (0, 0, 0, 4), "esx-b": (2, 2, 2, 2)}
    assert (found["esx-a"].error_count, found["esx-a"].hour_start_utc) == (8, hour)


async def test_metrics_high_low_and_new_series(vc) -> None:
    done, running = HOUR0 - H, HOUR0
    await cover(vc, [done, running, *weeks_back(done), *weeks_back(running)])
    cpu = await series(vc, "host-1", "host.cpu.usage_pct")
    nic = await series(vc, "host-1:vmnic0", "host.net.bytes_rx_kbps")
    running_only = await series(vc, "host-1:vmnic1", "host.net.bytes_rx_kbps")
    other = await series(vc, "host-2", "host.cpu.usage_pct", name="esx02")
    fresh = await series(vc, "host-3", "host.cpu.usage_pct", name="esx03")
    await add(
        *(stat(cpu, h, 30.0) for h in weeks_back(done)), stat(cpu, done, 55.0),
        *(stat(nic, h, 9000.0) for h in [*weeks_back(done), *weeks_back(running)]),
        # 終わった時間帯は「少ない」。
        stat(nic, done, 100.0), stat(nic, running, 9000.0),
        # 途中の時間帯だけが少ない系列は、「少ない」を判定しない。
        *(stat(running_only, h, 9000.0) for h in [*weeks_back(done), *weeks_back(running)]),
        stat(running_only, done, 9000.0), stat(running_only, running, 100.0),
        *(stat(other, h, 10.0) for h in weeks_back(done)), stat(other, done, 90.0),
        stat(fresh, done, 99.0),
    )
    result = await judge(vc, done, NOW)
    found = {(m.entity_moid, m.metric_key): m for m in result.unusual_metrics or []}
    assert set(found) == {("host-1", "host.cpu.usage_pct"), ("host-1:vmnic0", "host.net.bytes_rx_kbps"),
                          ("host-2", "host.cpu.usage_pct")}
    nic_item = found[("host-1:vmnic0", "host.net.bytes_rx_kbps")]
    assert (nic_item.direction, nic_item.hour_start_utc, nic_item.value) == ("low", done, 100.0)
    assert found[("host-1", "host.cpu.usage_pct")].entity_name == "esx01"
    # 外れの大きい順（host-2 は 10 → 90）。
    assert result.unusual_metrics[0].entity_moid == "host-2"

    narrowed = await judge(vc, done, NOW, entity_moid="host-1")
    assert {m.entity_moid for m in narrowed.unusual_metrics or []} == {"host-1", "host-1:vmnic0"}


async def test_total_metrics_use_hourly_max(vc) -> None:
    hour = HOUR0 - H
    await cover(vc, [hour, *weeks_back(hour)])
    drops = await series(vc, "host-1:vmnic0", "host.net.dropped_rx_total")
    await add(*(stat(drops, h, 0.0, peak=1.0) for h in weeks_back(hour)), stat(drops, hour, 0.5, peak=40.0))
    [item] = (await judge(vc, hour, hour + H)).unusual_metrics or []
    assert (item.value, item.band.high) == (40.0, 1.0)


async def test_multi_day_window_compares_totals_and_needs_full_coverage(vc) -> None:
    start = HOUR0 - timedelta(days=2)
    hours = [start + i * H for i in range(49)]
    await cover(vc, hours)
    for k in (1, 2, 3, 4):
        past = [h - k * W for h in hours]
        # 4 週前は 1 時間だけ集計が欠けているので使わない。
        await cover(vc, past[1:] if k == 4 else past)
        await add(
            HourlyEventCount(vcenter_id=vc, hour_start=past[5], event_type="A", event_count=3),
            HourlyEventCount(vcenter_id=vc, hour_start=past[6], event_type="A", event_count=k),
        )
    await add(*(HourlyEventCount(vcenter_id=vc, hour_start=h, event_type="A", event_count=1) for h in hours[:20]))
    result = await judge(vc, start)
    [item] = result.unusual_event_types or []
    assert item.hour_start_utc is None
    assert item.count == 20
    assert (item.band.low, item.band.high, item.band.weeks) == (4, 6, 3)


async def test_without_vcenter_filter_each_vcenter_is_judged(vc) -> None:
    async with db.session_scope() as session:
        other = VCenter(name="Other VC", host="vc2.example", username="u", password="p")
        session.add(other)
        await session.flush()
        other_id = other.id
    hour = HOUR0 - H
    for v in (vc, other_id):
        await cover(v, [hour, *weeks_back(hour)])
    await add(
        HourlyEventCount(vcenter_id=vc, hour_start=hour, event_type="A", event_count=9),
        *(HourlyEventCount(vcenter_id=other_id, hour_start=h, event_type="A", event_count=9) for h in weeks_back(hour)),
        HourlyEventCount(vcenter_id=other_id, hour_start=hour, event_type="A", event_count=9),
    )
    result = await judge(vc, hour, hour + H, vcenter_filter=None)
    assert [(i.vcenter_name, i.event_type) for i in result.unusual_event_types or []] == [("Test VC", "A")]


async def test_sources_not_requested_stay_none(vc) -> None:
    result = await judge(vc, HOUR0 - H, sources=("event",))
    assert result.unusual_event_types == []
    assert result.unusual_metrics is None and result.unusual_log_hosts is None


async def test_timeline_view_returns_baseline_highlights(client) -> None:
    """タイムラインの API が判定を返し、初めて出た種別は平常より多い種別に重ねない。"""
    async with db.session_scope() as session:
        row = VCenter(name="API VC", host="vc.example", username="u", password="p")
        session.add(row)
        await session.flush()
        vid = row.id
    tz, _ = resolve_digest_timezone(require_settings())
    hour = hour_start(utcnow(), tz) - 2 * H
    await cover(vid, [hour, *weeks_back(hour)])
    await add(
        *(HourlyEventCount(vcenter_id=vid, hour_start=h, event_type="A", event_count=1) for h in weeks_back(hour)),
        HourlyEventCount(vcenter_id=vid, hour_start=hour, event_type="A", event_count=12),
        HourlyEventCount(vcenter_id=vid, hour_start=hour, event_type="NEW", event_count=12),
        EventRecord(vcenter_id=vid, occurred_at=hour + timedelta(minutes=5), event_type="NEW", message="m",
                    entity_name="esx01", entity_type="HostSystem", notable_score=10, vmware_key=987_654),
    )
    r = await client.post("/api/incident-timeline/view", json={
        "from": hour.isoformat(), "to": (hour + H).isoformat(), "vcenter_id": str(vid),
    })
    assert r.status_code == 200, r.text
    highlights = r.json()["highlights"]
    assert highlights["baseline_status"] == "ok"
    assert [t["event_type"] for t in highlights["new_event_types"]] == ["NEW"]
    assert [t["event_type"] for t in highlights["unusual_event_types"]] == ["A"]


async def test_metric_judgement_is_skipped_when_too_many_series(vc, monkeypatch) -> None:
    monkeypatch.setattr(compare, "MAX_METRIC_SERIES", 1)
    hour = HOUR0 - H
    await cover(vc, [hour, *weeks_back(hour)])
    for moid in ("host-1", "host-2"):
        sid = await series(vc, moid, "host.cpu.usage_pct")
        await add(*(stat(sid, h, 10.0) for h in weeks_back(hour)), stat(sid, hour, 90.0))
    result = await judge(vc, hour, hour + H)
    assert result.unusual_metrics is None and result.unusual_metrics_omitted
    assert result.unusual_event_types == []


async def test_dst_start_two_weeks_back_is_not_out_of_range(vc) -> None:
    """2 週前の同じ時刻が夏時間の始まりで存在しなくても、保持期間より古いとはしない。"""
    # 2026-03-22 02:00 EDT（06:00 UTC）。2 週前の 03-08 02:00 は存在しない。
    hour = datetime(2026, 3, 22, 6, tzinfo=timezone.utc)
    past = [hour - W, hour - 3 * W + H, hour - 4 * W + H]  # 1・3・4 週前（3・4 週前は EST）
    await cover(vc, [hour, *past])
    await add(HourlyEventCount(vcenter_id=vc, hour_start=hour, event_type="A", event_count=9))
    result = await judge(vc, hour, hour + H, settings=make_settings(digest_display_timezone="America/New_York"),
                         now=hour + 2 * H)
    assert result.baseline_status == "ok"
    [item] = result.unusual_event_types or []
    assert item.band.weeks == 3


def _logs(vc, host, hour, errors):
    return HourlyLogCount(vcenter_id=vc, hour_start=hour, host=host, log_count=100, warning_count=0,
                          error_count=errors)


async def test_dst_end_first_repeated_hour_is_compared(vc) -> None:
    """夏時間の終わりの日の 1 回目の 01:00 も、過去の週の 01:00 と比べる。"""
    ny = make_settings(digest_display_timezone="America/New_York")
    first = datetime(2026, 11, 1, 5, tzinfo=timezone.utc)  # 01:00 EDT。06:00 UTC が 01:00 EST
    past = [datetime(2026, 10, 25, 5, tzinfo=timezone.utc) - (k - 1) * W for k in (1, 2, 3, 4)]
    await cover(vc, [first, first + H, *past])
    await add(_logs(vc, "esx01", first, 40), _logs(vc, "esx01", first + H, 1),
              *(_logs(vc, "esx01", h, 1) for h in past))
    result = await judge(vc, first, first + 2 * H, settings=ny, now=first + 3 * H)
    [item] = result.unusual_log_hosts or []
    assert (item.hour_start_utc, item.error_count, item.band.weeks) == (first, 40, 4)


async def test_dst_end_multi_day_logs_still_find_usable_weeks(vc) -> None:
    """夏時間の終わりをまたぐ期間（今は 49 時間帯、過去は 48 時間帯）でも、ログの届いた週を使える。"""
    ny = make_settings(digest_display_timezone="America/New_York")
    start = datetime(2026, 10, 31, 4, tzinfo=timezone.utc)  # 10-31 00:00 EDT
    end = datetime(2026, 11, 2, 5, tzinfo=timezone.utc)  # 11-02 00:00 EST
    tz = ZoneInfo("America/New_York")
    hours = list(hour_starts(start, end, tz))
    assert len(hours) == 49
    rows = [_logs(vc, "esx01", h, 2) for h in hours]
    past_hours = {shift for k in (1, 2, 3, 4) for h in hours if (shift := shift_weeks(h, k, tz)) is not None}
    rows += [_logs(vc, "esx01", h, 0) for h in past_hours]
    await cover(vc, [*hours, *past_hours])
    await add(*rows)
    result = await judge(vc, start, end, settings=ny, now=end + H)
    [item] = result.unusual_log_hosts or []
    assert (item.error_count, item.band.weeks) == (98, 4)


def test_plan_window_excludes_past_hours_inside_the_window() -> None:
    """時間帯の単位に広げた 7 日の期間で、1 週前にずらした範囲が今の期間と重なる時間帯は使わない。"""
    start = HOUR0 - W + timedelta(minutes=30)
    plan = plan_window(start, start + W, tz=TOKYO, weeks=1, now=NOW + W)
    assert plan is not None and len(plan.slots[0]) == 169
    assert HOUR0 - W not in plan.shifted[1]
    assert set(plan.shifted[1]).isdisjoint(plan.slots[0])


async def test_dst_end_multi_day_metrics_skip_the_unmapped_past_hour(vc) -> None:
    """期間全体で比べるとき、過去の範囲にある対応しない時間帯（2 回目の 01:00）の値を混ぜない。"""
    ny = make_settings(digest_display_timezone="America/New_York")
    tz = ZoneInfo("America/New_York")
    start = datetime(2026, 11, 14, 5, tzinfo=timezone.utc)  # 11-14 00:00 EST
    end = datetime(2026, 11, 16, 5, tzinfo=timezone.utc)
    hours = list(hour_starts(start, end, tz))
    past_hours = {shift for k in (1, 2, 3, 4) for h in hours if (shift := shift_weeks(h, k, tz)) is not None}
    second_one_am = datetime(2026, 11, 1, 6, tzinfo=timezone.utc)  # 01:00 EST。どの今の時間帯とも対応しない
    assert second_one_am not in past_hours
    await cover(vc, [*hours, *past_hours])
    sid = await series(vc, "host-1", "host.net.errors_rx_total")
    await add(
        *(stat(sid, h, 0.0) for h in past_hours),
        stat(sid, second_one_am, 0.0, peak=100.0),
        *(stat(sid, h, 0.0, peak=20.0 if h == hours[10] else 0.0) for h in hours),
    )
    result = await judge(vc, start, end, settings=ny, now=end + H)
    [item] = result.unusual_metrics or []
    assert (item.value, item.band.high, item.band.weeks) == (20.0, 0.0, 4)


async def test_series_cap_is_checked_before_reading_values(vc, monkeypatch) -> None:
    """系列が上限を超えるときは、値を読まずに省く。"""
    monkeypatch.setattr(compare, "MAX_METRIC_SERIES", 1)
    hour = HOUR0 - H
    await cover(vc, [hour, *weeks_back(hour)])
    for moid in ("host-1", "host-2"):
        sid = await series(vc, moid, "host.cpu.usage_pct")
        await add(stat(sid, hour, 90.0))

    async def fail(*args, **kwargs):
        raise AssertionError("値を読んだ")

    monkeypatch.setattr(compare._Comparison, "_metric_values", fail)
    result = await judge(vc, hour, hour + H)
    assert result.unusual_metrics is None and result.unusual_metrics_omitted


async def test_series_at_the_cap_are_still_judged(vc, monkeypatch) -> None:
    """系列がちょうど上限の数なら、省かずに判定する。"""
    monkeypatch.setattr(compare, "MAX_METRIC_SERIES", 2)
    hour = HOUR0 - H
    await cover(vc, [hour, *weeks_back(hour)])
    for moid in ("host-1", "host-2"):
        sid = await series(vc, moid, "host.cpu.usage_pct")
        await add(*(stat(sid, h, 10.0) for h in weeks_back(hour)), stat(sid, hour, 90.0))
    result = await judge(vc, hour, hour + H)
    assert not result.unusual_metrics_omitted
    assert sorted(i.entity_moid for i in result.unusual_metrics or []) == ["host-1", "host-2"]


# --- 収集の記録（Issue #443） ------------------------------------------------------------


async def test_a_metrics_only_hour_after_recording_began_is_not_used(vc) -> None:
    """記録を始めた後の週で、メトリクスは届いたがイベントを取りきれなかった時間帯は 0 件として使わない（Issue #439 の欠点）。"""
    hour = HOUR0 - H
    await recording(vc, EVENTS, hour - 5 * W)
    await cover(vc, [hour, *weeks_back(hour)])
    await collected(vc, EVENTS, [hour, *weeks_back(hour, (1, 2, 3))])
    # 4 週前はメトリクスの coverage だけがあり、イベントのコレクタは取りきっていない。
    await collected(vc, EVENTS, [hour - 4 * W], complete=False)
    await add(count(vc, hour, "A", 6))
    result = await judge(vc, hour, hour + H)
    [item] = result.unusual_event_types or []
    assert (item.band.low, item.band.high, item.band.weeks) == (0, 0, 3)


async def test_a_week_where_only_the_tasks_collector_missed_the_hour_is_not_used(vc) -> None:
    hour = HOUR0 - H
    for collector in (EVENTS, TASKS):
        await recording(vc, collector, hour - 5 * W)
        await collected(vc, collector, [hour], complete=False)
    await cover(vc, [hour, *weeks_back(hour)])
    await collected(vc, EVENTS, weeks_back(hour))
    await collected(vc, TASKS, weeks_back(hour, (1, 3, 4)))
    await add(count(vc, hour, "A", 6))
    [item] = (await judge(vc, hour, hour + H)).unusual_event_types or []
    assert item.band.weeks == 3


async def test_a_collector_without_a_record_now_is_not_required(vc) -> None:
    """今の時間帯に記録の無いコレクタ（無効にした、今は失敗している）は、過去の週でも求めない。"""
    hour = HOUR0 - H
    await recording(vc, EVENTS, hour - 5 * W)
    await recording(vc, TASKS, hour - 5 * W)
    await cover(vc, [hour, *weeks_back(hour)])
    await collected(vc, EVENTS, [hour, *weeks_back(hour)])
    await collected(vc, TASKS, weeks_back(hour, (1,)))
    await add(count(vc, hour, "A", 6))
    [item] = (await judge(vc, hour, hour + H)).unusual_event_types or []
    assert item.band.weeks == 4


async def test_weeks_before_recording_began_fall_back_to_coverage(vc) -> None:
    """記録を始める前の週は coverage で選ぶ。カーソルの古いコレクタを展開した直後も「ならし中」にしない。

    記録が時間帯の途中から始まった週（2 週前）も、その時間帯は記録の前として扱う。
    """
    hour = HOUR0 - H
    await recording(vc, EVENTS, hour - 2 * W + timedelta(minutes=30))
    await cover(vc, [hour, *weeks_back(hour)])
    await collected(vc, EVENTS, [hour, hour - W])
    await collected(vc, EVENTS, [hour - 2 * W], complete=False)
    await add(count(vc, hour, "A", 6))
    result = await judge(vc, hour, hour + H)
    assert result.baseline_status == "ok"
    [item] = result.unusual_event_types or []
    assert item.band.weeks == 4


async def test_the_running_hour_with_only_a_partial_record_is_judged(vc) -> None:
    """今の進行中の時間帯は、記録が取りきれていなくても（complete=false）、記録があれば比べる。"""
    await recording(vc, EVENTS, HOUR0 - 5 * W)
    await collected(vc, EVENTS, [HOUR0], complete=False)
    await collected(vc, EVENTS, weeks_back(HOUR0))
    await add(count(vc, HOUR0, "A", 6))
    result = await judge(vc, HOUR0, NOW)
    [item] = result.unusual_event_types or []
    assert (item.hour_start_utc, item.band.weeks) == (HOUR0, 4)


async def test_types_of_collectors_that_began_recording_recently_keep_earlier_weeks(vc) -> None:
    """記録を始める前の週は、種別を出したコレクタにかかわらず coverage で選ぶ。

    前から動いていて記録だけを今始めた組み込みのコレクタ（展開の直後）と、後から足したコレクタは区別できない。
    後から足したコレクタの種別も、記録の前の週と比べる（計画書 docs/plans/2026-12-02-event-collection-coverage.md の 4 章）。
    """
    hour = HOUR0 - H
    added = "example.plugin"
    await recording(vc, EVENTS, hour - timedelta(days=2))
    await recording(vc, added, hour - 3 * W + timedelta(minutes=30))
    await cover(vc, [hour, *weeks_back(hour)])
    await collected(vc, EVENTS, [hour])
    await collected(vc, added, [hour, *weeks_back(hour, (1, 2))])
    await add(
        count(vc, hour, "A", 6), count(vc, hour, "X", 6),
        raw_event(vc, hour, "A", EVENTS, 1), raw_event(vc, hour, "X", added, 2),
    )
    result = await judge(vc, hour, hour + H)
    weeks = {item.event_type: item.band.weeks for item in result.unusual_event_types or []}
    assert weeks == {"A": 4, "X": 4}


async def test_recording_that_began_exactly_at_the_past_hour_requires_it(vc) -> None:
    """記録がちょうどその週の時間帯の始まりから始まっていれば、その時間帯を取りきっていることを求める。"""
    hour = HOUR0 - H
    await recording(vc, EVENTS, hour - 2 * W)
    await cover(vc, [hour, *weeks_back(hour)])
    await collected(vc, EVENTS, [hour, hour - W])
    await add(count(vc, hour, "A", 6))
    [item] = (await judge(vc, hour, hour + H)).unusual_event_types or []
    # 2 週前は取りきれておらず除く。3・4 週前は記録の前なので coverage で使う。
    assert item.band.weeks == 3


@pytest.mark.parametrize(("missing", "weeks"), [(None, 3), ("after", 2)])
async def test_a_multi_day_window_mixing_hours_before_and_after_recording(vc, missing, weeks) -> None:
    """24 時間を超える期間で、1 週前の範囲の途中から記録が始まった。

    記録の前の時間帯は coverage（取りきった記録は無い）、後の時間帯は取りきった記録で判定し、すべて満たした週だけ使う。
    3 週前は coverage が 1 時間欠けているので、どの場合も使わない。
    """
    start = HOUR0 - timedelta(days=2)
    hours = [start + i * H for i in range(49)]
    since = start - W + 10 * H
    await recording(vc, EVENTS, since)
    await cover(vc, hours)
    await collected(vc, EVENTS, hours, complete=False)
    for k in (1, 2, 3, 4):
        past = [h - k * W for h in hours]
        await cover(vc, past[1:] if k == 3 else past)
        await collected(vc, EVENTS, [h for h in past if h >= since])
    if missing == "after":
        async with db.session_scope() as session:
            row = await session.get(HourlyEventCoverage, (vc, EVENTS, since + 5 * H))
            row.complete = False
    await add(*(count(vc, h, "A", 1) for h in hours[:20]))
    [item] = (await judge(vc, start)).unusual_event_types or []
    assert item.band.weeks == weeks


async def test_dst_end_both_repeated_hours_need_the_shared_past_hour(vc) -> None:
    """夏時間の終わりの日の 2 つの 01:00 は、どちらも過去の週の同じ 01:00 と比べる。"""
    ny = make_settings(digest_display_timezone="America/New_York")
    first = datetime(2026, 11, 1, 5, tzinfo=timezone.utc)  # 01:00 EDT
    second = first + H  # 01:00 EST
    past = [datetime(2026, 10, 25, 5, tzinfo=timezone.utc) - (k - 1) * W for k in (1, 2, 3, 4)]
    await recording(vc, EVENTS, past[-1] - W)
    await cover(vc, [first, second, *past])
    await collected(vc, EVENTS, [first, second, *past])
    await add(count(vc, first, "A", 6), count(vc, second, "B", 6))
    result = await judge(vc, first, second + H, settings=ny, now=second + 2 * H)
    weeks = {item.event_type: (item.hour_start_utc, item.band.weeks) for item in result.unusual_event_types or []}
    assert weeks == {"A": (first, 4), "B": (second, 4)}
