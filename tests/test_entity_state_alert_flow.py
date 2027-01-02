"""状態のアラート（Issue #576 の PR C1b）の、API の検証と、評価が作った行を読む側まで通すテスト。

行は ``AlertEvaluator`` に作らせる。状態の移り方は ``tests/services/alerting/test_entity_state_alerts.py``。
"""

from __future__ import annotations

import io
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertRule,
    IncidentTimelineManualSnapshot,
    InventoryEntityState,
    InventoryObject,
    InventoryStorageSyncState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import alert_eval_entity_state, notification_outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.entity_state_judgement import STATE_CONDITIONS
from vcenter_event_assistant.settings import get_settings

CONDITIONS = ["time_skew", "ntp_no_servers", "ntp_not_running", "mount_inaccessible"]
VALUES = {
    # 送る材料の全文に無いことを見るので、時刻の秒（0〜59）に現れない値にする。
    ("host.time", ""): {"skew_seconds": 75.5, "threshold_seconds": 30, "exceeds": True},
    ("host.ntp", ""): {"protocol": "ntp", "servers": ["CANARY-ntp"], "server_count": 1, "running": False, "ptp_running": None},
    ("storage.mount", "CANARY-datastore"): {"mounted": True, "accessible": False, "datastore_type": "NFS"},
}


async def _observe(vid: uuid.UUID, at: datetime) -> None:
    """1 台のホストの、時刻のずれ・止まった NTP・届かないマウントを、``at`` の同期が記録した形で残す。"""
    async with session_scope() as session:
        await session.execute(delete(InventoryEntityState).where(InventoryEntityState.vcenter_id == vid))
        await session.merge(InventorySyncState(
            vcenter_id=vid, first_success_at=at, last_started_at=at, last_success_at=at,
            state_first_success_at=at, state_last_started_at=at, state_last_success_at=at,
        ))
        await session.merge(InventoryStorageSyncState(
            vcenter_id=vid, mount_first_success_at=at, mount_last_started_at=at, mount_last_success_at=at,
        ))
        known = set(await session.scalars(select(InventoryObject.moid).where(InventoryObject.vcenter_id == vid)))
        if "host-1" not in known:
            session.add(InventoryObject(
                vcenter_id=vid, moid="host-1", name="esx01", entity_type="HostSystem", first_seen_at=at,
            ))
        session.add_all([
            InventoryEntityState(
                vcenter_id=vid, moid="host-1", entity_type="HostSystem", entity_name="esx01", key=key, element=element,
                format=1, value=value, value_hash="h", verified_at=at,
            )
            for (key, element), value in VALUES.items()
        ])


@pytest.fixture
async def fired(client: AsyncClient, monkeypatch) -> tuple[uuid.UUID, dict]:
    """vCenter 1 つと、3 つの条件で発火したルール。"""
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    async with session_scope() as session:
        vc = VCenter(name="vc01", host="h", port=443, username="u", password="p")
        session.add(vc)
        await session.flush()
        vid = vc.id
    response = await client.post("/api/alerts/rules", json={
        "name": "ホストの状態", "rule_type": "entity_state", "alert_level": "error",
        "config": {"conditions": CONDITIONS, "capture_evidence": True},
    })
    assert response.status_code == 201, response.text
    settings = get_settings().model_copy(update={"scheduler_enabled": True})
    now = datetime.now(timezone.utc)
    for minutes in (12, 1):
        at = now - timedelta(minutes=minutes)
        monkeypatch.setattr(notification_outbox, "utc_now", lambda at=at: at)
        await _observe(vid, at)
        await AlertEvaluator(settings).evaluate_all()
    monkeypatch.undo()
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    yield vid, response.json()
    monkeypatch.undo()
    get_settings.cache_clear()


async def _get(client: AsyncClient, path: str, **params) -> dict:
    response = await client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def _timeline(client: AsyncClient, **extra) -> dict:
    now = datetime.now(timezone.utc)
    response = await client.post("/api/incident-timeline/view", json={
        "from": (now - timedelta(minutes=30)).isoformat(), "to": (now + timedelta(minutes=1)).isoformat(),
        "sources": ["alert"], **extra,
    })
    assert response.status_code == 200, response.text
    return response.json()


