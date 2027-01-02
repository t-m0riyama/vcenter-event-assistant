"""障害パターンの検知の記録（Issue #574 の PR A）。

正本は ``docs/plans/2026-12-10-detection-history-and-evidence.md`` の 3 章と 6 章。SQLite で流す。
PostgreSQL でしか確かめられないものは ``tests/test_detection_history_postgres.py`` にある。
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import random
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from vcenter_event_assistant.db.models import (
    EventEntity,
    EventPatternDetectionRecord,
    EventPatternRecordCursor,
    EventRecord,
    InventoryRelation,
    InventorySyncRun,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.event_patterns import history, query
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.group_relations import read_group_relations_safely
from vcenter_event_assistant.services.event_patterns.grouping import DetectionGroup, group_detections
from vcenter_event_assistant.services.ingestion import purge_old_detection_records
from vcenter_event_assistant.settings import get_settings

T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)
LOST = "vim.event.HostConnectionLostEvent"
PDL = "esx.problem.scsi.device.state.permanentloss"
FLAPPING = "host-conn-flapping"
_KEYS = itertools.count(1)


def _at(minute: float) -> datetime:
    return T0 + timedelta(minutes=minute)


def _host(moid: str, name: str | None = None, role: str = "host") -> dict:
    return dict(
        entity_moid=moid, role=role, entity_type="HostSystem", entity_name=name or f"esx-{moid}",
        position=0, is_primary=False,
    )


async def _vc(name: str = "vc") -> uuid.UUID:
    async with session_scope() as session:
        vc = VCenter(id=uuid.uuid4(), name=name, host="h", port=443, username="u", password="p")
        session.add(vc)
        return vc.id


async def _seed(vid: uuid.UUID, specs: list[tuple]) -> list[int]:
    """``(分, 種別, ホストの moid[, 本文])`` の並びをイベントにする。"""
    async with session_scope() as session:
        events = []
        for minute, event_type, moid, *message in specs:
            event = EventRecord(
                vcenter_id=vid, occurred_at=_at(minute), event_type=event_type, vmware_key=next(_KEYS),
                entity_moid="vm-primary", entity_name="Primary VM", message=message[0] if message else "secret",
                entities=[EventEntity(vcenter_id=vid, **_host(moid))],
            )
            session.add(event)
            events.append(event)
        await session.flush()
        return [e.id for e in events]


async def _flap(vid: uuid.UUID, moid: str, *minutes: float) -> list[int]:
    return await _seed(vid, [(m, LOST, moid) for m in minutes])


async def _record(vid: uuid.UUID, now_minute: float, **overrides):
    settings = get_settings().model_copy(update=overrides)
    async with session_scope() as session:
        return await history.record_detections_for_vcenter(session, vid, settings=settings, now=_at(now_minute))


async def _rows(vid: uuid.UUID, *, unit_kind: str | None = None, pattern: str = FLAPPING):
    async with session_scope() as session:
        stmt = select(EventPatternDetectionRecord).where(
            EventPatternDetectionRecord.vcenter_id == vid, EventPatternDetectionRecord.pattern_id == pattern,
        )
        if unit_kind is not None:
            stmt = stmt.where(EventPatternDetectionRecord.unit_kind == unit_kind)
        rows = (await session.scalars(stmt)).all()
    return sorted(rows, key=lambda r: (r.unit_kind, r.subject_key, r.device_key, r.first_utc))


def _span(row) -> tuple[datetime, datetime]:
    return (row.first_utc.replace(tzinfo=timezone.utc), row.last_utc.replace(tzinfo=timezone.utc))


async def _cluster(vid: uuid.UUID, hosts: list[str], cluster: str = "domain-c1") -> None:
    async with session_scope() as session:
        session.add(InventorySyncState(vcenter_id=vid, first_success_at=_at(-600)))
        session.add_all(InventorySyncRun(vcenter_id=vid, observed_at=_at(m)) for m in (-600, -10, 0, 30, 60))
        session.add_all(
            InventoryRelation(
                vcenter_id=vid, kind="host_cluster", child_moid=h, parent_moid=cluster, valid_from=_at(-600),
            )
            for h in hosts
        )


@pytest.mark.asyncio
async def test_same_window_twice_keeps_one_row_and_count():
    vid = await _vc()
    ids = await _flap(vid, "host-1", 0, 5, 10)
    await _record(vid, 30)
    await _record(vid, 30)
    [row] = await _rows(vid)
    assert (row.unit_kind, row.subject_key, row.device_key) == ("entity", "host-1", "")
    assert _span(row) == (_at(0), _at(10))
    assert (row.event_count, row.max_event_id) == (3, max(ids))
    assert (row.entity_type, row.name_snapshot) == ("HostSystem", "esx-host-1")
    # 見本は ID・時刻・種別・対象の写しだけで、本文を入れない。
    assert [s["id"] for s in row.samples] == ids
    assert row.samples[0] == {
        "id": ids[0], "at": _at(0).isoformat(), "type": LOST, "moid": "host-1", "name": "esx-host-1",
    }
    assert "secret" not in str(row.samples)


@pytest.mark.asyncio
async def test_continuing_detection_extends_the_row_and_counts_only_new_events():
    vid = await _vc()
    await _flap(vid, "host-1", 0, 5, 10)
    await _record(vid, 15)
    await _flap(vid, "host-1", 20, 25)
    await _record(vid, 40)
    [row] = await _rows(vid)
    assert _span(row) == (_at(0), _at(25))
    assert row.event_count == 5


@pytest.mark.asyncio
async def test_samples_keep_the_first_and_last_five_events():
    vid = await _vc()
    ids = await _flap(vid, "host-1", *range(12))
    await _record(vid, 20)
    ids += await _flap(vid, "host-1", 12, 13)
    await _record(vid, 20)
    [row] = await _rows(vid)
    assert row.event_count == 14
    assert [s["id"] for s in row.samples] == ids[:5] + ids[-5:]


@pytest.mark.asyncio
async def test_earlier_detection_lowers_first_utc():
    vid = await _vc()
    await _flap(vid, "host-1", 30, 35, 40)
    await _record(vid, 60)
    # 遅れて届いた、前の時刻のイベント（ID は新しい）。
    await _flap(vid, "host-1", 10, 15, 20)
    await _record(vid, 60)
    [row] = await _rows(vid)
    assert _span(row) == (_at(10), _at(40))
    assert row.event_count == 6
    # 見本は時刻の順に、最初の 5 件と最後の 5 件（ここでは 6 件すべて）。
    assert [s["at"] for s in row.samples] == [_at(m).isoformat() for m in (10, 15, 20, 30, 35, 40)]


@pytest.mark.asyncio
async def test_same_run_earlier_units_with_newer_ids_are_counted():
    """同じ回で、時刻の早い単位ほど ID が新しい（追いつき）ときも、両方の単位を数える。"""
    vid = await _vc()
    await _flap(vid, "host-1", 69, 75, 80)  # ID が小さい
    await _flap(vid, "host-1", 0, 5, 10)  # ID が大きい（遅れて届いた古い時刻）
    await _record(vid, 100)
    [row] = await _rows(vid)
    assert _span(row) == (_at(0), _at(80))
    assert row.event_count == 6
    await _record(vid, 100)
    [row] = await _rows(vid)
    assert row.event_count == 6


@pytest.mark.asyncio
async def test_gap_exactly_the_width_is_one_row_and_one_minute_more_is_two():
    vid = await _vc()
    await _flap(vid, "host-1", 0, 5, 10)
    await _record(vid, 20)
    await _flap(vid, "host-1", 70, 75, 80)  # 10 + 60 分（幅）ちょうど
    await _record(vid, 90)
    [row] = await _rows(vid)
    assert row.event_count == 6
    other = await _vc("other")
    await _flap(other, "host-1", 0, 5, 10)
    await _record(other, 20)
    await _flap(other, "host-1", 71, 76, 81)
    await _record(other, 90)
    assert [r.event_count for r in await _rows(other)] == [3, 3]


@pytest.mark.asyncio
async def test_far_detection_is_a_separate_row_and_old_rows_are_not_absorbed():
    vid = await _vc()
    await _flap(vid, "host-1", 0, 5, 10)
    await _record(vid, 30)
    await _flap(vid, "host-1", 200, 205, 210)
    await _record(vid, 230)
    await _flap(vid, "host-1", 400, 405, 410)
    await _record(vid, 430)
    rows = await _rows(vid)
    assert [_span(r) for r in rows] == [(_at(0), _at(10)), (_at(200), _at(210)), (_at(400), _at(410))]
    assert [r.event_count for r in rows] == [3, 3, 3]


@pytest.mark.asyncio
async def test_two_matches_in_one_run_and_a_gap_filler_merges_into_the_oldest_row():
    vid = await _vc()
    await _flap(vid, "host-1", 0, 5, 10, 100, 105, 110)
    await _record(vid, 115)
    rows = await _rows(vid)
    assert [_span(r) for r in rows] == [(_at(0), _at(10)), (_at(100), _at(110))]
    oldest_id = rows[0].id
    # 間を埋めるイベントが来ると 1 つの続きになり、古い行にまとめて新しい行を消す。
    await _flap(vid, "host-1", 40, 70)
    await _record(vid, 115)
    [row] = await _rows(vid)
    assert row.id == oldest_id
    assert _span(row) == (_at(0), _at(110))
    assert row.event_count == 8
    assert len(row.samples) == 8


@pytest.mark.asyncio
async def test_device_rows_are_counted_apart_from_rows_without_a_device():
    vid = await _vc()
    msg = "Device {} has been removed or is permanently inaccessible"
    await _seed(vid, [(0, PDL, "host-1", msg.format("naa.A")), (1, PDL, "host-1", msg.format("naa.b")),
                      (2, PDL, "host-1", "")])
    await _record(vid, 30)
    await _record(vid, 30)
    rows = await _rows(vid, pattern="pdl")
    assert [(r.unit_kind, r.subject_key, r.device_key, r.event_count) for r in rows] == [
        ("entity", "host-1", "", 1), ("entity", "host-1", "naa.a", 1), ("entity", "host-1", "naa.b", 1),
    ]


@pytest.mark.asyncio
async def test_cluster_group_is_recorded_beside_the_hosts():
    vid = await _vc()
    await _cluster(vid, ["host-1", "host-2"])
    await _flap(vid, "host-1", 0, 1, 2)
    await _flap(vid, "host-2", 3, 4, 5)
    await _record(vid, 30)
    await _record(vid, 30)
    assert [r.subject_key for r in await _rows(vid, unit_kind="entity")] == ["host-1", "host-2"]
    [group] = await _rows(vid, unit_kind="cluster")
    assert (group.subject_key, group.device_key, group.entity_type) == ("domain-c1", "", "ClusterComputeResource")
    assert _span(group) == (_at(0), _at(5))
    assert group.event_count == 6
    assert group.member_moids == ["host-1", "host-2"] and group.member_overflow is False
    assert group.members == [{"moid": "host-1", "name": "esx-host-1"}, {"moid": "host-2", "name": "esx-host-2"}]
    assert [s["moid"] for s in group.samples] == ["host-1"] * 3 + ["host-2"] * 3


@pytest.mark.asyncio
async def test_member_moids_union_counts_hosts_outside_the_display_sample():
    vid = await _vc()
    hosts = [f"host-{i:02d}" for i in range(1, 28)]
    await _cluster(vid, hosts)
    for host in hosts[:25]:
        await _flap(vid, host, 0, 1, 2)
    await _record(vid, 30)
    [group] = await _rows(vid, unit_kind="cluster")
    assert len(group.member_moids) == 25 and len(group.members) == 20
    shown = [m["moid"] for m in group.members]
    # 次の回は host-01・host-02 の検知が窓の外で、host-26・host-27 が新しく加わる。
    for host in hosts[2:]:
        await _flap(vid, host, 55, 58, 61)
    await _record(vid, 70, detection_record_window_minutes=10)
    [group] = await _rows(vid, unit_kind="cluster")
    assert group.member_moids == hosts
    assert [m["moid"] for m in group.members] == shown
    assert _span(group) == (_at(0), _at(61))


@pytest.mark.asyncio
async def test_group_counts_the_old_events_of_a_host_that_joins_later():
    """前の回に閾値に届いていなかったホストが加わると、その古い ID のイベントも数える。"""
    vid = await _vc()
    await _cluster(vid, ["host-1", "host-2", "host-3"])
    await _flap(vid, "host-3", 0, 1)  # まだ 2 回で検知にならない（ID が小さい）
    await _flap(vid, "host-1", 2, 3, 4)
    await _flap(vid, "host-2", 5, 6, 7)
    await _record(vid, 30)
    [group] = await _rows(vid, unit_kind="cluster")
    assert group.event_count == 6
    await _flap(vid, "host-3", 8)
    await _record(vid, 30)
    await _record(vid, 30)
    [group] = await _rows(vid, unit_kind="cluster")
    assert group.event_count == 9
    assert group.member_moids == ["host-1", "host-2", "host-3"]


@pytest.mark.asyncio
async def test_long_names_are_cut_in_samples_and_members():
    vid = await _vc()
    await _cluster(vid, ["host-1", "host-2"])
    long_name = "n" * 1024
    async with session_scope() as session:
        session.add_all(
            EventRecord(
                vcenter_id=vid, occurred_at=_at(minute), event_type=LOST, vmware_key=next(_KEYS),
                entities=[EventEntity(vcenter_id=vid, **_host(moid, long_name))],
            )
            for moid in ("host-1", "host-2") for minute in (0, 1, 2)
        )
    await _record(vid, 30)
    entity = (await _rows(vid, unit_kind="entity"))[0]
    [group] = await _rows(vid, unit_kind="cluster")
    assert len(entity.name_snapshot) == 512
    assert {len(s["name"]) for s in entity.samples + group.samples} == {256}
    assert {len(m["name"]) for m in group.members} == {256}


@pytest.mark.asyncio
async def test_member_moids_stop_at_the_limit(monkeypatch):
    monkeypatch.setattr(history, "MEMBER_MOIDS_LIMIT", 3)
    vid = await _vc()
    hosts = ["host-1", "host-2", "host-3", "host-4"]
    await _cluster(vid, hosts)
    for host in hosts:
        await _flap(vid, host, 0, 1, 2)
    await _record(vid, 30)
    [group] = await _rows(vid, unit_kind="cluster")
    assert group.member_moids == hosts[:3] and group.member_overflow is True


@pytest.mark.asyncio
async def test_omitted_pattern_is_not_recorded_but_the_cursor_moves_and_other_vcenters_are_recorded(
    monkeypatch, caplog,
):
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    noisy, quiet = await _vc("noisy"), await _vc("quiet")
    noisy_ids = await _flap(noisy, "host-1", 0, 1, 2, 3)
    await _flap(quiet, "host-9", 0, 1, 2)
    with caplog.at_level(logging.WARNING, logger=history.__name__):
        await history.record_all_vcenters(get_settings(), now=_at(30))
    assert await _rows(noisy) == []
    assert len(await _rows(quiet)) == 1
    assert FLAPPING in caplog.text
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, noisy)
        assert cursor is not None and cursor.last_event_id == max(noisy_ids)


@pytest.mark.asyncio
async def test_late_events_widen_the_window_down_to_the_event_retention():
    vid = await _vc()
    await _record(vid, 3000)
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        # 記録の始まりは確かな下限そのもの（最初の回は窓を読むので窓の始まり。PR #668）
        assert cursor is not None and cursor.recorded_since.replace(tzinfo=timezone.utc) == _at(3000 - 120)
    # 窓（2 時間）より古い時刻で、新しい ID のイベントが追いつきで入る。片方はイベントの保持（1 日）より古い。
    await _flap(vid, "host-1", 2000, 2001, 2002)
    await _flap(vid, "host-2", 1500, 1501, 1502)
    result = await _record(vid, 3010, event_retention_days=1)
    assert result is not None and result.window_from == _at(3010 - 120)
    assert result.late_from == _at(3010 - 24 * 60)
    assert [r.subject_key for r in await _rows(vid)] == ["host-1"]
    # 次の回は窓を広げない。
    result = await _record(vid, 3015, event_retention_days=1)
    assert result is not None and result.window_from == _at(3015 - 120) and result.late_from is None


_PDL_A = "Device naa.A has been removed or is permanently inaccessible"


@pytest.mark.asyncio
async def test_late_event_joins_a_device_group_with_a_host_recorded_before():
    """遅れて届いた host-2 の PDL が、前の回に記録した host-1 の PDL と同じデバイスのまとまりになる（PR #657 の指摘）。"""
    vid = await _vc()
    await _seed(vid, [(0, PDL, "host-1", _PDL_A)])
    await _record(vid, 30)
    await _seed(vid, [(1, PDL, "host-2", _PDL_A)])
    await _record(vid, 200)
    await _record(vid, 205)
    rows = await _rows(vid, pattern="pdl")
    assert [(r.unit_kind, r.subject_key, r.device_key, r.event_count) for r in rows] == [
        ("device", "naa.a", "", 2), ("entity", "host-1", "naa.a", 1), ("entity", "host-2", "naa.a", 1),
    ]
    assert rows[0].member_moids == ["host-1", "host-2"]


