"""平常時との比較の集計（印、数え直し、追いつき、保持）を実際の DB で検証する。"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant_plugin_api import (
    CollectedRange,
    CollectionBatch,
    CollectorManifest,
    EventInput,
    LogRecordInput,
    MetricDefinition,
    MetricSampleInput,
)
from vcenter_event_assistant_plugin_api.testing import StubCollector
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    BaselineDirtyHour,
    Base,
    BaselineRollupState,
    EventCollectionSpan,
    EventRecord,
    HourlyCoverage,
    HourlyEventCount,
    HourlyEventCoverage,
    HourlyLogCount,
    HourlyMetricStat,
    MetricSample,
    MetricSeries,
    VCenter,
)
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import CollectorRegistration
from vcenter_event_assistant.plugins.runtime import run_collector_for_vcenter
from vcenter_event_assistant.services.baseline import rollup
from vcenter_event_assistant.services.baseline.dirty import upsert_dirty_hours
from vcenter_event_assistant.services.baseline.hours import hour_start, hour_starts
from vcenter_event_assistant.services.baseline.rollup import purge_old_baseline, run_rollup
from vcenter_event_assistant.services.baseline.spans import record_event_range
from vcenter_event_assistant.services.ingestion import ingest_metrics_for_vcenter
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.settings import Settings

# 2026-11-24 12:10 JST。時間帯は 12:00 JST（03:00 UTC）から。
NOW = datetime(2026, 11, 24, 3, 10, tzinfo=timezone.utc)
HOUR0 = datetime(2026, 11, 24, 3, tzinfo=timezone.utc)
TOKYO = ZoneInfo("Asia/Tokyo")


def make_settings(**overrides) -> Settings:
    values = {"digest_display_timezone": "Asia/Tokyo", **overrides}
    return Settings(**values)


@pytest.fixture(params=["sqlite", "postgres"])
async def vc(request, monkeypatch):
    engine = admin = None
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
        schema = f"baseline_{uuid4().hex}"
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
        monkeypatch.setattr(db, "_session_factory", async_sessionmaker(engine, expire_on_commit=False))
    try:
        if engine is not None:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        async with db.session_scope() as session:
            row = VCenter(name="Test VC", host="vc.example", username="u", password="p")
            session.add(row)
            await session.flush()
        yield row.id
    finally:
        if engine is not None:
            await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            await admin.dispose()


async def ingest(vcenter_id, settings: Settings, *, events=(), metrics=(), logs=()):
    manifest = CollectorManifest(
        "test.baseline", "Baseline", "1", data_kinds=frozenset({"event", "metric", "log"}),
        metric_definitions=tuple(
            MetricDefinition(key, key, "%", entity_type)
            for key, entity_type in (
                ("host.cpu.usage_pct", "HostSystem"),
                ("host.net.bytes_rx_kbps", "HostSystem"),
                ("datastore.space.used_pct", "Datastore"),
            )
        ),
    )
    batch = CollectionBatch(events=tuple(events), metrics=tuple(metrics), logs=tuple(logs))
    plugin = StubCollector(manifest, batches=[batch])
    reg = CollectorRegistration("test.baseline", plugin, "test", CollectorConfig(True, 60), "enabled")
    result = await run_collector_for_vcenter(settings, reg, vcenter_id)
    assert result.status == "ok", result


_keys = iter(range(1, 1_000_000))


def event(at: datetime, event_type: str = "VmPoweredOffEvent") -> EventInput:
    return EventInput(occurred_at=at, event_type=event_type, message="m", vmware_key=next(_keys))


def metric(at: datetime, value: float, *, key="host.cpu.usage_pct", moid="host-1", entity_type="HostSystem"):
    return MetricSampleInput(at, entity_type, moid, f"name-{moid}", key, value)


def log(at: datetime, severity: str | None, *, host="esx-1"):
    return LogRecordInput("src", host, "hostd", "gen", next(_keys), at, "message", occurred_at=at, severity=severity)


async def rows(model):
    async with db.session_scope() as session:
        return (await session.scalars(select(model))).all()


async def marks():
    async with db.session_scope() as session:
        return {
            (source, as_utc(hour)): version
            for source, hour, version in (await session.execute(
                select(BaselineDirtyHour.source, BaselineDirtyHour.hour_start, BaselineDirtyHour.version)
            )).all()
        }


async def event_counts():
    return {(as_utc(row.hour_start), row.event_type): row.event_count for row in await rows(HourlyEventCount)}


COLLECTOR = "test.events"
H = timedelta(hours=1)


async def ingest_range(
    vcenter_id, settings: Settings, monkeypatch, start: datetime, end: datetime, *,
    now: datetime = NOW, collector: str = COLLECTOR, events=(), data_kinds=frozenset({"event"}),
):
    """取りきった範囲を持つバッチを取り込む（Issue #443）。取り込みの時刻は ``now`` にする。"""
    monkeypatch.setattr("vcenter_event_assistant.plugins.runtime.utcnow", lambda: now)
    manifest = CollectorManifest(collector, collector, "1", data_kinds=data_kinds)
    batch = CollectionBatch(events=tuple(events), event_range=CollectedRange(start, end))
    plugin = StubCollector(manifest, batches=[batch])
    reg = CollectorRegistration(collector, plugin, "test", CollectorConfig(True, 60), "enabled")
    result = await run_collector_for_vcenter(settings, reg, vcenter_id)
    assert result.status == "ok", result


