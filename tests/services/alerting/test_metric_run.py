"""メトリクスの点の「連なり」を測る純粋な関数（Issue #576 の計画書 2.1）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from vcenter_event_assistant.services.alerting.metric_run import (
    MetricPoint,
    gap_limit,
    measure_run,
    next_action,
)

NOW = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)
WINDOW = timedelta(minutes=15)
TOLERANCE = timedelta(seconds=30)
HOUR = timedelta(minutes=60)


def points(gaps_minutes: list[float], *, values: list[float] | None = None) -> list[MetricPoint]:
    """新しい順の間隔（分）から、新しい順の点を作る。値は既定で全部しきい値以上。"""
    times = [NOW]
    for gap in gaps_minutes:
        times.append(times[-1] - timedelta(minutes=gap))
    return [MetricPoint(at, value) for at, value in zip(times, values or [95.0] * len(times), strict=True)]


# 計画書 2.1 の「計算の例」の表（for_minutes 60、窓 15 分、停止は 10 時間、超過が続いているとき）。
@pytest.mark.parametrize(
    ("gaps", "width", "count", "minutes", "fires"),
    [
        pytest.param([600] + [5] * 18, 15, 1, 0, False, id="5 分おき、停止の後 1 点"),
        pytest.param([5, 600] + [5] * 17, 15, 2, 5, False, id="同じく 2 点"),
        pytest.param([5, 5, 600] + [5] * 16, 15, 3, 10, False, id="同じく 3 点"),
        pytest.param([5] * 12 + [600] + [5] * 6, 15, 13, 60, True, id="同じく 13 点"),
        pytest.param([600], 15, 1, 0, False, id="停止の前の点が 1 つだけ、後に 1 点"),
        pytest.param([600] + [30] * 18, 90, 1, 0, False, id="30 分おき、停止の後 1 点"),
        pytest.param([30, 30], 15, 1, 0, False, id="30 分おき、停止なし、点が 3 つしか無い"),
        # 表の「4 点目から数えられる」
        pytest.param([30, 30, 30], 90, 4, 90, True, id="30 分おき、4 点目"),
    ],
)
def test_examples_of_the_plan(gaps, width, count, minutes, fires) -> None:
    series = points(gaps)
    assert gap_limit([p.at for p in series], WINDOW) == timedelta(minutes=width)
    run = measure_run(series, 90.0, WINDOW)
    assert (run.is_above, run.count, run.length) == (True, count, timedelta(minutes=minutes))
    assert run.lasted(HOUR, TOLERANCE) is fires


def test_gap_equal_to_the_width_continues_and_one_second_more_cuts() -> None:
    exact = measure_run(points([5, 5, 15, 5, 5]), 90.0, WINDOW)
    assert (exact.count, exact.length) == (6, timedelta(minutes=35))
    over = measure_run(points([5, 5, 15 + 1 / 60, 5, 5]), 90.0, WINDOW)
    assert (over.count, over.length) == (3, timedelta(minutes=10))


@pytest.mark.parametrize(
    ("gaps", "count"),
    [
        pytest.param([5, 5, 600, 5, 5, 600] + [5] * 13, 3, id="停止が 2 回"),
        pytest.param([60] * 19, 20, id="60 分おき（窓より長い間隔）"),
        # 間隔が揃わない指標の弱点: 19 個のうち 5 個が短いと幅が 15 分になり、30 分の間隔で切れる。
        pytest.param([30] * 14 + [1] * 5, 1, id="30 分おきに短い間隔が 5 個混ざる"),
        pytest.param([30] * 15 + [1] * 4, 20, id="短い間隔が 4 個ならつながる"),
    ],
)
def test_width_follows_the_usual_gap(gaps, count) -> None:
    assert measure_run(points(gaps), 90.0, WINDOW).count == count


@pytest.mark.parametrize(
    ("gaps", "minutes"), [([5, 30, 30, 30], 15), ([5, 30, 30, 30, 30], 90), ([5, 5, *[30] * 6], 15)],
)
def test_usual_gap_is_the_lower_quartile_position(gaps, minutes) -> None:
    """位置は ``(n - 1) // 4``。間隔が 4・8 個のときに ``n // 4`` と差が出る。"""
    assert gap_limit([p.at for p in points(gaps)], WINDOW) == timedelta(minutes=minutes)


def test_width_uses_only_the_newest_twenty_points() -> None:
    """さかのぼって足した点は幅を変えない（最初の 20 点で決めた幅のまま）。"""
    series = points([5] * 19 + [30] * 60)
    assert gap_limit([p.at for p in series], WINDOW) == WINDOW
    assert measure_run(series, 90.0, WINDOW).count == 20


def test_window_shorter_than_the_interval_still_connects() -> None:
    run = measure_run(points([5] * 12), 90.0, timedelta(seconds=60))
    assert run.lasted(HOUR, TOLERANCE)


@pytest.mark.parametrize(("seconds", "lasted"), [(299, True), (270, True), (269, False)])
def test_tolerance_absorbs_collection_jitter(seconds, lasted) -> None:
    run = measure_run(points([seconds / 60]), 90.0, WINDOW)
    assert run.lasted(timedelta(minutes=5), TOLERANCE) is lasted


def test_one_point_never_lasts_even_within_the_tolerance() -> None:
    """収集の間隔が長いと許容が指定の時間を超えうる。それでも 2 点以上を要る。"""
    assert not measure_run(points([]), 90.0, WINDOW).lasted(timedelta(minutes=1), timedelta(minutes=6))
    assert measure_run(points([]), 90.0, WINDOW).lasted(timedelta(0), TOLERANCE)


def test_run_stops_at_the_other_side_and_measures_below() -> None:
    above = measure_run(points([5] * 4, values=[90, 95, 89.9, 95, 95]), 90.0, WINDOW)
    assert (above.is_above, above.count, above.started_at) == (True, 2, NOW - timedelta(minutes=5))
    below = measure_run(points([5] * 4, values=[10, 20, 30, 90, 95]), 90.0, WINDOW)
    assert (below.is_above, below.count, below.length) == (False, 3, timedelta(minutes=10))


@pytest.mark.parametrize(
    ("gaps", "values", "unknown", "reaches_end"),
    [
        pytest.param([5, 5], [95, 95, 10], False, False, id="反対の側の点で終わる"),
        pytest.param([5, 5], [95, 95, 95], True, True, id="読んだ範囲の端まで続く"),
        pytest.param([5, 600], [95, 95, 10], True, False, id="欠けで切れた（欠けの間は分からない）"),
    ],
)
def test_start_is_known_only_when_the_other_side_was_seen(gaps, values, unknown, reaches_end) -> None:
    run = measure_run(points(gaps, values=values), 90.0, WINDOW)
    assert (run.start_unknown, run.reaches_end) == (unknown, reaches_end)


# 計画書 2.1 の「状態の移り方」の表。列は 以上・足りた / 以上・足りない / 未満・足りた / 未満・足りない。
@pytest.mark.parametrize(
    ("state", "actions"),
    [
        (None, ["fire", None, None, None]),
        ("resolved", ["fire", None, None, None]),
        ("firing", [None, None, "resolve", None]),
        ("stale", ["fire", "fire", "resolve", "resume"]),
    ],
)
def test_state_table(state, actions) -> None:
    columns = [(True, True), (True, False), (False, True), (False, False)]
    assert [next_action(state, is_above=above, lasted=lasted) for above, lasted in columns] == actions
