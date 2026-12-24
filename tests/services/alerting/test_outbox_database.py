"""Migration and delivery against SQLite and an explicitly dedicated PostgreSQL DB."""

import asyncio
import os
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from alembic import command
from fastapi import HTTPException
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from vcenter_event_assistant.api.routes.alerts import import_alert_rules, patch_alert_rule
from vcenter_event_assistant.api.schemas.alerts import AlertRulesImportRequest, AlertRuleUpdate
from vcenter_event_assistant.db.alembic_runner import (
    _run_with_connection,
    alembic_config,
)
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    EventRecord,
    VCenter,
)
from vcenter_event_assistant.db.session import get_engine, init_db, reset_db, session_scope
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    AlertEvaluationDeps,
    PendingAlertNotification,
    as_utc,
    entity_condition_context_key,
)
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.notification.email_channel import (
    EmailChannel,
)
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import (
    NotificationDeliveryOutcome,
)
from vcenter_event_assistant.services.alerting.notification_outbox import (
    deliver_notifications,
    utc_now,
)
from vcenter_event_assistant.settings import get_settings


@pytest.fixture(params=["sqlite", "postgres"])
async def database(request, tmp_path):
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip(
                "VEA_TEST_POSTGRES_URL must point to a dedicated test DB (schema is cleared)"
            )
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}"
    settings = get_settings().model_copy(
        update={
            "database_url": url,
            "smtp_host": "smtp.test",
            "alert_email_to": "ops@example.com",
        }
    )
    await reset_db()
    engine = create_async_engine(url)
    if request.param == "postgres":
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public"))
    try:
        yield settings, engine
    finally:
        await reset_db()
        await engine.dispose()


async def migrate(engine, settings, revision):
    cfg = alembic_config(settings=settings)
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: _run_with_connection(
                sync, cfg, lambda cfg: command.upgrade(cfg, revision)
            )
        )


@pytest.mark.asyncio
async def test_migration_maps_legacy_results_without_replaying(database):
    settings, engine = database
    await migrate(engine, settings, "x5y6z7a8b9c0")
    async with engine.begin() as connection:
        await connection.execute(
            text("""INSERT INTO alert_rules
            (id, name, rule_type, is_enabled, config, created_at, alert_level)
            VALUES (1, 'legacy', 'metric_threshold', true, '{}', CURRENT_TIMESTAMP, 'warning')""")
        )
        for index, success in enumerate((True, False, None), 1):
            await connection.execute(
                text("""INSERT INTO alert_history
                (id, rule_id, alert_level, state, context_key, notified_at, channel, success)
                VALUES (:id, 1, 'warning', 'firing', 'host', CURRENT_TIMESTAMP, 'email', :success)"""),
                {"id": index, "success": success},
            )
    await migrate(engine, settings, "head")
    async with session_scope(settings=settings) as session:
        rows = list(
            (
                await session.scalars(select(AlertHistory).order_by(AlertHistory.id))
            ).all()
        )
        assert [row.delivery_status for row in rows] == [
            "succeeded",
            "failed",
            "skipped",
        ]
        assert all(
            row.attempt_count is None and row.next_attempt_at is None for row in rows
        )
        assert not (await session.scalars(select(AlertNotificationOutbox))).all()


