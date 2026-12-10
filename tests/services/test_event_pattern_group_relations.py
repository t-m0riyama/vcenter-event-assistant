"""検知のまとめに使う関係の読み取り（Issue #573 の PR B2）を SQLite と PostgreSQL の両方で確かめる。

PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す（スキーマを消す）。
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, insert, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import (
    InventoryDatastoreDevice,
    InventoryObject,
    InventoryRelation,
    InventoryStorageSyncState,
    InventorySyncRun,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services import storage_mapping
from vcenter_event_assistant.services.event_patterns import group_relations
from vcenter_event_assistant.services.event_patterns.group_relations import (
    CandidateDatastores,
    DeviceDatastores,
    device_datastores,
    read_candidate_datastores,
    read_group_relations,
    read_group_relations_safely,
    relations_observation,
)
from vcenter_event_assistant.settings_binding import require_settings
from vcenter_event_assistant.services.event_patterns.grouping import (
    DetectionGroup,
    cluster_key,
    device_key,
    group_detections,
)

T0 = datetime(2026, 3, 22, 12, tzinfo=timezone.utc)
PATTERNS = {p.id: p for p in BUILTIN_PATTERNS}
FLAPPING = PATTERNS["host-conn-flapping"]
PDL = PATTERNS["pdl"]
STALE_AFTER = timedelta(minutes=20)
_ids = iter(range(1, 10_000_000))


def _at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


@pytest.fixture(params=["sqlite", "postgres"])
async def session(request, tmp_path) -> AsyncIterator[AsyncSession]:
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB (schema is cleared)")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'relations.db'}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        if request.param == "postgres":
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as s:
            yield s
    finally:
        await engine.dispose()


def _det(host: str, minute: float, *, vc: uuid.UUID, pattern=FLAPPING, device: str | None = None) -> PatternDetection:
    first = _at(minute)
    return PatternDetection(
        pattern, vc, host, f"esx-{host}", "HostSystem", first, first, (next(_ids),),
        device if pattern.subject == "device" else None,
    )


async def _vcenter(session: AsyncSession, *, first_success: datetime | None = _at(-120)) -> uuid.UUID:
    vid = uuid.uuid4()
    session.add(VCenter(id=vid, name=f"vc-{vid.hex[:6]}", host="h", port=443, username="u", password="p"))
    await session.flush()
    session.add(InventorySyncState(vcenter_id=vid, first_success_at=first_success))
    await session.flush()
    return vid


async def _observations(session: AsyncSession, vid: uuid.UUID, minutes: list[float]) -> None:
    session.add_all(InventorySyncRun(vcenter_id=vid, observed_at=_at(m)) for m in minutes)
    await session.flush()


async def _relation(
    session: AsyncSession, vid: uuid.UUID, kind: str, child: str, parent: str,
    start: float = -120, end: float | None = None,
) -> None:
    session.add(InventoryRelation(
        vcenter_id=vid, kind=kind, child_moid=child, parent_moid=parent,
        valid_from=_at(start), valid_to=None if end is None else _at(end),
    ))
    await session.flush()


async def _object(session: AsyncSession, vid: uuid.UUID, moid: str, kind: str, name: str) -> None:
    session.add(InventoryObject(vcenter_id=vid, moid=moid, entity_type=kind, name=name, first_seen_at=_at(-120)))
    await session.flush()


def _groups(rows) -> list[DetectionGroup]:
    return [row for row in rows if isinstance(row, DetectionGroup)]


@pytest.mark.asyncio
async def test_clusters_at_each_first_time_and_names(session):
    vid = await _vcenter(session)
    await _observations(session, vid, [-120, -10, 10])
    await _object(session, vid, "domain-c1", "ClusterComputeResource", "cl01")
    for host in ("host-1", "host-2", "host-3"):
        await _relation(session, vid, "host_cluster", host, "domain-c1")
    # host-4 は 30 分に domain-c1 から domain-c2 へ移った（障害の後）。
    await _relation(session, vid, "host_cluster", "host-4", "domain-c1", end=30)
    await _relation(session, vid, "host_cluster", "host-4", "domain-c2", start=30)
    # host-5 はスタンドアロン（関係が無い）。
    detections = [_det(h, i, vc=vid) for i, h in enumerate(("host-1", "host-2", "host-3", "host-4", "host-5"))]

    relations = await read_group_relations(session, detections)
    assert {key[1]: cluster for key, cluster in relations.clusters.items()} == {
        "host-1": "domain-c1", "host-2": "domain-c1", "host-3": "domain-c1", "host-4": "domain-c1",
    }
    assert relations.cluster_name(vid, "domain-c1") == "cl01"
    assert relations.cluster_name(vid, "domain-c2") is None

    [group] = _groups(group_detections(detections, relations.clusters))
    assert (group.scope.value, group.host_count) == ("domain-c1", 4)
    # 移ったあとの検知は domain-c2 で引く。
    later = _det("host-4", 40, vc=vid)
    relations = await read_group_relations(session, [*detections, later])
    assert relations.clusters[cluster_key(later)] == "domain-c2"
    # 移ったちょうどの時刻（first_utc == 古い行の valid_to == 新しい行の valid_from）は、新しいクラスタで引く。
    moved = _det("host-4", 30, vc=vid)
    relations = await read_group_relations(session, [*detections, moved])
    assert relations.clusters[cluster_key(moved)] == "domain-c2"


@pytest.mark.asyncio
async def test_detections_before_the_first_successful_sync_have_no_cluster(session):
    vid = await _vcenter(session, first_success=_at(5))
    await _observations(session, vid, [5])
    # 関係は最初の成功より前から有効と記録されていても、それより前の検知には使わない。
    for host in ("host-1", "host-2", "host-3", "host-4"):
        await _relation(session, vid, "host_cluster", host, "domain-c1", start=-60)
    before = [_det("host-1", 0, vc=vid), _det("host-2", 1, vc=vid)]
    after = [_det("host-3", 6, vc=vid), _det("host-4", 7, vc=vid)]
    relations = await read_group_relations(session, [*before, *after])
    assert set(relations.clusters) == {cluster_key(d) for d in after}

    never = await _vcenter(session, first_success=None)
    for host in ("host-1", "host-2"):
        await _relation(session, never, "host_cluster", host, "domain-c1", start=-60)
    relations = await read_group_relations(session, [_det("host-1", 0, vc=never), _det("host-2", 0, vc=never)])
    assert relations.clusters == {}


@pytest.mark.asyncio
async def test_observation_time_and_stale_status(session):
    vid = await _vcenter(session)
    # 観測は -30・-5・40 分。メンバーの first_utc 以前の最後の観測のうち、最も古いものを出す。
    await _observations(session, vid, [-120, -30, -5, 40])
    for host in ("host-1", "host-2", "host-3"):
        await _relation(session, vid, "host_cluster", host, "domain-c1")
    near = [_det("host-1", 0, vc=vid), _det("host-2", 2, vc=vid)]
    relations = await read_group_relations(session, near)
    [group] = _groups(group_detections(near, relations.clusters))
    observation = relations_observation(group, relations, STALE_AFTER)
    assert (observation.observed_at, observation.status) == (_at(-5), "ok")

    # 観測から 20 分を超えて離れたメンバー（-5 分の観測から 23 分と 26 分）がいると stale。
    far = [_det("host-1", 18, vc=vid), _det("host-3", 21, vc=vid)]
    relations = await read_group_relations(session, far)
    [group] = _groups(group_detections(far, relations.clusters))
    observation = relations_observation(group, relations, STALE_AFTER)
    assert (observation.observed_at, observation.status) == (_at(-5), "stale")


@pytest.mark.asyncio
async def test_observation_exactly_at_the_first_time_counts_as_before(session):
    vid = await _vcenter(session)
    await _observations(session, vid, [-120, -30, 0])
    for host in ("host-1", "host-2"):
        await _relation(session, vid, "host_cluster", host, "domain-c1")
    # 最も古いメンバーの first_utc が観測の時刻とちょうど等しい。その観測を「以前の最後の観測」にする。
    detections = [_det("host-1", 0, vc=vid), _det("host-2", 1, vc=vid)]
    relations = await read_group_relations(session, detections)
    [group] = _groups(group_detections(detections, relations.clusters))
    observation = relations_observation(group, relations, STALE_AFTER)
    assert (observation.observed_at, observation.status, observation.unobserved_hosts) == (_at(0), "ok", 0)


@pytest.mark.asyncio
async def test_observation_lost_at_the_retention_boundary_is_unknown_and_stale(session):
    # 最初の成功より後でも、保持期間で古い観測が消えていると、first_utc 以前の観測が無い。
    vid = await _vcenter(session)
    await _observations(session, vid, [10])
    for host in ("host-1", "host-2"):
        await _relation(session, vid, "host_cluster", host, "domain-c1")
    detections = [_det("host-1", 0, vc=vid), _det("host-2", 1, vc=vid)]
    relations = await read_group_relations(session, detections)
    [group] = _groups(group_detections(detections, relations.clusters))
    observation = relations_observation(group, relations, STALE_AFTER)
    assert (observation.observed_at, observation.status, observation.unobserved_hosts) == (None, "stale", 2)


@pytest.mark.asyncio
async def test_some_hosts_without_an_earlier_observation_keep_the_known_time(session):
    # host-1（0 分）より前の観測は消えているが、host-2・host-3（12・14 分）には 10 分の観測がある。
    vid = await _vcenter(session)
    await _observations(session, vid, [10])
    for host in ("host-1", "host-2", "host-3"):
        await _relation(session, vid, "host_cluster", host, "domain-c1")
    detections = [_det("host-1", 0, vc=vid), _det("host-2", 12, vc=vid), _det("host-3", 14, vc=vid)]
    relations = await read_group_relations(session, detections)
    [group] = _groups(group_detections(detections, relations.clusters))
    observation = relations_observation(group, relations, STALE_AFTER)
    assert (observation.observed_at, observation.status, observation.unobserved_hosts) == (_at(10), "stale", 1)


def _counting(session):
    statements: list[str] = []
    bind = session.sync_session.get_bind()

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    return statements, bind, count


@pytest.mark.asyncio
async def test_relations_are_skipped_when_too_few_hosts_remain_or_no_cluster_is_found(session):
    # (a) 最初の成功で絞ると 1 台しか残らない vCenter は、同期の状態のほかは読まない。
    late = await _vcenter(session, first_success=_at(5))
    for host in ("host-1", "host-2"):
        await _relation(session, late, "host_cluster", host, "domain-c1", start=-60)
    # (b) スタンドアロンのホストだけの vCenter は、関係は読むが、観測は読まない。
    standalone = await _vcenter(session)
    await _observations(session, standalone, [-120])
    statements, bind, count = _counting(session)
    event.listen(bind, "before_cursor_execute", count)
    try:
        only_one = await read_group_relations(session, [_det("host-1", 0, vc=late), _det("host-2", 6, vc=late)])
        reads_after_state = len(statements)
        none_found = await read_group_relations(session, [_det("host-1", 0, vc=standalone), _det("host-2", 0, vc=standalone)])
    finally:
        event.remove(bind, "before_cursor_execute", count)
    assert only_one.clusters == {} and reads_after_state == 1
    assert none_found.clusters == {} and none_found.observations == {}
    assert len(statements) - reads_after_state == 2


@pytest.mark.asyncio
async def test_relations_are_not_read_without_cluster_candidates(session):
    vid = await _vcenter(session)
    statements: list[str] = []
    bind = session.sync_session.get_bind()

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(bind, "before_cursor_execute", count)
    try:
        # 1 台だけ・naa. のデバイス・ha-failover は、クラスタでまとまらない。
        relations = await read_group_relations(session, [
            _det("host-1", 0, vc=vid), _det("host-1", 3, vc=vid),
            _det("host-2", 0, vc=vid, pattern=PDL, device="naa.1"), _det("host-3", 0, vc=vid, pattern=PDL, device="naa.1"),
            _det("domain-c1", 0, vc=vid, pattern=PATTERNS["ha-failover"]),
            _det("domain-c2", 0, vc=vid, pattern=PATTERNS["ha-failover"]),
        ])
    finally:
        event.remove(bind, "before_cursor_execute", count)
    # naa. の 2 台は、対応の表のジョブの状態だけを読む（PR G。ジョブが無いので対応は読まない）。関係は読まない。
    assert len(statements) == 1 and "inventory_storage_sync_states" in statements[0]
    assert relations.clusters == {}


async def _datastores(session: AsyncSession, vid: uuid.UUID, hosts: dict[str, list[str]]) -> None:
    names = {ds for stores in hosts.values() for ds in stores}
    for ds in sorted(names):
        await _object(session, vid, ds, "Datastore", f"name-{ds}")
    for host, stores in hosts.items():
        await _relation(session, vid, "host_cluster", host, "domain-c1")
        for ds in stores:
            await _relation(session, vid, "host_datastore", host, ds)


@pytest.mark.asyncio
async def test_candidate_datastore_names_fall_back_to_moid_and_sort_case_insensitively(session):
    vid = await _vcenter(session)
    await _observations(session, vid, [-120])
    for moid, name in (("ds-1", "beta"), ("ds-2", "Alpha"), ("ds-3", "")):
        await _object(session, vid, moid, "Datastore", name)
    for host in ("host-1", "host-2"):
        await _relation(session, vid, "host_cluster", host, "domain-c1")
        for ds in ("ds-1", "ds-2", "ds-3"):
            await _relation(session, vid, "host_datastore", host, ds)
    detections = [_det(h, 0, vc=vid, pattern=PDL, device="mpx.a") for h in ("host-1", "host-2")]
    relations = await read_group_relations(session, detections)
    [group] = _groups(group_detections(detections, relations.clusters))
    candidates = await read_candidate_datastores(session, [group])
    # 空の名前は moid を出す（影響範囲の nullif(name, '') と同じ）。並びは大小文字を無視した名前の順。
    assert candidates[group.group_id].items == (("ds-2", "Alpha"), ("ds-1", "beta"), ("ds-3", "ds-3"))


@pytest.mark.asyncio
async def test_candidate_datastores_are_named_up_to_three(session):
    vid = await _vcenter(session)
    await _observations(session, vid, [-120])
    await _datastores(session, vid, {
        "host-1": ["ds-a", "ds-b", "ds-c", "ds-x"], "host-2": ["ds-a", "ds-b", "ds-c", "ds-y"], "host-3": ["ds-c", "ds-b", "ds-a"],
    })
    # host-3 が障害の前に外した ds-gone は数えない（first_utc の時点の関係を使う）。
    await _relation(session, vid, "host_datastore", "host-3", "ds-gone", end=-1)
    detections = [_det(h, i, vc=vid, pattern=PDL, device="mpx.vmhba1:C0:T0:L0") for i, h in enumerate(("host-1", "host-2", "host-3"))]
    relations = await read_group_relations(session, detections)
    [group] = _groups(group_detections(detections, relations.clusters))
    candidates = await read_candidate_datastores(session, [group])
    assert candidates[group.group_id] == CandidateDatastores(
        total=3, items=(("ds-a", "name-ds-a"), ("ds-b", "name-ds-b"), ("ds-c", "name-ds-c")),
    )


@pytest.mark.asyncio
async def test_candidate_datastores_are_counted_from_four(session):
    vid = await _vcenter(session)
    await _observations(session, vid, [-120])
    shared = ["ds-a", "ds-b", "ds-c", "ds-d"]
    await _datastores(session, vid, {"host-1": shared, "host-2": [*shared, "ds-e"]})
    detections = [_det(h, 0, vc=vid, pattern=PATTERNS["apd-timeout"]) for h in ("host-1", "host-2")]
    relations = await read_group_relations(session, detections)
    [group] = _groups(group_detections(detections, relations.clusters))
    assert (await read_candidate_datastores(session, [group]))[group.group_id] == CandidateDatastores(total=4, items=())


@pytest.mark.asyncio
async def test_candidate_datastores_only_for_storage_groups_by_cluster(session):
    vid = await _vcenter(session)
    await _observations(session, vid, [-120])
    await _datastores(session, vid, {"host-1": ["ds-a"], "host-2": ["ds-a"]})
    flapping = [_det(h, 0, vc=vid) for h in ("host-1", "host-2")]
    by_device = [_det(h, 0, vc=vid, pattern=PDL, device="naa.1") for h in ("host-1", "host-2")]
    relations = await read_group_relations(session, [*flapping, *by_device])
    groups = _groups(group_detections([*flapping, *by_device], relations.clusters))
    assert sorted(g.scope.kind for g in groups) == ["cluster", "device"]

    statements: list[str] = []
    bind = session.sync_session.get_bind()

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(bind, "before_cursor_execute", count)
    try:
        candidates = await read_candidate_datastores(session, groups)
    finally:
        event.remove(bind, "before_cursor_execute", count)
    # 切断のまとまり（ストレージでない）と、デバイスのまとまりには出さず、host_datastore も読まない。
    assert candidates == {}
    assert statements == []


async def _seed_scale(session: AsyncSession, vid: uuid.UUID, hosts: int, datastores: int) -> list[str]:
    names = [f"host-{i:04}" for i in range(hosts)]
    await session.execute(insert(InventoryObject), [
        {"vcenter_id": vid, "moid": f"domain-c{i}", "entity_type": "ClusterComputeResource", "name": f"cl{i:02}",
         "first_seen_at": _at(-600)}
        for i in range(hosts // 16)
    ] + [
        {"vcenter_id": vid, "moid": f"ds-{i:03}", "entity_type": "Datastore", "name": f"datastore-{i:03}",
         "first_seen_at": _at(-600)}
        for i in range(datastores)
    ])
    rows = []
    for i, host in enumerate(names):
        rows.append({"vcenter_id": vid, "kind": "host_cluster", "child_moid": host,
                     "parent_moid": f"domain-c{i // 16}", "valid_from": _at(-600), "valid_to": None})
        rows.extend(
            {"vcenter_id": vid, "kind": "host_datastore", "child_moid": host, "parent_moid": f"ds-{d:03}",
             "valid_from": _at(-600), "valid_to": None}
            for d in range(datastores)
        )
    await session.execute(insert(InventoryRelation), rows)
    await session.execute(insert(InventorySyncRun), [
        {"vcenter_id": vid, "observed_at": _at(m)} for m in range(-600, 240, 10)
    ])
    await session.flush()
    return names


@pytest.mark.asyncio
async def test_query_count_does_not_grow_with_detections_and_hosts(session, capsys):
    """数百の検知・数百のホストでも、問い合わせの数は一定（vCenter ごとに一定の数）。時間は計測して出す。"""
    vid = await _vcenter(session, first_success=_at(-600))
    hosts = await _seed_scale(session, vid, hosts=320, datastores=40)
    bind = session.sync_session.get_bind()

    async def measure(detections):
        statements: list[str] = []

        def count(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(bind, "before_cursor_execute", count)
        started = time.perf_counter()
        try:
            relations = await read_group_relations(session, detections)
            groups = _groups(group_detections(detections, relations.clusters))
            for group in groups:
                relations_observation(group, relations, STALE_AFTER)
            candidates = await read_candidate_datastores(session, groups)
        finally:
            event.remove(bind, "before_cursor_execute", count)
        return len(statements), time.perf_counter() - started, groups, candidates

    small = [_det(h, i % 3, vc=vid, pattern=PDL, device="mpx.a") for i, h in enumerate(hosts[:10])]
    # 320 台のホストで、切断の繰り返し（2 回ずつ）と mpx. の PDL。合わせて 960 件の検知。
    large = [
        _det(h, (i % 4) + offset, vc=vid)
        for i, h in enumerate(hosts) for offset in (0, 200)
    ] + [_det(h, i % 3, vc=vid, pattern=PDL, device="mpx.a") for i, h in enumerate(hosts)]

    small_count, small_seconds, small_groups, _ = await measure(small)
    large_count, large_seconds, large_groups, candidates = await measure(large)
    assert small_count == large_count
    assert len(small_groups) == 1
    # 20 クラスタ × （切断 2 つの時間帯 + PDL）= 60 まとまり。候補はストレージの 20 まとまりだけ（40 件なので件数のみ）。
    assert len(large_groups) == 60
    assert len(candidates) == 20
    assert {c.total for c in candidates.values()} == {40}
    assert all(c.items == () for c in candidates.values())
    with capsys.disabled():
        dialect = bind.dialect.name
        print(
            f"\n[{dialect}] group relations: small 10 detections -> {small_count} statements {small_seconds * 1000:.1f} ms;"
            f" large {len(large)} detections / {len(hosts)} hosts / 40 datastores -> {large_count} statements"
            f" {large_seconds * 1000:.1f} ms"
        )


# --- PR G: データストアと LUN の対応の表で、共有かローカルかを決める ----------------------------------

# 読み取りの「いま」。対応の保持期間（既定 30 日）の始まりより後に検知があるよう、T0 の近くに置く。
NOW = _at(60)


async def _mapping(
    session: AsyncSession, vid: uuid.UUID, *, first_success: datetime | None = _at(-120),
    last_success: datetime | None = None,
) -> None:
    session.add(InventoryStorageSyncState(
        vcenter_id=vid, mapping_first_success_at=first_success,
        mapping_last_success_at=last_success if last_success is not None else first_success,
    ))
    await session.flush()


async def _lun(
    session: AsyncSession, vid: uuid.UUID, element: str, datastore: str, name: str | None = None,
    start: float = -120, end: float | None = None,
) -> None:
    session.add(InventoryDatastoreDevice(
        vcenter_id=vid, datastore_moid=datastore, datastore_name=name, device_element=element,
        disk_name=element.rsplit("/", 1)[-1], valid_from=_at(start), valid_to=None if end is None else _at(end),
        observed_at=_at(start),
    ))
    await session.flush()


def _pdl(host: str, minute: float, vid: uuid.UUID, device: str = "naa.600a") -> PatternDetection:
    return _det(host, minute, vc=vid, pattern=PDL, device=device)


async def _read(session: AsyncSession, detections, *, with_datastores: bool = True, now: datetime = NOW):
    return await read_group_relations(session, detections, with_datastores=with_datastores, now=now)


@pytest.mark.asyncio
async def test_device_recorded_with_the_host_is_local_and_groups_by_cluster(session):
    """ホストで修飾した要素に当たったデバイスはローカル。デバイスでまとめず、同じクラスタでまとめる。"""
    vid = await _vcenter(session)
    await _mapping(session, vid)
    await _observations(session, vid, [-120])
    for host in ("host-1", "host-2"):
        await _relation(session, vid, "host_cluster", host, "domain-c1")
        await _lun(session, vid, f"{host}/naa.600a", f"datastore-{host}", f"local-{host}")
    members = [_pdl("host-1", 0, vid, "NAA.600A"), _pdl("host-2", 1, vid)]
    relations = await _read(session, members)
    assert relations.local_devices == {device_key(m) for m in members}
    [group] = _groups(group_detections(members, relations.clusters, relations.local_devices))
    assert (group.scope.kind, group.scope.value) == ("cluster", "domain-c1")
    # ローカルのデータストアの名前は、まとまりに添えない。
    assert device_datastores(group, relations) is None


@pytest.mark.asyncio
async def test_shared_device_keeps_the_device_group_and_names_its_datastores(session):
    vid = await _vcenter(session)
    await _mapping(session, vid, last_success=_at(0))
    await _object(session, vid, "datastore-2", "Datastore", "Shared-B")
    await _lun(session, vid, "naa.600a", "datastore-1", "shared-a")
    # 名前の無い行は、インベントリの名前、それも無ければ moid。
    await _lun(session, vid, "naa.600a", "datastore-2")
    await _lun(session, vid, "naa.600a", "datastore-3", "")
    # 検知より前に閉じた行は、その時点の対応ではない。
    await _lun(session, vid, "naa.600a", "datastore-old", "old", start=-120, end=-60)
    members = [_pdl("host-1", 0, vid), _pdl("host-2", 1, vid)]
    relations = await _read(session, members)
    assert relations.local_devices == set()
    [group] = _groups(group_detections(members, relations.clusters, relations.local_devices))
    assert (group.scope.kind, group.scope.value) == ("device", "naa.600a")
    assert device_datastores(group, relations) == DeviceDatastores(
        total=3, items=(("datastore-3", "datastore-3"), ("datastore-1", "shared-a"), ("datastore-2", "Shared-B")),
        stale=False,
    )


@pytest.mark.asyncio
async def test_names_are_read_only_when_asked(session):
    """名前は画面（タイムライン）のときだけ読む。既定（通知・概要）では分類だけで、名前は結果に無い。"""
    vid = await _vcenter(session)
    await _mapping(session, vid)
    await _lun(session, vid, "naa.600a", "datastore-1", "shared-a")
    await _lun(session, vid, "host-3/naa.600b", "datastore-9", "local-9")
    members = [_pdl("host-1", 0, vid), _pdl("host-2", 1, vid), _pdl("host-3", 0, vid, "naa.600b"),
               _pdl("host-4", 1, vid, "naa.600b")]
    statements: list[str] = []
    bind = session.sync_session.get_bind()

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(bind, "before_cursor_execute", count)
    try:
        relations = await read_group_relations(session, members, now=NOW)
    finally:
        event.remove(bind, "before_cursor_execute", count)
    assert relations.local_devices == {device_key(members[2])}
    assert relations.device_datastores == {}
    assert not any("datastore_name" in s or "inventory_objects" in s for s in statements if "datastore_devices" in s)


@pytest.mark.asyncio
async def test_device_datastores_say_stale_when_the_mapping_job_had_stopped(session):
    """メンバーの first_utc が、対応のジョブの最後の成功＋間隔の 2 倍より後なら stale（PDL の照会と同じ判定）。"""
    vid = await _vcenter(session)
    # 最後の成功は -180 分。間隔の既定は 3600 秒なので、-60 分より後は stale。
    await _mapping(session, vid, first_success=_at(-200), last_success=_at(-180))
    await _lun(session, vid, "naa.600a", "datastore-1", "shared-a", start=-200)
    fresh = [_pdl("host-1", -70, vid), _pdl("host-2", -69, vid)]
    late = [_pdl("host-1", 0, vid, "naa.600a:1"), _pdl("host-2", 1, vid, "naa.600a:1")]
    for members, stale in ((fresh, False), (late, True)):
        relations = await _read(session, members)
        [group] = _groups(group_detections(members, relations.clusters, relations.local_devices))
        found = device_datastores(group, relations)
        assert found is not None and found.stale is stale


@pytest.mark.asyncio
async def test_device_datastores_are_named_up_to_ten(session):
    vid = await _vcenter(session)
    await _mapping(session, vid)
    for i in range(12):
        await _lun(session, vid, "naa.600a", f"datastore-{i:02}", f"ds{i:02}")
    members = [_pdl("host-1", 0, vid), _pdl("host-2", 1, vid)]
    relations = await _read(session, members)
    [group] = _groups(group_detections(members, relations.clusters, relations.local_devices))
    names = device_datastores(group, relations)
    assert names is not None and names.total == 12
    assert [name for _, name in names.items] == [f"ds{i:02}" for i in range(10)]


@pytest.mark.asyncio
async def test_device_matching_both_forms_or_no_record_keeps_the_prefix_rule(session):
    """両方の要素に当たる（2.2 の規則では起きない）・記録が無い・記録の始まりより前は、接頭辞の規則のまま。"""
    vid = await _vcenter(session)
    await _mapping(session, vid, first_success=_at(-30))
    await _lun(session, vid, "naa.600a", "datastore-1", "shared", start=-120)
    await _lun(session, vid, "host-1/naa.600a", "datastore-9", "local", start=-120)
    await _lun(session, vid, "host-3/naa.600b", "datastore-8", "local", start=-120)
    both = _pdl("host-1", 0, vid)
    unknown = _pdl("host-2", 1, vid, "naa.600c")
    before = _pdl("host-3", -40, vid, "naa.600b")
    shared = _pdl("host-4", 0, vid)
    relations = await _read(session, [both, unknown, before, shared])
    assert relations.local_devices == set()
    assert relations.device_datastores == {device_key(shared): (("datastore-1", "shared"),)}


@pytest.mark.asyncio
async def test_record_start_also_follows_the_mapping_retention(session):
    """記録の始まりは、ジョブの最初の成功と、対応の保持期間の始まりの遅いほう（PDL の照会と同じ）。"""
    vid = await _vcenter(session)
    await _mapping(session, vid, first_success=_at(-60 * 24 * 90))
    await _lun(session, vid, "host-1/naa.600a", "datastore-9", "local", start=-60 * 24 * 90)
    members = [_pdl("host-1", 0, vid), _pdl("host-2", 1, vid)]
    assert (await _read(session, members)).local_devices == {device_key(members[0])}
    # 「いま」が 31 日後なら、保持期間（既定 30 日）より前の検知の対応は分からない。
    later = await _read(session, members, now=_at(60 * 24 * 31))
    assert later.local_devices == set()
    assert group_relations._mapping_recorded_since(_at(-5), require_settings(), _at(60 * 24 * 31)) == storage_mapping.mapping_recorded_since(
        _at(-5), require_settings(), _at(60 * 24 * 31),
    )


@pytest.mark.asyncio
async def test_boundaries_of_the_open_rows_and_the_record_start(session):
    """valid_from が first_utc ちょうどなら開いている、valid_to が first_utc ちょうどなら閉じている。
    記録の始まりちょうどの検知は記録の内。"""
    vid = await _vcenter(session)
    await _mapping(session, vid, first_success=_at(-10))
    await _lun(session, vid, "host-1/naa.600a", "datastore-1", "opens", start=0)
    await _lun(session, vid, "host-2/naa.600a", "datastore-2", "closes", start=-120, end=0)
    await _lun(session, vid, "host-3/naa.600z", "datastore-3", "local", start=-120)
    # host-3 は記録の始まりちょうど。期間の下端が first_utc より前に広がるので、閉じた行を外すのは
    # 問い合わせの条件ではなく時点の判定になる。
    members = [_pdl("host-1", 0, vid), _pdl("host-2", 0, vid), _pdl("host-3", -10, vid, "naa.600z")]
    relations = await _read(session, members)
    assert relations.local_devices == {device_key(members[0]), device_key(members[2])}


@pytest.mark.asyncio
async def test_rows_of_another_vcenter_and_partition_numbers(session):
    """別の vCenter の同じ要素は使わない。区画の番号つきの ID（naa.x:1）は、番号を外した要素で引く。"""
    vid = await _vcenter(session)
    other = await _vcenter(session)
    await _mapping(session, vid)
    await _mapping(session, other)
    await _lun(session, other, "host-1/naa.600a", "datastore-1", "elsewhere")
    await _lun(session, vid, "host-3/naa.600b", "datastore-3", "local")
    members = [_pdl("host-1", 0, vid), _pdl("host-2", 1, vid), _pdl("host-3", 0, vid, "naa.600b:1"),
               _pdl("host-4", 1, vid, "naa.600b")]
    relations = await _read(session, members)
    assert relations.local_devices == {device_key(members[2])}


@pytest.mark.asyncio
async def test_many_elements_are_read_in_chunks(session):
    """要素は 500 件ずつに分けて引く（SQLite・asyncpg の引数の上限）。上限を超える数でも全部を分類する。"""
    vid = await _vcenter(session)
    await _mapping(session, vid)
    hosts = [f"host-{i}" for i in range(700)]
    session.add_all(
        InventoryDatastoreDevice(
            vcenter_id=vid, datastore_moid=f"datastore-{i}", datastore_name=f"local-{i}",
            device_element=f"{host}/naa.600a", disk_name="naa.600a", valid_from=_at(-120), observed_at=_at(-120),
        )
        for i, host in enumerate(hosts)
    )
    await session.flush()
    statements: list[str] = []
    bind = session.sync_session.get_bind()

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    members = [_pdl(host, i % 3, vid) for i, host in enumerate(hosts)]
    event.listen(bind, "before_cursor_execute", count)
    try:
        relations = await _read(session, members)
    finally:
        event.remove(bind, "before_cursor_execute", count)
    assert len(relations.local_devices) == 700
    # 要素は 701 件（修飾なし 1 件と、ホストごとの 700 件）なので、2 回に分ける。
    reads = [s for s in statements if "inventory_datastore_devices" in s]
    assert len(reads) == 2
    assert all(s.count("?") + s.count("$") <= 520 for s in reads)


@pytest.mark.asyncio
async def test_single_host_storage_detections_do_not_read_the_mapping(session):
    vid = await _vcenter(session)
    await _mapping(session, vid)
    await _lun(session, vid, "host-1/naa.600a", "datastore-9", "local")
    relations = await _read(session, [_pdl("host-1", 0, vid), _pdl("host-1", 30, vid, "naa.600b")])
    assert relations.local_devices == set()


@pytest.mark.asyncio
async def test_no_mapping_job_reads_nothing(session):
    vid = await _vcenter(session)
    await _lun(session, vid, "host-1/naa.600a", "datastore-9", "local")
    relations = await _read(session, [_pdl("host-1", 0, vid), _pdl("host-2", 1, vid)])
    assert relations.local_devices == set()


@pytest.mark.asyncio
async def test_mapping_query_count_does_not_grow_with_detections_and_hosts(session):
    """対応の表の読み取り（PR G）も、検知とホストの数で問い合わせが増えない（状態 1 回・要素 500 件ごとに 1 回）。"""
    vid = await _vcenter(session)
    await _mapping(session, vid)
    hosts = [f"host-{i}" for i in range(200)]
    # 半分のホストはローカル（ホストで修飾した要素）、naa.600a は共有。
    for i, host in enumerate(hosts):
        if i % 2 == 0:
            await _lun(session, vid, f"{host}/naa.6{i:03}", f"datastore-l{i}", f"local-{i}")
    await _lun(session, vid, "naa.600a", "datastore-s", "shared")
    bind = session.sync_session.get_bind()

    async def measure(detections):
        statements: list[str] = []

        def count(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(bind, "before_cursor_execute", count)
        try:
            relations = await _read(session, detections)
        finally:
            event.remove(bind, "before_cursor_execute", count)
        return [s for s in statements if "inventory_datastore_devices" in s or "inventory_storage_sync" in s], relations

    def detections(n):
        return [_pdl(h, i % 3, vid, f"naa.6{i:03}") for i, h in enumerate(hosts[:n])] + [
            _pdl(h, i % 3, vid) for i, h in enumerate(hosts[:n])
        ]

    small, _ = await measure(detections(4))
    large, relations = await measure(detections(200))
    # 要素は 601 件（naa.600a と、ホストごとの 2 つの形）なので、大きいほうは対応を 2 回に分けて読む。
    assert (len(small), len(large)) == (2, 3)
    assert len(relations.local_devices) == 100
    assert len(relations.device_datastores) == 200


@pytest.mark.asyncio
async def test_safe_read_falls_back_when_the_mapping_or_the_relations_fail(session, monkeypatch, caplog):
    """読み取りが例外でも、まとめ方の材料を空にして返す（対応の表 → 接頭辞の規則、関係 → クラスタでまとめない）。
    セッションは壊れず、ログには例外の型の名前だけを出す。"""
    caplog.set_level(logging.WARNING)
    vid = await _vcenter(session)
    await _mapping(session, vid)
    await _observations(session, vid, [-120])
    for host in ("host-1", "host-2"):
        await _relation(session, vid, "host_cluster", host, "domain-c1")
        await _lun(session, vid, f"{host}/naa.600a", f"datastore-{host}", f"local-{host}")
    members = [_pdl("host-1", 0, vid), _pdl("host-2", 1, vid)]

    async def broken(*args, **kwargs):
        # 途中まで書いてから失敗する。セーブポイントまで戻すので、書いたものは残らない。
        await _object(session, vid, "datastore-marker", "Datastore", "marker")
        await session.execute(text("SELECT * FROM no_such_table_secret_value"))

    monkeypatch.setattr(group_relations, "_read_device_mapping", broken)
    relations = await read_group_relations_safely(session, members, context="test", now=NOW)
    # 対応の表が読めないので、接頭辞の規則（naa. は共有）。デバイスでまとまる。
    assert relations.local_devices == set()
    [group] = _groups(group_detections(members, relations.clusters, relations.local_devices))
    assert group.scope.kind == "device"
    assert "secret_value" not in caplog.text
    assert any(name in caplog.text for name in ("OperationalError", "ProgrammingError"))
    marker = await session.execute(text("SELECT count(*) FROM inventory_objects WHERE moid = 'datastore-marker'"))
    assert marker.scalar() == 0
    monkeypatch.undo()

    async def broken_clusters(session, candidates, result):
        # 途中まで埋めてから失敗しても、途中の結果は使わない。
        result.clusters[cluster_key(candidates[0])] = "domain-partial"
        raise RuntimeError("relations secret")

    monkeypatch.setattr(group_relations, "_read_clusters", broken_clusters)
    relations = await read_group_relations_safely(session, members, context="test", now=NOW)
    # 対応の表は読めた（ローカル）が、関係が読めないのでクラスタでまとめない。
    assert relations.local_devices == {device_key(m) for m in members}
    assert relations.clusters == {}
    assert "relations secret" not in caplog.text
    # セッションは使える。
    assert (await session.execute(text("SELECT 1"))).scalar() == 1
