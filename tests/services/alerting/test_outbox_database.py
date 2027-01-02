"""Migration and delivery against SQLite and an explicitly dedicated PostgreSQL DB."""

import asyncio
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from alembic import command
from fastapi import HTTPException
from sqlalchemy import event, inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.util import await_only

from vcenter_event_assistant.api.routes.alerts import (
    bulk_delete_alert_history,
    delete_alert_history,
    import_alert_rules,
    patch_alert_rule,
)
from vcenter_event_assistant.api.schemas.alerts import (
    AlertHistoryBulkDeleteRequest,
    AlertRulesImportRequest,
    AlertRuleUpdate,
)
from vcenter_event_assistant.db.alembic_runner import (
    _run_with_connection,
    alembic_config,
)
from vcenter_event_assistant.db.models import (
    AlertDelivery,
    AlertEvidenceCapture,
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    EventRecord,
    IncidentTimelineManualSnapshot,
    MetricSample,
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
from vcenter_event_assistant.mocks.logging_email_channel import LoggingEmailChannel
from vcenter_event_assistant.services.alerting import notification_outbox as outbox, notify_rules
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
from vcenter_event_assistant.services.ingestion import purge_old_alert_history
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
    assert len(updates) == 1 and "alert_states.notify_seq = " in updates[0]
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
        deps.queue_notify(rule, state, {"details": "d", "resource_label": "esx01（評価の表記）"}, targets=["email"])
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
        delivery = AlertDelivery(
            history_id=history.id, channel="email", destination="email", status="pending", next_attempt_at=now,
        )
        session.add(delivery)
        await session.flush()
        session.add(AlertNotificationOutbox(
            delivery_id=delivery.id, subject="s", body="b", from_address="f@example.com", to_address="t@example.com",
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
    """版は 0 から始まり、通知先は「分からない」（SQL の NULL）。JSON の null にしない（移行 a576e3a4b5c6 が NULL を探す）。"""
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


# --- 配送の表（Issue #576 の PR E1a） ---

_BEFORE_DELIVERIES, _DELIVERIES = "a576c1d2e3f4", "a576e1b2c3d4"
_OLD_OUTBOX = "alert_notification_outbox"


async def _run(engine, settings, *steps) -> None:
    """``(command.upgrade, 版)`` などを、1 つのトランザクションで順に流す（起動時の移行と同じ形）。"""
    cfg = alembic_config(settings=settings)

    def run(connection) -> None:
        for action, revision in steps:
            _run_with_connection(connection, cfg, lambda config: action(config, revision))

    async with engine.begin() as connection:
        await connection.run_sync(run)


async def _rows(engine, statement: str) -> list[dict]:
    async with engine.connect() as connection:
        return [dict(row) for row in (await connection.execute(text(statement))).mappings()]


async def _tables(engine) -> set[str]:
    async with engine.connect() as connection:
        return set(await connection.run_sync(lambda sync: inspect(sync).get_table_names()))


async def _seed_before_deliveries(settings, now: datetime):
    """前の版の DB。1・2・3 は送信待ち（未試行・再送中・モック）、4〜6 は終わった履歴。"""
    engine = get_engine(settings=settings)  # 外部キーが有効な、アプリの接続。
    await _run(engine, settings, (command.upgrade, _BEFORE_DELIVERIES))
    histories = [
        # id, channel, success, status, attempts, error
        (1, "email", None, "pending", 0, None),
        (2, "email", False, "retrying", 3, "smtp down"),
        (3, "mock", None, "pending", 0, None),
        (4, "email", True, "succeeded", 1, None),
        (5, "email", False, "failed", 9, "retry deadline exceeded: x"),
        (6, "none", None, "skipped", 0, "smtp not configured: SMTP_HOST is not set"),
    ]
    async with engine.begin() as connection:
        await connection.execute(text(
            "INSERT INTO alert_rules (id, name, rule_type, is_enabled, config, created_at, alert_level, revision) "
            "VALUES (1, 'r', 'event_score', true, '{}', :now, 'warning', '0123456789abcdef0123456789abcdef')"
        ).bindparams(now=now))
        await connection.execute(text(
            "INSERT INTO alert_states (id, rule_id, state, context_key, fired_at) VALUES (1, 1, 'firing', 'event', :now)"
        ).bindparams(now=now))
        for history_id, channel, success, status, attempts, error in histories:
            waiting = status in ("pending", "retrying")
            await connection.execute(text(
                "INSERT INTO alert_history (id, rule_id, alert_level, state, context_key, notified_at, occurred_at, "
                "channel, success, error_message, delivery_status, attempt_count, last_attempt_at, next_attempt_at) "
                "VALUES (:id, 1, 'warning', 'resolved', 'event', :now, :now, :channel, :success, :error, :status, "
                ":attempts, :last, :next)"
            ), {
                "id": history_id, "now": now, "channel": channel, "success": success, "error": error,
                "status": status, "attempts": attempts, "last": now if attempts else None,
                "next": now if waiting else None,
            })
            if not waiting:
                continue
            payload = {
                "rule_id": 1, "rule_name": "r", "rule_type": "event_score", "alert_level": "warning",
                "state": "resolved", "context_key": "event", "fired_at": now.isoformat(),
                "resolved_at": now.isoformat(), "extra_context": {"details": "本文"}, "snapshot_lookback_hours": 2,
            }
            await connection.execute(text(
                f"INSERT INTO {_OLD_OUTBOX} (history_id, subject, body, from_address, to_address, message_id, "
                "notification, created_at, expires_at, next_attempt_at) "
                "VALUES (:id, :subject, 'b', 'f@example.com', 't@example.com', :message, :payload, :now, :expires, :now)"
            ), {
                "id": history_id, "subject": f"s{history_id}", "message": f"<m{history_id}@x>",
                "payload": json.dumps(payload), "now": now, "expires": now + timedelta(hours=24),
            })
    return engine


async def test_delivery_migration_moves_waiting_rows_and_resumes_sending(database):
    settings, _ = database
    now = utc_now()
    engine = await _seed_before_deliveries(settings, now)
    old_outbox = await _rows(engine, f"SELECT * FROM {_OLD_OUTBOX} ORDER BY history_id")
    histories = await _rows(engine, "SELECT * FROM alert_history ORDER BY id")

    # 2 回目は、stamp のやり直しで同じ移行をもう一度流したとき。
    for steps in (
        [(command.upgrade, _DELIVERIES)],
        [(command.stamp, _BEFORE_DELIVERIES), (command.upgrade, _DELIVERIES)],
    ):
        await _run(engine, settings, *steps)
        assert _OLD_OUTBOX not in await _tables(engine)
        assert await _rows(engine, "SELECT * FROM alert_history ORDER BY id") == histories
        deliveries = await _rows(engine, "SELECT * FROM alert_deliveries ORDER BY id")
        # 終わった履歴（4〜6）には作らない。
        assert [
            (d["history_id"], d["channel"], d["destination"], bool(d["is_mock"]), d["status"], d["attempt_count"],
             d["error_message"], d["alert_uid"], d["sequence"]) for d in deliveries
        ] == [
            (1, "email", "email", False, "pending", 0, None, None, None),
            (2, "email", "email", False, "retrying", 3, "smtp down", None, None),
            (3, "email", "email", True, "pending", 0, None, None, None),
        ]
        by_history = {row["id"]: row for row in histories}
        for delivery in deliveries:
            for name in ("last_attempt_at", "next_attempt_at"):
                assert delivery[name] == by_history[delivery["history_id"]][name]
        moved = await _rows(engine, "SELECT * FROM alert_delivery_outbox ORDER BY delivery_id")
        assert [row.pop("delivery_id") for row in moved] == [d["id"] for d in deliveries]
        assert moved == [{k: v for k, v in row.items() if k != "history_id"} for row in old_outbox]
    assert [row["alert_uid"] for row in await _rows(engine, "SELECT alert_uid FROM alert_states")] == [None]

    # 続きから送る。モックで溜まった 3 は、モードを切った後も実際には送らない。
    await init_db(settings=settings)
    assert settings.mock_mode is False
    send = AsyncMock(return_value=NotificationDeliveryOutcome("email", True))
    with patch.object(EmailChannel, "notify", new=send), patch("smtplib.SMTP") as smtp:
        assert (await deliver_notifications(settings)).succeeded == 3
        smtp.assert_not_called()
    assert [call.args[2] for call in send.await_args_list] == ["s1", "s2"]
    assert [call.kwargs["message_id"] for call in send.await_args_list] == ["<m1@x>", "<m2@x>"]
    after = await _rows(engine, "SELECT channel, delivery_status, attempt_count FROM alert_history ORDER BY id")
    assert [tuple(row.values()) for row in after[:3]] == [
        ("email", "succeeded", 1), ("email", "succeeded", 4), ("mock", "succeeded", 1),
    ]


async def test_delivery_migration_downgrade_returns_mail_and_closes_the_rest(database):
    settings, _ = database
    now = utc_now()
    engine = await _seed_before_deliveries(settings, now)
    old_outbox = await _rows(engine, f"SELECT * FROM {_OLD_OUTBOX} ORDER BY history_id")
    histories = await _rows(engine, "SELECT * FROM alert_history ORDER BY id")
    await _run(engine, settings, (command.upgrade, _DELIVERIES), (command.downgrade, _BEFORE_DELIVERIES))
    # メールだけなら、上げる前と同じに戻る。
    assert await _rows(engine, f"SELECT * FROM {_OLD_OUTBOX} ORDER BY history_id") == old_outbox
    assert await _rows(engine, "SELECT * FROM alert_history ORDER BY id") == histories
    assert not {"alert_deliveries", "alert_delivery_outbox"} & await _tables(engine)

    # 後の PR が作る形: 2・3 はメールと Webhook の両方が残り、7 は Webhook だけ、4 はメールが済んで Webhook が残る。
    await _run(engine, settings, (command.upgrade, _DELIVERIES))
    async with engine.begin() as connection:
        await connection.execute(text(
            "INSERT INTO alert_history (id, rule_id, alert_level, state, context_key, notified_at, occurred_at, channel, "
            "delivery_status, attempt_count, next_attempt_at) "
            "VALUES (7, 1, 'warning', 'firing', 'event', :now, :now, 'webhook', 'pending', 0, :now)"
        ).bindparams(now=now))
        await connection.execute(text(
            "UPDATE alert_history SET channel = 'multiple', delivery_status = 'retrying', attempt_count = 7, "
            "success = (id = 2) WHERE id IN (2, 3, 4)"
        ))
        for history_id in (2, 3, 4, 7):
            await connection.execute(text(
                "INSERT INTO alert_deliveries (history_id, channel, is_mock, destination, status, attempt_count, "
                "next_attempt_at) VALUES (:id, 'webhook', false, 'ops', 'retrying', 7, :now)"
            ).bindparams(id=history_id, now=now))
            await connection.execute(text(
                "INSERT INTO alert_delivery_outbox (delivery_id, subject, body, notification, created_at, expires_at, "
                "next_attempt_at) SELECT id, 's', 'b', '{}', :now, :now, :now FROM alert_deliveries "
                "WHERE history_id = :id AND channel = 'webhook'"
            ).bindparams(id=history_id, now=now))
    await _run(engine, settings, (command.downgrade, _BEFORE_DELIVERIES))
    assert await _rows(engine, f"SELECT * FROM {_OLD_OUTBOX} ORDER BY history_id") == old_outbox
    restored = await _rows(
        engine,
        "SELECT id, channel, success, delivery_status, attempt_count, error_message, next_attempt_at "
        "FROM alert_history ORDER BY id",
    )
    # モックの行は、前の版が履歴の channel だけで見分けるので、必ず mock に戻す（戻さないと実際に送る）。
    assert [(r["id"], r["channel"], r["delivery_status"], r["attempt_count"]) for r in restored] == [
        (1, "email", "pending", 0), (2, "email", "retrying", 3), (3, "mock", "pending", 0), (4, "multiple", "failed", 7),
        (5, "email", "failed", 9), (6, "none", "skipped", 0), (7, "webhook", "failed", 0),
    ]
    # まとめの成否ではなく、メールの成否に戻す（再送待ちは偽、未試行は NULL）。
    assert [None if row["success"] is None else bool(row["success"]) for row in restored[1:3]] == [False, None]
    for row in (restored[3], restored[6]):
        assert (bool(row["success"]), row["success"] is None, row["next_attempt_at"]) == (False, False, None)
        assert row["error_message"] == "版を戻したため"
    async with engine.connect() as connection:
        columns = await connection.run_sync(lambda sync: {c["name"] for c in inspect(sync).get_columns("alert_states")})
    assert "alert_uid" not in columns
    # もう一度上げられる。
    await init_db(settings=settings)
    assert len(await _rows(engine, "SELECT id FROM alert_deliveries")) == 3


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
async def test_interrupted_delivery_migration_can_be_rerun(database, monkeypatch, direction):
    """表を消す直前で止まっても、流し直せば行を失わず、二重にもならない（SQLite は、作った表が残る）。"""
    settings, _ = database
    engine = await _seed_before_deliveries(settings, utc_now())
    old_outbox = await _rows(engine, f"SELECT * FROM {_OLD_OUTBOX} ORDER BY history_id")
    step = (command.upgrade, _DELIVERIES)
    if direction == "downgrade":
        await _run(engine, settings, step)
        step = (command.downgrade, _BEFORE_DELIVERIES)

    def stop(*args, **kwargs):
        raise RuntimeError("stopped")

    with monkeypatch.context() as patcher:
        patcher.setattr("alembic.op.drop_table", stop)
        with pytest.raises(RuntimeError, match="stopped"):
            await _run(engine, settings, step)
    await _run(engine, settings, step)
    if direction == "upgrade":
        assert _OLD_OUTBOX not in await _tables(engine)
        moved = await _rows(engine, "SELECT o.message_id FROM alert_delivery_outbox o ORDER BY o.delivery_id")
        assert [row["message_id"] for row in moved] == [row["message_id"] for row in old_outbox]
        await _run(engine, settings, (command.downgrade, _BEFORE_DELIVERIES))
    assert await _rows(engine, f"SELECT * FROM {_OLD_OUTBOX} ORDER BY history_id") == old_outbox


async def test_delivery_migration_of_unusual_waiting_rows(database):
    """宛先の無い行は、履歴の ``channel`` が ``email`` でもモック。終わった履歴に残った送信待ちは、前の版と同じく送る。"""
    settings, _ = database
    engine = await _seed_before_deliveries(settings, utc_now())
    async with engine.begin() as connection:
        # 前の版で 1 回失敗したモックの行。宛先なしの送信待ちは、モックでしか作られない。
        await connection.execute(text(f"UPDATE {_OLD_OUTBOX} SET to_address = '(unset)' WHERE history_id = 2"))
        await connection.execute(text("UPDATE alert_history SET delivery_status = 'failed' WHERE id = 1"))
    await init_db(settings=settings)
    deliveries = await _rows(engine, "SELECT history_id, is_mock, status FROM alert_deliveries ORDER BY history_id")
    assert [(d["history_id"], bool(d["is_mock"]), d["status"]) for d in deliveries] == [
        (1, False, "pending"), (2, True, "retrying"), (3, True, "pending"),
    ]
    send = AsyncMock(return_value=NotificationDeliveryOutcome("email", True))
    with patch.object(EmailChannel, "notify", new=send):
        assert (await deliver_notifications(settings)).succeeded == 3
    assert [call.args[2] for call in send.await_args_list] == ["s1"]


async def test_delivery_tables_match_the_models(database):
    settings, _ = database
    await init_db(settings=settings)

    def shape(connection) -> dict:
        found = inspect(connection)
        return {
            table: (
                {c["name"]: c["nullable"] for c in found.get_columns(table)},
                {i["name"] for i in found.get_indexes(table) if not i.get("duplicates_constraint")},
                {tuple(u["column_names"]) for u in found.get_unique_constraints(table)},
                {(tuple(f["constrained_columns"]), f["referred_table"], f["options"].get("ondelete"))
                 for f in found.get_foreign_keys(table)},
            )
            for table in ("alert_deliveries", "alert_delivery_outbox")
        }

    async with get_engine(settings=settings).connect() as connection:
        actual = await connection.run_sync(shape)
    assert actual["alert_deliveries"][1:] == (
        set(), {("history_id", "channel", "destination")}, {(("history_id",), "alert_history", "CASCADE")},
    )
    assert actual["alert_delivery_outbox"][1:] == (
        {"ix_alert_delivery_outbox_due"}, {("message_id",)}, {(("delivery_id",), "alert_deliveries", "CASCADE")},
    )
    for model in (AlertDelivery, AlertNotificationOutbox):
        assert actual[model.__tablename__][0] == {c.name: c.nullable for c in model.__table__.columns}


async def test_due_query_does_not_read_finished_deliveries(database):
    """終わった配送は保持期間だけ増える。10 秒ごとのジョブが、その全部を読まないこと（SQLite の実行計画）。"""
    settings, engine = database
    if engine.dialect.name != "sqlite":
        pytest.skip("EXPLAIN QUERY PLAN は SQLite だけ")
    await init_db(settings=settings)
    statement = select(AlertNotificationOutbox.delivery_id).where(outbox._EMAIL_ONLY)
    compiled = statement.compile(engine.sync_engine, compile_kwargs={"literal_binds": True})
    plan = [row["detail"] for row in await _rows(engine, f"EXPLAIN QUERY PLAN {compiled}")]
    assert any("SEARCH" in step and "alert_deliveries" in step for step in plan), plan
    assert not any(step.startswith("SCAN alert_deliveries") for step in plan), plan


def _pending(rule_id: int, *, key: str = "event", state: str = "resolved", **extra) -> PendingAlertNotification:
    now = utc_now()
    return PendingAlertNotification(
        rule_id, "target", "event_score", "warning", state, key, now, now if state == "resolved" else None, {}, **extra,
    )


async def _enqueue(settings, *notifications) -> None:
    async with session_scope(settings=settings) as session:
        for pending in notifications:
            await outbox.enqueue_notification(session, settings, pending)


async def _history_and_deliveries(settings) -> tuple[list[AlertHistory], list[AlertDelivery]]:
    async with session_scope(settings=settings) as session:
        return (
            list(await session.scalars(select(AlertHistory).order_by(AlertHistory.id))),
            list(await session.scalars(select(AlertDelivery).order_by(AlertDelivery.id))),
        )


@pytest.mark.parametrize(
    ("case", "status", "error"),
    [
        ("mail", "pending", None),
        ("mock", "pending", None),
        ("no-smtp", "skipped", "smtp not configured: SMTP_HOST is not set"),
        ("bad-from", "failed", "notification rendering failed: "),
        ("bad-template", "failed", "notification rendering failed: broken template"),
    ],
    ids=["mail", "mock", "no-smtp", "bad-from", "bad-template"],
)
async def test_registration_creates_one_mail_delivery(database, monkeypatch, case, status, error):
    settings, _ = database
    rule_id = await _new_rule(settings)
    settings.mock_mode = case == "mock"
    if case == "no-smtp":
        settings.smtp_host = None
    if case == "bad-from":
        settings.alert_email_from = "a@example.com\nBcc: b@example.com"
    if case == "bad-template":
        def broken(*args):
            raise ValueError("broken template")

        monkeypatch.setattr(outbox.NotificationRenderer, "render", broken)
    await _enqueue(settings, _pending(rule_id))
    (history,), (delivery,) = await _history_and_deliveries(settings)
    assert (delivery.history_id, delivery.channel, delivery.destination) == (history.id, "email", "email")
    assert delivery.is_mock is (case == "mock")
    assert (delivery.status, delivery.attempt_count) == (status, 0) == (history.delivery_status, history.attempt_count)
    assert delivery.error_message == history.error_message
    assert (history.error_message or "").startswith(error or "") and bool(history.error_message) is bool(error)
    assert history.success is (False if status == "failed" else None)
    assert history.channel == {"mock": "mock", "no-smtp": "none"}.get(case, "email")
    assert (delivery.next_attempt_at is None) is (history.next_attempt_at is None) is (status != "pending")
    async with session_scope(settings=settings) as session:
        waiting = list(await session.scalars(select(AlertNotificationOutbox.delivery_id)))
    assert waiting == ([delivery.id] if status == "pending" else [])


async def test_unnotified_history_has_no_delivery(database):
    """上限や間隔で知らせなかった履歴には、配送の行を作らない（理由は履歴の ``notify_reason``）。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _enqueue(settings, _pending(rule_id, notify_reason="rate_limit"))
    (history,), deliveries = await _history_and_deliveries(settings)
    assert (history.channel, history.delivery_status, deliveries) == ("none", "skipped", [])


async def test_mock_delivery_stays_mock_after_a_failed_attempt(database, monkeypatch):
    """モックの配送が 1 回失敗しても、モードを切った後の再送で実際のメールにならない。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    clock = [utc_now()]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    settings.mock_mode = True
    await _enqueue(settings, _pending(rule_id))
    with patch.object(LoggingEmailChannel, "notify", new=AsyncMock(side_effect=OSError("log failed"))):
        assert (await deliver_notifications(settings)).retrying == 1
    settings.mock_mode = False
    clock[0] += timedelta(seconds=60)
    with patch("smtplib.SMTP") as smtp:
        assert (await deliver_notifications(settings)).succeeded == 1
        smtp.assert_not_called()
    (history,), (delivery,) = await _history_and_deliveries(settings)
    assert (history.channel, history.success, history.attempt_count) == ("mock", True, 2)
    assert (delivery.channel, delivery.is_mock, delivery.status) == ("email", True, "succeeded")


async def test_delivery_row_follows_retries_and_keeps_the_result(database, monkeypatch):
    """送信待ちが消えた後も、配送の行に結果が残る。履歴の列は配送と同じ値になる。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    clock = [utc_now()]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    await _enqueue(settings, _pending(rule_id), _pending(rule_id, key="other"))
    names = ("attempt_count", "last_attempt_at", "next_attempt_at", "error_message")
    send = AsyncMock(side_effect=[
        TimeoutError("smtp down"), NotificationDeliveryOutcome("email", True), NotificationDeliveryOutcome("email", True),
    ])
    with patch.object(EmailChannel, "notify", new=send):
        await deliver_notifications(settings)
        histories, deliveries = await _history_and_deliveries(settings)
        # 片方の失敗は、もう片方の配送に影響しない。
        assert [d.status for d in deliveries] == ["retrying", "succeeded"]
        assert deliveries[0].error_message == "smtp down"
        assert as_utc(deliveries[0].next_attempt_at) == clock[0] + timedelta(seconds=60)
        clock[0] += timedelta(seconds=60)
        await deliver_notifications(settings)
    histories, deliveries = await _history_and_deliveries(settings)
    assert [(d.status, d.attempt_count) for d in deliveries] == [("succeeded", 2), ("succeeded", 1)]
    for history, delivery in zip(histories, deliveries, strict=True):
        assert history.delivery_status == delivery.status
        assert [getattr(history, n) for n in names] == [getattr(delivery, n) for n in names]


async def test_expiry_keeps_the_last_error(database, monkeypatch):
    settings, _ = database
    rule_id = await _new_rule(settings)
    clock = [utc_now()]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    await _enqueue(settings, _pending(rule_id))
    with patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=TimeoutError("smtp down"))):
        assert (await deliver_notifications(settings)).retrying == 1
        clock[0] += timedelta(seconds=settings.alert_retry_ttl_seconds)
        assert (await deliver_notifications(settings)).failed == 1
    (history,), (delivery,) = await _history_and_deliveries(settings)
    assert history.error_message == delivery.error_message == "retry deadline exceeded: smtp down"


async def _wait_for_a_blocked_transaction(settings) -> None:
    """ほかのトランザクションが行の錠を待ち始めるまで待つ。SQLite は書き手が 1 つなので、少し待つだけ。"""
    if not settings.database_url.startswith("postgresql"):
        await asyncio.sleep(0.2)
        return
    async with asyncio.timeout(10):
        while True:
            async with session_scope(settings=settings) as session:
                if await session.scalar(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )):
                    return
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("deletion", ["bulk", "single", "rule", "import"])
@pytest.mark.parametrize("stage", ["start", "expired", "result"])
async def test_history_deletion_during_a_delivery_write_does_not_deadlock(database, caplog, stage, deletion):
    """配送を書くトランザクションの最初の UPDATE の直後に、履歴の削除を重ねる。削除が錠を待ってから続ける。

    ``rule``・``import`` は、ルールの錠を持って履歴を待つ（CASCADE）。配送の側がその後にルールの錠を取ると、輪になる。
    """
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _enqueue(settings, _pending(rule_id))
    (history,), _ = await _history_and_deliveries(settings)
    if stage == "expired":
        async with session_scope(settings=settings) as session:
            row = (await session.scalars(select(AlertNotificationOutbox))).one()
            row.expires_at = utc_now() - timedelta(seconds=1)
    armed, reached = [stage != "result"], asyncio.Event()

    def pause(_conn, _cursor, statement, *_args) -> None:
        if armed[0] and statement.startswith("UPDATE alert_"):
            armed[0] = False
            reached.set()
            await_only(_wait_for_a_blocked_transaction(settings))

    async def send(*args, **kwargs):
        armed[0] = stage == "result"
        return NotificationDeliveryOutcome("email", True)

    async def delete_history() -> None:
        await reached.wait()
        async with session_scope(settings=settings) as session:
            if deletion == "bulk":
                await bulk_delete_alert_history(AlertHistoryBulkDeleteRequest(ids=[history.id]), session)
            elif deletion == "single":
                await delete_alert_history(history.id, session)
            elif deletion == "rule":
                await session.execute(text("DELETE FROM alert_rules"))
            else:
                await import_alert_rules(AlertRulesImportRequest.model_validate({
                    "rules": [{"name": "other", "rule_type": "event_score", "alert_level": "warning"}],
                    "delete_rules_not_in_import": True,
                }), session)

    engine = get_engine(settings=settings).sync_engine
    event.listen(engine, "after_cursor_execute", pause)
    try:
        with patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=send)):
            async with asyncio.timeout(30):
                # 片方が負けても、もう片方が終わるまで待つ（送信の差し替えを外した後に送らないように）。
                summary, deleted = await asyncio.gather(
                    deliver_notifications(settings), delete_history(), return_exceptions=True
                )
    finally:
        event.remove(engine, "after_cursor_execute", pause)
    assert reached.is_set() and deleted is None and not isinstance(summary, BaseException), (summary, deleted)
    # デッドロックで配送の側が負けると、例外は飲み込まれてログにだけ残る。
    assert "Alert delivery failed" not in caplog.text
    if stage != "start":  # 開始の後に消えたら、送る前の確かめで取り消すこともある。
        assert (summary.succeeded, summary.failed) == ((0, 1) if stage == "expired" else (1, 0))
    assert await _history_and_deliveries(settings) == ([], [])


async def test_mail_job_uses_the_delivery_id_and_leaves_other_channels(database):
    """履歴と配送の ID がずれても、スナップショットには履歴の ID を渡す。Webhook の行は、メールのジョブが取らない。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _enqueue(settings, _pending(rule_id, notify_reason="cooldown"), _pending(rule_id, state="firing"))
    histories, (delivery,) = await _history_and_deliveries(settings)
    assert delivery.history_id == histories[1].id != delivery.id
    now = utc_now()
    async with session_scope(settings=settings) as session:
        webhook = AlertDelivery(
            history_id=histories[0].id, channel="webhook", destination="ops", status="pending", next_attempt_at=now,
        )
        session.add(webhook)
        await session.flush()
        session.add(AlertNotificationOutbox(
            delivery_id=webhook.id, subject="s", body="b", notification={}, created_at=now, expires_at=now,
            next_attempt_at=now,
        ))
    snapshot = AsyncMock()
    with (
        patch.object(outbox, "save_snapshot", new=snapshot),
        patch.object(EmailChannel, "notify", new=AsyncMock(return_value=NotificationDeliveryOutcome("email", True))),
    ):
        summary = await deliver_notifications(settings)
    assert (summary.succeeded, summary.failed) == (1, 0)
    assert snapshot.await_args.kwargs["history_id"] == histories[1].id
    async with session_scope(settings=settings) as session:
        assert list(await session.scalars(select(AlertNotificationOutbox.delivery_id))) == [webhook.id]


async def test_result_is_not_written_to_a_later_delivery(database):
    """送信の間に履歴が消え、新しい通知が登録されても、前の結果を新しい配送に書かない（ID を使い回さない）。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _enqueue(settings, _pending(rule_id))

    async def replace_history(*args, **kwargs):
        async with session_scope(settings=settings) as session:
            await session.execute(text("DELETE FROM alert_history"))
        await _enqueue(settings, _pending(rule_id, key="new"))
        return NotificationDeliveryOutcome("email", True)

    with patch.object(EmailChannel, "notify", side_effect=replace_history):
        assert (await deliver_notifications(settings)).succeeded == 0
    (history,), (delivery,) = await _history_and_deliveries(settings)
    assert (history.context_key, history.delivery_status, delivery.status) == ("new", "pending", "pending")


async def test_alert_uid_is_assigned_once_per_state_row(database):
    settings, _ = database
    rule_id = await _new_rule(settings)
    async with session_scope(settings=settings) as session:
        for key in ("a", "b", "quiet"):
            session.add(AlertState(rule_id=rule_id, state="firing", context_key=key, fired_at=utc_now(), notify_seq=4))
    await _enqueue(
        settings, _pending(rule_id, key="a"), _pending(rule_id, key="b"),
        _pending(rule_id, key="quiet", notify_reason="rate_limit"), _pending(rule_id, key="missing"),
    )
    async with session_scope(settings=settings) as session:
        state = (await session.scalars(select(AlertState).where(AlertState.context_key == "a"))).one()
        first = state.alert_uid
        # 同じトランザクションで行を変えてから登録する（評価と同じ順）。版は増えた後の値になる。
        await notify_rules.write_state(session, state, {"state": "resolved"})
        await outbox.enqueue_notification(session, settings, _pending(rule_id, key="a"))
    _, deliveries = await _history_and_deliveries(settings)
    async with session_scope(settings=settings) as session:
        uids = {
            key: uid for key, uid in await session.execute(select(AlertState.context_key, AlertState.alert_uid))
        }
        versions = list(await session.scalars(select(AlertState.notify_seq).order_by(AlertState.context_key)))
    assert first == uids["a"] and isinstance(uids["b"], uuid.UUID) and uids["a"] != uids["b"]
    assert uids["quiet"] is None  # 配送を作らない登録では決めない。
    assert [(d.alert_uid, d.sequence) for d in deliveries] == [
        (uids["a"], 4), (uids["b"], 4), (None, None), (uids["a"], 5),
    ]
    assert versions == [5, 4, 4]  # alert_uid を入れるだけでは、版を進めない。
    assert outbox.EMAIL_DESTINATION == notify_rules.EMAIL_TARGET


async def test_alert_uid_race_keeps_the_first_value(database, monkeypatch):
    """同じ行への 2 つの登録が、どちらも ID の無い行を読んだとき、先に確定した ID を両方が使う。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    async with session_scope(settings=settings) as session:
        session.add(AlertState(rule_id=rule_id, state="firing", context_key="event", fired_at=utc_now()))
    original, pending, first = AsyncSession.execute, [True], []

    async def execute(self, statement, *args, **kwargs):
        result = await original(self, statement, *args, **kwargs)
        if pending and str(statement).startswith("SELECT alert_states.alert_uid"):
            pending.clear()
            async with session_scope(settings=settings) as other:
                first.append((await outbox._alert_identity(other, _pending(rule_id)))[0])
        return result

    monkeypatch.setattr(AsyncSession, "execute", execute)
    async with session_scope(settings=settings) as session:
        alert_uid, _ = await outbox._alert_identity(session, _pending(rule_id))
    assert first == [alert_uid] and isinstance(alert_uid, uuid.UUID)
    async with session_scope(settings=settings) as session:
        assert await session.scalar(select(AlertState.alert_uid)) == alert_uid


async def test_retention_deletes_deliveries_with_their_history(database):
    settings, _ = database
    settings.alert_history_retention_days = 1
    rule_id = await _new_rule(settings)
    await _enqueue(settings, _pending(rule_id), _pending(rule_id, key="waiting"))
    with patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=[
        NotificationDeliveryOutcome("email", True), TimeoutError("smtp down"),
    ])):
        await deliver_notifications(settings)
    async with session_scope(settings=settings) as session:
        for history in await session.scalars(select(AlertHistory)):
            history.notified_at = utc_now() - timedelta(days=10)
    async with session_scope(settings=settings) as session:
        assert await purge_old_alert_history(session, settings=settings) == 1
    histories, deliveries = await _history_and_deliveries(settings)
    assert [h.context_key for h in histories] == ["waiting"]
    assert [(d.history_id, d.status) for d in deliveries] == [(histories[0].id, "retrying")]
    async with session_scope(settings=settings) as session:
        await session.execute(text("DELETE FROM alert_history"))
    async with session_scope(settings=settings) as session:
        assert not list(await session.scalars(select(AlertDelivery.id)))
        assert not list(await session.scalars(select(AlertNotificationOutbox.delivery_id)))


# --- 履歴のまとめと、スナップショットの印（Issue #576 の PR E1b） ---

_SUMMARY = "a576e2b3c4d5"
_SENT = NotificationDeliveryOutcome("email", True)


async def _add_webhook(settings, name: str = "ops", *, history_id: int | None = None) -> int:
    """メールの配送と同じ履歴に、Webhook の配送と送信待ちを足す（今の本体は作らない。PR E3 から）。"""
    async with session_scope(settings=settings) as session:
        mail = (await session.scalars(
            select(AlertDelivery).where(AlertDelivery.history_id == history_id) if history_id
            else select(AlertDelivery)
        )).first()
        row = await session.get(AlertNotificationOutbox, mail.id)
        webhook = AlertDelivery(
            history_id=mail.history_id, channel="webhook", destination=name, status="pending",
            next_attempt_at=row.next_attempt_at,
        )
        session.add(webhook)
        await session.flush()
        session.add(AlertNotificationOutbox(
            delivery_id=webhook.id, subject=name, body="b", notification=row.notification, created_at=row.created_at,
            expires_at=row.expires_at, next_attempt_at=row.next_attempt_at,
        ))
        return webhook.id


async def _two_deliveries(settings, **pending) -> tuple[int, int]:
    """1 件の履歴に、メールと Webhook の配送。ID を返す。"""
    await _enqueue(settings, _pending(await _new_rule(settings), **pending))
    _, (mail,) = await _history_and_deliveries(settings)
    return mail.id, await _add_webhook(settings)


class _Overlap:
    """履歴の行を最初に書いたトランザクションを、ほかの処理（``other()`` で包む）が書き込みを待つか、終わるまで止める。

    錠を外すと、ほかの処理が待たずに終わることがある。PostgreSQL では、錠を待つ接続の数を見る。SQLite では錠の待ちが外から見えないので、ほかの接続が書き込みの文を
    出したことを見る（書き手は 1 つなので、その文は、止めた側が確定するまで進まない）。ほかの接続の文は、最初の文の完了より先に出ることもあるので、最初の接続が決まる前の分も数える。
    """

    def __init__(self, settings, waiting: int = 1) -> None:
        self.armed, self.paused = False, asyncio.Event()
        self._settings, self._waiting = settings, waiting
        self._first, self._others, self._enough, self._finished = None, set(), asyncio.Event(), 0
        self._engine = get_engine(settings=settings).sync_engine

    def _before(self, conn, _cursor, statement, *_args) -> None:
        if self.armed and conn is not self._first and statement.startswith(("UPDATE", "DELETE", "INSERT")):
            self._others.add(conn)
            self._check()

    def _after(self, conn, _cursor, statement, *_args) -> None:
        if self.armed and self._first is None and statement.startswith("UPDATE alert_history"):
            self._first = conn
            self._others.discard(conn)
            self._check()
            self.paused.set()
            await_only(self._wait())

    def _check(self) -> None:
        if self._first is not None and len(self._others) >= self._waiting:
            self._enough.set()

    async def _wait(self) -> None:
        async with asyncio.timeout(10):
            if not self._settings.database_url.startswith("postgresql"):
                await self._enough.wait()
                return
            while True:
                async with session_scope(settings=self._settings) as session:
                    blocked = await session.scalar(text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                    ))
                if blocked + self._finished >= self._waiting:
                    return
                await asyncio.sleep(0.02)

    async def other(self, work):
        try:
            return await work
        finally:
            self._finished += 1

    def __enter__(self):
        event.listen(self._engine, "before_cursor_execute", self._before)
        event.listen(self._engine, "after_cursor_execute", self._after)
        return self

    def __exit__(self, *_exc) -> None:
        event.remove(self._engine, "before_cursor_execute", self._before)
        event.remove(self._engine, "after_cursor_execute", self._after)


