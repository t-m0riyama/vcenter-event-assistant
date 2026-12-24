"""平常との比較のアラート（Issue #576 の PR D1）の、API の検証と、評価が作った行を読む側まで通すテスト。

行は ``AlertEvaluator`` に作らせる。状態の移り方は ``tests/services/alerting/test_baseline_unusual_alerts.py``。
"""

from __future__ import annotations

import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from zipfile import ZipFile

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertRule,
    EventRecord,
    HourlyCoverage,
    HourlyEventCount,
    IncidentTimelineManualSnapshot,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import alert_eval_baseline_unusual, notification_outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.baseline.hours import hour_start
from vcenter_event_assistant.services.baseline.judge import shift_weeks
from vcenter_event_assistant.services.baseline.rollup import run_rollup
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

# ほかのイベントには出ない種別。外部の LLM に送る材料に入れば、このアラートから漏れている。
KIND = "vim.event.CanaryOnlyInTheAlert"


@pytest.fixture
async def fired(client: AsyncClient, monkeypatch) -> tuple[uuid.UUID, dict]:
    """vCenter 1 つと、平常より多い 1 つの種別で発火したルール。"""
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    settings = get_settings().model_copy(update={"scheduler_enabled": True})
    now = datetime.now(timezone.utc) - timedelta(minutes=1)  # 発火から今までが、インシデントの期間になる
    tz, _ = resolve_digest_timezone(settings)
    hour = hour_start(now - timedelta(microseconds=1), tz)
    past = [at for k in range(1, 5) if (at := shift_weeks(hour, k, tz)) is not None]
    async with session_scope() as session:
        vc = VCenter(name="vc01", host="h", port=443, username="u", password="p")
        session.add(vc)
        await session.flush()
        vid = vc.id
        session.add_all([HourlyCoverage(vcenter_id=vid, hour_start=at) for at in (hour, *past)])
        session.add_all([
            HourlyEventCount(vcenter_id=vid, hour_start=at, event_type=KIND, event_count=n)
            for at, n in ((hour, 47), *((at, 3) for at in past))
        ])
    response = await client.post("/api/alerts/rules", json={
        "name": "いつもより多い", "rule_type": "baseline_unusual", "alert_level": "error",
        "config": {"exclude_event_types": ["vim.event.CanaryExcluded"], "capture_evidence": True},
    })
    assert response.status_code == 201, response.text
    with monkeypatch.context() as patch:
        patch.setattr(notification_outbox, "utc_now", lambda: now)
        patch.setattr(alert_eval_baseline_unusual, "_last_evaluations", {})
        assert (await AlertEvaluator(settings).evaluate_all()).firings == 1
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


