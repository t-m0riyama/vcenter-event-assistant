"""対象ごとのイベントスコアのルール（Issue #576 の PR B2b）の、評価が作った行を読む側まで通す。

行は ``AlertEvaluator`` に作らせる（``test_alert_target_readers.py``・``test_alert_copy_condition.py`` は行を直接作る）。
"""

from __future__ import annotations

import io
import itertools
import json
import uuid
from datetime import datetime, timedelta, timezone
from zipfile import ZipFile

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from vcenter_event_assistant.db.models import AlertRule, EventRecord, IncidentTimelineManualSnapshot, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.notify_rules import AlertStateChanged
from vcenter_event_assistant.settings import get_settings

EVENT = "vim.event.HostConnectionLostEvent"
_KEYS = itertools.count(1)


async def _vcenter(name: str = "vc01") -> uuid.UUID:
    async with session_scope() as session:
        vc = VCenter(name=name, host="h", port=443, username="u", password="p")
        session.add(vc)
        await session.flush()
        return vc.id


async def _event(vid: uuid.UUID, moid: str | None, *, minutes_ago: float, name: str | None = "esx01") -> datetime:
    at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=vid, occurred_at=at, event_type=EVENT, message="CANARY-本文", vmware_key=next(_KEYS),
            notable_score=80, entity_moid=moid, entity_name=name, entity_type="HostSystem", severity="error",
        ))
    return at


async def _rule(client: AsyncClient, **config) -> dict:
    response = await client.post("/api/alerts/rules", json={
        "name": "切断", "rule_type": "event_score", "alert_level": "error", "config": {"threshold": 60, **config},
    })
    assert response.status_code == 201, response.text
    return response.json()


async def _evaluate() -> int:
    return (await AlertEvaluator(get_settings()).evaluate_all()).firings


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


