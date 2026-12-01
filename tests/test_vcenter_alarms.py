"""Current alarm persistence, fencing and viewer endpoints."""

import base64
import asyncio
import os
import uuid
from datetime import timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.alarms import (
    AlarmObservation,
    AlarmSnapshotError,
    CollectionResult,
    TaskObservation,
)
from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import (
    VCenter,
    VCenterAlarmInterval,
    VCenterAlarmSnapshot,
    VCenterTaskSnapshot,
)
from vcenter_event_assistant.main import create_app
from vcenter_event_assistant.services import alarms
from vcenter_event_assistant.services.alarms import (
    claim_alarm_read,
    invalidate_snapshot,
    store_alarm_result,
)
from vcenter_event_assistant.settings import get_settings


@pytest.fixture(params=["sqlite", "postgres"])
async def alarm_factory(request, tmp_path):
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a test DB")
        schema = f"alarms_{uuid.uuid4().hex}"
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        engine = create_async_engine(
            url, connect_args={"server_settings": {"search_path": schema}}
        )
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'alarms.db'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        if request.param == "postgres":
            async with admin.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            await admin.dispose()


@pytest.fixture
async def alarms_client(alarm_factory, open_client):
    app = create_app()
    settings = get_settings().model_copy(
        update={"auth_enabled": False, "scheduler_enabled": True}
    )

    async def session():
        async with alarm_factory.begin() as db:
            yield db

    app.dependency_overrides[get_session] = session
    app.dependency_overrides[get_app_settings] = lambda: settings
    async with open_client(None, app=app) as client:
        yield client, settings


async def center(factory, name):
    async with factory.begin() as db:
        vcenter = VCenter(
            name=name, host="vc.example", username="reader", password="password"
        )
        db.add(vcenter)
        await db.flush()
        return vcenter.id


def item(key, at, severity="red", moid="vm-1"):
    return {
        "alarm_key": str(key),
        "alarm_name": None,
        "alarm_moid": "alarm-1",
        "entity_name": "VM",
        "entity_moid": moid,
        "entity_type": "VirtualMachine",
        "severity": severity,
        "triggered_at": at.isoformat(),
        "acknowledged": False,
    }


async def claim(factory, vcenter_id, at):
    attempt_id = uuid.uuid4()
    async with factory.begin() as db:
        result = await claim_alarm_read(db, vcenter_id, attempt_id, at)
    return (attempt_id, result[1]) if result else None


async def store(factory, vcenter_id, ticket, at, items, *, failed_instance=None):
    async with factory.begin() as db:
        observation = (
            AlarmObservation("vc-instance", items) if items is not None else None
        )
        await store_alarm_result(
            db, vcenter_id, *ticket, observation, at, failed_instance=failed_instance
        )


async def test_vcenter_alarm_lifecycle(alarm_factory, alarms_client):
    client, settings = alarms_client
    at = utcnow()
    first = await center(alarm_factory, "first")
    second = await center(alarm_factory, "second")
    ticket = await claim(alarm_factory, first, at)
    await store(alarm_factory, first, ticket, at, [item(1, at), item(2, at, "yellow")])
    summary = (await client.get("/api/alarms/summary")).json()
    assert (summary["status"], summary["red_count"], summary["yellow_count"]) == (
        "partial",
        1,
        1,
    )
    assert summary["vcenters"][1]["status"] == "pending"

    await store(alarm_factory, first, ticket, at + timedelta(seconds=1), None)
    summary = (await client.get("/api/alarms/summary")).json()
    assert (summary["status"], summary["red_count"]) == ("unavailable", 0)
    previous = (
        await client.get("/api/alarms/active", params={"vcenter_id": str(first)})
    ).json()
    assert previous["vcenters"][0]["status"] == "failed"
    assert len(previous["items"]) == 2

    # An explicit empty observation is authoritative and clears the previous rows.
    await store(alarm_factory, first, ticket, at + timedelta(seconds=2), [])
    older = at - timedelta(minutes=5)
    older_ticket = await claim(alarm_factory, second, older)
    await store(alarm_factory, second, older_ticket, older, [item(1, older)])
    summary = (await client.get("/api/alarms/summary")).json()
    assert (summary["status"], summary["red_count"], summary["yellow_count"]) == (
        "partial",
        0,
        0,
    )
    assert [row["status"] for row in summary["vcenters"]] == ["ready", "stale"]
    active = (await client.get("/api/alarms/active")).json()
    assert [row["vcenter_id"] for row in active["items"]] == [str(second)]
    settings.alarms_enabled = False
    assert (await client.get("/api/alarms/summary")).json()["status"] == "disabled"
    assert (await client.get("/api/alarms/active")).json()["items"] == []


async def test_vcenter_alarm_cursor_and_direct_scope(alarm_factory, alarms_client):
    client, _ = alarms_client
    at = utcnow()
    vcenter_id = await center(alarm_factory, "paging")
    ticket = await claim(alarm_factory, vcenter_id, at)
    alarms = [item(f"{i:03}", at) for i in range(52)] + [
        item("z", at, "yellow", "vm-2")
    ]
    await store(alarm_factory, vcenter_id, ticket, at, alarms)
    params = {"vcenter_id": str(vcenter_id), "entity_moid": "vm-1"}
    page = (await client.get("/api/alarms/active", params=params)).json()
    assert [row["alarm_key"] for row in page["items"]] == [f"{i:03}" for i in range(50)]
    assert page["vcenters"][0]["red_count"] == 52
    params["cursor"] = page["next_cursor"]
    # A new poll with identical content leaves the cursor valid.
    await store(
        alarm_factory,
        vcenter_id,
        ticket,
        at + timedelta(milliseconds=10),
        list(reversed(alarms)),
    )
    page = (await client.get("/api/alarms/active", params=params)).json()
    assert [row["alarm_key"] for row in page["items"]] == ["050", "051"]
    assert page["next_cursor"] is None
    await store(alarm_factory, vcenter_id, ticket, at + timedelta(seconds=1), None)
    assert (await client.get("/api/alarms/active", params=params)).status_code == 409


async def test_vcenter_alarm_concurrent_claim_and_settings_fence(
    alarm_factory, alarms_client
):
    client, _ = alarms_client
    at = utcnow()
    first = await center(alarm_factory, "first")
    second = await center(alarm_factory, "second")
    third = await center(alarm_factory, "third")
    claims = await asyncio.gather(
        claim(alarm_factory, first, at), claim(alarm_factory, first, at)
    )
    assert sum(value is not None for value in claims) == 1
    ticket = next(value for value in claims if value is not None)
    await store(alarm_factory, first, ticket, at, [item(1, at)])
    assert await claim(alarm_factory, second, at) is not None
    assert await claim(alarm_factory, third, at) is None

    result = await client.patch(
        f"/api/vcenters/{first}", json={"username": "another-reader"}
    )
    assert result.status_code == 200, result.text
    await store(alarm_factory, first, ticket, at + timedelta(seconds=1), [item(2, at)])
    async with alarm_factory() as db:
        snapshot = await db.get(VCenterAlarmSnapshot, first)
        assert snapshot.last_success_at is None and snapshot.items == []
    fresh = await claim(alarm_factory, first, at + timedelta(seconds=61))
    await store(alarm_factory, first, fresh, at + timedelta(seconds=61), [item(3, at)])
    await store(alarm_factory, first, ticket, at + timedelta(seconds=62), [item(4, at)])
    await store(
        alarm_factory,
        first,
        fresh,
        at + timedelta(seconds=63),
        None,
        failed_instance="new-instance",
    )
    async with alarm_factory() as db:
        snapshot = await db.get(VCenterAlarmSnapshot, first)
        assert snapshot.last_success_at is None and snapshot.items == []
        assert snapshot.instance_uuid == "new-instance"


async def test_vcenter_alarm_routes_require_viewer(anon_client, viewer_client):
    for path in ("summary", "active"):
        url = f"/api/alarms/{path}"
        assert (await anon_client.get(url)).status_code == 401
        assert (await viewer_client.get(url)).status_code == 200