async def _finish_together(settings, mail_id: int, webhook_id: int, overlap: _Overlap, webhook_result, *others) -> list:
    """2 つの送信が終わってから、メールの結果 → Webhook の結果の順に書き、重ねる。``others`` もメールの後に始める。"""
    webhook_sending = asyncio.Event()

    async def send(_rule, _state, subject, *_args, **_kwargs):
        if subject != "ops":
            await webhook_sending.wait()  # どちらの開始も確定している。
            overlap.armed = True
            return _SENT
        webhook_sending.set()
        await overlap.paused.wait()
        if isinstance(webhook_result, Exception):
            raise webhook_result
        return webhook_result

    async def after_mail(other):
        await overlap.paused.wait()
        return await overlap.other(other())

    with overlap, patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=send)):
        async with asyncio.timeout(60):
            return await asyncio.gather(
                outbox._deliver_one(mail_id, settings), overlap.other(outbox._deliver_one(webhook_id, settings)),
                *(after_mail(other) for other in others), return_exceptions=True,
            )


async def test_two_deliveries_finishing_together_leave_a_finished_summary(database):
    """どちらも、もう片方を未完了と読んで ``retrying`` を書かない（書くと、保持期間の削除でも消えない）。"""
    settings, _ = database
    ids = await _two_deliveries(settings)
    assert await _finish_together(settings, *ids, _Overlap(settings), _SENT) == ["succeeded", "succeeded"]
    (history,), deliveries = await _history_and_deliveries(settings)
    assert [d.status for d in deliveries] == ["succeeded", "succeeded"]
    assert (history.delivery_status, history.success, history.channel) == ("succeeded", True, "multiple")
    assert (history.attempt_count, history.next_attempt_at, history.error_message) == (1, None, None)


