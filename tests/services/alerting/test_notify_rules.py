"""通知の規則（Issue #576 の計画書 2.6。PR B2a）。部品を直接呼ぶ（評価を通すのは ``test_event_score_by_entity.py``）。

PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す（自分のスキーマを作って消す）。
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    Base,
    EventRecord,
    IncidentTimelineManualSnapshot,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox, notify_rules
from vcenter_event_assistant.services.alerting.alert_eval_common import AlertEvaluationDeps, as_utc
from vcenter_event_assistant.services.alerting.alert_eval_event_score import evaluate_event_score_rule
from vcenter_event_assistant.services.alerting.notify_rules import (
    AlertStateChanged,
    FiringCandidate,
    close_silently,
    closing_targets,
    mark_notified,
    move_targets,
    opened_targets,
    register_closing,
    register_firings,
    retry_if_changed,
    silent_close_targets,
    write_assigned,
    write_state,
)
from vcenter_event_assistant.services.ingestion import purge_old_alert_states
from vcenter_event_assistant.settings import get_settings

VC = uuid4()
START = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
BOTH = ("email", "ops")
OPS = SecretStr('[{"name": "ops", "url": "https://hooks.example.com/x"}]')


def _set_targets(rule: AlertRule, targets) -> None:
    rule.notify_targets = [name if name == "email" else f"webhook:{name}" for name in targets]


class Clock:
    now = START


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(notification_outbox, "utc_now", lambda: clock.now)
    return clock


@pytest.fixture(params=["sqlite", "postgres"])
async def rule(request, tmp_path, monkeypatch, clock):
    """重なりを確かめるので、SQLite はファイルにする（メモリの DB は 1 つの接続を共有する）。"""
    schema, options = None, {}
    url = f"sqlite+aiosqlite:///{tmp_path / 'rules.db'}"
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL", "")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
        schema = f"notify_{uuid4().hex}"
        options = {"connect_args": {"server_settings": {"search_path": schema}}}
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(url, **options)
    monkeypatch.setattr(db, "_session_factory", async_sessionmaker(engine, expire_on_commit=False))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_scope() as session:
            rule = AlertRule(name="規則", rule_type="event_score", config={})
            session.add(rule)
        yield rule
    finally:
        await engine.dispose()
        if schema:
            async with admin.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            await admin.dispose()


def _deps(**settings) -> AlertEvaluationDeps:
    return AlertEvaluationDeps(get_settings().model_copy(
        update={"smtp_host": "smtp.test", "alert_email_to": "ops@example.com", "alert_webhooks": OPS, **settings}
    ))


async def _states(session, rule) -> dict[str, AlertState]:
    return {row.context_key: row for row in await session.scalars(select(AlertState).where(AlertState.rule_id == rule.id))}


async def _fire(rule, keys, kind=None, *, at=None, cooldown=None, targets=("email",), stage=None, deps=None) -> int:
    """1 回の評価。無い行は作り、kind を省くと行の状態から決める。"""
    _set_targets(rule, targets)
    async with session_scope() as session:
        states = await _states(session, rule)
        candidates = []
        for key in keys:
            state = states.get(key) or AlertState(
                rule_id=rule.id, context_key=key, vcenter_id=VC, entity_moid=key, condition="c", resource_label=f"{key}（vc）",
            )
            values = {"fired_at": at or notification_outbox.utc_now(), **({"stage": stage} if stage else {})}
            candidates.append(FiringCandidate(
                state, kind or ("repeat" if state.state == "firing" else "new"), values, {"details": f"発火 {key}"},
            ))
        return await register_firings(_deps() if deps is None else deps, session, rule, candidates, cooldown=cooldown)


async def _close(rule, key, to="resolved") -> list[str]:
    _set_targets(rule, BOTH)  # 発火を知らせた後に通知先を変えても、知らせた先にだけ送る。
    async with session_scope() as session:
        state = (await _states(session, rule))[key]
        return await register_closing(_deps(), session, rule, state, to=to, extra_context={"details": "x"})


async def _history(rule) -> list[tuple[str, str, str | None]]:
    async with session_scope() as session:
        rows = await session.scalars(select(AlertHistory).order_by(AlertHistory.id))
        return [(row.context_key, row.state, row.notify_reason) for row in rows]


async def _state(rule, key) -> AlertState:
    async with session_scope() as session:
        return (await _states(session, rule))[key]


async def _bodies() -> list[str]:
    async with session_scope() as session:
        return list(await session.scalars(
            select(AlertNotificationOutbox.body).where(AlertNotificationOutbox.from_address.is_not(None))
            .order_by(AlertNotificationOutbox.history_id)
        ))


# --- 知らせるかどうかの表 ---


async def test_first_firing_opens_target_and_is_sent(rule, clock) -> None:
    assert await _fire(rule, ["a"]) == 1
    state = await _state(rule, "a")
    assert (state.state, state.open_targets, state.notify_seq) == ("firing", ["email"], 1)
    assert as_utc(state.last_notified_at) == START
    assert await _history(rule) == [("a", "firing", None)]
    assert "ほかに" not in (await _bodies())[0]


@pytest.mark.parametrize("smtp_host", ["smtp.test", None])
async def test_hundred_at_once_are_limited_and_counted_once(rule, clock, smtp_host) -> None:
    keys = [f"k{i:03}" for i in range(100)]
    assert await _fire(rule, keys, deps=_deps(smtp_host=smtp_host)) == 20
    history = await _history(rule)
    assert sorted(key for key, _, reason in history if reason is None) == keys[:20]
    assert sorted(key for key, _, reason in history if reason == "rate_limit") == keys[20:]
    omitted = await _state(rule, "k099")
    assert (omitted.state, omitted.open_targets, omitted.last_notified_at, omitted.notify_seq) == ("firing", [], None, 1)
    async with session_scope() as session:
        rows = list(await session.scalars(select(AlertHistory).where(AlertHistory.notify_reason.is_not(None))))
        assert {(r.delivery_status, r.channel, r.next_attempt_at, r.error_message) for r in rows} == {("skipped", "none", None, None)}
        assert {r.resource_label for r in rows} == {f"{key}（vc）" for key in keys[20:]}
        # 省いた行は、SMTP が無くてもスナップショットを作らない（送った行は、SMTP が無ければ登録のときに作る）
        snapshots = await session.scalar(select(func.count()).select_from(IncidentTimelineManualSnapshot))
        assert snapshots == (0 if smtp_host else 20)
    if smtp_host:
        bodies = await _bodies()
        assert len(bodies) == 20
        assert ["ほかに 80 件が発火しています。画面で確かめてください" in body for body in bodies] == [False] * 19 + [True]
    # 同じ窓の中の次の評価も 1 通も送らず、次に送る 1 通に、まだ伝えていない分だけを書く
    clock.now += timedelta(minutes=5)
    assert await _fire(rule, ["late"], deps=_deps(smtp_host=smtp_host)) == 0
    clock.now += timedelta(minutes=5)
    assert await _fire(rule, ["next"]) == 1
    assert "ほかに 1 件が発火しています" in (await _bodies())[-1]


async def test_omitted_count_skips_resolved_and_sent_keys(rule, clock) -> None:
    await _fire(rule, [f"k{i:02}" for i in range(20)])
    await _fire(rule, ["x", "y", "z"])
    await _close(rule, "x")
    clock.now += timedelta(minutes=10)
    assert await _fire(rule, ["y"]) == 1
    assert "ほかに 1 件" in (await _bodies())[-1]


async def test_hundred_over_minutes_stop_at_twenty_per_window(rule, clock) -> None:
    sent = []
    for minute in range(10):
        clock.now = START + timedelta(minutes=minute)
        sent.append(await _fire(rule, [f"m{minute}-{i}" for i in range(10)]))
    assert sent == [10, 10] + [0] * 8
    clock.now = START + timedelta(minutes=10)
    assert await _fire(rule, [f"later-{i}" for i in range(20)]) == 10


async def test_three_targets_repeating_every_minute_stop_at_twenty(rule, clock) -> None:
    for minute in range(10):
        clock.now = START + timedelta(minutes=minute)
        await _fire(rule, ["a", "b", "c"])
    assert await _history(rule) == [(key, "firing", None) for key, *_ in await _history(rule)]
    assert len(await _history(rule)) == 20
    # 知らせなくても、数えたイベントの時刻と版は進む
    state = await _state(rule, "c")
    assert (as_utc(state.fired_at), state.notify_seq) == (clock.now, 10)


async def test_window_ignores_retries_event_time_and_other_rules(rule, clock) -> None:
    await _fire(rule, [f"k{i:02}" for i in range(20)], at=START - timedelta(hours=1))
    async with session_scope() as session:
        other = AlertRule(name="別", rule_type="event_score", config={})
        session.add(other)
    assert await _fire(other, ["k00"]) == 1
    async with session_scope() as session:
        await session.execute(update(AlertHistory).values(notified_at=START + timedelta(minutes=9)))
    clock.now += timedelta(minutes=9)
    assert await _fire(rule, ["p"]) == 0
    clock.now += timedelta(minutes=1)
    assert await _fire(rule, ["q"]) == 1


async def test_window_ignores_rows_registered_in_the_future(rule, clock) -> None:
    """時計を戻しても、先の時刻の行が枠を占め続けない。"""
    clock.now = START + timedelta(days=1)
    await _fire(rule, [f"k{i:02}" for i in range(20)])
    clock.now = START
    assert await _fire(rule, ["a"]) == 1


async def test_never_notified_goes_first_then_oldest(rule, clock) -> None:
    for i in range(3):
        await _fire(rule, [f"old{2 - i}"])
        clock.now += timedelta(minutes=11)
    await _fire(rule, [f"fill{i:02}" for i in range(18)])
    assert await _fire(rule, ["old0", "old1", "old2", "zz"]) == 2
    sent = [key for key, _, reason in await _history(rule) if reason is None][-2:]
    assert sent == ["zz", "old2"]


async def test_cooldown_counts_from_last_notification_even_after_resolution(rule, clock) -> None:
    cooldown = timedelta(minutes=30)
    await _fire(rule, ["a"], cooldown=cooldown)
    clock.now += timedelta(minutes=10)
    assert await _fire(rule, ["a"], cooldown=cooldown) == 0  # firing のまま。行は作らない
    async with session_scope() as session:
        await close_silently(_deps(), session, rule, (await _states(session, rule))["a"], reason="quiet")
    clock.now += timedelta(minutes=10)
    assert await _fire(rule, ["a"], cooldown=cooldown) == 0
    # 通知なしの解消は email を残すので、手で解消すると、発火を受け取ったメールに回復が届く
    assert await _close(rule, "a") == ["email"]
    clock.now += timedelta(minutes=10)
    assert await _fire(rule, ["a"], cooldown=cooldown) == 1
    assert await _history(rule) == [
        ("a", "firing", None), ("a", "firing", "cooldown"), ("a", "resolved", None), ("a", "firing", None),
    ]


async def test_closing_an_unnotified_firing_is_not_sent(rule, clock) -> None:
    await _fire(rule, [f"k{i:02}" for i in range(21)])
    assert await _close(rule, "k20", "stale") == []
    assert await _close(rule, "k20") == []
    assert (await _history(rule))[-2:] == [("k20", "stale", "not_opened"), ("k20", "resolved", "not_opened")]
    # stale では開いたまま。回復で閉じ、上限には数えない
    assert await _close(rule, "k00", "stale") == ["email"]
    assert (await _state(rule, "k00")).open_targets == ["email"]
    assert await _close(rule, "k00") == ["email"]
    state = await _state(rule, "k00")
    assert (state.state, state.open_targets, as_utc(state.resolved_at)) == ("resolved", [], START)


async def test_silent_close_writes_a_row_only_for_webhooks(rule, clock) -> None:
    await _fire(rule, ["a", "b"], targets=BOTH)
    async with session_scope() as session:
        states = await _states(session, rule)
        assert await close_silently(_deps(alert_webhooks=None), session, rule, states["a"], reason="quiet") == []
        assert await close_silently(_deps(), session, rule, states["b"], reason="quiet") == ["ops"]
    assert (await _history(rule))[2:] == [("b", "resolved", "webhook_only")]
    assert [(await _state(rule, key)).open_targets for key in "ab"] == [["email"], ["email"]]


async def test_silently_closed_event_type_row_keeps_the_mail_for_later_recovery(rule, clock) -> None:
    """種別ごとの行を、対象ごとへの切り替えで閉じ、種別ごとに戻した後も、手の解消で回復が届く。"""
    rule.config = {"threshold": 60, "cooldown_minutes": 5}
    key = "HostConnectionLostEvent"
    now = datetime.now(timezone.utc)

    async def event(number: int, at: datetime) -> None:
        async with session_scope() as session:
            if number == 1:
                session.add(VCenter(id=VC, name="vc", host="vc", username="u", password="p"))
                await session.flush()
            session.add(EventRecord(
                vcenter_id=VC, occurred_at=at, event_type=key, message="m", vmware_key=number, notable_score=80,
            ))
        assert await evaluate_event_score_rule(_deps(), rule) == (1, 0)

    await event(1, now - timedelta(minutes=2))
    async with session_scope() as session:
        await close_silently(_deps(), session, rule, (await _states(session, rule))[key], reason="out_of_scope")
    assert (await _state(rule, key)).open_targets == ["email"]
    await event(2, now - timedelta(minutes=1))
    # ルールの通知先（``_close`` は Webhook も渡す）ではなく、発火を知らせた先に送る
    assert await _close(rule, key) == ["email"]
    assert (await _state(rule, key)).open_targets == []
    assert await _history(rule) == [(key, "firing", None), (key, "firing", None), (key, "resolved", None)]
    # 対象を列に持つ種類は、残っていた NULL の行を発火させても、分からないまま残す
    async with session_scope() as session:
        await session.execute(update(AlertState).values(open_targets=None))
    clock.now += timedelta(hours=1)
    assert await _fire(rule, [key]) == 1
    async with session_scope() as session:  # JSON の null ではなく SQL の NULL
        assert await session.scalar(select(func.count()).select_from(AlertState).where(AlertState.open_targets.is_(None))) == 1


async def test_closings_do_not_use_the_limit(rule, clock) -> None:
    await _fire(rule, [f"a{i:02}" for i in range(20)])
    clock.now += timedelta(minutes=9)
    for i in range(20):
        await _close(rule, f"a{i:02}")
    clock.now += timedelta(minutes=1)
    assert await _fire(rule, [f"b{i:02}" for i in range(20)]) == 20


async def test_cooldown_is_not_counted_as_omitted(rule, clock) -> None:
    cooldown = timedelta(days=1)
    await _fire(rule, ["c"])
    await _close(rule, "c")
    clock.now += timedelta(minutes=10)
    assert await _fire(rule, ["c", *(f"k{i:02}" for i in range(21))], cooldown=cooldown) == 20
    assert "ほかに 1 件" in (await _bodies())[-1]
    async with session_scope() as session:
        sent = await session.scalars(select(AlertNotificationOutbox.notification).order_by(AlertNotificationOutbox.history_id))
        assert [row["extra_context"].get("omitted_count") for row in sent] == [None] * 21 + [1]
    # 次の評価への持ち越しにも、間隔の中の発火は入らない
    await _close(rule, "c")
    clock.now += timedelta(minutes=10)
    assert await _fire(rule, ["c"], cooldown=cooldown) == 0
    assert await _fire(rule, ["z"], cooldown=cooldown) == 1
    assert "ほかに" not in (await _bodies())[-1]


async def test_omitted_counts_are_kept_per_rule(rule, clock) -> None:
    async with session_scope() as session:
        other = AlertRule(name="別", rule_type="event_score", config={})
        session.add(other)
    await _fire(rule, [f"a{i:02}" for i in range(20)])
    await _fire(rule, ["a-omitted"])
    await _fire(other, [f"b{i:02}" for i in range(20)])
    await _fire(other, ["b-omitted-1", "b-omitted-2"])
    await _close(rule, "a00")  # 回復の行は「最後に送った行」にならない
    clock.now += timedelta(minutes=10)
    await _fire(rule, ["a-next"])
    assert "ほかに 1 件" in (await _bodies())[-1]
    await _fire(other, ["b-next"])
    assert "ほかに 2 件" in (await _bodies())[-1]


async def test_resolved_at_follows_silent_close_and_refiring(rule, clock) -> None:
    await _fire(rule, ["a"])
    clock.now += timedelta(minutes=1)
    async with session_scope() as session:
        await close_silently(_deps(), session, rule, (await _states(session, rule))["a"], reason="quiet")
    assert as_utc((await _state(rule, "a")).resolved_at) == clock.now
    await _fire(rule, ["a"])
    assert (await _state(rule, "a")).resolved_at is None


async def test_cooldown_ignores_a_notification_in_the_future(rule, clock) -> None:
    """時計を戻しても、追いつくまで間隔が続かない。"""
    clock.now = START + timedelta(days=1)
    await _fire(rule, ["a"])
    clock.now = START
    assert await _fire(rule, ["a"], cooldown=timedelta(minutes=30)) == 1


# --- 筋書き。(e)〜(g) は通知先の計算だけを追う（配送まで通すのは ``test_deliver_per_target.py``） ---


def test_scenario_e_renamed_webhook() -> None:
    opened = opened_targets([], BOTH, configured=["ops"])
    assert opened == ["email", "ops"]
    assert closing_targets(opened, BOTH) == ["email", "ops"]  # ops の配送は skipped になる
    assert opened_targets([], BOTH, configured=["ops2"]) == ["email"]
    assert silent_close_targets(["email"], configured=["ops2"]) == ([], ["email"])
    assert silent_close_targets(["email", "ops"], configured=["ops2"]) == ([], ["email"])


def test_scenario_f_moving_keys() -> None:
    ops = ["ops"]
    # (f-1) A・B が C にまとまる。C の発火は 1 回だけ
    assert move_targets(["email", "ops"], [], configured=ops) == (["ops"], ["email", "ops"])
    assert move_targets(["email", "ops"], ["email", "ops"], configured=ops) == ([], ["email", "ops"])
    assert silent_close_targets(["email", "ops"], configured=ops, moved=True) == (["ops"], [])
    # (f-2) C は残り、A だけが移る。(f-3) A・B のどちらも C から引き継ぐ
    source = ["email", "ops"]
    assert [move_targets(source, [], configured=ops) for _ in range(2)] == [(["ops"], ["email", "ops"])] * 2
    assert source == ["email", "ops"]
    # 同じ評価で普通の通知を送る先は除く。設定から消えた先は引き継がない。元が分からなければ何もしない
    assert move_targets(source, [], configured=ops, notified=["ops"]) == ([], ["email", "ops"])
    assert move_targets(source, [], configured=[]) == ([], ["email"])
    assert move_targets(None, [], configured=ops) == ([], [])


def test_scenario_g_targets_changed_after_firing() -> None:
    assert closing_targets(["email"], ["ops"]) == ["email"]
    assert opened_targets([], ["ops"], configured=["ops"]) == ["ops"]
    assert closing_targets(None, ["ops"]) == ["ops"]  # 分からない行は、ルールの通知先へ送る
    assert closing_targets([], ["ops"]) == []
    # 分からない行は、足しも外しもしない
    assert opened_targets(None, ["ops"], configured=["ops"]) is None
    assert silent_close_targets(None, configured=["ops"], moved=True) == ([], None)
    assert move_targets(["email", "ops"], None, configured=["ops"]) == (["ops"], None)


async def test_scenario_j_stage_advances_over_the_limit(rule, clock) -> None:
    keys = [f"k{i:03}" for i in range(100)]
    for start in range(0, 100, 20):
        await _fire(rule, keys[start:start + 20], stage="near", targets=BOTH)
        clock.now += timedelta(minutes=10)
    assert await _fire(rule, keys, "stage", stage="expired", cooldown=timedelta(days=1), targets=BOTH) == 20
    history = (await _history(rule))[100:]
    assert [reason for *_, reason in history] == ["rate_limit"] * 80 + [None] * 20
    assert "ほかに 80 件が発火しています" in (await _bodies())[-1]
    async with session_scope() as session:
        states = await _states(session, rule)
        assert {(s.stage, tuple(s.open_targets)) for s in states.values()} == {("expired", BOTH)}
        stages = await session.scalars(select(AlertHistory.stage).where(AlertHistory.notify_reason == "rate_limit"))
        assert set(stages) == {"expired"}
    assert [await _close(rule, key) for key in keys] == [["email", "ops"]] * 100
    assert {reason for *_, reason in (await _history(rule))[200:]} == {None}


async def test_scenario_5_webhook_only_firing_is_not_a_new_firing(rule, clock) -> None:
    """上限に数えず、スナップショットを作らない。"""
    await _fire(rule, ["seed"])
    async with session_scope() as session:
        state = (await _states(session, rule))["seed"]
        deps = _deps(smtp_host=None)
        for _ in range(20):
            deps.queue_notify(rule, state, {}, targets=["ops"], notify_reason="webhook_only", reason="moved")
        await deps.persist_pending(session)
        assert await session.scalar(select(func.count()).select_from(IncidentTimelineManualSnapshot)) == 0
    assert await _fire(rule, [f"k{i:02}" for i in range(20)]) == 19


async def test_scenario_9_manual_resolution_commits_first(rule, clock) -> None:
    await _fire(rule, ["a", "b"])
    before = await _history(rule)
    with pytest.raises(AlertStateChanged):
        async with session_scope() as session:
            states = await _states(session, rule)
            await _close(rule, "a")
            later = {"fired_at": START + timedelta(minutes=1)}
            await write_state(session, states["b"], later)
            await register_firings(_deps(), session, rule, [
                FiringCandidate(states[key], "repeat", later, {}) for key in ("b", "a")
            ])
    # 同じ評価の別の鍵の行と履歴も戻り、最後に届くのは回復
    assert await _history(rule) == [*before, ("a", "resolved", None)]
    a, b = await _state(rule, "a"), await _state(rule, "b")
    assert (a.state, a.open_targets, a.notify_seq) == ("resolved", [], 2)
    assert (as_utc(b.fired_at), b.notify_seq) == (START, 1)


async def test_scenario_10_renotification_commits_first(rule, clock) -> None:
    await _fire(rule, ["a"])
    attempts = 0

    async def resolve() -> list[str]:
        nonlocal attempts
        attempts += 1
        async with session_scope() as session:
            state = (await _states(session, rule))["a"]
            if attempts == 1:
                await _fire(rule, ["a"], targets=BOTH)
            return await register_closing(_deps(), session, rule, state, to="resolved", extra_context={})

    assert await retry_if_changed(resolve) == ["email", "ops"]
    assert attempts == 2
    state = await _state(rule, "a")
    assert (state.state, state.open_targets, state.notify_seq) == ("resolved", [], 3)
    assert await _history(rule) == [("a", "firing", None)] * 2 + [("a", "resolved", None)]


async def test_retry_gives_up_after_three_losses() -> None:
    calls = 0

    async def lose() -> None:
        nonlocal calls
        calls += 1
        raise AlertStateChanged("a")

    with pytest.raises(AlertStateChanged):
        await retry_if_changed(lose)
    assert calls == 3


async def test_waiting_writer_loses_after_the_first_commits(rule, clock) -> None:
    """PostgreSQL は、先の側の確定を待ってから版を見直す（READ COMMITTED）。"""
    await _fire(rule, ["a"])
    async with session_scope() as first:
        if first.get_bind().dialect.name != "postgresql":
            pytest.skip("SQLite は書き込みの錠を 1 つしか持たない")
        winner = (await _states(first, rule))["a"]

        async def lose() -> None:
            async with session_scope() as second:
                loser = (await _states(second, rule))["a"]
                await write_state(second, loser, {"state": "stale"})

        await write_state(first, winner, {"state": "resolved"})
        task = asyncio.create_task(lose())
        await asyncio.sleep(0.5)
        assert not task.done()
    with pytest.raises(AlertStateChanged):
        await task
    assert (await _state(rule, "a")).state == "resolved"


async def test_losing_write_leaves_the_row_object_untouched(rule, clock) -> None:
    await _fire(rule, ["a"])
    async with session_scope() as session:
        state = (await _states(session, rule))["a"]
        await _close(rule, "a", "stale")
        with pytest.raises(AlertStateChanged):
            await write_state(session, state, {"state": "resolved"})
        assert (state.state, state.notify_seq) == ("firing", 1)


async def test_assigned_rows_are_written_in_id_order(rule, clock, monkeypatch) -> None:
    """渡した順によらず id の順に書く（順が揺れると、PostgreSQL で行の錠を互いに待ち合いうる）。"""
    await _fire(rule, ["a", "b", "c"])
    written: list[int] = []

    async def record(session, state, values) -> None:
        written.append(state.id)
        await write_state(session, state, values)

    monkeypatch.setattr(notify_rules, "write_state", record)
    async with session_scope() as session:
        states = await _states(session, rule)
        for state in states.values():
            state.state = "stale"
        await write_assigned(session, [states[key] for key in ("c", "a", "b")])
    assert written == sorted(state.id for state in states.values())
    assert {(await _state(rule, key)).state for key in "abc"} == {"stale"}


@pytest.mark.parametrize(("targets", "sent", "opened"), [
    (None, ["email"], ["email"]), (["webhook:ops"], ["ops"], ["ops"]), ([], [], []),
    (["email", "webhook:gone"], ["email", "gone"], ["email"]),
])
def test_marking_a_firing_opens_only_the_targets_of_the_rule(targets, sent, opened) -> None:
    """新しい行と、NULL の残った解消済みの行。設定に無い名前は、送る先には入れ（``skipped`` を残す）、開いている先には入れない。"""
    rule = AlertRule(name="r", notify_targets=targets)
    for state in (AlertState(state="firing"), AlertState(id=1, state="resolved")):
        assert mark_notified(_deps(), rule, state) == sent
        assert state.open_targets == opened
    still_firing = AlertState(id=1, state="firing")  # NULL の発火中の行は、メールに知らせている。
    mark_notified(_deps(), rule, still_firing)
    assert still_firing.open_targets == list(dict.fromkeys(["email", *opened]))


# --- 古い状態の行の削除 ---


@pytest.mark.parametrize(("retention", "lookback", "removed"), [
    (90, 1, {"resolved", "stale", "pending"}),
    (0, 1, set()),
    # 窓に残るイベントで再発火しないよう、評価の窓より新しい行は消さない
    (1, 168, {"resolved", "stale", "pending"}),
])
async def test_purge_removes_only_old_closed_rows_with_targets(rule, clock, retention, lookback, removed) -> None:
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=max(retention, lookback / 24, 1), hours=1)
    recent = old + timedelta(hours=2)

    def row(key: str, state: str, **columns) -> AlertState:
        return AlertState(rule_id=rule.id, context_key=key, state=state, **{"fired_at": old, "vcenter_id": VC, **columns})

    async with session_scope() as session:
        session.add_all([
            *(row(state, state) for state in ("firing", "resolved", "stale", "pending")),
            *(row(f"legacy-{state}", state, vcenter_id=None) for state in ("resolved", "stale")),
            *(row(f"recent-{column}", "resolved", **{column: recent}) for column in (
                "fired_at", "resolved_at", "last_notified_at", "last_judged_at", "candidate_since",
            )),
        ])
    async with session_scope() as session:
        keys = set(await _states(session, rule))
        settings = get_settings().model_copy(update={
            "alert_history_retention_days": retention, "alert_event_eval_lookback_hours": lookback,
        })
        assert await purge_old_alert_states(session, settings=settings) == len(removed)
    async with session_scope() as session:
        assert set(await _states(session, rule)) == keys - removed


def test_limit_is_fixed() -> None:
    assert (notify_rules.FIRING_LIMIT, notify_rules.FIRING_WINDOW) == (20, timedelta(minutes=10))
