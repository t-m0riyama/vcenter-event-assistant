"""対象の詳細画面の見出し（GET /api/entities/summary）を検証する（Issue #553 の PR B）。"""

# test_inventory_api の fixture（SQLite と PostgreSQL の両方）を取り込んで使うので、引数の名前が
# import した名前と重なる（F811）。
# ruff: noqa: F811

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import event as sql_event

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.inventory import InventoryObjectData
from vcenter_event_assistant.db import session_scope
from vcenter_event_assistant.db.models import EventEntity, EventRecord

from test_inventory_api import (  # noqa: F401  (fixture の再利用)
    OBJECTS,
    RELATIONS,
    add_center,
    impact,
    inventory_client,
    inventory_session,
    inventory_settings,
    observe,
)

SUMMARY = "/api/entities/summary"


async def summary(client, vc, moid):
    return await client.get(SUMMARY, params={"vcenter_id": str(vc), "entity_moid": moid})


async def add_event(
    session,
    vc,
    at: datetime,
    *,
    key: int,
    primary: tuple[str, str, str] | None = None,
    primary_role: str = "vm",
    related: list[tuple[str, str, str, str]] = (),  # type: ignore[assignment]
):
    """主な対象 (moid, 種類, 名前) と、関連する対象 (moid, 種類, 名前, 役割) を持つイベントを足す。"""
    entities = []
    if primary is not None:
        moid, entity_type, name = primary
        entities.append(
            EventEntity(
                vcenter_id=vc, entity_moid=moid, entity_type=entity_type, entity_name=name,
                role=primary_role, position=0, is_primary=True,
            )
        )
    for position, (moid, entity_type, name, role) in enumerate(related, start=1):
        entities.append(
            EventEntity(
                vcenter_id=vc, entity_moid=moid, entity_type=entity_type, entity_name=name,
                role=role, position=position, is_primary=False,
            )
        )
    session.add(
        EventRecord(
            vcenter_id=vc,
            occurred_at=at,
            event_type="VmEvent",
            vmware_key=key,
            entity_moid=primary[0] if primary else None,
            entity_type=primary[1] if primary else None,
            entity_name=primary[2] if primary else None,
            entities=entities,
        )
    )
    await session.flush()


async def test_summary_unknown_vcenter_is_404(inventory_client):
    response = await summary(inventory_client, uuid4(), "host-10")
    assert response.status_code == 404
    assert response.json()["detail"] == "vCenter not found"


async def test_summary_validates_moid_length(inventory_client, inventory_session):
    vc = await add_center(inventory_session)
    assert (await summary(inventory_client, vc, "")).status_code == 422
    assert (await summary(inventory_client, vc, "x" * 257)).status_code == 422
    assert (await summary(inventory_client, vc, "x" * 256)).status_code == 200


async def test_summary_supports_five_kinds(inventory_client, inventory_session):
    """VM・ホスト・データストア・クラスタ・ネットワーク（3 つの型）はどれも ok になる。"""
    session = inventory_session
    vc = await add_center(session, "vc-five")
    now = utcnow().replace(microsecond=0)
    await observe(session, vc, now - timedelta(minutes=5), OBJECTS, RELATIONS)
    for moid, obj in OBJECTS.items():
        response = await summary(inventory_client, vc, moid)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "ok", (moid, body)
        assert body["target"] == {
            "moid": moid,
            "entity_type": obj.entity_type,
            "name": obj.name,
            "removed_at": None,
        }
        assert body["vcenter"] == {"id": str(vc), "name": "vc-five"}
        assert body["last_seen_name"] is None
        assert datetime.fromisoformat(body["last_success_at"]) == now - timedelta(minutes=5)
        assert body["recorded_since"] is not None
        # 見出しは関係の区分も件数も返さない（計画書 4.1・5.3）
        assert set(body) == {
            "target", "vcenter", "status", "last_success_at", "recorded_since", "last_seen_name",
        }