@pytest.mark.asyncio
async def test_delivery_and_state_transaction_on_both_databases(database, monkeypatch):
    settings, _ = database
    await init_db(settings=settings)
    now = utc_now()
    async with session_scope(settings=settings) as session:
        rule = AlertRule(
            name="DB integration", rule_type="event_score", config={"threshold": 60}
        )
        session.add(rule)
        await session.flush()
        rule_id = rule.id
        session.add(
            AlertState(
                rule_id=rule_id, state="firing", context_key="HostLost", fired_at=now
            )
        )

    evaluator = AlertEvaluator(settings)
    original = evaluator._enqueue_notification

    async def fail_commit(pending, session):
        await original(pending, session)
        await session.flush()
        raise RuntimeError("intent commit unavailable")

    with patch.object(evaluator, "_enqueue_notification", side_effect=fail_commit):
        with pytest.raises(RuntimeError):
            await evaluator.resolve_event_score_manually(rule_id, "HostLost")
    async with session_scope(settings=settings) as session:
        assert (await session.scalars(select(AlertState))).one().state == "firing"
        assert not (await session.scalars(select(AlertHistory))).all()
        assert not (await session.scalars(select(AlertNotificationOutbox))).all()
    await evaluator.resolve_event_score_manually(rule_id, "HostLost")
    await reset_db()  # New engine/session simulates restart before dispatch.
    async with session_scope(settings=settings) as session:
        state = (await session.scalars(select(AlertState))).one()
        assert state.state == "resolved"
        assert len((await session.scalars(select(AlertNotificationOutbox))).all()) == 1
    clock = [utc_now()]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    with patch.object(
        EmailChannel,
        "notify",
        new=AsyncMock(side_effect=TimeoutError("SMTP unavailable")),
    ):
        assert (await deliver_notifications(settings)).retrying == 1
    await reset_db()
    clock[0] += timedelta(seconds=60)
    with patch.object(
        EmailChannel,
        "notify",
        new=AsyncMock(return_value=NotificationDeliveryOutcome("email", True)),
    ):
        assert (await deliver_notifications(settings)).succeeded == 1
    async with session_scope(settings=settings) as session:
        assert not (await session.scalars(select(AlertNotificationOutbox))).all()
        history = (await session.scalars(select(AlertHistory))).one()
        assert history.delivery_status == "succeeded" and history.attempt_count == 2


@pytest.mark.asyncio
async def test_replayed_migration_preserves_pending_intents(database):
    settings, engine = database
    await init_db(settings=settings)
    now = utc_now()
    async with session_scope(settings=settings) as session:
        rule = AlertRule(name="preserve intents", rule_type="event_score", config={})
        session.add(rule)
        await session.flush()
        pending = PendingAlertNotification(
            rule.id,
            rule.name,
            rule.rule_type,
            "warning",
            "resolved",
            "event",
            now,
            now,
            {},
        )
        await outbox.enqueue_notification(session, settings, pending)
        await outbox.enqueue_notification(session, settings, pending)
        await session.flush()
        histories = list(
            (
                await session.scalars(select(AlertHistory).order_by(AlertHistory.id))
            ).all()
        )
        histories[1].delivery_status = "retrying"
        histories[1].success = False
        histories[1].attempt_count = 1
    cfg = alembic_config(settings=settings)
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: _run_with_connection(
                sync, cfg, lambda cfg: command.stamp(cfg, "x5y6z7a8b9c0")
            )
        )
    await migrate(engine, settings, "head")
    async with session_scope(settings=settings) as session:
        histories = list(
            (
                await session.scalars(select(AlertHistory).order_by(AlertHistory.id))
            ).all()
        )
        assert [row.delivery_status for row in histories] == ["pending", "retrying"]
        assert len((await session.scalars(select(AlertNotificationOutbox))).all()) == 2


async def test_alert_rule_revision_migration_preserves_alert_delivery(database):
    settings, _ = database
    await init_db(settings=settings)
    now = utc_now()
    async with session_scope(settings=settings) as session:
        rule = AlertRule(name="Keep history", rule_type="event_score")
        other = AlertRule(name="Another rule", rule_type="event_score")
        session.add_all([rule, other])
        await session.flush()
        rule_id = rule.id
        original_revision = rule.revision
        session.add(AlertState(rule_id=rule_id, state="firing", context_key="event", fired_at=now))
        await outbox.enqueue_notification(
            session,
            settings,
            PendingAlertNotification(rule_id, rule.name, rule.rule_type, "warning", "firing", "event", now, now, {}),
        )

    engine = get_engine(settings=settings)
    cfg = alembic_config(settings=settings)
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: _run_with_connection(
                sync, cfg, lambda config: command.downgrade(config, "c6d7e8f9a0b1")
            )
        )
        await connection.execute(text("UPDATE alert_rules SET created_at = CURRENT_TIMESTAMP"))
    await migrate(engine, settings, "head")

    async with session_scope(settings=settings) as session:
        rules = {rule.id: rule for rule in (await session.scalars(select(AlertRule))).all()}
        assert len(rules) == 2
        assert all(rule.revision.version == 4 for rule in rules.values())
        assert len({rule.revision for rule in rules.values()}) == 2
        revision = rules[rule_id].revision
        assert revision != original_revision
        assert (await session.scalars(select(AlertState))).one().rule_id == rule_id
        history = (await session.scalars(select(AlertHistory))).one()
        assert history.rule_id == rule_id
        assert (await session.scalars(select(AlertNotificationOutbox))).one().history_id == history.id

    async with session_scope(settings=settings) as session:
        updated = await patch_alert_rule(rule_id, AlertRuleUpdate(revision=revision, alert_level="error"), session)
        assert updated.alert_level == "error"
        assert updated.revision != revision


