"""センサーの状態のアラート（条件 ``sensor``。Issue #576 の計画書 2.3・2.6、PR C4）。

状態の記録は、同期が使う保存の関数（``persist_entity_states``）で残す。時計とルールは ``test_entity_state_alerts.py`` の
``World`` を共に使う。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す。

値は作ったもので、実機の値ではない（検証用の vCenter では、センサーが 0 件で返る）。
"""
# ruff: noqa: F811
# （fixture の world を import し、テストの引数で受けるため）

from __future__ import annotations

import json
import logging
from datetime import timedelta

import pytest
from pyVmomi import vim
from sqlalchemy import delete, select, update

from tests.services.alerting.test_entity_state_alerts import (
    CARRIED,
    HOST,
    SKEWED,
    VC,
    World,
    _evaluate_while_saving,
    world,  # noqa: F401
)
from tests.services.alerting.test_entity_state_expiry_alerts import rows
from vcenter_event_assistant.collectors.entity_state import HOST_SENSOR_KEYS
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertNotificationOutbox,
    AlertState,
    InventoryEntityState,
    InventoryObject,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval_entity_state import _SENSOR_KIND_LABELS
from vcenter_event_assistant.services.entity_state import (
    ENTITY_STATE_RULES,
    EntityStateObservation,
    ObservedEntity,
    persist_entity_states,
)
from vcenter_event_assistant.services.entity_state_alert_source import HARDWARE_KINDS, SENSOR_KINDS
from vcenter_event_assistant.services.entity_state_judgement import StateJudgement, judge_sensors

G, Y, R, U = "green", "yellow", "red", "unknown"
EMPTY = "empty"  # 応答はあるが、センサーが 0 件
YELLOW = {"conditions": ["sensor"], "sensor_level": "yellow"}
RED = {"conditions": ["sensor"], "sensor_level": "red"}


def reading(
    sensors: dict[str, object] | None = None, hardware: dict[str, object] | None = None, *,
    kind: str = "temperature", dropped: int = 0,
) -> dict[tuple[str, str], object]:
    """1 台のホストの読み取り。値は要素ごとの状態。None は、応答にそのキーの要素が無い（行は持ち越す）。"""
    return {
        ("host.sensors", ""): {
            "available": bool(sensors or hardware), "runtime": True, "numeric_sensors": len(sensors or {}),
            "hardware_elements": len(hardware) if hardware is not None else None, "dropped": dropped, "non_hardware_sensors": 0,
        },
        **{("host.sensor", element): {"name": f"CANARY-name {element}", "type": kind, "health": health, "reading": 1}
           for element, health in (sensors or {}).items()},
        **{("host.hardware_status", f"cpu/{element}"): {"category": "cpu", "name": f"CANARY-name {element}", "status": status}
           for element, status in (hardware or {}).items()},
    }


async def save(world: World, hosts: dict[str, object], *, vc=VC, instance: str = "a") -> None:
    """1 回の同期。``CARRIED`` は読めなかったホスト（前の行が残る）。ここに無いホストは消えたものとする。"""
    await world.sync({moid: {} for moid in hosts}, vc=vc, states=False)
    entities = {}
    for moid, read in hosts.items():
        values = {} if read is CARRIED else reading() if read is EMPTY else read
        entities[moid] = ObservedEntity("HostSystem", "esx01", values, carry_over={
            key for key, rule in ENTITY_STATE_RULES.items() if rule.applies_to("HostSystem")
        } - {key for key, _ in values})
    async with session_scope() as session:
        await persist_entity_states(session, vc, EntityStateObservation(instance, world.now, world.now, entities))


async def play(world: World, *readings: object, minutes: float = 10) -> None:
    """10 分おきの観測と評価。"""
    for read in readings:
        world.now += timedelta(minutes=minutes)
        await save(world, {HOST: read, "host-2": reading({"id:1": G}, {"1": G})})
        await world.evaluate()


async def reset(world: World) -> None:
    async with session_scope() as session:
        for table in (AlertNotificationOutbox, AlertHistory, AlertState, InventoryEntityState, InventorySyncState):
            await session.execute(delete(table))
    await world.rule()


# --- 判定 ---


