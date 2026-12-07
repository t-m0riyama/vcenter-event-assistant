"""収集の実行の履歴（``collector_runs``）の記録・削除・取得（Issue #571）。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from vcenter_event_assistant_plugin_api import CollectionBatch
from vcenter_event_assistant_plugin_api.testing import StubCollector, stub_manifest

from vcenter_event_assistant.db.models import (
    CollectorRun,
    CollectorRunState,
    EventCollectionSpan,
    IngestionState,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins import runtime
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import CollectorRegistration
from vcenter_event_assistant.plugins.remote import CollectorWorkerError
from vcenter_event_assistant.plugins.runtime import run_collector_for_vcenter
from vcenter_event_assistant.services import collector_runs
from vcenter_event_assistant.services.collector_runs import purge_old_collector_runs
from vcenter_event_assistant.settings import Settings

T0 = datetime(2026, 3, 1, 2, 0, tzinfo=timezone.utc)


def _registration(plugin: StubCollector, status: str = "enabled") -> CollectorRegistration:
    return CollectorRegistration(plugin.manifest.id, plugin, "test", CollectorConfig(True, 300), status)


async def _vcenter(name: str = "runs-vc") -> uuid.UUID:
    async with session_scope() as session:
        vcenter = VCenter(id=uuid.uuid4(), name=name, host=f"{name}.example", username="u", password="p")
        session.add(vcenter)
        await session.flush()
        return vcenter.id


async def _runs() -> list[CollectorRun]:
    async with session_scope() as session:
        return list((await session.execute(select(CollectorRun).order_by(CollectorRun.id))).scalars())


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# --- 記録 -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_successful_run_is_recorded_with_counts_and_times() -> None:
    plugin = StubCollector(stub_manifest(version="2.1.0"))
    vcenter_id = await _vcenter()
    before = datetime.now(timezone.utc)

    result = await run_collector_for_vcenter(Settings(mock_mode=True), _registration(plugin), vcenter_id)

    after = datetime.now(timezone.utc)
    assert result.status == "ok"
    [run] = await _runs()
    assert (run.vcenter_id, run.collector_id, run.collector_version) == (vcenter_id, plugin.manifest.id, "2.1.0")
    assert run.status == "ok"
    assert (run.events_inserted, run.metrics_inserted, run.logs_inserted) == (0, 1, 0)
    assert run.truncated is False
    assert run.error_type is None and run.error_message is None
    assert before <= _aware(run.started_at) <= _aware(run.finished_at) <= after
    async with session_scope() as session:
        state = (await session.execute(select(CollectorRunState))).scalar_one()
    # 最新の 1 件と同じ開始の時刻を使う。
    assert _aware(state.last_started_at) == _aware(run.started_at)


@pytest.mark.asyncio
async def test_start_and_finish_use_the_app_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    times = iter([T0, T0 + timedelta(seconds=7)])
    clock = {"now": T0}

    def fake_utcnow() -> datetime:
        return clock["now"]

    monkeypatch.setattr(runtime, "utcnow", fake_utcnow)
    original = runtime._persist_batch

    async def persist_then_advance(*args, **kwargs):
        clock["now"] = next(times)
        out = await original(*args, **kwargs)
        clock["now"] = next(times)
        return out

    monkeypatch.setattr(runtime, "_persist_batch", persist_then_advance)
    vcenter_id = await _vcenter()

    await run_collector_for_vcenter(Settings(mock_mode=True), _registration(StubCollector()), vcenter_id)

    [run] = await _runs()
    assert (_aware(run.started_at), _aware(run.finished_at)) == (T0, T0 + timedelta(seconds=7))


@pytest.mark.asyncio
async def test_a_failed_run_records_the_error_type_without_the_message() -> None:
    """例外の文言は秘密を含みうるので、最新の 1 件と同じ要約だけを残す。"""
    plugin = StubCollector(fault="raise", error=RuntimeError("password=hunter2 rejected"))
    vcenter_id = await _vcenter()

    result = await run_collector_for_vcenter(Settings(mock_mode=True), _registration(plugin), vcenter_id)

    assert result.status == "failed"
    [run] = await _runs()
    assert run.status == "failed"
    assert run.error_type == "RuntimeError"
    assert run.error_message == "RuntimeError: collector execution failed"
    assert "hunter2" not in (run.error_message or "")
    assert (run.events_inserted, run.metrics_inserted, run.logs_inserted, run.truncated) == (0, 0, 0, False)
    async with session_scope() as session:
        state = (await session.execute(select(CollectorRunState))).scalar_one()
    assert state.error_message == run.error_message


@pytest.mark.asyncio
async def test_a_worker_failure_records_the_plugin_side_error_type() -> None:
    """ワーカー越しの失敗は、CollectorWorkerError ではなくプラグイン側の型名を残す。"""
    error = CollectorWorkerError("ConnectionRefusedError", detail=None)
    plugin = StubCollector(fault="raise", error=error)
    vcenter_id = await _vcenter()

    await run_collector_for_vcenter(Settings(mock_mode=True), _registration(plugin), vcenter_id)

    [run] = await _runs()
    assert run.error_type == "ConnectionRefusedError"
    assert run.error_message == "ConnectionRefusedError: collector execution failed"


@pytest.mark.asyncio
async def test_a_timeout_is_recorded_as_a_failure() -> None:
    import asyncio

    class Slow(StubCollector):
        async def collect(self, context):
            await asyncio.sleep(5)
            return CollectionBatch()

    plugin = Slow()
    registration = CollectorRegistration(
        plugin.manifest.id, plugin, "test", CollectorConfig(True, 300, 0.05), "enabled"
    )
    vcenter_id = await _vcenter()

    await run_collector_for_vcenter(Settings(mock_mode=True), registration, vcenter_id)

    [run] = await _runs()
    assert (run.status, run.error_type) == ("failed", "TimeoutError")


@pytest.mark.asyncio
async def test_a_truncated_batch_marks_the_run() -> None:
    plugin = StubCollector(batches=[CollectionBatch(next_cursor="c", truncated=True)])
    vcenter_id = await _vcenter()

    await run_collector_for_vcenter(Settings(mock_mode=True), _registration(plugin), vcenter_id)

    [run] = await _runs()
    assert (run.status, run.truncated) == ("ok", True)


@pytest.mark.asyncio
async def test_each_run_adds_a_row_while_the_latest_state_is_overwritten() -> None:
    plugin = StubCollector(
        batches=[CollectionBatch(next_cursor="a"), CollectionBatch(next_cursor="b", truncated=True)]
    )
    vcenter_id = await _vcenter()
    settings = Settings(mock_mode=True)

    await run_collector_for_vcenter(settings, _registration(plugin), vcenter_id)
    await run_collector_for_vcenter(settings, _registration(plugin), vcenter_id)

    assert [run.truncated for run in await _runs()] == [False, True]
    async with session_scope() as session:
        assert len((await session.execute(select(CollectorRunState))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_runs_that_did_not_execute_are_not_recorded() -> None:
    """無効な登録と、実行中で飛ばした回は、実行していないので履歴に残さない。"""
    plugin = StubCollector()
    vcenter_id = await _vcenter()
    settings = Settings(mock_mode=True)

    disabled = await run_collector_for_vcenter(settings, _registration(plugin, "disabled"), vcenter_id)
    lock = runtime._locks.setdefault((plugin.manifest.id, str(vcenter_id)), __import__("asyncio").Lock())
    async with lock:
        skipped = await run_collector_for_vcenter(settings, _registration(plugin), vcenter_id)

    assert (disabled.status, skipped.status) == ("failed", "skipped")
    assert await _runs() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "raise"])
async def test_a_history_write_failure_does_not_stop_the_collection(
    monkeypatch: pytest.MonkeyPatch, fault: str | None
) -> None:
    def broken_scope(*args, **kwargs):
        raise RuntimeError("history table is unavailable")

    monkeypatch.setattr(collector_runs, "session_scope", broken_scope)
    plugin = StubCollector(fault=fault)  # type: ignore[arg-type]
    vcenter_id = await _vcenter()

    result = await run_collector_for_vcenter(Settings(mock_mode=True), _registration(plugin), vcenter_id)

    async with session_scope() as session:
        state = (await session.execute(select(CollectorRunState))).scalar_one()
        samples = (await session.execute(select(MetricSample))).scalars().all()
        cursor = (await session.execute(select(IngestionState))).scalar_one_or_none()
    if fault is None:
        assert result.status == "ok"
        assert state.status == "ok"
        assert len(samples) == 1 and cursor is not None and cursor.cursor_value == "cursor-1"
    else:
        # 収集の失敗の記録は、履歴の失敗で上書きされない。
        assert result.status == "failed"
        assert state.error_message == "RuntimeError: collector execution failed"
    assert await _runs() == []


# --- 保持期間 -------------------------------------------------------------


async def _add_run(vcenter_id: uuid.UUID, started_at: datetime, **values) -> None:
    async with session_scope() as session:
        session.add(
            CollectorRun(
                vcenter_id=vcenter_id,
                collector_id=values.pop("collector_id", "builtin.vcenter.events"),
                collector_version="1.0.0",
                started_at=started_at,
                finished_at=started_at + timedelta(seconds=values.pop("duration", 3)),
                status=values.pop("status", "ok"),
                events_inserted=values.pop("events_inserted", 0),
                metrics_inserted=0,
                logs_inserted=0,
                truncated=values.pop("truncated", False),
                error_type=values.pop("error_type", None),
                error_message=values.pop("error_message", None),
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_rows_past_the_retention_are_purged(incident_db, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collector_runs, "utcnow", lambda: T0)
    vcenter_id = await _vcenter()
    await _add_run(vcenter_id, T0 - timedelta(days=30, seconds=1), events_inserted=1)
    await _add_run(vcenter_id, T0 - timedelta(days=30), events_inserted=2)
    await _add_run(vcenter_id, T0 - timedelta(days=1), events_inserted=3)

    async with session_scope() as session:
        removed = await purge_old_collector_runs(session, settings=Settings())

    assert Settings().collector_run_retention_days == 30
    assert removed == 1
    assert sorted(run.events_inserted for run in await _runs()) == [2, 3]


@pytest.mark.asyncio
async def test_zero_retention_keeps_every_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collector_runs, "utcnow", lambda: T0)
    vcenter_id = await _vcenter()
    await _add_run(vcenter_id, T0 - timedelta(days=400))

    async with session_scope() as session:
        removed = await purge_old_collector_runs(session, settings=Settings(collector_run_retention_days=0))

    assert removed == 0
    assert len(await _runs()) == 1


@pytest.mark.asyncio
async def test_the_retention_job_purges_the_history(monkeypatch: pytest.MonkeyPatch) -> None:
    from vcenter_event_assistant.jobs import scheduler

    vcenter_id = await _vcenter()
    now = datetime.now(timezone.utc)
    await _add_run(vcenter_id, now - timedelta(days=31))
    await _add_run(vcenter_id, now - timedelta(days=2))

    await scheduler.purge_retention(Settings())

    assert len(await _runs()) == 1


@pytest.mark.asyncio
async def test_deleting_a_vcenter_deletes_its_history() -> None:
    vcenter_id = await _vcenter()
    await _add_run(vcenter_id, T0)
    async with session_scope() as session:
        await session.delete(await session.get(VCenter, vcenter_id))

    assert await _runs() == []


# --- API ------------------------------------------------------------------

_RUNS = "/api/plugins/collectors/runs"
_SPANS = "/api/plugins/collectors/event-spans"


def _period(start: datetime, end: datetime) -> dict[str, str]:
    return {"from": start.isoformat(), "to": end.isoformat()}


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_runs_api_returns_runs_overlapping_the_period(incident_db, viewer_client) -> None:
    """実行 ``[started_at, finished_at]`` と期間 ``[from, to]`` は両端を含み、重なる実行を返す。"""
    vcenter_id = await _vcenter("alpha")
    # 期間の始まりの 1 秒前に終わった実行は返らない。
    await _add_run(vcenter_id, T0 - timedelta(seconds=4), events_inserted=1, duration=3)
    # 期間の始まりちょうどに終わった実行は返る。
    await _add_run(vcenter_id, T0 - timedelta(seconds=3), events_inserted=2, duration=3)
    # 期間の前に始まり、期間の中で失敗した実行は返る。
    await _add_run(
        vcenter_id, T0 - timedelta(minutes=5), events_inserted=3, duration=600, status="failed",
        error_type="TimeoutError", error_message="TimeoutError: collector execution failed",
    )
    # 期間の終わりちょうどに始まった実行は返る。
    await _add_run(vcenter_id, T0 + timedelta(hours=1), events_inserted=4, truncated=True)
    # 期間の終わりの 1 秒後に始まった実行は返らない。
    await _add_run(vcenter_id, T0 + timedelta(hours=1, seconds=1), events_inserted=5)

    response = await viewer_client.get(_RUNS, params=_period(T0, T0 + timedelta(hours=1)))

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    # 開始の新しい順。
    assert [item["events_inserted"] for item in body["items"]] == [4, 2, 3]
    failed = body["items"][2]
    assert failed["status"] == "failed"
    assert failed["error_type"] == "TimeoutError"
    assert failed["error"] == "TimeoutError: collector execution failed"
    assert failed["vcenter_name"] == "alpha"
    assert failed["collector_id"] == "builtin.vcenter.events"
    assert body["items"][0]["truncated"] is True
    assert datetime.fromisoformat(failed["started_at"]) == T0 - timedelta(minutes=5)
    assert datetime.fromisoformat(failed["finished_at"]) == T0 + timedelta(minutes=5)


@pytest.mark.asyncio
async def test_runs_api_looks_back_at_most_the_longest_run(viewer_client) -> None:
    """期間の前に始まった実行を探すのは、実行の長さの上限（タイムアウトの上限 1 日 + 1 時間）まで。"""
    vcenter_id = await _vcenter("alpha")
    limit = timedelta(days=1, hours=1)
    await _add_run(vcenter_id, T0 - limit, events_inserted=1, duration=int(limit.total_seconds()))
    await _add_run(
        vcenter_id, T0 - limit - timedelta(seconds=1), events_inserted=2, duration=int(limit.total_seconds()) + 1
    )

    response = await viewer_client.get(_RUNS, params=_period(T0, T0 + timedelta(minutes=1)))

    assert [item["events_inserted"] for item in response.json()["items"]] == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_runs_api_filters_and_pages_in_a_stable_order(incident_db, viewer_client) -> None:
    alpha = await _vcenter("alpha")
    beta = await _vcenter("beta")
    for index in range(5):
        # 同じ開始の時刻が並んでも、id の新しい順で安定させる。
        await _add_run(alpha, T0, events_inserted=index)
    await _add_run(beta, T0, events_inserted=100)
    await _add_run(alpha, T0, events_inserted=200, collector_id="builtin.vcenter.tasks")

    period = _period(T0 - timedelta(hours=1), T0 + timedelta(hours=1))
    first = await viewer_client.get(
        _RUNS, params={**period, "vcenter_id": str(alpha), "collector_id": "builtin.vcenter.events", "limit": 2}
    )
    second = await viewer_client.get(
        _RUNS,
        params={
            **period, "vcenter_id": str(alpha), "collector_id": "builtin.vcenter.events", "limit": 2, "offset": 2,
        },
    )

    assert first.json()["total"] == second.json()["total"] == 5
    assert [item["events_inserted"] for item in first.json()["items"]] == [4, 3]
    assert [item["events_inserted"] for item in second.json()["items"]] == [2, 1]
    everything = await viewer_client.get(_RUNS, params=period)
    assert everything.json()["total"] == 7


@pytest.mark.asyncio
async def test_runs_api_rejects_a_reversed_period(viewer_client) -> None:
    response = await viewer_client.get(_RUNS, params=_period(T0, T0 - timedelta(seconds=1)))
    assert response.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_RUNS, _SPANS])
async def test_history_apis_require_the_period(viewer_client, path: str) -> None:
    response = await viewer_client.get(path)
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_RUNS, _SPANS])
async def test_history_apis_require_login(anon_client, path: str) -> None:
    response = await anon_client.get(path, params=_period(T0, T0 + timedelta(hours=1)))
    assert response.status_code == 401


async def _add_span(vcenter_id: uuid.UUID, collector_id: str, start: datetime, end: datetime) -> None:
    async with session_scope() as session:
        session.add(
            EventCollectionSpan(
                vcenter_id=vcenter_id, collector_id=collector_id, span_start=start, span_end=end,
                claimed_end=end + timedelta(seconds=2),
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_spans_api_returns_spans_overlapping_the_period(incident_db, viewer_client) -> None:
    """範囲は半開区間 ``[span_start, span_end)``、期間は両端を含む ``[from, to]``。"""
    vcenter_id = await _vcenter("alpha")
    events = "builtin.vcenter.events"
    # 期間の始まりちょうどに終わる範囲は、期間に重ならない。
    await _add_span(vcenter_id, events, T0 - timedelta(hours=2), T0)
    # 期間の始まりの 1 秒後まで続く範囲は重なる。
    await _add_span(vcenter_id, events, T0 - timedelta(hours=1), T0 + timedelta(seconds=1))
    # 期間の終わりちょうどに始まる範囲は重なる。
    await _add_span(vcenter_id, events, T0 + timedelta(hours=1), T0 + timedelta(hours=2))
    # 期間の後に始まる範囲は重ならない。
    await _add_span(vcenter_id, events, T0 + timedelta(hours=1, seconds=1), T0 + timedelta(hours=3))

    response = await viewer_client.get(_SPANS, params=_period(T0, T0 + timedelta(hours=1)))

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert [datetime.fromisoformat(item["span_start"]) for item in body["items"]] == [
        T0 + timedelta(hours=1), T0 - timedelta(hours=1),
    ]
    first = body["items"][0]
    assert first["vcenter_name"] == "alpha"
    assert first["collector_id"] == events
    assert datetime.fromisoformat(first["span_end"]) == T0 + timedelta(hours=2)
    assert datetime.fromisoformat(first["claimed_end"]) == T0 + timedelta(hours=2, seconds=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_spans_api_filters_and_orders_collectors_by_bytes(incident_db, viewer_client) -> None:
    """同じ始まりの範囲は、照合順序によらずコレクタの ID のバイト順に並べる。"""
    vcenter_id = await _vcenter("alpha")
    other = await _vcenter("beta")
    for collector_id in ("b.events", "B.events", "a.events"):
        await _add_span(vcenter_id, collector_id, T0, T0 + timedelta(minutes=10))
    await _add_span(other, "a.events", T0, T0 + timedelta(minutes=10))

    period = _period(T0, T0 + timedelta(minutes=5))
    response = await viewer_client.get(_SPANS, params={**period, "vcenter_id": str(vcenter_id)})
    assert [item["collector_id"] for item in response.json()["items"]] == ["B.events", "a.events", "b.events"]

    filtered = await viewer_client.get(_SPANS, params={**period, "collector_id": "a.events"})
    assert filtered.json()["total"] == 2
    paged = await viewer_client.get(
        _SPANS, params={**period, "vcenter_id": str(vcenter_id), "limit": 1, "offset": 1}
    )
    assert [item["collector_id"] for item in paged.json()["items"]] == ["a.events"]
    assert paged.json()["total"] == 3


@pytest.mark.asyncio
async def test_spans_api_rejects_a_reversed_period(viewer_client) -> None:
    response = await viewer_client.get(_SPANS, params=_period(T0, T0 - timedelta(seconds=1)))
    assert response.status_code == 400
