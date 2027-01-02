"""通知先ごとの配送（Issue #576 の PR E3b。計画書 2.5 の「ルールごとの通知先」と 2.6 の筋書き）。

評価・手動の解消から、メールと Webhook の配送のジョブ、手元の受け側まで通す。メールは送信の関数を差し替え、Webhook は
手元のサーバーで受ける。手元のほかへの接続は ``local_network_only`` が塞ぐ。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が
専用のテスト DB を指すときだけ流す（自分のスキーマを作って消す）。
"""

# ruff: noqa: F811

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from unittest.mock import patch

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, event, func, select, text, update

from tests.services.alerting.test_event_pattern_grouping_eval import _A, _B, _C1, _D, World, _opened, _world
from tests.services.alerting.test_outbox_database import (
    _enqueue,
    _history_and_deliveries,
    _pending,
    _sample,
    _wait_for_a_blocked_transaction,
)
from tests.services.alerting.test_webhook_channel import NAME, OK, local_network_only, resolved, serve  # noqa: F401
from tests.services.alerting.test_webhook_outbox import (
    BUSY,
    CANARY,
    clock,  # noqa: F401
    database,  # noqa: F401
    forget_targets,  # noqa: F401
    sqlite_only,
)
from tests.services.test_event_pattern_catalog import EXTRA_TYPE, LONG
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertRule,
    AlertState,
    EventEntity,
    EventRecord,
    IncidentTimelineManualSnapshot,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import alert_eval_event_pattern
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import NotificationDeliveryOutcome
from vcenter_event_assistant.services.alerting.notification.email_channel import EmailChannel
from vcenter_event_assistant.services.alerting.notification_outbox import deliver_notifications
from vcenter_event_assistant.services.alerting.webhook_outbox import deliver_webhooks
from vcenter_event_assistant.services.baseline.dirty import mark_dirty_hours
from vcenter_event_assistant.services.baseline.rollup import run_rollup
from vcenter_event_assistant.services.dashboard_attention import latest_fired_history_id
from vcenter_event_assistant.services.event_patterns import catalog
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS

pytestmark = pytest.mark.needs_loopback

BOTH = ["email", "webhook:ops"]
KIND = "x.y"
# (状態, 理由, 鍵の真ん中)
Post = tuple[str, str | None, str]


class Inbox:
    """メールと Webhook の受け側。``deliver()`` は、前の回の後に届いたものを返す。"""

    def __init__(self, settings, servers: dict) -> None:
        self.settings, self.servers = settings, servers
        self.replies: dict[str, bytes] = {}
        self.bodies: dict[str, list[dict]] = {name: [] for name in servers}

    def configure(self, *names: str, **values) -> None:
        """``ALERT_WEBHOOKS`` に、``names`` の送り先だけを書く。"""
        self.settings.alert_webhook_allow_loopback = True
        self.settings.alert_webhooks = SecretStr(json.dumps([
            {"name": name, "url": f"http://{NAME}:{self.servers[name].port}/{CANARY}", "include_details": True, **values}
            for name in names
        ]))

    async def deliver(self) -> tuple[list[str], dict[str, list[Post]]]:
        mails: list[str] = []

        async def notify(_self, _rule, state, *_args, **_kwargs) -> NotificationDeliveryOutcome:
            mails.append(state.state)
            return NotificationDeliveryOutcome("email", True)

        with patch.object(EmailChannel, "notify", new=notify):
            await deliver_notifications(self.settings)
        await deliver_webhooks(self.settings)
        posts: dict[str, list[Post]] = {}
        for name, server in self.servers.items():
            fresh = [json.loads(body) for _, _, body in server.requests]
            server.requests.clear()
            self.bodies[name] += fresh
            if fresh:
                posts[name] = [(b["event"], b["reason"], _middle(b.get("context_key", ""))) for b in fresh]
        return mails, posts


def _middle(key: str) -> str:
    return key.split(":")[1] if key.endswith(":pdl") else key


@asynccontextmanager
async def _inbox(settings, *names: str) -> AsyncIterator[Inbox]:
    async with AsyncExitStack() as stack:
        servers: dict = {}
        inbox = Inbox(settings, servers)
        for name in names:
            async def reply(writer, name=name) -> None:
                writer.write(inbox.replies.get(name, OK))
                await writer.drain()

            servers[name] = await stack.enter_async_context(serve(reply))
            inbox.bodies[name] = []
        inbox.configure(*names)
        yield inbox


@pytest.fixture
async def inbox(database):
    async with _inbox(database[0], "ops") as inbox:
        yield inbox


async def _rule(settings, targets: list[str] | None, *, rule_type: str = "event_score", **config) -> tuple[int, object]:
    async with session_scope(settings=settings) as session:
        vcenter = VCenter(name="vc01", host="vc", username="u", password="p")
        rule = AlertRule(name="規則", rule_type=rule_type, config=config or {"threshold": 60}, notify_targets=targets)
        session.add_all([vcenter, rule])
        await session.flush()
        return rule.id, vcenter.id


_vmware_keys = iter(range(1, 1_000_000))