@pytest.mark.asyncio
async def test_cluster_group_across_the_window_edge_is_recorded():
    """窓の端をまたぐクラスタのまとまりも、どこかの回で記録する（PR #657 の指摘、history.py:362）。

    host-2 の検知は分 125 の回で初めて全部そろうが、そのとき host-1 の検知（分 0〜2）はいつもの窓の外にある。
    """
    vid = await _vc()
    await _cluster(vid, ["host-1", "host-2"])
    await _flap(vid, "host-1", 0, 1, 2)
    await _flap(vid, "host-2", 60, 90, 120)
    for minute in range(5, 305, 5):
        await _record(vid, minute)
    [group] = await _rows(vid, unit_kind="cluster")
    assert group.subject_key == "domain-c1"
    assert group.member_moids == ["host-1", "host-2"]
    assert _span(group) == (_at(0), _at(120))
    assert group.event_count == 6
    entities = await _rows(vid, unit_kind="entity")
    assert [(r.subject_key, _span(r), r.event_count) for r in entities] == [
        ("host-1", (_at(0), _at(2)), 3), ("host-2", (_at(60), _at(120)), 3),
    ]


@pytest.mark.asyncio
async def test_long_chain_ends_up_in_one_group_row():
    """まとまりの最初と最後のメンバーが幅の 3 倍離れ、最後の検知が幅いっぱいでそろうとき（間隔 = 窓 = 30 分）。

    分 270 の回で host-4 の検知が初めて出る。host-1（分 0〜2）と host-4 は、どの回でも同じ入力に入るとは
    限らないが、間のホストで重なった行が 1 つになり、同じまとまりの行に入る。
    """
    vid = await _vc()
    await _cluster(vid, ["host-1", "host-2", "host-3", "host-4"])
    for host, start in (("host-1", 0), ("host-2", 60), ("host-3", 120)):
        await _flap(vid, host, start, start + 1, start + 2)
    await _flap(vid, "host-4", 180, 181, 240)
    for minute in range(30, 400, 30):
        await _record(vid, minute, detection_record_window_minutes=30)
    groups = await _rows(vid, unit_kind="cluster")
    assert any({"host-1", "host-4"} <= set(g.member_moids) for g in groups), [g.member_moids for g in groups]


