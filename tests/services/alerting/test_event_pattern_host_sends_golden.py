"""既定（``grouping`` が無い・``host``）の障害パターンのルールの送信を固定する（Issue #573 の PR F2）。

PR F2 で状態の列と評価の流れを変える前に、今の送信（通知履歴の行と送信待ちの件名・本文・通知の JSON）と
状態を、同じクラスタに 5 台のホスト（共有のデバイスの PDL 2 台、ローカルのデバイスの PDL 3 台）がある場面で
固定する。関係（同じクラスタ）が揃っていても、既定のルールはホストごとに通知する。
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
    EventEntity,
    EventRecord,
    InventoryObject,
    InventoryRelation,
    InventorySyncRun,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.settings import get_settings

_PDL = "esx.problem.scsi.device.state.permanentloss"
_HOSTS = ("host-11", "host-12", "host-13", "host-14", "host-15")
_SHARED = "naa.600a0b80001"
_LOCAL = "mpx.vmhba32:C0:T0:L0"


def _device_of(host: str) -> str:
    return _SHARED if host in ("host-11", "host-12") else _LOCAL


async def _setup(config: dict) -> tuple:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with session_scope() as session:
        vc = VCenter(name="vc-golden", host="vc-golden", username="u", password="p")
        rule = AlertRule(name="PDL", rule_type="event_pattern", alert_level="critical", config=config)
        session.add_all([vc, rule])
        await session.flush()
        session.add(InventorySyncState(vcenter_id=vc.id, first_success_at=now - timedelta(days=1)))
        session.add_all(
            InventorySyncRun(vcenter_id=vc.id, observed_at=now - timedelta(minutes=m)) for m in (30, 20, 10)
        )
        session.add(InventoryObject(
            vcenter_id=vc.id, moid="domain-c1", entity_type="ClusterComputeResource", name="cl-01",
            first_seen_at=now - timedelta(days=1),
        ))
        session.add_all(
            InventoryRelation(
                vcenter_id=vc.id, kind="host_cluster", child_moid=host, parent_moid="domain-c1",
                valid_from=now - timedelta(days=1),
            )
            for host in _HOSTS
        )
        return vc.id, rule.id, now


async def _pdl(vid, key: int, host: str, at: datetime) -> None:
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=vid, vmware_key=key, occurred_at=at, event_type=_PDL,
            message=f"Device {_device_of(host)} has been removed or is permanently inaccessible.",
            entities=[EventEntity(
                vcenter_id=vid, role="host", position=0, is_primary=True,
                entity_moid=host, entity_name=f"esx-{host[-2:]}.example", entity_type="HostSystem",
            )],
        ))


def _normalize(text: str, vid, times: dict[datetime, str]) -> str:
    text = text.replace(str(vid), "<vc>")
    for at, label in times.items():
        text = text.replace(at.isoformat(), label)
    return text


async def _sends(vid, times: dict[datetime, str]) -> list[tuple]:
    async with session_scope() as session:
        rows = (await session.execute(
            select(AlertHistory, AlertNotificationOutbox)
            .join(AlertNotificationOutbox, AlertNotificationOutbox.history_id == AlertHistory.id)
            .order_by(AlertHistory.id)
        )).all()
    result = []
    for history, outbox in rows:
        notification = {
            key: value for key, value in outbox.notification.items()
            if key not in ("notified_at", "occurred_at", "history_id", "rule_id")
        }
        result.append((
            _normalize(history.context_key, vid, times),
            history.state,
            history.alert_level,
            _normalize(history.occurred_at.replace(tzinfo=timezone.utc).isoformat(), vid, times),
            _normalize(outbox.subject, vid, times),
            _normalize(outbox.body, vid, times),
            _normalize(repr(sorted(notification.items())), vid, times),
        ))
    return result


async def _states(vid, times) -> list[tuple]:
    async with session_scope() as session:
        states = (await session.scalars(select(AlertState).order_by(AlertState.id))).all()
    return [
        (
            _normalize(s.context_key, vid, times), s.state,
            _normalize(s.fired_at.replace(tzinfo=timezone.utc).isoformat(), vid, times),
            s.resolved_at is not None,
        )
        for s in states
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("config", [
    {"pattern_ids": ["pdl"], "cooldown_minutes": 10},
    {"pattern_ids": ["pdl"], "cooldown_minutes": 10, "grouping": "host"},
])
async def test_default_rule_sends_one_notification_per_host_like_before(config):
    vid, rule_id, now = await _setup(config)
    starts = {host: now - timedelta(minutes=8) + timedelta(seconds=i) for i, host in enumerate(_HOSTS)}
    times = {at: f"<t{i}>" for i, at in enumerate(starts.values())}
    for i, (host, at) in enumerate(starts.items()):
        await _pdl(vid, i, host, at)
    settings = get_settings().model_copy(update={"mock_mode": True})
    evaluator = AlertEvaluator(settings)
    assert (await evaluator.evaluate_all()).firings == 5

    # クールダウン中に伸びた分は吸収し、過ぎても新しい検知が無ければ送らない。
    extended = now - timedelta(minutes=1)
    times[extended] = "<t-ext>"
    await _pdl(vid, 100, "host-11", extended)
    assert (await evaluator.evaluate_all()).firings == 0
    async with session_scope() as session:
        for state in await session.scalars(select(AlertState)):
            state.last_notified_at = now - timedelta(minutes=11)
    assert (await evaluator.evaluate_all()).firings == 0
    later = now - timedelta(seconds=30)
    times[later] = "<t-late>"
    await _pdl(vid, 101, "host-12", later)
    assert (await evaluator.evaluate_all()).firings == 1

    async with session_scope() as session:
        await session.execute(delete(EventRecord))
    summary = await evaluator.evaluate_all()
    assert (summary.firings, summary.resolutions) == (0, 5)

    description = (
        "説明: ホストからストレージデバイス（LUN）が恒久的に失われた（PDL）と報告されました。"
        "パスが戻るのを待っても回復しません。まずデバイスの状態と、同じデバイスを使うほかのホストを確認してください。"
    )

    def expected(host: str, at: str, devices: str) -> tuple:
        key = f"<vc>:{host}:pdl"
        details = (
            "パターン: デバイスの恒久的な喪失（PDL） (クリティカル)\n"
            f"対象: esx-{host[-2:]}.example ({host})\n"
            "vCenter: vc-golden (<vc>)\n"
            f"期間: {at} ～ {at}\n"
            "件数: 1\n"
            f"{description}\n"
            f"範囲内で検知したデバイス: {devices}"
        )
        body = (
            "Alert is FIRING.\n\nLevel: クリティカル (critical)\nRule: PDL\n"
            f"Resource: {key}\nFired At: {at}\n\nDetails:\n{details}"
        )
        notification = repr(sorted({
            "alert_level": "critical", "context_key": key, "extra_context": {"details": details},
            "fired_at": at, "resolved_at": None, "rule_name": "PDL", "rule_type": "event_pattern",
            "snapshot_lookback_hours": 2, "state": "firing",
        }.items()))
        return (key, "firing", "critical", at, f"[FIRING][critical] PDL - {key}", body, notification)

    assert await _sends(vid, times) == [
        expected("host-11", "<t0>", _SHARED),
        expected("host-12", "<t1>", _SHARED),
        expected("host-13", "<t2>", _LOCAL),
        expected("host-14", "<t3>", _LOCAL),
        expected("host-15", "<t4>", _LOCAL),
        # 範囲には host-12 の検知が 2 件あり、どちらも同じデバイスなので 2 回並ぶ（今の振る舞い）。
        expected("host-12", "<t-late>", f"{_SHARED}、{_SHARED}"),
    ]
    assert await _states(vid, times) == [
        (f"<vc>:{host}:pdl", "resolved", label, True)
        for host, label in zip(_HOSTS, ("<t-ext>", "<t-late>", "<t2>", "<t3>", "<t4>"))
    ]
