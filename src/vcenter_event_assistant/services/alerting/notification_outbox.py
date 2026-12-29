"""Transactional notification intents and single-process, restart-safe SMTP retries."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from email.utils import make_msgid
from email.message import EmailMessage
from typing import Any, Literal

from sqlalchemy import ColumnElement, exists, func, or_, select, update
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.alert_levels import alert_level_label_ja
from vcenter_event_assistant.db.models import (
    AlertDelivery,
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    VCenter,
)
from vcenter_event_assistant.db.redacted_errors import redact_statement_error, without_values
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_entity_resolution import (
    event_pattern_scope_label,
    resolve_event_pattern_scope_labels,
)
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    PendingAlertNotification,
    alert_target_values,
    as_utc,
    parse_event_pattern_context_key,
    parse_event_pattern_scope,
)
from vcenter_event_assistant.services.alerting.notification.channel_factory import (
    build_notification_channel,
)
from vcenter_event_assistant.services.alerting.notification.delivery_outcome import (
    NotificationDeliveryOutcome,
)
from vcenter_event_assistant.services.alerting.notification.renderer import (
    NotificationRenderer,
)
from vcenter_event_assistant.services.alerting.notification.webhook_config import (
    WebhookTarget,
    alerts_page_url,
    load_webhook_targets,
)
from vcenter_event_assistant.services.alerting.notification.webhook_payload import build_webhook_body
from vcenter_event_assistant.services.incident_timeline_snapshot import (
    AlertEvidenceTarget,
    add_alert_evidence_capture,
    alert_evidence_target,
    alert_rule_captures_evidence,
    persist_alert_rule_firing_snapshot,
)
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)
_delivery_lock = asyncio.Lock()

EMAIL_CHANNEL = "email"
WEBHOOK_CHANNEL = "webhook"
# 通知先の名前。``alert_states.open_targets`` と同じ（``notify_rules.EMAIL_TARGET``）。
EMAIL_DESTINATION = "email"
# メールには送らず Webhook にだけ伝えた通知の ``AlertHistory.notify_reason``。ほかの理由の通知は、どこにも送らない。
WEBHOOK_ONLY = "webhook_only"
# 保存済みの行も、この文で見分ける（``deadline_exceeded()``）ので変えない。
_DEADLINE_EXCEEDED = "retry deadline exceeded"
_NO_TARGETS = "ルールの通知先が空のため、送っていません"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def notification_models(
    pending: PendingAlertNotification,
) -> tuple[AlertRule, AlertState]:
    return (
        AlertRule(
            id=pending.rule_id,
            name=pending.rule_name,
            rule_type=pending.rule_type,
            alert_level=pending.alert_level,
        ),
        AlertState(
            rule_id=pending.rule_id,
            state=pending.state,
            context_key=pending.context_key,
            fired_at=pending.fired_at,
            resolved_at=pending.resolved_at,
            **alert_target_values(pending),
        ),
    )


@dataclass(frozen=True)
class _EvidenceRule:
    """材料を集めるルールの、行に写す値（作った時点の種類と作成の時刻）。"""

    config: dict
    rule_type: str
    created_at: datetime


async def _evidence_rule(session: AsyncSession, rule_id: int, settings: Settings) -> _EvidenceRule | None:
    """材料を集めるルール（``config.capture_evidence`` が真）なら、その設定・種類・作成の時刻を返す（Issue #577）。

    読めないとき（ルールが消えた・読み取りの失敗）は集めない。``ALERT_EVIDENCE_MAX_PER_DAY`` が 0 のときも集めない
    （全体を止める。行を作らず、スナップショットは今までと同じ形）。読み取りの失敗でスナップショットを道連れに
    しないよう、別のセーブポイントで読む。
    """
    if settings.alert_evidence_max_per_day == 0:
        return None
    try:
        async with session.begin_nested():
            row = (await session.execute(
                select(AlertRule.config, AlertRule.rule_type, AlertRule.created_at).where(AlertRule.id == rule_id)
            )).one_or_none()
    except Exception:
        logger.exception("Alert evidence rule lookup failed rule_id=%s", rule_id)
        return None
    if row is None or not alert_rule_captures_evidence(row.config):
        return None
    # SQLite が返す tz の無い作成の時刻は UTC とみなす（行の列は UtcAwareDateTime で、tz の無い値を断る）。
    return _EvidenceRule(row.config, row.rule_type, as_utc(row.created_at))


def _evidence_failure(exc: BaseException) -> str:
    """材料の失敗をログに書く文。例外の型と、読み取れたときの制約の名前だけ（SQL に送った値は書かない）。"""
    if isinstance(exc, StatementError):
        return str(redact_statement_error(exc).orig)
    return type(exc).__name__


def _evidence_target(pending: PendingAlertNotification, config: dict) -> AlertEvidenceTarget | None:
    """材料の対象を計算する。失敗したら材料を集めない（None）。スナップショットと通知は止めない。"""
    try:
        return alert_evidence_target(
            rule_type=pending.rule_type,
            context_key=pending.context_key,
            rule_config=config,
            fired_at=as_utc(pending.fired_at),
            vcenter_id=pending.vcenter_id,
            entity_moid=pending.entity_moid,
        )
    except Exception as exc:
        logger.error(
            "Alert evidence target failed rule_id=%s context_key=%s error=%s",
            pending.rule_id,
            pending.context_key,
            _evidence_failure(exc),
        )
        return None


async def save_snapshot(
    session: AsyncSession,
    pending: PendingAlertNotification,
    settings: Settings,
    to_time: datetime,
    *,
    history_id: int | None = None,
    now: datetime | None = None,
) -> None:
    """A snapshot failure must neither poison its transaction nor prevent delivery.

    材料を集めるルール（Issue #577）なら、スナップショットの行に続けて材料の空の行も作る。材料の行は内側の
    セーブポイントで作り、失敗してもスナップショットと通知は残す。``history_id`` は材料の行が指す通知履歴。
    """
    if pending.state != "firing":
        return
    rule, state = notification_models(pending)
    try:
        async with session.begin_nested():
            evidence_rule = await _evidence_rule(session, pending.rule_id, settings)
            target = None if evidence_rule is None else _evidence_target(pending, evidence_rule.config)
            snapshot = await persist_alert_rule_firing_snapshot(
                session=session,
                rule=rule,
                state=state,
                details=str(pending.extra_context.get("details", "")),
                to_time=to_time,
                lookback_hours=settings.alert_snapshot_lookback_hours,
                evidence_target=target,
                resource_label=pending.extra_context.get("resource_label"),
            )
            # 表示の条件（view_request_payload）を作れた行だけに材料の行を付ける。作れなかったときは、
            # persist の側で今までと同じスナップショットにしている。
            if (
                evidence_rule is not None and target is not None and snapshot is not None
                and snapshot.view_request_payload is not None
            ):
                # スナップショットを先に書いてから、材料の行を内側のセーブポイントで書く（失敗を内側で戻す）。
                await session.flush()
                try:
                    async with session.begin_nested():
                        await add_alert_evidence_capture(
                            session,
                            snapshot=snapshot,
                            rule_id=pending.rule_id,
                            context_key=pending.context_key,
                            fired_at=as_utc(pending.fired_at),
                            alert_history_id=history_id,
                            settings=settings,
                            now=now or utc_now(),
                            rule_type=evidence_rule.rule_type,
                            rule_created_at=evidence_rule.created_at,
                        )
                        await without_values(session.flush())
                except Exception as exc:
                    # 元の例外の文と traceback（exc_info）は出さない。SQLAlchemy の文の [parameters: ...] に、
                    # 鍵・時刻などの送った値が入るため。context_key は、下の「Alert snapshot failed」と同じ水準で
                    # 残す（通知の対象を見分けるため。今までのログにも出ている値で、新しく漏らすものは無い）。
                    logger.error(
                        "Alert evidence capture row failed rule_id=%s context_key=%s error=%s",
                        pending.rule_id,
                        pending.context_key,
                        _evidence_failure(exc),
                    )
    except Exception:
        logger.exception(
            "Alert snapshot failed rule_id=%s context_key=%s state=%s",
            pending.rule_id,
            pending.context_key,
            pending.state,
        )


def transition_time(pending: PendingAlertNotification, now: datetime) -> datetime:
    """その状態への遷移が起きた時刻。

    発火は ``fired_at``、回復は ``resolved_at``（どちらも評価時に状態へ記録した時刻）。
    stale など遷移の時刻を持たない状態や、値が欠けているときは行を作る時刻にする。
    """
    if pending.state == "firing" and pending.fired_at is not None:
        return as_utc(pending.fired_at)
    if pending.state == "resolved" and pending.resolved_at is not None:
        return as_utc(pending.resolved_at)
    return now


def _is_scope_key(pending: PendingAlertNotification) -> bool:
    if pending.rule_type != "event_pattern":
        return False
    parsed = parse_event_pattern_context_key(pending.context_key)
    return parsed is not None and parse_event_pattern_scope(parsed[1]) is not None


def _has_own_label(pending: PendingAlertNotification) -> bool:
    """鍵とは別の表記を持つ通知か。共通の対象の鍵と、対象を列に持つ通知（鍵に UUID が入る。Issue #576）。"""
    return pending.vcenter_id is not None or _is_scope_key(pending)