@pytest.mark.asyncio
async def test_padded_read_over_the_row_limit_keeps_the_window(monkeypatch, caplog):
    """まとまりのために広げた読みだけが上限を超えても、窓の検知は記録する。"""
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    vid = await _vc()
    await _flap(vid, "host-1", 0, 1, 2)
    await _flap(vid, "host-2", 200, 201, 202)
    with caplog.at_level(logging.WARNING, logger=history.__name__):
        result = await _record(vid, 210)
    assert result is not None and result.omitted == ()
    assert [r.subject_key for r in await _rows(vid)] == ["host-2"]
    assert "広げて読んだ範囲" in caplog.text


RECONNECT_FAILED = "vim.event.HostReconnectionFailedEvent"


@pytest.mark.asyncio
async def test_late_event_completing_an_earlier_sequence_counts_the_waiting_event():
    """遅れて届いたイベントが先の並びを完成させると、前の回に取り込み済みで数えていないイベントも数える（PR #657 の指摘）。"""
    vid = await _vc()
    await _seed(vid, [(0, LOST, "host-1"), (30, LOST, "host-1"), (35, RECONNECT_FAILED, "host-1")])
    await _record(vid, 40)
    [row] = await _rows(vid, pattern="host-reconnect-failed")
    assert row.event_count == 2
    await _seed(vid, [(20, RECONNECT_FAILED, "host-1")])
    await _record(vid, 45)
    await _record(vid, 50)
    [row] = await _rows(vid, pattern="host-reconnect-failed")
    assert _span(row) == (_at(0), _at(35))
    assert row.event_count == 4