async def test_vcenter_alarm_poller_releases_slot_after_deadline(
    alarm_factory, alarms_client, monkeypatch
):
    client, settings = alarms_client
    slow = await center(alarm_factory, "slow")
    await center(alarm_factory, "fast-one")
    await center(alarm_factory, "fast-two")
    calls = []

    async def read(vcenter, _settings, *, timeout, **_kwargs):
        calls.append(vcenter.id)
        if vcenter.id == slow:
            await asyncio.sleep(timeout)
            raise TimeoutError
        return CollectionResult(
            alarms=AlarmObservation("vc-instance", [item(1, utcnow())])
        )

    monkeypatch.setattr(
        alarms, "session_scope", lambda _settings: alarm_factory.begin()
    )
    monkeypatch.setattr(alarms, "read_alarms_with_deadline", read)
    monkeypatch.setattr(alarms, "_TIMEOUT_SECONDS", 0.05)
    poller = alarms.AlarmPoller(settings)

    async def wait_for_observations():
        while True:
            result = (await client.get("/api/alarms/summary")).json()
            if {row["status"] for row in result["vcenters"]} == {"failed", "ready"}:
                return result
            await asyncio.sleep(0.01)

    try:
        await poller.poll()
        result = await asyncio.wait_for(wait_for_observations(), timeout=5)
        assert result["red_count"] == 2
        await asyncio.wait_for(asyncio.gather(*poller._tasks.values()), timeout=5)
        page = (
            await client.get("/api/alarms/active", params={"vcenter_id": str(slow)})
        ).json()
        assert page["items"] == [] and page["vcenters"][0]["status"] == "failed"
        assert calls.count(slow) == 1
    finally:
        await poller.shutdown()


# ---- 区間（vcenter_alarm_intervals） ----

T0 = utcnow().replace(microsecond=0) - timedelta(hours=2)


def minutes(n):
    return T0 + timedelta(minutes=n)


async def poll(factory, vcenter_id, at, items, *, instance="vc-instance"):
    """claim してから store する 1 回の取得。items が None なら失敗。"""
    ticket = await claim(factory, vcenter_id, at)
    assert ticket is not None
    async with factory.begin() as db:
        observation = AlarmObservation(instance, items) if items is not None else None
        await store_alarm_result(
            db, vcenter_id, *ticket, observation, at, failed_instance=None
        )
    async with factory.begin() as db:
        await db.execute(
            text(
                "UPDATE vcenter_alarm_snapshots SET attempt_id = NULL, lease_until = NULL"
            )
        )


async def intervals(factory, vcenter_id=None):
    async with factory.begin() as db:
        query = select(VCenterAlarmInterval).order_by(
            VCenterAlarmInterval.first_seen_at, VCenterAlarmInterval.alarm_key
        )
        if vcenter_id is not None:
            query = query.where(VCenterAlarmInterval.vcenter_id == vcenter_id)
        rows = (await db.scalars(query)).all()
    for row in rows:
        for name in (
            "triggered_at",
            "last_triggered_at",
            "first_seen_at",
            "last_seen_at",
            "ended_at",
        ):
            value = getattr(row, name)
            if value is not None and value.tzinfo is None:
                setattr(row, name, value.replace(tzinfo=timezone.utc))
    return rows


async def invalidate(factory, vcenter_id):
    async with factory.begin() as db:
        await invalidate_snapshot(db, vcenter_id)


async def test_vcenter_alarm_interval_opens_continues_and_clears(alarm_factory):
    vc = await center(alarm_factory, "iv")
    trig = minutes(-30)
    await poll(alarm_factory, vc, minutes(0), [item(1, trig)])
    (row,) = await intervals(alarm_factory)
    assert (row.triggered_at, row.last_triggered_at) == (trig, trig)
    assert (row.first_seen_at, row.last_seen_at) == (minutes(0), minutes(0))
    assert (row.ended_at, row.end_reason, row.gap_count) == (None, None, 0)
    assert (row.max_severity, row.last_severity, row.acknowledged) == (
        "red",
        "red",
        False,
    )
    assert row.entity_name == "VM" and row.alarm_name == ""
    # 取得の失敗は区間に触れない。その後に成功してもアラームが残れば区間が続く。
    await poll(alarm_factory, vc, minutes(2), None)
    (row,) = await intervals(alarm_factory)
    assert row.last_seen_at == minutes(0) and row.ended_at is None
    await poll(alarm_factory, vc, minutes(10), [item(1, trig)])
    (row,) = await intervals(alarm_factory)
    assert row.last_seen_at == minutes(10) and row.ended_at is None
    # 消えると、今回の取得時刻で cleared になる。
    await poll(alarm_factory, vc, minutes(12), [])
    (row,) = await intervals(alarm_factory)
    assert (row.ended_at, row.end_reason) == (minutes(12), "cleared")
    assert row.last_seen_at == minutes(10)


@pytest.mark.parametrize(
    ("severities", "expected_max"),
    [(["yellow", "red", "yellow"], "red"), (["red", "yellow"], "red")],
)
async def test_vcenter_alarm_interval_severity_change_keeps_one_interval(
    alarm_factory, severities, expected_max
):
    vc = await center(alarm_factory, "sev")
    first = minutes(-30)
    times = [first]
    for i, severity in enumerate(severities):
        trig = first if i == 0 else minutes(i)
        times.append(trig)
        await poll(alarm_factory, vc, minutes(i), [item(1, trig, severity)])
    (row,) = await intervals(alarm_factory)
    assert row.ended_at is None
    assert row.triggered_at == first
    assert row.last_triggered_at == minutes(len(severities) - 1)
    assert row.max_severity == expected_max
    assert row.last_severity == severities[-1]
    assert row.first_seen_at == minutes(0)
    assert row.last_seen_at == minutes(len(severities) - 1)


async def test_vcenter_alarm_interval_reappearing_with_new_state_time_is_a_new_interval(
    alarm_factory,
):
    vc = await center(alarm_factory, "again")
    await poll(alarm_factory, vc, minutes(0), [item(1, minutes(-5))])
    await poll(alarm_factory, vc, minutes(2), [])
    await poll(alarm_factory, vc, minutes(4), [item(1, minutes(3))])
    old, new = await intervals(alarm_factory)
    assert (old.end_reason, old.ended_at) == ("cleared", minutes(2))
    assert new.ended_at is None and new.triggered_at == minutes(3)
    assert (old.gap_count, new.gap_count) == (0, 0)


async def test_vcenter_alarm_interval_invalidate_closes_as_unknown_and_same_state_time_reopens(
    alarm_factory,
):
    vc = await center(alarm_factory, "inv")
    trig = minutes(-5)
    await poll(alarm_factory, vc, minutes(0), [item(1, trig)])
    await poll(alarm_factory, vc, minutes(2), [item(1, trig), item(2, trig, "yellow")])
    await invalidate(alarm_factory, vc)
    first, second = await intervals(alarm_factory)
    for row in (first, second):
        assert row.end_reason == "unknown"
        assert row.ended_at == row.last_seen_at == minutes(2)
    # 同じ state.time で再取得すると、同じ行が開き直る。
    await poll(alarm_factory, vc, minutes(4), [item(1, trig), item(2, trig, "yellow")])
    rows = await intervals(alarm_factory)
    assert len(rows) == 2
    assert {r.id for r in rows} == {first.id, second.id}
    for row in rows:
        assert (row.ended_at, row.end_reason, row.gap_count) == (None, None, 1)
        assert row.last_seen_at == minutes(4)
        assert row.triggered_at == trig
    assert (first.first_seen_at, second.first_seen_at) == (minutes(0), minutes(2))
    assert [r.first_seen_at for r in rows] == [minutes(0), minutes(2)]


