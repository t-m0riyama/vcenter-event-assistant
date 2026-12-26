"""対象ごとに発火するイベントスコアのルール（``config.key_by: "entity"``。Issue #576 の計画書 2.2・2.6、PR B2b）。

評価と手動の解消を本体の入口（``AlertEvaluator``）から通す。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を
指すときだけ流す（自分のスキーマを作って消す）。
"""

from __future__ import annotations

import itertools
import logging
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event as sql_event
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    Base,
    EventRecord,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import as_utc
from vcenter_event_assistant.services.alerting.notify_rules import AlertStateChanged
from vcenter_event_assistant.services.dashboard_attention import latest_fired_history_id, read_new_fired
from vcenter_event_assistant.services.entity_alerts import read_entity_alerts
from vcenter_event_assistant.settings import get_settings

VC, VC_B = UUID(int=1), UUID(int=2)
LOST = "vim.event.HostConnectionLostEvent"
ALARM = "vim.event.AlarmStatusChangedEvent"
KEY = f"{VC}:host-1:{LOST}"
_KEYS = itertools.count(1)


class World:
    """1 つのルールと、時計と、イベントの取り込み。時計は実際の今から始める（種別ごとの評価は実際の時計を読む）。"""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.now = self.start = datetime.now(timezone.utc).replace(microsecond=0)
        self.rule_id = 0
        self.evaluator = AlertEvaluator(get_settings().model_copy(
            update={"smtp_host": "smtp.test", "alert_email_to": "ops@example.com"}
        ))

    async def config(self, **values) -> None:
        async with session_scope() as session:
            rule = await session.get(AlertRule, self.rule_id)
            rule.config = {**rule.config, **values}

    async def event(self, moid: str | None = "host-1", *, ago: float = 0, vc: UUID = VC, name: str | None = "esx01",
                    kind: str = LOST, score: int = 80, message: str = "切れた") -> datetime:
        at = self.now - timedelta(minutes=ago)
        async with session_scope() as session:
            session.add(EventRecord(
                vcenter_id=vc, occurred_at=at, event_type=kind, message=message, vmware_key=next(_KEYS),
                notable_score=score, entity_moid=moid, entity_name=name,
            ))
        return at

    async def evaluate(self, minutes: float = 0) -> tuple[int, int]:
        self.now += timedelta(minutes=minutes)
        summary = await self.evaluator.evaluate_all()
        return summary.firings, summary.resolutions

    async def resolve(self, key: str = KEY) -> None:
        await self.evaluator.resolve_event_alert_manually(self.rule_id, key)

    async def states(self) -> dict[str, AlertState]:
        async with session_scope() as session:
            return {row.context_key: row for row in await session.scalars(select(AlertState).order_by(AlertState.id))}

    async def history(self) -> list[tuple[str, str | None]]:
        async with session_scope() as session:
            rows = await session.execute(
                select(AlertHistory.state, AlertHistory.notify_reason).order_by(AlertHistory.id)
            )
            return [tuple(row) for row in rows]

    async def mails(self) -> list[tuple[str, str]]:
        async with session_scope() as session:
            rows = await session.execute(select(AlertNotificationOutbox.subject, AlertNotificationOutbox.body).order_by(
                AlertNotificationOutbox.history_id))
            return [tuple(row) for row in rows]


@pytest.fixture(params=["sqlite", "postgres"])
async def world(request, tmp_path, monkeypatch):
    """重なりを確かめるので、SQLite はファイルにする。"""
    schema, options = None, {}
    url = f"sqlite+aiosqlite:///{tmp_path / 'entity.db'}"
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL", "")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
        schema = f"entity_{uuid4().hex}"
        options = {"connect_args": {"server_settings": {"search_path": schema}}}
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(url, **options)
    monkeypatch.setattr(db, "_session_factory", async_sessionmaker(engine, expire_on_commit=False))
    world = World(engine)
    monkeypatch.setattr(notification_outbox, "utc_now", lambda: world.now)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_scope() as session:
            session.add_all([
                VCenter(id=vc, name=name, host=name, username="u", password="p") for vc, name in ((VC, "vc01"), (VC_B, "vc02"))
            ])
            rule = AlertRule(name="切断", rule_type="event_score", config={
                "threshold": 60, "cooldown_minutes": 10, "key_by": "entity",
            })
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