@pytest.mark.parametrize(("counts", "at_red", "at_yellow"), [
    # available, dropped, red, yellow, green, unknown
    ((True, 0, 1, 0, 0, 0), ("met", R), ("met", R)),
    ((True, 0, 1, 1, 1, 1), ("met", R), ("met", R)),
    ((True, 1, 1, 0, 0, 0), ("met", R), ("met", R)),
    ((True, 0, 0, 1, 1, 0), ("not_met", None), ("met", Y)),
    ((True, 0, 0, 1, 1, 1), ("unknown", None), ("met", Y)),
    ((True, 0, 0, 0, 5, 0), ("not_met", None), ("not_met", None)),
    ((True, 0, 0, 0, 5, 1), ("unknown", None), ("unknown", None)),
    ((True, 1, 0, 0, 5, 0), ("unknown", None), ("unknown", None)),
    ((True, None, 0, 0, 5, 0), ("unknown", None), ("unknown", None)),
    ((True, 0, 0, 0, 0, 3), ("unknown", None), ("unknown", None)),
    ((True, 0, 0, 0, 0, 0), ("unknown", None), ("unknown", None)),
    ((False, 0, 0, 0, 0, 0), ("unknown", None), ("unknown", None)),
    ((False, 0, 0, 0, 0, 3), ("unknown", None), ("unknown", None)),
    ((None, 0, 1, 0, 0, 0), ("unknown", None), ("unknown", None)),
])
def test_judgement_of_each_combination(counts, at_red, at_yellow) -> None:
    names = ("available", "dropped", "red", "yellow", "green", "unknown")
    for level, expected in ((R, at_red), (Y, at_yellow)):
        judgement, stage = judge_sensors(**dict(zip(names, counts, strict=True)), level=level)
        assert (judgement, stage) == (StateJudgement(expected[0]), expected[1])


def test_known_kinds_are_the_enum_of_the_api() -> None:
    """通知に出す種類は、API の型の定義にある値だけ（pyVmomi の列挙値と比べる）。"""
    listed = vim.host.NumericSensorInfo.SensorType
    assert SENSOR_KINDS == {value for name, value in vars(listed).items() if isinstance(value, listed)}
    assert set(_SENSOR_KIND_LABELS) == {None, *SENSOR_KINDS, *HARDWARE_KINDS}


# --- 状態の移り方（2.3 の表の全部の欄） ---

F, S, OK = "firing/red", "stale/red", "resolved"
# 10 分ごとの観測の並び（R は赤、G は緑、U は読めない、0 は 0 件、X は状態が unknown、_ は同期が動いていない）、最後の状態、
# candidate_since があるか、履歴。
SEQUENCES = [
    ("R", "pending", True, []),
    ("G", None, False, []),
    ("U", None, False, []),
    ("0", None, False, []),
    ("0000000", None, False, []),  # 0 件が続くホストには、行を作らず、何も知らせない
    ("X", None, False, []),
    ("XXXX", None, False, []),
    ("RR", "firing", False, [F]),
    ("RG", "resolved", False, []),
    ("RU", "pending", True, []),
    ("R0", "pending", True, []),
    ("RX", "pending", True, []),
    ("R0000R", "firing", False, [F]),
    ("RGR", "pending", True, []),
    ("RRR", "firing", False, [F]),
    ("RRG", "firing", True, [F]),
    ("RRGR", "firing", False, [F]),
    ("RRGRG", "firing", True, [F]),
    ("RRGG", "resolved", False, [F, OK]),
    ("RRGGG", "resolved", False, [F, OK]),
    ("RRGGRR", "firing", False, [F, OK, F]),
    ("RRGUG", "resolved", False, [F, OK]),
    ("RRGXG", "resolved", False, [F, OK]),
    ("RRG0R", "firing", False, [F]),
    *((f"RR{no * 2}", "firing", False, [F]) for no in "U0X_"),
    *((f"RR{no * 3}", "stale", False, [F, S]) for no in "U0X_"),
    *((f"RR{no * 6}", "stale", False, [F, S]) for no in "U0X_"),
    ("RR000R", "firing", False, [F, S]),
    ("RR000G", "stale", True, [F, S]),
    ("RR000G0", "stale", True, [F, S]),
    ("RR000GR", "firing", False, [F, S]),
    ("RR000GG", "resolved", False, [F, S, OK]),
    ("RR000R000", "stale", False, [F, S]),
]
READINGS = {
    "R": reading({"id:1": R, "id:2": G}, {"1": G}), "G": reading({"id:1": G, "id:2": G}, {"1": G}),
    "Y": reading({"id:1": Y, "id:2": G}, {"1": G}), "U": CARRIED, "0": EMPTY,
    "X": reading({"id:1": U, "id:2": G}, {"1": G}), "A": reading({"id:1": U, "id:2": U}, {"1": U}),
    "H": reading(None, {"1": G}), "D": reading({"id:1": G}, {"1": G}, dropped=3), "B": reading({"id:1": Y, "id:2": U}, {"1": G}),
}