@pytest.mark.asyncio
async def test_event_below_the_threshold_counts_when_a_later_event_completes_the_repeat():
    """閾値に届く前のイベントが、後から届いたイベントで検知の始まりに入るときも数える。"""
    vid = await _vc()
    await _flap(vid, "host-1", 0, 70, 80, 90)
    await _record(vid, 100)
    [row] = await _rows(vid)
    before = row.event_count
    # 分 0 のイベントは、どの検知にも入らないまま取り込み済み。分 20・40 が届くと、分 0 から続く検知になる。
    await _flap(vid, "host-1", 20, 40)
    await _record(vid, 105)
    [row] = await _rows(vid)
    assert _span(row) == (_at(0), _at(90))
    assert (before, row.event_count) == (3, 6)


async def _delete_events() -> None:
    async with session_scope() as session:
        await session.execute(delete(EventEntity))
        await session.execute(delete(EventRecord))


async def _cursor_id(vid: uuid.UUID) -> int:
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None
        return cursor.last_event_id


@pytest.mark.asyncio
async def test_reused_event_ids_after_the_table_is_emptied_reset_the_cursor():
    """SQLite は表が空になると id を使い回す。カーソルより小さい最大の id を見たら、カーソルを戻す（PR #657 の指摘）。"""
    vid = await _vc()
    await _flap(vid, "host-1", *range(8))
    await _record(vid, 30)
    await _delete_events()
    # 使い回された小さい id で、窓より古い時刻のイベントが入る。
    ids = await _flap(vid, "host-1", 1000, 1001, 1002)
    ids += await _flap(vid, "host-2", 1003, 1004, 1005)
    assert max(ids) < await _cursor_id(vid)
    await _record(vid, 1300)
    await _record(vid, 1305)
    assert [(r.subject_key, r.event_count) for r in await _rows(vid)] == [
        ("host-1", 8), ("host-1", 3), ("host-2", 3),
    ]
    assert await _cursor_id(vid) == max(ids)


