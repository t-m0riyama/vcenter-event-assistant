"""Webhook の配送のジョブ（Issue #576 の PR E2b。計画書 2.5 の「メールと別に送る」）。

ジョブだけを確かめるので、配送の行を直接作って流す（登録から通すのは ``test_deliver_per_target.py``）。手元のほかへの接続は
``test_webhook_channel.py`` の ``local_network_only`` が塞ぐ。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を
指すときだけ流す（自分のスキーマを作って消す）。
"""

# ruff: noqa: F811

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite
import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.util import await_only

from tests.services.alerting.test_outbox_database import (
    _collect_evidence,
    _enqueue,
    _history_and_deliveries,
    _Overlap,
    _pending,
    _rows,
    _snapshots_and_captures,
    _wait_for_a_blocked_transaction,
)
from tests.services.alerting.test_webhook_channel import (
    NAME,
    OK,
    WAIT_SECONDS,
    local_network_only,  # noqa: F401
    resolved,  # noqa: F401
    serve,
)
from vcenter_event_assistant.api.routes.alerts import (
    bulk_delete_alert_history,
    delete_alert_history,
    import_alert_rules,
)
from vcenter_event_assistant.api.schemas.alerts import AlertHistoryBulkDeleteRequest, AlertRulesImportRequest
from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import AlertDelivery, AlertHistory, AlertNotificationOutbox, AlertRule, Base
from vcenter_event_assistant.db.session import get_engine, reset_db, session_scope
from vcenter_event_assistant.jobs import scheduler as scheduler_module
from vcenter_event_assistant.services.alerting import notification_outbox as outbox, webhook_outbox
from vcenter_event_assistant.services.alerting.notification import webhook_channel
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import NotificationDeliveryOutcome
from vcenter_event_assistant.services.alerting.notification.email_channel import EmailChannel
from vcenter_event_assistant.services.alerting.notification.webhook_channel import WebhookChannel
from vcenter_event_assistant.services.alerting.notification.webhook_config import WebhookConfigurationError
from vcenter_event_assistant.services.alerting.notification.webhook_payload import build_webhook_body
from vcenter_event_assistant.services.alerting.notification_outbox import deliver_notifications
from vcenter_event_assistant.services.alerting.webhook_outbox import deliver_webhooks
from vcenter_event_assistant.settings import Settings, get_settings

pytestmark = pytest.mark.needs_loopback

CANARY = "canary-51c2"
UID, OTHER_UID = uuid.UUID(int=1), uuid.UUID(int=2)
BUSY = b"HTTP/1.1 500 Busy\r\nContent-Length: 0\r\n\r\n"
REFUSED = b"HTTP/1.1 400 Bad\r\nContent-Length: 0\r\n\r\n"
_MAIL_SENT = NotificationDeliveryOutcome("email", True)


@pytest.fixture(params=["sqlite", "postgres"])
async def database(request, tmp_path, monkeypatch):
    """設定とエンジン。重なりを確かめるので、SQLite はファイルにする。表は移行を流さずに作る（移行は足していない）。"""
    url = f"sqlite+aiosqlite:///{tmp_path / 'webhook.db'}"
    if request.param == "postgres" and not (url := os.environ.get("VEA_TEST_POSTGRES_URL", "")):
        pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    settings = get_settings().model_copy(update={
        "database_url": url, "smtp_host": "smtp.test", "alert_email_to": "ops@example.com",
    })
    await reset_db()
    schema, admin = f"webhook_{uuid.uuid4().hex}", create_async_engine(url)
    try:
        if request.param == "postgres":
            async with admin.begin() as connection:
                await connection.execute(text(f"CREATE SCHEMA {schema}"))
            monkeypatch.setattr(db, "_engine", create_async_engine(
                url, connect_args={"server_settings": {"search_path": schema}}
            ))
        engine = get_engine(settings=settings)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield settings, engine
    finally:
        await reset_db()
        if request.param == "postgres":
            async with admin.begin() as connection:
                await connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await admin.dispose()


@pytest.fixture(autouse=True)
def forget_targets():
    """送り先ごとの待ちと投稿の時刻は、プロセスの中に持つ。"""
    webhook_outbox._holds.clear()
    webhook_outbox._sent_at.clear()


# DB の違いに関わらない確かめは、SQLite だけで流す（PostgreSQL は表を作るのに時間がかかり、CI の時間を使う）。
sqlite_only = pytest.mark.parametrize("database", ["sqlite"], indirect=True)


async def _new_rule(settings) -> int:
    async with session_scope(settings=settings) as session:
        rule = AlertRule(name="target", rule_type="event_score", config={})
        session.add(rule)
        await session.flush()
        return rule.id


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list:
    now = [outbox.utc_now()]
    monkeypatch.setattr(outbox, "utc_now", lambda: now[0])
    return now


def _configure(settings, *, chat: str = "json", **ports: int) -> None:
    items = [{"name": name, "url": f"http://{NAME}:{port}/{CANARY}", "format": chat} for name, port in ports.items()]
    settings.alert_webhooks = SecretStr(json.dumps(items))
    settings.alert_webhook_allow_loopback = True


