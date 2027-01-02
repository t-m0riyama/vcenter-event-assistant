"""障害パターンの定義の始まりを、vCenter とパターンごとに読み書きする（Issue #575 の PR B2）。

正本は ``docs/plans/2027-01-02-event-pattern-extension.md`` の 2.4。表は ``event_pattern_starts``。

- ``effective_from``: この定義を、この条件で使い始めた時刻。
- ``started_at``: これより後に終わった検知はすべて記録した、と言える時刻。空は「まだ記録していない」。

行を足す・条件の変更を書く（``outdated``・``claim_start``）のは、記録のジョブとアラートの評価の両方が使える。
``started_at`` に時刻を入れる（``write_recorded_starts``）のは記録のジョブだけである。複数の行は、パターンの ID、
vCenter の ID の順に書く（PostgreSQL で互いに待ち合わないため）。

``read_starts`` は、定義（``read_pattern_catalog``）より先に呼ぶ。後に読むと、ほかの処理が書いた新しい条件の行を、
手元の古い定義で戻しうる。``outdated``・``claim_start`` に渡す ``seen`` も、この順で読んだものにする。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import MISSING, dataclass, fields, is_dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import case, delete, literal, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventPatternStart
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern
from vcenter_event_assistant.services.ingestion import _insert_on_conflict_do_nothing

# 判定に関わらない欄。これ以外の欄は、後で足したものも含めてハッシュに入る。
_NOT_JUDGED = frozenset({"id", "title", "description", "level"})


def _canonical(value: object) -> object:
    """JSON にできる、並びの決まった形。既定値のままの欄は入れない（欄を足しても、今ある定義の値を変えない）。"""
    if is_dataclass(value):
        return {
            f.name: _canonical(current) for f in fields(value)
            if (current := getattr(value, f.name)) != (
                f.default_factory() if f.default_factory is not MISSING else f.default
            )
        }
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def definition_hash(pattern: EventPattern) -> str:
    """判定に関わる欄のハッシュ。題・説明・レベルだけを変えても変わらない。"""
    judged = _canonical(pattern)
    assert isinstance(judged, dict)
    text = json.dumps({k: v for k, v in judged.items() if k not in _NOT_JUDGED}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PatternStart:
    definition_hash: str
    effective_from: datetime
    started_at: datetime | None

    def applies_to(self, pattern: EventPattern) -> bool:
        """この行が、今の定義の条件のものか。空のハッシュ（移行で入れた行）は、今の定義と同じとみなす。"""
        return self.definition_hash in ("", definition_hash(pattern))


type Starts = Mapping[tuple[UUID, str], PatternStart]


async def read_starts(session: AsyncSession, vcenter_ids: Collection[UUID]) -> Starts:
    rows = (await session.execute(
        select(
            EventPatternStart.vcenter_id, EventPatternStart.pattern_id, EventPatternStart.definition_hash,
            EventPatternStart.effective_from, EventPatternStart.started_at,
        ).where(EventPatternStart.vcenter_id.in_(sorted(vcenter_ids)))
    )).all()
    return {
        (vid, pattern_id): PatternStart(digest, as_utc(effective), None if started is None else as_utc(started))
        for vid, pattern_id, digest, effective, started in rows
    }


def outdated(
    seen: Starts, vcenter_ids: Collection[UUID], patterns: Iterable[EventPattern],
) -> list[tuple[UUID, EventPattern]]:
    """行が無いか、ハッシュが今の定義と違う（空を含む）組。書く順に並べる。``seen`` は、定義より先に読んだ行。"""
    return [
        (vid, pattern)
        for pattern in sorted(patterns, key=lambda p: p.id) for vid in sorted(vcenter_ids)
        if (row := seen.get((vid, pattern.id))) is None or row.definition_hash != definition_hash(pattern)
    ]


async def claim_start(
    session: AsyncSession, vcenter_id: UUID, pattern: EventPattern, seen: PatternStart | None, *, now: datetime,
) -> None:
    """``outdated`` の 1 組を、今の定義の行にする。``seen`` は、定義より先に読んだ行。

    同時に書いたときは、先に書いたほうを残す。どちらが残ったかは返さないので、値が要るときは ``read_starts`` で
    読み直す。途中で vCenter が消えると ``IntegrityError`` になるので、複数の vCenter を回る側が 1 行ごとに受ける。

    条件が変わっていれば、ハッシュと同じ更新の中で ``started_at`` を空にする（ハッシュだけを変えると、後から動く
    記録のジョブに変更が見えず、古い条件のころからの回数になる）。空のハッシュは、時刻を変えずに埋める。
    """
    digest = definition_hash(pattern)
    if seen is None:
        await _insert_on_conflict_do_nothing(
            session, EventPatternStart,
            {
                "vcenter_id": vcenter_id, "pattern_id": pattern.id, "definition_hash": digest,
                "effective_from": now, "started_at": None,
            },
            index_elements=["vcenter_id", "pattern_id"],
        )
        return
    restart = {} if seen.applies_to(pattern) else {"effective_from": now, "started_at": None}
    await session.execute(
        update(EventPatternStart)
        .where(
            EventPatternStart.vcenter_id == vcenter_id, EventPatternStart.pattern_id == pattern.id,
            EventPatternStart.definition_hash == seen.definition_hash,
        )
        .values(definition_hash=digest, **restart)
    )


async def write_recorded_starts(
    session: AsyncSession, vcenter_id: UUID, patterns: Collection[EventPattern], *, seen: Starts,
    unreadable: Collection[str], now: datetime, fresh: datetime, holes: Mapping[str, datetime],
) -> None:
    """記録のジョブが、1 つの vCenter の行をこの回に合わせる。

    ``seen`` は、定義より先に読んだ行（モジュールの説明）。
    ``fresh`` は、まだ記録していないパターンの始まり。``holes`` は、行数の上限で省いたパターンの、読めたと言える
    始まり（今の値より前には戻さない）。有効でなくなった定義の行は消し、読めない定義（``unreadable``）の行は残す。
    """
    rows = {pattern_id: row for (vid, pattern_id), row in seen.items() if vid == vcenter_id}
    active = {pattern.id: pattern for pattern in patterns}
    pending = {pattern.id for _, pattern in outdated(seen, [vcenter_id], patterns)}
    table = EventPatternStart
    for pattern_id in sorted((rows.keys() - set(unreadable)) | active.keys()):
        mine = (table.vcenter_id == vcenter_id, table.pattern_id == pattern_id)
        pattern, row = active.get(pattern_id), rows.get(pattern_id)
        if pattern is None:
            # 読んだ後に別の処理が消して足し直した行は、残す。
            await session.execute(delete(table).where(
                *mine, table.definition_hash == rows[pattern_id].definition_hash,
                table.effective_from == rows[pattern_id].effective_from,
            ))
            continue
        if pattern_id in pending:
            await claim_start(session, vcenter_id, pattern, row, now=now)
        hole = holes.get(pattern_id)
        if row is not None and row.started_at is not None and row.applies_to(pattern) and hole is None:
            continue
        empty = fresh if hole is None else max(fresh, hole)
        behind = table.started_at.is_(None)
        await session.execute(
            update(table)
            .where(
                *mine, table.definition_hash == definition_hash(pattern),
                behind if hole is None else or_(behind, table.started_at < hole),
            )
            .values(started_at=case(
                (behind, literal(empty, table.started_at.type)),
                else_=table.started_at if hole is None else literal(hole, table.started_at.type),
            ))
        )
