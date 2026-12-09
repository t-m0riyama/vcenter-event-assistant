"""``grouping: "shared"`` の障害パターンのルールの評価（Issue #573 の PR F2）を、SQLite と PostgreSQL で確かめる。

PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す（スキーマを消す）。外への送信は
``mock_mode`` で模擬する（送信待ちの行を作るだけ）。評価のたびに新しい ``AlertEvaluator`` とセッションを使い、
プロセスの再起動をまたいでも、状態の列（通知済みのメンバー）だけで同じ判断になることを確かめる。

PDL で場面を作る。``mpx.`` のデバイスはホストをまたいで共有と言えないのでクラスタでまとまり、``naa.`` の
デバイスはデバイスでまとまる。PDL の時間幅は 5 分なので、開始が 5 分以内ならつながり、最初のメンバーから
15 分を超えると別のまとまりになる。
"""

from __future__ import annotations

import logging
import os
import random
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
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
from vcenter_event_assistant.db.session import reset_db, session_scope
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    as_utc,
    parse_event_pattern_context_key,
    parse_event_pattern_scope,
)
from vcenter_event_assistant.services.alerting.event_pattern_members import detection_device
from vcenter_event_assistant.services.event_patterns import grouping
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns
from vcenter_event_assistant.settings import get_settings

_PDL = "esx.problem.scsi.device.state.permanentloss"
_LOCAL = "mpx.vmhba32:C0:T0:L0"
_SHARED = "naa.600a0b80001"
_CL1 = [f"host-1{i:02d}" for i in range(12)]
_CL2 = ["host-201", "host-202", "host-203"]
_keys = iter(range(1, 10_000_000))


@pytest.fixture(params=["sqlite", "postgres"])
async def settings(request, tmp_path):
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB (schema is cleared)")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'grouping.db'}"
    settings = get_settings().model_copy(update={
        "database_url": url, "mock_mode": True, "alert_event_eval_lookback_hours": 1,
    })
    await reset_db()
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            if request.param == "postgres":
                await connection.execute(text("DROP SCHEMA public CASCADE"))
                await connection.execute(text("CREATE SCHEMA public"))
            cfg = alembic_config(settings=settings)
            await connection.run_sync(lambda sync: _run_with_connection(sync, cfg, lambda c: command.upgrade(c, "head")))
        yield settings
    finally:
        await reset_db()
        await engine.dispose()


class World:
    """1 つの vCenter と、クラスタ cl-01（12 台）・cl-02（3 台）、障害パターンのルール 1 つ。"""

    def __init__(self, settings, vid, rule_id, now: datetime) -> None:
        self.settings = settings
        self.vid = vid
        self.rule_id = rule_id
        self.now = now

    def at(self, minutes: float) -> datetime:
        """いまから ``minutes`` 分前。"""
        return self.now - timedelta(minutes=minutes)

    def key(self, middle: str) -> str:
        return f"{self.vid}:{middle}:pdl"

    async def pdl(self, host: str, minutes_ago: float, device: str = _LOCAL) -> int:
        key = next(_keys)
        async with session_scope(settings=self.settings) as session:
            session.add(EventRecord(
                vcenter_id=self.vid, vmware_key=key, occurred_at=self.at(minutes_ago), event_type=_PDL,
                message=f"Device {device} has been removed or is permanently inaccessible.",
                entities=[EventEntity(
                    vcenter_id=self.vid, role="host", position=0, is_primary=True,
                    entity_moid=host, entity_name=f"esx-{host[5:]}", entity_type="HostSystem",
                )],
            ))
        return key

    async def apd(self, host: str, *minutes_ago: float, device: str | None = None) -> None:
        """APD の開始を ``minutes_ago`` の各時刻に入れる（``device`` を名指しする本文か、名指しの無い本文）。"""
        message = f"Device {device} has entered the All Paths Down state." if device else "All Paths Down."
        async with session_scope(settings=self.settings) as session:
            for minutes in minutes_ago:
                session.add(EventRecord(
                    vcenter_id=self.vid, vmware_key=next(_keys), occurred_at=self.at(minutes),
                    event_type="esx.problem.storage.apd.start", message=message,
                    entities=[EventEntity(
                        vcenter_id=self.vid, role="host", position=0, is_primary=True,
                        entity_moid=host, entity_name=f"esx-{host[5:]}", entity_type="HostSystem",
                    )],
                ))

    async def evaluate(self) -> int:
        """再起動をまたぐように、評価のたびに新しい評価器とセッションを使う。"""
        return (await AlertEvaluator(self.settings).evaluate_all()).firings

    async def configure(self, **config) -> None:
        async with session_scope(settings=self.settings) as session:
            rule = await session.get(AlertRule, self.rule_id)
            rule.config = {"pattern_ids": ["pdl"], "cooldown_minutes": 10, **config}

    async def add_rule(self, **config) -> int:
        """同じ入力を別の設定で評価して比べるための 2 つ目のルール。"""
        async with session_scope(settings=self.settings) as session:
            rule = AlertRule(
                name=f"PDL {config}", rule_type="event_pattern", alert_level="critical",
                config={"pattern_ids": ["pdl"], "cooldown_minutes": 10, **config},
            )
            session.add(rule)
            await session.flush()
            return rule.id

    async def sends(self, rule_id: int | None = None) -> list[tuple[str, str, str | None, str, str]]:
        async with session_scope(settings=self.settings) as session:
            rows = (await session.execute(
                select(AlertHistory, AlertNotificationOutbox)
                .join(AlertNotificationOutbox, AlertNotificationOutbox.history_id == AlertHistory.id)
                .where(AlertHistory.rule_id == (rule_id or self.rule_id))
                .order_by(AlertHistory.id)
            )).all()
        return [
            (h.context_key.replace(f"{self.vid}:", ""), h.state, h.resource_label, o.subject, o.body)
            for h, o in rows
        ]

    async def states(self, rule_id: int | None = None) -> dict[str, tuple[str, list[str] | None]]:
        async with session_scope(settings=self.settings) as session:
            rows = (await session.scalars(
                select(AlertState).where(AlertState.rule_id == (rule_id or self.rule_id)).order_by(AlertState.id)
            )).all()
        return {
            s.context_key.replace(f"{self.vid}:", ""): (s.state, sorted(s.notified_members) if s.notified_members else None)
            for s in rows
        }

    async def cooldown_passes(self) -> None:
        async with session_scope(settings=self.settings) as session:
            await session.execute(update(AlertState).values(last_notified_at=self.now - timedelta(minutes=11)))

    async def advance(self, minutes: float) -> None:
        """時刻を進める（イベント・状態・記録の時刻を、まとめて ``minutes`` 分だけ過去へずらす）。"""
        delta = timedelta(minutes=minutes)
        async with session_scope(settings=self.settings) as session:
            for event in (await session.scalars(select(EventRecord))).all():
                event.occurred_at = as_utc(event.occurred_at) - delta
            for state in (await session.scalars(select(AlertState))).all():
                for name in ("fired_at", "resolved_at", "last_notified_at", "handed_over_at"):
                    value = getattr(state, name, None)
                    if value is not None:
                        setattr(state, name, as_utc(value) - delta)
                if state.notified_members:
                    state.notified_members = {
                        moid: (datetime.fromisoformat(at) - delta).isoformat()
                        for moid, at in state.notified_members.items()
                    }

    async def resolve(self, middle: str, rule_id: int | None = None) -> None:
        await AlertEvaluator(self.settings).resolve_event_alert_manually(rule_id or self.rule_id, self.key(middle))

    async def drop_events(self, *hosts: str) -> None:
        async with session_scope(settings=self.settings) as session:
            ids = select(EventEntity.event_id).where(EventEntity.entity_moid.in_(hosts))
            await session.execute(delete(EventRecord).where(EventRecord.id.in_(ids)))


