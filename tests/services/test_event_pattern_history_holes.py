"""読めない範囲（穴）と、記録の始まり（確かな下限）（Issue #574 の PR B、PR #668 の Codex の指摘）。

カーソルの ``recorded_since`` は、それより後に終わった検知をすべて記録した、という確かな下限そのもの。
最初の回と、保持期間の穴の回は、窓を読めたので ``今 − 窓``（読む側は窓を引かない）。行数の上限で省いたときは、
省いたパターンの始まりだけを進める。窓を省いた回は ``今``、遅れた範囲を省いた回は ``今 − 窓``（Issue #575 の PR B2）。
どの穴でも、告げた下限より後に終わった検知（全部を一度に読んだ答え）に、記録の行が無いことはない。
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from tests.services.test_event_pattern_history import FLAPPING, LOST, _at, _flap, _record, _seed, _vc
from tests.services.test_event_pattern_history_read import _current
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventPatternDetectionRecord, EventPatternRecordCursor
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.event_patterns import history, query
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns
from vcenter_event_assistant.services.ingestion import purge_old_detection_records
from vcenter_event_assistant.settings import get_settings

_LIMIT = query.PATTERN_ROW_LIMIT
DAY = 24 * 60


async def _answer(vid, end_minute: float, monkeypatch):
    """全部の時間を、上限を戻して一度に読んだ検知（答え）。"""
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", _LIMIT)
    async with session_scope() as session:
        result = await query_event_patterns(
            session, _at(-30 * DAY), _at(end_minute), vcenter_id=vid, entity_moid=None,
            patterns=BUILTIN_PATTERNS,
        )
        detections, omitted = result.detections, result.omitted
    assert omitted == []
    return [d for d in detections if d.pattern.id == FLAPPING]


async def _since(vid, **overrides) -> datetime | None:
    """読む側が ``FLAPPING`` について告げる記録の始まり（最後の回の 1 分後に読む）。"""
    settings = get_settings().model_copy(update=overrides)
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None
        now = as_utc(cursor.updated_at) + timedelta(minutes=1)
        pattern = next(p for p in BUILTIN_PATTERNS if p.id == FLAPPING)
        states = await history.pattern_recording_states(
            session, [vid], {FLAPPING: pattern}, settings=settings, now=now,
        )
    return states[vid, FLAPPING].recorded_since


async def _unrecorded_after(vid, since: datetime, end_minute: float, monkeypatch) -> list[tuple]:
    """告げた下限より後に終わった検知のうち、重なる記録の行が無いもの。"""
    detections = await _answer(vid, end_minute, monkeypatch)
    async with session_scope() as session:
        rows = (await session.scalars(select(EventPatternDetectionRecord).where(
            EventPatternDetectionRecord.vcenter_id == vid, EventPatternDetectionRecord.unit_kind == "entity",
            EventPatternDetectionRecord.pattern_id == FLAPPING,
        ))).all()
    spans = [(r.subject_key, as_utc(r.first_utc), as_utc(r.last_utc)) for r in rows]
    return [
        (d.entity_moid, d.first_utc, d.last_utc) for d in detections
        if d.last_utc >= since and not any(
            subject == d.entity_moid and first <= d.last_utc and d.first_utc <= last for subject, first, last in spans
        )
    ]


@pytest.mark.asyncio
async def test_first_run_reads_the_window_so_the_recording_start_is_the_window_start():
    vid = await _vc()
    await _record(vid, 30)
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None and as_utc(cursor.recorded_since) == _at(30 - 120)
    assert await _since(vid) == _at(30 - 120)


@pytest.mark.asyncio
async def test_window_over_the_limit_does_not_claim_the_skipped_window(monkeypatch):
    """Codex の指摘の例（窓 120 分）。分 60 の回が分 40〜43 の検知を省いたまま、範囲の始まりを分 −60 と告げていた。

    次の回が分 300 に流れ、新しい検知が分 270〜272 にあると、省いた検知は窓の外で、ID も消費済み。
    告げる範囲は分 60 から（省いた回の時刻）で、その後に記録されていない検知は無い。
    """
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    vid = await _vc()
    await _record(vid, 0)
    await _flap(vid, "host-1", 40, 41, 42, 43)
    result = await _record(vid, 60)
    assert result is not None and FLAPPING in result.omitted
    await _flap(vid, "host-1", 270, 271, 272)
    await _record(vid, 300)
    [(_, found)] = await _current(vid, 260, 290)
    assert (found.status, found.count, found.recorded_since) == ("recorded", 0, _at(60))
    assert await _unrecorded_after(vid, found.recorded_since, 300, monkeypatch) == []


@pytest.mark.asyncio
async def test_first_run_over_the_limit_starts_the_recording_at_that_run(monkeypatch):
    """カーソルを作る最初の回で窓を省いたときも、窓を読めたとは告げない。"""
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    vid = await _vc()
    await _flap(vid, "host-1", 40, 41, 42, 43)
    result = await _record(vid, 60)
    assert result is not None and FLAPPING in result.omitted
    since = await _since(vid)
    assert since == _at(60)
    assert await _unrecorded_after(vid, since, 60, monkeypatch) == []


@pytest.mark.asyncio
async def test_late_range_over_the_limit_starts_the_recording_at_that_run(monkeypatch):
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    vid = await _vc()
    await _record(vid, 30)
    await _flap(vid, "host-1", 100, 101, 102, 103)
    result = await _record(vid, 400)
    assert result is not None and result.late_omitted and not result.omitted
    since = await _since(vid)
    assert since == _at(400 - 120)
    assert await _unrecorded_after(vid, since, 400, monkeypatch) == []


@pytest.mark.asyncio
async def test_late_range_cut_at_the_event_retention_starts_the_recording_at_that_run(monkeypatch):
    vid = await _vc()
    await _record(vid, 2900, event_retention_days=1)
    # 窓より古い時刻で新しい ID のイベントが入り、片方は保持期間（1 日）より古い（遅れた範囲を下限で切る）。
    await _flap(vid, "host-1", 1000, 1001, 1002)
    await _flap(vid, "host-2", 2000, 2001, 2002)
    result = await _record(vid, 3000, event_retention_days=1)
    assert result is not None and result.late_from == _at(3000 - DAY)
    since = await _since(vid)
    assert since == _at(3000 - 120)
    assert await _unrecorded_after(vid, since, 3000, monkeypatch) == []


@pytest.mark.asyncio
async def test_previous_run_before_the_event_retention_starts_the_recording_at_that_run(monkeypatch):
    vid = await _vc()
    await _record(vid, 30, event_retention_days=7)
    await _flap(vid, "host-1", 10 * DAY, 10 * DAY + 1, 10 * DAY + 2)
    await _record(vid, 10 * DAY + 30, event_retention_days=7)
    since = await _since(vid)
    assert since == _at(10 * DAY + 30 - 120)
    assert await _unrecorded_after(vid, since, 10 * DAY + 30, monkeypatch) == []


def _bursts(seed: int) -> tuple[list[tuple[int, int]], int]:
    """``(分, 届く分)`` の切断の並びと、最後の 3 つの塊の始まり。1 回分ずつ離れた塊にし、塊の大きさで窓の行数の上限を超えさせる。

    1 割強の塊は遅れて届く（遅れた範囲を読み、上限を超えれば ``late_omitted`` になる）。最後の 3 つは穴を作らない
    塊にする（穴の後にも数える検知を残す）。
    """
    rng = random.Random(seed)
    events: list[tuple[int, int]] = []
    start = rng.randrange(0, 20)
    count = rng.randrange(6, 10)
    for index in range(count):
        tail = index >= count - 3
        if index == count - 3:
            tail_start = start
        size = 3 if tail else rng.choice((3, 3, 4, 12))
        delay = rng.choice((90, 200)) if not tail and rng.random() < 0.15 else 0
        # 塊はまとめて届く（前の回が塊の一部だけを記録することはない）
        events.extend((start + k, start + size - 1 + delay) for k in range(size))
        start += rng.choice((80, 130, 200))
    return events, tail_start


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(10))
async def test_counts_after_the_recording_start_match_the_answer_with_holes(seed, monkeypatch):
    """穴を混ぜた並び（上限を 8 行にし、12 件の塊で ``omitted`` を起こす。読む範囲は窓の前に幅だけ広がるので、
    普通の塊は 2 つ入っても上限に届かない）でも、``recorded`` で返した回数は、
    答え（全部を一度に読んだ検知のうち、告げた下限以降に終わり、今の検知より幅だけ前に終わった回数）と一致する。
    """
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 8)
    window = 60
    vid = await _vc()
    bursts, tail_start = _bursts(seed)
    pending = sorted(bursts, key=lambda e: e[1])
    end = max(arrival for _, arrival in pending) + window + 10
    # 記録の回はふだん 5 分おき。窓を省いた回の後は、8 割の確率でジョブが 4 時間止まる（PR #668 の例の形:
    # 省いた検知は次の回の窓の外で、ID も消費済み）。最後の 3 つの塊（穴を作らない）に掛かるところでは止めない。
    rng = random.Random(seed * 7919)
    holes = stops = 0
    now = 5
    while True:
        due = [m for m, arrival in pending if arrival <= now]
        pending = [e for e in pending if e[1] > now]
        if due:
            await _seed(vid, [(m, LOST, "host-1") for m in due])
        result = await _record(vid, now, detection_record_window_minutes=window)
        assert result is not None
        holes += bool(result.omitted or result.late_omitted)
        if now >= end:
            break
        # 止めている間に届くイベントは無い（あれば遅れた範囲として読み、別の穴の話になる）
        quiet = not any(arrival <= now + 240 for _, arrival in pending)
        stop = bool(result.omitted) and quiet and now + 240 + window < tail_start and rng.random() < 0.8
        stops += stop
        now = min(now + (240 if stop else 5), end)

    detections = await _answer(vid, end, monkeypatch)
    settings = get_settings().model_copy(update={"detection_record_window_minutes": window})
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None
        found = await history.read_detection_history(
            session, detections, settings=settings, now=as_utc(cursor.updated_at) + timedelta(minutes=1),
        )
    width = history.detection_width(detections[0].pattern)
    checked = 0
    for detection, got in zip(detections, found, strict=True):
        if got.status != "recorded":
            continue
        assert got.recorded_since is not None
        expected = sum(
            1 for d in detections if got.recorded_since <= d.last_utc < detection.first_utc - width
        )
        assert got.count == expected, (seed, holes, stops, detection.first_utc, got, expected)
        checked += 1
    assert checked > 0, (seed, holes, stops)


# --- 記録の削除と、設定を後から変えたとき（PR #668 の 2 回目の指摘） ---------------------------------------


async def _purge(now_minute: float, **overrides) -> int:
    settings = get_settings().model_copy(update=overrides)
    async with session_scope() as session:
        return await purge_old_detection_records(session, settings=settings, now=_at(now_minute))


async def _cursor_since(vid) -> datetime | None:
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        return None if cursor is None else as_utc(cursor.recorded_since)


@pytest.mark.asyncio
@pytest.mark.parametrize("extended", [90, 0])
async def test_extending_the_record_retention_after_a_purge_does_not_claim_the_purged_past(extended, monkeypatch):
    """Codex の指摘の例。保持 7 日で消した後に 90 日（または 0 = 消さない）へ延ばしても、消した過去を記録したとは告げない。"""
    vid = await _vc()
    # イベントの保持期間は長くし、止めていた間の穴にしない（削除だけの話にする）。
    await _flap(vid, "host-1", 0, 1, 2)
    await _record(vid, 30, event_retention_days=30)
    assert await _purge(10 * DAY, detection_record_retention_days=7) == 1
    await _flap(vid, "host-1", 10 * DAY - 20, 10 * DAY - 19, 10 * DAY - 18)
    await _record(vid, 10 * DAY, event_retention_days=30)
    [(_, found)] = await _current(vid, 10 * DAY - 30, 10 * DAY, detection_record_retention_days=extended)
    # 消した行（分 0〜2）より後、削除の締め切り（10 日 − 7 日）からを告げる。
    assert (found.status, found.count, found.recorded_since) == ("recorded", 0, _at(3 * DAY))
    assert await _unrecorded_after(vid, found.recorded_since, 10 * DAY, monkeypatch) == []


@pytest.mark.asyncio
async def test_purge_moves_the_recording_start_even_when_nothing_was_deleted_and_never_back():
    """締め切りより前に終わった行は消す対象なので、0 件でも記録の始まりを締め切りに進める。後ろには戻さない。"""
    vid = await _vc()
    await _record(vid, 30)
    assert await _purge(10 * DAY, detection_record_retention_days=7) == 0
    assert await _cursor_since(vid) == _at(3 * DAY)
    # 締め切りが今の値より前なら動かさない（保持期間を延ばした後の削除）。
    assert await _purge(11 * DAY, detection_record_retention_days=30) == 0
    assert await _cursor_since(vid) == _at(3 * DAY)
    # 0 = 消さない、は何も消さず、記録の始まりも動かさない。
    assert await _purge(40 * DAY, detection_record_retention_days=0) == 0
    assert await _cursor_since(vid) == _at(3 * DAY)


@pytest.mark.asyncio
async def test_purge_without_a_cursor_creates_nothing():
    vid = await _vc()
    assert await _purge(10 * DAY, detection_record_retention_days=7) == 0
    assert await _cursor_since(vid) is None


@pytest.mark.asyncio
async def test_shortening_the_record_retention_before_the_purge_runs_uses_the_retention_start():
    """縮めた直後（削除がまだ走っていない）は、読む側が保持期間の始まりとの遅いほうを告げる。"""
    vid = await _vc()
    await _record(vid, 10 * DAY)
    assert await _since(vid, detection_record_retention_days=90) == _at(10 * DAY - 120)
    assert await _since(vid, detection_record_retention_days=1) == _at(10 * DAY - 120)
    assert await _since(vid, detection_record_retention_days=0) == _at(10 * DAY - 120)
    await _record(vid, 13 * DAY, event_retention_days=30)
    assert await _since(vid, detection_record_retention_days=1) == _at(12 * DAY) + timedelta(minutes=1)


@pytest.mark.asyncio
async def test_hole_after_a_purge_never_moves_the_recording_start_back():
    """窓（最大 7 日）が記録の保持期間より長いと、穴の回の窓の始まりが削除の締め切りより前になる。戻さない。"""
    vid = await _vc()
    await _record(vid, 30, detection_record_window_minutes=3 * DAY)
    assert await _purge(10 * DAY, detection_record_retention_days=1) == 0
    assert await _cursor_since(vid) == _at(9 * DAY)
    # 前の回がイベントの保持期間（7 日）より前なので穴。窓の始まり（10 日 + 30 分 − 3 日）は締め切りより前。
    await _record(vid, 10 * DAY + 30, detection_record_window_minutes=3 * DAY, event_retention_days=7)
    assert await _cursor_since(vid) == _at(9 * DAY)
