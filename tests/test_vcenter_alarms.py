"""Current alarm persistence, fencing and viewer endpoints."""

import asyncio
import os
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.alarms import AlarmObservation
from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import VCenter, VCenterAlarmSnapshot
from vcenter_event_assistant.main import create_app
from vcenter_event_assistant.services import alarms
from vcenter_event_assistant.services.alarms import claim_alarm_read, store_alarm_result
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

    async def read(vcenter, _settings, *, timeout):
        calls.append(vcenter.id)
        if vcenter.id == slow:
            await asyncio.sleep(timeout)
            raise TimeoutError
        return AlarmObservation("vc-instance", [item(1, utcnow())])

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
