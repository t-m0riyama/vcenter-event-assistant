"""メトリクスのアラートの続いた時間の条件（Issue #576 の計画書 2.1、PR A1）。

さかのぼって読む問い合わせ（相関副問い合わせと ``case``）は、CI の ``data-postgres`` が PostgreSQL でも流す。
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import delete, event, select
from sqlalchemy.engine import Engine

from vcenter_event_assistant.db.models import AlertHistory, AlertRule, AlertState, MetricSample, VCenter
from vcenter_event_assistant.db.session import get_engine, session_scope
from vcenter_event_assistant.services.alerting import alert_eval_metric
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    PendingAlertNotification,
    as_utc,
    metric_context_key,
)
from vcenter_event_assistant.settings import Settings, get_settings

KEY = "cpu.usage"
HIGH, LOW = 95.0, 20.0
Series = list[tuple[float, float]]  # （何分前か, 値）


def every(minutes: float, count: int, value: float = HIGH, *, newest: float = 0) -> Series:
    return [(newest + minutes * n, value) for n in range(count)]


class Bench:
    """1 つのルールと、評価のたびに入れ替える点。評価のたびに評価器を作り直す（再起動の代わり）。"""

    # 通知の登録まで本物を通し、履歴を残すか（既定は通知の内容だけを受け取る）。
    records_history = False

    def __init__(self, vcenter_id: uuid.UUID, rule_id: int, settings: Settings) -> None:
        self.vcenter_id, self.rule_id, self.settings = vcenter_id, rule_id, settings

    async def evaluate(self, series: dict[str, Series] | Series) -> list[PendingAlertNotification]:
        by_moid = series if isinstance(series, dict) else {"host-1": series}
        self.now = datetime.now(timezone.utc)
        async with session_scope() as session:
            await session.execute(delete(MetricSample))
            session.add_all(
                MetricSample(
                    vcenter_id=self.vcenter_id, sampled_at=self.now - timedelta(minutes=ago), value=value,
                    entity_type="HostSystem", entity_moid=moid, entity_name=f"ESXi-{moid}", metric_key=KEY,
                )
                for moid, points in by_moid.items() for ago, value in points
            )
        evaluator = AlertEvaluator(self.settings)
        enqueue = AsyncMock(wraps=evaluator._enqueue_notification if self.records_history else None)
        with patch.object(evaluator, "_enqueue_notification", enqueue):
            await evaluator.evaluate_all()
        return [call.args[0] for call in enqueue.call_args_list]

    async def set_state(self, state: str | None, moid: str = "host-1") -> datetime:
        fired_at = datetime.now(timezone.utc) - timedelta(hours=3)
        async with session_scope() as session:
            await session.execute(delete(AlertState))
            if state is not None:
                session.add(AlertState(
                    rule_id=self.rule_id, state=state, context_key=metric_context_key(self.vcenter_id, moid),
                    fired_at=fired_at, resolved_at=fired_at if state == "resolved" else None,
                ))
        return fired_at

    async def state(self) -> AlertState | None:
        async with session_scope() as session:
            return (await session.scalars(select(AlertState))).one_or_none()


async def make_bench(config: dict[str, Any], **settings: Any) -> Bench:
    async with session_scope() as session:
        vcenter = VCenter(name="vc", host="vc", username="u", password="p")
        rule = AlertRule(
            name="CPU", rule_type="metric_threshold", is_enabled=True,
            config={"metric_key": KEY, "threshold": 90.0, **config},
        )
        session.add_all([vcenter, rule])
        await session.flush()
        return Bench(vcenter.id, rule.id, get_settings().model_copy(update=settings))


@contextmanager
def sample_selects() -> Iterator[list[tuple[str, Any]]]:
    captured: list[tuple[str, Any]] = []

    def listen(_conn, _cursor, statement, parameters, _context, _many) -> None:
        if statement.lstrip().upper().startswith("SELECT") and "metric_samples" in statement:
            captured.append((statement, parameters))

    event.listen(Engine, "before_cursor_execute", listen)
    try:
        yield captured
    finally:
        event.remove(Engine, "before_cursor_execute", listen)


# 10 分の条件に対して、足りる・足りない点の列。
ABOVE_ENOUGH = [*every(5, 3), (15, LOW)]
ABOVE_SHORT = [*every(5, 2), (10, LOW)]
BELOW_ENOUGH = [*every(5, 3, LOW), (15, HIGH)]
BELOW_SHORT = [*every(5, 2, LOW), (10, HIGH)]
NO_FRESH = every(5, 3, HIGH, newest=60)


@pytest.mark.parametrize(
    ("state", "series", "expected", "notified"),
    [
        *[(start, series, expected, notified) for start in (None, "resolved") for series, expected, notified in [
            (ABOVE_ENOUGH, "firing", "firing"),
            (ABOVE_SHORT, start, None),
            (BELOW_ENOUGH, start, None),
            (BELOW_SHORT, start, None),
            (NO_FRESH, start, None),
        ]],
        ("firing", ABOVE_ENOUGH, "firing", None),
        ("firing", ABOVE_SHORT, "firing", None),
        ("firing", BELOW_ENOUGH, "resolved", "resolved"),
        ("firing", BELOW_SHORT, "firing", None),
        ("firing", NO_FRESH, "stale", "stale"),
        ("stale", ABOVE_ENOUGH, "firing", "firing"),
        ("stale", ABOVE_SHORT, "firing", "firing"),
        ("stale", BELOW_ENOUGH, "resolved", "resolved"),
        ("stale", BELOW_SHORT, "firing", None),
        ("stale", NO_FRESH, "stale", None),
    ],
)
async def test_every_cell_of_the_state_table(state, series, expected, notified) -> None:
    bench = await make_bench({"for_minutes": 10, "resolve_minutes": 10})
    old_fired_at = await bench.set_state(state)
    sent = await bench.evaluate(series)
    assert [n.state for n in sent] == ([notified] if notified else [])
    row = await bench.state()
    assert (row.state if row else None) == expected
    if row is None:
        return
    # 発火の時刻は、発火と判定したときの最新の点の時刻。ほかの移り方では変えない。
    assert as_utc(row.fired_at) == (bench.now if notified == "firing" else old_fired_at)
    if expected == "resolved":
        assert as_utc(row.resolved_at) == (bench.now if notified else old_fired_at)
    else:
        assert row.resolved_at is None
    # 作り直した評価器でもう一度評価しても、通知は重ならない。
    assert await bench.evaluate(series) == []


@pytest.mark.parametrize(
    ("config", "state", "series", "notified"),
    [
        # 発火と解消で違う時間: それぞれの側の時間で決める。
        ({"for_minutes": 5, "resolve_minutes": 60}, "firing", BELOW_ENOUGH, None),
        ({"for_minutes": 60, "resolve_minutes": 5}, "firing", BELOW_SHORT, "resolved"),
        ({"for_minutes": 60, "resolve_minutes": 5}, None, ABOVE_ENOUGH, None),
        ({"for_minutes": 5, "resolve_minutes": 60}, None, ABOVE_SHORT, "firing"),
        # 片方だけ: 指定した側は待ち、指定の無い側は 1 点で決まる。
        ({"resolve_minutes": 10}, "firing", BELOW_SHORT, None),
        ({"resolve_minutes": 10}, None, every(5, 1), "firing"),
        ({"for_minutes": 10}, None, ABOVE_SHORT, None),
        ({"for_minutes": 10}, "firing", every(5, 1, LOW), "resolved"),
    ],
)
async def test_each_side_uses_its_own_minutes(config, state, series, notified) -> None:
    bench = await make_bench(config)
    await bench.set_state(state)
    assert [n.state for n in await bench.evaluate(series)] == ([notified] if notified else [])
    row = await bench.state()
    assert (row.state if row else None) == (notified or state)


def _at(minute: float, series: Series) -> Series:
    """``minute`` 分の時点から見た点の列。``series`` は（何分の時点の点か, 値）。"""
    return [(minute - at, value) for at, value in series if at <= minute]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
@pytest.mark.parametrize(
    ("window", "interval", "gone_after"),
    [pytest.param(60, 5, 2, id="窓 60 秒・5 分おき"), pytest.param(None, 30, 20, id="既定の窓・30 分おき")],
)
async def test_waiting_to_resolve_notifies_stale_only_once(incident_db, window, interval, gone_after) -> None:
    """点の間隔が鮮度の窓より長いと、解消を待つ間は点ごとに stale と firing を行き来する。知らせるのは 1 回だけ。"""
    bench = await make_bench({"resolve_minutes": 60}, metric_staleness_window_seconds=window)
    bench.records_history = True
    series = [(-interval * n, HIGH) for n in range(1, 8)] + [(interval * n, LOW) for n in range(1 + 60 // interval)]
    sent = [n.state for n in await bench.evaluate(_at(-interval, series))]
    states = []
    for n in range(1 + 60 // interval):
        for minute in (interval * n, interval * n + gone_after):
            sent += [p.state for p in await bench.evaluate(_at(minute, series))]
            states.append((await bench.state()).state)
    assert sent == ["firing", "stale", "resolved"]
    # 状態は今までどおり動く（通知だけを省く）。
    assert states == ["firing", "stale"] * (60 // interval) + ["resolved"] * 2


async def test_stale_is_notified_again_after_firing_was_notified() -> None:
    """間に発火を知らせたら、次の stale は知らせる。"""
    bench = await make_bench({"resolve_minutes": 60})
    bench.records_history = True
    sent = []
    for series in ([(0, HIGH)], NO_FRESH, BELOW_SHORT, NO_FRESH, [(0, HIGH)], NO_FRESH, BELOW_SHORT, NO_FRESH):
        sent.append([n.state for n in await bench.evaluate(series)])
    assert sent == [["firing"], ["stale"], [], [], ["firing"], ["stale"], [], []]


async def test_deleted_firing_history_does_not_hide_the_next_stale() -> None:
    """通知履歴から発火の行だけを消しても、その前の発火の stale を「知らせた」とは数えない。"""
    bench = await make_bench({"resolve_minutes": 60})
    bench.records_history = True
    for series in ([(0, HIGH)], NO_FRESH, [(0, HIGH)]):
        await bench.evaluate(series)
    async with session_scope() as session:
        await session.execute(delete(AlertHistory).where(AlertHistory.state == "firing"))
    assert [n.state for n in await bench.evaluate(NO_FRESH)] == ["stale"]


async def test_series_that_vanished_while_reading_is_left_alone(monkeypatch) -> None:
    """最新の点を読んだ後に行が消えた系列は、その回は何もしない。同じルールのほかの対象は評価する。"""
    read_points = alert_eval_metric._read_points

    async def vanish_then_read(session, *args):
        await session.execute(delete(MetricSample).where(MetricSample.entity_moid == "host-1"))
        return await read_points(session, *args)

    monkeypatch.setattr(alert_eval_metric, "_read_points", vanish_then_read)
    bench = await make_bench({"for_minutes": 10, "resolve_minutes": 10})
    for state, gone in ((None, ABOVE_ENOUGH), ("firing", BELOW_ENOUGH)):
        await bench.set_state(state)
        sent = await bench.evaluate({"host-1": gone, "host-2": ABOVE_ENOUGH})
        assert [(n.state, n.context_key.split(":")[1]) for n in sent] == [("firing", "host-2")]
        async with session_scope() as session:
            rows = (await session.scalars(select(AlertState))).all()
        assert {(r.context_key.split(":")[1], r.state) for r in rows} == {
            ("host-2", "firing"), *([("host-1", state)] if state else []),
        }


@pytest.mark.parametrize(("seconds", "fires"), [(270, True), (269, False)])
async def test_tolerance_is_a_tenth_of_the_collection_interval(seconds, fires) -> None:
    bench = await make_bench({"for_minutes": 5})
    assert len(await bench.evaluate(every(seconds / 60, 2))) == int(fires)


async def test_flapping_around_the_threshold_notifies_once_each_way() -> None:
    """しきい値の前後の上下では発火も解消もせず、続いたときに 1 回ずつ通知する。"""
    values = [HIGH, LOW] * 4 + [HIGH] * 4 + [LOW, HIGH] * 4 + [LOW] * 4
    bench = await make_bench({"for_minutes": 15, "resolve_minutes": 15})
    sent = []
    for end in range(1, len(values) + 1):
        series = [(5.0 * n, value) for n, value in enumerate(reversed(values[:end]))]
        sent += [(end, n.state) for n in await bench.evaluate(series)]
    assert sent == [(12, "firing"), (len(values), "resolved")]


@pytest.mark.parametrize(
    ("series", "fires"),
    [
        pytest.param([*every(5, 1), *every(5, 19, newest=600)], False, id="停止の後 1 点"),
        pytest.param([*every(5, 13), *every(5, 7, newest=660)], True, id="停止の後 13 点"),
        pytest.param(every(30, 4), True, id="窓より長い 30 分おきの指標"),
        pytest.param(every(60, 5), True, id="60 分おきの指標"),
        pytest.param(every(299 / 60, 13), True, id="間隔が 1 秒ずつ短い"),
        # 点の時刻が揃わない。欠けが 1 回あっても、切れ目の幅の内なら続いているとみなす。
        pytest.param([(m, HIGH) for m in (0, 4, 11, 15, 29, 33, 41, 45, 52, 58, 61)], True, id="揃わない時刻"),
        # 時計が進んでいたときの 1 点が先に残っている。欠けとして切れるので、続いたとはみなさない。
        pytest.param([(-120, HIGH), *every(5, 19)], False, id="先の時刻の点"),
    ],
)
async def test_one_hour_condition_on_uneven_series(series, fires) -> None:
    bench = await make_bench({"for_minutes": 60})
    assert [n.state for n in await bench.evaluate(series)] == (["firing"] if fires else [])


async def test_window_shorter_than_the_interval_still_fires() -> None:
    bench = await make_bench({"for_minutes": 60}, metric_staleness_window_seconds=60)
    assert [n.state for n in await bench.evaluate(every(5, 13))] == ["firing"]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_reads_further_back_only_when_twenty_points_are_not_enough(incident_db) -> None:
    """20 点（95 分）で足りない 3 時間の条件は、範囲と、その前の 1 点までさかのぼって読む。"""
    bench = await make_bench({"for_minutes": 180})
    long = {"host-1": every(5, 37), "host-2": [*every(5, 36), (180, LOW)], "host-3": every(5, 500)}
    with sample_selects() as captured:
        sent = await bench.evaluate(long)
    assert len(captured) == 3
    assert {n.context_key.split(":")[1] for n in sent} == {"host-1", "host-3"}

    await bench.set_state(None)
    with sample_selects() as captured:
        assert await bench.evaluate({"host-1": [*every(5, 19), (95, LOW)]}) == []
    assert len(captured) == 2


@pytest.mark.parametrize(
    ("config", "state", "series", "text"),
    [
        ({"for_minutes": 10}, None, ABOVE_ENOUGH, "しきい値以上が 10 分続いています（{start} から）。"),
        ({"for_minutes": 10}, None, every(5, 3), "しきい値以上が少なくとも 10 分続いています。"),
        ({"for_minutes": 180}, None, every(5, 500), "しきい値以上が少なくとも 200 分続いています。"),
        ({"for_minutes": 5}, None, [*every(299 / 60, 2), (15, LOW)], "しきい値以上が 5 分続いています（{start} から）。"),
        ({"resolve_minutes": 10}, "firing", BELOW_ENOUGH, "しきい値未満が 10 分続きました（{start} から）。"),
        ({"resolve_minutes": 10}, "firing", every(5, 3, LOW), "しきい値未満が少なくとも 10 分続きました。"),
        # 時間を指定していない側は、今までの本文のまま。
        ({"resolve_minutes": 10}, None, ABOVE_ENOUGH, None),
        ({"for_minutes": 10}, "firing", BELOW_ENOUGH, None),
        # stale からの戻りは測り直さないので、時間を書かない。
        ({"for_minutes": 10}, "stale", ABOVE_ENOUGH, None),
    ],
)
async def test_details_say_how_long(config, state, series, text) -> None:
    bench = await make_bench(config)
    await bench.set_state(state)
    (sent,) = await bench.evaluate(series)
    above = series[0][1] == HIGH
    base = f"Metric {KEY} {'reached' if above else 'dropped to'} {series[0][1]} (threshold: 90.0) on ESXi-host-1"
    if text is None:
        assert sent.extra_context == {"details": base}
        return
    length = 299 / 60 if series[1][0] < 5 else 10
    start = (bench.now - timedelta(minutes=length)).isoformat(timespec="seconds")
    assert sent.extra_context == {"details": f"{base} {text.format(start=start)}"}


def _before_a1(state: str | None, value: float | None) -> tuple[str | None, str | None]:
    """A1 より前の移り方（1 点で発火、1 点で解消）。返すのは次の状態と、通知の状態。"""
    if value is None:
        return ("stale", "stale") if state == "firing" else (state, None)
    if value >= 90.0:
        return ("firing", None) if state == "firing" else ("firing", "firing")
    return ("resolved", "resolved") if state in ("firing", "stale") else (state, None)


@pytest.mark.parametrize("config", [
    {},
    {"for_minutes": 0, "resolve_minutes": 0},
    # 前の版は知らない項目を断らなかったので、使えない値が DB に残りうる。指定が無いものとして扱う。
    {"for_minutes": "10", "resolve_minutes": True},
    {"for_minutes": -5, "resolve_minutes": 1441},
])
async def test_without_durations_moves_exactly_as_before(config) -> None:
    """状態・時刻・通知の本文・問い合わせの数が、A1 より前と同じ。"""
    bench = await make_bench(config)
    rng = random.Random(576)
    state: str | None = None
    fired_at = resolved_at = None
    values: list[float | None] = []
    for _ in range(40):
        values.insert(0, rng.choice([HIGH, 90.0, LOW, None]))
        # 欠け（None）は、鮮度の窓の中に点が無いことで表す。
        points = [] if values[0] is None else [(5.0 * n, v) for n, v in enumerate(values) if v is not None]
        with sample_selects() as captured:
            sent = await bench.evaluate(points)
        state, notified = _before_a1(state, values[0])
        details = {
            "firing": f"Metric {KEY} reached {values[0]} (threshold: 90.0) on ESXi-host-1",
            "resolved": f"Metric {KEY} dropped to {values[0]} (threshold: 90.0) on ESXi-host-1",
            "stale": f"Metric {KEY} data for {bench.vcenter_id}:host-1 is older than 900s; evaluation paused.",
        }
        if notified == "firing":
            fired_at, resolved_at = bench.now, None
        elif notified:
            resolved_at = bench.now if notified == "resolved" else None
        row = await bench.state()
        assert [(n.state, n.extra_context) for n in sent] == (
            [(notified, {"details": details[notified]})] if notified else []
        )
        assert (row and (row.state, as_utc(row.fired_at), row.resolved_at and as_utc(row.resolved_at))) == (
            state and (state, fired_at, resolved_at)
        )
        # さかのぼって読む問い合わせは出さない。
        assert len(captured) == 1


async def test_series_beyond_one_query_are_read_in_batches(monkeypatch) -> None:
    monkeypatch.setattr(alert_eval_metric, "_SERIES_PER_QUERY", 2)
    bench = await make_bench({"for_minutes": 180})
    assert len(await bench.evaluate({f"host-{n}": every(5, 40) for n in range(5)})) == 5


@pytest.mark.parametrize("config", [{"for_minutes": 60}, {"for_minutes": 180}])
async def test_query_count_does_not_grow_with_the_number_of_hosts(config) -> None:
    bench = await make_bench(config)
    counts = []
    for hosts in (2, 60):
        await bench.set_state(None)
        with sample_selects() as captured:
            sent = await bench.evaluate({f"host-{n}": every(5, 40) for n in range(hosts)})
        assert len(sent) == hosts
        counts.append(len(captured))
    assert counts[0] == counts[1] <= 3


async def test_history_is_read_by_the_series_index() -> None:
    """系列ごとの索引を、時刻の範囲まで使って引く（保持期間の全部の点を読まない）。"""
    bench = await make_bench({"for_minutes": 180})
    with sample_selects() as captured:
        await bench.evaluate({f"host-{n}": every(5, 40) for n in range(3)})
    async with get_engine().connect() as conn:
        for statement, parameters in captured[1:]:
            rows = (await conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)).fetchall()
            plan = "\n".join(row[-1] for row in rows)
            index = "ix_metric_samples_vcenter_entity_metric_sampled (vcenter_id=? AND entity_moid=? AND metric_key=?"
            assert plan.count(index) == 2, plan
            assert f"{index} AND sampled_at>? AND sampled_at<?)" in plan, plan
            assert "SCAN metric_samples" not in plan, plan