async def _queue(
    settings, rule_id: int, name: str = "ops", *, state: str = "resolved", uid: uuid.UUID | None = UID,
    sequence: int | None = 1, count: int = 1, is_mock: bool = False, status: str = "pending", expired: bool = False,
    history_id: int | None = None,
) -> int:
    """Webhook の配送を作る（PR E3 が登録でする形）。``status`` が終わった値なら、送信待ちは作らない。最後の ID を返す。"""
    now = outbox.utc_now()
    pending = _pending(rule_id, state=state)
    async with session_scope(settings=settings) as session:
        for _ in range(count):
            history = await session.get(AlertHistory, history_id) if history_id else None
            if history is None:
                history = AlertHistory(
                    rule_id=rule_id, state=state, context_key="event", channel="webhook", delivery_status=status,
                    attempt_count=0, notified_at=now, next_attempt_at=now,
                )
                session.add(history)
                await session.flush()
            delivery = AlertDelivery(
                history_id=history.id, channel="webhook", destination=name, is_mock=is_mock, alert_uid=uid,
                sequence=sequence, status=status, next_attempt_at=now,
            )
            session.add(delivery)
            await session.flush()
            if status not in ("pending", "retrying"):
                continue
            session.add(AlertNotificationOutbox(
                delivery_id=delivery.id, subject="s", created_at=now, next_attempt_at=now,
                expires_at=now - timedelta(seconds=1) if expired else now + timedelta(hours=24),
                body=build_webhook_body(
                    pending, delivery_id=delivery.id, alert_uid=uid, sequence=sequence, reason=None, occurred_at=now,
                    subject="s", text="t", vcenter_name=None, include_details=False, link=None,
                ),
                notification={
                    "rule_id": rule_id, "rule_name": "target", "rule_type": "event_score", "alert_level": "warning",
                    "state": state, "context_key": "event", "fired_at": now.isoformat(),
                    "resolved_at": now.isoformat() if state == "resolved" else None, "extra_context": {},
                    "snapshot_lookback_hours": 2,
                },
            ))
        return delivery.id


async def _statuses(settings) -> list[tuple[str, str, int]]:
    _, deliveries = await _history_and_deliveries(settings)
    return [(d.destination, d.status, d.attempt_count) for d in deliveries]


async def _waiting(settings) -> list[int]:
    async with session_scope(settings=settings) as session:
        return list(await session.scalars(
            select(AlertNotificationOutbox.delivery_id).order_by(AlertNotificationOutbox.delivery_id)
        ))


def _counts(summary) -> tuple[int, int, int, int]:
    return summary.succeeded, summary.retrying, summary.failed, summary.skipped


async def test_only_the_failed_webhook_is_sent_again(database, clock):
    """メールが成功して Webhook だけ失敗したら、Webhook だけを、同じ本文で送り直す。どちらのジョブも相手の行を取らない。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _enqueue(settings, _pending(rule_id))
    webhook_id = await _queue(settings, rule_id, history_id=1)
    mail = AsyncMock(return_value=_MAIL_SENT)
    replies = [BUSY, OK]

    async def reply(writer) -> None:
        writer.write(replies.pop(0))

    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        with patch.object(EmailChannel, "notify", new=mail):
            assert _counts(await deliver_notifications(settings)) == (1, 0, 0, 0)
            await _enqueue(settings, _pending(rule_id, key="later"))  # Webhook のジョブが取らないこと。
            assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)
            (history, _), (_, delivery, _) = await _history_and_deliveries(settings)
            assert (history.delivery_status, history.success, history.error_message) == ("retrying", False, "ops: HTTP 500")
            assert outbox.as_utc(delivery.next_attempt_at) == clock[0] + timedelta(seconds=60)
            clock[0] += timedelta(seconds=59)
            assert _counts(await deliver_webhooks(settings)) == (0, 0, 0, 0)
            clock[0] += timedelta(seconds=1)
            assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)
    assert mail.await_count == 1
    first, second = (json.loads(body) for _, _, body in server.requests)
    assert first == second and first["delivery_id"] == webhook_id
    (history, later), _ = await _history_and_deliveries(settings)
    assert (history.delivery_status, history.success, history.attempt_count) == ("succeeded", True, 2)
    assert (later.delivery_status, later.attempt_count) == ("pending", 0) and len(await _waiting(settings)) == 1


async def test_stopped_target_does_not_hold_back_the_others(database, clock):
    """止まった送り先に 100 件あっても、別の送り先は枠いっぱいまで、メールもその回に届く。止まった側は 1 回だけ試みる。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id, "stopped", count=100)
    await _queue(settings, rule_id, "ops", count=21)
    await _enqueue(settings, _pending(rule_id))
    async with serve(BUSY) as stopped, serve() as server:
        _configure(settings, stopped=stopped.port, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (20, 1, 0, 0)
        with patch.object(EmailChannel, "notify", new=AsyncMock(return_value=_MAIL_SENT)):
            assert _counts(await deliver_notifications(settings)) == (1, 0, 0, 0)
        assert (len(stopped.requests), len(server.requests)) == (1, 20)
        # 止まった送り先は、待ちの間は別の行でも試みない。
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)
        clock[0] += timedelta(seconds=60)
        assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)
    sent = [json.loads(body)["delivery_id"] for _, _, body in stopped.requests + server.requests]
    assert sent[:2] == [1, 1] and sent[2:] == list(range(101, 122))  # 古い順。


@sqlite_only
async def test_refused_request_fails_at_once_and_the_rest_continue(database, clock):
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=2)
    replies = [REFUSED, OK]

    async def reply(writer) -> None:
        writer.write(replies.pop(0))

    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 1, 0)
    histories, _ = await _history_and_deliveries(settings)
    assert [(h.channel, h.delivery_status, h.error_message) for h in histories] == [
        ("webhook", "failed", "HTTP 400"), ("webhook", "succeeded", None),
    ]
    assert await _waiting(settings) == []


async def test_expired_rows_end_without_using_the_limit(database, clock):
    settings, _ = database
    settings.alert_delivery_batch_size = 2
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id, count=3, expired=True)
    await _queue(settings, rule_id, count=3)
    async with serve() as server:
        _configure(settings, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (2, 0, 3, 0)
    assert len(server.requests) == 2
    _, deliveries = await _history_and_deliveries(settings)
    assert deliveries[0].error_message == "retry deadline exceeded: delivery not completed"


@sqlite_only
async def test_retries_stop_after_the_deadline(database, clock):
    settings, _ = database
    await _queue(settings, await _new_rule(settings))
    async with serve(BUSY) as server:
        _configure(settings, ops=server.port)
        for seconds in (0, 60, 120):
            clock[0] += timedelta(seconds=seconds)
            assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)
        clock[0] += timedelta(hours=24)
        assert _counts(await deliver_webhooks(settings)) == (0, 0, 1, 0)
    assert len(server.requests) == 3
    (history,), _ = await _history_and_deliveries(settings)
    assert (history.delivery_status, history.error_message) == ("failed", "retry deadline exceeded: HTTP 500")


