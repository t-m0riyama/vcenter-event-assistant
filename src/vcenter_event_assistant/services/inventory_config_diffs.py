"""記録した構成の差分を一覧とタイムラインのカードに返す。"""

import json
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from vcenter_event_assistant.api.schemas.inventory import (
    IncidentTimelineConfigDiff,
    InventoryConfigDiffResponse,
    InventoryTarget,
)
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.config_values import DVS_CATEGORIES
from vcenter_event_assistant.collectors.dvs_config import DVS_PORTGROUP_TYPE, INHERITED
from vcenter_event_assistant.db.models import (
    InventoryConfigDiff,
    InventoryConfigState,
    InventoryObject,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.settings import Settings

_CATEGORY_LABELS = {
    "host_build": "ESXi のバージョンとビルド",
    "host_vswitch": "標準 vSwitch",
    "host_portgroup": "標準ポートグループ",
    "cluster_ha": "クラスタの HA",
    "cluster_drs": "クラスタの DRS",
    "vm_config": "VM の構成",
    "dvs": "分散スイッチ",
    "dvs_portgroup": "分散ポートグループ",
}
_ATTRIBUTE_LABELS = {
    "version": "バージョン",
    "build": "ビルド",
    "mtu": "MTU",
    "uplinks": "アップリンク",
    "teaming_policy": "NIC チーミングポリシー",
    "active_nics": "アクティブ NIC",
    "standby_nics": "スタンバイ NIC",
    "allow_promiscuous": "無差別モード",
    "mac_changes": "MAC アドレス変更",
    "forged_transmits": "偽装転送",
    "vlan_id": "VLAN ID",
    "vswitch": "標準 vSwitch",
    "enabled": "有効",
    "host_monitoring": "ホスト監視",
    "vm_monitoring": "VM 監視",
    "admission_control_enabled": "アドミッションコントロールの有効化",
    "admission_control_policy": "アドミッションコントロールポリシー",
    "failover_level": "許容するホスト障害数",
    "auto_compute": "フェイルオーバー容量の自動計算",
    "cpu_failover_percent": "CPU フェイルオーバー容量（%）",
    "memory_failover_percent": "メモリフェイルオーバー容量（%）",
    "failover_hosts": "フェイルオーバーホスト",
    "restart_priority": "再起動の優先順位",
    "isolation_response": "ホスト隔離時の対応",
    "default_vm_behavior": "既定の VM 自動化レベル",
    "vmotion_rate": "移行しきい値",
    "num_cpu": "CPU の数",
    "cores_per_socket": "ソケットあたりのコア数",
    "memory_mb": "メモリ（MB）",
    "hardware_version": "仮想ハードウェアのバージョン",
    "guest_id": "ゲスト OS ID",
    "cpu_reservation_mhz": "CPU 予約（MHz）",
    "cpu_limit_mhz": "CPU 制限（MHz）",
    "cpu_shares": "CPU シェア",
    "memory_reservation_mb": "メモリ予約（MB）",
    "memory_limit_mb": "メモリ制限（MB）",
    "memory_shares": "メモリシェア",
    "label": "装置のラベル",
    "uuid": "ディスクの UUID",
    "capacity_kb": "ディスク容量（KB）",
    "thin": "シンプロビジョニング",
    "disk_mode": "ディスクモード",
    "adapter": "NIC の種類",
    "network": "ネットワーク",
    "start_connected": "起動時に接続",
    "mac_address": "MAC アドレス",
    "vlan": "VLAN",
    "active_uplinks": "アクティブなアップリンク",
    "standby_uplinks": "スタンバイのアップリンク",
    "blocked": "全ポートの遮断",
    "default_vlan": "既定の VLAN",
    "default_teaming_policy": "既定の NIC チーミングポリシー",
    "default_active_uplinks": "既定のアクティブなアップリンク",
    "default_standby_uplinks": "既定のスタンバイのアップリンク",
    "default_allow_promiscuous": "既定の無差別モード",
    "default_mac_changes": "既定の MAC アドレス変更",
    "default_forged_transmits": "既定の偽装転送",
    "default_blocked": "既定の全ポートの遮断",
}
# 分散ポートグループの継承の印と、代わりに返す文。どちらも、保存した JSON の文字列の形。
_INHERITED_TEXT = json.dumps(INHERITED)
_INHERITED_LABEL = json.dumps("DVS の既定に従う", ensure_ascii=False)
_LIST_LIMIT = 200
CARD_DIFF_LIMIT = 10


def inventory_config_enabled(settings: Settings) -> bool:
    return (
        settings.scheduler_enabled
        and settings.inventory_sync_enabled
        and settings.inventory_config_enabled
    )


def dvs_config_enabled(settings: Settings) -> bool:
    """分散スイッチの構成を記録する設定か（構成の記録も有効なときだけ読む。Issue #567）。"""
    return inventory_config_enabled(settings) and settings.inventory_config_dvs_enabled


def _disabled_by(settings: Settings, *, dvs: bool, connected: bool) -> str | None:
    """記録を無効にしている設定の名前（接続なら ``vcenter``）。接続は、分散スイッチの側だけで見る。"""
    flags = ["scheduler_enabled", "inventory_sync_enabled", "inventory_config_enabled"]
    if dvs:
        flags.append("inventory_config_dvs_enabled")
    for flag in flags:
        if not getattr(settings, flag):
            return flag.upper()
    return "vcenter" if dvs and not connected else None


def _dvs_config_wanted() -> ColumnElement[bool]:
    """分散スイッチの構成を読む vCenter か（今ある分散ポートグループか、保存済みの行がある）。

    同期の側の条件（``services/inventory.py`` の ``_dvs_config_tail``）と合わせる。
    """
    state, obj, row = InventorySyncState, InventoryObject, InventoryConfigState
    return or_(
        select(obj.id).where(
            obj.vcenter_id == state.vcenter_id, obj.entity_type == DVS_PORTGROUP_TYPE, obj.removed_at.is_(None),
        ).correlate(state).exists(),
        select(row.id).where(
            row.vcenter_id == state.vcenter_id, row.category.in_(sorted(DVS_CATEGORIES)),
        ).correlate(state).exists(),
    )


def dvs_config_column(name: str) -> Any:
    """``config_dvs_{name}`` を読む式。``InventorySyncState`` を含む問い合わせで使う。

    - 成功の回の列は、今つながっている vCenter の記録でなければ NULL にする。vCenter を作り直すと
      ``instance_uuid`` が先に変わり、次に読めるまで前の vCenter の列が残る。
    - 失敗の列は、読む対象が無い vCenter では NULL にする。もう読まないので、消す成功が来ない。
    - ``has_targets`` は列でなく、読む対象があるか。関係を 1 度も読めていなければ NULL（分からない）。
    """
    state = InventorySyncState
    if name == "has_targets":
        return case((state.first_success_at.is_not(None), _dvs_config_wanted())).label("config_dvs_has_targets")
    column = getattr(state, f"config_dvs_{name}")
    shown = (
        and_(column.is_not(None), _dvs_config_wanted())
        if name in ("last_failure_at", "last_error")
        else state.config_dvs_instance_uuid == state.instance_uuid
    )
    return case((shown, column)).label(column.key)


def config_recorded_since(
    first_success: datetime | None, retention_start: datetime
) -> datetime | None:
    return max(as_utc(first_success), retention_start) if first_success is not None else None


def _value(text: str | None, truncated: bool) -> JsonValue:
    if text is None or truncated:
        return text
    return json.loads(text)


def _to_item(row: InventoryConfigDiff) -> IncidentTimelineConfigDiff:
    old_value, new_value = row.old_value, row.new_value
    if row.category == "dvs_portgroup":
        # 保存する調査資料にも内部の印を残さないよう、画面と報告書でなくここで文にする。
        old_value, new_value = (
            _INHERITED_LABEL if text == _INHERITED_TEXT else text for text in (old_value, new_value)
        )
    return IncidentTimelineConfigDiff(
        id=row.id,
        vcenter_id=row.vcenter_id,
        entity_moid=row.moid,
        entity_name=row.entity_name,
        category=row.category,
        category_label=_CATEGORY_LABELS.get(row.category, row.category),
        element=row.element,
        element_label=row.element_label if row.element_label is not None else row.element,
        attribute=row.attribute,
        attribute_label=(
            _ATTRIBUTE_LABELS.get(row.attribute, row.attribute) if row.attribute is not None else None
        ),
        old_value=_value(old_value, row.truncated),
        new_value=_value(new_value, row.truncated),
        truncated=row.truncated,
        changed_after=as_utc(row.changed_after),
        observed_at=as_utc(row.observed_at),
    )


async def read_config_diffs(
    session: AsyncSession,
    target: ColumnElement[bool],
    *,
    from_time: datetime,
    to_time: datetime,
    newest_first: bool,
) -> tuple[list[IncidentTimelineConfigDiff], int]:
    diff = InventoryConfigDiff
    matching = (
        target,
        diff.changed_after < to_time,
        diff.observed_at > from_time,
    )
    boundary = aliased(diff)
    if newest_first:
        order = (diff.observed_at.desc(), diff.id.desc())
        limit = _LIST_LIMIT
        boundary_side, partner_side = boundary.old_value, diff.new_value
    else:
        # DB の既定の照合順序によらず、バイト順で上限を適用する。
        collation = "C" if session.get_bind().dialect.name == "postgresql" else "BINARY"
        order = (
            diff.observed_at.asc(),
            diff.category.collate(collation).asc(),
            diff.element.collate(collation).asc().nulls_first(),
            # 複数の対象をまとめたカードで、同じ装置の入れ替わりの対が対象ごとに隣り合うようにする。
            diff.vcenter_id.asc(),
            diff.moid.collate(collation).asc(),
            diff.attribute.collate(collation).asc().nulls_last(),
            diff.new_value.is_(None).desc(),
            diff.id.asc(),
        )
        limit = CARD_DIFF_LIMIT
        boundary_side, partner_side = boundary.new_value, diff.old_value

    # 一覧では ID 降順なので「増えた」行が先に来る。切れ目の相手は同じ観測に
    # 別の差分が挟まっても見つかるようにし、上限の外から最大 1 件を足す。
    page = select(diff.id).where(*matching).order_by(*order).limit(limit).cte()
    boundary_id = select(diff.id).where(*matching).order_by(*order).offset(limit - 1).limit(1)
    partner_id = (
        select(diff.id)
        .join(
            boundary,
            and_(
                boundary.id == boundary_id.correlate(None).scalar_subquery(),
                diff.vcenter_id == boundary.vcenter_id,
                diff.moid == boundary.moid,
                diff.category == boundary.category,
                diff.element == boundary.element,
                diff.observed_at == boundary.observed_at,
            ),
        )
        .where(
            *matching,
            boundary_side.is_(None),
            boundary.attribute.is_(None),
            diff.attribute.is_(None),
            partner_side.is_(None),
            diff.id.not_in(select(page.c.id)),
        )
        .order_by(*order)
        .limit(1)
        .correlate(None)
    )
    count = select(func.count()).select_from(diff).where(*matching).correlate(None).scalar_subquery()
    ids = select(page.c.id).union_all(select(partner_id.scalar_subquery()))
    rows = (await session.execute(select(diff, count).where(diff.id.in_(ids)).order_by(*order))).all()
    return [_to_item(row) for row, _ in rows], rows[0][1] if rows else 0


async def get_inventory_config_diffs(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    moid: str,
    from_time: datetime | None,
    to_time: datetime | None,
) -> InventoryConfigDiffResponse | None:
    diff, state, saved = InventoryConfigDiff, InventorySyncState, InventoryConfigState
    connected = await session.scalar(select(VCenter.is_enabled).where(VCenter.id == vcenter_id))
    if connected is None:
        return None

    # 対象の種類と名前。DVS は関係の記録に無いので、今の値の行からも引く（差分が 0 件でも分かる）。
    target_filter = (diff.vcenter_id == vcenter_id) & (diff.moid == moid)
    dvs = False
    target = InventoryTarget(moid=moid, entity_type=None, name=moid)
    obj = await session.scalar(
        select(InventoryObject).where(
            InventoryObject.vcenter_id == vcenter_id, InventoryObject.moid == moid
        )
    )
    if obj is not None:
        dvs = obj.entity_type == DVS_PORTGROUP_TYPE
        target = InventoryTarget(moid=moid, entity_type=obj.entity_type, name=obj.name or moid)
    else:
        found = await session.scalar(
            select(saved)
            .where(saved.vcenter_id == vcenter_id, saved.moid == moid)
            .order_by(saved.verified_at.desc(), saved.id.desc())
            .limit(1)
        ) or await session.scalar(
            select(diff).where(target_filter).order_by(diff.observed_at.desc(), diff.id.desc()).limit(1)
        )
        if found is not None:
            dvs = found.category in DVS_CATEGORIES
            target = InventoryTarget(moid=moid, entity_type=found.entity_type, name=found.entity_name or moid)

    names = "first_success_at", "last_success_at", "last_failure_at"
    columns = [dvs_config_column(name) if dvs else getattr(state, f"config_{name}") for name in names]
    recorded = (await session.execute(select(*columns).where(state.vcenter_id == vcenter_id))).one_or_none()
    first_success, last_success, last_failure = (
        as_utc(at) if at is not None else None for at in recorded or (None, None, None)
    )
    now = utcnow()
    ceiling = max(now, last_success or now)
    retention_start = now - timedelta(days=settings.inventory_config_retention_days)
    recorded_since = config_recorded_since(first_success, retention_start)
    disabled_by = _disabled_by(settings, dvs=dvs, connected=connected)
    items, total = await read_config_diffs(
        session, target_filter, from_time=from_time or retention_start, to_time=to_time or ceiling,
        newest_first=True,
    )
    return InventoryConfigDiffResponse(
        target=target,
        source="dvs" if dvs else "config",
        status="disabled" if disabled_by else "ok" if recorded_since is not None else "not_recorded",
        disabled_by=disabled_by,
        first_success_at=first_success,
        recorded_since=recorded_since,
        last_success_at=last_success,
        last_failure_at=last_failure,
        items=items,
        total=total,
    )
