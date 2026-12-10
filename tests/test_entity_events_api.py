"""GET /api/events の対象の絞り込み（``entity_moid``。Issue #553 の対象の詳細画面の PR D）。

SQLite と PostgreSQL の両方で流す（``inventory_session`` の param。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` があるときだけ。
CI の data-postgres が ``-k postgres`` でこのファイルを選ぶ）。
"""
# test_inventory_api の fixture（SQLite と PostgreSQL の両方）を取り込んで使うので、引数の名前が
# import した名前と重なる（F811）。
# ruff: noqa: F811

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from vcenter_event_assistant.db import session_scope
from vcenter_event_assistant.db.models import EventEntity, EventRecord

from test_inventory_api import (  # noqa: F401  (fixture の再利用)
    add_center,
    inventory_client,
    inventory_session,
    inventory_settings,
)

EVENTS = "/api/events"
VIEW = "/api/incident-timeline/view"
T0 = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
FROM = T0
TO = T0 + timedelta(hours=6)


def iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


async def add_event(
    session, vc, at: datetime, *, key: int, primary: tuple[str, str] | None,
    related: list[tuple[str, str]] = (),  # type: ignore[assignment]
    score: int = 30, event_type: str = "VmEvent", primary_child: bool = True,
) -> int:
    """主な対象 (moid, 名前) と関連する対象 (moid, 役割) を持つイベントを足して id を返す。"""
    entities = []
    if primary is not None and primary_child:
        entities.append(EventEntity(
            vcenter_id=vc, entity_moid=primary[0], entity_type="HostSystem", entity_name=primary[1],
            role="host", position=0, is_primary=True,
        ))
    for position, (moid, role) in enumerate(related, start=1):
        entities.append(EventEntity(
            vcenter_id=vc, entity_moid=moid, entity_type="HostSystem", entity_name=moid,
            role=role, position=position, is_primary=False,
        ))
    row = EventRecord(
        vcenter_id=vc, occurred_at=at, event_type=event_type, vmware_key=key, notable_score=score,
        message=f"{event_type} {key}",
        entity_moid=primary[0] if primary else None, entity_name=primary[1] if primary else None,
        entity_type="HostSystem" if primary else None, entities=entities,
    )
    session.add(row)
    await session.flush()
    return int(row.id)


async def list_by_moid(client, vc, moid="host-1", **params):
    return await client.get(EVENTS, params={
        "vcenter_id": str(vc), "entity_moid": moid, "from": iso(FROM), "to": iso(TO), "limit": 200, **params,
    })


async def seed(session):
    """境界・関連・別の vCenter・所属の役割・スコア 0 を含む fixture。返す dict は名前 → id。"""
    vc = await add_center(session, "vc-a")
    other = await add_center(session, "vc-b")
    ids = {
        "own": await add_event(session, vc, T0 + timedelta(hours=1), key=1, primary=("host-1", "esx-1")),
        "related": await add_event(
            session, vc, T0 + timedelta(hours=2), key=2, primary=("vm-1", "guest"), related=[("host-1", "host")]
        ),
        # 所属の役割（computeResource）としてだけ含まれる行は一致しない
        "membership": await add_event(
            session, vc, T0 + timedelta(hours=2, minutes=30), key=3, primary=("vm-2", "guest"),
            related=[("host-1", "computeResource")],
        ),
        # 子の表の行が無い古いイベントも、主な対象なら拾う
        "legacy": await add_event(
            session, vc, T0 + timedelta(hours=3), key=4, primary=("host-1", "esx-1"), primary_child=False
        ),
        "from_edge": await add_event(session, vc, FROM, key=5, primary=("host-1", "esx-1")),
        # 終わりの時刻ちょうどは含まない（[from, to)）
        "to_edge": await add_event(session, vc, TO, key=6, primary=("host-1", "esx-1")),
        "zero_score": await add_event(session, vc, T0 + timedelta(hours=4), key=7, primary=("host-1", "esx-1"), score=0),
        "other_vcenter": await add_event(session, other, T0 + timedelta(hours=1), key=8, primary=("host-1", "esx-1")),
        "other_target": await add_event(session, vc, T0 + timedelta(hours=1), key=9, primary=("host-2", "esx-2")),
    }
    return vc, other, ids


async def test_entity_moid_filters_by_primary_and_related_entities_in_half_open_range(inventory_client, inventory_session):
    vc, _other, ids = await seed(inventory_session)
    response = await list_by_moid(inventory_client, vc, min_score=1)
    assert response.status_code == 200, response.text
    body = response.json()
    got = [(item["id"], item["entity_match"]) for item in body["items"]]
    assert got == [
        (ids["legacy"], "primary"),
        (ids["related"], "related"),
        (ids["own"], "primary"),
        (ids["from_edge"], "primary"),
    ]
    assert body["total"] == 4