@sqlite_only
@pytest.mark.parametrize("ending", ["deadline", "deleted"])
async def test_stopped_target_is_left_even_if_the_row_has_ended(database, clock, ending):
    """再送になる失敗なら、その行が期限か削除で終わっていても、その回は残りを送らない。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=2)

    async def reply(writer) -> None:
        if ending == "deadline":
            clock[0] += timedelta(hours=24)  # 応答を待つ間に、期限が来た。
        else:
            async with session_scope(settings=settings) as session:
                await session.execute(text("DELETE FROM alert_history WHERE id = 1"))
        writer.write(BUSY)

    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == ((0, 0, 1, 0) if ending == "deadline" else (0, 0, 0, 0))
    assert len(server.requests) == 1


@sqlite_only
async def test_name_removed_from_the_settings_is_skipped(database, clock):
    """つながずに終わらせ、理由に名前を書く。発火なら、メールが未設定のときと同じくスナップショットは作る。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings), "gone", state="firing")
    with patch.object(webhook_outbox, "WebhookChannel") as channel:
        assert _counts(await deliver_webhooks(settings)) == (0, 0, 0, 1)
        channel.assert_not_called()
    (history,), _ = await _history_and_deliveries(settings)
    assert (history.channel, history.delivery_status, history.success) == ("none", "skipped", None)
    assert "gone" in history.error_message
    assert await _waiting(settings) == [] and len((await _snapshots_and_captures(settings))[0]) == 1


@sqlite_only
async def test_settings_that_cannot_be_read_keep_the_rows(database, clock, tmp_path):
    """設定の誤りを「送り先が無い」と扱わない。CA を読めないときは、送り直しにする（期限で終わる）。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings))
    settings.alert_webhooks = SecretStr("not json")
    with pytest.raises(WebhookConfigurationError):
        await deliver_webhooks(settings)
    assert await _statuses(settings) == [("ops", "pending", 0)]
    _configure(settings, ops=1)
    settings.alert_webhook_ca_bundle = str(tmp_path / "missing.pem")
    assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)


@sqlite_only
@pytest.mark.parametrize("mock_mode", [True, False], ids=["mock-on", "mock-off"])
async def test_mock_rows_are_only_logged(database, clock, caplog, mock_mode):
    """モックで登録した行は、モードを切った後も送らない。実際の行は、モックの間は送らずに終わる（メールと同じ）。"""
    settings, _ = database
    settings.mock_mode = mock_mode
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id, is_mock=True)
    if mock_mode:
        await _queue(settings, rule_id)
    async with serve() as server:
        _configure(settings, ops=server.port)
        with caplog.at_level(logging.INFO):
            assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 1 if mock_mode else 0)
    assert server.requests == []
    assert "destination=ops" in caplog.text and CANARY not in caplog.text
    histories, _ = await _history_and_deliveries(settings)
    assert [h.channel for h in histories] == (["mock", "none"] if mock_mode else ["mock"])


@sqlite_only
async def test_unexpected_error_is_retried_without_its_text(database, clock, caplog):
    settings, _ = database
    await _queue(settings, await _new_rule(settings))
    _configure(settings, ops=1)
    with patch.object(WebhookChannel, "send", new=AsyncMock(side_effect=RuntimeError(CANARY))):
        assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)
    (history,), _ = await _history_and_deliveries(settings)
    assert "RuntimeError" in history.error_message
    assert CANARY not in history.error_message + caplog.text


# --- 追い越された番号 ---


@pytest.mark.parametrize("newer", ["resolved", "stale"])
async def test_retry_of_firing_after_a_newer_notification(database, clock, newer):
    """回復が届いた後に、発火の再送は送らない。``stale`` が届いただけなら送る（戻るときに通知しないため）。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id, state="firing", sequence=5)
    replies = [BUSY]

    async def reply(writer) -> None:
        writer.write(replies.pop() if replies else OK)

    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)
        await _queue(settings, rule_id, state=newer, sequence=6)
        webhook_outbox._holds.clear()  # 新しい側が先に届いた場面（再起動の後や、別の行の再送の時刻が先のとき）。
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)
        clock[0] += timedelta(seconds=60)
        expected = (0, 0, 0, 1) if newer == "resolved" else (1, 0, 0, 0)
        assert _counts(await deliver_webhooks(settings)) == expected
    events = [json.loads(body)["event"] for _, _, body in server.requests]
    assert events == ["firing", newer] + ([] if newer == "resolved" else ["firing"])
    histories, deliveries = await _history_and_deliveries(settings)
    if newer == "resolved":
        assert "追い越された" in histories[0].error_message
        assert (histories[0].delivery_status, deliveries[0].attempt_count) == ("skipped", 1)
    assert await _waiting(settings) == []


