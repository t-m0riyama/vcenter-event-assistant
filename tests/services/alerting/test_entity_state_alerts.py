"""状態のアラート（``rule_type: "entity_state"``。Issue #576 の計画書 2.3・2.6、PR C1b）。

評価は本体の入口（``AlertEvaluator``）から通し、状態の記録は、同期とマウントのジョブが残す形の行を直接作る。
PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す（自分のスキーマを作って消す）。
"""

from __future__ import annotations

import itertools
import logging
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy import event as sql_event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.collectors.storage_mounts import MountDatastore, MountHost, StorageMountRead
from vcenter_event_assistant.collectors.storage_paths import MountReading
from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    AlertEventPatternUnit,
    AlertHistory,
    AlertNotificationOutbox,
    AlertRule,
    AlertState,
    Base,
    EventEntity,
    EventRecord,
    InventoryEntityState,
    InventoryObject,
    InventoryStorageSyncState,
    InventorySyncState,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import alert_eval_entity_state, notification_outbox
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import as_utc
from vcenter_event_assistant.services.alerting.notify_rules import FIRING_LIMIT
from vcenter_event_assistant.services.entity_state_judgement import StateJudgement, judge_mount_row
from vcenter_event_assistant.services.inventory import _record_failure
from vcenter_event_assistant.services.storage_mounts import persist_storage_mounts
from vcenter_event_assistant.settings import get_settings

VC, VC_B = UUID(int=1), UUID(int=2)
HOST = "host-1"
SKEWED = {"skew_seconds": 45.5, "threshold_seconds": 30, "exceeds": True}
ON_TIME = {"skew_seconds": -0.5, "threshold_seconds": 30, "exceeds": False}
NTP_OK = {"protocol": "ntp", "servers": ["CANARY-ntp"], "server_count": 1, "running": True, "ptp_running": None}
NTP_EMPTY = {**NTP_OK, "servers": [], "server_count": 0}
NTP_STOPPED = {**NTP_OK, "running": False}
REACHED = {"mounted": True, "accessible": True}
LOST = {"mounted": True, "accessible": False}
CARRIED = "carried"  # 読めなかった。前の行がそのまま残る


class World:
    """1 つのルールと、時計と、状態の記録。"""

    def __init__(self) -> None:
        self.now = self.start = datetime.now(timezone.utc).replace(microsecond=0)
        self.rule_id = 0
        self.settings = get_settings().model_copy(update={
            "smtp_host": "smtp.test", "alert_email_to": "ops@example.com", "scheduler_enabled": True,
        })

    async def rule(self, **values) -> None:
        """ルールを変え、版を進める（API の更新と同じ。次の評価は、間隔を待たない）。"""
        async with session_scope() as session:
            await session.execute(update(AlertRule).where(AlertRule.id == self.rule_id).values(**values, revision=uuid4()))

    async def _save(self, vc: UUID, moid: str, name: str | None, key: str, values: dict) -> None:
        """``values`` は要素ごとの値。``CARRIED`` は前の行を残し、ここに無い要素の行は消す。"""
        table = InventoryEntityState
        async with session_scope() as session:
            await session.execute(delete(table).where(
                table.vcenter_id == vc, table.moid == moid, table.key == key,
                table.element.not_in([element for element, value in values.items() if value is CARRIED]),
            ))
            session.add_all([
                table(
                    vcenter_id=vc, moid=moid, entity_type="HostSystem", entity_name=name or moid, key=key,
                    element=element, format=1, value=value, value_hash="h", verified_at=self.now,
                )
                for element, value in values.items() if value is not CARRIED
            ])

    async def sync(self, hosts: dict[str, dict], *, vc: UUID = VC, states: bool = True) -> None:
        """VM とホストの同期。``hosts`` に無いホストは、消えたものとして行を消す。``states=False`` は状態だけの失敗。"""
        async with session_scope() as session:
            sync = await session.get(InventorySyncState, vc) or InventorySyncState(vcenter_id=vc)
            session.add(sync)
            sync.first_success_at = sync.first_success_at or self.now
            sync.last_started_at = sync.last_success_at = self.now
            if states:
                sync.state_first_success_at = sync.state_first_success_at or self.now
                sync.state_last_started_at = sync.state_last_success_at = self.now
            known = {row.moid: row for row in await session.scalars(
                select(InventoryObject).where(InventoryObject.vcenter_id == vc)
            )}
            for moid, row in known.items():
                row.removed_at = None if moid in hosts else row.removed_at or self.now
            session.add_all([
                InventoryObject(vcenter_id=vc, moid=moid, entity_type="HostSystem", name=host.get("name", "esx01"),
                                first_seen_at=self.now)
                for moid, host in hosts.items() if moid not in known
            ])
            for moid, host in hosts.items():
                if moid in known and "name" in host:
                    known[moid].name = host["name"]
            if states:
                await session.execute(delete(InventoryEntityState).where(
                    InventoryEntityState.vcenter_id == vc, InventoryEntityState.key.in_(["host.time", "host.ntp"]),
                    InventoryEntityState.moid.not_in(list(hosts)),
                ))
        for moid, host in hosts.items() if states else ():
            for key in ("time", "ntp"):
                await self._save(vc, moid, host.get("name", "esx01"), f"host.{key}", {"": host.get(key, CARRIED)})

    async def mounts(self, hosts: dict[str, dict], *, vc: UUID = VC) -> None:
        """マウントのジョブ。値はデータストアごと。"""
        async with session_scope() as session:
            sync = await session.get(InventoryStorageSyncState, vc) or InventoryStorageSyncState(vcenter_id=vc)
            session.add(sync)
            sync.mount_first_success_at = sync.mount_first_success_at or self.now
            sync.mount_last_started_at = sync.mount_last_success_at = self.now
            await session.execute(delete(InventoryEntityState).where(
                InventoryEntityState.vcenter_id == vc, InventoryEntityState.key == "storage.mount",
                InventoryEntityState.moid.not_in(list(hosts)),
            ))
        for moid, rows in hosts.items():
            await self._save(vc, moid, "esx01", "storage.mount", rows)

    async def fail_sync(self) -> None:
        """VM とホストの同期の失敗（本体の記録の関数を使う）。"""
        await _record_failure(self.settings, VC, self.now, RuntimeError("接続の失敗"))

    async def read_mounts(
        self, datastores: dict[str, dict[str, bool] | None], *, instance: str = "old", disconnected: tuple[str, ...] = (),
    ) -> None:
        """マウントの読み取りを、本体の保存の関数で残す。値はホストごとの届くか。None は読めなかったデータストア。"""
        read = StorageMountRead(
            instance, self.now, self.now + timedelta(seconds=1),
            {moid: MountHost("esx01", "notResponding" if moid in disconnected else "connected") for moid in (HOST, "host-2")},
            {
                name: MountDatastore("NFS", True, hosts is not None, [
                    MountReading(
                        host=moid, info=True, mounted=True, accessible=reached, inaccessible_reason=None,
                        access_mode="readWrite", mount_failed_reason=None, vmknic_name=False, vmknic_active=None,
                        tcp_connections=None,
                    )
                    for moid, reached in (hosts or {}).items()
                ])
                for name, hosts in datastores.items()
            },
        )
        async with session_scope() as session:
            await persist_storage_mounts(session, VC, read)

    async def evaluate(self, minutes: float = 0) -> tuple[int, int]:
        self.now += timedelta(minutes=minutes)
        summary = await AlertEvaluator(self.settings).evaluate_all()
        return summary.firings, summary.resolutions

    async def fire(self, condition: str = "time_skew") -> None:
        """2 回続けた観測で発火させる。"""
        for _ in range(2):
            await self.observe(condition, "M")
            await self.evaluate(10)
        assert (await self.state()).state == "firing"

    async def observe(self, condition: str, step: str) -> None:
        """1 回の観測。M は該当、N は非該当、U は読めない（持ち越し）、S は同期が動いていない。"""
        if step == "S":
            return
        if condition == "mount_inaccessible":
            value = {"M": LOST, "N": REACHED, "U": CARRIED}[step]
            await self.sync({HOST: {}, "host-2": {}})
            await self.mounts({HOST: {"CANARY-ds": value}, "host-2": {"CANARY-ds": REACHED}})
            return
        key, met, not_met = {
            "time_skew": ("time", SKEWED, ON_TIME),
            "ntp_no_servers": ("ntp", NTP_EMPTY, NTP_OK),
            "ntp_not_running": ("ntp", NTP_STOPPED, NTP_OK),
        }[condition]
        await self.sync({HOST: {} if step == "U" else {key: met if step == "M" else not_met}})

    async def states(self) -> dict[str, AlertState]:
        async with session_scope() as session:
            return {row.context_key: row for row in await session.scalars(select(AlertState).order_by(AlertState.id))}

    async def state(self) -> AlertState:
        [state] = (await self.states()).values()
        return state

    async def history(self) -> list[str]:
        async with session_scope() as session:
            rows = await session.execute(select(AlertHistory.state, AlertHistory.notify_reason).order_by(AlertHistory.id))
            return [f"{state}:{reason}" if reason else state for state, reason in rows]

    async def mails(self) -> list[tuple[str, str]]:
        async with session_scope() as session:
            rows = await session.execute(select(AlertNotificationOutbox.subject, AlertNotificationOutbox.body).order_by(
                AlertNotificationOutbox.history_id))
            return [tuple(row) for row in rows]