async def with_resource_label(session: AsyncSession, pending: PendingAlertNotification) -> PendingAlertNotification:
    """共通の対象の鍵（Issue #573 の PR F）と、対象を列に持つ通知に、テンプレートの ``resource_label`` を足す。

    評価が台数つきの表記を渡したとき（``extra_context`` にあるとき）と、どちらでもないとき
    （ホストの鍵・ほかの種別）は何もしない。後者は ``extra_context`` も保存する内容も今までと同じになる。
    渡されなかったとき（手動の解消など）は、同じルールと鍵の行の今の表記（今のメンバーの台数）を使い、それも
    無ければ名前を引いた表記（台数なし）にする。最後の通知の表記は、台数が古いことがあるので使わない。
    対象を列に持つ通知は、行の表記も無ければ足さない（件名は鍵になる）。
    """
    if "resource_label" in pending.extra_context or not _has_own_label(pending):
        return pending
    label = await session.scalar(
        select(AlertState.resource_label).where(
            AlertState.rule_id == pending.rule_id, AlertState.context_key == pending.context_key,
        )
    )
    if label is None:
        if not _is_scope_key(pending):
            return pending
        parsed = parse_event_pattern_context_key(pending.context_key)
        assert parsed is not None and (scope := parse_event_pattern_scope(parsed[1])) is not None
        labels = await resolve_event_pattern_scope_labels(session, [pending.context_key])
        label = labels.get((parsed[0], scope)) or event_pattern_scope_label(scope)
    return replace(pending, extra_context={**pending.extra_context, "resource_label": label})


