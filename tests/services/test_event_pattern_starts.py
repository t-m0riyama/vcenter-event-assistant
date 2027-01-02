"""定義の始まりを、vCenter とパターンごとに持つ（Issue #575 の PR B2）。

回数は、定義をその条件で使い始めた時刻から数える。行数の上限で省いたパターンだけが、自分の始まりを進め、
ほかのパターンの回数と vCenter の ``recorded_since`` には響かない。
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import timedelta

import pytest

from tests.services.test_event_pattern_history import FLAPPING, LOST, _at, _flap, _record, _seed, _vc
from tests.services.test_event_pattern_history_read import _current
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventPatternRecordCursor, EventPatternStart
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.event_patterns import catalog, history, query, starts
from vcenter_event_assistant.services.event_patterns.catalog import read_pattern_catalog
from vcenter_event_assistant.services.event_patterns.definitions import (
    BUILTIN_PATTERNS,
    EventPattern,
    PatternStep,
    TargetRule,
)
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns
from vcenter_event_assistant.services.event_patterns.starts import claim_start, definition_hash, outdated, read_starts
from vcenter_event_assistant.settings import get_settings

DAY = 24 * 60
SHUTDOWN = "vim.event.HostShutdownEvent"
_FLAPPING = next(p for p in BUILTIN_PATTERNS if p.id == FLAPPING)
ADDED = replace(
    _FLAPPING, id="added", title="足した定義", min_count=2, group_by=None, steps=(PatternStep(frozenset({SHUTDOWN})),),
)


def _use(monkeypatch: pytest.MonkeyPatch, *patterns: EventPattern) -> None:
    monkeypatch.setattr(catalog, "BUILTIN_PATTERNS", (*BUILTIN_PATTERNS, *patterns))


async def _shutdowns(vid, *minutes: float) -> None:
    await _seed(vid, [(m, SHUTDOWN, "host-1") for m in minutes])


async def _count(vid, pattern: EventPattern, from_minute: float, to_minute: float, now_minute: float | None = None):
    """期間の検知 1 件の、過去の回数（状態、理由、回数、始まり）。"""
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        now = _at(now_minute) if now_minute is not None else as_utc(cursor.updated_at) + timedelta(minutes=1)
        detections, _ = await query_event_patterns(
            session, _at(from_minute), _at(to_minute), vcenter_id=vid, entity_moid=None, patterns=(pattern,),
        )
        [found] = await history.read_detection_history(session, detections, settings=get_settings(), now=now)
    return found.status, found.reason, found.count, found.recorded_since


async def _starts(vid) -> dict[str, tuple]:
    async with session_scope() as session:
        rows = await read_starts(session, [vid])
    return {pid: (r.definition_hash, r.effective_from, r.started_at) for (_, pid), r in rows.items()}


async def _vcenter_since(vid):
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        return as_utc(cursor.recorded_since)


# --- ハッシュ ------------------------------------------------------------------------------------

# 値が変わると、今ある環境の回数がすべて数え直しになる。判定の条件を変えたとき以外は、書き直さない。
_HASHES: dict[str, str] = {
    "host-conn-flapping": "40f78842e26a586e282874f891543fdb1ad665dfe168391ea6b4187d5a852433",
    "host-reconnect-failed": "c91357608c3a8bb1333ababfd99c351cd4dfdf0bc440442b9fd91cd00d9a37e4",
    "apd-timeout": "4e1b1da6ca5ba37e61962706a3044910b0ba89d85f2d06fccae1b92347735aa1",
    "apd-repeated": "eb627a51548871127f4a197d6b837d01a0a2f63e6937d0c521989476d5bc5b27",
    "nic-link-flapping": "6ce7ac421eb67e5571a1b43e544e860029dbf9170cd66687807ea7fbe033f10c",
    "ha-failover": "7d512e9fb86ec3775594b1ac3f696650dd332805d621f54f88c5f36ecf2189f2",
    "vmotion-failures": "67cc243aa8b7a1b2f38603f18e36b908434863714ccec2d389696c24fece6a24",
    "pdl": "4b74624448e3ed532a358f96fb4f2e9171b2b074910270537a41b721e3f719c0",
}


def test_builtin_hashes_are_fixed():
    assert {p.id: definition_hash(p) for p in BUILTIN_PATTERNS} == _HASHES


@dataclass(frozen=True, slots=True)
class _WithAwaits(EventPattern):
    """後の PR（C1）で ``awaits`` を足した形。"""

    awaits: PatternStep | None = None


@pytest.mark.parametrize("pattern", BUILTIN_PATTERNS, ids=lambda p: p.id)
def test_a_new_field_left_at_its_default_keeps_the_hash(pattern):
    values = {f.name: getattr(pattern, f.name) for f in fields(pattern)}
    assert definition_hash(_WithAwaits(**values)) == _HASHES[pattern.id]
    awaits = PatternStep(frozenset({"vim.event.HostConnectedEvent"}))
    assert definition_hash(_WithAwaits(**values, awaits=awaits)) != _HASHES[pattern.id]


@pytest.mark.parametrize("change", [
    {"kind": "occurrence"}, {"within_minutes": 61}, {"min_count": 4}, {"collapse_seconds": 1}, {"subject": "device"},
    {"group_by": None}, {"steps": (PatternStep(frozenset({LOST, SHUTDOWN})),)},
    {"target": TargetRule(frozenset({"host"}), frozenset({"HostSystem"}))},
    {"target": TargetRule(_FLAPPING.target.roles, frozenset({"VirtualMachine"}))},
], ids=["kind", "within", "min count", "collapse", "subject", "group by", "steps", "roles", "entity types"])
def test_judged_fields_change_the_hash(change):
    assert definition_hash(replace(_FLAPPING, **change)) != definition_hash(_FLAPPING)


def test_words_and_level_do_not_change_the_hash():
    assert definition_hash(
        replace(_FLAPPING, id="other", title="別の題", description="別の説明", level="warning"),
    ) == definition_hash(_FLAPPING)


# --- 定義を足す・変える・戻す --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_run_of_a_vcenter_starts_every_pattern_at_the_vcenters_start():
    vid = await _vc()
    await _record(vid, 30)
    assert await _starts(vid) == {
        p.id: (definition_hash(p), _at(30), _at(30 - 120)) for p in BUILTIN_PATTERNS
    }
    # 次の回は何も動かさない。
    await _record(vid, 35)
    assert set((await _starts(vid)).values()) == {(definition_hash(p), _at(30), _at(-90)) for p in BUILTIN_PATTERNS}


@pytest.mark.asyncio
async def test_an_added_definition_counts_from_the_time_it_was_added(monkeypatch):
    vid = await _vc()
    await _flap(vid, "host-1", 0, 1, 2)
    await _record(vid, 30)
    await _shutdowns(vid, 380, 381)
    _use(monkeypatch, ADDED)
    await _shutdowns(vid, 500, 501)
    # 記録のジョブがまだ流れていない間は、「初めて」と言わない。
    assert await _count(vid, ADDED, 490, 510, now_minute=35) == ("not_recorded", "no_cursor", None, None)
    # 足した回（分 400）の窓の中で分 381 に終わった検知も記録するが、数えるのは足した時刻から。
    await _record(vid, 400)
    assert await _count(vid, ADDED, 490, 510) == ("recorded", None, 0, _at(400))
    await _record(vid, 505)
    await _shutdowns(vid, 700, 701)
    await _record(vid, 705)
    assert await _count(vid, ADDED, 690, 710) == ("recorded", None, 1, _at(400))
    # 前からあるパターンの始まりは変わらない。
    assert (await _starts(vid))[FLAPPING] == (definition_hash(_FLAPPING), _at(30), _at(-90))


@pytest.mark.asyncio
@pytest.mark.parametrize(("change", "restarts"), [({"within_minutes": 90}, True), ({"title": "新しい題"}, False)],
                         ids=["condition", "title only"])
async def test_changing_a_condition_restarts_the_count_but_changing_the_title_does_not(change, restarts, monkeypatch):
    _use(monkeypatch, ADDED)
    vid = await _vc()
    await _shutdowns(vid, 0, 1)
    await _record(vid, 30)
    await _shutdowns(vid, 600, 601)
    changed = replace(ADDED, **change)
    _use(monkeypatch, changed)
    before_run = await _count(vid, changed, 590, 610, now_minute=35)
    await _record(vid, 400)
    await _record(vid, 605)
    after_run = await _count(vid, changed, 590, 610)
    if restarts:
        assert before_run == ("not_recorded", "no_cursor", None, None)
        assert after_run == ("recorded", None, 0, _at(400))
        assert (await _starts(vid))["added"] == (definition_hash(changed), _at(400), _at(400))
    else:
        assert before_run == after_run == ("recorded", None, 1, _at(-90))


@pytest.mark.asyncio
async def test_disabling_and_enabling_counts_from_the_return(monkeypatch):
    _use(monkeypatch, ADDED)
    vid = await _vc()
    await _shutdowns(vid, 0, 1)
    await _record(vid, 30)
    _use(monkeypatch)
    await _record(vid, 35)
    assert "added" not in await _starts(vid)
    _use(monkeypatch, ADDED)
    await _record(vid, 400)
    await _shutdowns(vid, 600, 601)
    await _record(vid, 605)
    assert await _count(vid, ADDED, 590, 610) == ("recorded", None, 0, _at(400))


@pytest.mark.asyncio
async def test_an_unreadable_definition_keeps_its_start(monkeypatch):
    _use(monkeypatch, ADDED)
    vid = await _vc()
    await _record(vid, 30)
    kept = (await _starts(vid))["added"]
    _use(monkeypatch)

    async def unreadable(session):
        return replace(await read_pattern_catalog(session), unreadable=frozenset({"added"}))

    monkeypatch.setattr(history, "read_pattern_catalog", unreadable)
    await _record(vid, 35)
    assert (await _starts(vid))["added"] == kept


@pytest.mark.asyncio
async def test_a_start_emptied_by_the_alert_side_is_filled_at_the_next_run(monkeypatch):
    """評価が先に条件の変更を見つけると、``started_at`` が空になる。記録のジョブは、その回の時刻から数え直す。"""
    _use(monkeypatch, ADDED)
    vid = await _vc()
    await _shutdowns(vid, 0, 1)
    await _record(vid, 30)
    changed = replace(ADDED, within_minutes=90)
    _use(monkeypatch, changed)
    async with session_scope() as session:
        seen = await read_starts(session, [vid])
        [(found, pattern)] = outdated(seen, [vid], (*BUILTIN_PATTERNS, changed))
        assert (found, pattern) == (vid, changed)
        await claim_start(session, vid, changed, seen[vid, "added"], now=_at(300))
    assert (await _starts(vid))["added"] == (definition_hash(changed), _at(300), None)
    await _record(vid, 400)
    assert (await _starts(vid))["added"] == (definition_hash(changed), _at(300), _at(400))


@pytest.mark.asyncio
async def test_outdated_follows_the_pattern_then_the_vcenter_order():
    first, second = sorted([await _vc("a"), await _vc("b")])
    found = outdated({}, [second, first], reversed(BUILTIN_PATTERNS))
    assert [(p.id, vid) for vid, p in found] == [
        (pid, vid) for pid in sorted(p.id for p in BUILTIN_PATTERNS) for vid in (first, second)
    ]


@pytest.mark.asyncio
async def test_first_run_writes_the_rows_in_the_pattern_order(monkeypatch):
    """ほかの書き手（評価・取り込み）と同じ順にロックを取る。組み込みの並びは ID の順ではない。"""
    written = []
    original = starts.claim_start

    async def claim(session, vcenter_id, pattern, seen, *, now):
        written.append(pattern.id)
        await original(session, vcenter_id, pattern, seen, now=now)

    monkeypatch.setattr(starts, "claim_start", claim)
    await _record(await _vc(), 30)
    assert written == sorted(p.id for p in BUILTIN_PATTERNS) != [p.id for p in BUILTIN_PATTERNS]


@pytest.mark.asyncio
async def test_patterns_read_together_count_only_from_their_own_start(monkeypatch):
    """記録の行は全部の鍵をまとめて読む。始まりの遅いパターンは、読んだ中の、自分の始まりより前の回を数えない。"""
    _use(monkeypatch, ADDED)
    vid = await _vc()
    for start in (0, 200):
        await _flap(vid, "host-1", start, start + 1, start + 2)
        await _shutdowns(vid, start, start + 1)
        await _record(vid, start + 30)
    async with session_scope() as session:
        (await session.get(EventPatternStart, (vid, "added"))).started_at = _at(100)
    await _flap(vid, "host-1", 400, 401, 402)
    await _shutdowns(vid, 400, 401)
    await _record(vid, 410)
    async with session_scope() as session:
        detections, _ = await query_event_patterns(
            session, _at(390), _at(410), vcenter_id=vid, entity_moid=None, patterns=(_FLAPPING, ADDED),
        )
        found = await history.read_detection_history(session, detections, settings=get_settings(), now=_at(411))
    assert {d.pattern.id: (f.count, f.recorded_since) for d, f in zip(detections, found, strict=True)} == {
        FLAPPING: (2, _at(-90)), "added": (1, _at(100)),
    }


@pytest.mark.asyncio
async def test_a_stopped_job_is_the_reason_even_for_a_pattern_without_a_start(monkeypatch):
    vid = await _vc()
    await _record(vid, 30)
    _use(monkeypatch, ADDED)
    await _shutdowns(vid, 500, 501)
    assert await _count(vid, ADDED, 490, 510, now_minute=505) == ("not_recorded", "stale", None, None)


# --- 読めなかった範囲 ----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("noisy_at", "run_at", "expected"), [(540, 600, 600), (300, 600, 600 - 120)],
                         ids=["window over the limit", "late range over the limit"])
async def test_only_the_pattern_over_the_limit_moves_its_start(noisy_at, run_at, expected, monkeypatch):
    _use(monkeypatch, ADDED)
    vid = await _vc()
    for start in (0, 200):
        await _flap(vid, "host-1", start, start + 1, start + 2)
        await _shutdowns(vid, start, start + 1)
        await _record(vid, start + 30)
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 8)
    await _shutdowns(vid, *(noisy_at + i for i in range(9)))
    result = await _record(vid, run_at)
    assert result is not None and "added" in (*result.omitted, *result.late_omitted)
    await _flap(vid, "host-1", 750, 751, 752)
    await _shutdowns(vid, 750, 751)
    await _record(vid, 760)
    assert await _count(vid, ADDED, 740, 760) == ("recorded", None, 0, _at(expected))
    [(_, flapping)] = [(i, f) for i, f in await _current(vid, 740, 760) if i.pattern.id == FLAPPING]
    assert (flapping.status, flapping.count, flapping.recorded_since) == ("recorded", 2, _at(-90))
    assert await _vcenter_since(vid) == _at(-90)


@pytest.mark.asyncio
async def test_window_and_late_range_both_over_the_limit_start_at_that_run(monkeypatch):
    """窓も省いた回は、窓の始まりではなく、その回の時刻からしか記録したと言えない。"""
    _use(monkeypatch, ADDED)
    vid = await _vc()
    await _record(vid, 30)
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    await _shutdowns(vid, *range(300, 304), *range(580, 584))
    result = await _record(vid, 600)
    assert result is not None and (result.omitted, result.late_omitted) == (("added",), ("added",))
    assert (await _starts(vid))["added"][2] == _at(600)


@pytest.mark.asyncio
async def test_a_definition_added_in_a_run_that_omits_its_late_range_starts_at_that_run(monkeypatch):
    """まだ記録していないパターンは、遅れた範囲だけを省いた回でも、窓の始まりまで戻さない。"""
    vid = await _vc()
    await _record(vid, 30)
    _use(monkeypatch, ADDED)
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    await _shutdowns(vid, *range(300, 304))
    result = await _record(vid, 600)
    assert result is not None and (result.omitted, result.late_omitted) == ((), ("added",))
    assert (await _starts(vid))["added"][2] == _at(600)


@pytest.mark.asyncio
async def test_first_run_over_the_limit_moves_only_that_pattern(monkeypatch):
    _use(monkeypatch, ADDED)
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    vid = await _vc()
    await _shutdowns(vid, 0, 1, 2, 3)
    await _record(vid, 30)
    found = await _starts(vid)
    assert (found["added"][2], found[FLAPPING][2], await _vcenter_since(vid)) == (_at(30), _at(-90), _at(-90))


@pytest.mark.asyncio
async def test_a_late_range_over_the_limit_never_moves_the_start_back(monkeypatch):
    vid = await _vc()
    await _record(vid, 30)
    _use(monkeypatch, ADDED)
    await _record(vid, 400)
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    await _shutdowns(vid, 200, 201, 202, 203)
    result = await _record(vid, 405)
    assert result is not None and result.late_omitted == ("added",)
    assert (await _starts(vid))["added"][2] == _at(400)


@pytest.mark.asyncio
async def test_a_hole_from_the_event_retention_moves_every_pattern():
    vid = await _vc()
    await _flap(vid, "host-1", 0, 1, 2)
    await _record(vid, 30)
    await _flap(vid, "host-1", 10 * DAY, 10 * DAY + 1, 10 * DAY + 2)
    await _record(vid, 10 * DAY + 30, event_retention_days=7)
    since = _at(10 * DAY + 30 - 120)
    assert await _vcenter_since(vid) == since
    assert await _count(vid, _FLAPPING, 10 * DAY - 10, 10 * DAY + 20) == ("recorded", None, 0, since)


@pytest.mark.asyncio
async def test_a_failed_vcenter_changes_neither_its_own_nor_others_starts(monkeypatch):
    """1 台の記録が途中で失敗すると、その回の始まりの書き込みも戻る。ほかの vCenter は進む。"""
    broken, healthy = await _vc("a-broken"), await _vc("b-healthy")
    for vid in (broken, healthy):
        await _record(vid, 30)
    before = await _starts(broken)
    _use(monkeypatch, ADDED)
    for vid in (broken, healthy):
        await _shutdowns(vid, 390, 391)
    original = history._write_unit

    async def fail(session, unit, *args):
        if unit.key.vcenter_id == broken:
            raise RuntimeError("boom")
        return await original(session, unit, *args)

    monkeypatch.setattr(history, "_write_unit", fail)
    await history.record_all_vcenters(get_settings(), now=_at(400))
    assert await _starts(broken) == before
    assert (await _starts(healthy))["added"][2] == _at(400)
    assert (await _starts(healthy))[FLAPPING] == before[FLAPPING]


# --- 移行で入った行（ハッシュが空） --------------------------------------------------------------


@pytest.mark.asyncio
async def test_migrated_rows_keep_the_counts_before_and_after_the_first_run():
    vid = await _vc()
    for start in (0, 200):
        await _flap(vid, "host-1", start, start + 1, start + 2)
        await _record(vid, start + 30)
    await _flap(vid, "host-1", 400, 401, 402)
    async with session_scope() as session:
        for pattern in BUILTIN_PATTERNS:
            row = await session.get(EventPatternStart, (vid, pattern.id))
            row.definition_hash, row.effective_from, row.started_at = "", _at(-90), _at(-90)
    expected = ("recorded", None, 2, _at(-90))
    assert await _count(vid, _FLAPPING, 390, 410) == expected
    await _record(vid, 410)
    assert await _count(vid, _FLAPPING, 390, 410) == expected
    assert await _starts(vid) == {p.id: (definition_hash(p), _at(-90), _at(-90)) for p in BUILTIN_PATTERNS}
