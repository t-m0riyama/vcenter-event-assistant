"""登録済みの vCenter の性能値の返り方を確かめ、件数・形・時間だけを表示する（Issue #563 の PR B1・B2）。

``--datastores`` は、ホストの ``datastore.*`` のインスタンスと、データストアの URL の対応が取れるかを 1 回だけ読む。
``--vms N`` は、N 台までの VM の 4 つの指標が返るかを、本体と同じ大きさの組で読む。N は少なく始める。
``--compare`` を足すと、判定の後で、1 組の大きさを変えた QueryPerf の時間も読む。
読み取りと対応は本体（``collectors/vm_perf.py``・``collectors/datastore_latency.py``）を呼ぶ。vCenter にも DB にも
書き込まない。名前・moid・URL・識別子は出さず、形は文字と数字をすべて ``x`` に置き換える。行の頭の ``[8-2]`` などは、
計画書 docs/plans/2027-01-01-datastore-latency-and-vm-perf.md の章と項目の番号である。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections import Counter
from collections.abc import Callable
from time import monotonic
from typing import TYPE_CHECKING, Any, NamedTuple

from pyVmomi import vim

from vcenter_event_assistant.collectors import datastore_latency, vm_perf
from vcenter_event_assistant.collectors.host_perf_counters import (
    is_aggregate_perf_instance,
    realtime_interval_id,
)
from vcenter_event_assistant.collectors.inventory_config import read_overview
from vcenter_event_assistant.plugins.runtime import _disconnect_within
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

if TYPE_CHECKING or __package__:
    from . import _probe_vcenter as lib
    from ._probe_vcenter import _find_vcenter, connect as _connect
else:
    import _probe_vcenter as lib
    from _probe_vcenter import _find_vcenter, connect as _connect

_LIMIT = datastore_latency.REQUEST_SECONDS
# 形にそのまま残す文字。ほかは、文字と数字を x に、残りを ? にする。
_SEPARATORS = frozenset("-_.:/%+ ")
# summary.type は自由な文字列なので、知っている種別だけを出す。
_KINDS = {
    kind.casefold(): kind for kind in ("VMFS", "NFS", "NFS41", "vSAN", "vVol", "VFFS", "CIFS", "PMEM")
}
_SHAPE_CHARS = 100
_NOT_KEPT = "session_not_kept（接続を開き直した後に、同じログインが続いたことを確かめられない）"
_DIRECTIONS = tuple(zip(("read", "write"), (key for key, _ in datastore_latency.COUNTERS), strict=True))

# 1 回の実行で送る VM の QueryPerf の、組の大きさごとの上限。本体の大きさで対象を全部読む。計画書 3.2 のほかの大きさは、
# ``--compare`` のときだけ、時間を比べる分を読む。
_QUERY_LIMITS = {10: 10, 200: 10} | {vm_perf.VMS_PER_QUERY: 80}
# 続けてこの回数だけ失敗したら、残りの組を送らない。
_FAILURES_IN_A_ROW = 3
# 属性を読み始めてから、VM の読み取りを終えるまでの秒数。本体の既定の予算から、データストアの分を引く。
_VM_SECONDS = vm_perf._Options.from_config({}).read_budget_seconds - datastore_latency.REQUEST_SECONDS


class _Stopped(Exception):
    """続けられない失敗。残りの性能値とデータストアの読み取りを送らない（ログインの確認とログアウトは送る）。"""


def _stage[T](name: str, read: Callable[[], T]) -> T:
    try:
        return read()
    except Exception as exc:
        raise _Stopped(f"{type(exc).__name__} stage={name}") from None


def _shape(text: str) -> str:
    shape = "".join("x" if char.isalnum() else char if char in _SEPARATORS else "?" for char in text)
    letters = "lower" if text.islower() else "upper" if text.isupper() else (
        "mixed" if any(char.isalpha() for char in text) else "none")
    if len(shape) > _SHAPE_CHARS:
        shape = shape[:_SHAPE_CHARS] + "…"
    return f'"{shape}" length={len(text)} letters={letters}'


class _Perf:
    """本体に渡す perfManager の包み。本体が捨てる QueryPerf の失敗を、型の名前だけ控える。"""

    def __init__(self, perf: Any) -> None:
        self._perf = perf
        self.errors: Counter[str] = Counter()
        # 間隔の問い合わせの失敗。本体は既定の 20 秒で続けるので、読めなかったホストには数えない。
        self.interval_errors: Counter[str] = Counter()
        # 続きの要求も同じ結果になる失敗の、型の名前。
        self.interval_fatal: str | None = None
        self.fatal: str | None = None
        self.slowest = 0.0

    def QueryPerfProviderSummary(self, host: Any) -> Any:
        try:
            return self._perf.QueryPerfProviderSummary(host)
        except Exception as exc:
            self.interval_errors[type(exc).__name__] += 1
            if lib.is_fatal(exc):
                self.interval_fatal = type(exc).__name__
            raise

    def QueryPerf(self, *, querySpec: Any) -> Any:
        started = monotonic()
        try:
            return self._perf.QueryPerf(querySpec=querySpec)
        except Exception as exc:
            self.errors[type(exc).__name__] += 1
            if lib.is_fatal(exc):
                self.fatal = type(exc).__name__
            raise
        finally:
            self.slowest = max(self.slowest, monotonic() - started)


def _host_state(props: dict[str, Any] | None) -> str:
    """本体が読むホストか。読まないホストは、切断中と、見えない・属性を読めない（権限など）を分ける。"""
    if props is not None and vm_perf._is_readable_host(props):
        return "readable"
    unreadable = props is None or props.get("runtime.connectionState") in (None, "connected")
    return "unreadable" if unreadable else "disconnected"


class _HostValues:
    """本体と同じホストに、本体と同じ要求を 1 台ずつ送り、``datastore.*`` の値の返り方を数える。"""

    def __init__(self, content: Any) -> None:
        started = monotonic()
        hosts, _ = _stage("host_properties", lambda: vm_perf._read_properties(content))
        self.visible, self.queried = len(hosts), 0
        self.disconnected = self.unreadable = 0
        self.latencies: datastore_latency.Latencies = {}
        # (指標のキー, インスタンス) から、サンプルが 1 点でも返ったかへの対応。
        self.seen: dict[tuple[str, str], bool] = {}
        self.series: Counter[str] = Counter()
        self.aggregates: Counter[str] = Counter()
        manager = content.perfManager
        counter_ids = _stage("perf_counters", lambda: vm_perf._counter_ids(manager))
        requested = vm_perf._host_counter_specs(counter_ids)
        self.counters = {
            counter_ids[counter]: key for key, counter in datastore_latency.COUNTERS if counter in counter_ids
        }
        self.perf = _Perf(manager)
        window = vm_perf._Options.from_config({}).window_seconds
        for host, props in hosts.items():
            if (state := _host_state(props)) != "readable":
                self.unreadable += state == "unreadable"
                self.disconnected += state == "disconnected"
                continue
            if self.perf.fatal:
                continue
            self.queried += 1
            interval = realtime_interval_id(self.perf, host)  # type: ignore[arg-type]
            for result in vm_perf._query_perf(
                self.perf, [host], requested, interval, window, host_moid=host._moId  # type: ignore[arg-type]
            ):
                self._add(result)
        self.seconds = monotonic() - started

    def _add(self, result: Any) -> None:
        datastore_latency.add_latencies(self.latencies, result, self.counters)
        for series in result.value or []:
            key, instance = self.counters.get(series.id.counterId), series.id.instance
            if key is None:
                continue
            self.series[key] += 1
            if is_aggregate_perf_instance(instance):
                self.aggregates[key] += 1
            else:
                self.seen[key, instance] = self.seen.get((key, instance), False) or bool(series.value)

    @property
    def instances(self) -> set[str]:
        return {instance for _, instance in self.seen}

    def lines(self) -> list[str]:
        perf = self.perf
        lines = [
            f"[8-1] hosts visible={self.visible} queried={self.queried} disconnected={self.disconnected}"
            f" unreadable={self.unreadable} failed={perf.errors.total()} errors={lib.fault_names(perf.errors)}"
            f" interval_failed={perf.interval_errors.total()} interval_errors={lib.fault_names(perf.interval_errors)}"
            f" seconds={self.seconds:.3f} query_seconds_max={self.perf.slowest:.3f}"
        ]
        for key, (_, name, _) in datastore_latency.COUNTERS:
            found = {instance: sampled for (seen, instance), sampled in self.seen.items() if seen == key}
            values = [self.latencies[item][key] for item in found if key in self.latencies.get(item, {})]
            without = [sampled for item, sampled in found.items() if key not in self.latencies.get(item, {})]
            lines.append(
                f"[8-4] instances counter={name} defined={'yes' if key in self.counters.values() else 'no'}"
                f" series={self.series[key]} aggregate={self.aggregates[key]} distinct={len(found)}"
                f" valid={len(values)} positive={sum(value > 0 for value in values)}"
                f" zero={sum(value == 0 for value in values)}"
                f" only_minus_one={sum(without)} no_sample={len(without) - sum(without)}"
            )
        return [*lines, *lib.counted("[8-1] instance_shape", lambda: map(_shape, self.instances))]


def _read_path(content: Any, path: str) -> tuple[dict[str, Any] | None, str | None]:
    """1 つのパスだけを読み、値と、続きの要求を送れない失敗の型の名前を返す。拒まれても、ほかのパスの結果は残る。"""
    copy, recorder = lib.recording(content)
    read = lib.limited_read(
        content, _LIMIT, lambda deadline: read_overview(copy, {vim.Datastore: (path,)}, deadline=deadline)[0]
    )
    line = f"[8-2] path {path} {read.status}"
    values = None
    if read.value is not None:
        values = {row.ref._moId: row.props[path] for row in read.value if row.props.get(path)}
        line += f" objects={len(read.value)} values={len(values)} faults={lib.fault_names(recorder.faults)}"
    lib.emit(f"{line} seconds={read.seconds:.3f}")
    return values, read.error if read.fatal else None


def _bare(text: str) -> str:
    return "".join(filter(str.isalnum, text)).casefold()


def _contains(one: str, two: str) -> bool:
    """片方がもう片方を含むか。短い文字列は、たまたま含まれるので比べない。"""
    return min(len(one), len(two)) >= 8 and (one in two or two in one)


class _Candidate(NamedTuple):
    """対応の取れないインスタンスと見比べる、データストア 1 つ分の文字列。"""

    kind: str
    name: str
    moid: str
    identifier: str
    info_identifier: str
    url_parts: list[str]


# 近さの種類。上から順に見て、最初に当てはまるものを出す。手掛かりを出すだけで、対応の数には入れない。
_DIFFERENCES: tuple[tuple[str, Callable[[str, _Candidate], bool]], ...] = (
    ("name", lambda text, found: text == found.name),
    ("moid", lambda text, found: text == found.moid),
    ("info_url", lambda text, found: text == found.info_identifier),
    ("url_part", lambda text, found: text in found.url_parts),
    ("case", lambda text, found: text.casefold() == found.identifier.casefold()),
    ("separators", lambda text, found: _bare(text) == _bare(found.identifier) != ""),
    ("part", lambda text, found: _contains(text, found.identifier)),
    ("part_without_separators", lambda text, found: _contains(_bare(text), _bare(found.identifier))),
)


def _difference(instance: str, candidates: list[_Candidate]) -> str:
    for label, near in _DIFFERENCES:
        if kinds := {found.kind for found in candidates if near(instance, found)}:
            return f"difference={label} near_type={','.join(sorted(kinds))}"
    return "difference=none near_type=-"


def _match_line(label: str, instances: int, match: datastore_latency.Match) -> str:
    return (
        f"[8-2] match {label} instances={instances} matched={len(match.matched)}"
        f" unmatched={len(match.unmatched)} ambiguous={len(match.ambiguous)}"
    )


def _state(counts: Counter[str], unmatched: int) -> str:
    """1 つの種別の対応が取れたか。合う相手の無いデータストアは、外れたインスタンスが残るときだけ疑う。"""
    if not counts:
        return "none"
    suspect = counts["ambiguous"] + counts["no_url"] + (counts["no_instance"] if unmatched else 0)
    if suspect:
        return "partial" if counts["matched"] else "no"
    if not counts["read"] or not counts["write"]:
        return "no_write" if counts["read"] else "no_read" if counts["write"] else "no_value"
    return "yes"


def _verdict(hosts: _HostValues, states: dict[str, str], unmatched: int, *, readable: bool) -> tuple[str, int]:
    """受け入れ条件 1 の判定と終了コード。種別かホストが 1 つも無いことは、失敗にしない。"""
    found = set(states.values())
    if not readable or hosts.perf.errors or hosts.unreadable:
        return "failed（読めなかった分がある）", 1
    if not hosts.queried:
        return "unverified（接続中のホストが無い）", 0
    if found & {"no", "partial"}:
        return "not_matched（対応の取れないデータストアがある）", 1
    if unmatched and "none" in found:
        return "not_matched（見えるデータストアと合わない値がある）", 1
    if found & {"no_value", "no_read", "no_write"}:
        return "no_value（読み取りか書き込みの値が返らず、確かめられない）", 1
    if "none" in found:
        return "unverified（VMFS か NFS が 1 つも見えず、その分は確かめられていない）", 0
    return "ok", 0


def _print_verdict(label: str, verdict: str, details: str) -> None:
    name, _, reason = verdict.partition("（")
    lib.emit(f"[{label}] verdict={name} {details}" + (f"（{reason}" if reason else ""))


def _probe(content: Any, login: tuple[str | None, str]) -> int:
    # 本体と同じく、ここまでは元の接続のまま読み、データストアの要求で初めて開き直す。
    hosts = _HostValues(content)
    lib.emit(*hosts.lines())
    if hosts.perf.fatal:
        raise _Stopped(f"{hosts.perf.fatal} stage=host_values")
    read = lib.timed_read(_LIMIT, lambda _deadline: datastore_latency.read_datastores(content, _LIMIT))
    count = "unread" if read.value is None else len(read.value)
    lib.emit(f"[8-3] datastore_read {read.status} objects={count} {read.timing}")
    session = lib.session_line(content, login, _LIMIT, "8-3")
    lib.emit(session)
    datastores = read.value or []
    valued = datastore_latency.match_datastores(datastores, hosts.latencies)
    returned = datastore_latency.match_datastores(datastores, hosts.instances)
    if read.value is not None:
        lib.emit(
            _match_line("scope=with_value", len(hosts.latencies), valued),
            _match_line("scope=all", len(hosts.instances), returned),
        )
    # 読めなかったときは、どのインスタンスも「合わない」とは言えない。
    unmatched = [] if read.value is None else returned.unmatched
    if read.fatal:
        raise _Stopped(f"{read.error} stage=datastores")
    kinds, fatal = _read_path(content, "summary.type")
    if fatal:
        raise _Stopped(f"{fatal} stage=datastore_kinds")

    def status(found: Any) -> str:
        if not found.identifier:
            return "no_url"
        if found in valued.matched:
            return "matched"
        if found in returned.matched:
            return "no_value"
        return "ambiguous" if found.identifier in returned.ambiguous else "no_instance"

    def kind_of(moid: str) -> str:
        return "unread" if not kinds or moid not in kinds else _KINDS.get(str(kinds[moid]).casefold(), "other")

    by_kind: dict[str, Counter[str]] = {}
    for found in datastores:
        counts = by_kind.setdefault(kind_of(found.moid), Counter())
        counts.update(["datastores", status(found)])
        if found in valued.matched:
            counts.update(name for name, key in _DIRECTIONS if key in hosts.latencies[found.identifier])
    names = ("datastores", "matched", "ambiguous", "no_value", "no_instance", "no_url", "read", "write")
    for kind, counts in sorted(by_kind.items()):
        lib.emit(f"[8-2] match type={kind} " + " ".join(f"{name}={counts[name]}" for name in names))
    readable = read.value is not None and kinds is not None and "unread" not in by_kind
    states = {
        kind: _state(by_kind.get(kind, Counter()), len(unmatched)) if readable or kind in by_kind else "unread"
        for kind in ("VMFS", "NFS")
    }
    verdict, code = _verdict(hosts, states, len(unmatched), readable=readable)
    if code == 0 and not session.endswith("=kept"):
        verdict, code = _NOT_KEPT, 1
    _print_verdict(
        "3.3-2", verdict, f"vmfs={states['VMFS']} nfs={states['NFS']}"
        f" unmatched_instances={'unread' if read.value is None else len(unmatched)}"
        f" failed_hosts={hosts.perf.errors.total()} unreadable_hosts={hosts.unreadable}"
    )

    # ここから後は材料だけなので、どう失敗しても、判定と終了コードは変えない。
    lib.emit("== 内訳")
    summary, fatal = _read_path(content, "summary.url")
    info = _read_path(content, "info.url")[0] if fatal is None else None
    identify = datastore_latency._identifier
    if info is None:
        lib.emit("[8-2] match source=info.url unread")
    else:
        by_info = [datastore_latency._Datastore(moid, "", identify(url)) for moid, url in info.items()]
        match = datastore_latency.match_datastores(by_info, hosts.instances)
        lib.emit(_match_line("source=info.url scope=all", len(hosts.instances), match))
    everything = {found.moid for found in datastores}.union(kinds or (), summary or (), info or ())
    for kind in sorted(set(map(kind_of, everything))):
        moids = [moid for moid in everything if kind_of(moid) == kind]
        readings = {
            name: "unread" if values is None else str(sum(moid in values for moid in moids))
            for name, values in (("summary_url", summary), ("info_url", info))
        }
        readings |= {"same": "unread", "same_identifier": "unread"}
        if summary is not None and info is not None:
            both = [(summary[moid], info[moid]) for moid in moids if moid in summary and moid in info]
            readings["same"] = str(sum(one == two for one, two in both))
            readings["same_identifier"] = str(sum(identify(one) == identify(two) for one, two in both))
        lib.emit(f"[8-2] url type={kind} " + " ".join(f"{name}={value}" for name, value in readings.items()))
        for source, values in (("summary.url", summary or {}), ("info.url", info or {})):
            found_urls = [values[moid] for moid in moids if moid in values]
            lib.emit(
                *lib.counted(f"[8-2] identifier_shape type={kind} source={source}", lambda: (
                    _shape(identify(url)) for url in found_urls
                )),
                *lib.counted(f"[8-2] url_shape type={kind} source={source}", lambda: (
                    f"{_shape(url)} slashes={url.count('/')}" for url in found_urls
                )),
            )
    candidates = []
    for found in datastores:
        pair = [(values or {}).get(found.moid, "") for values in (summary, info)]
        candidates.append(_Candidate(
            kind_of(found.moid), found.name, found.moid, found.identifier, identify(pair[1]),
            [part for url in pair for part in url.split("/")],
        ))
    lib.emit(
        *lib.counted("[8-1] unmatched_instance_shape", lambda: map(_shape, unmatched)),
        *lib.counted("[8-2] unmatched_instance", lambda: (
            _difference(item, candidates) for item in unmatched
        )),
    )
    return code


class _VmPerf:
    """本体に渡す perfManager の包み。VM の QueryPerf ごとに、台数・時間・結果の 1 行をその場で出す。

    本体は、失敗しても残りの組を送る。続けても同じ結果になる失敗と、続いた失敗の後は、ここで送るのをやめる。
    """

    def __init__(self, perf: Any, size: int, end: float) -> None:
        self._perf, self._size, self._end = perf, size, end
        self._stub = perf._stub
        self.sent = self._streak = 0
        self.errors: Counter[str] = Counter()
        # やめた理由。締め切りなら budget、続いた失敗なら failures、続けられない失敗ならその型の名前。
        self.stopped = "-"
        # 読めた問い合わせの、VM の数ごとの時間（ミリ秒）。
        self.ms: dict[int, list[int]] = {}

    def QueryPerf(self, *, querySpec: Any) -> Any:
        if self.stopped != "-":
            raise _Stopped(self.stopped)
        vms, reconnect = len(querySpec), "no" if self._stub.pool else "yes"
        self.sent += 1
        started = monotonic()
        try:
            result = self._perf.QueryPerf(querySpec=querySpec)
        except Exception as exc:
            ms = round((monotonic() - started) * 1000)
            self._line(vms, ms, "series=- samples=- json_bytes=-", reconnect, self._failed(exc))
            raise
        ms = round((monotonic() - started) * 1000)
        self._streak = 0
        self.ms.setdefault(vms, []).append(ms)
        series = [one for entity in result or [] for one in entity.value or []]
        try:
            size = str(lib.json_size(result))
        except Exception as exc:
            size = f"unknown:{type(exc).__name__}"
        answer = f"series={len(series)} samples={sum(len(one.value or []) for one in series)} json_bytes={size}"
        self._line(vms, ms, answer, reconnect, "ok")
        return result

    def _line(self, vms: int, ms: int, answer: str, reconnect: str, outcome: str) -> None:
        lib.emit(f"[8-5] q size={self._size} vms={vms} ms={ms} {answer} reconnect={reconnect} result={outcome}")

    def _failed(self, exc: Exception) -> str:
        if monotonic() >= self._end:
            # 締め切りで切れた応答の例外は、届いていた分によって型が変わる。
            self.stopped = "budget"
            return self.stopped
        name = type(exc).__name__
        self.errors[name] += 1
        self._streak += 1
        if lib.is_fatal(exc):
            self.stopped = name
        elif self._streak == _FAILURES_IN_A_ROW:
            self.stopped = "failures"
        return name


class _Pass:
    """1 つの組の大きさで、本体の関数で VM を読んだ結果。"""

    def __init__(self, content: Any, size: int, groups: list[vm_perf._Group], window: int, end: float) -> None:
        self.size, self.capped = size, max(0, len(groups) - _QUERY_LIMITS[size])
        self.groups = groups[:_QUERY_LIMITS[size]]
        self.perf = _VmPerf(content.perfManager, size, end)
        # 本体と同じく、ここで接続を開き直し、締め切りで切る。
        self.results, _, errors = vm_perf._read_groups(
            self.perf, self.groups, window, end)  # type: ignore[arg-type]
        self.complete = len(self.results) == len(self.groups) and not errors
        self.unsent = len(self.groups) - self.perf.sent
        # 送る前に締め切りが来た。
        self.stopped = "budget" if self.unsent and self.perf.stopped == "-" else self.perf.stopped

    def lines(self) -> list[str]:
        perf = self.perf
        return [
            f"[8-5] query size={self.size} planned={len(self.groups)} capped_queries={self.capped}"
            f" sent={perf.sent} read={len(self.results)} failed={perf.errors.total()}"
            f" errors={lib.fault_names(perf.errors)} unsent={self.unsent} stopped={self.stopped}",
            *(f"[8-5] query_ms size={self.size} vms={vms} count={len(ms)} {lib.distribution(ms)}"
              for vms, ms in sorted(perf.ms.items())),
        ]


def _miss(entity: Any, counter_id: int | None, key: str, vcpus: int) -> str:
    """本体が値にしなかった理由。"""
    series = [series for series in (entity.value if entity else None) or [] if series.id.counterId == counter_id]
    samples = [sample for one in series for sample in one.value or []]
    if any(sample >= 0 for sample in samples):
        return "no_vcpu" if key == vm_perf._VM_READY and not vcpus else "unused_instance"
    return "only_minus_one" if samples else "no_sample" if series else "no_series"


class _Metrics:
    """VM ごとに、4 つの指標が返ったか。値にするかどうかは、本体の関数で決める。"""

    def __init__(self, found: _Pass, counter_ids: dict[tuple[str, str, str], int]) -> None:
        self.vms = self.absent = self.confirmed = self.all_but_disk = 0
        self.rows: Counter[int] = Counter()
        self.counts = {
            counter: Counter[str]() for key, counter, _ in vm_perf._VM_COUNTERS if key != vm_perf._VM_COSTOP}
        self.defined = {counter: counter in counter_ids for counter in self.counts}
        for group, result in found.results:
            entities = {entity.entity._moId: entity for entity in result}
            interval = group.host.interval
            rows = {vm: set(values) for vm, values in vm_perf._vm_values(result, group.vms, group.counters, interval)}
            for vm in group.vms:
                entity = entities.get(vm.ref._moId)
                self.vms += 1
                self.absent += entity is None
                row = rows.get(vm, set())
                self.rows[len(row)] += 1
                self.all_but_disk += len(row - {vm_perf._VM_DISK}) == 3
                returned = 0
                for key, counter, instance in vm_perf._VM_COUNTERS:
                    if counter not in self.counts:
                        continue
                    counter_id = counter_ids.get(counter)
                    values = {} if entity is None or counter_id is None else vm_perf._metric_values(
                        entity, {counter_id: (key, instance)}, interval, vm.vcpus)
                    if key in values:
                        returned += 1
                        self.counts[counter].update(["value", "positive" if values[key] > 0 else "zero"])
                    else:
                        self.counts[counter].update(["missing", _miss(entity, counter_id, key, vm.vcpus)])
                self.confirmed += returned == len(self.counts)

    def lines(self) -> list[str]:
        names = ("value", "positive", "zero", "missing", "no_vcpu", "unused_instance", "only_minus_one",
                 "no_sample", "no_series")
        return [
            f"[8-6] metrics vms={self.vms} " + " ".join(f"of{n}={self.rows[n]}" for n in (4, 3, 2, 1, 0))
            + f" all_but_disk={self.all_but_disk} absent={self.absent}",
            *(f"[8-6] counter name={'.'.join(counter[:2])} defined={'yes' if self.defined[counter] else 'no'} "
              + " ".join(f"{name}={counts[name]}" for name in names) for counter, counts in self.counts.items()),
        ]


def _vm_verdict(unread: bool, readable: int, selected: int, metrics: _Metrics | None) -> tuple[str, int]:
    """受け入れ条件 2 の判定と終了コード。1 台でも確かめていない VM があれば、ok にしない。"""
    if unread:
        return "failed（読めなかった分がある）", 1
    if metrics is None:
        return "unverified（読める VM が無い）", 0
    if not all(counts["value"] for counts in metrics.counts.values()):
        return "no_value（どの VM でも値が返らない指標があり、確かめられない）", 1
    if metrics.confirmed < metrics.vms:
        return "partial（指標の一部が返らない VM がある）", 1
    if metrics.vms < selected:
        reason = "送る数の上限のため" if readable == selected else "切断中のホストに載るなどで"
        return f"unverified（{reason}、読んでいない VM がある）", 0
    return "ok", 0


def _compare(
    content: Any, hosts: list[vm_perf._HostVms], targets: dict[str, list[vm_perf._Vm]], counters: vm_perf._CounterSpecs,
    usual: list[vm_perf._Group], window: int, end: float, *, blocked: bool,
) -> tuple[str, int]:
    """組の大きさを変えて時間を測る。大きさごとの結果と、読めた組の最大の台数を返す。1 つでも失敗したら、次へ進まない。"""
    states, largest = [], 0
    for size in sorted(size for size in _QUERY_LIMITS if size != vm_perf.VMS_PER_QUERY):
        # 上限で切っても大きい組が残るよう、VM の多い順に送る。本体の大きさの組と同じになる組は、もう読んである。
        groups = sorted(
            (group for group in vm_perf._vm_groups(hosts, targets, counters, size) if group not in usual),
            key=lambda group: -len(group.vms))
        state = "skipped" if blocked else "no_group"
        if groups and not blocked:
            one = _Pass(content, size, groups, window, end)
            lib.emit(*one.lines())
            largest = max([largest, *one.perf.ms])
            state = "ok" if one.complete else "failed"
            blocked = not one.complete
        states.append(f"{size}:{state}")
    return ",".join(states), largest


def _probe_vms(content: Any, login: tuple[str | None, str], limit: int, compare: bool) -> int:
    started = monotonic()
    hosts, vms = _stage("properties", lambda: vm_perf._read_properties(content))
    targets = vm_perf._vm_targets(vms, limit)
    truncated = "yes" if targets.limited else "no"
    states = {host._moId: _host_state(props) for host, props in hosts.items()}
    counts: Counter[str] = Counter()
    for moid, members in targets.by_host.items():
        counts[states.get(moid, "unreadable")] += len(members)
    no_host = targets.selected - counts.total()
    readable = [host for host in hosts if states[host._moId] == "readable" and host._moId in targets.by_host]
    lib.emit(
        f"[8-6] vms visible={len(vms)} eligible={targets.eligible} unknown={targets.unknown} limit={limit}"
        f" selected={targets.selected} truncated={truncated} seconds={monotonic() - started:.3f}",
        f"[8-6] selected_vms readable={counts['readable']} no_host={no_host}"
        f" disconnected_host={counts['disconnected']} unreadable_host={counts['unreadable']}"
        f" no_vcpu={sum(not vm.vcpus for members in targets.by_host.values() for vm in members)}"
        f" hosts={len(readable)}",
    )
    found: list[vm_perf._HostVms] = []
    counters: vm_perf._CounterSpecs = {}
    usual: list[vm_perf._Group] = []
    one, metrics = None, None
    window, end = vm_perf._Options.from_config({}).window_seconds, started + _VM_SECONDS
    if readable:
        counter_ids = _stage("perf_counters", lambda: vm_perf._counter_ids(content.perfManager))
        counters = vm_perf._vm_counter_specs(counter_ids)
        perf = _Perf(content.perfManager)
        asked = monotonic()
        for host in readable:
            interval = realtime_interval_id(perf, host)  # type: ignore[arg-type]
            if perf.interval_fatal:
                raise _Stopped(f"{perf.interval_fatal} stage=intervals")
            # 高負荷でないホストとして渡すと、常時の取得の対象と 4 つの指標だけの組になる。
            found.append(vm_perf._HostVms(host._moId, interval, False, []))
        lib.emit(
            f"[8-5] intervals hosts={len(found)} failed={perf.interval_errors.total()}"
            f" errors={lib.fault_names(perf.interval_errors)} seconds={monotonic() - asked:.3f}"
        )
        usual = vm_perf._vm_groups(found, targets.by_host, counters)
        one = _Pass(content, vm_perf.VMS_PER_QUERY, usual, window, end)
        lib.emit(*one.lines())
        metrics = _Metrics(one, counter_ids)
        lib.emit(
            f"[8-5] vm_read seconds={monotonic() - started:.3f} limit_seconds={_VM_SECONDS:.1f}"
            f" unread_vms={counts['readable'] - metrics.vms}",
            *metrics.lines(),
        )
    session = lib.session_line(content, login, _LIMIT, "8-3")
    lib.emit(session)
    complete = one is None or one.complete
    unread = bool(targets.unknown or no_host or counts["unreadable"]) or not complete
    verdict, code = _vm_verdict(unread, counts["readable"], targets.selected, metrics)
    if code == 0 and not session.endswith("=kept"):
        verdict, code = _NOT_KEPT, 1
    _print_verdict(
        "3.3-5", verdict, f"truncated={truncated} selected={targets.selected}"
        f" confirmed={metrics.confirmed if metrics else 0} stopped={one.stopped if one else '-'}"
    )
    # ここから後は時間の比較だけなので、問い合わせがどう失敗しても、判定と終了コードは変えない。
    sizes, largest = "not_requested", max(one.perf.ms, default=0) if one else 0
    if compare:
        sizes, compared = _compare(
            content, found, targets.by_host, counters, usual, window, end,
            blocked=not complete or not session.endswith("=kept"))
        largest = max(largest, compared)
    lib.emit(f"[3.3-4] compare={sizes} largest_query_vms={largest}")
    return code


def probe_datastores(content: Any) -> int:
    return _run(content, "計画書 3.3 の 2", _probe)


def probe_vms(content: Any, limit: int, compare: bool) -> int:
    return _run(content, "計画書 3.3 の 4〜6", lambda content, login: _probe_vms(content, login, limit, compare))


def _run(content: Any, title: str, probe: Callable[[Any, tuple[str | None, str]], int]) -> int:
    login = lib.read_login(content)
    lib.emit(f"== 判定の材料（{title}）", lib.version_line(content, "3.3-7"))
    try:
        code = probe(content, login)
    except _Stopped as stopped:
        lib.emit(f"== 中止 {stopped}。残りの性能値とデータストアの読み取りは送らない")
        code = 1
    except Exception as exc:
        lib.emit(f"== 中止 {type(exc).__name__} stage=summary。集計を終えられなかった")
        code = 1
    # pyVim の Disconnect は例外を捨てるので、ログアウトが通るかはここで見る。
    logout = lib.limited_read(
        content, datastore_latency.DISCONNECT_SECONDS, lambda _deadline: content.sessionManager.Logout()
    )
    lib.emit(f"[8-3] logout {logout.status} {logout.timing}")
    return 1 if logout.error else code


def _vm_limit(text: str) -> int:
    """本体の設定 ``vm_metrics_limit`` と同じ範囲の数。"""
    try:
        return vm_perf._Options.from_config({"vm_metrics_limit": int(text)}).vm_metrics_limit
    except ValueError:
        raise argparse.ArgumentTypeError("1〜2000 の整数で指定する") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("vcenter_name", help="登録済みの vCenter の名前")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--datastores", action="store_true", help="データストアごとの遅延の対応を確かめる")
    target.add_argument(
        "--vms", nargs="?", type=_vm_limit, const=10, metavar="N",
        help="VM の 4 つの指標が返るかを、N 台まで確かめる（省くと 10 台）")
    parser.add_argument(
        "--compare", action="store_true", help="--vms の判定の後で、1 組の大きさを変えた時間も測る")
    args = parser.parse_args(argv)
    if args.compare and args.datastores:
        parser.error("--compare は --vms と一緒に指定する")
    # 本体の警告には、ホストの moid と fault の中身が入る。
    previous_level = logging.root.manager.disable
    logging.disable(sys.maxsize)
    try:
        settings = get_settings()
        bind_settings(settings)
        center = asyncio.run(_find_vcenter(args.vcenter_name, settings))
        if center is None:
            print("登録済みの vCenter が見つかりません。", file=sys.stderr)
            return 1
        si = _connect(center, settings)
        try:
            content = si.RetrieveContent()
            return probe_datastores(content) if args.datastores else probe_vms(content, args.vms, args.compare)
        finally:
            _disconnect_within(si, datastore_latency.DISCONNECT_SECONDS, "")
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        return 1
    finally:
        logging.disable(previous_level)


if __name__ == "__main__":
    sys.exit(main())
