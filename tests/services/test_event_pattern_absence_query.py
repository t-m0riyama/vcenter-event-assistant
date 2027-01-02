"""「起きていない」の判定のうち、DB を読む側を SQLite のファイルと PostgreSQL で確かめる（Issue #575 の PR C1）。

読む範囲、収集の範囲とイベントを読む順、読む範囲の直前の 1 件、流す SQL の本数。PostgreSQL は
``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す（スキーマを消す）。
"""

from __future__ import annotations

import itertools
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import EventCollectionSpan, EventEntity, EventRecord, VCenter
from vcenter_event_assistant.services.event_patterns import query
from vcenter_event_assistant.services.event_patterns.coverage import EVENTS_COLLECTOR
from vcenter_event_assistant.services.event_patterns.definitions import (
    BUILTIN_PATTERNS,
    EventPattern,
    PatternStep,
    TargetRule,
)

T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)
LOST, BACK = "test.lost", "test.back"
HOUR = 60
ABSENCE = EventPattern(
    id="not-back", title="戻らない", description="d", level="error", kind="absence",
    steps=(PatternStep(frozenset({LOST})),), awaits=frozenset({BACK}),
    target=TargetRule(frozenset({"host", "object"}), frozenset({"HostSystem"})), within_minutes=30,
)
_KEYS = itertools.count(1)

type Sessions = async_sessionmaker[AsyncSession]


def _at(minute: float) -> datetime:
    return T0 + timedelta(minutes=minute)


@pytest.fixture(params=["sqlite", "postgres"])
async def sessions(request, tmp_path) -> AsyncIterator[Sessions]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'absence.db'}"
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL", "")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB (schema is cleared)")
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        if request.param == "postgres":
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _vc(sessions: Sessions, *spans: tuple[float, float]) -> uuid.UUID:
    vid = uuid.uuid4()
    async with sessions.begin() as session:
        session.add(VCenter(id=vid, name=f"vc-{vid.hex[:6]}", host="h", port=443, username="u", password="p"))
        await session.flush()
        session.add_all(EventCollectionSpan(
            vcenter_id=vid, collector_id=EVENTS_COLLECTOR, span_start=_at(a), span_end=_at(b), claimed_end=_at(b),
        ) for a, b in spans)
    return vid


def _rows(vid: uuid.UUID, *specs: tuple) -> list[EventRecord]:
    """``(分, 種別[, ホストの moid])`` の並び。"""
    return [
        EventRecord(
            vcenter_id=vid, occurred_at=_at(minute), event_type=event_type, vmware_key=next(_KEYS), message="",
            entities=[EventEntity(
                vcenter_id=vid, entity_moid=moid[0] if moid else "host-1", role="host", entity_type="HostSystem",
                entity_name=moid[0] if moid else "host-1", position=0, is_primary=False,
            )],
        )
        for minute, event_type, *moid in specs
    ]


async def _seed(sessions: Sessions, vid: uuid.UUID, *specs: tuple) -> None:
    async with sessions.begin() as session:
        session.add_all(_rows(vid, *specs))


def _minute(at: datetime) -> float:
    return (at - T0) / timedelta(minutes=1)


async def _find(
    sessions: Sessions, start: float, end: float, *, now: float, vid: uuid.UUID | None = None, pattern=ABSENCE,
) -> tuple[list[tuple], list[tuple]]:
    async with sessions() as session:
        found = await query.query_event_patterns(
            session, _at(start), _at(end), vcenter_id=vid, entity_moid=None, patterns=(pattern,), now=_at(now),
        )
    assert found.omitted == []
    return (
        sorted((d.entity_moid, _minute(d.first_utc), _minute(d.answered_utc) if d.answered_utc else None)
               for d in found.detections),
        sorted((u.entity_moid, _minute(u.origin_utc)) for u in found.undecided),
    )


async def test_the_answer_does_not_depend_on_the_period(sessions) -> None:
    """切断が続くホストは、最初の切断が読む範囲の外でも、続きを新しい検知にしない。"""
    vid = await _vc(sessions, (-60, 60 * HOUR))
    # host-1 は 0 分に切れたまま 7 時間ごとに切断が出る。host-2 は 30 時間目に戻り、31 時間目にまた切れる。
    await _seed(
        sessions, vid, *((7 * HOUR * i, LOST, "host-1") for i in range(8)),
        (0, LOST, "host-2"), (30 * HOUR, BACK, "host-2"), (31 * HOUR, LOST, "host-2"),
    )
    for start in range(-1, 50):
        found, undecided = await _find(sessions, start * HOUR, 52 * HOUR, now=60 * HOUR)
        expected = [("host-1", 0, None), ("host-2", 0, 30 * HOUR)] if start <= 0 else []
        expected += [("host-2", 31 * HOUR, None)] if start <= 31 else []
        assert (found, undecided) == (expected, []), start