async def _event(settings, vcenter_id, *, ago: float = 1, kind: str = KIND, moid: str | None = None) -> None:
    async with session_scope(settings=settings) as session:
        session.add(EventRecord(
            vcenter_id=vcenter_id, vmware_key=next(_vmware_keys), occurred_at=outbox.utc_now() - timedelta(minutes=ago),
            event_type=kind, message="本文", notable_score=90, entity_moid=moid, entity_name=moid and "esx01",
        ))


async def _set_targets(settings, targets: list[str] | None) -> None:
    async with session_scope(settings=settings) as session:
        await session.execute(update(AlertRule).values(notify_targets=targets))


async def _evaluate(settings) -> int:
    return (await AlertEvaluator(settings).evaluate_all()).firings


async def _resolve(settings, rule_id: int, key: str = KIND) -> None:
    await AlertEvaluator(settings).resolve_event_alert_manually(rule_id, key)


async def _open(settings) -> dict[str, tuple[str, list[str] | None]]:
    async with session_scope(settings=settings) as session:
        rows = await session.scalars(select(AlertState).order_by(AlertState.id))
        return {_middle(row.context_key): (row.state, row.open_targets) for row in rows}


async def _snapshots(settings) -> int:
    async with session_scope(settings=settings) as session:
        return await session.scalar(select(func.count()).select_from(IncidentTimelineManualSnapshot))


async def _history(settings) -> list[tuple[str, str | None, str, str | None]]:
    histories, _ = await _history_and_deliveries(settings)
    return [(h.state, h.notify_reason, h.delivery_status, h.error_message) for h in histories]


# --- 登録から届くまで ---


async def test_firing_and_manual_resolution_reach_both(database, inbox) -> None:
    settings, _ = database
    rule_id, vcenter_id = await _rule(settings, BOTH)
    await _event(settings, vcenter_id)
    assert await _evaluate(settings) == 1
    histories, deliveries = await _history_and_deliveries(settings)
    assert [(h.channel, h.delivery_status, h.success, h.snapshot_claimed_at) for h in histories] == [
        ("multiple", "pending", None, None),
    ]
    assert [(d.channel, d.destination, d.status, d.sequence) for d in deliveries] == [
        ("email", "email", "pending", 1), ("webhook", "ops", "pending", 1),
    ]
    assert await _open(settings) == {KIND: ("firing", ["email", "ops"])}
    assert await inbox.deliver() == (["firing"], {"ops": [("firing", None, KIND)]})
    assert await _snapshots(settings) == 1  # 2 つの配送でも 1 つだけ
    await _resolve(settings, rule_id)
    assert await inbox.deliver() == (["resolved"], {"ops": [("resolved", "manual", KIND)]})
    assert await _open(settings) == {KIND: ("resolved", [])}
    first, second = inbox.bodies["ops"]
    assert first["alert_uid"] == second["alert_uid"] is not None and (first["sequence"], second["sequence"]) == (1, 2)
    assert "Notable event detected: 本文" in first["text"] and first["subject"].startswith("[FIRING][warning] 規則")
    assert [row[2] for row in await _history(settings)] == ["succeeded", "succeeded"]
    assert await _snapshots(settings) == 1


async def test_webhook_arrives_without_smtp(database, inbox) -> None:
    settings, _ = database
    settings.smtp_host = None
    _, vcenter_id = await _rule(settings, BOTH)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    assert await _snapshots(settings) == 0  # 送信待ちが残るので、試行の開始で作る
    assert await inbox.deliver() == ([], {"ops": [("firing", None, KIND)]})
    assert await _snapshots(settings) == 1
    _, deliveries = await _history_and_deliveries(settings)
    assert [(d.destination, d.status) for d in deliveries] == [("email", "skipped"), ("ops", "succeeded")]


async def test_broken_mail_header_fails_only_the_mail(database, inbox) -> None:
    settings, _ = database
    settings.alert_email_from = "a@example.com\nBcc: b@example.com"
    _, vcenter_id = await _rule(settings, BOTH)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    assert await inbox.deliver() == ([], {"ops": [("firing", None, KIND)]})
    (history,), (mail, hook) = await _history_and_deliveries(settings)
    assert (mail.status, hook.status, history.delivery_status, history.success) == ("failed", "succeeded", "failed", False)
    assert history.error_message.startswith("email: notification rendering failed: ")


@sqlite_only
async def test_broken_template_fails_every_delivery(database, inbox, monkeypatch) -> None:
    settings, _ = database

    def broken(*_args):
        raise ValueError("broken template")

    monkeypatch.setattr(outbox.NotificationRenderer, "render", broken)
    _, vcenter_id = await _rule(settings, BOTH)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    assert await inbox.deliver() == ([], {})
    assert await _history(settings) == [(
        "firing", None, "failed",
        "email: notification rendering failed: broken template\nops: notification rendering failed: broken template",
    )]