async def run(world: World, steps: str) -> None:
    for step in steps:
        if step == "_":
            await world.evaluate(10)
        else:
            await play(world, READINGS[step])


async def test_state_transitions(world: World) -> None:
    await world.rule(config={"conditions": ["sensor"]})
    for steps, expected, candidate, history in SEQUENCES:
        await reset(world)
        await run(world, steps)
        found = list((await world.states()).values())
        assert [(row.state, row.candidate_since is not None) for row in found] == (
            [(expected, candidate)] if expected else []
        ), steps
        assert await rows(world) == history, steps


# --- 段（黄 → 赤） ---

FY, SY = "firing/yellow", "stale/yellow"


async def test_stage_transitions(world: World) -> None:
    """黄から赤になったときだけ、もう一度知らせる。段の変化も 2 回続けた観測で決める。"""
    await world.rule(config=YELLOW)
    for steps, stage, history in [
        ("YY", Y, [FY]),
        ("YR", R, [F]),  # 該当は 2 回続いているので、読めた赤で 1 通だけ知らせる
        ("RY", Y, [FY]),
        ("YYR", Y, [FY]),
        ("YYRR", R, [FY, F]),
        ("YYRRRR", R, [FY, F]),
        ("YYRYR", Y, [FY]),
        ("YYRYRR", R, [FY, F]),
        ("YYRUR", R, [FY, F]),
        ("YYR0R", R, [FY, F]),
        ("YYGR", Y, [FY]),  # 解消の 1 回目を、赤の 1 回目に数えない
        ("YYGRR", R, [FY, F]),
        ("YYRG", Y, [FY]),  # 赤の 1 回目を、解消の 1 回目に数えない
        ("YYRGG", None, [FY, OK]),
        ("RRY", R, [F]),
        ("RRYY", Y, [F]),  # 赤から黄へは、知らせずに段だけを戻す
        ("RRYYRR", R, [F, F]),
        ("RRYRYR", R, [F]),
        ("YY000R", Y, [FY, SY]),
        ("YY000RR", R, [FY, SY, F]),  # 赤は、まだ知らせていない
        ("RR000YY", Y, [F, S]),
    ]:
        await reset(world)
        await run(world, steps)
        assert ((await world.state()).stage, await rows(world)) == (stage, history), steps


async def test_unknown_sensor_does_not_hide_a_worse_one(world: World) -> None:
    """いつも ``unknown`` のセンサーがあっても、赤への進みは 2 回目からも知らせる。読めた範囲に赤が無ければ、段は黄に戻す。"""
    await world.rule(config=YELLOW)

    def beside_unknown(health: str) -> dict:
        return reading({"id:1": health, "id:9": U})

    await play(world, *map(beside_unknown, (Y, Y, R)))
    assert await rows(world) == [FY]
    await play(world, beside_unknown(R))
    assert await rows(world) == [FY, F]
    assert "状態の分からないセンサーが 1 件あります。この状態が残る間は、回復を知らせられません" in (await world.mails())[-1][1]
    await play(world, *map(beside_unknown, (Y, R, Y, R)))  # 黄が 1 回だけでは戻さない
    assert (await rows(world), (await world.state()).stage) == ([FY, F], R)
    await play(world, *map(beside_unknown, (Y, Y, Y, R, R)))
    assert (await rows(world), (await world.state()).stage) == ([FY, F, F], R)


@pytest.mark.parametrize("left", [
    reading({"id:1": Y}, {"1": G}, dropped=3),  # 上限を超えて、記録しなかった要素がある
    reading(None, {"1": Y}),  # 赤だったセンサーは持ち越し
])
async def test_stage_does_not_go_back_while_something_was_not_read(world: World, left: dict) -> None:
    """赤が、記録しなかったか読めなかった要素の中に残っているかもしれないので、段を戻さない（戻すと、赤をもう一度知らせる）。"""
    await world.rule(config=YELLOW)
    red = reading({"id:1": R}, {"1": G})
    await play(world, red, red, left, left, red, red)
    assert (await rows(world), (await world.state()).stage) == ([F], R)


# --- 回復を決められないホストの、2 回目からの赤 ---