async def _world(settings, **config) -> World:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with session_scope(settings=settings) as session:
        vc = VCenter(name="vc-group", host="vc-group", username="u", password="p")
        rule = AlertRule(
            name="PDL", rule_type="event_pattern", alert_level="critical",
            config={"pattern_ids": ["pdl"], "cooldown_minutes": 10, **config},
        )
        session.add_all([vc, rule])
        await session.flush()
        since = now - timedelta(days=1)
        session.add(InventorySyncState(vcenter_id=vc.id, first_success_at=since))
        session.add_all(InventorySyncRun(vcenter_id=vc.id, observed_at=now - timedelta(minutes=m)) for m in range(0, 70, 10))
        for moid, name in (("domain-c1", "cl-01"), ("domain-c2", "cl-02")):
            session.add(InventoryObject(
                vcenter_id=vc.id, moid=moid, entity_type="ClusterComputeResource", name=name, first_seen_at=since,
            ))
        for cluster, hosts in (("domain-c1", _CL1), ("domain-c2", _CL2)):
            session.add_all(
                InventoryRelation(
                    vcenter_id=vc.id, kind="host_cluster", child_moid=host, parent_moid=cluster, valid_from=since,
                )
                for host in hosts
            )
        return World(settings, vc.id, rule.id, now)


@pytest.mark.asyncio
async def test_shared_rule_sends_one_notification_for_a_cluster_with_the_host_count(settings) -> None:
    world = await _world(settings, grouping="shared")
    for i, host in enumerate(_CL1):
        await world.pdl(host, 8 - i * 0.1)
    assert await world.evaluate() == 1
    [(key, state, label, subject, body)] = await world.sends()
    assert key == "@cluster/domain-c1:pdl" and state == "firing"
    assert label == "クラスタ cl-01（ホスト 12 台）"
    assert subject == "[FIRING][critical] PDL - クラスタ cl-01（ホスト 12 台）"
    assert f"Resource: {label}\n" in body
    assert "対象: クラスタ cl-01（ホスト 12 台）\n" in body
    # ホストは表示の順に 10 台まで、残りは「ほか n 台」。
    assert "ほか 2 台" in body and body.count("esx-") == 10
    assert "関係の時刻: " in body and "評価の範囲: 直近 1 時間の検知" in body
    assert "件数: 12" in body
    # 候補のデータストアは通知に入れない（8.1 の 16）。
    assert "候補" not in body and "データストア" not in body
    assert (await world.states())["@cluster/domain-c1:pdl"] == ("firing", sorted(_CL1))
    # 同じ検知では、評価をやり直しても送らない。
    assert await world.evaluate() == 0


@pytest.mark.asyncio
async def test_shared_rule_keeps_host_keys_for_a_single_host_and_sends_like_host_rules(settings) -> None:
    world = await _world(settings, grouping="shared")
    await world.pdl("host-100", 5)
    assert await world.evaluate() == 1
    [(key, _, label, subject, body)] = await world.sends()
    # 1 台だけならホストの鍵のまま。表記は残さず、件名と本文は既定のルールと同じ形。
    assert (key, label) == ("host-100:pdl", None)
    assert subject == f"[FIRING][critical] PDL - {world.key('host-100')}"
    assert "対象: esx-100 (host-100)\n" in body and "範囲内で検知したデバイス: mpx.vmhba32:C0:T0:L0" in body


@pytest.mark.asyncio
async def test_device_keys_use_lowercase_ids_and_cross_clusters(settings) -> None:
    world = await _world(settings, grouping="shared")
    await world.pdl("host-100", 5, _SHARED.upper().replace("NAA", "naa"))
    await world.pdl("host-201", 4, _SHARED)
    assert await world.evaluate() == 1
    [(key, _, label, subject, body)] = await world.sends()
    # 鍵の ID は小文字にそろえる（まとめる処理と同じ）。クラスタをまたいでもまとまる。
    assert key == f"@device/{_SHARED}:pdl"
    assert label == f"デバイス {_SHARED}（ホスト 2 台）"
    assert subject.endswith(f"デバイス {_SHARED}（ホスト 2 台）")
    # デバイスのまとまりには関係の時刻も、デバイスの一覧の行も無い（ID は対象の行にある）。
    assert "関係の時刻" not in body and "範囲内で検知したデバイス" not in body


@pytest.mark.asyncio
async def test_members_grow_late_host_and_cooldown(settings) -> None:
    world = await _world(settings, grouping="shared")
    await world.pdl("host-100", 10)
    assert await world.evaluate() == 1  # 1 台: ホストの鍵
    await world.pdl("host-101", 9)
    # 2 台目が加わると共通の対象の鍵になり、host-101 は未通知なので送る。ホストの鍵は通知せずに解消する。
    assert await world.evaluate() == 1
    assert await world.states() == {
        "host-100:pdl": ("resolved", ["host-100"]),
        "@cluster/domain-c1:pdl": ("firing", ["host-100", "host-101"]),
    }
    # 後から届いた別のホストの検知（まとまりの最後の時刻より前に終わる）は、まだどの通知にも入っていないので、
    # クールダウン中でもその評価で送る（R2。待たせると、検知が評価の範囲から外れて一度も通知されないことがある）。
    await world.pdl("host-102", 9.5)
    assert await world.evaluate() == 1
    # クールダウンを過ぎても、新しい検知が無ければ送らない。
    await world.cooldown_passes()
    assert await world.evaluate() == 0
    sends = await world.sends()
    assert [label for _, _, label, _, _ in sends] == [
        None, "クラスタ cl-01（ホスト 2 台）", "クラスタ cl-01（ホスト 3 台）",
    ]
    # 同じ検知なら、クールダウンを過ぎても送らない。
    await world.cooldown_passes()
    assert await world.evaluate() == 0