async def test_summary_is_not_compared_with_values_read_before_the_lock(database, monkeypatch):
    """錠より前に履歴を読むと、変わっていないとみなした列を書かず、先に終わった配送の途中の値が残る。"""
    settings, _ = database
    clock = [utc_now()]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    ids = await _two_deliveries(settings)
    with patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=TimeoutError("smtp down"))):
        assert await outbox._deliver_one(ids[0], settings) == "retrying"
    (history,), _ = await _history_and_deliveries(settings)
    assert (history.delivery_status, history.success, history.error_message) == ("retrying", False, "email: smtp down")
    clock[0] += timedelta(seconds=60)
    results = await _finish_together(settings, *ids, _Overlap(settings), TimeoutError("HTTP 500"))
    assert results == ["succeeded", "retrying"]
    (history,), (_, webhook) = await _history_and_deliveries(settings)
    assert (history.delivery_status, history.success, history.error_message) == ("retrying", False, "ops: HTTP 500")
    assert (history.attempt_count, history.next_attempt_at) == (2, webhook.next_attempt_at)


async def test_expiry_and_result_together_leave_a_finished_summary(database):
    settings, _ = database
    mail_id, webhook_id = await _two_deliveries(settings)
    async with session_scope(settings=settings) as session:
        (await session.get(AlertNotificationOutbox, webhook_id)).expires_at = utc_now() - timedelta(seconds=1)
    overlap, sending = _Overlap(settings), asyncio.Event()

    async def send(*_args, **_kwargs):
        overlap.armed = True
        sending.set()
        await overlap.paused.wait()  # 期限切れが先に書き、メールの結果が重なる。
        return _SENT

    async def expire():
        await sending.wait()
        return await outbox._deliver_one(webhook_id, settings)

    with overlap, patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=send)):
        async with asyncio.timeout(60):
            assert await asyncio.gather(overlap.other(outbox._deliver_one(mail_id, settings)), expire()) == ["succeeded", "failed"]
    (history,), _ = await _history_and_deliveries(settings)
    assert (history.delivery_status, history.success) == ("failed", False)
    assert history.error_message == "ops: retry deadline exceeded: delivery not completed"


