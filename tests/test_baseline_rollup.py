"""平常時との比較の集計（印、数え直し、追いつき、保持）を実際の DB で検証する。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant_plugin_api import (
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
    EventRecord,
    HourlyCoverage,
    HourlyEventCount,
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
from vcenter_event_assistant.services.ingestion import ingest_metrics_for_vcenter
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


async def start_state(settings: Settings, now: datetime = NOW) -> None:
    """最初の追いつきを済ませ、以降のテストで印の動きだけを見られるようにする。"""
    await run_rollup(settings, now=now)
    assert await marks() == {}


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


async def test_events_backfilled_after_a_long_failure_leave_the_hour_at_zero(vc):
    """失敗が凍結の境界を越えて続くと、取り直したイベントで数え直さず、coverage は残る（Issue #439）。

    その時間帯は、過去の週としてイベント 0 件で比較に入る。イベントの収集の成否を記録するようにしたら見直す。
    """
    settings = make_settings()
    await start_state(settings)
    yesterday = NOW - timedelta(days=1)
    await ingest(vc, settings, metrics=[metric(yesterday, 5)])
    await run_rollup(settings, now=NOW)
    await ingest(vc, settings, events=[event(yesterday)])
    later = NOW + timedelta(days=7)
    # 取り直しで印は付くが、集計のジョブが動く時点で凍結の境界より古いので捨てる。
    assert set(await marks()) == {("event", HOUR0 - timedelta(days=1))}
    assert yesterday < rollup.freeze_boundary(settings, "event", later)
    assert await run_rollup(settings, now=later) == 0
    assert await event_counts() == {}
    assert [as_utc(row.hour_start) for row in await rows(HourlyCoverage)] == [HOUR0 - timedelta(days=1)]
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


async def test_deleting_a_vcenter_cascades_to_rollups(vc):
    settings = make_settings()
    await start_state(settings)
    await ingest(vc, settings, metrics=[metric(NOW, 5)], events=[event(NOW)], logs=[log(NOW, "error")])
    await run_rollup(settings, now=NOW)
    await ingest(vc, settings, events=[event(NOW)])
    async with db.session_scope() as session:
        await session.execute(delete(MetricSample))
        await session.execute(delete(VCenter).where(VCenter.id == vc))
    for model in (MetricSeries, HourlyMetricStat, HourlyEventCount, HourlyLogCount, HourlyCoverage, BaselineDirtyHour):
        assert await rows(model) == [], model
