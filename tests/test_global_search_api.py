"""ヘッダーの横断検索（GET /api/search）を検証する（Issue #552）。"""

# test_inventory_api の fixture（SQLite と PostgreSQL の両方）を取り込んで使うので、引数の名前が
# import した名前と重なる（F811）。
# ruff: noqa: F811

from datetime import timedelta
from typing import get_args
from uuid import UUID

from vcenter_event_assistant.api.routes.search import SearchableEntityType
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.inventory import InventoryObjectData
from vcenter_event_assistant.db import session_scope
from vcenter_event_assistant.db.models import EventRecord, EventTypeGuide, Incident
from vcenter_event_assistant.services.global_search import SEARCHABLE_ENTITY_TYPES

from test_inventory_api import (  # noqa: F401  (fixture の再利用)
    add_center,
    inventory_client,
    inventory_session,
    inventory_settings,
    observe,
)

SEARCH = "/api/search"
NOW = utcnow().replace(microsecond=0)


async def search(client, q, **params):
    return await client.get(SEARCH, params={"q": q, **params})


def names(group):
    return [item["name"] for item in group["items"]]


async def add_incident(session, title, status="open", *, minutes_ago=0):
    at = NOW - timedelta(minutes=minutes_ago)
    incident = Incident(
        title=title,
        status=status,
        summary="",
        resolved_at=at if status == "resolved" else None,
        created_by="t",
        updated_by="t",
        created_at=at,
        updated_at=at,
    )
    session.add(incident)
    await session.flush()
    return incident.id


async def add_event_type(session, vc, event_type, *, key):
    session.add(EventRecord(vcenter_id=vc, occurred_at=NOW, event_type=event_type, vmware_key=key))
    await session.flush()


# --- 入力の検証・権限 -------------------------------------------------------


async def test_search_validates_query(inventory_client):
    client = inventory_client
    assert (await client.get(SEARCH)).status_code == 422
    for q in ("", "   ", "a", " a ", "　x　"):
        response = await search(client, q)
        assert response.status_code == 422, q
    assert (await search(client, "ab")).status_code == 200
    # 前後の空白を除いて 2 文字以上（間の空白は文字に数える）
    assert (await search(client, " a b ")).status_code == 200
    assert (await search(client, "東京")).status_code == 200
    assert (await search(client, "x" * 100)).status_code == 200
    assert (await search(client, "x" * 101)).status_code == 422
    assert (await search(client, "ab", limit=0)).status_code == 422
    assert (await search(client, "ab", limit=21)).status_code == 422
    assert (await search(client, "ab", limit=20)).status_code == 200


async def test_search_rejects_control_characters(inventory_client):
    """制御文字（NUL ほかの C0 と DEL）を含む語は 422 にする。PostgreSQL は NUL を含む文字列を受け付けず、
    500 になるため。前後の空白を除いたあとの語で調べる（strip は NUL を除かない）。"""
    client = inventory_client
    for q in ("a\x00b", "\x00ab", "ab\x00", "a\tb", "a\nb", "a\x1fb", "a\x7fb"):
        response = await search(client, q)
        assert response.status_code == 422, repr(q)
    # 前後の空白（タブ・改行を含む）は除いてから数えるので通す
    assert (await search(client, "\tab\n")).status_code == 200


async def test_search_works_when_auth_disabled(inventory_client, inventory_settings):
    """認証が無効なら、ログインなしで 200 を返す。"""
    assert inventory_settings.auth_enabled is False
    response = await search(inventory_client, "ab")
    assert response.status_code == 200
    assert response.json()["query"] == "ab"


async def test_search_response_shape_when_empty(inventory_client):
    body = (await search(inventory_client, "  nothing  ")).json()
    assert body == {
        "query": "nothing",
        "entities": {"items": [], "total": 0},
        "event_types": {"items": [], "total": 0},
        "incidents": {"items": [], "total": 0},
    }


async def test_search_requires_login(anon_client):
    assert (await search(anon_client, "db")).status_code == 401


async def _seed_for_roles():
    async with session_scope() as session:
        vc = await add_center(session, "vc-roles")
        await observe(
            session, vc, NOW - timedelta(minutes=5),
            {"vm-1": InventoryObjectData("VirtualMachine", "role-db-01")}, set(),
        )
        session.add(EventTypeGuide(event_type="RoleDbEvent", general_meaning="role 用の説明"))
        await add_event_type(session, vc, "RoleDbObservedEvent", key=1)
        open_id = await add_incident(session, "role-db の遅延")
        resolved_id = await add_incident(session, "role-db の停止", "resolved", minutes_ago=10)
    return vc, open_id, resolved_id


