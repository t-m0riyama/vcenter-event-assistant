"""検知のまとめに使うインベントリの関係を読む（Issue #573 の PR B2）。

正本は ``docs/plans/2026-12-09-detection-grouping.md`` の 3.5・3.6・3.8。

- ホストのクラスタは ``host_cluster`` から、検知ごとの ``first_utc`` の時点で引く。関係の時点の条件
  （``valid_from <= at`` かつ ``valid_to`` が空か ``at`` より後）は影響範囲（``services/inventory_impact.py``）と同じ。
  記録の始まりは ``first_success_at`` だけで、影響範囲の ``max(first_success, now − 保持期間)`` とは違う。理由は
  計画書 1.4 のとおり、関係・観測・イベントは同じ日数で同じジョブが消すので、残っている検知の時点の関係も残っている
  （境目の直後で前の観測だけが消えている場合は、観測の時刻が分からないとして扱う）。
- 問い合わせは、同期の状態に 1 回と、vCenter ごとに関係 1 回・観測の時刻 1 回。検知やホストの数では増えない。
  クラスタでまとまりうる検知が無ければ何も読まない。最初の成功で絞ったあとに 2 台未満になった vCenter では関係を
  読まず、クラスタが 1 つも引けなかった vCenter では観測を読まない。
- 候補のデータストアは、クラスタでまとめたストレージのまとまりがあるときだけ、vCenter ごとに 1 回読む。
- データストアと LUN の対応の表（Issue #562 の PR C、``inventory_datastore_devices``）を、``naa.``・``eui.`` の
  デバイス ID を持つ検知の ``first_utc`` の時点で引く（PR G、計画書 3.9）。修飾なしの要素（小文字のデバイス ID）
  だけに当たれば共有で、そのデータストアを添える。``{ホストの moid}/{デバイス ID}`` だけに当たればローカルで、
  デバイスのまとめから外す（クラスタに落とす）。どちらにも当たらない・両方に当たる（2.2 の規則では起きない）・
  対応のジョブの最初の成功より前・ジョブが無い vCenter は、分からないとして接頭辞の規則のまま。記録が古い（ジョブが
  止まっている）ときも、その時点で開いている行を使う。分類はまとめ方だけを変え、通知の時期はホストごとの判定の
  ままなので、記録が欠けても通知は抜けない。vCenter ごとに、ジョブの状態に 1 回と対応に 1 回読む。
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.storage_mapping import _fit_element, disk_device
from vcenter_event_assistant.db.models import (
    InventoryDatastoreDevice,
    InventoryObject,
    InventoryRelation,
    InventoryStorageSyncState,
    InventorySyncRun,
    InventorySyncState,
)
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.grouping import (
    MIN_GROUP_HOSTS,
    ClusterKey,
    DetectionGroup,
    DeviceKey,
    cluster_candidates,
    cluster_key,
    device_key,
)

# 候補のデータストアの名前を出す上限。これより多ければ件数だけ（計画書 8 章の 4 の決定）。
CANDIDATE_DATASTORE_NAMES_LIMIT = 3
# デバイスのまとまりに添えるデータストアの名前の上限（計画書 3.9）。total は上限で切る前の数。
DEVICE_DATASTORE_NAMES_LIMIT = 10

RelationsStatus = Literal["ok", "stale"]

type _Interval = tuple[datetime, datetime | None, str]


@dataclass(frozen=True, slots=True)
class GroupRelations:
    """検知ごとの ``first_utc`` の時点のクラスタと、観測の時刻。"""

    clusters: dict[ClusterKey, str] = field(default_factory=dict)
    cluster_names: dict[tuple[UUID, str], str] = field(default_factory=dict)
    # vCenter ごとの観測の時刻（古い順）。まとめの対象の ``min first_utc`` 以前の最後の 1 件から読む。
    observations: dict[UUID, list[datetime]] = field(default_factory=dict)
    # 対応の表で、検知の時点にローカルと分かったデバイス（PR G）。
    local_devices: set[DeviceKey] = field(default_factory=set)
    # 対応の表で、検知の時点に共有と分かったデバイスが載っていたデータストア（moid と名前）。
    device_datastores: dict[DeviceKey, tuple[tuple[str, str], ...]] = field(default_factory=dict)

    def cluster_name(self, vcenter_id: UUID, moid: str) -> str | None:
        return self.cluster_names.get((vcenter_id, moid))

    def observed_before(self, vcenter_id: UUID, at: datetime) -> datetime | None:
        """``at`` 以前の最後の観測。保持期間で消えていると None。"""
        times = self.observations.get(vcenter_id, [])
        index = bisect.bisect_right(times, at)
        return times[index - 1] if index else None


@dataclass(frozen=True, slots=True)
class RelationsObservation:
    # 前の観測が分かったメンバーのうち、最も古い観測。全メンバーが分からなければ None。
    observed_at: datetime | None
    status: RelationsStatus
    # 前の観測が分からない（保持期間の境目で消えた）相異なるホストの数。
    unobserved_hosts: int = 0


@dataclass(frozen=True, slots=True)
class CandidateDatastores:
    total: int
    # (moid, 名前)。``total`` が上限を超えたら空。
    items: tuple[tuple[str, str], ...]


def _span(detections: Iterable[PatternDetection]) -> tuple[datetime, datetime]:
    times = [d.first_utc for d in detections]
    return min(times), max(times)


def _overlapping(
    vcenter_id: UUID, kind: str, hosts: Iterable[str], lo: datetime, hi: datetime,
) -> Select[tuple[str, str, datetime, datetime | None, str | None]]:
    """期間 [lo, hi] に重なる、ホストを子とする関係と、親の名前（インベントリの対象が無ければ None）。"""
    relation = InventoryRelation
    return (
        select(relation.child_moid, relation.parent_moid, relation.valid_from, relation.valid_to, InventoryObject.name)
        .outerjoin(
            InventoryObject,
            and_(InventoryObject.vcenter_id == relation.vcenter_id, InventoryObject.moid == relation.parent_moid),
        )
        .where(
            relation.vcenter_id == vcenter_id,
            relation.kind == kind,
            relation.child_moid.in_(sorted(set(hosts))),
            relation.valid_from <= hi,
            or_(relation.valid_to.is_(None), relation.valid_to > lo),
        )
    )


def _parent_at(intervals: Sequence[_Interval], at: datetime) -> list[str]:
    return [parent for start, end, parent in intervals if start <= at and (end is None or end > at)]


def _lookup_device(device: str) -> str:
    # 対応の表に書いた形（末尾の区画の番号を外し、小文字）にそろえる（``storage_mapping.lookup_device_id`` と同じ）。
    found, _ = disk_device(device)
    return (found or device).lower()


async def _read_device_mapping(
    session: AsyncSession, detections: Sequence[PatternDetection], result: GroupRelations,
) -> None:
    """``naa.``・``eui.`` のデバイス ID を持つ検知について、``first_utc`` の時点の対応を読む（PR G）。"""
    # 同じパターン・vCenter のストレージの検知が 1 台だけなら、分類でまとまり方は変わらないので読まない。
    hosts: dict[tuple[str, UUID], set[str]] = defaultdict(set)
    for detection in detections:
        if detection.pattern.group_by == "device_or_cluster":
            hosts[(detection.pattern.id, detection.vcenter_id)].add(detection.entity_moid)
    by_center: dict[UUID, list[tuple[DeviceKey, PatternDetection]]] = defaultdict(list)
    for detection in detections:
        if len(hosts.get((detection.pattern.id, detection.vcenter_id), ())) < MIN_GROUP_HOSTS:
            continue
        key = device_key(detection)
        if key is not None:
            by_center[detection.vcenter_id].append((key, detection))
    if not by_center:
        return
    recorded_since = {
        vid: as_utc(at)
        for vid, at in (await session.execute(
            select(InventoryStorageSyncState.vcenter_id, InventoryStorageSyncState.mapping_first_success_at)
            .where(
                InventoryStorageSyncState.vcenter_id.in_(sorted(by_center)),
                InventoryStorageSyncState.mapping_first_success_at.is_not(None),
            )
        )).all()
    }
    devices = InventoryDatastoreDevice
    name = func.coalesce(
        func.nullif(devices.datastore_name, ""), func.nullif(InventoryObject.name, ""), devices.datastore_moid,
    )
    for vid, keyed in by_center.items():
        since = recorded_since.get(vid)
        if since is None:
            continue
        keyed = [(key, d) for key, d in keyed if d.first_utc >= since]
        if not keyed:
            continue
        # 要素の候補: 修飾なし（共有）と、ホストで修飾したもの（ローカル）。
        candidates: dict[DeviceKey, tuple[str, str]] = {}
        for key, detection in keyed:
            device = _lookup_device(key[3])
            candidates[key] = (_fit_element(device), _fit_element(f"{detection.entity_moid}/{device}"))
        elements = sorted({element for pair in candidates.values() for element in pair})
        lo, hi = _span(d for _, d in keyed)
        rows: dict[str, list[tuple[datetime, datetime | None, str, str]]] = defaultdict(list)
        for element, moid, ds_name, start, end in (await session.execute(
            select(devices.device_element, devices.datastore_moid, name, devices.valid_from, devices.valid_to)
            .outerjoin(
                InventoryObject,
                and_(InventoryObject.vcenter_id == vid, InventoryObject.moid == devices.datastore_moid),
            )
            .where(
                devices.vcenter_id == vid,
                devices.device_element.in_(elements),
                devices.valid_from <= hi,
                or_(devices.valid_to.is_(None), devices.valid_to > lo),
            )
        )).all():
            rows[element].append((as_utc(start), as_utc(end) if end is not None else None, moid, ds_name))
        for key, detection in keyed:
            shared_element, local_element = candidates[key]

            def open_at(element: str) -> list[tuple[str, str]]:
                return sorted({
                    (moid, ds_name) for start, end, moid, ds_name in rows.get(element, ())
                    if start <= detection.first_utc and (end is None or end > detection.first_utc)
                })

            shared, local = open_at(shared_element), open_at(local_element)
            if shared and not local:
                result.device_datastores[key] = tuple(shared)
            elif local and not shared:
                result.local_devices.add(key)


def device_datastores(group: DetectionGroup, relations: GroupRelations) -> CandidateDatastores | None:
    """デバイスのまとまりのメンバーが、``first_utc`` の時点で載っていたデータストア（対応の表で共有と分かったもの）。

    対応が 1 件も無ければ None。名前は 10 件まで（``total`` は切る前の数）。名前の小文字・名前・moid の順。
    画面に出すだけで、通知・調査資料の出力・LLM には渡さない（計画書 6 章の PR G の決定）。
    """
    if group.scope.kind != "device":
        return None
    found: dict[str, str] = {}
    for member in group.members:
        key = device_key(member)
        for moid, ds_name in relations.device_datastores.get(key, ()) if key is not None else ():
            found[moid] = ds_name
    if not found:
        return None
    items = sorted(found.items(), key=lambda item: (item[1].lower(), item[1], item[0]))
    return CandidateDatastores(total=len(items), items=tuple(items[:DEVICE_DATASTORE_NAMES_LIMIT]))


async def read_group_relations(session: AsyncSession, detections: Sequence[PatternDetection]) -> GroupRelations:
    """``first_utc`` の時点の、デバイスの対応（共有かローカルか）と、クラスタでまとまりうる検知のクラスタと観測の時刻を読む。"""
    result = GroupRelations()
    await _read_device_mapping(session, detections, result)
    candidates = cluster_candidates(detections, result.local_devices)
    if not candidates:
        return result
    by_center: dict[UUID, list[PatternDetection]] = defaultdict(list)
    for detection in candidates:
        by_center[detection.vcenter_id].append(detection)

    first_success = {
        vid: as_utc(at)
        for vid, at in (await session.execute(
            select(InventorySyncState.vcenter_id, InventorySyncState.first_success_at)
            .where(InventorySyncState.vcenter_id.in_(sorted(by_center)), InventorySyncState.first_success_at.is_not(None))
        )).all()
    }
    for vid, members in by_center.items():
        recorded_since = first_success.get(vid)
        if recorded_since is None:
            continue
        members = [d for d in members if d.first_utc >= recorded_since]
        # まとまりの最小の台数に満たなければクラスタでまとまらないので、関係を読まない。
        if len({d.entity_moid for d in members}) < MIN_GROUP_HOSTS:
            continue
        lo, hi = _span(members)
        intervals: dict[str, list[_Interval]] = defaultdict(list)
        for host, cluster, start, end, name in (
            await session.execute(_overlapping(vid, "host_cluster", (d.entity_moid for d in members), lo, hi))
        ).all():
            intervals[host].append((as_utc(start), as_utc(end) if end is not None else None, cluster))
            if name:
                result.cluster_names[(vid, cluster)] = name
        resolved = []
        for detection in members:
            clusters = _parent_at(intervals.get(detection.entity_moid, ()), detection.first_utc)
            # ホストの親は 1 つ。同時に 2 つ記録されていたら、どちらとも決めない。
            if len(clusters) == 1:
                result.clusters[cluster_key(detection)] = clusters[0]
                resolved.append(detection)
        # クラスタが 1 つも引けなければ、まとまりは無いので観測を読まない。
        if not resolved:
            continue
        lo, hi = _span(resolved)

        observed_at = InventorySyncRun.observed_at
        in_center = InventorySyncRun.vcenter_id == vid
        floor = select(func.max(observed_at)).where(in_center, observed_at <= lo).scalar_subquery()
        times = (await session.scalars(
            select(observed_at)
            .where(in_center, observed_at <= hi, observed_at >= func.coalesce(floor, lo))
            .order_by(observed_at)
        )).all()
        result.observations[vid] = [as_utc(t) for t in times]
    return result


def relations_observation(
    group: DetectionGroup, relations: GroupRelations, stale_after: timedelta,
) -> RelationsObservation:
    """まとまりの関係の時刻（メンバーの ``first_utc`` 以前の最後の観測のうち最も古いもの）と状態。

    メンバーの ``first_utc`` から直前の観測までの間が ``stale_after``（同期の間隔の 2 倍）を超えたメンバーがいれば
    ``stale``。前の観測が無いメンバー（保持期間の境目で消えた）がいるときも ``stale`` にし、その相異なるホストの数を
    ``unobserved_hosts`` に入れる。時刻は分かったメンバーのうち最も古い観測で、全メンバーが分からなければ None。
    """
    previous = [(m, relations.observed_before(group.vcenter_id, m.first_utc)) for m in group.members]
    known = [(m.first_utc, prev) for m, prev in previous if prev is not None]
    unobserved = len({m.entity_moid for m, prev in previous if prev is None})
    stale = unobserved > 0 or any(at - prev > stale_after for at, prev in known)
    observed_at = min((prev for _, prev in known), default=None)
    return RelationsObservation(observed_at, "stale" if stale else "ok", unobserved)


def _wants_candidates(group: DetectionGroup) -> bool:
    return group.scope.kind == "cluster" and group.pattern.group_by == "device_or_cluster"


async def read_candidate_datastores(
    session: AsyncSession, groups: Sequence[DetectionGroup],
) -> dict[str, CandidateDatastores]:
    """クラスタでまとめたストレージのまとまりに、全メンバーが ``first_utc`` の時点でマウントしていたデータストア。

    鍵は ``group_id``。原因ではなく候補。クラスタでまとめたストレージのまとまりが無ければ何も読まない。
    """
    by_center: dict[UUID, list[DetectionGroup]] = defaultdict(list)
    for group in groups:
        if _wants_candidates(group):
            by_center[group.vcenter_id].append(group)
    result: dict[str, CandidateDatastores] = {}
    for vid, center_groups in by_center.items():
        members = [m for g in center_groups for m in g.members]
        lo, hi = _span(members)
        intervals: dict[str, list[_Interval]] = defaultdict(list)
        names: dict[str, str] = {}
        for host, datastore, start, end, name in (
            await session.execute(_overlapping(vid, "host_datastore", (m.entity_moid for m in members), lo, hi))
        ).all():
            intervals[host].append((as_utc(start), as_utc(end) if end is not None else None, datastore))
            # 空の名前は moid を出す（影響範囲の nullif(name, '') と同じ）。
            names[datastore] = name or datastore
        for group in center_groups:
            shared: set[str] | None = None
            for member in group.members:
                mounted = set(_parent_at(intervals.get(member.entity_moid, ()), member.first_utc))
                shared = mounted if shared is None else shared & mounted
            shared = shared or set()
            items = (
                tuple(sorted(
                    ((moid, names[moid]) for moid in shared), key=lambda item: (item[1].lower(), item[1], item[0]),
                ))
                if len(shared) <= CANDIDATE_DATASTORE_NAMES_LIMIT else ()
            )
            result[group.group_id] = CandidateDatastores(total=len(shared), items=items)
    return result
