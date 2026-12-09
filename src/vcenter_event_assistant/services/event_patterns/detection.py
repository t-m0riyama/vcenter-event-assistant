"""イベントの並びから障害パターンを判定する純関数。"""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from vcenter_event_assistant.device_ids import shareable_device_id_in_message, storage_device_id
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern


@dataclass(frozen=True, slots=True)
class PatternEvent:
    event_id: int
    vcenter_id: UUID
    occurred_at: datetime
    event_type: str
    entity_moid: str
    entity_name: str | None
    entity_type: str | None
    message: str | None = None
    arguments: Mapping[str, object] | None = None

    def device_id(self) -> str | None:
        return storage_device_id(self.message, event_type=self.event_type, arguments=self.arguments)


@dataclass(frozen=True, slots=True)
class PatternDetection:
    pattern: EventPattern
    vcenter_id: UUID
    entity_moid: str
    entity_name: str | None
    entity_type: str | None
    first_utc: datetime
    last_utc: datetime
    event_ids: tuple[int, ...]
    device_id: str | None = None
    # まとめるときだけ使う共有のデバイス ID（``naa.``・``eui.``。APD の本文から。Issue #573 の PR C）。検知の単位と
    # 応答の device_id は変えない。使った本文が、(a) 共有の ID がちょうど 1 つ取れた本文と、(b) デバイスも
    # ファイルシステムの UUID も名指ししない本文だけで、(a) の ID（小文字で比べる）が 1 種類のときだけ、最初に出た
    # 表記を入れる。ほかのデバイス・2 つ以上の ID・UUID を名指しする本文が 1 つでもあれば None（クラスタでまとめる）。
    group_device_id: str | None = None


def reads_device_id(pattern: EventPattern) -> bool:
    """本文と引数からデバイス ID を読むパターンか（検知の単位にする PDL と、まとめに使う APD）。"""
    return pattern.subject is not None or pattern.group_by == "device_or_cluster"


def _group_device_id(pattern: EventPattern, events: list[PatternEvent]) -> str | None:
    if pattern.subject is not None or pattern.group_by != "device_or_cluster":
        return None
    found: dict[str, str] = {}
    for event in events:
        # APD は引数を読まない（引数の {1} は「デバイスまたはファイルシステム」）。本文だけを見る。
        device, named = shareable_device_id_in_message(event.message)
        if device is not None:
            found.setdefault(device.lower(), device)
        elif named:
            # 決められない本文があると、別の LUN の APD を誤ってまとめうる。クラスタに落とす側に倒す。
            return None
    return next(iter(found.values())) if len(found) == 1 else None


def detect_pattern(pattern: EventPattern, rows: Iterable[PatternEvent]) -> list[PatternDetection]:
    """対象ごとに重複を除き、時刻とイベント ID の順で判定する。"""
    grouped: dict[tuple[UUID, str] | tuple[UUID, str, int, str | int], dict[int, PatternEvent]]
    grouped = defaultdict(dict)
    for row in rows:
        target: tuple[UUID, str] | tuple[UUID, str, int, str | int] = (row.vcenter_id, row.entity_moid)
        if pattern.subject == "device":
            device = row.device_id()
            target = (*target, 0, device.lower()) if device is not None else (*target, 1, row.event_id)
        # 同じイベントと対象では、問い合わせが優先した先頭の行を残す。
        grouped[target].setdefault(row.event_id, row)

    detections: list[PatternDetection] = []
    for target in sorted(grouped):
        events = sorted(grouped[target].values(), key=lambda e: (e.occurred_at, e.event_id))
        if pattern.kind == "repeat":
            matches = _repeat(pattern, events)
        elif pattern.kind == "sequence":
            matches = _sequence(pattern, events)
        else:
            matches = _occurrence(pattern, events)
        for matched in matches:
            first, last = matched[0], matched[-1]
            detections.append(PatternDetection(
                pattern, last.vcenter_id, last.entity_moid, last.entity_name, last.entity_type,
                first.occurred_at, last.occurred_at, tuple(e.event_id for e in matched),
                first.device_id() if pattern.subject == "device" else None,
                _group_device_id(pattern, matched),
            ))
    return detections


def _occurrence(pattern: EventPattern, events: list[PatternEvent]) -> Iterator[list[PatternEvent]]:
    collapse = timedelta(seconds=pattern.collapse_seconds)
    matched: list[PatternEvent] = []
    for event in events:
        if event.event_type not in pattern.steps[0].event_types:
            continue
        if matched and event.occurred_at - matched[0].occurred_at > collapse:
            yield matched
            matched = []
        matched.append(event)
    if matched:
        yield matched


def _repeat(pattern: EventPattern, events: list[PatternEvent]) -> Iterator[list[PatternEvent]]:
    assert pattern.min_count is not None
    candidates = [e for e in events if e.event_type in pattern.steps[0].event_types]
    collapse = timedelta(seconds=pattern.collapse_seconds)
    counted: list[int] = []
    for index, event in enumerate(candidates):
        if collapse and counted and event.occurred_at - candidates[counted[-1]].occurred_at <= collapse:
            continue
        counted.append(index)

    # まとめの末尾までを取れるよう、次の回の開始位置を終端に使う。
    counted.append(len(candidates))
    width = timedelta(minutes=pattern.within_minutes)
    left = 0
    merged: list[tuple[int, int]] = []
    for right, index in enumerate(counted[:-1]):
        while candidates[index].occurred_at - candidates[counted[left]].occurred_at > width:
            left += 1
        if right - left + 1 < pattern.min_count:
            continue
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], right)
        else:
            merged.append((left, right))
    for first, last in merged:
        yield candidates[counted[first]:counted[last + 1]]


def _sequence(pattern: EventPattern, events: list[PatternEvent]) -> Iterator[list[PatternEvent]]:
    # 起点が失敗しても、次の段を二分探索で探し直せるようにする。
    first_step, *middle_steps, final_step = [
        [i for i, event in enumerate(events) if event.event_type in step.event_types]
        for step in pattern.steps
    ]
    width = timedelta(minutes=pattern.within_minutes)
    times = [event.occurred_at for event in events]
    last_used = -1
    for start in first_step:
        if start <= last_used:
            continue
        deadline = times[start] + width
        matched = [start]
        for step in middle_steps:
            next_pos = bisect_right(step, matched[-1])
            if next_pos == len(step) or times[step[next_pos]] > deadline:
                break
            matched.append(step[next_pos])
        else:
            next_pos = bisect_right(final_step, matched[-1])
            end_pos = bisect_right(final_step, bisect_right(times, deadline) - 1)
            if next_pos >= end_pos:
                continue
            matched.extend(final_step[next_pos:end_pos])
            last_used = matched[-1]
            yield [events[i] for i in matched]