@pytest.mark.asyncio
async def test_members_shrink_back_to_one_host_without_a_new_notification(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 1
    await world.drop_events("host-101")
    # 1 台に戻ると鍵はホストの鍵になるが、host-100 は共通の対象の鍵で通知済みなので送らずに引き継ぐ。
    assert await world.evaluate() == 0
    assert await world.states() == {
        "@cluster/domain-c1:pdl": ("resolved", ["host-100", "host-101"]),
        "host-100:pdl": ("firing", ["host-100"]),
    }
    async with session_scope(settings=settings) as session:
        states = {s.context_key: s for s in await session.scalars(select(AlertState))}
    # クールダウンも引き継ぐ。
    assert states[world.key("host-100")].last_notified_at == states[world.key("@cluster/domain-c1")].last_notified_at
    # 引き継いだあとの新しい検知は、クールダウン中なので吸収する（吸収した検知は、ホストのルールと同じく後から
    # 送り直さない）。クールダウンを過ぎてから届いた検知は送る。
    await world.pdl("host-100", 4)
    assert await world.evaluate() == 0
    await world.cooldown_passes()
    assert await world.evaluate() == 0
    await world.pdl("host-100", 0)
    assert await world.evaluate() == 1
    assert [key for key, *_ in await world.sends()] == ["@cluster/domain-c1:pdl", "host-100:pdl"]


@pytest.mark.asyncio
async def test_two_chains_in_one_cluster_share_one_key(settings) -> None:
    world = await _world(settings, grouping="shared")
    # 最初のメンバーから 15 分を超えて始まった検知は別のまとまりになるが、鍵は同じなので 1 件にまとめる。
    for host, minutes in (("host-100", 40), ("host-101", 39), ("host-102", 10), ("host-103", 9)):
        await world.pdl(host, minutes)
    await world.pdl("host-201", 9)
    await world.pdl("host-202", 8)
    assert await world.evaluate() == 2
    sends = sorted((key, label) for key, _, label, _, _ in await world.sends())
    assert sends == [
        ("@cluster/domain-c1:pdl", "クラスタ cl-01（ホスト 4 台）"),
        ("@cluster/domain-c2:pdl", "クラスタ cl-02（ホスト 2 台）"),
    ]


@pytest.mark.asyncio
async def test_a_group_split_into_two_clusters_is_taken_over(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9.8), ("host-102", 9.6), ("host-103", 9.4)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 1
    # インベントリの記録が直り、host-102・103 は cl-02 だったことになった。まとまりは 2 つに割れる。
    async with session_scope(settings=settings) as session:
        await session.execute(
            update(InventoryRelation)
            .where(InventoryRelation.child_moid.in_(["host-102", "host-103"]))
            .values(parent_moid="domain-c2")
        )
    # どちらの鍵のメンバーも通知済みなので送らない。
    assert await world.evaluate() == 0
    states = await world.states()
    assert states["@cluster/domain-c1:pdl"][0] == "firing"
    assert states["@cluster/domain-c2:pdl"] == ("firing", ["host-102", "host-103"])
    # 割れたあとの鍵に新しいホストが加われば送る。
    await world.pdl("host-201", 9.2)
    await world.cooldown_passes()
    assert await world.evaluate() == 1
    assert (await world.sends())[-1][2] == "クラスタ cl-02（ホスト 3 台）"


@pytest.mark.asyncio
async def test_cluster_and_device_keys_take_over_each_other(settings, monkeypatch) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes, _SHARED)
    # まず、この naa の ID を共有のデバイスと読まない（クラスタでまとまる）。
    real = grouping.shared_device_id
    monkeypatch.setattr(grouping, "shared_device_id", lambda detection: None)
    assert await world.evaluate() == 1
    assert [key for key, *_ in await world.sends()] == ["@cluster/domain-c1:pdl"]

    # 共有のデバイスの読み方が変わり（PR C・G）、共通の対象がクラスタからデバイスに変わった。通知済みなので送らない。
    monkeypatch.setattr(grouping, "shared_device_id", real)
    assert await world.evaluate() == 0
    assert (await world.states())[f"@device/{_SHARED}:pdl"] == ("firing", ["host-100", "host-101"])
    # 逆も同じ（同じデバイスの検知なので、デバイスの鍵の記録で済んでいる）。
    monkeypatch.setattr(grouping, "shared_device_id", lambda detection: None)
    assert await world.evaluate() == 0
    states = await world.states()
    assert states["@cluster/domain-c1:pdl"][0] == "firing" and states[f"@device/{_SHARED}:pdl"][0] == "resolved"
    assert len(await world.sends()) == 1


@pytest.mark.asyncio
async def test_switching_the_rule_between_host_and_shared_does_not_resend(settings) -> None:
    world = await _world(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9), ("host-102", 8)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 3
    await world.configure(grouping="shared")
    assert await world.evaluate() == 0
    states = await world.states()
    assert states["@cluster/domain-c1:pdl"] == ("firing", ["host-100", "host-101", "host-102"])
    assert {key: state for key, (state, _) in states.items() if key.startswith("host-")} == {
        "host-100:pdl": "resolved", "host-101:pdl": "resolved", "host-102:pdl": "resolved",
    }
    # host に戻しても送らない。ホストの鍵は発火中に戻り、共通の対象の鍵は通知せずに解消する。
    await world.configure(grouping="host")
    assert await world.evaluate() == 0
    states = await world.states()
    assert states["@cluster/domain-c1:pdl"][0] == "resolved"
    assert all(states[f"{host}:pdl"][0] == "firing" for host in ("host-100", "host-101", "host-102"))
    # 新しいホストは送る（host のルールでは今までどおりホストごと）。
    await world.pdl("host-103", 7)
    assert await world.evaluate() == 1
    assert len(await world.sends()) == 4


