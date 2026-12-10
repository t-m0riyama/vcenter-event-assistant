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
from vcenter_event_assistant.db.models import (
    AlertRule,
    AlertState,
    EventEntity,
    EventRecord,
    Incident,
    IncidentAlert,
    IncidentEvent,
)
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    event_pattern_context_key,
    metric_context_key,
)
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS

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


async def test_entity_moid_with_control_characters_is_422(inventory_client, inventory_session):
    """C0 の制御文字と DEL を含む moid は 422（見出しとアラートの API。共通の検証 ``api/query_validation.py``）。"""
    vc = await add_center(inventory_session)
    for moid in ("host\x0010", "host\x0a10", "host\x1f", "host\x7f"):
        assert (await summary(inventory_client, vc, moid)).status_code == 422, repr(moid)
        assert (await alerts(inventory_client, vc, moid)).status_code == 422, repr(moid)
    # 制御文字でない記号や空白は通す（moid は vCenter が決める。コロンを含むこともある）
    assert (await summary(inventory_client, vc, "host-10:a b")).status_code == 200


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


# --- 発火中のアラート（GET /api/entities/alerts、PR C） ----------------------------------------

ALERTS = "/api/entities/alerts"


async def alerts(client, vc, moid):
    return await client.get(ALERTS, params={"vcenter_id": str(vc), "entity_moid": moid})


async def add_alert(session, name, rule_type, context_key, fired_at, *, state="firing", enabled=True, level="warning"):
    rule = AlertRule(name=name, rule_type=rule_type, alert_level=level, is_enabled=enabled, config={})
    session.add(rule)
    await session.flush()
    row = AlertState(rule_id=rule.id, state=state, context_key=context_key, fired_at=fired_at)
    session.add(row)
    await session.flush()
    return rule.id


async def test_alerts_unknown_vcenter_is_404_and_moid_length_is_checked(inventory_client):
    response = await alerts(inventory_client, uuid4(), "vm-1")
    assert response.status_code == 404
    assert response.json()["detail"] == "vCenter not found"
    too_long = await inventory_client.get(ALERTS, params={"vcenter_id": str(uuid4()), "entity_moid": "x" * 257})
    assert too_long.status_code == 422
    empty = await inventory_client.get(ALERTS, params={"vcenter_id": str(uuid4()), "entity_moid": ""})
    assert empty.status_code == 422


async def test_alerts_return_firing_rows_of_enabled_rules_for_the_exact_target(inventory_session, inventory_client):
    session = inventory_session
    vc = await add_center(session)
    other = await add_center(session, "other")
    now = utcnow()
    pattern_id = BUILTIN_PATTERNS[0].id
    metric = await add_alert(
        session, "metric-x", "metric_threshold", metric_context_key(vc, "x"), now - timedelta(minutes=5), level="critical"
    )
    pattern = await add_alert(
        session, "pattern-x", "event_pattern", event_pattern_context_key(vc, "x", pattern_id), now - timedelta(minutes=1)
    )
    # 出さないもの: 解消・stale・無効なルール、x:y の鍵、種類の取り違え、別の vCenter、旧形式の鍵、event_score
    await add_alert(session, "resolved", "metric_threshold", metric_context_key(vc, "x"), now, state="resolved")
    await add_alert(session, "stale", "metric_threshold", metric_context_key(vc, "x"), now, state="stale")
    await add_alert(session, "disabled", "metric_threshold", metric_context_key(vc, "x"), now, enabled=False)
    await add_alert(session, "metric-xy", "metric_threshold", metric_context_key(vc, "x:y"), now)
    await add_alert(session, "pattern-xy", "event_pattern", event_pattern_context_key(vc, "x:y", pattern_id), now)
    await add_alert(session, "pattern-with-metric-key", "event_pattern", metric_context_key(vc, "x"), now)
    await add_alert(session, "other-vc", "metric_threshold", metric_context_key(other, "x"), now)
    await add_alert(session, "legacy", "metric_threshold", "x", now)
    await add_alert(session, "event-score", "event_score", "x", now)

    response = await alerts(inventory_client, vc, "x")
    assert response.status_code == 200, response.text
    body = response.json()
    # 有効なルールのうち、対象に一致しうる種類（指標のしきい値と障害パターン）の数。event_score は数えない
    assert body["enabled_rule_count"] == 9
    # 発火の新しい順
    assert [(i["rule_id"], i["rule_name"], i["rule_type"], i["alert_level"]) for i in body["items"]] == [
        (pattern, "pattern-x", "event_pattern", "warning"),
        (metric, "metric-x", "metric_threshold", "critical"),
    ]
    assert body["items"][0]["context_key"] == event_pattern_context_key(vc, "x", pattern_id)
    assert datetime.fromisoformat(body["items"][0]["fired_at"]) == now - timedelta(minutes=1)
    # 返す列は、概要の発火中のアラートが viewer に返す列の中に収める
    assert set(body["items"][0]) == {"rule_id", "rule_name", "rule_type", "alert_level", "context_key", "fired_at"}

    # 別の vCenter の同じ moid は混ざらない
    other_body = (await alerts(inventory_client, other, "x")).json()
    assert [i["rule_name"] for i in other_body["items"]] == ["other-vc"]