async def test_host_with_a_permanent_unknown_sensor_is_told_again(world: World) -> None:
    """計画書 6.3 で確かめるとした点。赤が緑に戻っても、``unknown`` が残る間は回復を知らせず ``stale`` になる。再び赤になれば知らせる。"""
    await world.rule(config={"conditions": ["sensor"]})
    for missing in (U, None):  # None は、``healthState``（型では任意）の無いセンサー
        await reset(world)
        await world.rule(config={"conditions": ["sensor"]})
        for red, history in ((2, [F, S]), (3, [F, S, F, S]), (3, [F, S, F, S, F, S])):
            await play(world, *(reading({"id:1": health, "id:9": missing}) for health in [R] * red + [G] * 6))
            assert (await rows(world), (await world.state()).state) == (history, "stale")
        await play(world, reading({"id:1": G, "id:9": G}), reading({"id:1": G, "id:9": G}))
        assert (await rows(world))[-2:] == [S, OK]


async def test_red_after_an_observation_without_red_while_stale(world: World) -> None:
    """``stale`` の間に、読めた範囲に赤が無い観測があったときだけ、次の赤を新しい発火として知らせる。"""
    await world.rule(config={"conditions": ["sensor"]})
    for steps, state, candidate, stage, history in [
        ("RRXXXXRRXXXXRR", "firing", False, R, [F, S, F, S, F]),
        ("RRUUUURR", "firing", False, R, [F, S]),  # 読めない
        ("RR0000RR", "firing", False, R, [F, S]),  # 0 件
        ("RRHHHHRR", "firing", False, R, [F, S]),  # 片方のキーは持ち越し
        ("RRDDDDRR", "firing", False, R, [F, S]),  # 記録しなかった要素がある
        ("RRAAAARR", "firing", False, R, [F, S]),  # 全部が unknown
        ("RR____RR", "firing", False, R, [F, S]),  # 同期が止まっている
        ("RRXRR", "firing", False, R, [F]),
        ("RRXXX", "stale", False, R, [F, S]),
        ("RRXXXRR", "firing", False, R, [F, S]),  # ``stale`` にした回の観測は数えない
        ("RRXXXX", "stale", False, None, [F, S]),
        ("RRUUUXRR", "firing", False, R, [F, S, F]),
        ("RRXXXXR", "firing", True, None, [F, S]),  # 赤は 2 回続けて確かめる
        ("RRXXXXRUR", "firing", False, R, [F, S, F]),
        ("RRXXXXRGR", "firing", True, None, [F, S]),
        ("RRXXXXRXXX", "stale", False, None, [F, S]),  # 知らせていない間の ``stale`` は、もう知らせない
        ("RRXXXXGG", "resolved", False, None, [F, S, OK]),
        ("RRXXXXRGG", "resolved", False, None, [F, S, OK]),
    ]:
        await reset(world)
        await run(world, steps)
        row = await world.state()
        assert (row.state, row.candidate_since is not None, row.stage) == (state, candidate, stage), steps
        assert await rows(world) == history, steps


async def test_old_observation_without_red_is_not_used_after_the_sync_stopped(world: World) -> None:
    """``stale`` にした回の観測が古くなってから評価しても、段を空にしない。"""
    await world.rule(config={"conditions": ["sensor"]})
    await run(world, "RRX")
    await world.evaluate(40)
    await world.evaluate(40)
    assert ((await world.state()).state, (await world.state()).stage) == ("stale", R)


@pytest.mark.parametrize("before", [1, 2, 3, 4])
async def test_carried_red_is_not_an_absence_when_a_save_lands_while_reading(world: World, monkeypatch, before: int) -> None:
    """``stale`` の間の、段を空にする判定。読む間に保存された回が赤のセンサーを持ち越していたら、赤が無い観測にしない。"""
    await world.rule(config={"conditions": ["sensor"]})
    red, green = reading({"id:1": R}, {"1": G}), reading({"id:1": G}, {"1": G})
    await run(world, "RRUUU")
    # 評価の前に、赤を読めた回が 1 回保存され、読む間に、センサーを持ち越した回が保存される
    world.now += timedelta(minutes=5)
    await save(world, {HOST: red, "host-2": green})
    world.now += timedelta(minutes=5)
    partial = reading(None, {"1": U, "2": G})
    await _evaluate_while_saving(world, monkeypatch, before, lambda: save(world, {HOST: partial, "host-2": green}))
    assert (await world.state()).stage == R
    await play(world, partial, red, red)
    assert ((await world.state()).stage, await rows(world)) == (R, [F, S])