@sqlite_only
@pytest.mark.parametrize(
    ("older", "newer", "sent"),
    [
        ({}, {}, False),
        ({"state": "stale"}, {"state": "firing"}, False),
        ({}, {"status": "failed"}, True),
        ({}, {"status": "skipped"}, True),
        ({}, {"is_mock": True}, True),
        ({}, {"name": "other"}, True),
        ({}, {"uid": OTHER_UID}, True),
        ({}, {"sequence": 5}, True),
        ({"uid": None}, {"uid": None}, True),
        ({"sequence": None}, {}, True),
        ({}, {"sequence": None}, True),
    ],
    ids=["newer", "old-stale", "failed", "skipped", "mock", "other-target", "other-alert", "same-number", "no-uid",
         "no-number", "newer-without-number"],
)
async def test_what_counts_as_overtaken(database, clock, older, newer, sent):
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id, **{"state": "firing", "sequence": 5, **older})
    await _queue(settings, rule_id, **{"sequence": 6, "status": "succeeded", **newer})
    async with serve() as server:
        _configure(settings, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == ((1, 0, 0, 0) if sent else (0, 0, 0, 1))
    assert len(server.requests) == int(sent)


@sqlite_only
async def test_queries_do_not_read_finished_deliveries(database):
    """終わった配送と履歴は保持期間だけ増える。送るたびに、その全部を読まない（SQLite の実行計画。移行は足さない）。"""
    settings, engine = database
    await _new_rule(settings)
    newer = webhook_outbox._newer_delivered(
        AlertHistory(rule_id=1, context_key="event"), AlertDelivery(destination="ops", alert_uid=UID, sequence=1)
    )
    destinations = webhook_outbox._due_destinations(AlertNotificationOutbox.delivery_id > 0)
    for statement in (newer, destinations, webhook_outbox._waiting_for("ops")):
        compiled = statement.compile(engine.sync_engine, compile_kwargs={"literal_binds": True})
        plan = [row["detail"] for row in await _rows(engine, f"EXPLAIN QUERY PLAN {compiled}")]
        assert any("SEARCH" in step and "alert_deliveries" in step for step in plan), plan
        assert not any(step.startswith(("SCAN alert_deliveries", "SCAN alert_history")) for step in plan), plan
        if statement is newer:
            assert any("ix_alert_history_context_key" in step for step in plan), plan


# --- 送り先ごとの列 ---


async def test_targets_run_together_and_each_one_at_a_time(database, clock):
    settings, _ = database
    rule_id = await _new_rule(settings)
    names = [f"t{number}" for number in range(10)]
    for name in names:
        await _queue(settings, rule_id, name, count=2)
    together = asyncio.Barrier(len(names))
    active, most = dict.fromkeys(names, 0), dict.fromkeys(names, 0)

    def reply_of(name: str):
        async def reply(writer) -> None:
            active[name] += 1
            most[name] = max(most[name], active[name])
            async with asyncio.timeout(WAIT_SECONDS):
                await together.wait()  # 全部の送り先が、同時に応答を待つまで進まない。
            await asyncio.sleep(0.02)
            active[name] -= 1
            writer.write(OK)

        return reply

    servers = [serve(reply_of(name)) for name in names]
    opened = [await server.__aenter__() for server in servers]
    try:
        _configure(settings, **{name: server.port for name, server in zip(names, opened, strict=True)})
        first, second = await asyncio.gather(deliver_webhooks(settings), deliver_webhooks(settings))
    finally:
        for server in servers:
            await server.__aexit__(None, None, None)
    # 重ねて呼んだ 2 回目は、何もしない。
    assert (_counts(first), _counts(second)) == ((20, 0, 0, 0), (0, 0, 0, 0))
    assert set(most.values()) == {1}


@sqlite_only
async def test_target_is_left_when_its_result_cannot_be_saved(database, clock, monkeypatch):
    """再送になる失敗の後、結果の書き込みに失敗しても、止まった送り先へ続けて送らない。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=4)
    monkeypatch.setattr(outbox, "record_result", AsyncMock(side_effect=OSError("database")))
    async with serve(BUSY) as server:
        _configure(settings, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (0, 0, 0, 0)
    assert len(server.requests) == 1


@sqlite_only
async def test_database_work_of_the_columns_does_not_overlap(database, clock, monkeypatch):
    """行を選ぶ・試行を始める・結果を書く、のどれも、列どうしで 1 つずつ（接続の枠と SQLite の書き手を取り合わない）。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    names = [f"t{number}" for number in range(5)]
    for name in names:
        await _queue(settings, rule_id, name, count=2)
    active, overlaps, steps = [], [], set()

    @asynccontextmanager
    async def step(name: str):
        overlaps.extend((other, name) for other in active)
        active.append(name)
        steps.add(name)
        try:
            for _ in range(5):  # 錠が無ければ、ほかの列がここで進む。
                await asyncio.sleep(0)
            yield
        finally:
            active.remove(name)

    def watched(name: str, original):
        async def run(*args):
            async with step(name):
                return await original(*args)

        return run

    @asynccontextmanager
    async def choosing(**kwargs):
        async with step("choose"), session_scope(**kwargs) as session:
            yield session

    monkeypatch.setattr(webhook_outbox, "session_scope", choosing)
    monkeypatch.setattr(outbox, "start_attempt", watched("start", outbox.start_attempt))
    monkeypatch.setattr(outbox, "record_result", watched("record", outbox.record_result))
    async with serve() as server:
        _configure(settings, **dict.fromkeys(names, server.port))
        assert _counts(await deliver_webhooks(settings)) == (10, 0, 0, 0)
    assert overlaps == [] and steps == {"choose", "start", "record"}


@sqlite_only
async def test_slow_target_is_cut_off_and_continues_next_time(database, clock, monkeypatch):
    settings, _ = database
    elapsed = [0.0]
    monkeypatch.setattr(webhook_outbox, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))
    await _queue(settings, await _new_rule(settings), count=5)

    async def slow(writer) -> None:
        elapsed[0] += 9  # 1 件に 9 秒かかる。30 秒を過ぎるのは 4 件目の後。
        writer.write(OK)

    async with serve(slow) as server:
        _configure(settings, ops=server.port)
        assert (await deliver_webhooks(settings)).succeeded == 4
        assert (await deliver_webhooks(settings)).succeeded == 1


# --- 送り先ごとの待ちと頻度 ---