@pytest.fixture(params=["sqlite", "postgres"])
async def world(request, tmp_path, monkeypatch):
    schema, options = None, {}
    url = f"sqlite+aiosqlite:///{tmp_path / 'state.db'}"
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL", "")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
        schema = f"state_{uuid4().hex}"
        options = {"connect_args": {"server_settings": {"search_path": schema}}}
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(url, **options)
    if schema is None:
        # アプリの接続と同じく外部キーを有効にする（履歴を消すと、配送の行も消える）。
        sql_event.listen(engine.sync_engine, "connect", db._sqlite_enable_foreign_keys)
    monkeypatch.setattr(db, "_session_factory", async_sessionmaker(engine, expire_on_commit=False))
    world = World()
    monkeypatch.setattr(notification_outbox, "utc_now", lambda: world.now)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_scope() as session:
            session.add_all([
                VCenter(id=vc, name=name, host=name, username="u", password="p") for vc, name in ((VC, "vc01"), (VC_B, "vc02"))
            ])
            rule = AlertRule(name="状態", rule_type="entity_state", config={"conditions": [
                "time_skew", "ntp_no_servers", "ntp_not_running", "mount_inaccessible",
            ]})
            session.add(rule)
            await session.flush()
            world.rule_id = rule.id
        yield world
    finally:
        await engine.dispose()
        if schema:
            async with admin.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            await admin.dispose()


# --- 状態の移り方（2.3 の表の全部の欄） ---

F, R, ST = "firing", "resolved", "stale"
SEQUENCES = [
    # 10 分ごとの観測の並び、最後の状態、candidate_since があるか、履歴
    # なし・resolved から
    ("M", "pending", True, []),
    ("N", None, False, []),
    ("U", None, False, []),
    ("MNN", "resolved", False, []),
    ("MNU", "resolved", False, []),
    ("MNM", "pending", True, []),
    ("MMNNN", "resolved", False, [F, R]),
    ("MMNNU", "resolved", False, [F, R]),
    ("MMNNM", "pending", True, [F, R]),
    ("MMNNMM", "firing", False, [F, R, F]),
    # pending から
    ("MM", "firing", False, [F]),
    ("MN", "resolved", False, []),
    ("MU", "pending", True, []),
    ("MUU", "pending", True, []),
    ("MUUUUU", "pending", True, []),
    ("MSSS", "pending", True, []),
    ("MUUUM", "firing", False, [F]),  # pending に期限は無い
    ("MUM", "firing", False, [F]),
    ("MS", "pending", True, []),
    # firing から。1 回だけの揺れでは何も出ない
    ("MMM", "firing", False, [F]),
    ("MMN", "firing", True, [F]),
    ("MMNS", "firing", True, [F]),
    ("MMNM", "firing", False, [F]),
    ("MMNMN", "firing", True, [F]),
    ("MMNN", "resolved", False, [F, R]),
    ("MMNU", "firing", True, [F]),
    ("MMNUN", "resolved", False, [F, R]),
    ("MMNUM", "firing", False, [F]),
    ("MMNUMN", "firing", True, [F]),
    ("MMUU", "firing", False, [F]),
    ("MMUUU", "stale", False, [F, ST]),
    ("MMNUUU", "stale", False, [F, ST]),
    ("MMSS", "firing", False, [F]),
    ("MMSSS", "stale", False, [F, ST]),
    # stale から
    ("MMUUUU", "stale", False, [F, ST]),
    ("MMUUUM", "firing", False, [F, ST]),
    ("MMUUUN", "stale", True, [F, ST]),
    ("MMUUUNM", "firing", False, [F, ST]),
    ("MMUUUNU", "stale", True, [F, ST]),
    ("MMUUUNN", "resolved", False, [F, ST, R]),
    # 同じ発火の中の stale は 1 回だけ知らせる
    ("MMUUUMUUU", "stale", False, [F, ST]),
    ("MMUUUMUUUNN", "resolved", False, [F, ST, R]),
    ("MMUUUMNUUUN", "stale", True, [F, ST]),  # 知らせない stale でも、前の非該当は数え直す
    ("MMUUUNNMMUUU", "stale", False, [F, ST, R, F, ST]),
]


