"""検知の記録（Issue #574 の PR A）のうち、PostgreSQL で確かめるもの。

CI の ``auth-postgres`` のジョブが ``-k postgres`` で流す。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用の
テスト DB を指すときだけ流す（スキーマを消す）。SQLite の側は通常のテストで流れる。
"""

from __future__ import annotations

import itertools
import os
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import (
    EventEntity,
    EventPatternDetectionRecord,
    EventPatternRecordCursor,
    EventRecord,
    VCenter,
)
from vcenter_event_assistant.services.event_patterns import history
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