async def test_retry_after_delays_the_row_and_the_target(database, clock):
    """429 の間は、同じ送り先のどの行も試みない。ほかの送り先は待たない。自分の間隔より短い値では早めない。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id, "busy", count=3)
    busy = "HTTP/1.1 429 x\r\nRetry-After: {}\r\nContent-Length: 0\r\n\r\n"
    replies = [busy.format(300).encode(), busy.format(5).encode()]

    async def reply(writer) -> None:
        writer.write(replies.pop(0) if replies else OK)

    async with serve(reply) as limited, serve() as server:
        _configure(settings, busy=limited.port, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)
        _, (first, *_) = await _history_and_deliveries(settings)
        assert outbox.as_utc(first.next_attempt_at) == clock[0] + timedelta(seconds=300)
        clock[0] += timedelta(seconds=299)
        await _queue(settings, rule_id, "ops")
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)
        assert (len(limited.requests), len(server.requests)) == (1, 1)
        clock[0] += timedelta(seconds=1)
        assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)
        _, (first, *_) = await _history_and_deliveries(settings)
        assert outbox.as_utc(first.next_attempt_at) == clock[0] + timedelta(seconds=120)
        clock[0] += timedelta(seconds=59)
        assert _counts(await deliver_webhooks(settings)) == (0, 0, 0, 0)
        clock[0] += timedelta(seconds=1)
        assert _counts(await deliver_webhooks(settings)) == (2, 0, 0, 0)


@sqlite_only
async def test_stopped_target_is_tried_once_a_minute(database, clock, caplog):
    """行がたまっていても、10 秒ごとに別の行で試み続けない。待つだけの回は、終わりの行をログに出さない。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=30)
    async with serve(BUSY) as server:
        _configure(settings, ops=server.port)
        with caplog.at_level(logging.INFO):
            for _ in range(30):
                await deliver_webhooks(settings)
                clock[0] += timedelta(seconds=10)
    assert len(server.requests) == 5 and caplog.text.count("webhook delivery complete") == 5


@sqlite_only
async def test_waiting_target_still_ends_what_is_not_sent(database, clock):
    """待ちの間も、期限切れと、設定から消えた名前の行は終わらせる。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id, count=2)
    async with serve(BUSY) as server:
        _configure(settings, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (0, 1, 0, 0)
        await _queue(settings, rule_id, expired=True)
        assert _counts(await deliver_webhooks(settings)) == (0, 0, 1, 0)
        _configure(settings, other=server.port)
        assert _counts(await deliver_webhooks(settings)) == (0, 0, 0, 1)
    assert len(server.requests) == 1


@sqlite_only
async def test_clock_set_back_does_not_extend_the_wait(database, clock):
    settings, _ = database
    await _queue(settings, await _new_rule(settings))
    async with serve() as server:
        _configure(settings, chat="teams", ops=server.port)
        webhook_outbox._holds["ops"] = (clock[0] + timedelta(hours=5), 60)
        webhook_outbox._sent_at["ops"] = [clock[0] + timedelta(hours=5)] * 20
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)


@sqlite_only
@pytest.mark.parametrize("delivered", [True, False], ids=["delivered-meanwhile", "only-looked"])
async def test_old_wait_does_not_come_back_when_the_clock_catches_up(database, clock, delivered):
    """時計を戻して消えた待ちは、時計が追いついても復活しない。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    start = clock[0]
    webhook_outbox._holds["ops"] = (start, 3600)
    clock[0] = start - timedelta(minutes=30)
    async with serve() as server:
        _configure(settings, ops=server.port)
        if delivered:
            await _queue(settings, rule_id)
            assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)
        else:
            assert not webhook_outbox._held("ops")
        clock[0] = start + timedelta(minutes=1)
        await _queue(settings, rule_id)
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)


@sqlite_only
async def test_success_clears_the_wait(database, clock, monkeypatch):
    """送る間に時計が戻っても、届いた送り先の前の待ちを残さない。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id)

    async def reply(writer) -> None:
        webhook_outbox._holds["ops"] = (clock[0], 3600)
        writer.write(OK)

    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)
    assert webhook_outbox._holds == {}


@sqlite_only
@pytest.mark.parametrize(("chat", "gap"), [("json", None), ("slack", 1.0), ("teams", 0.5)])
async def test_posts_are_spaced_by_format(database, clock, monkeypatch, chat, gap):
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=3)
    pauses: list[float] = []

    async def pause(self, seconds: float) -> None:
        assert not self._database.locked()  # 待つ間、ほかの送り先の DB の処理を止めない。
        pauses.append(seconds)
        clock[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(webhook_outbox._Job, "_pause", pause)
    async with serve() as server:
        _configure(settings, chat=chat, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (3, 0, 0, 0)
    assert pauses == ([] if gap is None else [gap, gap])
    assert len(webhook_outbox._sent_at.get("ops", [])) == (0 if gap is None else 3)  # 使わない時刻をためない。


@sqlite_only
async def test_teams_window_leaves_the_rest_for_later(database, clock, monkeypatch):
    """Teams は 5 分で 20 件まで。残りは試行に数えず、枠が空いてから送る。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=25)

    async def pause(self, seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(webhook_outbox._Job, "_pause", pause)
    settings.alert_delivery_batch_size = 100
    start = clock[0]
    replies = [REFUSED, OK] * 10

    async def reply(writer) -> None:
        writer.write(replies.pop(0) if replies else OK)

    async with serve(reply) as server:
        _configure(settings, chat="teams", ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (10, 0, 10, 0)  # 失敗した送信も数える。
        assert [attempts for _, status, attempts in await _statuses(settings) if status == "pending"] == [0] * 5
        clock[0] = start + timedelta(seconds=299)
        assert _counts(await deliver_webhooks(settings)) == (0, 0, 0, 0)
        clock[0] = start + timedelta(seconds=300)  # 最初の 1 件だけが、ちょうど窓から出る。
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)
        clock[0] = start + timedelta(seconds=310)
        assert _counts(await deliver_webhooks(settings)) == (4, 0, 0, 0)


async def test_pause_ends_by_itself():
    async with asyncio.timeout(WAIT_SECONDS):
        assert await webhook_outbox._Job(Settings())._pause(0) is None


@sqlite_only
async def test_error_while_pacing_does_not_stop_the_other_targets(database, clock, monkeypatch):
    settings, _ = database
    rule_id = await _new_rule(settings)
    for name in ("broken", "ops"):
        await _queue(settings, rule_id, name)
    ready = webhook_outbox._Job._ready

    async def fail_for_one(self, name: str) -> bool:
        if name == "broken":
            raise RuntimeError("pace")
        return await ready(self, name)

    monkeypatch.setattr(webhook_outbox._Job, "_ready", fail_for_one)
    async with serve() as server:
        _configure(settings, broken=server.port, ops=server.port)
        assert _counts(await deliver_webhooks(settings)) == (1, 0, 0, 0)


@sqlite_only
async def test_stop_ends_the_pause_between_posts(database, clock, monkeypatch):
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=2)
    monkeypatch.setitem(webhook_outbox._PACES, "slack", webhook_outbox._Pace(1000))
    pausing, pause = asyncio.Event(), webhook_outbox._Job._pause

    async def watched(self, seconds: float) -> None:
        pausing.set()
        await pause(self, seconds)

    monkeypatch.setattr(webhook_outbox._Job, "_pause", watched)
    async with serve() as server:
        _configure(settings, chat="slack", ops=server.port)
        job = asyncio.create_task(deliver_webhooks(settings))
        async with asyncio.timeout(WAIT_SECONDS):
            await pausing.wait()
            job.cancel()
            await asyncio.wait([job])
    assert job.cancelled() and await _statuses(settings) == [("ops", "succeeded", 1), ("ops", "pending", 0)]