async def spans() -> list[tuple[str, datetime, datetime]]:
    return sorted(
        (row.collector_id, as_utc(row.span_start), as_utc(row.span_end)) for row in await rows(EventCollectionSpan)
    )


async def event_coverage() -> dict[tuple[str, datetime], bool]:
    return {(row.collector_id, as_utc(row.hour_start)): row.complete for row in await rows(HourlyEventCoverage)}


async def event_marks() -> set[datetime]:
    return {hour for source, hour in await marks() if source == "event"}


async def start_state(settings: Settings, now: datetime = NOW) -> None:
    """最初の追いつきを済ませた状態にし、以降のテストで印の動きだけを見られるようにする。

    空の DB では、追いつきは数え直すものの無い時間帯に印を付けて消すだけなので、状態の行だけを入れる
    （PostgreSQL では、約 500 の時間帯を 1 つずつ数え直すと 1 件に数秒かかる）。
    最初の追いつきそのものは ``test_initial_catch_up_counts_raw_rows_within_retention`` で確かめる。
    """
    assert await marks() == {}
    _, tz_name = resolve_digest_timezone(settings)
    async with db.session_scope() as session:
        session.add(BaselineRollupState(id=rollup._STATE_ID, timezone=tz_name, started_at=now))


# --- 時間帯 ---


def test_hour_start_uses_local_hour_with_quarter_offsets():
    assert hour_start(NOW, TOKYO) == HOUR0
    kathmandu = ZoneInfo("Asia/Kathmandu")  # +5:45
    assert hour_start(NOW, kathmandu) == datetime(2026, 11, 24, 2, 15, tzinfo=timezone.utc)


def test_hour_starts_follow_daylight_saving_changes():
    new_york = ZoneInfo("America/New_York")
    # 2026-11-01 は夏時間の終わり。1 時台が 2 回あるので、地方時の 1 日は 25 時間になる。
    fall = list(hour_starts(
        datetime(2026, 11, 1, 4, tzinfo=timezone.utc), datetime(2026, 11, 2, 5, tzinfo=timezone.utc), new_york,
    ))
    assert len(fall) == 25
    assert len(set(fall)) == 25
    # 2026-03-08 は夏時間の始まり。2 時台がないので 23 時間になる。
    spring = list(hour_starts(
        datetime(2026, 3, 8, 5, tzinfo=timezone.utc), datetime(2026, 3, 9, 4, tzinfo=timezone.utc), new_york,
    ))
    assert len(spring) == 23
    assert all(b - a == timedelta(hours=1) for a, b in zip(spring, spring[1:]))


# --- 書き込みと数え直し ---


async def test_plugin_batch_marks_hours_and_rollup_counts_them(vc):
    settings = make_settings()
    await start_state(settings)
    await ingest(
        vc, settings,
        events=[event(NOW), event(NOW + timedelta(minutes=5)), event(NOW, "HostConnectionLostEvent")],
        metrics=[
            metric(NOW, 10), metric(NOW + timedelta(minutes=5), 30),
            metric(NOW, 50, key="host.net.bytes_rx_kbps", moid="host-1:vmnic0"),
            metric(NOW, 70, key="datastore.space.used_pct", moid="datastore-1", entity_type="Datastore"),
        ],
        logs=[log(NOW, "info"), log(NOW, "warning"), log(NOW, "Error "), log(NOW, None, host="esx-2")],
    )
    assert set(await marks()) == {("event", HOUR0), ("metric", HOUR0), ("log", HOUR0)}

    assert await run_rollup(settings, now=NOW) == 3
    assert await marks() == {}
    assert await event_counts() == {(HOUR0, "VmPoweredOffEvent"): 2, (HOUR0, "HostConnectionLostEvent"): 1}

    series = {row.id: (row.entity_moid, row.metric_key, row.entity_name) for row in await rows(MetricSeries)}
    stats = {
        series[row.series_id][:2]: (row.sample_count, row.value_sum, row.value_min, row.value_max)
        for row in await rows(HourlyMetricStat)
    }
    # データストアの容量は既定（host.*、HostSystem）では集計しない。
    assert stats == {
        ("host-1", "host.cpu.usage_pct"): (2, 40.0, 10.0, 30.0),
        ("host-1:vmnic0", "host.net.bytes_rx_kbps"): (1, 50.0, 50.0, 50.0),
    }
    assert ("host-1", "host.cpu.usage_pct", "name-host-1") in series.values()

    logs = {row.host: (row.log_count, row.warning_count, row.error_count) for row in await rows(HourlyLogCount)}
    assert logs == {"esx-1": (3, 2, 1), "esx-2": (1, 0, 0)}
    assert [as_utc(row.hour_start) for row in await rows(HourlyCoverage)] == [HOUR0]


