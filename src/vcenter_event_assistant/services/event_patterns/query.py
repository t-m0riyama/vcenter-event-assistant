"""障害パターンごとに判定の材料を子表から読む。"""

import logging
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.datetime_utils import to_utc
from vcenter_event_assistant.db.models import EventEntity, EventRecord
from vcenter_event_assistant.db.sqlite_hints import indexed_by
from vcenter_event_assistant.services.event_patterns.coverage import read_collection_coverage
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern
from vcenter_event_assistant.services.event_patterns.detection import (
    PatternDetection,
    PatternEvent,
    UndecidedOrigin,
    detect_pattern,
    judge_absence,
    reads_device_id,
)

logger = logging.getLogger(__name__)

PATTERN_ROW_LIMIT = 10_000
# 障害パターンの通知の共通の対象の鍵（``@cluster/…``・``@device/…``。Issue #573 の PR F）の印。
# alert_eval_common.RESERVED_MOID_PREFIX と同じ値（循環の import を避けて定数で持つ）。
_RESERVED_MOID_PREFIX = "@"
_EVENT_TYPE_TIME_INDEX = "ix_events_event_type_occurred_at"
# 直前の 1 件を探す幅。見つからない対象だけ、さらに前へ広げ、最後は残っているイベントの始まりまで見る。多い種別でも、
# ほとんどの対象は最初の幅で見つかり、全期間を読まずに済む（計画書の 2.2 に測った時間がある）。
PREVIOUS_WINDOWS: tuple[timedelta | None, ...] = (timedelta(hours=1), timedelta(hours=4), timedelta(hours=16), None)


@dataclass(frozen=True, slots=True)
class PatternQueryResult:
    detections: list[PatternDetection]
    # 行数の上限を超えて判定を省いたパターンの ID。
    omitted: list[str]
    # 収集が欠けていて判定できなかった起点（``absence`` だけ）。
    undecided: list[UndecidedOrigin]


def _target_conditions(pattern: EventPattern) -> tuple[ColumnElement[bool], ...]:
    """子表の行が、パターンの対象の種類と役割に合う条件。"""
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
    return EventEntity.role.in_(sorted(pattern.target.roles)), entity_types


def _pattern_rows_statement(
    pattern: EventPattern,
    from_utc: datetime,
    until_utc: datetime,
    vcenter_id: UUID | None,
    entity_moid: str | None,
) -> Select:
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
            EventRecord.event_type.in_(sorted(pattern.event_types)),
            EventRecord.occurred_at >= from_utc - timedelta(minutes=pattern.within_minutes),
            EventRecord.occurred_at < until_utc,
            *_target_conditions(pattern),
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


def _previous_events_statement(
    pattern: EventPattern, before: datetime, window: timedelta | None, targets: Collection[tuple[UUID, str]],
) -> Select:
    """``before`` より前（``window`` があればその幅だけ）の、対象ごとに最も新しい「起点か待つ種別」の 1 件。

    vCenter と moid は別々に絞るので、``targets`` に無い組の行も返りうる（呼ぶ側が捨てる）。
    """
    ranked = (
        select(
            EventRecord.id, EventRecord.vcenter_id, EventRecord.occurred_at, EventRecord.event_type,
            EventEntity.entity_moid,
            func.row_number().over(
                partition_by=(EventRecord.vcenter_id, EventEntity.entity_moid),
                order_by=(EventRecord.occurred_at.desc(), EventRecord.id.desc()),
            ).label("newest"),
        )
        .select_from(EventRecord)
        .join(EventEntity, EventEntity.event_id == EventRecord.id)
        .with_hint(EventRecord.__table__, indexed_by(_EVENT_TYPE_TIME_INDEX), dialect_name="sqlite")
        .where(
            EventRecord.event_type.in_(sorted(pattern.event_types)),
            EventRecord.occurred_at < before,
            *((EventRecord.occurred_at >= before - window,) if window is not None else ()),
            # 子表の vcenter_id で絞らない。SQLite が子表の (vcenter_id, entity_moid) の索引から引き、少ない種別でも、対象の
            # 全イベントを読む（子表 280 万行の計測で、8 ミリ秒が 19 秒になった）。
            EventRecord.vcenter_id.in_(sorted({vcenter_id for vcenter_id, _ in targets})),
            *_target_conditions(pattern),
            # 対象は読んだ行（``PATTERN_ROW_LIMIT`` まで）にある分だけなので、束縛変数の上限には届かない。
            EventEntity.entity_moid.in_(sorted({moid for _, moid in targets})),
        )
        .subquery()
    )
    return select(*(column for column in ranked.c if column.key != "newest")).where(ranked.c.newest == 1)


