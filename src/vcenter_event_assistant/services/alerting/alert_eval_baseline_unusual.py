"""平常との比較のアラート（``rule_type: "baseline_unusual"``）の評価（Issue #576 の計画書 2.4・2.6）。

vCenter とイベントの種別の組ごとに 1 行を持つ。今の時間帯か 1 つ前の時間帯が、過去の週の同じ曜日・同じ時間帯より多ければ
発火し、どちらも多くなければ**知らせずに**解消する。判定できない間は何も変えず、2 時間続いたら知らせずに解消する
（発火のもとになった時間帯が、もう窓に無いため）。間が 2 時間以上あいた後の「多い」は、続きではなく新しい発火とする。``pending`` と ``stale`` は使わない。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone, tzinfo
from time import perf_counter
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertRule, AlertState, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins.registry import get_collector_registry
from vcenter_event_assistant.services.alerting import notification_outbox
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    AlertEvaluationDeps,
    as_utc,
    entity_condition_context_key,
)
from vcenter_event_assistant.services.alerting.notify_rules import (
    FiringCandidate,
    close_rows_silently,
    read_rule_states,
    register_firings,
    write_state,
)
from vcenter_event_assistant.services.baseline.compare import (
    UnusualEventType,
    UnusualEventTypes,
    read_unusual_event_types,
)
from vcenter_event_assistant.services.baseline.hours import HOUR
from vcenter_event_assistant.services.baseline.rollup import ROLLUP_INTERVAL_SECONDS
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone

logger = logging.getLogger(__name__)

# 集計は 10 分ごとにしか変わらないので、評価のジョブ（既定 60 秒）のたびには評価しない。
EVALUATION_INTERVAL = timedelta(seconds=ROLLUP_INTERVAL_SECONDS)
# 最後に判定できてから、これだけたつと、発火の続きとはみなさない。
_UNKNOWN_LIMIT = timedelta(hours=2)
# 判定できない時間は、起動より前にさかのぼって数えない（止まっていた間は、判定していないだけ）。
_PROCESS_STARTED_AT = datetime.now(timezone.utc)
# ルールの ID →（版、評価を終えた時刻）。``AlertEvaluator`` は毎回作り直されるので、ここに持つ。
_last_evaluations: dict[int, tuple[UUID, datetime]] = {}


def _excluded_types(rule: AlertRule) -> set[str]:
    """除く種別。API は断るが、前の版などで入った使えない値は無視する。"""
    raw = rule.config.get("exclude_event_types", [])
    usable = {item for item in raw if isinstance(item, str)} if isinstance(raw, list) else set()
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        logger.warning("baseline_unusual rule has unusable exclude_event_types rule_id=%s", rule.id)
    return usable


def _details(event_type: str, hit: UnusualEventType, tz: tzinfo) -> str:
    """本文。件名は vCenter の名前だけなので、種別をここに書く。"""
    past = f"過去 {hit.band.weeks} 週の同じ曜日・同じ時間帯"
    if hit.band.high == 0:
        usual = f"平常: {past}には、1 件もありませんでした"
    else:
        counts = f"{hit.band.high:g}" if hit.band.low == hit.band.high else f"{hit.band.low:g}〜{hit.band.high:g}"
        usual = f"平常: {counts} 件（{past}。中央値 {hit.band.median:g} 件）"
    return (
        f"イベントの種別: {event_type}\n"
        f"平常より多く発生しています: {hit.hour_start.astimezone(tz):%Y-%m-%d %H:%M %Z} からの 1 時間に {hit.count} 件"
        f"（発火の時点までの集計）\n{usual}"
    )


def _is_own_row(state: AlertState) -> bool:
    """この種類の評価が作った行か。種類を変えたルールには、前の種類の行が残る。

    状態のアラートにも moid の無い行（vCenter の証明書など）があるので、鍵を作り直して比べる。対象の分からないイベントの、
    対象ごとの ``event_score`` の行は鍵も同じになるが、``last_judged_at`` を書かない。
    """
    return (
        state.vcenter_id is not None and state.condition is not None and state.last_judged_at is not None
        and state.context_key == entity_condition_context_key(state.vcenter_id, None, state.condition)
    )


def _is_collecting(collector_id: str) -> bool:
    """イベントのコレクタが、時間帯ごとに取った記録を付けうるか。無効にした・外したものと、間隔が 1 時間を超えるものは除く。"""
    try:
        registration = get_collector_registry().get(collector_id)
    except RuntimeError:  # アプリの外（一覧がまだ無い）。取った記録の新しさだけで決める
        return True
    if registration is None or registration.status == "disabled":
        return False
    return registration.config is None or registration.config.interval_seconds <= HOUR.total_seconds()


async def _judge(deps: AlertEvaluationDeps, session: AsyncSession, now: datetime) -> UnusualEventTypes:
    """平常との比較の判定。除く種別のほかはどのルールでも同じなので、1 回の評価の中で使い回す。"""
    if "baseline_unusual" not in deps.shared:
        deps.shared["baseline_unusual"] = await read_unusual_event_types(
            session, deps.settings, now=now, is_collecting=_is_collecting,
        )
    return deps.shared["baseline_unusual"]


async def evaluate_baseline_unusual_rule(deps: AlertEvaluationDeps, rule: AlertRule) -> tuple[int, int]:
    """1 件のルールを評価し、知らせた発火の数と、知らせずに解消した数を返す。"""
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
        "baseline alerts evaluated rule_id=%s unusual=%d firings=%d resolutions=%d elapsed_ms=%d",
        rule.id, units, firings, resolutions, (perf_counter() - started) * 1000,
    )
    return firings, resolutions


async def _evaluate(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, now: datetime,
) -> tuple[int, int, int]:
    excluded = _excluded_types(rule)
    seen = UnusualEventTypes({}, frozenset(), now)
    names: dict[UUID, str] = {}
    if deps.settings.baseline_enabled:
        seen = await _judge(deps, session, now)
        names = dict((await session.execute(
            select(VCenter.id, VCenter.name).where(VCenter.is_enabled.is_(True))
        )).tuples().all())
    units = {
        entity_condition_context_key(vcenter_id, None, event_type): (vcenter_id, event_type, hit)
        for (vcenter_id, event_type), hit in seen.found.items()
        if vcenter_id in names and event_type not in excluded
    }
    states = await read_rule_states(session, rule, units)

    def is_over(key: str, state: AlertState) -> bool:
        if not _is_own_row(state) or state.vcenter_id not in names or state.condition in excluded:
            return True  # 判定の対象から外れた行。まだ多いままでも閉じる
        last_judged_at = as_utc(state.last_judged_at or state.fired_at)
        if key in units:
            # 間があきすぎた行は閉じて、下で新しい発火として知らせる（止めていた間に終わった異常の続きとみなすと、見逃す）。
            return now - last_judged_at >= _UNKNOWN_LIMIT
        if state.vcenter_id in seen.judged and (state.vcenter_id, state.condition) not in seen.undecided:
            return True
        return now - max(last_judged_at, _PROCESS_STARTED_AT) >= _UNKNOWN_LIMIT

    # 解消を先にする（「ほかに N 件が発火しています」に、この評価で閉じる行を数えない）。
    resolutions = await close_rows_silently(deps, session, rule, [row for key, row in states.items() if is_over(key, row)])

    tz, _ = resolve_digest_timezone(deps.settings)
    firing: list[FiringCandidate] = []
    for key, (vcenter_id, event_type, hit) in units.items():
        state = states.get(key) or AlertState(rule_id=rule.id, context_key=key)
        # 解消した行を使い直すときも、対象の列を全部入れ直す。
        observed = {
            "vcenter_id": vcenter_id, "entity_moid": None, "entity_name": None, "condition": event_type, "stage": None,
            "resource_label": names[vcenter_id], "last_judged_at": seen.judged_at,
        }
        if state.state == "firing":
            await write_state(session, state, observed)
        else:
            firing.append(FiringCandidate(
                state, "new", {**observed, "fired_at": now},
                {"resource_label": names[vcenter_id], "details": _details(event_type, hit, tz)},
            ))
    return len(units), await register_firings(deps, session, rule, firing), resolutions