async def test_initial_catch_up_counts_raw_rows_within_retention(vc):
    settings = make_settings()
    async with db.session_scope() as session:
        session.add_all([
            EventRecord(vcenter_id=vc, occurred_at=NOW - timedelta(days=2), event_type="Old",
                        message="m", vmware_key=1),
            # 生データの保持（7 日）から外れかけた時間帯は数え直さない。
            EventRecord(vcenter_id=vc, occurred_at=NOW - timedelta(days=7), event_type="Expired",
                        message="m", vmware_key=2),
        ])
    await run_rollup(settings, now=NOW)
    assert await event_counts() == {(HOUR0 - timedelta(days=2), "Old"): 1}
    assert await marks() == {}
    state, = await rows(BaselineRollupState)
    assert state.timezone == "Asia/Tokyo"


async def test_late_row_recounts_an_old_hour(vc):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, events=[event(NOW)])
    await run_rollup(settings, now=NOW)
    yesterday = NOW - timedelta(days=1)
    await ingest(vc, settings, events=[event(yesterday)])
    assert set(await marks()) == {("event", HOUR0 - timedelta(days=1))}
    await run_rollup(settings, now=NOW)
    assert await event_counts() == {
        (HOUR0, "VmPoweredOffEvent"): 1,
        (HOUR0 - timedelta(days=1), "VmPoweredOffEvent"): 1,
    }


async def test_write_committed_during_recount_keeps_the_mark(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, events=[event(NOW)])
    original = rollup._recount_events

    async def recount_while_another_write_commits(session, vcenter_id, hour):
        await original(session, vcenter_id, hour)
        # 別のトランザクションの書き込みがコミットし、印の version を進めたのと同じ状態を作る。
        await session.execute(update(BaselineDirtyHour).values(version=BaselineDirtyHour.version + 1))

    monkeypatch.setattr(rollup, "_recount_events", recount_while_another_write_commits)
    await run_rollup(settings, now=NOW)
    assert await marks() == {("event", HOUR0): 2}
    monkeypatch.setattr(rollup, "_recount_events", original)
    await run_rollup(settings, now=NOW)
    assert await marks() == {}


async def test_failed_recount_keeps_the_mark_and_continues(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, events=[event(NOW)], logs=[log(NOW, "error")])

    async def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(rollup, "_recount_logs", broken)
    assert await run_rollup(settings, now=NOW) == 1
    assert set(await marks()) == {("log", HOUR0)}
    assert await event_counts() == {(HOUR0, "VmPoweredOffEvent"): 1}
    assert await rows(HourlyLogCount) == []


async def test_recount_removes_keys_that_vanished(vc):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, events=[event(NOW, "Gone"), event(NOW, "Kept")])
    await run_rollup(settings, now=NOW)
    async with db.session_scope() as session:
        await session.execute(delete(EventRecord).where(EventRecord.event_type == "Gone"))
        await upsert_dirty_hours(session, [(vc, "event", HOUR0)])
    await run_rollup(settings, now=NOW)
    assert await event_counts() == {(HOUR0, "Kept"): 1}


async def test_marks_before_the_freeze_boundary_are_dropped(vc):
    settings = make_settings()
    await start_state(settings)
    old = HOUR0 - timedelta(days=7)
    async with db.session_scope() as session:
        session.add(EventRecord(vcenter_id=vc, occurred_at=old, event_type="Old", message="m", vmware_key=1))
        await upsert_dirty_hours(session, [(vc, "event", old)])
    assert await run_rollup(settings, now=NOW) == 0
    assert await marks() == {}
    assert await event_counts() == {}


async def test_coverage_marks_hours_with_metrics_but_no_events(vc):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, metrics=[metric(NOW, 5)])
    await run_rollup(settings, now=NOW)
    assert await event_counts() == {}
    assert [as_utc(row.hour_start) for row in await rows(HourlyCoverage)] == [HOUR0]


async def test_events_backfilled_after_a_short_failure_fill_a_metrics_only_hour(vc):
    """イベントの収集だけが失敗した時間帯も、復旧後に取り直したイベントで数え直す（Issue #439）。"""
    settings = make_settings()
    await start_state(settings)
    yesterday = NOW - timedelta(days=1)
    await ingest(vc, settings, metrics=[metric(yesterday, 5)])
    await run_rollup(settings, now=NOW)
    # メトリクスだけで coverage が付き、比較ではイベント 0 件の時間帯として扱われる。
    assert [as_utc(row.hour_start) for row in await rows(HourlyCoverage)] == [HOUR0 - timedelta(days=1)]
    assert await event_counts() == {}
    await ingest(vc, settings, events=[event(yesterday)])
    await run_rollup(settings, now=NOW)
    assert await event_counts() == {(HOUR0 - timedelta(days=1), "VmPoweredOffEvent"): 1}


