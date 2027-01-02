"""障害パターンの通知の鍵を読む箇所（Issue #573 の PR F1）。

``grouping: "shared"`` のルールが作る ``{vc}:@cluster/{moid}:{pattern}``・``{vc}:@device/{id}:{pattern}`` の鍵を、
鍵が作られる前（F2 の前）に読めるようにする。前半は、今のホストの moid の鍵での応答・表示・リンク・
インシデントの写し・テンプレートの出力が、変更の前と 1 文字も変わらないことを固定する。
"""

from __future__ import annotations

import itertools
import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    EventEntity,
    EventRecord,
    InventoryObject,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import PendingAlertNotification
from vcenter_event_assistant.services.alerting.notification.renderer import NotificationRenderer
from vcenter_event_assistant.services.alerting.notification_outbox import enqueue_notification
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.settings import get_settings

FLAPPING = next(p for p in BUILTIN_PATTERNS if p.id == "host-conn-flapping")
T0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
VID = uuid.UUID("11111111-2222-3333-4444-555555555555")
HOST_KEY = f"{VID}:host-9:host-conn-flapping"
_KEYS = itertools.count(1)


@pytest.fixture
def settings():
    return get_settings().model_copy(update={"smtp_host": "smtp.test", "alert_email_to": "ops@example.com"})


async def _vcenter(name: str = "vc-scope") -> None:
    async with session_scope() as session:
        session.add(VCenter(id=VID, name=name, host="h", port=443, username="u", password="p"))


async def _host_event(at: datetime, moid: str = "host-9", name: str = "esxi-nine") -> None:
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=VID, occurred_at=at, event_type="vim.event.HostConnectionLostEvent", vmware_key=next(_KEYS),
            message="", entities=[EventEntity(
                vcenter_id=VID, entity_moid=moid, role="host", entity_type="HostSystem", entity_name=name,
                position=0, is_primary=True,
            )],
        ))


async def _history(
    key: str, at: datetime = T0, *, state: str = "firing", firing_state: bool = False, rule_name: str | None = None,
    resource_label: str | None = None, rule_id: int | None = None, state_label: str | None = None,
) -> int:
    async with session_scope() as session:
        if rule_id is None:
            rule = AlertRule(
                name=rule_name or f"切断の繰り返し {next(_KEYS)}", rule_type="event_pattern", alert_level="error",
                config={},
            )
            session.add(rule)
            await session.flush()
        else:
            rule = await session.get(AlertRule, rule_id)
        row = AlertHistory(
            rule_id=rule.id, alert_level="error", state=state, context_key=key,
            occurred_at=at, notified_at=at, channel="none", success=None, resource_label=resource_label,
        )
        session.add(row)
        if firing_state:
            session.add(AlertState(
                rule_id=rule.id, state="firing", context_key=key, fired_at=at, last_notified_at=at,
                resource_label=state_label,
            ))
        await session.flush()
        return row.id


def _pending(key: str, state: str = "firing", extra: dict | None = None) -> PendingAlertNotification:
    return PendingAlertNotification(
        rule_id=1, rule_name="切断の繰り返し", rule_type="event_pattern", alert_level="error", state=state,
        context_key=key, fired_at=T0, resolved_at=T0 + timedelta(hours=1) if state == "resolved" else None,
        extra_context={"details": "本文"} if extra is None else extra,
    )


# --- 既存のホストの鍵: 変更の前と同じ ---------------------------------------------------


