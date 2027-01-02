"""「起きていない」（``absence``）の判定の規則を、DB を読まずに確かめる（Issue #575 の PR C1）。

正本は ``docs/plans/2027-01-02-event-pattern-extension.md`` の 2.2。時刻は T0 からの分で書く。
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import (
    CollectorRegistration,
    CollectorRegistry,
    set_collector_registry,
)
from vcenter_event_assistant.services.event_patterns.catalog import PatternCatalog
from vcenter_event_assistant.services.event_patterns.coverage import (
    EVENTS_COLLECTOR,
    TASKS_COLLECTOR,
    awaited_collectors,
    collection_delay,
)
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern, PatternStep, TargetRule
from vcenter_event_assistant.services.event_patterns.detection import (
    CollectionCoverage,
    PatternEvent,
    detect_pattern,
    judge_absence,
)

T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)
LOST, BACK, TASK = "test.lost", "test.back", "task.success.Test.reconnect"
VC, OTHER_VC = uuid.UUID(int=1), uuid.UUID(int=2)
ABSENCE = EventPattern(
    id="not-back", title="戻らない", description="d", level="error", kind="absence",
    steps=(PatternStep(frozenset({LOST})),), awaits=frozenset({BACK}),
    target=TargetRule(frozenset({"host"}), frozenset({"HostSystem"})), within_minutes=30,
)
FOREVER = (-10_000, 10_000)


def _at(minute: float) -> datetime:
    return T0 + timedelta(minutes=minute)


def _events(*specs: tuple, vcenter_id: uuid.UUID = VC, moid: str = "host-1", first_id: int = 1) -> list[PatternEvent]:
    """``(分, 種別)`` か ``(分, 種別, ID)`` の並び。"""
    return [
        PatternEvent(rest[0] if rest else first_id + i, vcenter_id, _at(minute), event_type, moid, moid, "HostSystem")
        for i, (minute, event_type, *rest) in enumerate(specs)
    ]


def _judge(events, *spans: tuple[float, float], now: float = 5_000, delay: float = 15, tasks=None, pattern=ABSENCE):
    """検知は (最初, 期限, ID, 届いた時刻)、判定できなかったものは起点の、T0 からの分で返す。"""
    found = {EVENTS_COLLECTOR: spans, TASKS_COLLECTOR: tasks or ()}
    coverage = CollectionCoverage(
        spans={(vc, name): [(_at(a), _at(b)) for a, b in ranges] for vc in (VC, OTHER_VC) for name, ranges in found.items()},
        collectors=awaited_collectors(pattern), delay=timedelta(minutes=delay),
    )
    detections, undecided = judge_absence(pattern, events, coverage=coverage, now=_at(now))

    def minute(at: datetime | None) -> float | None:
        return None if at is None else (at - T0) / timedelta(minutes=1)

    return (
        [(minute(d.first_utc), minute(d.last_utc), d.event_ids, minute(d.answered_utc)) for d in detections],
        [minute(u.origin_utc) for u in undecided],
    )


@pytest.mark.parametrize(("back", "expected"), [
    (30, []),
    (30 + 1 / 60, [(0, 30, (1,), 30 + 1 / 60)]),
    (None, [(0, 30, (1,), None)]),
], ids=["at the deadline", "one second late", "never"])
def test_the_deadline_is_inclusive(back, expected):
    events = _events((0, LOST), *([(back, BACK)] if back is not None else []))
    detections, undecided = _judge(events, FOREVER)
    assert [d[:3] for d in detections] == [e[:3] for e in expected] and undecided == []
    assert [d[3] for d in detections] == [pytest.approx(e[3]) if e[3] is not None else None for e in expected]


@pytest.mark.parametrize(("back_id", "detected"), [(2, False), (1, True)], ids=["back has the later id", "back has the earlier id"])
def test_events_at_the_same_time_are_ordered_by_id(back_id, detected):
    events = _events((0, LOST, 3 - back_id), (0, BACK, back_id))
    assert bool(_judge(events, FOREVER)[0]) is detected


def test_repeated_origins_are_one_occurrence_until_the_awaited_event():
    """続きの起点は期限を延ばさない。数えるイベントは、期限（ちょうどを含む）までの起点。"""
    events = _events((0, LOST), (10, LOST), (30, LOST), (31, LOST), (600, LOST), (700, BACK), (800, LOST))
    assert _judge(events, FOREVER) == ([(0, 30, (1, 2, 3), 700), (800, 830, (7,), None)], [])


def test_an_origin_right_after_the_awaited_event_starts_a_new_occurrence():
    assert _judge(_events((0, BACK), (1, LOST)), FOREVER) == ([(1, 31, (2,), None)], [])


def test_a_gap_between_two_origins_starts_a_new_occurrence_and_both_are_answered():
    """抜けた間に戻っていたかもしれないので続きとみなさない。後で戻れば、前の 1 回にも届いた時刻が入る。"""
    events = _events((0, LOST), (100, LOST), (200, BACK))
    assert _judge(events, (-5, 50), (60, 300)) == ([(0, 30, (1,), 200), (100, 130, (2,), 200)], [])
    # 止まった後に続きから取り直した範囲なら、同じ 1 回のまま。
    assert _judge(events, (-5, 300)) == ([(0, 30, (1,), 200)], [])


@pytest.mark.parametrize(("span_end", "now", "expected"), [
    (35, 35, "confirmed"),
    (34, 35, "waiting"),
    (34, 49, "waiting"),
    (34, 50, "undecided"),
    (34, 9_999, "undecided"),
], ids=["covered up to the margin", "just short", "last minute of the delay", "after the delay", "long after"])
def test_confirmed_waiting_and_undecided(span_end, now, expected):
    """期限 30 分 + 余裕 5 分 + 収集の遅れ 15 分。"""
    detections, undecided = _judge(_events((0, LOST)), (-5, span_end), now=now)
    found = "confirmed" if detections else "undecided" if undecided else "waiting"
    assert found == expected and not (detections and undecided)


def test_two_spans_do_not_add_up_and_a_continued_span_confirms():
    events = _events((0, LOST))
    assert _judge(events, (-5, 20), (21, 100)) == ([], [0])
    assert _judge(events, (1, 100)) == ([], [0])
    assert _judge(events, (-5, 100)) == ([(0, 30, (1,), None)], [])


def test_a_span_past_now_does_not_confirm():
    """イベントは今までしか読まない。今より先まで延びた範囲を、覆われたとみなさない。"""
    assert _judge(_events((0, LOST)), (-5, 100), now=34) == ([], [])


def test_a_visible_answer_in_time_needs_no_coverage():
    assert _judge(_events((0, LOST), (20, BACK))) == ([], [])


def test_other_targets_do_not_answer():
    events = [
        *_events((0, LOST)), *_events((5, BACK), moid="host-2", first_id=10),
        *_events((5, BACK), vcenter_id=OTHER_VC, first_id=20),
    ]
    assert _judge(events, FOREVER) == ([(0, 30, (1,), None)], [])


def test_the_same_event_under_two_roles_counts_once():
    assert _judge([*_events((0, LOST)), *_events((0, LOST))], FOREVER) == ([(0, 30, (1,), None)], [])


@pytest.mark.parametrize(("awaits", "collectors"), [
    ({BACK}, {EVENTS_COLLECTOR}), ({TASK}, {TASKS_COLLECTOR}), ({BACK, TASK}, {EVENTS_COLLECTOR, TASKS_COLLECTOR}),
], ids=["event", "task", "both"])
def test_the_collector_follows_the_awaited_types(awaits, collectors):
    pattern = replace(ABSENCE, awaits=frozenset(awaits))
    assert awaited_collectors(pattern) == collectors
    events_only = _judge(_events((0, LOST)), FOREVER, pattern=pattern)[0]
    tasks_only = _judge(_events((0, LOST)), tasks=(FOREVER,), pattern=pattern)[0]
    both = _judge(_events((0, LOST)), FOREVER, tasks=(FOREVER,), pattern=pattern)[0]
    assert (bool(events_only), bool(tasks_only)) == (collectors == {EVENTS_COLLECTOR}, collectors == {TASKS_COLLECTOR})
    assert both


def test_the_catalog_reads_the_awaited_types_too():
    assert PatternCatalog(active=(ABSENCE,), known={}).event_types == {LOST, BACK}


def test_absence_needs_an_awaited_type():
    with pytest.raises(ValueError, match="awaits"):
        replace(ABSENCE, awaits=frozenset())


def test_detect_pattern_refuses_absence():
    with pytest.raises(ValueError, match="absence"):
        detect_pattern(ABSENCE, _events((0, LOST)))


def _registry(**intervals: int | None) -> CollectorRegistry:
    return CollectorRegistry({
        name: CollectorRegistration(
            name, None, "builtin", None if seconds is None else CollectorConfig(True, seconds, 60.0, {}), "enabled",
        )
        for name, seconds in ((f"builtin.vcenter.{key}", value) for key, value in intervals.items())
    })


@pytest.mark.parametrize(("registry", "collectors", "minutes"), [
    (None, {EVENTS_COLLECTOR}, 30),
    (_registry(), {EVENTS_COLLECTOR}, 30),
    (_registry(events=None), {EVENTS_COLLECTOR}, 30),
    (_registry(events=60), {EVENTS_COLLECTOR}, 15),
    (_registry(events=3600), {EVENTS_COLLECTOR}, 180),
    (_registry(events=86_400), {EVENTS_COLLECTOR}, 720),
    (_registry(events=60, tasks=3600), {EVENTS_COLLECTOR, TASKS_COLLECTOR}, 180),
], ids=["no registry yet", "not listed", "unreadable config", "short", "hourly", "daily", "the longer of two"])
def test_collection_delay_follows_the_interval(registry, collectors, minutes):
    """間隔の 3 倍と 15 分の長いほうで、12 時間まで。読めないコレクタは既定の間隔（ここでは 10 分）で計算する。"""
    try:
        set_collector_registry(registry)
        assert collection_delay(frozenset(collectors), default_interval_seconds=600) == timedelta(minutes=minutes)
    finally:
        set_collector_registry(None)