async def test_the_event_just_before_the_period_decides(sessions) -> None:
    """直前が待つ種別、直前の起点との間に収集の抜けがある、直前が無い、の 3 つは新しい 1 回。"""
    vid = await _vc(sessions, (-60, 2 * HOUR), (3 * HOUR, 30 * HOUR))
    other = await _vc(sessions, (-60, 30 * HOUR))
    at = 20 * HOUR
    await _seed(
        sessions, vid,
        (10 * HOUR, LOST, "continued"), (at, LOST, "continued"),
        (10 * HOUR, LOST, "answered"), (11 * HOUR, BACK, "answered"), (at, LOST, "answered"),
        (1 * HOUR, LOST, "gap"), (at, LOST, "gap"),
        (at, LOST, "first"),
        # 同じ時刻は ID の順で、後の行が直前になる。
        (10 * HOUR, BACK, "tie"), (10 * HOUR, LOST, "tie"), (at, LOST, "tie"),
    )
    # 同じ moid の別の vCenter の行は、直前の 1 件にしない。
    await _seed(sessions, other, (12 * HOUR, LOST, "first"), (at, LOST, "other-vc"))
    for scope in (None, vid):
        found, undecided = await _find(sessions, at - 10, at + HOUR, now=25 * HOUR, vid=scope)
        expected = [(name, at, None) for name in ("answered", "first", "gap")]
        assert found == (sorted([*expected, ("other-vc", at, None)]) if scope is None else expected)
        assert undecided == []


async def test_an_origin_days_before_the_period_still_continues(sessions) -> None:
    """窓の合計（21 時間）より前の起点も、最後の全期間の段で見つける。"""
    vid = await _vc(sessions, (-60, 60 * HOUR))
    await _seed(sessions, vid, (0, LOST), (30 * HOUR, LOST))
    assert await _find(sessions, 29 * HOUR, 40 * HOUR, now=50 * HOUR) == ([], [])


async def test_a_span_that_ends_before_the_period_still_joins_two_origins(sessions) -> None:
    """2 つの起点をつなぐ収集の範囲は、期間の始まりより前に終わっていても読む（イベントを読む始まりから見る）。"""
    vid = await _vc(sessions, (-60, 15))
    await _seed(sessions, vid, (0, LOST), (10, LOST))
    assert await _find(sessions, 35, 100, now=100) == ([], [])


async def test_a_past_period_sees_the_answer_after_its_end(sessions) -> None:
    vid = await _vc(sessions, (-60, 10 * HOUR))
    await _seed(sessions, vid, (55, LOST, "answered"), (70, BACK, "answered"), (55, LOST, "late"), (88, BACK, "late"),
                (59, LOST, "never"), (60, LOST, "after the period"))
    # 切断だけが期間に入る検知も出る。届いた時刻は、読んだ範囲（期間の終わり + 30 分）に見えた分だけ。
    assert await _find(sessions, 50, 60, now=9 * HOUR) == ([("late", 55, 88), ("never", 59, None)], [])
    # 期限がちょうど期間の始まりなら入り、それより前なら入らない。
    assert (await _find(sessions, 89, 90, now=9 * HOUR))[0] == [("after the period", 60, None), ("never", 59, None)]
    assert (await _find(sessions, 90, 95, now=9 * HOUR))[0] == [("after the period", 60, None)]


async def test_undecided_follows_the_recovered_span(sessions) -> None:
    """収集が止まっている間は「待ち」の後に「判定できなかった」、復旧して範囲が続けば確定に変わる。"""
    vid = await _vc(sessions, (-60, 20))
    await _seed(sessions, vid, (0, LOST))
    assert await _find(sessions, 0, 40, now=40) == ([], [])
    assert await _find(sessions, 0, 100, now=100) == ([], [("host-1", 0)])
    assert await _find(sessions, 31, 100, now=100) == ([], [])
    async with sessions.begin() as session:
        await session.execute(update(EventCollectionSpan).values(span_end=_at(110), claimed_end=_at(110)))
    assert await _find(sessions, 0, 110, now=110) == ([("host-1", 0, None)], [])


