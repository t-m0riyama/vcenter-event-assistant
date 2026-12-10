"""記録した VM とホストの状態を API に返す（Issue #564 PR E）。

構成の差分の API（``services/inventory_config_diffs.py``）と同じ流儀にする。

- ``status`` は ``ok``・``not_recorded``・``disabled`` の 3 つ。失敗中かどうかは、最後の成功と
  最後の失敗の時刻（``last_success_at``・``last_failure_at``）で、画面の収集の状態と同じく判断する。
- 変化の期間は幅（``changed_after < to`` かつ ``observed_at > from``）で重なりを見る。
  再起動の行の ``occurred_at``（ホストの時計）では絞らない（計画書 3.6）。
- 返すのは、VM とホストのジョブのキー（``ENTITY_STATE_RULES``）だけ。同じ表に書くほかの
  ジョブ（Issue #562 の ``storage.mount`` など）の行は、別の収集の状態を持つので混ぜない。
  ``storage.mount`` は key で指定したときだけ返し、収集の状態は ``mount_*`` の列から作る。
  ``storage.nfs``（PR C）も同じく key で指定したときだけ返し、収集の状態は ``mapping_*`` の列から作る。
- 持ち越しは ``verified_at < state_last_started_at`` で判定する（計画書 6 章）。状態の読み取りを
  無効にしていた間はどちらも止まるので、``status = disabled`` と最後の成功の時刻を必ず返す。
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, cast, get_args
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.inventory import (
    AttentionReason,
    EntityStateChangeItem,
    EntityStateChangesResponse,
    EntityStateItem,
    EntityStatesResponse,
    ExpirationItem,
    ExpirationKind,
    ExpirationRecording,
    ExpirationsResponse,
    ExpirationState,
    HostAttentionItem,
    HostAttentionReason,
    HostAttentionResponse,
    InventoryTarget,
    StorageMountChangeItem,
    StorageMountItem,
    StorageMountsResponse,
    StoragePathChangeItem,
    StoragePathFullStatus,
    StoragePathLun,
    StoragePathsResponse,
    VmAttentionItem,
    VmAttentionResponse,
)
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import (
    InventoryEntityState,
    InventoryEntityStateChange,
    InventoryObject,
    InventoryStorageSyncState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.collectors.storage_path_values import (
    REMOVAL_SUMMARY_OVER,
    STORAGE_LUN_KEY,
    STORAGE_PATH_KEY,
    STORAGE_PATH_RULES,
    path_name_shape,
)
from vcenter_event_assistant.device_ids import DEVICE_ID_PATTERN, STORAGE_ID_PREFIXES
from vcenter_event_assistant.services.entity_state import ENTITY_STATE_RULES
from vcenter_event_assistant.services.storage_mapping import (
    STORAGE_NFS_RULES,
    storage_mapping_enabled,
)
from vcenter_event_assistant.services.storage_mounts import (
    STORAGE_MOUNT_RULES,
    storage_mount_enabled,
)
from vcenter_event_assistant.services.storage_paths import storage_paths_enabled
from vcenter_event_assistant.settings import Settings

PAGE_SIZE = 200
KEY_LABELS = {
    "vm.power": "電源",
    "vm.tools": "VMware Tools",
    "vm.heartbeat": "ハートビート",
    "vm.snapshots": "スナップショット",
    "host.boot": "ホストの起動時刻",
    "host.maintenance": "メンテナンスモード",
    "host.connection": "接続の状態",
    # ハードウェアの状態とセンサー（Issue #561）。
    "host.overall_status": "ホストの全体の状態",
    "host.sensors": "センサーの取得結果",
    "host.sensor": "センサー",
    "host.hardware_status": "ハードウェアの状態",
    # ホストの時刻と NTP（Issue #565）。
    "host.time": "ホストの時刻の差",
    "host.ntp": "NTP の設定",
    # 証明書とライセンスの期限（Issue #565 の 2 つ目）。
    "host.certificate": "ホストの証明書",
    "vcenter.license": "ライセンス",
    "vcenter.licenses": "ライセンスの取得結果",
    "vcenter.certificate": "vCenter の証明書",
    "datastore.overall_status": "データストアの全体の状態",
    # ホストごとのマウントの状態（Issue #562 の PR E1）。
    "storage.mount": "データストアのマウント",
    # NFS の接続先（Issue #562 の PR C）。
    "storage.nfs": "NFS の接続先",
}
_KEYS = tuple(ENTITY_STATE_RULES)
# key で指定したときだけ返す、ほかのジョブのキー（自分の収集の状態を持つ。Issue #562）。
# パスと LUN のキーは対象の名前を引くためだけに入れる（状態の API は _KNOWN_KEYS で受け付けない）。
_STORAGE_KEYS = (*STORAGE_MOUNT_RULES, *STORAGE_NFS_RULES, *STORAGE_PATH_RULES)
_ORDER = {key: index for index, key in enumerate((*_KEYS, *_STORAGE_KEYS))}
# key を渡さないときに返すキー（要素の無いキー）。センサーの要素はホストごとに数百あるため、
# key で指定したときだけ返す（Issue #561 のレビュー）。
_PLAIN_KEYS = tuple(key for key, rule in ENTITY_STATE_RULES.items() if not rule.elements)
_VM_KEYS = ("vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots")
ATTENTION_REASONS: tuple[AttentionReason, ...] = get_args(AttentionReason)
_HOST_ATTENTION_KEYS = ("host.time", "host.ntp")
HOST_ATTENTION_REASONS: tuple[HostAttentionReason, ...] = get_args(HostAttentionReason)


class InvalidCursor(ValueError):
    """続きを取るためのカーソルが読めない。"""


def inventory_state_enabled(settings: Settings) -> bool:
    return (
        settings.scheduler_enabled
        and settings.inventory_sync_enabled
        and settings.inventory_state_enabled
    )


_MAX_ROW_ID = 2**31 - 1


def encode_cursor(position: Sequence[Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(position)).encode()).decode()


def decode_cursor(cursor: str, types: tuple[type, ...]) -> list[Any]:
    """``alarms.py`` のカーソルと同じ形（URL に使える base64 の JSON の配列）を読む。"""
    try:
        position = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise InvalidCursor from exc
    if not isinstance(position, list) or len(position) != len(types):
        raise InvalidCursor
    for value, kind in zip(position, types, strict=True):
        # bool は int の部分型なので、数の位置に真偽が来たら拒む。
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise InvalidCursor
        # 数は行の id にだけ使う。DB の整数（int4）に入らない値は、問い合わせの前に拒む。
        if kind is int and not 1 <= value <= _MAX_ROW_ID:
            raise InvalidCursor
    return position


@dataclass(frozen=True)
class _Recording:
    status: str
    first_success_at: datetime | None
    last_started_at: datetime | None
    last_success_at: datetime | None
    last_failure_at: datetime | None
    last_error: str | None
    last_warning: str | None
    last_warning_at: datetime | None

    def fields(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "first_success_at": self.first_success_at,
            "last_started_at": self.last_started_at,
            "last_success_at": self.last_success_at,
            "last_failure_at": self.last_failure_at,
            "last_error": self.last_error,
            "last_warning": self.last_warning,
            "last_warning_at": self.last_warning_at,
        }

    def carried_over(self, verified_at: datetime) -> bool:
        # SQLite は naive の日時を返すので、両辺を UTC にそろえてから比べる。
        return self.last_started_at is not None and as_utc(verified_at) < self.last_started_at


def _utc(value: datetime | None) -> datetime | None:
    return as_utc(value) if value is not None else None


async def _recording(
    session: AsyncSession, settings: Settings, vcenter_id: UUID, key: str | None = None
) -> _Recording | None:
    """vCenter が無ければ None。収集の記録から ``status`` と時刻を作る。

    ``storage.mount`` はマウントのジョブの記録（``inventory_storage_sync_states`` の ``mount_*``）、
    ``storage.nfs`` は対応のジョブの記録（同じ表の ``mapping_*``）、``storage.path``・``storage.lun`` は
    LUN とパスのジョブの記録（同じ表の ``paths_*``）、ほかのキーは VM とホストのジョブの記録（``state_*``）を使う。
    """
    storage_prefix = (
        "mount"
        if key in STORAGE_MOUNT_RULES
        else "mapping"
        if key in STORAGE_NFS_RULES
        else "paths"
        if key in STORAGE_PATH_RULES
        else None
    )
    if storage_prefix is not None:
        table: Any = InventoryStorageSyncState
        columns: tuple[Any, ...] = tuple(
            getattr(table, f"{storage_prefix}_{name}")
            for name in (
                "first_success_at",
                "last_started_at",
                "last_success_at",
                "last_failure_at",
                "last_error",
                "last_warning",
                "last_warning_at",
            )
        )
        job_enabled = {
            "mount": storage_mount_enabled,
            "mapping": storage_mapping_enabled,
            "paths": storage_paths_enabled,
        }[storage_prefix](settings)
    else:
        state = InventorySyncState
        columns = (
            state.state_first_success_at,
            state.state_last_started_at,
            state.state_last_success_at,
            state.state_last_failure_at,
            state.state_last_error,
            state.state_last_warning,
            state.state_last_warning_at,
        )
        table = state
        job_enabled = inventory_state_enabled(settings)
    row = (
        await session.execute(
            select(VCenter.is_enabled, *columns)
            .select_from(VCenter)
            .outerjoin(table, table.vcenter_id == VCenter.id)
            .where(VCenter.id == vcenter_id)
        )
    ).one_or_none()
    if row is None:
        return None
    enabled, first, started, success, failure, error, warning, warning_at = row
    status = "ok" if first is not None else "not_recorded"
    # 接続を無効にした vCenter は収集されない。値が止まっていることを、設定での無効と同じ語で伝える。
    if not job_enabled or not enabled:
        status = "disabled"
    return _Recording(
        status=status,
        first_success_at=_utc(first),
        last_started_at=_utc(started),
        last_success_at=_utc(success),
        last_failure_at=_utc(failure),
        last_error=error,
        last_warning=warning,
        last_warning_at=_utc(warning_at),
    )


async def _target(session: AsyncSession, vcenter_id: UUID, moid: str) -> InventoryTarget:
    """関係の記録に無い対象は、状態の行か変化の行に写した名前を使う。"""
    obj = await session.scalar(
        select(InventoryObject).where(InventoryObject.vcenter_id == vcenter_id, InventoryObject.moid == moid)
    )
    if obj is not None:
        return InventoryTarget(moid=moid, entity_type=obj.entity_type, name=obj.name or moid)
    current = await session.scalar(
        select(InventoryEntityState)
        .where(
            InventoryEntityState.vcenter_id == vcenter_id,
            InventoryEntityState.moid == moid,
            InventoryEntityState.key.in_(tuple(_ORDER)),
        )
        # 持ち越したキーの行には古い名前が残るので、最後に確かめた行の名前を使う。
        .order_by(InventoryEntityState.verified_at.desc(), InventoryEntityState.key, InventoryEntityState.element)
        .limit(1)
    )
    if current is not None:
        return InventoryTarget(moid=moid, entity_type=current.entity_type, name=current.entity_name or moid)
    change = InventoryEntityStateChange
    latest = await session.scalar(
        select(change)
        .where(change.vcenter_id == vcenter_id, change.moid == moid, change.key.in_(tuple(_ORDER)))
        .order_by(change.observed_at.desc(), change.id.desc())
        .limit(1)
    )
    if latest is not None:
        return InventoryTarget(moid=moid, entity_type=latest.entity_type, name=latest.entity_name or moid)
    return InventoryTarget(moid=moid, entity_type=None, name=moid)


async def get_entity_states(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    moid: str,
    key: str | None = None,
    element: str | None = None,
) -> EntityStatesResponse | None:
    """対象の今の状態を返す。key を渡すとそのキーの行だけ（センサーを読むとき。Issue #561）。

    element を（key と一緒に）渡すと、その要素の行だけを返す（Issue #553 の PR G。ホストの詳細画面が
    ``ServiceInstance`` の ``vcenter.license`` から、そのホストの割り当てだけを読む）。

    key を渡さないときは要素の無いキーだけを返す。要素を持つキー（``host.sensor``・
    ``host.hardware_status``）は key で指定したときだけ返す。

    要素の数はキーごとに上限（collectors/entity_state.py の MAX_ELEMENTS_PER_KEY）があるため、
    ページには分けない。
    """
    recording = await _recording(session, settings, vcenter_id, key)
    if recording is None:
        return None
    rows = (
        await session.scalars(
            select(InventoryEntityState).where(
                InventoryEntityState.vcenter_id == vcenter_id,
                InventoryEntityState.moid == moid,
                InventoryEntityState.key.in_(_PLAIN_KEYS if key is None else (key,)),
                *(() if element is None else (InventoryEntityState.element == element,)),
            )
        )
    ).all()
    # 規則の順（電源・Tools・ハートビート・スナップショット、ホストは起動時刻から）に並べる。
    order = _ORDER
    items = [
        EntityStateItem(
            key=row.key,
            key_label=KEY_LABELS.get(row.key, row.key),
            element=row.element,
            value=row.value,
            truncated=row.truncated,
            verified_at=as_utc(row.verified_at),
            carried_over=recording.carried_over(row.verified_at),
        )
        for row in sorted(rows, key=lambda row: (order[row.key], row.element))
    ]
    return EntityStatesResponse(
        target=await _target(session, vcenter_id, moid), items=items, **recording.fields()
    )


def _change_window(
    recording: _Recording, settings: Settings, from_time: datetime | None, to_time: datetime | None
) -> tuple[datetime, datetime, datetime | None]:
    """変化の期間の下限と上限（幅が重なるものを返す）と、記録の始まり（保持期間の始まりより前にしない）。"""
    now = utcnow()
    ceiling = max(now, recording.last_success_at or now)
    retention_start = now - timedelta(days=settings.inventory_state_retention_days)
    recorded_since = (
        max(recording.first_success_at, retention_start) if recording.first_success_at is not None else None
    )
    return from_time or retention_start, to_time or ceiling, recorded_since


def _change_value(text: str | None, truncated: bool) -> JsonValue:
    # 切り詰めた値は JSON として読めないので、文字列のまま返す（構成の差分と同じ）。
    if text is None or truncated:
        return text
    return json.loads(text)


async def get_entity_state_changes(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    moid: str,
    from_time: datetime | None,
    to_time: datetime | None,
    cursor: str | None,
    key: str | None = None,
) -> EntityStateChangesResponse | None:
    """対象の状態の変化を返す。key を渡すとそのキーの変化だけ（Issue #561 のレビュー）。"""
    recording = await _recording(session, settings, vcenter_id, key)
    if recording is None:
        return None
    position = decode_cursor(cursor, (str, int)) if cursor is not None else None
    after: tuple[datetime, int] | None = None
    if position is not None:
        try:
            after = (as_utc(datetime.fromisoformat(position[0])), position[1])
        except (ValueError, OverflowError) as exc:
            # UTC に直すと年の範囲を外れる時刻は OverflowError になる。
            raise InvalidCursor from exc

    lower, upper, recorded_since = _change_window(recording, settings, from_time, to_time)
    change = InventoryEntityStateChange
    matching = (
        change.vcenter_id == vcenter_id,
        change.moid == moid,
        change.key.in_(_KEYS if key is None else (key,)),
        change.changed_after < upper,
        change.observed_at > lower,
    )
    total = await session.scalar(select(func.count()).select_from(change).where(*matching)) or 0
    statement = (
        select(change)
        .where(*matching)
        .order_by(change.observed_at.desc(), change.id.desc())
        .limit(PAGE_SIZE + 1)
    )
    if after is not None:
        at, row_id = after
        statement = statement.where(
            or_(change.observed_at < at, and_(change.observed_at == at, change.id < row_id))
        )
    rows = (await session.scalars(statement)).all()
    more = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]
    items = [
        EntityStateChangeItem(
            id=row.id,
            vcenter_id=row.vcenter_id,
            entity_moid=row.moid,
            entity_type=row.entity_type,
            entity_name=row.entity_name,
            key=row.key,
            key_label=KEY_LABELS.get(row.key, row.key),
            element=row.element,
            kind=row.kind,
            old_value=_change_value(row.old_value, row.truncated),
            new_value=_change_value(row.new_value, row.truncated),
            truncated=row.truncated,
            occurred_at=_utc(row.occurred_at),
            changed_after=as_utc(row.changed_after),
            observed_at=as_utc(row.observed_at),
        )
        for row in rows
    ]
    next_cursor = None
    if more:
        last = rows[-1]
        next_cursor = encode_cursor([as_utc(last.observed_at).isoformat(), last.id])
    return EntityStateChangesResponse(
        target=await _target(session, vcenter_id, moid),
        recorded_since=recorded_since,
        items=items,
        total=total,
        next_cursor=next_cursor,
        **recording.fields(),
    )