def _given_target_values(pending: PendingAlertNotification) -> dict[str, Any]:
    """値のある対象だけ。対象を持たない種類の描画の変数と送信待ちの JSON を、今までと同じにする。"""
    return {name: value for name, value in alert_target_values(pending).items() if value is not None}


async def _alert_identity(session: AsyncSession, pending: PendingAlertNotification) -> tuple[uuid.UUID | None, int | None]:
    """受け側での対応付けと順（計画書 2.6）。状態の行の ``alert_uid`` と、今の版。行が無ければ None。

    ``alert_uid`` は最初の 1 回だけ決める。同時に決めても、先に入った値を使う。版は進めない（同じ行を読んだ評価と
    手動の解消を負かさない）。版を読むのは登録のときなので、行を変えたら、次に変える前に登録する。
    """
    row = (AlertState.rule_id == pending.rule_id, AlertState.context_key == pending.context_key)
    found = (await session.execute(select(AlertState.alert_uid, AlertState.notify_seq).where(*row))).one_or_none()
    if found is None:
        return None, None
    alert_uid, sequence = found
    if alert_uid is None:
        await session.execute(
            update(AlertState)
            .where(*row, AlertState.alert_uid.is_(None))
            .values(alert_uid=uuid.uuid4())
            .execution_options(synchronize_session=False)
        )
        alert_uid = await session.scalar(select(AlertState.alert_uid).where(*row))
    return alert_uid, sequence


def _write_history(history: AlertHistory, deliveries: Sequence[AlertDelivery]) -> None:
    """同じ履歴の配送の全部から、履歴の列のまとめを計算して書く（計画書 2.5 の表）。配送が 1 つなら、その値のまま。

    ``notified_at`` は変えない（進めるのは、試行の開始だけ）。
    """
    if len(deliveries) == 1:
        (only,) = deliveries
        history.channel = "none" if only.status == "skipped" else "mock" if only.is_mock else only.channel
        history.delivery_status = only.status
        history.success = {"succeeded": True, "failed": False, "retrying": False}.get(only.status)
        history.attempt_count = only.attempt_count
        history.last_attempt_at = only.last_attempt_at
        history.next_attempt_at = only.next_attempt_at
        history.error_message = only.error_message
        return
    statuses = {delivery.status for delivery in deliveries}
    waiting = [delivery for delivery in deliveries if delivery.status in ("pending", "retrying")]
    attempts = max(delivery.attempt_count for delivery in deliveries)
    history.channel = "multiple"
    if waiting:
        history.delivery_status = "retrying" if attempts else "pending"
    else:
        history.delivery_status = next(name for name in ("failed", "succeeded", "skipped") if name in statuses)
    if statuses & {"failed", "retrying"}:
        history.success = False
    else:
        # 未送信は無視する。1 回目の結果を待つ配送があれば、まだ決まらない。
        history.success = True if "succeeded" in statuses and not waiting else None
    history.attempt_count = attempts
    # SQLite から読んだ時刻には時差が無いので、そろえて比べる。
    history.last_attempt_at = max((d.last_attempt_at for d in deliveries if d.last_attempt_at), key=as_utc, default=None)
    history.next_attempt_at = min((d.next_attempt_at for d in waiting if d.next_attempt_at), key=as_utc, default=None)
    # 未送信の理由は、全部が未送信のときだけ書く（ほかに出る所が無い）。
    told = {"skipped"} if statuses == {"skipped"} else {"failed", "retrying"}
    history.error_message = "\n".join(
        f"{d.destination}: {d.error_message}" if d.error_message else d.destination
        for d in deliveries if d.status in told
    ) or None