async def test_alerts_same_fired_at_is_ordered_by_state_id(inventory_session, inventory_client):
    session = inventory_session
    vc = await add_center(session)
    at = utcnow()
    first = await add_alert(session, "first", "metric_threshold", metric_context_key(vc, "vm-1"), at)
    pattern_id = BUILTIN_PATTERNS[0].id
    second = await add_alert(
        session, "second", "event_pattern", event_pattern_context_key(vc, "vm-1", pattern_id), at
    )
    body = (await alerts(inventory_client, vc, "vm-1")).json()
    assert [i["rule_id"] for i in body["items"]] == [first, second]


async def test_alerts_for_targets_outside_the_inventory(inventory_session, inventory_client):
    session = inventory_session
    vc = await add_center(session)
    # 構成の記録に無い対象（消えた対象を含む）でも、鍵が一致すれば返す
    await add_alert(session, "gone", "metric_threshold", metric_context_key(vc, "vm-gone"), utcnow())
    body = (await alerts(inventory_client, vc, "vm-gone")).json()
    assert [i["rule_name"] for i in body["items"]] == ["gone"]
    assert body["enabled_rule_count"] == 1


async def test_alerts_without_enabled_rules_report_zero_rules(inventory_session, inventory_client):
    vc = await add_center(inventory_session)
    body = (await alerts(inventory_client, vc, "vm-1")).json()
    assert body == {"enabled_rule_count": 0, "items": []}


async def test_alerts_do_not_count_rules_that_cannot_match_a_target(inventory_session, inventory_client):
    """event_score のルールは対象の鍵を持たないので、有るだけでは「確かめた」ことにしない。"""
    vc = await add_center(inventory_session)
    await add_alert(inventory_session, "event-score", "event_score", "VmEvent", utcnow())
    body = (await alerts(inventory_client, vc, "vm-1")).json()
    assert body == {"enabled_rule_count": 0, "items": []}


async def test_alerts_require_login_and_allow_viewer(viewer_client, anon_client):
    params = {"vcenter_id": str(uuid4()), "entity_moid": "vm-1"}
    assert (await anon_client.get(ALERTS, params=params)).status_code == 401
    assert (await viewer_client.get(ALERTS, params=params)).status_code == 404
    async with session_scope() as session:
        vc = await add_center(session, "viewer-alerts")
        await add_alert(session, "viewer-rule", "metric_threshold", metric_context_key(vc, "vm-1"), utcnow())
    response = await viewer_client.get(ALERTS, params={"vcenter_id": str(vc), "entity_moid": "vm-1"})
    assert response.status_code == 200, response.text
    assert [i["rule_name"] for i in response.json()["items"]] == ["viewer-rule"]


# --- 紐付いている過去のインシデント（GET /api/entities/incidents、PR F） ---------------------------

INCIDENTS = "/api/entities/incidents"

# 既存のインシデントの一覧（GET /api/incidents）の行の項目。詳細画面の API はこれに対象の一致の数を足す。
INCIDENT_LIST_ITEM_KEYS = {
    "id", "title", "status", "level", "assignee", "started_at", "resolved_at", "created_by", "updated_by",
    "created_at", "updated_at", "revision", "event_count", "alert_count", "snapshot_count", "log_count",
}


