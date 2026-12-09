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
from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from sqlalchemy import delete, select, text, update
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
from vcenter_event_assistant.services.alert_history_read import latest_resource_labels
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.event_patterns import grouping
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

    async def states(self) -> dict[str, tuple[str, list[str] | None]]:
        async with session_scope(settings=self.settings) as session:
            rows = (await session.scalars(select(AlertState).order_by(AlertState.id))).all()
        return {
            s.context_key.replace(f"{self.vid}:", ""): (s.state, sorted(s.notified_members) if s.notified_members else None)
            for s in rows
        }

    async def cooldown_passes(self) -> None:
        async with session_scope(settings=self.settings) as session:
            await session.execute(update(AlertState).values(last_notified_at=self.now - timedelta(minutes=11)))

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
    # 後から届いた別のホストの検知（まとまりの最後の時刻より前に終わる）は、クールダウン中は吸収する。
    await world.pdl("host-102", 9.5)
    assert await world.evaluate() == 0
    # クールダウンを過ぎたら、記録に無いホストがいるので送り直す（台数が増えている）。
    await world.cooldown_passes()
    assert await world.evaluate() == 1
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


# --- 概要の発火中の行の表記（latest_resource_labels、SQLite と PostgreSQL） ----------------------


async def _labels(world: World) -> dict[str, str]:
    async with session_scope(settings=world.settings) as session:
        states = (await session.scalars(select(AlertState).where(AlertState.state == "firing"))).all()
        labels = await latest_resource_labels(session, ((s.rule_id, s.context_key) for s in states))
    return {key.replace(f"{world.vid}:", ""): label for (_, key), label in labels.items()}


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