@pytest.mark.parametrize("deletion", ["bulk", "single", "rule"])
async def test_deletion_while_two_deliveries_finish_does_not_deadlock(database, deletion):
    settings, _ = database
    ids = await _two_deliveries(settings)
    (history,), _ = await _history_and_deliveries(settings)

    async def delete_history() -> None:
        async with session_scope(settings=settings) as session:
            if deletion == "bulk":
                await bulk_delete_alert_history(AlertHistoryBulkDeleteRequest(ids=[history.id]), session)
            elif deletion == "single":
                await delete_alert_history(history.id, session)
            else:
                await session.execute(text("DELETE FROM alert_rules"))

    mail, webhook, deleted = await _finish_together(
        settings, *ids, _Overlap(settings, waiting=2), _SENT, delete_history
    )
    # Webhook の結果は、削除より先なら書き、後なら取り消し。例外にはならない。
    assert (mail, deleted) == ("succeeded", None) and webhook in ("succeeded", None), (mail, webhook, deleted)
    assert await _history_and_deliveries(settings) == ([], [])


async def _snapshots_and_captures(settings) -> tuple[list, list]:
    async with session_scope(settings=settings) as session:
        return (
            list(await session.scalars(select(IncidentTimelineManualSnapshot))),
            list(await session.scalars(select(AlertEvidenceCapture))),
        )


