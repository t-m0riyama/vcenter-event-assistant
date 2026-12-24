"""Transactional notification intents and single-process, restart-safe SMTP retries."""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from email.utils import make_msgid
from email.message import EmailMessage
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.alert_levels import alert_level_label_ja
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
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


async def enqueue_notification(
    session: AsyncSession, settings: Settings, pending: PendingAlertNotification
) -> None:
    """Called inside the same transaction as the alert state change."""
    now = utc_now()
    pending = await with_resource_label(session, pending)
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
        channel="mock" if settings.mock_mode else "email",
        success=None,
        delivery_status="pending",
        attempt_count=0,
        next_attempt_at=now,
        notify_reason=pending.notify_reason,
    )
    session.add(history)
    if pending.notify_reason is not None:
        # 送らないと決めた通知（Issue #576 の計画書 2.6）。スナップショットと材料も作らない。
        history.channel = "none"
        history.delivery_status = "skipped"
        history.next_attempt_at = None
        await session.flush()
        return
    if not settings.mock_mode and (
        not settings.smtp_host or not settings.alert_email_to
    ):
        missing = "SMTP_HOST" if not settings.smtp_host else "ALERT_EMAIL_TO"
        history.channel = "none"
        history.delivery_status = "skipped"
        history.next_attempt_at = None
        history.error_message = f"smtp not configured: {missing} is not set"
        logger.warning("%s is not set. Skipping email notification.", missing)
        # Automatic incident evidence must still exist when email is disabled.
        await session.flush()
        await save_snapshot(session, pending, settings, now, history_id=history.id, now=now)
        return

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
        # Reject malformed header values before committing a permanently undeliverable intent.
        probe = EmailMessage()
        for key, value in (
            ("Subject", subject),
            ("From", settings.alert_email_from),
            ("To", settings.alert_email_to or "(unset)"),
        ):
            probe[key] = value
    except Exception as exc:
        history.success = False
        history.delivery_status = "failed"
        history.error_message = f"notification rendering failed: {exc}"
        history.next_attempt_at = None
        logger.exception(
            "Alert rendering failed rule_id=%s context_key=%s",
            pending.rule_id,
            pending.context_key,
        )
        return

    await session.flush()
    session.add(
        AlertNotificationOutbox(
            history_id=history.id,
            subject=subject,
            body=body,
            from_address=settings.alert_email_from,
            to_address=settings.alert_email_to or "(unset)",
            message_id=make_msgid(domain="vcenter-event-assistant.local"),
            notification={
                "rule_id": pending.rule_id,
                "rule_name": pending.rule_name,
                "rule_type": pending.rule_type,
                "alert_level": pending.alert_level,
                "state": pending.state,
                "context_key": pending.context_key,
                "fired_at": as_utc(pending.fired_at).isoformat(),
                "resolved_at": as_utc(pending.resolved_at).isoformat()
                if pending.resolved_at
                else None,
                "extra_context": pending.extra_context,
                "snapshot_lookback_hours": settings.alert_snapshot_lookback_hours,
                **{
                    name: str(value) if isinstance(value, uuid.UUID) else value
                    for name, value in _given_target_values(pending).items()
                },
            },
            created_at=now,
            expires_at=now + timedelta(seconds=settings.alert_retry_ttl_seconds),
            next_attempt_at=now,
        )
    )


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


async def _deliver_one(history_id: int, settings: Settings) -> str | None:
    now = utc_now()
    async with session_scope(settings=settings) as session:
        row = await session.get(AlertNotificationOutbox, history_id)
        history = await session.get(AlertHistory, history_id)
        if row is None or history is None:
            return None  # Explicit history/rule deletion cancels queued delivery.
        if as_utc(row.expires_at) <= now:
            history.success = False
            history.delivery_status = "failed"
            history.error_message = f"retry deadline exceeded: {history.error_message or 'delivery not completed'}"
            history.next_attempt_at = None
            await session.delete(row)
            return "failed"
        if as_utc(row.next_attempt_at) > now:
            return None
        history.attempt_count = (history.attempt_count or 0) + 1
        first_attempt = history.attempt_count == 1
        history.last_attempt_at = now
        history.notified_at = now
        row.next_attempt_at = min(
            now + timedelta(seconds=retry_delay(settings, history.attempt_count)),
            as_utc(row.expires_at),
        )
        history.next_attempt_at = row.next_attempt_at
        attempt = history.attempt_count
        is_mock = history.channel == "mock"

    pending = pending_from_outbox(row)
    if first_attempt:
        try:
            async with session_scope(settings=settings) as session:
                snapshot_settings = settings.model_copy(
                    update={
                        "alert_snapshot_lookback_hours": row.notification[
                            "snapshot_lookback_hours"
                        ],
                    }
                )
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

    # Recheck cancellation by deletion after snapshot work and before SMTP begins.
    async with session_scope(settings=settings) as session:
        if await session.get(AlertNotificationOutbox, history_id) is None:
            return None
    rule, state = notification_models(pending)
    try:
        if settings.mock_mode and not is_mock:
            outcome = NotificationDeliveryOutcome(
                "none", None, "mock mode enabled; real email skipped"
            )
        else:
            delivery_settings = (
                settings.model_copy(update={"mock_mode": True}) if is_mock else settings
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
            channel="email", success=False, error_message=str(exc)
        )

    finished = utc_now()
    async with session_scope(settings=settings) as session:
        current = await session.get(AlertNotificationOutbox, history_id)
        history = await session.get(AlertHistory, history_id)
        if current is None or history is None:
            return None  # A send already begun cannot be recalled by deletion.
        history.channel = outcome.channel
        history.success = outcome.success
        history.error_message = outcome.error_message
        if outcome.success is True:
            status = "succeeded"
        elif outcome.success is None:
            status = "skipped"
        elif finished >= as_utc(current.expires_at):
            status = "failed"
            history.error_message = f"retry deadline exceeded: {outcome.error_message}"
        else:
            status = "retrying"
            current.next_attempt_at = min(
                finished + timedelta(seconds=retry_delay(settings, attempt)),
                as_utc(current.expires_at),
            )
            history.next_attempt_at = current.next_attempt_at
        history.delivery_status = status
        if status != "retrying":
            history.next_attempt_at = None
            await session.delete(current)
    logger.info(
        "alert delivery history_id=%s rule_id=%s attempt=%s status=%s",
        history_id,
        pending.rule_id,
        attempt,
        status,
    )
    return status


async def deliver_notifications(settings: Settings) -> DeliverySummary:
    """Serial dispatch; a cancelled SMTP thread finishes before releasing the lock."""
    summary = DeliverySummary()
    if _delivery_lock.locked():
        return summary
    async with _delivery_lock:
        now = utc_now()
        async with session_scope(settings=settings) as session:
            ids = list(
                (
                    await session.scalars(
                        select(AlertNotificationOutbox.history_id)
                        .where(
                            or_(
                                AlertNotificationOutbox.next_attempt_at <= now,
                                AlertNotificationOutbox.expires_at <= now,
                            )
                        )
                        .order_by(
                            AlertNotificationOutbox.created_at,
                            AlertNotificationOutbox.history_id,
                        )
                        .limit(settings.alert_delivery_batch_size)
                    )
                ).all()
            )
        for history_id in ids:
            task = asyncio.create_task(_deliver_one(history_id, settings))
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
                        func.count(AlertNotificationOutbox.history_id),
                        func.min(AlertNotificationOutbox.created_at),
                    )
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