@pytest.mark.parametrize("condition", ["time_skew", "ntp_no_servers", "ntp_not_running", "mount_inaccessible"])
async def test_state_transitions(world: World, condition: str) -> None:
    await world.rule(config={"conditions": [condition]})
    for steps, expected, candidate, history in SEQUENCES:
        async with session_scope() as session:
            for table in (AlertNotificationOutbox, AlertHistory, AlertState, InventoryEntityState, InventorySyncState, InventoryStorageSyncState):
                await session.execute(delete(table))
        await world.rule()
        for step in steps:
            world.now += timedelta(minutes=10)
            await world.observe(condition, step)
            await world.evaluate()
        rows = list((await world.states()).values())
        assert [(row.state, row.candidate_since is not None) for row in rows] == (
            [(expected, candidate)] if expected else []
        ), steps
        assert await world.history() == history, steps


async def test_firing_uses_the_evaluation_time_and_stale_keeps_it(world: World) -> None:
    await world.observe("time_skew", "M")
    observed = world.now
    await world.evaluate(1)
    pending = await world.state()
    assert as_utc(pending.candidate_since) == as_utc(pending.last_judged_at) == observed
    assert pending.open_targets == [] and pending.last_notified_at is None
    await world.evaluate(9)
    await world.observe("time_skew", "M")
    second = world.now
    await world.evaluate(5)
    fired_at = world.now
    state = await world.state()
    assert (as_utc(state.fired_at), as_utc(state.last_judged_at)) == (fired_at, second)
    assert (state.open_targets, state.resolved_at) == (["email"], None)
    await world.evaluate(30)
    state = await world.state()
    assert (state.state, as_utc(state.fired_at), state.open_targets) == ("stale", fired_at, ["email"])
    for _ in range(2):
        await world.observe("time_skew", "N")
        await world.evaluate(10)
    state = await world.state()
    assert (state.state, as_utc(state.resolved_at), state.open_targets) == ("resolved", world.now, [])


# --- 行に入れる値と、件名・本文 ---


async def test_rows_carry_the_target_and_the_text_hides_the_key(world: World) -> None:
    hosts = {"host:1": {"time": SKEWED, "ntp": NTP_EMPTY}, "host-2": {"time": ON_TIME, "ntp": NTP_STOPPED, "name": "esx02"}}
    mounts = {"host:1": {"CANARY-a": LOST, "CANARY-b": LOST, "CANARY-c": REACHED}, "host-2": {"CANARY-a": REACHED}}
    for _ in range(2):
        await world.sync(hosts)
        await world.mounts(mounts)
        await world.evaluate(10)
    states = await world.states()
    assert {key: (row.vcenter_id, row.entity_moid, row.entity_name, row.condition, row.resource_label, row.stage)
            for key, row in states.items()} == {
        f"{VC}:host%3A1:{condition}": (VC, "host:1", "esx01", condition, "esx01（vc01）", None)
        for condition in ("time_skew", "ntp_no_servers", "mount_inaccessible")
    } | {f"{VC}:host-2:ntp_not_running": (VC, "host-2", "esx02", "ntp_not_running", "esx02（vc01）", None)}
    world.now += timedelta(minutes=10)
    fixed = {moid: {**host, "time": ON_TIME, "ntp": NTP_OK} for moid, host in hosts.items()}
    for _ in range(2):
        await world.sync(fixed)
        await world.mounts({moid: {"CANARY-a": REACHED} for moid in hosts})
        await world.evaluate(10)

    mails = await world.mails()
    fired, resolved = [dict(itertools.zip_longest(("subject", "body"), mail)) for mail in mails[:4]], mails[4:]
    assert sorted(mail["subject"] for mail in fired) == [
        *["[FIRING][warning] 状態 - esx01（vc01）"] * 3, "[FIRING][warning] 状態 - esx02（vc01）",
    ]
    bodies = "\n".join(mail["body"] for mail in fired)
    for expected in (
        "条件: ホストの時刻のずれ（time_skew）", "ホストの時刻が vCenter より 45.50 秒進んでいます（しきい値 30 秒）",
        "条件: NTP サーバーの設定なし（ntp_no_servers）", "条件: NTP サービスの停止（ntp_not_running）",
        "条件: 届かないマウント（mount_inaccessible）", "届かないデータストアが 2 件あります",
        "確かめた時刻: ",
    ):
        assert expected in bodies, expected
    assert len(resolved) == 4
    text_of_resolved = "\n".join(body for _, body in resolved)
    assert "ホストの時刻と vCenter の差は 0.50 秒です（しきい値 30 秒）" in text_of_resolved
    async with session_scope() as session:
        notifications = [row.notification for row in await session.scalars(select(AlertNotificationOutbox))]
    assert "CANARY" not in str(notifications)  # 鍵と vCenter の ID は、照合のために JSON に入る
    shown = "\n".join([text_ for mail in mails for text_ in mail] + [str(item["extra_context"]) for item in notifications])
    assert not [word for word in ("CANARY", str(VC), "host%3A1", "metric data") if word in shown]


@pytest.mark.parametrize(("condition", "note"), [
    ("time_skew", "しきい値に近く判定できない場合を含みます"),
    ("ntp_no_servers", "NTP の設定を読めない場合を含みます"),
    ("mount_inaccessible", "マウントの記録が 1 件も無い場合を含みます"),
])
async def test_stale_text_does_not_blame_the_sync(world: World, condition: str, note: str) -> None:
    await world.fire(condition)
    for _ in range(3):
        await world.observe(condition, "U")
        await world.evaluate(10)
    subject, body = (await world.mails())[-1]
    assert subject == "[STALE][warning] 状態 - esx01（vc01）"
    assert "Alert is STALE (30 分以上、状態を判定できていません" in body
    assert note in body and "metric data" not in body and "同期が止まりました" not in body


async def test_name_change_updates_the_row_without_a_notification(world: World) -> None:
    await world.fire()
    await world.sync({HOST: {"time": SKEWED, "name": "esx01-new"}})
    await world.evaluate(10)
    state = await world.state()
    assert (state.entity_name, state.resource_label) == ("esx01-new", "esx01-new（vc01）")
    assert await world.history() == ["firing"]


# --- 不明の扱い ---


async def test_restart_does_not_notify_stale_before_the_first_sync(world: World, monkeypatch) -> None:
    await world.fire()
    world.now += timedelta(hours=2)
    monkeypatch.setattr(
        "vcenter_event_assistant.services.alerting.alert_eval_entity_state._PROCESS_STARTED_AT", world.now,
    )
    await world.evaluate(1)
    await world.evaluate(28)
    assert (await world.state()).state == "firing" and await world.history() == ["firing"]
    await world.evaluate(10)  # 起動から 30 分たっても判定できない
    assert await world.history() == ["firing", "stale"]


async def test_value_from_before_a_long_stop_is_not_the_first_of_two_observations(world: World) -> None:
    await world.observe("time_skew", "M")
    await world.evaluate(60)
    assert await world.states() == {}
    await world.observe("time_skew", "M")
    await world.evaluate(10)
    assert (await world.state()).state == "pending"