_GOLDEN = {
    "firing": (
        f"[FIRING][error] 切断の繰り返し - {HOST_KEY}",
        "Alert is FIRING.\n\nLevel: エラー (error)\nRule: 切断の繰り返し\n"
        f"Resource: {HOST_KEY}\nFired At: 2026-12-01T10:00:00+00:00\n\nDetails:\n本文",
    ),
    "resolved": (
        f"[RESOLVED][error] 切断の繰り返し - {HOST_KEY}",
        "Alert has been RESOLVED.\n\nLevel: エラー (error)\nRule: 切断の繰り返し\n"
        f"Resource: {HOST_KEY}\nFired At: 2026-12-01T10:00:00+00:00\nResolved At: 2026-12-01T11:00:00+00:00"
        "\n\nDetails:\n本文",
    ),
    "stale": (
        f"[STALE][error] 切断の繰り返し - {HOST_KEY}",
        "Alert is STALE (metric data is outdated).\n\nLevel: エラー (error)\nRule: 切断の繰り返し\n"
        f"Resource: {HOST_KEY}\nFired At: 2026-12-01T10:00:00+00:00\n\nDetails:\n本文",
    ),
}


@pytest.mark.parametrize("state", ["firing", "resolved", "stale"])
def test_builtin_templates_render_host_keys_as_before(state: str) -> None:
    """``resource_label`` を渡さない呼び出し（今の呼び出し）でも、組み込みのテンプレートの出力は変わらない。"""
    resolved_at = T0 + timedelta(hours=1) if state == "resolved" else None
    context = {
        "rule_name": "切断の繰り返し", "state": state, "context_key": HOST_KEY, "fired_at": T0,
        "resolved_at": resolved_at, "alert_level": "error", "details": "本文",
    }
    rule = AlertRule(name="切断の繰り返し", rule_type="event_pattern", alert_level="error")
    alert_state = AlertState(state=state, context_key=HOST_KEY, fired_at=T0, resolved_at=resolved_at)
    assert NotificationRenderer(get_settings()).render(rule, alert_state, context) == _GOLDEN[state]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["firing", "resolved"])
async def test_enqueued_host_key_notification_is_unchanged(settings, state: str) -> None:
    """通知の待ち行列に入る件名・本文・保存する extra_context が、ホストの鍵では変わらない。"""
    async with session_scope() as session:
        rule = AlertRule(name="切断の繰り返し", rule_type="event_pattern", alert_level="error", config={})
        session.add(rule)
        await session.flush()
        pending = _pending(HOST_KEY, state)
        pending = PendingAlertNotification(**{**pending.__dict__, "rule_id": rule.id})
        await enqueue_notification(session, settings, pending)
    async with session_scope() as session:
        outbox = (await session.scalars(select(AlertNotificationOutbox))).one()
    assert (outbox.subject, outbox.body) == _GOLDEN[state]
    assert outbox.notification["context_key"] == HOST_KEY
    assert outbox.notification["extra_context"] == {"details": "本文"}
    # ホストの鍵の通知は表記を残さない（Issue #573 の PR F2）。
    async with session_scope() as session:
        assert (await session.scalars(select(AlertHistory))).one().resource_label is None


@pytest.mark.asyncio
async def test_manual_resolve_text_for_host_key_is_unchanged(settings) -> None:
    history_id = await _history(HOST_KEY, firing_state=True, rule_name="切断の繰り返し")
    async with session_scope() as session:
        rule_id = (await session.get(AlertHistory, history_id)).rule_id
    await AlertEvaluator(settings).resolve_event_alert_manually(rule_id, HOST_KEY)
    async with session_scope() as session:
        outbox = (await session.scalars(select(AlertNotificationOutbox))).one()
    details = f"Alert manually resolved for event pattern: {HOST_KEY}"
    assert outbox.notification["extra_context"] == {"details": details}
    assert outbox.subject == f"[RESOLVED][error] 切断の繰り返し - {HOST_KEY}"
    assert outbox.body.endswith(f"Resource: {HOST_KEY}\nFired At: 2026-12-01T10:00:00+00:00\nResolved At: "
                                f"{outbox.notification['resolved_at']}\n\nDetails:\n{details}")