@pytest.mark.asyncio
async def test_legacy_states_without_members(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    # 列を足す前にホストの鍵で発火していた状態（記録は NULL）。host-100 は fired_at まで済んでいるとみなす。
    async with session_scope(settings=settings) as session:
        session.add(AlertState(
            rule_id=world.rule_id, context_key=world.key("host-100"), state="firing",
            fired_at=world.at(10), last_notified_at=world.at(10),
        ))
    # host-101 は済んでいないので送る。
    assert await world.evaluate() == 1
    assert (await world.sends())[0][0] == "@cluster/domain-c1:pdl"


@pytest.mark.asyncio
async def test_manual_resolution_of_a_shared_key_uses_the_last_label(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 1
    await AlertEvaluator(settings).resolve_event_alert_manually(world.rule_id, world.key("@cluster/domain-c1"))
    [_, (key, state, label, subject, body)] = await world.sends()
    assert (key, state, label) == ("@cluster/domain-c1:pdl", "resolved", "クラスタ cl-01（ホスト 2 台）")
    assert subject == "[RESOLVED][critical] PDL - クラスタ cl-01（ホスト 2 台）"
    assert "（クラスタ cl-01（ホスト 2 台））" not in body and "(クラスタ cl-01（ホスト 2 台）)" in body
    # 手動で解消した鍵は、同じ検知では発火に戻さない。
    assert await world.evaluate() == 0
    assert (await world.states())["@cluster/domain-c1:pdl"][0] == "resolved"


@pytest.mark.asyncio
async def test_host_rule_ignores_resolved_shared_states(settings) -> None:
    world = await _world(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    # shared で通知し、手動で解消した鍵が残っている。host のルールでは、解消済みの鍵は送信を止めない。
    async with session_scope(settings=settings) as session:
        session.add(AlertState(
            rule_id=world.rule_id, context_key=world.key("@cluster/domain-c1"), state="resolved",
            fired_at=world.at(9), resolved_at=world.at(1), last_notified_at=world.at(9),
            notified_members={"host-100": world.at(10).isoformat(), "host-101": world.at(9).isoformat()},
        ))
    assert await world.evaluate() == 2
    assert [key for key, *_ in await world.sends()] == ["host-100:pdl", "host-101:pdl"]


@pytest.mark.asyncio
async def test_invalid_grouping_in_a_stored_rule_is_skipped_with_a_warning(settings, caplog) -> None:
    world = await _world(settings, grouping="cluster")
    await world.pdl("host-100", 5)
    with caplog.at_level(logging.WARNING):
        assert await world.evaluate() == 0
    assert "invalid config" in caplog.text
    assert await world.sends() == []


# --- PR F2 のレビュー（S1〜S3）の再現 -------------------------------------------------------

_SHARED_2 = "naa.600a0b80002"


@pytest.mark.asyncio
async def test_manually_resolved_shared_key_stays_resolved(settings) -> None:
    """S1・P1: 手動で解消した鍵は、新しい検知が無いかぎり、通知なしで発火中に戻らない。"""
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 40), ("host-101", 39), ("host-100", 10)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 2
    assert {key for key, *_ in await world.sends()} == {"@cluster/domain-c1:pdl", "host-100:pdl"}
    await AlertEvaluator(settings).resolve_event_alert_manually(world.rule_id, world.key("@cluster/domain-c1"))
    assert await world.evaluate() == 0
    assert (await world.states())["@cluster/domain-c1:pdl"][0] == "resolved"
    assert len(await world.sends()) == 3  # 2 通と、手動の解消の 1 通


@pytest.mark.asyncio
async def test_extension_during_key_switch_respects_cooldown(settings) -> None:
    """S2・P2: 鍵が入れ替わる評価で、通知済みのホストの検知が伸びただけなら、クールダウン中は吸収する。"""
    world = await _world(settings, grouping="shared")
    host_rule = await world.add_rule()
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    await world.evaluate()
    assert len(await world.sends()) == 1
    await world.drop_events("host-101")
    await world.pdl("host-100", 4)
    await world.evaluate()
    # host のルールは、host-100 の延長をクールダウン中なので吸収する。shared も同じ。
    assert len(await world.sends(host_rule)) == 2
    assert len(await world.sends()) == 1
    assert (await world.states())["host-100:pdl"][0] == "firing"
    # クールダウンを過ぎても、吸収した延長は送り直さない（host のルールと同じ）。
    await world.cooldown_passes()
    await world.evaluate()
    assert len(await world.sends(host_rule)) == 2
    assert len(await world.sends()) == 1


@pytest.mark.asyncio
async def test_other_device_on_a_grouped_host_is_not_absorbed(settings) -> None:
    """S3・P3: まとまりに入ったホストの別の LUN の PDL を、別の鍵の範囲で黙って吸収しない。"""
    world = await _world(settings, grouping="shared")
    host_rule = await world.add_rule()
    await world.pdl("host-100", 10, _SHARED)
    await world.pdl("host-101", 8, _SHARED)
    await world.evaluate()
    assert [key for key, *_ in await world.sends()] == [f"@device/{_SHARED}:pdl"]
    await world.cooldown_passes()
    await world.pdl("host-100", 9, _SHARED_2)
    await world.evaluate()
    assert len(await world.sends(host_rule)) == 3
    sends = await world.sends()
    assert [key for key, *_ in sends] == [f"@device/{_SHARED}:pdl", "host-100:pdl"]
    assert _SHARED_2 in sends[-1][4]


@pytest.mark.asyncio
async def test_single_host_with_a_shared_device_keeps_the_host_key(settings) -> None:
    """naa のデバイスでも、ホストが 1 台だけならホストの鍵（MIN_GROUP_HOSTS）。"""
    world = await _world(settings, grouping="shared")
    await world.pdl("host-100", 5, _SHARED)
    await world.pdl("host-100", 4, _SHARED_2)
    assert await world.evaluate() == 1
    assert [key for key, *_ in await world.sends()] == ["host-100:pdl"]


# --- 同じ入力を host と shared のルールに流して比べる（P1〜P3） -------------------------------


async def _compare(settings) -> tuple[World, int]:
    world = await _world(settings, grouping="shared")
    return world, await world.add_rule()


async def _counts(world: World, host_rule: int) -> tuple[int, int]:
    return len(await world.sends(host_rule)), len(await world.sends())


@pytest.mark.asyncio
async def test_compare_growth_late_hosts_and_cooldown(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    await world.evaluate()
    assert await _counts(world, host_rule) == (1, 1)
    await world.pdl("host-101", 9)
    await world.evaluate()
    # 2 台目: host は host-101 の鍵で 1 通、shared はまとまりで 1 通（台数が増えた）。
    assert await _counts(world, host_rule) == (2, 2)
    # 通知済みのホストの延長は、どちらもクールダウン中は吸収する。
    await world.pdl("host-100", 5)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 2)
    await world.cooldown_passes()
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 2)
    # クールダウンの後の新しい延長は、どちらも送る（shared はまとまりで 1 通）。
    await world.pdl("host-100", 1)
    await world.pdl("host-101", 1)
    await world.evaluate()
    assert await _counts(world, host_rule) == (4, 3)


@pytest.mark.asyncio
async def test_compare_one_host_in_two_device_groups(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10, _SHARED)
    await world.pdl("host-101", 9, _SHARED)
    await world.pdl("host-100", 8, _SHARED_2)
    await world.pdl("host-102", 7, _SHARED_2)
    await world.evaluate()
    # host はホストごとに 3 通。shared はデバイスごとに 2 通で、host-100 は両方に入る（どちらの LUN も通知に出る）。
    assert await _counts(world, host_rule) == (3, 2)
    bodies = [body for *_, body in await world.sends()]
    assert all("esx-100" in body for body in bodies)
    await world.cooldown_passes()
    # 片方のデバイスだけ伸びる。host は host-100 で 1 通、shared はそのデバイスのまとまりで 1 通。
    await world.pdl("host-100", 2, _SHARED_2)
    await world.evaluate()
    assert await _counts(world, host_rule) == (4, 3)
    assert (await world.sends())[-1][0] == f"@device/{_SHARED_2}:pdl"


@pytest.mark.asyncio
async def test_compare_group_resolves_and_recurs(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    await world.drop_events("host-100", "host-101")
    await world.evaluate()
    states = await world.states()
    assert states["@cluster/domain-c1:pdl"][0] == "resolved"
    # 再発。解消済みなので、どちらもクールダウンに関係なく送る。
    for host, minutes in (("host-100", 3), ("host-101", 2)):
        await world.pdl(host, minutes)
    await world.evaluate()
    assert await _counts(world, host_rule) == (4, 2)


@pytest.mark.asyncio
async def test_compare_manual_resolution(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    await world.evaluate()
    evaluator = AlertEvaluator(settings)
    await evaluator.resolve_event_alert_manually(world.rule_id, world.key("@cluster/domain-c1"))
    for host in ("host-100", "host-101"):
        await evaluator.resolve_event_alert_manually(host_rule, world.key(host))
    # 新しい検知が無いので、どちらも解消のまま（解消の通知だけ）。
    await world.evaluate()
    assert await _counts(world, host_rule) == (4, 2)
    # 新しい検知があれば、どちらもクールダウンに関係なく送る。
    await world.pdl("host-100", 1)
    await world.evaluate()
    assert await _counts(world, host_rule) == (5, 3)


@pytest.mark.asyncio
async def test_compare_late_extension_older_than_the_group(settings) -> None:
    """共通の対象の鍵の fired_at（まとまりの最大）で、別のホストの延長を済ませない（P3）。"""
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    await world.pdl("host-101", 8)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    await world.cooldown_passes()
    # host-100 の検知が、まとまりの最後（8 分前）より前の 9 分前まで伸びた。どちらも送る。
    await world.pdl("host-100", 9)
    await world.evaluate()
    assert await _counts(world, host_rule) == (3, 2)


@pytest.mark.asyncio
async def test_compare_other_device_during_cooldown(settings) -> None:
    """許す差: まとまったホストの別の LUN は、host のルールならクールダウン中で吸収するが、shared ではすぐ送る。

    shared のデバイスの鍵の記録は、そのデバイスの検知にしか当てないため。host のルールより知らせることが多い側の
    差なので、P3 に沿う。
    """
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10, _SHARED)
    await world.pdl("host-101", 8, _SHARED)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    await world.pdl("host-100", 5, _SHARED_2)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 2)
    assert (await world.sends())[-1][0] == "host-100:pdl"


# --- 概要の発火中の行の表記（状態の resource_label、SQLite と PostgreSQL） ----------------------


async def _labels(world: World) -> dict[str, str]:
    async with session_scope(settings=world.settings) as session:
        states = (await session.scalars(select(AlertState).where(
            AlertState.state == "firing", AlertState.rule_id == world.rule_id,
        ))).all()
    return {s.context_key.replace(f"{world.vid}:", ""): s.resource_label for s in states if s.resource_label}


@pytest.mark.asyncio
async def test_dashboard_label_follows_the_current_firing(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9.8), ("host-102", 9.6), ("host-103", 9.4)):
        await world.pdl(host, minutes)
    await world.evaluate()
    assert await _labels(world) == {"@cluster/domain-c1:pdl": "クラスタ cl-01（ホスト 4 台）"}
    # クールダウン中に吸収した延長（fired_at が通知より後に進む）のあとも、その発火の台数を出す。
    await world.pdl("host-100", 5)
    await world.evaluate()
    assert await _labels(world) == {"@cluster/domain-c1:pdl": "クラスタ cl-01（ホスト 4 台）"}
    # まとまりが割れ、別の鍵から引き継いだ発火は、自分の通知が無いので表記を返さない（台数の無い名前を出す）。
    async with session_scope(settings=settings) as session:
        await session.execute(
            update(InventoryRelation)
            .where(InventoryRelation.child_moid.in_(["host-102", "host-103"]))
            .values(parent_moid="domain-c2")
        )
    await world.evaluate()
    labels = await _labels(world)
    assert labels.get("@cluster/domain-c1:pdl") == "クラスタ cl-01（ホスト 4 台）"
    assert "@cluster/domain-c2:pdl" not in labels