async def test_unread_sensors_after_the_vcenter_was_replaced_are_not_an_absence(world: World) -> None:
    """vCenter が入れ替わって行が消え、センサーを読めない間は、赤が無いとはみなさない（持ち越しの行も無い）。"""
    await world.rule(config={"conditions": ["sensor"]})
    red = reading({"id:1": R}, {"1": G})
    await play(world, red, red)
    for read in [reading(None, {"1": U, "2": G})] * 5 + [red, red]:
        world.now += timedelta(minutes=10)
        await save(world, {HOST: read}, instance="b")
        await world.evaluate()
        assert (await world.state()).stage == R
    assert await rows(world) == [F, S]


# --- 重さ ---


async def test_only_red_by_default_and_yellow_when_chosen(world: World) -> None:
    await world.rule(config={"conditions": ["sensor"]})
    await run(world, "YYY")
    assert await world.states() == {}
    await world.rule(config=YELLOW)
    await run(world, "YY")
    assert await rows(world) == [FY]
    # 重さを赤だけに戻すと、黄は条件から外れる。条件を外したときと同じく、知らせずに解消する
    await world.rule(config=RED)
    await run(world, "YY")
    assert ((await world.state()).state, await rows(world)) == ("resolved", [FY])


@pytest.mark.parametrize(("before", "after", "state", "history"), [
    # 重さを黄から赤に変える前と後の観測（B は、黄と unknown）
    ("YY", "G", "resolved", [FY]),
    ("YY", "BBBB", "resolved", [FY]),  # ``unknown`` があっても、``stale`` を知らせずに解消する
    ("YY", "UUUU", "resolved", [FY]),
    ("YYUUU", "Y", "resolved", [FY, SY]),
    ("YY", "R", "firing", [FY]),
    ("YY", "RR", "firing", [FY, F]),
    ("YY", "RG", "resolved", [FY]),  # 赤は 1 回だけで、まだ知らせていない
    ("YYRR", "GG", "resolved", [FY, F, OK]),  # 赤で知らせた行は、今までどおり回復を知らせる
    ("Y", "Y", "resolved", []),
    ("Y", "U", "resolved", []),
    ("Y", "R", "pending", []),  # 黄の 1 回目を、赤の 1 回目に数えない
    ("Y", "RR", "firing", [F]),
    ("R", "R", "firing", [F]),
])
async def test_raising_the_level_closes_the_yellow_rows_silently(
    world: World, before: str, after: str, state: str, history: list[str],
) -> None:
    await world.rule(config=YELLOW)
    await run(world, before)
    await world.rule(config=RED)
    await run(world, after)
    assert ((await world.state()).state, await rows(world)) == (state, history)


async def test_recovery_does_not_say_it_was_fixed(world: World) -> None:
    """非該当は、センサーが記録から消えたときにも起きる。"""
    await world.rule(config={"conditions": ["sensor"]})
    await run(world, "RRGG")
    body = (await world.mails())[-1][1]
    assert "赤のセンサーとハードウェアの状態は、記録にありません" in body and "直" not in body


@pytest.mark.parametrize("level", ["green", "RED", None, 1, ["red"], {}])
async def test_unusable_level_in_the_database_means_red_only(world: World, caplog, level) -> None:
    await world.rule(config={"conditions": ["sensor"], "sensor_level": level})
    with caplog.at_level(logging.WARNING, logger="vcenter_event_assistant"):
        await run(world, "YY")
    assert "sensor_level" in caplog.text and await world.states() == {}
    await run(world, "RR")
    assert await rows(world) == [F]


# --- ホストごとに 1 件 ---


async def test_one_alert_per_host_whatever_sensors_come_and_go(world: World) -> None:
    """赤いセンサーが入れ替わっても増えても、並びや名前が変わっても、回復も 2 通目も出さない。"""
    await world.rule(config={"conditions": ["sensor"]})
    await play(
        world,
        reading({"id:1": R, "id:2": G}), reading({"id:1": R, "id:2": G}),
        reading({"id:1": G, "id:2": R}),  # 1 つ直り、別の 1 つが悪くなった
        reading({"id:1": R, "id:2": R}, {"1": R}),
        reading({"id:3": R}),  # 別の ID（名前）になった
        reading({"id:3": G, "id:3#2": R}),  # 同じ ID が 2 つ
        reading({"id:3": R, "id:3#2": G}),
        reading(None, {"1": R}),
    )
    [state] = (await world.states()).values()
    assert (state.state, state.entity_moid, state.condition, await rows(world)) == ("firing", HOST, "sensor", [F])


