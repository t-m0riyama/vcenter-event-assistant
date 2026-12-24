"""状態のアラート（``rule_type: "entity_state"``）の評価（Issue #576 の計画書 2.3・2.6）。

ホストと条件（時刻の差、NTP、届かないマウント）の組ごとに 1 行を持つ。判定は ``entity_state_alert_source`` が、該当・
非該当・不明の 3 つで返す。発火も解消も、**2 回続けた観測**で同じ判定になってから行い、不明では何も変えない。不明が続けば
``stale`` にする。行は ``notify_rules`` の関数だけで変える（版の比較をすり抜けないため）。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from time import perf_counter
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertRule, AlertState
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox
from vcenter_event_assistant.services.alerting.alert_entity_resolution import IN_CHUNK_SIZE, chunks
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    AlertEvaluationDeps,
    as_utc,
    entity_condition_context_key,
)
from vcenter_event_assistant.services.alerting.notify_rules import (
    FiringCandidate,
    close_silently,
    register_closing,
    register_firings,
    stale_already_notified,
    write_state,
)
from vcenter_event_assistant.services.entity_state_alert_source import HostCondition, Unit, read_host_conditions
from vcenter_event_assistant.services.entity_state_judgement import MOUNT_CONDITION, STATE_CONDITIONS, StateJudgement
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

# 元の値は同期の間隔（既定 600 秒）でしか変わらないので、評価のジョブ（既定 60 秒）のたびには評価しない。
EVALUATION_INTERVAL = timedelta(seconds=600)
# 判定できない時間が、観測の間隔のこの倍だけ続いたら ``stale`` にする（既定 30 分）。
_STALE_INTERVALS = 3
# 不明の時間は、起動より前にさかのぼって数えない。止まっていた間は判定していないだけで、読めなかったのではない。
_PROCESS_STARTED_AT = datetime.now(timezone.utc)
# ルールの ID →（版、評価を終えた時刻）。``AlertEvaluator`` は毎回作り直されるので、ここに持つ。
_last_evaluations: dict[int, tuple[UUID, datetime]] = {}

_LABELS = {
    "time_skew": "ホストの時刻のずれ",
    "ntp_no_servers": "NTP サーバーの設定なし",
    "ntp_not_running": "NTP サービスの停止",
    MOUNT_CONDITION: "届かないマウント",
}
# ``stale`` の理由の後半。同期が止まったとは限らないので、ほかの場合があることを書く。
_STALE_NOTES = {
    "time_skew": "時刻の差がしきい値に近く判定できない場合を含みます",
    "ntp_no_servers": "NTP の設定を読めない場合を含みます",
    "ntp_not_running": "NTP の設定を読めない場合を含みます",
    MOUNT_CONDITION: "vCenter のマウントの記録が 1 件も無い場合を含みます",
}


def _conditions(rule: AlertRule) -> list[str]:
    """ルールの条件のうち、この版で判定できるもの。API は断るが、版を戻したときなどに残りうる。"""
    raw = rule.config.get("conditions")
    stored = raw if isinstance(raw, list) else []
    known = [name for name in STATE_CONDITIONS if name in stored]
    if not known or len(known) < len(stored):
        logger.warning("entity_state rule has conditions that cannot be judged rule_id=%s", rule.id)
    return known


def _max_ages(settings: Settings) -> tuple[timedelta, timedelta]:
    """（VM とホストの同期、マウントのジョブ）の、不明を ``stale`` にするまでの時間。

    観測の間隔が評価の間隔より短くても、評価の間隔で数える。評価の 1 回だけの不明で ``stale`` にしないため。
    """
    sync, mount = (
        _STALE_INTERVALS * max(timedelta(seconds=seconds), EVALUATION_INTERVAL)
        for seconds in (settings.inventory_sync_interval_seconds, settings.storage_mount_interval_seconds)
    )
    return sync, mount


def _utc_text(at: datetime | None) -> str:
    return f"{as_utc(at):%Y-%m-%d %H:%M:%S} UTC" if at is not None else "分かりません"


def _condition_text(condition: str) -> str:
    return f"条件: {_LABELS[condition]}（{condition}）"


def _details(condition: str, seen: HostCondition) -> str:
    """発火と解消の本文。NTP のサーバー名とデータストア名は、読み取りの側が渡さない。"""
    met = seen.judgement is StateJudgement.MET
    if condition == "time_skew":
        text = "ホストの時刻が vCenter とずれています" if met else "ホストの時刻のずれは、しきい値以内に戻りました"
        if seen.skew_seconds is not None:
            size = f"{abs(seen.skew_seconds):.2f} 秒"
            text = (
                f"ホストの時刻が vCenter より {size}{'進んで' if seen.skew_seconds > 0 else '遅れて'}います" if met
                else f"ホストの時刻と vCenter の差は {size}です"
            )
        if seen.threshold_seconds is not None:
            text += f"（しきい値 {seen.threshold_seconds} 秒）"
    elif condition == "ntp_no_servers":
        text = "NTP サーバーが設定されていません" if met else "NTP サーバーの設定があるか、PTP で時刻を合わせています"
    elif condition == "ntp_not_running":
        text = (
            "NTP サーバーの設定はありますが、NTP のサービスが動いていません" if met
            else "NTP のサービスが止まっている状態ではなくなりました"
        )
    else:
        text = (
            f"マウントしているのに届かないデータストアが {seen.inaccessible_mounts} 件あります" if met
            else "届かないデータストアはありません"
        )
    return f"{_condition_text(condition)}\n{text}\n確かめた時刻: {_utc_text(seen.observed_at)}"


async def _read_states(session: AsyncSession, rule: AlertRule, keys: list[str]) -> dict[str, AlertState]:
    """解消していない行の全部と、``keys`` の行。解消した行は通知履歴の保持期間まで残るので、全部は読まない。"""
    rows = await session.scalars(
        select(AlertState).where(AlertState.rule_id == rule.id, AlertState.state != "resolved").order_by(AlertState.id)
    )
    states = {row.context_key: row for row in rows}
    for batch in chunks([key for key in keys if key not in states], IN_CHUNK_SIZE):
        rows = await session.scalars(
            select(AlertState).where(AlertState.rule_id == rule.id, AlertState.context_key.in_(batch))
        )
        states.update((row.context_key, row) for row in rows)
    return states


async def _write_changes(session: AsyncSession, state: AlertState, values: Mapping[str, Any]) -> None:
    """変わる列があるときだけ行を変える。"""
    def same(old: Any, new: Any) -> bool:
        return (as_utc(old) if isinstance(old, datetime) else old) == new

    changed = {name: value for name, value in values.items() if not same(getattr(state, name), value)}
    if changed:
        await write_state(session, state, changed)


def _is_next_observation(state: AlertState, seen: HostCondition) -> bool:
    """``candidate_since`` の観測より新しい観測か。

    マウントの行の無いホストは、ホストが残っていることも、``candidate_since`` より後の同期で確かめる。マウントのジョブは
    同期より間隔が短く、ホストが消えたことを先に知るので、確かめずに解消すると、消えたホストの回復を知らせてしまう。
    """
    assert state.candidate_since is not None and seen.observed_at is not None
    since = as_utc(state.candidate_since)
    return seen.observed_at > since and (seen.host_seen_at is None or seen.host_seen_at > since)


def _is_before_the_record(state: AlertState, seen: HostCondition) -> bool:
    """行を最後に判定した後に、マウントの記録をやり直したか（vCenter の入れ替わり）。

    やり直すと行が全部消え、読めなかったマウントには持ち越す行が無い。直ったのか読めないだけなのかを、分けられない。
    """
    return seen.recorded_since is not None and seen.recorded_since >= as_utc(state.last_judged_at or state.fired_at)


async def evaluate_entity_state_rule(deps: AlertEvaluationDeps, rule: AlertRule) -> tuple[int, int]:
    """1 件のルールを評価し、知らせた発火の数と、解消した数（知らせずに解消したものを含む）を返す。"""
    now = notification_outbox.utc_now()
    revision, evaluated_at = _last_evaluations.get(rule.id, (None, now))
    # 時計を戻したとき（経過が負）は、追いつくまで待たない。
    if revision == rule.revision and timedelta(0) <= now - evaluated_at < EVALUATION_INTERVAL:
        return 0, 0
    started = perf_counter()
    async with session_scope(settings=deps.settings) as session:
        units, firings, resolutions = await _evaluate(deps, session, rule, now)
    # 確定した後に進める。失敗した回は、次の評価のジョブでやり直す。
    _last_evaluations[rule.id] = (rule.revision, now)
    logger.info(
        "entity state alerts evaluated rule_id=%s units=%d firings=%d resolutions=%d elapsed_ms=%d",
        rule.id, units, firings, resolutions, (perf_counter() - started) * 1000,
    )
    return firings, resolutions


async def _evaluate(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, now: datetime,
) -> tuple[int, int, int]:
    sync_max_age, mount_max_age = _max_ages(deps.settings)
    found = await read_host_conditions(
        session, deps.settings, _conditions(rule), now=now, sync_max_age=sync_max_age, mount_max_age=mount_max_age,
    )
    units: dict[str, tuple[Unit, HostCondition]] = {
        entity_condition_context_key(*unit): (unit, seen) for unit, seen in found.items()
    }
    states = await _read_states(
        session, rule, [key for key, (_, seen) in units.items() if seen.judgement is StateJudgement.MET],
    )
    resolutions = 0
    # 判定の対象から外れた行を、先に知らせずに解消する。後にすると、不明として ``stale`` を知らせてしまう。
    # 種類を変えたルールに残った、対象を列に持たない行もここで閉じる。
    for key, state in states.items():
        if state.state != "resolved" and key not in units:
            resolutions += state.state != "pending"
            await close_silently(deps, session, rule, state, extra_context={})

    firing: list[FiringCandidate] = []
    going_stale: list[tuple[AlertState, str, timedelta]] = []
    for key, (unit, seen) in units.items():
        existing = states.get(key)
        if existing is None and seen.judgement is not StateJudgement.MET:
            continue
        vcenter_id, moid, condition = unit
        state = existing or AlertState(
            rule_id=rule.id, context_key=key, vcenter_id=vcenter_id, entity_moid=moid, condition=condition,
        )
        name = seen.host_name or state.entity_name
        label = f"{name or moid}（{seen.vcenter_name}）"
        limit = mount_max_age if condition == MOUNT_CONDITION else sync_max_age
        # 1 回目の観測が古くなった ``pending``。知らせていない行なので、アプリの起動の時刻は見ない。
        expired = state.state == "pending" and now - as_utc(state.last_judged_at or state.fired_at) >= limit
        if seen.judgement is StateJudgement.UNKNOWN or (existing and _is_before_the_record(existing, seen)):
            if expired:
                await write_state(session, state, {"state": "resolved", "resolved_at": now, "candidate_since": None})
            elif state.state == "firing":
                since = max(as_utc(state.last_judged_at or state.fired_at), _PROCESS_STARTED_AT)
                if now - since >= limit:
                    going_stale.append((state, condition, limit))
            continue

        observed = {"last_judged_at": seen.observed_at, "entity_name": name, "resource_label": label}
        context = {"resource_label": label, "details": _details(condition, seen)}
        if seen.judgement is StateJudgement.MET:
            if state.state in ("firing", "stale"):
                # ``stale`` から戻るときは知らせない。同期が止まるたびに、ホストの数だけ 2 通ずつ出るのを避ける。
                await _write_changes(session, state, {**observed, "state": "firing", "candidate_since": None})
            elif state.state != "pending" or expired:
                # 1 回目の観測（前の 1 回目から間が空きすぎたときも、数え直す）。発火の時刻はまだ無いので、観測の時刻を
                # 仮に入れる（列は NULL を許さない）。
                await write_state(session, state, {
                    **observed, "state": "pending", "fired_at": seen.observed_at, "candidate_since": seen.observed_at,
                    "resolved_at": None,
                })
            elif _is_next_observation(state, seen):
                firing.append(FiringCandidate(
                    state, "new", {**observed, "fired_at": now, "candidate_since": None}, context,
                ))
        elif state.state == "pending":
            await write_state(session, state, {
                **observed, "state": "resolved", "resolved_at": now, "candidate_since": None,
            })
        elif state.state in ("firing", "stale"):
            if state.candidate_since is None:
                await write_state(session, state, {**observed, "candidate_since": seen.observed_at})
            elif _is_next_observation(state, seen):
                resolutions += 1
                await register_closing(
                    deps, session, rule, state, to="resolved", extra_context=context,
                    values={**observed, "candidate_since": None},
                )
            else:
                await _write_changes(session, state, observed)
    notified = await stale_already_notified(
        session, rule.id, [state for state, _, _ in going_stale], batch_size=IN_CHUNK_SIZE,
    )
    for state, condition, limit in going_stale:
        if state.context_key in notified:
            # 同じ発火の中の 2 回目から。読めたり読めなかったりするホストで、繰り返し知らせない。
            await write_state(session, state, {"state": "stale", "candidate_since": None})
        else:
            await _to_stale(deps, session, rule, state, condition, limit)
    return len(units), await register_firings(deps, session, rule, firing), resolutions


async def _to_stale(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, state: AlertState, condition: str,
    limit: timedelta,
) -> None:
    minutes = round(limit / timedelta(minutes=1))
    await register_closing(
        deps, session, rule, state, to="stale", values={"candidate_since": None},
        extra_context={
            "resource_label": state.resource_label,
            "stale_reason": f"{minutes} 分以上、状態を判定できていません。{_STALE_NOTES[condition]}",
            "details": f"{_condition_text(condition)}\n最後に判定できた観測: {_utc_text(state.last_judged_at)}",
        },
    )