async def test_alert_rule_revision_allows_only_one_concurrent_save(database):
    settings, _ = database
    await init_db(settings=settings)
    async with session_scope(settings=settings) as session:
        rule = AlertRule(name="Concurrent rule", rule_type="event_score")
        session.add(rule)
        await session.flush()
        rule_id, revision = rule.id, rule.revision

    both_read = asyncio.Barrier(2)

    async def save(threshold: int):
        try:
            async with session_scope(settings=settings) as session:
                read_revision = await session.scalar(select(AlertRule.revision).where(AlertRule.id == rule_id))
                assert read_revision == revision
                await both_read.wait()
                return await patch_alert_rule(
                    rule_id, AlertRuleUpdate(revision=read_revision, config={"threshold": threshold}), session
                )
        except HTTPException as exc:
            assert exc.status_code == 409
            assert exc.headers == {"X-VEA-Error-Code": "alert_rule_stale"}
            return None

    results = await asyncio.wait_for(asyncio.gather(save(70), save(90)), timeout=10)
    assert results.count(None) == 1
    winner = next(result for result in results if result is not None)
    assert winner.revision != revision
    async with session_scope(settings=settings) as session:
        stored = await session.get(AlertRule, rule_id)
        assert stored.revision == winner.revision
        assert stored.config == winner.config

    async with session_scope(settings=settings) as session:
        await import_alert_rules(AlertRulesImportRequest.model_validate({
            "rules": [{"name": winner.name, "rule_type": "event_score", "alert_level": "critical"}],
        }), session)
    async with session_scope(settings=settings) as session:
        stored = await session.get(AlertRule, rule_id)
        assert stored.revision != winner.revision
        assert stored.config == {}
        assert stored.alert_level == "critical"


_SCORE_EVENT = "vim.event.HostConnectionLostEvent"


async def _event_score_rule(settings) -> tuple[int, AlertEvaluator]:
    await init_db(settings=settings)
    async with session_scope(settings=settings) as session:
        session.add(VCenter(name="vc", host="vc.test", username="u", password="p"))
        rule = AlertRule(
            name="score", rule_type="event_score", config={"threshold": 60, "cooldown_minutes": 10}
        )
        session.add(rule)
        await session.flush()
        return rule.id, AlertEvaluator(settings)


async def _ingest_score_event(
    settings, key: int, occurred_at: datetime, score: int = 70, *, vcenter_name: str = "vc"
) -> None:
    async with session_scope(settings=settings) as session:
        vcenter = (await session.scalars(select(VCenter).where(VCenter.name == vcenter_name))).one()
        session.add(
            EventRecord(
                vcenter_id=vcenter.id, occurred_at=occurred_at, event_type=_SCORE_EVENT,
                vmware_key=key, notable_score=score,
            )
        )


async def _score_state_and_history(settings) -> tuple[str, list[str]]:
    """状態と、登録済みの通知の並び。履歴と送信待ちが同じ数であることも確かめる。"""
    async with session_scope(settings=settings) as session:
        state = (await session.scalars(select(AlertState))).one()
        history = list(await session.scalars(select(AlertHistory.state).order_by(AlertHistory.id)))
        outbox_rows = (await session.scalars(select(AlertNotificationOutbox))).all()
        assert len(outbox_rows) == len(history)
        return state.state, history