@sqlite_only
async def test_broken_webhook_body_fails_only_that_target(database, monkeypatch, caplog) -> None:
    settings, _ = database
    original = outbox.build_webhook_body

    def build(pending, **values):
        if values["format"] == "slack":
            raise ValueError("exception-text-9e1b")
        return original(pending, **values)

    monkeypatch.setattr(outbox, "build_webhook_body", build)
    async with _inbox(settings, "ops", "chat") as inbox:
        items = json.loads(settings.alert_webhooks.get_secret_value())
        items[1]["format"] = "slack"
        settings.alert_webhooks = SecretStr(json.dumps(items))
        _, vcenter_id = await _rule(settings, ["email", "webhook:chat", "webhook:ops"])
        await _event(settings, vcenter_id)
        await _evaluate(settings)
        assert await inbox.deliver() == (["firing"], {"ops": [("firing", None, KIND)]})
    _, deliveries = await _history_and_deliveries(settings)
    assert [(d.destination, d.status) for d in deliveries] == [
        ("email", "succeeded"), ("chat", "failed"), ("ops", "succeeded"),
    ]
    # 例外の文は、履歴にもログにも書かない
    assert "9e1b" not in deliveries[1].error_message and "9e1b" not in caplog.text
    assert "error=ValueError" in caplog.text


@pytest.mark.parametrize("broken", ["template", "body"])
@pytest.mark.parametrize(("targets", "count"), [(BOTH, 1), (["webhook:ops"], 0), (["email"], 1)])
async def test_snapshot_is_kept_when_nothing_is_left_to_send(
    database, inbox, monkeypatch, broken, targets, count,
) -> None:
    """未送信（SMTP 未設定）のほかの配送が登録で失敗しても、スナップショットは 1 件作る。全部が失敗なら作らない（メールと同じ）。"""
    settings, _ = database
    settings.smtp_host = None

    def fail(*_args, **_values):
        raise ValueError("broken")

    if broken == "template":
        monkeypatch.setattr(outbox.NotificationRenderer, "render", fail)
    else:
        monkeypatch.setattr(outbox, "build_webhook_body", fail)
    _, vcenter_id = await _rule(settings, targets)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    assert await inbox.deliver() == ([], {})
    (history,), _ = await _history_and_deliveries(settings)
    assert (await _snapshots(settings), history.snapshot_claimed_at is not None) == (count, count == 1)


@sqlite_only
async def test_mail_only_rule_makes_no_snapshot_when_rendering_fails(database, inbox, monkeypatch) -> None:
    """配送の表を足す前からの動き。"""
    settings, _ = database

    def fail(*_args):
        raise ValueError("broken")

    monkeypatch.setattr(outbox.NotificationRenderer, "render", fail)
    _, vcenter_id = await _rule(settings, None)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    assert await inbox.deliver() == ([], {}) and await _snapshots(settings) == 0


async def test_one_side_fails_and_the_other_arrives(database, inbox, clock) -> None:
    settings, _ = database
    _, vcenter_id = await _rule(settings, BOTH)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    inbox.replies["ops"] = BUSY
    assert (await inbox.deliver())[0] == ["firing"]
    assert await _history(settings) == [("firing", None, "retrying", "ops: HTTP 500")]
    inbox.replies.clear()
    clock[0] += timedelta(seconds=60)
    assert await inbox.deliver() == ([], {"ops": [("firing", None, KIND)]})
    assert await _history(settings) == [("firing", None, "succeeded", None)]


@pytest.mark.parametrize("targets", [["email", "webhook:gone"], ["webhook:gone"]], ids=["with-mail", "alone"])
async def test_name_missing_from_the_settings_is_skipped_with_its_name(database, inbox, targets) -> None:
    """メールへ切り替えない。送る先が残らなければ、スナップショットは登録のときに作る。"""
    settings, _ = database
    rule_id, vcenter_id = await _rule(settings, targets)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    with_mail = "email" in targets
    assert await _snapshots(settings) == (0 if with_mail else 1)
    assert await _open(settings) == {KIND: ("firing", ["email"] if with_mail else [])}
    assert await inbox.deliver() == (["firing"] if with_mail else [], {})
    _, deliveries = await _history_and_deliveries(settings)
    assert (deliveries[-1].destination, deliveries[-1].status) == ("gone", "skipped")
    assert "gone" in deliveries[-1].error_message
    await _resolve(settings, rule_id)
    assert await inbox.deliver() == (["resolved"] if with_mail else [], {})
    assert (await _history(settings))[-1][1] == (None if with_mail else "not_opened")
    assert await _snapshots(settings) == 1


async def test_empty_targets_keep_the_history_and_the_snapshot(database, inbox) -> None:
    """利用者の決定（2026-12-27）: 何も送らないが、発火時の自動のスナップショットは作る。"""
    settings, _ = database
    rule_id, vcenter_id = await _rule(settings, [])
    await _event(settings, vcenter_id)
    assert await _evaluate(settings) == 1
    (history,), deliveries = await _history_and_deliveries(settings)
    assert deliveries == []
    assert (history.channel, history.delivery_status, history.success, history.notify_reason) == ("none", "skipped", None, None)
    assert "通知先" in history.error_message  # 画面が「SMTP 未設定」と出さないように、理由を書く
    assert history.snapshot_claimed_at is not None and await _snapshots(settings) == 1
    assert await _open(settings) == {KIND: ("firing", [])}
    await _resolve(settings, rule_id)
    assert await inbox.deliver() == ([], {})
    assert [row[:3] for row in await _history(settings)] == [("firing", None, "skipped"), ("resolved", "not_opened", "skipped")]
    assert await _snapshots(settings) == 1