@pytest.mark.asyncio
async def test_history_and_timeline_for_host_key_are_unchanged(client: AsyncClient) -> None:
    """通知履歴の対象・タイムラインの行（対象で絞る・vCenter だけで絞る）が、ホストの鍵では変わらない。"""
    await _vcenter()
    await _host_event(T0 - timedelta(minutes=5))
    history_id = await _history(HOST_KEY)

    rows = (await client.get("/api/alerts/history")).json()["items"]
    row = next(r for r in rows if r["id"] == history_id)
    assert (row["vcenter_id"], row["entity_moid"], row["entity_name"]) == (str(VID), "host-9", "esxi-nine")
    assert row["context_key"] == HOST_KEY

    window = {"from": "2026-12-01T09:30:00Z", "to": "2026-12-01T10:30:00Z", "sources": ["alert"]}
    for body in (
        {**window, "vcenter_id": str(VID), "entity_moid": "host-9"},
        {**window, "vcenter_id": str(VID)},
        window,
    ):
        resp = await client.post("/api/incident-timeline/view", json=body)
        assert resp.status_code == 200, resp.text
        items = [i for i in resp.json()["items"] if i["id"] == f"alert:{history_id}"]
        assert len(items) == 1, body
        item = items[0]
        assert item["entity_name"] == "esxi-nine"
        assert item["entity_type"] == "HostSystem"
        assert item["vcenter_id"] == str(VID)
        assert item["ref"]["entity_moid"] == "host-9"
        assert item["detail"] == f"{FLAPPING.title} / 対象: esxi-nine (host-9) / {FLAPPING.description}"



# --- 共通の対象の鍵（@cluster/・@device/） -------------------------------------------------

CLUSTER_KEY = f"{VID}:@cluster/domain-c1:host-conn-flapping"
DEVICE_KEY = f"{VID}:@device/naa.600a01:pdl-device-lost"


async def _cluster(moid: str = "domain-c1", name: str = "cl-01") -> None:
    async with session_scope() as session:
        session.add(InventoryObject(
            vcenter_id=VID, moid=moid, entity_type="ClusterComputeResource", name=name,
            first_seen_at=T0 - timedelta(days=1),
        ))


def test_parse_event_pattern_scope() -> None:
    from vcenter_event_assistant.services.alerting.alert_eval_common import (
        EventPatternScope,
        event_pattern_scope_key,
        parse_event_pattern_scope,
    )

    assert parse_event_pattern_scope("@cluster/domain-c1") == EventPatternScope("cluster", "domain-c1")
    # デバイス ID は : や / を含み得る。最初の / だけで分ける。
    assert parse_event_pattern_scope("@device/naa.6:0/1") == EventPatternScope("device", "naa.6:0/1")
    for moid in ("host-9", "host:42", "domain-c1", "@cluster/", "@device/", "@unknown/x", "@cluster", ""):
        assert parse_event_pattern_scope(moid) is None, moid
    assert event_pattern_scope_key(VID, EventPatternScope("cluster", "domain-c1"), "host-conn-flapping") == CLUSTER_KEY