async def entity_incidents(client, vc, moid, **params):
    return await client.get(INCIDENTS, params={"vcenter_id": str(vc), "entity_moid": moid, **params})


async def add_incident(session, title, *, status="open", updated_at=None, started_at=None):
    at = updated_at or utcnow()
    incident = Incident(
        title=title, status=status, summary="", started_at=started_at, created_by="u", updated_by="u",
        created_at=at, updated_at=at, resolved_at=at if status == "resolved" else None,
    )
    session.add(incident)
    await session.flush()
    return incident


_link_keys = iter(range(1, 1_000_000))


async def link_event(session, incident, vc, moid):
    key = next(_link_keys)
    session.add(IncidentEvent(
        incident_id=incident.id, event_id=key, vcenter_id=vc, collector_id="c", vmware_key=key,
        vcenter_name="vc", occurred_at=utcnow(), event_type="VmEvent", severity=None, notable_score=0,
        entity_type=None, entity_name=None, entity_moid=moid, user_name=None, message="", user_comment=None,
        added_by="u", added_at=utcnow(),
    ))
    await session.flush()


async def link_alert(session, incident, vc, moid):
    key = next(_link_keys)
    session.add(IncidentAlert(
        incident_id=incident.id, alert_history_id=key, rule_id=1, rule_name="r", rule_type="metric_threshold",
        alert_level="warning", state="firing", context_key=f"{vc}:{moid}", occurred_at=utcnow(), vcenter_id=vc,
        vcenter_name="vc", entity_moid=moid, entity_name=None, added_by="u", added_at=utcnow(),
    ))
    await session.flush()


async def test_incidents_unknown_vcenter_is_404_and_moid_is_checked(inventory_session, inventory_client):
    response = await entity_incidents(inventory_client, uuid4(), "vm-1")
    assert response.status_code == 404
    assert response.json()["detail"] == "vCenter not found"
    vc = await add_center(inventory_session)
    for moid in ("", "x" * 257, "vm\x001", "vm\x7f"):
        assert (await entity_incidents(inventory_client, vc, moid)).status_code == 422, repr(moid)
    assert (await entity_incidents(inventory_client, vc, "x" * 256)).status_code == 200
    for params in ({"limit": 0}, {"limit": 201}, {"offset": -1}):
        assert (await entity_incidents(inventory_client, vc, "vm-1", **params)).status_code == 422, params