# --- PR F2 の再レビュー（R1〜R5）の再現 ---------------------------------------------------------


@pytest.mark.asyncio
async def test_rereview_1_extension_on_a_key_closed_by_a_switch_respects_cooldown(settings) -> None:
    """R3・R5: 入れ替わりで閉じた鍵に戻った延長は、クールダウン中なら送らない（自動で解消した鍵でも）。"""
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    await world.evaluate()
    assert await _counts(world, host_rule) == (1, 1)
    await world.pdl("host-101", 9)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 2)
    assert (await world.states())["host-100:pdl"][0] == "resolved"
    await world.drop_events("host-101")
    await world.pdl("host-100", 1)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 2)
    assert (await world.states())["host-100:pdl"][0] == "firing"


@pytest.mark.asyncio
async def test_rereview_2a_new_host_is_notified_at_once_with_a_long_cooldown(settings) -> None:
    """R2: 記録に無いホストは、クールダウン中でもその評価で通知する（待たせると範囲から外れて消える）。"""
    world, host_rule = await _compare(settings)
    await world.configure(grouping="shared", cooldown_minutes=60)
    async with session_scope(settings=settings) as session:
        rule = await session.get(AlertRule, host_rule)
        rule.config = {"pattern_ids": ["pdl"], "cooldown_minutes": 60}
    await world.pdl("host-100", 5)
    await world.pdl("host-101", 4)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    await world.pdl("host-102", 4.5)
    await world.evaluate()
    assert await _counts(world, host_rule) == (3, 2)
    assert "esx-102" in (await world.sends())[-1][4]
    await world.advance(70)
    await world.evaluate()
    assert await _counts(world, host_rule) == (3, 2)


@pytest.mark.asyncio
async def test_rereview_2b_new_host_is_notified_before_it_leaves_the_window(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 52)
    await world.pdl("host-101", 51)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    await world.pdl("host-102", 51.5)
    await world.evaluate()
    assert await _counts(world, host_rule) == (3, 2)
    assert "esx-102" in (await world.sends())[-1][4]
    await world.advance(10)
    await world.evaluate()
    assert await _counts(world, host_rule) == (3, 2)


@pytest.mark.asyncio
async def test_rereview_3_manually_resolved_group_stays_resolved(settings) -> None:
    """R4: 手動で解消したまとまりは、検知がすべて別の鍵の記録で済んでいても、解消のまま。"""
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 50), ("host-101", 49), ("host-100", 30), ("host-101", 10)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 3
    await world.resolve("@cluster/domain-c1")
    assert await world.evaluate() == 0
    assert (await world.states())["@cluster/domain-c1:pdl"][0] == "resolved"