async def test_events_backfilled_after_a_long_failure_leave_no_collection_record(vc, monkeypatch):
    """失敗が凍結の境界を越えて続くと、取り直したイベントで数え直さない（Issue #439・#443）。

    件数は 0 のまま、メトリクスで付いた coverage も残る。ただしコレクタの時間帯の記録
    （``hourly_event_coverage``）は書かれないので、比較では「0 件」ではなく「収集していない」になる。
    """
    settings = make_settings()
    await start_state(settings)
    yesterday = NOW - timedelta(days=1)
    await ingest(vc, settings, metrics=[metric(yesterday, 5)])
    await run_rollup(settings, now=NOW)
    # 復旧後の取り直し。範囲は前回のカーソル（失敗の前）から今まで。
    await ingest_range(
        vc, settings, monkeypatch, yesterday - timedelta(hours=1), NOW, events=[event(yesterday)],
    )
    later = NOW + timedelta(days=7)
    # 取り直しで印は付くが、集計のジョブが動く時点で凍結の境界より古いので捨てる。
    assert set(await marks()) == {("event", hour) for hour in hour_starts(yesterday - H, NOW, TOKYO)}
    assert NOW < rollup.freeze_boundary(settings, "event", later)
    assert await run_rollup(settings, now=later) == 0
    assert await event_counts() == {}
    assert [as_utc(row.hour_start) for row in await rows(HourlyCoverage)] == [HOUR0 - timedelta(days=1)]
    assert (COLLECTOR, HOUR0 - timedelta(days=1)) not in await event_coverage()
    assert await marks() == {}


async def test_disabled_baseline_keeps_marking_so_reenabling_catches_up(vc):
    settings = make_settings()
    await start_state(settings)
    disabled = make_settings(baseline_enabled=False)
    await ingest(vc, disabled, events=[event(NOW)])
    # 止めている間も印は付け、集計だけを止める。
    assert set(await marks()) == {("event", HOUR0)}
    assert await run_rollup(disabled, now=NOW) == 0
    assert await event_counts() == {}
    # 掃除を待たずに再び有効にしても、止めていた間の時間帯を数える。
    await run_rollup(settings, now=NOW)
    assert await event_counts() == {(HOUR0, "VmPoweredOffEvent"): 1}


async def test_non_utc_offsets_are_stored_and_counted_in_utc(vc):
    settings = make_settings()
    await start_state(settings)
    jst = timezone(timedelta(hours=9))
    await ingest(vc, settings, events=[event(NOW.astimezone(jst))], metrics=[metric(NOW.astimezone(jst), 7)])
    await run_rollup(settings, now=NOW)
    assert await event_counts() == {(HOUR0, "VmPoweredOffEvent"): 1}
    stat, = await rows(HourlyMetricStat)
    assert (as_utc(stat.hour_start), stat.value_max) == (HOUR0, 7.0)
    saved, = await rows(EventRecord)
    assert as_utc(saved.occurred_at) == NOW


async def test_builtin_metric_ingestion_marks_hours(vc):
    settings = make_settings(mock_mode=True)
    async with db.session_scope() as session:
        vcenter = await session.get(VCenter, vc)
        assert await ingest_metrics_for_vcenter(session, vcenter, settings=settings) > 0
    assert {source for source, _ in await marks()} == {"metric"}


async def test_late_old_hour_does_not_overwrite_a_newer_series_name(vc):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, metrics=[metric(NOW, 1)])
    await run_rollup(settings, now=NOW)
    async with db.session_scope() as session:
        await session.execute(update(MetricSample).values(entity_name="new-name"))
        session.add(MetricSample(
            vcenter_id=vc, sampled_at=NOW - timedelta(hours=5), entity_type="HostSystem", entity_moid="host-1",
            entity_name="old-name", metric_key="host.cpu.usage_pct", value=2,
        ))
        await upsert_dirty_hours(session, [(vc, "metric", HOUR0), (vc, "metric", HOUR0 - timedelta(hours=5))])
    await run_rollup(settings, now=NOW)
    series, = await rows(MetricSeries)
    assert (series.entity_name, as_utc(series.name_hour)) == ("new-name", HOUR0)
    assert len(await rows(HourlyMetricStat)) == 2


async def test_timezone_change_rebuilds_only_when_hour_boundaries_move(vc):
    tokyo = make_settings()
    await ingest(vc, tokyo, events=[event(NOW)])
    await run_rollup(tokyo, now=NOW)
    seoul = make_settings(digest_display_timezone="Asia/Seoul")  # 端数は同じ（+9:00）
    await run_rollup(seoul, now=NOW)
    state, = await rows(BaselineRollupState)
    assert state.timezone == "Asia/Seoul"
    assert await event_counts() == {(HOUR0, "VmPoweredOffEvent"): 1}

    kathmandu = make_settings(digest_display_timezone="Asia/Kathmandu")  # +5:45
    await run_rollup(kathmandu, now=NOW)
    assert await event_counts() == {(datetime(2026, 11, 24, 2, 15, tzinfo=timezone.utc), "VmPoweredOffEvent"): 1}


