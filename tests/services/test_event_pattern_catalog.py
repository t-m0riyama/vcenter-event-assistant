"""障害パターンの定義の入口（Issue #575 の PR B1）。

定義を足しても、ほかのパターンの読む範囲・記録・始まりが変わらないことと、どの画面とアラートも同じ入口
（``catalog.read_pattern_catalog``）から定義を引くことを確かめる。定義は ``catalog`` の組み込みの一覧に足す。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.services.test_event_pattern_history import LOST, _at, _flap, _record, _rows, _seed, _vc
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import AlertHistory, AlertRule, AlertState, EventPatternRecordCursor
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import alert_eval_event_pattern
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.dashboard_attention import reset_detected_patterns_cache
from vcenter_event_assistant.services.event_patterns import catalog, history, query
from vcenter_event_assistant.services.event_patterns.catalog import read_pattern_catalog
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS, EventPattern, PatternStep
from vcenter_event_assistant.services.event_patterns.record_bound import read_back
from vcenter_event_assistant.settings import get_settings

DAY = 24 * 60
LINK_DOWN = "esx.problem.net.vmnic.linkstate.down"
NIC = "nic-link-flapping"
EXTRA_TYPE = "vim.event.HostShutdownEvent"
_FLAPPING = next(p for p in BUILTIN_PATTERNS if p.id == "host-conn-flapping")
# 1 日の幅の定義。まとめる層が無いものと、あるもの。
LONG = replace(
    _FLAPPING, id="long", title="長い定義", within_minutes=DAY, min_count=2, group_by=None,
    steps=(PatternStep(frozenset({EXTRA_TYPE})),),
)
LONG_GROUPED = replace(LONG, id="long-grouped", group_by="cluster")


def _add(monkeypatch: pytest.MonkeyPatch, *patterns: EventPattern) -> None:
    monkeypatch.setattr(catalog, "BUILTIN_PATTERNS", (*BUILTIN_PATTERNS, *patterns))


@pytest.mark.asyncio
async def test_catalog_returns_the_builtins_and_their_event_types():
    async with session_scope() as session:
        found = await read_pattern_catalog(session)
    assert found.active == BUILTIN_PATTERNS
    assert dict(found.known) == {p.id: p for p in BUILTIN_PATTERNS}
    assert found.unreadable == frozenset()
    assert found.event_types == frozenset(t for p in BUILTIN_PATTERNS for s in p.steps for t in s.event_types)


type _Ranges = dict[str, list[tuple[datetime, datetime]]]


@pytest.fixture
def read_ranges(monkeypatch: pytest.MonkeyPatch) -> _Ranges:
    """パターンごとに、流した SQL の ``occurred_at`` の下限と上限（引数の値）を、流した順に覚える。"""
    found: _Ranges = {}
    original = query._pattern_rows_statement

    def spy(pattern, *args):
        stmt = original(pattern, *args)
        params = stmt.compile().params
        [low] = [v for k, v in params.items() if k == "occurred_at_1"]
        [high] = [v for k, v in params.items() if k == "occurred_at_2"]
        found.setdefault(pattern.id, []).append((low, high))
        return stmt

    monkeypatch.setattr(query, "_pattern_rows_statement", spy)
    return found


async def _record_with_a_late_event(name: str) -> None:
    """2 回目の回で、窓（120 分）より古いイベントが遅れて届き、いつもの窓・広げた読み・遅れた範囲の 3 つを読む。"""
    vid = await _vc(name)
    await _record(vid, 5000)
    await _seed(vid, [(4000, LOST, "host-1")])
    result = await _record(vid, 5005)
    assert result is not None and result.late_from == _at(4000)


@pytest.mark.asyncio
async def test_a_one_day_pattern_leaves_the_ranges_of_the_others(monkeypatch, read_ranges):
    await _record_with_a_late_event("before")
    before = {pattern_id: list(ranges) for pattern_id, ranges in read_ranges.items()}
    assert all(len(ranges) == 5 for ranges in before.values())
    flapping = before["host-conn-flapping"]
    assert flapping[2:] == [
        (_at(5005 - 120 - 60), _at(5005)),
        (_at(5005 - 120 - 240 - 60), _at(5005)),
        (_at(4000 - 240 - 60), _at(5005)),
    ]

    read_ranges.clear()
    _add(monkeypatch, LONG, LONG_GROUPED)
    await _record_with_a_late_event("after")
    assert {k: v for k, v in read_ranges.items() if k in before} == before

    # 検知の問い合わせ自身が幅（1 日）だけ前を読む。広げるのは、まとめる層が無ければ 1 倍、あれば 4 倍。
    # 遅れた範囲の終わりも、パターンごとの幅だけ延ばし、今で止める。
    assert read_ranges["long"][2:] == [
        (_at(5005 - 120 - DAY), _at(5005)),
        (_at(5005 - 120 - DAY - DAY), _at(5005)),
        (_at(4000 - DAY - DAY), _at(5005)),
    ]
    assert read_ranges["long-grouped"][3][0] == _at(5005 - 120 - 4 * DAY - DAY)


@pytest.mark.asyncio
async def test_late_range_ends_at_each_patterns_own_width(monkeypatch, read_ranges):
    """遅れた範囲の終わりは、窓の始まりに幅を足した時刻。長い窓で、今より手前で止まることを見る。"""
    _add(monkeypatch, LONG)
    vid = await _vc()
    await _record(vid, 9000, detection_record_window_minutes=3 * DAY)
    await _seed(vid, [(4000, LOST, "host-1")])
    await _record(vid, 9005, detection_record_window_minutes=3 * DAY)
    window_from = 9005 - 3 * DAY
    assert read_ranges["host-conn-flapping"][-1] == (_at(4000 - 240 - 60), _at(window_from + 240))
    assert read_ranges["long"][-1] == (_at(4000 - DAY - DAY), _at(window_from + DAY))


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [(), (LONG, LONG_GROUPED)], ids=["builtins only", "with one-day patterns"])
async def test_a_short_patterns_row_older_than_the_window_still_counts_the_waiting_event(extra, monkeypatch):
    """窓より前から続く行は、幅の 4 倍が 240 分に届かないパターンでも、240 分前から読んで件数を合わせる。

    分 0 のリンクダウンは、1 回目の回では閾値に届かず、どの検知にも入らない。分 15・25 が後から届くと検知に
    入るが、ID は行の最大より小さいので、行の範囲（分 0〜370）を覆って読んだときだけ数えられる。窓は 240 分に
    する。遅れた範囲の読みも、幅を 120 分に縮めると行の終わりに届かない。
    """
    _add(monkeypatch, *extra)
    vid = await _vc()
    await _seed(vid, [(0, LINK_DOWN, "host-1")])
    await _seed(vid, [(m, LINK_DOWN, "host-1") for m in range(40, 381, 15)])
    await _record(vid, 395, detection_record_window_minutes=240)
    [row] = await _rows(vid, pattern=NIC)
    assert (as_utc(row.first_utc), row.event_count) == (_at(40), 23)
    await _seed(vid, [(m, LINK_DOWN, "host-1") for m in (15, 25)])
    await _record(vid, 400, detection_record_window_minutes=240)
    [row] = await _rows(vid, pattern=NIC)
    assert (as_utc(row.first_utc), row.event_count) == (_at(0), 26)


@pytest.mark.asyncio
async def test_the_recording_start_stays_with_a_one_day_pattern_and_one_day_retention(monkeypatch):
    _add(monkeypatch, LONG)
    vid = await _vc()
    starts = []
    for minute in (5000, 5005, 5010, 5015):
        await _record(vid, minute, event_retention_days=1)
        async with session_scope() as session:
            cursor = await session.get(EventPatternRecordCursor, vid)
            assert cursor is not None
            starts.append(as_utc(cursor.recorded_since))
    assert starts == [_at(5000 - 120)] * 4


@pytest.mark.asyncio
@pytest.mark.parametrize(("extra", "margin"), [((), 60), ((LONG,), DAY)], ids=["builtins only", "with a one-day pattern"])
async def test_first_run_starts_after_the_widest_pattern_from_the_kept_events(extra, margin, monkeypatch):
    """窓がイベントの保持期間（7 日）と同じ長さなら、最初の回の記録の始まりは、残っている始まり + 最大の幅。"""
    _add(monkeypatch, *extra)
    vid = await _vc()
    await _record(vid, 20 * DAY, event_retention_days=7, detection_record_window_minutes=10_080)
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None and as_utc(cursor.recorded_since) == _at(13 * DAY + margin)


@pytest.mark.parametrize(("days", "patterns", "expected"), [
    (7, BUILTIN_PATTERNS, timedelta(minutes=60)),
    (1, BUILTIN_PATTERNS, timedelta(minutes=60)),
    (7, (*BUILTIN_PATTERNS, LONG), timedelta(days=1)),
    (1, (*BUILTIN_PATTERNS, LONG), timedelta(hours=12)),
    (7, (), timedelta(0)),
], ids=["builtins", "builtins with one-day retention", "one-day pattern", "half of the retention", "no patterns"])
def test_read_back_is_the_widest_pattern_up_to_half_of_the_retention(days, patterns, expected):
    assert read_back(patterns, get_settings().model_copy(update={"event_retention_days": days})) == expected


@pytest.mark.asyncio
async def test_late_events_of_an_added_pattern_widen_the_late_range(monkeypatch):
    """遅れて届いたかを見る種別も、今の定義から引く。"""
    vid = await _vc()
    await _record(vid, 5000)
    await _seed(vid, [(4000, EXTRA_TYPE, "host-1")])
    _add(monkeypatch, LONG)
    result = await _record(vid, 5005)
    assert result is not None and result.late_from == _at(4000)


@pytest.mark.asyncio
async def test_every_view_uses_the_added_pattern(monkeypatch, client: AsyncClient):
    """一覧・記録の題と絞り込み・概要の数と検知・タイムラインが、入口に足した定義を使う。"""
    _add(monkeypatch, LONG)
    reset_detected_patterns_cache()
    vid = await _vc()
    now = datetime.now(timezone.utc)
    minute = (now - _at(0)) / timedelta(minutes=1)
    await _seed(vid, [(minute - 40, EXTRA_TYPE, "host-1"), (minute - 20, EXTRA_TYPE, "host-1")])
    async with session_scope() as session:
        await history.record_detections_for_vcenter(session, vid, settings=get_settings(), now=now)
        rule = AlertRule(name="r", rule_type="event_pattern", alert_level="warning", config={"pattern_ids": []})
        session.add(rule)
        await session.flush()
        session.add(AlertHistory(
            rule_id=rule.id, state="firing", context_key=f"{vid}:host-1:long", alert_level="warning",
            occurred_at=now - timedelta(minutes=5), notified_at=now - timedelta(minutes=5), channel="email", success=True,
        ))

    listed = (await client.get("/api/event-patterns")).json()
    assert [p["id"] for p in listed] == [*(p.id for p in BUILTIN_PATTERNS), "long"]
    page = await client.get("/api/event-patterns/history", params={"vcenter_id": str(vid), "pattern": "long"})
    assert page.status_code == 200
    assert [(i["title"], i["level"]) for i in page.json()["items"]] == [("長い定義", "error")]
    summary = (await client.get("/api/dashboard/detected-patterns")).json()
    assert summary["pattern_count"] == len(BUILTIN_PATTERNS) + 1
    assert [i["pattern_id"] for i in summary["items"]] == ["long"]
    view = await client.post("/api/incident-timeline/view", json={
        "from": (now - timedelta(hours=1)).isoformat(), "to": now.isoformat(), "sources": ["event", "alert"],
    })
    assert [p["title"] for p in view.json()["highlights"]["detected_patterns"]] == ["長い定義"]
    [alert] = [i for i in view.json()["items"] if i["id"].startswith("alert:")]
    assert alert["detail"].startswith("長い定義 / 対象: ")
    reset_detected_patterns_cache()


@pytest.mark.asyncio
async def test_all_rules_of_one_evaluation_share_one_catalog(monkeypatch, client: AsyncClient):
    """1 回の評価では定義を 1 回だけ読み、次の評価では読み直す。"""
    _add(monkeypatch, LONG)
    reads = 0

    async def counted(session: AsyncSession):
        nonlocal reads
        reads += 1
        return await read_pattern_catalog(session)

    monkeypatch.setattr(alert_eval_event_pattern, "read_pattern_catalog", counted)
    async with session_scope() as session:
        session.add_all(
            AlertRule(name=name, rule_type="event_pattern", alert_level="warning", config={"pattern_ids": ids})
            for name, ids in (("all", []), ("named", ["long"]))
        )
    vid = await _vc()
    now = datetime.now(timezone.utc)
    minute = (now - _at(0)) / timedelta(minutes=1)
    await _seed(vid, [(minute - 40, EXTRA_TYPE, "host-1"), (minute - 20, EXTRA_TYPE, "host-1")])
    evaluator = AlertEvaluator(get_settings().model_copy(update={"mock_mode": True}))
    assert (await evaluator.evaluate_all()).firings == 2
    assert reads == 1
    await evaluator.evaluate_all()
    assert reads == 2


@pytest.mark.asyncio
async def test_a_failed_catalog_read_keeps_firing_alerts(monkeypatch):
    """定義を読めない評価では、発火中のアラートを解消しない。覚えもせず、次のルールで読み直す。"""
    vid = await _vc()
    async with session_scope() as session:
        session.add_all(
            AlertRule(name=name, rule_type="event_pattern", alert_level="warning", config={"pattern_ids": []})
            for name in ("first", "second")
        )
    now = datetime.now(timezone.utc)
    minute = (now - _at(0)) / timedelta(minutes=1)
    await _flap(vid, "host-1", minute - 30, minute - 20, minute - 10)
    evaluator = AlertEvaluator(get_settings().model_copy(update={"mock_mode": True}))
    assert (await evaluator.evaluate_all()).firings == 2
    reads = 0

    async def broken(_session):
        nonlocal reads
        reads += 1
        raise RuntimeError("catalog")

    monkeypatch.setattr(alert_eval_event_pattern, "read_pattern_catalog", broken)
    assert (await evaluator.evaluate_all()).resolutions == 0
    assert reads == 2
    async with session_scope() as session:
        assert list(await session.scalars(select(AlertState.state))) == ["firing", "firing"]