def _text(value: dict[str, Any] | None, field: str) -> str | None:
    raw = value.get(field) if isinstance(value, dict) else None
    return raw if isinstance(raw, str) else None


def _parse_time(text: str | None) -> datetime | None:
    if text is None:
        return None
    try:
        return as_utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def attention_reasons(
    values: dict[str, dict[str, Any]], *, snapshot_cutoff: datetime
) -> list[AttentionReason]:
    """1 台の VM の状態（キーごとの値）から、要注意の理由を計画書 6 章の順で返す。

    Tools とハートビートの理由は、``vm.power`` が ``poweredOn`` の VM だけに付ける。``reason`` の
    有無では絞らない（``suspended`` の VM はハートビートが ``gray`` のまま、``reason`` は null で
    記録されるため）。電源の行が無い VM も、電源が入っているとはみなさない。
    古いスナップショットは、電源の状態を問わない（電源が切れていても容量を使い続けるため）。
    """
    reasons: list[AttentionReason] = []
    powered_on = _text(values.get("vm.power"), "power_state") == "poweredOn"
    tools = values.get("vm.tools")
    if powered_on:
        version = _text(tools, "version")
        if version == "guestToolsNotInstalled":
            reasons.append("tools_not_installed")
        elif _text(tools, "running") == "guestToolsNotRunning":
            reasons.append("tools_not_running")
        if _text(values.get("vm.heartbeat"), "status") == "red":
            reasons.append("heartbeat_red")
    snapshots = values.get("vm.snapshots") or {}
    count = snapshots.get("count")
    oldest = _parse_time(_text(snapshots, "oldest_created_at"))
    if isinstance(count, int) and count > 0 and oldest is not None and oldest < snapshot_cutoff:
        reasons.append("snapshot_old")
    order = {reason: index for index, reason in enumerate(ATTENTION_REASONS)}
    return sorted(reasons, key=order.__getitem__)


