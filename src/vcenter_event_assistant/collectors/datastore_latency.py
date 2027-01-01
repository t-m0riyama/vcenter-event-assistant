"""データストアごとの読み取りと書き込みの遅延（Issue #563）。

規則の正本は ``docs/plans/2027-01-01-datastore-latency-and-vm-perf.md`` の 2.1〜2.3。値はホストの QueryPerf の
結果から取り出し、ここから送る要求は、インスタンスとデータストアの対応を取る 1 つだけである。

**インスタンスが URL の最後の区切りと同じ文字列であることは推測で、実機では未確認。** 外れても、完全一致だけを
認めるので、行ができないだけで、別のデータストアの値にはならない。

URL・識別子・名前・moid はログに出さない（fault の本文にも入るので、例外は型の名前だけを残す）。
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Collection, Hashable, Mapping
from datetime import datetime
from time import monotonic
from typing import Any, NamedTuple

from pyVmomi import vim
from vcenter_event_assistant_plugin_api import MetricDefinition, MetricSampleInput
from vcenter_event_assistant_plugin_api.config import get_bool

from vcenter_event_assistant.collectors.collection_deadline import collection_deadline
from vcenter_event_assistant.collectors.connection import RequestDeadline
from vcenter_event_assistant.collectors.host_perf_counters import (
    is_aggregate_perf_instance,
    round_metric_value,
)
from vcenter_event_assistant.collectors.inventory_config import read_overview

logger = logging.getLogger(__name__)

# 応答が返らなくても、データストアの要求と切断をこの秒数で終わらせる（計画書 2.2）。
REQUEST_SECONDS = 30.0
DISCONNECT_SECONDS = 5.0
# コレクタの上限までに残しておく、切断のほかの余裕。
MARGIN_SECONDS = 2.0
_REPEAT_SECONDS = 24 * 60 * 60

_URL = "summary.url"
_DESCRIPTION = "収集の幅の中の、このデータストアを使う全ホストの最大値。平均ではない。"
_READ = MetricDefinition(
    "datastore.latency.read_ms", "Datastore read latency", "ms", "Datastore",
    category="storage", description=_DESCRIPTION,
)
_WRITE = MetricDefinition(
    "datastore.latency.write_ms", "Datastore write latency", "ms", "Datastore",
    category="storage", description=_DESCRIPTION,
)
METRIC_DEFINITIONS = (_READ, _WRITE)
COUNTERS = (
    (_READ.key, ("datastore", "totalReadLatency", "average")),
    (_WRITE.key, ("datastore", "totalWriteLatency", "average")),
)

# インスタンスごとの、指標のキーから最大値への対応。
Latencies = dict[str, dict[str, float]]


def enabled(config: Mapping[str, Any]) -> bool:
    return get_bool(config, "datastore_latency_enabled", True)


class RepeatedWarnings:
    """同じ内容の警告を、収集のたびに出し続けないための記録。

    鍵（vCenter の ID と種類）ごとに、内容が変わったときと、同じまま 24 時間たったときだけ警告にする。
    """

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._last: dict[Hashable, tuple[Hashable, float]] = {}

    def level(self, key: Hashable, problem: Hashable | None) -> int | None:
        """出すログのレベル。出さないなら None。``problem`` が None なら、問題は無い。"""
        last = self._last.get(key)
        if problem is None:
            self._last.pop(key, None)
            return logging.INFO if last else None
        now = self._clock()
        if last and last[0] == problem and now - last[1] < _REPEAT_SECONDS:
            return None
        self._last[key] = (problem, now)
        return logging.WARNING


class _Datastore(NamedTuple):
    moid: str
    name: str
    identifier: str


def add_latencies(found: Latencies, entity_metrics: Any, counters: Mapping[int, str]) -> None:
    """ホスト 1 台の QueryPerf の結果を、インスタンスごとの最大に足し込む。"""
    for series in entity_metrics.value or []:
        key = counters.get(series.id.counterId)
        instance = series.id.instance
        if key is None or is_aggregate_perf_instance(instance):
            continue
        # -1 は、取れなかったサンプル。
        peak = max((sample for sample in series.value or [] if sample >= 0), default=None)
        if peak is not None:
            values = found.setdefault(instance, {})
            values[key] = max(values.get(key, peak), peak)


def _identifier(url: str | None) -> str:
    """URL の最後の区切り。実機の形を知らないうちは、表記を合わせる変換を入れない。"""
    return (url or "").rstrip("/").rpartition("/")[2]


def read_datastores(content: Any, seconds: float) -> list[_Datastore]:
    """データストアの名前と識別子を、``seconds`` 秒で必ず終わる 1 つの要求で読む。

    ``RequestDeadline`` が接続を開き直すので、ほかの要求が済んだ後に呼ぶ。
    """
    with RequestDeadline(content.propertyCollector._stub, seconds):
        rows, _ = read_overview(
            content, {vim.Datastore: ("name", _URL)},
            deadline=monotonic() + seconds, timeout_error=TimeoutError,
        )
    return [
        _Datastore(row.ref._moId, row.get("name") or row.ref._moId, _identifier(row.get(_URL)))
        for row in rows
    ]


class Match(NamedTuple):
    matched: list[_Datastore]
    # 合うデータストアの無いインスタンスと、同じ識別子のデータストアが 2 つ以上あるインスタンス。
    unmatched: list[str]
    ambiguous: list[str]


def match_datastores(datastores: list[_Datastore], instances: Collection[str]) -> Match:
    """識別子がインスタンスと完全に一致し、ほかと重ならないデータストアを選ぶ。"""
    # 識別子の無いデータストアは、対応の相手にも、重なりにも数えない。
    counts = Counter(datastore.identifier for datastore in datastores if datastore.identifier)
    matched = [
        datastore for datastore in datastores
        if counts[datastore.identifier] == 1 and datastore.identifier in instances
    ]
    return Match(
        matched,
        unmatched=[instance for instance in instances if not counts[instance]],
        ambiguous=[instance for instance in instances if counts[instance] > 1],
    )


def collector_read_end() -> float | None:
    """読み取りを終える時刻。コレクタの上限が先に来て、取れた行まで失わないようにする。"""
    end = collection_deadline.get()
    return None if end is None else end - DISCONNECT_SECONDS - MARGIN_SECONDS


def _request_seconds(end: float | None) -> float:
    """要求に使える秒数。``end`` は、VM の常時の取得が有効な回の、予算とコレクタの上限の早い方。"""
    if end is None:
        end = collector_read_end()
    return REQUEST_SECONDS if end is None else min(REQUEST_SECONDS, end - monotonic())


def datastore_samples(
    content: Any,
    latencies: Latencies,
    *,
    sampled_at: datetime,
    vcenter_id: Any,
    warnings: RepeatedWarnings,
    end: float | None = None,
) -> list[MetricSampleInput]:
    """対応の取れたデータストアの行を返す。失敗しても例外にせず、行を無しにする。"""
    if not latencies:
        return []
    seconds = _request_seconds(end)
    if seconds <= 0:
        if level := warnings.level((vcenter_id, "read"), "no time left"):
            logger.log(
                level, "datastore latency read skipped vcenter_id=%s: no time left before the %s", vcenter_id,
                "collector timeout" if end is None else "collector timeout or the end of the read budget",
            )
        return []
    try:
        datastores = read_datastores(content, seconds)
    except Exception as exc:
        error = type(exc).__name__
        if level := warnings.level((vcenter_id, "read"), error):
            logger.log(level, "datastore latency read failed vcenter_id=%s error=%s", vcenter_id, error)
        return []
    if level := warnings.level((vcenter_id, "read"), None):
        logger.log(level, "datastore latency read recovered vcenter_id=%s", vcenter_id)

    match = match_datastores(datastores, latencies)
    matched, unmatched, ambiguous = match.matched, len(match.unmatched), len(match.ambiguous)
    problem = (unmatched, ambiguous) if unmatched or ambiguous else None
    if level := warnings.level((vcenter_id, "match"), problem):
        logger.log(
            level, "datastore latency vcenter_id=%s instances=%d matched=%d unmatched=%d ambiguous=%d",
            vcenter_id, len(latencies), len(matched), unmatched, ambiguous,
        )
    return [
        definition.at(
            sampled_at=sampled_at, entity_moid=datastore.moid, entity_name=datastore.name,
            value=round_metric_value(definition.key, latencies[datastore.identifier][definition.key]),
        )
        for datastore in matched
        for definition in METRIC_DEFINITIONS
        if definition.key in latencies[datastore.identifier]
    ]
