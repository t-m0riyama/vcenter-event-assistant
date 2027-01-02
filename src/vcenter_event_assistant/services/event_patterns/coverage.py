"""「起きていない」（``absence``）の判定に使う、収集の範囲と収集の遅れ（Issue #575 の PR C1）。

待つ種別のイベントが無いのか、まだ取れていないのかを、``event_collection_spans``（Issue #443）で見分ける。正本は
``docs/plans/2027-01-02-event-pattern-extension.md`` の 2.2。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventCollectionSpan
from vcenter_event_assistant.plugins.registry import get_collector_registry
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern
from vcenter_event_assistant.services.event_patterns.detection import CollectionCoverage
from vcenter_event_assistant.settings_binding import require_settings

EVENTS_COLLECTOR = "builtin.vcenter.events"
TASKS_COLLECTOR = "builtin.vcenter.tasks"
# 収集の間隔に掛ける倍率と下限は、検知の記録の「動いていない」の判定（``history.stale_after``）と同じ。
_DELAY_INTERVAL_FACTOR = 3
_DELAY_MIN = timedelta(minutes=15)
# 24 時間の概要とアラートの範囲を出る前に「判定できなかった」と出すための上限。
_DELAY_MAX = timedelta(hours=12)


def awaited_collectors(pattern: EventPattern) -> frozenset[str]:
    """待つ種別を取るコレクタ。範囲を主張するのは組み込みの 2 つだけで、外部のプラグインの種別は見分けない。"""
    return frozenset(TASKS_COLLECTOR if name.startswith("task.") else EVENTS_COLLECTOR for name in pattern.awaits)


def collection_delay(collectors: frozenset[str], *, default_interval_seconds: int) -> timedelta:
    """期限の後、収集が追い付くのを待つ時間。複数のコレクタでは長いほう。

    間隔はコレクタごとの設定を読む。一覧がまだ無い・一覧に無い・設定を読めていないコレクタは
    ``default_interval_seconds`` で計算する。
    """
    try:
        registry = get_collector_registry()
    except RuntimeError:  # 起動の途中か、アプリの外
        registry = None
    seconds = []
    for collector in collectors:
        registration = registry.get(collector) if registry is not None else None
        config = registration.config if registration is not None else None
        seconds.append(config.interval_seconds if config is not None else default_interval_seconds)
    return min(max(timedelta(seconds=max(seconds)) * _DELAY_INTERVAL_FACTOR, _DELAY_MIN), _DELAY_MAX)


async def read_collection_coverage(
    session: AsyncSession, patterns: Sequence[EventPattern], *, since: datetime, vcenter_id: UUID | None,
) -> dict[str, CollectionCoverage]:
    """``absence`` の定義ごとの収集の範囲（パターンの ID で引く）。**イベントより先に読む。**

    ``since`` はイベントを読む始まり。それより前に終わった範囲は、どの起点も含まないので読まない。始まりでは絞らない
    （1 つ前の起点は ``since`` より前にありうる）。
    """
    collectors = {pattern.id: awaited_collectors(pattern) for pattern in patterns}
    span = EventCollectionSpan
    stmt = select(span.vcenter_id, span.collector_id, span.span_start, span.span_end).where(
        span.collector_id.in_(sorted(frozenset().union(*collectors.values()))), span.span_end >= since,
    )
    if vcenter_id is not None:
        stmt = stmt.where(span.vcenter_id == vcenter_id)
    spans: dict[tuple[UUID, str], list[tuple[datetime, datetime]]] = defaultdict(list)
    for vid, collector, start, end in (await session.execute(stmt)).all():
        spans[(vid, collector)].append((as_utc(start), as_utc(end)))
    default_interval = require_settings().event_poll_interval_seconds
    return {
        pattern_id: CollectionCoverage(
            spans=spans, collectors=names, delay=collection_delay(names, default_interval_seconds=default_interval),
        )
        for pattern_id, names in collectors.items()
    }
