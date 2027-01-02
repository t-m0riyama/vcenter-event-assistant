"""障害パターンごとに判定の材料を子表から読む。"""

import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.datetime_utils import to_utc
from vcenter_event_assistant.db.models import EventEntity, EventRecord
from vcenter_event_assistant.db.sqlite_hints import indexed_by
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern
from vcenter_event_assistant.services.event_patterns.detection import (
    PatternDetection,
    PatternEvent,
    detect_pattern,
    reads_device_id,
)

logger = logging.getLogger(__name__)

PATTERN_ROW_LIMIT = 10_000
# 障害パターンの通知の共通の対象の鍵（``@cluster/…``・``@device/…``。Issue #573 の PR F）の印。
# alert_eval_common.RESERVED_MOID_PREFIX と同じ値（循環の import を避けて定数で持つ）。
_RESERVED_MOID_PREFIX = "@"
_EVENT_TYPE_TIME_INDEX = "ix_events_event_type_occurred_at"


def _pattern_rows_statement(
    pattern: EventPattern,
    from_utc: datetime,
    until_utc: datetime,
    vcenter_id: UUID | None,
    entity_moid: str | None,
) -> Select:
    entity_types = EventEntity.entity_type.in_(sorted(pattern.target.entity_types))
    if "object" in pattern.target.roles and "HostSystem" in pattern.target.entity_types:
        # objectType の無い EventEx も、ホストの moid を持つときは材料にする。
        entity_types = or_(
            entity_types,
            and_(
                EventEntity.role == "object",
                EventEntity.entity_type.is_(None),
                func.substr(EventEntity.entity_moid, 1, 5) == "host-",
            ),
        )

    columns = select(
        EventRecord.id,
        EventRecord.vcenter_id,
        EventRecord.occurred_at,
        EventRecord.event_type,
        EventEntity.entity_moid,
        EventEntity.entity_name,
        EventEntity.entity_type,
    )
    # PDL は本文と引数からデバイスを取る。APD は、まとめに使うデバイス ID を本文だけから取る（Issue #573 の
    # PR C）。引数（JSON の列）は読まない。読む行は変わらない。
    if pattern.subject is not None:
        columns = columns.add_columns(EventRecord.message, EventRecord.arguments)
    elif reads_device_id(pattern):
        columns = columns.add_columns(EventRecord.message)
    stmt = (
        columns.select_from(EventRecord)
        .join(EventEntity, EventEntity.event_id == EventRecord.id)
        # 統計の無い SQLite でも、vCenter の期間内にある全種別のイベントを読まない。
        .with_hint(EventRecord.__table__, indexed_by(_EVENT_TYPE_TIME_INDEX), dialect_name="sqlite")
        .where(
            EventRecord.event_type.in_(sorted({name for step in pattern.steps for name in step.event_types})),
            EventRecord.occurred_at >= from_utc - timedelta(minutes=pattern.within_minutes),
            EventRecord.occurred_at < until_utc,
            EventEntity.role.in_(sorted(pattern.target.roles)),
            entity_types,
            EventEntity.entity_moid.is_not(None),
            EventEntity.entity_moid != "",
        )
    )
    if vcenter_id is not None:
        stmt = stmt.where(EventRecord.vcenter_id == vcenter_id)
    if entity_moid is not None:
        stmt = stmt.where(EventEntity.entity_moid == entity_moid)

    # 同じイベントと moid の行では名前と種別がそろう行を優先し、同順位は子表の ID 順にする。
    has_name = and_(EventEntity.entity_name.is_not(None), EventEntity.entity_name != "")
    return stmt.order_by(
        EventEntity.vcenter_id,
        EventEntity.entity_moid,
        EventRecord.occurred_at,
        EventRecord.id,
        has_name.desc(),
        EventEntity.entity_type.is_not(None).desc(),
        EventEntity.id,
    ).limit(PATTERN_ROW_LIMIT + 1)


