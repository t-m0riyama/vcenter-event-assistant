"""検知の記録（Issue #574 の PR A）のうち、PostgreSQL で確かめるもの。

CI の ``auth-postgres`` のジョブが ``-k postgres`` で流す。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用の
テスト DB を指すときだけ流す（スキーマを消す）。SQLite の側は通常のテストで流れる。
"""

from __future__ import annotations

import itertools
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import (
    EventEntity,
    EventPatternDetectionRecord,
    EventPatternRecordCursor,
    EventPatternStart,
    EventRecord,
    VCenter,
)
from vcenter_event_assistant.services.event_patterns import catalog, history
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.starts import claim_start, definition_hash, read_starts
from vcenter_event_assistant.settings import Settings

T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)
LOST = "vim.event.HostConnectionLostEvent"
SETTINGS = Settings(_env_file=None)
_KEYS = itertools.count(1)


def _at(minute: float) -> datetime:
    return T0 + timedelta(minutes=minute)


def _postgres_url() -> str:
    url = os.environ.get("VEA_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB (schema is cleared)")
    return url


@pytest.fixture(params=["sqlite", "postgres"])
async def sessions(request, tmp_path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    url = _postgres_url() if request.param == "postgres" else f"sqlite+aiosqlite:///{tmp_path / 'records.db'}"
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


async def _seed(session: AsyncSession, vid: uuid.UUID, host: str, *minutes: float) -> None:
    for minute in minutes:
        session.add(EventRecord(
            vcenter_id=vid, occurred_at=_at(minute), event_type=LOST, vmware_key=next(_KEYS), message="",
            entities=[EventEntity(
                vcenter_id=vid, entity_moid=host, role="host", entity_type="HostSystem", entity_name=host,
                position=0, is_primary=False,
            )],
        ))
    await session.flush()


async def _vcenter(sessions: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    vid = uuid.uuid4()
    async with sessions.begin() as session:
        session.add(VCenter(id=vid, name=f"vc-{vid.hex[:6]}", host="h", port=443, username="u", password="p"))
    return vid


async def test_unique_conflict_rolls_back_only_that_key(sessions, monkeypatch) -> None:
    """一意の違反は鍵ごとのセーブポイントで戻り、ほかの鍵は書かれる（PostgreSQL でも中断しない）。

    戻した鍵がある回は、カーソルを進めない。
    """
    vid = await _vcenter(sessions)
    async with sessions.begin() as session:
        await _seed(session, vid, "host-1", 0, 1, 2)
        await _seed(session, vid, "host-2", 0, 1, 2)
        assert await history.record_detections_for_vcenter(session, vid, settings=SETTINGS, now=_at(30))
    async with sessions() as session:
        first_cursor = (await session.get(EventPatternRecordCursor, vid)).last_event_id
    original = history._overlapping_rows

    async def miss_host_1(session, key, *args):
        return [] if key.subject_key == "host-1" else await original(session, key, *args)

    monkeypatch.setattr(history, "_overlapping_rows", miss_host_1)
    async with sessions.begin() as session:
        await _seed(session, vid, "host-1", 3)
        await _seed(session, vid, "host-2", 3)
        result = await history.record_detections_for_vcenter(session, vid, settings=SETTINGS, now=_at(30))
        assert result is not None and result.failed_keys == 1
    async with sessions() as session:
        rows = (await session.scalars(
            select(EventPatternDetectionRecord).order_by(EventPatternDetectionRecord.subject_key)
        )).all()
        assert [(r.subject_key, r.event_count) for r in rows] == [("host-1", 3), ("host-2", 4)]
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None and cursor.last_event_id == first_cursor < max(r.max_event_id for r in rows)


async def test_starts_written_by_another_connection_first_are_kept(sessions, monkeypatch) -> None:
    """記録の回が始まりを読んだ後に、別の接続（アラートの評価）が行を足す・条件を変えると、先に書いたほうを残す。

    足された行は、この回の時刻から数え始める。条件が変わった行は、この回の古い定義で戻さず、始まりも入れない。
    """
    vid = await _vcenter(sessions)
    async with sessions.begin() as session:
        assert await history.record_detections_for_vcenter(session, vid, settings=SETTINGS, now=_at(0))
        await session.delete(await session.get(EventPatternStart, (vid, "pdl")))
        # この回が書こうとする行（移行で入った空のハッシュと、まだ記録していない行）でも、先に書いたほうを残す。
        (await session.get(EventPatternStart, (vid, "apd-repeated"))).definition_hash = ""
        (await session.get(EventPatternStart, (vid, "nic-link-flapping"))).started_at = None
    by_id = {p.id: p for p in BUILTIN_PATTERNS}
    changed = {pid: replace(by_id[pid], within_minutes=45) for pid in ("ha-failover", "apd-repeated", "nic-link-flapping")}
    original = history.read_pattern_catalog

    async def after_the_other_side(session):
        async with sessions.begin() as other:
            seen = await read_starts(other, [vid])
            for pid, pattern in changed.items():
                await claim_start(other, vid, pattern, seen[vid, pid], now=_at(20))
            await claim_start(other, vid, by_id["pdl"], None, now=_at(20))
        return await original(session)

    monkeypatch.setattr(history, "read_pattern_catalog", after_the_other_side)
    async with sessions.begin() as session:
        assert await history.record_detections_for_vcenter(session, vid, settings=SETTINGS, now=_at(30))
    async with sessions() as session:
        rows = await read_starts(session, [vid])
    found = {pid: (r.definition_hash, r.effective_from, r.started_at) for (_, pid), r in rows.items()}
    assert found["pdl"] == (definition_hash(by_id["pdl"]), _at(20), _at(30))
    for pid, pattern in changed.items():
        # 空のハッシュは「今の定義と同じ」と読むので、先に書いた側は時刻を変えずに埋めている。
        times = (_at(0), _at(-120)) if pid == "apd-repeated" else (_at(20), None)
        assert found[pid] == (definition_hash(pattern), *times), pid
    assert found["apd-timeout"] == (definition_hash(by_id["apd-timeout"]), _at(0), _at(-120))


async def test_a_row_put_back_while_the_run_drops_a_definition_is_kept(sessions, monkeypatch) -> None:
    """記録の回が、有効でない定義の行を読んだ後に、別の接続がその行を消して足し直すと、足し直した行は消さない。"""
    vid = await _vcenter(sessions)
    added = replace(BUILTIN_PATTERNS[0], id="added")
    untouched = replace(BUILTIN_PATTERNS[0], id="untouched")
    async with sessions.begin() as session:
        for pattern in (added, untouched):
            await claim_start(session, vid, pattern, None, now=_at(0))
    original = history.read_pattern_catalog

    async def after_the_other_side(session):
        async with sessions.begin() as other:
            await other.delete(await other.get(EventPatternStart, (vid, "added")))
            await other.flush()
            await claim_start(other, vid, added, None, now=_at(20))
        return await original(session)

    monkeypatch.setattr(history, "read_pattern_catalog", after_the_other_side)
    async with sessions.begin() as session:
        assert await history.record_detections_for_vcenter(session, vid, settings=SETTINGS, now=_at(30))
    async with sessions() as session:
        rows = await read_starts(session, [vid])
    assert rows[vid, "added"].effective_from == _at(20)
    assert (vid, "untouched") not in rows


async def test_recording_keeps_the_start_of_an_absence_pattern(sessions, monkeypatch) -> None:
    """「起きていない」の始まりの行は、消さず、記録したとも書かない（記録は Issue #575 の PR D2 で足す）。

    行はアラートの評価が書く。消すと、次の評価が新しい ``effective_from`` で足し直し、いつまでも通知されない。
    """
    absence = replace(
        BUILTIN_PATTERNS[0], id="not-back", kind="absence", min_count=None, group_by=None,
        awaits=frozenset({"vim.event.HostConnectedEvent"}),
    )
    monkeypatch.setattr(catalog, "BUILTIN_PATTERNS", (*BUILTIN_PATTERNS, absence))
    vid = await _vcenter(sessions)
    async with sessions.begin() as session:
        await claim_start(session, vid, absence, None, now=_at(0))
        # 定義から消えたパターンの行は、今までどおり消す。
        await claim_start(session, vid, replace(BUILTIN_PATTERNS[0], id="removed"), None, now=_at(0))
    for minute in (30, 35):
        async with sessions.begin() as session:
            assert await history.record_detections_for_vcenter(session, vid, settings=SETTINGS, now=_at(minute))
    async with sessions() as session:
        rows = {pattern_id: row for (_, pattern_id), row in (await read_starts(session, [vid])).items()}
        states = await history.pattern_recording_states(
            session, [vid], {absence.id: absence}, settings=SETTINGS, now=_at(36),
        )
        assert await session.get(EventPatternStart, (vid, "removed")) is None
    found = rows.pop("not-back")
    assert (found.definition_hash, found.effective_from, found.started_at) == (definition_hash(absence), _at(0), None)
    assert {p: (r.effective_from, r.started_at) for p, r in rows.items()} == {
        p.id: (_at(30), _at(30 - 120)) for p in BUILTIN_PATTERNS
    }
    # 記録していないので、過去の回数を「0 回」と言わない。
    assert (states[vid, "not-back"].recording, states[vid, "not-back"].reason) == (False, "no_cursor")


async def test_postgres_skips_the_run_while_another_holds_the_lock() -> None:
    engine = create_async_engine(_postgres_url())
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        vid = await _vcenter(sessions)
        async with sessions.begin() as session:
            await _seed(session, vid, "host-1", 0, 1, 2)
        async with sessions.begin() as holder:
            await holder.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": history.RECORD_LOCK_KEY})
            async with sessions.begin() as session:
                assert await history.record_detections_for_vcenter(session, vid, settings=SETTINGS, now=_at(30)) is None
        async with sessions() as session:
            assert (await session.scalars(select(EventPatternDetectionRecord))).all() == []
            assert await session.get(EventPatternRecordCursor, vid) is None
        async with sessions.begin() as session:
            assert await history.record_detections_for_vcenter(session, vid, settings=SETTINGS, now=_at(30))
        async with sessions() as session:
            assert len((await session.scalars(select(EventPatternDetectionRecord))).all()) == 1
    finally:
        await engine.dispose()