async def test_entity_moid_list_matches_the_timeline_on_the_same_fixture(inventory_client, inventory_session):
    """詳細画面の一覧と、そこから開くタイムライン（同じ対象・期間・min_score、名前なし）が同じイベントを返す。"""
    vc, _other, ids = await seed(inventory_session)
    listed = (await list_by_moid(inventory_client, vc, min_score=1)).json()["items"]
    view = await inventory_client.post(VIEW, json={
        "from": iso(FROM), "to": iso(TO), "vcenter_id": str(vc), "entity_moid": "host-1", "min_score": 1,
        "sources": ["event"],
    })
    assert view.status_code == 200, view.text
    timeline = {
        int(item["id"].removeprefix("event:")): item["entity_match"]
        for item in view.json()["items"] if item["kind"] == "event"
    }
    assert {item["id"]: item["entity_match"] for item in listed} == timeline
    # 境界ちょうど（occurred_at = to）のイベントは、どちらにも出ない
    assert ids["to_edge"] not in timeline
    assert ids["to_edge"] not in {item["id"] for item in listed}


async def test_entity_moid_requires_vcenter(inventory_client, inventory_session):
    response = await inventory_client.get(EVENTS, params={"entity_moid": "host-1"})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "対象の moid（entity_moid）で絞るときは、vCenter（vcenter_id）も指定してください。"
    for moid in ("", "x" * 257):
        response = await inventory_client.get(EVENTS, params={"vcenter_id": str(uuid4()), "entity_moid": moid})
        assert response.status_code == 422, (moid, response.text)


async def test_without_entity_moid_the_list_keeps_the_inclusive_end_and_no_match_field(inventory_client, inventory_session):
    vc, _other, ids = await seed(inventory_session)
    body = (await inventory_client.get(EVENTS, params={
        "vcenter_id": str(vc), "from": iso(FROM), "to": iso(TO), "limit": 200,
    })).json()
    got = {item["id"] for item in body["items"]}
    # 既存の一覧は終わりを含む（<= to）
    assert ids["to_edge"] in got
    assert {item.get("entity_match") for item in body["items"]} == {None}


# entity_moid を指定しない一覧の行と、1 件の取得・メモの更新・概要の行は、PR D の前と同じ形（entity_match を持たない）
EVENT_ROW_KEYS = {
    "id", "vcenter_id", "occurred_at", "event_type", "message", "severity", "user_name", "entity_name", "entity_type",
    "entity_moid", "notable_score", "notable_tags", "user_comment", "type_guide",
}


async def test_rows_without_entity_moid_keep_the_shape_before_the_match_field(inventory_client, inventory_session):
    vc, _other, ids = await seed(inventory_session)
    await inventory_session.commit()
    body = (await inventory_client.get(EVENTS, params={"vcenter_id": str(vc), "limit": 200})).json()
    assert body["items"]
    assert {frozenset(item) for item in body["items"]} == {frozenset(EVENT_ROW_KEYS)}
    # moid で絞った行だけが entity_match を持つ
    matched = (await list_by_moid(inventory_client, vc)).json()["items"]
    assert {frozenset(item) for item in matched} == {frozenset(EVENT_ROW_KEYS | {"entity_match"})}
    detail = (await inventory_client.get(f"{EVENTS}/{ids['own']}")).json()
    assert "entity_match" not in detail
    patched = await inventory_client.patch(f"{EVENTS}/{ids['own']}", json={"user_comment": "memo"})
    assert patched.status_code == 200, patched.text
    assert set(patched.json()) == EVENT_ROW_KEYS
    # 概要は直近 24 時間だけを数える。T0 は固定の日付なので、いまの時刻に近い行を足す
    await add_event(
        inventory_session, vc, datetime.now(timezone.utc) - timedelta(hours=1), key=30, primary=("host-1", "esx-1")
    )
    await inventory_session.commit()
    dashboard = (await inventory_client.get("/api/dashboard/summary")).json()
    assert dashboard["top_notable_events"]
    assert all("entity_match" not in row for row in dashboard["top_notable_events"])


async def test_same_time_rows_page_in_id_descending_order_without_overlap(inventory_client, inventory_session):
    """同じ時刻の行は id の降順に並び、limit=1 で送っても重ならず抜けない（moid の有無の両方）。

    同じ時刻の行の順は、id の条件が無いと実行計画で変わる。SQLite では、時刻の索引を逆に読む条件（vCenter と期間）だと
    id の条件が無くても降順になるが、スコアだけで絞ると昇順になる（id の条件を外すと ``min_score`` の組で落ちることを
    確かめた）。条件の組をいくつか流し、PostgreSQL の CI（data-postgres）でも流す。
    """
    vc = await add_center(inventory_session, "vc-a")
    at = T0 + timedelta(hours=1)
    expected = []
    for key in (1, 2, 3):
        event_id = await add_event(inventory_session, vc, at, key=key, primary=("host-1", "esx-1"))
        expected.append(event_id)
    expected.sort(reverse=True)
    await inventory_session.commit()
    variants = (
        {"vcenter_id": str(vc), "from": iso(FROM), "to": iso(TO)},
        {"vcenter_id": str(vc), "from": iso(FROM), "to": iso(TO), "entity_moid": "host-1"},
        {},
        {"min_score": 1},
        {"event_type_contains": "VmEvent"},
    )
    for extra in variants:
        pages = []
        for offset in range(3):
            response = await inventory_client.get(EVENTS, params={"limit": 1, "offset": offset, **extra})
            assert response.status_code == 200, response.text
            assert response.json()["total"] == 3
            pages.extend(item["id"] for item in response.json()["items"])
        assert pages == expected, extra


