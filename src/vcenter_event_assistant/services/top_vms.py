"""指定期間のホストのピークと、所属中の VM の指標別上位を引く。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.inventory import (
    HostMetricPeak,
    InventoryTopVmsResponse,
    TopVm,
    TopVmMetric,
)
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.vm_perf import METRIC_DEFINITIONS
from vcenter_event_assistant.db.models import InventoryObject, MetricSample, VCenter
from vcenter_event_assistant.db.sqlite_hints import indexed_by
from vcenter_event_assistant.services.inventory_impact import vm_host_intervals

DEFAULT_TOP_VM_LIMIT = 5
MAX_TOP_VM_LIMIT = 20

_VM_METRIC_KEYS = tuple(
    definition.key
    for definition in METRIC_DEFINITIONS
    if definition.entity_type == "VirtualMachine"
)
# 対象・指標・時刻の複合索引。SQLite は、条件の書き方が少し変わるだけで vCenter・指標・時刻の索引を選び、
# VM ごとに vCenter の全 VM の行を読むことがあるので固定する。
_ENTITY_INDEX_HINT = indexed_by("ix_metric_samples_vcenter_entity_metric_sampled")
_HOST_METRIC_KEYS = (
    "host.cpu.usage_pct",
    "host.mem.state",
    "host.cpu.ready_pct",
    "host.disk.max_latency_ms",
)


async def _vm_metrics(
    session: AsyncSession,
    vcenter_id: UUID,
    host_moid: str,
    from_time: datetime,
    to_time: datetime,
    limit: int,
) -> list[TopVmMetric]:
    sample = MetricSample
    collation = "C" if session.get_bind().dialect.name == "postgresql" else "BINARY"
    intervals = vm_host_intervals(vcenter_id, host_moid, from_time, to_time).subquery()
    # 対象 VM を先に絞り、対象・指標・時刻の複合索引でサンプルを引く。
    vms = select(intervals.c.vm_moid).distinct().subquery()
    # 同じ点に複数の区間が当たっても、点は一度だけ数える。
    on_host = (
        select(1)
        .select_from(intervals)
        .where(
            intervals.c.vm_moid == sample.entity_moid,
            intervals.c.valid_from <= sample.sampled_at,
            or_(
                intervals.c.valid_to.is_(None), sample.sampled_at < intervals.c.valid_to
            ),
        )
        .exists()
    )
    # 値が 0 の行は、負荷が無いことの記録なので、順位にも点の数にも入れない。
    counted = (
        sample.vcenter_id == vcenter_id,
        sample.entity_type == "VirtualMachine",
        sample.metric_key.in_(_VM_METRIC_KEYS),
        sample.sampled_at >= from_time,
        sample.sampled_at < to_time,
        sample.value > 0,
        on_host,
    )
    # 期間の全行を並べ替えないよう、先に指標と VM ごとに 1 行へまとめる。
    groups = (
        select(
            sample.metric_key,
            sample.entity_moid.label("vm_moid"),
            func.max(func.nullif(sample.entity_name, "").collate(collation)).label(
                "sample_name"
            ),
            func.max(sample.value).label("peak_value"),
            func.count().label("points"),
        )
        .join(vms, vms.c.vm_moid == sample.entity_moid)
        .where(*counted)
        .group_by(sample.metric_key, sample.entity_moid)
        .with_hint(MetricSample.__table__, _ENTITY_INDEX_HINT, dialect_name="sqlite")
        .subquery()
    )
    ranked = select(
        groups.c.metric_key,
        groups.c.vm_moid,
        # 各指標で同じ名前を返すため、上位に絞る前に、対象 VM の全指標から名前を選ぶ。
        func.max(groups.c.sample_name.collate(collation))
        .over(partition_by=groups.c.vm_moid)
        .label("sample_name"),
        groups.c.peak_value,
        groups.c.points,
        func.row_number()
        .over(
            partition_by=groups.c.metric_key,
            order_by=(
                groups.c.peak_value.desc(),
                groups.c.vm_moid.collate(collation),
            ),
        )
        .label("vm_rank"),
    ).subquery()
    # LIMIT は行を減らさない（指標ごとに limit 行まで）。上位が少ないことを PostgreSQL に伝える。
    top = (
        select(ranked)
        .where(ranked.c.vm_rank <= limit)
        .limit(limit * len(_VM_METRIC_KEYS))
        .subquery()
    )
    # 上位の組だけ、最大値の点を引き直して最初の時刻を選ぶ。所属していない間の同じ値を
    # 拾わないよう、まとめたときと同じ条件を付ける。結合にすると、どちらの DB も全 VM の行を
    # もう一度読む計画を選ぶので、組ごとに引く副問い合わせにする。
    peak_at = (
        select(
            func.first_value(sample.sampled_at, type_=sample.sampled_at.type).over(
                order_by=(sample.value.desc(), sample.sampled_at)
            )
        )
        .where(
            sample.entity_moid == top.c.vm_moid,
            sample.metric_key == top.c.metric_key,
            sample.value == top.c.peak_value,
            *counted,
        )
        .limit(1)
        .with_hint(MetricSample.__table__, _ENTITY_INDEX_HINT, dialect_name="sqlite")
        .scalar_subquery()
    )
    rows = await session.execute(
        select(
            top.c.metric_key,
            top.c.vm_moid,
            func.coalesce(
                func.nullif(InventoryObject.name, ""),
                top.c.sample_name,
                top.c.vm_moid,
            ).label("name"),
            top.c.peak_value,
            peak_at.label("peak_at"),
            top.c.points,
        )
        .outerjoin(
            InventoryObject,
            (InventoryObject.vcenter_id == vcenter_id)
            & (InventoryObject.moid == top.c.vm_moid),
        )
        .order_by(top.c.metric_key.collate(collation), top.c.vm_rank)
    )
    metrics: dict[str, list[TopVm]] = {}
    for metric_key, vm_moid, name, peak_value, peak_at, points in rows:
        metrics.setdefault(metric_key, []).append(
            TopVm(
                vm_moid=vm_moid,
                name=name,
                peak_value=peak_value,
                peak_at_utc=as_utc(peak_at),
                points=points,
            )
        )
    return [TopVmMetric(metric_key=key, vms=vms) for key, vms in metrics.items()]


async def _host_peaks(
    session: AsyncSession,
    vcenter_id: UUID,
    host_moid: str,
    from_time: datetime,
    to_time: datetime,
) -> list[HostMetricPeak]:
    sample = MetricSample
    peaks = (
        select(
            sample.metric_key,
            sample.value,
            sample.sampled_at,
            func.row_number()
            .over(
                partition_by=sample.metric_key,
                order_by=(sample.value.desc(), sample.sampled_at),
            )
            .label("peak_row"),
        )
        .where(
            sample.vcenter_id == vcenter_id,
            sample.entity_moid == host_moid,
            sample.entity_type == "HostSystem",
            sample.metric_key.in_(_HOST_METRIC_KEYS),
            sample.sampled_at >= from_time,
            sample.sampled_at < to_time,
        )
        .subquery()
    )
    rows = await session.execute(
        select(peaks.c.metric_key, peaks.c.value, peaks.c.sampled_at).where(
            peaks.c.peak_row == 1
        )
    )
    return [
        HostMetricPeak(metric_key=key, peak_value=value, peak_at_utc=as_utc(at))
        for key, value, at in sorted(rows, key=lambda row: row[0])
    ]


async def get_top_vms(
    session: AsyncSession,
    *,
    vcenter_id: UUID,
    host_moid: str,
    from_time: datetime,
    to_time: datetime,
    limit: int = DEFAULT_TOP_VM_LIMIT,
) -> InventoryTopVmsResponse | None:
    """None は登録されていない vCenter を表す。"""
    target = (
        await session.execute(
            select(InventoryObject.entity_type)
            .select_from(VCenter)
            .outerjoin(
                InventoryObject,
                (InventoryObject.vcenter_id == VCenter.id)
                & (InventoryObject.moid == host_moid),
            )
            .where(VCenter.id == vcenter_id)
        )
    ).one_or_none()
    if target is None:
        return None
    if target.entity_type != "HostSystem":
        return InventoryTopVmsResponse(
            host_moid=host_moid, is_host=False, host_peaks=[], metrics=[]
        )

    from_time, to_time = as_utc(from_time), as_utc(to_time)
    return InventoryTopVmsResponse(
        host_moid=host_moid,
        is_host=True,
        host_peaks=await _host_peaks(
            session, vcenter_id, host_moid, from_time, to_time
        ),
        metrics=await _vm_metrics(
            session, vcenter_id, host_moid, from_time, to_time, limit
        ),
    )