async def test_viewer_sees_only_what_viewer_apis_return(viewer_client, client):
    """viewer の結果は admin と同じで、どの項目も viewer が既存の API で読めるもの（Issue #552 の受け入れ条件）。"""
    vc, open_id, resolved_id = await _seed_for_roles()
    viewer = await search(viewer_client, "role-db")
    admin = await search(client, "role-db")
    assert viewer.status_code == admin.status_code == 200
    assert viewer.json() == admin.json()

    body = (await search(viewer_client, "roledb")).json()
    assert [t["event_type"] for t in body["event_types"]["items"]] == ["RoleDbEvent", "RoleDbObservedEvent"]

    body = viewer.json()
    assert [(e["moid"], e["vcenter_name"]) for e in body["entities"]["items"]] == [("vm-1", "vc-roles")]
    # インシデントは一覧の既定（未解決だけ）に合わせず、viewer が読める全状態を返す
    assert {i["id"] for i in body["incidents"]["items"]} == {str(open_id), str(resolved_id)}

    # 返した対象・インシデント・種別は、viewer が既存の API で読める
    for entity in body["entities"]["items"]:
        detail = await viewer_client.get(
            "/api/entities/summary",
            params={"vcenter_id": entity["vcenter_id"], "entity_moid": entity["moid"]},
        )
        assert detail.status_code == 200
        assert detail.json()["target"]["name"] == entity["name"]
    for incident in body["incidents"]["items"]:
        detail = await viewer_client.get(f"/api/incidents/{incident['id']}")
        assert detail.status_code == 200
        assert (detail.json()["title"], detail.json()["status"]) == (incident["title"], incident["status"])
    guides = {g["event_type"] for g in (await viewer_client.get("/api/event-type-guides")).json()}
    seen = set((await viewer_client.get("/api/events/event-types")).json()["event_types"])
    types = (await search(viewer_client, "roledb")).json()["event_types"]["items"]
    assert all(t["event_type"] in guides | seen for t in types)
    # 項目は開く先を作る値だけ（要約・担当者・作成者などは返さない）
    assert set(body["incidents"]["items"][0]) == {"id", "title", "status", "updated_at"}
    assert set(body["entities"]["items"][0]) == {
        "vcenter_id", "vcenter_name", "moid", "entity_type", "name", "removed_at",
    }
    assert set(types[0]) == {"event_type", "description"}
    assert UUID(body["entities"]["items"][0]["vcenter_id"]) == vc


async def test_operator_also_reads_search(operator_client):
    assert (await search(operator_client, "db")).status_code == 200


# --- 対象（インベントリ） -----------------------------------------------------


async def test_entities_same_name_across_vcenters(inventory_client, inventory_session):
    """同じ名前の対象が複数の vCenter にあるとき、vCenter の名前で見分けられる（受け入れ条件）。"""
    session = inventory_session
    b = await add_center(session, "vc-b")
    a = await add_center(session, "vc-a")
    for vc in (a, b):
        await observe(
            session, vc, NOW - timedelta(minutes=5),
            {"vm-42": InventoryObjectData("VirtualMachine", "db-01")}, set(),
        )
    body = (await search(inventory_client, "db-01")).json()
    items = body["entities"]["items"]
    assert [(e["name"], e["vcenter_name"], e["vcenter_id"]) for e in items] == [
        ("db-01", "vc-a", str(a)),
        ("db-01", "vc-b", str(b)),
    ]
    assert body["entities"]["total"] == 2
    assert all(e["moid"] == "vm-42" and e["entity_type"] == "VirtualMachine" for e in items)


async def test_entities_match_moid_exactly(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session, "vc")
    await observe(
        session, vc, NOW - timedelta(minutes=5),
        {
            "host-10": InventoryObjectData("HostSystem", "esx-a.example"),
            "host-101": InventoryObjectData("HostSystem", "esx-b.example"),
            "host-1": InventoryObjectData("HostSystem", "esx-c.example"),
        },
        set(),
    )
    body = (await search(inventory_client, "HOST-10")).json()
    assert [(e["moid"], e["name"]) for e in body["entities"]["items"]] == [("host-10", "esx-a.example")]
    # moid は完全一致だけ（「host-1」で host-10 や host-101 は出さない）
    body = (await search(inventory_client, "host-1")).json()
    assert [e["moid"] for e in body["entities"]["items"]] == ["host-1"]