async def test_incidents_linked_by_events_or_alerts_of_the_exact_target(inventory_session, inventory_client):
    """写しの (vCenter, moid) の完全一致で引き、解決済みも含め、一覧と同じ並び（更新の新しい順）で返す。"""
    vc = await add_center(inventory_session)
    other_vc = await add_center(inventory_session, "other")
    now = utcnow()
    by_event = await add_incident(inventory_session, "event", updated_at=now - timedelta(minutes=3))
    by_alert = await add_incident(
        inventory_session, "alert", status="resolved", updated_at=now - timedelta(minutes=1), started_at=now,
    )
    both = await add_incident(inventory_session, "both", status="monitoring", updated_at=now - timedelta(minutes=2))
    unrelated = await add_incident(inventory_session, "unrelated", updated_at=now)
    await link_event(inventory_session, by_event, vc, "vm-1")
    await link_alert(inventory_session, by_alert, vc, "vm-1")
    await link_event(inventory_session, both, vc, "vm-1")
    await link_event(inventory_session, both, vc, "vm-1")
    await link_alert(inventory_session, both, vc, "vm-1")
    await link_event(inventory_session, both, vc, "vm-2")
    # 同じ moid でも別の vCenter、前方一致の moid、別の moid は一致しない
    await link_event(inventory_session, unrelated, other_vc, "vm-1")
    await link_alert(inventory_session, unrelated, vc, "vm-10")
    await link_event(inventory_session, unrelated, vc, "vm-")
    await inventory_session.flush()

    response = await entity_incidents(inventory_client, vc, "vm-1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 3
    assert [i["title"] for i in body["items"]] == ["alert", "both", "event"]
    item = body["items"][1]
    assert set(item) == INCIDENT_LIST_ITEM_KEYS | {"entity_event_count", "entity_alert_count"}
    # 一覧と同じ件数（インシデント全体の紐付けの数）と、この対象に一致した数
    assert (item["event_count"], item["alert_count"], item["snapshot_count"], item["log_count"]) == (3, 1, 0, 0)
    assert (item["entity_event_count"], item["entity_alert_count"]) == (2, 1)
    assert item["status"] == "monitoring" and item["started_at"] is None
    assert [(i["entity_event_count"], i["entity_alert_count"]) for i in body["items"]] == [(0, 1), (2, 1), (1, 0)]
    assert body["items"][0]["status"] == "resolved" and body["items"][0]["started_at"] is not None


async def test_incidents_entity_counts_ignore_same_moid_of_other_vcenter(inventory_session, inventory_client):
    """一致の数は vCenter でも絞る。同じインシデントに別の vCenter の同じ moid の写しがあっても数えない。"""
    vc = await add_center(inventory_session)
    other_vc = await add_center(inventory_session, "other")
    incident = await add_incident(inventory_session, "mixed")
    await link_event(inventory_session, incident, vc, "vm-1")
    await link_alert(inventory_session, incident, vc, "vm-1")
    await link_event(inventory_session, incident, other_vc, "vm-1")
    await link_event(inventory_session, incident, other_vc, "vm-1")
    await link_alert(inventory_session, incident, other_vc, "vm-1")
    await inventory_session.flush()

    response = await entity_incidents(inventory_client, vc, "vm-1")
    assert response.status_code == 200, response.text
    [item] = response.json()["items"]
    assert (item["event_count"], item["alert_count"]) == (3, 2)
    assert (item["entity_event_count"], item["entity_alert_count"]) == (1, 1)


async def test_incidents_page_with_limit_and_offset(inventory_session, inventory_client):
    """同じ更新時刻なら id の順。limit と offset で区切っても総数は全体の数。"""
    vc = await add_center(inventory_session)
    at = utcnow()
    incidents = [await add_incident(inventory_session, f"i{n}", updated_at=at) for n in range(3)]
    for incident in incidents:
        await link_event(inventory_session, incident, vc, "host-1")
    ordered = sorted(str(i.id) for i in incidents)
    first = (await entity_incidents(inventory_client, vc, "host-1", limit=2)).json()
    second = (await entity_incidents(inventory_client, vc, "host-1", limit=2, offset=2)).json()
    assert (first["total"], second["total"]) == (3, 3)
    assert [i["id"] for i in first["items"]] + [i["id"] for i in second["items"]] == ordered


async def test_incidents_empty_for_a_target_without_links(inventory_session, inventory_client):
    vc = await add_center(inventory_session)
    await add_incident(inventory_session, "other")
    body = (await entity_incidents(inventory_client, vc, "vm-1")).json()
    assert body == {"items": [], "total": 0}


async def test_incident_list_keeps_its_shape_and_default_statuses(inventory_session, inventory_client):
    """詳細画面のために一覧の関数を広げても、既存の一覧（既定は open と monitoring）の応答は変わらない。"""
    vc = await add_center(inventory_session)
    open_incident = await add_incident(inventory_session, "open")
    await add_incident(inventory_session, "resolved", status="resolved")
    await link_event(inventory_session, open_incident, vc, "vm-1")
    body = (await inventory_client.get("/api/incidents")).json()
    assert [i["title"] for i in body["items"]] == ["open"]
    assert body["total"] == 1
    assert set(body["items"][0]) == INCIDENT_LIST_ITEM_KEYS


async def test_incidents_require_login_and_allow_viewer(viewer_client, anon_client):
    params = {"vcenter_id": str(uuid4()), "entity_moid": "vm-1"}
    assert (await anon_client.get(INCIDENTS, params=params)).status_code == 401
    assert (await viewer_client.get(INCIDENTS, params=params)).status_code == 404
    async with session_scope() as session:
        vc = await add_center(session, "viewer-incidents")
        incident = await add_incident(session, "viewer-incident")
        await link_alert(session, incident, vc, "vm-1")
    response = await viewer_client.get(INCIDENTS, params={"vcenter_id": str(vc), "entity_moid": "vm-1"})
    assert response.status_code == 200, response.text
    assert [i["title"] for i in response.json()["items"]] == ["viewer-incident"]
