"""データストアと LUN の対応・NFS の接続先のジョブ（Issue #562 の PR C、計画書 2.3・2.9）。

- 対応は独自の表 ``inventory_datastore_devices``（履歴つき）に書く。関係の表には書かない。開いた行は
  観測に無くなったときだけ閉じる。読めなかった・届かない・``info.vmfs`` が無いデータストアは持ち越す。
- NFS の接続先は状態の表にキー ``storage.nfs``（対象はデータストア、要素なし）で書く。保存は
  ``apply_entity_states`` にこのキーの規則（``STORAGE_NFS_RULES``）だけを渡す。接続先はそのまま保存し
  （8.3 の N3）、viewer 以上の API で返す。LLM と調査資料の出力には渡さない。
- 3600 秒ごと（``storage_mapping_interval_seconds``）の、600 秒の同期ともマウントのジョブとも別の
  ジョブである。読み取りはジョブ専用のスレッドで、保存のトランザクションのときだけ vCenter ごとの
  ロックを取る（``services/storage_jobs.py``）。
- ログ・警告・収集の状態には、moid・件数・例外の型の名前だけを出す（接続先・データストアの名前・
  デバイス ID は出さない）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Thread
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import and_, case, func, insert, literal, or_, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.inventory import (
    DeviceDatastoreStatus,
    DeviceLookupDatastore,
    DeviceLookupResponse,
    DeviceLookupVm,
    DeviceLookupVms,
    DeviceVmStatus,
    ImpactLunStatus,
    InventoryChange,
    InventoryChanges,
    InventoryImpactLun,
    InventoryImpactLuns,
    InventoryImpactResponse,
    InventoryTarget,
)
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.storage_mapping import (
    StorageMappingRead,
    _fit_element,
    disk_device,
    read_storage_mapping,
)
from vcenter_event_assistant.db.models import (
    InventoryDatastoreDevice,
    InventoryEntityState,
    InventoryObject,
    InventoryStorageSyncState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.device_ids import DEVICE_ID_PATTERN
from vcenter_event_assistant.services.inventory_impact import (
    name_order,
    related_moids,
    relations_observed_before,
    relations_recorded_since,
    relations_stale_after,
)
from vcenter_event_assistant.mocks.mock_inventory import mock_storage_mapping
from vcenter_event_assistant.services import inventory, storage_jobs
from vcenter_event_assistant.services.entity_state import (
    EntityStateObservation,
    ObservedEntity,
    StateKeyRule,
    StateValue,
    apply_entity_states,
)
from vcenter_event_assistant.services.inventory import InventoryReadTimeout
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

STORAGE_NFS_KEY = "storage.nfs"
# remotePath の長さは確かめていない（計画書 2.9）。4 KB を超えたらパスと複数のアドレスを省く。
MAX_NFS_VALUE_BYTES = 4096
_NFS_TYPES = frozenset({"NFS", "NFS41"})
_LABEL = "storage mapping"


def _summarize_nfs(value: StateValue) -> StateValue:
    """上限を超えた ``storage.nfs`` の要約。パスと複数のアドレスを省き、まとめる鍵は残す。"""
    server_key = value.get("server_key")
    return {
        "type": value.get("type"),
        "security_type": value.get("security_type"),
        "protocol_endpoint": value.get("protocol_endpoint"),
        "remote_host": value.get("remote_host"),
        "remote_host_names_count": value.get("remote_host_names_count"),
        "server_key": server_key[:1024] if isinstance(server_key, str) else None,
        "remote_path_omitted": True,
    }


STORAGE_NFS_RULES = {
    STORAGE_NFS_KEY: StateKeyRule(
        entity_types=frozenset({"Datastore"}),
        max_value_bytes=MAX_NFS_VALUE_BYTES,
        summarize=_summarize_nfs,
    ),
}

_reads: dict[UUID, Thread] = {}
_reads_closed = False


def storage_mapping_enabled(settings: Settings) -> bool:
    """ジョブが動く設定か（スケジューラ・インベントリの同期・対応の記録がすべて有効）。"""
    return (
        settings.scheduler_enabled
        and settings.inventory_sync_enabled
        and settings.storage_mapping_enabled
    )


def start_storage_mapping_reads() -> None:
    """アプリの起動時に、対応の読み取りを受け付ける。"""
    global _reads_closed
    _reads_closed = False


def shutdown_storage_mapping_reads() -> None:
    """新しい読み取りの受付を閉じる。実行中のデーモンスレッドは終了を待たない。"""
    global _reads_closed
    _reads_closed = True


def _read_timeout(settings: Settings) -> float:
    return float(min(settings.inventory_sync_timeout_seconds, settings.storage_mapping_interval_seconds))


def read_vcenter_mapping(vcenter: VCenter, settings: Settings, *, deadline: float) -> StorageMappingRead:
    """接続から切断までを、呼び出したスレッドで行う（ジョブは専用のスレッドから呼ぶ）。"""
    return storage_jobs.read_with_connection(
        vcenter,
        settings,
        timeout=_read_timeout(settings),
        label=_LABEL,
        read=lambda content: read_storage_mapping(
            content, deadline=deadline, timeout_error=InventoryReadTimeout
        ),
    )


async def _read_in_thread(vcenter: VCenter, settings: Settings) -> StorageMappingRead:
    return await storage_jobs.read_in_thread(
        _reads,
        closed=_reads_closed,
        vcenter_id=vcenter.id,
        timeout=_read_timeout(settings),
        name=f"storage-mapping-{vcenter.id}",
        read=lambda deadline: read_vcenter_mapping(vcenter, settings, deadline=deadline),
    )


@dataclass(frozen=True, slots=True)
class StorageMappingResult:
    """1 回の読み取りと保存の件数（実機での確かめに使う。名前は持たない）。"""

    datastores: int
    vmfs: int
    nfs: int
    carried_datastores: int
    devices: int
    error: str | None = None


def _counts(read: StorageMappingRead, error: str | None = None) -> StorageMappingResult:
    values = read.datastores.values()
    return StorageMappingResult(
        datastores=len(read.datastores),
        vmfs=sum(d.kind == "vmfs" for d in values),
        nfs=sum(d.kind == "nas" for d in values),
        carried_datastores=sum(_carried(d) for d in values if d.kind in ("vmfs", "unknown")),
        devices=sum(len(d.devices) for d in values),
        error=error,
    )


def _carried(datastore: Any) -> bool:
    # APD・PDL の最中に対応を閉じない（計画書 2.3）。届かないときに info.vmfs が欠けるかは未確認。
    return (
        not datastore.readable
        or datastore.accessible is False
        or datastore.kind == "unknown"
        or (datastore.kind == "vmfs" and not datastore.vmfs_present)
        or datastore.incomplete
    )


def _is_vmfs(datastore: Any) -> bool:
    return datastore.kind == "vmfs" or datastore.datastore_type == "VMFS"


def _is_nfs(datastore: Any) -> bool:
    return datastore.kind == "nas" or datastore.datastore_type in _NFS_TYPES


# 1 回の UPDATE に渡す id の数（SQLite と PostgreSQL のバインド変数の上限より十分小さく）。
_ID_CHUNK = 500


async def _update_ids(session: AsyncSession, ids: list[int], **values: Any) -> None:
    devices = InventoryDatastoreDevice.__table__
    for start in range(0, len(ids), _ID_CHUNK):
        chunk = ids[start : start + _ID_CHUNK]
        await session.execute(update(devices).where(devices.c.id.in_(chunk)).values(**values))


def _close_time(started_at: datetime) -> Any:
    """閉じる時刻。時計が戻っても valid_to を valid_from より前にしない（CHECK。apply_entity_states の
    max(started_at, verified_at) と同じ考え方）。"""
    valid_from = InventoryDatastoreDevice.__table__.c.valid_from
    return case((valid_from > started_at, valid_from), else_=started_at)


async def persist_storage_mapping(
    session: AsyncSession, vcenter_id: UUID, read: StorageMappingRead
) -> None:
    """対応と NFS の接続先を保存し、成功を ``mapping_*`` の列に記録する。

    vCenter ごとのロックの内側で、ほかの保存とは別の ``session_scope`` で呼ぶ。

    - 開いている対応のうち、観測に無いものだけを ``valid_to`` = 読み始めの時刻で閉じる。
    - 持ち越すデータストア（``_carried``）の行は閉じない。データストアが消えたら、その行を閉じる。
    - 前回の対応があるのに VMFS が 0 件（データストアが 0 件を含む）、または前回の ``storage.nfs`` が
      あるのにデータストアが 0 件で返った回は、1 回目は
      すべて持ち越して警告を残し、2 回続いたら記録する（印は ``mapping_empty_held``）。
    - ``mapping_instance_uuid`` が変わったら、開いている対応をすべて閉じ、``storage.nfs`` の行だけを
      消してやり直す。
    """
    state = await session.get(InventoryStorageSyncState, vcenter_id)
    if state is None:
        state = InventoryStorageSyncState(vcenter_id=vcenter_id)
        session.add(state)
    started_at = as_utc(read.started_at)
    reset = state.mapping_instance_uuid is not None and state.mapping_instance_uuid != read.instance_uuid
    devices = InventoryDatastoreDevice.__table__
    is_open = and_(devices.c.vcenter_id == vcenter_id, devices.c.valid_to.is_(None))
    closed_at = _close_time(started_at)
    if reset:
        await session.execute(update(devices).where(is_open).values(valid_to=closed_at))
    open_rows: dict[tuple[str, str], int] = {}
    open_names: dict[int, str | None] = {}
    for row in await session.execute(
        select(
            devices.c.id, devices.c.datastore_moid, devices.c.device_element, devices.c.datastore_name
        ).where(is_open)
    ):
        open_rows[row.datastore_moid, row.device_element] = row.id
        open_names[row.id] = row.datastore_name
    states = InventoryEntityState.__table__
    nfs_names: dict[str, str | None] = {}
    if not reset:
        nfs_names = {
            row.moid: row.entity_name
            for row in await session.execute(
                select(states.c.moid, states.c.entity_name).where(
                    states.c.vcenter_id == vcenter_id, states.c.key == STORAGE_NFS_KEY
                )
            )
        }
    datastores = read.datastores
    held = not state.mapping_empty_held and bool(
        (open_rows and not any(_is_vmfs(d) for d in datastores.values()))
        or (nfs_names and not datastores)
    )

    warnings: list[str] = []
    entities: dict[str, ObservedEntity] = {}
    carried: set[str] = set()
    if held:
        warnings.append(
            "前回の対応があるのに、データストアか VMFS のデータストアが 0 件で返りました。"
            "前回の値を引き継ぎました（2 回続いたら記録します）。"
        )
        for moid, name in nfs_names.items():
            entities[moid] = ObservedEntity("Datastore", name, carry_over={STORAGE_NFS_KEY})
        object_count = state.mapping_object_count
    else:
        carried = {moid for moid, d in datastores.items() if _is_vmfs(d) or d.kind == "unknown"}
        carried = {moid for moid in carried if _carried(datastores[moid])}
        observed: dict[tuple[str, str], tuple[str | None, str]] = {
            (moid, element): (d.name, disk)
            for moid, d in datastores.items()
            if moid not in carried
            for element, disk in d.devices.items()
        }
        closing = [
            row_id
            for key, row_id in open_rows.items()
            if key[0] not in carried and key not in observed
        ]
        await _update_ids(session, closing, valid_to=closed_at)
        # 続けて見えた行は observed_at を進める。名前が変わった行だけ datastore_name も直す。
        renamed: dict[str | None, list[int]] = {}
        seen: list[int] = []
        for key, row_id in open_rows.items():
            if key not in observed:
                continue
            name = observed[key][0]
            if name != open_names[row_id]:
                renamed.setdefault(name, []).append(row_id)
            else:
                seen.append(row_id)
        await _update_ids(session, seen, observed_at=started_at)
        for name, ids in renamed.items():
            await _update_ids(session, ids, observed_at=started_at, datastore_name=name)
        opening = [
            {
                "vcenter_id": vcenter_id,
                "datastore_moid": moid,
                "datastore_name": name,
                "device_element": element,
                "disk_name": disk,
                "valid_from": started_at,
                "valid_to": None,
                "observed_at": started_at,
            }
            for (moid, element), (name, disk) in sorted(observed.items())
            if (moid, element) not in open_rows
        ]
        if opening:
            await session.execute(insert(devices), opening)
        object_count = len(open_rows) - len(closing) + len(opening)
        if carried:
            warnings.append(
                f"対応を読めなかったか届かないデータストアが {len(carried)} 件あり、前回の対応を引き継ぎました。"
            )

        unread_nfs = 0
        for moid, d in datastores.items():
            if not (_is_nfs(d) or moid in nfs_names):
                continue
            entity = ObservedEntity("Datastore", d.name)
            if d.nfs is not None:
                entity.values[STORAGE_NFS_KEY, ""] = d.nfs
            elif d.readable and d.kind not in ("nas", "unknown"):
                # NFS でなくなった（種類が変わった）。
                entity.cleared.add(STORAGE_NFS_KEY)
            else:
                unread_nfs += 1
                entity.carry_over.add(STORAGE_NFS_KEY)
            entities[moid] = entity
        if unread_nfs:
            warnings.append(
                f"接続先を読めなかった NFS のデータストアが {unread_nfs} 件あり、前回の値を引き継ぎました。"
            )

    forms = read.forms
    if forms.get("partition") or forms.get("other"):
        warnings.append(
            f"形の違うデバイス ID が {forms.get('partition', 0) + forms.get('other', 0)} 件ありました"
            f"（区画の番号つき {forms.get('partition', 0)} 件、既知でない接頭辞 {forms.get('other', 0)} 件）。"
        )
    if forms.get("empty"):
        warnings.append(f"デバイス ID が空のエクステントが {forms['empty']} 件あり、対応にしませんでした。")
    if forms.get("no_host"):
        warnings.append(
            f"マウントしているホストが無く要素を作れないエクステントが {forms['no_host']} 件ありました。"
        )

    observation = EntityStateObservation(
        read.instance_uuid, read.started_at, read.observed_at, entities, warnings
    )
    result = await apply_entity_states(session, vcenter_id, observation, STORAGE_NFS_RULES, reset=reset)

    success_at = as_utc(read.observed_at)
    if state.mapping_last_success_at is not None:
        success_at = max(success_at, as_utc(state.mapping_last_success_at))
    if reset or state.mapping_first_success_at is None:
        state.mapping_first_success_at = success_at
    state.mapping_instance_uuid = read.instance_uuid
    state.mapping_last_started_at = started_at
    state.mapping_last_success_at = success_at
    state.mapping_object_count = object_count
    state.mapping_empty_held = held
    all_warnings = [*result.warnings, *observation.warnings]
    if all_warnings:
        state.mapping_last_warning = " ".join(all_warnings)
        state.mapping_last_warning_at = success_at


async def record_storage_mapping_failure(settings: Settings, vcenter_id: UUID, exc: Exception) -> str:
    """失敗を ``mapping_*`` の列だけに残す。文言は例外の型の名前と定型句だけ。"""
    return await storage_jobs.record_failure(settings, vcenter_id, exc, prefix="mapping", label=_LABEL)


async def sync_storage_mapping_once(settings: Settings, vcenter: VCenter) -> StorageMappingResult:
    """1 つの vCenter の対応を読み、保存する。失敗は ``mapping_*`` に記録し、件数に入れて返す。

    実機での確かめにも使う（返すのは件数と例外の型の名前だけ）。
    """
    read: StorageMappingRead | None = None
    try:
        if settings.mock_mode:
            read = mock_storage_mapping(vcenter_name=vcenter.name)
        else:
            read = await _read_in_thread(vcenter, settings)
        mapping = read
        await storage_jobs.save_under_lock(
            settings, vcenter.id, lambda session: persist_storage_mapping(session, vcenter.id, mapping)
        )
    except Exception as exc:
        error = await record_storage_mapping_failure(settings, vcenter.id, exc)
        if read is None:
            return StorageMappingResult(0, 0, 0, 0, 0, error=error)
        return _counts(read, error)
    result = _counts(read)
    logger.info(
        "storage mapping sync vcenter_id=%s datastores=%d vmfs=%d nfs=%d carried=%d devices=%d",
        vcenter.id,
        result.datastores,
        result.vmfs,
        result.nfs,
        result.carried_datastores,
        result.devices,
    )
    return result


async def sync_storage_mapping(settings: Settings) -> None:
    """有効な vCenter を順に読み、失敗したときも次の vCenter へ進む（スケジューラのジョブ）。"""
    if not (settings.inventory_sync_enabled and settings.storage_mapping_enabled):
        return
    try:
        for vcenter in await storage_jobs.enabled_vcenters(settings):
            await sync_storage_mapping_once(settings, vcenter)
    except Exception as exc:
        # トレースバックは出さない（例外の本文に名前が入り得るため。型の名前と定型句だけ）。
        logger.warning("storage mapping sync job failed: %s", inventory._failure_text(exc))


async def mapping_summary(session: AsyncSession, vcenter_id: UUID) -> dict[str, Any]:
    """実機での確かめ用の件数と分布。接続先・データストアの名前・デバイス ID は返さない。"""
    devices = InventoryDatastoreDevice.__table__
    rows = (
        await session.execute(
            select(devices.c.datastore_moid, devices.c.device_element, devices.c.valid_to).where(
                devices.c.vcenter_id == vcenter_id
            )
        )
    ).all()
    opened = [row for row in rows if row.valid_to is None]
    states = InventoryEntityState.__table__
    values = (
        await session.scalars(
            select(states.c.value).where(states.c.vcenter_id == vcenter_id, states.c.key == STORAGE_NFS_KEY)
        )
    ).all()
    keys: set[str] = set()
    for value in values:
        if isinstance(value, dict):
            keys.update(value)
    nfs_rows = await session.scalar(
        select(func.count()).where(states.c.vcenter_id == vcenter_id, states.c.key == STORAGE_NFS_KEY)
    )
    return {
        "open_rows": len(opened),
        "closed_rows": len(rows) - len(opened),
        "shared": sum("/" not in row.device_element for row in opened),
        "host_qualified": sum("/" in row.device_element for row in opened),
        "datastores": len({row.datastore_moid for row in opened}),
        "nfs_rows": int(nfs_rows or 0),
        "nfs_value_keys": sorted(keys),
    }


# --- PDL の照会（PR D、計画書 2.4） -------------------------------------------------

# 1 回の照会で返す VM の上限（共有のデータストアには VM が多い）。total は上限で切る前の数。
LOOKUP_VM_LIMIT = 200


def lookup_device_id(raw: str) -> str:
    """検知のデバイス ID を、保存と同じ規則（末尾の区画の番号を外し、小文字にする）でならす。"""
    device_id, _ = disk_device(raw)
    return (device_id or raw).lower()


def valid_lookup_host_moid(host_moid: str) -> bool:
    """照会のホストの moid。``/`` を含むと、修飾つきの要素の区切りと区別できない。"""
    return "/" not in host_moid


def mapping_recorded_since(
    mapping_first: datetime | None, settings: Settings, now: datetime
) -> datetime | None:
    """対応の記録の始まり。対応のジョブの最初の成功と、対応の保持期間の始まりの遅いほう。

    閉じた対応は ``storage_mapping_retention_days`` で消えるため、その前の時点の対応は分からない。
    PDL の照会と影響範囲の LUN のグループで共通。
    """
    if mapping_first is None:
        return None
    return max(as_utc(mapping_first), now - timedelta(days=settings.storage_mapping_retention_days))


def mapping_stale(settings: Settings, at: datetime, mapping_last_at: datetime | None) -> bool:
    """``at`` が対応のジョブの最後の成功＋間隔の 2 倍より後か（ジョブが止まっている・失敗し続けている）。"""
    stale_after = timedelta(seconds=2 * settings.storage_mapping_interval_seconds)
    return mapping_last_at is None or at > mapping_last_at + stale_after


def _open_at(at: datetime) -> Any:
    devices = InventoryDatastoreDevice
    return and_(devices.valid_from <= at, or_(devices.valid_to.is_(None), devices.valid_to > at))


async def _datastores_at(
    session: AsyncSession, vcenter_id: UUID, at: datetime, candidates: dict[str, str]
) -> list[DeviceLookupDatastore]:
    devices = InventoryDatastoreDevice
    name = func.coalesce(func.nullif(devices.datastore_name, ""), func.nullif(InventoryObject.name, ""))
    rows = (
        await session.execute(
            select(devices.datastore_moid, name, devices.device_element, devices.valid_from, devices.valid_to)
            .outerjoin(
                InventoryObject,
                and_(InventoryObject.vcenter_id == vcenter_id, InventoryObject.moid == devices.datastore_moid),
            )
            .where(devices.vcenter_id == vcenter_id, devices.device_element.in_(candidates), _open_at(at))
            .order_by(devices.datastore_moid, devices.device_element)
        )
    ).all()
    return [
        DeviceLookupDatastore(
            moid=moid,
            name=ds_name,
            scope="shared" if candidates[element] == "shared" else "local",
            valid_from=as_utc(valid_from),
            valid_to=as_utc(valid_to) if valid_to is not None else None,
        )
        for moid, ds_name, element, valid_from, valid_to in rows
    ]


async def _qualified_only(session: AsyncSession, vcenter_id: UUID, at: datetime, device_id: str) -> bool:
    # 末尾一致は索引を使えないが、ホストを渡さない照会で、修飾なしに当たらなかったときだけ行う。
    # 「_」「%」を含む ID（t10. など）がワイルドカードに当たらないよう、エスケープする。
    devices = InventoryDatastoreDevice
    hit = await session.scalar(
        select(devices.id)
        .where(
            devices.vcenter_id == vcenter_id,
            devices.device_element.endswith(f"/{device_id}", autoescape=True),
            _open_at(at),
        )
        .limit(1)
    )
    return hit is not None


async def _vms_at(
    session: AsyncSession,
    vcenter_id: UUID,
    at: datetime,
    candidates: dict[str, str],
    host_moid: str | None,
) -> DeviceLookupVms:
    devices = InventoryDatastoreDevice
    datastores = select(devices.datastore_moid).where(
        devices.vcenter_id == vcenter_id, devices.device_element.in_(candidates), _open_at(at)
    )
    on_datastores = related_moids(vcenter_id, at, datastores, ("vm_datastore", "child")).subquery()
    moid = on_datastores.c.child_moid
    query = select(moid).distinct()
    if host_moid is not None:
        # 8 章の 7: ホストを渡したら、同じ時点でそのホストにいる VM に絞る。
        on_host = related_moids(vcenter_id, at, host_moid, ("vm_host", "child")).subquery()
        query = query.where(moid.in_(select(on_host.c.child_moid)))
    vms = query.subquery()
    name = func.nullif(InventoryObject.name, "")
    rows = (
        await session.execute(
            select(vms.c.child_moid, name, func.count().over())
            .select_from(vms)
            .outerjoin(
                InventoryObject,
                and_(InventoryObject.vcenter_id == vcenter_id, InventoryObject.moid == vms.c.child_moid),
            )
            # 影響範囲の一覧と同じ並べ方（照合順序を固定し、小文字の名前・名前・moid）。
            .order_by(*name_order(session, func.coalesce(name, vms.c.child_moid), vms.c.child_moid))
            .limit(LOOKUP_VM_LIMIT)
        )
    ).all()
    return DeviceLookupVms(
        items=[DeviceLookupVm(moid=vm, name=vm_name) for vm, vm_name, _ in rows],
        total=rows[0][2] if rows else 0,
    )


async def lookup_storage_device(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    device_id: str,
    at: datetime,
    host_moid: str | None,
) -> DeviceLookupResponse | None:
    """``at`` の時点で、デバイスが載っているデータストアと、それを使う VM を引く。None は未登録の vCenter。

    - 候補の要素は、修飾なしのデバイス ID と（``host_moid`` があれば）``{host_moid}/{デバイス ID}``。
      接頭辞で共有かローカルかを決めつけず、当たった要素で決める（計画書 2.4）。
    - データストアの記録の始まりは、対応のジョブの最初の成功と、対応の保持期間の始まりの遅いほう
      （閉じた対応は ``storage_mapping_retention_days`` で消えるため）。VM は影響範囲と同じ始まり。
    - ``at`` が対応のジョブの最後の成功＋間隔の 2 倍より後なら ``stale``（行があれば返す）。VM は
      影響範囲と同じく、直前の関係の観測からの幅で ``stale`` を決める。
    - 照会の結果（データストアの名前を含む）は LLM と調査資料の出力に渡さない。

    ``device_id`` は検知と同じ形（``DEVICE_ID_PATTERN``）、``host_moid`` は ``/`` を含まないこと。
    合わなければ ValueError（呼び出し側の誤り。``/`` を含む ID で別のホストの修飾つきの行に届かないため）。
    """
    if DEVICE_ID_PATTERN.fullmatch(device_id) is None:
        raise ValueError("device_id must match DEVICE_ID_PATTERN")
    if host_moid is not None and not valid_lookup_host_moid(host_moid):
        raise ValueError("host_moid must not contain '/'")
    center = (
        await session.execute(
            select(
                VCenter.id,
                InventorySyncState.first_success_at,
                InventoryStorageSyncState.mapping_first_success_at,
                InventoryStorageSyncState.mapping_last_success_at,
            )
            .outerjoin(InventorySyncState, InventorySyncState.vcenter_id == VCenter.id)
            .outerjoin(InventoryStorageSyncState, InventoryStorageSyncState.vcenter_id == VCenter.id)
            .where(VCenter.id == vcenter_id)
        )
    ).one_or_none()
    if center is None:
        return None
    _, relations_first, mapping_first, mapping_last = center
    mapping_last_at = as_utc(mapping_last) if mapping_last is not None else None
    now = utcnow()
    at = as_utc(at)
    device = lookup_device_id(device_id)
    datastores_since = mapping_recorded_since(mapping_first, settings, now)
    vms_since = relations_recorded_since(relations_first, settings, now)
    candidates = {_fit_element(device): "shared"}
    if host_moid is not None:
        candidates[_fit_element(f"{host_moid}/{device}")] = "local"

    datastores: list[DeviceLookupDatastore] = []
    datastore_status: DeviceDatastoreStatus
    if datastores_since is None or at < datastores_since:
        datastore_status = "not_recorded"
    else:
        datastores = await _datastores_at(session, vcenter_id, at, candidates)
        if datastores:
            datastore_status = "ok"
            if len({item.scope for item in datastores}) > 1:
                # 2.2 の規則では起きない。デバイス ID・名前は出さない。
                logger.warning(
                    "storage device lookup matched both shared and host-qualified mappings: vcenter=%s rows=%d",
                    vcenter_id,
                    len(datastores),
                )
        elif host_moid is None and await _qualified_only(session, vcenter_id, at, device):
            datastore_status = "host_required"
        else:
            datastore_status = "unknown_device"
        if datastore_status in ("ok", "unknown_device") and mapping_stale(settings, at, mapping_last_at):
            # ジョブが止まっている・失敗し続けている。対応が無いとも、変わっていないとも言えない。
            datastore_status = "stale"

    vm_status: DeviceVmStatus
    if vms_since is None or at < vms_since:
        vm_status = "not_recorded"
    else:
        observed = await relations_observed_before(session, vcenter_id, at)
        stale = observed is None or at - observed > relations_stale_after(settings)
        vm_status = "stale" if stale else "ok"
    vms = (
        await _vms_at(session, vcenter_id, at, candidates, host_moid)
        if vm_status != "not_recorded" and datastores
        else DeviceLookupVms(items=[], total=0)
    )
    return DeviceLookupResponse(
        vcenter_id=vcenter_id,
        device_id=device,
        host_moid=host_moid,
        at=at,
        datastore_status=datastore_status,
        datastores_recorded_since=datastores_since,
        datastores_last_success_at=mapping_last_at,
        datastores=datastores,
        vm_status=vm_status,
        vms_recorded_since=vms_since,
        vms=vms,
    )


# --- 影響範囲の LUN のグループ（PR G、計画書 2.7） ------------------------------------

# LUN のグループの件数の上限と、LUN の変化を合わせた後の変化の一覧の上限（影響範囲のほかのグループ・
# 変化と同じ 200）。total は上限で切る前の数。
IMPACT_LUN_LIMIT = 200
LUN_CHANGE_KIND = "datastore_lun"
# 起点からデータストアをたどる関係。データストアが起点なら、そのデータストア自身。
_LUN_DATASTORE_STEPS: dict[str, tuple[str, Literal["parent"]]] = {
    "HostSystem": ("host_datastore", "parent"),
    "VirtualMachine": ("vm_datastore", "parent"),
}
_LUN_TARGET_TYPES = frozenset({"Datastore", *_LUN_DATASTORE_STEPS})
# 影響範囲のほかのグループを読む状態と同じ。
_LUN_READABLE = frozenset({"ok", "stale", "absent_at_time"})


def _split_element(element: str) -> tuple[str, str | None]:
    """要素をデバイス ID と（ホストで修飾した要素なら）ホストの moid に分ける。"""
    host, separator, device = element.partition("/")
    return (device, host) if separator else (element, None)


def _byte_collation(session: AsyncSession) -> str:
    """DB の既定の照合順序によらず、要素の文字列の順で上限を適用する照合順序。"""
    return "C" if session.get_bind().dialect.name == "postgresql" else "BINARY"


async def _impact_lun_rows(
    session: AsyncSession, vcenter_id: UUID, moid: str, entity_type: str, at: datetime
) -> tuple[list[str], int]:
    devices = InventoryDatastoreDevice
    conditions: list[Any] = [devices.vcenter_id == vcenter_id, _open_at(at)]
    if entity_type == "Datastore":
        # どのホストで修飾した要素も、そのデータストアの LUN として出す。
        conditions.append(devices.datastore_moid == moid)
    else:
        datastores = related_moids(vcenter_id, at, moid, _LUN_DATASTORE_STEPS[entity_type])
        conditions.append(devices.datastore_moid.in_(datastores))
        if entity_type == "HostSystem":
            hosts = [moid]
        else:
            # VM はその時点で動いていたホストで修飾した要素だけ（PDL の照会の 8 章の 7 と同じ考え方）。
            hosts = list(await session.scalars(related_moids(vcenter_id, at, moid, ("vm_host", "parent"))))
        # ほかのホストで修飾した要素（「別のホストの moid/…」）は入れない。前方一致は「moid/」までで区切り、
        # moid の「_」「%」がワイルドカードに当たらないようエスケープする。
        local = [
            devices.device_element.startswith(f"{host}/", autoescape=True)
            for host in hosts
            if valid_lookup_host_moid(host)
        ]
        conditions.append(or_(~devices.device_element.contains("/"), *local))
    elements = select(devices.device_element.label("element")).where(*conditions).distinct().subquery()
    rows = (
        await session.execute(
            select(elements.c.element, func.count().over())
            .order_by(elements.c.element.collate(_byte_collation(session)))
            .limit(IMPACT_LUN_LIMIT)
        )
    ).all()
    return [element for element, _ in rows], (rows[0][1] if rows else 0)


async def _impact_lun_changes(
    session: AsyncSession, vcenter_id: UUID, moid: str, start: datetime, end: datetime
) -> tuple[list[tuple[str, datetime, bool]], int]:
    devices = InventoryDatastoreDevice
    rows_of = select(devices.id, devices.device_element.label("element")).where(
        devices.vcenter_id == vcenter_id, devices.datastore_moid == moid
    )
    changes = union_all(
        rows_of.add_columns(devices.valid_from.label("at"), literal(True).label("opened")).where(
            devices.valid_from > start, devices.valid_from <= end
        ),
        rows_of.add_columns(devices.valid_to.label("at"), literal(False).label("opened")).where(
            devices.valid_to > start, devices.valid_to <= end
        ),
    ).subquery()
    rows = (
        await session.execute(
            select(changes.c.element, changes.c.at, changes.c.opened, func.count().over())
            # 関係の変化と同じ並べ方（時刻・行・開始を先に）。
            .order_by(changes.c.at, changes.c.id, changes.c.opened.desc())
            .limit(IMPACT_LUN_LIMIT)
        )
    ).all()
    return [(element, as_utc(at), bool(opened)) for element, at, opened, _ in rows], (
        rows[0][3] if rows else 0
    )


async def _host_names(session: AsyncSession, vcenter_id: UUID, hosts: set[str]) -> dict[str, str]:
    if not hosts:
        return {}
    rows = await session.execute(
        select(InventoryObject.moid, InventoryObject.name).where(
            InventoryObject.vcenter_id == vcenter_id, InventoryObject.moid.in_(sorted(hosts))
        )
    )
    return {host: name for host, name in rows if name}


async def add_impact_luns(
    session: AsyncSession,
    settings: Settings,
    impact: InventoryImpactResponse,
    *,
    vcenter_id: UUID,
    from_time: datetime | None,
    to_time: datetime | None,
) -> None:
    """影響範囲の応答に LUN のグループ（``luns``）を足し、データストアが起点なら LUN の変化を合わせる。

    影響範囲の API のルートだけが呼ぶ（対応の表を読むのはこのモジュールに限り、LLM と調査資料の出力に
    つながる影響範囲の本体からは読まない）。

    - データストア・ホスト・VM が起点で、影響範囲がほかのグループを読む状態のときだけ足す。時点は応答の
      ``at``（影響範囲が切り詰めた後の時刻）を使う。
    - 記録の始まりは、影響範囲の記録の始まりと対応の記録の始まりの遅いほう（2.7 の G2）。その前なら
      ``not_recorded``。対応のジョブの最後の成功から間隔の 2 倍を超えたら ``stale``（行は返す）。
    - ホストが起点なら、修飾なしの要素とそのホストで修飾した要素だけ。VM が起点なら、その時点の VM のホストで
      修飾した要素だけ。データストアが起点なら、どのホストで修飾した要素も入れる。修飾するのは
      ローカルのデバイスに限らない（naa.・eui. でローカルでないもの以外のすべて。共有の VMFS の t10. の LUN も）。
    - 対応のジョブが無効で一度も成功していないときは、欄ごと返さない。
    - 変化（``changes``）は、期間を渡し、データストアが起点のときだけ、対応の行の開始と終了を種類
      ``datastore_lun`` で時刻の順に合わせ、上限で切る。total は合わせた数。
    """
    entity_type = impact.target.entity_type
    if impact.status not in _LUN_READABLE or entity_type not in _LUN_TARGET_TYPES:
        return
    moid, at = impact.target.moid, impact.at
    state = (
        await session.execute(
            select(
                InventoryStorageSyncState.mapping_first_success_at,
                InventoryStorageSyncState.mapping_last_success_at,
            ).where(InventoryStorageSyncState.vcenter_id == vcenter_id)
        )
    ).one_or_none()
    mapping_first, mapping_last = state if state is not None else (None, None)
    if mapping_first is None and not storage_mapping_enabled(settings):
        # ジョブが無効で一度も記録していない。「LUN（0 件）」と読み違えないよう、欄ごと返さない。
        return
    mapping_last_at = as_utc(mapping_last) if mapping_last is not None else None
    mapping_since = mapping_recorded_since(mapping_first, settings, utcnow())
    since = (
        max(mapping_since, impact.recorded_since)
        if mapping_since is not None and impact.recorded_since is not None
        else None
    )

    elements: list[str] = []
    total = 0
    status: ImpactLunStatus
    if since is None or at < since:
        status = "not_recorded"
    else:
        status = "stale" if mapping_stale(settings, at, mapping_last_at) else "ok"
        elements, total = await _impact_lun_rows(session, vcenter_id, moid, entity_type, at)

    lun_changes: list[tuple[str, datetime, bool]] = []
    change_total = 0
    if (
        impact.changes is not None
        and entity_type == "Datastore"
        and since is not None
        and from_time is not None
        and to_time is not None
    ):
        start = max(from_time, since)
        if start < to_time:
            lun_changes, change_total = await _impact_lun_changes(session, vcenter_id, moid, start, to_time)

    split = {element: _split_element(element) for element in [*elements, *(c[0] for c in lun_changes)]}
    names = await _host_names(session, vcenter_id, {host for _, host in split.values() if host is not None})

    def host_name(host: str | None) -> str | None:
        return None if host is None else names.get(host, host)

    impact.luns = InventoryImpactLuns(
        status=status,
        recorded_since=since,
        last_success_at=mapping_last_at,
        items=[
            InventoryImpactLun(
                element=element,
                device_id=split[element][0],
                host_moid=split[element][1],
                host_name=host_name(split[element][1]),
            )
            for element in elements
        ],
        total=total,
    )
    if impact.changes is not None and change_total:
        added = []
        for element, changed_at, opened in lun_changes:
            device, host = split[element]
            label = device if host is None else f"{device}（{host_name(host)}）"
            added.append(
                InventoryChange(
                    kind=LUN_CHANGE_KIND,
                    other=InventoryTarget(moid=element, entity_type="StorageDevice", name=label),
                    at=changed_at,
                    action="opened" if opened else "closed",
                )
            )
        # どちらも時刻の順の先頭なので、合わせて並べ直してから切れば先頭の上限件になる。同じ時刻は関係を先に。
        merged = sorted([*impact.changes.items, *added], key=lambda change: change.at)
        impact.changes = InventoryChanges(
            items=merged[:IMPACT_LUN_LIMIT], total=impact.changes.total + change_total
        )