# --- 鍵と、行に入れる値 ---


async def test_each_vcenter_target_and_type_has_its_own_row(world) -> None:
    at = await world.event(ago=3, message="古い")
    await world.event(ago=5)
    await world.event(vc=VC_B, name="esx01")
    await world.event("host-2", name=None)
    await world.event(kind=ALARM, score=60)
    await world.event("host-9", score=59)
    # moid の NULL と空文字は、どちらも vCenter と種別の単位で 1 件にする。名前は、その単位の名前ではないので使わない
    await world.event(None, name="どれか")
    await world.event("", name=None, ago=1)
    assert await world.evaluate() == (5, 0)
    states = await world.states()
    columns = {
        key: (row.vcenter_id, row.entity_moid, row.entity_name, row.condition, row.resource_label)
        for key, row in states.items()
    }
    assert columns == {
        KEY: (VC, "host-1", "esx01", LOST, "esx01（vc01）"),
        f"{VC_B}:host-1:{LOST}": (VC_B, "host-1", "esx01", LOST, "esx01（vc02）"),
        f"{VC}:host-2:{LOST}": (VC, "host-2", None, LOST, "host-2（vc01）"),
        f"{VC}:host-1:{ALARM}": (VC, "host-1", "esx01", ALARM, "esx01（vc01）"),
        f"{VC}::{LOST}": (VC, None, None, LOST, "vc01"),
    }
    assert as_utc(states[KEY].fired_at) == at
    assert {(row.state, tuple(row.open_targets), row.notify_seq, row.stage) for row in states.values()} == {
        ("firing", ("email",), 1, None)
    }
    mails = await world.mails()
    assert "[FIRING][warning] 切断 - esx01（vc01）" in [subject for subject, _ in mails]
    [body] = [body for subject, body in mails if subject.endswith("esx01（vc01）") and LOST in body]
    assert "Notable event detected: 古い (Score: 80)" in body and f"イベント種別: {LOST}" in body
    assert not any(str(vc) in part for mail in mails for part in mail for vc in (VC, VC_B))


async def test_values_with_separators_and_long_values_do_not_collide(world) -> None:
    pairs = [
        ("vm:42", "Alarm"), ("vm", "42:Alarm"), ("vm%3A42", "Alarm"), ("vm%", "Alarm"),
        (":" * 256, "e" * 512), (":" * 255 + "x", "e" * 512), ("host-1", "e" * 512),
    ]
    for moid, kind in pairs:
        await world.event(moid, kind=kind)
    assert await world.evaluate() == (7, 0)
    states = await world.states()
    assert {(row.entity_moid, row.condition) for row in states.values()} == set(pairs)
    assert max(map(len, states)) <= 512
    assert await world.evaluate(1) == (0, 0)


async def test_renamed_target_updates_the_label_and_a_nameless_event_keeps_it(world) -> None:
    await world.event()
    await world.evaluate()
    world.now += timedelta(minutes=11)
    await world.event(name="esx01-new")
    await world.evaluate()
    assert (await world.states())[KEY].resource_label == "esx01-new（vc01）"
    world.now += timedelta(minutes=11)
    await world.event(name=None)
    await world.evaluate()
    row = (await world.states())[KEY]
    assert (row.entity_name, row.resource_label) == ("esx01-new", "esx01-new（vc01）")


# --- 発火と再通知 ---


async def test_repeats_only_for_a_newer_event_after_the_interval(world) -> None:
    await world.event()
    assert await world.evaluate() == (1, 0)
    assert await world.evaluate(20) == (0, 0)  # 間隔を過ぎても、新しいイベントが無ければ知らせない
    await world.event()
    assert await world.evaluate() == (1, 0)
    world.now += timedelta(minutes=5)
    newer = await world.event()
    assert await world.evaluate() == (0, 0)  # 間隔の中。履歴は作らず、数えた時刻だけ進める
    assert await world.history() == [("firing", None)] * 2
    assert as_utc((await world.states())[KEY].fired_at) == newer
    assert await world.evaluate(10) == (0, 0)