async def test_webhook_only_rule_never_mails(database, inbox) -> None:
    settings, _ = database
    rule_id, vcenter_id = await _rule(settings, ["webhook:ops"])
    async with session_scope(settings=settings) as session:  # NULL の残った、解消済みの行（手で入れた行）
        session.add(AlertState(
            rule_id=rule_id, state="resolved", context_key=KIND, fired_at=outbox.utc_now() - timedelta(hours=2),
        ))
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    assert await _open(settings) == {KIND: ("firing", ["ops"])}
    assert await inbox.deliver() == ([], {"ops": [("firing", None, KIND)]})
    await _resolve(settings, rule_id)
    assert await inbox.deliver() == ([], {"ops": [("resolved", "manual", KIND)]})


@sqlite_only
async def test_default_body_hides_the_target_and_mock_mode_sends_nothing(database, inbox, caplog) -> None:
    settings, _ = database
    inbox.configure("ops", include_details=False)
    _, vcenter_id = await _rule(settings, BOTH, threshold=60, key_by="entity")
    await _event(settings, vcenter_id, moid="host-1")
    await _evaluate(settings)
    await inbox.deliver()
    (body,) = inbox.bodies["ops"]
    assert body["subject"] == "[FIRING] 規則" and not {"resource", "vcenter", "text", "context_key"} & body.keys()
    settings.mock_mode = True
    await _event(settings, vcenter_id, moid="host-2")
    await _evaluate(settings)
    assert (await inbox.deliver())[1] == {}
    _, deliveries = await _history_and_deliveries(settings)
    assert [(d.destination, d.is_mock) for d in deliveries[2:]] == [("email", True), ("ops", True)]


@sqlite_only
async def test_details_name_the_target_and_the_vcenter(database, inbox) -> None:
    settings, _ = database
    _, vcenter_id = await _rule(settings, ["webhook:ops"], threshold=60, key_by="entity")
    await _event(settings, vcenter_id, moid="host-1")
    await _evaluate(settings)
    await inbox.deliver()
    (body,) = inbox.bodies["ops"]
    assert body["resource"] == "esx01（vc01）" and body["vcenter"] == {"id": str(vcenter_id), "name": "vc01"}


async def test_history_row_is_updated_only_when_a_body_fails_while_registering(database, inbox, monkeypatch) -> None:
    """ふつうは 0 回、Webhook の本文の失敗で 1 回。2 回 UPDATE すると、PostgreSQL ではルールの行の錠を取り、ルールの削除とデッドロックする（E1b）。"""
    settings, engine = database
    rule_id, _ = await _rule(settings, BOTH)
    updates: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:
        if statement.startswith("UPDATE alert_history"):
            updates.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    cases = {
        "both": {"targets": ("email", "ops")}, "gone": {"targets": ("email", "gone")}, "none": {"targets": ()},
        "only gone": {"targets": ("gone",)}, "moved": {"targets": ("ops",), "notify_reason": "webhook_only"},
    }
    try:
        for name, values in cases.items():
            updates.clear()
            await _enqueue(settings, _pending(rule_id, key=name, state="firing", **values))
            assert updates == [], name

        def fail(*_args, **_values):
            raise ValueError("broken")

        monkeypatch.setattr(outbox, "build_webhook_body", fail)
        for smtp_host in (settings.smtp_host, None):  # None では、スナップショットの印も同じ UPDATE に入る
            settings.smtp_host = smtp_host
            updates.clear()
            await _enqueue(settings, _pending(rule_id, key=f"body-{smtp_host}", state="firing", targets=("email", "ops")))
            assert len(updates) == 1, (smtp_host, updates)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


async def test_rule_deletion_waits_for_a_registration(database, inbox) -> None:
    """2 つの配送を登録している最中にルールを消しても、デッドロックせず、消える。"""
    settings, engine = database
    if engine.dialect.name != "postgresql":
        pytest.skip("SQLite は書き手が 1 つで、行の錠が無い")
    rule_id, _ = await _rule(settings, BOTH)

    async def remove() -> None:
        async with session_scope(settings=settings) as session:
            await session.execute(delete(AlertRule).where(AlertRule.id == rule_id))

    async with asyncio.timeout(30):
        async with session_scope(settings=settings) as session:
            await outbox.enqueue_notification(
                session, settings, _pending(rule_id, state="firing", targets=("email", "ops", "gone")),
            )
            await session.flush()
            removing = asyncio.create_task(remove())
            await _wait_for_a_blocked_transaction(settings)
        await removing
    assert await _history_and_deliveries(settings) == ([], [])


# --- 回復と stale を送る先 ---


