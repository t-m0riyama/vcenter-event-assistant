"""「起きていない」（``absence``）の定義を足したときの、問い合わせの呼び出し元の動き（Issue #575 の PR C1）。

組み込みに ``absence`` はまだ無いので、テスト用の定義を入口（``catalog``）に足す。記録とアラートは、まだ扱わない。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from tests.services.test_event_pattern_history import _flap, _seed, _vc
from vcenter_event_assistant.db.models import (
    AlertRule,
    AlertState,
    EventCollectionSpan,
    EventPatternDetectionRecord,
    EventPatternRecordCursor,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.dashboard_attention import reset_detected_patterns_cache
from vcenter_event_assistant.services.event_patterns import catalog, history
from vcenter_event_assistant.services.event_patterns.coverage import EVENTS_COLLECTOR
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.settings import get_settings

BACK = "vim.event.HostConnectedEvent"
ABSENCE = replace(
    BUILTIN_PATTERNS[0], id="not-back", title="戻らない", kind="absence", within_minutes=30, min_count=None,
    group_by=None, awaits=frozenset({BACK}),
)
T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _with_absence(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(catalog, "BUILTIN_PATTERNS", (*BUILTIN_PATTERNS, ABSENCE))
    reset_detected_patterns_cache()
    yield
    reset_detected_patterns_cache()


async def _cover(vid: uuid.UUID, start: datetime, end: datetime) -> None:
    async with session_scope() as session:
        session.add(EventCollectionSpan(
            vcenter_id=vid, collector_id=EVENTS_COLLECTOR, span_start=start, span_end=end, claimed_end=end,
        ))


@pytest.mark.asyncio
async def test_alerts_and_records_leave_absence_out(caplog: pytest.LogCaptureFixture):
    """今の種類はいつもどおり発火・記録し、``absence`` は発火も解消も記録もしない。"""
    now = datetime.now(timezone.utc)
    vid = await _vc()
    await _cover(vid, now - timedelta(days=2), now)
    minute = (now - T0) / timedelta(minutes=1)
    await _flap(vid, "host-1", minute - 50, minute - 45, minute - 40)
    async with session_scope() as session:
        rule = AlertRule(name="all", rule_type="event_pattern", alert_level="warning", config={"pattern_ids": []})
        named = AlertRule(
            name="named", rule_type="event_pattern", alert_level="warning", config={"pattern_ids": ["not-back"]},
        )
        session.add_all([rule, named])
        await session.flush()
        session.add(AlertState(
            rule_id=named.id, context_key=f"{vid}:host-9:not-back", state="firing", fired_at=now - timedelta(hours=1),
        ))
    with caplog.at_level(logging.WARNING):
        result = await AlertEvaluator(get_settings().model_copy(update={"mock_mode": True})).evaluate_all()
    assert (result.firings, result.resolutions) == (1, 0)
    assert "unknown pattern" not in caplog.text
    async with session_scope() as session:
        keys = set(await session.scalars(select(AlertState.context_key).where(AlertState.state == "firing")))
        assert keys == {f"{vid}:host-1:host-conn-flapping", f"{vid}:host-9:not-back"}
        recorded = await history.record_detections_for_vcenter(session, vid, settings=get_settings(), now=now)
        assert recorded is not None and recorded.late_from is None
    async with session_scope() as session:
        assert set(await session.scalars(select(EventPatternDetectionRecord.pattern_id))) == {"host-conn-flapping"}


@pytest.mark.asyncio
async def test_late_awaited_events_do_not_widen_the_recorded_range():
    vid = await _vc()
    for minute, late in ((5_000, []), (5_005, [(4_000, BACK, "host-1")])):
        await _seed(vid, late)
        async with session_scope() as session:
            result = await history.record_detections_for_vcenter(
                session, vid, settings=get_settings(), now=T0 + timedelta(minutes=minute),
            )
        assert result is not None and result.late_from is None
    async with session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(EventPatternRecordCursor)) == 1