# --- 保持と削除 ---


async def test_purge_removes_old_rollups_and_orphan_series(vc):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, metrics=[metric(NOW, 5)], events=[event(NOW)])
    await run_rollup(settings, now=NOW)
    later = NOW + timedelta(days=settings.baseline_retention_days_value(), hours=2)
    async with db.session_scope() as session:
        assert await purge_old_baseline(session, settings=settings, now=later) == 3
    assert await rows(HourlyMetricStat) == []
    assert await rows(MetricSeries) == []
    assert await rows(HourlyEventCount) == []
    assert await rows(HourlyCoverage) == []


async def test_deleting_a_vcenter_cascades_to_rollups(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, metrics=[metric(NOW, 5)], events=[event(NOW)], logs=[log(NOW, "error")])
    await ingest_range(vc, settings, monkeypatch, HOUR0 - timedelta(hours=2), NOW)
    await run_rollup(settings, now=NOW)
    await ingest(vc, settings, events=[event(NOW)])
    assert await rows(HourlyEventCoverage)
    async with db.session_scope() as session:
        await session.execute(delete(MetricSample))
        await session.execute(delete(VCenter).where(VCenter.id == vc))
    for model in (
        MetricSeries, HourlyMetricStat, HourlyEventCount, HourlyLogCount, HourlyCoverage, BaselineDirtyHour,
        EventCollectionSpan, HourlyEventCoverage,
    ):
        assert await rows(model) == [], model


# --- 取りきった範囲（Issue #443） ---

P = HOUR0 - H  # 11:00 JST


async def test_runs_across_an_hour_continue_one_span_and_mark_only_what_grew(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P + timedelta(minutes=50), HOUR0 + timedelta(minutes=5),
                       now=HOUR0 + timedelta(minutes=5))
    assert await event_marks() == {P, HOUR0}
    await run_rollup(settings, now=HOUR0 + timedelta(minutes=5))
    # 次の回は前回のカーソルから 1 秒戻して始まる。範囲は続く。
    await ingest_range(vc, settings, monkeypatch, HOUR0 + timedelta(minutes=4, seconds=59), NOW)
    assert await spans() == [(COLLECTOR, P + timedelta(minutes=50), NOW)]
    assert await event_marks() == {HOUR0}, "延ばした分が触れる時間帯だけに印を付ける"
    await run_rollup(settings, now=NOW)
    assert await event_coverage() == {(COLLECTOR, P): False, (COLLECTOR, HOUR0): False}

    # 正時を越えると、その時間帯を丸ごと取りきったことになる。
    later = HOUR0 + H + timedelta(minutes=1)
    await ingest_range(vc, settings, monkeypatch, NOW - timedelta(seconds=1), later, now=later)
    assert await event_marks() == {HOUR0, HOUR0 + H}
    await run_rollup(settings, now=later)
    assert await event_coverage() == {
        (COLLECTOR, P): False, (COLLECTOR, HOUR0): True, (COLLECTOR, HOUR0 + H): False,
    }


async def test_a_run_after_failures_continues_from_the_old_cursor(vc, monkeypatch):
    """失敗した回は何も書かない。復旧後の回は古いカーソルから始まるので、範囲は続き、間も取りきったことになる。"""
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P - H, P + timedelta(minutes=2), now=P + timedelta(minutes=2))
    failing = StubCollector(
        CollectorManifest(COLLECTOR, COLLECTOR, "1", data_kinds=frozenset({"event"})),
        fault="raise", error=RuntimeError("vCenter down"),
    )
    reg = CollectorRegistration(COLLECTOR, failing, "test", CollectorConfig(True, 60), "enabled")
    assert (await run_collector_for_vcenter(settings, reg, vc)).status == "failed"
    await ingest_range(vc, settings, monkeypatch, P + timedelta(minutes=1), NOW)
    assert await spans() == [(COLLECTOR, P - H, NOW)]
    await run_rollup(settings, now=NOW)
    assert await event_coverage() == {
        (COLLECTOR, P - H): True, (COLLECTOR, P): True, (COLLECTOR, HOUR0): False,
    }


async def test_a_gap_starts_a_new_span_and_keeps_the_old_hours(vc, monkeypatch):
    """範囲が置き換わってから集計のジョブが動いても、前の範囲が丸ごと含む時間帯の記録は失わない。"""
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P - timedelta(minutes=5), HOUR0 + timedelta(minutes=1),
                       now=HOUR0 + timedelta(minutes=1))
    await ingest_range(vc, settings, monkeypatch, HOUR0 + timedelta(minutes=5), NOW)
    assert await spans() == [
        (COLLECTOR, P - timedelta(minutes=5), HOUR0 + timedelta(minutes=1)),
        (COLLECTOR, HOUR0 + timedelta(minutes=5), NOW),
    ]
    await run_rollup(settings, now=NOW)
    assert await event_coverage() == {
        (COLLECTOR, P - H): False, (COLLECTOR, P): True, (COLLECTOR, HOUR0): False,
    }


