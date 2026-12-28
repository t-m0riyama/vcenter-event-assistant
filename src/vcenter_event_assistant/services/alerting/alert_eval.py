"""アラートルール評価のオーケストレーション。

有効な ``AlertRule`` を種別ごとに評価し、状態・履歴・永続送信予定を保存する。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertEventPatternUnit, AlertRule, AlertState
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    MANUALLY_RESOLVABLE_RULE_TYPES,
    AlertEvaluationDeps,
    PendingAlertNotification,
    alert_target_values,
)
from vcenter_event_assistant.services.alerting.alert_eval_baseline_unusual import (
    evaluate_baseline_unusual_rule,
)
from vcenter_event_assistant.services.alerting.alert_eval_entity_state import (
    evaluate_entity_state_rule,
)
from vcenter_event_assistant.services.alerting.alert_eval_event_pattern import (
    evaluate_event_pattern_rule,
)
from vcenter_event_assistant.services.alerting.alert_eval_event_score import (
    evaluate_event_score_rule,
)
from vcenter_event_assistant.services.alerting.alert_eval_metric import (
    evaluate_metric_threshold_rule,
)
from vcenter_event_assistant.services.alerting.notification_outbox import (
    enqueue_notification,
    with_resource_label,
)
from vcenter_event_assistant.services.alerting.notify_rules import (
    AlertStateChanged,
    known_targets,
    register_closing,
    retry_if_changed,
    write_state,
)
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

RuleEvaluator = Callable[[AlertEvaluationDeps, AlertRule], Awaitable[tuple[int, int]]]

_RULE_EVALUATORS: dict[str, RuleEvaluator] = {
    "baseline_unusual": evaluate_baseline_unusual_rule,
    "entity_state": evaluate_entity_state_rule,
    "event_pattern": evaluate_event_pattern_rule,
    "event_score": evaluate_event_score_rule,
    "metric_threshold": evaluate_metric_threshold_rule,
}


@dataclass
class AlertEvalSummary:
    """1 回の evaluate_all 実行結果の要約。"""

    rules_enabled: int = 0
    firings: int = 0
    resolutions: int = 0


def _pending_from_notify_args(
    rule: AlertRule,
    state: AlertState,
    extra_context: dict[str, Any],
    targets: list[str],
) -> PendingAlertNotification:
    """手動の解消の通知。``targets`` が空なら、送らずに履歴だけを残す。"""
    level = getattr(rule, "alert_level", None) or "warning"
    return PendingAlertNotification(
        rule_id=rule.id,
        rule_name=rule.name,
        rule_type=rule.rule_type,
        alert_level=str(level),
        state=state.state,
        context_key=state.context_key,
        fired_at=state.fired_at,
        resolved_at=state.resolved_at,
        extra_context=extra_context,
        **alert_target_values(state),
        targets=tuple(targets),
        notify_reason=None if targets else "not_opened",
        reason="manual",
    )


class AlertEvaluator:
    """全有効アラートルールの評価と通知登録を担うファサード。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._last_summary = AlertEvalSummary()

    async def evaluate_all(self) -> AlertEvalSummary:
        """全有効ルールを評価する。"""
        summary = AlertEvalSummary()
        async with session_scope(settings=self._settings) as session:
            res = await session.execute(
                select(AlertRule).where(AlertRule.is_enabled.is_(True))
            )
            rules = res.scalars().all()

        summary.rules_enabled = len(rules)
        # 平常との比較は、集計のジョブが終わるのを待つことがある。ほかのルールを待たせないよう、最後に評価する。
        rules = sorted(rules, key=lambda rule: rule.rule_type == "baseline_unusual")
        shared: dict[str, Any] = {}
        for rule in rules:
            deps = AlertEvaluationDeps(
                settings=self._settings, enqueue=self._enqueue_notification, shared=shared
            )
            try:
                evaluator_fn = _RULE_EVALUATORS.get(rule.rule_type)
                if evaluator_fn is None:
                    firings, resolutions = 0, 0
                else:
                    firings, resolutions = await evaluator_fn(deps, rule)
                summary.firings += firings
                summary.resolutions += resolutions
            except AlertStateChanged:
                # 評価が読んだ後に手動の解消が確定した。想定内で、次の評価でやり直す（例外の文は鍵なので書かない）。
                logger.info("alert state changed during evaluation; deferred rule_id=%s", rule.id)
            except Exception as e:
                logger.error(
                    "Error evaluating rule %s (%s): %s",
                    rule.name,
                    rule.id,
                    e,
                    exc_info=True,
                )
                continue

        logger.info(
            "alert evaluation complete rules_enabled=%s firings=%s resolutions=%s",
            summary.rules_enabled,
            summary.firings,
            summary.resolutions,
        )
        self._last_summary = summary
        return summary

    async def resolve_event_score_manually(
        self, rule_id: int, context_key: str
    ) -> None:
        """既存のイベントスコア用の呼び出し口から手動解消する。"""
        await self.resolve_event_alert_manually(rule_id, context_key)

    async def resolve_event_alert_manually(self, rule_id: int, context_key: str) -> None:
        """イベントの発火中アラートを手動で解消し、回復通知を登録する。

        評価と重なったら読み直してやり直す（計画書 2.6 の版の比較）。3 回続けて重なったら ``AlertStateChanged`` を
        出す。対象を列に持つ行（Issue #576）で、発火を知らせていなければ、回復を送らずに履歴だけを残す。
        """
        await retry_if_changed(lambda: self._resolve_once(rule_id, context_key))

    async def _resolve_once(self, rule_id: int, context_key: str) -> None:
        async with session_scope(settings=self._settings) as session:
            rule = await session.get(AlertRule, rule_id)
            if rule is None:
                raise LookupError("alert rule not found")
            if rule.rule_type not in MANUALLY_RESOLVABLE_RULE_TYPES:
                raise ValueError(
                    "manual resolve is only supported for event_score and event_pattern rules"
                )

            res = await session.execute(
                select(AlertState).where(
                    AlertState.rule_id == rule_id,
                    AlertState.context_key == context_key,
                    AlertState.state == "firing",
                )
            )
            state = res.scalar_one_or_none()
            if state is None:
                raise LookupError("no firing alert state for this rule and context")

            if state.vcenter_id is not None:
                # 鍵は UUID を含むので、表記と条件で書く。
                label = state.resource_label or state.entity_name or state.entity_moid
                target = " / ".join(part for part in (label, state.condition) if part)
                deps = AlertEvaluationDeps(settings=self._settings, enqueue=self._enqueue_notification)
                await register_closing(
                    deps, session, rule, state, to="resolved",
                    extra_context={"details": f"Alert manually resolved for: {target or context_key}"}, reason="manual",
                )
                return

            now = datetime.now(timezone.utc)
            recipients = known_targets(state)
            # 行を先に、単位を後に変える（評価と同じ順。``write_assigned``）。
            await write_state(session, state, {"state": "resolved", "resolved_at": now, "open_targets": []})
            # まとめるルール（Issue #573 の PR F2）では、この行に写した発火中の単位をすべて解消する。host の
            # ルールのホストの鍵と同じく、単位は新しい検知が無いかぎり解消のまま。守りとして、行の鍵と同じホストの
            # 鍵の単位も拾う（写した鍵が欠けていても、ホストの鍵の行の手動の解消が単位に届く）。
            if rule.rule_type == "event_pattern":
                units = await session.scalars(select(AlertEventPatternUnit).where(
                    AlertEventPatternUnit.rule_id == rule_id,
                    or_(
                        AlertEventPatternUnit.group_key == context_key,
                        AlertEventPatternUnit.context_key == context_key,
                    ),
                    AlertEventPatternUnit.state == "firing",
                ))
                for unit in units:
                    unit.state = "resolved"
                    unit.resolved_at = now
            await session.flush()

            target = "event pattern" if rule.rule_type == "event_pattern" else "event type"
            pending = _pending_from_notify_args(
                rule,
                state,
                {
                    "details": (
                        f"Alert manually resolved for {target}: {context_key}"
                    ),
                },
                recipients,
            )
            # 共通の対象の鍵（Issue #573 の PR F）では、鍵に加えて「クラスタ cl01」のような表記を本文に出す。
            # ホストの鍵とほかの種別では、本文も保存する内容も今までと同じ。
            labelled = await with_resource_label(session, pending)
            if labelled is not pending:
                label = labelled.extra_context["resource_label"]
                details = f"{labelled.extra_context['details']} ({label})"
                pending = replace(labelled, extra_context={**labelled.extra_context, "details": details})
            await self._enqueue_notification(pending, session)

    async def _enqueue_notification(
        self,
        pending: PendingAlertNotification,
        session: AsyncSession,
    ) -> None:
        """Persist delivery intent in the alert state's transaction; never send SMTP here."""
        await enqueue_notification(session, self._settings, pending)
