"""イベントスコア型アラートルールの評価。"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertRule, AlertState, EventRecord
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval_common import AlertEvaluationDeps, as_utc
from vcenter_event_assistant.services.alerting.alert_eval_event_score_config import (
    EVENT_SCORE_KEY_BY,
    event_eval_window_start,
    event_score_should_notify,
    merge_latest_qualifying_by_event_type,
    parse_event_score_rule_config,
)
from vcenter_event_assistant.services.alerting.alert_eval_event_score_entity import (
    close_rows_silently,
    evaluate_by_entity,
)

logger = logging.getLogger("vcenter_event_assistant.services.alerting.alert_eval")


async def _update_unless_changed(session: AsyncSession, current: AlertState, values: dict[str, Any]) -> bool:
    """行の状態が、この評価が読んだときのままなら更新する。読んだ後に手動の解消が確定していれば False。

    False の鍵は通知も基準の時刻も進めず、次の評価に回す（解消済みの行に発火を登録したり、イベントを通知せずに
    数え終えたりしない。Issue #698）。属性への代入は、id だけを条件に後から flush されるので使わない。
    ``evaluate`` は、変更として残さずに ``current`` へ値を写す（0 行でも写すので、False の後は ``current`` を使わない）。
    """
    result = await session.execute(
        update(AlertState)
        .where(AlertState.id == current.id, AlertState.state == current.state)
        .values(**values)
        .execution_options(synchronize_session="evaluate")
    )
    if result.rowcount:
        return True
    logger.info("event_score state changed during evaluation; deferred rule_id=%s", current.rule_id)
    return False


async def evaluate_event_score_rule(
    deps: AlertEvaluationDeps,
    rule: AlertRule,
) -> tuple[int, int]:
    """event_score ルールを 1 件評価する。"""
    parsed = parse_event_score_rule_config(rule.config)
    if parsed is None:
        logger.warning("event_score rule=%s id=%s: invalid config", rule.name, rule.id)
        return 0, 0
    if parsed.by_entity:
        return await evaluate_by_entity(deps, rule, parsed)
    if rule.config.get("key_by", "event_type") not in EVENT_SCORE_KEY_BY:
        # 前の版の API は知らない項目を断らなかった。飛ばすと知らせが止まるので、今までと同じ種別ごとで続ける。
        logger.warning("event_score rule=%s id=%s: unknown key_by; evaluated by event type", rule.name, rule.id)

    settings = deps.settings
    lookback_hours = settings.alert_event_eval_lookback_hours
    now = datetime.now(timezone.utc)
    window_start = event_eval_window_start(now=now, lookback_hours=lookback_hours)
    threshold = parsed.threshold
    cooldown = parsed.cooldown_minutes
    firings = 0

    async with session_scope(settings=deps.settings) as session:
        res = await session.execute(
            select(
                EventRecord.event_type,
                EventRecord.occurred_at,
                EventRecord.message,
                EventRecord.notable_score,
            ).where(
                EventRecord.notable_score >= threshold,
                EventRecord.occurred_at >= window_start,
            )
        )
        records = res.all()
        rows = [(record.event_type, as_utc(record.occurred_at)) for record in records]
        merged = merge_latest_qualifying_by_event_type(rows)

        event_details: dict[str, tuple[str, int]] = {}
        for record in records:
            event_type = record.event_type
            occurred_at = as_utc(record.occurred_at)
            if merged.get(event_type) == occurred_at:
                event_details[event_type] = (record.message, record.notable_score)

        logger.debug(
            "event_score rule=%s lookback_hours=%s window_start=%s qualifying_types=%s",
            rule.name,
            lookback_hours,
            window_start.isoformat(),
            len(merged),
        )

        res = await session.execute(select(AlertState).where(AlertState.rule_id == rule.id))
        states = {state.context_key: state for state in res.scalars().all()}
        # 対象ごとから種別ごとに戻したルールの、対象ごとの行（``vcenter_id`` がある）を閉じる。
        resolutions = await close_rows_silently(deps, session, rule, [
            state for state in states.values() if state.vcenter_id is not None and state.state == "firing"
        ])

        for event_type, last_at in merged.items():
            last_at = as_utc(last_at)
            current = states.get(event_type)
            if event_score_should_notify(
                current_state=current.state if current else None,
                last_notified_at=(
                    as_utc(current.last_notified_at)
                    if current and current.last_notified_at
                    else None
                ),
                last_qualifying_at=last_at,
                last_fired_qualifying_at=(
                    as_utc(current.fired_at) if current and current.fired_at else None
                ),
                now=now,
                cooldown_minutes=cooldown,
            ):
                message, score = event_details.get(event_type, ("", 0))
                if not current:
                    notify_state = AlertState(
                        rule_id=rule.id,
                        state="firing",
                        context_key=event_type,
                        fired_at=last_at,
                        last_notified_at=now,
                    )
                    session.add(notify_state)
                    await session.flush()
                else:
                    if not await _update_unless_changed(session, current, {
                        "state": "firing", "fired_at": last_at, "last_notified_at": now, "resolved_at": None,
                    }):
                        continue
                    notify_state = current
                deps.queue_notify(
                    rule,
                    notify_state,
                    {
                        "details": (
                            f"Notable event detected: {message} "
                            f"(Score: {score})"
                        ),
                    },
                )
                firings += 1
            elif current and current.state == "firing" and last_at > as_utc(current.fired_at):
                # 最後に数えたイベントの時刻。しきい値の変更などで最新のイベントが外れても戻さない
                # （戻すと、手で解消した後に、数え終えたイベントで再び発火する。Issue #698）。
                await _update_unless_changed(session, current, {"fired_at": last_at})

        await deps.persist_pending(session)

    return firings, resolutions