@pytest.mark.parametrize("cooldown", [1_500_000_000_000, 1e300], ids=["over-timedelta", "float"])
async def test_huge_interval_notifies_once_and_never_repeats(world, cooldown) -> None:
    """API は再通知の間隔の上限を決めていない。表せない大きさでも、最初の発火は知らせる。"""
    await world.config(cooldown_minutes=cooldown)
    await world.event()
    assert await world.evaluate() == (1, 0)
    world.now += timedelta(minutes=30)
    await world.event()
    assert await world.evaluate() == (0, 0)
    assert await world.history() == [("firing", None)]


async def test_absorbed_event_does_not_refire_after_manual_resolve(world) -> None:
    await world.event()
    await world.evaluate()
    world.now += timedelta(minutes=2)
    await world.event()
    await world.evaluate()
    await world.resolve()
    assert await world.evaluate(15) == (0, 0)
    assert (await world.states())[KEY].state == "resolved"
    assert await world.history() == [("firing", None), ("resolved", None)]


async def test_interval_applies_after_resolution(world) -> None:
    await world.event()
    await world.evaluate()
    await world.resolve()
    world.now += timedelta(minutes=2)
    await world.event()
    assert await world.evaluate() == (0, 0)
    row = (await world.states())[KEY]
    # 手の解消で回復を知らせたので、開いている先は無い。もう一度解消しても、回復は送らない
    assert (row.state, row.open_targets) == ("firing", [])
    await world.resolve()
    assert await world.history() == [("firing", None), ("resolved", None), ("firing", "cooldown"), ("resolved", "not_opened")]
    assert len(await world.mails()) == 2
    world.now += timedelta(minutes=9)
    await world.event()
    assert await world.evaluate() == (1, 0)


async def test_leaving_the_window_resolves_without_a_notification(world) -> None:
    await world.event()
    await world.event("host-2", ago=-30)
    await world.evaluate()
    assert await world.evaluate(61) == (0, 1)
    states = await world.states()
    row = states[KEY]
    assert (row.state, as_utc(row.resolved_at), row.open_targets) == ("resolved", world.now, ["email"])
    assert states[f"{VC}:host-2:{LOST}"].state == "firing"
    assert await world.history() == [("firing", None)] * 2
    # 窓から消えて解消した後は、遅れて届いたイベントも、窓の中なら数えた時刻より新しいので発火する
    await world.event(ago=59)
    assert await world.evaluate() == (1, 0)


async def test_recovery_is_sent_when_the_refiring_was_not(world) -> None:
    """知らせた後に自動で解消し、間隔の中で再発火した行を手で解消すると、発火を受け取ったメールに回復が届く。"""
    await world.config(cooldown_minutes=1440)
    await world.event()
    await world.evaluate()
    assert await world.evaluate(61) == (0, 1)
    await world.event()
    assert await world.evaluate() == (0, 0)
    assert (await world.states())[KEY].open_targets == ["email"]
    await world.resolve()
    assert await world.history() == [("firing", None), ("firing", "cooldown"), ("resolved", None)]
    assert [subject.split("]")[0] for subject, _ in await world.mails()] == ["[FIRING", "[RESOLVED"]


@pytest.mark.parametrize("ago", [6, 5], ids=["older", "same-time"])
async def test_late_event_of_the_same_target_does_not_refire_after_manual_resolve(world, ago) -> None:
    """今の基準の限界: 手で解消した後、同じ対象の、数えた時刻以前のイベントでは発火しない（計画書 7.1）。"""
    await world.event(ago=5)
    await world.evaluate()
    await world.resolve()
    await world.event(ago=ago)
    # 鍵が分かれているので、別の vCenter と別の対象の遅れたイベントは発火する
    await world.event(ago=6, vc=VC_B)
    await world.event("host-2", ago=6)
    assert await world.evaluate() == (2, 0)
    assert (await world.states())[KEY].state == "resolved"


async def test_raising_the_threshold_does_not_refire_counted_events(world) -> None:
    await world.event(score=70)
    await world.evaluate()
    await world.config(threshold=90)
    assert await world.evaluate(1) == (0, 1)
    await world.config(threshold=60)
    assert await world.evaluate(1) == (0, 0)