async def _previous_events(
    session: AsyncSession, pattern: EventPattern, events: Iterable[PatternEvent], before: datetime, until: datetime,
) -> list[PatternEvent]:
    """読んだ範囲の先頭が起点だった対象の、範囲（``before`` から）の直前の 1 件。無い対象は入れない。

    起点が 1 つ前の起点の続きかは、1 つ前のイベントだけで決まる。これを足すと、どの期間で開いても答えが変わらない。
    """
    first: dict[tuple[UUID, str], PatternEvent] = {}
    for event in events:  # 対象ごとに、時刻と ID の順で並んでいる
        first.setdefault((event.vcenter_id, event.entity_moid), event)
    missing = {
        target for target, event in first.items()
        if event.event_type in pattern.steps[0].event_types and event.occurred_at < until
    }
    found: list[PatternEvent] = []
    for window in PREVIOUS_WINDOWS:
        if not missing:
            break
        stmt = _previous_events_statement(pattern, before, window, missing)
        for event_id, vcenter_id, at, event_type, moid in (await session.execute(stmt)).all():
            if (vcenter_id, moid) in missing:
                missing.discard((vcenter_id, moid))
                found.append(PatternEvent(event_id, vcenter_id, to_utc(at), event_type, moid, None, None))
        if window is not None:
            before -= window
    return found


async def query_event_patterns(
    session: AsyncSession,
    from_utc: datetime,
    until_utc: datetime,
    *,
    vcenter_id: UUID | None,
    entity_moid: str | None,
    patterns: Sequence[EventPattern],
    now: datetime | None = None,
) -> PatternQueryResult:
    """期間内に使ったイベントがある検知と、行数の上限で省いたパターン、判定できなかった起点を返す。

    ``patterns`` は呼ぶ側が ``catalog.read_pattern_catalog`` から渡す。``absence`` があるときは、今の時刻 ``now`` も
    要る。``absence`` は、起点が期間の終わりより前で、期限が期間の始まり以後なら、その期間の検知とする。期間の後の
    待つ種別も見るため、待つ時間だけ後（``now`` まで）も読む。
    """
    detections: list[PatternDetection] = []
    omitted: list[str] = []
    undecided: list[UndecidedOrigin] = []
    absences = [pattern for pattern in patterns if pattern.kind == "absence"]
    coverage = {}
    if absences:
        if now is None:
            raise ValueError("absence の判定には now が要る")
        # 収集の範囲を先に、イベントを後に読む。逆にすると、2 つの読みの間に確定した収集の待つ種別を見ないまま、
        # 範囲だけが延びて見え、誤って検知する（イベントと範囲は同じトランザクションで書かれる）。
        widest = timedelta(minutes=max(pattern.within_minutes for pattern in absences))
        coverage = await read_collection_coverage(session, absences, since=from_utc - widest, vcenter_id=vcenter_id)
    for pattern in patterns:
        width = timedelta(minutes=pattern.within_minutes)
        read_until = min(until_utc + width, now) if pattern.kind == "absence" and now is not None else until_utc
        stmt = _pattern_rows_statement(pattern, from_utc, read_until, vcenter_id, entity_moid)
        rows = (await session.execute(stmt)).all()
        if len(rows) > PATTERN_ROW_LIMIT:
            omitted.append(pattern.id)
            continue
        rows = _without_reserved_moids(pattern, rows)
        events = (
            PatternEvent(event_id, vc, to_utc(at), event_type, moid, name, entity_type, *subject_columns)
            for event_id, vc, at, event_type, moid, name, entity_type, *subject_columns in rows
        )
        if pattern.kind == "absence" and now is not None:
            read = list(events)
            read += await _previous_events(session, pattern, read, from_utc - width, until_utc)
            found, unknown = judge_absence(pattern, read, coverage=coverage[pattern.id], now=now)
            detections.extend(d for d in found if d.first_utc < until_utc and d.last_utc >= from_utc)
            undecided.extend(u for u in unknown if u.origin_utc < until_utc and u.deadline_utc >= from_utc)
            continue
        # 読んだイベントはすべて until_utc より前なので、最後の時刻だけで期間内か分かる。
        detections.extend(d for d in detect_pattern(pattern, events) if d.last_utc >= from_utc)
    return PatternQueryResult(detections, omitted, undecided)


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