@pytest.mark.parametrize("every", [2, 3])
@pytest.mark.parametrize("delay", [0, 12])
async def test_host_read_only_now_and_then_still_fires(world: World, every: int, delay: int) -> None:
    """時刻の読み取りは、時間切れなら残りのホストを次の回へ回す。読めた回が続けて該当なら、間が空いても発火する。

    ``delay`` は、読み始めから、保存されて評価に使われるまでの分。
    """
    for index in range(every + 1):
        world.now = world.start + timedelta(minutes=10 * index)
        await world.observe("time_skew", "U" if index % every else "M")
        await world.evaluate(delay)
    assert (await world.state()).state == "firing" and await world.history() == ["firing"]


async def test_each_condition_uses_the_interval_of_its_own_job(world: World) -> None:
    """同期だけを 1 時間ごとにすると、時刻は 3 時間、マウントは 30 分で ``stale`` になる。"""
    world.settings = world.settings.model_copy(update={"inventory_sync_interval_seconds": 3600})
    for _ in range(2):
        world.now += timedelta(minutes=10)
        await world.sync({HOST: {"time": SKEWED}})
        await world.mounts({HOST: {"ds": LOST}})
        await world.evaluate()
    seen_at, stale_after = world.now, {}
    assert {row.condition: row.state for row in (await world.states()).values()} == {
        "time_skew": "firing", "mount_inaccessible": "firing",
    }
    while len(stale_after) < 2 and world.now - seen_at < timedelta(hours=5):
        await world.evaluate(10)
        for row in (await world.states()).values():
            if row.state == "stale":
                stale_after.setdefault(row.condition, (world.now - seen_at) / timedelta(minutes=1))
    assert stale_after == {"mount_inaccessible": 30, "time_skew": 180}
    assert ["30 分以上" in body for _, body in (await world.mails())[-2:]] == [True, False]
    assert "180 分以上" in (await world.mails())[-1][1]


async def test_value_an_hour_old_is_still_judged_with_a_slow_sync(world: World) -> None:
    world.settings = world.settings.model_copy(update={"inventory_sync_interval_seconds": 3600})
    await world.observe("time_skew", "M")
    await world.evaluate(60)
    assert (await world.state()).state == "pending"


async def test_mount_job_stops_while_the_other_sync_runs(world: World) -> None:
    """マウントのジョブは記録の状態が ok のまま止まる。行の無いホストも、回復にしない。"""
    await world.fire("mount_inaccessible")
    await world.mounts({"host-2": {"ds": REACHED}})  # 行が 0 件になった観測が 1 回だけ
    await world.evaluate(10)
    assert (await world.state()).candidate_since is not None
    for _ in range(4):
        world.now += timedelta(minutes=10)
        await world.sync({HOST: {}, "host-2": {}})
        await world.evaluate()
    assert await world.history() == ["firing", "stale"]


# --- 届かないマウントの、行の無いホスト ---


async def test_removed_mount_resolves_when_the_vcenter_has_other_rows(world: World) -> None:
    await world.fire("mount_inaccessible")
    for _ in range(2):
        world.now += timedelta(minutes=10)
        await world.sync({HOST: {}, "host-2": {}})
        await world.mounts({"host-2": {"ds": REACHED}})
        await world.evaluate()
    assert await world.history() == ["firing", "resolved"]
    assert "届かないデータストアはありません" in (await world.mails())[-1][1]


async def test_no_rows_in_the_whole_vcenter_is_unknown(world: World) -> None:
    await world.fire("mount_inaccessible")
    await world.sync({"host-9": {}}, vc=VC_B)
    for _ in range(4):
        world.now += timedelta(minutes=10)
        await world.sync({HOST: {}, "host-2": {}})
        await world.mounts({})
        await world.mounts({"host-9": {"ds": REACHED}}, vc=VC_B)  # 別の vCenter の行は数えない
        await world.evaluate()
    assert await world.history() == ["firing", "stale"]


async def test_removed_host_is_closed_silently_even_if_the_mount_job_sees_it_first(world: World) -> None:
    """マウントのジョブ（300 秒）は、同期（600 秒）より先にホストが消えたことを知る。同期を待ち、回復を知らせない。"""
    await world.fire("mount_inaccessible")
    for _ in range(2):
        world.now += timedelta(minutes=10)
        await world.mounts({"host-2": {"ds": REACHED}})
        await world.evaluate()
    assert (await world.state()).state == "firing"
    await world.sync({"host-2": {}})
    await world.evaluate(10)
    assert (await world.state()).state == "resolved" and await world.history() == ["firing"]


async def test_removed_host_is_not_a_recovery_while_the_sync_keeps_failing(world: World) -> None:
    """失敗した同期も ``last_started_at`` を進める。その時刻では、ホストが残っていると確かめたことにならない。"""
    await world.fire("mount_inaccessible")
    for _ in range(4):
        world.now += timedelta(minutes=10)
        await world.fail_sync()
        await world.mounts({"host-2": {"ds": REACHED}})
        await world.evaluate()
        assert "resolved" not in await world.history()
    assert await world.history() == ["firing", "stale"]
    await world.sync({"host-2": {}})
    await world.evaluate(10)
    assert (await world.state()).state == "resolved" and await world.history() == ["firing", "stale"]


async def test_removed_host_waits_for_a_sync_slower_than_the_mount_job(world: World) -> None:
    """同期の間隔が長く、前の同期がまだ新しいとみなされる間に、マウントのジョブが 2 回続けて 0 件を見る。"""
    world.settings = world.settings.model_copy(update={"inventory_sync_interval_seconds": 3600})
    await world.fire("mount_inaccessible")
    for _ in range(4):
        world.now += timedelta(minutes=10)
        await world.mounts({"host-2": {"ds": REACHED}})
        await world.evaluate()
        assert (await world.state()).candidate_since is not None
    assert (await world.state()).state == "firing" and await world.history() == ["firing"]
    await world.sync({"host-2": {}})
    await world.evaluate(10)
    assert (await world.state()).state == "resolved" and await world.history() == ["firing"]


async def test_removed_mount_resolves_with_a_slow_sync(world: World) -> None:
    world.settings = world.settings.model_copy(update={"inventory_sync_interval_seconds": 3600})
    await world.fire("mount_inaccessible")
    for minutes in range(10, 130, 10):
        world.now += timedelta(minutes=10)
        if minutes % 60 == 0:
            await world.sync({HOST: {}, "host-2": {}})
        await world.mounts({"host-2": {"ds": REACHED}})
        await world.evaluate()
    assert await world.history() == ["firing", "resolved"]