async def test_a_hundred_targets_are_limited_and_only_sent_bodies_are_read(world) -> None:
    for i in range(100):
        await world.event(f"host-{i:03}", name=f"esx{i:03}")
    reads: list[int] = []

    def record(_conn, _cursor, statement, parameters, *_args) -> None:
        if "events.message" in statement:
            reads.append(len(parameters))

    sql_event.listen(world.engine.sync_engine, "before_cursor_execute", record)
    assert await world.evaluate() == (20, 0)
    assert reads == [20]
    history = await world.history()
    assert sorted(history, key=str) == [("firing", "rate_limit")] * 80 + [("firing", None)] * 20
    assert "ほかに 80 件が発火しています" in (await world.mails())[-1][1]
    async with session_scope() as session:
        rows = list(await session.scalars(select(AlertHistory)))
        assert all(row.resource_label == f"{row.entity_name}（vc01）" and row.condition == LOST for row in rows)
        limited = next(row.context_key for row in rows if row.notify_reason)
    # 知らせていない行は、新しいイベントがあるときだけ、枠が空いた後に知らせる
    assert await world.evaluate(11) == (0, 0)
    await world.event(limited.split(":")[1], name="esx")
    assert await world.evaluate() == (1, 0)


async def test_rows_closed_in_the_same_evaluation_are_not_counted_as_omitted(world) -> None:
    for i in range(25):
        await world.event(f"host-{i:03}")
    await world.evaluate()
    world.now += timedelta(minutes=61)
    await world.event("next")
    assert await world.evaluate() == (1, 25)
    assert "ほかに" not in (await world.mails())[-1][1]


async def test_events_are_aggregated_through_the_time_index(world) -> None:
    """窓の外のイベントをたどらない。SQLite は、書き方しだいで対象かスコアの索引で保持期間の全部を読む。"""
    if world.engine.dialect.name != "sqlite":
        pytest.skip("索引の選び方の確かめは SQLite だけ")
    statements: list[tuple] = []

    def record(_conn, _cursor, statement, parameters, *_args) -> None:
        if "GROUP BY events" in statement:
            statements.append((statement, parameters))

    sql_event.listen(world.engine.sync_engine, "before_cursor_execute", record)
    await world.evaluate()
    [(statement, parameters)] = statements
    async with world.engine.connect() as conn:
        plan = [row[3] for row in await conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)]
    assert "ix_events_occurred_at" in plan[0]


async def test_readers_count_the_rows_the_evaluation_made(world) -> None:
    """新着の知らせと有効なルールの数の問い合わせ（JSON の設定と NULL の比較）を、どちらの DB でも流す。"""
    await world.event()
    await world.evaluate()
    await world.resolve()
    world.now += timedelta(minutes=1)
    await world.event()
    await world.evaluate()
    assert (await world.history())[-1] == ("firing", "cooldown")
    async with session_scope() as session:
        first = await session.scalar(select(AlertHistory.id).order_by(AlertHistory.id).limit(1))
        assert await latest_fired_history_id(session) == first
        fired = await read_new_fired(session, 0, 300, world.start - timedelta(days=1), upto_id=first, upto_at=world.now)
        assert (fired.total, [row.id for row, _ in fired.rows]) == (1, [first])
        entity = await read_entity_alerts(session, VC, "host-1")
        assert entity is not None
        assert (entity.enabled_rule_count, [state.context_key for state, _ in entity.rows]) == (1, [KEY])


# --- 設定の切り替え ---


async def test_switching_the_key_closes_old_rows_silently_and_notifies_again(world) -> None:
    await world.config(key_by="event_type")
    await world.event(ago=5)
    assert await world.evaluate() == (1, 0)
    assert set(await world.states()) == {LOST}

    await world.config(key_by="entity")
    assert await world.evaluate() == (1, 1)
    states = await world.states()
    assert {key: row.state for key, row in states.items()} == {LOST: "resolved", KEY: "firing"}
    assert states[LOST].open_targets == ["email"]  # 発火を受け取ったメールには、まだ回復を知らせていない

    await world.config(key_by="event_type")
    await world.event(ago=1)
    assert await world.evaluate() == (1, 1)
    states = await world.states()
    assert {key: row.state for key, row in states.items()} == {LOST: "firing", KEY: "resolved"}
    # 閉じるときの履歴は作らない。種別ごとの行に戻った後の手の解消では、今までどおり回復が届く
    await world.resolve(LOST)
    assert await world.history() == [("firing", None)] * 3 + [("resolved", None)]
    assert (await world.mails())[-1][1].count(f"Alert manually resolved for event type: {LOST}") == 1


