"""判定したあとの検知を、共通の対象でまとめる純関数（Issue #573）。

検知の判定（``detection.py``）は変えず、判定した検知の一覧をあとからまとめる。正本は
``docs/plans/2026-12-09-detection-grouping.md`` の 3 章。

- 共通の対象は、PDL と APD の共有のデバイス ID（``naa.``・``eui.``。PDL は PR B1、APD は本文から取る PR C）と、
  検知の ``first_utc`` の時点のクラスタ（PR B2）。まずデバイスでまとめ、次の検知をクラスタでまとめる。
  - ``group_by`` が ``cluster`` のパターン。
  - ``device_or_cluster`` で共有のデバイス ID が取れない検知（``mpx.``・``t10.``・``vml.`` などはホストをまたいで
    同じ名前になりうるので使わない）。
  - APD で、本文のデバイス ID ではまとまりに入れなかった検知（相手のホストがいない）。ESXi の版で本文の形式が
    混ざっても、B2 のとおり同じクラスタでまとまるようにするため。PDL はデバイスが検知の単位なので、相手が
    いなくてもクラスタに落とさない。
  - ``naa.``・``eui.`` でも、データストアと LUN の対応の表（Issue #562 の PR C）で、検知の ``first_utc`` の時点に
    ホストで修飾した要素（ローカル）として記録されていたデバイス（PR G）。呼ぶ側が ``device_key`` の集合で渡す。
  クラスタは呼ぶ側が関係から引いて渡す（``group_relations.read_group_relations``）。渡さなければ B1 と同じ。
- 時間の窓は上限つきの連鎖。同じパターン・vCenter・共通の対象の検知を ``first_utc`` の順に並べ、次の検知の
  ``first_utc`` が、まとまりの中で最も新しい ``first_utc`` から時間幅以内で、かつ最初のメンバーの
  ``first_utc`` から時間幅の 3 倍以内ならつなぐ。
- 相異なるホストが 2 台以上のときだけまとまりにし、それ以外は単独の検知のまま返す。
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from vcenter_event_assistant.device_ids import SHAREABLE_DEVICE_PREFIXES
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.query import sort_for_display

GroupScopeKind = Literal["device", "cluster"]

# 最初のメンバーからの、まとまりの開始の幅の上限（パターンの時間幅の倍数）。
GROUP_SPAN_FACTOR = 3
MIN_GROUP_HOSTS = 2


@dataclass(frozen=True, slots=True)
class GroupScope:
    kind: GroupScopeKind
    # デバイスなら小文字のデバイス ID、クラスタなら moid。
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
        return _device_of(self.members[0]) if self.scope.kind == "device" else None

    @property
    def group_id(self) -> str:
        """応答の中でまとまりを見分けるための ID。保存しない。``first_utc`` が変わると変わる。

        画面はこの値を使わない（手掛かりの鍵は、対象の組と ``first_utc`` から画面で作る。計画書 3.7）。
        """
        raw = f"{self.vcenter_id}:{self.pattern.id}:{self.scope.kind}:{self.scope.value}:{int(self.first_utc.timestamp())}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


DetectionRow = PatternDetection | DetectionGroup
# 検知の ``first_utc`` の時点のクラスタを引く鍵（vCenter・ホストの moid・``first_utc``）。
type ClusterKey = tuple[UUID, str, datetime]
# 対応の表でローカルと分かったデバイスを引く鍵（vCenter・ホストの moid・``first_utc``・小文字のデバイス ID）。
type DeviceKey = tuple[UUID, str, datetime, str]


def cluster_key(detection: PatternDetection) -> ClusterKey:
    return (detection.vcenter_id, detection.entity_moid, detection.first_utc)


def _device_of(detection: PatternDetection) -> str | None:
    # PDL は検知のデバイス、APD はまとめるときだけ使う本文のデバイス。
    return detection.device_id if detection.device_id is not None else detection.group_device_id


def _prefixed_device(detection: PatternDetection) -> str | None:
    device = _device_of(detection)
    if device is None:
        return None
    device = device.lower()
    return device if device.startswith(SHAREABLE_DEVICE_PREFIXES) else None


def device_key(detection: PatternDetection) -> DeviceKey | None:
    """対応の表を引く鍵。接頭辞が ``naa.``・``eui.`` のデバイス ID が無ければ None（引かない）。"""
    device = _prefixed_device(detection)
    if device is None:
        return None
    return (detection.vcenter_id, detection.entity_moid, detection.first_utc, device)


def shared_device_id(detection: PatternDetection, local_devices: Container[DeviceKey] = frozenset()) -> str | None:
    """デバイスでまとめてよい ID（小文字）。

    ``naa.``・``eui.`` 以外と、取れないときは None。``local_devices``（対応の表でローカルと分かったデバイスの
    ``device_key``）に入る検知も None。
    """
    key = device_key(detection)
    if key is None or key in local_devices:
        return None
    return key[3]


def _falls_to_cluster(detection: PatternDetection, local_devices: Container[DeviceKey]) -> bool:
    """デバイスを見る前から、クラスタでまとめうる検知か（``cluster`` のパターンと、共有のデバイス ID が無い検知）。"""
    group_by = detection.pattern.group_by
    return group_by == "cluster" or (
        group_by == "device_or_cluster" and shared_device_id(detection, local_devices) is None
    )


def _device_bucket_key(
    detection: PatternDetection, local_devices: Container[DeviceKey],
) -> tuple[str, UUID, str] | None:
    if detection.pattern.group_by != "device_or_cluster":
        return None
    device = shared_device_id(detection, local_devices)
    return (detection.pattern.id, detection.vcenter_id, device) if device is not None else None


@dataclass(frozen=True, slots=True)
class _DeviceSplit:
    groups: list[DetectionGroup]
    # まとまりに入れず、単独のまま返す検知（PDL）。
    singles: list[PatternDetection]
    # クラスタでまとめうる検知（デバイスのまとまりに入れなかった APD を含む）。入力の順。
    cluster_pool: list[PatternDetection]


def _split_by_device(
    detections: Sequence[PatternDetection], local_devices: Container[DeviceKey],
) -> _DeviceSplit:
    buckets: dict[tuple[str, UUID, str], list[PatternDetection]] = defaultdict(list)
    for detection in detections:
        key = _device_bucket_key(detection, local_devices)
        if key is not None:
            buckets[key].append(detection)
    groups: list[DetectionGroup] = []
    singles: list[PatternDetection] = []
    back_to_cluster: set[int] = set()
    for (_, vcenter_id, device), bucket in sorted(buckets.items(), key=lambda item: item[0]):
        for chain in _chains(bucket[0].pattern, bucket):
            if len({d.entity_moid for d in chain}) >= MIN_GROUP_HOSTS:
                sort_for_display(chain, lambda d: d)
                groups.append(DetectionGroup(chain[0].pattern, vcenter_id, GroupScope("device", device), tuple(chain)))
                continue
            for detection in chain:
                # 本文から取った ID（APD）は検知の単位ではないので、相手がいなければクラスタの候補に戻す。
                if detection.device_id is None:
                    back_to_cluster.add(id(detection))
                else:
                    singles.append(detection)
    pool = [d for d in detections if _falls_to_cluster(d, local_devices) or id(d) in back_to_cluster]
    return _DeviceSplit(groups, singles, pool)


def cluster_candidates(
    detections: Sequence[PatternDetection], local_devices: Container[DeviceKey] = frozenset(),
) -> list[PatternDetection]:
    """クラスタでまとめうる検知のうち、同じパターン・vCenter に相異なるホストが 2 台以上あるもの。

    空なら、クラスタでまとまるものは無いので、関係を読まなくてよい。
    """
    pool = _split_by_device(detections, local_devices).cluster_pool
    hosts: dict[tuple[str, UUID], set[str]] = defaultdict(set)
    for detection in pool:
        hosts[(detection.pattern.id, detection.vcenter_id)].add(detection.entity_moid)
    return [d for d in pool if len(hosts[(d.pattern.id, d.vcenter_id)]) >= MIN_GROUP_HOSTS]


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


def group_detections(
    detections: Sequence[PatternDetection], clusters: Mapping[ClusterKey, str] | None = None,
    local_devices: Container[DeviceKey] = frozenset(),
) -> list[DetectionRow]:
    """検知をまとめ、単独の検知とまとまりを表示の順に並べて返す。

    ``clusters`` は、検知ごとの ``first_utc`` の時点のクラスタの moid（``cluster_key`` で引く）。無い検知は
    クラスタでまとめない。``local_devices`` は、対応の表でローカルと分かったデバイスの ``device_key``（PR G）。

    行の並びは、レベルの高い順、行の ``last_utc``（まとまりならメンバーの最大）の新しい順。同順位は、行の
    表示の順で先頭のメンバーの同順位の規則（``sort_detections_for_display``）で決める。こうすると、まとめる
    前の検知の上位 N 件は、どれも行の上位 N 件に、行かそのメンバーとして入る。
    """
    split = _split_by_device(detections, local_devices)
    rows: list[DetectionRow] = [*split.groups, *split.singles]
    in_split = {id(d) for d in split.singles} | {id(m) for g in split.groups for m in g.members}
    pool = {id(d) for d in split.cluster_pool}
    # まとめる層の無いパターン（ha-failover）は単独のまま。
    rows.extend(d for d in detections if id(d) not in in_split and id(d) not in pool)

    buckets: dict[tuple[str, UUID, GroupScope], list[PatternDetection]] = defaultdict(list)
    for detection in split.cluster_pool:
        # クラスタの関係が無い（スタンドアロン・同期の最初の成功より前など）検知は単独のまま。
        cluster = (clusters or {}).get(cluster_key(detection))
        if cluster is None:
            rows.append(detection)
        else:
            buckets[(detection.pattern.id, detection.vcenter_id, GroupScope("cluster", cluster))].append(detection)

    for (_, vcenter_id, scope), bucket in buckets.items():
        for chain in _chains(bucket[0].pattern, bucket):
            if len({d.entity_moid for d in chain}) < MIN_GROUP_HOSTS:
                rows.extend(chain)
                continue
            sort_for_display(chain, lambda d: d)
            rows.append(DetectionGroup(chain[0].pattern, vcenter_id, scope, tuple(chain)))

    sort_for_display(rows, _display_head)
    return rows
