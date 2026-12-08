"""VM とホストの現在の状態を読み、保存できる形に正規化する（Issue #564）。

計画書 ``docs/plans/2026-12-08-entity-state.md`` の 3.1〜3.3 の規則である。パスの一覧は、実機の
確かめの道具（``scripts/probe_entity_state.py``）と共有する。道具は一覧だけを使い、読み取りと
正規化の関数には依存しない。値は ``read_overview`` で読み、PropertySpec は
``property_specs.property_spec`` で作る（``pathSet`` を list にするため）。

正規化の要点:

- ``PropertyRow.get`` は propSet に無いときも missingSet に入ったときも None を返すので、
  ``row.missing`` を先に見て区別する。missingSet に入ったキーは持ち越す。
- 接続していない対象は、``host.connection`` 以外の全キーを持ち越す。``host.connection`` は
  読めた値そのものを記録し、読めなければ今の値を消して（``cleared``）警告を残す。
- 電源が切れた VM のハートビートと Tools の動作は、返り方（``gray`` か、値が無いか）に関わらず
  同じ値（``reason = powered_off``）にする。Tools の版は電源が切れても意味があるので、そのまま残す。
- 電源の状態を読めなかった VM は、電源で値が変わるハートビートと Tools も持ち越す。
- テンプレートは対象から外す（関係と構成の読み取りと同じ）。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from time import monotonic
from typing import Any

from pyVmomi import vim

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.inventory_config import (
    PropertyRow,
    read_overview,
)
from vcenter_event_assistant.services.entity_state import (
    EntityStateObservation,
    ObservedEntity,
    StateValue,
)

VM_STATE_PATHS: tuple[str, ...] = (
    "name",
    "summary.config.template",
    "runtime.connectionState",
    "runtime.powerState",
    "guest.toolsRunningStatus",
    "guest.toolsVersionStatus2",
    "guestHeartbeatStatus",
    "snapshot",
)
HOST_STATE_PATHS: tuple[str, ...] = (
    "name",
    "runtime.connectionState",
    "runtime.bootTime",
    "runtime.inMaintenanceMode",
)
ENTITY_STATE_PATHS: dict[Any, tuple[str, ...]] = {
    vim.VirtualMachine: VM_STATE_PATHS,
    vim.HostSystem: HOST_STATE_PATHS,
}

_CONNECTION = "runtime.connectionState"
_TEMPLATE = "summary.config.template"
_POWER = "runtime.powerState"
_TOOLS_RUNNING = "guest.toolsRunningStatus"
_TOOLS_VERSION = "guest.toolsVersionStatus2"
_HEARTBEAT = "guestHeartbeatStatus"
_SNAPSHOT = "snapshot"
_BOOT = "runtime.bootTime"
_MAINTENANCE = "runtime.inMaintenanceMode"

VM_KEYS = ("vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots")
HOST_CARRIED_KEYS = ("host.boot", "host.maintenance")
NOT_REPORTED = "not_reported"
POWERED_OFF = "powered_off"
# スナップショットの木をたどる深さの上限（循環の防御。計画書 3.1）。
MAX_SNAPSHOT_DEPTH = 64


class EntityStateReadTimeout(TimeoutError):
    """状態の読み取りが、締め切りの取り分を使い切った。"""


def utc_text(value: datetime) -> str:
    """時刻を UTC の ISO 8601（秒の単位、末尾 ``Z``）にする。"""
    return as_utc(value).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _reported(row: PropertyRow, path: str) -> Any:
    """propSet にある値。無いときと None のときは None（missingSet は呼び出し元が先に見る）。"""
    return row.props.get(path)


def count_snapshots(info: Any) -> tuple[StateValue, bool]:
    """スナップショットの数と最も古い作成日時。深さの上限で打ち切ったかも返す。"""
    stack = [(tree, 1) for tree in getattr(info, "rootSnapshotList", None) or ()]
    count = 0
    oldest: datetime | None = None
    truncated = False
    while stack:
        tree, depth = stack.pop()
        if depth > MAX_SNAPSHOT_DEPTH:
            truncated = True
            continue
        count += 1
        created = getattr(tree, "createTime", None)
        if isinstance(created, datetime):
            created = as_utc(created)
            if oldest is None or created < oldest:
                oldest = created
        stack.extend(
            (child, depth + 1)
            for child in getattr(tree, "childSnapshotList", None) or ()
        )
    return {
        "count": count,
        "oldest_created_at": utc_text(oldest) if oldest is not None else None,
    }, truncated


def _normalize_vm(row: PropertyRow) -> tuple[ObservedEntity, bool]:
    entity = ObservedEntity("VirtualMachine", row.get("name"))
    if row.get(_CONNECTION) != "connected":
        entity.carry_over.update(VM_KEYS)
        return entity, False

    power = row.get(_POWER)
    if power is None:
        # 電源で値が変わるキーは、電源が分からないと決められない。
        entity.carry_over.update(("vm.power", "vm.tools", "vm.heartbeat"))
    else:
        powered_off = str(power) == "poweredOff"
        entity.values["vm.power", ""] = {"power_state": str(power)}

        if {_TOOLS_RUNNING, _TOOLS_VERSION} & row.missing:
            entity.carry_over.add("vm.tools")
        else:
            version = _reported(row, _TOOLS_VERSION)
            tools: StateValue = {
                "running": None,
                "version": str(version) if version is not None else NOT_REPORTED,
            }
            if powered_off:
                tools["reason"] = POWERED_OFF
            else:
                running = _reported(row, _TOOLS_RUNNING)
                tools["running"] = str(running) if running is not None else NOT_REPORTED
            entity.values["vm.tools", ""] = tools

        if _HEARTBEAT in row.missing:
            entity.carry_over.add("vm.heartbeat")
        elif powered_off:
            entity.values["vm.heartbeat", ""] = {"status": None, "reason": POWERED_OFF}
        else:
            status = _reported(row, _HEARTBEAT)
            entity.values["vm.heartbeat", ""] = (
                {"status": str(status)}
                if status is not None
                else {"status": None, "reason": NOT_REPORTED}
            )

    truncated = False
    if _SNAPSHOT in row.missing:
        entity.carry_over.add("vm.snapshots")
    else:
        # propSet に無いのはスナップショットが無い VM（実機で確かめた。計画書 9 章）。
        snapshots, truncated = count_snapshots(_reported(row, _SNAPSHOT))
        entity.values["vm.snapshots", ""] = snapshots
    return entity, truncated


def _normalize_host(row: PropertyRow) -> tuple[ObservedEntity, bool]:
    entity = ObservedEntity("HostSystem", row.get("name"))
    connection = row.get(_CONNECTION)
    unread_connection = connection is None
    if unread_connection:
        entity.cleared.add("host.connection")
    else:
        entity.values["host.connection", ""] = {"connection_state": str(connection)}
    if connection != "connected":
        entity.carry_over.update(HOST_CARRIED_KEYS)
        return entity, unread_connection

    boot = row.get(_BOOT)
    if isinstance(boot, datetime):
        entity.values["host.boot", ""] = {"boot_time": utc_text(boot)}
    else:
        entity.carry_over.add("host.boot")
    maintenance = row.get(_MAINTENANCE)
    if maintenance is None:
        entity.carry_over.add("host.maintenance")
    else:
        entity.values["host.maintenance", ""] = {"in_maintenance": bool(maintenance)}
    return entity, unread_connection


def normalize_entity_states(
    rows: Iterable[PropertyRow],
    *,
    instance_uuid: str,
    started_at: datetime,
    observed_at: datetime,
) -> EntityStateObservation:
    """読んだ行を、``persist_entity_states`` に渡す観測にする（純粋な関数）。"""
    observation = EntityStateObservation(instance_uuid, started_at, observed_at, {})
    deep_trees = 0
    unread_connections = 0
    for row in rows:
        moid, kind = row.ref._moId, row.ref._wsdlName
        if kind == "VirtualMachine":
            if row.get(_TEMPLATE):
                continue
            entity, truncated = _normalize_vm(row)
            deep_trees += truncated
        elif kind == "HostSystem":
            entity, unread = _normalize_host(row)
            unread_connections += unread
        else:
            continue
        observation.entities[moid] = entity
    if unread_connections:
        observation.warnings.append(
            f"接続の状態を読めなかったホストが {unread_connections} 台ありました。"
        )
    if deep_trees:
        observation.warnings.append(
            f"スナップショットの木が {MAX_SNAPSHOT_DEPTH} 段を超えた VM が {deep_trees} 台あり、"
            "超えた分は数えませんでした。"
        )
    return observation


def read_entity_states(content: Any, *, deadline: float) -> EntityStateObservation:
    """VM とホストの状態を 1 つの要求で読み、正規化して返す。

    締め切りを過ぎたら ``EntityStateReadTimeout`` を送出する。ページの間だけでなく、読み終えた
    後にも確かめる（1 ページの応答が遅いと、ページの間の確かめでは気づかないため）。
    """
    rows, started_at = read_overview(
        content,
        ENTITY_STATE_PATHS,
        deadline=deadline,
        timeout_error=EntityStateReadTimeout,
    )
    if monotonic() >= deadline:
        raise EntityStateReadTimeout
    return normalize_entity_states(
        rows,
        instance_uuid=content.about.instanceUuid or "",
        started_at=started_at,
        observed_at=utcnow(),
    )
