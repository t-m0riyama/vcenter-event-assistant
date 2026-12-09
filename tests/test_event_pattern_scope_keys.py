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


async def _history(key: str, at: datetime = T0, *, state: str = "firing", firing_state: bool = False) -> int:
    async with session_scope() as session:
        rule = AlertRule(name="切断の繰り返し", rule_type="event_pattern", alert_level="error", config={})
        session.add(rule)
        await session.flush()
        row = AlertHistory(
            rule_id=rule.id, alert_level="error", state=state, context_key=key,
            occurred_at=at, notified_at=at, channel="none", success=None,
        )
        session.add(row)
        if firing_state:
            session.add(AlertState(rule_id=rule.id, state="firing", context_key=key, fired_at=at))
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


@pytest.mark.asyncio
async def test_manual_resolve_text_for_host_key_is_unchanged(settings) -> None:
    history_id = await _history(HOST_KEY, firing_state=True)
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
