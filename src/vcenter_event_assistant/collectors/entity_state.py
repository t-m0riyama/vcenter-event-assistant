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

ホストのセンサーと overallStatus（Issue #561、計画書 3.7）:

- ホストとデータストアの ``overallStatus`` は、VM とホストの状態と同じ要求で読む（軽いため）。
- ``runtime.healthSystemRuntime`` は重い（ホストごとに数百のセンサー）ので、別の要求で、小さい
  ページに分けて読む。取り分を超えたら残りのホストを持ち越し、失敗しても観測は成功のまま返す。
- 接続中のホストは、センサーのキーを持ち越しで始め、読めたホストだけ ``merge_health_rows`` で
  値に置き換える。センサーの情報が無い（runtime が無い・0 件）ときは要素のキーを持ち越し、
  要約の ``host.sensors`` に情報が無いことを記録する（物理マシンでも起こる普通の経路なので、
  毎回の警告にはしない）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from typing import Any

from pyVmomi import vim, vmodl

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.inventory import InventoryObjectData
from vcenter_event_assistant.collectors.inventory_config import (
    PropertyRow,
    read_overview,
)
from vcenter_event_assistant.collectors.property_specs import property_spec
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
    "overallStatus",
)
DATASTORE_STATE_PATHS: tuple[str, ...] = ("name", "overallStatus")
ENTITY_STATE_PATHS: dict[Any, tuple[str, ...]] = {
    vim.VirtualMachine: VM_STATE_PATHS,
    vim.HostSystem: HOST_STATE_PATHS,
    vim.Datastore: DATASTORE_STATE_PATHS,
}
# センサーは別の要求で読む（道具と共有する）。
HOST_SENSOR_PATHS: tuple[str, ...] = ("runtime.healthSystemRuntime",)
# 要素として記録するセンサーの種類（pyVmomi の vim.host.NumericSensorInfo.SensorType）。
# ほかの種類（ソフトウェアの部品の版など、ハードウェアではないもの）は要素にせず、件数だけを残す。
SENSOR_TYPES = frozenset(str(value) for value in vim.host.NumericSensorInfo.SensorType.values)

_CONNECTION = "runtime.connectionState"
_TEMPLATE = "summary.config.template"
_POWER = "runtime.powerState"
_TOOLS_RUNNING = "guest.toolsRunningStatus"
_TOOLS_VERSION = "guest.toolsVersionStatus2"
_HEARTBEAT = "guestHeartbeatStatus"
_SNAPSHOT = "snapshot"
_BOOT = "runtime.bootTime"
_MAINTENANCE = "runtime.inMaintenanceMode"
_OVERALL = "overallStatus"
_HEALTH = "runtime.healthSystemRuntime"

VM_KEYS = ("vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots")
_STATE_TYPES = frozenset({"VirtualMachine", "HostSystem", "Datastore"})
HOST_SENSOR_KEYS = ("host.sensors", "host.sensor", "host.hardware_status")
HOST_CARRIED_KEYS = (
    "host.boot",
    "host.maintenance",
    "host.overall_status",
    *HOST_SENSOR_KEYS,
)
DATASTORE_KEYS = ("datastore.overall_status",)
# センサーの名前・種類・ID の文字数の上限。要素（512 文字）と値（1,024 バイト）に収め、
# 要約（状態が今の値から消える）に入らないようにする（計画書 3.7）。
MAX_SENSOR_NAME_LENGTH = 200
# 1 台のホスト・1 つのキーで記録する要素の数の上限。超えた分は記録せず警告を残す。
MAX_ELEMENTS_PER_KEY = 1000
# センサーの要求の 1 ページのホストの数（応答の大きさとページの間の打ち切りの細かさ）。
SENSOR_PAGE_SIZE = 20
_PC = vmodl.query.PropertyCollector
NOT_REPORTED = "not_reported"
POWERED_OFF = "powered_off"
# スナップショットの木をたどる深さの上限（循環の防御。計画書 3.1）。
MAX_SNAPSHOT_DEPTH = 64