async def test_event_score_stays_resolved_without_a_newer_event(database):
    """手で解消した後、窓に残る数え終えたイベントだけでは発火も通知もしない（Issue #698）。"""
    settings, _ = database
    rule_id, evaluator = await _event_score_rule(settings)
    await _ingest_score_event(settings, 1, utc_now() - timedelta(minutes=5))
    await evaluator.evaluate_all()
    assert await _score_state_and_history(settings) == ("firing", ["firing"])

    await evaluator.resolve_event_alert_manually(rule_id, _SCORE_EVENT)
    for _ in range(2):
        assert (await evaluator.evaluate_all()).firings == 0
    assert await _score_state_and_history(settings) == ("resolved", ["firing", "resolved"])


async def test_event_score_absorbed_event_does_not_refire_after_manual_resolve(database):
    """再通知の間隔の中で、知らせずに数えたイベントも、解消の後の発火の理由にしない（Issue #698）。"""
    settings, _ = database
    rule_id, evaluator = await _event_score_rule(settings)
    await _ingest_score_event(settings, 1, utc_now() - timedelta(minutes=5))
    await evaluator.evaluate_all()
    await _ingest_score_event(settings, 2, utc_now() - timedelta(minutes=3))
    await evaluator.evaluate_all()
    assert await _score_state_and_history(settings) == ("firing", ["firing"])

    await evaluator.resolve_event_alert_manually(rule_id, _SCORE_EVENT)
    assert (await evaluator.evaluate_all()).firings == 0
    assert await _score_state_and_history(settings) == ("resolved", ["firing", "resolved"])


async def test_event_score_refires_for_an_event_before_the_resolve_ingested_after_it(database):
    """解消の直前に起きて直後に取り込んだイベントは、再通知の間隔の中でも発火して通知する（Issue #698）。"""
    settings, _ = database
    rule_id, evaluator = await _event_score_rule(settings)
    await _ingest_score_event(settings, 1, utc_now() - timedelta(minutes=5))
    await evaluator.evaluate_all()
    before_resolve = utc_now() - timedelta(minutes=1)
    await evaluator.resolve_event_alert_manually(rule_id, _SCORE_EVENT)
    await _ingest_score_event(settings, 2, before_resolve)

    assert (await evaluator.evaluate_all()).firings == 1
    assert await _score_state_and_history(settings) == ("firing", ["firing", "resolved", "firing"])
    async with session_scope(settings=settings) as session:
        assert (await session.scalars(select(AlertState))).one().resolved_at is None


@pytest.mark.parametrize(
    ("vcenter_name", "behind"),
    [("late", timedelta(minutes=3)), ("vc", timedelta(0))],
    ids=["other-vcenter-older", "same-time"],
)
async def test_event_score_does_not_refire_for_a_late_event_at_or_before_the_counted_time(
    database, vcenter_name, behind
):
    """今の基準の限界: 数え終えた時刻以前のイベントは、解消の後に初めて届いても発火しない（Issue #698）。"""
    settings, _ = database
    rule_id, evaluator = await _event_score_rule(settings)
    async with session_scope(settings=settings) as session:
        session.add(VCenter(name="late", host="late.test", username="u", password="p"))
    counted = utc_now() - timedelta(minutes=5)
    await _ingest_score_event(settings, 1, counted)
    await evaluator.evaluate_all()
    await evaluator.resolve_event_alert_manually(rule_id, _SCORE_EVENT)
    await _ingest_score_event(settings, 2, counted - behind, score=90, vcenter_name=vcenter_name)

    assert (await evaluator.evaluate_all()).firings == 0
    assert await _score_state_and_history(settings) == ("resolved", ["firing", "resolved"])


