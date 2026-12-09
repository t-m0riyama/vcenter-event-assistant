"""判定したあとの検知を、共通の対象でまとめる純関数（Issue #573）。

検知の判定（``detection.py``）は変えず、判定した検知の一覧をあとからまとめる。正本は
``docs/plans/2026-12-09-detection-grouping.md`` の 3 章。

- 共通の対象は、PR B1 では PDL の共有のデバイス ID（``naa.``・``eui.``）だけ。``mpx.``・``t10.``・``vml.`` などは
  ホストをまたいで同じ名前になりうるので使わない。クラスタでのまとめ（関係の読み取り）は PR B2 で
  ``_scope_of`` に足す。
- 時間の窓は上限つきの連鎖。同じパターン・vCenter・共通の対象の検知を ``first_utc`` の順に並べ、次の検知の
  ``first_utc`` が、まとまりの中で最も新しい ``first_utc`` から時間幅以内で、かつ最初のメンバーの
  ``first_utc`` から時間幅の 3 倍以内ならつなぐ。
- 相異なるホストが 2 台以上のときだけまとまりにし、それ以外は単独の検知のまま返す。
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from vcenter_event_assistant.services.event_patterns.definitions import EventPattern
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.query import sort_for_display

GroupScopeKind = Literal["device", "cluster"]

# 世界で一意の識別子の規格（NAA・EUI-64）の接頭辞。大小文字を区別しない。
SHAREABLE_DEVICE_PREFIXES = ("naa.", "eui.")
# 最初のメンバーからの、まとまりの開始の幅の上限（パターンの時間幅の倍数）。
GROUP_SPAN_FACTOR = 3
MIN_GROUP_HOSTS = 2


@dataclass(frozen=True, slots=True)
class GroupScope:
    kind: GroupScopeKind
    # デバイスなら小文字のデバイス ID、クラスタなら moid（B2）。
    value: str


@dataclass(frozen=True, slots=True)
class DetectionGroup:
    """同じパターン・vCenter・共通の対象で、同じ頃に始まった、2 台以上のホストの検知。"""

    pattern: EventPattern
    vcenter_id: UUID
    scope: GroupScope
    # 表示の順（検知と同じ規則）。先頭がまとまりの並びの代表になる。
    members: tuple[PatternDetection, ...]

    @property
    def first_utc(self) -> datetime:
        return min(m.first_utc for m in self.members)

    @property
    def last_utc(self) -> datetime:
        return max(m.last_utc for m in self.members)

    @property
    def host_count(self) -> int:
        return len({m.entity_moid for m in self.members})

    @property
    def event_count(self) -> int:
        return sum(len(m.event_ids) for m in self.members)

    @property
    def display_device_id(self) -> str | None:
        """画面に出すデバイス ID。まとめる鍵は小文字だが、表示は代表のメンバーの元の大小文字にそろえる。"""
        return self.members[0].device_id if self.scope.kind == "device" else None

    @property
    def group_id(self) -> str:
        """応答の中で行と手掛かりを結ぶための ID。保存しない。``first_utc`` が変わると変わる。"""
        raw = f"{self.vcenter_id}:{self.pattern.id}:{self.scope.kind}:{self.scope.value}:{int(self.first_utc.timestamp())}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


DetectionRow = PatternDetection | DetectionGroup


def shared_device_id(detection: PatternDetection) -> str | None:
    """デバイスでまとめてよい ID（小文字）。``naa.``・``eui.`` 以外と、取れないときは None。"""
    device = detection.device_id
    if device is None:
        return None
    device = device.lower()
    return device if device.startswith(SHAREABLE_DEVICE_PREFIXES) else None


def _scope_of(detection: PatternDetection) -> GroupScope | None:
    if detection.pattern.group_by != "device_or_cluster":
        # クラスタでのまとめは PR B2（関係を読んでから決める）。
        return None
    device = shared_device_id(detection)
    return GroupScope("device", device) if device is not None else None


def _chains(pattern: EventPattern, detections: list[PatternDetection]) -> list[list[PatternDetection]]:
    width = timedelta(minutes=pattern.within_minutes)
    span = width * GROUP_SPAN_FACTOR
    chains: list[list[PatternDetection]] = []
    for detection in sorted(detections, key=lambda d: (d.first_utc, d.entity_moid, d.event_ids[0])):
        if chains:
            chain = chains[-1]
            if detection.first_utc - chain[-1].first_utc <= width and detection.first_utc - chain[0].first_utc <= span:
                chain.append(detection)
                continue
        chains.append([detection])
    return chains


def _display_head(row: DetectionRow) -> PatternDetection:
    return row.members[0] if isinstance(row, DetectionGroup) else row


def group_detections(detections: Sequence[PatternDetection]) -> list[DetectionRow]:
    """検知をまとめ、単独の検知とまとまりを表示の順に並べて返す。

    行の並びは、レベルの高い順、行の ``last_utc``（まとまりならメンバーの最大）の新しい順。同順位は、行の
    表示の順で先頭のメンバーの同順位の規則（``sort_detections_for_display``）で決める。こうすると、まとめる
    前の検知の上位 N 件は、どれも行の上位 N 件に、行かそのメンバーとして入る。
    """
    rows: list[DetectionRow] = []
    buckets: dict[tuple[str, UUID, GroupScope], list[PatternDetection]] = defaultdict(list)
    for detection in detections:
        scope = _scope_of(detection)
        if scope is None:
            rows.append(detection)
        else:
            buckets[(detection.pattern.id, detection.vcenter_id, scope)].append(detection)

    for (_, vcenter_id, scope), bucket in buckets.items():
        for chain in _chains(bucket[0].pattern, bucket):
            if len({d.entity_moid for d in chain}) < MIN_GROUP_HOSTS:
                rows.extend(chain)
                continue
            sort_for_display(chain, lambda d: d)
            rows.append(DetectionGroup(chain[0].pattern, vcenter_id, scope, tuple(chain)))

    sort_for_display(rows, _display_head)
    return rows