async def test_evaluated_rows_reach_every_reader_without_the_key(client: AsyncClient, monkeypatch) -> None:
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    vid, other = await _vcenter(), await _vcenter("vc02")
    await _event(vid, "host-1", minutes_ago=5)
    await _event(vid, None, minutes_ago=4, name="名前だけ")
    await _event(other, "host-1", minutes_ago=3)
    await _rule(client, key_by="entity", capture_evidence=True)
    assert await _evaluate() == 3
    shown: list[str] = []  # 画面と資料に出す文。UUID を含まないことを最後に確かめる

    history = {(row["vcenter_id"], row["entity_moid"]): row for row in (await _get(client, "/api/alerts/history"))["items"]}
    row, nameless = history[str(vid), "host-1"], history[str(vid), None]
    assert set(history) == {(str(vid), "host-1"), (str(vid), None), (str(other), "host-1")}
    assert (row["entity_name"], row["target_label"], row["condition"]) == ("esx01", "esx01（vc01）", EVENT)
    assert (nameless["entity_name"], nameless["target_label"]) == (None, "vc01")
    assert row["can_resolve"] and "resolves_silently" not in row and "notify_reason" not in row and "stage" not in row

    firing = await _get(client, "/api/dashboard/firing-alerts")
    assert {(item["vcenter_name"], item["entity_moid"], item["target_label"]) for item in firing["items"]} == {
        ("vc01", "host-1", "esx01（vc01）"), ("vc01", None, "vc01"), ("vc02", "host-1", "esx01（vc02）"),
    }
    entity = await _get(client, "/api/entities/alerts", vcenter_id=str(vid), entity_moid="host-1")
    assert entity["enabled_rule_count"] == 1
    assert [item["condition"] for item in entity["items"]] == [EVENT]
    shown += [text for item in history.values() for text in (item["target_label"], item["condition"])]

    # vCenter と対象の絞り込みが、評価の作った行に当たる
    assert len((await _timeline(client))["items"]) == 3
    assert len((await _timeline(client, vcenter_id=str(vid)))["items"]) == 2
    [item] = (await _timeline(client, vcenter_id=str(vid), entity_moid="host-1"))["items"]
    assert item["detail"] == f"イベント種別: {EVENT} / 対象: esx01 (host-1)"
    shown += [item["title"], item["detail"]]

    async with session_scope() as session:
        snapshots = list(await session.scalars(select(IncidentTimelineManualSnapshot)))
    assert {s.operator_note for s in snapshots} == {
        f"自動スナップショット: 切断 ({label} / {EVENT})" for label in ("esx01（vc01）", "vc01", "esx01（vc02）")
    }
    shown += [s.operator_note for s in snapshots] + [s.trigger_evidence["details"] for s in snapshots]

    response = await client.post("/api/incidents", json={"title": "t", "alerts": [
        {"id": item["id"], "occurred_at": item["occurred_at"]} for item in history.values()
    ]})
    assert response.status_code == 201, response.text
    incident = response.json()["incident"]
    copies = {(copy["vcenter_id"], copy["entity_moid"]): copy for copy in incident["alerts"]}
    assert {key: (copy["entity_name"], copy["condition"]) for key, copy in copies.items()} == {
        (str(vid), "host-1"): ("esx01", EVENT), (str(vid), None): ("vc01", EVENT), (str(other), "host-1"): ("esx01", EVENT),
    }
    export = await client.get(f"/api/incidents/{incident['id']}/export", params={"format": "zip"})
    with ZipFile(io.BytesIO(export.content)) as archive:
        report = archive.read("report.md").decode()
    assert f"` esx01 ` / ` {EVENT} `" in report
    shown.append(report.split("## 紐付けた通知\n", 1)[1].split("\n## ", 1)[0])
    assert not [text for text in shown if str(vid) in text or str(other) in text]

    # 外部の LLM に送る材料には、鍵・UUID・表記・本文・知らせなかった理由が入らない。間隔の中の再発火の行も足して確かめる
    await _event(vid, "host-1", minutes_ago=2)
    [rule] = await _get(client, "/api/alerts/rules")
    resolved = await client.post("/api/alerts/states/resolve", json={"rule_id": rule["id"], "context_key": row["context_key"]})
    assert resolved.status_code == 204
    await _event(vid, "host-1", minutes_ago=1)
    assert await _evaluate() == 0
    [unsent] = [item for item in (await _get(client, "/api/alerts/history"))["items"] if item.get("notify_reason")]
    assert unsent["notify_reason"] == "cooldown"
    response = await client.post(f"/api/incidents/{incident['id']}/alerts", json={
        "items": [{"id": unsent["id"], "occurred_at": unsent["occurred_at"]}],
    })
    assert response.status_code in (200, 201), response.text
    preview = await client.post(f"/api/incidents/{incident['id']}/llm-texts/preview", json={
        "kind": "investigation_summary", "target_scope": "all",
    })
    assert preview.status_code == 200, preview.text
    payload = preview.json()["payload"]
    sent = json.dumps(payload, ensure_ascii=False)
    assert not [text for text in (str(vid), str(other), "vc01", "esx01", "host-1", "（", "CANARY", "stage", "切断", "notify_reason", "cooldown", "再通知", "送って",
                                  unsent["context_key"]) if text in sent]
    alerts = [item for timeline in payload["timelines"] for item in timeline["items"] if item["kind"] == "alert"]
    assert alerts and all(item["ref"]["event_type"] == EVENT for item in alerts)
    assert len(payload["alerts"]) == 4  # 紐付けた 4 件（知らせなかった行を含む）
    # 知らせなかった行を含む発火 4 件が、タイムラインの材料にもある（いまの秒に起きた回復は窓の外になることがあるので数えない）
    assert {item["occurred_at"] for item in payload["alerts"]} <= {item["timestamp_utc"] for item in alerts}
    get_settings.cache_clear()


async def test_firing_inside_the_interval_is_shown_but_is_not_news(client: AsyncClient) -> None:
    vid = await _vcenter()
    await _event(vid, "host-1", minutes_ago=5)
    rule = await _rule(client, key_by="entity", cooldown_minutes=60)
    await _evaluate()
    [first] = (await _get(client, "/api/alerts/history"))["items"]
    body = {"rule_id": rule["id"], "context_key": first["context_key"]}
    assert (await client.post("/api/alerts/states/resolve", json=body)).status_code == 204
    before = await _get(client, "/api/dashboard/attention")
    refired_at = await _event(vid, "host-1", minutes_ago=1)
    assert await _evaluate() == 0

    rows = (await _get(client, "/api/alerts/history"))["items"]
    [row] = [item for item in rows if item.get("notify_reason") == "cooldown"]
    # 発火を知らせていない行だけに、解消しても回復を送らないことを返す
    assert row["can_resolve"] and row["resolves_silently"] is True
    attention = await _get(client, "/api/dashboard/attention", fired_after_id=0)
    assert (attention["firing_alerts"], attention["latest_fired_history_id"]) == (1, first["id"])
    assert (attention["new_fired"]["total"], [item["id"] for item in attention["new_fired"]["items"]]) == (1, [first["id"]])
    since = await _get(client, "/api/dashboard/attention", fired_after_id=first["id"],
                       fired_after_at=before["latest_fired_occurred_at"])
    assert since["new_fired"]["total"] == 0

    # タイムラインには理由つきで出す。窓が再発火からなら、それが最初の兆候になる（起きたことは事実なので除かない）
    view = await _timeline(client)
    [item] = [item for item in view["items"] if item["ref"]["alert_history_id"] == row["id"]]
    assert item["detail"].endswith(" / 再通知の間隔の中のため送っていません")
    later = await _timeline(client, **{"from": (refired_at - timedelta(seconds=30)).isoformat()})
    assert later["highlights"]["first_signal"]["ref"]["alert_history_id"] == row["id"]

    assert (await client.post("/api/alerts/states/resolve", json=body)).status_code == 204
    rows = (await _get(client, "/api/alerts/history"))["items"]
    assert [item["state"] for item in rows if item.get("notify_reason") == "not_opened"] == ["resolved"]
    assert not any(item["can_resolve"] for item in rows)