async def test_event_score_counted_time_does_not_go_back(database):
    """しきい値を上げて最新のイベントが外れても、数えた時刻は戻らず、戻した後に再発火しない（Issue #698）。"""
    settings, _ = database
    rule_id, evaluator = await _event_score_rule(settings)
    await _ingest_score_event(settings, 1, utc_now() - timedelta(minutes=5), score=90)
    await _ingest_score_event(settings, 2, utc_now() - timedelta(minutes=3), score=70)
    await evaluator.evaluate_all()

    async def set_threshold(value: int) -> None:
        async with session_scope(settings=settings) as session:
            rule = await session.get(AlertRule, rule_id)
            rule.config = {**rule.config, "threshold": value}

    await set_threshold(80)
    await evaluator.evaluate_all()
    await evaluator.resolve_event_alert_manually(rule_id, _SCORE_EVENT)
    await set_threshold(60)
    assert (await evaluator.evaluate_all()).firings == 0
    assert await _score_state_and_history(settings) == ("resolved", ["firing", "resolved"])


def _after_state_read(monkeypatch, action) -> None:
    """次に ``alert_states`` を読んだ直後（書く前）に、``action`` を 1 回だけ別のセッションで確定させる。"""
    original = AsyncSession.execute
    pending = [action]

    async def execute(self, statement, *args, **kwargs):
        result = await original(self, statement, *args, **kwargs)
        if pending and str(statement).startswith("SELECT alert_states."):
            await pending.pop()()
        return result

    monkeypatch.setattr(AsyncSession, "execute", execute)


async def _firing_with_an_uncounted_event(settings, *, renotify: bool) -> tuple[int, AlertEvaluator, datetime]:
    """発火中の行と、まだ数えていない新しいイベント。``renotify`` なら再通知の間隔を過ぎている。"""
    rule_id, evaluator = await _event_score_rule(settings)
    await _ingest_score_event(settings, 1, utc_now() - timedelta(minutes=30))
    await evaluator.evaluate_all()
    if renotify:
        async with session_scope(settings=settings) as session:
            state = (await session.scalars(select(AlertState))).one()
            state.last_notified_at = utc_now() - timedelta(minutes=20)
    newer = utc_now() - timedelta(minutes=1)
    await _ingest_score_event(settings, 2, newer)
    return rule_id, evaluator, newer


@pytest.mark.parametrize("renotify", [True, False], ids=["renotify", "absorb"])
async def test_event_score_defers_when_manual_resolve_commits_after_its_read(database, monkeypatch, renotify):
    """評価が読んだ後に手動の解消が確定したら、書かずに次の評価に回し、そこで発火して通知する（Issue #698）。"""
    settings, _ = database
    rule_id, evaluator, newer = await _firing_with_an_uncounted_event(settings, renotify=renotify)
    _after_state_read(monkeypatch, lambda: evaluator.resolve_event_alert_manually(rule_id, _SCORE_EVENT))

    assert (await evaluator.evaluate_all()).firings == 0
    assert await _score_state_and_history(settings) == ("resolved", ["firing", "resolved"])
    async with session_scope(settings=settings) as session:
        assert as_utc((await session.scalars(select(AlertState))).one().fired_at) < newer

    assert (await evaluator.evaluate_all()).firings == 1
    assert await _score_state_and_history(settings) == ("firing", ["firing", "resolved", "firing"])


@pytest.mark.parametrize("renotify", [True, False], ids=["renotify", "absorb"])
async def test_event_score_evaluation_commits_before_the_manual_resolve_writes(database, monkeypatch, renotify):
    """手動の解消が読んだ後に評価が確定したら、評価の後に解消した形になり、同じイベントで再発火しない。"""
    settings, _ = database
    rule_id, evaluator, newer = await _firing_with_an_uncounted_event(settings, renotify=renotify)
    _after_state_read(monkeypatch, evaluator.evaluate_all)

    await evaluator.resolve_event_alert_manually(rule_id, _SCORE_EVENT)
    expected = ("resolved", ["firing", *(["firing"] if renotify else []), "resolved"])
    assert await _score_state_and_history(settings) == expected
    async with session_scope(settings=settings) as session:
        assert as_utc((await session.scalars(select(AlertState))).one().fired_at) == newer
    assert (await evaluator.evaluate_all()).firings == 0
    assert await _score_state_and_history(settings) == expected


