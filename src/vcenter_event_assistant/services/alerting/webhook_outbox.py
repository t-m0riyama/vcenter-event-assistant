"""Webhook の配送のジョブ（Issue #576 の PR E2b。計画書 2.5 の「メールと別に送る」）。

メールのジョブとは、錠も件数の枠も別。送り先ごとに 1 列で、送り先どうしは同時、1 つの送り先には同時に 1 件だけ送る。
履歴のまとめ・錠・スナップショットの番は、メールと同じ関数（``notification_outbox.py``）を使う。
製品の頻度の上限（計画書 2.5 の「Teams と Slack の形」）に合わせて間隔を空け、再送になる失敗の後は、送り先ごとに待つ。
配送の行は、登録（``enqueue_notification()``）が、ルールの通知先ごとに作る。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, Select, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertDelivery, AlertHistory, AlertNotificationOutbox
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox as outbox
from vcenter_event_assistant.services.alerting.notification.webhook_channel import WebhookChannel, WebhookOutcome
from vcenter_event_assistant.services.alerting.notification.webhook_config import (
    WebhookFormat,
    WebhookTarget,
    load_webhook_targets,
)
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)
# 実行中のジョブ（多くて 1 つ）。ある間は、次を始めない。停止の待ちを超えて残ったときに、途中で消えないための参照も兼ねる。
_running: set[asyncio.Task[outbox.DeliverySummary]] = set()

# 1 回のジョブで、1 つの送り先に使う時間の区切り。過ぎたら次の送信を始めず、残りは次の回に回す。
COLUMN_SECONDS: float = 30


@dataclass(frozen=True)
class _Pace:
    """投稿の間隔（秒）と、``_WINDOW_SECONDS`` の間に送る件数の上限。"""

    gap: float
    limit: int | None = None


# Slack は 1 つのチャンネルに 1 秒 1 件。Teams は、Workflows が投稿に使う接続の上限（5 分で 25 件）より少なくする。
# 超えた分は、受け付けられた後に Teams の側で失われ、送る側には分からない。
_WINDOW_SECONDS = 300
_PACES: dict[WebhookFormat, _Pace] = {"slack": _Pace(1), "teams": _Pace(0.5, 20)}
# 送り先の名前ごとの、待ちの始まりと秒数、送った時刻。プロセスの中だけに持つので、再起動で忘れる。始まりより前の
# 時刻では待たず、捨てる（時計を戻したときに待ちが延びず、時計が追いついても復活しないようにする）。
_holds: dict[str, tuple[datetime, int]] = {}
_sent_at: dict[str, list[datetime]] = {}


def _held(name: str) -> bool:
    if name not in _holds:
        return False
    start, seconds = _holds[name]
    if 0 <= (outbox.utc_now() - start).total_seconds() < seconds:
        return True
    del _holds[name]
    return False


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
    """1 回のジョブ。設定と、使い回す ``WebhookChannel`` を持つ。

    停止のときに取り消すのは、HTTP の送信だけ。DB の処理を途中で取り消すと、SQLite では読み取りの錠が残ってほかの
    ジョブの確定が失敗し、スナップショットの番を取った後なら二度と作られない。
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._targets: dict[str, WebhookTarget] = {}
        self._channel: WebhookChannel | None = None
        # 列どうしの DB の処理は 1 つずつ。同時に送るのは HTTP だけで足り、接続の枠と SQLite の書き手を取り合わない。
        self._database = asyncio.Lock()
        self._stopping = asyncio.Event()
        self._sending: set[asyncio.Task[WebhookOutcome]] = set()
        self.summary = outbox.DeliverySummary()

    def stop(self) -> None:
        """送信中のものを取り消し、次を始めない。始めた DB の処理は終わらせる。"""
        self._stopping.set()
        for sending in self._sending:
            sending.cancel()

    async def run(self) -> outbox.DeliverySummary:
        now = outbox.utc_now()
        async with session_scope(settings=self._settings) as session:
            names = list(await session.scalars(_due_destinations(or_(
                AlertNotificationOutbox.next_attempt_at <= now, AlertNotificationOutbox.expires_at <= now
            ))))
        if not names or self._stopping.is_set():
            return self.summary
        started = time.monotonic()
        self._targets = {target.name: target for target in load_webhook_targets(self._settings)}
        async with asyncio.TaskGroup() as columns:  # ``_run_column`` は例外を出さない。
            for name in names:
                columns.create_task(self._run_column(name), name=f"webhook {name}")
        if not any(vars(self.summary).values()):
            return self.summary  # 待っている送り先だけの回。
        logger.info(
            "webhook delivery complete destinations=%s seconds=%.1f succeeded=%s retrying=%s failed=%s skipped=%s",
            len(names), time.monotonic() - started,
            self.summary.succeeded, self.summary.retrying, self.summary.failed, self.summary.skipped,
        )
        return self.summary

    async def _run_column(self, name: str) -> None:
        """1 つの送り先へ、古い順に 1 件ずつ送る。例外は外へ出さない（ほかの送り先を止めない）。"""
        started = time.monotonic()
        try:
            expired, due = await self._due(name)
        except Exception:
            logger.exception("Webhook delivery failed destination=%s", name)
            return
        for delivery_id in [*expired, *due]:
            try:
                if delivery_id in due and not await self._ready(name):
                    return
                if self._stopping.is_set() or time.monotonic() - started >= COLUMN_SECONDS:
                    return
                go_on = await self._deliver(delivery_id)
            except Exception:
                logger.exception("Webhook delivery failed delivery_id=%s; continuing", delivery_id)
                continue
            if not go_on:
                return

    async def _ready(self, name: str) -> bool:
        """製品の頻度の上限に合わせて間隔を空ける。長い窓が埋まっていれば、待たずに偽（残りは後の回に送る）。"""
        target = self._targets.get(name)
        pace = _PACES.get(target.format) if target is not None else None
        if pace is None:
            return True
        now = outbox.utc_now()
        sent = [at for at in _sent_at.get(name, []) if 0 <= (now - at).total_seconds() < _WINDOW_SECONDS]
        _sent_at[name] = sent
        if pace.limit is not None and len(sent) >= pace.limit:
            logger.info("Webhook target waits for its rate limit: destination=%s", name)
            return False
        if sent and (rest := pace.gap - (now - sent[-1]).total_seconds()) > 0:
            await self._pause(rest)
        return True

    async def _pause(self, seconds: float) -> None:
        """停止が来たら、すぐ終える。"""
        try:
            async with asyncio.timeout(seconds):
                await self._stopping.wait()
        except TimeoutError:
            pass

    async def _due(self, name: str) -> tuple[list[int], list[int]]:
        """期限切れの全部（送らないので枠に数えない）と、期日の来た行を古い順に枠まで。待ちの間は、期限切れだけ。"""
        now = outbox.utc_now()
        rows = _waiting_for(name)
        async with self._database, session_scope(settings=self._settings) as session:
            expired = list(await session.scalars(rows.where(AlertNotificationOutbox.expires_at <= now)))
            if name in self._targets and _held(name):
                return expired, []
            due = await session.scalars(
                rows.where(AlertNotificationOutbox.expires_at > now, AlertNotificationOutbox.next_attempt_at <= now)
                .limit(self._settings.alert_delivery_batch_size)
            )
            return expired, list(due)

    async def _deliver(self, delivery_id: int) -> bool:
        """1 件を送る。同じ送り先の次の行へ進んでよければ真。

        再送になる失敗なら、行が期限か削除で終わっていても、結果を書けなくても、進まない（1 回のジョブで、止まった
        送り先に 2 件以上を試みない）。
        """
        async with self._database:
            if self._stopping.is_set():
                return False
            attempt = await outbox.start_attempt(delivery_id, self._settings, _overtaken)
        if not isinstance(attempt, outbox.DeliveryAttempt):
            self._count(attempt)
            return True
        try:
            sent = await self._send(attempt)
        except Exception as exc:  # 例外の文には、URL などが入りうる。
            sent = "retry", f"送信に失敗しました（{type(exc).__name__}）", None
        if sent is None:
            return False  # 停止。行は残り、再送の時刻に送り直す。
        result, message, retry_after = sent
        if result == "retry":  # 行ごとの間隔だけだと、行がたまった送り先に、別の行で試み続ける。
            _holds[attempt.destination] = (
                outbox.utc_now(), max(self._settings.alert_retry_initial_seconds, retry_after or 0)
            )
        else:
            _holds.pop(attempt.destination, None)
        try:
            async with self._database:
                status = await outbox.record_result(attempt, self._settings, result, message, retry_after)
        except Exception:
            logger.exception("Webhook delivery failed delivery_id=%s; result was not saved", delivery_id)
            return result != "retry"
        logger.info(
            "webhook delivery destination=%s delivery_id=%s history_id=%s attempt=%s status=%s",
            attempt.destination, delivery_id, attempt.history_id, attempt.number, status or "deleted",
        )
        self._count(status)
        return result != "retry"

    def _count(self, status: str | None) -> None:
        if status is not None:
            setattr(self.summary, status, getattr(self.summary, status) + 1)

    async def _send(self, attempt: outbox.DeliveryAttempt) -> tuple[outbox.AttemptResult, str | None, int | None] | None:
        """1 回送る。モックと、設定に無い名前では、つながずに結果を決める。停止で取り消したら None。"""
        name = attempt.destination
        if attempt.is_mock:
            logger.info("MOCK_MODE webhook (not sent): destination=%s delivery_id=%s", name, attempt.delivery_id)
            return "succeeded", None, None
        if self._settings.mock_mode:
            return "skipped", "mock mode enabled; real webhook skipped", None
        target = self._targets.get(name)
        if target is None:
            return "skipped", outbox.missing_webhook_reason(name), None
        if self._channel is None:
            try:
                self._channel = WebhookChannel(self._settings)
            except OSError:  # 起動の後に消えた・壊れた（``ssl.SSLError`` を含む）。
                return "retry", "ALERT_WEBHOOK_CA_BUNDLE を読み込めません", None
        if self._stopping.is_set():
            return None
        if target.format in _PACES:
            _sent_at.setdefault(name, []).append(outbox.utc_now())
        sending = asyncio.create_task(self._channel.send(target, attempt.row.body))
        self._sending.add(sending)
        try:
            await asyncio.wait([sending])
        finally:
            self._sending.discard(sending)
        if sending.cancelled():
            return None
        outcome = sending.result()
        return outcome.result, outcome.error_message, outcome.retry_after


async def deliver_webhooks(settings: Settings) -> outbox.DeliverySummary:
    """期日の来た Webhook を、送り先ごとの列で送る。前の回が続いていれば、何もしない。

    取り消されたら、送信だけを取り消し、始めた DB の処理が終わってから出る。待つ間にもう一度取り消されたら
    （停止の待ちの上限）、DB の処理を残したまま、すぐ出る。

    Raises:
        WebhookConfigurationError: 設定を読めないとき。送り先が無いとはみなさず、行を残す。
    """
    if _running:
        return outbox.DeliverySummary()
    job = _Job(settings)
    running = asyncio.create_task(job.run(), name="webhook delivery")
    _running.add(running)
    running.add_done_callback(_running.discard)
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        job.stop()
        await asyncio.wait([running])
        if not running.cancelled() and (failure := running.exception()) is not None:
            logger.error("Webhook delivery failed while stopping error=%s", type(failure).__name__)
        raise