async def test_entity_moid_with_control_characters_is_422(inventory_client, inventory_session):
    vc = await add_center(inventory_session, "vc-a")
    for moid in ("host\x001", "host\x0d1", "host\x7f"):
        response = await inventory_client.get(EVENTS, params={"vcenter_id": str(vc), "entity_moid": moid})
        assert response.status_code == 422, (repr(moid), response.text)


async def test_entity_name_rescues_rows_without_moid_like_the_timeline(inventory_client, inventory_session):
    """``entity``（名前）を moid と一緒に渡すと、moid の無い古い行を名前の完全一致で拾う（タイムラインと同じ。PR #632 の指摘）。

    タイムラインの条件を写したイベント一覧が、タイムラインと同じイベントを出す。名前を渡さないときは今までどおり拾わない。
    """
    vc, _other, ids = await seed(inventory_session)
    no_moid = await add_event(inventory_session, vc, T0 + timedelta(hours=5), key=20, primary=None)
    (await inventory_session.get(EventRecord, no_moid)).entity_name = "ESX-1"
    empty_moid = await add_event(inventory_session, vc, T0 + timedelta(hours=5, minutes=1), key=21, primary=("", "esx-1"))
    other_name = await add_event(inventory_session, vc, T0 + timedelta(hours=5, minutes=2), key=22, primary=None)
    (await inventory_session.get(EventRecord, other_name)).entity_name = "esx-10"
    await inventory_session.flush()

    without_name = {item["id"] for item in (await list_by_moid(inventory_client, vc, min_score=1)).json()["items"]}
    assert no_moid not in without_name and empty_moid not in without_name

    listed = (await list_by_moid(inventory_client, vc, min_score=1, entity="esx-1")).json()
    got = {item["id"]: item["entity_match"] for item in listed["items"]}
    assert got[no_moid] == "primary" and got[empty_moid] == "primary"
    assert other_name not in got
    assert listed["total"] == len(without_name) + 2
    view = await inventory_client.post(VIEW, json={
        "from": iso(FROM), "to": iso(TO), "vcenter_id": str(vc), "entity_moid": "host-1", "entity": "esx-1",
        "min_score": 1, "sources": ["event"],
    })
    assert view.status_code == 200, view.text
    timeline = {
        int(item["id"].removeprefix("event:")): item["entity_match"]
        for item in view.json()["items"] if item["kind"] == "event"
    }
    assert got == timeline


async def test_entity_name_needs_entity_moid(inventory_client, inventory_session):
    """名前（``entity``）は moid の補いだけに使う。名前の部分一致は ``entity_contains``。"""
    vc = await add_center(inventory_session, "vc-a")
    response = await inventory_client.get(EVENTS, params={"vcenter_id": str(vc), "entity": "esx-1"})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "対象の名前（entity）は、対象の moid（entity_moid）と一緒に指定してください。"


async def test_entity_moid_and_name_contains_both_apply(inventory_client, inventory_session):
    vc, _other, ids = await seed(inventory_session)
    body = (await list_by_moid(inventory_client, vc, entity_contains="guest")).json()
    assert [item["id"] for item in body["items"]] == [ids["related"]]


async def test_entity_moid_does_not_cross_vcenters_and_unknown_targets_are_empty(inventory_client, inventory_session):
    vc, other, ids = await seed(inventory_session)
    body = (await list_by_moid(inventory_client, other)).json()
    assert [item["id"] for item in body["items"]] == [ids["other_vcenter"]]
    # 構成の記録に無い対象（削除された対象を含む）でも、残っているイベントを moid で引く
    body = (await list_by_moid(inventory_client, vc, moid="host-2")).json()
    assert [item["id"] for item in body["items"]] == [ids["other_target"]]
    assert (await list_by_moid(inventory_client, vc, moid="host-404")).json() == {"items": [], "total": 0}
    # 登録の無い vCenter は空（一覧の API の既存の挙動に合わせる）
    assert (await list_by_moid(inventory_client, uuid4())).json() == {"items": [], "total": 0}


async def test_entity_moid_requires_login_and_allows_viewer(viewer_client, anon_client):
    params = {"vcenter_id": str(uuid4()), "entity_moid": "host-1", "from": iso(FROM), "to": iso(TO)}
    assert (await anon_client.get(EVENTS, params=params)).status_code == 401
    async with session_scope() as session:
        vc = await add_center(session, "viewer-vc")
        own = await add_event(session, vc, T0 + timedelta(hours=1), key=101, primary=("host-1", "esx-1"))
    response = await viewer_client.get(EVENTS, params={**params, "vcenter_id": str(vc)})
    assert response.status_code == 200, response.text
    assert [(item["id"], item["entity_match"]) for item in response.json()["items"]] == [(own, "primary")]