async def test_a_stale_cursor_does_not_claim_hours_that_cannot_be_recounted(vc, monkeypatch):
    """カーソルが古い静かなコレクタ（3 週前）でも、記録の始まりは凍結の境界にとどめる。"""
    settings = make_settings()
    await start_state(settings)
    stale = NOW - timedelta(days=21)
    await ingest_range(vc, settings, monkeypatch, stale, NOW)
    boundary = rollup.freeze_boundary(settings, "event", NOW)
    assert await spans() == [(COLLECTOR, boundary, NOW)]
    assert min(await event_marks()) == hour_start(boundary, TOKYO)
    await run_rollup(settings, now=NOW)
    # 空の回が続いても、カーソルは古いまま。範囲は続き、印は延ばした分の時間帯だけに付く。
    later = NOW + timedelta(minutes=2)
    await ingest_range(vc, settings, monkeypatch, stale, later, now=later)
    assert await spans() == [(COLLECTOR, boundary, later)]
    assert await event_marks() == {HOUR0}


@pytest.mark.parametrize(
    ("start", "end", "data_kinds"),
    [
        (NOW + timedelta(minutes=1), NOW + timedelta(minutes=5), frozenset({"event"})),  # 未来の範囲
        (NOW - timedelta(minutes=5), NOW, frozenset({"metric"})),  # event を宣言していない
        (NOW, NOW, frozenset({"event"})),  # 空の範囲
    ],
)
async def test_unusable_ranges_are_not_recorded(vc, monkeypatch, start, end, data_kinds):
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, start, end, data_kinds=data_kinds)
    assert await spans() == []
    assert await event_marks() == set()


async def test_a_batch_without_a_range_records_nothing(vc):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, events=[event(NOW)])
    assert await spans() == []
    await run_rollup(settings, now=NOW)
    assert await event_coverage() == {}


async def test_a_future_end_is_clipped_to_now(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, NOW - timedelta(minutes=5), NOW + H)
    assert await spans() == [(COLLECTOR, NOW - timedelta(minutes=5), NOW)]


@pytest.mark.parametrize("skew", [timedelta(seconds=5), timedelta(minutes=10)])
async def test_a_vcenter_clock_ahead_of_the_app_keeps_one_span(vc, monkeypatch, skew):
    """vCenter の時計が進んでいると、主張の終わり（イベントの時刻）がアプリの今の時刻を越える。

    次の回はそこから 1 秒戻して始まるので、今の時刻で丸めた終わりより後から始まる。それでも範囲は続く。
    """
    settings = make_settings()
    await start_state(settings)
    since = P + timedelta(minutes=50)
    app_now = since
    while app_now < HOUR0 + H + timedelta(minutes=5):
        app_now += timedelta(minutes=2)
        # 取得の直前に起きたイベント。vCenter の時計では app_now + skew。
        max_seen = app_now + skew
        await ingest_range(vc, settings, monkeypatch, since, max(app_now, max_seen), now=app_now)
        since = max_seen - timedelta(seconds=1)
    assert await spans() == [(COLLECTOR, P + timedelta(minutes=50), app_now)]
    await run_rollup(settings, now=app_now)
    assert (await event_coverage())[(COLLECTOR, HOUR0)] is True


async def test_a_range_starting_exactly_at_the_previous_end_continues(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P, HOUR0, now=HOUR0)
    await ingest_range(vc, settings, monkeypatch, HOUR0, NOW)
    assert await spans() == [(COLLECTOR, P, NOW)]


async def test_a_span_ending_on_the_hour_does_not_touch_the_next_hour(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P + timedelta(minutes=30), HOUR0)
    # 次の時間帯にも、別の取り込みで印を付けておく。
    await ingest(vc, settings, events=[event(NOW)])
    assert await event_marks() == {P, HOUR0}
    await run_rollup(settings, now=NOW)
    assert await event_coverage() == {(COLLECTOR, P): False}