async def test_scenario_g_recovery_follows_the_targets_told_of_the_firing(database, inbox) -> None:
    settings, _ = database
    _, vcenter_id = await _rule(settings, None, rule_type="metric_threshold", metric_key="cpu", threshold=90)
    steps = [
        (95, (["firing"], {})), ("ops", None), (None, (["stale"], {})),
        # stale から戻る発火は普通の通知なので、今の通知先へ送り、開いている先に足す。
        (96, ([], {"ops": ["firing"]})), (10, (["resolved"], {"ops": ["resolved"]})),
        (97, ([], {"ops": ["firing"]})), (None, ([], {"ops": ["stale"]})), ("mail", None),
        (11, ([], {"ops": ["resolved"]})),
    ]
    for value, expected in steps:
        if expected is None:
            await _set_targets(settings, ["webhook:ops"] if value == "ops" else ["email"])
            continue
        await _sample(settings, vcenter_id, value)
        await _evaluate(settings)
        mails, posts = await inbox.deliver()
        assert (mails, {name: [state for state, *_ in rows] for name, rows in posts.items()}) == expected, value
    assert [body["reason"] for body in inbox.bodies["ops"]] == [None, "recovered", None, None, "recovered"]
    assert [body["sequence"] for body in inbox.bodies["ops"]] == [3, 4, 5, 6, 7]


async def test_scenario_e_renamed_webhook(database) -> None:
    settings, _ = database
    async with _inbox(settings, "ops", "ops2") as inbox:
        inbox.configure("ops")
        rule_id, vcenter_id = await _rule(settings, BOTH, threshold=60, key_by="entity", cooldown_minutes=1)
        await _event(settings, vcenter_id, ago=50, moid="host-1")
        await _evaluate(settings)
        assert (await inbox.deliver())[1] == {"ops": [("firing", None, f"{vcenter_id}:host-1:{KIND}")]}
        key = f"{vcenter_id}:host-1:{KIND}"
        inbox.configure("ops2")
        await _resolve(settings, rule_id, key)
        assert await inbox.deliver() == (["resolved"], {})
        _, deliveries = await _history_and_deliveries(settings)
        assert (deliveries[-1].destination, deliveries[-1].status) == ("ops", "skipped") and "ops" in deliveries[-1].error_message
        assert await _open(settings) == {key: ("resolved", [])}
        async with session_scope(settings=settings) as session:
            await session.execute(update(AlertState).values(last_notified_at=outbox.utc_now() - timedelta(hours=1)))
        await _event(settings, vcenter_id, moid="host-1")
        await _evaluate(settings)
        assert await inbox.deliver() == (["firing"], {})
        assert await _open(settings) == {key: ("firing", ["email"])}
        before = len(await _history(settings))
        async with session_scope(settings=settings) as session:
            await session.execute(delete(EventRecord))
        await _evaluate(settings)
        assert await _open(settings) == {key: ("resolved", ["email"])}
        assert (await inbox.deliver(), len(await _history(settings))) == (([], {}), before)


async def test_silently_closed_then_refired_in_the_interval(database, inbox) -> None:
    """自動の解消は Webhook にだけ伝える。間隔の中の再発火を手で解消すると、発火を受け取ったままのメールに届く。"""
    settings, _ = database
    rule_id, vcenter_id = await _rule(settings, BOTH, threshold=60, key_by="entity", cooldown_minutes=600)
    key = f"{vcenter_id}:host-1:{KIND}"
    await _event(settings, vcenter_id, ago=5, moid="host-1")
    await _evaluate(settings)
    await inbox.deliver()
    async with session_scope(settings=settings) as session:
        await session.execute(delete(EventRecord))
    await _evaluate(settings)
    assert await inbox.deliver() == ([], {"ops": [("resolved", "quiet", key)]})
    assert await _open(settings) == {key: ("resolved", ["email"])}
    body = inbox.bodies["ops"][-1]
    assert body["resource"] == "esx01（vc01）" and KIND in body["text"]
    await _event(settings, vcenter_id, moid="host-1")
    await _evaluate(settings)
    assert await inbox.deliver() == ([], {})
    await _resolve(settings, rule_id, key)
    assert await inbox.deliver() == (["resolved"], {})
    assert [row[1] for row in await _history(settings)] == [None, "webhook_only", "cooldown", None]


async def test_switching_the_key_closes_the_old_rows_as_out_of_scope(database, inbox) -> None:
    settings, _ = database
    _, vcenter_id = await _rule(settings, BOTH)
    await _event(settings, vcenter_id, moid="host-1")
    await _evaluate(settings)
    await inbox.deliver()
    key = f"{vcenter_id}:host-1:{KIND}"
    for key_by, closed, opened in (("entity", KIND, key), ("event_type", key, KIND)):
        async with session_scope(settings=settings) as session:
            (await session.scalars(select(AlertRule))).one().config = {"threshold": 60, "key_by": key_by}
            await session.execute(update(AlertState).values(last_notified_at=None))
        await _event(settings, vcenter_id, ago=0, moid="host-1")
        await _evaluate(settings)
        mails, posts = await inbox.deliver()
        assert mails == ["firing"]
        assert posts == {"ops": [("resolved", "out_of_scope", closed), ("firing", None, opened)]}