async def _update_history(session: AsyncSession, history: AlertHistory) -> None:
    """変えた配送を書いてから、同じ履歴の配送を全部読み直し、まとめを書く。先に ``_load_delivery()`` で錠を取ること。

    ほかの配送は、ここで初めて読む（自分の配送も、錠を取った後に読んでいる）ので、古い値は混ざらない。履歴の行は、
    確定のときの 1 回だけ UPDATE する。この後に flush や問い合わせを挟まない（理由は ``_claim_snapshot()``）。
    """
    await session.flush()
    deliveries = await session.scalars(
        select(AlertDelivery).where(AlertDelivery.history_id == history.id).order_by(AlertDelivery.id)
    )
    _write_history(history, deliveries.all())


def _claim_snapshot(history: AlertHistory, now: datetime) -> bool:
    """スナップショットと材料を作る番を取る。履歴 1 行につき 1 回だけ真。知らせなかった履歴では取らない。

    ``_load_delivery()`` で錠を取った後に読んだ行を渡すこと（錠より前に読んだ値では、2 つの開始が両方とも取る）。
    別の UPDATE にはしない。PostgreSQL では、同じトランザクションで履歴の行を 2 回 UPDATE すると、外部キーの確認が
    ルールの行の錠を取り、ルールの削除（ルール → CASCADE で履歴）とデッドロックする。
    """
    if history.snapshot_claimed_at is not None or history.notify_reason is not None:
        return False
    history.snapshot_claimed_at = now
    return True


def _expired_reason(last_reason: str | None) -> str:
    """再送の期限で打ち切った配送の理由。見分けるのは ``deadline_exceeded()``。"""
    return f"{_DEADLINE_EXCEEDED}: {last_reason}"


def deadline_exceeded(status: str, reason: str | None) -> bool:
    """再送の期限で打ち切った配送か。描画の失敗と、再送しない HTTP の失敗は、同じ ``failed`` でも偽。

    期限で終わったことの列は無いので、``_expired_reason()`` が書いた理由で見分ける。渡すのは 1 つの配送の理由。履歴の
    まとめ（``multiple``）の理由は、通知先の名前が先に付くので渡さない。
    """
    return status == "failed" and (reason or "").startswith(_DEADLINE_EXCEEDED)


def _finish(delivery: AlertDelivery, status: str, error_message: str | None) -> None:
    """これ以上送らない結果にする。"""
    delivery.status = status
    delivery.error_message = error_message
    delivery.next_attempt_at = None


def _check_email_headers(settings: Settings, subject: str) -> None:
    """Reject malformed header values before committing a permanently undeliverable intent."""
    probe = EmailMessage()
    for key, value in (
        ("Subject", subject),
        ("From", settings.alert_email_from),
        ("To", settings.alert_email_to or "(unset)"),
    ):
        probe[key] = value


def missing_webhook_reason(name: str) -> str:
    return f"送り先 {name} が ALERT_WEBHOOKS にありません"


def _new_delivery(name: str, settings: Settings, webhooks: Mapping[str, WebhookTarget], now: datetime) -> AlertDelivery:
    """1 つの通知先への配送。送れないと分かっていれば ``skipped``（ほかの通知先へは切り替えない）。"""
    is_mail = name == EMAIL_DESTINATION
    delivery = AlertDelivery(
        channel=EMAIL_CHANNEL if is_mail else WEBHOOK_CHANNEL,
        is_mock=settings.mock_mode,
        destination=name,
        status="pending",
        attempt_count=0,
        next_attempt_at=now,
    )
    if not is_mail:
        if name not in webhooks:
            _finish(delivery, "skipped", missing_webhook_reason(name))
            logger.warning("Webhook target is not in ALERT_WEBHOOKS. Skipping notification: destination=%s", name)
    elif not settings.mock_mode and (not settings.smtp_host or not settings.alert_email_to):
        missing = "SMTP_HOST" if not settings.smtp_host else "ALERT_EMAIL_TO"
        _finish(delivery, "skipped", f"smtp not configured: {missing} is not set")
        logger.warning("%s is not set. Skipping email notification.", missing)
    return delivery


def _render(pending: PendingAlertNotification, settings: Settings, deliveries: Sequence[AlertDelivery]) -> tuple[str, str]:
    """件名と本文。失敗した配送は ``failed`` にする（本文の失敗は送信待ちの全部、ヘッダーの失敗はメールだけ）。"""
    waiting = [delivery for delivery in deliveries if delivery.status == "pending"]
    subject = body = ""

    def fail(failed: Sequence[AlertDelivery], exc: Exception) -> None:
        # 履歴に出る文とログは、本文の失敗とヘッダーの失敗で同じ（配送の表を足す前と変えない）。
        for delivery in failed:
            _finish(delivery, "failed", f"notification rendering failed: {exc}")
        logger.exception(
            "Alert rendering failed rule_id=%s context_key=%s",
            pending.rule_id,
            pending.context_key,
        )

    if not waiting:
        return subject, body
    rule, state = notification_models(pending)
    context = {
        "rule_name": pending.rule_name,
        "state": pending.state,
        "context_key": pending.context_key,
        "fired_at": as_utc(pending.fired_at),
        "resolved_at": as_utc(pending.resolved_at) if pending.resolved_at else None,
        "alert_level": pending.alert_level,
        "alert_level_label": alert_level_label_ja(pending.alert_level),
        **_given_target_values(pending),
        **pending.extra_context,
    }
    try:
        subject, body = NotificationRenderer(settings).render(rule, state, context)
    except Exception as exc:
        fail(waiting, exc)
        return subject, body
    if mail := [delivery for delivery in waiting if delivery.channel == EMAIL_CHANNEL]:
        try:
            _check_email_headers(settings, subject)
        except Exception as exc:
            fail(mail, exc)
    return subject, body