# --- 重なり ---


@pytest.mark.parametrize("first", ["mail", "webhook"])
async def test_mail_and_webhook_finishing_together(database, first):
    """先の側が履歴を書いて確定する前に、もう片方の結果が重なる。互いを未完了と読まない。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _enqueue(settings, _pending(rule_id, state="firing"))
    await _queue(settings, rule_id, state="firing", history_id=1)
    await _collect_evidence(settings)
    overlap, first_sending, second_sending = _Overlap(settings), asyncio.Event(), asyncio.Event()

    async def arrive(side: str) -> None:
        async with asyncio.timeout(WAIT_SECONDS):
            if side == first:
                first_sending.set()
                await second_sending.wait()  # どちらの開始も確定している。
                overlap.armed = True
            else:
                second_sending.set()
                await overlap.paused.wait()

    async def mail(*_args, **_kwargs):
        await arrive("mail")
        return _MAIL_SENT

    async def reply(writer) -> None:
        await arrive("webhook")
        writer.write(OK)

    async def run(side: str, job):
        if side == first:
            return await job(settings)
        # 先の側から始める。履歴の「次に送る時刻」は先の側の値になり、その結果で必ず履歴が変わる（書いて止まる）。
        async with asyncio.timeout(WAIT_SECONDS * 2):
            await first_sending.wait()
        return await overlap.other(job(settings))

    jobs = {"mail": deliver_notifications, "webhook": deliver_webhooks}
    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        with overlap, patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=mail)):
            async with asyncio.timeout(60):
                summaries = await asyncio.gather(*(run(side, job) for side, job in jobs.items()))
    assert overlap.paused.is_set() and [_counts(s) for s in summaries] == [(1, 0, 0, 0)] * 2
    (history,), deliveries = await _history_and_deliveries(settings)
    assert (history.delivery_status, history.success, history.channel) == ("succeeded", True, "multiple")
    assert [d.status for d in deliveries] == ["succeeded"] * 2
    assert [len(rows) for rows in await _snapshots_and_captures(settings)] == [1, 1]


@pytest.mark.parametrize("deletion", ["bulk", "single", "rule", "import"])
@pytest.mark.parametrize("stage", ["start", "expired", "overtaken", "result"])
async def test_deletion_during_a_webhook_write_does_not_deadlock(database, caplog, stage, deletion):
    """配送を書くトランザクションの最初の UPDATE の直後に、履歴かルールの削除を重ねる（メールの同じテストの Webhook 版）。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _queue(settings, rule_id, state="firing", expired=stage == "expired")
    if stage == "overtaken":
        await _queue(settings, rule_id, sequence=2, status="succeeded")
    armed, reached = [stage != "result"], asyncio.Event()

    def pause(_conn, _cursor, statement, *_args) -> None:
        if armed[0] and statement.startswith("UPDATE alert_"):
            armed[0] = False
            reached.set()
            await_only(_wait_for_a_blocked_transaction(settings))

    async def reply(writer) -> None:
        armed[0] = stage == "result"
        writer.write(OK)

    async def delete() -> None:
        async with asyncio.timeout(WAIT_SECONDS * 2):
            await reached.wait()
        async with session_scope(settings=settings) as session:
            if deletion == "bulk":
                await bulk_delete_alert_history(AlertHistoryBulkDeleteRequest(ids=[1]), session)
            elif deletion == "single":
                await delete_alert_history(1, session)
            elif deletion == "rule":
                await session.execute(text("DELETE FROM alert_rules"))
            else:
                await import_alert_rules(AlertRulesImportRequest.model_validate({
                    "rules": [{"name": "other", "rule_type": "event_score", "alert_level": "warning"}],
                    "delete_rules_not_in_import": True,
                }), session)

    engine = get_engine(settings=settings).sync_engine
    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        event.listen(engine, "after_cursor_execute", pause)
        try:
            async with asyncio.timeout(30):
                summary, deleted = await asyncio.gather(deliver_webhooks(settings), delete(), return_exceptions=True)
        finally:
            event.remove(engine, "after_cursor_execute", pause)
    assert deleted is None and not isinstance(summary, BaseException), (summary, deleted)
    assert "Webhook delivery failed" not in caplog.text
    if stage != "start":  # 開始の後に消えたら、送る前の確かめで取り消すこともある。
        expected = {"expired": (0, 0, 1, 0), "overtaken": (0, 0, 0, 1), "result": (1, 0, 0, 0)}
        assert _counts(summary) == expected[stage]
    histories, _ = await _history_and_deliveries(settings)
    assert 1 not in [history.id for history in histories] and await _waiting(settings) == []