@pytest.mark.parametrize(
    ("zone", "start", "old_end", "end", "expected"),
    [
        # +5:30。時間帯は UTC の xx:30 から。延ばした分 [02:20, 02:40) は 01:30 と 02:30 の時間帯に触れる。
        (
            "Asia/Kolkata",
            datetime(2026, 11, 24, 1, tzinfo=timezone.utc),
            datetime(2026, 11, 24, 2, 20, tzinfo=timezone.utc),
            datetime(2026, 11, 24, 2, 40, tzinfo=timezone.utc),
            {datetime(2026, 11, 24, 1, 30, tzinfo=timezone.utc), datetime(2026, 11, 24, 2, 30, tzinfo=timezone.utc)},
        ),
        # 夏時間の終わり。1 回目の 1 時台（05:00 UTC）から 2 回目の 1 時台（06:00 UTC）へ延ばす。
        (
            "America/New_York",
            datetime(2026, 11, 1, 4, tzinfo=timezone.utc),
            datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc),
            datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc),
            {datetime(2026, 11, 1, 5, tzinfo=timezone.utc), datetime(2026, 11, 1, 6, tzinfo=timezone.utc)},
        ),
    ],
)
async def test_extending_a_span_marks_local_hours(vc, monkeypatch, zone, start, old_end, end, expected):
    settings = make_settings(digest_display_timezone=zone)
    await start_state(settings, now=end)
    await ingest_range(vc, settings, monkeypatch, start, old_end, now=old_end)
    await run_rollup(settings, now=end)
    await ingest_range(vc, settings, monkeypatch, old_end - timedelta(seconds=1), end, now=end)
    assert await event_marks() == expected


async def test_extending_after_a_long_failure_marks_only_hours_that_can_be_recounted(vc, monkeypatch):
    """失敗が凍結の境界を越えて続いた後、古いカーソルから取り直すと範囲は続く。

    印は数え直せる時間帯（凍結の境界から）にだけ付き、間の古い時間帯の記録は書かれない。
    """
    settings = make_settings()
    await start_state(settings)
    before = NOW - timedelta(days=8)
    await ingest_range(vc, settings, monkeypatch, before - timedelta(minutes=5), before, now=before)
    old_marks = await event_marks()
    await ingest_range(vc, settings, monkeypatch, before - timedelta(seconds=1), NOW)
    assert await spans() == [(COLLECTOR, before - timedelta(minutes=5), NOW)]
    boundary = rollup.freeze_boundary(settings, "event", NOW)
    assert min(await event_marks() - old_marks) == hour_start(boundary, TOKYO)
    await run_rollup(settings, now=NOW)
    coverage = await event_coverage()
    # 境界を含む時間帯は境界より前に始まるので、数え直されない。
    assert min(hour for _, hour in coverage) == hour_start(boundary, TOKYO) + H
    assert coverage[(COLLECTOR, P)] is True


async def test_purge_keeps_a_span_that_started_long_ago_but_still_grows(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P, NOW)
    later = NOW + timedelta(days=settings.baseline_retention_days_value(), hours=2)
    await ingest_range(vc, settings, monkeypatch, NOW - timedelta(seconds=1), later, now=later)
    async with db.session_scope() as session:
        await purge_old_baseline(session, settings=settings, now=later)
    assert await spans() == [(COLLECTOR, P, later)]


async def test_collectors_are_recorded_separately(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P, NOW)
    await ingest_range(vc, settings, monkeypatch, HOUR0 + timedelta(minutes=5), NOW, collector="test.tasks")
    await run_rollup(settings, now=NOW)
    assert await event_coverage() == {
        (COLLECTOR, P): True, (COLLECTOR, HOUR0): False, ("test.tasks", HOUR0): False,
    }


async def test_disabled_baseline_still_records_spans(vc, monkeypatch):
    settings = make_settings()
    await start_state(settings)
    disabled = make_settings(baseline_enabled=False)
    await ingest_range(vc, disabled, monkeypatch, P, NOW)
    assert await run_rollup(disabled, now=NOW) == 0
    assert await event_coverage() == {}
    await run_rollup(settings, now=NOW)
    assert await event_coverage() == {(COLLECTOR, P): True, (COLLECTOR, HOUR0): False}


@pytest.mark.parametrize(
    ("zone", "expected"),
    [
        # +5:30。時間帯は UTC の xx:30 から。
        ("Asia/Kolkata", {
            datetime(2026, 11, 24, 0, 30, tzinfo=timezone.utc): False,
            datetime(2026, 11, 24, 1, 30, tzinfo=timezone.utc): True,
            datetime(2026, 11, 24, 2, 30, tzinfo=timezone.utc): False,
        }),
        # +5:45。時間帯は UTC の xx:15 から。
        ("Asia/Kathmandu", {
            datetime(2026, 11, 24, 0, 15, tzinfo=timezone.utc): False,
            datetime(2026, 11, 24, 1, 15, tzinfo=timezone.utc): True,
            datetime(2026, 11, 24, 2, 15, tzinfo=timezone.utc): True,
            datetime(2026, 11, 24, 3, 15, tzinfo=timezone.utc): False,
        }),
    ],
)
async def test_a_timezone_change_rebuilds_the_hours_from_the_kept_spans(vc, monkeypatch, zone, expected):
    tokyo = make_settings()
    await start_state(tokyo)
    end = datetime(2026, 11, 24, 3, 20, tzinfo=timezone.utc)
    await ingest_range(vc, tokyo, monkeypatch, datetime(2026, 11, 24, 1, tzinfo=timezone.utc), end, now=end)
    await run_rollup(tokyo, now=end)
    assert (COLLECTOR, P) in await event_coverage()
    await run_rollup(make_settings(digest_display_timezone=zone), now=end)
    assert await event_coverage() == {(COLLECTOR, hour): complete for hour, complete in expected.items()}


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        # 夏時間の終わり（2026-11-01）。1 時台が 2 回あり（05:00 と 06:00 UTC）、それぞれ別の時間帯になる。
        (
            datetime(2026, 11, 1, 4, 30, tzinfo=timezone.utc), datetime(2026, 11, 1, 7, 30, tzinfo=timezone.utc),
            {4: False, 5: True, 6: True, 7: False},
        ),
        # 夏時間の始まり（2026-03-08）。2 時台が無く、1:00 EST（06:00 UTC）の次は 3:00 EDT（07:00 UTC）。
        (
            datetime(2026, 3, 8, 6, tzinfo=timezone.utc), datetime(2026, 3, 8, 8, tzinfo=timezone.utc),
            {6: True, 7: True},
        ),
    ],
)
async def test_daylight_saving_hours_get_their_own_records(vc, monkeypatch, start, end, expected):
    settings = make_settings(digest_display_timezone="America/New_York")
    await start_state(settings, now=end)
    await ingest_range(vc, settings, monkeypatch, start, end, now=end)
    await run_rollup(settings, now=end)
    assert await event_coverage() == {
        (COLLECTOR, start.replace(hour=hour, minute=0)): complete for hour, complete in expected.items()
    }