async def test_answer_without_the_red_sensor_once_is_not_a_recovery(world: World) -> None:
    """一部だけ欠けた応答が 1 回あっても、何も出ない。**限界:** 2 回続くと、直ったのと見分けられず回復を知らせる。"""
    await world.rule(config={"conditions": ["sensor"]})
    full, partial = reading({"id:1": R, "id:2": G, "id:3": G}), reading({"id:2": G, "id:3": G})
    await play(world, full, full, partial, full, partial, full)
    assert await rows(world) == [F]
    await play(world, partial, partial)
    assert await rows(world) == [F, OK]


async def test_sudden_drop_is_held_once_and_is_unknown(world: World) -> None:
    """要素が半分未満に減った 1 回目は、収集が前の行を持ち越す（``held``）。不明とし、解消の 1 回目に数えない。"""
    await world.rule(config={"conditions": ["sensor"]})
    many = {f"id:{i}": G for i in range(12)}
    await play(world, *[reading({**many, "id:0": R})] * 2, reading({"id:1": G}))
    assert ((await world.state()).candidate_since, await rows(world)) == (None, [F])
    await play(world, reading({"id:1": G}))
    assert (await world.state()).candidate_since is not None
    await play(world, reading({"id:1": G}))
    assert await rows(world) == [F, OK]


@pytest.mark.parametrize("last", [
    reading(None, {"1": G}),  # センサーが 0 件で、ハードウェアの状態だけが返った
    reading({"id:1": G}, {"1": G}, dropped=3),  # 上限を超えて、記録しなかった要素がある
    reading({"id:1": None}, {"1": G}), reading({"id:1": 5}, {"1": G}), reading({"id:1": "Green"}, {"1": G}),
    reading({"id:1": {"key": "green"}}, {"1": G}), reading({"id:1": "gray"}, {"1": G}), reading({"id:1": True}, {"1": G}),
    reading({"id:1": G}, {"1": U}),
])
async def test_values_that_cannot_be_read_are_not_a_recovery(world: World, last: dict) -> None:
    await world.rule(config={"conditions": ["sensor"]})
    await play(world, *[reading({"id:1": R}, {"1": G})] * 2, last, last)
    assert ((await world.state()).candidate_since, await rows(world)) == (None, [F])
    await play(world, last)
    assert await rows(world) == [F, S]


async def test_broken_rows_do_not_stop_the_other_hosts(world: World) -> None:
    """要約と要素の値がどんな形でも、評価は落ちない（PostgreSQL では、型の変換の失敗が問い合わせごと落とす）。"""
    await world.rule(config={"conditions": ["sensor"]})
    bad = [[], "text", 3, None, {"available": "yes", "dropped": "x"}, {"health": [1], "type": {"a": 1}}]
    for _ in range(2):
        world.now += timedelta(minutes=10)
        await save(world, {HOST: reading({"id:1": R}), **{f"bad-{i}": reading({"id:1": R}) for i in range(len(bad) * 2)}})
        async with session_scope() as session:
            for i, value in enumerate(bad * 2):
                key = "host.sensors" if i < len(bad) else "host.sensor"
                await session.execute(update(InventoryEntityState).where(
                    InventoryEntityState.moid == f"bad-{i}", InventoryEntityState.key == key).values(value=value))
        await world.evaluate()
    assert {row.entity_moid for row in (await world.states()).values()} == {HOST}
    assert await rows(world) == [F]


# --- 名前と本文 ---


async def test_text_has_kinds_and_counts_but_no_names(world: World) -> None:
    await world.rule(config=YELLOW)
    read = {
        **reading({"id:CANARY-1": R, "fan/CANARY-2": Y, "id:3": G}, {"CANARY-3": R}),
        ("host.sensor", "id:4"): {"name": "CANARY-name", "type": "CANARY-type", "health": R},
        ("host.sensor", "id:5"): {"name": "CANARY-name", "type": "systemBoard", "health": R},
    }
    await play(world, read, read)
    [state] = (await world.states()).values()
    assert (state.vcenter_id, state.entity_moid, state.entity_name, state.condition, state.resource_label, state.stage) == (
        VC, HOST, "esx01", "sensor", "esx01（vc01）", R,
    )
    [(subject, body)] = await world.mails()
    assert "esx01（vc01）" in subject and "条件: センサーの異常（sensor）" in body
    assert "センサーとハードウェアの状態のうち、赤が 4 件、黄が 1 件あります" in body
    assert "種類: 温度 2 件、システムボード 1 件、ほかの種類 1 件、CPU（ハードウェアの状態）1 件" in body
    await play(world, CARRIED, CARRIED, CARRIED)
    assert "状態の分からないセンサーがある場合を含みます" in (await world.mails())[-1][1]
    await play(world, *[reading({"id:1": G}, {"1": G})] * 2)
    assert await rows(world) == [F, S, OK]
    async with session_scope() as session:
        payloads = [json.dumps(row, ensure_ascii=False, default=str) for row in await session.scalars(
            select(AlertNotificationOutbox.notification))]
    texts = [text for mail in await world.mails() for text in mail]
    assert not [text for text in texts if str(VC) in text]
    assert not [text for text in (*texts, *payloads) if "CANARY" in text]