async def test_entities_rank_exact_prefix_contains_then_name(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session, "vc")
    objects = {
        "vm-1": InventoryObjectData("VirtualMachine", "web-db"),
        "vm-2": InventoryObjectData("VirtualMachine", "db-02"),
        "vm-3": InventoryObjectData("VirtualMachine", "DB"),
        "vm-4": InventoryObjectData("VirtualMachine", "db-01"),
        "vm-5": InventoryObjectData("VirtualMachine", "app-db"),
        "ds-1": InventoryObjectData("Datastore", "Db-store"),
        "c-1": InventoryObjectData("ClusterComputeResource", "cluster-db"),
        "n-1": InventoryObjectData("DistributedVirtualPortgroup", "pg-db"),
    }
    await observe(session, vc, NOW - timedelta(minutes=5), objects, set())
    body = (await search(inventory_client, "db")).json()
    # 完全一致 → 前方一致 → 部分一致。同じ順位は名前（大文字と小文字を区別しない）
    assert names(body["entities"]) == [
        "DB", "db-01", "db-02", "Db-store", "app-db", "cluster-db", "pg-db", "web-db",
    ]
    limited = (await search(inventory_client, "db", limit=3)).json()["entities"]
    assert names(limited) == ["DB", "db-01", "db-02"]
    assert limited["total"] == 8


async def test_entities_narrowed_by_entity_types(inventory_client, inventory_session):
    """entity_types を渡すと、対象をその種類だけから探し、上限と total もその種類で数える（Issue #554）。
    種別とインシデントは変えない。"""
    session = inventory_session
    vc = await add_center(session, "vc")
    objects = {f"ds-{i}": InventoryObjectData("Datastore", f"db-store-{i}") for i in range(10)}
    objects |= {
        "host-1": InventoryObjectData("HostSystem", "esx-db"),
        "vm-1": InventoryObjectData("VirtualMachine", "web-db"),
    }
    await observe(session, vc, NOW - timedelta(minutes=5), objects, set())
    session.add(EventTypeGuide(event_type="DbEvent", general_meaning="db の説明"))
    await session.flush()

    # 種類を絞らないと、上位 8 件がデータストアで埋まる
    plain = (await search(inventory_client, "db")).json()
    assert {e["entity_type"] for e in plain["entities"]["items"]} == {"Datastore"}
    assert plain["entities"]["total"] == 12

    narrowed = (
        await search(inventory_client, "db", entity_types=["HostSystem", "VirtualMachine"])
    ).json()
    assert [(e["entity_type"], e["name"]) for e in narrowed["entities"]["items"]] == [
        ("HostSystem", "esx-db"),
        ("VirtualMachine", "web-db"),
    ]
    assert narrowed["entities"]["total"] == 2
    assert narrowed["event_types"] == plain["event_types"]
    assert narrowed["incidents"] == plain["incidents"]

    one = (await search(inventory_client, "db", entity_types="Datastore", limit=3)).json()["entities"]
    assert [e["entity_type"] for e in one["items"]] == ["Datastore"] * 3
    assert one["total"] == 10


def test_entity_types_parameter_matches_searchable_types():
    assert set(get_args(SearchableEntityType)) == set(SEARCHABLE_ENTITY_TYPES)


async def test_entity_types_rejects_unknown_types(inventory_client):
    """検索できる 7 つの種類のほか（フォルダなど）と空の値は 422。"""
    for value in ("Folder", "", "virtualmachine"):
        response = await search(inventory_client, "db", entity_types=value)
        assert response.status_code == 422, value


async def test_entities_case_insensitive_and_japanese(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session, "vc")
    await observe(
        session, vc, NOW - timedelta(minutes=5),
        {
            "vm-1": InventoryObjectData("VirtualMachine", "Payroll-DB"),
            "ds-1": InventoryObjectData("Datastore", "共有データストア1"),
        },
        set(),
    )
    assert names((await search(inventory_client, "PAYROLL-db")).json()["entities"]) == ["Payroll-DB"]
    assert names((await search(inventory_client, "データ")).json()["entities"]) == ["共有データストア1"]