async def test_summary_statuses(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session)
    stale_vc = await add_center(session, "stale")
    empty = await add_center(session, "empty")
    now = utcnow().replace(microsecond=0)
    before = now - timedelta(hours=1)
    recent = now - timedelta(minutes=5)
    await observe(session, vc, before, OBJECTS, RELATIONS)
    without_h2 = {key: value for key, value in OBJECTS.items() if key != "h2"}
    await observe(session, vc, recent, without_h2, RELATIONS)
    await observe(session, stale_vc, now - timedelta(hours=2), OBJECTS, RELATIONS)
    await add_event(session, vc, before, key=1, primary=("group-d1", "Folder", "Datacenters"))
    await add_event(session, empty, before, key=2, primary=("h1", "HostSystem", "esx-1"))

    cases = [
        (vc, "h1", "ok"),
        (vc, "h2", "absent_at_time"),
        (vc, "missing", "unknown_target"),
        (vc, "group-d1", "unsupported_type"),
        (stale_vc, "h1", "stale"),
        (empty, "h1", "not_recorded"),
    ]
    for center, moid, expected in cases:
        response = await summary(inventory_client, center, moid)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == expected, (moid, response.json())

    absent = (await summary(inventory_client, vc, "h2")).json()
    assert datetime.fromisoformat(absent["target"]["removed_at"]) == recent
    assert absent["target"]["name"] == "esx-2"

    unsupported = (await summary(inventory_client, vc, "group-d1")).json()
    assert unsupported["target"]["entity_type"] == "Folder"

    not_recorded = (await summary(inventory_client, empty, "h1")).json()
    assert not_recorded["recorded_since"] is None
    assert not_recorded["last_success_at"] is None
    # 構成の記録が無いときは、イベントの子の表から種類と名前を補う
    assert not_recorded["target"]["entity_type"] == "HostSystem"
    assert not_recorded["target"]["name"] == "h1"
    assert not_recorded["last_seen_name"] == "esx-1"


async def test_summary_last_seen_name(inventory_client, inventory_session):
    """構成の記録に無い対象は、最新のイベントの名前を last_seen_name に返す。"""
    session = inventory_session
    vc = await add_center(session)
    now = utcnow().replace(microsecond=0)
    await observe(session, vc, now - timedelta(minutes=5), OBJECTS, RELATIONS)
    # 関連する対象（所属以外の役割）としてだけ出る名前。新しい方を返す
    await add_event(
        session, vc, now - timedelta(hours=3), key=1, primary=("vm-old", "VirtualMachine", "guest-a"),
        related=[("network-9", "Network", "old-net-name", "net")],
    )
    await add_event(
        session, vc, now - timedelta(hours=2), key=2, primary=("vm-old", "VirtualMachine", "guest-b"),
        related=[("network-9", "Network", "renamed-net", "net")],
    )
    # クラスタ自身のイベント（主な対象の役割は computeResource）
    await add_event(
        session, vc, now - timedelta(hours=4), key=5,
        primary=("domain-c99", "ClusterComputeResource", "renamed-cluster"), primary_role="computeResource",
    )
    # 所属の役割の行は、名前と種類の補いに使わない（ほぼ全イベントに付くため）。新しくても無視する
    await add_event(
        session, vc, now - timedelta(minutes=30), key=6, primary=("vm-old", "VirtualMachine", "guest-b"),
        related=[
            ("domain-c99", "ClusterComputeResource", "membership-name", "computeResource"),
            ("domain-c98", "ClusterComputeResource", "membership-only", "computeResource"),
        ],
    )
    # 子の表の行が無い古いイベントは、主な対象の名前で補う
    session.add(
        EventRecord(
            vcenter_id=vc, occurred_at=now - timedelta(hours=1), event_type="VmEvent", vmware_key=3,
            entity_moid="vm-legacy", entity_type="VirtualMachine", entity_name="legacy-guest",
        )
    )
    await session.flush()

    cluster = (await summary(inventory_client, vc, "domain-c99")).json()
    assert cluster["status"] == "unknown_target"
    assert cluster["target"] == {
        "moid": "domain-c99",
        "entity_type": "ClusterComputeResource",
        "name": "domain-c99",
        "removed_at": None,
    }
    assert cluster["last_seen_name"] == "renamed-cluster"

    network = (await summary(inventory_client, vc, "network-9")).json()
    assert network["target"]["entity_type"] == "Network"
    assert network["last_seen_name"] == "renamed-net"

    membership_only = (await summary(inventory_client, vc, "domain-c98")).json()
    assert membership_only["target"]["entity_type"] is None
    assert membership_only["last_seen_name"] is None

    vm = (await summary(inventory_client, vc, "vm-old")).json()
    assert vm["last_seen_name"] == "guest-b"

    legacy = (await summary(inventory_client, vc, "vm-legacy")).json()
    assert legacy["last_seen_name"] == "legacy-guest"

    nothing = (await summary(inventory_client, vc, "vm-unknown")).json()
    assert nothing["last_seen_name"] is None
    assert nothing["target"]["entity_type"] is None

    # 構成の記録がある対象は、イベントの名前が違っても null（名前は target.name）
    await add_event(session, vc, now, key=4, primary=("h1", "HostSystem", "old-esx-name"))
    host = (await summary(inventory_client, vc, "h1")).json()
    assert host["target"]["name"] == "esx-1"
    assert host["last_seen_name"] is None