async def get_attention_vms(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    reason: AttentionReason | None,
    cursor: str | None,
) -> VmAttentionResponse | None:
    """要注意の VM を、名前・moid の順に返す。

    JSON の中の値での絞り込みは方言で書き方が違うため、vCenter の VM の 4 キーの行を
    ``uq_inventory_entity_states_entity``（vcenter_id が先頭）で引き、条件は Python で判定する。
    """
    recording = await _recording(session, settings, vcenter_id)
    if recording is None:
        return None
    after = decode_cursor(cursor, (str, str)) if cursor is not None else None

    state = InventoryEntityState
    rows = (
        await session.execute(
            select(state.moid, state.entity_name, state.key, state.value, state.verified_at)
            .where(state.vcenter_id == vcenter_id, state.key.in_(_VM_KEYS), state.element == "")
            # 持ち越したキーの行には古い名前が残る。最後に確かめた行を先に読み、その名前を使う。
            # 名前が呼び出しごとに変わると、並びとカーソルの位置が揺れる。
            .order_by(state.moid, state.verified_at.desc(), state.key)
        )
    ).all()
    vms: dict[str, dict[str, Any]] = {}
    for moid, name, key, value, verified_at in rows:
        vm = vms.setdefault(moid, {"name": name, "values": {}, "verified": []})
        vm["values"][key] = value
        vm["verified"].append(as_utc(verified_at))

    cutoff = utcnow() - timedelta(days=settings.inventory_state_snapshot_age_days)
    counts = dict.fromkeys(ATTENTION_REASONS, 0)
    matched: list[VmAttentionItem] = []
    for moid, vm in vms.items():
        reasons = attention_reasons(vm["values"], snapshot_cutoff=cutoff)
        for item_reason in reasons:
            counts[item_reason] += 1
        if not reasons or (reason is not None and reason not in reasons):
            continue
        values = vm["values"]
        snapshots = values.get("vm.snapshots") or {}
        count = snapshots.get("count")
        verified_at = min(vm["verified"])
        matched.append(
            VmAttentionItem(
                vcenter_id=vcenter_id,
                entity_moid=moid,
                entity_name=vm["name"] or moid,
                reasons=reasons,
                power_state=_text(values.get("vm.power"), "power_state"),
                tools_running=_text(values.get("vm.tools"), "running"),
                tools_version=_text(values.get("vm.tools"), "version"),
                heartbeat_status=_text(values.get("vm.heartbeat"), "status"),
                snapshot_count=count if isinstance(count, int) else None,
                snapshot_oldest_created_at=_text(snapshots, "oldest_created_at"),
                verified_at=verified_at,
                # どれか 1 つのキーでも持ち越していれば、その VM の値は最新の観測ではない。
                carried_over=any(recording.carried_over(at) for at in vm["verified"]),
            )
        )
    matched.sort(key=lambda item: (item.entity_name, item.entity_moid))
    total = len(matched)
    if after is not None:
        matched = [item for item in matched if (item.entity_name, item.entity_moid) > (after[0], after[1])]
    page = matched[:PAGE_SIZE]
    next_cursor = None
    if len(matched) > PAGE_SIZE:
        next_cursor = encode_cursor([page[-1].entity_name, page[-1].entity_moid])
    return VmAttentionResponse(
        snapshot_age_days=settings.inventory_state_snapshot_age_days,
        counts=counts,
        items=page,
        total=total,
        next_cursor=next_cursor,
        **recording.fields(),
    )


