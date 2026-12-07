"""組み込みコレクタを、偽の ServiceInstance で非 mock 経路のまま動かす。

これまで組み込みコレクタの検証は ``MOCK_MODE`` 経路か、収集関数を直接呼ぶ単体テストに
限られていた。ここでは ``plugin_api.testing.run_collect`` を使って、作者と**同じ道具**で
次をまとめて確かめる。

- 基底クラスが接続を開いて閉じること（リークが無いこと）
- ``CreateContainerView`` で作ったビューが ``Destroy()`` されること
- 返ってきたバッチがアプリの検証を通ること（warning も含めて）
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from vcenter_event_assistant_plugin_api import CollectedRange
from vcenter_event_assistant_plugin_api.testing import (
    FakeServiceInstance,
    fake_datastore,
    fake_event,
    fake_host,
    failing_connection,
    run_collect,
)

from vcenter_event_assistant.collectors.paging import PAGE_SIZE, read_pages
from vcenter_event_assistant.plugins.builtin import (
    DatastoreCapacityCollector,
    EventsCollector,
    HostQuickStatsCollector,
    TasksCollector,
)


def _host_with_quickstats(moid: str, name: str, *, connected: bool = True):
    """``_host_metrics`` が読む属性を揃えたホスト。"""
    return fake_host(
        moid,
        name,
        connected=connected,
        summary=SimpleNamespace(
            quickStats=SimpleNamespace(overallCpuUsage=1000, overallMemoryUsage=1024),
            hardware=SimpleNamespace(cpuMhz=2000),
        ),
        hardware=SimpleNamespace(
            cpuInfo=SimpleNamespace(numCpuCores=4), memorySize=8 * 1024**3
        ),
    )


async def test_host_quickstats_collects_from_a_fake_service_instance() -> None:
    si = FakeServiceInstance(
        hosts=[
            _host_with_quickstats("host-1", "esxi-a"),
            _host_with_quickstats("host-2", "esxi-b", connected=False),
        ]
    )
    batch = await run_collect(HostQuickStatsCollector(), connection=si)

    # 切断中のホストは除かれる。
    assert {sample.entity_moid for sample in batch.metrics} == {"host-1"}
    assert {sample.metric_key for sample in batch.metrics} == {
        "host.cpu.usage_pct",
        "host.mem.usage_pct",
    }
    # CPU 1000MHz / (2000MHz * 4 コア) = 12.5%
    cpu = next(s for s in batch.metrics if s.metric_key == "host.cpu.usage_pct")
    assert cpu.value == 12.5
    # ビューは破棄済み（`run_collect` も検査しているが、意図を明示する）。
    assert all(view.destroyed for view in si.views)


async def test_datastore_capacity_collects_from_a_fake_service_instance() -> None:
    si = FakeServiceInstance(
        datastores=[
            fake_datastore("ds-1", "store-a", capacity=1000, free_space=250),
            # capacity 0 のデータストアはスキップされる（ゼロ除算を避ける既存の判定）。
            fake_datastore("ds-2", "store-b", capacity=0, free_space=0),
        ]
    )
    batch = await run_collect(DatastoreCapacityCollector(), connection=si)

    assert {sample.entity_moid for sample in batch.metrics} == {"ds-1"}
    used_pct = next(
        s for s in batch.metrics if s.metric_key == "datastore.space.used_pct"
    )
    assert used_pct.value == 75.0


async def test_events_collector_advances_the_cursor_on_an_empty_batch() -> None:
    """イベントが 1 件も無くてもカーソルは前進する（同じ範囲を読み続けないため）。"""
    si = FakeServiceInstance()
    batch = await run_collect(EventsCollector(), connection=si)

    assert batch.events == ()
    assert batch.next_cursor is not None
    # イベントコレクタは破棄済み（`run_collect` も検査している）。
    assert all(collector.destroyed for collector in si.event_collectors)


async def test_events_collector_normalizes_and_advances_to_the_latest_event() -> None:
    # カーソルが無い初回は「直近 1 日」を読むので、その範囲内の時刻にする。
    now = datetime.now(timezone.utc)
    first = now - timedelta(hours=2)
    latest = now - timedelta(hours=1)
    si = FakeServiceInstance(
        events=[
            fake_event(101, event_type="VmPoweredOnEvent", created_time=first),
            fake_event(102, event_type="VmPoweredOffEvent", created_time=latest),
        ]
    )
    batch = await run_collect(EventsCollector(), connection=si)

    assert [event.vmware_key for event in batch.events] == [101, 102]
    assert [event.event_type for event in batch.events] == [
        "VmPoweredOnEvent",
        "VmPoweredOffEvent",
    ]
    # カーソルは最新イベントの時刻まで進む。
    assert batch.next_cursor == latest.isoformat()


async def test_events_collector_asks_vcenter_for_the_overlapping_window() -> None:
    """カーソルは 1 秒だけ戻して渡す（境界上のイベントを取りこぼさないため）。"""
    previous = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    si = FakeServiceInstance(
        events=[fake_event(201, created_time=previous - timedelta(seconds=30))]
    )
    batch = await run_collect(
        EventsCollector(), connection=si, previous_cursor=previous.isoformat()
    )

    assert si.event_filters[0].time.beginTime == previous - timedelta(seconds=1)
    # 範囲外のイベントは vCenter 側で落ちるので、空バッチでもカーソルは後退しない。
    assert batch.events == ()
    assert batch.next_cursor == previous.isoformat()


async def test_mock_mode_never_opens_a_connection() -> None:
    """`MOCK_MODE=true` で接続を開こうとすれば、このテストが落ちる。"""
    batch = await run_collect(
        HostQuickStatsCollector(),
        mock_mode=True,
        connection=failing_connection(AssertionError("must not connect")),
    )
    assert batch.metrics


# --- 取りきった範囲（Issue #443） ---------------------------------------------


async def test_builtin_event_collectors_claim_the_range_from_the_first_run() -> None:
    """カーソルが無い初回も 1 日前から取るので、その範囲を主張できる。"""
    si = FakeServiceInstance()
    before = datetime.now(timezone.utc)
    batch = await run_collect(EventsCollector(), connection=si)
    after = datetime.now(timezone.utc)

    assert batch.event_range is not None
    begin = si.event_filters[0].time.beginTime
    assert batch.event_range.start == begin
    assert before - timedelta(days=1) <= begin <= after - timedelta(days=1)
    assert before <= batch.event_range.end <= after


async def test_builtin_event_collectors_continue_the_range_on_the_next_run() -> None:
    previous = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    batch = await run_collect(
        EventsCollector(), connection=FakeServiceInstance(), previous_cursor=previous.isoformat()
    )

    assert batch.event_range is not None
    assert batch.event_range.start == previous - timedelta(seconds=1)
    assert batch.truncated is False


async def test_the_tasks_collector_claims_the_range_from_the_first_run() -> None:
    manager = MagicMock()
    manager.CreateCollectorForTasks.return_value.ReadNextTasks.return_value = []
    si = FakeServiceInstance()
    before = datetime.now(timezone.utc)
    with patch.object(si, "RetrieveContent", return_value=SimpleNamespace(taskManager=manager)):
        batch = await run_collect(TasksCollector(), connection=si)

    spec = manager.CreateCollectorForTasks.call_args.args[0]
    assert batch.event_range is not None
    assert batch.event_range.start == spec.time.beginTime
    assert before - timedelta(days=1) <= spec.time.beginTime
    # 範囲の終わりは取得の時刻（取得関数の endTime）を越えない。
    assert before <= batch.event_range.end <= spec.time.endTime


async def test_a_truncated_task_fetch_claims_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """タスクの並びは完了時刻の順とは限らないので、読み残した回は主張しない。"""
    previous = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    newest = previous + timedelta(minutes=5)
    row = {"occurred_at": newest, "event_type": "T", "message": "m", "vmware_key": 1}
    monkeypatch.setattr(
        "vcenter_event_assistant.collectors.tasks.fetch_task_window_blocking",
        lambda si, *, since: ([row], True),
    )

    batch = await run_collect(
        TasksCollector(), connection=FakeServiceInstance(), previous_cursor=previous.isoformat()
    )

    assert batch.event_range is None
    assert batch.next_cursor == newest.isoformat()
    # 範囲は主張しなくても、読み残しの印は付く（Issue #571）。
    assert batch.truncated is True


async def test_a_truncated_event_fetch_claims_only_up_to_the_newest_event_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """古い順に読むので、読み残しは新しい側にある。読めた最大時刻（含まない）までを主張する。"""
    previous = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    newest = previous + timedelta(minutes=5)
    row = {
        "occurred_at": newest, "event_type": "T", "message": "m", "vmware_key": 1,
    }
    monkeypatch.setattr(
        "vcenter_event_assistant.collectors.events.fetch_event_window_blocking",
        lambda si, *, since: ([row], True),
    )

    batch = await run_collect(
        EventsCollector(), connection=FakeServiceInstance(), previous_cursor=previous.isoformat()
    )

    assert batch.event_range == CollectedRange(previous - timedelta(seconds=1), newest)
    assert batch.next_cursor == newest.isoformat()
    assert batch.truncated is True


async def test_a_truncated_fetch_without_events_claims_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "vcenter_event_assistant.collectors.events.fetch_event_window_blocking",
        lambda si, *, since: ([], True),
    )
    batch = await run_collect(
        EventsCollector(), connection=FakeServiceInstance(), previous_cursor="2026-03-01T10:00:00+00:00"
    )
    assert batch.event_range is None
    assert batch.truncated is True


def test_reading_exactly_up_to_the_page_limit_is_not_truncation() -> None:
    pages = [[1] * PAGE_SIZE, [2] * PAGE_SIZE, []]
    raw, truncated = read_pages(lambda count: pages.pop(0), max_pages=2)
    assert len(raw) == 2 * PAGE_SIZE
    assert truncated is False


def test_items_left_after_the_page_limit_are_truncation() -> None:
    pages = [[1] * PAGE_SIZE, [2] * PAGE_SIZE, [3]]
    raw, truncated = read_pages(lambda count: pages.pop(0), max_pages=2)
    assert len(raw) == 2 * PAGE_SIZE, "確かめるために読んだ 1 件は返さない"
    assert truncated is True


def test_the_event_window_reports_truncation() -> None:
    from vcenter_event_assistant.collectors.events import fetch_event_window_blocking

    when = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    si = FakeServiceInstance(
        events=[fake_event(key, created_time=when + timedelta(seconds=key)) for key in range(1, 4)]
    )
    full, full_truncated = fetch_event_window_blocking(si, since=when, max_pages=1)
    assert (len(full), full_truncated) == (3, False)

    many = FakeServiceInstance(
        events=[fake_event(key, created_time=when) for key in range(1, PAGE_SIZE + 2)]
    )
    rows, truncated = fetch_event_window_blocking(many, since=when, max_pages=1)
    assert (len(rows), truncated) == (PAGE_SIZE, True)


def test_the_task_window_reports_truncation() -> None:
    from vcenter_event_assistant.collectors.tasks import fetch_task_window_blocking

    manager = MagicMock()
    manager.CreateCollectorForTasks.return_value.ReadNextTasks.side_effect = [[], ]
    si = SimpleNamespace(RetrieveContent=lambda: SimpleNamespace(taskManager=manager))
    rows, truncated = fetch_task_window_blocking(si, since=None, max_pages=1)
    assert (rows, truncated) == ([], False)

    manager.CreateCollectorForTasks.return_value.ReadNextTasks.side_effect = [["t"] * PAGE_SIZE, ["t"]]
    with patch("vcenter_event_assistant.collectors.tasks.normalize_task", return_value=None):
        rows, truncated = fetch_task_window_blocking(si, since=None, max_pages=1)
    assert truncated is True