async def test_snapshot_is_made_once_over_the_retries(database, clock):
    settings, _ = database
    await _queue(settings, await _new_rule(settings), state="firing")
    async with serve(BUSY) as server:
        _configure(settings, ops=server.port)
        for _ in range(2):
            await deliver_webhooks(settings)
            assert len((await _snapshots_and_captures(settings))[0]) == 1
            clock[0] += timedelta(seconds=60)
    assert len(server.requests) == 2


# --- 停止 ---


async def test_stopping_the_app_cancels_the_request_and_keeps_the_row(database, clock, caplog, monkeypatch):
    """停止は、送信中の Webhook を待たない。行は残り、再送の間隔の後に送られる。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=2)
    # 送信の時間切れと停止の待ちを延ばす。取り消さなければ、下の上限まで終わらない。
    monkeypatch.setattr(webhook_channel, "WEBHOOK_TIMEOUT_SECONDS", 1000)
    stopping, stopped = asyncio.Event(), asyncio.Event()

    async def reply(writer) -> None:
        if not stopping.is_set():
            stopping.set()
            await stopped.wait()
        writer.write(OK)

    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        scheduler = scheduler_module.new_scheduler()
        scheduler.add_job(
            scheduler_module.deliver_alert_webhooks, id="deliver_alert_webhooks", kwargs={"settings": settings}
        )
        scheduler.start()
        async with asyncio.timeout(WAIT_SECONDS):
            await stopping.wait()
        async with asyncio.timeout(WAIT_SECONDS):
            await scheduler_module.shutdown_scheduler(
                SimpleNamespace(state=SimpleNamespace(scheduler=scheduler)), timeout=1000
            )
        stopped.set()
        assert not webhook_outbox._running
        # 停止のたびに ERROR とトレースバックを残さない。
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []
        assert await _statuses(settings) == [("ops", "pending", 1), ("ops", "pending", 0)]
        clock[0] += timedelta(seconds=60)
        assert _counts(await deliver_webhooks(settings)) == (2, 0, 0, 0)
    assert await _waiting(settings) == []


async def test_result_is_kept_when_cancelled_after_the_response(database, monkeypatch):
    """応答を受けた後の取り消しでは、結果を書き終えてから止まる（届いた通知を、起動の後にもう一度送らない）。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings), count=2)
    original, jobs = outbox.record_result, []

    async def cancel_then_record(*args):
        jobs[0].cancel()
        await asyncio.sleep(0)
        return await original(*args)

    monkeypatch.setattr(outbox, "record_result", cancel_then_record)
    async with serve() as server:
        _configure(settings, ops=server.port)
        jobs.append(asyncio.create_task(deliver_webhooks(settings)))
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(WAIT_SECONDS):
                await jobs[0]
    assert len(server.requests) == 1
    assert await _statuses(settings) == [("ops", "succeeded", 1), ("ops", "pending", 0)]


async def _assert_nothing_is_left_open(settings, engine) -> None:
    """取り消した処理が、接続・トランザクション・錠を残していない（ほかのジョブが、待たずに書いて確定できる）。"""
    assert engine.pool.checkedout() == 0
    if settings.database_url.startswith("sqlite"):
        # 読み取りの錠が残ると、確定だけが待たされて失敗する。
        connection = sqlite3.connect(engine.url.database, timeout=0, isolation_level=None)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE alert_rules SET name = name")
            connection.execute("COMMIT")
        finally:
            connection.close()
        return
    async with session_scope(settings=settings) as session:
        assert await session.scalar(text(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND backend_type = 'client backend' AND pid <> pg_backend_pid() AND (state LIKE 'idle in transaction%' OR state = 'active')"
        )) == 0


@pytest.mark.parametrize("state", ["firing", "resolved"])
async def test_cancelling_at_any_database_step_leaves_nothing_open(database, clock, monkeypatch, state):
    """DB の処理のどこで停止の取り消しが来ても、錠を残さず、番を取ったスナップショットは作り終え、メールは届く。"""
    settings, engine = database
    rule_id = await _new_rule(settings)
    armed_at, seen, job = [0], [0], []
    loop = asyncio.get_running_loop()

    def step(*_args) -> None:
        seen[0] += 1
        if job and seen[0] == armed_at[0]:
            loop.call_soon(job[0].cancel)  # この処理を DB に渡した後、応答を待つ所に届く。

    execute = aiosqlite.Connection._execute

    async def execute_and_step(self, *args, **kwargs):
        step()
        return await execute(self, *args, **kwargs)

    # SQLite は、接続のスレッドに渡す処理（文・読み取り・確定・取り消し）の全部を段とする。
    monkeypatch.setattr(aiosqlite.Connection, "_execute", execute_and_step)
    events = () if engine.dialect.name == "sqlite" else ("before_cursor_execute", "commit")
    finished_normally, limit = False, 300
    async with serve() as server:
        _configure(settings, ops=server.port)
        for armed_at[0] in range(1, limit):
            await _enqueue(settings, _pending(rule_id, state=state))
            async with session_scope(settings=settings) as session:
                history_id = await session.scalar(select(AlertHistory.id))
            await _queue(settings, rule_id, state=state, history_id=history_id)
            seen[0] = 0
            for name in events:
                event.listen(engine.sync_engine, name, step)
            try:
                job[:] = [asyncio.create_task(deliver_webhooks(settings))]
                async with asyncio.timeout(WAIT_SECONDS * 2):
                    await asyncio.wait(job)
                done = job.pop()
            finally:
                for name in events:
                    event.remove(engine.sync_engine, name, step)
            await _assert_nothing_is_left_open(settings, engine)
            (history,), (_, webhook) = await _history_and_deliveries(settings)
            snapshots, _ = await _snapshots_and_captures(settings)
            made = state == "firing" and history.snapshot_claimed_at is not None
            assert len(snapshots) == int(made), armed_at[0]
            finished_normally = not done.cancelled()
            if finished_normally:
                assert webhook.status == "succeeded"
            with patch.object(EmailChannel, "notify", new=AsyncMock(return_value=_MAIL_SENT)):
                assert _counts(await deliver_notifications(settings)) == (1, 0, 0, 0), armed_at[0]
            async with session_scope(settings=settings) as session:
                await session.execute(text("DELETE FROM alert_history"))
                await session.execute(text("DELETE FROM incident_timeline_manual_snapshots"))
            if finished_normally:
                break
    assert finished_normally and armed_at[0] > 10  # 全部の段を通した。