async def test_evaluated_row_reaches_every_reader_without_the_key(client: AsyncClient, fired) -> None:
    vid, _ = fired
    shown: list[str] = []  # 画面と資料に出す文。UUID を含まないことを最後に確かめる

    [row] = (await _get(client, "/api/alerts/history"))["items"]
    assert (row["vcenter_id"], row["entity_moid"], row["entity_name"], row["target_label"], row["condition"]) == (
        str(vid), None, None, "vc01", KIND,
    )
    assert not row["can_resolve"] and "resolves_silently" not in row and "stage" not in row
    shown += [row["target_label"], row["condition"]]

    [firing] = (await _get(client, "/api/dashboard/firing-alerts"))["items"]
    assert (firing["vcenter_name"], firing["entity_moid"], firing["target_label"], firing["condition"]) == (
        "vc01", None, "vc01", KIND,
    )
    attention = await _get(client, "/api/dashboard/attention", fired_after_id=0)
    assert (attention["firing_alerts"], attention["new_fired"]["total"]) == (1, 1)

    # 対象を持たないので、対象の詳細には出ず、「対象を確かめるルール」の数にも入れない
    entity = await _get(client, "/api/entities/alerts", vcenter_id=str(vid), entity_moid="host-1")
    assert (entity["enabled_rule_count"], entity["items"]) == (0, [])

    [item] = (await _timeline(client, vcenter_id=str(vid)))["items"]
    assert item["detail"] == f"イベント種別: {KIND} / 対象: vc01"
    assert item["ref"].get("event_type") is None  # LLM にそのまま渡る欄（計画書 2.2 の B1b）
    assert (await _timeline(client, vcenter_id=str(uuid.uuid4())))["items"] == []
    shown += [item["title"], item["detail"]]

    # 自動スナップショットのメモと根拠。材料は vCenter だけで絞る
    async with session_scope() as session:
        [snapshot] = list(await session.scalars(select(IncidentTimelineManualSnapshot)))
    assert snapshot.operator_note == f"自動スナップショット: いつもより多い (vc01 / {KIND})"
    assert snapshot.view_request_payload["vcenter_id"] == str(vid)
    assert snapshot.view_request_payload.get("entity_moid") is None
    details = snapshot.trigger_evidence["details"]
    assert "47 件" in details and "平常: 3 件" in details
    shown += [snapshot.operator_note, details]

    response = await client.post("/api/incidents", json={
        "title": "t", "alerts": [{"id": row["id"], "occurred_at": row["occurred_at"]}],
    })
    assert response.status_code == 201, response.text
    incident = response.json()["incident"]
    assert [(copy["entity_name"], copy["condition"]) for copy in incident["alerts"]] == [("vc01", KIND)]
    export = await client.get(f"/api/incidents/{incident['id']}/export", params={"format": "zip"})
    with ZipFile(io.BytesIO(export.content)) as archive:
        report = archive.read("report.md").decode()
    assert f"` vc01 ` / ` {KIND} `" in report
    shown.append(report.split("## 紐付けた通知\n", 1)[1].split("\n## ", 1)[0])
    assert not [text for text in shown if str(vid) in text]

    # 外部の LLM に送る材料。種別・件数・平常の幅・除く種別のほか、種類の値も、決まるまでは送らない
    preview = await client.post(f"/api/incidents/{incident['id']}/llm-texts/preview", json={
        "kind": "investigation_summary", "target_scope": "all",
    })
    assert preview.status_code == 200, preview.text
    payload = preview.json()["payload"]
    # タイムラインの手掛かりの「平常より多いイベント種別」は、このルールが無くても送っている。ほかの場所に出ないことを見る
    known = [timeline["highlights"].pop("unusual_event_types") for timeline in payload["timelines"]]
    assert [[item["event_type"] for item in items] for items in known] == [[KIND]]
    sent = json.dumps(payload, ensure_ascii=False)
    assert not [text for text in (
        str(vid), "vc01", KIND, "CanaryExcluded", "exclude_event_types", "いつもより多い", "47 件", "平常:",
        "baseline_unusual", row["context_key"],
    ) if text in sent]
    [alert] = payload["alerts"]
    assert "rule_type" not in alert and alert["state"] == "firing"
    assert len([item for timeline in payload["timelines"] for item in timeline["items"] if item["kind"] == "alert"]) == 1


async def test_manual_resolve_is_refused(client: AsyncClient, fired) -> None:
    _, rule = fired
    [row] = (await _get(client, "/api/alerts/history"))["items"]
    response = await client.post("/api/alerts/states/resolve", json={
        "rule_id": rule["id"], "context_key": row["context_key"],
    })
    assert response.status_code == 400, response.text
    assert (await _get(client, "/api/dashboard/attention"))["firing_alerts"] == 1


MUST_BE_ARRAY = "baseline_unusual config.exclude_event_types must be an array of non-empty strings"
VALID = {
    "baseline_unusual": {}, "event_score": {"threshold": 60}, "metric_threshold": {"metric_key": "x", "threshold": 1},
    "event_pattern": {}, "entity_state": {"conditions": ["time_skew"]},
}