@pytest.mark.asyncio
async def test_history_names_shared_keys_without_an_entity_moid(client: AsyncClient) -> None:
    """共通の対象の鍵では entity_moid・entity_name を入れず（リンクを対象で絞らない）、scope_* を返す。"""
    await _vcenter()
    await _cluster()
    await _host_event(T0 - timedelta(minutes=5))
    host_id = await _history(HOST_KEY)
    cluster_id = await _history(CLUSTER_KEY)
    device_id = await _history(DEVICE_KEY)
    unnamed_id = await _history(f"{VID}:@cluster/domain-c9:host-conn-flapping")
    bad_id = await _history(f"{VID}:@other/x:host-conn-flapping")

    rows = {r["id"]: r for r in (await client.get("/api/alerts/history")).json()["items"]}
    fields = ("vcenter_id", "entity_moid", "entity_name", "scope_kind", "scope_value", "scope_name")
    assert {k: rows[host_id][k] for k in fields} == {
        "vcenter_id": str(VID), "entity_moid": "host-9", "entity_name": "esxi-nine",
        "scope_kind": None, "scope_value": None, "scope_name": None,
    }
    assert {k: rows[cluster_id][k] for k in fields} == {
        "vcenter_id": str(VID), "entity_moid": None, "entity_name": None,
        "scope_kind": "cluster", "scope_value": "domain-c1", "scope_name": "クラスタ cl-01",
    }
    assert {k: rows[device_id][k] for k in fields} == {
        "vcenter_id": str(VID), "entity_moid": None, "entity_name": None,
        "scope_kind": "device", "scope_value": "naa.600a01", "scope_name": "デバイス naa.600a01",
    }
    # 名前を引けないクラスタは moid を名前にする。
    assert rows[unnamed_id]["scope_name"] == "クラスタ domain-c9"
    # 知らない @ の鍵は、対象もまとまりも持たない（ホストの moid として扱わない）。
    assert {k: rows[bad_id][k] for k in fields} == {
        "vcenter_id": str(VID), "entity_moid": None, "entity_name": None,
        "scope_kind": None, "scope_value": None, "scope_name": None,
    }
    assert rows[cluster_id]["context_key"] == CLUSTER_KEY


@pytest.mark.asyncio
async def test_dashboard_firing_row_for_a_shared_key(client: AsyncClient) -> None:
    await _vcenter()
    await _cluster()
    await _history(CLUSTER_KEY, firing_state=True)
    rows = (await client.get("/api/dashboard/firing-alerts")).json()["items"]
    assert [
        (r["vcenter_id"], r["entity_moid"], r["entity_name"], r["scope_kind"], r["scope_value"], r["scope_name"])
        for r in rows
    ] == [(str(VID), None, None, "cluster", "domain-c1", "クラスタ cl-01")]


@pytest.mark.asyncio
async def test_timeline_rows_and_filters_for_shared_keys(client: AsyncClient) -> None:
    await _vcenter()
    await _cluster()
    await _host_event(T0 - timedelta(minutes=5))
    host_id = await _history(HOST_KEY)
    cluster_id = await _history(CLUSTER_KEY)
    device_id = await _history(DEVICE_KEY)
    window = {"from": "2026-12-01T09:30:00Z", "to": "2026-12-01T10:30:00Z", "sources": ["alert"]}

    async def ids(**extra: str) -> dict[str, dict]:
        resp = await client.post("/api/incident-timeline/view", json={**window, **extra})
        assert resp.status_code == 200, resp.text
        return {i["id"]: i for i in resp.json()["items"]}

    every = await ids(vcenter_id=str(VID))
    assert set(every) == {f"alert:{host_id}", f"alert:{cluster_id}", f"alert:{device_id}"}
    cluster = every[f"alert:{cluster_id}"]
    assert cluster["ref"]["entity_moid"] is None
    assert (cluster["ref"]["scope_kind"], cluster["ref"]["scope_value"]) == ("cluster", "domain-c1")
    assert cluster["detail"] == f"{FLAPPING.title} / 対象: クラスタ cl-01 / {FLAPPING.description}"
    assert cluster["vcenter_id"] == str(VID)
    assert cluster["entity_name"] is None
    device = every[f"alert:{device_id}"]
    assert (device["ref"]["scope_kind"], device["ref"]["scope_value"]) == ("device", "naa.600a01")
    assert "/ 対象: デバイス naa.600a01" in device["detail"]
    host = every[f"alert:{host_id}"]
    assert (host["ref"]["scope_kind"], host["ref"]["scope_value"]) == (None, None)

    # ホストで絞ると、そのホストのクラスタの鍵は含めない。クラスタで絞ると、クラスタの鍵が入る。
    assert set(await ids(vcenter_id=str(VID), entity_moid="host-9")) == {f"alert:{host_id}"}
    assert set(await ids(vcenter_id=str(VID), entity_moid="domain-c1")) == {f"alert:{cluster_id}"}
    # 鍵の真ん中そのもの（@…）を moid に渡しても、アラートは当たらない。
    assert set(await ids(vcenter_id=str(VID), entity_moid="@cluster/domain-c1")) == set()