async def test_vcenter_alarm_interval_cleared_interval_reopens_when_same_state_time_returns(
    alarm_factory,
):
    vc = await center(alarm_factory, "blip")
    trig = minutes(-5)
    await poll(alarm_factory, vc, minutes(0), [item(1, trig, "yellow")])
    await poll(alarm_factory, vc, minutes(2), [])
    await poll(alarm_factory, vc, minutes(4), [item(1, trig, "red")])
    (row,) = await intervals(alarm_factory)
    assert (row.ended_at, row.end_reason, row.gap_count) == (None, None, 1)
    assert (row.max_severity, row.last_severity) == ("red", "red")
    assert row.last_seen_at == minutes(4)


async def test_vcenter_alarm_interval_new_instance_closes_old_interval_without_index_conflict(
    alarm_factory,
):
    vc = await center(alarm_factory, "swap")
    trig = minutes(-5)
    await poll(alarm_factory, vc, minutes(0), [item(1, trig)], instance="old")
    await poll(alarm_factory, vc, minutes(2), [item(1, trig)], instance="new")
    old, new = await intervals(alarm_factory)
    assert old.instance_uuid == "old"
    assert (old.end_reason, old.ended_at) == ("unknown", minutes(0))
    assert new.instance_uuid == "new" and new.ended_at is None
    assert new.alarm_key == old.alarm_key and new.gap_count == 0


async def test_vcenter_alarm_interval_lost_lease_does_not_touch_intervals(
    alarm_factory,
):
    vc = await center(alarm_factory, "lease")
    await poll(alarm_factory, vc, minutes(0), [item(1, minutes(-5))])
    ticket = await claim(alarm_factory, vc, minutes(2))
    attempt_id, generation = ticket
    observation = AlarmObservation("vc-instance", [])
    for bad in ((uuid.uuid4(), generation), (attempt_id, generation + 1)):
        async with alarm_factory.begin() as db:
            await store_alarm_result(
                db, vc, *bad, observation, minutes(2) + timedelta(seconds=10)
            )
    # リースの期限切れ
    async with alarm_factory.begin() as db:
        await store_alarm_result(
            db, vc, attempt_id, generation, observation, minutes(2) + timedelta(hours=1)
        )
    (row,) = await intervals(alarm_factory)
    assert row.ended_at is None and row.last_seen_at == minutes(0)
    # 正しいリースなら閉じる。
    async with alarm_factory.begin() as db:
        await store_alarm_result(
            db,
            vc,
            attempt_id,
            generation,
            observation,
            minutes(2) + timedelta(seconds=30),
        )
    (row,) = await intervals(alarm_factory)
    assert row.end_reason == "cleared"
    assert row.ended_at == minutes(2) + timedelta(seconds=30)


async def test_vcenter_alarm_interval_failure_with_changed_instance_leaves_intervals_open(
    alarm_factory,
):
    vc = await center(alarm_factory, "failinst")
    await poll(alarm_factory, vc, minutes(0), [item(1, minutes(-5))], instance="old")
    ticket = await claim(alarm_factory, vc, minutes(2))
    async with alarm_factory.begin() as db:
        await store_alarm_result(
            db, vc, *ticket, None, minutes(2), failed_instance="new"
        )
    (row,) = await intervals(alarm_factory)
    assert row.ended_at is None and row.instance_uuid == "old"


async def test_vcenter_alarm_interval_purge_old_alarm_intervals_keeps_open_and_recent(
    alarm_factory,
):
    from vcenter_event_assistant.services.ingestion import purge_old_alarm_intervals
    from vcenter_event_assistant.settings import Settings

    vc = await center(alarm_factory, "purge")
    now = utcnow()
    long_ago = now - timedelta(days=100)

    def row(key, ended):
        return VCenterAlarmInterval(
            vcenter_id=vc,
            instance_uuid="vc-instance",
            alarm_key=key,
            alarm_moid="alarm-1",
            alarm_name="",
            entity_moid="vm-1",
            entity_type="VirtualMachine",
            entity_name="",
            triggered_at=long_ago,
            last_triggered_at=long_ago,
            first_seen_at=long_ago,
            last_seen_at=long_ago,
            ended_at=ended,
            end_reason=None if ended is None else "cleared",
            gap_count=0,
            max_severity="red",
            last_severity="red",
        )

    async with alarm_factory.begin() as db:
        db.add_all(
            [
                row("open", None),
                row("old", now - timedelta(days=91)),
                row("recent", now - timedelta(days=89)),
            ]
        )
    async with alarm_factory.begin() as db:
        removed = await purge_old_alarm_intervals(
            db, settings=Settings(alarm_history_retention_days=90)
        )
    assert removed == 1
    assert {r.alarm_key for r in await intervals(alarm_factory)} == {"open", "recent"}
    async with alarm_factory.begin() as db:
        removed = await purge_old_alarm_intervals(
            db, settings=Settings(alarm_history_retention_days=0)
        )
    assert removed == 0


async def test_vcenter_alarm_interval_only_latest_closed_interval_is_a_reopen_candidate(
    alarm_factory,
):
    vc = await center(alarm_factory, "latest")
    first, second = minutes(-20), minutes(-10)
    await poll(alarm_factory, vc, minutes(0), [item(1, first)])
    await poll(alarm_factory, vc, minutes(2), [])
    await poll(alarm_factory, vc, minutes(4), [item(1, second)])
    await poll(alarm_factory, vc, minutes(6), [])
    # 古い方の state.time で現れても、最も新しい閉じた区間と一致しないので開き直さない。
    await poll(alarm_factory, vc, minutes(8), [item(1, first)])
    rows = await intervals(alarm_factory)
    assert len(rows) == 3
    assert [r.ended_at is None for r in rows] == [False, False, True]
    assert rows[2].triggered_at == first and rows[2].gap_count == 0
    assert all(r.gap_count == 0 for r in rows)


async def test_vcenter_alarm_interval_opens_new_when_reopen_candidate_vanished(
    alarm_factory, monkeypatch
):
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import AsyncSession

    vc = await center(alarm_factory, "vanish")
    trig = minutes(-5)
    await poll(alarm_factory, vc, minutes(0), [item(1, trig)])
    await poll(alarm_factory, vc, minutes(2), [])
    original = AsyncSession.scalar

    async def scalar(self, statement, *args, **kwargs):
        if (
            getattr(statement, "is_update", False)
            and getattr(statement.table, "name", None) == "vcenter_alarm_intervals"
        ):
            # 候補を読んだあと、UPDATE の前に掃除で消えた状況。
            await self.execute(delete(VCenterAlarmInterval))
        return await original(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "scalar", scalar)
    await poll(alarm_factory, vc, minutes(4), [item(1, trig)])
    monkeypatch.undo()
    (row,) = await intervals(alarm_factory)
    assert row.ended_at is None and row.gap_count == 0
    assert row.first_seen_at == minutes(4) and row.triggered_at == trig


async def test_vcenter_alarm_interval_keeps_names_when_a_poll_lacks_them(alarm_factory):
    vc = await center(alarm_factory, "names")
    trig = minutes(-5)
    named = item(1, trig) | {"alarm_name": "CPU usage", "entity_name": "vm-a"}
    unnamed = item(1, trig) | {"alarm_name": None, "entity_name": None}
    await poll(alarm_factory, vc, minutes(0), [named])
    await poll(alarm_factory, vc, minutes(2), [unnamed])
    (row,) = await intervals(alarm_factory)
    assert (row.alarm_name, row.entity_name) == ("CPU usage", "vm-a")
    # 開き直しでも前の名前を残す。
    await invalidate(alarm_factory, vc)
    await poll(alarm_factory, vc, minutes(4), [unnamed])
    (row,) = await intervals(alarm_factory)
    assert row.gap_count == 1
    assert (row.alarm_name, row.entity_name) == ("CPU usage", "vm-a")
    # 新しく開くときに名前が無ければ、空のまま。
    other = item(2, trig) | {"alarm_name": None, "entity_name": None}
    await poll(alarm_factory, vc, minutes(6), [unnamed, other])
    rows = {r.alarm_key: r for r in await intervals(alarm_factory)}
    assert (rows["2"].alarm_name, rows["2"].entity_name) == ("", "")