@pytest.mark.parametrize("renotify", [True, False], ids=["renotify", "absorb"])
async def test_event_score_updates_the_state_row_once(database, renotify):
    """条件つきの UPDATE の後に、ORM の flush が条件なしの UPDATE を重ねない。"""
    settings, _ = database
    _, evaluator, newer = await _firing_with_an_uncounted_event(settings, renotify=renotify)
    updates: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:
        if statement.startswith("UPDATE alert_states"):
            updates.append(statement)

    async with session_scope(settings=settings) as session:
        notified_before = as_utc((await session.scalars(select(AlertState))).one().last_notified_at)
    engine = get_engine(settings=settings).sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        await evaluator.evaluate_all()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(updates) == 1 and "alert_states.state = " in updates[0]
    async with session_scope(settings=settings) as session:
        state = (await session.scalars(select(AlertState))).one()
        assert (state.state, as_utc(state.fired_at)) == ("firing", newer)
        # 再通知の間隔は last_notified_at から数える。通知したときだけ進む。
        assert (as_utc(state.last_notified_at) > notified_before) is renotify
        histories = list(await session.scalars(select(AlertHistory).order_by(AlertHistory.id)))
    assert len(histories) == (2 if renotify else 1)
    if renotify:
        assert as_utc(histories[-1].occurred_at) == newer


async def _new_rule(settings) -> int:
    await init_db(settings=settings)
    async with session_scope(settings=settings) as session:
        rule = AlertRule(name="target", rule_type="event_score", config={})
        session.add(rule)
        await session.flush()
        return rule.id


async def test_target_columns_reach_history_payload_and_subject(database):
    """対象を持つ状態の行（Issue #576 の PR B1a）の値と表記を、履歴・送信待ち・件名へ渡し、読み戻す。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    vcenter_id, now = uuid.uuid4(), utc_now()  # 登録していない vCenter でもよい（外部キーは無い）。
    # 符号化で 512 文字を超える moid と、512 文字の種別。PostgreSQL でも書ける。
    target = {"vcenter_id": vcenter_id, "entity_moid": ":" * 256, "entity_name": "esx01", "condition": "e" * 512,
              "stage": "near"}
    key = entity_condition_context_key(vcenter_id, target["entity_moid"], target["condition"])
    async with session_scope(settings=settings) as session:
        session.add(AlertState(
            rule_id=rule_id, state="firing", context_key=key, fired_at=now, resource_label="esx01（vc-a）",
            open_targets=["email"], **target,
        ))
    evaluator = AlertEvaluator(settings)
    deps = AlertEvaluationDeps(settings=settings)
    async with session_scope(settings=settings) as session:
        rule = await session.get(AlertRule, rule_id)
        state = (await session.scalars(select(AlertState))).one()
        deps.queue_notify(rule, state, {"details": "d", "resource_label": "esx01（評価の表記）"})
        await deps.persist_pending(session)
    # 表記を渡さない手動の解消は、行の表記を使う。
    await evaluator.resolve_event_alert_manually(rule_id, key)

    async with session_scope(settings=settings) as session:
        histories = list(await session.scalars(select(AlertHistory).order_by(AlertHistory.id)))
        rows = list(await session.scalars(
            select(AlertNotificationOutbox).order_by(AlertNotificationOutbox.history_id)
        ))
        assert [row.subject for row in rows] == [
            "[FIRING][warning] target - esx01（評価の表記）", "[RESOLVED][warning] target - esx01（vc-a）",
        ]
        assert [row.resource_label for row in histories] == ["esx01（評価の表記）", "esx01（vc-a）"]
        for history, row in zip(histories, rows, strict=True):
            assert {name: getattr(history, name) for name in target} == target
            assert history.notify_reason is None
            pending = outbox.pending_from_outbox(row)
            assert {name: getattr(pending, name) for name in target} == target
            _, state = outbox.notification_models(pending)
            assert {name: getattr(state, name) for name in target} == target


async def test_registered_at_does_not_move_on_retry(database, monkeypatch):
    settings, _ = database
    rule_id = await _new_rule(settings)
    clock = [utc_now()]
    registered = clock[0]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    async with session_scope(settings=settings) as session:
        await outbox.enqueue_notification(session, settings, PendingAlertNotification(
            rule_id, "target", "event_score", "warning", "firing", "event", registered - timedelta(hours=1), None, {},
        ))
    clock[0] += timedelta(minutes=3)
    with patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=TimeoutError("SMTP unavailable"))):
        assert (await deliver_notifications(settings)).retrying == 1
    async with session_scope(settings=settings) as session:
        history = (await session.scalars(select(AlertHistory))).one()
        assert history.registered_at is not None and as_utc(history.registered_at) == registered
        assert as_utc(history.notified_at) == clock[0]
        # 今の種類の通知は、対象の列を持たない。
        assert (history.vcenter_id, history.entity_moid, history.entity_name) == (None, None, None)
        assert (history.condition, history.stage, history.notify_reason) == (None, None, None)


async def test_outbox_row_without_target_keys_is_delivered(database):
    """更新の前に作った送信待ちの行（新しいキーが無い）を読んで送る。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    now = utc_now()
    async with session_scope(settings=settings) as session:
        history = AlertHistory(
            rule_id=rule_id, state="resolved", context_key="event", channel="email", delivery_status="pending",
            attempt_count=0, notified_at=now, next_attempt_at=now,
        )
        session.add(history)
        await session.flush()
        session.add(AlertNotificationOutbox(
            history_id=history.id, subject="s", body="b", from_address="f@example.com", to_address="t@example.com",
            message_id="<old@example.com>", created_at=now, expires_at=now + timedelta(hours=1), next_attempt_at=now,
            notification={
                "rule_id": rule_id, "rule_name": "target", "rule_type": "event_score", "alert_level": "warning",
                "state": "resolved", "context_key": "event", "fired_at": now.isoformat(),
                "resolved_at": now.isoformat(), "extra_context": {"details": "d"}, "snapshot_lookback_hours": 2,
            },
        ))
    send = AsyncMock(return_value=NotificationDeliveryOutcome("email", True))
    with patch.object(EmailChannel, "notify", new=send):
        assert (await deliver_notifications(settings)).succeeded == 1
    assert send.await_args.args[1].vcenter_id is None
    assert send.await_args.args[2:4] == ("s", "b")