def _outbox_payload(pending: PendingAlertNotification, settings: Settings) -> dict[str, Any]:
    """送信待ちに保存する通知の値（スナップショットが使う）。通知先によらず同じ形。"""
    return {
        "rule_id": pending.rule_id,
        "rule_name": pending.rule_name,
        "rule_type": pending.rule_type,
        "alert_level": pending.alert_level,
        "state": pending.state,
        "context_key": pending.context_key,
        "fired_at": as_utc(pending.fired_at).isoformat(),
        "resolved_at": as_utc(pending.resolved_at).isoformat() if pending.resolved_at else None,
        "extra_context": pending.extra_context,
        "snapshot_lookback_hours": settings.alert_snapshot_lookback_hours,
        **{
            name: str(value) if isinstance(value, uuid.UUID) else value
            for name, value in _given_target_values(pending).items()
        },
    }


async def enqueue_notification(
    session: AsyncSession, settings: Settings, pending: PendingAlertNotification
) -> None:
    """Called inside the same transaction as the alert state change.

    通知先（``pending.targets``）ごとに配送と送信待ちを作る。1 つの通知先の設定の誤りや失敗は、ほかを止めない。履歴の
    まとめは、配送の結果を決めてから計算し、最初の INSERT で書く（後から変えるのは、Webhook の本文を作れなかったときの
    1 回だけ。2 回 UPDATE してはいけない理由は ``_claim_snapshot()``）。
    """
    now = utc_now()
    pending = await with_resource_label(session, pending)
    webhooks: dict[str, WebhookTarget] = {}
    deliveries: list[AlertDelivery] = []
    if pending.notify_reason in (None, WEBHOOK_ONLY):
        if any(name != EMAIL_DESTINATION for name in pending.targets):
            webhooks = {target.name: target for target in load_webhook_targets(settings)}
        deliveries = [_new_delivery(name, settings, webhooks, now) for name in pending.targets]
    subject, body = _render(pending, settings, deliveries)
    history = AlertHistory(
        rule_id=pending.rule_id,
        alert_level=pending.alert_level,
        state=pending.state,
        context_key=pending.context_key,
        # 鍵とは別の表記を持つ通知だけ、登録したときの表記を残す（ホストの鍵とほかの種別は NULL のまま）。
        resource_label=pending.extra_context.get("resource_label") if _has_own_label(pending) else None,
        **alert_target_values(pending),
        registered_at=now,
        occurred_at=transition_time(pending, now),
        notified_at=now,
        channel="none",
        success=None,
        delivery_status="skipped",
        attempt_count=0,
        # 理由のある通知は、画面が理由の文を出す。
        error_message=_NO_TARGETS if pending.notify_reason is None and not deliveries else None,
        notify_reason=pending.notify_reason,
    )
    if deliveries:
        _write_history(history, deliveries)
    # Automatic incident evidence must still exist when nothing will be sent.
    unsent = pending.notify_reason is None and _nothing_to_send(deliveries)
    if unsent:
        history.snapshot_claimed_at = now
    session.add(history)
    await session.flush()
    if deliveries:
        alert_uid, sequence = await _alert_identity(session, pending)
        for delivery in deliveries:
            delivery.history_id, delivery.alert_uid, delivery.sequence = history.id, alert_uid, sequence
        session.add_all(deliveries)
        await session.flush()
        if await _add_to_outbox(session, settings, pending, history, deliveries, webhooks, subject, body, now):
            _write_history(history, deliveries)
            if not unsent and pending.notify_reason is None and _nothing_to_send(deliveries):
                unsent = True
                history.snapshot_claimed_at = now  # まとめと同じ 1 回の UPDATE で書く。
    if unsent:
        await save_snapshot(session, pending, settings, now, history_id=history.id, now=now)


def _nothing_to_send(deliveries: Sequence[AlertDelivery]) -> bool:
    """送信待ちが無く、未送信がある（通知先が空のときを含む）。試行が始まらないので、スナップショットは登録のときに作る。

    全部が ``failed`` のときは含めない（メールだけのルールで、描画の失敗のときに作らない動きを変えない）。
    """
    statuses = {delivery.status for delivery in deliveries}
    return "pending" not in statuses and (not statuses or "skipped" in statuses)


