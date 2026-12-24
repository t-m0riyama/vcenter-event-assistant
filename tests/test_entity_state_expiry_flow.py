"""期限の状態のアラート（Issue #576 の PR C2）が作った行を、読む側（履歴から LLM のプレビューまで）に通すテスト。

状態の移り方は ``tests/services/alerting/test_entity_state_expiry_alerts.py``。
"""

from __future__ import annotations

import re
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from zipfile import ZipFile

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tests.test_entity_state_alert_flow import _get, _timeline
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertRule,
    AlertState,
    IncidentTimelineManualSnapshot,
    InventoryEntityState,
    InventoryObject,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.settings import get_settings

INSTANCE, OTHER = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555"
CONDITIONS = ["host_certificate", "vcenter_certificate", "license"]


@pytest.fixture
async def fired(client: AsyncClient, monkeypatch) -> uuid.UUID:
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    now = datetime.now(timezone.utc) - timedelta(minutes=1)  # 期間が 1 秒に満たないと、要約のプレビューは 409 になる
    near, past = ((now + timedelta(days=days)).isoformat() for days in (10, -10))

    def license_value(target: str, assignee: str, **extra) -> dict:
        return {
            "license_name": "CANARY-license", "edition_key": "CANARY-edition", "evaluation": False, "target": target,
            "entity_name": assignee, "expires_at": near, "expiration": "date", **extra,
        }

    values = {
        ("host-1", "host.certificate", ""): {"not_after": past, "status": "expired"},
        ("ServiceInstance", "vcenter.certificate", ""): {"not_after": near, "source": "tls_peer"},
        ("ServiceInstance", "vcenter.licenses", ""): {"assignments": 6, "dropped": 0},
        ("ServiceInstance", "vcenter.license", INSTANCE): license_value("vcenter", "CANARY-display"),
        ("ServiceInstance", "vcenter.license", "host-1"): license_value("host", "esx01"),
        ("ServiceInstance", "vcenter.license", "host-1#2"): license_value("host", "esx01", license_name="CANARY-second"),
        ("ServiceInstance", "vcenter.license", OTHER): license_value("other", OTHER),
        ("ServiceInstance", "vcenter.license", "88888888-other"): license_value("other", "secret-product"),
        ("ServiceInstance", "vcenter.license", "domain-c77"): license_value("cluster", "secret-cluster"),
    }
    async with session_scope() as session:
        vc = VCenter(name="vc01", host="h", port=443, username="u", password="p")
        session.add(vc)
        await session.flush()
        vid = vc.id
        session.add_all([
            InventorySyncState(
                vcenter_id=vid, first_success_at=now, last_started_at=now, last_success_at=now,
                state_first_success_at=now, state_last_started_at=now, state_last_success_at=now,
            ),
            InventoryObject(vcenter_id=vid, moid="host-1", name="esx01", entity_type="HostSystem", first_seen_at=now),
            *(InventoryEntityState(
                vcenter_id=vid, moid=moid, entity_type="HostSystem" if moid == "host-1" else moid, entity_name="x", key=key,
                element=element, format=1, value=value, value_hash="h", verified_at=now,
            ) for (moid, key, element), value in values.items()),
        ])
    response = await client.post("/api/alerts/rules", json={
        "name": "期限", "rule_type": "entity_state", "alert_level": "error",
        "config": {"conditions": CONDITIONS, "expiry_days": 14, "capture_evidence": True},
    })
    assert response.status_code == 201, response.text
    with monkeypatch.context() as patch:
        patch.setattr(notification_outbox, "utc_now", lambda: now)
        await AlertEvaluator(get_settings().model_copy(update={"scheduler_enabled": True})).evaluate_all()
    yield vid
    monkeypatch.undo()
    get_settings.cache_clear()