async def test_entities_escape_like_metachars(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session, "vc")
    await observe(
        session, vc, NOW - timedelta(minutes=5),
        {
            "vm-1": InventoryObjectData("VirtualMachine", "100%_disk"),
            "vm-2": InventoryObjectData("VirtualMachine", "100xxdisk"),
            "vm-3": InventoryObjectData("VirtualMachine", r"back\slash"),
            "vm-4": InventoryObjectData("VirtualMachine", "backXslash"),
        },
        set(),
    )
    assert names((await search(inventory_client, "0%_d")).json()["entities"]) == ["100%_disk"]
    assert names((await search(inventory_client, "%_")).json()["entities"]) == ["100%_disk"]
    assert names((await search(inventory_client, "k\\s")).json()["entities"]) == [r"back\slash"]
    assert names((await search(inventory_client, "__")).json()["entities"]) == []


async def test_entities_removed_are_marked_and_listed_after_current(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session, "vc")
    before = NOW - timedelta(hours=1)
    recent = NOW - timedelta(minutes=5)
    await observe(
        session, vc, before,
        {
            "vm-1": InventoryObjectData("VirtualMachine", "db-a"),
            "vm-2": InventoryObjectData("VirtualMachine", "db-b"),
        },
        set(),
    )
    await observe(session, vc, recent, {"vm-2": InventoryObjectData("VirtualMachine", "db-b")}, set())
    items = (await search(inventory_client, "db-")).json()["entities"]["items"]
    assert [(e["name"], e["removed_at"] is not None) for e in items] == [("db-b", False), ("db-a", True)]


async def test_entities_only_supported_kinds(inventory_client, inventory_session):
    """詳細画面とタイムラインの対象になる 7 つの種類だけを返す（フォルダなどは出さない）。"""
    session = inventory_session
    vc = await add_center(session, "vc")
    await observe(
        session, vc, NOW - timedelta(minutes=5),
        {
            "group-d1": InventoryObjectData("Folder", "kind-folder"),
            "vm-1": InventoryObjectData("VirtualMachine", "kind-vm"),
            "host-1": InventoryObjectData("HostSystem", "kind-host"),
            "ds-1": InventoryObjectData("Datastore", "kind-ds"),
            "n-1": InventoryObjectData("Network", "kind-net"),
            "n-3": InventoryObjectData("OpaqueNetwork", "kind-opaque"),
        },
        set(),
    )
    assert names((await search(inventory_client, "kind-")).json()["entities"]) == [
        "kind-ds", "kind-host", "kind-net", "kind-opaque", "kind-vm",
    ]


async def test_entities_empty_name_falls_back_to_moid(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session, "vc")
    await observe(
        session, vc, NOW - timedelta(minutes=5), {"vm-77": InventoryObjectData("VirtualMachine", None)}, set(),
    )
    items = (await search(inventory_client, "vm-77")).json()["entities"]["items"]
    assert [(e["moid"], e["name"]) for e in items] == [("vm-77", "vm-77")]


# --- イベント種別 -------------------------------------------------------------


async def test_event_types_from_guides_and_events(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session, "vc")
    session.add_all([
        EventTypeGuide(event_type="HostConnectionLostEvent", general_meaning="ホストとの接続が切れた"),
        EventTypeGuide(event_type="VmPoweredOffEvent", general_meaning="VM の電源が切れた"),
        EventTypeGuide(event_type="UnrelatedEvent", general_meaning=None),
    ])
    await session.flush()
    await add_event_type(session, vc, "HostConnectedEvent", key=1)
    await add_event_type(session, vc, "HostConnectionLostEvent", key=2)
    await add_event_type(session, vc, "HostConnectionLostEvent", key=3)

    body = (await search(inventory_client, "hostconnect")).json()["event_types"]
    # 種別の名前の前方一致が説明の一致より先。同じ順位は名前。ガイドと保存済みのイベントで重ねない
    assert body["items"] == [
        {"event_type": "HostConnectedEvent", "description": None},
        {"event_type": "HostConnectionLostEvent", "description": "ホストとの接続が切れた"},
    ]
    assert body["total"] == 2

    by_description = (await search(inventory_client, "電源")).json()["event_types"]["items"]
    assert by_description == [{"event_type": "VmPoweredOffEvent", "description": "VM の電源が切れた"}]

    # 種別の名前の一致（完全 → 前方 → 部分）→ 説明だけの一致
    session.add(EventTypeGuide(event_type="ApdEvent", general_meaning="vmpoweredoffevent に似た説明"))
    await session.flush()
    ranked = (await search(inventory_client, "VmPoweredOffEvent")).json()["event_types"]["items"]
    assert [t["event_type"] for t in ranked] == ["VmPoweredOffEvent", "ApdEvent"]

    limited = (await search(inventory_client, "event", limit=2)).json()["event_types"]
    assert len(limited["items"]) == 2
    assert limited["total"] == 5


