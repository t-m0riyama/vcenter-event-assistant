"""Webhook の配送のジョブ（Issue #576 の PR E2b。計画書 2.5 の「メールと別に送る」）。

メールのジョブとは、錠も件数の枠も別。送り先ごとに 1 列で、送り先どうしは同時、1 つの送り先には同時に 1 件だけ送る。
履歴のまとめ・錠・スナップショットの番は、メールと同じ関数（``notification_outbox.py``）を使う。
本体が Webhook の配送の行を作るのは PR E3 から。それまでは、送るものが無い。
"""

from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import ColumnElement, Select, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertDelivery, AlertHistory, AlertNotificationOutbox
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.notification.webhook_channel import WebhookChannel
from vcenter_event_assistant.services.alerting.notification.webhook_config import load_webhook_targets
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)
_webhook_lock = asyncio.Lock()

# 1 回のジョブで、1 つの送り先に使う時間の区切り。過ぎたら次の送信を始めず、残りは次の回に回す。
COLUMN_SECONDS: float = 30


def _due_destinations(due: ColumnElement[bool]) -> Select[tuple[str]]:
    """送るものがある送り先の名前。設定ではなく行から集める（設定から消えた名前の行も終わらせるため）。

    この問い合わせも次の問い合わせも、送信待ちの行から主キーで配送を引く形にする（終わった配送の全部を読まない）。
    """
    return select(AlertDelivery.destination).distinct().where(
        AlertDelivery.id.in_(select(AlertNotificationOutbox.delivery_id).where(due)),
        AlertDelivery.channel == outbox.WEBHOOK_CHANNEL,
    ).order_by(AlertDelivery.destination)


def _waiting_for(destination: str) -> Select[tuple[int]]:
    """1 つの送り先の送信待ち。古い順。"""
    return select(AlertNotificationOutbox.delivery_id).where(exists().where(
        AlertDelivery.id == AlertNotificationOutbox.delivery_id,
        AlertDelivery.channel == outbox.WEBHOOK_CHANNEL,
        AlertDelivery.destination == destination,
    )).order_by(AlertNotificationOutbox.created_at, AlertNotificationOutbox.delivery_id)


def _newer_delivered(history: AlertHistory, delivery: AlertDelivery) -> Select[tuple[int]]:
    """同じ送り先・同じアラートで、より大きい番号の発火か回復をすでに届けた配送。

    ``alert_uid`` には索引が無い。状態の行ごとの値で、行の鍵は変わらないので、履歴を鍵の索引で絞ってから配送を引く。
    ルールの ID を条件に足さない（SQLite がルールの索引を選び、そのルールの履歴を全部読む）。
    """
    return select(AlertDelivery.id).join(AlertHistory, AlertHistory.id == AlertDelivery.history_id).where(
        AlertHistory.context_key == history.context_key,
        # stale から戻るときは通知しないので、stale を届けただけの発火は省かない。
        AlertHistory.state.in_(("firing", "resolved")),
        AlertDelivery.channel == outbox.WEBHOOK_CHANNEL,
        AlertDelivery.destination == delivery.destination,
        AlertDelivery.alert_uid == delivery.alert_uid,
        AlertDelivery.sequence > delivery.sequence,
        AlertDelivery.status == "succeeded",
        AlertDelivery.is_mock.is_(False),  # モックの成功は、届いていない。
    ).limit(1)


async def _overtaken(session: AsyncSession, history: AlertHistory, delivery: AlertDelivery) -> str | None:
    """古い番号の再送を省く理由。チャットは番号で捨てられず、最後の投稿が「発火」になるため。"""
    if delivery.alert_uid is None or delivery.sequence is None:
        return None  # 順が分からないので、省かずに送る。
    if await session.scalar(_newer_delivered(history, delivery)) is None:
        return None
    return "追い越された（同じアラートのより新しい通知を、すでに届けた）"