@pytest.mark.asyncio
async def test_rereview_apd_device_record_does_not_cover_another_device_of_the_host(settings) -> None:
    """R1 の単位の変換: @device の記録は〔ホスト, そのデバイス〕だけを知る（レビュアーの推測の確認）。

    APD のデバイスのまとまり（naa.…01）が通知済みのところへ、同じホストで別のデバイス（naa.…02）の APD が
    続き（ホストの検知が 2 つのデバイスを名指しするので、クラスタのまとまりに落ちる）、host-102 にも届く。@device の記録を借りても、クラスタの鍵ではホストの単位を知らないので、同じ評価で
    通知する（記録を広げて、記録の無い別のデバイスの検知を済んだことにはしない）。
    """
    world, host_rule = await _compare(settings)
    await world.configure(grouping="shared", pattern_ids=["apd-repeated"])
    async with session_scope(settings=settings) as session:
        (await session.get(AlertRule, host_rule)).config = {"pattern_ids": ["apd-repeated"], "cooldown_minutes": 10}
    await world.apd("host-100", 50, 46, device=_SHARED)
    await world.apd("host-101", 49, 45, device=_SHARED)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    assert (await world.states())[f"@device/{_SHARED}:apd-repeated"][0] == "firing"
    # クールダウン中に、host-100 は別のデバイスの APD が続き、host-102 にも名指しの無い APD が届く。
    await world.apd("host-100", 5, 3, device=_SHARED_2)
    await world.apd("host-102", 5, 2)
    await world.evaluate()
    states = await world.states()
    assert states["@cluster/domain-c1:apd-repeated"][0] == "firing"
    # host は host-102 だけ送る（host-100 はクールダウン中の延長）。shared はクラスタの鍵で送り、host-100 も本文に入る。
    assert await _counts(world, host_rule) == (3, 2)
    body = (await world.sends())[-1][4]
    assert "esx-100" in body and "esx-102" in body
    # 入力が変わらなければ、次の評価は送らない。
    assert await world.evaluate() == 0



@pytest.mark.asyncio
async def test_rereview_apd_device_record_is_converted_to_the_pair_only(settings) -> None:
    """@device の記録は、クラスタの鍵ではホストの単位にならない。同じホストたちが別のデバイスへ移ると通知する。

    ホストごとの通知はホストの単位なので、クールダウン中の延長として送らない（許した差: @device は別の
    デバイスを新しい単位とみなし、ホストごとの通知より早く送る）。
    """
    world, host_rule = await _compare(settings)
    await world.configure(grouping="shared", pattern_ids=["apd-repeated"])
    async with session_scope(settings=settings) as session:
        (await session.get(AlertRule, host_rule)).config = {"pattern_ids": ["apd-repeated"], "cooldown_minutes": 10}
    await world.apd("host-100", 50, 46, device=_SHARED)
    await world.apd("host-101", 49, 45, device=_SHARED)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    await world.apd("host-100", 5, 3, device=_SHARED_2)
    await world.apd("host-101", 4, 2, device=_SHARED_2)
    await world.evaluate()
    states = await world.states()
    assert states["@cluster/domain-c1:apd-repeated"] == ("firing", ["host-100", "host-101"])
    assert states[f"@device/{_SHARED}:apd-repeated"][0] == "resolved"
    assert await _counts(world, host_rule) == (2, 2)
    assert await world.evaluate() == 0



@pytest.mark.asyncio
async def test_rereview_seed219_old_resolved_key_takes_over_a_split_group(settings) -> None:
    """乱数の筋書き seed 219（I5）: 範囲外で解消した古い鍵に、割れたまとまりの通知済みの検知が戻ると引き継ぐ。

    R4 の「本当に解消した鍵は解消のまま」は、解消より前に通知した検知だけに当てる。解消より後に別の鍵が通知した
    検知は前の出来事の解消と関係ないので、状態が無い鍵と同じく通知せずに発火中にする。
    """
    world = await _world(settings, grouping="shared")
    await world.pdl("host-100", 0)
    assert await world.evaluate() == 1
    await world.advance(70)
    assert await world.evaluate() == 0
    assert (await world.states())["host-100:pdl"][0] == "resolved"
    await world.pdl("host-101", 4)
    await world.pdl("host-100", 0)
    assert await world.evaluate() == 1
    assert (await world.states())["@cluster/domain-c1:pdl"][0] == "firing"
    # host-101 の検知の始まりが早まり、開始が 5 分を超えて離れるので、まとまりが割れる。
    await world.pdl("host-101", 6)
    assert await world.evaluate() == 0
    states = await world.states()
    assert states["host-100:pdl"][0] == "firing" and states["host-101:pdl"][0] == "firing"
    assert states["@cluster/domain-c1:pdl"][0] == "resolved"


@pytest.mark.asyncio
async def test_rereview_seed261_manually_resolved_detections_are_not_sent_again_after_a_split(settings) -> None:
    """乱数の筋書き seed 261（I2）: 手動で解消したまとまりが割れても、閉じた検知をホストの鍵で送り直さない。

    手動の解消の記録は単位を「知っている」ことにはしない（R1）が、記録の時刻までの検知は済んだ検知として数える。
    その後の新しい検知は、本当の解消の後なので通知する。
    """
    world = await _world(settings, grouping="shared")
    await world.pdl("host-202", 6, device=_SHARED_2)
    await world.pdl("host-103", 2, device=_SHARED_2)
    await world.pdl("host-100", 0, device=_SHARED_2)
    assert await world.evaluate() == 1
    await world.resolve(f"@device/{_SHARED_2}")
    await world.drop_events("host-103")
    assert await world.evaluate() == 0
    assert "host-100:pdl" not in await world.states()
    await world.pdl("host-100", 0, device=_SHARED_2)
    await world.advance(1)
    await world.pdl("host-100", 0, device=_SHARED_2)
    assert await world.evaluate() == 1
    assert (await world.sends())[-1][0] == "host-100:pdl"



@pytest.mark.asyncio
async def test_rereview_borrowed_range_is_the_record_not_fired_at(settings) -> None:
    """別の鍵から借りる範囲は記録の時刻だけ（@cluster の fired_at はほかのホストを含めた最大なので広げない）。

    host-100 の延長（6 分前。開始の差が 5 分以内なのでクラスタのまとまりに入る）を吸収して、@cluster の fired_at は
    6 分前になる。host-101 の記録は 9 分前のまま。クールダウンの後、host-101 の 7 分前の検知がデバイスの鍵へ移る。
    fired_at まで広げると済んだことになり、ホストごとの通知が送る host-101 を送らない。
    """
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    await world.pdl("host-101", 9)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    await world.pdl("host-100", 6)
    await world.evaluate()
    assert await _counts(world, host_rule) == (2, 1)
    await world.cooldown_passes()
    await world.pdl("host-100", 6.5, device=_SHARED)
    await world.pdl("host-101", 7, device=_SHARED)
    await world.evaluate()
    assert await _counts(world, host_rule) == (3, 2)
    assert (await world.sends())[-1][0] == f"@device/{_SHARED}:pdl"