@pytest.mark.asyncio
async def test_timeline_moid_validation_is_not_loosened_for_at_values(client: AsyncClient) -> None:
    await _vcenter()
    window = {"from": "2026-12-01T09:30:00Z", "to": "2026-12-01T10:30:00Z", "sources": ["alert"]}
    url = "/api/incident-timeline/view"
    no_vcenter = await client.post(url, json={**window, "entity_moid": "@cluster/domain-c1"})
    assert no_vcenter.status_code == 422
    too_long = await client.post(url, json={**window, "vcenter_id": str(VID), "entity_moid": "@" + "x" * 256})
    assert too_long.status_code == 422


@pytest.mark.asyncio
async def test_incident_copy_of_a_shared_key(client: AsyncClient) -> None:
    await _vcenter("調査先")
    await _cluster()
    cluster_id = await _history(CLUSTER_KEY)
    resp = await client.post("/api/incidents", json={
        "title": "まとまりの通知", "alerts": [{"id": cluster_id, "occurred_at": "2026-12-01T10:00:00Z"}],
    })
    assert resp.status_code == 201, resp.text
    (link,) = resp.json()["incident"]["alerts"]
    assert (link["context_key"], link["vcenter_id"], link["vcenter_name"]) == (CLUSTER_KEY, str(VID), "調査先")
    assert (link["entity_moid"], link["entity_name"]) == (None, "クラスタ cl-01")


@pytest.mark.asyncio
async def test_procedure_target_ignores_shared_keys_but_reads_old_host_keys(client: AsyncClient) -> None:
    """共通の対象の鍵からホストを取らない。古いホストの鍵は今どおり読み、新旧が混ざっても動く。"""
    from vcenter_event_assistant.auth.timeutil import utcnow
    from vcenter_event_assistant.db.models import (
        DiagnosticTarget,
        IncidentAlert,
        IncidentEvent,
        SSHConnection,
        SSHCredential,
    )
    from vcenter_event_assistant.services.diagnostics.procedures import read_procedure_candidates

    await _vcenter()
    created = await client.post("/api/incidents", json={"title": "手順"})
    incident_id = uuid.UUID(created.json()["incident"]["id"])
    now = utcnow()
    async with session_scope() as session:
        credential = SSHCredential(name="診断用", purpose="diagnostics", private_key="非公開", public_key="公開鍵")
        session.add(credential)
        await session.flush()
        connection = SSHConnection(
            name="診断用", purpose="diagnostics", host="ssh.test", username="u", credential_id=credential.id,
        )
        session.add(connection)
        await session.flush()
        target = DiagnosticTarget(
            vcenter_id=VID, product="esxi", host_moid="host-3", host_name="ESXi 3", ssh_connection_id=connection.id,
            created_by="admin", updated_by="admin", created_at=now, updated_at=now,
        )
        session.add(target)

        def alert(source_id: int, key: str) -> IncidentAlert:
            return IncidentAlert(
                incident_id=incident_id, alert_history_id=source_id, rule_id=1, rule_type="event_pattern",
                alert_level="error", state="firing", context_key=key, occurred_at=now, added_by="op", added_at=now,
            )

        session.add_all([
            alert(1, f"{VID}:@cluster/domain-c1:host-conn-flapping"),
            alert(2, f"{VID}:@device/naa.1:apd-timeout"),
            alert(3, f"{VID}:host-3:host-reconnect-failed"),
            IncidentEvent(
                incident_id=incident_id, event_id=1, vcenter_id=VID, collector_id="test", vmware_key=1,
                vcenter_name="vc", occurred_at=now, event_type="vim.event.HostConnectionLostEvent", notable_score=0,
                entity_type="HostSystem", entity_moid="host-3", message="m", added_by="op", added_at=now,
            ),
        ])
        await session.flush()
        target_id = target.id

    async with session_scope() as session:
        candidates = {c.pattern.id: c for c in await read_procedure_candidates(session, incident_id)}
    # 切断の繰り返しは、クラスタの鍵と host-3 のイベント。ホストはイベントの 1 台だけなので選べる。
    flapping = candidates["host-conn-flapping"]
    assert flapping.target is not None and flapping.target.id == target_id
    assert [r.kind for r in flapping.reasons] == ["alert", "event"]
    # デバイスの鍵だけの APD は、ホストを決めない。
    assert candidates["apd-timeout"].target is None
    # 古いホストの鍵は今どおり読む。
    reconnect = candidates["host-reconnect-failed"]
    assert reconnect.target is not None and reconnect.target.id == target_id