async def test_retried_firing_is_dropped_after_the_recovery_arrived(database, inbox, clock) -> None:
    settings, _ = database
    rule_id, vcenter_id = await _rule(settings, ["webhook:ops"])
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    inbox.replies["ops"] = BUSY
    for _ in range(2):  # 2 回失敗し、次の試行は 120 秒後
        await inbox.deliver()
        clock[0] += timedelta(seconds=60)
    await _resolve(settings, rule_id)
    inbox.replies.clear()
    assert await inbox.deliver() == ([], {"ops": [("resolved", "manual", KIND)]})
    clock[0] += timedelta(seconds=60)
    assert await inbox.deliver() == ([], {})
    (status, error) = (await _history(settings))[0][2:]
    assert status == "skipped" and "追い越された" in error


# --- 障害パターン: 鍵の移動と、通知なしの解消 ---


async def _pattern_world(settings, targets: list[str] | None = BOTH, **config) -> World:
    settings.alert_event_eval_lookback_hours = 1
    world = await _world(settings, **config)
    await _set_targets(settings, targets)
    return world


async def _last_news(settings) -> int | None:
    async with session_scope(settings=settings) as session:
        return await latest_fired_history_id(session)


async def test_scenario_f1_hosts_join_a_group(database, inbox) -> None:
    """(f-1) と (5)。新しい鍵の発火を先に、古い鍵の解消を後に、Webhook にだけ送る。新着にもスナップショットにもしない。"""
    settings, _ = database
    world = await _pattern_world(settings)
    for host in (_A, _B):
        await world.pdl(host, 10)
    assert await world.evaluate() == 2
    assert await inbox.deliver() == (["firing"] * 2, {"ops": [("firing", None, _A), ("firing", None, _B)]})
    news, snapshots = await _last_news(settings), await _snapshots(settings)
    await world.configure(grouping="shared")
    assert await world.evaluate() == 0
    assert await inbox.deliver() == ([], {"ops": [
        ("firing", "moved", _C1), ("resolved", "moved", _A), ("resolved", "moved", _B),
    ]})
    assert "クラスタ cl-01" in inbox.bodies["ops"][2]["resource"] and "esx-100" in inbox.bodies["ops"][3]["text"]
    assert await _opened(world) == {_A: ("resolved", []), _B: ("resolved", []), _C1: ("firing", ["email", "ops"])}
    assert (await _last_news(settings), await _snapshots(settings)) == (news, snapshots)
    assert {row[1] for row in (await _history(settings))[2:]} == {"webhook_only"}
    assert await world.evaluate() == 0 and await inbox.deliver() == ([], {})  # 変わらない評価では何も出ない
    await world.resolve(_C1)
    assert await inbox.deliver() == (["resolved"], {"ops": [("resolved", "manual", _C1)]})


async def test_quiet_resolution_names_an_added_pattern(database, inbox, monkeypatch) -> None:
    """検知が範囲から出て解消した知らせの本文に、定義の入口に足した定義の題が入る（Issue #575 の PR B1）。"""
    settings, _ = database
    monkeypatch.setattr(catalog, "BUILTIN_PATTERNS", (*BUILTIN_PATTERNS, LONG))
    world = await _pattern_world(settings, pattern_ids=[LONG.id])
    async with session_scope(settings=settings) as session:
        session.add_all(
            EventRecord(
                vcenter_id=world.vid, vmware_key=next(_vmware_keys), occurred_at=world.at(minutes),
                event_type=EXTRA_TYPE, message="本文",
                entities=[EventEntity(
                    vcenter_id=world.vid, role="host", position=0, is_primary=True,
                    entity_moid=_A, entity_name="esx-100", entity_type="HostSystem",
                )],
            )
            for minutes in (40, 20)
        )
    key = world.key(_A, LONG.id)
    assert await world.evaluate() == 1
    assert await inbox.deliver() == (["firing"], {"ops": [("firing", None, key)]})
    async with session_scope(settings=settings) as session:
        for event_row in await session.scalars(select(EventRecord)):
            event_row.occurred_at -= timedelta(hours=2)
    assert await world.evaluate() == 0
    assert await inbox.deliver() == ([], {"ops": [("resolved", "quiet", key)]})
    assert f"パターン: {LONG.title}\n" in inbox.bodies["ops"][-1]["text"]


async def test_scenario_f2_one_host_leaves_the_group(database, inbox) -> None:
    settings, _ = database
    world = await _pattern_world(settings, grouping="shared")
    for host in (_A, _B, _D):
        await world.pdl(host, 10)
    await world.evaluate()
    assert await inbox.deliver() == (["firing"], {"ops": [("firing", None, _C1)]})
    await world.move_hosts("domain-c2", _A)
    assert await world.evaluate() == 0
    assert await inbox.deliver() == ([], {"ops": [("firing", "moved", _A)]})
    assert await _opened(world) == {_A: ("firing", ["email", "ops"]), _C1: ("firing", ["email", "ops"])}
    for middle in (_A, _C1):
        await world.resolve(middle)
        assert await inbox.deliver() == (["resolved"], {"ops": [("resolved", "manual", middle)]})
    assert await _opened(world) == {_A: ("resolved", []), _C1: ("resolved", [])}