def _flag(value: dict[str, Any] | None, field: str) -> bool | None:
    raw = value.get(field) if isinstance(value, dict) else None
    return raw if isinstance(raw, bool) else None


def _number(value: dict[str, Any] | None, field: str) -> float | None:
    raw = value.get(field) if isinstance(value, dict) else None
    return float(raw) if isinstance(raw, int | float) and not isinstance(raw, bool) else None


def _count(value: dict[str, Any] | None, field: str) -> int | None:
    raw = value.get(field) if isinstance(value, dict) else None
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _servers(value: dict[str, Any] | None) -> list[str] | None:
    raw = value.get("servers") if isinstance(value, dict) else None
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else None


def host_attention_reasons(values: dict[str, dict[str, Any]]) -> list[HostAttentionReason]:
    """1 台のホストの状態（キーごとの値）から、要注意の理由を ``HostAttentionReason`` の順で返す。

    - ``time_skew``: 記録した ``host.time`` の ``exceeds`` が真（読んだときのしきい値で決めた値）。
    - ``ntp_no_servers``: NTP のサーバーが無い（一覧が ``[]``、または件数が 0）。
    - ``ntp_not_running``: サーバーがあるのに ``ntpd`` が動いていない（``running`` が False）。
    サーバーの有無は一覧と件数（``server_count``）のどちらかで決める。値が 1,024 バイトを超えて要約に
    なると一覧は None になるが、件数は残るので理由は消えない。一覧も件数も None（不明。dateTimeInfo を
    返さない）のときだけ除く。どちらの NTP の理由も、PTP で合わせているホスト（``protocol`` が ``ptp``
    か ``ptpd`` が動いている）には付けない。
    """
    reasons: list[HostAttentionReason] = []
    if _flag(values.get("host.time"), "exceeds") is True:
        reasons.append("time_skew")
    ntp = values.get("host.ntp")
    ptp = _text(ntp, "protocol") == "ptp" or _flag(ntp, "ptp_running") is True
    servers = _servers(ntp)
    count = _count(ntp, "server_count")
    if ntp is not None and not ptp and (servers is not None or count is not None):
        if not servers and not count:
            reasons.append("ntp_no_servers")
        elif _flag(ntp, "running") is False:
            reasons.append("ntp_not_running")
    return reasons