async def _evaluate_while_saving(world: World, monkeypatch, before: int, save) -> None:
    """記録を読む ``before`` 番目の問い合わせの直前に、別の接続で次の回の保存を確定させて評価する。"""
    calls = 0

    class Interrupted:
        def __init__(self, session) -> None:
            self.session = session

        async def execute(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == before:
                await save()
            return await self.session.execute(*args, **kwargs)

    read = alert_eval_entity_state.read_host_conditions
    with monkeypatch.context() as patch:
        patch.setattr(
            alert_eval_entity_state, "read_host_conditions",
            lambda session, *args, **kwargs: read(Interrupted(session), *args, **kwargs),
        )
        await world.evaluate()
    assert calls >= before  # vc01 の、同期の記録・ホストの一覧・値の順に読む。どの間にも割り込む


@pytest.mark.parametrize("before", [1, 2, 3])
@pytest.mark.parametrize("closing", [False, True])
@pytest.mark.parametrize("condition", ["time_skew", "mount_inaccessible"])
async def test_carried_value_is_not_a_new_observation_when_a_save_lands_while_reading(
    world: World, monkeypatch, condition: str, closing: bool, before: int,
) -> None:
    """読む間に保存された回が、ほかのホストだけを読めていても、持ち越したホストの 2 回目の観測にはしない。"""
    await world.rule(config={"conditions": [condition]})

    async def save(reached: bool | None) -> None:
        if condition == "mount_inaccessible":
            await world.sync({HOST: {}, "host-2": {}})
            await world.read_mounts({"a": None if reached is None else {HOST: reached}, "b": {"host-2": True}})
        else:
            host = {} if reached is None else {"time": ON_TIME if reached else SKEWED}
            await world.sync({HOST: host, "host-2": {"time": ON_TIME}})

    for reached in (False, False, True) if closing else (False,):
        world.now += timedelta(minutes=10)
        await save(reached)
        await world.evaluate()
    before_state = await world.state()
    assert (before_state.state, before_state.candidate_since is not None) == ("firing" if closing else "pending", True)
    world.now += timedelta(minutes=10)
    await _evaluate_while_saving(world, monkeypatch, before, lambda: save(None))
    assert (await world.state()).state == before_state.state
    assert await world.history() == (["firing"] if closing else [])
    world.now += timedelta(minutes=10)
    await save(closing)
    await world.evaluate()
    assert await world.history() == (["firing", "resolved"] if closing else ["firing"])


@pytest.mark.parametrize("before", [1, 2, 3])
@pytest.mark.parametrize("condition", ["time_skew", "mount_inaccessible"])
async def test_one_observation_saved_while_reading_is_not_counted_twice(
    world: World, monkeypatch, condition: str, before: int,
) -> None:
    await world.rule(config={"conditions": [condition]})
    await world.observe(condition, "N")
    await world.evaluate(5)
    world.now += timedelta(minutes=10)
    await _evaluate_while_saving(world, monkeypatch, before, lambda: world.observe(condition, "M"))
    await world.evaluate(10)  # 新しい観測は無い
    assert await world.history() == []
    await world.observe(condition, "M")
    await world.evaluate(10)
    await world.observe(condition, "M")
    await world.evaluate(10)
    assert await world.history() == ["firing"]


async def _swap_vcenter(world: World, datastores: dict, *, times: int, **kwargs) -> None:
    """発火させてから、vCenter の入れ替わり（instance UUID の変化）の後の読み取りを ``times`` 回見せる。"""
    for instance, count, values in (("old", 2, {"a": {HOST: False, "host-2": True}}), ("new", times, datastores)):
        for _ in range(count):
            world.now += timedelta(minutes=10)
            await world.sync({HOST: {}, "host-2": {}})
            await world.read_mounts(values, instance=instance, **(kwargs if instance == "new" else {}))
            await world.evaluate(1)
        if instance == "old":
            assert await world.history() == ["firing"]


@pytest.mark.parametrize(("datastores", "disconnected"), [
    ({"a": None, "b": {"host-2": True}}, ()),  # ホストの行が 0 件
    ({"a": None, "b": {HOST: True, "host-2": True}}, ()),  # 読めたほかのマウントだけが、行になる
    ({"a": {HOST: False, "host-2": True}}, (HOST,)),  # 切断中のホストは、読めたことにならない
])
async def test_unread_mount_after_the_vcenter_was_replaced_is_not_a_recovery(
    world: World, datastores: dict, disconnected: tuple[str, ...],
) -> None:
    """記録をやり直した直後は、読めなかったマウントに持ち越す行が無い。"""
    await _swap_vcenter(world, datastores, times=4, disconnected=disconnected)
    assert await world.history() == ["firing", "stale"]
    assert (await world.state()).candidate_since is None
    world.now += timedelta(minutes=10)
    await world.sync({HOST: {}, "host-2": {}})
    await world.read_mounts({"a": {HOST: False, "host-2": True}}, instance="new")
    await world.evaluate()
    assert (await world.state()).state == "firing" and await world.history() == ["firing", "stale"]


async def test_mount_read_after_the_vcenter_was_replaced_resolves(world: World) -> None:
    await _swap_vcenter(world, {"a": {HOST: True, "host-2": True}}, times=2)
    assert await world.history() == ["firing", "resolved"]


async def test_warning_before_the_vcenter_was_replaced_does_not_block_the_recovery(world: World) -> None:
    """``mount_last_warning_at`` は成功しても残る。最後の読み取りの警告だけを疑う。"""
    world.now += timedelta(minutes=10)
    await world.read_mounts({"a": {HOST: True, "host-2": True}, "b": None}, instance="old")
    async with session_scope() as session:
        assert (await session.get(InventoryStorageSyncState, VC)).mount_last_warning_at is not None
    await _swap_vcenter(world, {"a": {HOST: True, "host-2": True}}, times=2)
    assert await world.history() == ["firing", "resolved"]


async def test_warning_does_not_hide_a_not_met_from_a_pending_row(world: World) -> None:
    """最初に成功した読み取りで ``pending`` になった行は、記録の始まり（読み終わり）より前に判定したように見える。"""
    lost, reached = {HOST: False, "host-2": True}, {HOST: True, "host-2": True}
    for datastores, state in (({"a": lost}, "pending"), ({"a": reached, "b": None}, "resolved"), ({"a": lost}, "pending")):
        world.now += timedelta(minutes=10)
        await world.sync({HOST: {}, "host-2": {}})
        await world.read_mounts(datastores)
        await world.evaluate(1)
        assert (await world.state()).state == state
    assert await world.history() == []


async def test_mount_counts_select_the_same_rows_as_the_judgement(world: World) -> None:
    """SQL の数え方が ``judge_mount_row`` と同じになる（真・偽・null の組み合わせの全部）。"""
    values = {
        f"host-{n}": {"mounted": mounted, "accessible": accessible}
        for n, (mounted, accessible) in enumerate(itertools.product((True, False, None), repeat=2))
    } | {"host-no-keys": {}}
    await world.sync({moid: {} for moid in values})
    await world.mounts({moid: {"ds": value} for moid, value in values.items()})
    await world.evaluate()
    assert {row.entity_moid for row in (await world.states()).values()} == {
        moid for moid, value in values.items() if judge_mount_row(value) is StateJudgement.MET
    } == {"host-1"}
    # 発火中の行に、それぞれの値を 1 回ずつ見せる。非該当なら candidate_since が入り、不明なら変わらない
    for moid, value in values.items():
        async with session_scope() as session:
            await session.execute(delete(AlertState))
        await world.rule()
        for shown in (LOST, LOST, value):
            world.now += timedelta(minutes=10)
            await world.sync({HOST: {}})
            await world.mounts({HOST: {"ds": shown, "other": {"mounted": False, "accessible": None}}})
            await world.evaluate()
        state = await world.state()
        assert (state.candidate_since is not None) is (judge_mount_row(value) is StateJudgement.NOT_MET), moid


async def test_one_unreadable_mount_is_not_a_recovery(world: World) -> None:
    await world.fire("mount_inaccessible")
    for _ in range(4):
        world.now += timedelta(minutes=10)
        await world.sync({HOST: {}})
        await world.mounts({HOST: {"CANARY-ds": CARRIED, "b": REACHED}})
        await world.evaluate()
    assert await world.history() == ["firing", "stale"] and (await world.state()).candidate_since is None


# --- 外れた行の始末 ---


async def _all_firing(world: World) -> None:
    for _ in range(2):
        world.now += timedelta(minutes=10)
        for vc in (VC, VC_B):
            await world.sync({HOST: {"time": SKEWED, "ntp": NTP_EMPTY}}, vc=vc)
            await world.mounts({HOST: {"ds": LOST}}, vc=vc)
        await world.evaluate()
    assert {row.state for row in (await world.states()).values()} == {"firing"}
    assert len(await world.states()) == 6


@pytest.mark.parametrize(("change", "closed"), [
    ("vcenter_disabled", {(VC, "time_skew"), (VC, "ntp_no_servers"), (VC, "mount_inaccessible")}),
    ("vcenter_deleted", {(VC, "time_skew"), (VC, "ntp_no_servers"), (VC, "mount_inaccessible")}),
    ("host_removed", {(VC, "time_skew"), (VC, "ntp_no_servers"), (VC, "mount_inaccessible")}),
    ("conditions", {(VC, "time_skew"), (VC_B, "time_skew"), (VC, "mount_inaccessible"), (VC_B, "mount_inaccessible")}),
    ("inventory_state_time_enabled", {(vc, c) for vc in (VC, VC_B) for c in ("time_skew", "ntp_no_servers")}),
    ("inventory_state_enabled", {(vc, c) for vc in (VC, VC_B) for c in ("time_skew", "ntp_no_servers")}),
    ("storage_mount_enabled", {(VC, "mount_inaccessible"), (VC_B, "mount_inaccessible")}),
    ("inventory_sync_enabled", {
        (vc, c) for vc in (VC, VC_B) for c in ("time_skew", "ntp_no_servers", "mount_inaccessible")
    }),
])
async def test_rows_out_of_scope_are_closed_silently(world: World, change: str, closed: set) -> None:
    await _all_firing(world)
    before = await world.history()
    if change == "host_removed":
        await world.sync({"host-2": {}})
    elif change == "conditions":
        await world.rule(config={"conditions": ["ntp_no_servers"]})
    elif change.startswith("vcenter"):
        async with session_scope() as session:
            if change == "vcenter_disabled":
                await session.execute(update(VCenter).where(VCenter.id == VC).values(is_enabled=False))
            else:
                await session.delete(await session.get(VCenter, VC))
    else:
        world.settings = world.settings.model_copy(update={change: False})
    # 記録が古く「不明」になる時刻でも、先に外れたことを見て、stale を知らせない
    assert (await world.evaluate(10))[1] == len(closed)
    rows = (await world.states()).values()
    assert {(row.vcenter_id, row.condition) for row in rows if row.state == "resolved"} == closed
    assert await world.history() == before
    assert all(row.open_targets == ["email"] for row in rows)


async def test_pending_and_stale_rows_are_closed_too_and_fire_again_when_enabled(world: World) -> None:
    await world.fire()
    await world.evaluate(30)
    await world.sync({HOST: {"time": SKEWED}, "host-2": {"time": SKEWED}})
    await world.rule(config={"conditions": ["ntp_no_servers"]})
    assert (await world.state()).state == "stale"
    await world.evaluate(10)
    assert (await world.state()).state == "resolved"
    await world.rule(config={"conditions": ["time_skew"]})
    await world.evaluate()
    assert {row.state for row in (await world.states()).values()} == {"pending"}
    await world.rule(config={"conditions": ["ntp_no_servers"]})
    assert await world.evaluate() == (0, 0)  # pending は知らせていないので、解消に数えない
    assert {row.state for row in (await world.states()).values()} == {"resolved"}
    await world.rule(config={"conditions": ["time_skew"]})
    for _ in range(2):
        await world.sync({HOST: {"time": SKEWED}, "host-2": {"time": SKEWED}})
        await world.evaluate(10)
    assert await world.history() == ["firing", "stale", "firing", "firing"]


async def test_rows_left_by_another_rule_type_are_closed(world: World) -> None:
    """読み込みで種類を変えたルールに残った行。種別ごとの ``event_score`` の行は対象の列を持たない。"""
    async with session_scope() as session:
        session.add(AlertState(rule_id=world.rule_id, state="firing", context_key="vim.event.X", fired_at=world.now))
    await world.observe("time_skew", "N")
    assert await world.evaluate() == (0, 1)
    assert (await world.state()).state == "resolved" and await world.history() == []


# --- 読み込みで種類を変えたルールに残る行（PR C1c） ---

ENTITY_SCORE = ("event_score", {"threshold": 60, "key_by": "entity"})
OTHER_TYPES = {
    "metric": ("metric_threshold", {"metric_key": "host.cpu.usage_pct", "threshold": 90}),
    "pattern": ("event_pattern", {}),
    "pattern-ids": ("event_pattern", {"pattern_ids": ["apd-timeout"]}),
    "pattern-shared": ("event_pattern", {"grouping": "shared"}),
    "score": ("event_score", {"threshold": 60}),
}


async def _import_rule(open_client, rule_type: str, config: dict) -> None:
    """設定の読み込み（上書き）でルールを変える。"""
    rule = {"name": "状態", "rule_type": rule_type, "is_enabled": True, "alert_level": "warning", "config": config}
    async with open_client("admin", username=uuid4().hex) as client:
        response = await client.post(
            "/api/alerts/rules/import",
            json={"rules": [rule], "overwrite_existing": True},
        )
    assert response.status_code == 200, response.text


async def _leave_rows(world: World, left: str) -> None:
    """評価を流して、対象を列に持つ行を残す。"""
    if left == "score-firing":
        await world.rule(rule_type=ENTITY_SCORE[0], config=ENTITY_SCORE[1])
        async with session_scope() as session:
            session.add_all([
                EventRecord(vcenter_id=VC, occurred_at=world.now, event_type="vim.event.X", message="m", vmware_key=key,
                            notable_score=80, entity_moid=moid, entity_name=None)
                for key, moid in enumerate((HOST, None), 1)
            ])
        assert await world.evaluate() == (2, 0)
    elif left == "state-pending":
        await world.observe("time_skew", "M")
        await world.evaluate()
    else:
        await world.fire()
        if left == "state-stale":
            await world.evaluate(30)
    assert {row.state for row in (await world.states()).values()} == {left.partition("-")[2]}


@pytest.mark.parametrize(("left", "target"), [
    *((left, target) for left in ("state-firing", "state-stale", "state-pending", "score-firing") for target in OTHER_TYPES),
    *((f"state-{state}", "score-entity") for state in ("firing", "stale", "pending")),
    ("score-firing", "state"),
])
async def test_rows_with_a_target_are_closed_when_the_rule_type_changes(
    world: World, open_client, left: str, target: str,
) -> None:
    await _leave_rows(world, left)
    before, mails = await world.states(), await world.mails()
    types = OTHER_TYPES | {"score-entity": ENTITY_SCORE, "state": ("entity_state", {"conditions": ["time_skew"]})}
    await _import_rule(open_client, *types[target])

    _, resolutions = await world.evaluate()
    rows = {key: row for key, row in (await world.states()).items() if key in before}
    # 種別ごとの event_score では、窓の中のイベントが新しい鍵で発火する。元の鍵の知らせだけを見る
    new_mails = [mail for mail in (await world.mails())[len(mails):] if any(key in mail[1] for key in before)]
    assert ({row.state for row in rows.values()}, new_mails) == ({"resolved"}, [])
    assert resolutions == (0 if left == "state-pending" else len(before))
    # 発火を知らせたメールには開いたまま。履歴の行は作らない
    assert {key: row.open_targets for key, row in rows.items()} == {key: row.open_targets for key, row in before.items()}
    assert {key: row.notify_seq for key, row in rows.items()} == {key: row.notify_seq + 1 for key, row in before.items()}
    async with session_scope() as session:
        history = await session.scalars(select(AlertHistory).where(AlertHistory.context_key.in_(before)))
        assert len(history.all()) == (0 if left == "state-pending" else len(mails))
        # まとめるルールが、閉じた行を障害パターンの単位として読まない
        assert (await session.scalars(select(AlertEventPatternUnit))).all() == []

    assert (await world.evaluate())[1] == 0
    again = await world.states()
    assert {key: again[key].notify_seq for key in rows} == {key: row.notify_seq for key, row in rows.items()}


async def test_pending_left_behind_does_not_fire_on_the_first_observation(world: World, open_client) -> None:
    """別の種類にして戻したルールは、前の 1 回目の観測を数えない。"""
    await _leave_rows(world, "state-pending")
    await _import_rule(open_client, *OTHER_TYPES["pattern-ids"])
    await world.evaluate(10)
    await _import_rule(open_client, "entity_state", {"conditions": ["time_skew"]})
    await world.observe("time_skew", "M")
    assert await world.evaluate(10) == (0, 0)
    assert (await world.state()).state == "pending"


async def _event(world: World, kind: str, key: int) -> None:
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=VC, occurred_at=world.now, event_type=kind, message="Device naa.1", vmware_key=key,
            notable_score=80, entity_type="HostSystem", entity_moid=HOST, entity_name="esx01",
            entities=[EventEntity(vcenter_id=VC, role="host", position=0, is_primary=True, entity_type="HostSystem",
                                  entity_moid=HOST, entity_name="esx01")],
        ))