async def _add_to_outbox(
    session: AsyncSession, settings: Settings, pending: PendingAlertNotification, history: AlertHistory,
    deliveries: Sequence[AlertDelivery], webhooks: Mapping[str, WebhookTarget], subject: str, body: str, now: datetime,
) -> bool:
    """送信待ちの行を作る。Webhook の本文は、今の設定の ``format``・``include_details`` で作って保存する。

    本文を作れない配送は ``failed`` にし、1 つでもあれば真を返す（履歴のまとめを書き直す）。
    """
    waiting = [delivery for delivery in deliveries if delivery.status == "pending"]
    vcenter_name = None
    if pending.vcenter_id is not None and any(
        delivery.channel == WEBHOOK_CHANNEL and webhooks[delivery.destination].include_details for delivery in waiting
    ):
        vcenter_name = await session.scalar(select(VCenter.name).where(VCenter.id == pending.vcenter_id))
    failed = False
    for delivery in waiting:
        is_mail, text = delivery.channel == EMAIL_CHANNEL, body
        if not is_mail:
            target = webhooks[delivery.destination]
            try:
                text = build_webhook_body(
                    pending,
                    delivery_id=delivery.id,
                    alert_uid=delivery.alert_uid,
                    sequence=delivery.sequence,
                    reason=pending.reason,
                    occurred_at=history.occurred_at,
                    subject=subject,
                    text=body,
                    vcenter_name=vcenter_name,
                    include_details=target.include_details,
                    link=alerts_page_url(settings),
                    format=target.format,
                )
            except Exception as exc:
                _finish(delivery, "failed", f"webhook body could not be built: {type(exc).__name__}")
                # 例外の文と traceback には本文の値が入りうるので、型だけを書く（履歴と同じ）。
                logger.error(
                    "Webhook body failed rule_id=%s destination=%s error=%s",
                    pending.rule_id, delivery.destination, type(exc).__name__,
                )
                failed = True
                continue
        session.add(
            AlertNotificationOutbox(
                delivery_id=delivery.id,
                subject=subject,
                body=text,
                from_address=settings.alert_email_from if is_mail else None,
                to_address=(settings.alert_email_to or "(unset)") if is_mail else None,
                message_id=make_msgid(domain="vcenter-event-assistant.local") if is_mail else None,
                notification=_outbox_payload(pending, settings),
                created_at=now,
                expires_at=now + timedelta(seconds=settings.alert_retry_ttl_seconds),
                next_attempt_at=now,
            )
        )
    return failed


def pending_from_outbox(row: AlertNotificationOutbox) -> PendingAlertNotification:
    payload = row.notification
    # 対象のキーは、値の無い通知と、更新の前に作った行には無い。
    vcenter_id = payload.get("vcenter_id")
    return PendingAlertNotification(
        rule_id=payload["rule_id"],
        rule_name=payload["rule_name"],
        rule_type=payload["rule_type"],
        alert_level=payload["alert_level"],
        state=payload["state"],
        context_key=payload["context_key"],
        fired_at=datetime.fromisoformat(payload["fired_at"]),
        resolved_at=datetime.fromisoformat(payload["resolved_at"])
        if payload["resolved_at"]
        else None,
        extra_context=payload["extra_context"],
        vcenter_id=uuid.UUID(vcenter_id) if vcenter_id else None,
        entity_moid=payload.get("entity_moid"),
        entity_name=payload.get("entity_name"),
        condition=payload.get("condition"),
        stage=payload.get("stage"),
    )


def retry_delay(settings: Settings, attempt: int) -> int:
    # Saturate without constructing huge integers after many attempts.
    maximum_exponent = settings.alert_retry_max_seconds.bit_length()
    return min(
        settings.alert_retry_initial_seconds * 2 ** min(attempt - 1, maximum_exponent),
        settings.alert_retry_max_seconds,
    )


@dataclass
class DeliverySummary:
    succeeded: int = 0
    retrying: int = 0
    failed: int = 0
    skipped: int = 0


async def _begin_sqlite_write(session: AsyncSession, history: ColumnElement[bool]) -> None:
    """SQLite だけ、値を変えない UPDATE を履歴の行に出して、読む前に書き込みの錠を取る。ほかの DB では何もしない。

    SQLite は、読んだ後にほかの接続が書くと、古い値のまま続けるか、書き込みを待たずに断る（database is locked）。
    """
    if session.get_bind().dialect.name == "sqlite":
        await session.execute(
            update(AlertHistory)
            .where(history)
            .values(attempt_count=AlertHistory.attempt_count)
            .execution_options(synchronize_session=False)
        )


