"""今の種類（メトリクス・イベントのスコア・障害パターン）の通知を 1 文字も変えないこと（Issue #576 の PR B1a）。

期待値は、対象の列を足す前のコードの出力である。評価から登録までを通し、鍵・件名・本文・送信待ちの JSON を比べる。
障害パターンの発火は ``test_event_pattern_host_sends_golden.py`` が固定しているので、ここでは手動の解消だけを見る。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select

from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    EventRecord,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.settings import get_settings

def _expected(
    rule_id: int, rule_type: str, state: str, key: str, fired: str, resolved: str | None, body: str, details: str,
) -> tuple[str, str, str, dict]:
    """件名と本文はリテラルのまま受け取る。JSON は、値の無い新しいキーが増えていないことも見る。"""
    return (key, f"[{state.upper()}][warning] 規則 <A&B> - {key}", body, {
        "rule_id": rule_id, "rule_name": "規則 <A&B>", "rule_type": rule_type, "alert_level": "warning",
        "state": state, "context_key": key, "fired_at": fired, "resolved_at": resolved,
        "extra_context": {"details": details}, "snapshot_lookback_hours": 2,
    })


def _evaluator() -> AlertEvaluator:
    return AlertEvaluator(get_settings().model_copy(update={"mock_mode": True}))


async def _setup(rule_type: str, config: dict) -> tuple[str, int]:
    async with session_scope() as session:
        vcenter = VCenter(name="vc", host="vc", username="u", password="p")
        rule = AlertRule(name="規則 <A&B>", rule_type=rule_type, config=config)
        session.add_all([vcenter, rule])
        await session.flush()
        return str(vcenter.id), rule.id


async def _sends(vcenter_id: str, times: dict[datetime, str]) -> list[tuple[str, str, str, dict]]:
    """登録された順の（鍵、件名、本文、送信待ちの JSON）。vCenter の ID と時刻は印に替える。"""
    async with session_scope() as session:
        rows = (await session.execute(
            select(AlertHistory, AlertNotificationOutbox)
            .join(AlertNotificationOutbox, AlertNotificationOutbox.history_id == AlertHistory.id)
            .order_by(AlertHistory.id)
        )).all()
        resolved = (await session.scalars(select(AlertState.resolved_at))).all()
    times = times | {at.replace(tzinfo=timezone.utc): "<resolved>" for at in resolved if at is not None}

    def normalize(value):
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in value.items()}
        if not isinstance(value, str):
            return value
        value = value.replace(vcenter_id, "<vc>")
        for at, label in times.items():
            value = value.replace(at.isoformat(), label)
        return value

    return [
        (normalize(history.context_key), normalize(row.subject), normalize(row.body), normalize(row.notification))
        for history, row in rows
    ]


@pytest.mark.asyncio
async def test_metric_notifications_are_unchanged() -> None:
    vcenter_id, rule_id = await _setup("metric_threshold", {"metric_key": "cpu.usage", "threshold": 90.0})
    now = datetime.now(timezone.utc).replace(microsecond=0)
    first, second = now - timedelta(minutes=2), now - timedelta(minutes=1)

    async def sample(at: datetime, value: float) -> None:
        async with session_scope() as session:
            await session.execute(delete(MetricSample))
            session.add(MetricSample(
                vcenter_id=(await session.scalars(select(VCenter.id))).one(), sampled_at=at, value=value,
                entity_type="HostSystem", entity_moid="host-1", entity_name="esx01", metric_key="cpu.usage",
            ))

    await sample(first, 95.0)
    await _evaluator().evaluate_all()
    async with session_scope() as session:
        await session.execute(delete(MetricSample))
    await _evaluator().evaluate_all()
    await sample(second, 20.0)
    await _evaluator().evaluate_all()

    sends = await _sends(vcenter_id, {first: "<first>", second: "<second>"})
    assert sends == [
        _expected(
            rule_id, "metric_threshold", "firing", "<vc>:host-1", "<first>", None,
            "Alert is FIRING.\n\n"
            "Level: 警告 (warning)\nRule: 規則 <A&B>\n"
            "Resource: <vc>:host-1\nFired At: <first>\n\n"
            "Details:\nMetric cpu.usage reached 95.0 (threshold: 90.0) on esx01",
            "Metric cpu.usage reached 95.0 (threshold: 90.0) on esx01",
        ),
        _expected(
            rule_id, "metric_threshold", "stale", "<vc>:host-1", "<first>", None,
            "Alert is STALE (metric data is outdated).\n\n"
            "Level: 警告 (warning)\nRule: 規則 <A&B>\n"
            "Resource: <vc>:host-1\nFired At: <first>\n\n"
            "Details:\nMetric cpu.usage data for <vc>:host-1 is older than 900s; evaluation paused.",
            "Metric cpu.usage data for <vc>:host-1 is older than 900s; evaluation paused.",
        ),
        _expected(
            rule_id, "metric_threshold", "resolved", "<vc>:host-1", "<first>", "<resolved>",
            "Alert has been RESOLVED.\n\n"
            "Level: 警告 (warning)\nRule: 規則 <A&B>\n"
            "Resource: <vc>:host-1\nFired At: <first>\nResolved At: <resolved>\n\n"
            "Details:\nMetric cpu.usage dropped to 20.0 (threshold: 90.0) on esx01",
            "Metric cpu.usage dropped to 20.0 (threshold: 90.0) on esx01",
        ),
    ]


@pytest.mark.asyncio
async def test_event_score_notifications_are_unchanged() -> None:
    vcenter_id, rule_id = await _setup("event_score", {"threshold": 60, "cooldown_minutes": 5})
    at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
    key = "vim.event.HostConnectionLostEvent"
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=(await session.scalars(select(VCenter.id))).one(), occurred_at=at, event_type=key,
            message="ホスト <esx01> & lost", vmware_key=1, notable_score=80, entity_moid="host-1", entity_name="esx01",
        ))
    await _evaluator().evaluate_all()
    await _evaluator().resolve_event_alert_manually(rule_id, key)

    assert await _sends(vcenter_id, {at: "<event>"}) == [
        _expected(
            rule_id, "event_score", "firing", "vim.event.HostConnectionLostEvent", "<event>", None,
            "Alert is FIRING.\n\n"
            "Level: 警告 (warning)\nRule: 規則 <A&B>\n"
            "Resource: vim.event.HostConnectionLostEvent\nFired At: <event>\n\n"
            "Details:\nNotable event detected: ホスト <esx01> & lost (Score: 80)",
            "Notable event detected: ホスト <esx01> & lost (Score: 80)",
        ),
        _expected(
            rule_id, "event_score", "resolved", "vim.event.HostConnectionLostEvent", "<event>", "<resolved>",
            "Alert has been RESOLVED.\n\n"
            "Level: 警告 (warning)\nRule: 規則 <A&B>\n"
            "Resource: vim.event.HostConnectionLostEvent\nFired At: <event>\nResolved At: <resolved>\n\n"
            "Details:\nAlert manually resolved for event type: vim.event.HostConnectionLostEvent",
            "Alert manually resolved for event type: vim.event.HostConnectionLostEvent",
        ),
    ]


@pytest.mark.asyncio
async def test_event_pattern_manual_resolution_is_unchanged() -> None:
    vcenter_id, rule_id = await _setup("event_pattern", {"pattern_ids": ["pdl"]})
    at = datetime(2026, 12, 1, 2, 3, 4, tzinfo=timezone.utc)
    async with session_scope() as session:
        session.add(AlertState(rule_id=rule_id, state="firing", context_key=f"{vcenter_id}:host-1:pdl", fired_at=at))
    await _evaluator().resolve_event_alert_manually(rule_id, f"{vcenter_id}:host-1:pdl")

    assert await _sends(vcenter_id, {at: "<fired>"}) == [
        _expected(
            rule_id, "event_pattern", "resolved", "<vc>:host-1:pdl", "<fired>", "<resolved>",
            "Alert has been RESOLVED.\n\n"
            "Level: 警告 (warning)\nRule: 規則 <A&B>\n"
            "Resource: <vc>:host-1:pdl\nFired At: <fired>\nResolved At: <resolved>\n\n"
            "Details:\nAlert manually resolved for event pattern: <vc>:host-1:pdl",
            "Alert manually resolved for event pattern: <vc>:host-1:pdl",
        ),
    ]
