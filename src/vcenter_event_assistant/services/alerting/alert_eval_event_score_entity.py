"""対象ごとに発火するイベントスコアのルール（``config.key_by: "entity"``）の評価（Issue #576 の計画書 2.2・2.6）。

vCenter・主な対象・イベントの種別の組ごとに 1 行を持つ。種別ごとの評価（``alert_eval_event_score``）と違い、窓から
イベントが消えたら知らせずに解消し、発火の通知に上限を掛ける。イベントは鍵ごとの最新の時刻だけを集計で読み、本文は
通知する行の分だけを読む。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertRule, AlertState, EventRecord, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox
from vcenter_event_assistant.services.alerting.alert_entity_resolution import IN_CHUNK_SIZE, chunks
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    AlertEvaluationDeps,
    as_utc,
    entity_condition_context_key,
)
from vcenter_event_assistant.services.alerting.alert_eval_event_score_config import (
    EventScoreEvalConfig,
    event_eval_window_start,
)
from vcenter_event_assistant.services.alerting.notify_rules import FiringCandidate, close_silently, register_firings

# ``timedelta`` で表せる最大の分。API は再通知の間隔の上限を決めていないので、超えたらここまでに丸める。
_MAX_COOLDOWN_MINUTES = timedelta.max // timedelta(minutes=1)

# (vCenter, 主な対象の moid。無ければ空, イベントの種別)
_Unit = tuple[UUID, str, str]


@dataclass(frozen=True)
class _LatestEvent:
    id: int
    entity_name: str | None
    vcenter_name: str


async def _latest_times(
    session: AsyncSession, threshold: int, window_start: datetime,
) -> dict[_Unit, datetime]:
    """窓の中の、しきい値以上のイベントの、単位ごとの最新の時刻。"""
    # スコアは式にして索引を使わせず、種別から並べる。SQLite は、どちらかを外すと、時刻の索引ではなくスコアか対象の索引で
    # 保持期間の全部のイベントをたどる（合成データの 100 万行で約 0.1 秒が 1〜3 秒になる）。
    rows = await session.execute(
        select(
            EventRecord.vcenter_id, EventRecord.entity_moid, EventRecord.event_type, func.max(EventRecord.occurred_at),
        )
        .where(EventRecord.notable_score + 0 >= threshold, EventRecord.occurred_at >= window_start)
        .group_by(EventRecord.event_type, EventRecord.vcenter_id, EventRecord.entity_moid)
    )
    latest: dict[_Unit, datetime] = {}
    for vcenter_id, moid, event_type, last_at in rows:
        # moid の NULL と空文字は同じ鍵になるので、ここで 1 つにする。
        unit = (vcenter_id, moid or "", event_type)
        latest[unit] = max(as_utc(last_at), latest.get(unit, as_utc(last_at)))
    return latest


async def _latest_events(
    session: AsyncSession, threshold: int, units: dict[_Unit, datetime],
) -> dict[_Unit, _LatestEvent]:
    """単位ごとの最新のイベント（同じ時刻なら id の大きいもの）。時刻の索引で引き、単位は手元で合わせる。"""
    found: dict[_Unit, _LatestEvent] = {}
    for times in chunks(sorted(set(units.values())), IN_CHUNK_SIZE):
        rows = await session.execute(
            select(
                EventRecord.id, EventRecord.vcenter_id, EventRecord.entity_moid, EventRecord.event_type,
                EventRecord.occurred_at, EventRecord.entity_name, VCenter.name,
            )
            .join(VCenter, VCenter.id == EventRecord.vcenter_id)
            .where(EventRecord.occurred_at.in_(times), EventRecord.notable_score >= threshold)
            .order_by(EventRecord.id)
        )
        for event_id, vcenter_id, moid, event_type, occurred_at, name, vcenter_name in rows:
            unit = (vcenter_id, moid or "", event_type)
            if units.get(unit) == as_utc(occurred_at):
                found[unit] = _LatestEvent(event_id, name or None, vcenter_name)
    return found


async def _read_states(session: AsyncSession, rule: AlertRule, keys: Iterable[str]) -> dict[str, AlertState]:
    """発火中の行と、``keys`` の行。解消した行は通知履歴の保持期間まで残るので、全部は読まない。"""
    rows = await session.scalars(
        select(AlertState).where(AlertState.rule_id == rule.id, AlertState.state == "firing").order_by(AlertState.id)
    )
    states = {row.context_key: row for row in rows}
    for batch in chunks([key for key in keys if key not in states], IN_CHUNK_SIZE):
        rows = await session.scalars(
            select(AlertState).where(AlertState.rule_id == rule.id, AlertState.context_key.in_(batch))
        )
        states.update((row.context_key, row) for row in rows)
    return states


async def close_rows_silently(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, rows: Collection[AlertState],
) -> int:
    """発火中の行を、知らせずに解消する。鍵の切り替えで形が合わなくなった行と、窓からイベントが消えた行。"""
    for row in rows:
        await close_silently(deps, session, rule, row, extra_context={})
    return len(rows)


def _candidate(
    rule: AlertRule, key: str, unit: _Unit, state: AlertState | None, last_at: datetime, event: _LatestEvent,
) -> FiringCandidate:
    vcenter_id, moid, event_type = unit
    name = None
    if moid:
        # 最新のイベントに名前が無くても、前に分かった名前は消さない。
        name = event.entity_name or (state.entity_name if state is not None else None)
    label = f"{name or moid}（{event.vcenter_name}）" if moid else event.vcenter_name
    kind = "repeat" if state is not None and state.state == "firing" else "new"
    return FiringCandidate(
        state or AlertState(
            rule_id=rule.id, context_key=key, vcenter_id=vcenter_id, entity_moid=moid or None, condition=event_type,
        ),
        kind,
        {"fired_at": last_at, "entity_name": name, "resource_label": label},
        {"resource_label": label},
    )


async def evaluate_by_entity(
    deps: AlertEvaluationDeps, rule: AlertRule, config: EventScoreEvalConfig,
) -> tuple[int, int]:
    """1 件のルールを評価し、知らせた発火の数と、知らせずに解消した数を返す。

    読んだ後に手動の解消が確定していれば ``AlertStateChanged`` を出し、ルールの評価を丸ごと戻す。
    """
    now = notification_outbox.utc_now()
    window_start = event_eval_window_start(now=now, lookback_hours=deps.settings.alert_event_eval_lookback_hours)
    async with session_scope(settings=deps.settings) as session:
        latest = await _latest_times(session, config.threshold, window_start)
        units = {entity_condition_context_key(vc, moid, kind): (vc, moid, kind) for vc, moid, kind in latest}
        states = await _read_states(session, rule, units)
        # 解消を先にする（「ほかに N 件が発火しています」に、この評価で閉じる行を数えない）。
        # 種別ごとの行（``vcenter_id`` が NULL）は、鍵の形が合わなくなった行として同じく閉じる。
        resolutions = await close_rows_silently(
            deps, session, rule,
            [row for key, row in states.items() if row.state == "firing" and (row.vcenter_id is None or key not in units)],
        )

        # 最後に数えたイベントより新しいイベントがあるものだけ（Issue #698 と同じ基準）。
        changed = {
            key: unit for key, unit in units.items()
            if (state := states.get(key)) is None or latest[unit] > as_utc(state.fired_at)
        }
        events = await _latest_events(session, config.threshold, {unit: latest[unit] for unit in changed.values()})
        event_ids = {key: events[unit].id for key, unit in changed.items() if unit in events}

        async def load_details(sent: Sequence[FiringCandidate]) -> dict[str, str]:
            ids = {event_ids[candidate.state.context_key]: candidate.state for candidate in sent}
            rows = await session.execute(
                select(EventRecord.id, EventRecord.message, EventRecord.notable_score).where(EventRecord.id.in_(ids))
            )
            return {
                ids[event_id].context_key: (
                    f"Notable event detected: {message} (Score: {score})\nイベント種別: {ids[event_id].condition}"
                )
                for event_id, message, score in rows
            }

        firings = await register_firings(
            deps, session, rule,
            [
                _candidate(rule, key, changed[key], states.get(key), latest[changed[key]], events[changed[key]])
                for key in event_ids
            ],
            cooldown=timedelta(minutes=min(config.cooldown_minutes, _MAX_COOLDOWN_MINUTES)), load_details=load_details,
        )
    return firings, resolutions