logger = logging.getLogger(__name__)
# C0 の制御文字と DEL。PostgreSQL の文字列は NUL を持てず、保存のトランザクションごと失敗する。
_CONTROL = re.compile("[\x00-\x1f\x7f]")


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

    # センサーは別の要求で読み、読めたホストだけ merge_health_rows が値に置き換える。
    entity.carry_over.update(HOST_SENSOR_KEYS)
    overall = row.get(_OVERALL)
    if overall is None:
        entity.carry_over.add("host.overall_status")
    else:
        entity.values["host.overall_status", ""] = {"status": str(overall)}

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


def _normalize_datastore(row: PropertyRow) -> ObservedEntity:
    entity = ObservedEntity("Datastore", row.get("name"))
    overall = row.get(_OVERALL)
    if overall is None:
        entity.carry_over.add("datastore.overall_status")
    else:
        entity.values["datastore.overall_status", ""] = {"status": str(overall)}
    return entity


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
        elif kind == "Datastore":
            entity = _normalize_datastore(row)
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
        if obj.entity_type == "Datastore":
            # データストアは overallStatus だけ。数えず、警告にも出さない（行を消さないだけ）。
            observation.entities[moid] = ObservedEntity(
                "Datastore", obj.name, carry_over=set(DATASTORE_KEYS)
            )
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
    content: Any, *, share_deadline: float, deadline: float, sensors: bool = False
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
    if sensors:
        _read_and_merge_health(content, observation, deadline=share_deadline)
        # 変化の幅（observed_at）が、センサーを読み終えた時刻まで含むようにする。
        observation.observed_at = utcnow()
    return observation


def _read_and_merge_health(
    content: Any, observation: EntityStateObservation, *, deadline: float
) -> None:
    """センサーを別の要求で読み、観測に合わせる。失敗しても観測は成功のまま（持ち越し）。"""
    try:
        rows, complete = read_health_rows(content, deadline=deadline)
    except Exception as exc:
        observation.warnings.append(
            # pyVmomi の例外の型の名前は vim.fault.NoPermission の形なので、最後の部分だけを出す。
            f"ホストのセンサーを読めませんでした（{type(exc).__name__.rsplit('.', 1)[-1]}）。"
            "前回の値を引き継ぎました。"
        )
        return
    merge_health_rows(observation, rows, complete=complete)


def read_health_rows(content: Any, *, deadline: float) -> tuple[list[PropertyRow], bool]:
    """全ホストの ``runtime.healthSystemRuntime`` を、``SENSOR_PAGE_SIZE`` 台ずつのページで読む。

    ページの前に ``deadline``（状態の取り分）を見て、過ぎていたら読み終えたページまでの行と
    ``False`` を返す（残りのホストは呼び出し元が持ち越す）。
    """
    rows: list[PropertyRow] = []
    if monotonic() >= deadline:
        return rows, False
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True)
    collector = content.propertyCollector
    token = None
    try:
        spec = _PC.FilterSpec(
            objectSet=[
                _PC.ObjectSpec(
                    obj=view,
                    skip=True,
                    selectSet=[
                        _PC.TraversalSpec(type=vim.view.ContainerView, path="view", skip=False)
                    ],
                )
            ],
            propSet=[property_spec(vim.HostSystem, HOST_SENSOR_PATHS)],
        )
        page = collector.RetrievePropertiesEx(
            specSet=[spec], options=_PC.RetrieveOptions(maxObjects=SENSOR_PAGE_SIZE)
        )
        while page is not None:
            token = page.token
            rows.extend(
                PropertyRow(
                    item.obj,
                    {prop.name: prop.val for prop in item.propSet},
                    {prop.path for prop in item.missingSet},
                )
                for item in page.objects
            )
            if not token:
                break
            if monotonic() >= deadline:
                with suppress(Exception):
                    collector.CancelRetrievePropertiesEx(token)
                return rows, False
            page = collector.ContinueRetrievePropertiesEx(token)
        token = None
    except BaseException:
        if token:
            with suppress(Exception):
                collector.CancelRetrievePropertiesEx(token)
        raise
    finally:
        with suppress(Exception):
            view.Destroy()
    return rows, True


