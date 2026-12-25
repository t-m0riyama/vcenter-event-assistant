"""平常との比較のアラート（``rule_type: "baseline_unusual"``。Issue #576 の計画書 2.4・2.6、PR D1）。

評価は本体の入口（``AlertEvaluator``）から通し、集計の行は、集計のジョブ（``services/baseline/rollup.py``）が残す形で直接作る。
時計は固定で、実際の日付と曜日に左右されない。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す
（自分のスキーマを作って消す）。
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from vcenter_event_assistant_plugin_api import CollectedRange, CollectionBatch, EventInput
from vcenter_event_assistant_plugin_api.collector import EventCollector, FetchedEvents

from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    AlertEventPatternUnit,
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    BaselineRollupState,
    Base,
    EventCollectionSpan,
    EventRecord,
    HourlyCoverage,
    HourlyEventCount,
    HourlyEventCoverage,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins import registry, runtime
from vcenter_event_assistant.plugins.builtin import EventsCollector, TasksCollector
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import CollectorRegistration
from vcenter_event_assistant.services.alerting import alert_eval_baseline_unusual, notification_outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.notify_rules import FIRING_LIMIT
from vcenter_event_assistant.services.baseline import compare
from vcenter_event_assistant.services.baseline.dirty import dirty_keys, upsert_dirty_hours
from vcenter_event_assistant.services.baseline.hours import hour_start
from vcenter_event_assistant.services.baseline.judge import shift_weeks
from vcenter_event_assistant.services.baseline.rollup import _delete_all_rollups, run_rollup
from vcenter_event_assistant.services.baseline.spans import record_event_range
from vcenter_event_assistant.settings import get_settings

VC, VC_B = UUID(int=1), UUID(int=2)
KIND = "vim.event.X"
KEY = f"{VC}::{KIND}"
H, W = timedelta(hours=1), timedelta(weeks=1)
# 2026-11-24（火）12:30 JST。今の時間帯は 12:00 JST（03:00 UTC）から。
NOW = datetime(2026, 11, 24, 3, 30, tzinfo=timezone.utc)
COLLECTOR = "builtin.vcenter.events"
TASKS = "builtin.vcenter.tasks"


class PlainCollector(EventsCollector):
    """取った範囲を伝えないプラグイン。"""

    manifest = replace(EventsCollector.manifest, id="example.plain")
    claims_event_range = False


def registered(collector: type[EventCollector], seconds: int = 120, status: str = "enabled") -> CollectorRegistration:
    return CollectorRegistration(collector.manifest.id, collector(), "builtin", CollectorConfig(True, seconds), status)


def use_registry(monkeypatch, *rows: CollectorRegistration) -> None:
    monkeypatch.setattr(registry, "_registry", registry.CollectorRegistry({row.plugin_id: row for row in rows}))


class World:
    """1 つのルールと、時計と、集計の行。"""

    def __init__(self) -> None:
        self.now = NOW
        self.rule_id = 0
        self.events = 1000
        self.waits: list[float] = []
        self.clock = 0.0  # 待ちの上限を測る時計（秒）
        self.configure()

    def configure(self, **values) -> None:
        self.settings = get_settings().model_copy(update={
            "smtp_host": "smtp.test", "alert_email_to": "ops@example.com", "scheduler_enabled": True,
            "digest_display_timezone": "Asia/Tokyo", "baseline_enabled": True, "baseline_weeks": 4, **values,
        })
        self.tz = ZoneInfo(self.settings.digest_display_timezone)

    async def sleep(self, seconds: float) -> None:
        """読み直しの待ち。本物の時間は待たない。"""
        self.waits.append(seconds)
        self.clock += seconds

    @property
    def hour(self) -> datetime:
        return hour_start(self.now, self.tz)

    async def rule(self, **values) -> None:
        """ルールを変え、版を進める（API の更新と同じ。次の評価は、間隔を待たない）。"""
        async with session_scope() as session:
            await session.execute(update(AlertRule).where(AlertRule.id == self.rule_id).values(**values, revision=uuid4()))

    async def count(
        self, hour: datetime, counts: dict[str, int], *, vc: UUID = VC, collector: str = COLLECTOR,
    ) -> None:
        """集計のジョブが、1 つの時間帯を数え直した。"""
        async with session_scope() as session:
            await session.execute(delete(HourlyEventCount).where(
                HourlyEventCount.vcenter_id == vc, HourlyEventCount.hour_start == hour,
            ))
            session.add_all([
                HourlyEventCount(vcenter_id=vc, hour_start=hour, event_type=kind, event_count=n) for kind, n in counts.items()
            ])
            await session.merge(HourlyCoverage(vcenter_id=vc, hour_start=hour))
            # 件数の元のイベント。どのコレクタが出した種別かは、ここから分かる（種別ごとに 1 行あれば足りる）
            for kind in counts:
                self.events += 1
                session.add(EventRecord(
                    vcenter_id=vc, collector_id=collector, occurred_at=hour + timedelta(minutes=1), event_type=kind, message="m",
                    vmware_key=self.events,
                ))

    async def collected(self, hours: Iterable[datetime], *, complete: bool = True, collector: str = COLLECTOR, vc: UUID = VC) -> None:
        """集計のジョブが、コレクタがその時間帯を取った記録を付けた。"""
        async with session_scope() as session:
            for hour in hours:
                await session.merge(HourlyEventCoverage(vcenter_id=vc, collector_id=collector, hour_start=hour, complete=complete))

    async def span(self, start: datetime, end: datetime, *, collector: str = COLLECTOR, vc: UUID = VC) -> None:
        async with session_scope() as session:
            await session.merge(EventCollectionSpan(
                vcenter_id=vc, collector_id=collector, span_start=start, span_end=end, claimed_end=end,
            ))

    async def ingest(
        self, collector: type[EventCollector], since: datetime, events: Iterable[tuple[str, datetime]] = (), *, vc: UUID = VC,
    ) -> None:
        """収集の 1 回を、本物の保存（範囲の記録・イベント・印）に通す。``since`` から今までを取りきった。"""
        inputs = []
        for kind, at in events:
            self.events += 1
            inputs.append(EventInput(vmware_key=self.events, event_type=kind, occurred_at=at, message="m"))
        event_range = CollectedRange(since, self.now) if collector.claims_event_range else None
        batch = CollectionBatch(events=tuple(inputs), event_range=event_range)
        await runtime._persist_batch(self.settings, vc, registered(collector), batch)
        # 集計は、イベントかメトリクスが 1 件でもある時間帯を、収集していたとみなす。静かでもメトリクスは入る
        async with session_scope() as session:
            at = self.now - timedelta(seconds=1)
            session.add(MetricSample(
                vcenter_id=vc, sampled_at=at, entity_type="HostSystem", entity_moid=f"host-{collector.manifest.id}",
                entity_name="h", metric_key="host.cpu.usage_pct", value=1.0,
            ))
            await upsert_dirty_hours(session, dirty_keys(self.settings, vc, "metric", [at]))

    async def past(self, hour: datetime, counts: dict[str, int], *, vc: UUID = VC, weeks=(1, 2, 3, 4)) -> None:
        """過去の週の、同じ曜日・同じ時間帯の集計。"""
        for k in weeks:
            shifted = shift_weeks(hour, k, self.tz)
            if shifted is not None:
                await self.count(shifted, counts, vc=vc)
                await self.collected([shifted], vc=vc)

    async def quiet_day(self, *, vc: UUID = VC, weeks=(1, 2, 3, 4), counts: dict[str, int] | None = None) -> None:
        """今の 1 つ前の時間帯と、前後の時間帯の過去の週。"""
        for step in range(-1, 6):
            await self.past(self.hour + step * H, counts or {}, vc=vc, weeks=weeks)
        await self.count(self.hour - H, counts or {}, vc=vc)

    async def evaluate(self, minutes: float = 0) -> tuple[int, int]:
        self.now += timedelta(minutes=minutes)
        summary = await AlertEvaluator(self.settings).evaluate_all()
        return summary.firings, summary.resolutions

    async def fire(self) -> None:
        """今の時間帯に 6 件（過去は 0 件）で発火させる。"""
        await self.quiet_day()
        await self.count(self.hour, {KIND: 6})
        assert await self.evaluate() == (1, 0)

    async def states(self) -> dict[str, AlertState]:
        async with session_scope() as session:
            return {row.context_key: row for row in await session.scalars(select(AlertState).order_by(AlertState.id))}

    async def state(self) -> AlertState:
        [state] = (await self.states()).values()
        return state

    async def history(self) -> list[str]:
        async with session_scope() as session:
            rows = await session.execute(select(AlertHistory.state, AlertHistory.notify_reason).order_by(AlertHistory.id))
            return [f"{state}:{reason}" if reason else state for state, reason in rows]

    async def mails(self) -> list[tuple[str, str]]:
        async with session_scope() as session:
            rows = await session.execute(select(AlertNotificationOutbox.subject, AlertNotificationOutbox.body).order_by(
                AlertNotificationOutbox.history_id))
            return [tuple(row) for row in rows]


@pytest.fixture(params=["sqlite", "postgres"])
async def world(request, tmp_path, monkeypatch):
    schema, options = None, {}
    url = f"sqlite+aiosqlite:///{tmp_path / 'baseline.db'}"
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL", "")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
        schema = f"baseline_{uuid4().hex}"
        options = {"connect_args": {"server_settings": {"search_path": schema}}}
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(url, **options)
    if schema is None:
        # アプリの接続と同じく外部キーを有効にする（履歴を消すと、配送の行も消える）。
        event.listen(engine.sync_engine, "connect", db._sqlite_enable_foreign_keys)
    monkeypatch.setattr(db, "_session_factory", async_sessionmaker(engine, expire_on_commit=False))
    world = World()
    monkeypatch.setattr(notification_outbox, "utc_now", lambda: world.now)
    monkeypatch.setattr(alert_eval_baseline_unusual, "_PROCESS_STARTED_AT", NOW - timedelta(days=1))
    monkeypatch.setattr(alert_eval_baseline_unusual, "_last_evaluations", {})
    monkeypatch.setattr(alert_eval_baseline_unusual, "_unsettled", {})
    monkeypatch.setattr(alert_eval_baseline_unusual, "_sleep", world.sleep)
    monkeypatch.setattr(alert_eval_baseline_unusual, "_clock", lambda: world.clock)
    monkeypatch.setattr(runtime, "utcnow", lambda: world.now)
    monkeypatch.setattr(registry, "_registry", None)  # 前のテストが残した一覧で、コレクタを「外したもの」にしない
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_scope() as session:
            session.add_all([
                VCenter(id=vc, name=name, host=name, username="u", password="p") for vc, name in ((VC, "vc01"), (VC_B, "vc02"))
            ])
            session.add(BaselineRollupState(id=1, timezone="Asia/Tokyo", started_at=NOW - 8 * W))
            rule = AlertRule(name="平常", rule_type="baseline_unusual", config={})
            session.add(rule)
            await session.flush()
            world.rule_id = rule.id
        yield world
    finally:
        await engine.dispose()
        if schema:
            async with admin.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            await admin.dispose()


# --- 状態の移り方（2.4 の表） ---


async def test_firing_carries_the_target_and_the_text_hides_the_key(world: World) -> None:
    await world.quiet_day(counts={KIND: 2})
    await world.count(world.hour - W, {KIND: 3})
    await world.count(world.hour, {KIND: 8, "vim.event.Few": 4})
    assert await world.evaluate() == (1, 0)
    row = await world.state()
    assert (row.context_key, row.state, row.vcenter_id, row.condition, row.resource_label) == (KEY, "firing", VC, KIND, "vc01")
    assert (row.entity_moid, row.entity_name, row.stage, row.candidate_since) == (None, None, None, None)
    assert (row.open_targets, row.notify_seq) == (["email"], 1)
    assert {row.fired_at.replace(tzinfo=timezone.utc), row.last_judged_at.replace(tzinfo=timezone.utc)} == {NOW}
    [(subject, body)] = await world.mails()
    assert "vc01" in subject
    for part in (KIND, "8 件", "平常: 2〜3 件（過去 4 週", "中央値 2 件", "2026-11-24 12:00 JST"):
        assert part in body, part
    assert not [part for part in (str(VC), "vim.event.Few", "context") if part in subject + body]


async def test_type_absent_from_the_past_weeks_is_told_apart(world: World) -> None:
    await world.fire()
    [(_, body)] = await world.mails()
    assert "過去 4 週の同じ曜日・同じ時間帯には、1 件もありませんでした" in body


async def test_stays_firing_until_both_hours_are_back_to_normal(world: World) -> None:
    await world.fire()
    assert await world.evaluate(20) == (0, 0)  # 12:50。再通知しない
    await world.count(world.hour + H, {})
    assert await world.evaluate(20) == (0, 0)  # 13:10。1 つ前の時間帯がまだ多い
    judged_at = (await world.state()).last_judged_at.replace(tzinfo=timezone.utc)
    assert judged_at == world.now
    assert await world.evaluate(55) == (0, 0)  # 14:05。今の時間帯の集計がまだ無い
    assert (await world.state()).state == "firing"
    await world.count(world.hour, {KIND: 1})
    assert await world.evaluate(10) == (0, 1)
    row = await world.state()
    assert (row.state, row.open_targets) == ("resolved", ["email"])
    assert (await world.history(), len(await world.mails())) == (["firing"], 1)  # 回復は知らせない
    # 次に多くなったら、新しい発火
    await world.count(world.hour, {KIND: 9})
    assert await world.evaluate(10) == (1, 0)
    assert await world.history() == ["firing", "firing"]


async def test_growth_at_the_end_of_an_hour_is_caught_in_the_next_hour(world: World) -> None:
    await world.quiet_day()
    world.now = world.hour + timedelta(minutes=55)
    await world.count(world.hour, {KIND: 4})
    assert await world.evaluate() == (0, 0)
    await world.count(world.hour, {KIND: 9})  # 集計は 10 分ごとなので、次の時間帯に入ってから届く
    assert await world.evaluate(10) == (1, 0)
    assert "2026-11-24 12:00 JST" in (await world.mails())[0][1]


async def test_more_than_ten_types_fire_and_do_not_flap(world: World) -> None:
    """画面の一覧は 10 件で切るが、アラートは切らない。切ると、11 件目からが多くないように見えて解消する。"""
    kinds = {f"vim.event.T{n:02}": 10 + n for n in range(15)}
    assert len(kinds) > compare.LIST_LIMIT
    await world.quiet_day()
    await world.count(world.hour, kinds)
    assert await world.evaluate() == (15, 0)
    await world.count(world.hour, {kind: 40 - n for kind, n in kinds.items()})  # 順が入れ替わる
    for _ in range(2):
        assert await world.evaluate(10) == (0, 0)
    assert {row.state for row in (await world.states()).values()} == {"firing"}
    assert len(await world.history()) == 15


async def test_each_vcenter_has_its_own_alert(world: World) -> None:
    await world.quiet_day()
    await world.quiet_day(vc=VC_B, counts={KIND: 6})
    await world.count(world.hour, {KIND: 6})
    await world.count(world.hour, {KIND: 6}, vc=VC_B)  # この vCenter ではいつもの件数
    assert await world.evaluate() == (1, 0)
    assert set(await world.states()) == {KEY}


async def test_firings_over_the_limit_are_kept_in_the_history(world: World) -> None:
    await world.quiet_day()
    await world.count(world.hour, {f"vim.event.T{n:02}": 10 for n in range(FIRING_LIMIT + 5)})
    assert await world.evaluate() == (FIRING_LIMIT, 0)
    assert sorted(await world.history()) == ["firing"] * FIRING_LIMIT + ["firing:rate_limit"] * 5
    assert "ほかに 5 件が発火しています" in (await world.mails())[-1][1]


# --- 判定できない（2.4）。発火も解消もさせない ---


async def _no_row_now(world: World) -> None:
    """今の時間帯の集計が無い（集計か収集が止まっている）。"""


async def _few_weeks(world: World) -> None:
    await world.count(world.hour, {})
    async with session_scope() as session:
        await session.execute(delete(HourlyCoverage).where(HourlyCoverage.hour_start < NOW - W - 12 * H))


async def _previous_hour_has_few_weeks(world: World) -> None:
    await world.count(world.hour, {})
    async with session_scope() as session:
        await session.execute(delete(HourlyCoverage).where(
            HourlyCoverage.hour_start.in_([world.hour - H - k * W for k in (1, 2, 3)]),
        ))


async def _record(world: World, hours: dict[datetime, bool]) -> None:
    await world.count(world.hour, {})
    async with session_scope() as session:
        session.add(EventCollectionSpan(
            vcenter_id=VC, collector_id=COLLECTOR, span_start=world.now - 12 * H, span_end=world.now - 2 * H,
            claimed_end=world.now - 2 * H,
        ))
        session.add_all([
            HourlyEventCoverage(vcenter_id=VC, collector_id=COLLECTOR, hour_start=hour, complete=complete)
            for hour, complete in hours.items()
        ])


async def _events_not_collected_now(world: World) -> None:
    """メトリクスは届いているが、イベントの収集だけが止まっている。"""
    await _record(world, {world.hour - H: True})


async def _previous_hour_not_finished(world: World) -> None:
    await _record(world, {world.hour - H: False, world.hour: False})


UNKNOWN = [_no_row_now, _few_weeks, _previous_hour_has_few_weeks, _events_not_collected_now, _previous_hour_not_finished]


@pytest.mark.parametrize("unknown", UNKNOWN, ids=lambda step: step.__name__.strip("_"))
async def test_unknown_keeps_the_firing_row_for_two_hours(
    world: World, unknown: Callable[[World], Awaitable[None]],
) -> None:
    await world.fire()
    fired = world.now
    # 発火のもとになった時間帯が窓を出た後（14:10）
    world.now += timedelta(minutes=100)
    await world.count(world.hour - H, {})
    await unknown(world)
    async with session_scope() as session:
        await session.execute(update(AlertState).values(last_judged_at=world.now))
    assert await world.evaluate() == (0, 0)
    assert await world.evaluate(20) == (0, 0)
    row = await world.state()
    assert (row.state, row.fired_at.replace(tzinfo=timezone.utc)) == ("firing", fired)
    assert await world.history() == ["firing"]


async def test_collected_hours_are_judged(world: World) -> None:
    """上の「止まっている」の 2 つの逆。取りきっていれば、非該当として解消する。"""
    await world.fire()
    world.now += timedelta(minutes=100)
    await world.count(world.hour - H, {})
    await _record(world, {world.hour - H: True, world.hour: False})
    assert await world.evaluate() == (0, 1)


async def test_quiet_builtin_collectors_reach_a_silent_resolution_through_the_real_rollup(world: World) -> None:
    """0 件の回だけが続く静かな vCenter でも、期限（2 時間）を待たずに「多くない」と決まる。

    タスクのカーソルは、最後にタスクが完了した時刻のまま進まない。それでも取った範囲の終わりは取得の時刻まで進む。
    範囲の主張・記録・集計は、取り込みと集計のジョブの本物のコードを通す。
    """
    await world.quiet_day()
    fired_hour = world.hour
    cursors = {EventsCollector: world.now - timedelta(minutes=5), TasksCollector: world.now - timedelta(days=3)}

    async def poll_and_rollup() -> None:
        async with session_scope() as session:
            marks = set()
            for collector, since in cursors.items():
                claimed = collector()._event_range(FetchedEvents(()), since, world.now, None)
                marks |= await record_event_range(
                    session, world.settings, VC, collector.manifest.id, claimed, now=world.now,
                )
            # 集計は、イベントかメトリクスが 1 件でもある時間帯を、収集していたとみなす。静かでもメトリクスは入る
            session.add(MetricSample(
                vcenter_id=VC, sampled_at=world.now - timedelta(seconds=1), entity_type="HostSystem", entity_moid="host-1",
                entity_name="h", metric_key="host.cpu.usage_pct", value=1.0,
            ))
            marks |= dirty_keys(world.settings, VC, "metric", [world.now - timedelta(seconds=1)])
            await upsert_dirty_hours(session, marks)
        await run_rollup(world.settings, now=world.now)

    async with session_scope() as session:
        session.add_all([
            EventRecord(vcenter_id=VC, occurred_at=fired_hour + timedelta(minutes=n), event_type=KIND, message="m", vmware_key=n)
            for n in range(6)
        ])
        await upsert_dirty_hours(session, [(VC, "event", fired_hour)])
    await poll_and_rollup()
    assert await world.evaluate() == (1, 0)
    closed_at = None
    while closed_at is None and world.now < fired_hour + 4 * H:
        world.now += timedelta(minutes=10)
        await poll_and_rollup()
        if await world.evaluate() == (0, 1):
            closed_at = world.now
    # 発火した時間帯が窓を出た、次の評価（14:00 はちょうど正時で、まだ 12 時台を見る）
    assert closed_at == fired_hour + 2 * H + timedelta(minutes=10)
    row = await world.state()
    assert row.last_judged_at.replace(tzinfo=timezone.utc) == closed_at - timedelta(minutes=10)


async def test_unknown_for_two_hours_closes_without_a_notification(world: World) -> None:
    await world.fire()
    # 集計が止まった。13:59 までは、1 つ前の時間帯（12 時台）が多いまま
    assert await world.evaluate(80) == (0, 0)  # 13:50。最後に判定できた時刻
    assert await world.evaluate(110) == (0, 0)  # 15:40
    assert (await world.state()).state == "firing"
    assert await world.evaluate(10) == (0, 1)
    assert ((await world.state()).state, await world.history()) == ("resolved", ["firing"])
    assert await world.evaluate(10) == (0, 0)


async def test_unknown_time_does_not_reach_back_before_the_start(world: World, monkeypatch) -> None:
    """長く止めて再起動した直後は、集計が追いつく前に閉じない。"""
    await world.fire()
    world.now += 5 * H
    monkeypatch.setattr(alert_eval_baseline_unusual, "_PROCESS_STARTED_AT", world.now)
    assert await world.evaluate(1) == (0, 0)
    assert await world.evaluate(110) == (0, 0)
    assert (await world.state()).state == "firing"
    assert await world.evaluate(10) == (0, 1)


@pytest.mark.parametrize("weeks", [(), (1,)])
async def test_warming_up_does_not_fire(world: World, weeks: tuple[int, ...]) -> None:
    await world.quiet_day(weeks=weeks)
    await world.count(world.hour, {KIND: 500})
    assert await world.evaluate() == (0, 0)
    assert await world.states() == {}


async def test_metrics_kept_longer_than_events_do_not_make_empty_weeks(world: World) -> None:
    """メトリクスだけが残る過去の週は、イベントが 0 件だった週ではない。最初の集計の直後に、いつもの件数で発火しない。"""
    world.configure(metric_retention_days=30, event_retention_days=7, log_retention_days=7)
    async with session_scope() as session:
        await session.execute(delete(BaselineRollupState))
        for day in range(29):
            at = world.hour + timedelta(minutes=5) - timedelta(days=day)
            session.add(MetricSample(
                vcenter_id=VC, sampled_at=at, entity_type="HostSystem", entity_moid="host-1", entity_name="h",
                metric_key="host.cpu.usage_pct", value=1.0,
            ))
            session.add(MetricSample(
                vcenter_id=VC, sampled_at=at - H, entity_type="HostSystem", entity_moid="host-1", entity_name="h",
                metric_key="host.cpu.usage_pct", value=1.0,
            ))
            if day < 7:
                session.add_all([
                    EventRecord(vcenter_id=VC, occurred_at=at + timedelta(seconds=n), event_type=KIND, message="m", vmware_key=day * 100 + n)
                    for n in range(20)
                ])
    assert await run_rollup(world.settings, now=world.now) > 0
    async with session_scope() as session:
        weeks = set(await session.scalars(select(HourlyCoverage.hour_start).where(HourlyCoverage.hour_start < world.now - 2 * W)))
    assert weeks  # 前提: メトリクスだけの週が、集計のある週として残っている
    assert await world.evaluate() == (0, 0)
    assert await world.states() == {}


async def test_first_seen_type_fires_once_two_empty_weeks_are_on_record(world: World) -> None:
    """0 件の週は、取りきった記録があれば比べる。無ければ、いくら多くても発火しない（上の逆の取り違えをしない）。"""
    await world.quiet_day()
    async with session_scope() as session:
        await session.execute(delete(HourlyEventCoverage))
    await world.count(world.hour, {KIND: 50})
    await world.collected([world.hour - W])
    assert await world.evaluate() == (0, 0)
    await world.collected([world.hour - 2 * W])
    assert await world.evaluate(10) == (1, 0)
    assert "過去 2 週の同じ曜日・同じ時間帯には、1 件もありませんでした" in (await world.mails())[0][1]


async def test_type_without_a_known_collector_is_not_compared_with_empty_weeks(world: World) -> None:
    """元のイベントが無く、どのコレクタの種別か分からないときは、知らせない側に倒す。"""
    await world.quiet_day()
    await world.count(world.hour, {KIND: 50})
    async with session_scope() as session:
        await session.execute(delete(EventRecord))
    assert await world.evaluate() == (0, 0)


async def test_types_of_a_new_collector_do_not_fire_against_weeks_it_did_not_collect(world: World) -> None:
    new = "example.new"
    kinds = {f"example.new.T{n:02}": 8 for n in range(12)}
    await world.quiet_day()
    hours = [world.hour - k * W - step * H for k in range(5) for step in (0, 1)]
    await world.span(NOW - 8 * W, world.now)
    await world.collected([hour for hour in hours if hour != world.hour])
    await world.collected([world.hour], complete=False)
    await world.span(world.now - timedelta(minutes=20), world.now, collector=new)
    await world.collected([world.hour], complete=False, collector=new)
    await world.count(world.hour, kinds, collector=new)
    async with session_scope() as session:  # 前からあるコレクタの、初めて見た種別。こちらは知らせる
        session.add(HourlyEventCount(vcenter_id=VC, hour_start=world.hour, event_type=KIND, event_count=6))
        session.add(EventRecord(
            vcenter_id=VC, collector_id=COLLECTOR, occurred_at=world.hour + timedelta(minutes=2), event_type=KIND, message="m", vmware_key=10**6,
        ))
    assert await world.evaluate() == (1, 0)
    assert set(await world.states()) == {KEY}


async def test_firing_type_stays_unknown_when_its_empty_weeks_lose_their_evidence(world: World) -> None:
    """過去と比べられなくなっただけの種別を、「多くない」とは読まない。"""
    await world.fire()
    await world.count(world.hour, {KIND: 60}, collector="example.new")
    assert await world.evaluate(10) == (0, 0)
    row = await world.state()
    assert (row.state, row.last_judged_at.replace(tzinfo=timezone.utc)) == ("firing", NOW)


async def _quiet_hours_with_a_stopped_collector(
    world: World, stopped_at: datetime, *, same_type: bool = False,
) -> list[tuple[int, int]]:
    """12:30 に発火し、13 時台と 14 時台の前半は静かで、14:50 に 300 件。評価の結果を順に返す。"""
    await world.fire()
    start = world.hour
    past = [start + step * H - k * W for k in range(1, 5) for step in range(-1, 4)]
    await world.span(NOW - 8 * W, world.now)
    await world.span(NOW - 8 * W, stopped_at, collector=TASKS)
    await world.collected(past)
    await world.collected([hour for hour in past if hour + H <= stopped_at], collector=TASKS)
    await world.collected([start - H, start])
    if same_type:  # 止まる前に、同じ種別を 1 件だけ出していた
        async with session_scope() as session:
            session.add(EventRecord(
                vcenter_id=VC, collector_id=TASKS, occurred_at=stopped_at, event_type=KIND, message="m", vmware_key=1,
            ))
    results = []
    for minutes, counts in ((60, {}), (60, {}), (20, {KIND: 300})):  # 13:30・14:30・14:50
        world.now += timedelta(minutes=minutes)
        await world.span(NOW - 8 * W, world.now)
        await world.collected([world.hour - H])
        await world.collected([world.hour], complete=False)
        await world.count(world.hour, counts)
        results.append(await world.evaluate())
    return results


async def test_collector_that_stopped_long_ago_does_not_hide_the_next_burst(world: World) -> None:
    results = await _quiet_hours_with_a_stopped_collector(world, NOW - timedelta(days=30))
    assert results == [(0, 0), (0, 1), (1, 0)]
    assert await world.history() == ["firing", "firing"]


async def test_collector_that_was_just_disabled_or_removed_does_not_hide_the_next_burst(world: World, monkeypatch) -> None:
    """同じ種別を出していても、無効にした・外したコレクタは、もう届かないので待たない。"""
    use_registry(monkeypatch, registered(EventsCollector))
    results = await _quiet_hours_with_a_stopped_collector(world, NOW - timedelta(minutes=10), same_type=True)
    assert results == [(0, 0), (0, 1), (1, 0)]


@pytest.mark.parametrize("hours", [6, 15])
async def test_unrelated_old_row_does_not_hide_the_next_burst(world: World, monkeypatch, hours: int) -> None:
    """長く判定できていない別の種別の行があっても、ほかの種別を出したコレクタを、その行の古い時刻から数えない。"""
    daily = CollectorRegistration("example.daily", None, "external", CollectorConfig(True, 86400), "enabled")
    use_registry(monkeypatch, registered(EventsCollector), registered(TasksCollector), daily)  # Tasks は有効だが、止まっている
    old = NOW - 20 * H
    async with session_scope() as session:
        session.add(AlertState(
            rule_id=world.rule_id, context_key=f"{VC}::vim.event.Old", state="firing", fired_at=old, last_judged_at=old,
            vcenter_id=VC, condition="vim.event.Old", resource_label="vc01", open_targets=["email"], notify_seq=1,
        ))
        session.add(EventRecord(
            vcenter_id=VC, collector_id="example.daily", occurred_at=old, event_type="vim.event.Old", message="m", vmware_key=1,
        ))
    results = await _quiet_hours_with_a_stopped_collector(world, NOW - hours * H, same_type=True)
    assert results == [(0, 0), (0, 1), (1, 0)]
    assert (await world.states())[f"{VC}::vim.event.Old"].state == "firing"


def test_interval_of_a_collector(monkeypatch) -> None:
    use_registry(monkeypatch, registered(EventsCollector, 7200), registered(TasksCollector, status="disabled"))
    interval_of = alert_eval_baseline_unusual._interval_of
    assert (interval_of(COLLECTOR), interval_of(TASKS), interval_of("removed")) == (2 * H, None, None)
    use_registry(monkeypatch, registered(EventsCollector, status="failed"))  # 起動に失敗しただけ。直れば届く
    assert interval_of(COLLECTOR) == timedelta(minutes=2)
    monkeypatch.setattr(registry, "_registry", None)
    assert interval_of("removed") == timedelta(0)


@pytest.mark.parametrize(("seconds", "closed_after"), [(120, timedelta(minutes=110)), (7200, timedelta(minutes=330))])
async def test_collector_that_does_not_report_its_range(world: World, monkeypatch, seconds: int, closed_after: timedelta) -> None:
    """取った範囲を伝えないプラグイン。間隔が短ければ 0 件を信じ、長ければ、届いていないのと分けられないので期限まで待つ。"""
    plugin = CollectorRegistration("example.plain", None, "external", CollectorConfig(True, seconds), "enabled")
    use_registry(monkeypatch, plugin)
    await world.quiet_day(counts={KIND: 1})
    await world.count(world.hour, {KIND: 9}, collector="example.plain")
    assert await world.evaluate() == (1, 0)
    start = world.now
    while (await world.state()).state == "firing" and world.now < start + 9 * H:
        world.now += timedelta(minutes=10)
        for hour in (world.hour - H, world.hour):
            if hour > NOW:
                await world.past(hour, {KIND: 1})
                await world.count(hour, {})
        await world.evaluate()
    # 12 時台が窓を出た後、残りが届いて（2 分）数え終わる（10 分）14:12 の次の評価か、最後に判定できた 14:00 から 2 時間 + 間隔
    assert world.now - start == closed_after


async def test_hours_without_any_working_collector_are_unknown(world: World) -> None:
    """イベントのコレクタが全部止まり、メトリクスだけが届いている間は、いつまでたっても「多くない」とは言えない。"""
    await world.fire()
    await world.span(NOW - 8 * W, NOW)
    await world.collected([world.hour - H, world.hour])
    world.now += 9 * H
    for step in (0, 1):
        await world.count(world.hour - step * H, {})
        await world.past(world.hour - step * H, {})
    async with session_scope() as session:
        await session.execute(update(AlertState).values(last_judged_at=world.now))
    assert await world.evaluate() == (0, 0)


@pytest.mark.parametrize("seconds", [600, 1200, 1800, 3600])
@pytest.mark.parametrize("phase", [5, 20])
@pytest.mark.parametrize("rate", [6, 9])
async def test_ongoing_burst_from_a_collector_without_ranges_is_one_firing(
    world: World, monkeypatch, seconds: int, phase: int, rate: int,
) -> None:
    """取った範囲を伝えないプラグインの種別が、ずっと多い（いつもは毎時 1 件）。1 つ前の時間帯の残りが届く前に、少ないと読まない。"""
    use_registry(monkeypatch, CollectorRegistration("example.plain", None, "external", CollectorConfig(True, seconds), "enabled"))
    world.now = start = NOW.replace(minute=0)
    for step in range(-1, 7):
        await world.past(start + step * H, {KIND: 1})
    await world.count(start - H, {KIND: 1})
    events = [start + n * H / rate + timedelta(minutes=1) for n in range(6 * rate)]
    total = 0
    for minutes in range(5, 6 * 60, 5):
        world.now = start + timedelta(minutes=minutes)
        async with session_scope() as session:
            if (minutes - phase) % (seconds // 60) == 0:
                arrived = [at for at in events if at <= world.now]
                events = events[len(arrived):]
                for at in arrived:
                    world.events += 1
                    session.add(EventRecord(
                        vcenter_id=VC, collector_id="example.plain", occurred_at=at, event_type=KIND, message="m",
                        vmware_key=world.events,
                    ))
                await upsert_dirty_hours(session, dirty_keys(world.settings, VC, "event", arrived))
            if minutes % 10 == 0:
                session.add(MetricSample(
                    vcenter_id=VC, sampled_at=world.now, entity_type="HostSystem", entity_moid="host-1", entity_name="h",
                    metric_key="host.cpu.usage_pct", value=1.0,
                ))
                await upsert_dirty_hours(session, dirty_keys(world.settings, VC, "metric", [world.now]))
        if minutes % 10 == 0:
            await run_rollup(world.settings, now=world.now)
            total += (await world.evaluate())[0]
    assert total == 1


@pytest.mark.parametrize("collector", [PlainCollector, EventsCollector], ids=["plain", "builtin"])
@pytest.mark.parametrize("rollup_at", [0, 1])
async def test_last_events_of_an_hour_that_are_not_counted_yet_do_not_split_a_burst(
    world: World, monkeypatch, collector, rollup_at: int,
) -> None:
    """毎時 6 件（いつもは 1 件）の最後の 1 件が、正時の直後の集計の後に届く。次の集計までは 5 件に見えるが、続きとみなす。

    2 分おきに取り（14:01 など）、評価は 14:05・14:15。集計が 14:00 なら、14 時台の行がまだ無いので判定しない。14:01 なら、
    14:00 のメトリクスで行ができている。保存と集計は本物のコードを通す。
    """
    use_registry(monkeypatch, registered(collector))
    start = NOW.replace(minute=0)  # 12:00
    for step in range(-1, 5):
        await world.past(start + step * H, {KIND: 1})
    await world.count(start - H, {KIND: 1})
    events = [start + n * timedelta(minutes=10) + timedelta(minutes=9, seconds=30) for n in range(18)]  # 15:00 まで
    fired: list[timedelta] = []
    closed: list[timedelta] = []
    for minute in range(1, 4 * 60 + 30):
        world.now = start + timedelta(minutes=minute)
        if minute % 10 == rollup_at:
            await run_rollup(world.settings, now=world.now)
        if minute % 10 == 0:
            async with session_scope() as session:
                session.add(MetricSample(
                    vcenter_id=VC, sampled_at=world.now, entity_type="HostSystem", entity_moid="host-1", entity_name="h",
                    metric_key="host.cpu.usage_pct", value=1.0,
                ))
                await upsert_dirty_hours(session, dirty_keys(world.settings, VC, "metric", [world.now]))
        if minute % 2:
            since = world.now - timedelta(minutes=2, seconds=1)
            await world.ingest(collector, since, [(KIND, at) for at in events if world.now - timedelta(minutes=2) < at <= world.now])
        if minute % 10 == 5:
            firings, resolutions = await world.evaluate()
            fired += [world.now - start] * firings
            closed += [world.now - start] * resolutions
    # 13:15 に発火。15 時台が静かだったと数え終わる 16:10 か 16:11 の後に閉じる
    assert (fired, closed) == ([timedelta(minutes=75)], [timedelta(minutes=255)])


@pytest.mark.parametrize(("slow", "fast", "hours"), [
    (TasksCollector, EventsCollector, 2), (EventsCollector, TasksCollector, 2),
    (TasksCollector, EventsCollector, 3), (TasksCollector, EventsCollector, 6),
], ids=["slow_tasks", "slow_events", "3h", "6h"])
async def test_ongoing_burst_from_a_slow_collector_is_one_firing(world: World, monkeypatch, slow, fast, hours: int) -> None:
    """``hours`` 時間ごとに取るコレクタの種別が、12 時間ずっと多い。まだ届いていない時間帯を 0 件と読んで、解消と発火を繰り返さない。"""
    use_registry(monkeypatch, registered(slow, hours * 3600), registered(fast))
    world.now = start = NOW.replace(minute=0, second=30)
    for step in range(-2, 22):
        await world.past(world.hour + step * H, {})
        await world.collected([world.hour + step * H - k * W for k in range(1, 5)], collector=TASKS)
    await world.ingest(fast, start - 3 * H)
    fired: list[timedelta] = []
    closed: list[timedelta] = []
    for step in range(6 * 20):
        world.now = start + step * timedelta(minutes=10)
        if step:
            await world.ingest(fast, world.now - timedelta(minutes=11))
        if step % (6 * hours) == 0:
            since = world.now - hours * H - timedelta(seconds=1)
            burst = [(KIND, since + n * timedelta(minutes=3)) for n in range(1, 20 * hours)] if step <= 72 else []
            await world.ingest(slow, since, burst)
        await run_rollup(world.settings, now=world.now)
        firings, resolutions = await world.evaluate()
        fired += [world.now - start] * firings
        closed += [world.now - start] * resolutions
    assert len(fired) == 1 and fired[0] < H, (fired, closed)
    # 12 時間後の回までが多い。その次の回で、多くないと分かってから閉じる
    assert len(closed) == 1 and closed[0] >= (12 + hours) * H, closed
    assert await world.history() == ["firing"]


async def test_first_seen_type_fires_through_the_real_ingest_and_rollup(world: World) -> None:
    """過去の週の「本当に 0 件」の記録も、本物の保存と集計で作る。1 週分では発火せず、2 週分で発火する。"""
    start = world.now
    async with session_scope() as session:
        await session.execute(update(BaselineRollupState).values(started_at=start - 3 * W))
    for weeks, expected in ((2, (0, 0)), (1, (0, 0)), (0, (1, 0))):
        # 12:30。前の時間帯の始まりより前から取り、その時間帯が終わった後にもう一度取る
        world.now = start - weeks * W
        await world.ingest(EventsCollector, world.now - 2 * H, [(KIND, world.now - timedelta(minutes=n)) for n in range(8)] if weeks == 0 else ())
        await run_rollup(world.settings, now=world.now)
        await world.rule()
        assert await world.evaluate() == expected, weeks
        world.now += H
        if weeks:
            await world.ingest(EventsCollector, world.now - 2 * H)
            await run_rollup(world.settings, now=world.now)
    async with session_scope() as session:
        assert len(list(await session.scalars(select(EventCollectionSpan)))) == 3
    assert "過去 2 週の同じ曜日・同じ時間帯には、1 件もありませんでした" in (await world.mails())[0][1]


async def test_collector_added_in_the_middle_of_an_hour_does_not_block_that_hour(world: World) -> None:
    """途中で足したコレクタは、足した時間帯を取りきることが無い。待つと、その種別はずっと判定できない。"""
    await world.fire()
    for collector, since in ((COLLECTOR, NOW - 8 * W), ("example.new", NOW + timedelta(minutes=10))):
        await world.span(since, NOW + timedelta(minutes=100), collector=collector)
    await world.count(world.hour + H, {})
    async with session_scope() as session:  # 足したコレクタも、同じ種別を 13 時台に 1 件だけ出した
        session.add(EventRecord(
            vcenter_id=VC, collector_id="example.new", occurred_at=NOW + timedelta(minutes=40), event_type=KIND, message="m",
            vmware_key=10**6,
        ))
        await session.execute(update(EventCollectionSpan).where(EventCollectionSpan.collector_id == "example.new").values(
            span_start=NOW + timedelta(minutes=35)))
    await world.collected([world.hour + H])
    await world.collected([world.hour + H], complete=False, collector="example.new")
    assert await world.evaluate(60) == (0, 0)  # 13:30。12 時台が多いまま
    world.now += timedelta(minutes=40)  # 14:10
    await world.count(world.hour, {})
    await world.collected([world.hour], complete=False)
    await world.collected([world.hour], complete=False, collector="example.new")
    assert await world.evaluate() == (0, 1)


# --- 間があいた後の、新しい異常 ---


async def _pause_rule(world: World) -> None:
    await world.rule(is_enabled=False)
    assert await world.evaluate(10) == (0, 0)


async def _stop_the_app(world: World) -> None:
    """評価が 1 度も流れない。"""


@pytest.mark.parametrize("pause", [_pause_rule, _stop_the_app], ids=lambda step: step.__name__.strip("_"))
async def test_burst_after_a_long_pause_is_a_new_firing(world: World, pause, monkeypatch) -> None:
    await world.fire()
    await pause(world)
    world.now += timedelta(days=3)
    monkeypatch.setattr(alert_eval_baseline_unusual, "_PROCESS_STARTED_AT", world.now)
    await world.quiet_day()
    await world.count(world.hour, {KIND: 500})
    await world.rule(is_enabled=True)
    assert await world.evaluate() == (1, 1)
    row = await world.state()
    assert (row.state, row.fired_at.replace(tzinfo=timezone.utc)) == ("firing", world.now)
    assert await world.history() == ["firing", "firing"]
    assert "500 件" in (await world.mails())[-1][1]
    assert await world.evaluate(10) == (0, 0)


@pytest.mark.parametrize(("minutes", "expected"), [(119, (0, 0)), (120, (1, 1))])
async def test_gap_that_makes_a_new_firing_is_two_hours(world: World, minutes: int, expected: tuple[int, int]) -> None:
    await world.fire()
    world.now += timedelta(minutes=minutes)
    await world.count(world.hour, {KIND: 6})
    await world.rule()
    assert await world.evaluate() == expected


async def test_exactly_on_the_hour_uses_the_two_hours_before(world: World) -> None:
    await world.fire()
    world.now = world.hour + 2 * H  # 14:00:00。13 時台と 12 時台で決める
    await world.count(world.hour - H, {})
    assert await world.evaluate() == (0, 0)
    assert (await world.state()).last_judged_at.replace(tzinfo=timezone.utc) == world.now
    assert (await world.state()).state == "firing"


# --- 時間帯の境目と夏時間 ---


async def test_hours_follow_a_timezone_with_a_half_hour_offset(world: World) -> None:
    world.configure(digest_display_timezone="Asia/Kolkata")
    world.now = datetime(2026, 11, 24, 6, 40, tzinfo=timezone.utc)  # 12:10 IST。時間帯は 06:30 UTC から
    assert world.hour == datetime(2026, 11, 24, 6, 30, tzinfo=timezone.utc)
    await world.quiet_day()
    await world.count(world.hour, {KIND: 6})
    assert await world.evaluate() == (1, 0)
    assert "2026-11-24 12:00 IST" in (await world.mails())[0][1]


@pytest.mark.parametrize(("at", "shown"), [
    # 夏時間の始まり。01 時台（EST）の次が 03 時台（EDT）
    (datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc), "2026-03-08 03:00 EDT"),
    # 始まりの 1 週後。1 週前の 02 時台は無いので、残りの 3 週と比べる
    (datetime(2026, 3, 15, 6, 30, tzinfo=timezone.utc), "2026-03-15 02:00 EDT"),
    # 夏時間の終わり。01 時台が 2 回あり、どちらも過去の 01 時台と比べる
    (datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc), "2026-11-01 01:00 EDT"),
    (datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc), "2026-11-01 01:00 EST"),
])
async def test_days_when_the_clock_changes(world: World, at: datetime, shown: str) -> None:
    world.configure(digest_display_timezone="America/New_York")
    world.now = at
    await world.quiet_day(counts={KIND: 10})
    await world.count(world.hour, {KIND: 10})
    assert await world.evaluate() == (0, 0)  # いつもの件数では発火しない
    await world.count(world.hour, {KIND: 30})
    assert await world.evaluate(10) == (1, 0)
    body = (await world.mails())[0][1]
    assert shown in body and "平常: 10 件（過去" in body
    # 次の 2 つの時間帯が平常なら解消する
    for _ in range(2):
        world.now += H
        await world.count(world.hour, {KIND: 10})
    assert await world.evaluate() == (0, 1)


# --- 読む間の割り込み（集計のジョブの確定） ---


async def _evaluate_while_saving(
    world: World, monkeypatch, before: int, save: Callable[[], Awaitable[None]],
) -> int:
    """判定の ``before`` 番目の問い合わせの直前に、別のセッションの保存を確定させる。問い合わせの数を返す。"""
    calls = 0

    class Interrupted:
        def __init__(self, session) -> None:
            self.session = session

        def get_bind(self, *args, **kwargs):
            return self.session.get_bind(*args, **kwargs)

        async def execute(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == before:
                await save()
            return await self.session.execute(*args, **kwargs)

    read = alert_eval_baseline_unusual.read_unusual_event_types
    with monkeypatch.context() as patch:
        patch.setattr(
            alert_eval_baseline_unusual, "read_unusual_event_types",
            lambda session, *args, **kwargs: read(Interrupted(session), *args, **kwargs),
        )
        await world.evaluate()
    return calls


async def test_rebuilt_rollups_while_reading_do_not_fire_or_resolve(world: World, monkeypatch) -> None:
    """タイムゾーンの変更で集計が全部消えると、いつもの件数が「過去は 0 件」に見える。"""
    async def rebuild() -> None:
        async with session_scope() as session:
            await _delete_all_rollups(session)
            await session.execute(update(BaselineRollupState).values(started_at=world.now))

    before, calls = 1, 99
    while before <= calls:
        async with session_scope() as session:
            await _delete_all_rollups(session)
            for table in (AlertNotificationOutbox, AlertHistory, AlertState):
                await session.execute(delete(table))
            await session.execute(update(BaselineRollupState).values(started_at=NOW - 8 * W))
        world.now = NOW
        await world.quiet_day(counts={"vim.event.Usual": 10})
        await world.count(world.hour, {"vim.event.Usual": 10, KIND: 6})
        await world.rule()
        assert await world.evaluate() == (1, 0)
        # 14:10。発火のもとになった時間帯は窓を出ている。いつもの種別は 10 件
        world.now += timedelta(minutes=100)
        for hour in (world.hour - H, world.hour):
            await world.count(hour, {"vim.event.Usual": 10, KIND: 6})
        await world.rule()
        calls = await _evaluate_while_saving(world, monkeypatch, before, rebuild)
        assert {key: row.state for key, row in (await world.states()).items()} == {KEY: "firing"}, before
        assert await world.history() == ["firing"], before
        before += 1
    assert calls >= 10


async def test_hour_counted_while_reading_does_not_resolve_a_type_that_is_still_high(world: World, monkeypatch) -> None:
    """集計の印（取った記録）を件数より後に読むと、数える前の 0 件を、数えた後の値として読んで解消する。"""
    before, calls = 1, 99
    while before <= calls:
        async with session_scope() as session:
            await _delete_all_rollups(session)
            for table in (AlertNotificationOutbox, AlertHistory, AlertState):
                await session.execute(delete(table))
        world.now = NOW
        await world.rule()
        await world.fire()
        world.now += timedelta(minutes=100)
        await world.count(world.hour - H, {})
        await world.rule()
        hour = world.hour
        calls = await _evaluate_while_saving(world, monkeypatch, before, lambda: world.count(hour, {KIND: 8}))
        assert (await world.state()).state == "firing", before
        assert await world.evaluate(10) == (0, 0), before
        assert await world.history() == ["firing"], before
        before += 1
    assert calls >= 10


async def test_evaluation_that_always_starts_with_the_rollup_still_fires(world: World, monkeypatch) -> None:
    """集計と評価の位相がそろい、毎回同時に始まる（``ALERT_EVAL_INTERVAL_SECONDS=600``）。集計が終わるのを待って、判定する。"""
    vcenters = [UUID(int=n) for n in range(10, 30)]
    async with session_scope() as session:
        session.add_all([VCenter(id=vc, name=f"vc{vc.int}", host="h", username="u", password="p") for vc in vcenters])
    for vc in vcenters:
        await world.quiet_day(vc=vc)
        await world.count(world.hour, {}, vc=vc)
    running: asyncio.Task | None = None

    async def wait(seconds: float) -> None:
        """待ちの代わり。長く待てば集計は終わっている。"""
        await world.sleep(seconds)
        waits.append(seconds)
        if sum(waits) > 3 and running is not None:
            await running

    waits: list[float] = []
    monkeypatch.setattr(alert_eval_baseline_unusual, "_sleep", wait)
    fired = 0
    for turn in range(2):
        for vc in vcenters:
            await world.ingest(EventsCollector, world.now - timedelta(minutes=11), [
                (KIND, world.now - timedelta(seconds=n)) for n in range(1, 21)
            ], vc=vc)
        waits.clear()
        running = asyncio.create_task(run_rollup(world.settings, now=world.now))
        fired += (await world.evaluate())[0]
        await running
        world.now += timedelta(minutes=10)
    assert fired == 20
    assert {row.vcenter_id for row in (await world.states()).values()} == set(vcenters)


async def test_values_that_never_settle_are_retried_by_the_next_job(world: World, monkeypatch, caplog) -> None:
    """読むたびに集計が変わる間は、発火も解消もせず、評価の時刻も進めない。待ちの合計には上限があり、ほかのルールとは共有する。"""
    async with session_scope() as session:
        session.add(AlertRule(name="平常 2", rule_type="baseline_unusual", config={"exclude_event_types": ["vim.event.Y"]}))
    await world.quiet_day()
    await world.count(world.hour, {KIND: 6, "vim.event.Old": 6})
    assert await world.evaluate() == (4, 0)
    world.now += timedelta(hours=5)  # 判定できないまま 2 時間を超えた行も、そろわない間は閉じない
    for hour in (world.hour - H, world.hour):
        await world.past(hour, {})
        await world.count(hour, {})
    read, reads = compare._read_once, 0

    async def unsettled(*args):
        nonlocal reads
        reads += 1
        result = await read(*args)
        await world.count(world.hour, {"vim.event.Y": 6 + reads})
        return result

    await world.rule(config={"exclude_event_types": ["vim.event.Old"]})
    with monkeypatch.context() as patch, caplog.at_level(logging.INFO):
        patch.setattr(compare, "_read_once", unsettled)
        assert await world.evaluate() == (0, 1)  # 除いた種別の行は、判定によらず閉じる
        assert world.waits == [0.5, 1, 2, 4, 8, 14.5]
        for _ in range(2):
            assert await world.evaluate(1) == (0, 0)
        world.configure(alert_eval_interval_seconds=10)  # 短い間隔では、次の評価を飛ばさない長さまで
        world.waits.clear()
        await world.evaluate(1)
        assert sum(world.waits) == 5
    records = [record for record in caplog.records if "rollups kept changing" in record.message]
    assert [(record.levelname, "consecutive=" + str(n) in record.message) for n, record in zip((1, 1, 2, 2, 3, 3, 4, 4), records, strict=True)] == [
        ("INFO", True)] * 4 + [("WARNING", True)] * 4
    assert await world.evaluate(1) == (1, 3)  # 次の評価のジョブで、10 分を待たずに決まる
    assert not alert_eval_baseline_unusual._unsettled


async def test_slow_reads_count_toward_the_wait_limit(world: World, monkeypatch) -> None:
    async def slow(*args, **kwargs):
        world.clock += 9  # 読み取りに 9 秒かかる
        return None

    monkeypatch.setattr(alert_eval_baseline_unusual, "read_unusual_event_types", slow)
    await world.evaluate()
    # 9 + 0.5 + 9 + 1 + 9 で 28.5 秒。残りの 1.5 秒だけ待って、最後の 1 回を読む
    assert (world.waits, world.clock) == ([0.5, 1, 1.5], 39)


async def test_waiting_does_not_hold_up_other_rules_or_a_transaction(world: World, monkeypatch) -> None:
    async with session_scope() as session:
        session.add(AlertRule(name="スコア", rule_type="event_score", config={"threshold": 60}))
        session.add(EventRecord(
            vcenter_id=VC, occurred_at=datetime.now(timezone.utc), event_type="vim.event.Bad", message="m", vmware_key=1,
            notable_score=90,
        ))
    open_sessions = 0
    seen: list[tuple[int, list[str]]] = []
    scope = alert_eval_baseline_unusual.session_scope

    @asynccontextmanager
    async def counted(**kwargs):
        nonlocal open_sessions
        async with scope(**kwargs) as session:
            open_sessions += 1
            try:
                yield session
            finally:
                open_sessions -= 1

    async def changed(*args, **kwargs):
        return None

    async def wait(seconds: float) -> None:
        await world.sleep(seconds)
        seen.append((open_sessions, await world.history()))

    monkeypatch.setattr(alert_eval_baseline_unusual, "session_scope", counted)
    monkeypatch.setattr(alert_eval_baseline_unusual, "read_unusual_event_types", changed)
    monkeypatch.setattr(alert_eval_baseline_unusual, "_sleep", wait)
    assert await world.evaluate() == (1, 0)
    assert seen and set(map(str, seen)) == {str((0, ["firing"]))}  # 後から足したスコアのルールが、待つ前に済んでいる


async def test_events_counted_while_reading_do_not_fire_against_failed_weeks(world: World, monkeypatch) -> None:
    """今の時間帯のイベントの集計が、読む途中で確定する。使える週を古い記録で、件数を新しい値で読むと、いつもの件数で発火する。

    過去 4 週のうち 2 週は収集に失敗し（メトリクスだけがある）、残りの 2 週は各 20 件。今は 25 件で、多くない（40 件から）。
    """
    before, calls = 1, 99
    wrong: list[int] = []
    while before <= calls:
        async with session_scope() as session:
            await _delete_all_rollups(session)
            for table in (AlertNotificationOutbox, AlertHistory, AlertState, EventCollectionSpan, EventRecord):
                await session.execute(delete(table))
        world.now = NOW
        await world.quiet_day()
        await world.span(NOW - 8 * W, NOW)
        await world.collected([world.hour - H])
        await world.count(world.hour, {})  # メトリクスの集計だけが済んだ
        for k in (1, 2):
            await world.count(world.hour - k * W, {KIND: 20})
        async with session_scope() as session:
            await session.execute(delete(HourlyEventCoverage).where(
                HourlyEventCoverage.hour_start.in_([world.hour - 3 * W, world.hour - 4 * W]),
            ))
        hour = world.hour

        async def settle() -> None:
            async with session_scope() as session:  # 件数と記録は、同じトランザクションで確定する
                session.add(HourlyEventCount(vcenter_id=VC, hour_start=hour, event_type=KIND, event_count=25))
                session.add(HourlyEventCoverage(vcenter_id=VC, collector_id=COLLECTOR, hour_start=hour, complete=False))
                session.add(EventRecord(vcenter_id=VC, occurred_at=hour, event_type=KIND, message="m", vmware_key=10**6))

        await world.rule()
        calls = await _evaluate_while_saving(world, monkeypatch, before, settle)
        if await world.states():
            wrong.append(before)
        assert (await world.evaluate(10))[0] == 0, before
        before += 1
    assert (wrong, calls >= 19) == ([], True)


# --- 判定の対象から外れた行 ---


async def _disable_vcenter(world: World) -> None:
    async with session_scope() as session:
        await session.execute(update(VCenter).where(VCenter.id == VC).values(is_enabled=False))


async def _delete_vcenter(world: World) -> None:
    async with session_scope() as session:
        for table in (HourlyEventCount, HourlyCoverage):
            await session.execute(delete(table).where(table.vcenter_id == VC))
        await session.execute(delete(VCenter).where(VCenter.id == VC))


async def _disable_baseline(world: World) -> None:
    world.configure(baseline_enabled=False)


async def _exclude(world: World) -> None:
    await world.rule(config={"exclude_event_types": ["vim.event.Y", KIND]})


@pytest.mark.parametrize(
    "change", [_disable_vcenter, _delete_vcenter, _disable_baseline, _exclude], ids=lambda step: step.__name__.strip("_"),
)
async def test_rows_out_of_scope_are_closed_silently(world: World, change: Callable[[World], Awaitable[None]]) -> None:
    await world.fire()
    await change(world)
    assert await world.evaluate(10) == (0, 1)  # まだ多いままでも閉じる
    assert ((await world.state()).state, await world.history()) == ("resolved", ["firing"])
    assert await world.evaluate(10) == (0, 0)


async def test_excluded_type_is_closed_at_once_even_when_it_cannot_be_judged(world: World) -> None:
    await world.fire()
    world.now += timedelta(minutes=100)  # 14:10。この 2 つの時間帯の集計が無い
    async with session_scope() as session:
        await session.execute(update(AlertState).values(last_judged_at=world.now))
    assert await world.evaluate() == (0, 0)
    await _exclude(world)
    assert await world.evaluate(1) == (0, 1)
    assert await world.history() == ["firing"]


async def test_type_still_high_fires_again_when_it_comes_back_into_scope(world: World) -> None:
    await world.fire()
    await _exclude(world)
    await world.evaluate()
    await world.rule(config={})
    assert await world.evaluate(1) == (1, 0)  # 版が変われば間隔を待たない
    assert await world.history() == ["firing", "firing"]


async def test_disabled_vcenter_and_excluded_type_never_fire(world: World) -> None:
    await world.quiet_day()
    await world.quiet_day(vc=VC_B)
    await world.count(world.hour, {KIND: 9})
    await world.count(world.hour, {KIND: 9, "vim.event.Y": 9}, vc=VC_B)
    await _disable_vcenter(world)
    await world.rule(config={"exclude_event_types": [KIND]})
    assert await world.evaluate() == (1, 0)
    assert set(await world.states()) == {f"{VC_B}::vim.event.Y"}


@pytest.mark.parametrize(("stored", "fired"), [("vim.event.X", True), ([1, KIND], False), (None, True)])
async def test_unusable_exclusions_are_ignored_with_a_warning(world: World, caplog, stored, fired: bool) -> None:
    await world.rule(config={"exclude_event_types": stored})
    await world.quiet_day()
    await world.count(world.hour, {KIND: 9})
    with caplog.at_level(logging.WARNING):
        assert await world.evaluate() == (int(fired), 0)
    assert any("exclude_event_types" in record.message for record in caplog.records)


# --- 評価の間隔と、判定の使い回し ---


async def test_interval_survives_a_new_evaluator_and_a_failed_run(world: World, monkeypatch) -> None:
    await world.quiet_day()
    await world.evaluate()
    await world.count(world.hour, {KIND: 6})
    assert await world.evaluate(9) == (0, 0)
    with monkeypatch.context() as patch:
        async def fail(*args, **kwargs):
            raise RuntimeError("DB の失敗")
        patch.setattr(alert_eval_baseline_unusual, "read_unusual_event_types", fail)
        assert await world.evaluate(1) == (0, 0)
    assert await world.evaluate(1) == (1, 0)
    world.now -= 2 * timedelta(minutes=5)  # 時計を戻しても、追いつくまで待たない
    await world.count(world.hour, {KIND: 6, "vim.event.Y": 6})
    assert await world.evaluate() == (1, 0)


async def test_rules_share_one_judgement_in_a_run(world: World, monkeypatch) -> None:
    async with session_scope() as session:
        session.add(AlertRule(name="平常 2", rule_type="baseline_unusual", config={"exclude_event_types": [KIND]}))
    await world.quiet_day()
    await world.count(world.hour, {KIND: 6, "vim.event.Y": 6})
    reads = 0
    read = alert_eval_baseline_unusual.read_unusual_event_types

    async def counted(*args, **kwargs):
        nonlocal reads
        reads += 1
        return await read(*args, **kwargs)

    monkeypatch.setattr(alert_eval_baseline_unusual, "read_unusual_event_types", counted)
    assert await world.evaluate() == (3, 0)
    assert reads == 1
    assert await world.evaluate(10) == (0, 0)
    assert reads == 2


async def test_manual_resolve_is_rejected(world: World) -> None:
    await world.fire()
    with pytest.raises(ValueError):
        await AlertEvaluator(world.settings).resolve_event_alert_manually(world.rule_id, KEY)


# --- 読み込みで種類を変えたルールに残る行 ---

OTHER_TYPES = {
    "metric": ("metric_threshold", {"metric_key": "host.cpu.usage_pct", "threshold": 90}),
    "pattern": ("event_pattern", {}),
    "pattern-shared": ("event_pattern", {"grouping": "shared"}),
    "score": ("event_score", {"threshold": 60}),
    "score-entity": ("event_score", {"threshold": 60, "key_by": "entity"}),
    "state": ("entity_state", {"conditions": ["time_skew"]}),
}


async def _import_rule(open_client, rule_type: str, config: dict) -> None:
    rule = {"name": "平常", "rule_type": rule_type, "is_enabled": True, "alert_level": "warning", "config": config}
    async with open_client("admin", username=uuid4().hex) as client:
        response = await client.post("/api/alerts/rules/import", json={"rules": [rule], "overwrite_existing": True})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("target", OTHER_TYPES)
async def test_rows_are_closed_when_the_rule_becomes_another_type(world: World, open_client, target: str) -> None:
    await world.fire()
    await _import_rule(open_client, *OTHER_TYPES[target])
    assert await world.evaluate() == (0, 1)
    assert ((await world.state()).state, await world.history(), len(await world.mails())) == ("resolved", ["firing"], 1)
    async with session_scope() as session:
        assert (await session.scalars(select(AlertEventPatternUnit))).all() == []
    assert await world.evaluate(10) == (0, 0)


async def test_rows_of_every_other_type_are_closed(world: World, open_client) -> None:
    """対象を列に持たない行と、状態のアラート・対象ごとのスコアの行。moid の無い行も、鍵と条件で見分ける。"""
    at = NOW - H
    plain = {"vim.event.X": "firing", f"{VC}:host-1": "stale", f"{VC}:host-2": "firing", f"{VC}:host-1:apd": "firing"}
    targeted = [
        (f"{VC}:host-1:time_skew", "pending", "host-1", "time_skew", at),
        (f"{VC}:ServiceInstance:vcenter_certificate", "stale", None, "vcenter_certificate", at),
        (f"{VC}:ServiceInstance:license:domain-c1", "firing", None, "license", at),
        (f"{VC}:host-1:{KIND}", "firing", "host-1", KIND, None),
        (f"{VC}::vim.event.Quiet", "firing", None, "vim.event.Quiet", None),
    ]
    async with session_scope() as session:
        session.add_all([
            AlertState(rule_id=world.rule_id, state=state, context_key=key, fired_at=at) for key, state in plain.items()
        ] + [
            AlertState(rule_id=world.rule_id, state=state, context_key=key, fired_at=at, vcenter_id=VC, entity_moid=moid,
                       condition=condition, last_judged_at=judged, open_targets=[])
            for key, state, moid, condition, judged in targeted
        ])
    await _import_rule(open_client, "baseline_unusual", {})
    # 平常と比べられない間（ならし中）でも、残さない
    assert await world.evaluate() == (0, 8)
    assert {row.state for row in (await world.states()).values()} == {"resolved"} and await world.history() == []


async def test_score_row_with_the_same_key_is_replaced_by_a_new_firing(world: World, open_client) -> None:
    """対象の分からないイベントの、対象ごとのスコアの行は、鍵が同じ文字列になる。前の種類の発火を引き継がない。"""
    await world.rule(rule_type=OTHER_TYPES["score-entity"][0], config=OTHER_TYPES["score-entity"][1])
    async with session_scope() as session:
        session.add(EventRecord(vcenter_id=VC, occurred_at=world.now, event_type=KIND, message="m", vmware_key=1, notable_score=80))
    assert await world.evaluate() == (1, 0)
    assert set(await world.states()) == {KEY}
    await world.quiet_day()
    await world.count(world.hour, {KIND: 6})
    await _import_rule(open_client, "baseline_unusual", {})
    assert await world.evaluate() == (1, 1)
    row = await world.state()
    assert (row.state, row.open_targets, row.last_judged_at is not None) == ("firing", ["email"], True)
    assert await world.evaluate(10) == (0, 0)

    # 逆向き。鍵が同じ行は、しきい値以上のイベントが窓にある間だけ残り、消えたら知らせずに閉じる
    mails = len(await world.mails())
    await _import_rule(open_client, *OTHER_TYPES["score-entity"])
    assert await world.evaluate() == (0, 0)
    assert await world.evaluate(60) == (0, 1)
    assert ((await world.state()).state, len(await world.mails())) == ("resolved", mails)


async def test_summary_log_has_counts_and_no_names(world: World, caplog) -> None:
    with caplog.at_level(logging.INFO):
        await world.fire()
    [message] = [r.getMessage() for r in caplog.records if "baseline alerts evaluated" in r.getMessage()]
    assert "firings=1" in message and KIND not in message and str(VC) not in message