class _Job:
    """1 回のジョブ。設定と、使い回す ``WebhookChannel`` を持つ。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._targets = {target.name: target for target in load_webhook_targets(settings)}
        self._channel: WebhookChannel | None = None
        # 列どうしの DB の処理は 1 つずつ。同時に送るのは HTTP だけで足り、接続の枠と SQLite の書き手を取り合わない。
        self._database = asyncio.Lock()
        self.summary = outbox.DeliverySummary()

    async def run_column(self, name: str) -> None:
        """1 つの送り先へ、古い順に 1 件ずつ送る。例外は外へ出さない（ほかの送り先を止めない）。"""
        try:
            await self._run_column(name)
        except Exception:
            logger.exception("Webhook delivery failed destination=%s", name)

    async def _run_column(self, name: str) -> None:
        started = time.monotonic()
        for delivery_id in await self._due(name):
            if time.monotonic() - started >= COLUMN_SECONDS:
                return
            try:
                status, stopped = await self._deliver(delivery_id)
            except Exception:
                logger.exception("Webhook delivery failed delivery_id=%s; continuing", delivery_id)
                continue
            if status is not None:
                setattr(self.summary, status, getattr(self.summary, status) + 1)
            if stopped:
                return  # 止まった送り先に、1 回のジョブで 2 件以上を試みない。

    async def _due(self, name: str) -> list[int]:
        """期限切れの全部（送らないので枠に数えない）と、期日の来た行を古い順に枠まで。"""
        now = outbox.utc_now()
        rows = _waiting_for(name)
        async with self._database, session_scope(settings=self._settings) as session:
            expired = await session.scalars(rows.where(AlertNotificationOutbox.expires_at <= now))
            due = await session.scalars(
                rows.where(AlertNotificationOutbox.expires_at > now, AlertNotificationOutbox.next_attempt_at <= now)
                .limit(self._settings.alert_delivery_batch_size)
            )
            return [*expired, *due]

    async def _deliver(self, delivery_id: int) -> tuple[str | None, bool]:
        """配送の状態と、送り先が止まっているか（再送になる失敗。行が期限や削除で終わっていても真）。"""
        async with self._database:
            attempt = await outbox.start_attempt(delivery_id, self._settings, _overtaken)
        if not isinstance(attempt, outbox.DeliveryAttempt):
            return attempt, False
        try:
            result, message = await self._send(attempt)
        except Exception as exc:  # 例外の文には、URL などが入りうる。
            result, message = "retry", f"送信に失敗しました（{type(exc).__name__}）"
        # 送信は停止のときに取り消してよいが、応答を受けた後は、結果を書き終えてから止まる（二重の投稿を減らす）。
        recording = asyncio.create_task(self._record(attempt, result, message))
        try:
            return await asyncio.shield(recording), result == "retry"
        except asyncio.CancelledError:
            await asyncio.wait([recording])
            if not recording.cancelled() and (failure := recording.exception()) is not None:
                logger.error("Webhook result was not saved delivery_id=%s error=%s", delivery_id, type(failure).__name__)
            raise

    async def _send(self, attempt: outbox.DeliveryAttempt) -> tuple[outbox.AttemptResult, str | None]:
        """1 回送る。モックと、設定に無い名前では、つながずに結果を決める。"""
        name = attempt.destination
        if attempt.is_mock:
            logger.info("MOCK_MODE webhook (not sent): destination=%s delivery_id=%s", name, attempt.delivery_id)
            return "succeeded", None
        if self._settings.mock_mode:
            return "skipped", "mock mode enabled; real webhook skipped"
        target = self._targets.get(name)
        if target is None:
            return "skipped", f"送り先 {name} が ALERT_WEBHOOKS にありません"
        if self._channel is None:
            try:
                self._channel = WebhookChannel(self._settings)
            except OSError:  # 起動の後に消えた・壊れた（``ssl.SSLError`` を含む）。
                return "retry", "ALERT_WEBHOOK_CA_BUNDLE を読み込めません"
        outcome = await self._channel.send(target, attempt.row.body)
        return outcome.result, outcome.error_message

    async def _record(
        self, attempt: outbox.DeliveryAttempt, result: outbox.AttemptResult, message: str | None
    ) -> str | None:
        async with self._database:
            status = await outbox.record_result(attempt, self._settings, result, message)
        logger.info(
            "webhook delivery destination=%s delivery_id=%s history_id=%s attempt=%s status=%s",
            attempt.destination, attempt.delivery_id, attempt.history_id, attempt.number, status or "deleted",
        )
        return status


async def deliver_webhooks(settings: Settings) -> outbox.DeliverySummary:
    """期日の来た Webhook を、送り先ごとの列で送る。前の回が続いていれば、何もしない。

    Raises:
        WebhookConfigurationError: 設定を読めないとき。送り先が無いとはみなさず、行を残す。
    """
    if _webhook_lock.locked():
        return outbox.DeliverySummary()
    async with _webhook_lock:
        now = outbox.utc_now()
        async with session_scope(settings=settings) as session:
            names = list(await session.scalars(_due_destinations(or_(
                AlertNotificationOutbox.next_attempt_at <= now, AlertNotificationOutbox.expires_at <= now
            ))))
        if not names:
            return outbox.DeliverySummary()
        started = time.monotonic()
        job = _Job(settings)
        # 停止で取り消されたら、全部の列の後始末を待ってから出る（``run_column`` は、取り消しのほかは例外を出さない）。
        async with asyncio.TaskGroup() as columns:
            for name in names:
                columns.create_task(job.run_column(name), name=f"webhook {name}")
        summary = job.summary
        logger.info(
            "webhook delivery complete destinations=%s seconds=%.1f succeeded=%s retrying=%s failed=%s skipped=%s",
            len(names), time.monotonic() - started,
            summary.succeeded, summary.retrying, summary.failed, summary.skipped,
        )
    return summary