async def _load_delivery(
    session: AsyncSession, delivery_id: int
) -> tuple[AlertHistory, AlertDelivery, AlertNotificationOutbox] | None:
    """履歴・配送・送信待ちの行。どれかが消えていれば None（履歴かルールの削除は、送信待ちを取り消す）。

    読む前に、履歴の行の錠を取る。同じ履歴の配送が同時に終わっても、まとめ（``_update_history()``）が互いを未完了と
    読まないため。履歴の削除も「履歴 → CASCADE で配送」の順に錠を取るので、flush の順（配送 → 履歴）に任せると、
    PostgreSQL でデッドロックする。SQLite では ``FOR UPDATE`` が無視されるので、``_begin_sqlite_write()`` を先に呼ぶ。
    """
    owner = select(AlertDelivery.history_id).where(AlertDelivery.id == delivery_id).scalar_subquery()
    await _begin_sqlite_write(session, AlertHistory.id == owner)
    history = await session.scalar(
        select(AlertHistory)
        .join(AlertDelivery, AlertDelivery.history_id == AlertHistory.id)
        .where(AlertDelivery.id == delivery_id)
        .with_for_update(of=AlertHistory)
    )
    delivery = await session.get(AlertDelivery, delivery_id)
    row = await session.get(AlertNotificationOutbox, delivery_id)
    if history is None or delivery is None or row is None:
        return None
    return history, delivery, row


AttemptResult = Literal["succeeded", "skipped", "failed", "retry"]


@dataclass(frozen=True)
class DeliveryAttempt:
    """開始を確定した 1 回の試行。"""

    delivery_id: int
    history_id: int
    destination: str
    number: int
    is_mock: bool
    row: AlertNotificationOutbox
    pending: PendingAlertNotification


async def start_attempt(
    delivery_id: int,
    settings: Settings,
    skip_reason: Callable[[AsyncSession, AlertHistory, AlertDelivery], Awaitable[str | None]] | None = None,
) -> DeliveryAttempt | str | None:
    """試行の開始を確定し、履歴で最初の試行ならスナップショットを作る。メールと Webhook に共通。

    送らずに終わらせたら、その結果（``failed``・``skipped``）。送るものが無ければ None（まだ期日でない、履歴かルールの
    削除で消えた）。``skip_reason`` が理由を返したら、``skipped`` で終わらせる。履歴の錠を取った後、行を変える前に呼ぶ。
    """
    now = utc_now()
    async with session_scope(settings=settings) as session:
        loaded = await _load_delivery(session, delivery_id)
        if loaded is None:
            return None  # Explicit history/rule deletion cancels queued delivery.
        history, delivery, row = loaded
        if as_utc(row.expires_at) <= now:
            reason = delivery.error_message or "delivery not completed"
            _finish(delivery, "failed", _expired_reason(reason))
            await _update_history(session, history)
            await session.delete(row)
            return "failed"
        if as_utc(row.next_attempt_at) > now:
            return None
        if skip_reason is not None and (skipped := await skip_reason(session, history, delivery)) is not None:
            _finish(delivery, "skipped", skipped)
            await _update_history(session, history)
            await session.delete(row)
            return "skipped"
        delivery.attempt_count += 1
        delivery.last_attempt_at = now
        row.next_attempt_at = min(
            now + timedelta(seconds=retry_delay(settings, delivery.attempt_count)),
            as_utc(row.expires_at),
        )
        delivery.next_attempt_at = row.next_attempt_at
        await _update_history(session, history)
        # この試行の時刻。ほかの配送のほうが後に試みていれば、戻さない（配送が 1 つなら、いつも now）。
        history.notified_at = history.last_attempt_at
        # 印は、試行の開始と一緒に確定する。作るのに失敗しても、次の試行では作らない。
        claimed = _claim_snapshot(history, now)
        history_id, attempt, is_mock = history.id, delivery.attempt_count, delivery.is_mock
        destination = delivery.destination

    pending = pending_from_outbox(row)
    if claimed:
        try:
            async with session_scope(settings=settings) as session:
                snapshot_settings = settings.model_copy(
                    update={
                        "alert_snapshot_lookback_hours": row.notification[
                            "snapshot_lookback_hours"
                        ],
                    }
                )
                # 同じスナップショットの有無などを読んでから書くので、SQLite では先に錠を取る。取らないと、その間に
                # ほかの配送や収集が書いただけで失敗し、番を取った後なので二度と作られない。
                if pending.state == "firing":  # ほかの状態では何も作らない。
                    await _begin_sqlite_write(session, AlertHistory.id == history_id)
                await save_snapshot(
                    session,
                    pending,
                    snapshot_settings,
                    as_utc(row.created_at),
                    history_id=history_id,
                    now=now,
                )
        except Exception:
            logger.exception("Snapshot transaction failed history_id=%s", history_id)

    # Recheck cancellation by deletion after snapshot work and before sending begins.
    async with session_scope(settings=settings) as session:
        if await session.get(AlertNotificationOutbox, delivery_id) is None:
            return None
    return DeliveryAttempt(delivery_id, history_id, destination, attempt, is_mock, row, pending)