async def test_new_state_row_defaults(database):
    """版は 0 から始まり、通知先は「分からない」（SQL の NULL）。JSON の null にしない（E3 の移行が NULL を探す）。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    async with session_scope(settings=settings) as session:
        for key, extra in (("unset", {}), ("none", {"open_targets": None}), ("empty", {"open_targets": []})):
            session.add(AlertState(rule_id=rule_id, state="firing", context_key=key, fired_at=utc_now(), **extra))
    async with session_scope(settings=settings) as session:
        missing = await session.scalars(
            select(AlertState.context_key).where(AlertState.open_targets.is_(None)).order_by(AlertState.id)
        )
        assert list(missing) == ["unset", "none"]
        assert list(await session.scalars(select(AlertState.notify_seq))) == [0, 0, 0]


async def test_target_without_any_label_falls_back_to_the_key(database):
    settings, _ = database
    rule_id = await _new_rule(settings)
    vcenter_id = uuid.uuid4()
    key = entity_condition_context_key(vcenter_id, None, "Alarm")
    async with session_scope(settings=settings) as session:
        session.add(AlertState(
            rule_id=rule_id, state="firing", context_key=key, fired_at=utc_now(), vcenter_id=vcenter_id,
            condition="Alarm",
        ))
    await AlertEvaluator(settings).resolve_event_alert_manually(rule_id, key)
    async with session_scope(settings=settings) as session:
        row = (await session.scalars(select(AlertNotificationOutbox))).one()
        assert row.subject == f"[RESOLVED][warning] target - {key}"
        assert "entity_moid" not in row.notification and row.notification["condition"] == "Alarm"
        assert (await session.scalars(select(AlertHistory))).one().resource_label is None
