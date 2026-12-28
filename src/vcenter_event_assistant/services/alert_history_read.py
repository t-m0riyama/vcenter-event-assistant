"""通知履歴を読み取り、通知時点の対象を解決する。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertDelivery, AlertHistory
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
    # 対象を列に持つ行（Issue #576）の、通知に出した表記（「esx01（vc01）」など）。名前の無い行（vCenter の単位など）で
    # 鍵の代わりに出す。
    target_label: str | None = None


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
    # 対象の列（Issue #576 の計画書 2.2）。``vcenter_id`` があれば対象は列から読み、鍵は分解しない。
    vcenter_id: uuid.UUID | None = None
    entity_moid: str | None = None
    entity_name: str | None = None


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
    if source.vcenter_id is not None:
        return AlertHistoryTarget(
            source.vcenter_id, source.entity_moid or None, source.entity_name or None,
            target_label=source.resource_label or None,
        )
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
    keyed = [source for source in sources if source.vcenter_id is None]
    entities = await _resolve_metric_entities(session, keyed, perf_sample_interval_seconds)
    pattern_keys = [source.context_key for source in keyed if source.rule_type == "event_pattern"]
    pattern_entities = await resolve_event_pattern_entities(session, pattern_keys)
    scope_labels = await resolve_event_pattern_scope_labels(session, pattern_keys)
    return [_target(source, entities, pattern_entities, scope_labels) for source in sources]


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
            item.vcenter_id,
            item.entity_moid,
            item.entity_name,
        )
        for item in items
    ]
    targets = await resolve_alert_targets(session, sources, perf_sample_interval_seconds)
    return {item.id: target for item, target in zip(items, targets, strict=True)}


async def read_history_deliveries(session: AsyncSession, history_ids: Sequence[int]) -> dict[int, list[AlertDelivery]]:
    """履歴の行ごとの、通知先への配送（登録の順）。1 ページ分を 1 本の問い合わせで引く。配送の無い行はキーごと無い。"""
    found: dict[int, list[AlertDelivery]] = {}
    if history_ids:
        rows = await session.scalars(
            select(AlertDelivery).where(AlertDelivery.history_id.in_(history_ids)).order_by(AlertDelivery.id)
        )
        for row in rows:
            found.setdefault(row.history_id, []).append(row)
    return found