# ---- 区間の API（GET /api/alarms/history） ----


async def add_interval(factory, vcenter_id, key, triggered, last_seen, **kw):
    values = dict(
        vcenter_id=vcenter_id,
        instance_uuid="vc-instance",
        alarm_key=str(key),
        alarm_moid="alarm-1",
        alarm_name=f"alarm {key}",
        entity_moid="vm-1",
        entity_type="VirtualMachine",
        entity_name="VM",
        triggered_at=triggered,
        last_triggered_at=triggered,
        first_seen_at=triggered,
        last_seen_at=last_seen,
        ended_at=None,
        end_reason=None,
        gap_count=0,
        max_severity="red",
        last_severity="red",
        acknowledged=False,
    )
    values.update(kw)
    async with factory.begin() as db:
        row = VCenterAlarmInterval(**values)
        db.add(row)
        await db.flush()
        return row.id


def window(start, end):
    return {"from": start.isoformat(), "to": end.isoformat()}


async def test_alarm_history_overlap_condition(alarm_factory, alarms_client):
    client, _ = alarms_client
    vc = await center(alarm_factory, "hist")
    now = utcnow()
    start, end = now - timedelta(hours=1), now
    # 期間の前に閉じた区間（last_seen_at が from より前）は出ない
    await add_interval(
        alarm_factory, vc, "before", now - timedelta(hours=5), now - timedelta(hours=3),
        ended_at=now - timedelta(hours=3), end_reason="cleared",
    )
    # 収集が止まって開いたまま残った区間は、last_seen_at より後の期間には出ない
    await add_interval(
        alarm_factory, vc, "stalled", now - timedelta(hours=9), now - timedelta(hours=8)
    )
    # 期間より前に始まり、今も続いている区間は出る
    await add_interval(
        alarm_factory, vc, "running", now - timedelta(hours=9), now - timedelta(minutes=1)
    )
    # 期間の終わりより後に始まった区間は出ない
    await add_interval(
        alarm_factory, vc, "after", now + timedelta(minutes=5), now + timedelta(minutes=6)
    )
    # 期間の中で始まって閉じた区間は出る
    await add_interval(
        alarm_factory, vc, "inside", now - timedelta(minutes=50), now - timedelta(minutes=40),
        ended_at=now - timedelta(minutes=38), end_reason="cleared", max_severity="yellow",
        last_severity="yellow",
    )
    body = (await client.get("/api/alarms/history", params=window(start, end))).json()
    assert sorted(row["alarm_key"] for row in body["items"]) == ["inside", "running"]
    assert (body["red_count"], body["yellow_count"]) == (1, 1)
    # 古い期間なら stalled が出る（running は期間の途中でも続いていたので同じく出る）
    old = (
        await client.get(
            "/api/alarms/history",
            params=window(now - timedelta(hours=9), now - timedelta(hours=8, minutes=30)),
        )
    ).json()
    assert sorted(row["alarm_key"] for row in old["items"]) == ["running", "stalled"]


async def test_alarm_history_states(alarm_factory, alarms_client):
    client, settings = alarms_client
    ready = await center(alarm_factory, "ready")
    silent = await center(alarm_factory, "silent")
    now = utcnow()
    for vc in (ready, silent):
        await poll(alarm_factory, vc, now if vc == ready else now - timedelta(minutes=30), [])
    t = now - timedelta(minutes=20)
    await add_interval(alarm_factory, ready, "open", t, now)
    await add_interval(alarm_factory, silent, "stale", t, now - timedelta(minutes=30))
    await add_interval(
        alarm_factory, ready, "cleared", t, t, ended_at=now, end_reason="cleared", gap_count=1
    )
    await add_interval(
        alarm_factory, ready, "unk", t, t, ended_at=t, end_reason="unknown"
    )
    body = (
        await client.get("/api/alarms/history", params=window(now - timedelta(hours=1), now + timedelta(minutes=1)))
    ).json()
    states = {row["alarm_key"]: row["state"] for row in body["items"]}
    assert states == {
        "open": "open",
        "stale": "open_unknown",
        "cleared": "cleared",
        "unk": "unknown",
    }
    row = next(r for r in body["items"] if r["alarm_key"] == "cleared")
    assert row["gap_count"] == 1 and row["vcenter_name"] == "ready"
    assert row["ended_at"].endswith("Z") or "+00:00" in row["ended_at"]
    settings.alarms_enabled = False
    body = (
        await client.get("/api/alarms/history", params=window(now - timedelta(hours=1), now + timedelta(minutes=1)))
    ).json()
    assert {r["alarm_key"]: r["state"] for r in body["items"]}["open"] == "open_unknown"


