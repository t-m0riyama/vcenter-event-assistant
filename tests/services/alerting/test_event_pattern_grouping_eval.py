"""``grouping: "shared"`` の障害パターンのルールの評価（Issue #573 の PR F2）を、SQLite と PostgreSQL で確かめる。

PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す（スキーマを消す）。外への送信は
``mock_mode`` で模擬する（送信待ちの行を作るだけ）。評価のたびに新しい ``AlertEvaluator`` とセッションを使い、
プロセスの再起動をまたいでも、保存した状態だけで同じ判断になることを確かめる。

方式（計画書の F2 の決定 4）: 「いつ送るか」は ``host`` のルールと同じ判定を（ルール, パターン, ホスト）の単位
（``alert_event_pattern_units``）ごとにし、「何通にするか」だけを、同じ評価で通知する単位をまとまりの鍵ごとに
1 通に束ねて決める。そこで、多くのテストは同じ入力を ``host`` のルールにも流し、評価ごとに同じ時期に送ることを
確かめる。

PDL で場面を作る。``mpx.`` のデバイスはホストをまたいで共有と言えないのでクラスタでまとまり、``naa.`` の
デバイスはデバイスでまとまる。PDL の時間幅は 5 分なので、開始が 5 分以内ならつながり、最初のメンバーから
15 分を超えると別のまとまりになる。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.util import await_only

from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
from vcenter_event_assistant.db.models import (
    AlertEventPatternUnit,
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    EventEntity,
    EventRecord,
    InventoryDatastoreDevice,
    InventoryObject,
    InventoryRelation,
    InventoryStorageSyncState,
    InventorySyncRun,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import get_engine, reset_db, session_scope
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import as_utc, parse_event_pattern_context_key
from vcenter_event_assistant.services.alerting import alert_eval_event_pattern
from vcenter_event_assistant.services.event_patterns import group_relations, query
from vcenter_event_assistant.services.event_patterns.group_relations import GroupRelations
from vcenter_event_assistant.services.event_patterns.grouping import cluster_candidates
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns
from vcenter_event_assistant.settings import get_settings

_PDL = "esx.problem.scsi.device.state.permanentloss"
_APD = "esx.problem.storage.apd.start"
_LOCAL = "mpx.vmhba32:C0:T0:L0"
_SHARED = "naa.600a0b80001"
_SHARED_2 = "naa.600a0b80002"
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

    def key(self, middle: str, pattern: str = "pdl") -> str:
        return f"{self.vid}:{middle}:{pattern}"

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
                    event_type=_APD, message=message,
                    entities=[EventEntity(
                        vcenter_id=self.vid, role="host", position=0, is_primary=True,
                        entity_moid=host, entity_name=f"esx-{host[5:]}", entity_type="HostSystem",
                    )],
                ))

    async def classify(
        self, device: str, local_hosts: Sequence[str] = (), shared: bool = False, since_minutes: float | None = None,
    ) -> None:
        """データストアと LUN の対応の表（PR C）の、``device`` の行を書き直す（PR G）。

        ``local_hosts`` のホストで修飾した要素（ローカル）と、``shared`` なら修飾なしの要素（共有）を入れる。
        どちらも無ければ行が無くなる（分からない。接頭辞の規則に戻る）。``since_minutes`` を省くと、前の行を消し、
        1 日前から開いている行にする（過去にさかのぼって分類が変わる）。渡すと、その分だけ前の時刻で前の行を閉じ、
        その時刻から新しい行を開く（ジョブが途中で記録を変えた形。それより前の検知は前の分類のまま）。
        """
        device = device.lower()
        mine = (InventoryDatastoreDevice.vcenter_id == self.vid) & (InventoryDatastoreDevice.disk_name == device)
        async with session_scope(settings=self.settings) as session:
            if since_minutes is None:
                since = self.now - timedelta(days=1)
                await session.execute(delete(InventoryDatastoreDevice).where(mine))
            else:
                since = self.at(since_minutes)
                # 新しい時刻より後に開いた行（前の切り替えの分）は消し、開いている行はその時刻で閉じる。
                await session.execute(delete(InventoryDatastoreDevice).where(
                    mine, InventoryDatastoreDevice.valid_from >= since,
                ))
                await session.execute(update(InventoryDatastoreDevice).where(
                    mine, InventoryDatastoreDevice.valid_to.is_(None),
                ).values(valid_to=since))
            elements = [f"{host}/{device}" for host in local_hosts] + ([device] if shared else [])
            session.add_all(
                InventoryDatastoreDevice(
                    vcenter_id=self.vid, datastore_moid=f"datastore-{i}", datastore_name=f"ds-{element}",
                    device_element=element, disk_name=device, valid_from=since, observed_at=since,
                )
                for i, element in enumerate(elements)
            )

    async def evaluate(self) -> int:
        """再起動をまたぐように、評価のたびに新しい評価器とセッションを使う。"""
        return (await AlertEvaluator(self.settings).evaluate_all()).firings

    async def configure(self, rule_id: int | None = None, **config) -> None:
        async with session_scope(settings=self.settings) as session:
            rule = await session.get(AlertRule, rule_id or self.rule_id)
            rule.config = {"pattern_ids": ["pdl"], "cooldown_minutes": 10, **config}

    async def add_rule(self, **config) -> int:
        """同じ入力を別の設定（既定は host）で評価して比べるための 2 つ目のルール。"""
        async with session_scope(settings=self.settings) as session:
            rule = AlertRule(
                name=f"PDL {config}", rule_type="event_pattern", alert_level="critical",
                config={"pattern_ids": ["pdl"], "cooldown_minutes": 10, **config},
            )
            session.add(rule)
            await session.flush()
            return rule.id

    async def sent_text(self) -> str:
        """全ルールの通知の件名・本文・JSON（送り先への中身）と、履歴の対象の表記をつないだもの。"""
        async with session_scope(settings=self.settings) as session:
            rows = (await session.execute(
                select(AlertHistory, AlertNotificationOutbox)
                .join(AlertNotificationOutbox, AlertNotificationOutbox.history_id == AlertHistory.id)
            )).all()
        return "\n".join(
            f"{h.resource_label}\n{o.subject}\n{o.body}\n{json.dumps(o.notification, ensure_ascii=False)}"
            for h, o in rows
        )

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

    async def states(self, rule_id: int | None = None) -> dict[str, str]:
        """``alert_states`` の行（鍵 → firing・resolved）。"""
        async with session_scope(settings=self.settings) as session:
            rows = (await session.scalars(
                select(AlertState).where(AlertState.rule_id == (rule_id or self.rule_id)).order_by(AlertState.id)
            )).all()
        return {s.context_key.replace(f"{self.vid}:", ""): s.state for s in rows}

    async def units(self, rule_id: int | None = None) -> dict[str, tuple[str, str | None]]:
        """単位（ホストの鍵 → 状態と、写した行の鍵）。"""
        async with session_scope(settings=self.settings) as session:
            rows = (await session.scalars(
                select(AlertEventPatternUnit).where(AlertEventPatternUnit.rule_id == (rule_id or self.rule_id))
            )).all()
        strip = f"{self.vid}:"
        return {
            u.context_key.replace(strip, ""): (u.state, u.group_key.replace(strip, "") if u.group_key else None)
            for u in rows
        }

    async def cooldown_passes(self) -> None:
        async with session_scope(settings=self.settings) as session:
            past = self.now - timedelta(minutes=11)
            await session.execute(update(AlertState).values(last_notified_at=past))
            await session.execute(update(AlertEventPatternUnit).values(last_notified_at=past))

    async def advance(self, minutes: float) -> None:
        """時刻を進める（イベントと状態の時刻を、まとめて ``minutes`` 分だけ過去へずらす）。"""
        delta = timedelta(minutes=minutes)
        async with session_scope(settings=self.settings) as session:
            for event in (await session.scalars(select(EventRecord))).all():
                event.occurred_at = as_utc(event.occurred_at) - delta
            # 対応の表（PR G）の行も、検知との前後を保つようにずらす。
            for row in (await session.scalars(select(InventoryDatastoreDevice))).all():
                row.valid_from = as_utc(row.valid_from) - delta
                if row.valid_to is not None:
                    row.valid_to = as_utc(row.valid_to) - delta
            for model in (AlertState, AlertEventPatternUnit):
                for state in (await session.scalars(select(model))).all():
                    for name in ("fired_at", "resolved_at", "last_notified_at"):
                        value = getattr(state, name)
                        if value is not None:
                            setattr(state, name, as_utc(value) - delta)

    async def resolve(self, middle: str, rule_id: int | None = None) -> None:
        await AlertEvaluator(self.settings).resolve_event_alert_manually(rule_id or self.rule_id, self.key(middle))

    async def drop_events(self, *hosts: str) -> None:
        async with session_scope(settings=self.settings) as session:
            ids = select(EventEntity.event_id).where(EventEntity.entity_moid.in_(hosts))
            await session.execute(delete(EventRecord).where(EventRecord.id.in_(ids)))

    async def move_hosts(self, cluster: str, *hosts: str) -> None:
        """インベントリの記録を直し、``hosts`` が ``cluster`` の所属だったことにする。"""
        async with session_scope(settings=self.settings) as session:
            await session.execute(
                update(InventoryRelation).where(InventoryRelation.child_moid.in_(hosts)).values(parent_moid=cluster)
            )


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
        _add_inventory(session, vc.id, now)
        return World(settings, vc.id, rule.id, now)


def _add_inventory(session, vid, now: datetime) -> None:
    """クラスタ cl-01（12 台）・cl-02（3 台）の所属と、関係の観測の記録。"""
    since = now - timedelta(days=1)
    session.add(InventorySyncState(vcenter_id=vid, first_success_at=since))
    # データストアと LUN の対応のジョブ（PR C）。行は ``World.classify`` で入れる。
    session.add(InventoryStorageSyncState(vcenter_id=vid, mapping_first_success_at=since))
    session.add_all(InventorySyncRun(vcenter_id=vid, observed_at=now - timedelta(minutes=m)) for m in range(0, 70, 10))
    for moid, name in (("domain-c1", "cl-01"), ("domain-c2", "cl-02")):
        session.add(InventoryObject(
            vcenter_id=vid, moid=moid, entity_type="ClusterComputeResource", name=name, first_seen_at=since,
        ))
    for cluster, hosts in (("domain-c1", _CL1), ("domain-c2", _CL2)):
        session.add_all(
            InventoryRelation(
                vcenter_id=vid, kind="host_cluster", child_moid=host, parent_moid=cluster, valid_from=since,
            )
            for host in hosts
        )


async def _add_vcenter(world: World):
    """同じ moid のホストとクラスタを持つ 2 つ目の vCenter。"""
    async with session_scope(settings=world.settings) as session:
        vc = VCenter(name="vc-group-2", host="vc-group-2", username="u", password="p")
        session.add(vc)
        await session.flush()
        _add_inventory(session, vc.id, world.now)
        return vc.id


async def _compare(settings, **config) -> tuple[World, int]:
    """``shared`` のルール（``world.rule_id``）と、同じ入力を見る ``host`` のルール。"""
    world = await _world(settings, grouping="shared", **config)
    return world, await world.add_rule(**config)


async def _step(world: World, host_rule: int) -> tuple[int, int]:
    """1 回評価し、その評価で増えた通知の数（host, shared）を返す。``shared`` は ``host`` と同じ評価で送る。"""
    before = len(await world.sends(host_rule)), len(await world.sends())
    await world.evaluate()
    host, shared = len(await world.sends(host_rule)) - before[0], len(await world.sends()) - before[1]
    assert (host > 0) == (shared > 0) and shared <= host, (host, shared)
    return host, shared


# --- まとめ方と文面 ------------------------------------------------------------------------------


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
    assert await world.states() == {"@cluster/domain-c1:pdl": "firing"}
    # 単位はホストごと。どれも発火中で、写した行はクラスタの鍵。
    assert await world.units() == {f"{h}:pdl": ("firing", "@cluster/domain-c1:pdl") for h in _CL1}
    # 同じ検知では、評価をやり直しても送らない。
    assert await world.evaluate() == 0


@pytest.mark.asyncio
async def test_hosts_notified_in_the_evaluation_come_first_in_the_host_list(settings) -> None:
    """11 台目以降に並ぶ新しいホストも、そのホストのための通知の本文に名前が出る（レビューの指摘 1）。"""
    world, host_rule = await _compare(settings)
    for host in _CL1[:11]:
        await world.pdl(host, 6)
    assert await _step(world, host_rule) == (11, 1)
    # クールダウン中に 11 台の検知が伸び（吸収）、それより古い時刻の検知で host-111 が加わる。
    for host in _CL1[:11]:
        await world.pdl(host, 1)
    await world.pdl("host-111", 3)
    assert await _step(world, host_rule) == (1, 1)
    body = (await world.sends())[-1][4]
    # 通知と判定したホストを先に並べ、残りで 10 台まで埋める。
    assert "ホスト: esx-111 (host-111)、" in body
    assert "ほか 2 台" in body and body.count("(host-1") == 10


@pytest.mark.asyncio
async def test_hosts_notified_beyond_the_limit_are_counted_in_the_rest(settings) -> None:
    """通知と判定したホストが 10 台を超えるときは、超えた分を「ほか n 台」に含める。"""
    world = await _world(settings, grouping="shared")
    for host in _CL1[:2]:
        await world.pdl(host, 9)
    assert await world.evaluate() == 1
    # 通知済みの 2 台はクールダウン中に検知が伸び（吸収）、新しい 10 台より新しい時刻になる。
    for host in _CL1[:2]:
        await world.pdl(host, 7)
    for host in _CL1[2:]:
        await world.pdl(host, 8)
    assert await world.evaluate() == 1
    body = (await world.sends())[-1][4]
    # 通知した 10 台（host-102〜host-111 は新しい単位）が先に並び、通知済みの 2 台は「ほか 2 台」に入る。
    assert all(f"({host})" in body for host in _CL1[2:]) and "(host-100)" not in body and "(host-101)" not in body
    assert "ほか 2 台" in body


@pytest.mark.asyncio
async def test_cluster_body_counts_host_local_devices(settings, monkeypatch) -> None:
    """クラスタのまとまりの本文では、ホストで修飾される（共通でない）デバイスを件数にまとめる（レビューの指摘 4）。"""
    world = await _world(settings, grouping="shared")
    for host in _CL1[:3]:
        await world.pdl(host, 5)
    # 対応の表でローカルと分かった naa のデバイス（共通でない）も件数に入る（PR G）。
    await world.classify(_SHARED, local_hosts=["host-103"])
    await world.pdl("host-103", 4, _SHARED)
    assert await world.evaluate() == 1
    body = (await world.sends())[-1][4]
    assert "範囲内で検知したデバイス: ローカルのデバイス 4 件" in body
    assert _LOCAL not in body and _SHARED not in body
    # 対応の表のデータストアの名前は、通知に入れない（計画書 6 章の PR G の決定）。
    assert "ds-" not in body and "datastore-" not in body


@pytest.mark.asyncio
async def test_firing_row_fired_at_does_not_go_back_when_a_unit_leaves(settings) -> None:
    """行の fired_at は、発火中のあいだ減らさない（概要の並び順が戻らない。レビューの指摘 7）。"""
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 8), ("host-101", 7), ("host-102", 2)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 1
    key = world.key("@cluster/domain-c1")

    async def fired_at() -> datetime:
        async with session_scope(settings=settings) as session:
            row = (await session.scalars(select(AlertState).where(AlertState.context_key == key))).one()
            return as_utc(row.fired_at)

    first = await fired_at()
    assert first == world.at(2)
    await world.drop_events("host-102")
    assert await world.evaluate() == 0
    assert await world.states() == {"@cluster/domain-c1:pdl": "firing"}
    assert await fired_at() == first


@pytest.mark.asyncio
async def test_row_limit_keeps_states_like_host_rules(settings, monkeypatch) -> None:
    """行の上限で打ち切ったパターンは、host のルールと同じく状態を変えない。戻れば同じ評価で通知する。"""
    from vcenter_event_assistant.services.event_patterns import query

    world, host_rule = await _compare(settings, pattern_ids=_PATTERNS)
    for host in ("host-100", "host-101"):
        await world.pdl(host, 5)
    await world.apd("host-201", 9, 5)
    assert await _step(world, host_rule) == (3, 2)

    async def unit_states() -> dict[str, str]:
        return {k: s for k, (s, _) in (await world.units()).items()}

    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 2)
    await world.pdl("host-102", 1)
    await world.drop_events("host-201")
    assert await _step(world, host_rule) == (0, 0)
    units = await unit_states()
    assert units == await world.states(host_rule)
    # PDL は打ち切ったので発火中のまま、評価できた APD は範囲に無いので解消。
    assert units == {"host-100:pdl": "firing", "host-101:pdl": "firing", "host-201:apd-repeated": "resolved"}
    assert (await world.states())["@cluster/domain-c1:pdl"] == "firing"
    monkeypatch.undo()
    assert await _step(world, host_rule) == (1, 1)
    assert await unit_states() == await world.states(host_rule)


@pytest.mark.asyncio
async def test_switch_to_shared_while_truncated_keeps_manual_resolve_on_the_units(settings, monkeypatch) -> None:
    """打ち切り中に shared へ切り替えても、行から起こした単位はホストの鍵の行に写り、手動の解消が届く。"""
    from vcenter_event_assistant.services.event_patterns import query

    world = await _world(settings)
    await world.pdl("host-100", 5)
    assert await world.evaluate() == 1
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 0)
    await world.configure(grouping="shared")
    assert await world.evaluate() == 0
    # 打ち切ったパターンは検知が無いので鍵を割り当てないが、単位は元のホストの鍵の行に写したことにする。
    assert await world.units() == {"host-100:pdl": ("firing", "host-100:pdl")}
    await world.resolve("host-100")
    assert await world.units() == {"host-100:pdl": ("resolved", "host-100:pdl")}
    monkeypatch.undo()
    # 上限を下回っても、新しい検知が無いので発火に戻らない（E4）。
    assert await world.evaluate() == 0
    assert await world.states() == {"host-100:pdl": "resolved"}
    assert await world.units() == {"host-100:pdl": ("resolved", "host-100:pdl")}


@pytest.mark.asyncio
async def test_switch_to_host_while_truncated_moves_group_rows_to_host_rows(settings, monkeypatch) -> None:
    """打ち切り中に host へ戻しても、まとまりの行は発火中のまま残らない（ホストの鍵の行に付け替わる。送らない）。"""
    from vcenter_event_assistant.services.event_patterns import query

    world = await _world(settings, grouping="shared")
    for host in ("host-100", "host-101"):
        await world.pdl(host, 5)
    assert await world.evaluate() == 1
    assert (await world.states())["@cluster/domain-c1:pdl"] == "firing"
    monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", 0)
    await world.configure(grouping="host")
    assert await world.evaluate() == 0
    assert await world.states() == {
        "@cluster/domain-c1:pdl": "resolved", "host-100:pdl": "firing", "host-101:pdl": "firing",
    }
    assert [state for _, state, *_ in await world.sends()] == ["firing"]


@pytest.mark.asyncio
async def test_manual_resolve_of_a_host_key_also_takes_the_unit_of_that_key(settings) -> None:
    """守り: 行の鍵に写っていない単位でも、同じホストの鍵の単位なら、その行の手動の解消で解消する。"""
    world = await _world(settings, grouping="shared")
    await world.pdl("host-100", 5)
    assert await world.evaluate() == 1
    async with session_scope(settings=settings) as session:
        await session.execute(update(AlertEventPatternUnit).values(group_key=None))
    await world.resolve("host-100")
    assert await world.units() == {"host-100:pdl": ("resolved", None)}


@pytest.mark.asyncio
async def test_shared_rule_keeps_host_keys_for_a_single_host_and_sends_like_host_rules(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 5)
    assert await _step(world, host_rule) == (1, 1)
    [(key, _, label, subject, body)] = await world.sends()
    # 1 台だけならホストの鍵のまま。表記は残さず、件名と本文は既定のルールと同じ。
    assert (key, label) == ("host-100:pdl", None)
    assert subject == f"[FIRING][critical] PDL - {world.key('host-100')}"
    assert "対象: esx-100 (host-100)\n" in body and "範囲内で検知したデバイス: mpx.vmhba32:C0:T0:L0" in body
    host_body = (await world.sends(host_rule))[0][4]
    assert body == host_body.replace("Rule: PDL {}\n", "Rule: PDL\n")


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
async def test_single_host_with_a_shared_device_keeps_the_host_key(settings) -> None:
    """naa のデバイスでも、ホストが 1 台だけならホストの鍵（MIN_GROUP_HOSTS）。"""
    world = await _world(settings, grouping="shared")
    await world.pdl("host-100", 5, _SHARED)
    await world.pdl("host-100", 4, _SHARED_2)
    assert await world.evaluate() == 1
    assert [key for key, *_ in await world.sends()] == ["host-100:pdl"]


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
async def test_invalid_grouping_in_a_stored_rule_is_skipped_with_a_warning(settings, caplog) -> None:
    world = await _world(settings, grouping="cluster")
    await world.pdl("host-100", 5)
    with caplog.at_level(logging.WARNING):
        assert await world.evaluate() == 0
    assert "invalid config" in caplog.text
    assert await world.sends() == []


# --- 通知の時期は host と同じ（単位ごとの判定） ----------------------------------------------------


@pytest.mark.asyncio
async def test_members_grow_late_host_and_cooldown(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    assert await _step(world, host_rule) == (1, 1)  # 1 台: ホストの鍵
    await world.pdl("host-101", 9)
    # 2 台目は新しい単位なので送る。shared はまとまりの鍵で 1 通。ホストの鍵の行は、単位が移ったので解消する。
    assert await _step(world, host_rule) == (1, 1)
    assert await world.states() == {"host-100:pdl": "resolved", "@cluster/domain-c1:pdl": "firing"}
    # 後から届いた別のホストの検知も、新しい単位なのでクールダウン中でも送る。
    await world.pdl("host-102", 9.5)
    assert await _step(world, host_rule) == (1, 1)
    # 通知済みのホストの延長は、どちらもクールダウン中は吸収し、過ぎても送り直さない。
    await world.pdl("host-100", 5)
    assert await _step(world, host_rule) == (0, 0)
    await world.cooldown_passes()
    assert await _step(world, host_rule) == (0, 0)
    # クールダウンの後の新しい延長は、どちらも送る（shared はまとまりで 1 通）。
    await world.pdl("host-100", 1)
    await world.pdl("host-101", 1)
    assert await _step(world, host_rule) == (2, 1)
    assert [label for _, _, label, _, _ in await world.sends()] == [
        None, "クラスタ cl-01（ホスト 2 台）", "クラスタ cl-01（ホスト 3 台）", "クラスタ cl-01（ホスト 3 台）",
    ]


@pytest.mark.asyncio
async def test_members_shrink_back_to_one_host_without_a_new_notification(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 1)
    await world.drop_events("host-101")
    # 1 台に戻ると行はホストの鍵に付け替わるだけ。送らない。
    assert await _step(world, host_rule) == (0, 0)
    assert await world.states() == {"@cluster/domain-c1:pdl": "resolved", "host-100:pdl": "firing"}
    assert await world.units() == {
        "host-100:pdl": ("firing", "host-100:pdl"), "host-101:pdl": ("resolved", "@cluster/domain-c1:pdl"),
    }
    async with session_scope(settings=settings) as session:
        states = {s.context_key: s for s in await session.scalars(select(AlertState))}
    # 行の時刻は単位の時刻（クールダウンは単位で数える）。
    assert states[world.key("host-100")].last_notified_at == states[world.key("@cluster/domain-c1")].last_notified_at
    # その後の延長は、host と同じくクールダウン中は吸収し、過ぎてから届いた検知は送る。
    await world.pdl("host-100", 4)
    assert await _step(world, host_rule) == (0, 0)
    await world.cooldown_passes()
    assert await _step(world, host_rule) == (0, 0)
    await world.pdl("host-100", 0)
    assert await _step(world, host_rule) == (1, 1)
    assert [key for key, *_ in await world.sends()] == ["@cluster/domain-c1:pdl", "host-100:pdl"]


@pytest.mark.asyncio
async def test_a_group_split_into_two_clusters_only_moves_rows(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9.8), ("host-102", 9.6), ("host-103", 9.4)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (4, 1)
    # インベントリの記録が直り、host-102・103 は cl-02 だったことになった。まとまりは 2 つに割れるが、行の
    # 付け替えだけで送らない。
    await world.move_hosts("domain-c2", "host-102", "host-103")
    assert await _step(world, host_rule) == (0, 0)
    assert await world.states() == {"@cluster/domain-c1:pdl": "firing", "@cluster/domain-c2:pdl": "firing"}
    # 割れたあとの鍵に新しいホストが加われば送る。
    await world.pdl("host-201", 9.2)
    await world.cooldown_passes()
    assert await _step(world, host_rule) == (1, 1)
    assert (await world.sends())[-1][2] == "クラスタ cl-02（ホスト 3 台）"


@pytest.mark.asyncio
async def test_cluster_and_device_keys_only_move_rows(settings, monkeypatch) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes, _SHARED)
    # まず、対応の表でこの naa の ID が両方のホストのローカルと分かっている（クラスタでまとまる。PR G）。
    await world.classify(_SHARED, local_hosts=["host-100", "host-101"])
    assert await _step(world, host_rule) == (2, 1)
    assert [key for key, *_ in await world.sends()] == ["@cluster/domain-c1:pdl"]
    # 対応の表が共有に変わり、共通の対象がクラスタからデバイスに変わった。行の付け替えだけ。
    await world.classify(_SHARED, shared=True)
    assert await _step(world, host_rule) == (0, 0)
    assert await world.states() == {"@cluster/domain-c1:pdl": "resolved", f"@device/{_SHARED}:pdl": "firing"}
    # 概要の発火中の行の表記も付け替わる（データストアの名前は入らない）。
    assert await _labels(world) == {f"@device/{_SHARED}:pdl": f"デバイス {_SHARED}（ホスト 2 台）"}
    # 逆も同じ。
    await world.classify(_SHARED, local_hosts=["host-100", "host-101"])
    assert await _step(world, host_rule) == (0, 0)
    assert await world.states() == {"@cluster/domain-c1:pdl": "firing", f"@device/{_SHARED}:pdl": "resolved"}
    assert await _labels(world) == {"@cluster/domain-c1:pdl": "クラスタ cl-01（ホスト 2 台）"}
    # 対応の行が無くなれば、接頭辞の規則（デバイス）に戻る。これも付け替えだけ。
    await world.classify(_SHARED)
    assert await _step(world, host_rule) == (0, 0)
    assert await world.states() == {"@cluster/domain-c1:pdl": "resolved", f"@device/{_SHARED}:pdl": "firing"}
    assert all("ds-" not in body and "datastore-" not in body for *_, body in await world.sends())


@pytest.mark.asyncio
async def test_datastore_names_from_the_mapping_never_reach_notifications(settings) -> None:
    """対応の表で共有と分かったデバイスのまとまりも、データストアの名前は件名・本文・JSON に入れない（6 章の決定）。"""
    world, host_rule = await _compare(settings)
    await world.classify(_SHARED, shared=True)
    await world.classify(_SHARED_2, local_hosts=["host-102", "host-103"])
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes, _SHARED)
    for host in ("host-102", "host-103"):
        await world.pdl(host, 8, _SHARED_2)
    assert await _step(world, host_rule) == (4, 2)
    assert await world.states() == {f"@device/{_SHARED}:pdl": "firing", "@cluster/domain-c1:pdl": "firing"}
    text = await world.sent_text()
    assert _SHARED in text and "ローカルのデバイス 2 件" in text
    assert "ds-" not in text and "datastore-" not in text


@pytest.mark.asyncio
async def test_one_host_in_two_device_groups_is_sent_once(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10, _SHARED)
    await world.pdl("host-101", 9, _SHARED)
    await world.pdl("host-100", 8, _SHARED_2)
    await world.pdl("host-102", 7, _SHARED_2)
    # host はホストごとに 3 通。shared はデバイスごとに 2 通。host-100 は最も新しい検知のまとまり（naa.…02）の
    # 単位で、どちらの本文にもメンバーとして出る。
    assert await _step(world, host_rule) == (3, 2)
    assert all("esx-100" in body for *_, body in await world.sends())
    assert (await world.units())["host-100:pdl"] == ("firing", f"@device/{_SHARED_2}:pdl")
    await world.cooldown_passes()
    # 片方のデバイスだけ伸びる。host は host-100 で 1 通、shared はその単位のまとまりで 1 通。
    await world.pdl("host-100", 6, _SHARED_2)
    assert await _step(world, host_rule) == (1, 1)
    assert (await world.sends())[-1][0] == f"@device/{_SHARED_2}:pdl"


@pytest.mark.asyncio
async def test_group_resolves_and_recurs(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 1)
    await world.drop_events("host-100", "host-101")
    assert await _step(world, host_rule) == (0, 0)
    assert await world.states() == {"@cluster/domain-c1:pdl": "resolved"}
    assert {state for state, _ in (await world.units()).values()} == {"resolved"}
    # 再発。解消済みなので、どちらもクールダウンに関係なく送る。
    for host, minutes in (("host-100", 3), ("host-101", 2)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 1)


@pytest.mark.asyncio
async def test_late_extension_older_than_the_group_is_sent_like_host(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    await world.pdl("host-101", 8)
    assert await _step(world, host_rule) == (2, 1)
    await world.cooldown_passes()
    # host-100 の検知が、まとまりの最後（8 分前）より前の 9 分前まで伸びた。どちらも送る。
    await world.pdl("host-100", 9)
    assert await _step(world, host_rule) == (1, 1)


@pytest.mark.asyncio
async def test_other_device_of_a_grouped_host_follows_the_host_cooldown(settings) -> None:
    """同じホストの別の LUN は、host のルールと同じく、クールダウン中は吸収し、過ぎていれば送る。"""
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10, _SHARED)
    await world.pdl("host-101", 8, _SHARED)
    assert await _step(world, host_rule) == (2, 1)
    await world.pdl("host-100", 5, _SHARED_2)
    assert await _step(world, host_rule) == (0, 0)
    await world.cooldown_passes()
    await world.pdl("host-100", 3, _SHARED_2)
    assert await _step(world, host_rule) == (1, 1)
    assert (await world.sends())[-1][0] == "host-100:pdl"


@pytest.mark.asyncio
async def test_apd_device_groups_follow_the_host_timing(settings) -> None:
    """APD の @device の鍵でも、同じホストの別のデバイスは host のルールと同じ時期に送る。"""
    world, host_rule = await _compare(settings, pattern_ids=["apd-repeated"])
    await world.apd("host-100", 50, 46, device=_SHARED)
    await world.apd("host-101", 49, 45, device=_SHARED)
    assert await _step(world, host_rule) == (2, 1)
    assert await world.states() == {f"@device/{_SHARED}:apd-repeated": "firing"}
    # クールダウン中に、host-100・101 は別のデバイスの APD が続き、host-102 にも名指しの無い APD が届く。
    await world.apd("host-100", 5, 3, device=_SHARED_2)
    await world.apd("host-101", 4, 2, device=_SHARED_2)
    await world.apd("host-102", 5, 2)
    # host は host-102 だけ送る（host-100・101 はクールダウン中の延長）。shared も host-102 の単位の 1 通。
    assert await _step(world, host_rule) == (1, 1)
    assert "esx-102" in (await world.sends())[-1][4]
    assert await _step(world, host_rule) == (0, 0)


# --- 手動の解消 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manual_resolution_of_a_shared_key_resolves_its_units(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 1
    await world.resolve("@cluster/domain-c1")
    [_, (key, state, label, subject, body)] = await world.sends()
    assert (key, state, label) == ("@cluster/domain-c1:pdl", "resolved", "クラスタ cl-01（ホスト 2 台）")
    assert subject == "[RESOLVED][critical] PDL - クラスタ cl-01（ホスト 2 台）"
    assert "（クラスタ cl-01（ホスト 2 台））" not in body and "(クラスタ cl-01（ホスト 2 台）)" in body
    # メンバーの単位はすべて解消。同じ検知では、行も単位も発火に戻らない。
    assert {state for state, _ in (await world.units()).values()} == {"resolved"}
    assert await world.evaluate() == 0
    assert await world.states() == {"@cluster/domain-c1:pdl": "resolved"}


@pytest.mark.asyncio
async def test_manual_resolution_follows_host_and_new_detections_are_sent(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 1)
    await world.resolve("@cluster/domain-c1")
    for host in ("host-100", "host-101"):
        await world.resolve(host, host_rule)
    assert await _step(world, host_rule) == (0, 0)
    # 新しい検知があれば、どちらもクールダウンに関係なく送る。
    await world.pdl("host-100", 1)
    assert await _step(world, host_rule) == (1, 1)
    # 新しい検知は単独なので、host-100 の単位はホストの鍵の行に写る。まとまりの行は解消のまま。
    assert await world.states() == {"@cluster/domain-c1:pdl": "resolved", "host-100:pdl": "firing"}


# --- ルールの切り替え・古い行・ルールの削除 --------------------------------------------------------


@pytest.mark.asyncio
async def test_switching_the_rule_between_host_and_shared_does_not_resend(settings) -> None:
    world = await _world(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9), ("host-102", 8)):
        await world.pdl(host, minutes)
    assert await world.evaluate() == 3
    await world.configure(grouping="shared")
    assert await world.evaluate() == 0
    # ホストの鍵の行から単位を起こし、行はまとまりの鍵に付け替わる。
    assert await world.states() == {
        "host-100:pdl": "resolved", "host-101:pdl": "resolved", "host-102:pdl": "resolved",
        "@cluster/domain-c1:pdl": "firing",
    }
    assert {u: s for u, (s, _) in (await world.units()).items()} == {
        "host-100:pdl": "firing", "host-101:pdl": "firing", "host-102:pdl": "firing",
    }
    # host に戻しても送らない。ホストの鍵の行は単位から戻り、単位は消え、まとまりの鍵の行は通知せずに解消する。
    await world.configure(grouping="host")
    assert await world.evaluate() == 0
    assert await world.states() == {
        "host-100:pdl": "firing", "host-101:pdl": "firing", "host-102:pdl": "firing",
        "@cluster/domain-c1:pdl": "resolved",
    }
    assert await world.units() == {}
    # 新しいホストは送る（host のルールでは今までどおりホストごと）。
    await world.pdl("host-103", 7)
    assert await world.evaluate() == 1
    assert len(await world.sends()) == 4


@pytest.mark.asyncio
async def test_switching_keeps_manual_resolutions_and_cooldowns(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.configure(grouping="host")
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 2)
    await world.resolve("host-100")
    await world.resolve("host-100", host_rule)
    await world.configure(grouping="shared")
    assert await _step(world, host_rule) == (0, 0)
    # 手動で解消したホストの鍵は、単位でも解消のまま。延長は host と同じく、解消した単位は送り、発火中の単位は
    # クールダウン中なので吸収する。
    assert (await world.units())["host-100:pdl"][0] == "resolved"
    await world.pdl("host-100", 5)
    await world.pdl("host-101", 5)
    assert await _step(world, host_rule) == (1, 1)
    await world.configure(grouping="host")
    assert await _step(world, host_rule) == (0, 0)
    async with session_scope(settings=settings) as session:
        rows = {
            (s.rule_id, s.context_key): (s.state, as_utc(s.fired_at))
            for s in await session.scalars(select(AlertState).where(~AlertState.context_key.contains("@")))
        }
    for host in ("host-100", "host-101"):
        assert rows[(world.rule_id, world.key(host))] == rows[(host_rule, world.key(host))]


@pytest.mark.asyncio
async def test_legacy_host_rows_seed_the_units(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    # host のルールのときに、ホストの鍵で発火していた行。host-100 の単位はここから起こす（送り直さない）。
    async with session_scope(settings=settings) as session:
        session.add(AlertState(
            rule_id=world.rule_id, context_key=world.key("host-100"), state="firing",
            fired_at=world.at(10), last_notified_at=world.at(10),
        ))
    # host-101 は新しい単位なので送る。
    assert await world.evaluate() == 1
    assert (await world.sends())[0][0] == "@cluster/domain-c1:pdl"


@pytest.mark.asyncio
async def test_host_rule_ignores_resolved_shared_states(settings) -> None:
    world = await _world(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    # shared で通知し、手動で解消した鍵が残っている。host のルールでは、まとまりの鍵の行は送信を止めない。
    async with session_scope(settings=settings) as session:
        session.add(AlertState(
            rule_id=world.rule_id, context_key=world.key("@cluster/domain-c1"), state="resolved",
            fired_at=world.at(9), resolved_at=world.at(1), last_notified_at=world.at(9),
        ))
    assert await world.evaluate() == 2
    assert [key for key, *_ in await world.sends()] == ["host-100:pdl", "host-101:pdl"]


@pytest.mark.asyncio
async def test_deleting_a_rule_deletes_its_units(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    await world.evaluate()
    assert len(await world.units()) == 2
    async with session_scope(settings=settings) as session:
        await session.delete(await session.get(AlertRule, world.rule_id))
    async with session_scope(settings=settings) as session:
        assert await session.scalar(select(func.count()).select_from(AlertEventPatternUnit)) == 0


@pytest.mark.asyncio
async def test_firing_units_moving_into_a_manually_resolved_row_make_it_firing_without_a_send(
    settings, monkeypatch,
) -> None:
    """手動で解消した行に、解消していない発火中の単位が分類の切り替えで移ると、行は発火中になる（送らない）。

    行を解消のままにすると、発火中の単位がどの発火中の行にも入らない（E5）。手動で解消した単位は解消のまま。
    """
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    await world.pdl("host-101", 9)
    await world.pdl("host-102", 8, _SHARED)
    await world.pdl("host-103", 8, _SHARED)
    assert await _step(world, host_rule) == (4, 2)
    await world.resolve("@cluster/domain-c1")
    for host in ("host-100", "host-101"):
        await world.resolve(host, host_rule)
    await world.classify(_SHARED, local_hosts=["host-102", "host-103"])
    assert await _step(world, host_rule) == (0, 0)
    assert await world.states() == {"@cluster/domain-c1:pdl": "firing", f"@device/{_SHARED}:pdl": "resolved"}
    units = await world.units()
    assert units["host-100:pdl"][0] == units["host-101:pdl"][0] == "resolved"
    assert units["host-102:pdl"] == ("firing", "@cluster/domain-c1:pdl")


# --- 概要の発火中の行の表記（行の resource_label、SQLite と PostgreSQL） ---------------------------


async def _labels(world: World) -> dict[str, str]:
    async with session_scope(settings=world.settings) as session:
        states = (await session.scalars(select(AlertState).where(
            AlertState.state == "firing", AlertState.rule_id == world.rule_id,
        ))).all()
    return {s.context_key.replace(f"{world.vid}:", ""): s.resource_label for s in states if s.resource_label}


@pytest.mark.asyncio
async def test_dashboard_label_follows_the_current_members(settings) -> None:
    world = await _world(settings, grouping="shared")
    for host, minutes in (("host-100", 10), ("host-101", 9.8), ("host-102", 9.6), ("host-103", 9.4)):
        await world.pdl(host, minutes)
    await world.evaluate()
    assert await _labels(world) == {"@cluster/domain-c1:pdl": "クラスタ cl-01（ホスト 4 台）"}
    # クールダウン中に吸収した延長のあとも、今のメンバーの台数。
    await world.pdl("host-100", 5)
    await world.evaluate()
    assert await _labels(world) == {"@cluster/domain-c1:pdl": "クラスタ cl-01（ホスト 4 台）"}
    # まとまりが割れたら、付け替えた行の表記も今のメンバーにする。
    await world.move_hosts("domain-c2", "host-102", "host-103")
    await world.evaluate()
    assert await _labels(world) == {
        "@cluster/domain-c1:pdl": "クラスタ cl-01（ホスト 2 台）",
        "@cluster/domain-c2:pdl": "クラスタ cl-02（ホスト 2 台）",
    }


# --- 過去 3 回のレビューの再現（期待はすべて「host と同じ」） ---------------------------------------
#
# 1 回目（S1〜S3）と 2 回目（再レビューの 1〜3）は、レビューの手順のまま。3 回目（止める 3 件と M1）は、指摘の
# 説明だけなので、その説明に合う場面を組み立てた（reconstructed）。


@pytest.mark.asyncio
async def test_review1_s1_manually_resolved_group_stays_resolved(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 40), ("host-101", 39), ("host-100", 10)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 2)
    assert {key for key, *_ in await world.sends()} == {"@cluster/domain-c1:pdl", "host-100:pdl"}
    await world.resolve("@cluster/domain-c1")
    await world.resolve("host-101", host_rule)
    assert await _step(world, host_rule) == (0, 0)
    assert (await world.states())["@cluster/domain-c1:pdl"] == "resolved"


@pytest.mark.asyncio
async def test_review1_s2_extension_during_a_key_switch_respects_the_cooldown(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 1)
    await world.drop_events("host-101")
    await world.pdl("host-100", 4)
    assert await _step(world, host_rule) == (0, 0)
    assert (await world.states())["host-100:pdl"] == "firing"
    await world.cooldown_passes()
    assert await _step(world, host_rule) == (0, 0)


@pytest.mark.asyncio
async def test_review1_s3_other_lun_after_the_cooldown_is_sent(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10, _SHARED)
    await world.pdl("host-101", 8, _SHARED)
    assert await _step(world, host_rule) == (2, 1)
    await world.cooldown_passes()
    await world.pdl("host-100", 9, _SHARED_2)
    assert await _step(world, host_rule) == (1, 1)
    assert _SHARED_2 in (await world.sends())[-1][4]


@pytest.mark.asyncio
async def test_review2_1_extension_on_a_key_closed_by_a_switch_respects_the_cooldown(settings) -> None:
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    assert await _step(world, host_rule) == (1, 1)
    await world.pdl("host-101", 9)
    assert await _step(world, host_rule) == (1, 1)
    await world.drop_events("host-101")
    await world.pdl("host-100", 1)
    assert await _step(world, host_rule) == (0, 0)
    assert (await world.states())["host-100:pdl"] == "firing"


@pytest.mark.asyncio
async def test_review2_2_new_host_is_sent_at_once_even_with_a_long_cooldown(settings) -> None:
    world, host_rule = await _compare(settings, cooldown_minutes=60)
    await world.pdl("host-100", 5)
    await world.pdl("host-101", 4)
    assert await _step(world, host_rule) == (2, 1)
    await world.pdl("host-102", 4.5)
    assert await _step(world, host_rule) == (1, 1)
    assert "esx-102" in (await world.sends())[-1][4]
    await world.advance(70)
    assert await _step(world, host_rule) == (0, 0)
    # 範囲から外れる直前に届いたホストも、その評価で送る。
    await world.pdl("host-100", 52)
    await world.pdl("host-101", 51)
    assert await _step(world, host_rule) == (2, 1)
    await world.pdl("host-102", 51.5)
    assert await _step(world, host_rule) == (1, 1)


@pytest.mark.asyncio
async def test_review2_3_manually_resolved_group_with_old_members_stays_resolved(settings) -> None:
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 50), ("host-101", 49), ("host-100", 30), ("host-101", 10)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 2)
    # どちらのホストも最も新しい検知は単独なので、単位はホストの鍵の行に写る（古いまとまりの行は作らない）。
    assert await world.states() == {"host-100:pdl": "firing", "host-101:pdl": "firing"}
    for host in ("host-100", "host-101"):
        await world.resolve(host)
        await world.resolve(host, host_rule)
    assert await _step(world, host_rule) == (0, 0)
    assert set((await world.states()).values()) == {"resolved"}


@pytest.mark.asyncio
async def test_review3_1_order_of_keys_in_one_evaluation_does_not_matter(settings) -> None:
    """（reconstructed）同じ評価で先に通知した鍵の通知の時刻を、後の鍵のクールダウンに使わない。"""
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 30)
    await world.pdl("host-101", 29)
    assert await _step(world, host_rule) == (2, 1)
    await world.cooldown_passes()
    # 新しいホスト（host-102）を含むクラスタのまとまりと、通知済みのホストの延長だけのデバイスのまとまり。
    await world.pdl("host-102", 5)
    await world.pdl("host-100", 4)
    await world.pdl("host-100", 3, _SHARED)
    await world.pdl("host-101", 3, _SHARED)
    assert await _step(world, host_rule) == (3, 2)


@pytest.mark.asyncio
async def test_review3_2_cooldown_is_the_host_own_not_the_group(settings) -> None:
    """（reconstructed）まとまりの鍵の新しい通知で、通知されていないホストの延長を吸収しない。"""
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 10)
    assert await _step(world, host_rule) == (1, 1)
    await world.cooldown_passes()
    await world.pdl("host-101", 9)
    assert await _step(world, host_rule) == (1, 1)
    # host-100 の最後の通知はクールダウンより前。まとまりの鍵はいま通知したが、host-100 の延長は送る。
    await world.pdl("host-100", 5)
    assert await _step(world, host_rule) == (1, 1)


@pytest.mark.asyncio
async def test_review3_3_recurrence_after_a_manual_resolution_is_sent(settings) -> None:
    """（reconstructed）手動で解消したまとまりは、まとまりが変わっても発火に戻らず、再発は送る。"""
    world, host_rule = await _compare(settings)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes)
    assert await _step(world, host_rule) == (2, 1)
    await world.resolve("@cluster/domain-c1")
    for host in ("host-100", "host-101"):
        await world.resolve(host, host_rule)
    await world.move_hosts("domain-c2", "host-101")
    assert await _step(world, host_rule) == (0, 0)
    assert set((await world.states()).values()) == {"resolved"}
    # クールダウン中の再発でも、解消した単位なので送る。
    await world.pdl("host-101", 2)
    assert await _step(world, host_rule) == (1, 1)


@pytest.mark.asyncio
async def test_review3_m1_old_out_of_window_host_key_does_not_add_a_send(settings) -> None:
    """（reconstructed）範囲外で解消したホストの鍵が残っていても、クールダウン中の延長は吸収する。"""
    world, host_rule = await _compare(settings)
    await world.pdl("host-100", 0)
    assert await _step(world, host_rule) == (1, 1)
    await world.advance(70)
    assert await _step(world, host_rule) == (0, 0)
    await world.pdl("host-100", 5)
    await world.pdl("host-101", 4)
    assert await _step(world, host_rule) == (2, 1)
    await world.pdl("host-100", 2)
    assert await _step(world, host_rule) == (0, 0)


# --- 乱数の筋書きで E1〜E5 を確かめる ---------------------------------------------------------------
#
# 同じ入力を host のルールと、shared のルール（途中で host と shared を切り替える）に流し、評価ごとに確かめる。
#   E1: shared のルールが「通知」と判定した単位（通知の時刻が進んだ単位）の集合 = host のルールが通知した鍵の
#       集合（完全一致）。通知した単位は、その単位を写した行の鍵の通知に 1 通ずつ入り、本文にホストが出る。
#       送る鍵は、通知した単位を写した鍵だけ（鍵ごとに 1 通）。単位の状態と fired_at は host のルールと同じ。
#   E2: shared の通数 <= host の通数、shared が送る評価 <=> host が送る評価。
#   E3: 入力を変えずに再評価すると 0 通。
#   E4: 手動で解消した単位は、新しい検知が来るまで解消のまま（通知は E1 で host と同じ評価）。手動で解消した
#       まとまりの行は、写した単位に新しい検知が来るか、解消していない発火中の単位が移ってくるまで解消のまま
#       （移ってきた場合に行を解消のままにすると E5 が崩れる。数えて報告する）。
#   E5: 発火中の単位は、発火中の行（写した鍵）のメンバー。逆に、発火中の行には、写した発火中の単位がある
#       （手動の解消が単位に届く）。host に戻したルールには、発火中のまとまりの行が残らない。
# 行の上限（PATTERN_ROW_LIMIT）を小さく差し替えて打ち切る手順と、ルールの切り替えを混ぜる（Codex の指摘）。
# 落ちたら種と手順と状態を出す（固定のテストに写す）。本数は VEA_GROUPING_SCENARIOS（既定 300）、始まりの種は
# VEA_GROUPING_SEED（既定 0）。

_RANDOM_HOSTS = ["host-100", "host-101", "host-102", "host-103", "host-201", "host-202"]
_RANDOM_DEVICES = [_SHARED, _SHARED_2, _LOCAL]
_PATTERNS = ["pdl", "apd-repeated"]
_ROW_LIMIT = query.PATTERN_ROW_LIMIT


class _Scenario:
    def __init__(self, world: World, host_rule: int, seed: int, vid2) -> None:
        self.world = world
        self.host_rule = host_rule
        self.vid2 = vid2
        self.patterns = list(_PATTERNS)
        self.rng = random.Random(seed)
        self.seed = seed
        self.mode = "shared"
        self.evaluated_mode = "shared"  # 前の評価のときの方式（切り替えた直後の評価の前の状態は、こちらで読む）
        self.log: list[str] = []
        self.manual_rows: dict[str, set[str]] = {}  # 手動で解消したまとまりの鍵 → 解消した単位
        self.manual_units: set[str] = set()  # 手動で解消し、まだ新しい検知の来ていない単位
        self.sent = defaultdict(int)
        self.snapshot = ""
        self.limit: int | None = None  # 差し替えた行の上限（None は本来の上限）
        self.last_burst: tuple[list[str], str] | None = None  # 直前の手順が burst なら、そのホストとデバイス
        self.failing: str | None = None  # この評価で例外にする読み取り（read fails の手順）
        self.effective = False  # この評価で、対応の表の分類がまとめ方を変えたか
        self.escaped: str | None = None  # まとめ方の材料の読み取りから評価まで上がった例外

    async def spy_relations(self, session, detections, **kwargs):
        """評価が読んだまとめ方の材料を、対応の表の分類なし（接頭辞の規則）と比べる（分類が効いた評価を数える）。

        共有の分類は接頭辞の規則と同じまとめ方なので、ローカルと分かったデバイスがあるときだけ比べる。
        """
        try:
            relations = await _real_read_group_relations_safely(session, detections, **kwargs)
        except Exception as exc:
            # 例外が評価まで上がると、両方のルールの評価が巻き戻って E1 が見かけ上守られるので、ここで落とす。
            self.escaped = type(exc).__name__
            raise
        if relations.local_devices and self.failing is None:
            bare = GroupRelations()
            await group_relations._read_clusters(session, cluster_candidates(detections, set()), bare)
            if alert_eval_event_pattern._targets(detections, relations)[1] != alert_eval_event_pattern._targets(
                detections, bare,
            )[1]:
                self.effective = True
        return relations

    def fail(self, message: str) -> None:
        steps = "\n".join(f"  {i}: {step}" for i, step in enumerate(self.log))
        raise AssertionError(f"seed={self.seed}: {message}\n{steps}\n{self.snapshot}")

    async def add_event(self, host: str, minutes_ago: float, event_type: str, message: str, vid=None) -> None:
        vid = vid or self.world.vid
        async with session_scope(settings=self.world.settings) as session:
            session.add(EventRecord(
                vcenter_id=vid, vmware_key=next(_keys),
                occurred_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
                event_type=event_type, message=message,
                entities=[EventEntity(
                    vcenter_id=vid, role="host", position=0, is_primary=True,
                    entity_moid=host, entity_name=f"esx-{host[5:]}", entity_type="HostSystem",
                )],
            ))

    async def pdl(self, host: str, device: str, ago: float, vid=None) -> None:
        await self.add_event(
            host, ago, _PDL, f"Device {device} has been removed or is permanently inaccessible.", vid,
        )

    def pick_vcenter(self):
        """多くは 1 つ目の vCenter、ときどき同じ moid のホストを持つ 2 つ目の vCenter。"""
        if self.rng.random() < 0.25:
            self.sent["vc2"] += 1
            return self.vid2, " (vc2)"
        return self.world.vid, ""

    async def step(self, monkeypatch) -> None:
        rng = self.rng
        op = rng.choices(
            ["pdl", "burst", "flood", "apd", "advance_short", "advance_long", "advance_out", "drop", "drop_old",
             "resolve", "classify", "switch", "patterns", "move", "limit", "fail"],
            weights=[24, 14, 4, 8, 12, 10, 3, 5, 4, 7, 4, 5, 3, 3, 5, 4],
        )[0]
        burst, self.last_burst = self.last_burst, None
        # burst の直後は、分類がまとめ方を変える場面を増やすため、8 割はそのデバイスを分類し直す。
        if burst is not None and rng.random() < 0.8:
            op = "classify_burst"
        if op == "burst":
            # 同じ頃に複数のホストで同じデバイスの PDL（同じ評価で複数の単位が通知され、束ねる場面）。
            hosts = sorted(rng.sample(_RANDOM_HOSTS, rng.randint(2, 4)))
            device, ago = rng.choice(_RANDOM_DEVICES), rng.choice([0, 1, 3])
            vid, where = self.pick_vcenter()
            self.log.append(f"pdl {hosts} {device} {ago}m{where}")
            for host in hosts:
                await self.pdl(host, device, ago, vid)
            if vid == self.world.vid and device != _LOCAL:
                self.last_burst = (hosts, device)
        elif op == "flood":
            # 11 台以上のまとまり（本文のホストの一覧が 10 台で打ち切られる場面）。時刻はホストごとにずらす。
            hosts = sorted(rng.sample(_CL1, rng.randint(11, 12)))
            device = rng.choice([_LOCAL, _SHARED])
            times = {host: rng.choice([0, 1, 3, 6]) for host in hosts}
            self.log.append(f"flood {device} {times}")
            self.sent["flood"] += 1
            for host, ago in times.items():
                await self.pdl(host, device, ago)
        elif op == "pdl":
            host, device, ago = rng.choice(_RANDOM_HOSTS), rng.choice(_RANDOM_DEVICES), rng.choice([0, 1, 3, 6])
            vid, where = self.pick_vcenter()
            self.log.append(f"pdl {host} {device} {ago}m{where}")
            await self.pdl(host, device, ago, vid)
        elif op == "patterns":
            # 両方のルールの pattern_ids を同じに変える（外したパターンの状態は、どちらも通知せずに解消する）。
            self.patterns = rng.choice([["pdl"], ["apd-repeated"], list(_PATTERNS)])
            await self.world.configure(grouping=self.mode, pattern_ids=self.patterns)
            await self.world.configure(rule_id=self.host_rule, pattern_ids=self.patterns)
            self.sent["patterns"] += 1
            self.log.append(f"pattern_ids {self.patterns}")
        elif op == "move":
            # インベントリの移動: ホストが別のクラスタの所属になる（両方の vCenter で）。
            host = rng.choice(_RANDOM_HOSTS)
            cluster = rng.choice(["domain-c1", "domain-c2"])
            self.sent["move"] += 1
            self.log.append(f"move {host} to {cluster}")
            await self.world.move_hosts(cluster, host)
        elif op == "apd":
            host, ago = rng.choice(_RANDOM_HOSTS), rng.choice([1, 4])
            device = rng.choice([_SHARED, _SHARED_2, None])
            self.log.append(f"apd {host} {device} {ago}m")
            message = f"Device {device} has entered the All Paths Down state." if device else "All Paths Down."
            for minutes in (ago + 4, ago):
                await self.add_event(host, minutes, _APD, message)
        elif op in ("advance_short", "advance_long", "advance_out"):
            minutes = {"advance_short": 3, "advance_long": 11, "advance_out": 70}[op]
            self.log.append(f"advance {minutes}m")
            await self.world.advance(minutes)
        elif op == "drop":
            host = rng.choice(_RANDOM_HOSTS)
            self.log.append(f"drop {host}")
            await self.world.drop_events(host)
        elif op == "drop_old":
            # 検知を消してから、前より古い時刻の検知を入れる（fired_at より古い検知は、どちらも新しいと数えない）。
            host, device, ago = rng.choice(_RANDOM_HOSTS), rng.choice(_RANDOM_DEVICES), rng.choice([8, 15, 30])
            self.log.append(f"drop {host} then pdl {device} {ago}m")
            await self.world.drop_events(host)
            await self.pdl(host, device, ago)
        elif op == "resolve":
            await self.resolve()
        elif op == "limit":
            # 行の上限で打ち切る（両方のルールで同じ。打ち切ったパターンの状態は、どちらも変えない）か、戻す。
            self.limit = rng.choice([0, 2, 4]) if self.limit is None else None
            monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", _ROW_LIMIT if self.limit is None else self.limit)
            self.sent["limit"] += 1
            self.log.append(f"row limit {self.limit}")
        elif op == "classify":
            # データストアと LUN の対応の表（PR C）の行を書き直す（PR G）。1 つ目の vCenter だけ。ローカル（一部の
            # ホスト）・共有・両方（分からない）・行なし（分からない）のどれか。まとめ方だけが変わる。
            device = rng.choice([_SHARED, _SHARED_2])
            kind = rng.choice(["local", "local", "shared", "both", "none"])
            hosts = sorted(rng.sample(_RANDOM_HOSTS, rng.randint(1, len(_RANDOM_HOSTS)))) if kind in ("local", "both") else []
            # さかのぼって変える（None）か、少し前・今の時刻から変える（それより前の検知は前の分類のまま）。
            since = rng.choice([None, None, 4, 0])
            await self.world.classify(device, local_hosts=hosts, shared=kind in ("shared", "both"), since_minutes=since)
            self.sent["classify"] += 1
            if since is not None:
                self.sent["classify_from"] += 1
            self.log.append(f"classify {device} as {kind} {hosts} from {since}m")
        elif op == "classify_burst":
            # 直前の burst のデバイスを、その一部か全部のホストでローカルにする（さかのぼって）。
            assert burst is not None
            hosts, device = burst
            local = sorted(rng.sample(hosts, rng.randint(1, len(hosts))))
            await self.world.classify(device, local_hosts=local)
            self.sent["classify"] += 1
            self.sent["classify_burst"] += 1
            self.log.append(f"classify {device} as local {local} (after burst)")
        elif op == "fail":
            # まとめ方の材料の読み取り（対応の表・クラスタの関係）が、この評価だけ例外になる。
            which = rng.choice(["_read_device_mapping", "_read_clusters"])
            self.sent["fail"] += 1
            self.log.append(f"read fails: {which}")
            original = getattr(group_relations, which)
            self.failing = which
            setattr(group_relations, which, _failing_read)
            try:
                await self.evaluate()
            finally:
                setattr(group_relations, which, original)
                self.failing = None
            return
        else:
            self.mode = "host" if self.mode == "shared" else "shared"
            await self.world.configure(grouping=self.mode, pattern_ids=self.patterns)
            self.sent["switch"] += 1
            self.log.append(f"switch the rule to {self.mode}")
        await self.evaluate()

    async def resolve(self) -> None:
        """shared のルールの発火中の行を 1 つ手動で解消し、host のルールでも、解消した単位のホストの鍵を解消する。"""
        async with session_scope(settings=self.world.settings) as session:
            firing = (await session.scalars(select(AlertState).where(
                AlertState.rule_id == self.world.rule_id, AlertState.state == "firing",
            ).order_by(AlertState.id))).all()
        if not firing:
            self.log.append("resolve (nothing firing)")
            return
        key = self.rng.choice(firing).context_key
        before = await self.units_snapshot()
        evaluator = AlertEvaluator(self.world.settings)
        await evaluator.resolve_event_alert_manually(self.world.rule_id, key)
        after = await self.units_snapshot()
        if self.mode == "shared":
            resolved = {u for u, (state, group, *_) in before.items() if state == "firing" and group == key}
            changed = {u for u in after if after[u][0] != before[u][0]}
            if changed != resolved or any(after[u][0] != "resolved" for u in resolved):
                self.fail(f"manual resolve of {key} changed units {sorted(changed)}, expected {sorted(resolved)}")
            self.manual_rows[key] = resolved
        else:
            resolved = {key}
        self.manual_units |= resolved
        host_states = await self.states(self.host_rule)
        mirrored = []
        for unit in sorted(resolved):
            if host_states.get(unit, ("",))[0] == "firing":
                await evaluator.resolve_event_alert_manually(self.host_rule, unit)
                mirrored.append(unit)
        if sorted(resolved) != mirrored:
            self.fail(f"resolved units {sorted(resolved)} but host rule had firing {mirrored}")
        self.sent["resolve"] += 1
        self.log.append(f"resolve {key.split(':', 1)[1]} (units: {[u.split(':', 1)[1] for u in mirrored]})")

    async def states(self, rule_id: int) -> dict[str, tuple[str, datetime, datetime | None, str | None]]:
        async with session_scope(settings=self.world.settings) as session:
            rows = (await session.scalars(select(AlertState).where(AlertState.rule_id == rule_id))).all()
        return {
            s.context_key: (s.state, as_utc(s.fired_at), as_utc(s.last_notified_at) if s.last_notified_at else None, None)
            for s in rows
        }

    async def units_snapshot(self) -> dict[str, tuple[str, str | None, datetime, datetime | None]]:
        async with session_scope(settings=self.world.settings) as session:
            rows = (await session.scalars(
                select(AlertEventPatternUnit).where(AlertEventPatternUnit.rule_id == self.world.rule_id)
            )).all()
        return {
            u.context_key: (
                u.state, u.group_key, as_utc(u.fired_at), as_utc(u.last_notified_at) if u.last_notified_at else None,
            )
            for u in rows
        }

    async def shared_view(self, mode: str) -> dict[str, tuple[str, datetime, datetime | None]]:
        """shared のルールの、ホストの鍵ごとの状態（shared なら単位、host ならホストの鍵の行）。"""
        if mode == "shared":
            return {k: (s, fired, notified) for k, (s, _, fired, notified) in (await self.units_snapshot()).items()}
        return {
            k: (s, fired, notified) for k, (s, fired, notified, _) in (await self.states(self.world.rule_id)).items()
            if "@" not in k
        }

    async def history(self, rule_id: int, after: int) -> list[tuple[str, str]]:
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
        before_id = await self.last_history_id()
        before_host = await self.states(self.host_rule)
        before_shared = await self.shared_view(self.evaluated_mode)
        self.effective = False
        await self.world.evaluate()
        if self.escaped is not None:
            self.fail(f"the grouping read raised {self.escaped} into the evaluation")
        self.sent["evaluations"] += 1
        if self.effective:
            self.sent["effective"] += 1
        host_sent = await self.history(self.host_rule, before_id)
        shared_sent = await self.history(self.world.rule_id, before_id)
        after_host = await self.states(self.host_rule)
        after_shared = await self.shared_view(self.mode)
        self.evaluated_mode = self.mode
        units = await self.units_snapshot() if self.mode == "shared" else {}
        rows = await self.states(self.world.rule_id)
        detections = await self.detections()
        self.log[-1] += f"  => host {len(host_sent)}, shared {len(shared_sent)}"
        self.snapshot = "\n".join(
            [f"  unit {k.split(':', 1)[1]} {s} -> {(g or '').split(':', 1)[-1]}" for k, (s, g, _, _) in units.items()]
            + [f"  row {k.split(':', 1)[1]} {s}" for k, (s, *_) in rows.items()]
            + [f"  detection {d.pattern.id} {d.entity_moid} {d.device_id} {d.first_utc:%H:%M}-{d.last_utc:%H:%M}"
               for d in detections]
        )
        self.sent["host"] += len(host_sent)
        self.sent["shared"] += len(shared_sent)
        self.sent["scope"] += sum(1 for key, _ in shared_sent if ":@" in key)

        def notified(before, after) -> set[str]:
            return {k for k, v in after.items() if v[2] is not None and (k not in before or before[k][2] != v[2])}

        host_notified = notified(before_host, after_host)
        shared_notified = notified(before_shared, after_shared)
        if {k for k, _ in host_sent} != host_notified:
            self.fail(f"host rule sent {[k for k, _ in host_sent]} but notified {sorted(host_notified)}")
        # E1: 通知した単位が完全に一致する。
        if shared_notified != host_notified:
            self.fail(f"E1: shared notified {sorted(shared_notified)}, host notified {sorted(host_notified)}")
        # E1: 単位の状態と fired_at も同じ（通知の時刻は評価の時刻なので比べない）。
        host_units = {k: v[:2] for k, v in after_host.items() if "@" not in k}
        shared_units = {k: v[:2] for k, v in after_shared.items()}
        if host_units != shared_units:
            diff = sorted(set(host_units.items()) ^ set(shared_units.items()))
            self.fail(f"E1: unit states differ: {diff}")
        sent_keys = [k for k, _ in shared_sent]
        bodies = dict(shared_sent)
        if self.mode == "shared":
            expected = {units[u][1] for u in shared_notified}
            if sorted(sent_keys) != sorted(expected):
                self.fail(f"E1: shared sent {sent_keys}, expected one per key {sorted(expected)}")
            # 通知と判定したホストは本文の一覧に出る（一覧は 10 台までで、通知と判定したホストを先に並べる）。
            by_send: defaultdict[str, list[str]] = defaultdict(list)
            for unit in shared_notified:
                by_send[units[unit][1]].append(parse_event_pattern_context_key(unit)[1])  # type: ignore[index]
            for key, moids in by_send.items():
                shown = [moid for moid in moids if f"({moid})" in bodies[key]]
                if len(shown) < min(len(moids), 10):
                    self.fail(f"E1: only {sorted(shown)} of {sorted(moids)} are in the body of {key}")
        elif sorted(sent_keys) != sorted(host_notified):
            self.fail(f"E1: shared (as host) sent {sent_keys}")
        # E2
        if len(shared_sent) > len(host_sent) or bool(shared_sent) != bool(host_sent):
            self.fail(f"E2: host {len(host_sent)}, shared {len(shared_sent)}")
        # E3
        again = await self.last_history_id()
        await self.world.evaluate()
        if await self.last_history_id() != again:
            self.fail("E3: a second evaluation without new input sent notifications")
        # E4（単位）: 手動で解消した単位は、新しい検知（通知したか、クールダウン中で吸収したか。どちらも
        # fired_at が進む）が来るまで解消のまま。新しい検知の通知は E1 で host と同じ評価になる。
        fresh = {k for k, v in after_shared.items() if k not in before_shared or before_shared[k][1] != v[1]}
        self.manual_units -= fresh
        for unit in self.manual_units:
            if after_shared.get(unit, ("resolved",))[0] != "resolved":
                self.fail(f"E4: {unit} returned to firing without a new detection")
        if self.mode != "shared":
            self.manual_rows.clear()
            # host に戻したルールには、発火中のまとまりの行が残らない（打ち切り中に戻しても）。
            scope_firing = sorted(k for k, (state, *_) in rows.items() if ":@" in k and state == "firing")
            if scope_firing:
                self.fail(f"E5: group rows {scope_firing} are firing after switching to host")
            return
        # E4（行）: 手動で解消したまとまりの行は、解消した単位が解消のままなら、それだけでは発火に戻らない。
        # 発火に戻るのは、写した単位に新しい検知が来たときか、解消していない発火中の単位が分類の切り替え・drop で
        # この鍵に移ってきたとき（E5 を守るため。後者は数えて報告する）。
        for key in list(self.manual_rows):
            if rows.get(key, ("",))[0] != "firing":
                continue
            firing = {u for u, (state, group, _, _) in units.items() if group == key and state == "firing"}
            # 解消したあとに新しい検知が来た単位（この評価か、別の鍵に写っていた間）。
            renewed = fresh | (self.manual_rows[key] - self.manual_units)
            if firing & renewed:
                pass
            elif firing - self.manual_rows[key]:
                self.sent["e4_moved_in"] += 1
            else:
                self.fail(f"E4: {key} returned to firing without a new detection of its units")
            del self.manual_rows[key]
        # E5: 発火中の単位は、写した行が発火中。
        for unit, (state, group, _, _) in units.items():
            if state == "firing" and (group is None or rows.get(group, ("",))[0] != "firing"):
                self.fail(f"E5: {unit} is firing but its row {group} is not")
        # E5（逆）: 発火中の行には、写した発火中の単位がある（その行の手動の解消が単位に届く）。
        mapped = {group for state, group, _, _ in units.values() if state == "firing"}
        for key, (state, *_) in rows.items():
            if state == "firing" and key not in mapped:
                self.fail(f"E5: row {key} is firing but no firing unit is mapped to it")


_real_read_group_relations_safely = alert_eval_event_pattern.read_group_relations_safely


async def _failing_read(session, *args, **kwargs):
    # 本物のデータベースの例外（PostgreSQL ではトランザクションを中断させる種類）。
    await session.execute(text("SELECT * FROM no_such_table_in_the_scenario"))


async def _reset_scenario(world: World) -> None:
    async with session_scope(settings=world.settings) as session:
        await session.execute(delete(AlertNotificationOutbox))
        await session.execute(delete(AlertHistory))
        await session.execute(delete(AlertState))
        await session.execute(delete(AlertEventPatternUnit))
        await session.execute(delete(EventEntity))
        await session.execute(delete(EventRecord))
        await session.execute(delete(InventoryDatastoreDevice))
        for cluster, hosts in (("domain-c1", _CL1), ("domain-c2", _CL2)):
            await session.execute(
                update(InventoryRelation).where(InventoryRelation.child_moid.in_(hosts)).values(parent_moid=cluster)
            )
    await world.configure(grouping="shared", pattern_ids=_PATTERNS)


@pytest.mark.asyncio
async def test_random_scenarios_keep_e1_to_e5(settings, monkeypatch) -> None:
    if "postgres" in settings.database_url:
        pytest.skip("乱数の筋書きは SQLite だけで流す（規則は方言に依らない）")
    world = await _world(settings, grouping="shared", pattern_ids=_PATTERNS)
    host_rule = await world.add_rule(pattern_ids=_PATTERNS)
    vid2 = await _add_vcenter(world)
    count = int(os.environ.get("VEA_GROUPING_SCENARIOS", "300"))
    first = int(os.environ.get("VEA_GROUPING_SEED", "0"))
    totals: defaultdict[str, int] = defaultdict(int)
    for seed in range(first, first + count):
        await _reset_scenario(world)
        await world.configure(rule_id=host_rule, pattern_ids=_PATTERNS)
        scenario = _Scenario(world, host_rule, seed, vid2)
        with monkeypatch.context() as patch:
            patch.setattr(alert_eval_event_pattern, "read_group_relations_safely", scenario.spy_relations)
            for _ in range(scenario.rng.randint(4, 14)):
                await scenario.step(patch)
        for name, value in scenario.sent.items():
            totals[name] += value
    print(f"random scenarios: seeds {first}..{first + count - 1}, {dict(totals)}")
    # 筋書きが空回りしていない（まとまりの鍵の通知・手動の解消・ルールの切り替えが、十分に起きている）。
    assert totals["scope"] >= count // 3 and totals["resolve"] >= count // 5, dict(totals)
    assert totals["switch"] >= count // 5, dict(totals)
    # 足した筋書き（2 つ目の vCenter・11 台以上・pattern_ids の変更・インベントリの移動）も起きている。
    assert min(totals["vc2"], totals["flood"], totals["patterns"], totals["move"]) >= count // 10, dict(totals)
    assert totals["limit"] >= count // 5, dict(totals)
    # 対応の表での分類の切り替え（PR G）も起きている。書いた行の数ではなく、分類でまとめ方が変わった評価を数える。
    assert totals["classify"] >= count // 10 and totals["classify_from"] >= count // 20, dict(totals)
    assert totals["effective"] >= totals["evaluations"] // 15, dict(totals)
    # まとめ方の材料の読み取りが例外になる評価も起きている（そのときも E1〜E5 を守る）。
    assert totals["fail"] >= count // 10, dict(totals)
    assert totals["shared"] < totals["host"] * 0.9, dict(totals)


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["_read_device_mapping", "_read_clusters"])
async def test_failed_grouping_reads_still_send_the_same_hosts(settings, monkeypatch, caplog, broken) -> None:
    """対応の表・クラスタの関係の読み取りが例外でも、shared のルールは host のルールと同じホストを通知する。

    対応の表が読めなければ接頭辞の規則、関係が読めなければクラスタでまとめない。セッションは壊れず、あとの評価も続く。
    ログには例外の型の名前だけ（本文・SQL の引数は出さない）。
    """
    caplog.set_level(logging.WARNING)
    world, host_rule = await _compare(settings)
    await world.classify(_SHARED, local_hosts=["host-100", "host-101"])
    for host, minutes in (("host-100", 10), ("host-101", 9), ("host-102", 8)):
        await world.pdl(host, minutes, _SHARED if host != "host-102" else _LOCAL)

    async def fail(session, *args, **kwargs):
        # 本物のデータベースの例外（PostgreSQL ではトランザクションを中断させる種類）。
        await session.execute(text("SELECT secret_column FROM no_such_table"))

    monkeypatch.setattr(group_relations, broken, fail)
    # 対応の表が読めなければ naa. のデバイスと host-102 の 2 通、関係が読めなければホストごとの 3 通。
    assert await _step(world, host_rule) == (3, 2 if broken == "_read_device_mapping" else 3)
    host_keys = {key for key, *_ in await world.sends(host_rule)}
    assert host_keys == {f"host-10{i}:pdl" for i in range(3)}
    units = await world.units()
    assert {key for key, (state, _) in units.items() if state == "firing"} == host_keys
    assert "secret_column" not in caplog.text and "no_such_table" not in caplog.text
    # 読めるようになったあとの評価も続く（付け替えだけで送らない）。新しいホストは通知する。
    monkeypatch.undo()
    await world.pdl("host-103", 5, _LOCAL)
    assert await _step(world, host_rule) == (1, 1)


@pytest.mark.asyncio
async def test_notifications_never_read_datastore_names(settings, monkeypatch) -> None:
    """通知の評価は、対応の表から分類だけを読み、データストアの名前は読まない（結果に名前が無い）。"""
    world, host_rule = await _compare(settings)
    await world.classify(_SHARED, shared=True)
    for host, minutes in (("host-100", 10), ("host-101", 9)):
        await world.pdl(host, minutes, _SHARED)
    seen = []
    real = alert_eval_event_pattern.read_group_relations_safely

    async def spy(*args, **kwargs):
        relations = await real(*args, **kwargs)
        seen.append((kwargs.get("with_datastores", False), dict(relations.device_datastores)))
        return relations

    monkeypatch.setattr(alert_eval_event_pattern, "read_group_relations_safely", spy)
    assert await _step(world, host_rule) == (2, 1)
    assert seen and all(flag is False and names == {} for flag, names in seen)


# --- 発火を知らせた先の引き継ぎと、版の比較（Issue #576 の計画書 2.6 の (f-1)〜(f-3)・(9)・(10)。PR E3a） ---

_C1, _A, _B, _D = "@cluster/domain-c1", "host-100", "host-101", "host-102"


async def _opened(world: World, rule_id: int | None = None) -> dict[str, tuple[str, list[str] | None]]:
    async with session_scope(settings=world.settings) as session:
        rows = await session.scalars(select(AlertState).where(AlertState.rule_id == (rule_id or world.rule_id)))
        return {row.context_key.split(":", 1)[1].removesuffix(":pdl"): (row.state, row.open_targets) for row in rows}


async def _version(world: World, middle: str) -> int:
    async with session_scope(settings=world.settings) as session:
        return await session.scalar(select(AlertState.notify_seq).where(AlertState.context_key == world.key(middle)))


async def _resolves_by_mail(world: World, middle: str) -> None:
    """手の解消が 1 通だけメールで届き、その行がどこにも開いていない形になる。"""
    before = await world.sends()
    await world.resolve(middle)
    assert [(key, state) for key, state, *_ in (await world.sends())[len(before):]] == [(f"{middle}:pdl", "resolved")]
    assert (await _opened(world))[middle] == ("resolved", [])


@pytest.mark.asyncio
async def test_mail_is_handed_over_when_hosts_join_and_leave_a_group(settings) -> None:
    """(f-1)・(f-2)。鍵が移っても、発火を受け取ったメールへ、手の解消の回復が届く。"""
    world = await _world(settings, grouping="shared")
    await world.pdl(_A, 10)
    assert await world.evaluate() == 1
    assert await _opened(world) == {_A: ("firing", ["email"])}
    # 期限の内の延長（host-100 は吸収）と、新しい 2 台。まとまりの鍵に移る。
    for host in (_B, _D):
        await world.pdl(host, 9)
    assert await world.evaluate() == 1
    assert await _opened(world) == {_A: ("resolved", []), _C1: ("firing", ["email"])}
    # host-100 だけが別のクラスタへ移る。まとまりは残り、host-100 は自分の鍵へ引き継ぐ。
    await world.move_hosts("domain-c2", _A)
    assert await world.evaluate() == 0
    assert await _opened(world) == {_A: ("firing", ["email"]), _C1: ("firing", ["email"])}
    await _resolves_by_mail(world, _A)
    await _resolves_by_mail(world, _C1)
    assert await world.evaluate() == 0


@pytest.mark.asyncio
async def test_mail_is_handed_over_without_any_notification(settings) -> None:
    """(f-1)・(f-3)。まとまる時も分かれる時も知らせない評価だけで、引き継ぐ。"""
    world = await _world(settings)
    for host in (_A, _B):
        await world.pdl(host, 10)
    assert await world.evaluate() == 2
    # ホストごとから、まとめるルールへ（_read_units が行から単位を起こす経路）。
    await world.configure(grouping="shared")
    assert await world.evaluate() == 0
    assert await _opened(world) == {_A: ("resolved", []), _B: ("resolved", []), _C1: ("firing", ["email"])}
    # 2 台のまとまりが分かれ、どちらも自分の鍵へ戻る。
    await world.move_hosts("domain-c2", _A)
    assert await world.evaluate() == 0
    split = {_A: ("firing", ["email"]), _B: ("firing", ["email"]), _C1: ("resolved", [])}
    assert await _opened(world) == split
    # もう一度まとめ、今度はルールをホストごとに戻す（_restore_host_rows の経路）。
    await world.move_hosts("domain-c1", _A)
    assert await world.evaluate() == 0
    await world.configure(grouping="host")
    assert await world.evaluate() == 0
    assert await _opened(world) == split
    await _resolves_by_mail(world, _A)
    await _resolves_by_mail(world, _B)


@pytest.mark.asyncio
@pytest.mark.parametrize("grouping", ["host", "shared"])
async def test_silent_resolution_keeps_the_mail_open(settings, grouping) -> None:
    """検知が窓から消えた解消はメールに知らせないので、開いたまま残す。変わらない評価では版を進めない。"""
    world = await _world(settings, grouping=grouping)
    await world.pdl(_A, 10)
    assert await world.evaluate() == 1
    assert await _version(world, _A) == 1
    assert await world.evaluate() == 0
    assert await _version(world, _A) == 1
    await world.drop_events(_A)
    assert await world.evaluate() == 0
    assert (await _opened(world), await _version(world, _A)) == ({_A: ("resolved", ["email"])}, 2)


def _after_reading(monkeypatch, table: str, action) -> None:
    """``table`` を最初に読んだ直後（書く前）に、``action`` を別のセッションで確定させる。"""
    original, pending = AsyncSession.execute, [action]

    async def execute(self, statement, *args, **kwargs):
        result = await original(self, statement, *args, **kwargs)
        if pending and str(statement).startswith(f"SELECT {table}."):
            await pending.pop()()
        return result

    monkeypatch.setattr(AsyncSession, "execute", execute)


@pytest.mark.asyncio
@pytest.mark.parametrize("table", ["alert_states", "alert_event_pattern_units"])
async def test_evaluation_is_deferred_when_a_manual_resolution_commits_first(settings, monkeypatch, table) -> None:
    """(9)。評価が読んだ後に解消が確定したら、評価を丸ごと戻す。発火の通知も、単位の変化も残さない。"""
    world = await _world(settings, grouping="shared")
    for host in (_A, _B):
        await world.pdl(host, 10)
    assert await world.evaluate() == 1
    await world.cooldown_passes()
    await world.pdl(_A, 1)
    with monkeypatch.context() as patch:
        _after_reading(patch, table, lambda: world.resolve(_C1))
        assert await world.evaluate() == 0
    assert [state for _, state, *_ in await world.sends()] == ["firing", "resolved"]
    assert await _opened(world) == {_C1: ("resolved", [])}
    assert {state for state, _ in (await world.units()).values()} == {"resolved"}
    assert await world.evaluate() == 1  # 新しい検知は、次の評価で知らせる
    assert [state for _, state, *_ in await world.sends()] == ["firing", "resolved", "firing"]
    # 新しい検知は host-100 だけなので、自分の鍵で知らせ、知らせた先を足す。
    assert await _opened(world) == {_C1: ("resolved", []), _A: ("firing", ["email"])}


@pytest.mark.asyncio
@pytest.mark.parametrize("grouping", ["host", "shared"])
async def test_refiring_after_a_manual_resolution_opens_the_mail_again(settings, monkeypatch, grouping) -> None:
    """2 台を知らせて手で解消した後、1 台だけが再発火する。知らせた先は、行を発火に変える前に足す。"""
    world = await _world(settings, grouping=grouping)
    for host in (_A, _B):
        await world.pdl(host, 10)
    assert await world.evaluate() == (1 if grouping == "shared" else 2)
    for middle in list(await _opened(world)):
        await world.resolve(middle)
    await world.drop_events(_A, _B)
    await world.pdl(_A, 1)
    seen: list[str | None] = []
    original = alert_eval_event_pattern.mark_notified

    def record(row: AlertState) -> None:
        seen.append(row.state)
        original(row)

    monkeypatch.setattr(alert_eval_event_pattern, "mark_notified", record)
    assert await world.evaluate() == 1
    # まとめるルールでは、ホストの鍵の行はここで初めて作る。
    assert seen == ([None] if grouping == "shared" else ["resolved"])
    closed = _C1 if grouping == "shared" else _B
    assert await _opened(world) == {_A: ("firing", ["email"]), closed: ("resolved", [])}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["renotify", "units_only"])
async def test_manual_resolution_reads_again_when_an_evaluation_commits_first(settings, monkeypatch, change) -> None:
    """(10)。解消が読んだ後に評価が確定したら、読み直して解消する。行の値が変わらず単位だけが変わる評価も含む。"""
    world = await _world(settings, grouping="shared")
    await world.pdl(_A, 10)
    await world.pdl(_B, 6)
    assert await world.evaluate() == 1
    if change == "renotify":
        await world.cooldown_passes()
        await world.pdl(_A, 1)
    else:
        # host-100 の延長（吸収）は host-101 より古いので、行の時刻は変わらない。
        await world.pdl(_A, 8)
    before = await _version(world, _C1)
    _after_reading(monkeypatch, "alert_states", world.evaluate)
    await world.resolve(_C1)
    assert await _version(world, _C1) == before + 2  # 評価と解消
    states = [state for _, state, *_ in await world.sends()]
    assert states == ["firing", *(["firing"] if change == "renotify" else []), "resolved"]
    assert {state for state, _ in (await world.units()).values()} == {"resolved"}
    assert await world.evaluate() == 0


@pytest.mark.asyncio
async def test_rows_are_written_before_units(settings) -> None:
    """評価も手の解消も、行 → 単位の順に書く（逆だと、PostgreSQL で互いを待ち合う）。"""
    world = await _world(settings, grouping="shared")
    await world.pdl(_A, 10)
    await world.pdl(_B, 9)
    assert await world.evaluate() == 1
    writes: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:
        for table in ("alert_states", "alert_event_pattern_units"):
            if statement.startswith((f"UPDATE {table} SET", f"DELETE FROM {table}")) and "alert_uid=" not in statement:
                writes.append(table)

    engine = get_engine(settings=settings).sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        for step in ("join", "split", "resolve", "restore"):
            writes.clear()
            if step == "join":  # 新しい行と新しい単位、今ある行と単位の更新が混ざる
                await world.cooldown_passes()
                await world.pdl("host-201", 1)
                await world.pdl(_A, 1)
                writes.clear()
                await world.evaluate()
            elif step == "split":
                await world.move_hosts("domain-c2", _A)
                writes.clear()
                await world.evaluate()
            elif step == "resolve":
                await world.resolve(next(k for k, (state, _) in (await _opened(world)).items() if state == "firing"))
            else:
                await world.configure(grouping="host")
                await world.evaluate()
            rows, units = "alert_states", "alert_event_pattern_units"
            assert rows in writes and units in writes, (step, writes)
            assert writes == sorted(writes, key=[rows, units].index), (step, writes)
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.mark.asyncio
async def test_overlapping_evaluation_and_manual_resolution_do_not_deadlock(settings, caplog) -> None:
    """手の解消が行を書いた直後に評価を重ね、評価が行の錠を待ってから続ける。評価は版の比較で負け、例外にならない。"""
    caplog.set_level(logging.INFO)
    if "postgres" not in settings.database_url:
        pytest.skip("SQLite は書き手が 1 つで、行の錠が無い")
    world = await _world(settings, grouping="shared")
    for host in (_A, _B):
        await world.pdl(host, 10)
    assert await world.evaluate() == 1
    await world.cooldown_passes()
    await world.pdl(_A, 1)
    reached, armed = asyncio.Event(), [True]

    async def blocked() -> None:
        async with asyncio.timeout(10):
            while True:
                async with session_scope(settings=settings) as session:
                    if await session.scalar(text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND wait_event_type = 'Lock'"
                    )):
                        return
                await asyncio.sleep(0.02)

    def pause(_conn, _cursor, statement, *_args) -> None:
        if armed[0] and statement.startswith("UPDATE alert_states"):
            armed[0] = False
            reached.set()
            await_only(blocked())

    async def evaluate() -> int:
        await reached.wait()
        return await world.evaluate()

    engine = get_engine(settings=settings).sync_engine
    event.listen(engine, "after_cursor_execute", pause)
    try:
        async with asyncio.timeout(30):
            assert await asyncio.gather(world.resolve(_C1), evaluate()) == [None, 0]
    finally:
        event.remove(engine, "after_cursor_execute", pause)
    # デッドロックで評価の側が負けても、評価は例外を飲み込んで 0 件を返し、ログにだけ残る。
    records = [r for r in caplog.records if r.name.endswith("alerting.alert_eval")]
    assert any("alert state changed during evaluation; deferred" in r.getMessage() for r in records)
    assert not [r.getMessage() for r in records if r.levelno >= logging.ERROR]
    assert await _opened(world) == {_C1: ("resolved", [])}
    assert await world.evaluate() == 1