async def _collect_evidence(settings) -> None:
    async with session_scope(settings=settings) as session:
        (await session.scalars(select(AlertRule))).one().config = {"capture_evidence": True}


async def test_overlapping_first_starts_claim_the_snapshot_once(database):
    """先の開始が確定する前に、もう片方の開始が重なる。錠より前に読んだ印で決めると、両方が番を取る。"""
    settings, _ = database
    ids = await _two_deliveries(settings, state="firing")
    overlap, snapshot = _Overlap(settings), AsyncMock()
    overlap.armed = True
    with (
        overlap,
        patch.object(outbox, "save_snapshot", new=snapshot),
        patch.object(EmailChannel, "notify", new=AsyncMock(return_value=_SENT)),
    ):
        async with asyncio.timeout(60):
            results = await asyncio.gather(*(overlap.other(outbox._deliver_one(i, settings)) for i in ids))
    assert overlap.paused.is_set() and results == ["succeeded", "succeeded"]
    assert snapshot.await_count == 1


async def test_two_first_attempts_make_one_snapshot(database, caplog):
    """2 つの初回が重なっても、スナップショットと材料は 1 件だけ。もう片方の配送が先に進んでも、失わない。"""
    settings, _ = database
    mail_id, webhook_id = await _two_deliveries(settings, state="firing")
    await _collect_evidence(settings)
    original, readers, go_on = outbox.persist_alert_rule_firing_snapshot, [], asyncio.Event()

    locks = []

    def count_locks(_conn, _cursor, statement, *_args) -> None:
        # SQLite では、作る側が書き込みの錠を持つので、もう片方は進めない。開始とスナップショットともう片方の開始で 3 つ。
        if "SET attempt_count=alert_history.attempt_count" in statement:
            locks.append(statement)
            if len(locks) == 3:
                go_on.set()

    async def persist(**kwargs):
        # 同じスナップショットが無いことを読んだ後、書く前に、もう片方が同じ所か送信まで進むか、錠を待つまで待つ。
        snapshot = await original(**kwargs)
        readers.append(snapshot)
        if len(readers) == 2:
            go_on.set()
        await go_on.wait()
        return snapshot

    async def send(*_args, **_kwargs):
        go_on.set()
        return _SENT

    engine = get_engine(settings=settings).sync_engine
    event.listen(engine, "before_cursor_execute", count_locks)
    try:
        with (
            patch.object(outbox, "persist_alert_rule_firing_snapshot", new=persist),
            patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=send)),
        ):
            async with asyncio.timeout(60):
                results = await asyncio.gather(
                    outbox._deliver_one(mail_id, settings), outbox._deliver_one(webhook_id, settings),
                    return_exceptions=True,
                )
    finally:
        event.remove(engine, "before_cursor_execute", count_locks)
    snapshots, captures = await _snapshots_and_captures(settings)
    assert (results, len(snapshots), len(captures)) == (["succeeded", "succeeded"], 1, 1)
    assert len(readers) == 1 and "Alert snapshot failed" not in caplog.text
    (history,), _ = await _history_and_deliveries(settings)
    assert history.snapshot_claimed_at is not None and captures[0].alert_history_id == history.id