@pytest.mark.asyncio
async def test_rereview_switch_after_an_absorbed_extension_does_not_resend(settings) -> None:
    """ホストの鍵でクールダウン中に吸収した延長は、ルールを shared に切り替えて鍵が変わっても送り直さない。"""
    world = await _world(settings)
    await world.pdl("host-100", 10)
    await world.pdl("host-101", 9)
    assert await world.evaluate() == 2
    # 開始の差が 5 分以内なので、shared ではクラスタのまとまりに入る（記録は 10 分前のまま、fired_at は 6 分前）。
    await world.pdl("host-100", 6)
    assert await world.evaluate() == 0
    await world.cooldown_passes()
    await world.configure(grouping="shared")
    assert await world.evaluate() == 0
    assert (await world.states())["@cluster/domain-c1:pdl"][0] == "firing"


# --- 乱数の筋書きで不変条件を確かめる（PR F2 の再レビュー） -----------------------------------
#
# 同じ入力を host と shared のルールに流し、評価のたびに I1〜I6 を確かめる。落ちたら種と手順を出す（固定の
# テストに写す）。本数は環境変数 VEA_GROUPING_SCENARIOS（既定 300）。

_APD = "esx.problem.storage.apd.start"
_RANDOM_HOSTS = ["host-100", "host-101", "host-102", "host-103", "host-201", "host-202"]
_RANDOM_DEVICES = [_SHARED, _SHARED_2, _LOCAL]
_PATTERNS = ["pdl", "apd-repeated"]
_ESX = re.compile(r"esx-(\d+)")


class _Scenario:
    def __init__(self, world: World, host_rule: int, seed: int) -> None:
        self.world = world
        self.host_rule = host_rule
        self.rng = random.Random(seed)
        self.seed = seed
        self.log: list[str] = []
        self.shared_hosts: set[str] = set()  # shared のどれかの通知に入ったホスト（累積）
        self.seen_pairs: set[tuple[str, str, str | None]] = set()  # 範囲に現れた（パターン, ホスト, デバイス）
        self.ever_hosts: dict[str, set[str]] = defaultdict(set)  # 範囲に現れたホスト（デバイスごと、"*" は全部）
        self.manual: dict[str, int] = {}  # 手動で解消した shared の鍵 → そのときの「入力の版」
        self.input_version = 0  # イベントの追加と分類の切り替えで進む
        self.sent = {"host": 0, "shared": 0, "scope": 0, "resolve": 0}
        self.snapshot = ""

    def fail(self, message: str) -> None:
        steps = "\n".join(f"  {i}: {step}" for i, step in enumerate(self.log))
        raise AssertionError(f"seed={self.seed}: {message}\n{steps}\n{self.snapshot}")

    async def add_event(self, host: str, minutes_ago: float, event_type: str, message: str) -> None:
        async with session_scope(settings=self.world.settings) as session:
            session.add(EventRecord(
                vcenter_id=self.world.vid, vmware_key=next(_keys),
                occurred_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
                event_type=event_type, message=message,
                entities=[EventEntity(
                    vcenter_id=self.world.vid, role="host", position=0, is_primary=True,
                    entity_moid=host, entity_name=f"esx-{host[5:]}", entity_type="HostSystem",
                )],
            ))
        self.input_version += 1

    async def step(self, monkeypatch) -> None:
        rng = self.rng
        op = rng.choices(
            ["pdl", "apd", "advance_short", "advance_long", "advance_out", "drop", "resolve", "classify"],
            weights=[30, 8, 12, 10, 3, 6, 6, 4],
        )[0]
        if op == "pdl":
            host, device, ago = rng.choice(_RANDOM_HOSTS), rng.choice(_RANDOM_DEVICES), rng.choice([0, 1, 3, 6])
            self.log.append(f"pdl {host} {device} {ago}m")
            await self.add_event(host, ago, _PDL, f"Device {device} has been removed or is permanently inaccessible.")
        elif op == "apd":
            host, ago = rng.choice(_RANDOM_HOSTS), rng.choice([1, 4])
            device = rng.choice([_SHARED, _SHARED_2, None])
            self.log.append(f"apd {host} {device} {ago}m")
            message = f"Device {device} has entered the All Paths Down state." if device else "All Paths Down."
            for minutes in (ago + 4, ago):
                await self.add_event(host, minutes, _APD, message)
        elif op == "advance_short":
            self.log.append("advance 3m")
            await self.world.advance(3)
        elif op == "advance_long":
            self.log.append("advance 11m")
            await self.world.advance(11)
        elif op == "advance_out":
            self.log.append("advance 70m")
            await self.world.advance(70)
        elif op == "drop":
            host = rng.choice(_RANDOM_HOSTS)
            self.log.append(f"drop {host}")
            await self.world.drop_events(host)
        elif op == "resolve":
            await self.resolve()
        else:
            if getattr(grouping.shared_device_id, "_scenario", False):
                monkeypatch.undo()
                self.log.append("classify naa.…01 as shared again")
            else:
                real = grouping.shared_device_id

                def local_01(detection):
                    device = real(detection)
                    return None if device == _SHARED else device

                local_01._scenario = True  # type: ignore[attr-defined]
                monkeypatch.setattr(grouping, "shared_device_id", local_01)
                self.log.append("classify naa.…01 as local")
            self.input_version += 1
        await self.evaluate()

    async def resolve(self) -> None:
        """shared の発火中の鍵を 1 つ手動で解消し、host のルールでも、そのメンバーのホストの鍵を解消する。"""
        async with session_scope(settings=self.world.settings) as session:
            firing = (await session.scalars(select(AlertState).where(
                AlertState.rule_id == self.world.rule_id, AlertState.state == "firing",
            ).order_by(AlertState.id))).all()
            host_firing = {s.context_key for s in (await session.scalars(select(AlertState).where(
                AlertState.rule_id == self.host_rule, AlertState.state == "firing",
            ))).all()}
        if not firing:
            self.log.append("resolve (nothing firing)")
            return
        state = self.rng.choice(firing)
        evaluator = AlertEvaluator(self.world.settings)
        await evaluator.resolve_event_alert_manually(self.world.rule_id, state.context_key)
        parsed = parse_event_pattern_context_key(state.context_key)
        assert parsed is not None
        mirrored = []
        for host in sorted(state.notified_members or {}):
            key = f"{self.world.vid}:{host}:{parsed[2]}"
            if key in host_firing:
                await evaluator.resolve_event_alert_manually(self.host_rule, key)
                mirrored.append(host)
        self.manual[state.context_key] = self.input_version
        self.sent["resolve"] += 1
        self.log.append(f"resolve {state.context_key.split(':', 1)[1]} (host rule: {mirrored})")

    async def firing_notifications(self, rule_id: int, after: int) -> list[tuple[str, str]]:
        async with session_scope(settings=self.world.settings) as session:
            rows = (await session.execute(
                select(AlertHistory.context_key, AlertNotificationOutbox.body)
                .join(AlertNotificationOutbox, AlertNotificationOutbox.history_id == AlertHistory.id)
                .where(AlertHistory.rule_id == rule_id, AlertHistory.state == "firing", AlertHistory.id > after)
                .order_by(AlertHistory.id)
            )).all()
        return [(key, body) for key, body in rows]

    async def last_history_id(self) -> int:
        async with session_scope(settings=self.world.settings) as session:
            return int(await session.scalar(select(func.coalesce(func.max(AlertHistory.id), 0))))

    async def detections(self) -> list[PatternDetection]:
        now = datetime.now(timezone.utc)
        patterns = [p for p in BUILTIN_PATTERNS if p.id in _PATTERNS]
        async with session_scope(settings=self.world.settings) as session:
            found, _ = await query_event_patterns(
                session, now - timedelta(hours=1), now, vcenter_id=None, entity_moid=None, patterns=patterns,
            )
        return found

    async def evaluate(self) -> None:
        before = await self.last_history_id()
        await self.world.evaluate()
        host_sent = await self.firing_notifications(self.host_rule, before)
        shared_sent = await self.firing_notifications(self.world.rule_id, before)
        self.log[-1] += f"  => host {len(host_sent)}, shared {len(shared_sent)}"
        self.sent["host"] += len(host_sent)
        self.sent["shared"] += len(shared_sent)
        self.sent["scope"] += sum(1 for key, _ in shared_sent if ":@" in key)
        detections = await self.detections()
        async with session_scope(settings=self.world.settings) as session:
            rows = (await session.scalars(select(AlertState).order_by(AlertState.rule_id, AlertState.id))).all()
        self.snapshot = "\n".join(
            [f"  state r{s.rule_id} {s.context_key.split(':', 1)[1]} {s.state} {sorted(s.notified_members or {})} "
             f"handed_over={s.handed_over_at is not None}" for s in rows]
            + [f"  detection {d.pattern.id} {d.entity_moid} {detection_device(d)} "
               f"{d.first_utc:%H:%M}-{d.last_utc:%H:%M}" for d in detections]
        )
        pairs = {(d.pattern.id, d.entity_moid, detection_device(d)) for d in detections}
        new_pairs = pairs - self.seen_pairs
        self.seen_pairs |= pairs
        for d in detections:
            self.ever_hosts["*"].add(d.entity_moid)
            device = detection_device(d)
            if device is not None:
                self.ever_hosts[device].add(d.entity_moid)

        for key, body in shared_sent:
            middle = key.split(":", 1)[1].rsplit(":", 1)[0]
            self.shared_hosts.add(middle)
            self.shared_hosts.update(f"host-{n}" for n in _ESX.findall(body))
        # I1: host のルールが通知したホストは、同じ評価までに shared のどれかの通知に入っている。
        for key, _ in host_sent:
            host = key.split(":", 1)[1].rsplit(":", 1)[0]
            if host not in self.shared_hosts:
                self.fail(f"I1: host rule notified {host}, shared never did")
        # I2: shared が送るのは、host も送ったか、新しい（ホスト, デバイス）が現れたときだけ（R1: @device の
        # 記録は〔ホスト, そのデバイス〕しか知らないので、同じホストの別のデバイスは、どの鍵でも新しい単位）。
        if shared_sent and not host_sent and not new_pairs:
            self.fail(f"I2: shared sent {[k for k, _ in shared_sent]} without a host send or a new pair")
        # I3: 入力を変えずにもう一度評価すると 0 通。
        again = await self.last_history_id()
        await self.world.evaluate()
        if await self.last_history_id() != again:
            self.fail("I3: a second evaluation without new input sent notifications")

        async with session_scope(settings=self.world.settings) as session:
            states = (await session.scalars(select(AlertState).where(AlertState.rule_id == self.world.rule_id))).all()
        by_key = {s.context_key: s for s in states}
        # I4: 手動で解消した鍵は、新しい入力が無いかぎり解消のまま。
        for key, version in list(self.manual.items()):
            state = by_key.get(key)
            if state is not None and state.state == "firing":
                if version == self.input_version:
                    self.fail(f"I4: {key} returned to firing without new input")
                del self.manual[key]
        # I5: 範囲に検知があるホストは、発火中の鍵のメンバー（手動で解消した鍵の分を除く）。
        covered = set()
        for state in states:
            if state.state == "firing" or state.context_key in self.manual:
                covered |= set(state.notified_members or {})
        for host in sorted({d.entity_moid for d in detections} - covered):
            self.fail(f"I5: {host} has detections but is in no firing key")
        # I6: 記録のホストは、その鍵の対象で範囲に現れたことのあるホストだけ。
        for state in states:
            parsed = parse_event_pattern_context_key(state.context_key)
            assert parsed is not None
            scope = parse_event_pattern_scope(parsed[1])
            allowed = (
                self.ever_hosts.get(scope.value.lower(), set()) if scope is not None and scope.kind == "device"
                else ({h for h in self.ever_hosts["*"] if h in _CL1} if scope is not None and scope.value == "domain-c1"
                      else {h for h in self.ever_hosts["*"] if h in _CL2} if scope is not None
                      else {parsed[1]})
            )
            extra = set(state.notified_members or {}) - allowed
            if extra:
                self.fail(f"I6: {state.context_key} records {sorted(extra)} outside its members")


