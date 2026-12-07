"""イベントの引数と fault の型を、収集・ワーカーとの受け渡し・保存・API で確かめる（Issue #570）。"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from pyVmomi import SoapAdapter, vim, vmodl
from sqlalchemy import delete, select
from vcenter_event_assistant_plugin_api import (
    CollectionBatch,
    CollectionContext,
    CollectorManifest,
    EventInput,
    limits,
)

from vcenter_event_assistant.collectors.events import normalize_event
from vcenter_event_assistant.db.models import EventRecord, VCenter
from vcenter_event_assistant.db.session import init_db, reset_db, session_scope
from vcenter_event_assistant.plugins.builtin import EventsCollector, _event
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import CollectorRegistration
from vcenter_event_assistant.plugins.runtime import run_collector_for_vcenter
from vcenter_event_assistant.plugins.wire import batch_from_json, batch_to_json
from vcenter_event_assistant.services.digest.digest_context import build_digest_context
from vcenter_event_assistant.services.ingestion import persist_events
from vcenter_event_assistant.settings import get_settings


T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)
PDL = "esx.problem.scsi.device.state.permanentloss"
SENTINEL = "secret-argument-value-570"


def _round_trip(obj):
    return SoapAdapter.Deserialize(SoapAdapter.Serialize(obj, version="vim.version.version9"))


def _pdl_event(key=1, *, message="Device naa.600 has been removed or is permanently inaccessible.", fault=None):
    return _round_trip(vim.event.EventEx(
        key=key, chainId=key, createdTime=T0, userName="u", eventTypeId=PDL,
        fullFormattedMessage=message, objectId="host-10", objectType=vim.HostSystem,
        arguments=[
            vmodl.KeyAnyValue(key="1", value="naa.600"),
            vmodl.KeyAnyValue(key="2", value="ds-a, ds-b"),
            vmodl.KeyAnyValue(key="host", value=vim.HostSystem("host-10")),
            vmodl.KeyAnyValue(key="count", value=3),
        ],
        fault=fault,
    ))


def test_normalize_event_keeps_arguments_and_fault_type() -> None:
    row = normalize_event(_pdl_event(fault=vim.fault.InvalidState(msg="bad")))
    assert row is not None
    assert row["arguments"] == (("1", "naa.600"), ("2", "ds-a, ds-b"), ("host", "host-10"), ("count", 3))
    assert row["fault_type"] == "vim.fault.InvalidState"
    event = _event(row)
    assert event.arguments == row["arguments"] and event.fault_type == "vim.fault.InvalidState"

    failed = _round_trip(vim.event.VmFailedToPowerOnEvent(
        key=2, chainId=2, createdTime=T0, reason=vim.fault.InsufficientResourcesFault(msg="no"),
    ))
    row = normalize_event(failed)
    assert row is not None
    assert row["arguments"] == () and row["fault_type"] == "vim.fault.InsufficientResourcesFault"


def test_worker_wire_round_trips_arguments() -> None:
    event = EventInput(
        T0, PDL, "m", 1,
        arguments=(("1", "naa.600"), ("n", 2), ("f", 1.5), ("b", False), ("none", None), ("nan", float("nan"))),
        fault_type="vim.fault.InvalidState",
    )
    wire = json.loads(json.dumps(batch_to_json(CollectionBatch(events=(event,))), allow_nan=False))
    restored = batch_from_json(wire).events[0]
    assert restored.arguments == (("1", "naa.600"), ("n", 2), ("f", 1.5), ("b", False), ("none", None), ("nan", "nan"))
    assert restored.fault_type == "vim.fault.InvalidState"


def test_worker_wire_reads_replies_without_arguments_and_skips_bad_pairs() -> None:
    raw = batch_to_json(CollectionBatch(events=(EventInput(T0, PDL, "m", 1),)))
    old = {**raw, "events": [{k: v for k, v in raw["events"][0].items() if k not in {"arguments", "fault_type"}}]}
    restored = batch_from_json(old).events[0]
    assert restored.arguments == () and restored.fault_type is None

    bad = {**raw, "events": [{**raw["events"][0], "arguments": [["ok", {"nested": 1}], [1, "x"], ["short"], "x"]}]}
    assert batch_from_json(bad).events[0].arguments == (("ok", "{'nested': 1}"),)
    assert batch_from_json({**raw, "events": [{**raw["events"][0], "arguments": {"1": "x"}}]}).events[0].arguments == ()
    # 真偽値でない印と、文字列でない fault の型は受け取らない。
    odd = {**raw, "events": [{**raw["events"][0], "arguments_truncated": "yes", "fault_type": 5}]}
    restored = batch_from_json(odd).events[0]
    assert restored.arguments_truncated is False and restored.fault_type is None


def test_worker_wire_cuts_arguments_and_keeps_the_truncated_mark() -> None:
    """ワーカーの中で上限まで切り、応答が大きくなりすぎないようにする。切った印は受け渡しで失わない。"""
    huge = "x" * (limits.MAX_EVENT_ARGUMENTS_BYTES * 100)
    event = EventInput(
        T0, PDL, "m", 1,
        arguments=(("big", huge), ("1", "naa.600"), ("1", "dup")) + tuple((f"k{i}", i) for i in range(100)),
        fault_type=7,  # type: ignore[arg-type]
    )
    raw = batch_to_json(CollectionBatch(events=(event,)))
    sent = raw["events"][0]
    assert len(json.dumps(sent["arguments"], ensure_ascii=False)) < limits.MAX_EVENT_ARGUMENTS_BYTES * 2
    assert sent["arguments_truncated"] is True
    assert sent["fault_type"] is None

    restored = batch_from_json(json.loads(json.dumps(raw))).events[0]
    assert restored.arguments_truncated is True
    assert dict(restored.arguments)["1"] == "naa.600"

    small = batch_to_json(CollectionBatch(events=(EventInput(T0, PDL, "m", 2, arguments=(("1", "naa.1"),)),)))
    assert small["events"][0]["arguments_truncated"] is False
    assert batch_from_json(small).events[0].arguments_truncated is False


class BatchCollector:
    manifest = CollectorManifest(
        id="test.event-arguments", display_name="Test events", version="1.0.0", data_kinds=frozenset({"event"}),
    )
    batch = CollectionBatch()

    async def collect(self, context: CollectionContext) -> CollectionBatch:
        return self.batch


@pytest.fixture(params=["sqlite", "postgres"])
async def event_db(request):
    settings = get_settings().model_copy(update={"mock_mode": False})
    if request.param == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
        settings = settings.model_copy(update={"database_url": url})
        await reset_db()
        await init_db(settings=settings)
    async with session_scope(settings=settings) as session:
        vcenter = VCenter(name=f"arguments-test-{uuid.uuid4()}", host="vc.example", username="u", password="p")
        session.add(vcenter)
        await session.flush()
        vcenter_id = vcenter.id
    try:
        yield settings, vcenter_id
    finally:
        async with session_scope(settings=settings) as session:
            await session.execute(delete(VCenter).where(VCenter.id == vcenter_id))
        if request.param == "postgres":
            await reset_db()


@pytest.fixture
def plugin_db(event_db):
    settings, vcenter_id = event_db
    plugin = BatchCollector()
    registration = CollectorRegistration(plugin.manifest.id, plugin, "test", CollectorConfig(True, 300), "enabled")

    async def ingest(*events):
        plugin.batch = CollectionBatch(events=events)
        result = await run_collector_for_vcenter(settings, registration, vcenter_id)
        assert result.status == "ok", result.error
        return result.events_inserted

    return settings, vcenter_id, ingest


async def _stored(settings, vcenter_id):
    async with session_scope(settings=settings) as session:
        rows = await session.execute(
            select(EventRecord.vmware_key, EventRecord.arguments, EventRecord.arguments_truncated, EventRecord.fault_type)
            .where(EventRecord.vcenter_id == vcenter_id)
            .order_by(EventRecord.vmware_key)
        )
        return [tuple(row) for row in rows]


@pytest.mark.asyncio
async def test_plugin_events_store_arguments_and_fault_type(plugin_db) -> None:
    settings, vcenter_id, ingest = plugin_db
    now = datetime.now(timezone.utc)
    long_value = "x" * (limits.MAX_EVENT_ARGUMENT_VALUE + 5)
    events = (
        EventInput(now, PDL, "m", 1, arguments=(("1", "naa.600"), ("2", 3)), fault_type="vim.fault.InvalidState"),
        # 引数を知らない旧プラグインのイベント
        EventInput(now, "VmPoweredOnEvent", "on", 2),
        EventInput(now, PDL, "m", 3, arguments=(("long", long_value), ("obj", object())),  # type: ignore[arg-type]
                   fault_type="f" * (limits.MAX_FAULT_TYPE + 1)),
        EventInput(now, PDL, "m", 4, arguments=tuple((str(i), i) for i in range(limits.MAX_EVENT_ARGUMENTS + 1))),
    )
    assert await ingest(*events) == 4

    rows = {key: rest for key, *rest in await _stored(settings, vcenter_id)}
    assert rows[1] == [{"1": "naa.600", "2": 3}, False, "vim.fault.InvalidState"]
    assert rows[2] == [None, None, None]
    arguments, truncated, fault_type = rows[3]
    assert truncated is True and fault_type is None
    assert arguments["long"] == limits.truncate(long_value, limits.MAX_EVENT_ARGUMENT_VALUE)
    assert isinstance(arguments["obj"], str)
    arguments, truncated, _ = rows[4]
    assert len(arguments) == limits.MAX_EVENT_ARGUMENTS and truncated is True


@pytest.mark.asyncio
async def test_plugin_events_keep_marks_and_survive_lone_surrogates(plugin_db) -> None:
    """切った印をそのまま残し、UTF-8 にできない文字でも行の挿入を失敗させない。"""
    settings, vcenter_id, ingest = plugin_db
    now = datetime.now(timezone.utc)
    events = (
        # ワーカーやプラグインが先に切ったイベント（引数がすべて落ちた場合も含む）
        EventInput(now, PDL, "m", 1, arguments=(("1", "naa.600"),), arguments_truncated=True),
        EventInput(now, PDL, "m", 2, arguments_truncated=True),
        EventInput(now, PDL, "m", 3, arguments=(("k", "a\ud800b"), ("\udc00", "v"), ("k", "dup"))),
    )
    assert await ingest(*events) == 3

    rows = {key: rest for key, *rest in await _stored(settings, vcenter_id)}
    assert rows[1] == [{"1": "naa.600"}, True, None]
    assert rows[2] == [{}, True, None]
    assert rows[3] == [{"k": "a?b", "?": "v"}, True, None]


@pytest.mark.asyncio
async def test_builtin_events_store_arguments_from_pyvmomi(event_db) -> None:
    settings, vcenter_id = event_db
    row = normalize_event(_pdl_event(key=10, fault=vim.fault.InvalidState(msg="bad")))
    assert row is not None
    row["occurred_at"] = datetime.now(timezone.utc)
    async with session_scope(settings=settings) as session:
        inserted = await persist_events(
            session, vcenter_id, EventsCollector.manifest.id, [_event(row)], settings=settings,
        )
    assert inserted == 1
    assert await _stored(settings, vcenter_id) == [
        (10, {"1": "naa.600", "2": "ds-a, ds-b", "host": "host-10", "count": 3}, False, "vim.fault.InvalidState"),
    ]


async def _seed_event(**fields) -> tuple[uuid.UUID, int]:
    async with session_scope() as session:
        vc = VCenter(name=f"args-{uuid.uuid4()}", host="h", port=443, username="u", password="p")
        session.add(vc)
        await session.flush()
        event = EventRecord(
            vcenter_id=vc.id, occurred_at=T0 + timedelta(minutes=5), event_type=PDL, vmware_key=1,
            message="Device naa.600 has been removed or is permanently inaccessible.",
            notable_score=80, **fields,
        )
        session.add(event)
        await session.flush()
        return vc.id, event.id


@pytest.mark.asyncio
async def test_event_detail_returns_arguments_but_the_list_does_not(client) -> None:
    _, event_id = await _seed_event(
        arguments={"1": "naa.600", "note": SENTINEL}, arguments_truncated=False, fault_type="vim.fault.InvalidState",
    )

    detail = await client.get(f"/api/events/{event_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["arguments"] == {"1": "naa.600", "note": SENTINEL}
    assert body["arguments_truncated"] is False
    assert body["fault_type"] == "vim.fault.InvalidState"

    listed = await client.get("/api/events", params={"from": T0.isoformat()})
    assert listed.status_code == 200
    item = next(i for i in listed.json()["items"] if i["id"] == event_id)
    assert not {"arguments", "arguments_truncated", "fault_type"} & set(item)
    assert SENTINEL not in listed.text

    assert (await client.get("/api/events/999999999")).status_code == 404
    # SQLite の ROWID と PostgreSQL の Integer の範囲外も、500 でなく 404 にする。
    assert (await client.get(f"/api/events/{2**63}")).status_code == 404
    assert (await client.get(f"/api/events/{-(2**63) - 1}")).status_code == 404


@pytest.mark.asyncio
async def test_event_detail_treats_ids_outside_the_column_as_missing(event_db) -> None:
    """PostgreSQL の Integer の範囲外の ID で 500 にしない。"""
    from fastapi import HTTPException

    from vcenter_event_assistant.api.routes.events import get_event

    settings, _ = event_db
    for event_id in (2**31, -(2**31) - 1, 2**63):
        async with session_scope(settings=settings) as session:
            with pytest.raises(HTTPException) as caught:
                await get_event(event_id, session)
        assert caught.value.status_code == 404


@pytest.mark.asyncio
async def test_event_detail_reads_rows_saved_before_the_columns(client) -> None:
    _, event_id = await _seed_event()
    body = (await client.get(f"/api/events/{event_id}")).json()
    assert (body["arguments"], body["arguments_truncated"], body["fault_type"]) == (None, None, None)


@pytest.mark.asyncio
async def test_llm_and_investigation_paths_do_not_include_arguments(client) -> None:
    """匿名化の方針（Issue #555）が決まるまで、引数はダイジェスト・チャット・調査資料の材料に入れない。"""
    vcenter_id, _ = await _seed_event(
        arguments={"1": "naa.600", "note": SENTINEL}, arguments_truncated=False, fault_type="vim.fault.InvalidState",
    )

    async with session_scope() as session:
        context = await build_digest_context(session, T0, T0 + timedelta(hours=1), vcenter_id=vcenter_id)
    assert context.top_notable_event_groups
    dumped = context.model_dump_json()
    assert SENTINEL not in dumped and "vim.fault.InvalidState" not in dumped

    view = await client.post("/api/incident-timeline/view", json={
        "from": T0.isoformat(), "to": (T0 + timedelta(hours=1)).isoformat(), "sources": ["event"],
    })
    assert view.status_code == 200, view.text
    assert SENTINEL not in view.text and "vim.fault.InvalidState" not in view.text