# --- 読む間の割り込み、vCenter の入れ替わり、外れた行 ---


@pytest.mark.parametrize("before", [1, 2, 3, 4])  # 4 は、同期の記録と要素の数を分けて読む形に戻したときに落ちる
@pytest.mark.parametrize("closing", [False, True])
@pytest.mark.parametrize("carried", ["host", "sensors"])
async def test_carried_value_is_not_a_new_observation_when_a_save_lands_while_reading(
    world: World, monkeypatch, carried: str, closing: bool, before: int,
) -> None:
    """読む間に保存された回が、ホストの全部か片方のキーを読めずに持ち越していたら、2 回目の観測にしない。"""
    await world.rule(config={"conditions": ["sensor"]})
    red, green = reading({"id:1": R}, {"1": G}), reading({"id:1": G}, {"1": G})
    await play(world, *([red, red, green] if closing else [red]))
    expected = ("firing" if closing else "pending", True)
    # 片方だけのときは、ハードウェアの状態だけが新しくなり、センサーは前の行（赤か緑）のまま残る
    left = CARRIED if carried == "host" else reading(None, {"1": G})
    world.now += timedelta(minutes=10)
    await _evaluate_while_saving(world, monkeypatch, before, lambda: save(world, {HOST: left, "host-2": green}))
    state = await world.state()
    assert (state.state, state.candidate_since is not None) == expected
    assert await rows(world) == ([F] if closing else [])
    await play(world, green if closing else red)
    assert await rows(world) == ([F, OK] if closing else [F])


@pytest.mark.parametrize("before", [1, 2, 3, 4])  # 4 は、同期の記録と要素の数を分けて読む形に戻したときに落ちる
async def test_one_observation_saved_while_reading_is_not_counted_twice(world: World, monkeypatch, before: int) -> None:
    await world.rule(config={"conditions": ["sensor"]})
    red, green = reading({"id:1": R}, {"1": G}), reading({"id:1": G}, {"1": G})
    await play(world, green)
    world.now += timedelta(minutes=10)
    await _evaluate_while_saving(world, monkeypatch, before, lambda: save(world, {HOST: red, "host-2": green}))
    await world.evaluate(10)  # 新しい観測は無い
    assert await rows(world) == []


@pytest.mark.parametrize("left", [CARRIED, EMPTY, reading(None, {"1": G})])
async def test_unread_sensors_after_the_vcenter_was_replaced_are_not_a_recovery(world: World, left) -> None:
    """instance UUID が変わると行が全部消え、読めなかったキーには持ち越す行が無い。"""
    await world.rule(config={"conditions": ["sensor"]})
    await play(world, *[reading({"id:1": R}, {"1": G})] * 2)
    for _ in range(3):
        world.now += timedelta(minutes=10)
        await save(world, {HOST: left}, instance="b")
        await world.evaluate()
    assert await rows(world) == [F, S]
    for _ in range(2):
        world.now += timedelta(minutes=10)
        await save(world, {HOST: reading({"id:1": G}, {"1": G})}, instance="b")
        await world.evaluate()
    assert await rows(world) == [F, S, OK]


async def test_host_with_only_one_kind_of_reading_recovers(world: World) -> None:
    """片方のキーが元から無いホストは、入れ替わりが無ければ普通に回復する。"""
    await world.rule(config={"conditions": ["sensor"]})
    await play(world, *(reading({"id:1": health}) for health in (R, R, G, G)))
    assert await rows(world) == [F, OK]


