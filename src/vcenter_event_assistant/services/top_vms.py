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
from vcenter_event_assistant.services.inventory_impact import vm_host_intervals

DEFAULT_TOP_VM_LIMIT = 5
MAX_TOP_VM_LIMIT = 20

_VM_METRIC_KEYS = tuple(
    definition.key
    for definition in METRIC_DEFINITIONS
    if definition.entity_type == "VirtualMachine"
)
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
    series = (sample.metric_key, sample.entity_moid)
    # 各指標で同じ名前を返すため、対象 VM の全指標から名前を選ぶ。
    sample_name = func.max(func.nullif(sample.entity_name, "").collate(collation)).over(
        partition_by=sample.entity_moid
    )
    samples = (
        select(
            sample.metric_key,
            sample.entity_moid.label("vm_moid"),
            sample_name.label("sample_name"),
            sample.value.label("peak_value"),
            sample.sampled_at.label("peak_at"),
            func.count().over(partition_by=series).label("points"),
            func.row_number()
            .over(
                partition_by=series, order_by=(sample.value.desc(), sample.sampled_at)
            )
            .label("peak_row"),
        )
        .join(vms, vms.c.vm_moid == sample.entity_moid)
        .where(
            sample.vcenter_id == vcenter_id,
            sample.entity_type == "VirtualMachine",
            sample.metric_key.in_(_VM_METRIC_KEYS),
            sample.sampled_at >= from_time,
            sample.sampled_at < to_time,
            on_host,
        )
        .subquery()
    )
    ranked = (
        select(
            samples.c.metric_key,
            samples.c.vm_moid,
            samples.c.sample_name,
            samples.c.peak_value,
            samples.c.peak_at,
            samples.c.points,
            func.row_number()
            .over(
                partition_by=samples.c.metric_key,
                order_by=(
                    samples.c.peak_value.desc(),
                    samples.c.vm_moid.collate(collation),
                ),
            )
            .label("vm_rank"),
        )
        .where(samples.c.peak_row == 1)
        .subquery()
    )
    rows = await session.execute(
        select(
            ranked.c.metric_key,
            ranked.c.vm_moid,
            func.coalesce(
                func.nullif(InventoryObject.name, ""),
                ranked.c.sample_name,
                ranked.c.vm_moid,
            ).label("name"),
            ranked.c.peak_value,
            ranked.c.peak_at,
            ranked.c.points,
        )
        .outerjoin(
            InventoryObject,
            (InventoryObject.vcenter_id == vcenter_id)
            & (InventoryObject.moid == ranked.c.vm_moid),
        )
        .where(ranked.c.vm_rank <= limit)
        .order_by(ranked.c.metric_key.collate(collation), ranked.c.vm_rank)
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