async def get_attention_hosts(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    reason: HostAttentionReason | None,
    cursor: str | None,
) -> HostAttentionResponse | None:
    """要注意のホストを、名前・moid の順に返す（Issue #565）。形は ``get_attention_vms`` に合わせる。"""
    recording = await _recording(session, settings, vcenter_id)
    if recording is None:
        return None
    after = decode_cursor(cursor, (str, str)) if cursor is not None else None

    state = InventoryEntityState
    rows = (
        await session.execute(
            select(state.moid, state.entity_name, state.key, state.value, state.verified_at)
            .where(
                state.vcenter_id == vcenter_id,
                state.key.in_(_HOST_ATTENTION_KEYS),
                state.element == "",
            )
            .order_by(state.moid, state.verified_at.desc(), state.key)
        )
    ).all()
    hosts: dict[str, dict[str, Any]] = {}
    for moid, name, key, value, verified_at in rows:
        host = hosts.setdefault(moid, {"name": name, "values": {}, "verified": []})
        host["values"][key] = value
        host["verified"].append(as_utc(verified_at))
    mounts = await _inaccessible_mounts(session, settings, vcenter_id)

    counts = dict.fromkeys(HOST_ATTENTION_REASONS, 0)
    matched: list[HostAttentionItem] = []
    for moid in hosts.keys() | mounts.keys():
        host = hosts.get(moid) or {"name": None, "values": {}, "verified": []}
        mount = mounts.get(moid)
        reasons = host_attention_reasons(host["values"])
        if mount is not None:
            reasons.append("mount_inaccessible")
        for item_reason in reasons:
            counts[item_reason] += 1
        if not reasons or (reason is not None and reason not in reasons):
            continue
        time_value = host["values"].get("host.time")
        ntp = host["values"].get("host.ntp")
        verified = [*host["verified"], *(mount.verified if mount else [])]
        matched.append(
            HostAttentionItem(
                vcenter_id=vcenter_id,
                entity_moid=moid,
                entity_name=host["name"] or (mount.name if mount else None) or moid,
                reasons=reasons,
                skew_seconds=_number(time_value, "skew_seconds"),
                threshold_seconds=_count(time_value, "threshold_seconds"),
                time_exceeds=_flag(time_value, "exceeds"),
                ntp_protocol=_text(ntp, "protocol"),
                ntp_servers=_servers(ntp),
                ntp_server_count=_count(ntp, "server_count"),
                ntp_running=_flag(ntp, "running"),
                ntp_policy=_text(ntp, "policy"),
                ptp_running=_flag(ntp, "ptp_running"),
                inaccessible_mount_count=mount.count if mount else 0,
                verified_at=min(verified),
                # マウントの行の持ち越しは、マウントのジョブの記録で判定する。
                carried_over=any(recording.carried_over(at) for at in host["verified"])
                or (mount is not None and mount.carried_over),
            )
        )
    matched.sort(key=lambda item: (item.entity_name, item.entity_moid))
    total = len(matched)
    if after is not None:
        matched = [item for item in matched if (item.entity_name, item.entity_moid) > (after[0], after[1])]
    page = matched[:PAGE_SIZE]
    next_cursor = None
    if len(matched) > PAGE_SIZE:
        next_cursor = encode_cursor([page[-1].entity_name, page[-1].entity_moid])
    return HostAttentionResponse(
        time_skew_seconds=settings.inventory_state_time_skew_seconds,
        counts=counts,
        items=page,
        total=total,
        next_cursor=next_cursor,
        **recording.fields(),
    )


# --- ホストごとのマウント（Issue #562 の PR F1a。storage.mount） ---

_MOUNT_KEY = "storage.mount"


@dataclass
class _InaccessibleMounts:
    name: str | None
    count: int
    verified: list[datetime]
    carried_over: bool


async def _inaccessible_mounts(
    session: AsyncSession, settings: Settings, vcenter_id: UUID
) -> dict[str, _InaccessibleMounts]:
    """マウントしていて届かない（``mounted`` が真で ``accessible`` が偽）行を、ホストごとにまとめる。

    マウントの記録の状態が ``disabled``（ジョブを止めている、または vCenter の接続を無効にしている）ときは、
    止まった古い値で要注意にしないため空にする。問い合わせは 2 つ
    （マウントの記録と、届かない行）。JSON の中の真偽値の判定は DB の中で行い、届かない行だけを
    受け取る（判定はマウントの行のすべてに対して行う。行をすべて Python に読んで判定するより速い）。
    ``mounted``・``accessible`` を値に書くのは ``storage.mount`` の正規化だけで、値は真偽値か None なので、
    PostgreSQL の真偽値への変換は失敗しない。
    """
    if not storage_mount_enabled(settings):
        return {}
    recording = await _recording(session, settings, vcenter_id, _MOUNT_KEY)
    if recording is None or recording.status == "disabled":
        return {}
    state = InventoryEntityState
    rows = (
        await session.execute(
            select(state.moid, state.entity_name, state.verified_at).where(
                state.vcenter_id == vcenter_id,
                state.key == _MOUNT_KEY,
                state.value["mounted"].as_boolean().is_(True),
                state.value["accessible"].as_boolean().is_(False),
            )
        )
    ).all()
    hosts: dict[str, _InaccessibleMounts] = {}
    for moid, name, verified_at in rows:
        host = hosts.setdefault(moid, _InaccessibleMounts(name=name, count=0, verified=[], carried_over=False))
        host.count += 1
        # 名前は行の並びに依らないよう、小さいほうにする（同じホストの行は普通は同じ名前）。
        if name is not None and (host.name is None or name < host.name):
            host.name = name
        host.verified.append(as_utc(verified_at))
        host.carried_over = host.carried_over or recording.carried_over(verified_at)
    return hosts


async def _datastore_names(session: AsyncSession, vcenter_id: UUID, moids: set[str]) -> dict[str, str]:
    """データストアの名前（関係の記録から。1 回の問い合わせ）。記録に無いものは含めない。"""
    if not moids:
        return {}
    rows = await session.execute(
        select(InventoryObject.moid, InventoryObject.name).where(
            InventoryObject.vcenter_id == vcenter_id, InventoryObject.moid.in_(moids)
        )
    )
    return {moid: name for moid, name in rows.all() if name}


