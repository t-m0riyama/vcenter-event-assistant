"""発火時の材料（Issue #577 の PR D）のうち、PostgreSQL でも確かめるもの（計画書 6 章）。

CI の ``auth-postgres`` のジョブが ``-k postgres`` で流す。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用の
テスト DB を指すときだけ流す（スキーマを消す）。SQLite の側は通常のテストで流れる。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertHistory,
    AlertRule,
    IncidentTimelineManualSnapshot,
)
from vcenter_event_assistant.services.incident_timeline_snapshot import count_alert_evidence_captures

T0 = datetime(2026, 3, 22, 12, 0, tzinfo=timezone.utc)


def _postgres_url() -> str:
    url = os.environ.get("VEA_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB (schema is cleared)")
    return url


@pytest.fixture(params=["sqlite", "postgres"])
async def sessions(request, tmp_path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    url = _postgres_url() if request.param == "postgres" else f"sqlite+aiosqlite:///{tmp_path / 'evidence.db'}"
    engine = create_async_engine(url)
    if request.param == "sqlite":
        # アプリと同じく外部キーを効かせる（SET NULL と CASCADE を確かめるため）。

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    async with engine.begin() as conn:
        if request.param == "postgres":
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _capture(
    session: AsyncSession, *, status: str, created_at: datetime, key: str = "k", history_id: int | None = None,
    evidence: bool = False, result: bool = False,
) -> uuid.UUID:
    snapshot = IncidentTimelineManualSnapshot(
        from_time=T0, to_time=T0, timestamp_utc=T0, operator_note="auto", build_request_payload={},
        snapshot_kind="auto",
    )
    if result:
        snapshot.result_payload = {"items": []}
    session.add(snapshot)
    await session.flush()
    row = AlertEvidenceCapture(
        snapshot_id=snapshot.id, alert_history_id=history_id, rule_id=1, context_key=key, capture_status=status,
        fired_at=created_at, capture_due_at=created_at, deadline_at=created_at, capture_attempts=0,
        created_at=created_at, updated_at=created_at,
    )
    if evidence:
        row.evidence_payload = {"tasks": []}
    session.add(row)
    await session.flush()
    return snapshot.id


async def test_deleting_alert_history_sets_null_and_keeps_the_capture(sessions) -> None:
    async with sessions.begin() as session:
        rule = AlertRule(name="r", rule_type="event_score", config={})
        session.add(rule)
        await session.flush()
        history = AlertHistory(
            rule_id=rule.id, state="firing", context_key="k", notified_at=T0, occurred_at=T0, channel="none",
            delivery_status="skipped",
        )
        session.add(history)
        await session.flush()
        snapshot_id = await _capture(session, status="pending", created_at=T0, history_id=history.id)
    async with sessions.begin() as session:
        # ルールの削除で通知履歴が DB の CASCADE で消えても、材料の行は残る。
        await session.execute(delete(AlertRule).where(AlertRule.id == rule.id))
    async with sessions() as session:
        (row,) = (await session.scalars(select(AlertEvidenceCapture))).all()
        assert (row.snapshot_id, row.alert_history_id) == (snapshot_id, None)
        assert (await session.scalars(select(AlertHistory))).all() == []


async def test_counting_query_follows_the_limit_rules(sessions) -> None:
    """数えるのは pending・partial・complete と、材料か結果が残る failed。skipped と空の failed は数えない。"""
    async with sessions.begin() as session:
        recent = T0 - timedelta(hours=1)
        for status in ("pending", "partial", "complete", "skipped", "failed"):
            await _capture(session, status=status, created_at=recent)
        await _capture(session, status="failed", created_at=recent, evidence=True)
        await _capture(session, status="failed", created_at=recent, result=True)
        await _capture(session, status="complete", created_at=recent, key="other")
        await _capture(session, status="complete", created_at=T0 - timedelta(hours=25))
        since = T0 - timedelta(hours=24)
        assert await count_alert_evidence_captures(session, since=since, rule_id=1, context_key="k") == 5
        assert await count_alert_evidence_captures(session, since=since) == 6
