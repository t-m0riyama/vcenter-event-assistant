"""Built-in collectors exposed through the same contract as external plugins."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, Callable

from vcenter_event_assistant_plugin_api import (
    CollectionBatch,
    CollectionContext,
    CollectorManifest,
    EventInput,
    MetricDefinition,
    MetricSampleInput,
)
from vcenter_event_assistant_plugin_api.blocking import run_blocking
from vcenter_event_assistant_plugin_api.collector import (
    CollectorBase,
    EventCollector,
    FetchedEvents,
    MetricCollector,
)
from vcenter_event_assistant_plugin_api.cursors import TimestampCursor

from vcenter_event_assistant.collectors import datastore_latency, vm_perf


def _metric(row: dict[str, Any]) -> MetricSampleInput:
    return MetricSampleInput(
        sampled_at=row["sampled_at"],
        entity_type=row["entity_type"],
        entity_moid=row["entity_moid"],
        entity_name=row["entity_name"],
        metric_key=row["metric_key"],
        value=float(row["value"]),
    )


# カーソルが無いときは 1 日前から取る（取得関数の既定と同じ）。範囲の始まりが分かるので、
# 初回から取りこぼさずに取った範囲を主張できる。
_BUILTIN_EVENT_CURSOR = TimestampCursor(default_lookback=timedelta(days=1))


def _fetched(rows: list[dict[str, Any]], truncated: bool, *, ordered_by_time: bool = True) -> FetchedEvents:
    """読み残した回は、古い順に読めた分の最大時刻（含まない）までを取りきった範囲とする。

    ``ordered_by_time=False``（並びが時刻の順とは限らない情報源）では、読み残した回は主張しない。
    """
    events = tuple(_event(row) for row in rows)
    if not truncated:
        return FetchedEvents(events)
    if not ordered_by_time:
        return FetchedEvents(events, complete=False)
    return FetchedEvents(
        events,
        complete=False,
        covered_until=max((event.occurred_at for event in events), default=None),
    )


def _event(row: dict[str, Any]) -> EventInput:
    return EventInput(
        occurred_at=row["occurred_at"],
        event_type=row["event_type"],
        message=row["message"],
        vmware_key=int(row["vmware_key"]),
        severity=row.get("severity"),
        user_name=row.get("user_name"),
        entity_name=row.get("entity_name"),
        entity_type=row.get("entity_type"),
        chain_id=row.get("chain_id"),
        entity_moid=row.get("entity_moid"),
        entities=row.get("entities", ()),
        arguments=tuple(row.get("arguments", ())),
        fault_type=row.get("fault_type"),
    )


class EventsCollector(EventCollector):
    """vCenter のイベント。

    カーソルの decode / 1 秒のオーバーラップ / 取りきった範囲は基底が行う。収集は
    :meth:`fetch_window`（``fetch_event_window_blocking``）を通り、``fetch`` は直接呼ぶ
    利用者のために残している。
    """

    cursor = _BUILTIN_EVENT_CURSOR
    claims_event_range = True

    manifest = CollectorManifest(
        id="builtin.vcenter.events",
        display_name="vCenter Events",
        version="1.0.0",
        data_kinds=frozenset({"event"}),
        default_interval_seconds=120,
        description=(
            "vCenter のイベント（タスク・アラーム・ログインなど）を、前回取り込んだ"
            "続きから取得します。イベントタブ・要注目スコア・アラート・ダイジェスト・"
            "チャットのすべてがこのデータを使うため、無効にするとイベント側の情報が"
            "更新されなくなります。"
        ),
    )

    def fetch(
        self, si: Any, context: CollectionContext, *, since: datetime | None
    ) -> tuple[EventInput, ...]:
        from vcenter_event_assistant.collectors.events import (
            fetch_events_from_connection_blocking,
        )

        rows, _ = fetch_events_from_connection_blocking(si, since=since)
        return tuple(_event(row) for row in rows)

    def fetch_window(
        self, si: Any, context: CollectionContext, *, since: datetime | None
    ) -> FetchedEvents:
        from vcenter_event_assistant.collectors.events import fetch_event_window_blocking

        return _fetched(*fetch_event_window_blocking(si, since=since))

    def fetch_mock(
        self, context: CollectionContext, *, since: datetime | None
    ) -> tuple[EventInput, ...]:
        from vcenter_event_assistant.mocks.mock_collectors import (
            fetch_mock_events_blocking,
        )

        rows, _ = fetch_mock_events_blocking(since=since)
        return tuple(_event(row) for row in rows)


class TasksCollector(EventCollector):
    """vCenter の完了したタスク。"""

    cursor = _BUILTIN_EVENT_CURSOR
    claims_event_range = True

    manifest = CollectorManifest(
        id="builtin.vcenter.tasks",
        display_name="vCenter Tasks",
        version="1.0.0",
        data_kinds=frozenset({"event"}),
        default_interval_seconds=120,
        description=(
            "vCenter で完了したタスクの結果と所要時間を取り込みます。成功・失敗・"
            "キャンセルが対象です。タスクの結果の取り込みが不要な場合は無効にできます。"
        ),
    )

    def fetch(
        self, si: Any, context: CollectionContext, *, since: datetime | None
    ) -> tuple[EventInput, ...]:
        from vcenter_event_assistant.collectors.tasks import (
            fetch_tasks_from_connection_blocking,
        )

        rows, _ = fetch_tasks_from_connection_blocking(si, since=since)
        return tuple(_event(row) for row in rows)

    def fetch_window(
        self, si: Any, context: CollectionContext, *, since: datetime | None
    ) -> FetchedEvents:
        from vcenter_event_assistant.collectors.tasks import fetch_task_window_blocking

        # タスクは完了時刻で絞るが、並びはキュー（開始）の順かもしれない。後に始まって先に
        # 完了したタスクが切れ目の後に残りうるので、読み残した回は範囲を主張しない。
        rows, truncated = fetch_task_window_blocking(si, since=since)
        return _fetched(rows, truncated, ordered_by_time=False)

    def fetch_mock(
        self, context: CollectionContext, *, since: datetime | None
    ) -> tuple[EventInput, ...]:
        from vcenter_event_assistant.mocks.mock_collectors import (
            fetch_mock_tasks_blocking,
        )

        return tuple(_event(row) for row in fetch_mock_tasks_blocking(since))


QUICKSTATS = (
    MetricDefinition(
        "host.cpu.usage_pct", "Host CPU usage", "%", "HostSystem", category="cpu"
    ),
    MetricDefinition(
        "host.mem.usage_pct", "Host memory usage", "%", "HostSystem", category="memory"
    ),
)
PERFORMANCE = tuple(
    MetricDefinition(key, label, unit, "HostSystem", category=category)
    for key, label, unit, category in (
        ("host.net.errors_rx_total", "Network receive errors", "count", "network"),
        ("host.net.errors_tx_total", "Network transmit errors", "count", "network"),
        ("host.net.dropped_rx_total", "Network receive drops", "count", "network"),
        ("host.net.dropped_tx_total", "Network transmit drops", "count", "network"),
        ("host.net.bytes_rx_kbps", "Network receive throughput", "kbps", "network"),
        ("host.net.bytes_tx_kbps", "Network transmit throughput", "kbps", "network"),
        ("host.net.usage_kbps", "Network usage", "kbps", "network"),
        ("host.disk.usage_kbps", "Disk I/O rate", "kbps", "disk"),
        ("host.disk.read_kbps", "Disk read throughput", "kbps", "disk"),
        ("host.disk.write_kbps", "Disk write throughput", "kbps", "disk"),
    )
)
DATASTORE = (
    MetricDefinition(
        "datastore.space.used_pct",
        "Datastore used space",
        "%",
        "Datastore",
        category="storage",
    ),
    MetricDefinition(
        "datastore.space.used_bytes",
        "Datastore used bytes",
        "bytes",
        "Datastore",
        category="storage",
    ),
)


class _MetricCollector(MetricCollector):
    """組み込みのメトリクスコレクタに共通の形。

    接続の開閉・スレッドへの退避・``mock_mode`` の分岐は基底が持つ。ここで足すのは
    「行の辞書を返す既存のブロッキング関数を呼ぶ」ことだけである。
    """

    abstract = True

    blocking_function: Callable[[Any], list[dict[str, Any]]]
    mock_keys: frozenset[str]

    def sample(
        self, si: Any, context: CollectionContext
    ) -> tuple[MetricSampleInput, ...]:
        return tuple(_metric(row) for row in self.blocking_function(si))

    def sample_mock(self, context: CollectionContext) -> tuple[MetricSampleInput, ...]:
        from vcenter_event_assistant.mocks.mock_collectors import (
            sample_mock_hosts_blocking,
        )

        return tuple(
            _metric(row)
            for row in sample_mock_hosts_blocking()
            if row["metric_key"] in self.mock_keys
        )


class HostQuickStatsCollector(_MetricCollector):
    from vcenter_event_assistant.collectors.perf import (
        sample_host_quickstats_from_connection_blocking,
    )

    blocking_function = staticmethod(sample_host_quickstats_from_connection_blocking)

    manifest = CollectorManifest(
        "builtin.vcenter.host_quickstats",
        "Host quickStats",
        "1.0.0",
        data_kinds=frozenset({"metric"}),
        metric_definitions=QUICKSTATS,
        description=(
            "ESXi ホストの CPU 利用率とメモリ利用率を vCenter の quickStats から"
            "取得します。負荷の軽い呼び出しで、グラフタブと概要ダッシュボードの"
            "基本指標になります。"
        ),
    )
    mock_keys = frozenset(d.key for d in QUICKSTATS)


class HostPerformanceCollector(_MetricCollector):
    from vcenter_event_assistant.collectors.perf import (
        sample_host_performance_from_connection_blocking,
    )

    blocking_function = staticmethod(sample_host_performance_from_connection_blocking)

    manifest = CollectorManifest(
        "builtin.vcenter.host_performance",
        "Host PerformanceManager",
        "1.0.0",
        data_kinds=frozenset({"metric"}),
        metric_definitions=PERFORMANCE,
        description=(
            "ESXi ホストのネットワーク（送受信エラー・破棄・スループット）とディスク"
            "（使用率・読み書きスループット）の統計を PerformanceManager から取得します。"
            "quickStats より項目が多く、ネットワークやストレージの不調を追うときに使います。"
        ),
    )
    mock_keys = frozenset(d.key for d in PERFORMANCE)


class DatastoreCapacityCollector(_MetricCollector):
    from vcenter_event_assistant.collectors.datastore_metrics import (
        sample_datastore_metrics_blocking,
    )

    blocking_function = staticmethod(sample_datastore_metrics_blocking)

    manifest = CollectorManifest(
        "builtin.vcenter.datastore_capacity",
        "Datastore capacity",
        "1.0.0",
        data_kinds=frozenset({"metric"}),
        metric_definitions=DATASTORE,
        description=(
            "データストアの使用容量を、使用率（%）と使用バイト数の 2 つで取得します。"
            "空き容量の逼迫を監視するアラートやグラフの元データになります。"
        ),
    )
    mock_keys = frozenset(d.key for d in DATASTORE)


class HostTopVmCollector(MetricCollector):
    manifest = CollectorManifest(
        "builtin.vcenter.host_top_vms",
        "Host contention and top VMs",
        "1.0.0",
        data_kinds=frozenset({"metric"}),
        metric_definitions=vm_perf.METRIC_DEFINITIONS,
        description=(
            "ESXi ホストの CPU Ready・メモリ状態・ディスク最大遅延を取得し、"
            "高負荷のホストでは CPU 待ち・メモリ圧迫・ディスク遅延の大きい VM を記録します。"
            "データストアごとの読み書きの遅延も記録します（全ホストの最大。実機では未確認）。"
            "設定で有効にすると、ホストの負荷にかかわらず、電源の入った VM の CPU 待ち・メモリ圧迫・"
            "ディスク遅延を記録します（既定は無効。実機では未確認）。"
        ),
    )

    def __init__(self) -> None:
        super().__init__()
        self._warnings = datastore_latency.RepeatedWarnings()

    def disconnect_limit(self, config: Mapping[str, Any]) -> float | None:
        """切断の上限の秒数（``plugins/runtime.py`` だけが読む。plugin-api の契約ではない）。"""
        # 両方を読み、どちらの誤りも接続の前に分かるようにする。
        readings = (datastore_latency.enabled(config), vm_perf.vm_metrics_enabled(config))
        return datastore_latency.DISCONNECT_SECONDS if any(readings) else None

    def _read(self, si: Any, context: CollectionContext) -> vm_perf.Reading:
        return vm_perf.sample_host_top_vms(
            si, context.config, vcenter_id=context.target.id, warnings=self._warnings,
        )

    async def collect(self, context: CollectionContext) -> CollectionBatch:
        """``MetricCollector.collect`` と同じ流れで、対象の VM を絞ったか打ち切った回に印を付ける。"""
        if context.mock_mode:
            reading = self._read_mock(context)
        else:
            async with context.open_vcenter_connection() as si:
                reading = await run_blocking(self._read, si, context)
        return CollectionBatch(metrics=reading.rows, truncated=reading.truncated)

    def sample(self, si: Any, context: CollectionContext) -> tuple[MetricSampleInput, ...]:
        return self._read(si, context).rows

    def _read_mock(self, context: CollectionContext) -> vm_perf.Reading:
        return vm_perf.sample_mock_host_top_vms(context.config, vcenter_name=context.target.name)

    def sample_mock(self, context: CollectionContext) -> tuple[MetricSampleInput, ...]:
        return self._read_mock(context).rows


def builtin_collectors() -> tuple[CollectorBase, ...]:
    return (
        EventsCollector(),
        TasksCollector(),
        HostQuickStatsCollector(),
        HostPerformanceCollector(),
        DatastoreCapacityCollector(),
        HostTopVmCollector(),
    )