async def test_summary_ignores_other_vcenter_names(inventory_client, inventory_session):
    session = inventory_session
    vc = await add_center(session)
    other = await add_center(session, "other")
    now = utcnow().replace(microsecond=0)
    await observe(session, vc, now - timedelta(minutes=5), {"h1": InventoryObjectData("HostSystem", "esx-1")}, set())
    await add_event(session, other, now, key=1, primary=("host-77", "HostSystem", "other-esx"))
    body = (await summary(inventory_client, vc, "host-77")).json()
    assert body["status"] == "unknown_target"
    assert body["last_seen_name"] is None
    assert body["target"]["entity_type"] is None


async def test_summary_reads_event_entities_once(inventory_client, inventory_session):
    """構成の記録に無い対象は、種類と名前を 1 回の問い合わせでイベントから補う（子の表は 1 回だけ読む）。"""
    session = inventory_session
    vc = await add_center(session)
    empty = await add_center(session, "empty")
    now = utcnow().replace(microsecond=0)
    await observe(session, vc, now - timedelta(minutes=5), OBJECTS, RELATIONS)
    await add_event(session, vc, now - timedelta(hours=1), key=1, primary=("vm-gone", "VirtualMachine", "gone"))
    await add_event(session, empty, now - timedelta(hours=1), key=2, primary=("h1", "HostSystem", "esx-1"))

    statements: list[str] = []

    def track(conn, cursor, statement, parameters, context, executemany):
        if "event_entities" in statement:
            statements.append(statement)

    engine = session.bind.sync_engine
    sql_event.listen(engine, "before_cursor_execute", track)
    try:
        for center, moid, status in ((vc, "vm-gone", "unknown_target"), (empty, "h1", "not_recorded")):
            statements.clear()
            body = (await summary(inventory_client, center, moid)).json()
            assert body["status"] == status
            assert body["last_seen_name"] is not None
            assert len(statements) == 1, statements
    finally:
        sql_event.remove(engine, "before_cursor_execute", track)


async def test_impact_event_type_fallback_after_merging_queries(inventory_client, inventory_session):
    """影響範囲の種類の補いを、summary と同じ 1 回の問い合わせにした後の動き。

    既存の動き（記録のある対象、子の表から補う対象）は test_inventory_api.py の既存のテストで確かめている。
    ここでは変わった 2 点を固定する: 主な対象の列だけにある古いイベントからも種類を補う（以前は null）、
    所属の役割（computeResource）としてだけ出るクラスタは種類を補わない（以前は ClusterComputeResource）。
    どちらも状態の判定は同じ規則で、所属としてだけ出るクラスタは以前と同じ unknown_target になる。
    """
    session = inventory_session
    vc = await add_center(session)
    now = utcnow().replace(microsecond=0)
    await observe(session, vc, now - timedelta(minutes=5), OBJECTS, RELATIONS)
    await add_event(session, vc, now - timedelta(hours=1), key=1, primary=("vm-gone", "VirtualMachine", "gone"))
    session.add(
        EventRecord(
            vcenter_id=vc, occurred_at=now - timedelta(hours=1), event_type="FolderEvent", vmware_key=2,
            entity_moid="group-legacy", entity_type="Folder", entity_name="Legacy",
        )
    )
    await session.flush()

    gone = (await impact(inventory_client, vc, "vm-gone")).json()
    assert gone["status"] == "unknown_target"
    assert gone["target"] == {"moid": "vm-gone", "entity_type": "VirtualMachine", "name": "vm-gone"}
    assert gone["groups"] == []
    legacy = (await impact(inventory_client, vc, "group-legacy")).json()
    assert legacy["status"] == "unsupported_type"
    assert legacy["target"]["entity_type"] == "Folder"
    await add_event(
        session, vc, now - timedelta(minutes=30), key=3, primary=("vm-x", "VirtualMachine", "guest-x"),
        related=[("domain-c98", "ClusterComputeResource", "membership-only", "computeResource")],
    )
    membership_only = (await impact(inventory_client, vc, "domain-c98")).json()
    assert membership_only["status"] == "unknown_target"
    assert membership_only["target"]["entity_type"] is None
    host = (await impact(inventory_client, vc, "h1")).json()
    assert host["status"] == "ok"
    assert host["target"]["name"] == "esx-1"


async def test_summary_requires_login_and_allows_viewer(viewer_client, anon_client):
    params = {"vcenter_id": str(uuid4()), "entity_moid": "host-10"}
    assert (await anon_client.get(SUMMARY, params=params)).status_code == 401
    # viewer は読める（存在しない vCenter なので 404）
    assert (await viewer_client.get(SUMMARY, params=params)).status_code == 404
    # データのある vCenter では 200 で中身を返す
    async with session_scope() as session:
        vc = await add_center(session, "viewer-vc")
    response = await viewer_client.get(SUMMARY, params={"vcenter_id": str(vc), "entity_moid": "host-10"})
    assert response.status_code == 200, response.text
    assert response.json()["vcenter"] == {"id": str(vc), "name": "viewer-vc"}