async def test_evaluated_rows_reach_every_reader_without_the_key(client: AsyncClient, fired) -> None:
    vid, _ = fired
    met = {"time_skew", "ntp_not_running", "mount_inaccessible"}
    shown: list[str] = []  # 画面と資料に出す文。UUID・NTP のサーバー名・データストア名を含まないことを最後に確かめる

    history = (await _get(client, "/api/alerts/history"))["items"]
    assert {(r["vcenter_id"], r["entity_moid"], r["entity_name"], r["target_label"], r["condition"]) for r in history} == {
        (str(vid), "host-1", "esx01", "esx01（vc01）", condition) for condition in met
    }
    assert not any(row["can_resolve"] or "resolves_silently" in row or "stage" in row for row in history)
    shown += [text for row in history for text in (row["target_label"], row["condition"])]

    # 概要の件数と新着、対象の詳細
    firing = await _get(client, "/api/dashboard/firing-alerts")
    assert {(item["vcenter_name"], item["entity_moid"], item["target_label"]) for item in firing["items"]} == {
        ("vc01", "host-1", "esx01（vc01）"),
    }
    attention = await _get(client, "/api/dashboard/attention", fired_after_id=0)
    assert (attention["firing_alerts"], attention["new_fired"]["total"]) == (3, 3)
    entity = await _get(client, "/api/entities/alerts", vcenter_id=str(vid), entity_moid="host-1")
    assert entity["enabled_rule_count"] == 1
    assert {item["condition"] for item in entity["items"]} == met

    # タイムライン（vCenter と対象の絞り込みを含む）
    items = (await _timeline(client, vcenter_id=str(vid), entity_moid="host-1"))["items"]
    assert {item["detail"] for item in items} == {f"条件: {condition} / 対象: esx01 (host-1)" for condition in met}
    assert not any(item["ref"].get("event_type") for item in items)
    assert (await _timeline(client, vcenter_id=str(uuid.uuid4())))["items"] == []
    shown += [text for item in items for text in (item["title"], item["detail"])]

    # 自動スナップショットのメモと根拠。材料は、対象の vCenter と moid で絞る
    async with session_scope() as session:
        snapshots = list(await session.scalars(select(IncidentTimelineManualSnapshot)))
    assert {s.operator_note for s in snapshots} == {
        f"自動スナップショット: ホストの状態 (esx01（vc01） / {condition})" for condition in met
    }
    assert {(s.view_request_payload["vcenter_id"], s.view_request_payload["entity_moid"]) for s in snapshots} == {
        (str(vid), "host-1"),
    }
    details = [s.trigger_evidence["details"] for s in snapshots]
    assert any("75.50 秒進んでいます" in text for text in details) and any("1 件あります" in text for text in details)
    shown += [s.operator_note for s in snapshots] + details

    # インシデントの写しと、調査資料の報告書
    response = await client.post("/api/incidents", json={"title": "t", "alerts": [
        {"id": row["id"], "occurred_at": row["occurred_at"]} for row in history
    ]})
    assert response.status_code == 201, response.text
    incident = response.json()["incident"]
    assert {(copy["entity_name"], copy["condition"]) for copy in incident["alerts"]} == {("esx01", c) for c in met}
    export = await client.get(f"/api/incidents/{incident['id']}/export", params={"format": "zip"})
    with ZipFile(io.BytesIO(export.content)) as archive:
        report = archive.read("report.md").decode()
    assert "` esx01 ` / ` time_skew `" in report
    shown.append(report.split("## 紐付けた通知\n", 1)[1].split("\n## ", 1)[0])
    assert not [text for text in shown if str(vid) in text or "CANARY" in text]

    # 外部の LLM に送る材料に、名前・鍵・表記・条件の ID・本文が入らない
    preview = await client.post(f"/api/incidents/{incident['id']}/llm-texts/preview", json={
        "kind": "investigation_summary", "target_scope": "all",
    })
    assert preview.status_code == 200, preview.text
    payload = preview.json()["payload"]
    sent = json.dumps(payload, ensure_ascii=False)
    assert not [text for text in (
        str(vid), "vc01", "esx01", "host-1", "（", "CANARY", "stage", "ホストの状態", "75.5", "NTP", "条件", *CONDITIONS,
        *(row["context_key"] for row in history),
    ) if text in sent]
    assert len(payload["alerts"]) == 3
    alerts = [item for timeline in payload["timelines"] for item in timeline["items"] if item["kind"] == "alert"]
    assert len(alerts) == 3 and all(item["ref"].get("event_type") is None for item in alerts)
    # 種類の値は、種類の欄でだけ送る（2026-12-25 の決定）。ほかの欄には出ない。
    assert [alert["rule_type"] for alert in payload["alerts"]] == ["entity_state"] * 3
    assert [item["ref"]["alert_rule_type"] for item in alerts] == ["entity_state"] * 3
    def _where(node, path=""):
        if isinstance(node, dict):
            return [hit for key, value in node.items() for hit in _where(value, f"{path}.{key}")]
        if isinstance(node, list):
            return [hit for index, value in enumerate(node) for hit in _where(value, f"{path}[{index}]")]
        return [path] if isinstance(node, str) and "entity_state" in node else []
    places = _where(payload)
    assert len(places) >= 6 and all(place.endswith((".rule_type", ".ref.alert_rule_type")) for place in places), places


