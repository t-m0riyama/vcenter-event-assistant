"""通知履歴を読み取り、通知時点の対象を解決する。"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertHistory, AlertState
from vcenter_event_assistant.services.alerting.alert_entity_resolution import (
    EventPatternEntityKey,
    EventPatternScopeKey,
    MetricProbe,
    ResolvedEntity,
    collect_metric_probes,
    metric_name_lookback,
    metric_probe,
    resolve_event_pattern_entities,
    resolve_event_pattern_scope_labels,
    resolve_metric_entities_at,
)
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    EventPatternScopeKind,
    is_reserved_moid,
    parse_event_pattern_context_key,
    parse_event_pattern_scope,
)


@dataclass(frozen=True)
class AlertHistoryTarget:
    vcenter_id: uuid.UUID | None
    entity_moid: str | None
    entity_name: str | None
    # 共通の対象の鍵（``@cluster/…``・``@device/…``。Issue #573 の PR F）のときだけ入る。そのとき
    # ``entity_moid``・``entity_name`` は None（リンクを対象で絞らない。ホストのパターンは 0 件になるため）。
    scope_kind: EventPatternScopeKind | None = None
    scope_value: str | None = None
    scope_name: str | None = None


@dataclass(frozen=True)
class AlertTargetSource:
    """対象を解決するアラート 1 件。通知履歴の行と、現在の発火の状態（``AlertState``）の両方から作る。"""

    rule_type: str
    context_key: str
    rule_config: Any
    occurred_at: datetime
    # 共通の対象の鍵の通知を登録したときの表記（台数つき、``AlertHistory.resource_label``）。あれば
    # ``scope_name`` にそのまま使い、通知した文面と同じ表記にする（Issue #573 の PR F2）。
    resource_label: str | None = None


async def _resolve_metric_entities(
    session: AsyncSession, sources: Sequence[AlertTargetSource], perf_sample_interval_seconds: int
) -> dict[MetricProbe, ResolvedEntity]:
    """metric_threshold の行の対象名を、タイムラインと同じ関数でまとめて引く（N+1 にしない）。

    名前は行ごとに「その行のルールの指標の、``occurred_at`` の時点の名前」。ページの区切りや同じページに
    居合わせるほかの行に依存しないので、行の「タイムラインで見る」リンク（``occurred_at`` の前後・
    ``entity_name`` で絞る）で開いたタイムラインにも同じ名前で出る。1 ページ（最大 200 件）は 1 本の問い合わせで
    引ける（ルールに ``metric_key`` が無い古い行が混じるときだけ 2 本）。
    """
    probes = collect_metric_probes(
        (source.rule_type, source.context_key, source.rule_config, source.occurred_at) for source in sources
    )
    return await resolve_metric_entities_at(
        session, probes, lookback=metric_name_lookback(perf_sample_interval_seconds)
    )


def _target(
    source: AlertTargetSource,
    entities: Mapping[MetricProbe, ResolvedEntity],
    pattern_entities: Mapping[EventPatternEntityKey, ResolvedEntity],
    scope_labels: Mapping[EventPatternScopeKey, str],
) -> AlertHistoryTarget:
    vcenter_id: uuid.UUID | None = None
    entity_moid: str | None = None
    entity_name: str | None = None
    if source.rule_type == "metric_threshold":
        probe = metric_probe(source.context_key, source.rule_config, source.occurred_at)
        if probe is not None:
            vcenter_id, entity_moid, _, _ = probe
            hit = entities.get(probe)
            entity_name = hit.name if hit is not None else None
    elif source.rule_type == "event_pattern":
        parsed = parse_event_pattern_context_key(source.context_key)
        if parsed is not None:
            vcenter_id, moid, _ = parsed
            if is_reserved_moid(moid):
                scope = parse_event_pattern_scope(moid)
                if scope is not None:
                    return AlertHistoryTarget(
                        vcenter_id, None, None, scope.kind, scope.value,
                        source.resource_label or scope_labels.get((vcenter_id, scope)),
                    )
                return AlertHistoryTarget(vcenter_id, None, None)
            entity_moid = moid
            hit = pattern_entities.get((vcenter_id, entity_moid))
            entity_name = hit.name if hit is not None else None
    return AlertHistoryTarget(vcenter_id, entity_moid, entity_name)


async def resolve_alert_targets(
    session: AsyncSession, sources: Sequence[AlertTargetSource], perf_sample_interval_seconds: int,
) -> list[AlertHistoryTarget]:
    """アラートごとの対象（vCenter・moid・名前）を、渡した順に返す。"""
    entities = await _resolve_metric_entities(session, sources, perf_sample_interval_seconds)
    pattern_keys = [source.context_key for source in sources if source.rule_type == "event_pattern"]
    pattern_entities = await resolve_event_pattern_entities(session, pattern_keys)
    scope_labels = await resolve_event_pattern_scope_labels(session, pattern_keys)
    return [_target(source, entities, pattern_entities, scope_labels) for source in sources]


async def latest_resource_labels(
    session: AsyncSession, keys: Iterable[tuple[int, str]],
) -> dict[tuple[int, str], str]:
    """ルールと共通の対象の鍵の組ごとに、今の発火の最後の通知の表記（``AlertHistory.resource_label``）。

    概要の発火中の行（状態から作る）に、その発火の最新の通知と同じ表記を出すために使う。今の発火の通知は、
    状態の ``last_notified_at`` 以後に登録した行（登録の時刻は評価の時刻より後）。別の鍵から引き継いだ発火は、
    通知の時刻を写すだけで自分の行が無いので、表記を返さない（呼び出し側は台数の無い名前を出す。古い発火の
    台数を出さないため）。共通の対象の鍵が無ければ問い合わせない。ホストの鍵の行は表記を持たないので引かない。
    """
    pairs = sorted({
        (rule_id, key) for rule_id, key in keys
        if (parsed := parse_event_pattern_context_key(key)) is not None and parse_event_pattern_scope(parsed[1])
    })
    if not pairs:
        return {}
    latest = (
        select(func.max(AlertHistory.id))
        .join(
            AlertState,
            (AlertState.rule_id == AlertHistory.rule_id) & (AlertState.context_key == AlertHistory.context_key),
        )
        .where(
            tuple_(AlertHistory.rule_id, AlertHistory.context_key).in_(pairs),
            AlertHistory.resource_label.is_not(None),
            AlertHistory.notified_at >= AlertState.last_notified_at,
        )
        .group_by(AlertHistory.rule_id, AlertHistory.context_key)
    )
    rows = await session.execute(
        select(AlertHistory.rule_id, AlertHistory.context_key, AlertHistory.resource_label)
        .where(AlertHistory.id.in_(latest))
    )
    return {(rule_id, key): label for rule_id, key, label in rows.tuples() if label}


async def resolve_alert_history_targets(
    session: AsyncSession, items: list[AlertHistory], perf_sample_interval_seconds: int,
) -> dict[int, AlertHistoryTarget]:
    sources = [
        AlertTargetSource(
            item.rule.rule_type if item.rule else "",
            item.context_key,
            item.rule.config if item.rule else None,
            item.occurred_at,
            item.resource_label,
        )
        for item in items
    ]
    targets = await resolve_alert_targets(session, sources, perf_sample_interval_seconds)
    return {item.id: target for item, target in zip(items, targets, strict=True)}