async def record_result(
    attempt: DeliveryAttempt,
    settings: Settings,
    result: AttemptResult,
    error_message: str | None,
    retry_after: int | None = None,
) -> str | None:
    """試行の結果を書き、配送の状態を返す。``retry`` は、期限の前なら次の時刻を決めて残す。消えていれば None。

    ``retry_after`` は、受け側が求めた待ちの秒数（上限で切った後の値）。自分の間隔より長いときだけ使う。
    """
    finished = utc_now()
    async with session_scope(settings=settings) as session:
        loaded = await _load_delivery(session, attempt.delivery_id)
        if loaded is None:
            return None  # A send already begun cannot be recalled by deletion.
        history, delivery, current = loaded
        if result != "retry":
            _finish(delivery, result, error_message)
        elif finished >= as_utc(current.expires_at):
            _finish(delivery, "failed", _expired_reason(error_message))
        else:
            delivery.status = "retrying"
            delivery.error_message = error_message
            current.next_attempt_at = min(
                finished + timedelta(seconds=max(retry_delay(settings, attempt.number), retry_after or 0)),
                as_utc(current.expires_at),
            )
            delivery.next_attempt_at = current.next_attempt_at
        await _update_history(session, history)
        status = delivery.status
        if status != "retrying":
            await session.delete(current)
    return status


async def _deliver_one(delivery_id: int, settings: Settings) -> str | None:
    attempt = await start_attempt(delivery_id, settings)
    if not isinstance(attempt, DeliveryAttempt):
        return attempt
    row = attempt.row
    rule, state = notification_models(attempt.pending)
    try:
        if settings.mock_mode and not attempt.is_mock:
            outcome = NotificationDeliveryOutcome(
                "none", None, "mock mode enabled; real email skipped"
            )
        else:
            delivery_settings = (
                settings.model_copy(update={"mock_mode": True}) if attempt.is_mock else settings
            )
            outcome = await build_notification_channel(delivery_settings).notify(
                rule,
                state,
                row.subject,
                row.body,
                from_address=row.from_address,
                to_address=row.to_address,
                message_id=row.message_id,
            )
    except Exception as exc:
        outcome = NotificationDeliveryOutcome(
            channel=EMAIL_CHANNEL, success=False, error_message=str(exc)
        )

    result: AttemptResult = (
        "succeeded" if outcome.success else "skipped" if outcome.success is None else "retry"
    )
    status = await record_result(attempt, settings, result, outcome.error_message)
    if status is not None:
        logger.info(
            "alert delivery history_id=%s rule_id=%s attempt=%s status=%s",
            attempt.history_id,
            attempt.pending.rule_id,
            attempt.number,
            status,
        )
    return status


# メールのジョブが取る行（モックを含む）。Webhook は別のジョブが送る（``webhook_outbox.py``）。
# 終わった配送は保持期間だけ残って増えるので、送信待ちの行ごとに主キーで引く形にする。
_EMAIL_ONLY = exists().where(
    AlertDelivery.id == AlertNotificationOutbox.delivery_id, AlertDelivery.channel == EMAIL_CHANNEL
)


async def deliver_notifications(settings: Settings) -> DeliverySummary:
    """Serial dispatch; a cancelled SMTP thread finishes before releasing the lock."""
    summary = DeliverySummary()
    if _delivery_lock.locked():
        return summary
    async with _delivery_lock:
        now = utc_now()
        async with session_scope(settings=settings) as session:
            due = list(
                (
                    await session.execute(
                        select(AlertNotificationOutbox.delivery_id, AlertNotificationOutbox.history_id)
                        .where(
                            _EMAIL_ONLY,
                            or_(
                                AlertNotificationOutbox.next_attempt_at <= now,
                                AlertNotificationOutbox.expires_at <= now,
                            )
                        )
                        .order_by(
                            AlertNotificationOutbox.created_at,
                            AlertNotificationOutbox.delivery_id,
                        )
                        .limit(settings.alert_delivery_batch_size)
                    )
                ).all()
            )
        for delivery_id, history_id in due:
            task = asyncio.create_task(_deliver_one(delivery_id, settings))
            try:
                result = await asyncio.shield(task)
                if result is not None:
                    setattr(summary, result, getattr(summary, result) + 1)
            except asyncio.CancelledError:
                try:
                    await task
                except Exception:
                    logger.exception(
                        "Alert delivery failed during cancellation history_id=%s",
                        history_id,
                    )
                raise
            except Exception:
                logger.exception(
                    "Alert delivery failed history_id=%s; continuing batch", history_id
                )

        async with session_scope(settings=settings) as session:
            count, oldest = (
                await session.execute(
                    select(
                        func.count(AlertNotificationOutbox.delivery_id),
                        func.min(AlertNotificationOutbox.created_at),
                    ).where(_EMAIL_ONLY)
                )
            ).one()
        age = max(0, (utc_now() - as_utc(oldest)).total_seconds()) if oldest else 0
        logger.info(
            "alert delivery complete queued=%s oldest_age_seconds=%.1f succeeded=%s retrying=%s failed=%s skipped=%s",
            count,
            age,
            summary.succeeded,
            summary.retrying,
            summary.failed,
            summary.skipped,
        )
    return summary