@sqlite_only
async def test_second_cancel_does_not_wait_for_the_database(database, monkeypatch):
    """停止の待ちの上限（2 回目の取り消し）では、詰まった DB の処理を待たずに出る。処理は取り消さず、続きを送らない。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings))
    _configure(settings, ops=1)
    stuck, freed, start = asyncio.Event(), asyncio.Event(), outbox.start_attempt

    async def slow_start(*args):
        stuck.set()
        await freed.wait()
        return await start(*args)

    monkeypatch.setattr(outbox, "start_attempt", slow_start)
    job = asyncio.create_task(deliver_webhooks(settings))
    async with asyncio.timeout(WAIT_SECONDS):
        await stuck.wait()
        (running,) = webhook_outbox._running
        job.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        assert not job.done() and not running.done()  # 1 回目は、DB の処理を待つ。
        job.cancel()
        await asyncio.wait([job])
        assert job.cancelled() and not running.done()
        freed.set()
        assert _counts(await running) == (0, 0, 0, 0)
    assert await _statuses(settings) == [("ops", "pending", 1)] and not webhook_outbox._running


async def test_stopping_with_mail_in_progress_keeps_the_mail_result(database, clock, monkeypatch):
    """停止のとき、Webhook はすぐ取り消し、同時に送っているメールは結果まで書く（起動の後に二重に送らない）。"""
    settings, _ = database
    rule_id = await _new_rule(settings)
    await _enqueue(settings, _pending(rule_id))
    await _queue(settings, rule_id)
    monkeypatch.setattr(webhook_channel, "WEBHOOK_TIMEOUT_SECONDS", 1000)
    mail_started, webhook_started, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def mail(*_args, **_kwargs):
        mail_started.set()
        async with asyncio.timeout(WAIT_SECONDS):
            await webhook_started.wait()
            while webhook_outbox._running:  # Webhook が先に止まる。
                await asyncio.sleep(0.01)
        return _MAIL_SENT

    async def reply(_writer) -> None:
        webhook_started.set()
        await stopped.wait()

    async with serve(reply) as server:
        _configure(settings, ops=server.port)
        scheduler = scheduler_module.new_scheduler()
        for job in (scheduler_module.deliver_alert_notifications, scheduler_module.deliver_alert_webhooks):
            scheduler.add_job(job, id=job.__name__, kwargs={"settings": settings})
        with patch.object(EmailChannel, "notify", new=AsyncMock(side_effect=mail)):
            scheduler.start()
            async with asyncio.timeout(WAIT_SECONDS * 2):
                await mail_started.wait()
                await webhook_started.wait()
                await scheduler_module.shutdown_scheduler(
                    SimpleNamespace(state=SimpleNamespace(scheduler=scheduler)), timeout=1000
                )
        stopped.set()
    assert await _statuses(settings) == [("email", "succeeded", 1), ("ops", "pending", 1)]


@sqlite_only
async def test_response_is_kept_when_cancelled_while_closing(database, monkeypatch):
    """応答のヘッダーを受けた後、接続を閉じる所で取り消されても、届いたことを残す。"""
    settings, _ = database
    await _queue(settings, await _new_rule(settings))
    closing = asyncio.Event()

    async def hang(_response) -> None:
        closing.set()
        await asyncio.sleep(WAIT_SECONDS * 4)

    monkeypatch.setattr(httpx.Response, "aclose", hang)
    async with serve() as server:
        _configure(settings, ops=server.port)
        job = asyncio.create_task(deliver_webhooks(settings))
        async with asyncio.timeout(WAIT_SECONDS):
            await closing.wait()
            job.cancel()
            await asyncio.wait([job])
    assert job.cancelled() and await _statuses(settings) == [("ops", "succeeded", 1)]


async def test_job_is_registered_apart_from_mail():
    scheduler = scheduler_module.setup_scheduler(SimpleNamespace(state=SimpleNamespace()), Settings())
    try:
        job = scheduler.get_job("deliver_alert_webhooks")
        assert (job.max_instances, job.coalesce, job.trigger.interval.total_seconds()) == (1, True, 10)
    finally:
        scheduler.shutdown(wait=False)


def test_stop_limits_are_not_longer_than_before():
    assert webhook_channel.WEBHOOK_TIMEOUT_SECONDS == 10 and webhook_outbox.COLUMN_SECONDS == 30
    assert scheduler_module.SCHEDULER_SHUTDOWN_TIMEOUT + scheduler_module._CANCEL_GRACE_SECONDS == 15