async def test_manual_resolve_is_refused(client: AsyncClient, fired) -> None:
    _, rule = fired
    row = (await _get(client, "/api/alerts/history"))["items"][0]
    response = await client.post("/api/alerts/states/resolve", json={
        "rule_id": rule["id"], "context_key": row["context_key"],
    })
    assert response.status_code == 400, response.text
    assert (await _get(client, "/api/dashboard/attention"))["firing_alerts"] == 3


async def test_enabled_rule_count_ignores_a_disabled_rule(client: AsyncClient, fired) -> None:
    vid, rule = fired
    async with session_scope() as session:
        (await session.get(AlertRule, rule["id"])).is_enabled = False
    entity = await _get(client, "/api/entities/alerts", vcenter_id=str(vid), entity_moid="host-1")
    assert (entity["enabled_rule_count"], entity["items"]) == (0, [])


MUST_BE_ARRAY = "entity_state config.conditions must be a non-empty array of strings"


@pytest.mark.parametrize(("rule_type", "config", "error"), [
    ("entity_state", {"conditions": ["time_skew"]}, None),
    ("entity_state", {"conditions": CONDITIONS, "capture_evidence": True}, None),
    *(("entity_state", {"conditions": value}, MUST_BE_ARRAY) for value in ([], None, "time_skew", {}, [1], [["time_skew"]])),
    ("entity_state", {}, MUST_BE_ARRAY),
    ("entity_state", {"conditions": ["time_skew", "future_condition"]}, "unknown entity_state conditions: future_condition"),
    # センサーの重さ（PR C4）。センサーの条件が無ければ効かないので、下の「受け付けない項目」と同じに断る
    ("entity_state", {"conditions": ["time_skew", "sensor"]}, None),
    *(("entity_state", {"conditions": ["sensor"], "sensor_level": level}, None) for level in ("red", "yellow")),
    *(("entity_state", {"conditions": ["sensor"], "sensor_level": level}, 'entity_state config.sensor_level must be "red" or "yellow"')
      for level in ("green", "Red", "", 1, None, ["red"], {})),
    ("entity_state", {"conditions": ["sensor"], "expiry_days": 30}, "entity_state config does not accept: expiry_days"),
    ("entity_state", {"conditions": ["license"], "sensor_level": "red"}, "entity_state config does not accept: sensor_level"),
    *((kind, {**config, "sensor_level": "red"}, "config.sensor_level is only for entity_state rules") for kind, config in (
        ("event_score", {"threshold": 60}), ("metric_threshold", {"metric_key": "x", "threshold": 1}), ("event_pattern", {}),
    )),
    # 期限の日数（PR C2）。期限の条件が無ければ効かないので、下の「受け付けない項目」と同じに断る
    ("entity_state", {"conditions": ["host_certificate", "vcenter_certificate", "license"]}, None),
    *(("entity_state", {"conditions": ["time_skew", "license"], "expiry_days": days}, None) for days in (1, 3650)),
    *(("entity_state", {"conditions": ["license"], "expiry_days": days}, "entity_state config.expiry_days must be an integer in 1..3650")
      for days in (0, 3651, -1, 30.0, "30", True, None)),
    *((kind, {**config, "expiry_days": 30}, "config.expiry_days is only for entity_state rules") for kind, config in (
        ("event_score", {"threshold": 60}), ("metric_threshold", {"metric_key": "x", "threshold": 1}), ("event_pattern", {}),
    )),
    *(("entity_state", {"conditions": ["time_skew"], key: value}, f"entity_state config does not accept: {key}") for key, value in (
        ("expiry_days", 30), ("sensor_level", "red"), ("threshold", 60), ("cooldown_minutes", 10),
    )),
    ("entity_state", {"conditions": ["time_skew"], "key_by": "entity"}, "config.key_by is only for event_score rules"),
    ("event_score", {"threshold": 60, "conditions": ["time_skew"]}, "config.conditions is only for entity_state rules"),
    ("metric_threshold", {"metric_key": "x", "threshold": 1, "conditions": []}, "config.conditions is only for entity_state rules"),
    ("event_pattern", {"conditions": ["time_skew"]}, "config.conditions is only for entity_state rules"),
])
async def test_conditions_are_validated_on_create_patch_and_import(client: AsyncClient, rule_type, config, error) -> None:
    valid = {
        "entity_state": {"conditions": ["ntp_no_servers"]}, "event_score": {"threshold": 60},
        "metric_threshold": {"metric_key": "x", "threshold": 1}, "event_pattern": {},
    }[rule_type]
    rule = {"name": "R", "rule_type": rule_type, "alert_level": "warning", "config": config}
    stored = (await client.post("/api/alerts/rules", json={**rule, "name": "stored", "config": valid})).json()
    created = await client.post("/api/alerts/rules", json=rule)
    patched = await client.patch(f"/api/alerts/rules/{stored['id']}", json={"revision": stored["revision"], "config": config})
    imported = await client.post("/api/alerts/rules/import", json={"rules": [rule]})
    assert [r.status_code for r in (created, patched, imported)] == ([201, 200, 200] if error is None else [422] * 3)
    if error is None:
        assert patched.json()["config"] == config
    else:
        assert [r.json()["detail"] for r in (created, patched, imported)] == [error] * 3