@pytest.mark.asyncio
async def test_partial_deletion_keeps_the_cursor_and_ids_that_are_not_reused_still_count():
    vid = await _vc()
    first = await _flap(vid, "host-1", 0, 1, 2)
    last = await _flap(vid, "host-1", 200, 201, 202)
    await _record(vid, 230)
    await _record(vid, 230, detection_record_window_minutes=300)
    async with session_scope() as session:
        await session.execute(delete(EventEntity).where(EventEntity.event_id.in_(first)))
        await session.execute(delete(EventRecord).where(EventRecord.id.in_(first)))
    await _record(vid, 235)
    assert await _cursor_id(vid) == max(last)
    # PostgreSQL のように id が戻らない場合: 全部消えた回はカーソルを戻し、その後の大きい id は普通に数える。
    await _delete_events()
    await _record(vid, 240)
    assert await _cursor_id(vid) == 0
    async with session_scope() as session:
        session.add_all(
            EventRecord(
                id=100 + i, vcenter_id=vid, occurred_at=_at(m), event_type=LOST, vmware_key=next(_KEYS),
                entities=[EventEntity(vcenter_id=vid, **_host("host-1"))],
            )
            for i, m in enumerate((203, 204, 205))
        )
    await _record(vid, 240)
    assert [(r.subject_key, r.event_count) for r in await _rows(vid)] == [("host-1", 3), ("host-1", 6)]