@pytest.mark.asyncio
async def test_templates_use_resource_label_for_shared_keys(settings, tmp_path) -> None:
    await _vcenter()
    await _cluster()
    async with session_scope() as session:
        rule = AlertRule(name="切断の繰り返し", rule_type="event_pattern", alert_level="error", config={})
        session.add(rule)
        await session.flush()
        pending = PendingAlertNotification(**{**_pending(CLUSTER_KEY).__dict__, "rule_id": rule.id})
        await enqueue_notification(session, settings, pending)
        # 評価（F2）が台数つきの名前を渡したときは、それを使う。
        extra = {"details": "本文", "resource_label": "デバイス naa.600a01（ホスト 3 台）"}
        labelled = PendingAlertNotification(**{**_pending(DEVICE_KEY, extra=extra).__dict__, "rule_id": rule.id})
        await enqueue_notification(session, settings, labelled)
    async with session_scope() as session:
        stmt = select(AlertNotificationOutbox).order_by(AlertNotificationOutbox.history_id)
        cluster, device = (await session.scalars(stmt)).all()
    assert cluster.subject == "[FIRING][error] 切断の繰り返し - クラスタ cl-01"
    assert "\nResource: クラスタ cl-01\n" in cluster.body
    assert cluster.notification["context_key"] == CLUSTER_KEY
    assert cluster.notification["extra_context"] == {"details": "本文", "resource_label": "クラスタ cl-01"}
    assert device.subject == "[FIRING][error] 切断の繰り返し - デバイス naa.600a01（ホスト 3 台）"

    # 利用者のテンプレートは、今の変数（context_key）のまま動く。
    custom = tmp_path / "firing.j2"
    custom.write_text("{{ context_key }} / {{ resource_label }}\nbody", encoding="utf-8")
    renderer = NotificationRenderer(settings.model_copy(update={"alert_template_firing_path": str(custom)}))
    rule = AlertRule(name="r", rule_type="event_pattern", alert_level="error")
    state = AlertState(state="firing", context_key=CLUSTER_KEY, fired_at=T0)
    subject, _ = renderer.render(rule, state, {"context_key": CLUSTER_KEY, "resource_label": "クラスタ cl-01"})
    assert subject == f"{CLUSTER_KEY} / クラスタ cl-01"
    assert renderer.render(rule, state, {"context_key": HOST_KEY})[0] == f"{HOST_KEY} / {HOST_KEY}"


@pytest.mark.asyncio
async def test_manual_resolve_text_names_a_shared_key(settings) -> None:
    await _vcenter()
    await _cluster()
    history_id = await _history(CLUSTER_KEY, firing_state=True, rule_name="切断の繰り返し")
    async with session_scope() as session:
        rule_id = (await session.get(AlertHistory, history_id)).rule_id
    await AlertEvaluator(settings).resolve_event_alert_manually(rule_id, CLUSTER_KEY)
    async with session_scope() as session:
        outbox = (await session.scalars(select(AlertNotificationOutbox))).one()
    assert outbox.notification["extra_context"] == {
        "details": f"Alert manually resolved for event pattern: {CLUSTER_KEY} (クラスタ cl-01)",
        "resource_label": "クラスタ cl-01",
    }
    assert outbox.subject == "[RESOLVED][error] 切断の繰り返し - クラスタ cl-01"


