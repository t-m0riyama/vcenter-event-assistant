"""メトリクス閾値型アラートルールの評価。"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from itertools import batched
from typing import Any

from sqlalchemy import ColumnElement, case, desc, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from vcenter_event_assistant.db.models import AlertRule, AlertState, MetricSample
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.db.sqlite_hints import indexed_by
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    AlertEvaluationDeps,
    as_utc,
    clear_alert_target,
    metric_context_key,
)
from vcenter_event_assistant.services.alerting.metric_run import (
    RECENT_POINTS,
    MetricPoint,
    MetricRun,
    duration_minutes,
    gap_limit,
    measure_run,
    next_action,
)
from vcenter_event_assistant.services.alerting.notify_rules import (
    close_target_rows,
    known_targets,
    mark_notified,
    queue_closing,
    stale_already_notified,
    write_assigned,
)
from vcenter_event_assistant.services.metric_vcenter_filter import metric_vcenter_clause, pin_metric_covering_index

logger = logging.getLogger("vcenter_event_assistant.services.alerting.alert_eval")

METRIC_SERIES_INDEX = "ix_metric_samples_vcenter_entity_metric_sampled"
# さかのぼって読む問い合わせ 1 回の系列の数。1 系列で変数を 3 つまで使う（SQLite・PostgreSQL の上限は約 3.2 万）。
_SERIES_PER_QUERY = 1000
_OLDEST = datetime(1970, 1, 1, tzinfo=timezone.utc)


async def _read_points(
    session: AsyncSession, samples: Sequence[MetricSample], floors: Mapping[int, datetime] | None = None,
) -> dict[int, list[MetricPoint]]:
    """系列ごとに、最新の点（``samples``）からさかのぼった点を新しい順に返す。鍵は最新の点の id。

    ``floors`` が無ければ新しい 20 点（期間では絞らない）。あれば、その時刻までの点と、その前の 1 点。
    系列ごとに問い合わせず、最新の点の行から索引 ``ix_metric_samples_vcenter_entity_metric_sampled`` で
    まとめて引く。行番号（``row_number``）で切ると、保持期間の全部の点を読むので使わない。
    """
    points: dict[int, list[MetricPoint]] = {}
    for batch in batched(samples, _SERIES_PER_QUERY):
        latest, older, edge = aliased(MetricSample), aliased(MetricSample), aliased(MetricSample)

        def same_series(point: Any, latest: Any = latest) -> list[ColumnElement[bool]]:
            return [
                point.vcenter_id == latest.vcenter_id,
                point.entity_moid == latest.entity_moid,
                point.metric_key == latest.metric_key,
                # 評価の途中で入った新しい点を混ぜない。
                point.sampled_at <= latest.sampled_at,
            ]

        # 読む範囲の始まりにする 1 点。無ければ（点が足りない系列）、あるだけ読む。
        edge_time = select(edge.sampled_at).where(*same_series(edge)).order_by(desc(edge.sampled_at)).limit(1)
        if floors is None:
            edge_time = edge_time.offset(RECENT_POINTS - 1)
        else:
            time_type = MetricSample.sampled_at.type
            floor = case(
                {sample.id: literal(floors[sample.id], time_type) for sample in batch}, value=latest.id,
            )
            edge_time = edge_time.where(edge.sampled_at < floor)
        rows = await session.execute(
            select(latest.id, older.sampled_at, older.value)
            .join(older, same_series(older)[0])
            .where(
                latest.id.in_([sample.id for sample in batch]),
                *same_series(older)[1:],
                older.sampled_at >= func.coalesce(
                    edge_time.correlate(latest).scalar_subquery(), literal(_OLDEST, MetricSample.sampled_at.type),
                ),
            )
            # SQLite は統計が無いと、指標と期間の被覆索引（1 系列ごとに全対象の点を読む）を選ぶので固定する。
            .with_hint(older, indexed_by(METRIC_SERIES_INDEX), dialect_name="sqlite")
            .order_by(latest.id, desc(older.sampled_at))
        )
        for sample_id, at, value in rows:
            points.setdefault(sample_id, []).append(MetricPoint(as_utc(at), value))
    return points


async def _measure_runs(
    session: AsyncSession, needs: Sequence[tuple[MetricSample, timedelta]], *,
    threshold: float, window: timedelta, tolerance: timedelta,
) -> dict[int, MetricRun]:
    """時間の条件を確かめる系列の連なりを測る。鍵は最新の点の id。

    まず新しい 20 点を読んで切れ目の幅を決め、連なりがその端まで続いて時間が足りない系列だけ、
    「指定の時間 ＋ 幅」の範囲と、その前の 1 点まで読み直す。最新の点を読んだ後に行が消えた系列
    （vCenter の削除など）は、結果に入れない。
    """
    points = await _read_points(session, [sample for sample, _ in needs])
    runs = {sample_id: measure_run(series, threshold, window) for sample_id, series in points.items()}
    further: list[MetricSample] = []
    floors: dict[int, datetime] = {}
    for sample, required in needs:
        if (run := runs.get(sample.id)) is None:
            continue
        series = points[sample.id]
        if run.reaches_end and len(series) == RECENT_POINTS and not run.lasted(required, tolerance):
            further.append(sample)
            floors[sample.id] = run.latest_at - required - gap_limit([point.at for point in series], window)
    for sample_id, series in (await _read_points(session, further, floors)).items():
        runs[sample_id] = measure_run(series, threshold, window)
    return runs


def _duration_text(run: MetricRun | None) -> str:
    """続いた時間の説明。時間の条件を確かめていないときは空（今までの本文のまま）。"""
    if run is None:
        return ""
    side, ending = ("以上", "続いています") if run.is_above else ("未満", "続きました")
    minutes = round(run.length / timedelta(minutes=1))
    if run.start_unknown:
        return f" しきい値{side}が少なくとも {minutes} 分{ending}。"
    started_at = run.started_at.isoformat(timespec="seconds")
    return f" しきい値{side}が {minutes} 分{ending}（{started_at} から）。"


async def evaluate_metric_threshold_rule(
    deps: AlertEvaluationDeps,
    rule: AlertRule,
) -> tuple[int, int]:
    """metric_threshold ルールを 1 件評価する。"""
    metric_key = rule.config.get("metric_key")
    threshold = rule.config.get("threshold")
    if not metric_key or threshold is None:
        return 0, 0

    firings = 0
    staleness = timedelta(seconds=deps.settings.effective_metric_staleness_window_seconds)
    cutoff = datetime.now(timezone.utc) - staleness

    async with session_scope(settings=deps.settings) as session:
        latest_samples: dict[str, MetricSample] = {}
        vcenter_clause = await metric_vcenter_clause(session, None)
        # vCenter が無ければサンプルも無い。問い合わせだけを省き、発火中の状態を stale にする処理は続ける。
        if vcenter_clause is not None:
            # SQLite では内側だけを被覆索引に固定する（Issue #334）。外側に付けると、id での引き当てが索引の
            # 全体を読む計画に変わる。
            rank_subq = pin_metric_covering_index(
                select(
                    MetricSample.id,
                    func.row_number()
                    .over(
                        partition_by=(MetricSample.vcenter_id, MetricSample.entity_moid),
                        order_by=desc(MetricSample.sampled_at),
                    )
                    .label("rn"),
                ).where(
                    MetricSample.metric_key == metric_key,
                    MetricSample.sampled_at >= cutoff,
                    vcenter_clause,
                )
            ).subquery()
            res = await session.execute(
                select(MetricSample)
                .join(rank_subq, MetricSample.id == rank_subq.c.id)
                .where(rank_subq.c.rn == 1)
            )
            latest_samples = {
                metric_context_key(sample.vcenter_id, sample.entity_moid): sample
                for sample in res.scalars().all()
            }

        res = await session.execute(select(AlertState).where(AlertState.rule_id == rule.id))
        states = {st.context_key: st for st in res.scalars().all()}
        resolutions = await close_target_rows(deps, session, rule, states)

        if not latest_samples and not any(
            st.state in ("firing", "stale") for st in states.values()
        ):
            logger.debug(
                "metric_threshold rule=%s metric_key=%s: no fresh samples in DB",
                rule.name,
                metric_key,
            )
            return 0, resolutions

        for_time = timedelta(minutes=duration_minutes(rule.config, "for_minutes"))
        resolve_time = timedelta(minutes=duration_minutes(rule.config, "resolve_minutes"))
        tolerance = timedelta(seconds=deps.settings.perf_sample_interval_seconds) / 10
        # 続いた時間で結果が変わりうる系列だけ、さかのぼって測る。
        needs: list[tuple[MetricSample, timedelta]] = []
        for context_key, sample in latest_samples.items():
            is_above = sample.value >= threshold
            required = for_time if is_above else resolve_time
            state = states[context_key].state if context_key in states else None
            if required and next_action(state, is_above=is_above, lasted=True) != next_action(
                state, is_above=is_above, lasted=False
            ):
                needs.append((sample, required))
        runs = await _measure_runs(
            session, needs, threshold=threshold, window=staleness, tolerance=tolerance,
        ) if needs else {}
        # 測るはずの点が消えていた系列。続いたかが分からないので、この回は発火も解消もさせない。
        vanished = {sample.id for sample, _ in needs} - runs.keys()

        gone = [st for key, st in states.items() if key not in latest_samples and st.state == "firing"]
        # 通知なしで firing に戻すのは解消に時間を置くルールだけなので、ほかのルールでは履歴を読まない。
        already_notified = await stale_already_notified(
            session, rule.id, gone, batch_size=_SERIES_PER_QUERY,
        ) if gone and resolve_time else set()

        # ここから ``write_assigned`` までは、行の属性に代入するだけで、問い合わせも flush もしない。
        for context_key, sample in latest_samples.items():
            if sample.id in vanished:
                continue
            is_above = sample.value >= threshold
            current = states.get(context_key)
            run = runs.get(sample.id)
            action = next_action(
                current.state if current else None,
                is_above=is_above,
                lasted=run is None or run.lasted(for_time if is_above else resolve_time, tolerance),
            )

            if action == "fire":
                if not current:
                    notify_state = AlertState(
                        rule_id=rule.id,
                        state="firing",
                        context_key=context_key,
                        fired_at=sample.sampled_at,
                    )
                    targets = mark_notified(deps, rule, notify_state)
                    states[context_key] = notify_state
                else:
                    targets = mark_notified(deps, rule, current)
                    current.state = "firing"
                    current.fired_at = sample.sampled_at
                    current.resolved_at = None
                    clear_alert_target(current)
                    notify_state = current
                deps.queue_notify(
                    rule,
                    notify_state,
                    {
                        "details": (
                            f"Metric {metric_key} reached {sample.value} "
                            f"(threshold: {threshold}) on {sample.entity_name}{_duration_text(run)}"
                        ),
                    },
                    targets=targets,
                )
                firings += 1
            elif action == "resolve" and current:
                recipients = known_targets(current)
                current.state = "resolved"
                current.resolved_at = sample.sampled_at
                current.open_targets = []
                queue_closing(
                    deps,
                    rule,
                    current,
                    {
                        "details": (
                            f"Metric {metric_key} dropped to {sample.value} "
                            f"(threshold: {threshold}) on {sample.entity_name}{_duration_text(run)}"
                        ),
                    },
                    recipients,
                )
                resolutions += 1
            elif action == "resume" and current:
                # 点は届いているので stale をやめ、解消を待つ発火に戻す。通知はしない。
                current.state = "firing"

        for current in gone:
            context_key = current.context_key
            current.state = "stale"
            current.resolved_at = None
            if context_key in already_notified:
                continue
            queue_closing(
                deps,
                rule,
                current,
                {
                    "details": (
                        f"Metric {metric_key} data for {context_key} is older than "
                        f"{deps.settings.effective_metric_staleness_window_seconds}s; "
                        "evaluation paused."
                    ),
                },
                known_targets(current),
            )

        await write_assigned(session, states.values())
        await deps.persist_pending(session)

    return firings, resolutions