@pytest.mark.asyncio
async def test_late_events_of_unrelated_types_do_not_widen_the_window():
    vid = await _vc()
    await _record(vid, 3000)
    await _seed(vid, [(100, "vim.event.UserLoginSessionEvent", "host-1")])
    result = await _record(vid, 3005)
    assert result is not None and result.late_from is None


@pytest.mark.asyncio
async def test_late_range_over_the_row_limit_keeps_the_normal_window(monkeypatch, caplog):
    """遅れて届いた範囲が行数の上限を超えても、いつもの窓の検知は記録し、省いた範囲を警告に残す。"""
    vid = await _vc()
    await _record(vid, 3000)
    await _flap(vid, "host-1", 2000, 2001, 2002, 2003)
    await _flap(vid, "host-2", 2950, 2951, 2952)
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 3)
    with caplog.at_level(logging.WARNING, logger=history.__name__):
        result = await _record(vid, 3010)
    assert result is not None and result.omitted == () and FLAPPING in result.late_omitted
    assert [r.subject_key for r in await _rows(vid)] == ["host-2"]
    assert _at(2000).isoformat() in caplog.text and _at(2890).isoformat() in caplog.text


@pytest.mark.asyncio
async def test_purge_old_detection_records():
    vid = await _vc()
    await _flap(vid, "host-1", 0, 1, 2)
    await _record(vid, 30)
    settings = get_settings()
    async with session_scope() as session:
        [row] = (await session.scalars(select(EventPatternDetectionRecord))).all()
        recent = datetime.now(timezone.utc) - timedelta(days=10)
        old = EventPatternDetectionRecord(
            vcenter_id=vid, pattern_id=FLAPPING, unit_kind="entity", subject_key="host-2",
            first_utc=recent - timedelta(days=81), last_utc=recent - timedelta(days=81), event_count=1,
            max_event_id=1, samples=[], created_at=recent, updated_at=recent,
        )
        row.last_utc = recent
        session.add(old)
    async with session_scope() as session:
        assert await purge_old_detection_records(
            session, settings=settings.model_copy(update={"detection_record_retention_days": 0}),
        ) == 0
        assert await purge_old_detection_records(session, settings=settings) == 1
    assert [r.subject_key for r in await _rows(vid)] == ["host-1"]


@pytest.mark.asyncio
async def test_deleting_the_vcenter_deletes_records_and_the_cursor():
    vid = await _vc()
    await _flap(vid, "host-1", 0, 1, 2)
    await _record(vid, 30)
    async with session_scope() as session:
        await session.execute(delete(EventRecord))
        await session.delete(await session.get(VCenter, vid))
    async with session_scope() as session:
        assert (await session.scalars(select(EventPatternDetectionRecord))).all() == []
        assert (await session.scalars(select(EventPatternRecordCursor))).all() == []


async def _record_then_fail(vid: uuid.UUID, now_minute: float) -> None:
    with pytest.raises(RuntimeError):
        async with session_scope() as session:
            await history.record_detections_for_vcenter(session, vid, settings=get_settings(), now=_at(now_minute))
            raise RuntimeError("after the loop")


@pytest.mark.asyncio
async def test_outer_failure_leaves_no_rows_even_on_sqlite():
    """SQLite でも、鍵ごとのセーブポイントの RELEASE で確定しない（外側が失敗すれば何も残らない）。"""
    vid = await _vc()
    await _flap(vid, "host-1", 0, 1, 2)
    await _record_then_fail(vid, 30)
    assert await _rows(vid) == []
    async with session_scope() as session:
        assert await session.get(EventPatternRecordCursor, vid) is None
    # カーソルがあり、同じ now でもう一度動く回（カーソルの値が変わらなくても書いてから鍵に入る）。
    await _record(vid, 30)
    await _flap(vid, "host-2", 3, 4, 5)
    await _record_then_fail(vid, 30)
    assert [r.subject_key for r in await _rows(vid)] == ["host-1"]
    await _record(vid, 30)
    assert [(r.subject_key, r.event_count, len(r.samples)) for r in await _rows(vid)] == [
        ("host-1", 3, 3), ("host-2", 3, 3),
    ]