async def test_alarm_history_pages_across_severity_boundary(alarm_factory, alarms_client):
    client, _ = alarms_client
    vc = await center(alarm_factory, "pages")
    now = utcnow()
    expected = []
    # red 51 件（同じ triggered_at を含む）→ yellow 3 件
    for i in range(51):
        at = now - timedelta(minutes=10 + (i // 2))
        row_id = await add_interval(alarm_factory, vc, f"r{i}", at, now)
        expected.append(("red", at, row_id))
    for i in range(3):
        at = now - timedelta(minutes=5 + i)
        row_id = await add_interval(
            alarm_factory, vc, f"y{i}", at, now, max_severity="yellow", last_severity="yellow"
        )
        expected.append(("yellow", at, row_id))
    # 現在の severity が yellow に下がっていても max_severity で並ぶ
    down_at = now - timedelta(minutes=1)
    down_id = await add_interval(
        alarm_factory, vc, "down", down_at, now, last_severity="yellow"
    )
    expected.append(("red", down_at, down_id))
    params = window(now - timedelta(hours=1), now + timedelta(minutes=1))
    first = (await client.get("/api/alarms/history", params=params)).json()
    assert len(first["items"]) == 50 and first["next_cursor"]
    assert (first["red_count"], first["yellow_count"]) == (52, 3)
    second = (
        await client.get("/api/alarms/history", params={**params, "cursor": first["next_cursor"]})
    ).json()
    assert second["next_cursor"] is None
    assert second["red_count"] is None and second["yellow_count"] is None
    rows = first["items"] + second["items"]
    assert len(rows) == 55 and len({r["id"] for r in rows}) == 55
    severities = [r["max_severity"] for r in rows]
    assert severities == ["red"] * 52 + ["yellow"] * 3
    assert rows[0]["alarm_key"] == "down"  # red の中で最も新しい
    # 重大が先、発生の新しい順、同時刻は id の順（ページをまたいでも行が飛ばず重ならない）
    ordered = sorted(expected, key=lambda e: (e[0] != "red", -e[1].timestamp(), str(e[2])))
    assert [r["id"] for r in rows] == [str(e[2]) for e in ordered]
    # 重大の最後と警告の最初の境をまたぐ
    assert first["items"][-1]["max_severity"] == "red"
    assert [r["max_severity"] for r in second["items"]][:3] == ["red", "red", "yellow"]
    only = (
        await client.get("/api/alarms/history", params={**params, "severity": "yellow"})
    ).json()
    assert len(only["items"]) == 3 and only["red_count"] == 52
    bad = await client.get("/api/alarms/history", params={**params, "cursor": "!!"})
    assert bad.status_code == 422


async def test_alarm_history_filters_and_validation(alarm_factory, alarms_client):
    client, _ = alarms_client
    one = await center(alarm_factory, "one")
    two = await center(alarm_factory, "two")
    now = utcnow()
    await add_interval(alarm_factory, one, "a", now - timedelta(minutes=5), now)
    await add_interval(alarm_factory, one, "b", now - timedelta(minutes=5), now, entity_moid="vm-2")
    await add_interval(alarm_factory, two, "c", now - timedelta(minutes=5), now, entity_moid="vm-2")
    params = window(now - timedelta(hours=1), now + timedelta(minutes=1))
    only_one = (await client.get("/api/alarms/history", params={**params, "vcenter_id": str(one)})).json()
    assert sorted(r["alarm_key"] for r in only_one["items"]) == ["a", "b"]
    entity = (
        await client.get(
            "/api/alarms/history",
            params={**params, "vcenter_id": str(one), "entity_moid": "vm-2"},
        )
    ).json()
    assert [r["alarm_key"] for r in entity["items"]] == ["b"]
    assert (await client.get("/api/alarms/history", params={**params, "entity_moid": "vm-2"})).status_code == 422
    assert (
        await client.get("/api/alarms/history", params={**params, "vcenter_id": str(uuid.uuid4())})
    ).status_code == 404
    reversed_ = window(now, now - timedelta(hours=1))
    assert (await client.get("/api/alarms/history", params=reversed_)).status_code == 422
    too_long = window(now - timedelta(days=91), now)
    assert (await client.get("/api/alarms/history", params=too_long)).status_code == 422
    exact = window(now - timedelta(days=90), now)
    assert (await client.get("/api/alarms/history", params=exact)).status_code == 200
    assert (await client.get("/api/alarms/history")).status_code == 422


async def test_alarm_history_requires_viewer(anon_client, viewer_client):
    now = utcnow()
    params = window(now - timedelta(hours=1), now)
    assert (await anon_client.get("/api/alarms/history", params=params)).status_code == 401
    assert (await viewer_client.get("/api/alarms/history", params=params)).status_code == 200


# ---- 実行中のタスク（vcenter_task_snapshots） ----


def tk(key, *, state="running", started=None, queued=None, root=None, moid="vm-1", **extra):
    started = started if state == "running" else None
    return {
        "task_key": key,
        "operation": "VirtualMachine.clone",
        "state": state,
        "entity_moid": moid,
        "entity_type": "VirtualMachine",
        "entity_name": "VM",
        "queued_at": (queued or started).isoformat() if (queued or started) else None,
        "started_at": started.isoformat() if started else None,
        "progress": extra.get("progress", 10),
        "cancelable": True,
        "reason": "user",
        "user_name": "alice",
        "parent_task_key": extra.get("parent"),
        "root_task_key": root,
    }


async def poll_tasks(
    factory,
    vcenter_id,
    at,
    tasks,
    *,
    alarm_items=None,
    read_alarms=False,
    instance="vc-instance",
    truncated=False,
    dropped=0,
    failed_instance=None,
):
    """タスクだけ（または両方）の取得。tasks が None ならタスクの失敗。"""
    ticket = await claim(factory, vcenter_id, at)
    assert ticket is not None
    observation = (
        AlarmObservation(instance, alarm_items or []) if read_alarms else None
    )
    result = (
        TaskObservation(instance, tasks, truncated, dropped)
        if tasks is not None
        else None
    )
    async with factory.begin() as db:
        await store_alarm_result(
            db,
            vcenter_id,
            *ticket,
            observation,
            at,
            read_alarms=read_alarms,
            read_tasks=True,
            tasks=result,
            tasks_failed_instance=failed_instance,
        )
    async with factory.begin() as db:
        await db.execute(
            text(
                "UPDATE vcenter_alarm_snapshots SET attempt_id = NULL, lease_until = NULL"
            )
        )


async def task_row(factory, vcenter_id):
    async with factory() as db:
        return await db.get(VCenterTaskSnapshot, vcenter_id)


async def test_vcenter_alarm_running_tasks_row_is_created_even_when_alarm_row_exists(
    alarm_factory,
):
    vc = await center(alarm_factory, "legacy")
    # アラームの行だけがある既存環境（タスクの行は移行で作られない）。
    async with alarm_factory.begin() as db:
        db.add(VCenterAlarmSnapshot(vcenter_id=vc))
    assert await task_row(alarm_factory, vc) is None
    at = utcnow()
    ticket = await claim(alarm_factory, vc, at)
    assert ticket is not None
    assert (await task_row(alarm_factory, vc)).items == []
    async with alarm_factory.begin() as db:
        await store_alarm_result(
            db,
            vc,
            *ticket,
            None,
            at,
            read_alarms=False,
            read_tasks=True,
            tasks=TaskObservation("vc-instance", [tk("task-1", started=at)]),
        )
    row = await task_row(alarm_factory, vc)
    assert [i["task_key"] for i in row.items] == ["task-1"]
    assert row.last_success_at is not None and row.instance_uuid == "vc-instance"
    # 2 回目の取得で、行を重複して作らない。
    await poll_tasks(alarm_factory, vc, at + timedelta(minutes=5), [])
    async with alarm_factory() as db:
        count = await db.scalar(text("SELECT count(*) FROM vcenter_task_snapshots"))
    assert count == 1


async def test_vcenter_alarm_running_tasks_failure_keeps_previous_list(alarm_factory):
    vc = await center(alarm_factory, "keep")
    await poll_tasks(alarm_factory, vc, minutes(0), [tk("task-1", started=minutes(-5))])
    first = await task_row(alarm_factory, vc)
    await poll_tasks(alarm_factory, vc, minutes(2), None)
    row = await task_row(alarm_factory, vc)
    assert [i["task_key"] for i in row.items] == ["task-1"]
    assert row.last_failure_at is not None and row.snapshot_id == first.snapshot_id
    await poll_tasks(alarm_factory, vc, minutes(4), [])
    row = await task_row(alarm_factory, vc)
    assert row.items == [] and row.last_failure_at is None


async def test_vcenter_alarm_running_tasks_failure_with_new_instance_clears_list(
    alarm_factory,
):
    vc = await center(alarm_factory, "swap")
    await poll_tasks(alarm_factory, vc, minutes(0), [tk("task-1", started=minutes(-5))])
    await poll_tasks(alarm_factory, vc, minutes(2), None, failed_instance="other")
    row = await task_row(alarm_factory, vc)
    assert row.items == [] and row.instance_uuid == "other"
    assert row.last_success_at is None and row.last_failure_at is not None


async def test_vcenter_alarm_running_tasks_fingerprint_ignores_progress(alarm_factory):
    vc = await center(alarm_factory, "fp")
    started = minutes(-5)
    await poll_tasks(
        alarm_factory, vc, minutes(0), [tk("task-1", started=started, progress=10)]
    )
    first = (await task_row(alarm_factory, vc)).snapshot_id
    await poll_tasks(
        alarm_factory, vc, minutes(2), [tk("task-1", started=started, progress=70)]
    )
    row = await task_row(alarm_factory, vc)
    assert row.snapshot_id == first and row.items[0]["progress"] == 70
    await poll_tasks(
        alarm_factory,
        vc,
        minutes(4),
        [tk("task-1", started=started), tk("task-2", started=started)],
    )
    assert (await task_row(alarm_factory, vc)).snapshot_id != first


async def test_vcenter_alarm_running_tasks_truncation_is_stored(alarm_factory):
    vc = await center(alarm_factory, "trunc")
    await poll_tasks(
        alarm_factory, vc, minutes(0), [tk("task-1", started=minutes(-5))],
        truncated=True, dropped=7,
    )
    row = await task_row(alarm_factory, vc)
    assert (row.truncated, row.dropped_count) == (True, 7)


async def test_vcenter_alarm_tasks_only_poll_does_not_touch_alarms_or_intervals(
    alarm_factory,
):
    vc = await center(alarm_factory, "split")
    await poll(alarm_factory, vc, minutes(0), [item(1, minutes(-5))])
    async with alarm_factory() as db:
        before = await db.get(VCenterAlarmSnapshot, vc)
        before_items, before_success = before.items, before.last_success_at
    # アラームを無効にした取得。0 件の成功と扱うと区間がすべて閉じてしまう。
    await poll_tasks(alarm_factory, vc, minutes(2), [tk("task-1", started=minutes(1))])
    (interval,) = await intervals(alarm_factory)
    assert interval.ended_at is None and interval.last_seen_at == minutes(0)
    async with alarm_factory() as db:
        after = await db.get(VCenterAlarmSnapshot, vc)
        assert after.items == before_items
        assert after.last_success_at == before_success
        assert after.last_failure_at is None
        assert after.last_attempt_at is not None
        # リースは解放されている。
        assert after.lease_until is None and after.attempt_id is None
    assert (await task_row(alarm_factory, vc)).items[0]["task_key"] == "task-1"


async def test_vcenter_alarm_alarms_only_poll_does_not_touch_tasks(alarm_factory):
    vc = await center(alarm_factory, "alarmsonly")
    await poll_tasks(alarm_factory, vc, minutes(0), [tk("task-1", started=minutes(-5))])
    await poll(alarm_factory, vc, minutes(2), [item(1, minutes(-5))])
    row = await task_row(alarm_factory, vc)
    assert [i["task_key"] for i in row.items] == ["task-1"]
    assert row.last_success_at is not None and row.last_failure_at is None


async def test_vcenter_alarm_task_failure_does_not_fail_alarms_and_vice_versa(
    alarm_factory,
):
    vc = await center(alarm_factory, "indep")
    at = minutes(0)
    ticket = await claim(alarm_factory, vc, at)
    async with alarm_factory.begin() as db:
        await store_alarm_result(
            db, vc, *ticket, AlarmObservation("vc-instance", [item(1, at)]), at,
            read_tasks=True, tasks=None,
        )
    async with alarm_factory() as db:
        alarm = await db.get(VCenterAlarmSnapshot, vc)
        assert alarm.last_success_at is not None and alarm.last_failure_at is None
    task = await task_row(alarm_factory, vc)
    assert task.last_success_at is None and task.last_failure_at is not None
    assert len(await intervals(alarm_factory)) == 1
    # 逆: アラームが失敗しても、タスクは保存される。
    async with alarm_factory.begin() as db:
        await db.execute(
            text("UPDATE vcenter_alarm_snapshots SET attempt_id = NULL, lease_until = NULL")
        )
    at = minutes(2)
    ticket = await claim(alarm_factory, vc, at)
    async with alarm_factory.begin() as db:
        await store_alarm_result(
            db, vc, *ticket, None, at, read_tasks=True,
            tasks=TaskObservation("vc-instance", [tk("task-1", started=at)]),
        )
    async with alarm_factory() as db:
        alarm = await db.get(VCenterAlarmSnapshot, vc)
        assert alarm.last_failure_at is not None and len(alarm.items) == 1
    assert (await task_row(alarm_factory, vc)).last_success_at is not None


async def test_vcenter_alarm_running_tasks_lost_lease_does_not_touch_tasks(
    alarm_factory,
):
    vc = await center(alarm_factory, "tasklease")
    await poll_tasks(alarm_factory, vc, minutes(0), [tk("task-1", started=minutes(-5))])
    attempt_id, generation = await claim(alarm_factory, vc, minutes(2))
    stale = TaskObservation("vc-instance", [])
    for bad in ((uuid.uuid4(), generation), (attempt_id, generation + 1)):
        async with alarm_factory.begin() as db:
            await store_alarm_result(
                db, vc, *bad, None, minutes(2) + timedelta(seconds=10),
                read_alarms=False, read_tasks=True, tasks=stale,
            )
    async with alarm_factory.begin() as db:
        await store_alarm_result(
            db, vc, attempt_id, generation, None, minutes(2) + timedelta(hours=1),
            read_alarms=False, read_tasks=True, tasks=stale,
        )
    assert [i["task_key"] for i in (await task_row(alarm_factory, vc)).items] == ["task-1"]
    async with alarm_factory.begin() as db:
        await store_alarm_result(
            db, vc, attempt_id, generation, None, minutes(2) + timedelta(seconds=30),
            read_alarms=False, read_tasks=True, tasks=stale,
        )
    assert (await task_row(alarm_factory, vc)).items == []


async def test_vcenter_alarm_invalidate_empties_running_tasks(alarm_factory):
    vc = await center(alarm_factory, "inval")
    await poll_tasks(
        alarm_factory, vc, minutes(0), [tk("task-1", started=minutes(-5))],
        truncated=True, dropped=2,
    )
    await invalidate(alarm_factory, vc)
    row = await task_row(alarm_factory, vc)
    assert row.items == [] and row.snapshot_id is None and row.instance_uuid is None
    assert row.last_success_at is None and row.last_failure_at is None
    assert (row.truncated, row.dropped_count) == (False, 0)


async def test_vcenter_alarm_poller_reads_only_enabled_sides(
    alarm_factory, alarms_client, monkeypatch
):
    _, settings = alarms_client
    vc = await center(alarm_factory, "poller")
    calls = []

    async def read(vcenter, _settings, *, timeout, read_alarms, read_tasks):
        calls.append((read_alarms, read_tasks))
        return CollectionResult(
            alarms=AlarmObservation("vc-instance", []) if read_alarms else None,
            tasks=TaskObservation("vc-instance", [tk("task-1", started=utcnow())])
            if read_tasks
            else None,
        )

    monkeypatch.setattr(alarms, "session_scope", lambda _s: alarm_factory.begin())
    monkeypatch.setattr(alarms, "read_alarms_with_deadline", read)
    settings.alarms_enabled = False
    poller = alarms.AlarmPoller(settings)
    await poller._read(vc)
    assert calls == [(False, True)]
    async with alarm_factory() as db:
        snapshot = await db.get(VCenterAlarmSnapshot, vc)
        assert snapshot.last_success_at is None and snapshot.lease_until is None
    assert (await task_row(alarm_factory, vc)).last_success_at is not None
    settings.alarms_enabled, settings.running_tasks_enabled = True, False
    await poller._read(vc)
    assert calls[-1] == (True, False)
    async with alarm_factory() as db:
        assert (await db.get(VCenterAlarmSnapshot, vc)).last_success_at is not None


async def test_vcenter_alarm_poller_keeps_alarms_when_tasks_fail(
    alarm_factory, alarms_client, monkeypatch
):
    _, settings = alarms_client
    vc = await center(alarm_factory, "partial")

    async def read(vcenter, _settings, *, timeout, **_kwargs):
        error = AlarmSnapshotError("Running task collection timed out")
        return CollectionResult(
            alarms=AlarmObservation("vc-instance", [item(1, utcnow())]),
            tasks_error=error,
        )

    monkeypatch.setattr(alarms, "session_scope", lambda _s: alarm_factory.begin())
    monkeypatch.setattr(alarms, "read_alarms_with_deadline", read)
    await alarms.AlarmPoller(settings)._read(vc)
    async with alarm_factory() as db:
        alarm = await db.get(VCenterAlarmSnapshot, vc)
        assert alarm.last_success_at is not None and len(alarm.items) == 1
    task = await task_row(alarm_factory, vc)
    assert task.last_failure_at is not None and task.last_success_at is None
    assert len(await intervals(alarm_factory)) == 1


async def test_vcenter_alarm_poller_total_timeout_fails_both(
    alarm_factory, alarms_client, monkeypatch
):
    _, settings = alarms_client
    vc = await center(alarm_factory, "totaltimeout")

    async def read(vcenter, _settings, *, timeout, **_kwargs):
        raise TimeoutError

    monkeypatch.setattr(alarms, "session_scope", lambda _s: alarm_factory.begin())
    monkeypatch.setattr(alarms, "read_alarms_with_deadline", read)
    await alarms.AlarmPoller(settings)._read(vc)
    async with alarm_factory() as db:
        assert (await db.get(VCenterAlarmSnapshot, vc)).last_failure_at is not None
    assert (await task_row(alarm_factory, vc)).last_failure_at is not None


# ---- 実行中のタスクの API ----


async def put_tasks(factory, vc, tasks, at=None, **kwargs):
    await poll_tasks(factory, vc, at or utcnow(), tasks, **kwargs)


async def test_vcenter_alarm_running_tasks_summary_status_and_counts(
    alarm_factory, alarms_client
):
    client, settings = alarms_client
    first = await center(alarm_factory, "first")
    await center(alarm_factory, "second")
    now = utcnow()
    summary = (await client.get("/api/tasks/running/summary")).json()
    assert summary["status"] == "unavailable"
    assert {v["status"] for v in summary["vcenters"]} == {"pending"}
    assert summary["vcenters"][0]["running_count"] is None
    await put_tasks(
        alarm_factory,
        first,
        [
            tk("task-1", started=now - timedelta(minutes=45)),
            tk("task-2", started=now - timedelta(minutes=2)),
            tk("task-3", state="queued", queued=now - timedelta(minutes=1)),
        ],
        truncated=True,
        dropped=4,
    )
    summary = (await client.get("/api/tasks/running/summary")).json()
    assert (summary["status"], summary["running_count"]) == ("partial", 2)
    assert (summary["queued_count"], summary["long_count"]) == (1, 1)
    row = summary["vcenters"][0]
    assert (row["status"], row["truncated"], row["dropped_count"]) == ("ready", True, 4)
    assert row["long_count"] == 1
    # 失敗
    await put_tasks(alarm_factory, first, None)
    row = (await client.get("/api/tasks/running/summary")).json()["vcenters"][0]
    assert row["status"] == "failed"
    # 古い成功は stale
    await put_tasks(alarm_factory, first, [], at=now - timedelta(minutes=10))
    row = (await client.get("/api/tasks/running/summary")).json()["vcenters"][0]
    assert row["status"] == "stale"
    # タスクの設定で disabled。アラームの設定には影響されない。
    await put_tasks(alarm_factory, first, [])
    settings.alarms_enabled = False
    assert (await client.get("/api/tasks/running/summary")).json()["vcenters"][0][
        "status"
    ] == "ready"
    settings.running_tasks_enabled = False
    summary = (await client.get("/api/tasks/running/summary")).json()
    assert summary["status"] == "disabled"
    assert summary["vcenters"][0]["status"] == "disabled"
    page = (await client.get("/api/tasks/running")).json()
    assert page["items"] == []


async def test_vcenter_alarm_alarms_status_ignores_task_setting(
    alarm_factory, alarms_client
):
    client, settings = alarms_client
    vc = await center(alarm_factory, "alarmstatus")
    await poll(alarm_factory, vc, utcnow(), [item(1, utcnow())])
    settings.running_tasks_enabled = False
    summary = (await client.get("/api/alarms/summary")).json()
    assert summary["status"] == "ready" and summary["red_count"] == 1


async def test_vcenter_alarm_running_tasks_long_threshold(alarm_factory, alarms_client):
    client, settings = alarms_client
    vc = await center(alarm_factory, "long")
    now = utcnow()
    await put_tasks(
        alarm_factory,
        vc,
        [
            tk("task-a", started=now - timedelta(minutes=31)),
            tk("task-b", started=now - timedelta(minutes=29)),
            tk("task-c", state="queued", queued=now - timedelta(minutes=11)),
            tk("task-d", state="queued", queued=now - timedelta(minutes=9)),
            # 待ち行列は running の閾値ではなく 10 分で見る。
            tk("task-e", state="queued", queued=now - timedelta(minutes=20)),
        ],
    )

    async def longs():
        page = (await client.get("/api/tasks/running")).json()
        return {i["task_key"] for i in page["items"] if i["is_long"]}

    assert await longs() == {"task-a", "task-c", "task-e"}
    settings.running_task_long_minutes = 60
    assert await longs() == {"task-c", "task-e"}
    settings.running_task_long_minutes = 5
    assert await longs() == {"task-a", "task-b", "task-c", "task-e"}


async def test_vcenter_alarm_running_tasks_order_and_groups(alarm_factory, alarms_client):
    client, _ = alarms_client
    vc = await center(alarm_factory, "order")
    now = utcnow()

    def ago(m):
        return now - timedelta(minutes=m)

    await put_tasks(
        alarm_factory,
        vc,
        [
            # 長時間のまとまり（親 p1 と子 c1・c2）。最も古い開始は 50 分前。
            tk("p1", started=ago(50), root=None),
            tk("c2", started=ago(40), root="p1", parent="p1"),
            tk("c1", started=ago(45), root="p1", parent="p1"),
            # 長時間ではない。古い順に並ぶ。
            tk("n-old", started=ago(20)),
            tk("n-new", started=ago(2)),
            tk("q", state="queued", queued=ago(5)),
            # 子だけで長時間のまとまり（親は一覧に無い）。
            tk("lonely", started=ago(35), root="gone"),
        ],
    )
    page = (await client.get("/api/tasks/running")).json()
    assert [i["task_key"] for i in page["items"]] == [
        "p1", "c1", "c2",  # 50 分前から始まる長時間のまとまり
        "lonely",  # 35 分前
        "n-old", "q", "n-new",
    ]
    assert page["next_cursor"] is None


async def test_vcenter_alarm_running_tasks_pages_break_on_group_boundaries(
    alarm_factory, alarms_client
):
    client, _ = alarms_client
    vc = await center(alarm_factory, "paging")
    now = utcnow()
    tasks = [
        tk(f"s{i:03}", started=now - timedelta(minutes=29, seconds=-i)) for i in range(48)
    ]
    # 48 件の次に 4 件のまとまり。1 ページ目は 50 件を目安に、まとまりの境で切る。
    tasks += [tk("parent", started=now - timedelta(minutes=1))] + [
        tk(f"kid{i}", started=now - timedelta(seconds=30 - i), root="parent", parent="parent")
        for i in range(3)
    ]
    tasks += [tk("tail", started=now - timedelta(seconds=5))]
    await put_tasks(alarm_factory, vc, tasks)
    first = (await client.get("/api/tasks/running")).json()
    keys = [i["task_key"] for i in first["items"]]
    # 48 件では 50 に届かないので、次のまとまり（4 件）を丸ごと足して 52 件になる。
    assert len(keys) == 52 and keys[-4:] == ["parent", "kid0", "kid1", "kid2"]
    assert first["next_cursor"] is not None
    second = (
        await client.get("/api/tasks/running", params={"cursor": first["next_cursor"]})
    ).json()
    assert [i["task_key"] for i in second["items"]] == ["tail"]
    assert second["next_cursor"] is None


async def test_vcenter_alarm_running_tasks_same_keys_in_two_vcenters_do_not_mix(
    alarm_factory, alarms_client
):
    client, _ = alarms_client
    a = await center(alarm_factory, "aaa")
    b = await center(alarm_factory, "bbb")
    now = utcnow()
    # 同じ task_key・root_task_key を 2 つの vCenter が持つ。まとまりが混ざってはいけない。
    for vc in (a, b):
        tasks = [tk("task-1", started=now - timedelta(minutes=40))]
        tasks += [
            tk(f"task-{n}", started=now - timedelta(minutes=39 - n), root="task-1")
            for n in range(2, 30)
        ]
        tasks += [tk(f"solo-{n}", started=now - timedelta(minutes=10 - n % 5)) for n in range(40)]
        await put_tasks(alarm_factory, vc, tasks)
    seen = []
    params: dict = {}
    for _ in range(10):
        page = (await client.get("/api/tasks/running", params=params)).json()
        seen.extend((i["vcenter_id"], i["task_key"]) for i in page["items"])
        if page["next_cursor"] is None:
            break
        params = {"cursor": page["next_cursor"]}
    assert len(seen) == len(set(seen)) == 2 * 69
    # 長時間のまとまりは vCenter ごとに連続している（混ざらない）。
    ids = [v for v, key in seen if key.startswith("task-")]
    assert ids == [str(a)] * 29 + [str(b)] * 29 or ids == [str(b)] * 29 + [str(a)] * 29
    first_page = (await client.get("/api/tasks/running")).json()
    cursor_item = first_page["items"][-1]
    # カーソルは vcenter_id を含み、同じ task_key の別の vCenter と取り違えない。
    nxt = (
        await client.get("/api/tasks/running", params={"cursor": first_page["next_cursor"]})
    ).json()
    assert cursor_item["task_key"] not in {
        i["task_key"] for i in nxt["items"] if i["vcenter_id"] == cursor_item["vcenter_id"]
    }


async def test_vcenter_alarm_running_tasks_cursor_survives_fingerprint_change(
    alarm_factory, alarms_client
):
    client, _ = alarms_client
    vc = await center(alarm_factory, "fpchange")
    now = utcnow()
    tasks = [tk(f"t{i:03}", started=now - timedelta(minutes=29, seconds=-i)) for i in range(60)]
    await put_tasks(alarm_factory, vc, tasks)
    first = (await client.get("/api/tasks/running")).json()
    assert first["next_cursor"] is not None and len(first["items"]) == 50
    # 新しいタスクが増えて指紋が変わる。位置のタスクは残っているので、続きが返る。
    tasks.append(tk("t-new", started=now - timedelta(seconds=1)))
    await put_tasks(alarm_factory, vc, tasks, at=now + timedelta(seconds=1))
    second = (
        await client.get("/api/tasks/running", params={"cursor": first["next_cursor"]})
    ).json()
    assert [i["task_key"] for i in second["items"]] == [f"t{i:03}" for i in range(50, 60)] + ["t-new"]
    # 位置のタスクが終わっても、409 にせず続きを返す（keyset）。
    await put_tasks(alarm_factory, vc, tasks[:40], at=now + timedelta(seconds=2))
    later = await client.get("/api/tasks/running", params={"cursor": first["next_cursor"]})
    assert later.status_code == 200
    assert [i["task_key"] for i in later.json()["items"]] == []
    bad = await client.get("/api/tasks/running", params={"cursor": "not-a-cursor"})
    assert bad.status_code == 422
    # 改ざんした開始の位置（巨大な整数・NaN・Infinity）も 500 や素通りにせず 422 にする。
    as_of = (now + timedelta(seconds=1)).isoformat()
    for start in ("1" + "0" * 400, "NaN", "Infinity", "-Infinity"):
        raw = f'["{as_of}", 0, {start}, "{vc}", "t000"]'
        tampered = base64.urlsafe_b64encode(raw.encode()).decode()
        response = await client.get("/api/tasks/running", params={"cursor": tampered})
        assert response.status_code == 422, start


async def test_vcenter_alarm_running_tasks_filters(alarm_factory, alarms_client):
    client, _ = alarms_client
    a = await center(alarm_factory, "fa")
    b = await center(alarm_factory, "fb")
    now = utcnow()
    await put_tasks(
        alarm_factory, a,
        [tk("t1", started=now, moid="vm-1"), tk("t2", started=now, moid="vm-2")],
    )
    await put_tasks(alarm_factory, b, [tk("t3", started=now, moid="vm-1")])
    page = (await client.get("/api/tasks/running", params={"vcenter_id": str(a)})).json()
    assert {i["task_key"] for i in page["items"]} == {"t1", "t2"}
    page = (
        await client.get(
            "/api/tasks/running", params={"vcenter_id": str(a), "entity_moid": "vm-1"}
        )
    ).json()
    assert [i["task_key"] for i in page["items"]] == ["t1"]
    assert page["vcenters"][0]["running_count"] == 1
    # entity_moid は vcenter_id が必須。
    assert (
        await client.get("/api/tasks/running", params={"entity_moid": "vm-1"})
    ).status_code == 422
    assert (
        await client.get("/api/tasks/running", params={"vcenter_id": str(uuid.uuid4())})
    ).status_code == 404
    both = (await client.get("/api/tasks/running")).json()
    assert len(both["items"]) == 3


async def test_vcenter_alarm_running_tasks_routes_require_viewer(anon_client, viewer_client):
    for path in ("/api/tasks/running", "/api/tasks/running/summary"):
        assert (await anon_client.get(path)).status_code == 401
        assert (await viewer_client.get(path)).status_code == 200


async def test_vcenter_alarm_running_tasks_pages_do_not_skip_groups_turning_long(
    alarm_factory, alarms_client
):
    client, settings = alarms_client
    vc = await center(alarm_factory, "turnlong")
    now = utcnow()
    # 29 分 59 秒前から動く 60 件。ページの間に 30 分を超えるが、判定は 1 ページ目の時刻で固定する。
    near = now - timedelta(minutes=30) + timedelta(seconds=1)
    tasks = [tk(f"t{i:03}", started=near + timedelta(milliseconds=i)) for i in range(60)]
    await put_tasks(alarm_factory, vc, tasks)
    first = (await client.get("/api/tasks/running")).json()
    assert len(first["items"]) == 50 and not any(i["is_long"] for i in first["items"])
    await asyncio.sleep(1.2)  # ここで実際には 30 分を超える
    second = (
        await client.get("/api/tasks/running", params={"cursor": first["next_cursor"]})
    ).json()
    assert not any(i["is_long"] for i in second["items"])
    keys = [i["task_key"] for i in first["items"] + second["items"]]
    assert keys == [f"t{i:03}" for i in range(60)]
    # 新しく取り直せば、全部が長時間になっている。
    fresh = (await client.get("/api/tasks/running")).json()
    assert all(i["is_long"] for i in fresh["items"])


async def test_vcenter_alarm_running_tasks_cursor_survives_the_cursor_task_finishing(
    alarm_factory, alarms_client
):
    client, _ = alarms_client
    vc = await center(alarm_factory, "cursorgone")
    now = utcnow()
    tasks = [tk(f"s{i:03}", started=now - timedelta(minutes=5, seconds=-i)) for i in range(49)]
    # 最後のまとまり（親と子 2 件）が 1 ページ目の最後になる。カーソルの位置は子タスク。
    tasks += [tk("parent", started=now - timedelta(minutes=2))]
    tasks += [
        tk(f"kid{i}", started=now - timedelta(minutes=2) + timedelta(seconds=i + 1),
           root="parent", parent="parent")
        for i in range(2)
    ]
    tasks += [tk("tail1", started=now - timedelta(seconds=20)), tk("tail2", started=now - timedelta(seconds=10))]
    await put_tasks(alarm_factory, vc, tasks)
    first = (await client.get("/api/tasks/running")).json()
    assert [i["task_key"] for i in first["items"]][-3:] == ["parent", "kid0", "kid1"]
    # カーソルを作った子タスク（kid1）だけが終わる。
    remaining = [t for t in tasks if t["task_key"] != "kid1"]
    await put_tasks(alarm_factory, vc, remaining, at=now + timedelta(seconds=1))
    second = await client.get("/api/tasks/running", params={"cursor": first["next_cursor"]})
    assert second.status_code == 200
    assert [i["task_key"] for i in second.json()["items"]] == ["tail1", "tail2"]


async def test_vcenter_alarm_running_tasks_cursor_pages_without_duplicates_across_long_boundary(
    alarm_factory, alarms_client
):
    client, _ = alarms_client
    vc = await center(alarm_factory, "walk")
    now = utcnow()
    tasks = [tk(f"l{i:03}", started=now - timedelta(minutes=60, seconds=-i)) for i in range(70)]
    tasks += [tk(f"n{i:03}", started=now - timedelta(minutes=5, seconds=-i)) for i in range(70)]
    tasks += [tk("q", state="queued", queued=now - timedelta(minutes=1))]
    await put_tasks(alarm_factory, vc, tasks)
    seen, params = [], {}
    while True:
        page = (await client.get("/api/tasks/running", params=params)).json()
        seen += [i["task_key"] for i in page["items"]]
        if page["next_cursor"] is None:
            break
        params = {"cursor": page["next_cursor"]}
    assert len(seen) == len(set(seen)) == 141
    assert seen[0] == "l000" and seen[69] == "l069" and seen[-1] == "q"
