"""インベントリの影響範囲・構成の差分・VM とホストの状態・収集状態を返す。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.query_validation import reject_control_characters
from vcenter_event_assistant.api.schemas.base import UtcDateTime
from vcenter_event_assistant.api.schemas.inventory import (
    AttentionReason,
    DeviceLookupResponse,
    HostAttentionReason,
    HostAttentionResponse,
    EntityStateChangesResponse,
    EntityStatesResponse,
    ExpirationKind,
    ExpirationsResponse,
    InventoryConfigDiffResponse,
    InventoryImpactResponse,
    InventoryStatusResponse,
    InventoryTopVmsResponse,
    InventoryVCenterStatus,
    StorageMountsResponse,
    StoragePathsResponse,
    VmAttentionResponse,
)
from vcenter_event_assistant.api.query_validation import EntityMoidQuery, OptionalEntityMoidQuery
from vcenter_event_assistant.device_ids import DEVICE_ID_PATTERN
from vcenter_event_assistant.db.models import (
    InventoryStorageSyncState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.services.entity_state import ENTITY_STATE_RULES
from vcenter_event_assistant.services.storage_mapping import (
    STORAGE_NFS_RULES,
    add_impact_luns,
    lookup_storage_device,
    valid_lookup_host_moid,
    storage_mapping_enabled,
)
from vcenter_event_assistant.services.pnic_state import HOST_PNIC_RULES, host_pnic_column
from vcenter_event_assistant.services.state_recording import (
    host_pnic_enabled,
    inventory_state_enabled,
    storage_mount_enabled,
)
from vcenter_event_assistant.services.storage_mounts import STORAGE_MOUNT_RULES
from vcenter_event_assistant.services.storage_paths import storage_paths_enabled
from vcenter_event_assistant.services.entity_state_views import (
    InvalidCursor,
    get_attention_hosts,
    get_attention_vms,
    get_entity_state_changes,
    get_entity_states,
    get_expirations,
    get_storage_mounts,
    get_storage_paths,
)
from vcenter_event_assistant.services.inventory_config_diffs import (
    dvs_config_column,
    dvs_config_enabled,
    get_inventory_config_diffs,
    inventory_config_enabled,
)
from vcenter_event_assistant.services.inventory_impact import get_inventory_impact
from vcenter_event_assistant.services.top_vms import (
    DEFAULT_TOP_VM_LIMIT,
    MAX_TOP_VM_LIMIT,
    get_top_vms,
)
from vcenter_event_assistant.settings import Settings

router = APIRouter(prefix="/inventory", tags=["inventory"])
# key で指定できるキー（VM とホストのジョブと、ストレージのジョブ。Issue #562）。
_KNOWN_KEYS = frozenset({*ENTITY_STATE_RULES, *HOST_PNIC_RULES, *STORAGE_MOUNT_RULES, *STORAGE_NFS_RULES})


@router.get(
    "/impact",
    dependencies=[RequireViewer],
    response_model=InventoryImpactResponse,
    response_model_exclude_unset=True,
)
async def inventory_impact(
    vcenter_id: UUID,
    entity_moid: Annotated[str, Query(min_length=1, max_length=256)],
    at: Annotated[UtcDateTime | None, Query()] = None,
    from_time: Annotated[UtcDateTime | None, Query(alias="from")] = None,
    to_time: Annotated[UtcDateTime | None, Query(alias="to")] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> InventoryImpactResponse:
    if (from_time is None) != (to_time is None):
        raise HTTPException(
            status_code=422, detail="from and to must be provided together"
        )
    if from_time is not None and to_time is not None and from_time > to_time:
        raise HTTPException(status_code=422, detail="from must not be after to")
    result = await get_inventory_impact(
        session,
        settings,
        vcenter_id=vcenter_id,
        moid=entity_moid,
        at=at,
        from_time=from_time,
        to_time=to_time,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    # LUN のグループ（Issue #562 の PR G）はここで合わせる。対応の表は影響範囲の本体
    # （services/inventory_impact.py）からは読まず、LLM と調査資料の出力に渡らないようにする。
    await add_impact_luns(
        session, settings, result, vcenter_id=vcenter_id, from_time=from_time, to_time=to_time
    )
    return result


@router.get("/top-vms", dependencies=[RequireViewer], response_model=InventoryTopVmsResponse)
async def inventory_top_vms(
    vcenter_id: UUID,
    host_moid: Annotated[str, Query(min_length=1, max_length=256)],
    from_time: Annotated[UtcDateTime, Query(alias="from")],
    to_time: Annotated[UtcDateTime, Query(alias="to")],
    limit: Annotated[int, Query(ge=1, le=MAX_TOP_VM_LIMIT)] = DEFAULT_TOP_VM_LIMIT,
    session: AsyncSession = Depends(get_session),
) -> InventoryTopVmsResponse:
    if from_time > to_time:
        raise HTTPException(status_code=422, detail="from must not be after to")
    result = await get_top_vms(
        session,
        vcenter_id=vcenter_id,
        host_moid=host_moid,
        from_time=from_time,
        to_time=to_time,
        limit=limit,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/config-diffs",
    dependencies=[RequireViewer],
    response_model=InventoryConfigDiffResponse,
    description="指定期間に重なる、観測した構成項目の違いを返す。装置の交換は観測した値から見分けられない場合がある。",
)
async def inventory_config_diffs(
    vcenter_id: UUID,
    entity_moid: Annotated[str, Query(min_length=1, max_length=256)],
    from_time: Annotated[UtcDateTime | None, Query(alias="from")] = None,
    to_time: Annotated[UtcDateTime | None, Query(alias="to")] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> InventoryConfigDiffResponse:
    if (from_time is None) != (to_time is None):
        raise HTTPException(
            status_code=422, detail="from and to must be provided together"
        )
    if from_time is not None and to_time is not None and from_time > to_time:
        raise HTTPException(status_code=422, detail="from must not be after to")
    result = await get_inventory_config_diffs(
        session,
        settings,
        vcenter_id=vcenter_id,
        moid=entity_moid,
        from_time=from_time,
        to_time=to_time,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/entity-states",
    dependencies=[RequireViewer],
    response_model=EntityStatesResponse,
    description=(
        "対象（VM・ホスト・データストア）の記録した今の状態を返す。verified_at が last_started_at より前の値は、"
        "読めなかったため前の値を持ち越したもの（carried_over）。key を渡さないときは要素の無いキーだけを返し、"
        "要素を持つキー（host.sensor・host.hardware_status）は key で指定したときだけ返す"
        "（センサーは 1 キーに要素が多いため）。要素の数はキーごとに 1000 までで、ページには分けない。"
        "element を key と一緒に渡すと、その要素の行だけを返す（ホストの詳細画面が、ServiceInstance の "
        "vcenter.license からそのホストの割り当てだけを読む）。"
    ),
)
async def inventory_entity_states(
    vcenter_id: UUID,
    entity_moid: Annotated[str, Query(min_length=1, max_length=256)],
    key: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    element: Annotated[
        str | None, Query(min_length=1, max_length=512), AfterValidator(reject_control_characters)
    ] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> EntityStatesResponse:
    if key is not None and key not in _KNOWN_KEYS:
        raise HTTPException(status_code=422, detail="unknown key")
    if element is not None and key is None:
        raise HTTPException(status_code=422, detail="element requires key")
    result = await get_entity_states(
        session, settings, vcenter_id=vcenter_id, moid=entity_moid, key=key, element=element
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/entity-state-changes",
    dependencies=[RequireViewer],
    response_model=EntityStateChangesResponse,
    description=(
        "指定期間に変化の幅（changed_after〜observed_at）が重なる状態の変化を、新しい順に 200 件ずつ返す。"
        "再起動（kind = reboot）の occurred_at はホストの時計の時刻で、期間の判定には使わない。"
        "key を渡すと、そのキーの変化だけを返す。"
    ),
)
async def inventory_entity_state_changes(
    vcenter_id: UUID,
    entity_moid: Annotated[str, Query(min_length=1, max_length=256)],
    from_time: Annotated[UtcDateTime | None, Query(alias="from")] = None,
    to_time: Annotated[UtcDateTime | None, Query(alias="to")] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    key: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> EntityStateChangesResponse:
    if key is not None and key not in _KNOWN_KEYS:
        raise HTTPException(status_code=422, detail="unknown key")
    if (from_time is None) != (to_time is None):
        raise HTTPException(
            status_code=422, detail="from and to must be provided together"
        )
    if from_time is not None and to_time is not None and from_time > to_time:
        raise HTTPException(status_code=422, detail="from must not be after to")
    try:
        result = await get_entity_state_changes(
            session,
            settings,
            vcenter_id=vcenter_id,
            moid=entity_moid,
            from_time=from_time,
            to_time=to_time,
            cursor=cursor,
            key=key,
        )
    except InvalidCursor as exc:
        raise HTTPException(status_code=422, detail="Invalid entity state cursor") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/attention/vms",
    dependencies=[RequireViewer],
    response_model=VmAttentionResponse,
    description=(
        "記録した今の状態から、要注意の VM を名前の順に 200 件ずつ返す。Tools とハートビートの理由は"
        "電源が入っている VM だけ、古いスナップショット（INVENTORY_STATE_SNAPSHOT_AGE_DAYS より前）は"
        "電源の状態を問わない。"
    ),
)
async def inventory_attention_vms(
    vcenter_id: UUID,
    reason: AttentionReason | None = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> VmAttentionResponse:
    try:
        result = await get_attention_vms(
            session, settings, vcenter_id=vcenter_id, reason=reason, cursor=cursor
        )
    except InvalidCursor as exc:
        raise HTTPException(status_code=422, detail="Invalid attention cursor") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/attention/hosts",
    dependencies=[RequireViewer],
    response_model=HostAttentionResponse,
    description=(
        "記録した今の状態から、要注意のホストを名前の順に 200 件ずつ返す（Issue #565）。時刻の差は"
        "読んだときのしきい値（INVENTORY_STATE_TIME_SKEW_SECONDS）で決めた exceeds で判定する。"
        "NTP の理由は PTP で合わせているホストには付けない。"
    ),
)
async def inventory_attention_hosts(
    vcenter_id: UUID,
    reason: HostAttentionReason | None = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> HostAttentionResponse:
    try:
        result = await get_attention_hosts(
            session, settings, vcenter_id=vcenter_id, reason=reason, cursor=cursor
        )
    except InvalidCursor as exc:
        raise HTTPException(status_code=422, detail="Invalid attention cursor") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/attention/expirations",
    dependencies=[RequireViewer],
    response_model=ExpirationsResponse,
    description=(
        "ホストの証明書・ライセンス・vCenter の TLS の証明書のうち、期限まで days 日以内か切れたものを、"
        "期限の近い順に 200 件ずつ返す（Issue #565）。判定は要求の時刻で行い、days を渡さなければ "
        "INVENTORY_STATE_EXPIRY_WARN_DAYS を使う。vcenter_id を渡さなければすべての vCenter。"
        "期限の無いライセンスは返さない。ライセンスキーは保存も返却もしない。"
    ),
)
async def inventory_attention_expirations(
    vcenter_id: UUID | None = None,
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    kind: ExpirationKind | None = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> ExpirationsResponse:
    try:
        result = await get_expirations(
            session, settings, vcenter_id=vcenter_id, days=days, kind=kind, cursor=cursor
        )
    except InvalidCursor as exc:
        raise HTTPException(status_code=422, detail="Invalid expiration cursor") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/storage/mounts",
    dependencies=[RequireViewer],
    response_model=StorageMountsResponse,
    description=(
        "ホストごとのマウントの状態（storage.mount。Issue #562 の PR F1a）を、ホスト（host_moid）か"
        "データストア（datastore_moid）のどちらか 1 つで引く。mounts は今の状態（ホストが起点ならデータストアの"
        "名前の順、データストアが起点ならホストの名前の順に 200 件まで）、changes は期間に変化の幅が重なる"
        "変化（新しい順に 200 件まで）。from と to を省くと、変化は保持期間の内のもの。収集の状態はマウントの"
        "ジョブの記録（mount_*）で、verified_at が last_started_at より前の値は持ち越し（carried_over）。"
    ),
)
async def inventory_storage_mounts(
    vcenter_id: UUID,
    host_moid: OptionalEntityMoidQuery = None,
    datastore_moid: OptionalEntityMoidQuery = None,
    from_time: Annotated[UtcDateTime | None, Query(alias="from")] = None,
    to_time: Annotated[UtcDateTime | None, Query(alias="to")] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> StorageMountsResponse:
    if (host_moid is None) == (datastore_moid is None):
        raise HTTPException(
            status_code=422, detail="exactly one of host_moid and datastore_moid is required"
        )
    if (from_time is None) != (to_time is None):
        raise HTTPException(status_code=422, detail="from and to must be provided together")
    if from_time is not None and to_time is not None and from_time > to_time:
        raise HTTPException(status_code=422, detail="from must not be after to")
    result = await get_storage_mounts(
        session,
        settings,
        vcenter_id=vcenter_id,
        host_moid=host_moid,
        datastore_moid=datastore_moid,
        from_time=from_time,
        to_time=to_time,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/storage/paths",
    dependencies=[RequireViewer],
    response_model=StoragePathsResponse,
    description=(
        "ホストの LUN とパス（storage.lun・storage.path。Issue #562 の PR F2）。luns は今の LUN（デバイス ID の順に "
        "200 件まで。パスの状態ごとの本数つき）、changes は期間に変化の幅が重なるパスと LUN の変化（新しい順に "
        "200 件まで）。パスの名前は vmhbaN:CN:TN:LN の形だけを返し、ほかの形は返さずに数える（hidden_*）。"
        "収集の状態は LUN とパスのジョブの記録（paths_*）。full_read_at はこのホストの full（LUN とパスの一覧）の"
        "時刻、paths_verified_at はパスの状態を最後に確かめた時刻（light はパスの状態だけを確かめる）。"
    ),
)
async def inventory_storage_paths(
    vcenter_id: UUID,
    host_moid: EntityMoidQuery,
    from_time: Annotated[UtcDateTime | None, Query(alias="from")] = None,
    to_time: Annotated[UtcDateTime | None, Query(alias="to")] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> StoragePathsResponse:
    if (from_time is None) != (to_time is None):
        raise HTTPException(status_code=422, detail="from and to must be provided together")
    if from_time is not None and to_time is not None and from_time > to_time:
        raise HTTPException(status_code=422, detail="from must not be after to")
    result = await get_storage_paths(
        session, settings, vcenter_id=vcenter_id, host_moid=host_moid, from_time=from_time, to_time=to_time
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/storage/device-lookup",
    dependencies=[RequireViewer],
    response_model=DeviceLookupResponse,
    description=(
        "PDL の照会（Issue #562 の PR D）。at の時点で、デバイスが載っているデータストアと、それを使う VM を返す。"
        "device_id は検知のデバイス ID のまま渡す（検知と同じ形 DEVICE_ID_PATTERN でなければ 422。"
        "小文字にし、末尾の区画の番号を外して照会する）。"
        "host_moid（/ を含まない）を渡すと、ホストで修飾した（ローカルの）対応も引き、VM をそのホストの VM に絞る。"
        "ローカルとして記録したデバイスを host_moid なしで引くと datastore_status は host_required。"
        "at が記録の始まりより前なら not_recorded、記録が止まっている時点なら stale"
        "（データストアと VM で別に判定する）。vms は datastore_status が ok か stale のときだけ意味を持つ。"
    ),
)
async def inventory_storage_device_lookup(
    vcenter_id: UUID,
    device_id: Annotated[str, Query(min_length=1, max_length=128)],
    at: Annotated[UtcDateTime, Query()],
    host_moid: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> DeviceLookupResponse:
    # 検知と同じデバイス ID の形だけを受け付ける（「/」で別のホストの修飾つきの行に届かないように）。
    if DEVICE_ID_PATTERN.fullmatch(device_id) is None:
        raise HTTPException(status_code=422, detail="device_id must be a storage device id")
    if host_moid is not None and not valid_lookup_host_moid(host_moid):
        raise HTTPException(status_code=422, detail="host_moid must not contain '/'")
    result = await lookup_storage_device(
        session, settings, vcenter_id=vcenter_id, device_id=device_id, at=at, host_moid=host_moid
    )
    if result is None:
        raise HTTPException(status_code=404, detail="vCenter not found")
    return result


@router.get(
    "/status", dependencies=[RequireViewer], response_model=InventoryStatusResponse
)
async def inventory_status(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> InventoryStatusResponse:
    rows = await session.execute(
        select(
            VCenter.id.label("vcenter_id"),
            VCenter.name.label("vcenter_name"),
            VCenter.is_enabled,
            InventorySyncState.first_success_at,
            InventorySyncState.last_started_at,
            InventorySyncState.last_success_at,
            InventorySyncState.last_failure_at,
            InventorySyncState.last_error,
            InventorySyncState.last_warning,
            InventorySyncState.last_warning_at,
            InventorySyncState.object_count,
            InventorySyncState.relation_count,
            InventorySyncState.config_first_success_at,
            InventorySyncState.config_last_started_at,
            InventorySyncState.config_last_success_at,
            InventorySyncState.config_last_failure_at,
            InventorySyncState.config_last_error,
            InventorySyncState.config_last_warning,
            InventorySyncState.config_last_warning_at,
            InventorySyncState.config_object_count,
            InventorySyncState.config_deferred_count,
            dvs_config_column("has_targets"),
            dvs_config_column("first_success_at"),
            dvs_config_column("last_started_at"),
            dvs_config_column("last_success_at"),
            dvs_config_column("last_failure_at"),
            dvs_config_column("last_error"),
            dvs_config_column("last_warning"),
            dvs_config_column("last_warning_at"),
            dvs_config_column("object_count"),
            InventorySyncState.state_first_success_at,
            InventorySyncState.state_last_started_at,
            InventorySyncState.state_last_success_at,
            InventorySyncState.state_last_failure_at,
            InventorySyncState.state_last_error,
            InventorySyncState.state_last_warning,
            InventorySyncState.state_last_warning_at,
            InventorySyncState.state_object_count,
            host_pnic_column("first_success_at"),
            host_pnic_column("last_started_at"),
            host_pnic_column("last_success_at"),
            host_pnic_column("last_failure_at"),
            host_pnic_column("last_error"),
            host_pnic_column("last_warning"),
            host_pnic_column("last_warning_at"),
            host_pnic_column("object_count"),
            InventoryStorageSyncState.mount_first_success_at,
            InventoryStorageSyncState.mount_last_started_at,
            InventoryStorageSyncState.mount_last_success_at,
            InventoryStorageSyncState.mount_last_failure_at,
            InventoryStorageSyncState.mount_last_error,
            InventoryStorageSyncState.mount_last_warning,
            InventoryStorageSyncState.mount_last_warning_at,
            InventoryStorageSyncState.mount_object_count,
            InventoryStorageSyncState.mapping_first_success_at,
            InventoryStorageSyncState.mapping_last_started_at,
            InventoryStorageSyncState.mapping_last_success_at,
            InventoryStorageSyncState.mapping_last_failure_at,
            InventoryStorageSyncState.mapping_last_error,
            InventoryStorageSyncState.mapping_last_warning,
            InventoryStorageSyncState.mapping_last_warning_at,
            InventoryStorageSyncState.mapping_object_count,
            InventoryStorageSyncState.paths_first_success_at,
            InventoryStorageSyncState.paths_last_started_at,
            InventoryStorageSyncState.paths_last_success_at,
            InventoryStorageSyncState.paths_last_failure_at,
            InventoryStorageSyncState.paths_last_error,
            InventoryStorageSyncState.paths_last_warning,
            InventoryStorageSyncState.paths_last_warning_at,
            InventoryStorageSyncState.paths_object_count,
        )
        .outerjoin(InventorySyncState, InventorySyncState.vcenter_id == VCenter.id)
        .outerjoin(
            InventoryStorageSyncState, InventoryStorageSyncState.vcenter_id == VCenter.id
        )
        .order_by(VCenter.name, VCenter.id)
    )
    return InventoryStatusResponse(
        enabled=settings.scheduler_enabled and settings.inventory_sync_enabled,
        config_enabled=inventory_config_enabled(settings),
        state_enabled=inventory_state_enabled(settings),
        pnic_enabled=host_pnic_enabled(settings),
        dvs_enabled=dvs_config_enabled(settings),
        interval_seconds=settings.inventory_sync_interval_seconds,
        timeout_seconds=settings.inventory_sync_timeout_seconds,
        mount_enabled=storage_mount_enabled(settings),
        mount_interval_seconds=settings.storage_mount_interval_seconds,
        mapping_enabled=storage_mapping_enabled(settings),
        mapping_interval_seconds=settings.storage_mapping_interval_seconds,
        paths_enabled=storage_paths_enabled(settings),
        paths_interval_seconds=settings.storage_paths_interval_seconds,
        paths_full_interval_seconds=settings.storage_paths_full_interval_seconds,
        vcenters=[
            InventoryVCenterStatus.model_validate(row) for row in rows.mappings()
        ],
    )