async def test_purge_removes_old_spans_and_hour_records_but_keeps_where_recording_began(vc, monkeypatch):
    """古い範囲と時間帯の記録は消すが、コレクタごとに最も古い範囲は残す（記録の始まりを後ろへ動かさない）。"""
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P - H, P, now=P)
    await ingest_range(vc, settings, monkeypatch, P + timedelta(minutes=10), NOW)
    await ingest_range(vc, settings, monkeypatch, P, NOW, collector="test.tasks")
    await run_rollup(settings, now=NOW)
    assert await event_coverage()
    later = NOW + timedelta(days=settings.baseline_retention_days_value(), hours=2)
    async with db.session_scope() as session:
        await purge_old_baseline(session, settings=settings, now=later)
    assert await spans() == [(COLLECTOR, P - H, P), ("test.tasks", P, NOW)]
    assert await event_coverage() == {}


async def test_a_recount_never_lowers_or_drops_an_hour_record(vc, monkeypatch):
    """範囲の行が無くなった後（掃除や手での削除）に数え直しても、時間帯の記録は下がらず消えない。"""
    settings = make_settings()
    await start_state(settings)
    await ingest_range(vc, settings, monkeypatch, P - H, NOW)
    await run_rollup(settings, now=NOW)
    before = await event_coverage()
    assert before[(COLLECTOR, P)] is True
    # 一部だけ重なる範囲に置き換えてから数え直す。
    async with db.session_scope() as session:
        await session.execute(delete(EventCollectionSpan))
        session.add(EventCollectionSpan(
            vcenter_id=vc, collector_id=COLLECTOR, span_start=P + timedelta(minutes=30), span_end=NOW,
            claimed_end=NOW,
        ))
        await upsert_dirty_hours(session, [(vc, "event", P - H), (vc, "event", P)])
    await run_rollup(settings, now=NOW)
    assert await event_coverage() == before


async def test_concurrent_first_runs_are_serialized(vc):
    """行がまだ無いときに 2 つのインスタンスが同時に取り込んでも、範囲は 1 行にまとまる（PostgreSQL）。

    カーソルが古いと、始まりは各インスタンスの今の時刻での凍結の境界に切られ、マイクロ秒単位で違う。
    行のロックだけでは、どちらも行を見ずに別々の始まりの行を入れてしまう。
    """
    async with db.session_scope() as session:
        if session.get_bind().dialect.name != "postgresql":
            pytest.skip("同時の書き込みは PostgreSQL で確かめる")
    settings = make_settings()
    await start_state(settings)
    stale = NOW - timedelta(days=21)
    first_recorded = asyncio.Event()
    release = asyncio.Event()

    async def first() -> None:
        async with db.session_scope() as session:
            await record_event_range(session, settings, vc, COLLECTOR, CollectedRange(stale, NOW), now=NOW)
            first_recorded.set()
            await release.wait()

    async def second() -> None:
        await first_recorded.wait()
        later = NOW + timedelta(seconds=1)
        async with db.session_scope() as session:
            await record_event_range(session, settings, vc, COLLECTOR, CollectedRange(stale, later), now=later)

    tasks = [asyncio.create_task(first()), asyncio.create_task(second())]
    await first_recorded.wait()
    # ロックが無いと、2 本目はこの間に 1 本目のコミットを待たずに行を入れる。
    await asyncio.sleep(0.3)
    release.set()
    await asyncio.gather(*tasks)
    boundary = rollup.freeze_boundary(settings, "event", NOW)
    assert await spans() == [(COLLECTOR, boundary, NOW + timedelta(seconds=1))]