async def query_event_patterns(
    session: AsyncSession,
    from_utc: datetime,
    until_utc: datetime,
    *,
    vcenter_id: UUID | None,
    entity_moid: str | None,
    patterns: Sequence[EventPattern],
) -> tuple[list[PatternDetection], list[str]]:
    """期間内に使ったイベントがある検知と、行数の上限で省いたパターンを返す。

    ``patterns`` は呼ぶ側が ``catalog.read_pattern_catalog`` から渡す。
    """
    detections: list[PatternDetection] = []
    omitted: list[str] = []
    for pattern in patterns:
        stmt = _pattern_rows_statement(pattern, from_utc, until_utc, vcenter_id, entity_moid)
        rows = (await session.execute(stmt)).all()
        if len(rows) > PATTERN_ROW_LIMIT:
            omitted.append(pattern.id)
            continue
        rows = _without_reserved_moids(pattern, rows)
        events = (
            PatternEvent(event_id, vc, to_utc(at), event_type, moid, name, entity_type, *subject_columns)
            for event_id, vc, at, event_type, moid, name, entity_type, *subject_columns in rows
        )
        # 読んだイベントはすべて until_utc より前なので、最後の時刻だけで期間内か分かる。
        detections.extend(d for d in detect_pattern(pattern, events) if d.last_utc >= from_utc)
    return detections, omitted


# 警告した (vCenter, moid, パターン) の組。評価や画面を開くたびに同じ警告を繰り返さないため、1 プロセスで 1 回にする。
# 上限に達したら覚え直す（増え続けない。そのあとは同じ組をもう一度警告することがある）。
_WARNED_RESERVED_MOIDS: set[tuple[str, str, str]] = set()
_WARNED_RESERVED_MOIDS_LIMIT = 1024


def _without_reserved_moids[R: Sequence](pattern: EventPattern, rows: Sequence[R]) -> list[R]:
    """``@`` で始まる moid の行を除く。通知の鍵の真ん中（共通の対象の印）と取り違えないため。

    今の vCenter の moid の形（``host-10``・``domain-c7`` など）には出ない見込みだが、確かめていないので、
    ルールの ``grouping`` に関係なく材料から除き、まだ警告していない組だけを警告に残す。
    """
    kept = [row for row in rows if not str(row[4]).startswith(_RESERVED_MOID_PREFIX)]
    if len(kept) == len(rows):
        return kept
    reserved = {(str(row[1]), str(row[4]), pattern.id) for row in rows if str(row[4]).startswith(_RESERVED_MOID_PREFIX)}
    new = sorted(reserved - _WARNED_RESERVED_MOIDS)
    if new:
        if len(_WARNED_RESERVED_MOIDS) + len(new) > _WARNED_RESERVED_MOIDS_LIMIT:
            _WARNED_RESERVED_MOIDS.clear()
        _WARNED_RESERVED_MOIDS.update(new[:_WARNED_RESERVED_MOIDS_LIMIT])
        logger.warning(
            "Skipped %d event rows whose moid starts with %r for pattern %s: %s",
            len(rows) - len(kept), _RESERVED_MOID_PREFIX, pattern.id,
            ", ".join(sorted({moid for _, moid, _ in new})[:10]),
        )
    return kept


_LEVEL_RANK = {"warning": 1, "error": 2, "critical": 3}


def sort_for_display[T](items: list[T], detection: Callable[[T], PatternDetection]) -> None:
    """``detection`` が返す検知の表示の順に並べ替える（その場で）。

    まとまりの行（``grouping.py``）は、表示の順で先頭のメンバーを渡して、検知と同じ規則で並べる。
    """
    items.sort(key=lambda item: _tie_break(detection(item)))
    items.sort(key=lambda item: detection(item).last_utc, reverse=True)
    items.sort(key=lambda item: _LEVEL_RANK[detection(item).pattern.level], reverse=True)


def _tie_break(d: PatternDetection) -> tuple[str, UUID, str, bool, str, datetime, int]:
    return (
        d.pattern.id, d.vcenter_id, d.entity_moid, d.device_id is not None,
        d.device_id or "", d.first_utc, d.event_ids[0],
    )


def sort_detections_for_display(detections: list[PatternDetection]) -> None:
    """表示の順に並べ替える（その場で）。レベルの高い順、同じレベルでは最後の時刻の新しい順。

    同順位は、パターン・vCenter・対象・デバイス・最初の時刻・最初のイベントの順で決める。
    タイムラインの手掛かりと概要の「対処が必要なもの」で同じ順にする。
    """
    sort_for_display(detections, lambda d: d)