async def test_repeated_conditions_are_stored_once(client: AsyncClient) -> None:
    config = {"conditions": ["ntp_no_servers", "time_skew", "ntp_no_servers"]}
    rule = (await client.post("/api/alerts/rules", json={
        "name": "R", "rule_type": "entity_state", "alert_level": "warning", "config": config,
    })).json()
    assert rule["config"] == {"conditions": ["ntp_no_servers", "time_skew"]}
    patched = await client.patch(f"/api/alerts/rules/{rule['id']}", json={"revision": rule["revision"], "config": config})
    assert patched.json()["config"] == rule["config"]


def test_frontend_knows_the_same_conditions() -> None:
    """画面は、一覧に無い条件のファイルを送る前に断る。サーバーだけに足すと、使えるのに読み込めない。"""
    source = (Path(__file__).resolve().parents[1] / "frontend/src/api/schemas/alerts.ts").read_text(encoding="utf-8")
    listed = re.search(r"ENTITY_STATE_CONDITIONS = \[([^\]]*)\] as const", source)
    assert listed is not None
    assert re.findall(r"'([^']+)'", listed[1]) == list(STATE_CONDITIONS)


def test_frontend_uses_the_same_condition_names_as_the_mail() -> None:
    """設定の画面・通知履歴と、通知の本文の条件の名前を揃える（``stateConditions.ts``）。"""
    source = (Path(__file__).resolve().parents[1] / "frontend/src/alerts/stateConditions.ts").read_text(encoding="utf-8")
    block = re.search(r"STATE_CONDITION_LABELS: [^{]*\{([^}]*)\}", source)
    assert block is not None
    assert dict(re.findall(r"(\w+): '([^']+)'", block[1])) == alert_eval_entity_state._LABELS


async def test_recorded_mock_states_fire_through_the_real_sync(client: AsyncClient, monkeypatch) -> None:
    """模擬の同期とマウントのジョブ（本物の保存の経路）が残した記録で、種のルールが発火する。"""
    from vcenter_event_assistant.dev.mock_mode_seed import run_mock_mode_seed_if_enabled
    from vcenter_event_assistant.mocks import mock_inventory
    from vcenter_event_assistant.services import inventory, storage_mounts
    from vcenter_event_assistant.settings_binding import bind_settings

    settings = get_settings().model_copy(update={"mock_mode": True, "scheduler_enabled": True})
    bind_settings(settings)
    try:
        await run_mock_mode_seed_if_enabled()
        # 模擬のマウントは、時刻の枠が奇数のときだけ届かない。1 つの奇数の枠の中で、10 分おきに 2 回見せる。
        slot = mock_inventory.MOCK_INVENTORY_SLOT_SECONDS
        odd = int(datetime.now(timezone.utc).timestamp()) // slot | 1
        for seconds in (1, 601):
            at = datetime.fromtimestamp(odd * slot + seconds, timezone.utc)
            monkeypatch.setattr(notification_outbox, "utc_now", lambda at=at: at)
            monkeypatch.setattr(inventory, "utcnow", lambda at=at: at)
            monkeypatch.setattr(storage_mounts, "utcnow", lambda at=at: at)
            monkeypatch.setattr(mock_inventory, "utcnow", lambda at=at: at)
            await inventory.sync_inventory(settings)
            await storage_mounts.sync_storage_mounts(settings)
            await AlertEvaluator(settings).evaluate_all()
        async with session_scope() as session:
            rows = (await session.execute(
                select(AlertHistory.condition, AlertHistory.state, AlertHistory.resource_label)
                .join(AlertRule).where(AlertRule.name == "mock-demo-entity-state")
            )).all()
    finally:
        bind_settings(get_settings())
    assert {condition for condition, _, _ in rows} == {"time_skew", "ntp_not_running", "mount_inaccessible"}
    assert all(state == "firing" and label.endswith("（mock-demo-vc）") for _, state, label in rows)