async def _sample(world: World, moid: str, value: float) -> None:
    async with session_scope() as session:
        session.add(MetricSample(
            vcenter_id=VC, sampled_at=world.now, entity_type="HostSystem", entity_moid=moid, entity_name="esx01",
            metric_key="host.cpu.usage_pct", value=value,
        ))


@pytest.mark.parametrize("target", ["pattern", "pattern-shared", "metric"])
async def test_closed_row_reused_by_the_new_type_keeps_firing(world: World, open_client, target: str) -> None:
    """対象ごとの行と鍵が同じ文字列になっても、次の評価は、残った行と取り違えて閉じない。"""
    world.now -= timedelta(minutes=9)  # 障害パターンとメトリクスは実際の時計で範囲を切る
    await world.rule(rule_type=ENTITY_SCORE[0], config=ENTITY_SCORE[1])
    await _event(world, "apd-timeout", 1)  # 組み込みのパターンの ID と同じ種別
    assert await world.evaluate() == (1, 0)
    await _import_rule(open_client, *OTHER_TYPES[target])
    world.now += timedelta(minutes=1)
    if target == "metric":
        await _sample(world, f"{HOST}:apd-timeout", 95)  # プラグインの「ホスト:インスタンス」の形
    else:
        await _event(world, "esx.problem.storage.apd.start", 2)
        world.now += timedelta(minutes=3)
        await _event(world, "esx.problem.storage.apd.timeout", 3)

    assert await world.evaluate() == (1, 1)
    row = (await world.states())[f"{VC}:{HOST}:apd-timeout"]
    assert row.state == "firing"
    columns = ("vcenter_id", "entity_moid", "entity_name", "condition", "stage", "resource_label")
    assert [getattr(row, name) for name in columns] == [None] * len(columns)
    assert row.open_targets == ["email"]  # 発火を知らせた先は、種類が変わっても消さない（PR E3a）
    async with session_scope() as session:
        last = (await session.scalars(select(AlertHistory).order_by(AlertHistory.id.desc()).limit(1))).one()
        assert (last.state, last.vcenter_id, last.condition) == ("firing", None, None)
    assert await world.evaluate() == (0, 0)
    assert (await world.states())[row.context_key].state == "firing"