@dataclass
class HealthReading:
    """1 台のホストの healthSystemRuntime を正規化した結果。

    ``sensors``・``hardware`` は要素ごとの値。None は「情報が無い」（runtime が無い・0 件）で、
    呼び出し元はそのキーの要素を持ち越す（一時的な 0 件で行を消さない）。
    """

    sensors: dict[str, StateValue] | None
    hardware: dict[str, StateValue] | None
    summary: StateValue
    duplicates: int = 0
    dropped: int = 0


def _cut(value: Any) -> str | None:
    """制御文字（C0 と DEL）を除いてから、``MAX_SENSOR_NAME_LENGTH`` 文字で切る。"""
    if value is None:
        return None
    return _CONTROL.sub("", str(value))[:MAX_SENSOR_NAME_LENGTH]


def _status_key(description: Any) -> str | None:
    """ElementDescription の key を小文字にする（ラベルは言語で変わるので保存しない）。"""
    key = getattr(description, "key", None) if description is not None else None
    text = _cut(key)
    return text.lower() if text is not None else None


def _sort_text(value: Any) -> tuple[bool, str]:
    return (value is not None, str(value) if value is not None else "")


def _unique(
    items: list[tuple[str, tuple[Any, ...], StateValue]],
) -> tuple[dict[str, StateValue], int, int]:
    """要素の名前と並べ替えの鍵で並べてから、重複に ``#2``・``#3`` を付け、上限を超えた分を捨てる。

    応答の順は観測ごとに変わりうるので、並べてから番号を付ける（番号と上限で残る要素が、
    応答の順で入れ替わらないようにする）。鍵がすべて同じ要素は、比べる値も同じなので入れ替わっても
    変化の行はできない。
    """
    result: dict[str, StateValue] = {}
    seen: dict[str, int] = {}
    duplicates = dropped = 0
    for base, _, value in sorted(items, key=lambda item: (item[0], item[1])):
        if len(result) >= MAX_ELEMENTS_PER_KEY:
            dropped += 1
            continue
        count = seen.get(base, 0) + 1
        element = base if count == 1 else f"{base}#{count}"
        while element in result:
            count += 1
            element = f"{base}#{count}"
        seen[base] = count
        duplicates += element != base
        result[element] = value
    return result, duplicates, dropped


def _empty_reading() -> HealthReading:
    return HealthReading(
        None,
        None,
        {
            "available": False,
            "runtime": False,
            "numeric_sensors": None,
            "hardware_elements": None,
            "dropped": 0,
            "unlisted_types": 0,
        },
    )


