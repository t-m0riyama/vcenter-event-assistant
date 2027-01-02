"""検知の過去の回数の読み取り（Issue #574 の PR B）。

正本は ``docs/plans/2026-12-10-detection-history-and-evidence.md`` の 3.5。記録は PR A のジョブで作り、
タイムラインと同じ検知（``query_event_patterns`` と ``group_detections``）で引いて、鍵の対応を固定する。
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event

from tests.services.test_event_pattern_history import (
    FLAPPING,
    PDL,
    _at,
    _cluster,
    _flap,
    _record,
    _seed,
    _vc,
)
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventPatternDetectionRecord, EventPatternRecordCursor, EventPatternStart
from vcenter_event_assistant.db.session import get_engine, session_scope
from vcenter_event_assistant.services.event_patterns import history, query
from vcenter_event_assistant.services.event_patterns.group_relations import read_group_relations_safely
from vcenter_event_assistant.services.event_patterns.grouping import DetectionGroup, group_detections
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns
from vcenter_event_assistant.settings import get_settings

_NOW = _at(1000)
_PDL_MESSAGE = "Device naa.A has been removed or is permanently inaccessible"


async def _current(vid, from_minute: float, to_minute: float, now=None, **overrides):
    """タイムラインと同じ作り方で検知とまとまりを作り、過去の回数を引く。

    ``now`` を渡さなければ、記録の最後の回の 1 分後（ジョブが動いている）に読む。記録が無ければ ``_NOW``。
    """
    settings = get_settings().model_copy(update=overrides)
    async with session_scope() as session:
        if now is None:
            cursor = await session.get(EventPatternRecordCursor, vid)
            now = _NOW if cursor is None else as_utc(cursor.updated_at) + timedelta(minutes=1)
        result = await query_event_patterns(
            session, _at(from_minute), _at(to_minute), vcenter_id=vid, entity_moid=None,
            patterns=BUILTIN_PATTERNS,
        )
        detections = result.detections
        relations = await read_group_relations_safely(session, detections, context="test")
        groups = [g for g in group_detections(detections, relations.clusters, relations.local_devices)
                  if isinstance(g, DetectionGroup)]
        items = [*detections, *groups]
        found = await history.read_detection_history(session, items, settings=settings, now=now)
    return list(zip(items, found, strict=True))


def _by(results, kind: str, subject: str):
    for item, found in results:
        if isinstance(item, DetectionGroup):
            if item.scope.kind == kind and item.scope.value == subject:
                return found
        elif kind == "entity" and item.entity_moid == subject and item.pattern.id in (FLAPPING, "pdl"):
            return found
    raise AssertionError((kind, subject))


@pytest.mark.asyncio
async def test_entity_and_cluster_count_past_rows_but_not_the_current_one():
    vid = await _vc()
    await _cluster(vid, ["host-1", "host-2"])
    for start in (0, 200, 400):
        await _flap(vid, "host-1", start, start + 1, start + 2)
        await _flap(vid, "host-2", start + 3, start + 4, start + 5)
        await _record(vid, start + 30)
    results = await _current(vid, 390, 420)
    host = _by(results, "entity", "host-1")
    assert (host.status, host.count, host.last_first_utc, host.last_last_utc) == ("recorded", 2, _at(200), _at(202))
    # 記録の始まりは、最初の回が読んだ窓（2 時間）の始まり（保持期間の始まりより後）。
    assert host.recorded_since == _at(30 - 120) and host.window_days == 90
    group = _by(results, "cluster", "domain-c1")
    assert (group.count, group.last_first_utc, group.last_last_utc) == (2, _at(200), _at(205))


@pytest.mark.asyncio
async def test_row_ending_exactly_the_width_before_is_the_same_occurrence():
    """``last_utc < first_utc - 幅`` の行だけを数える（PR A の重なりの条件と同じ境界）。"""
    vid = await _vc()
    await _flap(vid, "host-1", 300, 301, 302)
    await _record(vid, 310)
    async with session_scope() as session:
        session.add_all(
            EventPatternDetectionRecord(
                vcenter_id=vid, pattern_id=FLAPPING, unit_kind="entity", subject_key="host-1",
                first_utc=_at(end - 5), last_utc=_at(end), event_count=3, max_event_id=1, samples=[],
                created_at=_NOW, updated_at=_NOW,
            )
            for end in (240, 239)  # 300 - 60 分ちょうどは同じ 1 回分、1 分前は過去の 1 回
        )
    found = _by(await _current(vid, 290, 320), "entity", "host-1")
    assert (found.count, found.last_last_utc) == (1, _at(239))


@pytest.mark.asyncio
async def test_device_keys_follow_the_recording_job():
    """PDL の単位はデバイスの鍵（小文字）、2 台のまとまりはデバイスのまとまりで数える。"""
    vid = await _vc()
    for start in (0, 100):
        await _seed(vid, [(start, PDL, "host-1", _PDL_MESSAGE), (start + 1, PDL, "host-2", _PDL_MESSAGE)])
        await _record(vid, start + 30)
    results = await _current(vid, 90, 120)
    [unit] = [f for item, f in results if not isinstance(item, DetectionGroup) and item.entity_moid == "host-1"]
    assert unit.count == 1
    assert _by(results, "device", "naa.a").count == 1


@pytest.mark.asyncio
async def test_not_recorded_is_not_first_time():
    """ジョブを止めている・記録がまだ無い・記録の開始より前の検知は、0 回ではなく記録していないと返す。"""
    vid = await _vc()
    await _flap(vid, "host-1", 300, 301, 302)
    [(_, found)] = await _current(vid, 290, 320)
    assert (found.status, found.count, found.recorded_since) == ("not_recorded", None, None)
    await _record(vid, 310)
    [(_, found)] = await _current(vid, 290, 320, detection_record_interval_seconds=0)
    assert (found.status, found.count) == ("not_recorded", None)
    [(_, found)] = await _current(vid, 290, 320)
    assert (found.status, found.count) == ("recorded", 0)
    # 記録の始まり（最初の回の窓の始まり 310 − 120 分）より前に始まった検知。
    await _flap(vid, "host-2", 100, 101, 102)
    await _record(vid, 320)
    [(_, found)] = await _current(vid, 90, 120)
    assert (found.status, found.count, found.recorded_since) == ("not_recorded", None, _at(190))


@pytest.mark.asyncio
async def test_retention_zero_counts_from_the_recording_start():
    vid = await _vc()
    for start in (0, 400):
        await _flap(vid, "host-1", start, start + 1, start + 2)
        await _record(vid, start + 30)
    [(_, found)] = await _current(vid, 390, 420, detection_record_retention_days=0)
    assert (found.count, found.recorded_since, found.window_days) == (1, _at(-90), None)
    # 保持期間の始まりより前に終わった行は数えない（削除のジョブがまだ消していなくても）。
    [(_, found)] = await _current(
        vid, 390, 420, now=_at(100 + 24 * 60), detection_record_retention_days=1,
        detection_record_interval_seconds=24 * 3600,
    )
    assert (found.status, found.count, found.recorded_since, found.window_days) == ("recorded", 0, _at(100), 1)


@pytest.mark.asyncio
async def test_records_are_read_in_one_query_for_any_number_of_keys():
    vid = await _vc()
    hosts = [f"host-{i}" for i in range(5)]
    await _cluster(vid, hosts)
    for start in (0, 400):
        for host in hosts:
            await _flap(vid, host, start, start + 1, start + 2)
        await _record(vid, start + 30)
    statements: list[str] = []

    def count(conn, cursor, statement, *args):
        if "event_pattern_detection_records" in statement:
            statements.append(statement)

    engine = get_engine(settings=get_settings()).sync_engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        results = await _current(vid, 390, 420)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(results) == 6 and {f.count for _, f in results} == {1}
    assert len(statements) == 1


DAY = 24 * 60


@pytest.mark.asyncio
async def test_cursor_not_updated_lately_is_not_recorded():
    """カーソルはあるがジョブが動いていない。最後の回が間隔の 3 倍（既定 5 分 → 15 分）より前なら記録していない。"""
    vid = await _vc()
    await _record(vid, 30)
    await _flap(vid, "host-1", 200, 201, 202)
    await _flap(vid, "host-1", 400, 401, 402)
    [(_, found)] = await _current(vid, 390, 420, now=_at(30 + 15))
    assert (found.status, found.reason) == ("recorded", None)
    [(_, found)] = await _current(vid, 390, 420, now=_at(30 + 15) + timedelta(seconds=1))
    assert (found.status, found.reason, found.count) == ("not_recorded", "stale", None)
    # 間隔が長ければ、その 3 倍まで待つ。
    [(_, found)] = await _current(vid, 390, 420, now=_at(30 + 90), detection_record_interval_seconds=1800)
    assert found.status == "recorded"
    [(_, found)] = await _current(vid, 390, 420, detection_record_interval_seconds=0)
    assert (found.status, found.reason) == ("not_recorded", "disabled")


@pytest.mark.asyncio
async def test_gap_beyond_the_event_retention_moves_the_recording_start():
    """ジョブが止まっている間に、読む前のイベントが保持期間の外に出た。記録の始まりを再開した回に進める。"""
    vid = await _vc()
    await _flap(vid, "host-1", 0, 1, 2)
    await _record(vid, 30, event_retention_days=7)
    await _flap(vid, "host-1", 1 * DAY, 1 * DAY + 1, 1 * DAY + 2)
    await _flap(vid, "host-1", 10 * DAY - 100, 10 * DAY - 99, 10 * DAY - 98)
    await _flap(vid, "host-1", 10 * DAY, 10 * DAY + 1, 10 * DAY + 2)
    await _record(vid, 10 * DAY + 30, event_retention_days=7)
    results = await _current(vid, 10 * DAY - 110, 10 * DAY + 20)
    by_first = {item.first_utc: found for item, found in results}
    found = by_first[_at(10 * DAY)]
    # 記録の始まりは再開した回の時刻 − 窓。穴より前の行（分 0）は数えない。
    assert (found.status, found.count, found.recorded_since) == ("recorded", 0, _at(10 * DAY + 30 - 120))
    before = by_first[_at(10 * DAY - 100)]
    assert (before.status, before.reason, before.count) == ("not_recorded", "before_recorded_since", None)


@pytest.mark.asyncio
async def test_events_purged_while_the_job_was_stopped_move_the_recording_start():
    """止めていた間のイベントが保持期間の削除で消え、遅れて届いた範囲にも出ないとき（前の回が保持期間より前）。"""
    vid = await _vc()
    await _record(vid, 30, event_retention_days=7)
    await _flap(vid, "host-1", 10 * DAY, 10 * DAY + 1, 10 * DAY + 2)
    await _record(vid, 10 * DAY + 30, event_retention_days=7)
    [(_, found)] = await _current(vid, 10 * DAY - 10, 10 * DAY + 20)
    assert (found.status, found.recorded_since) == ("recorded", _at(10 * DAY + 30 - 120))


@pytest.mark.asyncio
async def test_gap_within_the_event_retention_keeps_the_recording_start():
    """保持期間の中の空きは、前の回より新しい ID のイベントを遅れて届いた範囲で読むので、記録の始まりを動かさない。"""
    vid = await _vc()
    await _record(vid, 30)
    await _flap(vid, "host-1", 600, 601, 602)
    await _flap(vid, "host-1", 1200, 1201, 1202)
    await _record(vid, 1230)
    [(_, found)] = await _current(vid, 1190, 1220)
    assert (found.status, found.count, found.recorded_since) == ("recorded", 1, _at(30 - 120))


@pytest.mark.asyncio
async def test_rows_over_the_limit_move_the_recording_start(monkeypatch):
    """窓か遅れて届いた範囲を行数の上限で省いた回は、そのパターンを記録できないので、そのパターンの始まりを進める。"""
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    vid = await _vc()
    await _record(vid, 30)
    await _flap(vid, "host-1", 40, 41, 42, 43)
    await _record(vid, 60)
    async with session_scope() as session:
        start = await session.get(EventPatternStart, (vid, FLAPPING))
        assert start is not None and start.started_at is not None and as_utc(start.started_at) == _at(60)
    late = await _vc("late")
    await _record(late, 30)
    await _flap(late, "host-1", 100, 101, 102, 103)
    result = await _record(late, 400)
    assert result is not None and result.late_omitted
    async with session_scope() as session:
        start = await session.get(EventPatternStart, (late, FLAPPING))
        assert start is not None and start.started_at is not None and as_utc(start.started_at) == _at(400 - 120)


@pytest.mark.asyncio
async def test_group_count_is_the_times_it_was_recorded_as_a_group():
    """まとまりの回数は、2 台以上のまとまりとして記録された回数。過去に 1 台だけで起きた回は数えない。"""
    vid = await _vc()
    await _cluster(vid, ["host-1", "host-2"])
    await _flap(vid, "host-1", 0, 1, 2)
    await _record(vid, 30)
    await _flap(vid, "host-1", 400, 401, 402)
    await _flap(vid, "host-2", 403, 404, 405)
    await _record(vid, 430)
    results = await _current(vid, 390, 420)
    assert _by(results, "cluster", "domain-c1").count == 0
    assert _by(results, "entity", "host-1").count == 1
