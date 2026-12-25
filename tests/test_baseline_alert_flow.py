"""平常との比較のアラート（Issue #576 の PR D1）の、API の検証と、評価が作った行を読む側まで通すテスト。

行は ``AlertEvaluator`` に作らせる。状態の移り方は ``tests/services/alerting/test_baseline_unusual_alerts.py``。
"""

from __future__ import annotations

import io
import json
import sys
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zipfile import ZipFile

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from vcenter_event_assistant.auth.timeutil import utcnow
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


class _DatetimeMeta(type):
    def __instancecheck__(cls, value) -> bool:
        return isinstance(value, datetime)


@pytest.fixture(params=[
    datetime(2026, 11, 24, 3, 30, tzinfo=timezone.utc),
    datetime(2026, 11, 24, 3, 59, 50, tzinfo=timezone.utc),  # 流している間に正時をまたぐ
    datetime(2026, 11, 24, 4, 0, tzinfo=timezone.utc),  # 正時。発火は 1 つ前の時間帯
    datetime(2026, 11, 24, 4, 1, tzinfo=timezone.utc),  # 発火がちょうど正時
    datetime(2026, 11, 24, 15, 0, 30, tzinfo=timezone.utc),  # 日本時間で日付が変わった直後（火から水へ）
    datetime(2025, 12, 31, 23, 59, 59, tzinfo=timezone.utc),  # UTC で年が変わる直前
], ids=lambda at: f"{at:%m%dT%H%M%S}")
def clock(request, client, monkeypatch) -> Callable[[], datetime]:
    """アプリの時計を ``request.param`` から進める。``client`` の後に差し替え、読み込み済みのモジュールを全部そろえる。"""
    started = time.monotonic()

    def now() -> datetime:
        return request.param + timedelta(seconds=time.monotonic() - started)

    class Clock(datetime, metaclass=_DatetimeMeta):
        @classmethod
        def now(cls, tz=None):
            return now().astimezone(tz) if tz else now().replace(tzinfo=None)

    for name, module in list(sys.modules.items()):
        if not name.startswith("vcenter_event_assistant."):
            continue
        if getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Clock)
        if getattr(module, "utcnow", None) is utcnow:
            monkeypatch.setattr(module, "utcnow", now)
    return now


@pytest.fixture
async def fired(client: AsyncClient, clock, monkeypatch) -> tuple[uuid.UUID, dict]:
    """vCenter 1 つと、平常より多い 1 つの種別で発火したルール。"""
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    settings = get_settings().model_copy(update={"scheduler_enabled": True})
    now = clock() - timedelta(minutes=1)  # 発火から今までが、インシデントの期間になる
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


async def _timeline(client: AsyncClient, now: datetime, **extra) -> dict:
    response = await client.post("/api/incident-timeline/view", json={
        "from": (now - timedelta(minutes=30)).isoformat(), "to": (now + timedelta(minutes=1)).isoformat(),
        "sources": ["alert"], **extra,
    })
    assert response.status_code == 200, response.text
    return response.json()


async def test_evaluated_row_reaches_every_reader_without_the_key(client: AsyncClient, clock, fired) -> None:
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

    [item] = (await _timeline(client, clock(), vcenter_id=str(vid)))["items"]
    assert item["detail"] == f"イベント種別: {KIND} / 対象: vc01"
    assert item["ref"].get("event_type") is None  # LLM にそのまま渡る欄（計画書 2.2 の B1b）
    assert (await _timeline(client, clock(), vcenter_id=str(uuid.uuid4())))["items"] == []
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

    # 外部の LLM に送る材料。種別・件数・平常の幅・除く種別は送らない。種類の値は、種類の欄でだけ送る（2026-12-25 の決定）
    preview = await client.post(f"/api/incidents/{incident['id']}/llm-texts/preview", json={
        "kind": "investigation_summary", "target_scope": "all",
    })
    assert preview.status_code == 200, preview.text
    payload = preview.json()["payload"]
    # タイムラインの手掛かりの「平常より多いイベント種別」は、このルールが無くても送っている。ほかの場所に出ないことを見る
    known = [timeline["highlights"].pop("unusual_event_types") for timeline in payload["timelines"]]
    assert {item["event_type"] for items in known for item in items} <= {KIND}
    sent = json.dumps(payload, ensure_ascii=False)
    assert not [text for text in (
        str(vid), "vc01", KIND, "CanaryExcluded", "exclude_event_types", "いつもより多い", "47 件", "平常:",
        row["context_key"],
    ) if text in sent]
    [alert] = payload["alerts"]
    assert alert["rule_type"] == "baseline_unusual" and alert["state"] == "firing"
    places = _where(payload, "baseline_unusual")
    assert len(places) >= 2 and "$.alerts[0].rule_type" in places
    assert not [place for place in places if not place.endswith((".rule_type", ".ref.alert_rule_type"))]
    assert len([item for timeline in payload["timelines"] for item in timeline["items"] if item["kind"] == "alert"]) == 1


def _where(node, text: str, path: str = "$") -> list[str]:
    """材料の中で、文字列 ``text`` を含む値と鍵の場所を全部挙げる。"""
    if isinstance(node, dict):
        found = [f"{path}.{key}" for key in node if text in key]
        return found + [place for key, value in node.items() for place in _where(value, text, f"{path}.{key}")]
    if isinstance(node, list):
        return [place for index, value in enumerate(node) for place in _where(value, text, f"{path}[{index}]")]
    return [path] if isinstance(node, str) and text in node else []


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
    *(("baseline_unusual", {"exclude_event_types": types},
       "baseline_unusual config.exclude_event_types must have at most 200 items of at most 512 characters")
      for types in ([str(n) for n in range(201)], ["x" * 513])),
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


async def test_excluded_types_at_the_limit_are_accepted(client: AsyncClient) -> None:
    types = [f"{n:03}".ljust(512, "x") for n in range(200)]
    rule = await client.post("/api/alerts/rules", json={
        "name": "R", "rule_type": "baseline_unusual", "alert_level": "warning", "config": {"exclude_event_types": types},
    })
    assert (rule.status_code, rule.json()["config"]["exclude_event_types"]) == (201, types)


async def test_excluded_types_are_trimmed_and_stored_once(client: AsyncClient) -> None:
    rule = (await client.post("/api/alerts/rules", json={
        "name": "R", "rule_type": "baseline_unusual", "alert_level": "warning",
        "config": {"exclude_event_types": ["b", " a ", "b", "a"]},
    })).json()
    assert rule["config"] == {"exclude_event_types": ["b", "a"]}


async def test_mock_events_fire_through_the_real_rollup(client: AsyncClient, clock, monkeypatch) -> None:
    """集計のジョブ（本物の経路）が、モックのイベントから作った件数で、種のルールが発火する。"""
    from vcenter_event_assistant.dev import mock_mode_seed

    settings = get_settings().model_copy(update={"mock_mode": True, "scheduler_enabled": True})
    # モックの切断のイベントは直近の 12 分にある。1 つの時間帯に入るよう、時間帯の 30 分の時点で流す。
    tz, _ = resolve_digest_timezone(settings)
    at = hour_start(clock(), tz) - timedelta(minutes=30)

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