def _sqlite_write_locked(path: str) -> bool:
    connection = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("ROLLBACK")
    except sqlite3.OperationalError:
        return True
    finally:
        connection.close()
    return False


async def test_snapshot_survives_a_write_between_its_reads_and_writes(database, caplog):
    """スナップショットを作る途中に、ほかの処理が書いて確定しても、作れる（SQLite は、読んだ後の書き込みを断る）。"""
    settings, _ = database
    mail_id, webhook_id = await _two_deliveries(settings, state="firing")
    await _collect_evidence(settings)
    original, writers = outbox.persist_alert_rule_firing_snapshot, []

    async def write() -> None:
        async with session_scope(settings=settings) as session:
            session.add(VCenter(name="other", host="other.test", username="u", password="p"))

    async def persist(**kwargs):
        snapshot = await original(**kwargs)
        issued = asyncio.Event()

        def before(_conn, _cursor, statement, *_args) -> None:
            if statement.startswith("INSERT INTO vcenters"):
                issued.set()

        engine = get_engine(settings=settings).sync_engine
        event.listen(engine, "before_cursor_execute", before)
        try:
            writers.append(asyncio.create_task(write()))
            await issued.wait()
            if engine.dialect.name == "sqlite":
                # 誰かが書き込みの錠を持つまで待つ。作る側が先に取っていれば、すぐに抜ける。取っていなければ、
                # 相手が取った後になり、作る側の書き込みは必ず断られる。
                while not _sqlite_write_locked(engine.url.database):
                    await asyncio.sleep(0.01)
            else:
                await asyncio.wait(writers)
        finally:
            event.remove(engine, "before_cursor_execute", before)
        return snapshot

    with (
        patch.object(outbox, "persist_alert_rule_firing_snapshot", new=persist),
        patch.object(EmailChannel, "notify", new=AsyncMock(return_value=_SENT)),
    ):
        async with asyncio.timeout(60):
            assert await outbox._deliver_one(mail_id, settings) == "succeeded"
            await asyncio.gather(*writers)
    snapshots, captures = await _snapshots_and_captures(settings)
    assert (len(snapshots), len(captures)) == (1, 1), caplog.text


async def test_second_destination_does_not_make_another_snapshot(database):
    settings, _ = database
    mail_id, webhook_id = await _two_deliveries(settings, state="firing")
    snapshot = AsyncMock()
    with (
        patch.object(outbox, "save_snapshot", new=snapshot),
        patch.object(EmailChannel, "notify", new=AsyncMock(return_value=_SENT)),
    ):
        assert await outbox._deliver_one(webhook_id, settings) == "succeeded"
        assert snapshot.await_count == 1
        (history,), _ = await _history_and_deliveries(settings)
        assert (history.delivery_status, history.success) == ("retrying", None)
        first_notified = history.notified_at
        assert await outbox._deliver_one(mail_id, settings) == "succeeded"
    assert snapshot.await_count == 1
    (history,), _ = await _history_and_deliveries(settings)
    assert (history.delivery_status, history.success, history.channel) == ("succeeded", True, "multiple")
    assert as_utc(history.notified_at) > as_utc(first_notified)


async def test_notified_at_does_not_go_back(database, monkeypatch):
    """錠を待つ間に時刻が古くなった試行の開始が、後の試行の時刻を戻さない。"""
    settings, _ = database
    clock = [utc_now()]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    mail_id, webhook_id = await _two_deliveries(settings)
    latest = clock[0] + timedelta(seconds=5)
    with patch.object(EmailChannel, "notify", new=AsyncMock(return_value=_SENT)):
        for delivery_id, now in ((mail_id, latest), (webhook_id, latest - timedelta(seconds=3))):
            clock[0] = now
            assert await outbox._deliver_one(delivery_id, settings) == "succeeded"
    (history,), _ = await _history_and_deliveries(settings)
    assert as_utc(history.notified_at) == as_utc(history.last_attempt_at) == latest


@pytest.mark.parametrize(
    ("smtp", "notify_reason", "snapshots", "claimed"),
    [(True, None, 0, False), (False, None, 1, True), (True, "rate_limit", 0, False)],
    ids=["waiting", "no-smtp", "not-notified"],
)
async def test_registration_claims_only_when_it_makes_the_snapshot(database, smtp, notify_reason, snapshots, claimed):
    settings, _ = database
    if not smtp:
        settings.smtp_host = None
    await _enqueue(settings, _pending(await _new_rule(settings), state="firing", notify_reason=notify_reason))
    (history,), _ = await _history_and_deliveries(settings)
    assert (history.snapshot_claimed_at is not None) is claimed
    assert len((await _snapshots_and_captures(settings))[0]) == snapshots


async def test_unnotified_history_with_a_delivery_makes_no_snapshot(database):
    """``webhook_only``（PR E3）のように、理由があって配送もある履歴では、初回でも作らない。"""
    settings, _ = database
    mail_id, _ = await _two_deliveries(settings, state="firing")
    async with session_scope(settings=settings) as session:
        (await session.scalars(select(AlertHistory))).one().notify_reason = "webhook_only"
    with patch.object(EmailChannel, "notify", new=AsyncMock(return_value=_SENT)):
        assert await outbox._deliver_one(mail_id, settings) == "succeeded"
    assert await _snapshots_and_captures(settings) == ([], [])