async def test_rows_by_event_type_keep_their_responses(client: AsyncClient) -> None:
    vid = await _vcenter()
    await _event(vid, "host-1", minutes_ago=5)
    await _rule(client, key_by="event_type")
    await _evaluate()
    [row] = (await _get(client, "/api/alerts/history"))["items"]
    assert (row["context_key"], row["vcenter_id"], row["can_resolve"]) == (EVENT, None, True)
    assert not {"resolves_silently", "notify_reason", "condition", "target_label"} & set(row)
    entity = await _get(client, "/api/entities/alerts", vcenter_id=str(vid), entity_moid="host-1")
    assert (entity["enabled_rule_count"], entity["items"]) == (0, [])
    [item] = (await _timeline(client))["items"]
    assert item["detail"] == f"イベント種別: {EVENT}"


async def test_enabled_rule_count_includes_only_enabled_rules_by_entity(client: AsyncClient) -> None:
    vid = await _vcenter()
    async with session_scope() as session:
        for n, (rule_type, config, enabled) in enumerate((
            ("event_score", {"key_by": "entity"}, True), ("event_score", {"key_by": "entity"}, False),
            ("event_score", {"key_by": "event_type"}, True), ("event_score", {}, True),
            ("event_score", {"key_by": ["entity"]}, True), ("metric_threshold", {"key_by": "entity"}, True),
        )):
            session.add(AlertRule(name=f"r{n}", rule_type=rule_type, config=config, is_enabled=enabled))
    result = await _get(client, "/api/entities/alerts", vcenter_id=str(vid), entity_moid="host-1")
    assert result["enabled_rule_count"] == 2


async def test_resolve_returns_409_when_the_row_keeps_changing(client: AsyncClient, monkeypatch) -> None:
    async def lose(*_args) -> None:
        raise AlertStateChanged("secret-key")

    monkeypatch.setattr(AlertEvaluator, "_resolve_once", lose)
    response = await client.post("/api/alerts/states/resolve", json={"rule_id": 1, "context_key": "k"})
    assert response.status_code == 409
    assert response.headers["X-VEA-Error-Code"] == "alert_state_changed"
    assert "secret-key" not in response.text


@pytest.mark.parametrize(("rule_type", "config", "ok"), [
    ("event_score", {"threshold": 60, "key_by": "entity"}, True),
    ("event_score", {"threshold": 60, "key_by": "event_type"}, True),
    *(("event_score", {"threshold": 60, "key_by": value}, False) for value in ("host", "", None, 1, ["entity"])),
    ("metric_threshold", {"metric_key": "x", "threshold": 80, "key_by": "entity"}, False),
    ("event_pattern", {"pattern_ids": ["pdl"], "key_by": "event_type"}, False),
])
async def test_key_by_is_validated_on_create_patch_and_import(client: AsyncClient, rule_type, config, ok) -> None:
    rule = {"name": "R", "rule_type": rule_type, "alert_level": "warning", "config": config}
    plain = {**rule, "name": "plain", "config": {key: value for key, value in config.items() if key != "key_by"}}
    stored = (await client.post("/api/alerts/rules", json=plain)).json()
    assert (await client.post("/api/alerts/rules", json=rule)).status_code == (201 if ok else 422)
    patched = await client.patch(f"/api/alerts/rules/{stored['id']}", json={
        "revision": stored["revision"], "config": config,
    })
    assert patched.status_code == (200 if ok else 422), patched.text
    imported = await client.post("/api/alerts/rules/import", json={"rules": [rule]})
    assert imported.status_code == (200 if ok else 422)
    if not ok:  # 画面（alertRulesImportErrors.ts）がこの文を照合する
        assert imported.json()["detail"] == (
            'event_score config.key_by must be "event_type" or "entity"' if rule_type == "event_score"
            else "config.key_by is only for event_score rules"
        )
    if ok:
        assert patched.json()["config"] == config
        assert {row["config"].get("key_by") for row in await _get(client, "/api/alerts/rules")} == {config["key_by"]}
