"""障害パターンの検知を表に記録する（Issue #574 の PR A）。

正本は ``docs/plans/2026-12-10-detection-history-and-evidence.md`` の 3.1〜3.4。記録のジョブは vCenter ごとに
窓の中の検知を読み直し、同じ鍵（パターン・単位の種類・対象・デバイス）で時間の重なる行を 1 回分として延ばす。
アラートの評価とは独立に動き、評価はこの表を読まない。
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import (
    EventPatternDetectionRecord,
    EventPatternRecordCursor,
    EventRecord,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.event_patterns.catalog import read_pattern_catalog
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.group_relations import (
    GroupRelations,
    read_group_relations_safely,
)
from vcenter_event_assistant.services.event_patterns.grouping import (
    GROUP_SPAN_FACTOR,
    DetectionGroup,
    group_detections,
)
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns
from vcenter_event_assistant.services.event_patterns.record_bound import (
    events_kept_from,
    recording_lower_bound,
    safe_event_floor,
)
from vcenter_event_assistant.services.event_patterns.starts import read_starts, write_recorded_starts
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

RECORD_LOCK_KEY = int.from_bytes(hashlib.sha256(b"VEA detection records").digest()[:8], "big", signed=True)
# 見本は時刻の順で最初と最後の 5 件ずつ。
SAMPLE_EDGE = 5
MEMBER_SAMPLES_LIMIT = 20
MEMBER_MOIDS_LIMIT = 500
_LOOKUP_CHUNK = 500
_ENTITY_TYPE_LENGTH = 64
_NAME_LENGTH = 512
# 見本と members の名前は短く切る（1 行の JSON を小さく保つ）。name_snapshot は _NAME_LENGTH のまま。
_SAMPLE_NAME_LENGTH = 256
# 窓の前後に足す幅（``_pad``）の下限。この読みは、対象ごとの行が窓より前から続くときの件数にも効く。
_MIN_PAD = timedelta(minutes=240)

# 読む範囲（検知の last_utc の下限と、読む終わり）。
type _Range = tuple[datetime, datetime]


@dataclass(frozen=True, slots=True)
class RecordKey:
    vcenter_id: UUID
    pattern_id: str
    unit_kind: str
    subject_key: str
    device_key: str


@dataclass(frozen=True, slots=True)
class _Unit:
    """今の回の検知かまとまりの 1 件。"""

    key: RecordKey
    pattern: EventPattern
    entity_type: str | None
    name: str | None
    first_utc: datetime
    last_utc: datetime
    event_ids: tuple[int, ...]
    # 見本の候補の (イベントの ID, 対象の moid, 対象の名前)。対象ごとに時刻の順で最初と最後の 5 件。
    candidates: tuple[tuple[int, str, str | None], ...]
    # まとまりだけ。moid の順の (moid, 名前) と、対象ごとのイベントの ID。
    members: tuple[tuple[str, str | None], ...] | None = None
    member_event_ids: dict[str, tuple[int, ...]] | None = None
    # この単位を作った読みの範囲（検知の last_utc の下限と、読んだ終わり）。行の範囲を覆うかを決める。
    read: tuple[datetime, datetime] | None = None


@dataclass(slots=True)
class _Counted:
    """1 つの鍵の、この回で数えた状態（行の ID ごと）。

    ``baseline`` は回の始まりの ``max_event_id``（この回で作った行は 0）。``ids`` はこの回で数えた ID。
    同じ回で時刻の早い単位ほど ID が新しくても、数え落とさず二重にも数えない。``seen`` はこの回で行に
    まとまった単位のイベントの ID すべて、``reads`` はその単位を作った読みの範囲。
    """

    baseline: dict[int, int] = field(default_factory=dict)
    ids: dict[int, set[int]] = field(default_factory=dict)
    seen: dict[int, set[int]] = field(default_factory=dict)
    reads: dict[int, list[tuple[datetime, datetime]]] = field(default_factory=dict)

    def see(self, row: EventPatternDetectionRecord) -> None:
        self.baseline.setdefault(row.id, row.max_event_id)
        self.ids.setdefault(row.id, set())
        self.seen.setdefault(row.id, set())
        self.reads.setdefault(row.id, [])

    def fold(self, target: int, other: int) -> None:
        self.baseline[target] = max(self.baseline[target], self.baseline.pop(other))
        self.ids[target] |= self.ids.pop(other)
        self.seen[target] |= self.seen.pop(other)
        self.reads[target] += self.reads.pop(other)

    def gather(self, row: int, unit: _Unit) -> None:
        self.seen[row].update(unit.event_ids)
        if unit.read is not None:
            self.reads[row].append(unit.read)

    def add(self, row: int, candidates: Iterable[int], everything: Iterable[int]) -> int:
        """``baseline`` より新しい ID と、``everything`` のうち、まだ数えていない ID の数。"""
        new = ({i for i in candidates if i > self.baseline[row]} | set(everything)) - self.ids[row]
        self.ids[row] |= new
        return len(new)


@dataclass(frozen=True, slots=True)
class RecordResult:
    window_from: datetime
    written_keys: int
    failed_keys: int
    omitted: tuple[str, ...]
    # 遅れて届いたイベントのために、いつもの窓とは別に読んだ範囲の始まり（読まなかった回は None）と、
    # その範囲で行数の上限を超えたパターン。
    late_from: datetime | None = None
    late_omitted: tuple[str, ...] = ()


def detection_width(pattern: EventPattern) -> timedelta:
    """同じ 1 回分とみなす時間の幅。occurrence は ``collapse_seconds``、ほかは ``within_minutes``。"""
    if pattern.kind == "occurrence":
        return timedelta(seconds=pattern.collapse_seconds)
    return timedelta(minutes=pattern.within_minutes)


def _pad(pattern: EventPattern) -> timedelta:
    """まとまりの入力を読むときに、窓（と遅れて届いた範囲）の前後に足す、パターンごとの幅。

    まとまりで隣り合うメンバーの first_utc は幅の中にあり、検知は最初のイベントから幅の中でそろうので、隣の
    ホストの検知は「幅の 2 倍＋間隔－窓」の中に last_utc がある。離れたメンバーは、間のメンバーで重なった行が
    1 つになる。余裕を見て、まとまりの開始の幅の上限（幅の 3 倍）に幅を足した 4 倍にする。まとめる層の無い
    パターンは 1 倍。どちらも ``_MIN_PAD`` を下限にする。
    """
    factor = 1 + GROUP_SPAN_FACTOR if pattern.group_by is not None else 1
    return max(timedelta(minutes=pattern.within_minutes) * factor, _MIN_PAD)


async def _query_ranges(
    session: AsyncSession, vcenter_id: UUID, patterns: Sequence[EventPattern], ranges: Mapping[str, _Range],
) -> tuple[list[PatternDetection], list[str]]:
    """パターンごとの範囲（``ranges``。パターンの ID で引く）で検知を読む。範囲の同じパターンはまとめて読む。"""
    by_range: dict[_Range, list[EventPattern]] = {}
    for pattern in patterns:
        by_range.setdefault(ranges[pattern.id], []).append(pattern)
    detections: list[PatternDetection] = []
    omitted: list[str] = []
    for (start, end), same in by_range.items():
        found = await query_event_patterns(
            session, start, end, vcenter_id=vcenter_id, entity_moid=None, patterns=same,
        )
        detections.extend(found.detections)
        omitted.extend(found.omitted)
    return detections, omitted


def _clip(value: str | None, length: int) -> str | None:
    return value[:length] if value else None


def entity_key(d: PatternDetection) -> RecordKey:
    """検知の単位の鍵。デバイスが主語のパターンはデバイス ID（小文字）も鍵に入れる。"""
    return RecordKey(d.vcenter_id, d.pattern.id, "entity", d.entity_moid, d.device_id.lower() if d.device_id else "")


def group_key(g: DetectionGroup) -> RecordKey:
    """まとまりの鍵。クラスタは moid、デバイスは小文字のデバイス ID。"""
    return RecordKey(g.vcenter_id, g.pattern.id, g.scope.kind, g.scope.value, "")


def _entity_unit(d: PatternDetection) -> _Unit:
    return _Unit(
        entity_key(d), d.pattern,
        _clip(d.entity_type, _ENTITY_TYPE_LENGTH), _clip(d.entity_name, _NAME_LENGTH), d.first_utc, d.last_utc,
        d.event_ids, tuple((event_id, d.entity_moid, d.entity_name) for event_id in _edges(d.event_ids)),
    )


def _group_unit(g: DetectionGroup, relations: GroupRelations) -> _Unit:
    if g.scope.kind == "cluster":
        entity_type, name = "ClusterComputeResource", relations.cluster_names.get((g.vcenter_id, g.scope.value))
    else:
        entity_type, name = None, g.display_device_id
    members = {m.entity_moid: m.entity_name for m in g.members}
    member_event_ids: dict[str, set[int]] = defaultdict(set)
    for m in g.members:
        member_event_ids[m.entity_moid].update(m.event_ids)
    return _Unit(
        group_key(g), g.pattern, entity_type,
        _clip(name, _NAME_LENGTH), g.first_utc, g.last_utc,
        tuple(event_id for m in g.members for event_id in m.event_ids),
        tuple(
            (event_id, m.entity_moid, m.entity_name)
            for m in g.members for event_id in _edges(m.event_ids)
        ),
        tuple(sorted(members.items())),
        {moid: tuple(sorted(ids)) for moid, ids in member_event_ids.items()},
    )


def _edges[T](items: Sequence[T]) -> Sequence[T]:
    return items if len(items) <= 2 * SAMPLE_EDGE else [*items[:SAMPLE_EDGE], *items[-SAMPLE_EDGE:]]


async def _event_facts(session: AsyncSession, units: Iterable[_Unit]) -> dict[int, tuple[datetime, str]]:
    """見本に写すイベントの時刻と種別。本文と引数は読まない。"""
    ids = sorted({event_id for unit in units for event_id, _, _ in unit.candidates})
    facts: dict[int, tuple[datetime, str]] = {}
    for start in range(0, len(ids), _LOOKUP_CHUNK):
        chunk = ids[start:start + _LOOKUP_CHUNK]
        for event_id, occurred_at, event_type in (await session.execute(
            select(EventRecord.id, EventRecord.occurred_at, EventRecord.event_type).where(EventRecord.id.in_(chunk))
        )).all():
            facts[event_id] = (as_utc(occurred_at), event_type)
    return facts


def _samples(unit: _Unit, facts: dict[int, tuple[datetime, str]]) -> list[dict]:
    return [
        {
            "id": event_id, "at": facts[event_id][0].isoformat(), "type": facts[event_id][1], "moid": moid,
            "name": _clip(name, _SAMPLE_NAME_LENGTH),
        }
        for event_id, moid, name in unit.candidates if event_id in facts
    ]


def _merge_samples(*groups: Sequence[dict]) -> list[dict]:
    """時刻の順に並べ、最初の 5 件と最後の 5 件を残す。前の時刻の検知が来れば最初の 5 件も入れ替わる。"""
    by_id = {sample["id"]: sample for group in groups for sample in group}
    ordered = sorted(by_id.values(), key=lambda s: (datetime.fromisoformat(s["at"]), s["id"]))
    return list(_edges(ordered))


def _merge_members(
    row: EventPatternDetectionRecord, moids: Iterable[str], display: Iterable[dict],
) -> list[str]:
    """数えるための moid は和集合（上限で止める）、表示の見本は先に入っていたものを残して足す。

    新しく加えた moid を返す。上限に達した後は加えないので、どれが新しいか分からず空になる。
    """
    kept = list(row.member_moids or [])
    known = set(kept)
    added: list[str] = []
    for moid in sorted(set(moids) - known):
        if len(kept) >= MEMBER_MOIDS_LIMIT:
            row.member_overflow = True
            break
        kept.append(moid)
        added.append(moid)
    row.member_moids = sorted(kept)
    shown = list(row.members or [])
    seen = {m["moid"] for m in shown}
    for member in display:
        if len(shown) >= MEMBER_SAMPLES_LIMIT:
            break
        if member["moid"] not in seen:
            shown.append(member)
            seen.add(member["moid"])
    row.members = shown
    return added


async def _overlapping_rows(
    session: AsyncSession, key: RecordKey, first_utc: datetime, last_utc: datetime, width: timedelta,
) -> list[EventPatternDetectionRecord]:
    """同じ鍵で、両側の幅を含めて時間の重なる行を古い順に返す（同じ回で作った行も含む）。"""
    return list((await session.scalars(
        select(EventPatternDetectionRecord)
        .where(
            EventPatternDetectionRecord.vcenter_id == key.vcenter_id,
            EventPatternDetectionRecord.pattern_id == key.pattern_id,
            EventPatternDetectionRecord.unit_kind == key.unit_kind,
            EventPatternDetectionRecord.subject_key == key.subject_key,
            EventPatternDetectionRecord.device_key == key.device_key,
            EventPatternDetectionRecord.first_utc <= last_utc + width,
            EventPatternDetectionRecord.last_utc >= first_utc - width,
        )
        .order_by(EventPatternDetectionRecord.first_utc, EventPatternDetectionRecord.id)
    )).all())


def _fold(target: EventPatternDetectionRecord, other: EventPatternDetectionRecord) -> None:
    """間を埋める検知で 1 つになった 2 つの行を、古い行にまとめる。"""
    target.first_utc = min(as_utc(target.first_utc), as_utc(other.first_utc))
    target.last_utc = max(as_utc(target.last_utc), as_utc(other.last_utc))
    target.event_count += other.event_count
    target.max_event_id = max(target.max_event_id, other.max_event_id)
    target.samples = _merge_samples(target.samples, other.samples)
    if other.member_moids is not None:
        target.member_overflow = target.member_overflow or other.member_overflow
        _merge_members(target, other.member_moids, other.members or [])
    target.name_snapshot = target.name_snapshot or other.name_snapshot


async def _write_unit(
    session: AsyncSession, unit: _Unit, facts: dict[int, tuple[datetime, str]], now: datetime,
    counted: _Counted,
) -> None:
    rows = await _overlapping_rows(session, unit.key, unit.first_utc, unit.last_utc, detection_width(unit.pattern))
    for row in rows:
        counted.see(row)
    event_ids = unit.event_ids
    samples = _samples(unit, facts)
    display = [{"moid": moid, "name": _clip(name, _SAMPLE_NAME_LENGTH)} for moid, name in unit.members or ()]
    if not rows:
        row = EventPatternDetectionRecord(
            vcenter_id=unit.key.vcenter_id, pattern_id=unit.key.pattern_id, unit_kind=unit.key.unit_kind,
            subject_key=unit.key.subject_key, device_key=unit.key.device_key, entity_type=unit.entity_type,
            name_snapshot=unit.name, first_utc=unit.first_utc, last_utc=unit.last_utc,
            event_count=len(set(event_ids)), max_event_id=max(event_ids), samples=_merge_samples(samples),
            member_overflow=False, created_at=now, updated_at=now,
        )
        if unit.members is not None:
            _merge_members(row, (moid for moid, _ in unit.members), display)
        session.add(row)
        await session.flush()
        counted.see(row)
        counted.baseline[row.id] = 0
        counted.ids[row.id] = set(event_ids)
        counted.gather(row.id, unit)
        return
    target, *others = rows
    for other in others:
        _fold(target, other)
        counted.fold(target.id, other.id)
        await session.delete(other)
    # 消した行の first_utc に合わせる前に消しておく（一意の制約の衝突を避ける）。
    await session.flush()
    target.first_utc = min(as_utc(target.first_utc), unit.first_utc)
    target.last_utc = max(as_utc(target.last_utc), unit.last_utc)
    added: list[str] = []
    if unit.members is not None:
        added = _merge_members(target, (moid for moid, _ in unit.members), display)
    # 数えるのは、回の始まりに数えてあった最大の ID より新しいイベント（遅れて届いたものも 1 回だけ）と、
    # まとまりに新しく加わった対象のイベントすべて（それまで数えていないことが確か）。
    joined = (i for moid in added for i in (unit.member_event_ids or {}).get(moid, ()))
    target.event_count += counted.add(target.id, event_ids, joined)
    counted.gather(target.id, unit)
    target.max_event_id = max(target.max_event_id, *event_ids)
    target.samples = _merge_samples(target.samples, samples)
    target.entity_type = unit.entity_type or target.entity_type
    target.name_snapshot = unit.name or target.name_snapshot
    target.updated_at = now
    await session.flush()


async def _settle_counts(
    session: AsyncSession, counted: _Counted, width: timedelta, now: datetime,
) -> None:
    """読んだ範囲が行の範囲を覆う行は、件数をまとまった検知の ID の数まで上げる（下げない）。

    行の範囲の前後の幅まで読んでいれば、その行に入る検知はこの回にすべて出ているので、ID の和集合が件数になる。
    前の回に取り込み済みで、どの検知にも入っていなかったイベントが、後から届いたイベントで検知に入ったときも
    数える（``max_event_id`` より古い ID は、足し算では数えられない）。覆えない行は足し算のまま。
    """
    for row_id, ids in counted.seen.items():
        row = await session.get(EventPatternDetectionRecord, row_id)
        if row is None or not ids:
            continue
        first, last = as_utc(row.first_utc), as_utc(row.last_utc)
        if any(start <= first - width and (end >= now or last + width <= end) for start, end in counted.reads[row_id]):
            row.event_count = max(row.event_count, len(ids))
    await session.flush()


async def _late_from(
    session: AsyncSession, after_id: int | None, vcenter_id: UUID, max_id: int,
    window_from: datetime, *, event_types: Collection[str], settings: Settings, now: datetime,
) -> tuple[datetime | None, datetime | None]:
    """前の回より後に入った、パターンの手順の種別（``event_types``）のイベントが窓より古ければ、読む範囲の始まり（保持期間を下限に）。

    2 つ目は、その一番古い時刻（切る前）。消えたイベントの期間に掛かるかは、読み終えてから
    ``safe_event_floor`` と比べる（削除のジョブが読んでいる間に進めることがある）。
    """
    if after_id is None:
        return None, None
    oldest = await session.scalar(
        select(func.min(EventRecord.occurred_at)).where(
            EventRecord.vcenter_id == vcenter_id,
            EventRecord.id > after_id,
            EventRecord.id <= max_id,
            EventRecord.event_type.in_(sorted(event_types)),
        )
    )
    if oldest is None or as_utc(oldest) >= window_from:
        return None, None
    floor = now - timedelta(days=settings.event_retention_days)
    return min(max(as_utc(oldest), floor), window_from), as_utc(oldest)


def _holes(
    cursor: EventPatternRecordCursor | None, *, late_clipped: bool, retention_floor: datetime,
) -> list[str]:
    """前の回の続きを読めなかった、全パターンに当たる理由（無ければ空）。あれば、vCenter の記録の始まりを進める（PR B）。

    前の回より後に起きたイベントは前の回より新しい ID を持つので、窓より古くても遅れて届いた範囲で読む。
    読めないのは、保持期間の削除で消えたか（前の回が保持期間の下限より前）、下限で切ったか、行数の上限で
    省いたときだけ。行数の上限は省いたパターンだけの話なので、ここには入れず、そのパターンの始まりだけを進める
    （``starts.write_recorded_starts``。Issue #575 の PR B2）。
    """
    reasons: list[str] = []
    if cursor is None:
        return reasons
    if as_utc(cursor.updated_at) < retention_floor:
        reasons.append("前の回がイベントの保持期間より前")
    if late_clipped:
        reasons.append("遅れて届いた範囲を保持期間で切った")
    return reasons


async def record_detections_for_vcenter(
    session: AsyncSession, vcenter_id: UUID, *, settings: Settings, now: datetime,
) -> RecordResult | None:
    """1 つの vCenter の窓の検知を記録し、カーソルを進める。確定は呼ぶ側（同じトランザクション）。

    PostgreSQL では advisory lock を取れなければ何もせず None を返す。鍵の書き込みを 1 つでも戻した回は、
    カーソルを進めない（次の回に同じ範囲を読み直す）。
    """
    if session.get_bind().dialect.name == "postgresql":
        acquired = await session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": RECORD_LOCK_KEY})
        if not acquired:
            return None
    # 定義の始まりは、定義より先に読む（理由は write_recorded_starts）。
    starts = await read_starts(session, [vcenter_id])
    catalog = await read_pattern_catalog(session)
    # 「起きていない」は、まだ記録しない（Issue #575 の PR D2 で足す）。種別も、遅れて届いたかの判定から外す。始まりの行は
    # アラートの評価が使うので、読めない定義と同じ扱いにして、消さず、記録したとも書かない。
    unrecorded = {p.id for p in catalog.active if p.kind == "absence"}
    catalog = replace(
        catalog, active=tuple(p for p in catalog.active if p.id not in unrecorded),
        unreadable=catalog.unreadable | unrecorded,
    )
    patterns = catalog.active
    # 読む前の最大の ID をカーソルにする。読んでいる間に入ったイベントは次の回に拾う。
    max_id = await session.scalar(select(func.max(EventRecord.id)).where(EventRecord.vcenter_id == vcenter_id)) or 0
    cursor = await session.get(EventPatternRecordCursor, vcenter_id)
    # 最大の ID がカーソルより小さければ、イベントの ID が戻った（SQLite は表が空になると ID を使い回す。
    # PostgreSQL でも、その vCenter のイベントが全部消えると起きる）。この回は保持期間の範囲で読み直す。
    reset = cursor is not None and max_id < cursor.last_event_id
    if reset:
        logger.warning(
            "検知の記録: vCenter %s のイベントの最大の ID（%s）が記録の位置（%s）より小さいため、位置を戻して読み直します",
            vcenter_id, max_id, cursor.last_event_id if cursor is not None else None,
        )
    after_id = None if cursor is None else 0 if reset else cursor.last_event_id
    window_from = now - timedelta(minutes=settings.detection_record_window_minutes)
    late_from, late_oldest = await _late_from(
        session, after_id, vcenter_id, max_id, window_from,
        event_types=catalog.event_types, settings=settings, now=now,
    )

    found = await query_event_patterns(
        session, window_from, now, vcenter_id=vcenter_id, entity_moid=None, patterns=patterns,
    )
    detections, omitted = found.detections, found.omitted
    if omitted:
        logger.warning(
            "検知の記録: vCenter %s で行数の上限を超えたため、この回は記録せず、"
            "そのパターンの記録の始まりをこの回に進めます: %s",
            vcenter_id, ", ".join(omitted),
        )
    retention_floor = now - timedelta(days=settings.event_retention_days)
    # まとまりの入力は、窓より前にパターンごとの幅（_pad）だけ広げて別に読む。前の回に窓を出たほかのホストの検知とも
    # まとまりを作る（窓の端をまたぐまとまりを、どの回も記録しない穴を塞ぐ）。対象ごとの行も、
    # この読みの窓に掛かる検知から作る（下の units）。広げた読みで上限を超えたパターンは、窓の検知を使う。
    padded_reads = {p.id: (max(window_from - _pad(p), retention_floor), now) for p in patterns}
    padded, padded_omitted = await _query_ranges(session, vcenter_id, patterns, padded_reads)
    if padded_omitted:
        logger.warning(
            "検知の記録: vCenter %s でまとまりのために広げて読んだ範囲が行数の上限を超えたため、"
            "窓の中の検知だけでまとめました: %s",
            vcenter_id, ", ".join(padded_omitted),
        )
    fallback = set(padded_omitted)
    grouping_input = [
        *(d for d in padded if d.pattern.id not in fallback and d.pattern.id not in omitted),
        *(d for d in detections if d.pattern.id in fallback),
    ]
    late_omitted: list[str] = []
    late: list[PatternDetection] = []
    late_reads: dict[str, _Range] = {}
    if late_from is not None and late_from < window_from:
        # 遅れて届いた範囲は別に読む。上限を超えても、いつもの窓の検知は失わない。前後をパターンごとの幅だけ広げ、
        # 前の回に記録したほかのホストの検知とも、まとまりを作る。いつもの窓と重なって同じ検知が 2 回出ても、
        # 行は重なりの規則で 1 つになり、件数は ID の集合で 1 回だけ数える。
        late_reads = {
            p.id: (max(late_from - _pad(p), retention_floor), min(window_from + _pad(p), now)) for p in patterns
        }
        late, late_omitted = await _query_ranges(session, vcenter_id, patterns, late_reads)
        if late_omitted:
            logger.warning(
                "検知の記録: vCenter %s で遅れて届いたイベントの範囲 %s〜%s が行数の上限を超えたため、"
                "記録せず（次の回からは読みません）、そのパターンの記録の始まりを窓の始まりに進めます: %s",
                vcenter_id, late_from.isoformat(), window_from.isoformat(), ", ".join(late_omitted),
            )
    relations = await read_group_relations_safely(
        session, [*detections, *grouping_input, *late], context="検知の記録", now=now,
    )
    # いつもの窓と遅れた範囲は別々にまとめる（同じ検知を 2 回入れると、同じホストが 2 回まとまりに入る）。
    # 広げた部分だけで閉じるまとまりは、前の回に記録してあるので書かない。
    window_read = (window_from, now)
    # 対象ごとの行は窓の検知から作る。広げた読みで出た同じ検知（窓に掛かるもの）を使い、行の範囲を覆う読みとして
    # 件数を合わせる。広げた読みで上限を超えたパターンは、窓だけの読みの検知を使う。
    units = [
        *(
            replace(_entity_unit(d), read=padded_reads[d.pattern.id])
            for d in grouping_input if d.pattern.id not in fallback and d.last_utc >= window_from
        ),
        *(replace(_entity_unit(d), read=window_read) for d in detections if d.pattern.id in fallback),
        *(replace(_entity_unit(d), read=late_reads[d.pattern.id]) for d in late),
    ]
    for row in group_detections(grouping_input, relations.clusters, relations.local_devices):
        if isinstance(row, DetectionGroup) and row.last_utc >= window_from:
            read = window_read if row.pattern.id in fallback else padded_reads[row.pattern.id]
            units.append(replace(_group_unit(row, relations), read=read))
    for row in group_detections(late, relations.clusters, relations.local_devices):
        if isinstance(row, DetectionGroup):
            units.append(replace(_group_unit(row, relations), read=late_reads[row.pattern.id]))
    facts = await _event_facts(session, units)
    # イベントが残っている始まりは、読み終えてから決める（読んでいる間に削除が確定しても、その締め切りが見える）。
    # 消えたイベントは、それより問い合わせの幅だけ後までに終わる検知を作れなくする。
    kept_from = await events_kept_from(session, vcenter_id, settings=settings, now=now)
    safe_floor = safe_event_floor(kept_from, patterns, settings)
    late_clipped = late_oldest is not None and late_oldest < safe_floor
    holes = _holes(cursor, late_clipped=late_clipped, retention_floor=safe_floor)
    if holes:
        logger.warning(
            "検知の記録: vCenter %s で読めなかった範囲があるため、記録の始まりをこの回に進めます: %s",
            vcenter_id, ", ".join(holes),
        )

    by_key: dict[RecordKey, list[_Unit]] = defaultdict(list)
    for unit in units:
        by_key[unit.key].append(unit)
    # 鍵のセーブポイントより前に、必ず SQL を出す書き込みをしておく。pysqlite は SELECT の前に BEGIN を出さないので、
    # これが無いと最初のセーブポイントが一番外のトランザクションになり、その RELEASE で確定してしまう。
    # 読む前に書くと、問い合わせの間ずっと SQLite の書き込みのロックを持つので、鍵のループの直前にする。
    # 記録の始まり（recorded_since）は、それより後に終わった検知をすべて記録したと言える確かな下限そのもの
    # （読む側は窓を引かない。PR #668 の指摘: 省いた回の時刻から窓を引くと、省いた窓そのものを「記録した」と
    # 告げてしまう）。窓を読めたパターンは、窓の始まりより後に終わった検知をすべて記録している（問い合わせは窓の前を
    # 幅だけ読み、窓に掛かる検知を返す）ので窓の始まり。窓を行数の上限で省いたパターンだけは、その回の時刻。
    # 遅れた範囲を省いたパターンは、穴より前が確かでないだけなので、窓の始まり。
    # 下限の規則（記録の保持期間・イベントが残っている始まり）は record_bound.recording_lower_bound に集める。
    certain_from = recording_lower_bound(window_from, now=now, settings=settings, event_floor=safe_floor)
    first_run = cursor is None
    if cursor is None:
        cursor = EventPatternRecordCursor(
            vcenter_id=vcenter_id, last_event_id=0, recorded_since=certain_from, updated_at=now,
        )
        session.add(cursor)
        await session.flush()
    else:
        await session.execute(
            update(EventPatternRecordCursor)
            .where(EventPatternRecordCursor.vcenter_id == vcenter_id)
            # 記録の始まりは後ろに戻さない（窓が記録の保持期間より長いと、窓の始まりが削除の締め切りより前になる）。
            # 削除のジョブが同時に進めた値も、読み直さずに SQL の中で比べて守る。
            .values(updated_at=now, **({"recorded_since": case(
                (EventPatternRecordCursor.recorded_since < certain_from, certain_from),
                else_=EventPatternRecordCursor.recorded_since,
            )} if holes else {}))
        )
        if reset:
            # 戻る前の ID で数えた行は、その ID のイベントがもう無い。使い回された ID を数え落とさないよう、
            # 今の最大より大きい max_event_id を 0 に戻す。
            cursor.last_event_id = 0
            await session.execute(
                update(EventPatternDetectionRecord)
                .where(
                    EventPatternDetectionRecord.vcenter_id == vcenter_id,
                    EventPatternDetectionRecord.max_event_id > max_id,
                )
                .values(max_event_id=0)
            )
    # カーソルの後、記録の行の前に書く（どの回も同じ順でロックを取る）。後から足した・条件を変えた定義は、古い条件の
    # 記録の行が残っているので、この回の時刻から数える。vCenter の最初の回には前の行が無いので、窓の始まりから数える。
    await write_recorded_starts(
        session, vcenter_id, patterns, seen=starts, unreadable=catalog.unreadable, now=now,
        fresh=certain_from if first_run else now,
        holes={**dict.fromkeys(late_omitted, certain_from), **dict.fromkeys(omitted, now)},
    )
    written = failed = 0
    for key in sorted(by_key, key=lambda k: (k.pattern_id, k.unit_kind, k.subject_key, k.device_key)):
        counted = _Counted()
        try:
            # 一意の違反（同時に動いた書き手）は、その鍵だけを戻して次の回に回す。
            async with session.begin_nested():
                for unit in sorted(by_key[key], key=lambda u: (u.first_utc, u.last_utc)):
                    await _write_unit(session, unit, facts, now, counted)
                await _settle_counts(session, counted, detection_width(by_key[key][0].pattern), now)
            written += 1
        except IntegrityError as exc:
            failed += 1
            logger.warning(
                "検知の記録: %s/%s/%s の書き込みを戻しました: %s",
                key.pattern_id, key.unit_kind, key.subject_key, type(exc).__name__,
            )

    if failed == 0:
        cursor.last_event_id = max(cursor.last_event_id, max_id)
    await session.flush()
    return RecordResult(window_from, written, failed, tuple(omitted), late_from, tuple(late_omitted))


async def record_all_vcenters(settings: Settings, *, now: datetime | None = None) -> None:
    """有効な vCenter ごとに、別のトランザクションで記録する。

    取り消しや失敗のときは、その vCenter の書き込み（行とカーソル）をすべて戻し、記録の済んだ vCenter は残す。
    """
    now = now or utcnow()
    async with session_scope(settings=settings) as session:
        vcenter_ids = list((await session.scalars(
            select(VCenter.id).where(VCenter.is_enabled.is_(True)).order_by(VCenter.name)
        )).all())
    for vcenter_id in vcenter_ids:
        try:
            async with session_scope(settings=settings) as session:
                result = await record_detections_for_vcenter(session, vcenter_id, settings=settings, now=now)
        except Exception:
            logger.exception("検知の記録に失敗しました: vCenter %s", vcenter_id)
            continue
        if result is None:
            logger.info("検知の記録: ほかのトランザクションがロックを持っているため、この回を飛ばしました")
            return


# --- 読み取り（Issue #574 の PR B） --------------------------------------------------------------


# カーソルの updated_at がこれより古ければ、ジョブが動いていないとみなす（間隔の 3 倍と 15 分の長いほう）。
STALE_INTERVAL_FACTOR = 3
STALE_MIN = timedelta(minutes=15)

type NotRecordedReason = Literal["disabled", "no_cursor", "stale", "before_recorded_since"]


def stale_after(settings: Settings) -> timedelta:
    return max(timedelta(seconds=settings.detection_record_interval_seconds) * STALE_INTERVAL_FACTOR, STALE_MIN)


@dataclass(frozen=True, slots=True)
class RecordingState:
    """vCenter の記録の状態。``recorded_since`` は回数を数えられる範囲の始まり（それより後に終わった検知は記録済み）。

    ``reason`` は記録していない理由（``disabled``: 間隔 0、``no_cursor``: まだ 1 回も記録していない、
    ``stale``: カーソルが ``stale_after`` より古い）。記録しているときは None。
    """

    recording: bool
    recorded_since: datetime | None
    window_days: int | None
    reason: NotRecordedReason | None = None


@dataclass(frozen=True, slots=True)
class DetectionHistory:
    """今の検知より前の、同じ鍵の記録の回数。記録していないときは ``count`` が None（0 回と区別する）。"""

    status: Literal["recorded", "not_recorded"]
    count: int | None
    last_first_utc: datetime | None
    last_last_utc: datetime | None
    recorded_since: datetime | None
    window_days: int | None
    # 記録していない理由（RecordingState の理由と、検知が記録の始まりより前の ``before_recorded_since``）。
    reason: NotRecordedReason | None = None


async def recording_states(
    session: AsyncSession, vcenter_ids: Iterable[UUID], *, settings: Settings, now: datetime,
) -> dict[UUID, RecordingState]:
    """vCenter ごとの記録の状態を 1 本で読む。回数を数えるときは、パターンごとの ``pattern_recording_states`` を使う。

    始まりは、カーソルの ``recorded_since``（確かな下限そのもの。最初の回と、保持期間の穴の回の、窓の始まり）と、
    記録の保持期間の始まりの遅いほう。窓は引かない（PR #668 の指摘）。ジョブを止めている（間隔 0）、カーソルがまだ無い、
    カーソルが ``stale_after`` より古い（ジョブが動いていない）vCenter は ``recording`` が偽。プロセスの
    ``SCHEDULER_ENABLED`` は見ず、DB のカーソルで決める（ジョブはほかのプロセスで動くことがある）。
    """
    ids = set(vcenter_ids)
    window_days = settings.detection_record_retention_days or None
    disabled = settings.detection_record_interval_seconds == 0
    states = {vid: RecordingState(False, None, window_days, "disabled" if disabled else "no_cursor") for vid in ids}
    if disabled or not ids:
        return states
    for vid, started, updated in (await session.execute(
        select(
            EventPatternRecordCursor.vcenter_id, EventPatternRecordCursor.recorded_since,
            EventPatternRecordCursor.updated_at,
        )
        .where(EventPatternRecordCursor.vcenter_id.in_(sorted(ids)))
    )).all():
        # 読む側はイベントの保持期間を見ない（記録の行はイベントより長く残す）。記録の保持期間だけで切り上げる。
        since = recording_lower_bound(as_utc(started), now=now, settings=settings)
        if as_utc(updated) < now - stale_after(settings):
            states[vid] = RecordingState(False, since, window_days, "stale")
        else:
            states[vid] = RecordingState(True, since, window_days)
    return states


async def pattern_recording_states(
    session: AsyncSession, vcenter_ids: Iterable[UUID], patterns: Mapping[str, EventPattern | None], *,
    settings: Settings, now: datetime,
) -> dict[tuple[UUID, str], RecordingState]:
    """vCenter とパターンごとの記録の状態。始まりは、vCenter の ``recorded_since`` とパターンの ``started_at`` の遅いほう。

    パターンの行が無い・今の条件の行でない・まだ記録していないときは、記録していない（``no_cursor``）とする。
    足した直後に「初めて」と言わないためである。vCenter 全体が記録していないときは、その理由のままにする。
    ``patterns`` は ID から今の定義を引く表で、定義が無くなったパターンは None（記録していない）。
    """
    ids = set(vcenter_ids)
    vcenters = await recording_states(session, ids, settings=settings, now=now)
    starts = await read_starts(session, ids)
    states: dict[tuple[UUID, str], RecordingState] = {}
    for vid, state in vcenters.items():
        for pattern_id, pattern in patterns.items():
            row = starts.get((vid, pattern_id))
            started = row.started_at if row is not None and pattern is not None and row.applies_to(pattern) else None
            if state.recorded_since is None:
                states[vid, pattern_id] = state
            elif started is None:
                states[vid, pattern_id] = replace(
                    state, recording=False, recorded_since=None, reason=state.reason or "no_cursor",
                )
            else:
                states[vid, pattern_id] = replace(state, recorded_since=max(state.recorded_since, started))
    return states


async def read_detection_history(
    session: AsyncSession, items: Sequence[PatternDetection | DetectionGroup], *, settings: Settings, now: datetime,
) -> list[DetectionHistory]:
    """検知とまとまりごとに、同じ鍵の記録のうち ``last_utc < first_utc - 幅`` の行を数える（items と同じ順）。

    今の 1 回分（同じ回の前半を含む）は数えない。記録の行は全部の鍵をまとめて 1 本で読む。
    記録の始まりより前に始まった検知は、過去を数えられないので記録していないとして返す。
    """
    keyed = [
        (group_key(item) if isinstance(item, DetectionGroup) else entity_key(item),
         item.first_utc, item.first_utc - detection_width(item.pattern))
        for item in items
    ]
    states = await pattern_recording_states(
        session, {key.vcenter_id for key, _, _ in keyed}, {item.pattern.id: item.pattern for item in items},
        settings=settings, now=now,
    )

    def counted(key: RecordKey, first_utc: datetime) -> RecordingState | None:
        state = states[key.vcenter_id, key.pattern_id]
        ok = state.recording and state.recorded_since is not None and first_utc >= state.recorded_since
        return state if ok else None

    wanted = [(key, cutoff, state) for key, first, cutoff in keyed if (state := counted(key, first)) is not None]
    spans: dict[RecordKey, list[tuple[datetime, datetime]]] = defaultdict(list)
    if wanted:
        record = EventPatternDetectionRecord
        keys = sorted({key for key, _, _ in wanted}, key=lambda k: (str(k.vcenter_id), k.pattern_id, k.unit_kind,
                                                                     k.subject_key, k.device_key))
        for vid, pattern_id, unit_kind, subject_key, device_key, first_utc, last_utc in (await session.execute(
            select(record.vcenter_id, record.pattern_id, record.unit_kind, record.subject_key, record.device_key,
                   record.first_utc, record.last_utc)
            .where(
                or_(*(and_(
                    record.vcenter_id == k.vcenter_id, record.pattern_id == k.pattern_id,
                    record.unit_kind == k.unit_kind, record.subject_key == k.subject_key,
                    record.device_key == k.device_key,
                ) for k in keys)),
                record.last_utc >= min(state.recorded_since for _, _, state in wanted if state.recorded_since),
                record.last_utc < max(cutoff for _, cutoff, _ in wanted),
            )
        )).all():
            spans[RecordKey(vid, pattern_id, unit_kind, subject_key, device_key)].append(
                (as_utc(first_utc), as_utc(last_utc)),
            )

    results: list[DetectionHistory] = []
    for key, first, cutoff in keyed:
        state = states[key.vcenter_id, key.pattern_id]
        if counted(key, first) is None:
            reason = state.reason if not state.recording else "before_recorded_since"
            results.append(DetectionHistory(
                "not_recorded", None, None, None, state.recorded_since, state.window_days, reason,
            ))
            continue
        since = state.recorded_since
        assert since is not None
        past = [span for span in spans.get(key, ()) if since <= span[1] < cutoff]
        latest = max(past, key=lambda span: span[1], default=(None, None))
        results.append(DetectionHistory("recorded", len(past), latest[0], latest[1], since, state.window_days))
    return results