async def test_row_reused_by_entity_scores_gets_the_target(world: World, open_client) -> None:
    """逆向き。障害パターンの行を使い直しても、次の評価で対象の無い行として閉じない。"""
    async with session_scope() as session:
        session.add(AlertState(
            rule_id=world.rule_id, state="firing", context_key=f"{VC}:{HOST}:apd-timeout",
            fired_at=world.now - timedelta(minutes=5),
        ))
    await _event(world, "apd-timeout", 1)
    await _import_rule(open_client, *ENTITY_SCORE)
    assert await world.evaluate() == (1, 1)
    assert await world.evaluate() == (0, 0)
    row = await world.state()
    assert (row.state, row.vcenter_id, row.entity_moid, row.condition) == ("firing", VC, HOST, "apd-timeout")


@pytest.mark.parametrize("target", ["score", "pattern-shared"])
async def test_metric_row_left_firing_can_be_resolved_from_the_history(world: World, open_client, target: str) -> None:
    """利用者ガイドの案内。メトリクスから変えて残ったアラートは、変えた後に通知履歴の「解消」で閉じる。"""
    await world.rule(rule_type=OTHER_TYPES["metric"][0], config=OTHER_TYPES["metric"][1])
    await _sample(world, HOST, 95)
    assert await world.evaluate() == (1, 0)
    body = {"rule_id": world.rule_id, "context_key": f"{VC}:{HOST}"}

    async with open_client("operator", username=uuid4().hex) as client:
        assert (await client.post("/api/alerts/states/resolve", json=body)).status_code == 400  # 変える前はできない
        await _import_rule(open_client, *OTHER_TYPES[target])
        await world.evaluate()
        assert (await world.state()).state == "firing"
        [item] = (await client.get("/api/alerts/history")).json()["items"]
        assert (item["can_resolve"], item["context_key"]) == (True, body["context_key"])
        assert (await client.post("/api/alerts/states/resolve", json=body)).status_code == 204
    assert (await world.state()).state == "resolved"
    await world.evaluate()
    assert (await world.state()).state == "resolved" and await world.history() == ["firing", "resolved"]