@pytest.mark.parametrize(("rule_type", "config", "error"), [
    ("baseline_unusual", {}, None),
    ("baseline_unusual", {"exclude_event_types": [], "capture_evidence": True}, None),
    ("baseline_unusual", {"exclude_event_types": ["vim.event.X", "vim.event.Y"]}, None),
    *(("baseline_unusual", {"exclude_event_types": value}, MUST_BE_ARRAY) for value in (None, "x", {}, [1], [""], [" "], [["x"]])),
    ("baseline_unusual", {"capture_evidence": "true"}, "config.capture_evidence must be a boolean"),
    *(("baseline_unusual", {key: value}, f"baseline_unusual config does not accept: {key}") for key, value in (
        ("threshold", 60), ("cooldown_minutes", 10), ("pattern_ids", []), ("weeks", 4),
    )),
    ("baseline_unusual", {"key_by": "entity"}, "config.key_by is only for event_score rules"),
    ("baseline_unusual", {"grouping": "shared"}, "config.grouping is only for event_pattern rules"),
    ("baseline_unusual", {"for_minutes": 5}, "config.for_minutes is only for metric_threshold rules"),
    *(("baseline_unusual", {key: value}, f"config.{key} is only for entity_state rules") for key, value in (
        ("conditions", ["time_skew"]), ("expiry_days", 30), ("sensor_level", "red"),
    )),
    *((kind, {**config, "exclude_event_types": []}, "config.exclude_event_types is only for baseline_unusual rules")
      for kind, config in VALID.items() if kind != "baseline_unusual"),
])
async def test_config_is_validated_on_create_patch_and_import(client: AsyncClient, rule_type, config, error) -> None:
    rule = {"name": "R", "rule_type": rule_type, "alert_level": "warning", "config": config}
    stored = (await client.post("/api/alerts/rules", json={**rule, "name": "stored", "config": VALID[rule_type]})).json()
    created = await client.post("/api/alerts/rules", json=rule)
    patched = await client.patch(f"/api/alerts/rules/{stored['id']}", json={"revision": stored["revision"], "config": config})
    imported = await client.post("/api/alerts/rules/import", json={"rules": [rule]})
    assert [r.status_code for r in (created, patched, imported)] == ([201, 200, 200] if error is None else [422] * 3)
    if error is None:
        assert patched.json()["config"] == config
    else:
        assert [r.json()["detail"] for r in (created, patched, imported)] == [error] * 3


async def test_excluded_types_are_trimmed_and_stored_once(client: AsyncClient) -> None:
    rule = (await client.post("/api/alerts/rules", json={
        "name": "R", "rule_type": "baseline_unusual", "alert_level": "warning",
        "config": {"exclude_event_types": ["b", " a ", "b", "a"]},
    })).json()
    assert rule["config"] == {"exclude_event_types": ["b", "a"]}


async def test_mock_events_fire_through_the_real_rollup(client: AsyncClient, monkeypatch) -> None:
    """集計のジョブ（本物の経路）が、モックのイベントから作った件数で、種のルールが発火する。"""
    from vcenter_event_assistant.dev import mock_mode_seed

    settings = get_settings().model_copy(update={"mock_mode": True, "scheduler_enabled": True})
    # モックの切断のイベントは直近の 12 分にある。1 つの時間帯に入るよう、時間帯の 30 分の時点で流す。
    tz, _ = resolve_digest_timezone(settings)
    at = hour_start(datetime.now(timezone.utc), tz) - timedelta(minutes=30)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at

    monkeypatch.setattr(mock_mode_seed, "datetime", Clock)
    monkeypatch.setattr(notification_outbox, "utc_now", lambda: at)
    monkeypatch.setattr(alert_eval_baseline_unusual, "_last_evaluations", {})
    bind_settings(settings)
    try:
        await mock_mode_seed.run_mock_mode_seed_if_enabled()
        assert await run_rollup(settings, now=at) > 0
        await AlertEvaluator(settings).evaluate_all()
        async with session_scope() as session:
            rows = (await session.execute(
                select(AlertHistory.condition, AlertHistory.state, AlertHistory.resource_label)
                .join(AlertRule).where(AlertRule.name == "mock-demo-baseline-unusual")
            )).tuples().all()
            total = len((await session.scalars(
                select(EventRecord.id).where(EventRecord.event_type == "vim.event.HostConnectionLostEvent")
            )).all())
    finally:
        bind_settings(get_settings())
    assert total == 6
    assert rows == [("vim.event.HostConnectionLostEvent", "firing", "mock-demo-vc")]