async def _reset_scenario(world: World, host_rule: int) -> None:
    async with session_scope(settings=world.settings) as session:
        await session.execute(delete(AlertNotificationOutbox))
        await session.execute(delete(AlertHistory))
        await session.execute(delete(AlertState))
        await session.execute(delete(EventEntity))
        await session.execute(delete(EventRecord))


@pytest.mark.asyncio
async def test_random_scenarios_keep_the_invariants(settings, monkeypatch) -> None:
    if "postgres" in settings.database_url:
        pytest.skip("乱数の筋書きは SQLite だけで流す（規則は方言に依らない）")
    world = await _world(settings, grouping="shared", pattern_ids=_PATTERNS)
    host_rule = await world.add_rule(pattern_ids=_PATTERNS)
    count = int(os.environ.get("VEA_GROUPING_SCENARIOS", "300"))
    totals: defaultdict[str, int] = defaultdict(int)
    first = int(os.environ.get("VEA_GROUPING_SEED", "0"))
    for seed in range(first, first + count):
        await _reset_scenario(world, host_rule)
        scenario = _Scenario(world, host_rule, seed)
        with monkeypatch.context() as patch:
            for _ in range(scenario.rng.randint(4, 14)):
                await scenario.step(patch)
        for name, value in scenario.sent.items():
            totals[name] += value
    print(f"random scenarios: {count}, {dict(totals)}")
    # 筋書きが空回りしていない（共通の対象の鍵の通知と手動の解消が、十分に起きている）。
    assert totals["scope"] >= count // 3 and totals["resolve"] >= count // 5, dict(totals)