async def test_expiry_rows_reach_every_reader_without_the_ids(client: AsyncClient, fired: uuid.UUID) -> None:
    host, plain = ("host-1", "esx01", "esx01（vc01）"), (None, None, "vc01")
    history = (await _get(client, "/api/alerts/history"))["items"]
    assert sorted((r["condition"], r["stage"], r["target_label"], r["entity_moid"] or "") for r in history) == sorted([
        ("host_certificate", "expired", host[2], "host-1"), ("vcenter_certificate", "expiring", "vc01", ""),
        ("license", "expiring", host[2], "host-1"),
        ("license", "expiring", "vc01", ""), ("license", "expiring", "vc01", ""),
        ("license", "expiring", "secret-product（vc01）", ""), ("license", "expiring", "secret-cluster（vc01）", "domain-c77"),
    ])
    assert {(r["entity_moid"], r["entity_name"], r["target_label"]) for r in history} == {
        host, plain, (None, None, "secret-product（vc01）"), ("domain-c77", "secret-cluster", "secret-cluster（vc01）"),
    }
    assert not any(row["can_resolve"] for row in history)
    shown = [text for row in history for text in (row["target_label"], row["condition"], row["stage"])]

    firing = await _get(client, "/api/dashboard/firing-alerts")
    assert {(item["vcenter_name"], item["entity_moid"], item["target_label"]) for item in firing["items"]} <= {
        ("vc01", "host-1", "esx01（vc01）"), ("vc01", None, "vc01"), ("vc01", None, "secret-product（vc01）"),
        ("vc01", "domain-c77", "secret-cluster（vc01）"),
    }
    attention = await _get(client, "/api/dashboard/attention", fired_after_id=0)
    assert (attention["firing_alerts"], attention["new_fired"]["total"]) == (7, 7)
    shown += [item[key] for item in attention["new_fired"]["items"] for key in ("target_label", "condition") if key in item]
    entity = await _get(client, "/api/entities/alerts", vcenter_id=str(fired), entity_moid="host-1")
    assert sorted((item["condition"], item["stage"]) for item in entity["items"]) == [
        ("host_certificate", "expired"), ("license", "expiring"),
    ]

    items = (await _timeline(client, vcenter_id=str(fired)))["items"]
    assert len(items) == 7 and not any(item["ref"].get("event_type") for item in items)
    shown += [text for item in items for text in (item["title"], item["detail"])]

    async with session_scope() as session:
        snapshots = list(await session.scalars(select(IncidentTimelineManualSnapshot)))
    assert {s.operator_note for s in snapshots} == {
        f"自動スナップショット: 期限 ({target})" for target in (
            "esx01（vc01） / host_certificate", "vc01 / vcenter_certificate", "vc01 / license", "esx01（vc01） / license",
            "secret-product（vc01） / license", "secret-cluster（vc01） / license",
        )
    }
    # 材料は、ホストの期限では moid、vCenter 単位の期限では vCenter だけで絞る
    assert {(s.view_request_payload["vcenter_id"], s.view_request_payload["entity_moid"]) for s in snapshots} == {
        (str(fired), "host-1"), (str(fired), None), (str(fired), "domain-c77"),
    }
    details = [s.trigger_evidence["details"] for s in snapshots]
    # 同じホストの 2 件の割り当ては 1 件にまとめ、本文に両方の名前を書く
    assert [("CANARY-license" in text, "CANARY-second" in text) for text in details if "ホスト esx01" in text] == [(True, True)]
    shown += [s.operator_note for s in snapshots]

    response = await client.post("/api/incidents", json={"title": "t", "alerts": [
        {"id": row["id"], "occurred_at": row["occurred_at"]} for row in history
    ]})
    assert response.status_code == 201, response.text
    incident = response.json()["incident"]
    copies = sorted((copy["entity_name"], copy["condition"], copy["stage"]) for copy in incident["alerts"])
    assert copies == sorted([
        ("esx01", "host_certificate", "expired"), ("vc01", "vcenter_certificate", "expiring"),
        ("esx01", "license", "expiring"), *[("vc01", "license", "expiring")] * 2,
        ("secret-product（vc01）", "license", "expiring"), ("secret-cluster", "license", "expiring"),
    ])
    export = await client.get(f"/api/incidents/{incident['id']}/export", params={"format": "zip"})
    with ZipFile(io.BytesIO(export.content)) as archive:
        report = archive.read("report.md").decode()
    shown.append(report.split("## 紐付けた通知\n", 1)[1].split("\n## ", 1)[0])
    assert "` esx01 ` / ` host_certificate `" in shown[-1]
    assert not [text for text in [*shown, *details] for word in (
        str(fired), INSTANCE, OTHER, "ServiceInstance", "#2", "88888888-other", "CANARY-edition", "CANARY-display",
    ) if word in text]
    assert not [text for text in shown if "CANARY" in text]  # ライセンスの名前は、通知の本文（details）だけ

    preview = await client.post(f"/api/incidents/{incident['id']}/llm-texts/preview", json={
        "kind": "investigation_summary", "target_scope": "all",
    })
    assert preview.status_code == 200, preview.text
    payload = preview.json()["payload"]
    sent = json.dumps(payload, ensure_ascii=False)
    assert not [text for text in (
        str(fired), INSTANCE, OTHER, "ServiceInstance", "vc01", "esx01", "host-1", "secret-", "domain-c77", "88888888", "CANARY", "stage", "expir", "期限", "ライセンス",
        "条件", *CONDITIONS, *(row["context_key"] for row in history),
    ) if text in sent]
    assert len(payload["alerts"]) == 7
    # 種類の値は、種類の欄でだけ送る（2026-12-25 の決定）。ほかの欄には出ない。
    assert {alert["rule_type"] for alert in payload["alerts"]} == {"entity_state"}
    assert sent.count("entity_state") == len(re.findall(r'"(?:alert_)?rule_type": "entity_state"', sent)) > 0


async def test_mock_sync_fires_the_expiry_rule(client: AsyncClient) -> None:
    """模擬の同期（本物の保存の経路）が残した記録で、期限の種のルールが 1 回の観測で発火する。"""
    from vcenter_event_assistant.dev.mock_mode_seed import run_mock_mode_seed_if_enabled
    from vcenter_event_assistant.services import inventory
    from vcenter_event_assistant.settings_binding import bind_settings

    settings = get_settings().model_copy(update={"mock_mode": True, "scheduler_enabled": True})
    bind_settings(settings)
    try:
        await run_mock_mode_seed_if_enabled()
        await inventory.sync_inventory(settings)
        await AlertEvaluator(settings).evaluate_all()
        async with session_scope() as session:
            rule = await session.scalar(select(AlertRule.id).where(AlertRule.name == "mock-demo-entity-state-expiry"))
            fired = (await session.execute(
                select(AlertHistory.condition, AlertHistory.stage, AlertHistory.state).where(AlertHistory.rule_id == rule)
            )).all()
            open_rows = await session.scalars(select(AlertState.condition).where(AlertState.rule_id == rule))
    finally:
        bind_settings(get_settings())
    assert {tuple(row) for row in fired} == {("host_certificate", "expired", "firing"), ("license", "expiring", "firing")}
    assert set(open_rows) == {"host_certificate", "license"}