@pytest.mark.asyncio
async def test_pattern_material_skips_at_moids_with_a_warning(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``@`` で始まる moid の行は、まとめの設定に関係なく材料から除き、同じ組では 1 プロセスで 1 回だけ警告する。"""
    from vcenter_event_assistant.services.event_patterns import query
    from vcenter_event_assistant.services.event_patterns.query import query_event_patterns

    monkeypatch.setattr(query, "_WARNED_RESERVED_MOIDS", set())
    await _vcenter()
    for minutes in (0, 2, 4, 6):
        await _host_event(T0 + timedelta(minutes=minutes), moid="@cluster/domain-c1", name="weird")
        await _host_event(T0 + timedelta(minutes=minutes), moid="host-9", name="esxi-nine")

    async def warnings_of_one_read() -> list[str]:
        caplog.clear()
        async with session_scope() as session:
            with caplog.at_level(logging.WARNING):
                result = await query_event_patterns(
                    session, T0 - timedelta(hours=1), T0 + timedelta(hours=1), vcenter_id=VID, entity_moid=None,
                    patterns=[FLAPPING],
                )
                detections = result.detections
        assert {d.entity_moid for d in detections} == {"host-9"}
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    first = await warnings_of_one_read()
    assert any("@cluster/domain-c1" in message for message in first), first
    # 評価や画面を開くたびに繰り返さない。
    assert await warnings_of_one_read() == []
    # 新しい moid は警告する。覚える組には上限があり、超えたら覚え直す（増え続けない）。
    await _host_event(T0 + timedelta(minutes=8), moid="@other", name="weird")
    second = await warnings_of_one_read()
    assert len(second) == 1 and "@other" in second[0] and "@cluster/domain-c1" not in second[0], second
    monkeypatch.setattr(query, "_WARNED_RESERVED_MOIDS_LIMIT", 2)
    await _host_event(T0 + timedelta(minutes=9), moid="@third", name="weird")
    assert any("@third" in message for message in await warnings_of_one_read())
    assert len(query._WARNED_RESERVED_MOIDS) <= 2


# --- 登録したときの表記（alert_history.resource_label、Issue #573 の PR F2） -------------------

LABEL = "クラスタ cl-01（ホスト 16 台）"


@pytest.mark.asyncio
async def test_stored_label_is_shown_for_shared_keys_in_history_timeline_and_incident(client: AsyncClient) -> None:
    """通知した文面と同じ表記（台数つき）を出す。列が NULL の行（列を足す前の行）は今までどおり名前を引く。"""
    await _vcenter()
    await _cluster()
    labelled = await _history(CLUSTER_KEY, resource_label=LABEL)
    old = await _history(CLUSTER_KEY)
    rows = {r["id"]: r for r in (await client.get("/api/alerts/history")).json()["items"]}
    assert (rows[labelled]["scope_name"], rows[old]["scope_name"]) == (LABEL, "クラスタ cl-01")

    window = {"from": "2026-12-01T09:30:00Z", "to": "2026-12-01T10:30:00Z", "sources": ["alert"]}
    resp = await client.post("/api/incident-timeline/view", json={**window, "vcenter_id": str(VID)})
    items = {i["id"]: i for i in resp.json()["items"]}
    assert f"/ 対象: {LABEL} /" in items[f"alert:{labelled}"]["detail"]
    assert "/ 対象: クラスタ cl-01 /" in items[f"alert:{old}"]["detail"]

    resp = await client.post("/api/incidents", json={
        "title": "まとまりの通知", "alerts": [{"id": labelled, "occurred_at": "2026-12-01T10:00:00Z"}],
    })
    assert resp.status_code == 201, resp.text
    (link,) = resp.json()["incident"]["alerts"]
    assert (link["entity_moid"], link["entity_name"]) == (None, LABEL)


@pytest.mark.asyncio
async def test_dashboard_firing_row_shows_the_label_of_the_current_firing(client: AsyncClient) -> None:
    """概要の行は、今の発火で通知した表記（状態に持つ）を出す。通知履歴のほかの行の表記は当たらない。"""
    await _vcenter()
    await _cluster()
    first = await _history(CLUSTER_KEY, firing_state=True, resource_label="クラスタ cl-01（ホスト 2 台）",
                           state_label=LABEL)
    async with session_scope() as session:
        rule_id = (await session.get(AlertHistory, first)).rule_id
    # 前の発火の通知で、配信のやり直しで時刻が今の通知より後に進んだ行と、手動の解消の行。
    await _history(CLUSTER_KEY, T0 + timedelta(minutes=20), rule_id=rule_id, resource_label="クラスタ cl-01（ホスト 5 台）")
    await _history(
        CLUSTER_KEY, T0 + timedelta(minutes=25), rule_id=rule_id, state="resolved",
        resource_label="クラスタ cl-01（ホスト 7 台）",
    )
    # 別のルールの同じ鍵の表記も混ぜない。
    await _history(CLUSTER_KEY, T0 + timedelta(minutes=30), resource_label="クラスタ cl-01（ホスト 99 台）")
    rows = (await client.get("/api/dashboard/firing-alerts")).json()["items"]
    assert [r["scope_name"] for r in rows] == [LABEL]


@pytest.mark.asyncio
async def test_dashboard_firing_row_without_a_row_label_does_not_show_an_old_count(client: AsyncClient) -> None:
    """行に表記が無いとき（列を足す前の行など）は、通知履歴の前の発火の台数を出さず、名前を引く。"""
    await _vcenter()
    await _cluster()
    # 前の発火の通知（3 台）で、配信のやり直しで時刻が後に進んだ行。行には表記が無い。
    await _history(
        CLUSTER_KEY, T0 + timedelta(minutes=30), firing_state=True, resource_label="クラスタ cl-01（ホスト 3 台）",
    )
    rows = (await client.get("/api/dashboard/firing-alerts")).json()["items"]
    assert [r["scope_name"] for r in rows] == ["クラスタ cl-01"]


@pytest.mark.asyncio
async def test_dashboard_firing_row_without_a_stored_label_reads_the_name(client: AsyncClient) -> None:
    await _vcenter()
    await _cluster()
    await _host_event(T0 - timedelta(minutes=5))
    await _history(CLUSTER_KEY, firing_state=True)
    await _history(HOST_KEY, firing_state=True)
    rows = (await client.get("/api/dashboard/firing-alerts")).json()["items"]
    assert sorted(((r["entity_name"], r["scope_name"]) for r in rows), key=repr) == sorted(
        [(None, "クラスタ cl-01"), ("esxi-nine", None)], key=repr,
    )


@pytest.mark.asyncio
async def test_manual_resolve_of_a_shared_key_uses_the_row_label(settings) -> None:
    """手動の解消の本文と履歴の表記は、行の今の表記（今のメンバーの台数）。最後の通知の台数は古いことがある。"""
    await _vcenter()
    await _cluster()
    history_id = await _history(
        CLUSTER_KEY, firing_state=True, resource_label="クラスタ cl-01（ホスト 3 台）", state_label=LABEL,
    )
    async with session_scope() as session:
        rule_id = (await session.get(AlertHistory, history_id)).rule_id
    await AlertEvaluator(settings).resolve_event_alert_manually(rule_id, CLUSTER_KEY)
    async with session_scope() as session:
        outbox = (await session.scalars(select(AlertNotificationOutbox))).one()
        resolved = await session.get(AlertHistory, outbox.history_id)
    assert outbox.subject.endswith(f" - {LABEL}")
    assert resolved.resource_label == LABEL
