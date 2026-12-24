"""センサーの状態のアラート（Issue #576 の PR C4）が作った行を、読む側（履歴から LLM のプレビューまで）に通すテスト。

記録は、模擬の同期が使う本物の保存の経路で作る。状態の移り方は ``tests/services/alerting/test_entity_state_sensor_alerts.py``。
"""

from __future__ import annotations

import io
import json
import re
from datetime import datetime, timezone
from zipfile import ZipFile

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from tests.test_entity_state_alert_flow import _get
from vcenter_event_assistant.db.models import AlertRule, IncidentTimelineManualSnapshot
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.dev.mock_mode_seed import run_mock_mode_seed_if_enabled
from vcenter_event_assistant.mocks import mock_inventory
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services.alerting import notification_outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

RULE = "mock-demo-entity-state-sensor"
# 模擬の同期が、1 台目のホストに持たせるセンサーとハードウェアの名前と ID
SENSOR_TEXTS = ("Fan 1", "0.29.0.1", "CPU1 Temp", "Power Supply", "DIMM", "CPU 1", "RPM")


@pytest.fixture
async def history(client: AsyncClient, monkeypatch) -> list[dict]:
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    settings = get_settings().model_copy(update={"mock_mode": True, "scheduler_enabled": True})
    bind_settings(settings)
    try:
        await run_mock_mode_seed_if_enabled()
        async with session_scope() as session:
            await session.execute(update(AlertRule).values(is_enabled=AlertRule.name == RULE))
        # 模擬のファンは、時刻の枠が奇数のときだけ黄になる。今より前の、最後の奇数の枠の中で 10 分おきに 2 回見せる。
        slot = mock_inventory.MOCK_INVENTORY_SLOT_SECONDS
        odd = (int(datetime.now(timezone.utc).timestamp()) // slot - 2) | 1
        with monkeypatch.context() as patch:
            for seconds in (1, 601):
                at = datetime.fromtimestamp(odd * slot + seconds, timezone.utc)
                for module, name in ((notification_outbox, "utc_now"), (inventory, "utcnow"), (mock_inventory, "utcnow")):
                    patch.setattr(module, name, lambda at=at: at)
                await inventory.sync_inventory(settings)
                # スナップショットは、模擬の配送では送るときに作る。ここでは送らないので、宛先の無い本物の設定で評価する。
                await AlertEvaluator(settings.model_copy(update={"mock_mode": False})).evaluate_all()
        yield (await _get(client, "/api/alerts/history", rule_type="entity_state"))["items"]
    finally:
        bind_settings(get_settings())
    monkeypatch.undo()
    get_settings.cache_clear()


async def test_mock_sensor_row_reaches_every_reader_without_names(client: AsyncClient, history: list[dict]) -> None:
    [row] = history
    assert (row["condition"], row["stage"], row["state"], row["can_resolve"]) == ("sensor", "yellow", "firing", False)
    vid, moid = row["vcenter_id"], row["entity_moid"]
    assert moid == mock_inventory._HOSTS[0][0] and row["target_label"].endswith("（mock-demo-vc）")
    shown = [row["target_label"], row["condition"]]
    entity = await _get(client, "/api/entities/alerts", vcenter_id=vid, entity_moid=moid)
    assert [(item["condition"], item["stage"]) for item in entity["items"]] == [("sensor", "yellow")]
    # この版の状態の一覧（要注意のホスト）には、センサーの理由を足していない
    hosts = await _get(client, "/api/inventory/attention/hosts", vcenter_id=vid)
    assert "sensor" not in json.dumps(hosts)

    async with session_scope() as session:
        [snapshot] = await session.scalars(select(IncidentTimelineManualSnapshot))
    assert snapshot.operator_note.endswith(f"({row['target_label']} / sensor)")
    details = snapshot.trigger_evidence["details"]
    assert "黄が 1 件あります\n種類: ファン 1 件" in details

    response = await client.post("/api/incidents", json={"title": "t", "alerts": [
        {"id": row["id"], "occurred_at": row["occurred_at"]},
    ]})
    assert response.status_code == 201, response.text
    incident = response.json()["incident"]
    export = await client.get(f"/api/incidents/{incident['id']}/export", params={"format": "zip"})
    with ZipFile(io.BytesIO(export.content)) as archive:
        report = archive.read("report.md").decode()
    shown += [snapshot.operator_note, report.split("## 紐付けた通知\n", 1)[1].split("\n## ", 1)[0]]
    assert not [text for text in (*shown, details) if vid in text or any(name in text for name in SENSOR_TEXTS)]

    preview = await client.post(f"/api/incidents/{incident['id']}/llm-texts/preview", json={
        "kind": "investigation_summary", "target_scope": "all",
    })
    assert preview.status_code == 200, preview.text
    payload = preview.json()["payload"]
    sent = json.dumps(payload, ensure_ascii=False)
    assert len(payload["alerts"]) == 1
    assert not [text for text in (
        vid, moid, "mock-demo", "sensor", "センサー", "yellow", "ファン", "stage", "条件", row["context_key"], *SENSOR_TEXTS,
    ) if text in sent]
    # 種類の値は、種類の欄でだけ送る（2026-12-25 の決定）。ほかの欄には出ない。
    assert payload["alerts"][0]["rule_type"] == "entity_state"
    assert sent.count("entity_state") == len(re.findall(r'"(?:alert_)?rule_type": "entity_state"', sent)) > 0