async def get_storage_mounts(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    host_moid: str | None,
    datastore_moid: str | None,
    from_time: datetime | None,
    to_time: datetime | None,
) -> StorageMountsResponse | None:
    """ホストかデータストア（どちらか 1 つ）のマウントの今の状態と、期間中の変化を返す。

    ``storage.mount`` は moid がホスト、要素がデータストアの moid なので、データストアが起点のときは要素で
    引く（``ix_inventory_entity_states_key_element``・``ix_inventory_entity_state_changes_key_element``）。
    問い合わせの数は件数で増えない（記録、対象、今の状態、変化の数と行、データストアの名前）。
    """
    recording = await _recording(session, settings, vcenter_id, _MOUNT_KEY)
    if recording is None:
        return None
    by_host = host_moid is not None
    target_moid = host_moid if host_moid is not None else datastore_moid
    assert target_moid is not None
    target = await _target(session, vcenter_id, target_moid)

    state = InventoryEntityState
    state_scope = state.moid == host_moid if by_host else state.element == datastore_moid
    mount_rows = (
        await session.scalars(
            select(state).where(state.vcenter_id == vcenter_id, state.key == _MOUNT_KEY, state_scope)
        )
    ).all()

    lower, upper, recorded_since = _change_window(recording, settings, from_time, to_time)
    change = InventoryEntityStateChange
    change_scope = change.moid == host_moid if by_host else change.element == datastore_moid
    matching = (
        change.vcenter_id == vcenter_id,
        change.key == _MOUNT_KEY,
        change_scope,
        change.changed_after < upper,
        change.observed_at > lower,
    )
    changes_total = await session.scalar(select(func.count()).select_from(change).where(*matching)) or 0
    change_rows = (
        await session.scalars(
            select(change).where(*matching).order_by(change.observed_at.desc(), change.id.desc()).limit(PAGE_SIZE)
        )
    ).all()

    if by_host:
        names = await _datastore_names(
            session, vcenter_id, {row.element for row in mount_rows} | {row.element for row in change_rows}
        )
    else:
        names = {target_moid: target.name}

    def datastore_name(moid: str) -> str:
        return names.get(moid) or moid

    mounts = [
        StorageMountItem(
            host_moid=row.moid,
            host_name=row.entity_name or row.moid,
            datastore_moid=row.element,
            datastore_name=datastore_name(row.element),
            datastore_type=_text(row.value, "datastore_type"),
            mounted=_flag(row.value, "mounted"),
            accessible=_flag(row.value, "accessible"),
            inaccessible_reason=_text(row.value, "inaccessible_reason"),
            verified_at=as_utc(row.verified_at),
            carried_over=recording.carried_over(row.verified_at),
        )
        for row in mount_rows
    ]
    mounts.sort(
        key=(lambda item: (item.datastore_name, item.datastore_moid))
        if by_host
        else (lambda item: (item.host_name, item.host_moid))
    )
    changes = [
        StorageMountChangeItem(
            id=row.id,
            host_moid=row.moid,
            host_name=row.entity_name or row.moid,
            datastore_moid=row.element,
            datastore_name=datastore_name(row.element),
            kind=row.kind,
            old_value=_change_value(row.old_value, row.truncated),
            new_value=_change_value(row.new_value, row.truncated),
            truncated=row.truncated,
            changed_after=as_utc(row.changed_after),
            observed_at=as_utc(row.observed_at),
        )
        for row in change_rows
    ]
    return StorageMountsResponse(
        target=target,
        recorded_since=recorded_since,
        mounts=mounts[:PAGE_SIZE],
        mounts_total=len(mounts),
        changes=changes,
        changes_total=changes_total,
        **recording.fields(),
    )


# --- ホストのパスと LUN（Issue #562 の PR F2。storage.path・storage.lun） ---

_ADAPTER = re.compile(r"vmhba\d+")


_DEVICE_PREFIXES = tuple(f"{prefix}." for prefix in STORAGE_ID_PREFIXES)


def _device(element: object) -> tuple[str | None, bool]:
    """LUN の要素をデバイス ID と、ホストで修飾した要素か、に分ける（PR G の影響範囲と同じ分け方）。

    デバイス ID の形（接頭辞が naa・eui・t10・mpx・vml で ``DEVICE_ID_PATTERN`` に合う）でなければ返さない
    （収集の側でも形を確かめているが、守りを重ねる。IQN などの値を viewer に返さない）。
    """
    if not isinstance(element, str) or not element:
        return None, False
    host, separator, device = element.partition("/")
    if separator and not host:
        return None, False
    candidate = device if separator else element
    if (
        DEVICE_ID_PATTERN.fullmatch(candidate) is None
        or not candidate.lower().startswith(_DEVICE_PREFIXES)
        or len(candidate) <= len("naa.")
    ):
        return None, False
    return candidate, bool(separator)


def _adapter(value: object) -> str | None:
    raw = value.get("adapter") if isinstance(value, dict) else None
    return raw if isinstance(raw, str) and _ADAPTER.fullmatch(raw) else None


def _path_name(element: str) -> str | None:
    """vmhbaN:CN:TN:LN の形の名前だけを返す（ほかの形は IQN・WWN・アドレスを含みうる。PR F2 の決定）。"""
    return element if path_name_shape(element) == "runtime" else None


def _states(key: str, kind: str, value: JsonValue) -> JsonValue:
    """変化の値を、状態の項目だけに絞る（要約は件数だけ）。読めない値は None。"""
    if not isinstance(value, dict):
        return None
    if kind == "summary":
        removed = value.get("removed")
        return {"removed": removed} if isinstance(removed, int) and not isinstance(removed, bool) else None
    fields = ("state",) if key == STORAGE_PATH_KEY else ("operational", "policy", "path_count")
    return {name: value.get(name) for name in fields}


def _parsed(text: str | None, truncated: bool) -> JsonValue:
    if text is None or truncated:
        return None
    try:
        return cast(JsonValue, json.loads(text))
    except ValueError:
        return None


def _full_status(
    full_read_at: datetime | None, has_rows: bool, now: datetime, settings: Settings
) -> StoragePathFullStatus:
    if full_read_at is None:
        return "skipped" if has_rows else "not_read"
    limit = timedelta(
        seconds=settings.storage_paths_full_interval_seconds + settings.storage_paths_interval_seconds
    )
    return "delayed" if now - full_read_at > limit else "ok"