async def test_a_collection_between_the_two_reads_does_not_confirm(sessions, monkeypatch) -> None:
    """最初の読みの直後に、別の接続で再接続と収集の範囲が確定しても、誤って確定しない。

    読む順によらず最初の SELECT の後に割り込むので、イベントを先に読む作りなら、再接続を見ないまま範囲だけが
    延びて見えて検知になる。
    """
    vid = await _vc(sessions, (-60, 20))
    await _seed(sessions, vid, (0, LOST))
    original, pending = AsyncSession.execute, [True]

    async def collect_after_the_first_read(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if pending:
            pending.clear()
            async with sessions.begin() as writer:
                writer.add_all(_rows(vid, (10, BACK)))
                await writer.execute(update(EventCollectionSpan).values(span_end=_at(60), claimed_end=_at(60)))
        return result

    monkeypatch.setattr(AsyncSession, "execute", collect_after_the_first_read)
    assert await _find(sessions, 0, 60, now=60) == ([], [])
    assert not pending


async def test_row_limit_counts_the_awaited_events(sessions, monkeypatch) -> None:
    vid = await _vc(sessions, (-60, 500))
    await _seed(sessions, vid, (0, LOST), (40, BACK), (50, BACK))
    for limit, omitted in ((3, []), (2, ["not-back"])):
        monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", limit)
        async with sessions() as session:
            found = await query.query_event_patterns(
                session, _at(0), _at(100), vcenter_id=None, entity_moid=None, patterns=(ABSENCE,), now=_at(400),
            )
        assert (found.omitted, len(found.detections), found.undecided) == (omitted, 1 - len(omitted), [])


async def test_untyped_host_objects_count_for_the_event_before_the_period(sessions) -> None:
    """種類の無い ``object`` を moid の形で補う条件は、直前の 1 件にも当てる。"""
    vid = await _vc(sessions, (-60, 30 * HOUR))
    async with sessions.begin() as session:
        rows = _rows(vid, (0, LOST, "host-9"), (10 * HOUR, LOST, "host-9"))
        for row in rows:
            row.entities[0].role, row.entities[0].entity_type = "object", None
        session.add_all(rows)
    assert (await _find(sessions, -10, 20 * HOUR, now=20 * HOUR))[0] == [("host-9", 0, None)]
    assert (await _find(sessions, 9 * HOUR, 20 * HOUR, now=20 * HOUR))[0] == []


async def test_extra_statements_only_when_needed(sessions) -> None:
    """``absence`` が無ければパターンごとに 1 本のまま。あれば範囲が 1 本、先頭が起点の対象があれば直前の 1 件。"""
    vid = await _vc(sessions, (-60, 100 * HOUR))
    sql: list[str] = []
    async with sessions() as session:
        bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", lambda *args: sql.append(args[2]))

    async def count(patterns, start: float = 0) -> tuple[int, int, int]:
        sql.clear()
        async with sessions() as session:
            await query.query_event_patterns(
                session, _at(start), _at(start + 60), vcenter_id=None, entity_moid=None, patterns=patterns,
                now=_at(99 * HOUR),
            )
        spans = sum("event_collection_spans" in s for s in sql)
        previous = sum("row_number()" in s for s in sql)
        return sum("events" in s for s in sql) - previous, spans, previous

    builtins = len(BUILTIN_PATTERNS)
    second = replace(ABSENCE, id="not-back-2")
    assert await count(BUILTIN_PATTERNS) == (builtins, 0, 0)
    assert await count((*BUILTIN_PATTERNS, ABSENCE, second)) == (builtins + 2, 1, 0)
    # 先頭が待つ種別なら、直前を見なくても決まる。
    await _seed(sessions, vid, (0, BACK), (1, LOST))
    assert await count((ABSENCE,)) == (1, 1, 0)
    # 直前が近ければ 1 本、履歴のどこにも無ければ、窓を広げながら最後は全期間を見る。
    await _seed(sessions, vid, (50 * HOUR, LOST, "near"), (50 * HOUR + 40, LOST, "near"))
    assert await count((ABSENCE,), 50 * HOUR + 35) == (1, 1, 1)
    await _seed(sessions, vid, (70 * HOUR, LOST, "new"))
    assert await count((ABSENCE,), 70 * HOUR) == (1, 1, 4)


async def test_absence_needs_the_current_time(sessions) -> None:
    async with sessions() as session:
        with pytest.raises(ValueError, match="now"):
            await query.query_event_patterns(
                session, _at(0), _at(60), vcenter_id=None, entity_moid=None, patterns=(ABSENCE,),
            )


@pytest.mark.parametrize("sessions", ["sqlite"], indirect=True)
@pytest.mark.parametrize("window", [timedelta(hours=1), None], ids=["one hour", "all history"])
async def test_sqlite_reads_the_previous_event_from_the_type_index(sessions, window) -> None:
    """種別と時刻の索引から始める。子表の対象の索引から始めると、少ない種別でも対象の全イベントを読む。"""
    async with sessions() as session:
        stmt = query._previous_events_statement(ABSENCE, _at(0), window, {(uuid.uuid4(), "host-1")})
        sql = str(stmt.compile(dialect=session.get_bind().dialect, compile_kwargs={"literal_binds": True}))
        conn = await session.connection()
        plan = [row[-1] for row in (await conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql)).all()]
    events_at, entities_at = (
        next(i for i, line in enumerate(plan) if f"SEARCH {table} " in line) for table in ("events", "event_entities")
    )
    assert events_at < entities_at and "ix_events_event_type_occurred_at" in plan[events_at], plan
    assert "(event_id=?" in plan[entities_at], plan