async def test_event_types_escape_and_case(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session, "vc")
    await add_event_type(session, vc, "Custom_100%Event", key=1)
    await add_event_type(session, vc, "CustomX100YEvent", key=2)
    assert [t["event_type"] for t in (await search(inventory_client, "_100%")).json()["event_types"]["items"]] == [
        "Custom_100%Event"
    ]
    assert [t["event_type"] for t in (await search(inventory_client, "CUSTOMX")).json()["event_types"]["items"]] == [
        "CustomX100YEvent"
    ]
    # バックスラッシュも文字どおりに扱う
    await add_event_type(session, vc, r"Back\SlashEvent", key=3)
    await add_event_type(session, vc, "BackXSlashEvent", key=4)
    assert [t["event_type"] for t in (await search(inventory_client, "k\\s")).json()["event_types"]["items"]] == [
        r"Back\SlashEvent"
    ]


async def test_event_types_from_events_stop_at_distinct_limit(inventory_client, inventory_session, monkeypatch):
    """保存済みのイベントの種別は、種別の並び（バイト順）で上限までしか読まない。上限を超えた種別は候補に出ない。"""
    from vcenter_event_assistant.services import global_search

    monkeypatch.setattr(global_search, "_DISTINCT_EVENT_TYPES_LIMIT", 2)
    session = inventory_session
    vc = await add_center(session, "vc")
    for key, event_type in enumerate(["CutDEvent", "CutBEvent", "CutAEvent", "CutCEvent"], start=1):
        await add_event_type(session, vc, event_type, key=key)
    body = (await search(inventory_client, "cut")).json()["event_types"]
    assert [t["event_type"] for t in body["items"]] == ["CutAEvent", "CutBEvent"]
    assert body["total"] == 2
    # 種別ガイドにある種別は上限に関わらず出る
    session.add(EventTypeGuide(event_type="CutDEvent", general_meaning=None))
    await session.flush()
    assert [t["event_type"] for t in (await search(inventory_client, "cut")).json()["event_types"]["items"]] == [
        "CutAEvent", "CutBEvent", "CutDEvent",
    ]


# --- インシデント -------------------------------------------------------------


async def test_incidents_rank_status_and_limit(inventory_client, inventory_session):
    session = inventory_session
    ids = {
        "storage 遅延": await add_incident(session, "storage 遅延", "resolved"),
        "Storage": await add_incident(session, "Storage", "monitoring"),
        "ストレージと storage の障害": await add_incident(session, "ストレージと storage の障害"),
        "storage-a": await add_incident(session, "storage-a"),
        "100%_storage": await add_incident(session, "100%_storage"),
        "無関係": await add_incident(session, "無関係"),
    }
    body = (await search(inventory_client, "storage")).json()["incidents"]
    # 完全一致 → 前方一致 → 部分一致。同じ順位では未解決を先に、次に件名
    assert [(i["title"], i["status"]) for i in body["items"]] == [
        ("Storage", "monitoring"),
        ("storage-a", "open"),
        ("storage 遅延", "resolved"),
        ("100%_storage", "open"),
        ("ストレージと storage の障害", "open"),
    ]
    assert body["items"][0]["id"] == str(ids["Storage"])
    assert body["total"] == 5
    escaped = (await search(inventory_client, "%_s")).json()["incidents"]["items"]
    assert [i["title"] for i in escaped] == ["100%_storage"]
    await add_incident(session, r"back\slash")
    await add_incident(session, "backXslash")
    assert [i["title"] for i in (await search(inventory_client, "k\\s")).json()["incidents"]["items"]] == [
        r"back\slash"
    ]
    limited = (await search(inventory_client, "storage", limit=1)).json()["incidents"]
    assert [i["title"] for i in limited["items"]] == ["Storage"]
    assert limited["total"] == 5