@pytest.mark.parametrize("target", ["state", "score-entity"])
async def test_rows_without_a_target_are_closed_when_the_rule_type_changes(world: World, open_client, target: str) -> None:
    """逆向き。メトリクス・障害パターン・種別ごとの ``event_score`` の行は、対象の列を持たない。"""
    keys = {"vim.event.X": "firing", f"{VC}:{HOST}": "stale", f"{VC}:host-2": "firing", f"{VC}:{HOST}:apd": "firing"}
    async with session_scope() as session:
        session.add_all([
            AlertState(rule_id=world.rule_id, state=state, context_key=key, fired_at=world.now) for key, state in keys.items()
        ])
    types = {"score-entity": ENTITY_SCORE, "state": ("entity_state", {"conditions": ["time_skew"]})}
    await _import_rule(open_client, *types[target])
    assert await world.evaluate() == (0, 4)
    assert {row.state for row in (await world.states()).values()} == {"resolved"} and await world.history() == []


@pytest.mark.parametrize("target", OTHER_TYPES)
async def test_rules_without_target_rows_read_the_rows_once_and_write_nothing(world: World, target: str) -> None:
    """今の種類だけの環境では、始末のための問い合わせも書き込みも増えない。"""
    rule_type, config = OTHER_TYPES[target]
    await world.rule(rule_type=rule_type, config=config)
    # どの種類も自分から変えない、解消済みの行
    async with session_scope() as session:
        session.add(AlertState(rule_id=world.rule_id, state="resolved", context_key=f"{VC}:{HOST}", fired_at=world.now))
    statements: list[str] = []
    engine = db._session_factory.kw["bind"].sync_engine

    def record(conn, cursor, statement, *_) -> None:
        statements.append(statement)

    sql_event.listen(engine, "before_cursor_execute", record)
    try:
        assert await world.evaluate() == (0, 0)
    finally:
        sql_event.remove(engine, "before_cursor_execute", record)
    assert sum("FROM alert_states" in statement for statement in statements) == 1
    assert not any(statement.lstrip().startswith(("UPDATE", "INSERT", "DELETE")) for statement in statements)


async def test_removed_host_with_leftover_rows_does_not_become_pending(world: World) -> None:
    await world.sync({HOST: {"time": SKEWED}})
    world.now += timedelta(minutes=1)
    await world.sync({"host-2": {}}, states=False)  # 関係の同期は成功し、状態の保存だけが失敗した
    await world.evaluate()
    assert await world.states() == {}


# --- 評価の間隔 ---


async def test_interval_survives_a_new_evaluator_and_a_failed_run(world: World, monkeypatch) -> None:
    await world.observe("time_skew", "M")
    await world.evaluate()
    await world.evaluate(5)
    await world.observe("time_skew", "M")
    await world.evaluate(4)  # 前の評価から 9 分。評価器は毎回作り直している
    assert (await world.state()).state == "pending"

    original = AlertEvaluator._enqueue_notification

    async def fail(*_args) -> None:
        raise RuntimeError("DB の失敗")

    monkeypatch.setattr(AlertEvaluator, "_enqueue_notification", fail)
    assert await world.evaluate(1) == (0, 0)
    assert (await world.state()).state == "pending"  # 丸ごと戻る
    monkeypatch.setattr(AlertEvaluator, "_enqueue_notification", original)
    assert await world.evaluate(1) == (1, 0)  # 失敗した回は時刻を進めないので、1 分後にやり直す


async def test_new_revision_and_a_clock_set_back_do_not_wait(world: World) -> None:
    await world.observe("time_skew", "M")
    await world.evaluate()
    await world.rule(name="状態 2")
    await world.evaluate(1)
    assert (await world.state()).state == "pending"  # 版が変わっても、同じ観測では発火しない
    await world.observe("time_skew", "M")
    await world.rule(name="状態 3")
    assert await world.evaluate(1) == (1, 0)
    world.now -= timedelta(hours=3)
    async with session_scope() as session:
        await session.execute(update(VCenter).where(VCenter.id == VC).values(is_enabled=False))
    assert await world.evaluate() == (0, 1)


# --- 通知の規則（2.6） ---


async def test_firings_are_limited_and_unnotified_rows_close_without_a_mail(world: World) -> None:
    hosts = {f"host-{n:03}": {"time": SKEWED, "name": f"esx{n:03}"} for n in range(100)}
    for _ in range(2):
        await world.sync(hosts)
        result = await world.evaluate(10)
    assert result == (FIRING_LIMIT, 0)
    history = await world.history()
    assert (history.count("firing"), history.count("firing:rate_limit")) == (20, 80)
    assert "ほかに 80 件が発火しています" in (await world.mails())[-1][1]
    await world.sync(hosts)
    assert await world.evaluate(10) == (0, 0)  # 省いた対象は、次の評価でも送らない（発火のままなので機会が無い）
    for _ in range(2):
        await world.sync({moid: {**host, "time": ON_TIME} for moid, host in hosts.items()})
        result = await world.evaluate(10)
    assert result == (0, 100)
    history = await world.history()
    assert (history.count("resolved"), history.count("resolved:not_opened")) == (20, 80)


async def test_manual_resolve_is_rejected(world: World) -> None:
    await world.fire()
    with pytest.raises(ValueError):
        await AlertEvaluator(world.settings).resolve_event_alert_manually(world.rule_id, (await world.state()).context_key)


async def test_summary_log_has_counts_and_no_names(world: World, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="vcenter_event_assistant"):
        await world.fire()
    [line] = [record.getMessage() for record in caplog.records if "entity state alerts evaluated" in record.getMessage()][-1:]
    assert "firings=1" in line and "elapsed_ms=" in line and "esx01" not in line


async def test_stored_conditions_this_version_cannot_judge_are_ignored(world: World) -> None:
    await world.rule(config={"conditions": ["future_condition", "time_skew", 1]})
    await world.fire()
    await world.rule(config={"conditions": "time_skew"})
    assert await world.evaluate(10) == (0, 1)