async def test_failed_snapshot_is_not_retried_by_the_next_attempt(database, monkeypatch):
    """印は、試行の開始と一緒に確定する。作るのに失敗しても、次の試行では作らない（今までと同じ）。"""
    settings, _ = database
    clock = [utc_now()]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    await _enqueue(settings, _pending(await _new_rule(settings), state="firing"))
    snapshot = AsyncMock(side_effect=RuntimeError("disk full"))
    with (
        patch.object(outbox, "save_snapshot", new=snapshot),
        patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=[TimeoutError("down"), _SENT])),
    ):
        assert (await deliver_notifications(settings)).retrying == 1
        clock[0] += timedelta(seconds=60)
        assert (await deliver_notifications(settings)).succeeded == 1
    assert snapshot.await_count == 1


async def test_retention_keeps_a_history_with_a_waiting_delivery(database):
    """まとめが終わった値でも、送信待ちが残る履歴は消さない。"""
    settings, _ = database
    settings.alert_history_retention_days = 1
    _, webhook_id = await _two_deliveries(settings)

    async def purge() -> int:
        async with session_scope(settings=settings) as session:
            history = (await session.scalars(select(AlertHistory))).one()
            history.delivery_status, history.notified_at = "succeeded", utc_now() - timedelta(days=10)
        async with session_scope(settings=settings) as session:
            return await purge_old_alert_history(session, settings=settings)

    assert await purge() == 0
    async with session_scope(settings=settings) as session:
        await session.delete(await session.get(AlertNotificationOutbox, webhook_id))
    assert await purge() == 0  # メールがまだ残っている。
    async with session_scope(settings=settings) as session:
        await session.delete((await session.scalars(select(AlertNotificationOutbox))).one())
    statements = []

    def record(_conn, _cursor, statement, *_args) -> None:
        statements.append(statement)

    sync_engine = get_engine(settings=settings).sync_engine
    event.listen(sync_engine, "before_cursor_execute", record)
    try:
        assert await purge() == 1
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)
    assert await _history_and_deliveries(settings) == ([], [])
    # 消した行の ID を読まない（保持期間の削除は、一度に多くの行を消す）。
    (deletion,) = [statement for statement in statements if statement.startswith("DELETE FROM alert_history")]
    assert "RETURNING" not in deletion


async def test_claim_migration_marks_tried_and_finished_histories(database, monkeypatch):
    settings, _ = database
    now = utc_now()
    engine = await _seed_before_deliveries(settings, now)
    await _run(engine, settings, (command.upgrade, _DELIVERIES))
    async with engine.begin() as connection:
        # 7 は初回の途中で止まった行（回数だけ進んでいる）。8 は、回数の列を足す前に終わった行。
        await connection.execute(text(
            "INSERT INTO alert_history (id, rule_id, alert_level, state, context_key, notified_at, occurred_at, channel, "
            "delivery_status, attempt_count) VALUES (7, 1, 'warning', 'firing', 'k', :now, :now, 'email', 'pending', 1), "
            "(8, 1, 'warning', 'firing', 'k', :now, :now, 'email', 'succeeded', NULL)"
        ).bindparams(now=now))
    before = await _rows(engine, "SELECT * FROM alert_history ORDER BY id")
    waiting = await _rows(engine, "SELECT * FROM alert_delivery_outbox ORDER BY delivery_id")

    async def claims() -> dict[int, object]:
        rows = await _rows(engine, "SELECT * FROM alert_history ORDER BY id")
        found = {row["id"]: row.pop("snapshot_claimed_at") for row in rows}
        assert rows == before  # ほかの列は変えない。
        assert await _rows(engine, "SELECT * FROM alert_delivery_outbox ORDER BY delivery_id") == waiting
        return found

    # 列を足した後、値を入れる前に止まる（SQLite は、足した列が残る）。
    def stop(*args, **kwargs):
        raise RuntimeError("stopped")

    with monkeypatch.context() as patcher:
        patcher.setattr("alembic.op.execute", stop)
        with pytest.raises(RuntimeError, match="stopped"):
            await _run(engine, settings, (command.upgrade, _SUMMARY))
    # 続きから、流し直し、戻してもう一度上げる、のどれでも同じ値になる。
    for steps in (
        [(command.upgrade, _SUMMARY)],
        [(command.stamp, _DELIVERIES), (command.upgrade, _SUMMARY)],
        [(command.downgrade, _DELIVERIES), (command.upgrade, _SUMMARY)],
    ):
        await _run(engine, settings, *steps)
        found = await claims()
        assert [key for key, value in found.items() if value is None] == [1, 3]  # 未試行だけ。
    await _run(engine, settings, (command.downgrade, _DELIVERIES))
    assert await _rows(engine, "SELECT * FROM alert_history ORDER BY id") == before


async def test_downgrade_from_a_real_summary_returns_the_mail_values(database, monkeypatch):
    """本体が書いた ``multiple`` のまとめから、E1a の前まで戻す。モックの行は、前の版が実際に送らない値になる。"""
    settings, engine = database
    clock = [utc_now().replace(microsecond=0)]
    monkeypatch.setattr(outbox, "utc_now", lambda: clock[0])
    rule_id = await _new_rule(settings)
    settings.mock_mode = True
    await _enqueue(settings, _pending(rule_id, key="mock"))
    settings.mock_mode = False
    await _enqueue(settings, _pending(rule_id, key="mail"), _pending(rule_id, key="mail-done"))
    histories, mails = await _history_and_deliveries(settings)
    webhooks = [await _add_webhook(settings, history_id=history.id) for history in histories]
    clock[0] += timedelta(seconds=1)

    async def send(_rule, _state, subject, *_args, **_kwargs):
        if subject == "ops" or "mail-done" in subject:
            return _SENT
        raise TimeoutError("smtp down")

    with patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=send)):
        assert await outbox._deliver_one(mails[1].id, settings) == "retrying"
        assert await outbox._deliver_one(webhooks[1], settings) == "succeeded"
        assert await outbox._deliver_one(webhooks[0], settings) == "succeeded"
        assert await outbox._deliver_one(mails[2].id, settings) == "succeeded"
    summaries, _ = await _history_and_deliveries(settings)
    assert [(h.channel, h.delivery_status, h.success) for h in summaries] == [
        ("multiple", "retrying", None), ("multiple", "retrying", False), ("multiple", "retrying", None),
    ]
    await reset_db()
    await _run(engine, settings, (command.downgrade, _BEFORE_DELIVERIES))
    rows = await _rows(
        engine, "SELECT context_key, channel, delivery_status, success, attempt_count, error_message "
        "FROM alert_history ORDER BY id"
    )
    assert [
        (*list(row.values())[:3], None if row["success"] is None else bool(row["success"]), row["attempt_count"],
         row["error_message"]) for row in rows
    ] == [
        ("mock", "mock", "pending", None, 0, None),
        ("mail", "email", "retrying", False, 1, "smtp down"),
        # メールは済んでいて、残っていた Webhook は失われる。
        ("mail-done", "multiple", "failed", False, 1, "版を戻したため"),
    ]
    assert "snapshot_claimed_at" not in rows[0]
    kept = await _rows(engine, f"SELECT history_id FROM {_OLD_OUTBOX} ORDER BY history_id")
    assert [row["history_id"] for row in kept] == [histories[0].id, histories[1].id]
    await init_db(settings=settings)  # もう一度上げられる。
    claimed = await _rows(engine, "SELECT snapshot_claimed_at FROM alert_history ORDER BY id")
    assert [row["snapshot_claimed_at"] is None for row in claimed] == [True, False, False]


# --- ルールの通知先と、発火を知らせた先（Issue #576 の PR E3a） ---

_NOTIFY_TARGETS = "a576e3a4b5c6"


