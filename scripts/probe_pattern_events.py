"""登録済みの vCenter の過去のイベントとタスクから、障害パターンの前提を確かめる（Issue #575 の PR I）。

``--reconnect`` は、ホストの切断の後に ``HostConnectedEvent`` が出るか、何秒後か、ほかに何が出るかを数える。
``--task-failures`` は、失敗・取り消しのタスクの操作の名前と、``entity``・``locked`` の対象の種類を数える。
取り出しは本体の ``normalize_event``・``normalize_task`` を通す。vCenter にも DB にも書き込まない。名前・moid・本文・
利用者の名前は出さない。知らない種別と操作の名前は、形（文字を ``x``、記号以外の残りを ``?``）と長さだけにする。

最後の ``verdict=`` は、確かめられた・違った・該当なし・判断できない のどれか。読み残しや読めなかったものがあるときは、
0 件でも「該当なし」と言わない。行の頭の ``[8-1]`` などは、計画書
docs/plans/2027-01-02-event-pattern-extension.md の章と項目の番号である。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any

from pyVmomi import vim
from pyVmomi.VmomiSupport import ManagedMethod, UnknownManagedMethod

from vcenter_event_assistant.collectors.events import normalize_event
from vcenter_event_assistant.collectors.inventory_config import read_overview
from vcenter_event_assistant.collectors.paging import PAGE_SIZE, read_pages
from vcenter_event_assistant.collectors.tasks import normalize_task
from vcenter_event_assistant.plugins.runtime import _disconnect_within
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

if TYPE_CHECKING or __package__:
    from . import _probe_vcenter as lib
    from ._probe_vcenter import _find_vcenter, connect as _connect
else:
    import _probe_vcenter as lib
    from _probe_vcenter import _find_vcenter, connect as _connect

LOST, CONNECTED, DISCONNECTED, FAILED, REMOVED, SHUTDOWN = _KINDS = tuple(
    f"vim.event.Host{name}Event"
    for name in ("ConnectionLost", "Connected", "Disconnected", "ReconnectionFailed", "Removed", "Shutdown")
)
_STARTS = (LOST, DISCONNECTED)
CANDIDATES = ("VirtualMachine.migrate", "VirtualMachine.relocate")

# 読む量と時間の上限。
_MAX_PAGES = 20
_READ_SECONDS = 120.0
_STATE_SECONDS = 30.0
_SHORT_SECONDS = 10.0
_DISCONNECT_SECONDS = 5.0
# 切断の前後の全種別を読む回数と、合計の時間。
_MAX_EPISODES = 20
_AROUND_SECONDS = 60.0
_AROUND_KINDS = 15

# 組み込みの案の待つ時間（計画書 2.8）。再起動とみなす、停止のイベントから切断までの長さにも使う。
_WAIT = timedelta(minutes=30)
_BEFORE, _AFTER, _OPEN_FOR = timedelta(minutes=10), timedelta(minutes=5), timedelta(minutes=60)

_YES, _DIFFERENT, _NONE, _UNKNOWN = "確かめられた", "違った", "該当なし", "判断できない"

_KNOWN_TYPE = re.compile(r"(?:vim\.event|esx|vprob|vob|hostd|com\.vmware)(?:\.[A-Za-z_]+)+")
# VMware の操作の名前は「型.メソッド」。型は pyVmomi の管理オブジェクトと、DRS（公開の定義に無い）だけを知っている。
_OWNERS = frozenset({
    "ClusterComputeResource", "ComputeResource", "Datacenter", "Datastore", "DistributedVirtualPortgroup",
    "DistributedVirtualSwitch", "Drm", "Folder", "HostSystem", "Network", "ResourcePool", "StoragePod",
    "StorageResourceManager", "VirtualApp", "VirtualMachine", "VirtualMachineProvisioningChecker",
    "VmwareDistributedVirtualSwitch",
})
_MIGRATION = re.compile(r"migrat|relocat|vmotion", re.IGNORECASE)
_NOT_MIGRATION = re.compile(r"check|query|validate", re.IGNORECASE)
# 移行を含むかもしれないのに、名前だけでは分からない操作（DRS と、推奨の適用）。
_MAYBE_MIGRATION = re.compile(r"^(?:Drm|StorageResourceManager)\.|recommendation", re.IGNORECASE)
_REASONS = (
    (vim.TaskReasonUser, "user"), (vim.TaskReasonSchedule, "schedule"), (vim.TaskReasonAlarm, "alarm"),
    (vim.TaskReasonSystem, "system"),
)


def _shape(text: str) -> str:
    shape = "".join("x" if char.isascii() and char.isalnum() else char if char in "-_.:/ " else "?" for char in text)
    return f"shape:{shape[:60].replace(' ', '_')}"


def _kind(event_type: str) -> str:
    return event_type if _KNOWN_TYPE.fullmatch(event_type) else _shape(event_type)


def _yes(value: bool) -> str:
    return "yes" if value else "no"


def _minutes(delta: timedelta) -> int:
    return round(delta.total_seconds() / 60)


def _verdict(item: str, state: str, about: str, detail: str) -> str:
    return f"[{item}] verdict={state} {about} {detail}"


@dataclass
class _History:
    """1 つの履歴のコレクタから読めた、元の値と本体の行の組。途中で失敗しても、読めた分を残す。"""

    rows: list[tuple[Any, dict[str, Any]]] = field(default_factory=list)
    dropped: int = 0
    stopped_by: str = "-"
    fatal: bool = False
    destroyed: str = "-"
    seconds: float = 0.0

    @property
    def complete(self) -> bool:
        return self.stopped_by == "-" and not self.dropped

    def line(self, what: str, begin: datetime, now: datetime) -> str:
        until = now if self.stopped_by == "-" else max((row["occurred_at"] for _, row in self.rows), default=begin)
        return (
            f"[read] what={what} rows={len(self.rows)} dropped={self.dropped} complete={_yes(self.complete)}"
            f" stopped_by={self.stopped_by} read_from_minutes_ago={_minutes(now - begin)}"
            f" read_until_minutes_ago={_minutes(now - until)} seconds={self.seconds:.3f}"
            f" limit_seconds={_READ_SECONDS:.1f} max_rows={_MAX_PAGES * PAGE_SIZE} destroy={self.destroyed}"
        )


def _now(si: Any) -> datetime:
    """vCenter の時計の今。アプリの時計とのずれで、切断からの長さを誤らないようにする。"""
    with lib.RequestDeadline(si._stub, _SHORT_SECONDS):
        return si.CurrentTime()


def _read_history(
    content: Any, seconds: float, max_pages: int, create: Callable[[], Any], read_name: str,
    normalize: Callable[[Any], dict[str, Any] | None],
) -> _History:
    """古い順に読む。時間の上限は要求の途中でも切る。"""
    found = _History()
    raw: list[Any] = []
    collectors: list[Any] = []

    def read(_deadline: float) -> bool:
        collectors.append(create())
        read_next = getattr(collectors[0], read_name)

        def page(count: int) -> Any:
            rows = read_next(count)
            # read_pages は途中の失敗で全部を失うので、ここで控える。
            raw.extend(rows or ())
            return rows

        return read_pages(page, max_pages)[1]

    result = lib.limited_read(content, seconds, read)
    found.seconds, found.fatal = result.seconds, result.fatal
    found.stopped_by = result.error or ("row_limit" if result.value else "-")
    for collector in collectors:
        found.destroyed = lib.limited_read(
            content, min(seconds, _SHORT_SECONDS), lambda _deadline: collector.DestroyCollector()).status
    for item in raw:
        try:
            row = normalize(item)
        except Exception:
            row = None
        if row is None:
            found.dropped += 1
        else:
            found.rows.append((item, row))
    found.rows.sort(key=lambda pair: (pair[1]["occurred_at"], pair[1]["vmware_key"]))
    return found


def _read_events(
    content: Any, begin: datetime, end: datetime, seconds: float, max_pages: int, *,
    kinds: Iterable[str] = (), host: Any = None,
) -> _History:
    spec = vim.event.EventFilterSpec(
        time=vim.event.EventFilterSpec.ByTime(beginTime=begin, endTime=end), eventTypeId=list(kinds))
    if host is not None:
        spec.entity = vim.event.EventFilterSpec.ByEntity(entity=host, recursion="self")
    return _read_history(
        content, seconds, max_pages, lambda: content.eventManager.CreateCollectorForEvents(spec), "ReadNextEvents",
        lambda event: normalize_event(event))


def _host_of(row: dict[str, Any]) -> str | None:
    return next(
        (item.entity_moid for item in row["entities"] if item.entity_type == "HostSystem" and item.entity_moid), None)


@dataclass
class _Episode:
    """再接続の無いまま続く切断の 1 回。最初の切断から数える（計画書 2.2）。"""

    host: str
    kind: str
    start: datetime
    last_start: str
    # HostConnectionLostEvent を含むか。
    lost: bool = False
    # 途中に HostDisconnectedEvent があるか。そのうち、利用者の操作によるものがあるか。
    detached: bool = False
    manual: bool = False
    shutdown: bool = False
    # 間に再接続の無いまま切断が続いた数。切れたままのホストを切り離した分（切断 → 手動の切断）は、自然なので除く。
    repeated: int = 0
    end: datetime | None = None
    outcome: str = "unknown"
    user: bool = False

    @property
    def seconds(self) -> int:
        assert self.end is not None
        return round((self.end - self.start).total_seconds())

    @property
    def late(self) -> bool:
        """終わりが 30 分より後か。間で復旧し、別の理由の再接続と組になったのかもしれない。"""
        return self.end is not None and self.end - self.start > _WAIT


def _disconnect_reason(event: Any) -> str:
    codes: Any = vim.event.HostDisconnectedEvent.ReasonCode
    reason = getattr(event, "reason", None)
    return str(reason) if reason in codes.values else "other"


def _most_hosts_in_a_minute(connected: list[tuple[datetime, str]]) -> int:
    connected = sorted(connected)
    inside: Counter[str] = Counter()
    most = first = 0
    for when, host in connected:
        inside[host] += 1
        while when - connected[first][0] > timedelta(seconds=60):
            left = connected[first][1]
            inside[left] -= 1
            if not inside[left]:
                del inside[left]
            first += 1
        most = max(most, len(inside))
    return most


class _Reconnects:
    def __init__(self, history: _History, states: dict[str, str], now: datetime) -> None:
        self.kinds: Counter[str] = Counter()
        self.with_moid: Counter[str] = Counter()
        self.roles: Counter[tuple[str, str, str]] = Counter()
        self.next: Counter[tuple[str, str]] = Counter()
        self.reasons: Counter[str] = Counter()
        self.episodes: list[_Episode] = []
        self.without_start = 0
        # 前後の切断と結び付いた、停止のイベントの数。
        self.linked_shutdowns = 0
        self.complete = history.complete
        by_host: dict[str, list[tuple[datetime, str, bool, str]]] = defaultdict(list)
        for event, row in history.rows:
            kind, host = _kind(row["event_type"]), _host_of(row)
            reason = _disconnect_reason(event) if kind == DISCONNECTED else ""
            self.kinds[kind] += 1
            self.reasons.update([reason] if reason else [])
            self.roles.update((kind, item.role, item.entity_type or "-") for item in row["entities"])
            if host is not None:
                self.with_moid[kind] += 1
                by_host[host].append((row["occurred_at"], kind, bool((row["user_name"] or "").strip()), reason))
        self.without_moid = sum(self.kinds[kind] - self.with_moid[kind] for kind in _STARTS)
        connected: list[tuple[datetime, str]] = []
        for host, events in by_host.items():
            self._pair(host, events)
            connected += [(when, host) for when, kind, *_ in events if kind == CONNECTED]
        self.burst = _most_hosts_in_a_minute(connected)
        # 参照の無い再接続があると、どのホストにも「再接続が無い」と言えない。
        provable = self.complete and self.with_moid[CONNECTED] == self.kinds[CONNECTED]
        for episode in self.episodes:
            if episode.end is None:
                state = states.get(episode.host)
                episode.outcome = (
                    "unknown" if not provable or state is None
                    else "still_down" if state != "connected"
                    else "waiting" if episode.start + _WAIT > now
                    else "no_event")

    def _pair(self, host: str, events: list[tuple[datetime, str, bool, str]]) -> None:
        current: _Episode | None = None
        # まだ切断と結び付いていない、停止のイベント。
        shutdowns: list[datetime] = []
        for index, (when, kind, user, reason) in enumerate(events):
            if kind == SHUTDOWN:
                shutdowns.append(when)
            if kind in _STARTS:
                self.next[kind, events[index + 1][1] if index + 1 < len(events) else "none"] += 1
                if current is None:
                    current = _Episode(host, kind, when, kind)
                    self.episodes.append(current)
                else:
                    current.repeated += (current.last_start, kind) != (LOST, DISCONNECTED)
                    current.last_start = kind
                current.lost |= kind == LOST
                current.detached |= kind == DISCONNECTED
                current.manual |= reason == "userRequest"
            if current is not None:
                # 切断の前後のどちらでも、待つ時間の中にある停止だけを結び付ける。
                linked = sum(abs(current.start - shutdown) <= _WAIT for shutdown in shutdowns)
                self.linked_shutdowns += linked
                current.shutdown |= linked > 0
                shutdowns.clear()
            if kind in (CONNECTED, REMOVED):
                if current is not None:
                    current.end, current.user = when, user
                    current.outcome = "reconnected" if kind == CONNECTED else "removed"
                elif kind == CONNECTED:
                    self.without_start += 1
                current = None
                shutdowns.clear()

    def lines(self) -> list[str]:
        lines = [
            f"[8-1] event type={kind} count={self.kinds[kind]} host_moid={self.with_moid[kind]}" for kind in _KINDS]
        lines += [
            f"[1.5] role type={kind} role={role} entity_type={entity} count={n}"
            for (kind, role, entity), n in sorted(self.roles.items())]
        lines += [f"[8-1] next start={start} next={kind} count={n}" for (start, kind), n in sorted(self.next.items())]
        for start in _STARTS:
            found = [episode for episode in self.episodes if episode.kind == start]
            outcomes = Counter(episode.outcome for episode in found)
            lines.append(
                f"[8-1] episodes start={start} total={len(found)} " + " ".join(
                    f"{name}={outcomes[name]}"
                    for name in ("reconnected", "removed", "no_event", "still_down", "waiting", "unknown"))
                + f" repeated_starts={sum(episode.repeated for episode in found)}")
            done = [episode for episode in found if episode.outcome == "reconnected"]
            if done:
                seconds = sorted(episode.seconds for episode in done)
                lines.append(
                    f"[8-1] reconnect_seconds start={start} min={seconds[0]} median={seconds[len(seconds) // 2]}"
                    f" max={seconds[-1]} over_30min={sum(episode.late for episode in done)}")
                lines += [
                    f"[8-1] reconnected_by start={start} user={user} count={n}"
                    for user, n in sorted(Counter(_yes(episode.user) for episode in done).items())]
        lines += [f"[8-2] disconnected reason={reason} count={n}" for reason, n in sorted(self.reasons.items())]
        lines.append(f"[8-2] connected_without_start={self.without_start} max_hosts_in_60s={self.burst}")
        return lines

    def _judge(
        self, item: str, about: str, episodes: list[_Episode], *, automatic: bool = False, unlinked: int | None = None,
    ) -> str:
        """「違った」の根拠が無く、疑わしいものが 1 つでもあれば、確かめられたとも該当なしとも言わない。"""
        # 手動の切断が混ざる回の終わりは、自動の復旧の材料にならない。
        judged = [episode for episode in episodes if not (automatic and episode.detached)]
        detached = len(episodes) - len(judged)
        outcomes = Counter(episode.outcome for episode in judged)
        done = [episode for episode in judged if episode.outcome == "reconnected"]
        late = sum(episode.late for episode in done)
        by_user = sum(episode.user for episode in done)
        counted = sum(not episode.late and not (automatic and episode.user) for episode in done)
        repeated = sum(episode.repeated for episode in judged)
        # 切断と再接続の組に結び付かないもの、間で復旧したかもしれないもの、読めていないもの。
        doubtful = (
            not self.complete or self.without_moid or detached or repeated or outcomes["removed"]
            or outcomes["unknown"] or unlinked)
        if outcomes["no_event"]:
            state = _DIFFERENT
        elif doubtful:
            state = _UNKNOWN
        elif not episodes:
            state = _NONE
        else:
            state = _YES if counted else _UNKNOWN
        return _verdict(
            item, state, about, f"episodes={len(episodes)} reconnected={len(done)} counted={counted}"
            f" over_30min={late} by_user={by_user} no_event={outcomes['no_event']} removed={outcomes['removed']}"
            f" still_down={outcomes['still_down']} waiting={outcomes['waiting']} unknown={outcomes['unknown']}"
            f" detached={detached} repeated_starts={repeated} without_moid={self.without_moid}"
            + (f" unlinked_shutdowns={unlinked}" if unlinked is not None else "") + f" complete={_yes(self.complete)}")

    def verdicts(self) -> list[str]:
        removed, with_moid = self.kinds[REMOVED], self.with_moid[REMOVED]
        empty = _NONE if self.complete else _UNKNOWN
        note = [
            "[8-1] note 始まりのイベント（切断）が 0 件です。種別の絞り込みが効いていない場合があります。"
            "vCenter の画面のイベントと照らしてください"] if not any(self.kinds[kind] for kind in _STARTS) else []
        return [
            *note,
            self._judge("8-1", "切断から自動で復旧すると HostConnectedEvent が出る",
                        [item for item in self.episodes if item.lost], automatic=True),
            self._judge("8-2a", "手動の切断から再接続すると HostConnectedEvent が出る",
                        [item for item in self.episodes if item.manual]),
            self._judge("8-2b", "ホストの停止か再起動の後に HostConnectedEvent が出る",
                        [item for item in self.episodes if item.shutdown],
                        unlinked=self.kinds[SHUTDOWN] - self.linked_shutdowns),
            # vCenter の再起動そのものを表すイベントは読めないので、材料だけを出す。
            _verdict("8-2c", _UNKNOWN if self.kinds[CONNECTED] else empty, "vCenter の再起動の後に出るイベント",
                     f"connected_without_start={self.without_start} max_hosts_in_60s={self.burst}"),
            _verdict("8-3", empty if not removed else _DIFFERENT if with_moid < removed else _YES if self.complete else _UNKNOWN,
                     "HostRemovedEvent にホストの moid が入る", f"events={removed} host_moid={with_moid}"),
        ]


def _around_line(history: _History, episode: _Episode) -> str:
    seen: dict[str, tuple[int, int]] = {}
    for _, row in history.rows:
        kind = _kind(row["event_type"])
        count, first = seen.get(kind, (0, round((row["occurred_at"] - episode.start).total_seconds())))
        seen[kind] = count + 1, first
    kinds = [f"{kind}*{count}@{first:+d}s" for kind, (count, first) in seen.items()]
    more = f" more_types={len(kinds) - _AROUND_KINDS}" if len(kinds) > _AROUND_KINDS else ""
    return (f"truncated={_yes(history.stopped_by == 'row_limit')} dropped={history.dropped}"
            f" types={','.join(kinds[:_AROUND_KINDS]) or '-'}{more}")


def _read_around(content: Any, episodes: list[_Episode], now: datetime) -> None:
    """再接続が見つからない回を先に、残りは新しい順に、切断の前後の全種別を読む。決めた 6 種別のほかに何が出るかを見る。"""
    chosen = sorted(
        episodes, key=lambda episode: (episode.outcome == "no_event", episode.start), reverse=True)[:_MAX_EPISODES]
    end, read, failed, stopped = monotonic() + _AROUND_SECONDS, 0, 0, "-"
    for number, episode in enumerate(chosen, 1):
        if (remaining := end - monotonic()) <= 0:
            stopped = "time_limit"
            break
        history = _read_events(
            content, episode.start - _BEFORE, min(now, (episode.end or episode.start + _OPEN_FOR) + _AFTER),
            min(_SHORT_SECONDS, remaining), 1, host=vim.HostSystem(episode.host, content.propertyCollector._stub))
        read += 1
        seconds = episode.seconds if episode.end else "-"
        prefix = (
            f"[8-2] episode n={number} minutes_ago={_minutes(now - episode.start)} start={episode.kind}"
            f" outcome={episode.outcome} seconds={seconds} shutdown={_yes(episode.shutdown)} user={_yes(episode.user)}")
        if history.stopped_by in ("-", "row_limit"):
            lib.emit(f"{prefix} {_around_line(history, episode)}")
            continue
        failed += 1
        lib.emit(f"{prefix} unread {history.stopped_by}")
        if history.fatal:
            stopped = history.stopped_by
            break
    lib.emit(
        f"[8-2] around episodes={len(episodes)} read={read} limit={_MAX_EPISODES} failed={failed} stopped_by={stopped}"
        f" limit_seconds={_AROUND_SECONDS:.1f}")


def _probe_reconnect(si: Any, content: Any, days: int) -> bool:
    # 状態を先に読む。逆にすると、イベントを読んだ後に復旧したホストを「再接続のイベントが無い」と取り違える。
    state = lib.limited_read(content, _STATE_SECONDS, lambda deadline: read_overview(
        content, {vim.HostSystem: ("runtime.connectionState",)}, deadline=deadline)[0])
    states = {
        row.ref._moId: str(value) for row in state.value or ()
        if (value := row.get("runtime.connectionState")) is not None}
    lib.emit(f"[read] what=host_state {state.status} hosts={len(states)}"
             f" connected={sum(value == 'connected' for value in states.values())} {state.timing}")
    now = _now(si)
    begin = now - timedelta(days=days)
    # 型のあるイベントを、vcsim は接頭辞の無い名前だけで照合する。実機は未確認なので、両方の形を渡す。
    kinds = [*_KINDS, *(kind.removeprefix("vim.event.") for kind in _KINDS)]
    history = _read_events(content, begin, now, _READ_SECONDS, _MAX_PAGES, kinds=kinds)
    lib.emit(history.line("events", begin, now))
    found = _Reconnects(history, states, now)
    lib.emit(*found.lines())
    if history.fatal:
        lib.emit(f"[8-2] around skipped stopped_by={history.stopped_by}")
    else:
        _read_around(content, found.episodes, now)
    lib.emit("== 判定", *found.verdicts())
    return history.complete and state.error is None and history.destroyed == "ok"


@dataclass(frozen=True)
class _Task:
    info: Any
    row: dict[str, Any]
    failed: bool
    name: str
    shown: str
    known: bool

    @property
    def migration(self) -> bool:
        return self.known and bool(_MIGRATION.search(self.name)) and not _NOT_MIGRATION.search(self.name)

    @property
    def unclassified(self) -> bool:
        return self.known and not self.migration and bool(_MAYBE_MIGRATION.search(self.name))

    def targets(self, role: str) -> list[Any]:
        return [item for item in self.row["entities"] if item.role == role]

    @property
    def vm(self) -> str | None:
        return next((item.entity_moid for item in self.targets("entity") if item.entity_type == "VirtualMachine"), None)


def _operation(info: Any, name: str) -> tuple[str, bool]:
    """表示する操作の名前と、知っている名前か。"""
    owner, dot, method = name.partition(".")
    if dot and owner in _OWNERS:
        known = bool(re.fullmatch(r"[A-Za-z]+", method))
        return (name, True) if known else (f"{owner}.{_shape(method)}({len(method)})", False)
    if name == "unknown":
        return name, False
    # descriptionId が無いと、本体はメソッドの名前を使う。pyVmomi の定義にあるものだけを出す。
    if not info.descriptionId and isinstance(info.name, ManagedMethod) and not isinstance(
            info.name, UnknownManagedMethod):
        return name, True
    return f"{_shape(name)}({len(name)})", False


def _task(info: Any, row: dict[str, Any]) -> _Task:
    _, result, name = row["event_type"].split(".", 2)
    return _Task(info, row, result == "error", name, *_operation(info, name))


def _reason(info: Any) -> str:
    return next((label for kind, label in _REASONS if isinstance(info.reason, kind)), "other")


def _most_in_an_hour(tasks: Iterable[_Task]) -> list[int]:
    """VM ごとの、60 分（ちょうどを含む）の中の最大の回数。"""
    times: dict[str, list[datetime]] = defaultdict(list)
    for task in tasks:
        if task.failed and task.vm:
            times[task.vm].append(task.row["occurred_at"])
    # 行は時刻の順に並んでいる。
    return [
        max(bisect_right(found, first + timedelta(minutes=60)) - index for index, first in enumerate(found))
        for found in times.values()]


def _task_lines(tasks: list[_Task]) -> list[str]:
    lines = [
        f"[8-4] operation={name} result={result} count={n}" for (name, result), n in sorted(
            Counter((task.shown, "error" if task.failed else "canceled") for task in tasks).items())]
    lines += [
        f"[8-4] reason operation={name} reason={reason} count={n}"
        for (name, reason), n in sorted(Counter((task.shown, _reason(task.info)) for task in tasks).items())]
    lines += [
        f"[8-4] fault operation={name} type={fault} count={n}" for (name, fault), n in sorted(
            Counter((task.shown, task.row["fault_type"] or "-") for task in tasks).items())]
    for scope, members in (("all", tasks), ("migration", [task for task in tasks if task.migration])):
        targets = Counter((item.role, item.entity_type or "-") for task in members for item in task.row["entities"])
        lines += [
            f"[8-5] target scope={scope} role={role} entity_type={entity} count={n}"
            for (role, entity), n in sorted(targets.items())]
        same = sum(
            any(item.entity_moid == target.entity_moid for item in task.targets("locked") for target in task.targets("entity"))
            for task in members)
        lines.append(
            f"[8-5] locked scope={scope} tasks={len(members)} empty={sum(not task.info.locked for task in members)}"
            f" with_entity={same} items={sum(len(task.info.locked) for task in members)}")
    by_name: dict[str, list[_Task]] = defaultdict(list)
    for task in tasks:
        by_name[task.shown].append(task)
    by_name["candidates"] = [task for task in tasks if task.name in CANDIDATES]
    for name, members in by_name.items():
        if most := _most_in_an_hour(members):
            lines.append(
                f"[2.7] same_vm_60min operation={name} vms={len(most)} max={max(most)} vms_at_3={sum(n >= 3 for n in most)}")
    return lines


def _task_verdicts(tasks: list[_Task], complete: bool) -> list[str]:
    empty = _NONE if complete else _UNKNOWN
    failed = Counter(task.name for task in tasks if task.failed)
    lines = [
        _verdict(item, _YES if failed[name] else empty, f"失敗した移行の操作の名前に {name} がある", f"errors={failed[name]}")
        for item, name in zip(("8-4a", "8-4b"), CANDIDATES, strict=True)]
    candidates = sum(failed[name] for name in CANDIDATES)
    others = sum(task.failed and task.migration and task.name not in CANDIDATES for task in tasks)
    # 表示できない名前のタスクは、移行かもしれない。
    hidden = sum(task.failed and not task.known for task in tasks)
    unclassified = sum(task.failed and task.unclassified for task in tasks)
    reasons = Counter(_reason(task.info) for task in tasks if task.failed and task.name in CANDIDATES)
    by_other = sum(reasons[reason] for reason in ("system", "schedule", "alarm"))
    # 手動の失敗だけでは、DRS の移行の名前は分からない。
    state = (
        _DIFFERENT if others else _UNKNOWN if hidden or unclassified or (candidates and not by_other) or not complete
        else _YES if candidates else _NONE)
    lines.append(_verdict("8-4c", state, "失敗した移行の操作の名前は、候補の 2 つだけである",
                          f"candidates={candidates} by_user={reasons['user']} by_other={by_other} others={others}"
                          f" hidden_names={hidden} unclassified={unclassified}"))
    migrations = [task for task in tasks if task.migration]
    with_vm = sum(task.vm is not None for task in migrations)
    # 移行かどうか分からないタスクが残る間は、反例が無くても言い切らない。
    unsure = sum(not task.known or task.unclassified for task in tasks)
    lines.append(_verdict(
        "1.4",
        _DIFFERENT if with_vm < len(migrations) else _UNKNOWN if unsure or not complete
        else _YES if migrations else _NONE,
        "移行のタスクの entity に VM の moid が入る", f"tasks={len(migrations)} entity_vm={with_vm} unsure={unsure}"))
    locked = sum(bool(task.targets("locked")) for task in tasks)
    lines.append(_verdict(
        "8-5", _YES if locked else _DIFFERENT if tasks and complete else _UNKNOWN if tasks else empty,
        "TaskInfo.locked に、アプリが読める対象が入る",
        f"tasks={len(tasks)} with_locked={locked} migrations={len(migrations)}"
        f" migrations_with_locked={sum(bool(task.targets('locked')) for task in migrations)}"))
    return lines


def _probe_tasks(si: Any, content: Any, days: int) -> bool:
    now = _now(si)
    begin = now - timedelta(days=days)
    # 取り消しも、状態は error で返る。成功は数が多いので読まない。
    spec = vim.TaskFilterSpec(
        time=vim.TaskFilterSpec.ByTime(
            timeType=vim.TaskFilterSpec.TimeOption.completedTime, beginTime=begin, endTime=now),
        state=[vim.TaskInfo.State.error])
    history = _read_history(
        content, _READ_SECONDS, _MAX_PAGES, lambda: content.taskManager.CreateCollectorForTasks(spec), "ReadNextTasks",
        lambda info: normalize_task(info))
    lib.emit(history.line("tasks", begin, now))
    tasks = [_task(info, row) for info, row in history.rows]
    lib.emit(*_task_lines(tasks), "== 判定", *_task_verdicts(tasks, history.complete))
    return history.complete and history.destroyed == "ok"


def _run(si: Any, probe: Callable[[Any, Any, int], bool], days: int) -> int:
    content = si.RetrieveContent()
    login = lib.read_login(content)
    lib.emit(f"== 判定の材料 days={days}", lib.version_line(content, "3.2"))
    try:
        complete = probe(si, content, days)
    except Exception as exc:
        lib.emit(f"== 中止 {type(exc).__name__}。集計を終えられなかった")
        complete = False
    session = lib.session_line(content, login, _SHORT_SECONDS, "session")
    # pyVim の Disconnect は例外を捨てるので、ログアウトが通るかはここで見る。
    logout = lib.limited_read(content, _DISCONNECT_SECONDS, lambda _deadline: content.sessionManager.Logout())
    lib.emit(session, f"[session] logout {logout.status} {logout.timing}")
    return 0 if complete and session.endswith("=kept") and logout.error is None else 1


def _days(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= 365:
        raise argparse.ArgumentTypeError("1〜365 の整数で指定する")
    return int(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("vcenter_name", help="登録済みの vCenter の名前")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--reconnect", action="store_true", help="ホストの切断の後の再接続のイベントを確かめる")
    target.add_argument("--task-failures", action="store_true", help="失敗・取り消しのタスクの名前と対象を確かめる")
    parser.add_argument("--days", type=_days, default=30, metavar="N", help="何日前から読むか（1〜365。既定 30）")
    args = parser.parse_args(argv)
    # 本体の警告には、本文とタスクのキーが入る。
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
            return _run(si, _probe_reconnect if args.reconnect else _probe_tasks, args.days)
        finally:
            _disconnect_within(si, _DISCONNECT_SECONDS, "")
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        return 1
    finally:
        logging.disable(previous_level)


if __name__ == "__main__":
    sys.exit(main())