def normalize_health_runtime(runtime: Any) -> HealthReading:
    """``vim.host.HealthStatusSystem.Runtime`` を、センサーとハードウェアの要素の値にする。

    センサーの要素は ``id:{id}``（ESXi が ID を返すとき）か ``{sensorType}/{name}``。値には状態
    （``healthState.key`` を小文字）と、生の読み値（``currentReading`` と ``unitModifier``）を入れる。
    ``timeStamp``（毎回変わる）と ``fru``（シリアル番号を持つ）とラベルは入れない。
    ハードウェアの要素は ``{memory|cpu|storage}/{name}``。``operationalInfo`` は入れない。
    """
    if runtime is None:
        return _empty_reading()
    system = getattr(runtime, "systemHealthInfo", None)
    numeric = (
        list(getattr(system, "numericSensorInfo", None) or ()) if system is not None else None
    )
    sensor_items: list[tuple[str, tuple[Any, ...], StateValue]] = []
    unlisted = 0
    for info in numeric or ():
        kind = _cut(getattr(info, "sensorType", None)) or ""
        if kind not in SENSOR_TYPES:
            unlisted += 1
            continue
        name = _cut(getattr(info, "name", None)) or ""
        sensor_id = _cut(getattr(info, "id", None))
        base = f"id:{sensor_id}" if sensor_id else f"{kind}/{name}"
        reading = getattr(info, "currentReading", None)
        modifier = getattr(info, "unitModifier", None)
        value: StateValue = {
            "name": name,
            "type": kind,
            "health": _status_key(getattr(info, "healthState", None)),
            "reading": int(reading) if reading is not None else None,
            "unit_modifier": int(modifier) if modifier is not None else None,
            "base_units": _cut(getattr(info, "baseUnits", None)),
            "rate_units": _cut(getattr(info, "rateUnits", None)),
        }
        order = (
            _sort_text(_cut(getattr(info, "sensorNumber", None))),
            _sort_text(value["base_units"]),
            _sort_text(value["rate_units"]),
            _sort_text(value["unit_modifier"]),
            _sort_text(value["health"]),
        )
        sensor_items.append((base, order, value))
    hardware_info = getattr(runtime, "hardwareStatusInfo", None)
    hardware_items: list[tuple[str, tuple[Any, ...], StateValue]] = []
    if hardware_info is not None:
        for category, attr in (
            ("memory", "memoryStatusInfo"),
            ("cpu", "cpuStatusInfo"),
            ("storage", "storageStatusInfo"),
        ):
            for info in getattr(hardware_info, attr, None) or ():
                name = _cut(getattr(info, "name", None)) or ""
                status = _status_key(getattr(info, "status", None))
                hardware_items.append(
                    (
                        f"{category}/{name}",
                        (_sort_text(status),),
                        {"category": category, "name": name, "status": status},
                    )
                )
    sensors, sensor_dups, sensor_dropped = _unique(sensor_items)
    hardware, hardware_dups, hardware_dropped = _unique(hardware_items)
    dropped = sensor_dropped + hardware_dropped
    return HealthReading(
        sensors or None,
        hardware or None,
        {
            "available": bool(sensors or hardware),
            "runtime": True,
            "numeric_sensors": len(numeric) if numeric is not None else None,
            "hardware_elements": len(hardware_items) if hardware_info is not None else None,
            "dropped": dropped,
            "unlisted_types": unlisted,
        },
        duplicates=sensor_dups + hardware_dups,
        dropped=dropped,
    )


def merge_health_rows(
    observation: EntityStateObservation, rows: Iterable[PropertyRow], *, complete: bool
) -> None:
    """読んだ healthSystemRuntime を、接続中のホストの観測に合わせる。

    接続中のホストはセンサーのキーを持ち越しで始まる（``_normalize_host``）。読めたホストだけ、
    持ち越しを外して値にする。missingSet（権限など）は持ち越しのまま。情報が無い要素のキーは
    持ち越す（一時的な 0 件で行と removed を作らない）。応答に無かった接続中のホストは持ち越し、
    件数を警告に残す。
    """
    pending = {
        moid
        for moid, entity in observation.entities.items()
        if entity.entity_type == "HostSystem"
        and "host.sensors" in entity.carry_over
        and entity.values.get(("host.connection", ""), {}).get("connection_state") == "connected"
    }
    duplicates = dropped = dropped_hosts = 0
    for row in rows:
        moid = row.ref._moId
        if moid not in pending:
            continue
        pending.discard(moid)
        if _HEALTH in row.missing:
            continue
        entity = observation.entities[moid]
        health = normalize_health_runtime(row.props.get(_HEALTH))
        entity.carry_over.discard("host.sensors")
        entity.values["host.sensors", ""] = health.summary
        for key, values in (
            ("host.sensor", health.sensors),
            ("host.hardware_status", health.hardware),
        ):
            if values is None:
                continue
            entity.carry_over.discard(key)
            entity.values.update(((key, element), value) for element, value in values.items())
        duplicates += health.duplicates
        dropped += health.dropped
        dropped_hosts += health.dropped > 0
    if pending:
        observation.warnings.append(
            f"センサーの応答に無かったホストが {len(pending)} 台あり、前回の値を引き継ぎました。"
            if complete
            else f"センサーの読み取りが取り分の時間を超えたため、{len(pending)} 台のホストは"
            "前回の値を引き継ぎました。"
        )
    if duplicates:
        # 同じ名前のセンサーは実機でも普通にある（番号で区別できる）ので、警告にせずログだけにする。
        logger.info("host sensors numbered duplicates=%d", duplicates)
    if dropped:
        observation.warnings.append(
            f"{dropped_hosts} 台のホストで要素の数が上限（{MAX_ELEMENTS_PER_KEY}）を超え、"
            f"{dropped} 件を記録しませんでした。"
        )