async def test_notify_targets_migration_fills_only_unknown_rows(database, monkeypatch):
    """NULL の行だけを状態で埋める。止まった所からの続き・流し直し・上げ下げで同じ値になり、ルールと履歴は消えない。"""
    settings, _ = database
    now = utc_now()
    engine = await _seed_before_deliveries(settings, now)  # 1 は種別ごとのスコアの、発火中の行。
    await _run(engine, settings, (command.upgrade, _SUMMARY))
    # id, state, vcenter_id, open_targets
    rows = [
        (2, "stale", None, None), (3, "resolved", None, None), (4, "pending", None, None),
        # 対象を列に持つ行は値を持つ。発火を知らせていない [] を ["email"] にしない。
        (5, "firing", "ab" * 16, "[]"), (6, "firing", "ab" * 16, '["email"]'), (7, "resolved", "ab" * 16, '["email"]'),
        # JSON の null（SQL の NULL ではない）。アプリは書かないが、残っていれば NULL と同じに埋める。
        (8, "firing", None, "null"), (9, "resolved", "ab" * 16, "null"),
    ]
    async with engine.begin() as connection:
        for state_id, state, vcenter_id, targets in rows:
            await connection.execute(text(
                "INSERT INTO alert_states (id, rule_id, state, context_key, fired_at, vcenter_id, open_targets) "
                "VALUES (:id, 1, :state, :key, :now, :vcenter, :targets)"
            ), {"id": state_id, "state": state, "key": f"k{state_id}", "now": now, "vcenter": vcenter_id, "targets": targets})
    tables = ("alert_rules", "alert_states", "alert_history", "alert_deliveries", "alert_delivery_outbox")

    async def content() -> dict[str, list[dict]]:
        return {
            table: sorted(await _rows(engine, f"SELECT * FROM {table}"), key=lambda row: str(list(row.values())[0]))
            for table in tables
        }

    async def targets() -> dict[int, object]:
        async with engine.connect() as connection:
            found = await connection.execute(
                select(AlertState.id, AlertState.open_targets).order_by(AlertState.id)
            )
            return dict(found.tuples().all())

    before = await content()
    filled = {1: ["email"], 2: ["email"], 3: [], 4: [], 5: [], 6: ["email"], 7: ["email"], 8: ["email"], 9: []}

    def stop(*args, **kwargs):
        raise RuntimeError("stopped")

    with monkeypatch.context() as patcher:
        patcher.setattr("alembic.op.execute", stop)
        with pytest.raises(RuntimeError, match="stopped"):
            await _run(engine, settings, (command.upgrade, _NOTIFY_TARGETS))
    for steps in (
        [(command.upgrade, _NOTIFY_TARGETS)],
        [(command.stamp, _SUMMARY), (command.upgrade, _NOTIFY_TARGETS)],
        [(command.downgrade, _SUMMARY), (command.upgrade, _NOTIFY_TARGETS)],
    ):
        await _run(engine, settings, *steps)
        assert await targets() == filled
        after = await content()
        assert [rule.pop("notify_targets") for rule in after["alert_rules"]] == [None]  # 今までと同じメールだけ。
        for table in tables:
            ignored = {"open_targets"} if table == "alert_states" else set()
            assert [{k: v for k, v in row.items() if k not in ignored} for row in after[table]] == [
                {k: v for k, v in row.items() if k not in ignored} for row in before[table]
            ]

    # 前の版は、対象を持たない行を発火させても書かないので、NULL に戻す。送れない Webhook の名前は外す。
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE alert_rules SET notify_targets = '[\"webhook:ops\"]'"))
        for state_id, value in ((1, '["email", "ops"]'), (6, '["ops", "email"]'), (7, '["ops"]')):
            await connection.execute(
                text("UPDATE alert_states SET open_targets = :value WHERE id = :id"), {"value": value, "id": state_id}
            )
    await _run(engine, settings, (command.downgrade, _SUMMARY))
    assert await targets() == {1: None, 2: None, 3: None, 4: None, 5: [], 6: ["email"], 7: [], 8: None, 9: []}
    assert await _rows(engine, "SELECT id FROM alert_states WHERE open_targets IS NULL ORDER BY id") == [
        {"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}, {"id": 8},
    ]
    assert await content() | {"alert_states": None} == before | {"alert_states": None}


async def _metric_rule(settings, **config) -> tuple[int, uuid.UUID]:
    rule_id = await _new_rule(settings)
    async with session_scope(settings=settings) as session:
        rule = await session.get(AlertRule, rule_id)
        rule.rule_type, rule.config = "metric_threshold", {"metric_key": "cpu", "threshold": 90, **config}
        vcenter = VCenter(name="vc", host="vc", username="u", password="p")
        session.add(vcenter)
        await session.flush()
        return rule_id, vcenter.id


async def _sample(settings, vcenter_id: uuid.UUID, value: float | None) -> None:
    """最新の点だけにする。``None`` なら点を無くす（鮮度の窓の外）。"""
    async with session_scope(settings=settings) as session:
        await session.execute(text("DELETE FROM metric_samples"))
        if value is not None:
            session.add(MetricSample(
                vcenter_id=vcenter_id, sampled_at=utc_now(), entity_type="HostSystem", entity_moid="host-1",
                entity_name="esx01", metric_key="cpu", value=value,
            ))


async def _state(settings) -> tuple[str, list[str] | None, int]:
    async with session_scope(settings=settings) as session:
        state = (await session.scalars(select(AlertState))).one()
        return state.state, state.open_targets, state.notify_seq


async def test_metric_rows_record_the_mail_and_advance_the_version(database):
    """メトリクスの行の移り方。変わらない評価では版を進めず、配送の番号は変えた後の版になる。"""
    settings, _ = database
    _, vcenter_id = await _metric_rule(settings)
    evaluator = AlertEvaluator(settings)
    for value, expected in (
        (95, ("firing", ["email"], 1)), (96, ("firing", ["email"], 1)), (None, ("stale", ["email"], 2)),
        (97, ("firing", ["email"], 3)), (10, ("resolved", [], 4)), (11, ("resolved", [], 4)),
        (98, ("firing", ["email"], 5)),
    ):
        await _sample(settings, vcenter_id, value)
        await evaluator.evaluate_all()
        assert await _state(settings) == expected, value
    histories, deliveries = await _history_and_deliveries(settings)
    assert [history.state for history in histories] == ["firing", "stale", "firing", "resolved", "firing"]
    assert [delivery.sequence for delivery in deliveries] == [1, 2, 3, 4, 5]
    assert len({delivery.alert_uid for delivery in deliveries}) == 1


@pytest.mark.parametrize("state", ["firing", "stale"])
async def test_rows_firing_before_the_migration_recover_by_mail(database, state):
    """筋書き (g) の前半。前の版で発火した行（移行が埋める）と、NULL のまま残った行の回復が、今と同じメールに届く。"""
    settings, engine = database
    _, vcenter_id = await _metric_rule(settings)
    evaluator = AlertEvaluator(settings)
    await _sample(settings, vcenter_id, 95)
    await evaluator.evaluate_all()
    if state == "stale":
        await _sample(settings, vcenter_id, None)
        await evaluator.evaluate_all()
    await reset_db()
    await _run(engine, settings, (command.downgrade, _SUMMARY))
    assert await _rows(engine, "SELECT open_targets FROM alert_states") == [{"open_targets": None}]
    await _run(engine, settings, (command.upgrade, _NOTIFY_TARGETS))
    assert (await _state(settings))[:2] == (state, ["email"])
    async with session_scope(settings=settings) as session:
        # 移行の後に通知先を変えても、回復は、発火を知らせた先へ送る（設定に無い名前なので、stale から戻る発火は届かない）。
        (await session.scalars(select(AlertRule))).one().notify_targets = ["webhook:ops"]
    await _sample(settings, vcenter_id, 95)
    await evaluator.evaluate_all()
    await _sample(settings, vcenter_id, 10)
    await evaluator.evaluate_all()
    assert (await _state(settings))[:2] == ("resolved", [])
    histories, deliveries = await _history_and_deliveries(settings)
    assert histories[-1].state == "resolved"
    assert [(d.destination, d.status) for d in deliveries if d.history_id == histories[-1].id] == [("email", "pending")]
    assert {(d.destination, d.status) for d in deliveries} == {
        ("email", "pending"), *([("ops", "skipped")] if state == "stale" else []),
    }


async def test_unknown_targets_of_a_leftover_row_are_written_by_the_next_change(database):
    settings, _ = database
    rule_id, evaluator = await _event_score_rule(settings)
    async with session_scope(settings=settings) as session:
        session.add(AlertState(rule_id=rule_id, state="resolved", context_key=_SCORE_EVENT, fired_at=utc_now() - timedelta(hours=2)))
    await _ingest_score_event(settings, 1, utc_now())
    await evaluator.evaluate_all()
    assert await _state(settings) == ("firing", ["email"], 1)
    await evaluator.resolve_event_alert_manually(rule_id, _SCORE_EVENT)
    assert await _state(settings) == ("resolved", [], 2)


async def test_absorbed_event_advances_the_version(database):
    """間隔の中のイベントを知らせずに数えたときも版を進める（履歴を作らない変更でも、手動の解消に読み直させる）。"""
    settings, _ = database
    _, evaluator, _ = await _firing_with_an_uncounted_event(settings, renotify=False)
    await evaluator.evaluate_all()
    assert await _state(settings) == ("firing", ["email"], 2)
    await evaluator.evaluate_all()
    assert await _state(settings) == ("firing", ["email"], 2)