async def test_scenario_f3_a_group_of_two_splits(database, inbox) -> None:
    settings, _ = database
    world = await _pattern_world(settings, grouping="shared")
    for host in (_A, _B):
        await world.pdl(host, 10)
    await world.evaluate()
    await inbox.deliver()
    await world.move_hosts("domain-c2", _A)
    await world.evaluate()
    mails, posts = await inbox.deliver()
    assert mails == [] and sorted(posts["ops"][:2]) == [("firing", "moved", _A), ("firing", "moved", _B)]
    assert posts["ops"][2:] == [("resolved", "moved", _C1)]
    for middle in (_A, _B):
        await world.resolve(middle)
        assert await inbox.deliver() == (["resolved"], {"ops": [("resolved", "manual", middle)]})
    assert {opened for _, opened in map(lambda row: (row[0], tuple(row[1])), (await _opened(world)).values())} == {()}


@pytest.mark.parametrize("case", ["renotified", "one quiet", "all quiet"])
async def test_returning_to_host_keys_while_something_else_changes(database, inbox, case) -> None:
    """まとめるルールをホストごとに戻す評価で、同じ行を再通知するか、窓から消えて解消する。

    1 つの行について、同じ Webhook に 2 件送らない。発火を知らない鍵の解消も送らない。
    """
    settings, _ = database
    world = await _pattern_world(settings, grouping="shared")
    for host in (_A, _B):
        await world.pdl(host, 10)
    await world.evaluate()
    await inbox.deliver()
    await world.configure(grouping="host")
    if case == "renotified":
        await world.cooldown_passes()
        await world.pdl(_A, 1)
        expected = (["firing"], [("firing", None, _A), ("firing", "moved", _B), ("resolved", "moved", _C1)])
    elif case == "one quiet":
        await world.drop_events(_A)
        expected = ([], [("firing", "moved", _B), ("resolved", "moved", _C1)])
    else:
        await world.drop_events(_A, _B)
        expected = ([], [("resolved", "quiet", _C1)])  # 続く行が無いので、「まとめ先が変わった」とは伝えない
    await world.evaluate()
    mails, posts = await inbox.deliver()
    assert (mails, posts["ops"]) == expected
    opened = await _opened(world)
    assert opened[_C1] == ("resolved", [])
    gone = {"renotified": (), "one quiet": (_A,), "all quiet": (_A, _B)}[case]
    assert {m: opened[m] for m in (_A, _B)} == {
        m: ("resolved", ["email"]) if m in gone else ("firing", ["email", "ops"]) for m in (_A, _B)
    }


@pytest.mark.parametrize("grouping", ["host", "shared"])
@pytest.mark.parametrize("reason", ["quiet", "out_of_scope"])
async def test_pattern_closes_silently_with_its_reason(database, inbox, grouping, reason) -> None:
    settings, _ = database
    world = await _pattern_world(settings, grouping=grouping)
    await world.pdl(_A, 10)
    await world.evaluate()
    await inbox.deliver()
    if reason == "quiet":
        await world.drop_events(_A)
    else:
        await world.configure(grouping=grouping, pattern_ids=["apd"])
    await world.evaluate()
    assert await inbox.deliver() == ([], {"ops": [("resolved", reason, _A)]})
    assert await _opened(world) == {_A: ("resolved", ["email"])}


@pytest.mark.parametrize("targets", [None, ["webhook:ops"]], ids=["mail-only", "webhook-only"])
async def test_moving_opens_only_what_was_told(database, inbox, targets) -> None:
    """メールだけのルールの移動は Webhook に何も送らず、Webhook だけのルールの移動は ``email`` を足さない。"""
    settings, _ = database
    world = await _pattern_world(settings, targets)
    for host in (_A, _B):
        await world.pdl(host, 10)
    await world.evaluate()
    await inbox.deliver()
    before = len(await _history(settings))
    await world.configure(grouping="shared")
    await world.evaluate()
    name = "ops" if targets else "email"
    assert (await _opened(world))[_C1] == ("firing", [name])
    assert len(await _history(settings)) == before + (3 if targets else 0)
    assert (await inbox.deliver())[0] == []
    await world.resolve(_C1)
    mails, posts = await inbox.deliver()
    assert (mails, bool(posts)) == ([], True) if targets else (mails, posts) == (["resolved"], {})


async def test_targets_removed_from_the_rule_still_follow_the_move(database, inbox) -> None:
    """ルールから Webhook を外した後の移動。普通の通知（メール）と、Webhook にだけ伝える発火が、同じ行に 1 件ずつ付く。"""
    settings, _ = database
    world = await _pattern_world(settings, grouping="shared")
    await world.pdl(_A, 10)
    await world.evaluate()
    await inbox.deliver()
    await _set_targets(settings, ["email"])
    await world.pdl(_B, 9)
    assert await world.evaluate() == 1
    assert await inbox.deliver() == (["firing"], {"ops": [("firing", "moved", _C1), ("resolved", "moved", _A)]})
    assert (await _opened(world))[_C1] == ("firing", ["email", "ops"])
    await world.resolve(_C1)
    assert await inbox.deliver() == (["resolved"], {"ops": [("resolved", "manual", _C1)]})