@pytest.mark.asyncio
async def test_cancel_while_writing_the_second_key_leaves_nothing(monkeypatch):
    vid = await _vc()
    await _flap(vid, "host-1", 0, 1, 2)
    await _flap(vid, "host-2", 3, 4, 5)
    original = history._write_unit

    async def cancel_on_host_2(session, unit, *args):
        if unit.key.subject_key == "host-2":
            raise asyncio.CancelledError
        await original(session, unit, *args)

    monkeypatch.setattr(history, "_write_unit", cancel_on_host_2)
    with pytest.raises(asyncio.CancelledError):
        await _record(vid, 30)
    assert await _rows(vid) == []
    async with session_scope() as session:
        assert await session.get(EventPatternRecordCursor, vid) is None


@pytest.mark.asyncio
async def test_failed_key_does_not_advance_the_cursor(monkeypatch):
    vid = await _vc()
    await _record(vid, 0)
    ids = await _flap(vid, "host-1", 10, 11, 12)
    await _flap(vid, "host-2", 13, 14, 15)
    original = history._write_unit

    async def conflict_on_host_2(session, unit, *args):
        if unit.key.subject_key == "host-2":
            raise IntegrityError("INSERT", {}, Exception("unique"))
        await original(session, unit, *args)

    monkeypatch.setattr(history, "_write_unit", conflict_on_host_2)
    result = await _record(vid, 30)
    assert result is not None and (result.written_keys, result.failed_keys) == (1, 1)
    assert [r.subject_key for r in await _rows(vid)] == ["host-1"]
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None and cursor.last_event_id == 0
    monkeypatch.setattr(history, "_write_unit", original)
    await _record(vid, 30)
    assert [r.subject_key for r in await _rows(vid)] == ["host-1", "host-2"]
    async with session_scope() as session:
        cursor = await session.get(EventPatternRecordCursor, vid)
        assert cursor is not None and cursor.last_event_id == max(ids) + 3