async def get_storage_paths(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID,
    host_moid: str,
    from_time: datetime | None,
    to_time: datetime | None,
) -> StoragePathsResponse | None:
    """ホストの LUN とパスの今の値と、期間中の変化を返す。

    パスの名前は ``path_name_shape`` が ``runtime``（vmhbaN:CN:TN:LN）のものだけを返し、ほかの形は返さずに
    数える（IQN・WWN・アドレスを含みうるため。viewer に返す値を絞る）。変化の値は状態の項目だけにする
    （切り詰めた値の要約には元の要素＝パスの名前の先頭が残るので、中身を返さない）。
    問い合わせの数は件数で増えない（記録、full の時刻、対象、今の行、変化の数と行）。
    """
    recording = await _recording(session, settings, vcenter_id, STORAGE_PATH_KEY)
    if recording is None:
        return None
    raw_full = await session.scalar(
        select(InventoryStorageSyncState.paths_full_read_at).where(
            InventoryStorageSyncState.vcenter_id == vcenter_id
        )
    )
    full_text = raw_full.get(host_moid) if isinstance(raw_full, dict) else None
    try:
        full_read_at = as_utc(datetime.fromisoformat(full_text)) if isinstance(full_text, str) else None
    except ValueError:
        full_read_at = None
    target = await _target(session, vcenter_id, host_moid)

    state = InventoryEntityState
    keys = (STORAGE_PATH_KEY, STORAGE_LUN_KEY)
    rows = (
        await session.execute(
            select(state.key, state.element, state.value, state.verified_at).where(
                state.vcenter_id == vcenter_id, state.moid == host_moid, state.key.in_(keys)
            )
        )
    ).all()
    path_states: dict[str, dict[str, int]] = {}
    paths_total = hidden_paths = 0
    paths_verified: datetime | None = None
    lun_rows = []
    for key, element, value, verified_at in rows:
        if key == STORAGE_LUN_KEY:
            lun_rows.append((element, value, as_utc(verified_at)))
            continue
        paths_total += 1
        hidden_paths += _path_name(element) is None
        verified = as_utc(verified_at)
        paths_verified = verified if paths_verified is None else max(paths_verified, verified)
        lun = value.get("lun") if isinstance(value, dict) else None
        path_state = _text(value, "state") or "unknown"
        counts = path_states.setdefault(lun if isinstance(lun, str) else "", {})
        counts[path_state] = counts.get(path_state, 0) + 1
    luns = []
    hidden_luns = 0
    for element, value, verified in lun_rows:
        device_id, host_scoped = _device(element)
        if device_id is None:
            hidden_luns += 1
            continue
        operational = value.get("operational") if isinstance(value, dict) else None
        luns.append(
            StoragePathLun(
                device_id=device_id,
                host_scoped=host_scoped,
                operational=[item for item in operational if isinstance(item, str)]
                if isinstance(operational, list)
                else None,
                policy=_text(value, "policy"),
                path_count=_count(value, "path_count"),
                path_states=dict(sorted(path_states.get(element, {}).items())),
                verified_at=verified,
            )
        )
    luns.sort(key=lambda lun: (lun.device_id, lun.host_scoped))

    lower, upper, recorded_since = _change_window(recording, settings, from_time, to_time)
    change = InventoryEntityStateChange
    matching = (
        change.vcenter_id == vcenter_id,
        change.moid == host_moid,
        change.key.in_(keys),
        change.changed_after < upper,
        change.observed_at > lower,
    )
    changes_total = await session.scalar(select(func.count()).select_from(change).where(*matching)) or 0
    change_rows = (
        await session.scalars(
            select(change).where(*matching).order_by(change.observed_at.desc(), change.id.desc()).limit(PAGE_SIZE)
        )
    ).all()
    changes = []
    hidden_changes = hidden_change_devices = 0
    for row in change_rows:
        old = _parsed(row.old_value, row.truncated)
        new = _parsed(row.new_value, row.truncated)
        current = new if isinstance(new, dict) else old
        if row.key == STORAGE_PATH_KEY:
            name = _path_name(row.element)
            hidden_changes += row.kind != "summary" and name is None
            raw_device = current.get("lun") if isinstance(current, dict) else None
            adapter = _adapter(current)
        else:
            name, adapter = None, None
            raw_device = row.element if row.kind != "summary" else None
        device_id, host_scoped = _device(raw_device)
        # 値はあるのにデバイス ID の形でないもの（返さずに数える）。
        hidden_change_devices += isinstance(raw_device, str) and bool(raw_device) and device_id is None
        changes.append(
            StoragePathChangeItem(
                id=row.id,
                key="path" if row.key == STORAGE_PATH_KEY else "lun",
                kind=cast(Any, row.kind),
                path_name=name,
                adapter=adapter,
                device_id=device_id,
                host_scoped=host_scoped,
                old_value=_states(row.key, row.kind, old),
                new_value=_states(row.key, row.kind, new),
                truncated=row.truncated,
                changed_after=as_utc(row.changed_after),
                observed_at=as_utc(row.observed_at),
            )
        )
    return StoragePathsResponse(
        target=target,
        recorded_since=recorded_since,
        full_interval_seconds=settings.storage_paths_full_interval_seconds,
        full_read_at=full_read_at,
        full_status=_full_status(full_read_at, bool(rows), utcnow(), settings),
        paths_verified_at=paths_verified,
        luns=luns[:PAGE_SIZE],
        luns_total=len(luns),
        paths_total=paths_total,
        hidden_path_names=hidden_paths,
        hidden_luns=hidden_luns,
        changes=changes,
        changes_total=changes_total,
        hidden_change_names=hidden_changes,
        hidden_change_devices=hidden_change_devices,
        summary_over=REMOVAL_SUMMARY_OVER,
        **recording.fields(),
    )


# --- 証明書とライセンスの期限（Issue #565 の 2 つ目。計画書 3.9） ---

_EXPIRATION_KEYS: dict[str, ExpirationKind] = {
    "host.certificate": "host_certificate",
    "vcenter.license": "license",
    "vcenter.certificate": "vcenter_certificate",
}
EXPIRATION_KINDS: tuple[ExpirationKind, ...] = get_args(ExpirationKind)
_DAY = timedelta(days=1)


def expiry_state(
    expires_at: datetime, now: datetime, warn_days: int
) -> tuple[int, ExpirationState | None]:
    """期限までの日数と判定（要求のたびに今の時刻で計算する。保存しない）。

    - 日数は ``(expires_at - now)`` を 24 時間で切り捨てる（暦日ではない。時刻帯に依らない）。
      切れる前の最後の 24 時間は 0、切れた直後から -1。
    - ``now > expires_at`` なら ``expired``（``notAfter`` の時刻ちょうどまでは有効）。
    - ``expires_at - now <= warn_days 日`` なら ``expiring``。それより先は None（一覧に出さない）。
    """
    left = as_utc(expires_at) - as_utc(now)
    days_left = left // _DAY
    if left < timedelta(0):
        return days_left, "expired"
    if left <= timedelta(days=warn_days):
        return days_left, "expiring"
    return days_left, None


def _expiration_after(cursor: str) -> tuple[datetime, str, str, str, str]:
    raw = decode_cursor(cursor, (str, str, str, str, str))
    try:
        expires_at = as_utc(datetime.fromisoformat(raw[0]))
    except (ValueError, OverflowError) as exc:
        raise InvalidCursor from exc
    return expires_at, raw[1], raw[2], raw[3], raw[4]