async def test_unknown_source_row_follows_the_rule(database, inbox) -> None:
    """単位の元の行が無い（手で消したなど）とき、``email`` に決め打ちせず、ルールの通知先に知らせたものとして扱う。"""
    settings, _ = database
    world = await _pattern_world(settings, ["webhook:ops"], grouping="shared")
    for host in (_A, _B):
        await world.pdl(host, 10)
    await world.evaluate()
    await inbox.deliver()
    async with session_scope(settings=settings) as session:
        await session.execute(text("DELETE FROM alert_states"))
        await session.execute(text("UPDATE alert_event_pattern_units SET group_key = NULL"))
    assert await world.evaluate() == 0
    assert await _opened(world) == {_C1: ("firing", ["ops"])}
    assert await inbox.deliver() == ([], {"ops": [("firing", "moved", _C1)]})


async def test_delivery_result_and_manual_resolution_overlap(database, inbox) -> None:
    """配送のジョブと手動の解消を同時に流しても、どちらも終わり、同じ Webhook に発火と回復が 1 件ずつ、番号の順に届く。"""
    settings, _ = database
    rule_id, vcenter_id = await _rule(settings, BOTH)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    async with asyncio.timeout(60):
        await asyncio.gather(inbox.deliver(), _resolve(settings, rule_id))
        await inbox.deliver()
    assert [body["sequence"] for body in inbox.bodies["ops"]] == [1, 2]
    assert [row[2] for row in await _history(settings)] == ["succeeded", "succeeded"]


async def test_deliveries_finish_just_before_the_evaluation_writes(database, inbox, monkeypatch) -> None:
    """評価が行を読んでから書くまでに、メールと Webhook のジョブが前の発火を届け終えても、評価は負けず、移動が 1 回だけ伝わる。"""
    settings, _ = database
    world = await _pattern_world(settings)
    for host in (_A, _B):
        await world.pdl(host, 10)
    await world.evaluate()
    await world.configure(grouping="shared")
    original, delivered = alert_eval_event_pattern.write_assigned, []

    async def interrupted(*args, **values) -> None:
        delivered.append(await inbox.deliver())
        await original(*args, **values)

    monkeypatch.setattr(alert_eval_event_pattern, "write_assigned", interrupted)
    async with asyncio.timeout(60):
        await world.evaluate()
    assert delivered == [(["firing"] * 2, {"ops": [("firing", None, _A), ("firing", None, _B)]})]
    assert await inbox.deliver() == ([], {"ops": [
        ("firing", "moved", _C1), ("resolved", "moved", _A), ("resolved", "moved", _B),
    ]})
    assert {row[2] for row in await _history(settings)} == {"succeeded"}
    assert await _opened(world) == {_A: ("resolved", []), _B: ("resolved", []), _C1: ("firing", ["email", "ops"])}


async def test_ingestion_and_rollup_commit_during_the_evaluation(database, inbox, monkeypatch) -> None:
    """行を書いた後の登録の途中で、収集と集計が確定しても、互いを待たず、移動は 1 回だけ伝わる。新しい検知は次の評価で知らせる。"""
    settings, engine = database
    if engine.dialect.name != "postgresql":
        pytest.skip("SQLite は書き手が 1 つで、評価の途中に割り込めない")
    settings.baseline_enabled = True
    world = await _pattern_world(settings)
    for host in (_A, _B):
        await world.pdl(host, 10)
    await world.evaluate()
    await inbox.deliver()
    await world.configure(grouping="shared")
    original, rebuilt = outbox.with_resource_label, []

    async def interrupted(session, pending):
        if not rebuilt:
            await world.pdl(_D, 5)
            async with session_scope(settings=settings) as other:
                await mark_dirty_hours(other, settings, world.vid, "event", [world.at(5)])
            rebuilt.append(await run_rollup(settings, now=world.now))
        return await original(session, pending)

    monkeypatch.setattr(outbox, "with_resource_label", interrupted)
    async with asyncio.timeout(30):
        assert await world.evaluate() == 0
    assert rebuilt[0] > 0
    assert await inbox.deliver() == ([], {"ops": [
        ("firing", "moved", _C1), ("resolved", "moved", _A), ("resolved", "moved", _B),
    ]})
    assert await world.evaluate() == 1
    assert await inbox.deliver() == (["firing"], {"ops": [("firing", None, _C1)]})


async def test_deleting_the_rule_cancels_what_is_waiting(database, inbox) -> None:
    settings, _ = database
    rule_id, vcenter_id = await _rule(settings, BOTH)
    await _event(settings, vcenter_id)
    await _evaluate(settings)
    async with session_scope(settings=settings) as session:
        await session.execute(delete(AlertRule).where(AlertRule.id == rule_id))
        assert await session.scalar(select(func.count()).select_from(AlertHistory)) == 0
    assert await inbox.deliver() == ([], {})
