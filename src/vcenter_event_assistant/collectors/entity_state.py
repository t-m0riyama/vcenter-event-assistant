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
- ``vm.heartbeat`` と ``vm.tools`` の値には ``reason`` のキーを常に入れる（理由が無ければ None）。
  読めない値は欄を None にして ``reason = not_reported`` にする（値の欄に文字列を入れない）。
- 電源が切れた VM のハートビートと Tools の動作は、返り方（``gray`` か、値が無いか、missingSet か）に
  関わらず同じ値（``reason = powered_off``）にする。読まなくても決まるので持ち越さない。Tools の版は
  電源が切れても意味があるので読めた値を残し、読めなければ None にする。
- 電源の状態を読めなかった VM は、電源で値が変わるハートビートと Tools も持ち越す。
- テンプレートは対象から外す（関係と構成の読み取りと同じ）。
- 関係の読み取りでは見えたのに状態の応答に無かった対象は、``carry_over_unreported`` で持ち越す
  （行を消さない）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from time import monotonic
from typing import Any

from pyVmomi import vim

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.inventory import InventoryObjectData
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
_STATE_TYPES = frozenset({"VirtualMachine", "HostSystem"})
HOST_CARRIED_KEYS = ("host.boot", "host.maintenance")
NOT_REPORTED = "not_reported"
POWERED_OFF = "powered_off"
# スナップショットの木をたどる深さの上限（循環の防御。計画書 3.1）。
MAX_SNAPSHOT_DEPTH = 64


class EntityStateReadTimeout(TimeoutError):
    """状態の読み取りが、ページの間で取り分を使い切ったか、全体の締め切りを過ぎた。"""


def utc_text(value: datetime) -> str:
    """時刻を UTC の ISO 8601（秒の単位、末尾 ``Z``）にする。"""
    return as_utc(value).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _reported(row: PropertyRow, path: str) -> Any:
    """propSet にある値。無いときと None のときは None（missingSet は呼び出し元が先に見る）。"""
    return row.props.get(path)


def _text(value: Any) -> str | None:
    return str(value) if value is not None else None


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

        if powered_off:
            # 電源が切れていれば、動作とハートビートは読まなくても決まる（missingSet でも持ち越さない）。
            # 版の missingSet は持ち越せない（キーごとに持ち越すため）ので None にする。
            version = (
                None if _TOOLS_VERSION in row.missing else _text(_reported(row, _TOOLS_VERSION))
            )
            entity.values["vm.tools", ""] = {
                "running": None,
                "version": version,
                "reason": POWERED_OFF,
            }
            entity.values["vm.heartbeat", ""] = {"status": None, "reason": POWERED_OFF}
        else:
            if {_TOOLS_RUNNING, _TOOLS_VERSION} & row.missing:
                entity.carry_over.add("vm.tools")
            else:
                running = _text(_reported(row, _TOOLS_RUNNING))
                version = _text(_reported(row, _TOOLS_VERSION))
                entity.values["vm.tools", ""] = {
                    "running": running,
                    "version": version,
                    "reason": NOT_REPORTED if running is None or version is None else None,
                }
            if _HEARTBEAT in row.missing:
                entity.carry_over.add("vm.heartbeat")
            else:
                status = _text(_reported(row, _HEARTBEAT))
                entity.values["vm.heartbeat", ""] = {
                    "status": status,
                    "reason": NOT_REPORTED if status is None else None,
                }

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


def _unread_connection_entity(name: str | None) -> ObservedEntity:
    """接続の状態を読めなかったホスト（消去と持ち越し）。"""
    return ObservedEntity(
        "HostSystem",
        name,
        carry_over=set(HOST_CARRIED_KEYS),
        cleared={"host.connection"},
    )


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


def carry_over_unreported(
    observation: EntityStateObservation,
    objects: Mapping[str, InventoryObjectData],
) -> None:
    """関係の読み取りで見えたのに状態の応答に無かった VM・ホストを、持ち越しで補う。

    ``entities`` から外した対象は行がすべて消える（PR C の条件）ので、関係と状態の 2 つの要求の
    間に応答から漏れた対象を消さないようにする。ホストの ``host.connection`` は、接続の状態を
    読めなかったホストと同じく消す。件数は警告に 1 行で残す。
    """
    vms = hosts = 0
    for moid, obj in objects.items():
        if obj.entity_type not in _STATE_TYPES or moid in observation.entities:
            continue
        if obj.entity_type == "VirtualMachine":
            observation.entities[moid] = ObservedEntity(
                "VirtualMachine", obj.name, carry_over=set(VM_KEYS)
            )
            vms += 1
        else:
            observation.entities[moid] = _unread_connection_entity(obj.name)
            hosts += 1
    if not vms and not hosts:
        return
    counts = "、".join(
        text
        for text, n in ((f"VM が {vms} 台", vms), (f"ホストが {hosts} 台", hosts))
        if n
    )
    note = "（ホストの接続の状態は消しました）" if hosts else ""
    observation.warnings.append(
        f"関係の読み取りでは見えたのに状態の応答に無かった {counts}あり、前回の値を引き継ぎました{note}。"
    )


def read_entity_states(
    content: Any, *, share_deadline: float, deadline: float
) -> EntityStateObservation:
    """VM とホストの状態を 1 つの要求で読み、正規化して返す。

    ``share_deadline``（締め切りの取り分）は、ページの間の打ち切りにだけ使う。打ち切った回は途中
    までの観測なので ``EntityStateReadTimeout`` にする。読み終えた結果は、取り分を超えていても
    ``deadline``（全体の締め切り）の内なら返し、かかった秒数を警告に残す。``deadline`` を過ぎて
    いたら ``EntityStateReadTimeout`` にする。取り分は読み取りの途中では効かない（1 ページの応答
    を待つ間は打ち切れない）ので、構成に使える時間は状態の読み取りにかかった分だけ減る。
    """
    started = monotonic()
    rows, started_at = read_overview(
        content,
        ENTITY_STATE_PATHS,
        deadline=share_deadline,
        timeout_error=EntityStateReadTimeout,
    )
    finished = monotonic()
    if finished >= deadline:
        raise EntityStateReadTimeout
    observation = normalize_entity_states(
        rows,
        instance_uuid=content.about.instanceUuid or "",
        started_at=started_at,
        observed_at=utcnow(),
    )
    if finished > share_deadline:
        observation.warnings.append(
            f"状態の読み取りに {finished - started:.1f} 秒かかりました"
            f"（取り分は {share_deadline - started:.1f} 秒）。"
        )
    return observation