@pytest.mark.parametrize("change", ["disabled", "deleted", "sensors-off", "states-off", "condition", "host"])
@pytest.mark.parametrize("state", ["pending", "firing", "stale"])
async def test_rows_out_of_scope_are_closed_silently(world: World, change: str, state: str) -> None:
    await world.rule(config={"conditions": ["sensor"]})
    await run(world, {"pending": "R", "firing": "RR", "stale": "RR000"}[state])
    before = await rows(world)
    assert (await world.state()).state == state
    async with session_scope() as session:
        if change == "disabled":
            await session.execute(update(VCenter).where(VCenter.id == VC).values(is_enabled=False))
        elif change == "deleted":
            for table in (InventoryEntityState, InventoryObject, InventorySyncState):
                await session.execute(delete(table).where(table.vcenter_id == VC))
            await session.execute(delete(VCenter).where(VCenter.id == VC))
    if change in ("sensors-off", "states-off"):
        name = "inventory_state_sensors_enabled" if change == "sensors-off" else "inventory_state_enabled"
        world.settings = world.settings.model_copy(update={name: False})
    elif change == "condition":
        await world.rule(config={"conditions": ["time_skew"]})
    elif change == "host":
        world.now += timedelta(minutes=10)
        await save(world, {"host-2": reading({"id:1": G})})
    await world.evaluate(10)
    assert ((await world.state()).state, await rows(world)) == ("resolved", before)


@pytest.mark.parametrize("state", ["pending", "firing"])
async def test_host_removed_by_the_inventory_alone_is_closed_silently(world: World, state: str) -> None:
    """関係の同期がホストを消し、状態の保存がまだで行が残っている間も、対象から外す。"""
    await world.rule(config={"conditions": ["sensor"]})
    await run(world, {"pending": "R", "firing": "RR"}[state])
    before = await rows(world)
    world.now += timedelta(minutes=5)
    await world.sync({"host-2": {}}, states=False)
    async with session_scope() as session:
        assert await session.scalar(select(InventoryEntityState.id).where(InventoryEntityState.moid == HOST).limit(1))
    await world.evaluate(5)
    assert ((await world.state()).state, await rows(world)) == ("resolved", before)


async def test_host_that_never_had_a_sensor_is_never_told(world: World) -> None:
    """持ち越した行の無い、本当の 0 件。赤で発火した行が残っていても、回復とはみなさない。"""
    await world.rule(config={"conditions": ["sensor"]})
    empty = {("host.sensors", ""): {"available": True, "dropped": 0}}
    for read in (EMPTY, empty):
        await reset(world)
        await play(world, *[read] * 5)
        assert (await world.states(), await rows(world)) == ({}, [])
        await run(world, "RR")
        async with session_scope() as session:  # 要素の行だけが無くなった
            await session.execute(delete(InventoryEntityState).where(InventoryEntityState.key != "host.sensors"))
        await play(world, *[read] * 5)
        assert ((await world.state()).state, await rows(world)) == ("stale", [F, S])


async def test_sensors_are_not_read_without_the_condition(world: World, monkeypatch) -> None:
    from vcenter_event_assistant.services import entity_state_alert_source as source

    calls: list[str] = []
    read = source._sensor_hosts

    async def spy(session, vcenter_id, level):
        calls.append(level)
        return await read(session, vcenter_id, level)

    monkeypatch.setattr(source, "_sensor_hosts", spy)
    await world.rule(config={"conditions": ["time_skew"]})
    await run(world, "R")
    assert calls == []
    await world.rule(config=RED)
    await run(world, "R")
    assert set(calls) == {R}


async def test_failed_sync_and_a_disconnected_host_are_unknown(world: World) -> None:
    """失敗した同期でも進む時刻（``last_started_at``）で、解消したり消えたとみなしたりしない。"""
    await world.rule(config={"conditions": ["sensor"]})
    await run(world, "RRG")
    for _ in range(2):
        world.now += timedelta(minutes=10)
        await world.fail_sync()
        await world.evaluate()
    assert ((await world.state()).state, await rows(world)) == ("firing", [F])
    await run(world, "UU")  # 切断中のホストは、全部のキーを持ち越す
    assert await rows(world) == [F, S]


async def test_sensor_shares_a_rule_with_other_conditions(world: World) -> None:
    """ほかの条件と同じルールでも、互いの行に触れない。"""
    await world.rule(config={"conditions": ["time_skew", "sensor"]})
    for _ in range(2):
        world.now += timedelta(minutes=10)
        read = {**reading({"id:1": R}), ("host.time", ""): SKEWED}
        await save(world, {HOST: read})
        await world.evaluate()
    assert {(row.condition, row.state, row.stage) for row in (await world.states()).values()} == {
        ("time_skew", "firing", None), ("sensor", "firing", R),
    }


async def test_collection_keys_are_the_ones_the_reader_uses() -> None:
    from vcenter_event_assistant.services import entity_state_alert_source as source

    assert set(HOST_SENSOR_KEYS) == {"host.sensors", *source._SENSOR_KEYS}