def _expiration_item(
    *,
    key: str,
    value: Any,
    vcenter_id: UUID,
    vcenter_name: str,
    moid: str,
    entity_type: str,
    entity_name: str | None,
    element: str,
    verified_at: datetime,
    recording: _Recording,
    now: datetime,
    warn_days: int,
) -> ExpirationItem | None:
    kind = _EXPIRATION_KEYS[key]
    value = value if isinstance(value, dict) else None
    days_left: int | None
    state: ExpirationState | None
    if kind == "license":
        # 期限の無い（none）・読めない（unreadable）割り当ては出さない。
        if _text(value, "expiration") != "date":
            return None
        expires_at = _parse_time(_text(value, "expires_at"))
    else:
        expires_at = _parse_time(_text(value, "not_after"))
    if expires_at is None:
        # ホストの証明書で notAfter が無く、vCenter が expired・expiring と判定しているものは、
        # 取りこぼさないよう期限を不明として出す（状態は vCenter の判定を使う）。
        status = _text(value, "status") if kind == "host_certificate" else None
        if status not in ("expired", "expiring"):
            return None
        days_left, state = None, cast(ExpirationState, status)
    else:
        # notAfter があれば、一覧に入れるかは notAfter と警告の日数だけで決める（vCenter の status は
        # 使わない。vCenter の expiring は既定で 240 日前からで、警告の日数とは別の基準のため）。
        try:
            days_left, state = expiry_state(expires_at, now, warn_days)
        except OverflowError:
            return None
        if state is None:
            return None
    is_license = kind == "license"
    return ExpirationItem(
        kind=kind,
        state=state,
        vcenter_id=vcenter_id,
        vcenter_name=vcenter_name,
        entity_moid=moid,
        entity_type=entity_type,
        entity_name=vcenter_name if kind != "host_certificate" else (entity_name or moid),
        element=element,
        expires_at=expires_at,
        days_left=days_left,
        certificate_status=_text(value, "status") if kind == "host_certificate" else None,
        license_name=_text(value, "license_name") if is_license else None,
        edition_key=_text(value, "edition_key") if is_license else None,
        evaluation=_flag(value, "evaluation") if is_license else None,
        assignee_kind=_text(value, "target") if is_license else None,
        assignee_name=_text(value, "entity_name") if is_license else None,
        verified_at=as_utc(verified_at),
        carried_over=recording.carried_over(verified_at),
    )


# 期限が不明な項目（notAfter の無いホストの証明書）の並びの位置。期限のある項目より前に置く。
_UNKNOWN_EXPIRY = datetime(1, 1, 1, tzinfo=timezone.utc)


def _expiration_position(item: ExpirationItem) -> tuple[datetime, str, str, str, str]:
    return (
        item.expires_at if item.expires_at is not None else _UNKNOWN_EXPIRY,
        item.kind,
        str(item.vcenter_id),
        item.entity_moid,
        item.element,
    )


async def get_expirations(
    session: AsyncSession,
    settings: Settings,
    *,
    vcenter_id: UUID | None,
    days: int | None,
    kind: ExpirationKind | None,
    cursor: str | None,
) -> ExpirationsResponse | None:
    """期限が近い・切れた証明書とライセンスを、期限の近い順に返す（全 vCenter。``vcenter_id`` で絞る）。

    判定は要求の時刻（``utcnow``）で行う。``days`` を渡さなければ ``INVENTORY_STATE_EXPIRY_WARN_DAYS``。
    ``vcenter_id`` の vCenter が無ければ None（404）。期限の無いライセンスは返さない。
    """
    after = _expiration_after(cursor) if cursor is not None else None
    query = select(VCenter.id, VCenter.name).order_by(VCenter.name, VCenter.id)
    if vcenter_id is not None:
        query = query.where(VCenter.id == vcenter_id)
    centers = (await session.execute(query)).all()
    if vcenter_id is not None and not centers:
        return None
    now = as_utc(utcnow())
    warn_days = days if days is not None else settings.inventory_state_expiry_warn_days
    state = InventoryEntityState
    recordings: list[ExpirationRecording] = []
    matched: list[ExpirationItem] = []
    for center_id, center_name in centers:
        recording = await _recording(session, settings, center_id)
        if recording is None:
            continue
        recordings.append(
            ExpirationRecording(vcenter_id=center_id, vcenter_name=center_name, **recording.fields())
        )
        rows = (
            await session.execute(
                select(
                    state.moid,
                    state.entity_type,
                    state.entity_name,
                    state.key,
                    state.element,
                    state.value,
                    state.verified_at,
                ).where(state.vcenter_id == center_id, state.key.in_(tuple(_EXPIRATION_KEYS)))
            )
        ).all()
        for moid, entity_type, entity_name, key, element, value, verified_at in rows:
            item = _expiration_item(
                key=key,
                value=value,
                vcenter_id=center_id,
                vcenter_name=center_name,
                moid=moid,
                entity_type=entity_type,
                entity_name=entity_name,
                element=element,
                verified_at=verified_at,
                recording=recording,
                now=now,
                warn_days=warn_days,
            )
            if item is not None:
                matched.append(item)
    # counts と state_counts はどちらも kind で絞る前（attention/hosts の counts と同じ流儀）。
    counts = dict.fromkeys(EXPIRATION_KINDS, 0)
    state_counts: dict[ExpirationState, int] = {"expiring": 0, "expired": 0}
    for item in matched:
        counts[item.kind] += 1
        state_counts[item.state] += 1
    if kind is not None:
        matched = [item for item in matched if item.kind == kind]
    matched.sort(key=_expiration_position)
    total = len(matched)
    if after is not None:
        matched = [item for item in matched if _expiration_position(item) > after]
    page = matched[:PAGE_SIZE]
    next_cursor = None
    if len(matched) > PAGE_SIZE:
        last = _expiration_position(page[-1])
        next_cursor = encode_cursor([utc_iso(last[0]), *last[1:]])
    return ExpirationsResponse(
        warn_days=warn_days,
        expiry_enabled=settings.inventory_state_expiry_enabled,
        evaluated_at=now,
        counts=counts,
        state_counts=state_counts,
        items=page,
        total=total,
        next_cursor=next_cursor,
        vcenters=recordings,
    )


def utc_iso(value: datetime) -> str:
    return as_utc(value).isoformat().replace("+00:00", "Z")