async def test_unknown_stored_value_is_evaluated_by_event_type(world, caplog) -> None:
    """前の版の API は知らない項目を断らなかった。使えない値が残っていても、今までと同じ種別ごとで知らせ続ける。"""
    await world.config(key_by=["entity"])
    await world.event()
    with caplog.at_level(logging.WARNING):
        assert await world.evaluate() == (1, 0)
    assert set(await world.states()) == {LOST}
    assert any("key_by" in record.getMessage() for record in caplog.records)


# --- 手動の解消と、評価との重なり（筋書き (9)・(10)） ---


async def test_manual_resolution_names_the_target_and_the_condition(world) -> None:
    await world.event()
    await world.evaluate()
    await world.resolve()
    subject, body = (await world.mails())[-1]
    assert subject == "[RESOLVED][warning] 切断 - esx01（vc01）"
    assert f"Alert manually resolved for: esx01（vc01） / {LOST}" in body
    assert str(VC) not in body
    row = (await world.states())[KEY]
    assert (row.state, row.open_targets, row.notify_seq, as_utc(row.resolved_at)) == ("resolved", [], 2, world.now)
    with pytest.raises(LookupError):
        await world.resolve()


def _after_state_read(monkeypatch, action, *, times: int = 1) -> None:
    """``alert_states`` を読んだ直後（書く前）に、``action`` を別のセッションで確定させる。"""
    original = AsyncSession.execute
    pending = [action] * times
    running = False

    async def execute(self, statement, *args, **kwargs):
        nonlocal running
        result = await original(self, statement, *args, **kwargs)
        if pending and not running and str(statement).startswith("SELECT alert_states."):
            running = True
            await pending.pop()()
            running = False
        return result

    monkeypatch.setattr(AsyncSession, "execute", execute)


async def test_scenario_9_manual_resolution_commits_first(world, monkeypatch, caplog) -> None:
    await world.event()
    await world.evaluate()
    world.now += timedelta(minutes=11)
    newer = await world.event()
    await world.event("host-2")
    _after_state_read(monkeypatch, world.resolve)
    with caplog.at_level(logging.INFO):
        assert await world.evaluate() == (0, 0)
    # ルールの評価を丸ごと戻す。想定内なので、エラーにもトレースバックにもしない
    assert set(await world.states()) == {KEY}
    assert await world.history() == [("firing", None), ("resolved", None)]
    records = [r for r in caplog.records if r.name.endswith("alerting.alert_eval")]
    assert any("deferred" in r.getMessage() and r.levelno == logging.INFO for r in records)
    assert not [r for r in records if r.levelno >= logging.WARNING or r.exc_info]
    assert str(VC) not in " ".join(r.getMessage() for r in records)

    assert await world.evaluate() == (2, 0)
    row = (await world.states())[KEY]
    assert (row.state, as_utc(row.fired_at), row.open_targets, row.notify_seq) == ("firing", newer, ["email"], 3)


async def test_scenario_10_renotification_commits_first(world, monkeypatch) -> None:
    await world.event()
    await world.evaluate()
    world.now += timedelta(minutes=11)
    await world.event()
    _after_state_read(monkeypatch, world.evaluate)
    await world.resolve()
    assert await world.history() == [("firing", None), ("firing", None), ("resolved", None)]
    row = (await world.states())[KEY]
    assert (row.state, row.open_targets, row.notify_seq) == ("resolved", [], 3)
    assert await world.evaluate() == (0, 0)


async def test_manual_resolution_gives_up_after_three_losses(world, monkeypatch) -> None:
    await world.event()
    await world.evaluate()

    async def bump() -> None:
        async with session_scope() as session:
            await session.execute(update(AlertState).values(notify_seq=AlertState.notify_seq + 1))

    _after_state_read(monkeypatch, bump, times=3)
    with pytest.raises(AlertStateChanged):
        await world.resolve()
    assert await world.history() == [("firing", None)]
    await world.resolve()
    # やり直した分の通知は残らない
    assert await world.history() == [("firing", None), ("resolved", None)]