@pytest.mark.asyncio
async def test_cancelled_run_leaves_finished_vcenters_and_nothing_partial(monkeypatch):
    first, second = await _vc("a-first"), await _vc("b-second")
    await _flap(first, "host-1", 0, 1, 2)
    await _flap(second, "host-2", 0, 1, 2)
    reached = asyncio.Event()
    original = history.query_event_patterns

    async def hang_on_second(session, *args, vcenter_id, **kwargs):
        if vcenter_id == second:
            reached.set()
            await asyncio.sleep(60)
        return await original(session, *args, vcenter_id=vcenter_id, **kwargs)

    monkeypatch.setattr(history, "query_event_patterns", hang_on_second)
    task = asyncio.create_task(history.record_all_vcenters(get_settings(), now=_at(30)))
    await asyncio.wait_for(reached.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(await _rows(first)) == 1 and await _rows(second) == []
    async with session_scope() as session:
        assert await session.get(EventPatternRecordCursor, second) is None

    monkeypatch.setattr(history, "query_event_patterns", original)
    await history.record_all_vcenters(get_settings(), now=_at(30))
    assert [r.event_count for r in await _rows(first)] == [3]
    assert [r.event_count for r in await _rows(second)] == [3]


def _scenario(seed: int) -> list[tuple[int, str, str, str, int]]:
    """``(分, 種別, ホスト, 本文, 届く分)`` の並び。クラスタの切断の繰り返しと再接続の失敗、同じデバイスの PDL。

    ホストの始まりの差は、まとまる幅（60 分・5 分）の前後に散らす。3 割ほどは遅れて届く。どの検知にも
    入らないまま先に届くイベント（閾値に届く前の切断・相手の無い切断）と、後から届いてそれを検知に入れる
    イベント（間を埋める切断・再接続の失敗）も混ぜる。
    """
    rng = random.Random(seed)
    events: list[tuple[int, str, str, str, int]] = []
    start = rng.randrange(0, 30)
    for host in range(rng.randrange(2, 5)):
        first = start + rng.randrange(0, 4) * 5
        offsets = sorted(rng.sample(range(0, 61), 2))
        for minute in (first, first + offsets[0], first + offsets[1]):
            events.append((minute, LOST, f"host-{host}", "secret", minute))
        if rng.random() < 0.5:
            # 先に届く、閾値に届く前の切断と、遅れて届いて間を埋める切断。
            stray = first - rng.choice((40, 61, 90))
            events.append((stray, LOST, f"host-{host}", "secret", stray))
            gap = stray + rng.choice((20, 30, 45))
            events.append((gap, LOST, f"host-{host}", "secret", gap + rng.choice((5, 60, 200))))
        if rng.random() < 0.7:
            # 切断の後の再接続の失敗。遅れて届くと、先に取り込んだ切断で並びが完成する。
            failed = first + rng.choice((1, 10, 25, 35))
            events.append((failed, RECONNECT_FAILED, f"host-{host}", "secret", failed + rng.choice((0, 5, 60, 200))))
        start += rng.choice((20, 45, 60, 61, 90))
    pdl = rng.randrange(0, 200)
    for host in range(rng.randrange(2, 4)):
        events.append((pdl, PDL, f"host-{host}", _PDL_A, pdl))
        pdl += rng.choice((0, 3, 5, 6, 30))
    return [
        (m, t, h, msg, arrival + rng.choice((0, 0, 0, 1, 30, 150, 400)) if rng.random() < 0.3 else arrival)
        for m, t, h, msg, arrival in events
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("seed", "interval", "window"), [
    (seed, interval, window)
    for seed in range(6) for interval, window in ((5, 120), (10, 30), (30, 30), (5, 60))
])
async def test_detections_that_group_together_are_recorded_together(seed, interval, window):
    """まとまりうる 2 つの検知は、どこかの回で一緒にまとまりに入る（PR #657 の指摘）。行と件数は二重にならない。

    最後に全部の時間を一度に読んでまとめた結果を答えにし、間隔・窓・遅れて届く順を変えて確かめる。
    件数は、先に取り込んだイベントが後から検知に入るときも落とさない（PR #657 の指摘）。並び（sequence）だけは、
    遅れて届いた前の起点で、それまで検知にあったイベントが外れることがあり、外れたものも数えたまま残る
    （件数を下げない）。そのため、並びは答え以上で、行の範囲にある手順の種別のイベントの数以下を確かめる。
    """
    vid = await _vc()
    await _cluster(vid, [f"host-{i}" for i in range(5)])
    pending = sorted(_scenario(seed), key=lambda e: e[4])
    end = max(e[4] for e in pending) + window + 2 * interval
    seeded: list[tuple[int, str]] = []
    for now in range(interval, end, interval):
        due = [e for e in pending if e[4] <= now]
        pending = [e for e in pending if e[4] > now]
        if due:
            await _seed(vid, [(m, t, h, msg) for m, t, h, msg, _ in due])
            seeded.extend((m, h) for m, t, h, _, _ in due if t in (LOST, RECONNECT_FAILED))
        await _record(vid, now, detection_record_window_minutes=window)

    async with session_scope() as session:
        result = await query.query_event_patterns(
            session, _at(-1000), _at(end), vcenter_id=vid, entity_moid=None,
            patterns=BUILTIN_PATTERNS,
        )
        detections, omitted = result.detections, result.omitted
        relations = await read_group_relations_safely(session, detections, context="test", now=_at(end))
    assert omitted == []
    groups = [
        row for row in group_detections(detections, relations.clusters, relations.local_devices)
        if isinstance(row, DetectionGroup)
    ]
    for pattern in (FLAPPING, "pdl", "host-reconnect-failed"):
        rows = await _rows(vid, pattern=pattern)
        recorded = [(r.unit_kind, r.subject_key, set(r.member_moids or [])) for r in rows if r.unit_kind != "entity"]
        for group in (g for g in groups if g.pattern.id == pattern):
            for a, b in itertools.combinations(sorted({m.entity_moid for m in group.members}), 2):
                assert any(
                    kind == group.scope.kind and subject == group.scope.value and {a, b} <= members
                    for kind, subject, members in recorded
                ), (pattern, group.scope, a, b, recorded)
        # 件数は二重にも、落ちもしない。対象ごとの行は全部のイベントを 1 回ずつ、まとまりの行はメンバーのイベントを数える。
        exact = pattern != "host-reconnect-failed"

        def steps_in(row, hosts: set[str]) -> int:
            first, last = _span(row)
            return sum(1 for m, h in seeded if h in hosts and first <= _at(m) <= last)

        def check(actual: int, answer: int, upper: int, label: object) -> None:
            assert actual == answer if exact else answer <= actual <= upper, (label, actual, answer, upper)

        entities = [r for r in rows if r.unit_kind == "entity"]
        expected = {i for d in detections if d.pattern.id == pattern for i in d.event_ids}
        check(
            sum(r.event_count for r in entities), len(expected),
            sum(steps_in(r, {r.subject_key}) for r in entities), pattern,
        )
        for row in rows:
            if row.unit_kind == "entity":
                continue
            members = set(row.member_moids or [])
            first, last = _span(row)
            mine = {
                i for d in detections
                if d.pattern.id == pattern and d.entity_moid in members and first <= d.first_utc and d.last_utc <= last
                for i in d.event_ids
            }
            check(row.event_count, len(mine), steps_in(row, members), (pattern, row.subject_key, members))
