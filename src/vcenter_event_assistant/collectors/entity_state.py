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
- ``runtime.healthSystemRuntime`` は重い（ホストごとに数百のセンサー）ので、基本の観測とは別の
  追加の読み取り（``HostSensorRead``）にする。基本の観測を先に渡し、センサーは構成の後に、
  ホストを明示した小さい要求に分けて読む。上限の時間を超えたら残りのホストを持ち越し、失敗しても
  観測は成功のまま（警告に残す）。読む順は前回読めた時刻の古いホストから（読み切れないホストが
  毎回同じにならない）。
- 接続中のホストは、追加の読み取りのキーを持ち越しで始め、読めたホストだけ ``apply_host_read`` で
  値に置き換える。センサーの情報が無い（runtime が無い・0 件・列挙値に無い種類だけ）ときは要素の
  キーを持ち越し、要約の ``host.sensors`` に情報が無いことを記録する（物理マシンでも起こる普通の
  経路なので、毎回の警告にはしない）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Any, Protocol, TypeGuard

from pyVmomi import vim, vmodl

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.inventory import InventoryObjectData
from vcenter_event_assistant.collectors.inventory_config import (
    PropertyRow,
    read_overview,
)
from vcenter_event_assistant.collectors.property_specs import property_spec
from vcenter_event_assistant.services.entity_state import (
    VCENTER_ENTITY_TYPE,
    VCENTER_KEYS,
    VCENTER_MOID,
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
# ハードウェアでないと分かっているセンサーの種類（前後の空白を除き、小文字にして比べる）。
# これに当たるセンサーは要素にせず、件数（non_hardware_sensors）だけを残す。ほかの種類は、
# pyVmomi の列挙値（vim.host.NumericSensorInfo.SensorType）に無いもの（vcsim の system・
# Processors など）も記録する。実機の道具（--sensors）の出力を見て足す。
NON_HARDWARE_SENSOR_TYPES = frozenset({"software components"})
# 時刻の読み取りの前段（NTP の設定と、時刻を問い合わせる窓口）。ホストを明示した要求で読む。
HOST_TIME_PATHS: tuple[str, ...] = (
    "configManager.dateTimeSystem",
    "config.dateTimeInfo",
    "config.service",
)
# 証明書の読み取りの前段（ホストごとの証明書の窓口）と後段（窓口の certificateInfo。Certificate.Manage）。
HOST_CERTIFICATE_PATHS: tuple[str, ...] = ("configManager.certificateManager",)
CERTIFICATE_INFO_PATHS: tuple[str, ...] = ("certificateInfo",)
# 記録するライセンスの割り当ての上限（1 vCenter のホストは最大 2,500 台。クラスタと vCenter を含めた余裕）。
MAX_LICENSE_ASSIGNMENTS = 5000
# 記録する NTP サーバーの数の上限（件数は上限を超えても数える）。名前は _cut で 200 文字まで。
MAX_NTP_SERVERS = 16
# 1 台の時刻の問い合わせにこの秒数を超えてかかったホストは、次の回は後に回す（ほかのホストを待たせない）。
SLOW_HOST_SECONDS = 5.0
# 基準（vCenter の時刻）からこの秒数がたったら、同じページの中でも読み直す（手元の単調時計と
# vCenter の時計の進み方の差を積み上げない）。
REFERENCE_MAX_AGE_SECONDS = 10.0
# 丸め（小数 2 桁）の半分。差がしきい値からこの幅の内なら、表示としきい値の判定が食い違うので決めない。
_ROUNDING_BAND_SECONDS = 0.005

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
# Issue #565: ホストと vCenter の時刻の差、NTP の設定（計画書 3.8）。
HOST_TIME_KEYS = ("host.time", "host.ntp")
# Issue #565 の 2 つ目: ホストの証明書の期限（計画書 3.9）。
HOST_CERTIFICATE_KEYS = ("host.certificate",)
# 追加の読み取り（HostStateRead）が値にするキー。基本の観測は接続中のホストでも持ち越しにしておく。
HOST_EXTRA_KEYS = (*HOST_TIME_KEYS, *HOST_SENSOR_KEYS, *HOST_CERTIFICATE_KEYS)
HOST_CARRIED_KEYS = (
    "host.boot",
    "host.maintenance",
    "host.overall_status",
    *HOST_EXTRA_KEYS,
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

    # センサーなどは追加の読み取りで読み、読めたホストだけ apply_host_read が値に置き換える。
    entity.carry_over.update(HOST_EXTRA_KEYS)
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
    # vCenter 単位の対象（Issue #565 の 2 つ目）。キーは vCenter の読み取り（VCenterRead）が値にする。
    observation.entities[VCENTER_MOID] = ObservedEntity(
        VCENTER_ENTITY_TYPE, None, carry_over=set(VCENTER_KEYS)
    )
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
    content: Any, *, share_deadline: float, deadline: float
) -> EntityStateObservation:
    """VM・ホスト・データストアの状態（基本の観測）を 1 つの要求で読み、正規化して返す。

    ``share_deadline``（締め切りの取り分）は、ページの間の打ち切りにだけ使う。打ち切った回は途中
    までの観測なので ``EntityStateReadTimeout`` にする。読み終えた結果は、取り分を超えていても
    ``deadline``（全体の締め切り）の内なら返し、かかった秒数を警告に残す。``deadline`` を過ぎて
    いたら ``EntityStateReadTimeout`` にする。取り分は読み取りの途中では効かない（1 ページの応答
    を待つ間は打ち切れない）ので、構成に使える時間は状態の読み取りにかかった分だけ減る。

    センサーなどのホストごとの追加の読み取り（``HostStateRead``）は、ここでは読まない。呼び出し元が
    基本の観測を先に渡してから、構成の後に読む。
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


def is_non_hardware_sensor_type(kind: Any) -> bool:
    """除外リスト（``NON_HARDWARE_SENSOR_TYPES``）に当たる種類か。道具と共有する。"""
    return kind is not None and str(kind).strip().lower() in NON_HARDWARE_SENSOR_TYPES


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
            "non_hardware_sensors": 0,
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
    non_hardware = 0
    for info in numeric or ():
        # 種類の文字列は、列挙値に無いものも、制御文字を除いて切ったうえでそのまま保存する。
        kind = _cut(getattr(info, "sensorType", None)) or ""
        if is_non_hardware_sensor_type(kind):
            non_hardware += 1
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
            "non_hardware_sensors": non_hardware,
        },
        duplicates=sensor_dups + hardware_dups,
        dropped=dropped,
    )


# --- 追加の読み取り（ホストごと。Issue #561 のセンサー、Issue #565 の時刻・証明書・ライセンス） -----


@dataclass(frozen=True)
class HostPatch:
    """1 台のホストの追加の読み取りの結果。

    ``keys`` は値にするキー（基本の観測の持ち越しから外す）。要素を持つキーは、``values`` に要素が
    無ければ要素が 1 つも無いものとして行を消す。値にしないキーは持ち越しのまま残る。
    """

    keys: frozenset[str]
    values: Mapping[tuple[str, str], StateValue]


@dataclass(frozen=True)
class HostReadOutcome:
    """追加の読み取りの結果。読み取りのスレッドが作り、保存の側が基本の観測に合わせる。

    基本の観測は公開した後なので、スレッドは観測を書き換えず、この値だけを返す。
    """

    patches: Mapping[str, HostPatch]
    warnings: tuple[str, ...]
    finished_at: datetime
    # ログの件数（読もうとしたホスト、値にしたホスト、要素の数）。
    hosts: int
    elements: int
    # 読もうとして失敗したホスト（1 台ずつの読み直しでも失敗した）。次の回は後に回す。
    failed: tuple[str, ...] = ()
    # 読めたが遅かったホスト（時刻の問い合わせ。Issue #565）。値は使い、次の回は失敗と同じく後に回す。
    deferred: tuple[str, ...] = ()


class HostStateRead(Protocol):
    """基本の観測（VM・ホスト・データストアの状態）の後に、接続中のホストごとに読む追加の読み取り。

    - ``keys`` は基本の観測が接続中のホストで持ち越しにしておくキー（``_normalize_host``）。
      読めたホストだけ、``apply_host_read`` が持ち越しから外して値にする。
    - ``read`` は読み取りのスレッドで、構成の後に呼ぶ。``hosts`` は基本の観測で接続中だった
      ホストの moid。``deadline``（``monotonic`` の時刻）を過ぎたら、読み終えた分までを返す。
      失敗は例外にせず、警告にして返す（観測は成功のまま、読めなかったキーは持ち越す）。
    - ホストごとに読むもの（Issue #565 のホストの時刻など）は、同じ形のクラスを足して、そのキーを
      ``HOST_EXTRA_KEYS`` に加える。
    - ``forget_key`` は、前回失敗したホストの記憶を消してよい印のキー。そのキーが ``HostPatch.keys``
      にあるホストだけを忘れる（None なら、patch のあるホストを忘れる）。時刻は NTP だけ読めた回が
      あるので ``host.time``。
    """

    name: str
    label: str
    keys: tuple[str, ...]
    forget_key: str | None

    def read(self, content: Any, hosts: Sequence[str], *, deadline: float) -> HostReadOutcome: ...


def _is_connected(entity: ObservedEntity) -> bool:
    state = entity.values.get(("host.connection", ""))
    return entity.entity_type == "HostSystem" and (state or {}).get(
        "connection_state"
    ) == "connected"


def connected_hosts(observation: EntityStateObservation, keys: Iterable[str]) -> list[str]:
    """``keys`` を持ち越しにしている接続中のホストの moid（追加の読み取りの対象）。"""
    wanted = set(keys)
    return sorted(
        moid
        for moid, entity in observation.entities.items()
        if _is_connected(entity) and wanted <= entity.carry_over
    )


def apply_host_read(observation: EntityStateObservation, outcome: HostReadOutcome) -> None:
    """追加の読み取りの結果を、基本の観測に合わせる（保存の側で呼ぶ）。

    先にすべてのホストを確かめてから書き換える（途中で失敗して半分だけ合わせた観測を残さない）。
    基本の観測で接続中でなかったホストや、キーを持ち越していないホストは飛ばす。
    """
    planned: list[tuple[ObservedEntity, HostPatch]] = []
    for moid, patch in outcome.patches.items():
        entity = observation.entities.get(moid)
        if entity is None or not _is_connected(entity) or not patch.keys <= entity.carry_over:
            continue
        stray = {key for key, _ in patch.values} - patch.keys
        if stray:
            raise ValueError(f"値にしないキーに値があります: {sorted(stray)}")
        planned.append((entity, patch))
    for entity, patch in planned:
        entity.carry_over.difference_update(patch.keys)
        entity.values.update(patch.values)
    observation.warnings.extend(outcome.warnings)
    if planned:
        # 変化の幅（observed_at）が、追加の読み取りを終えた時刻まで含むようにする。
        observation.observed_at = max(observation.observed_at, outcome.finished_at)


# 1 台ずつの読み直しで、続けてこの台数が失敗したら、接続そのものの失敗とみなして打ち切る。
HOST_READ_MAX_CONSECUTIVE_FAILURES = 3


@dataclass
class HostPagesResult:
    """``read_host_pages`` の結果。"""

    # 上限の時間で打ち切らず、最後のホストまで試したか。
    complete: bool = True
    # 1 台ずつ読み直しても失敗したホストと、その例外（並びの順）。
    failed: dict[str, BaseException] = field(default_factory=dict)
    # 続けて失敗したため打ち切ったときの例外（残りのホストは試していない）。
    error: BaseException | None = None


def read_host_pages(
    content: Any,
    hosts: Sequence[str],
    paths: tuple[str, ...],
    *,
    deadline: float,
    on_page: Callable[[list[PropertyRow]], None],
    page_size: int = SENSOR_PAGE_SIZE,
    on_request: Callable[[list[str]], None] | None = None,
    on_failure: Callable[[str], None] | None = None,
) -> HostPagesResult:
    """``hosts`` の ``paths`` を、``SENSOR_PAGE_SIZE`` 台ずつの要求で並びの順に読む。

    ページごとに ``on_page`` を呼び、pyVmomi の値を持ち続けない。要求の前とページの間で
    ``deadline`` を見て、過ぎていたら ``complete = False`` で返す（残りのホストは呼び出し元が持ち越す）。
    関係の読み取りの後に消えたホストは、要求ごと ``ManagedObjectNotFound`` になるので、
    そのホストを外して同じ要求をやり直す（応答に無かったホストと同じく持ち越す）。

    ほかの例外になった要求は、1 台ずつ読み直して失敗したホストを絞り込み（``failed``）、次の要求へ
    進む（1 台の異常で、ほかのホストを読めなくしない）。1 台ずつの読み直しが続けて
    ``HOST_READ_MAX_CONSECUTIVE_FAILURES`` 台失敗したら、接続そのものの失敗とみなして打ち切る
    （``error``。すべての要求が同じ失敗になるときに、読み直しで時間を使い切らない）。
    要求の失敗の時点で上限を過ぎていて 1 台ずつ読み直せなかったホストも、その要求の例外で
    ``failed`` に入れる（試したホストとして次の回は後に回し、毎回同じ要求で止まらないようにする）。
    ``page_size`` を 1 にすると、1 台ずつ読む（前回失敗したホストを、ほかのホストと混ぜずに読む）。
    ``on_request`` は要求を送る前に、その要求のホストを受け取る（時間切れのときに、返らなかった
    要求のホストを呼び出し元が知るため。Issue #562 の PR E2a）。
    """
    collector = content.propertyCollector
    result = HostPagesResult()
    consecutive = 0
    for start in range(0, len(hosts), page_size):
        chunk = list(hosts[start : start + page_size])
        if monotonic() >= deadline:
            result.complete = False
            return result
        try:
            if on_request is not None:
                on_request(chunk)
            if not _read_host_chunk(collector, chunk, paths, deadline=deadline, on_page=on_page):
                result.complete = False
                return result
            consecutive = 0
            continue
        except Exception as exc:
            chunk_error = exc
            if len(chunk) == 1:
                logger.info("host read failed hosts=1 error=%s", _fault_name(exc))
                singles: list[tuple[str, BaseException | None]] = [(chunk[0], exc)]
            else:
                logger.info(
                    "host read failed hosts=%d error=%s; reading one by one",
                    len(chunk),
                    _fault_name(exc),
                )
                singles = [(moid, None) for moid in chunk]
        for index, (moid, known) in enumerate(singles):
            error = known
            if error is None:
                if monotonic() >= deadline:
                    # 読み直せなかった残りも、失敗した要求で試したホストとして返す。
                    for rest, _ in singles[index:]:
                        result.failed[rest] = chunk_error
                        if on_failure is not None:
                            on_failure(rest)
                    result.complete = False
                    return result
                try:
                    if on_request is not None:
                        on_request([moid])
                    if not _read_host_chunk(
                        collector, [moid], paths, deadline=deadline, on_page=on_page
                    ):
                        result.complete = False
                        return result
                except Exception as exc:
                    error = exc
            if error is None:
                consecutive = 0
                continue
            result.failed[moid] = error
            if on_failure is not None:
                on_failure(moid)
            consecutive += 1
            if consecutive >= HOST_READ_MAX_CONSECUTIVE_FAILURES:
                result.complete = False
                result.error = error
                return result
    return result


def _host_spec(moids: list[str], paths: tuple[str, ...], kind: Any = vim.HostSystem) -> Any:
    """moid を明示した ``kind`` の管理対象の ``paths`` を読む FilterSpec（pathSet は list）。"""
    return _PC.FilterSpec(
        objectSet=[_PC.ObjectSpec(obj=kind(moid), skip=False) for moid in moids],
        propSet=[property_spec(kind, paths)],
    )


def _read_host_chunk(
    collector: Any,
    moids: list[str],
    paths: tuple[str, ...],
    *,
    deadline: float,
    on_page: Callable[[list[PropertyRow]], None],
    kind: Any = vim.HostSystem,
    max_objects: int = SENSOR_PAGE_SIZE,
) -> bool:
    options = _PC.RetrieveOptions(maxObjects=max_objects)
    while True:
        if not moids:
            return True
        try:
            page = collector.RetrievePropertiesEx(
                specSet=[_host_spec(moids, paths, kind)], options=options
            )
            break
        except vmodl.fault.ManagedObjectNotFound as exc:
            gone = getattr(getattr(exc, "obj", None), "_moId", None)
            if gone not in moids:
                raise
            moids = [moid for moid in moids if moid != gone]
    token = None
    try:
        while page is not None:
            token = page.token
            on_page(
                [
                    PropertyRow(
                        item.obj,
                        {prop.name: prop.val for prop in item.propSet},
                        {prop.path for prop in item.missingSet},
                    )
                    for item in page.objects
                ]
            )
            if not token:
                break
            if monotonic() >= deadline:
                with suppress(Exception):
                    collector.CancelRetrievePropertiesEx(token)
                return False
            page = collector.ContinueRetrievePropertiesEx(token)
        token = None
    except BaseException:
        if token:
            with suppress(Exception):
                collector.CancelRetrievePropertiesEx(token)
        raise
    return True


def _fault_name(exc: BaseException) -> str:
    # pyVmomi の例外の型の名前は vim.fault.NoPermission の形なので、最後の部分だけを出す。
    return type(exc).__name__.rsplit(".", 1)[-1]


def health_patch(health: HealthReading) -> HostPatch:
    """正規化したセンサーを、1 台のホストの値にする。情報が無い要素のキーは持ち越す。"""
    keys = {"host.sensors"}
    values: dict[tuple[str, str], StateValue] = {("host.sensors", ""): health.summary}
    for key, elements in (("host.sensor", health.sensors), ("host.hardware_status", health.hardware)):
        if elements is None:
            continue
        keys.add(key)
        values.update(((key, element), value) for element, value in elements.items())
    return HostPatch(frozenset(keys), values)


class SensorPages:
    """センサーのページを 1 つずつ正規化して、ホストの値にためる（pyVmomi の値は持ち続けない）。"""

    def __init__(self, hosts: Sequence[str]) -> None:
        self.hosts = list(hosts)
        self.responded: set[str] = set()
        self.patches: dict[str, HostPatch] = {}
        self.duplicates = self.dropped = self.dropped_hosts = self.failed = 0

    def add(self, rows: Iterable[PropertyRow]) -> None:
        for row in rows:
            moid = row.ref._moId
            self.responded.add(moid)
            # missingSet（権限など）は持ち越す。
            if _HEALTH in row.missing:
                continue
            try:
                health = normalize_health_runtime(row.props.get(_HEALTH))
            except Exception:
                logger.warning("host sensors normalization failed", exc_info=True)
                self.failed += 1
                continue
            self.patches[moid] = health_patch(health)
            self.duplicates += health.duplicates
            self.dropped += health.dropped
            self.dropped_hosts += health.dropped > 0

    def outcome(
        self,
        *,
        complete: bool,
        error: BaseException | None = None,
        failed: Mapping[str, BaseException] | None = None,
    ) -> HostReadOutcome:
        warnings: list[str] = []
        failed = {moid: exc for moid, exc in (failed or {}).items() if moid not in self.patches}
        pending = len(set(self.hosts) - self.responded - set(failed))
        if error is not None:
            warnings.append(
                f"ホストのセンサーを読めませんでした（{_fault_name(error)}）。"
                f"{pending} 台のホストは前回の値を引き継ぎました。"
            )
        elif pending:
            warnings.append(
                f"センサーの応答に無かったホストが {pending} 台あり、前回の値を引き継ぎました。"
                if complete
                else f"センサーの読み取りが上限の時間を超えたため、{pending} 台のホストは"
                "前回の値を引き継ぎました（次の回はこれらのホストから読みます）。"
            )
        if failed:
            names = "・".join(sorted({_fault_name(exc) for exc in failed.values()}))
            warnings.append(
                f"センサーを読めなかったホストが {len(failed)} 台あり（{names}）、前回の値を引き継ぎました"
                "（次の回は後に回します）。"
            )
        if self.failed:
            warnings.append(
                f"センサーの値を正規化できなかったホストが {self.failed} 台あり、"
                "前回の値を引き継ぎました。"
            )
        if self.dropped:
            warnings.append(
                f"{self.dropped_hosts} 台のホストで要素の数が上限（{MAX_ELEMENTS_PER_KEY}）を超え、"
                f"{self.dropped} 件を記録しませんでした。"
            )
        if self.duplicates:
            # 同じ名前のセンサーは実機でも普通にある（並べて番号で区別する）ので、警告にせずログだけにする。
            logger.info("host sensors numbered duplicates=%d", self.duplicates)
        return HostReadOutcome(
            patches=dict(self.patches),
            warnings=tuple(warnings),
            finished_at=utcnow(),
            hosts=len(self.hosts),
            elements=sum(
                key in ("host.sensor", "host.hardware_status")
                for patch in self.patches.values()
                for key, _ in patch.values
            ),
            failed=tuple(failed),
        )


_NEVER = datetime.min.replace(tzinfo=timezone.utc)

# 前回失敗したホスト（suspect）に残す、上限までの残りの時間の割合。健全なホストは残りの時間の
# 3/4 まで読み、その後の 1/4 以上で suspect を 1 台ずつ読む（健全なホストが上限を使い切る
# 環境でも suspect を読み直し、suspect が多くても健全なホストを飢えさせない）。
HOST_READ_SUSPECT_SHARE = 0.25


@dataclass
class HostSensorRead:
    """ホストのセンサー（``runtime.healthSystemRuntime``）の追加の読み取り。

    ``last_read`` は、ホストごとに前回センサーを読めた時刻（``host.sensors`` の行の
    ``verified_at``）。読んでいないホスト、前回読んだ時刻の古いホストの順に読むので、上限の時間で
    読み切れない回の残りは、次の回の先頭になる（毎回同じホストが残らない。移行は足さない）。
    """

    last_read: Mapping[str, datetime] = field(default_factory=dict)
    # 前回失敗したホスト。健全なホストの要求の後に、1 台ずつ読む。
    suspect: frozenset[str] = frozenset()
    name: str = "sensors"
    label: str = "ホストのセンサー"
    keys: tuple[str, ...] = HOST_SENSOR_KEYS
    forget_key: str | None = None

    def order(self, hosts: Iterable[str]) -> list[str]:
        """読む順。前回読めた時刻の古い順で、前回失敗したホスト（``suspect``）は最後。

        suspect の ``last_read`` には失敗した時刻が混ざっているので、suspect の中でも失敗の古い順に
        回る（また失敗すれば時刻が新しくなり、後ろに回る）。
        """
        return sorted(
            hosts,
            key=lambda moid: (
                moid in self.suspect,
                as_utc(self.last_read.get(moid, _NEVER)),
                moid,
            ),
        )

    def read(self, content: Any, hosts: Sequence[str], *, deadline: float) -> HostReadOutcome:
        """健全なホストを 20 台ずつ読み、その後に suspect を古い順に 1 台ずつ読む。

        suspect があるときは、健全なホストの読み取りを上限までの残りの時間の
        ``1 - HOST_READ_SUSPECT_SHARE`` で止め、残りを suspect に使う。健全なホストを読み切れなかった
        回でも suspect は読む（接続そのものの失敗で打ち切ったときだけ読まない）。
        """
        pages = SensorPages(hosts)
        ordered = self.order(hosts)
        healthy = [moid for moid in ordered if moid not in self.suspect]
        suspects = [moid for moid in ordered if moid in self.suspect]
        healthy_deadline = deadline
        if suspects:
            healthy_deadline = deadline - (deadline - monotonic()) * HOST_READ_SUSPECT_SHARE
        try:
            result = read_host_pages(
                content,
                healthy,
                HOST_SENSOR_PATHS,
                deadline=healthy_deadline,
                on_page=pages.add,
            )
            if suspects and result.error is None:
                healthy_complete = result.complete
                rest = read_host_pages(
                    content,
                    suspects,
                    HOST_SENSOR_PATHS,
                    deadline=deadline,
                    on_page=pages.add,
                    page_size=1,
                )
                result.failed.update(rest.failed)
                result.complete = healthy_complete and rest.complete
                result.error = rest.error
        except Exception as exc:
            return pages.outcome(complete=False, error=exc)
        return pages.outcome(
            complete=result.complete, error=result.error, failed=result.failed
        )


# --- ホストの時刻と NTP（Issue #565、計画書 3.8） ---------------------------------------

_DTS = "configManager.dateTimeSystem"
_DTI = "config.dateTimeInfo"
_SERVICE = "config.service"


def _service(services: Any, key: str) -> Any:
    for item in getattr(services, "service", None) or []:
        if getattr(item, "key", None) == key:
            return item
    return None


def _flag(value: Any) -> bool | None:
    return None if value is None else bool(value)


def normalize_ntp(row: PropertyRow) -> StateValue | None:
    """``host.ntp`` の値。missingSet に入ったパスがあれば None（持ち越す）。

    - ``config.dateTimeInfo`` が応答に無い（vcsim）ときは、サーバーを不明（None）にする。
      サーバーが無い（``[]``）とは区別する。``ntpConfig`` が無いときは ``[]``。
    - サーバーの名前は制御文字を除いて 200 文字で切り、空の名前は数えない。報告の順に
      ``MAX_NTP_SERVERS`` 件まで記録し、件数（``server_count``）は上限を超えても数える。
    - ``ntpd`` のサービスが無いときは、動作と方針を不明（None）にする。
    - PTP（``systemClockProtocol``・``ptpd`` のサービス）を残し、PTP で合わせているホストの
      NTP サーバーが空でも要注意にしない（属性は版によって無いので getattr で読む）。
    """
    if _DTI in row.missing or _SERVICE in row.missing:
        return None
    info = row.props.get(_DTI)
    protocol: str | None = None
    # StateValue の list は不変（list[str] を入れられない）ので、要素の型を広げておく。
    servers: list[Any] | None = None
    count: int | None = None
    if info is not None:
        protocol = _cut(getattr(info, "systemClockProtocol", None)) or None
        ntp = getattr(info, "ntpConfig", None)
        names = [
            name
            for name in (_cut(item) for item in list(getattr(ntp, "server", None) or []))
            if name
        ]
        servers, count = names[:MAX_NTP_SERVERS], len(names)
    services = row.props.get(_SERVICE)
    ntpd = _service(services, "ntpd")
    ptpd = _service(services, "ptpd")
    return {
        "protocol": protocol,
        "servers": servers,
        "server_count": count,
        "running": _flag(getattr(ntpd, "running", None)),
        "policy": _cut(getattr(ntpd, "policy", None)),
        "ptp_running": _flag(getattr(ptpd, "running", None)),
    }


@dataclass(frozen=True)
class ClockReference:
    """vCenter の時刻（``CurrentTime``）と、それを問い合わせた往復の中点の単調時計。"""

    at: datetime
    # 往復の中点（monotonic）と、往復の半分（中点からのずれの最大）。
    mid: float
    half: float


def _round2(value: float) -> float:
    # round(-0.004, 2) は -0.0。0.0 を足すと符号の無い 0.0 になる。
    return round(value, 2) + 0.0


def measure_skew(
    host_now: datetime,
    reference: ClockReference,
    started: float,
    ended: float,
    *,
    threshold: int,
) -> StateValue | None:
    """ホストの時刻と vCenter の時刻の差（正ならホストが進んでいる）。信用できない回は None。

    vCenter の時刻は、基準（``reference``）から手元の単調時計で進めて、ホストの呼び出しの往復の
    中点の時刻を推定する（``reference.at + (中点 - reference.mid)``）。ホストが時刻を読んだのは
    往復のどこかなので、不確かさは「ホストの往復の半分 + 基準の往復の半分」。

    - 差の絶対値がしきい値から不確かさの幅（0.005 秒以上。丸めた表示と判定を食い違わせない）の内に
      ある回は、超えたかを決めない。往復が長くても、差がしきい値から十分遠ければ記録する（往復の
      長さだけで捨てると、しきい値が小さい設定で全ホストが毎回持ち越しになるため）。
    - 数値は小数 2 桁に丸め、``-0.0`` は ``0.0`` にする。
    - 時刻帯の無い時刻は UTC とみなす（``as_utc``）。ほかの時刻帯は UTC に直して比べる。
    超えたか（``exceeds``）は丸める前の差で決める。
    """
    host_mid = (started + ended) / 2
    round_trip = ended - started
    uncertainty = round_trip / 2 + reference.half
    vcenter_at = reference.at + timedelta(seconds=host_mid - reference.mid)
    skew = (as_utc(host_now) - as_utc(vcenter_at)).total_seconds()
    if abs(abs(skew) - threshold) <= max(uncertainty, _ROUNDING_BAND_SECONDS):
        return None
    return {
        "skew_seconds": _round2(skew),
        "round_trip_seconds": _round2(round_trip),
        "uncertainty_seconds": _round2(uncertainty),
        "exceeds": abs(skew) > threshold,
        "threshold_seconds": threshold,
    }


def vcenter_clock(content: Any) -> datetime:
    """vCenter の時刻（``ServiceInstance.CurrentTime``。System.View の権限）。"""
    stub = content.propertyCollector._stub
    return vim.ServiceInstance("ServiceInstance", stub).CurrentTime()


def host_clock(content: Any, dts_moid: str) -> datetime:
    """ホストの時刻（``HostDateTimeSystem.QueryDateTime``。System.Read の権限）。

    vCenter がホストに問い合わせるので、1 台ずつの呼び出しになる（PropertyCollector でまとめられない）。
    """
    stub = content.propertyCollector._stub
    return vim.host.DateTimeSystem(dts_moid, stub).QueryDateTime()


class _TimePages:
    """時刻の読み取りの状態。前段のページごとに NTP を正規化し、そのページのホストの時刻を問い合わせる。

    pyVmomi の値は持ち続けず、時刻の窓口の moid（文字列）だけをページの間で使う。
    """

    def __init__(self, read: HostTimeRead, content: Any, hosts: Sequence[str], deadline: float):
        self.read = read
        self.content = content
        self.hosts = list(hosts)
        self.rank = {moid: index for index, moid in enumerate(read.order(hosts))}
        self.deadline = deadline
        self.responded: set[str] = set()
        self.ntp: dict[str, StateValue] = {}
        self.time: dict[str, StateValue] = {}
        self.attempted: set[str] = set()
        self.no_dts: set[str] = set()
        self.server_skipped: set[str] = set()
        self.server_error: BaseException | None = None
        self.failed: dict[str, BaseException] = {}
        self.deferred: list[str] = []
        self.untrusted = self.ntp_failed = self.naive = 0
        self.consecutive = 0
        self.time_error: BaseException | None = None
        self.timed_out = False

    def add(self, rows: Iterable[PropertyRow]) -> None:
        # 前段の要求が途中で失敗して 1 台ずつ読み直されても、同じホストを 2 回問い合わせない。
        fresh = sorted(
            (row for row in rows if row.ref._moId not in self.responded),
            key=lambda row: self.rank.get(row.ref._moId, len(self.rank)),
        )
        targets: list[tuple[str, str]] = []
        for row in fresh:
            moid = row.ref._moId
            self.responded.add(moid)
            try:
                ntp = normalize_ntp(row)
            except Exception:
                logger.warning("host ntp normalization failed", exc_info=True)
                self.ntp_failed += 1
                ntp = None
            if ntp is not None:
                self.ntp[moid] = ntp
            dts = None if _DTS in row.missing else getattr(row.props.get(_DTS), "_moId", None)
            if dts is None:
                self.no_dts.add(moid)
            else:
                targets.append((moid, str(dts)))
        self._query(targets)

    def _reference(self) -> ClockReference | None:
        started = monotonic()
        try:
            at = self.read.server_clock(self.content)
        except Exception as exc:
            logger.info("vcenter clock failed error=%s", _fault_name(exc))
            self.server_error = exc
            return None
        ended = monotonic()
        return ClockReference(as_utc(at), (started + ended) / 2, (ended - started) / 2)

    def _query(self, targets: list[tuple[str, str]]) -> None:
        if not targets or self.time_error is not None or self.timed_out:
            return
        reference = None if self.server_error is not None else self._reference()
        if reference is None:
            self.server_skipped.update(moid for moid, _ in targets)
            return
        for index, (moid, dts) in enumerate(targets):
            if monotonic() >= self.deadline:
                self.timed_out = True
                return
            if monotonic() - reference.mid >= REFERENCE_MAX_AGE_SECONDS:
                reference = self._reference()
                if reference is None:
                    self.server_skipped.update(rest for rest, _ in targets[index:])
                    return
            self.attempted.add(moid)
            started = monotonic()
            try:
                host_now = self.read.host_clock(self.content, dts)
            except Exception as exc:
                self.failed[moid] = exc
                self.consecutive += 1
                if self.consecutive >= HOST_READ_MAX_CONSECUTIVE_FAILURES:
                    self.time_error = exc
                    return
                continue
            ended = monotonic()
            self.consecutive = 0
            if ended - started > SLOW_HOST_SECONDS:
                self.deferred.append(moid)
            if host_now.tzinfo is None:
                self.naive += 1
            value = measure_skew(
                host_now, reference, started, ended, threshold=self.read.threshold_seconds
            )
            if value is None:
                self.untrusted += 1
            else:
                self.time[moid] = value

    def outcome(self, *, complete: bool, error: BaseException | None) -> HostReadOutcome:
        complete = complete and not self.timed_out
        error = error or self.time_error
        patches: dict[str, HostPatch] = {}
        for moid in self.responded:
            values: dict[tuple[str, str], StateValue] = {}
            if moid in self.ntp:
                values["host.ntp", ""] = self.ntp[moid]
            if moid in self.time:
                values["host.time", ""] = self.time[moid]
            if values:
                patches[moid] = HostPatch(frozenset(key for key, _ in values), values)
        pending = len(
            set(self.hosts)
            - self.attempted
            - self.no_dts
            - self.server_skipped
            - set(self.failed)
        )
        warnings: list[str] = []
        if self.server_error is not None and self.server_skipped:
            warnings.append(
                f"vCenter の時刻を読めなかったため（{_fault_name(self.server_error)}）、"
                f"{len(self.server_skipped)} 台のホストの時刻の差は前回の値を引き継ぎました。"
            )
        if error is not None:
            warnings.append(
                f"ホストの時刻を読めませんでした（{_fault_name(error)}）。"
                f"{pending} 台のホストは前回の値を引き継ぎました。"
            )
        elif pending:
            warnings.append(
                f"時刻の応答に無かったホストが {pending} 台あり、前回の値を引き継ぎました。"
                if complete
                else f"ホストの時刻の読み取りが上限の時間を超えたため、{pending} 台のホストは"
                "前回の値を引き継ぎました（次の回はこれらのホストから読みます）。"
            )
        if self.failed:
            names = "・".join(sorted({_fault_name(exc) for exc in self.failed.values()}))
            warnings.append(
                f"ホストの時刻を読めなかったホストが {len(self.failed)} 台あり（{names}）、"
                "前回の値を引き継ぎました（次の回は後に回します）。"
            )
        if self.no_dts:
            warnings.append(
                f"時刻の窓口（dateTimeSystem）が無いホストが {len(self.no_dts)} 台あり、"
                "時刻の差は前回の値を引き継ぎました。"
            )
        if self.untrusted:
            warnings.append(
                "時刻の差がしきい値に近く、往復の時間による誤差の内にあるため、しきい値を超えたかを"
                f"決められなかったホストが {self.untrusted} 台あり、前回の値を引き継ぎました。"
            )
        if self.ntp_failed:
            warnings.append(
                f"NTP の設定を正規化できなかったホストが {self.ntp_failed} 台あり、"
                "前回の値を引き継ぎました。"
            )
        if self.naive:
            # 実機（vCenter 8.0.3）は UTC の時刻帯つきで返す。時刻帯の無い返り方はログだけにする。
            logger.info("host time without timezone read as UTC hosts=%d", self.naive)
        if self.deferred:
            logger.info("host time slow hosts=%d", len(self.deferred))
        return HostReadOutcome(
            patches=patches,
            warnings=tuple(warnings),
            finished_at=utcnow(),
            hosts=len(self.hosts),
            elements=0,
            failed=tuple(self.failed),
            deferred=tuple(self.deferred),
        )


@dataclass
class HostTimeRead:
    """ホストの時刻の差（``host.time``）と NTP の設定（``host.ntp``）の追加の読み取り。

    1. 前段: ``HOST_TIME_PATHS`` を 20 台ずつの要求で読み（``read_host_pages``）、NTP を正規化する。
    2. 後段: そのページのホストごとに ``QueryDateTime`` を問い合わせ、ページの初めに読んだ vCenter の
       時刻（``CurrentTime``）と比べる（``measure_skew``）。

    読む順はセンサーと同じ（前回 ``host.time`` を読めた時刻の古い順、前回失敗・遅かったホストは最後に
    1 台ずつ）。問い合わせの前ごとに ``deadline`` を見る。1 台の失敗は ``failed`` にして次のホストへ
    進み、続けて 3 台失敗したら打ち切る。1 台の問い合わせが ``SLOW_HOST_SECONDS`` を超えたら
    ``deferred`` にする。問い合わせの途中では止められない（ソケットの時間切れまで待つ）。
    """

    threshold_seconds: int = 30
    last_read: Mapping[str, datetime] = field(default_factory=dict)
    suspect: frozenset[str] = frozenset()
    server_clock: Callable[[Any], datetime] = vcenter_clock
    host_clock: Callable[[Any, str], datetime] = host_clock
    name: str = "time"
    label: str = "ホストの時刻と NTP の設定"
    keys: tuple[str, ...] = HOST_TIME_KEYS
    forget_key: str | None = "host.time"

    def order(self, hosts: Iterable[str]) -> list[str]:
        return sorted(
            hosts,
            key=lambda moid: (
                moid in self.suspect,
                as_utc(self.last_read.get(moid, _NEVER)),
                moid,
            ),
        )

    def read(self, content: Any, hosts: Sequence[str], *, deadline: float) -> HostReadOutcome:
        """健全なホストを 20 台ずつ読み、その後に suspect（前回失敗・遅かったホスト）を 1 台ずつ読む。

        suspect の取り分はセンサーと同じ（``HOST_READ_SUSPECT_SHARE``）。時刻の読み取りは、前段の
        ページを受け取るたびにそのページのホストへ 1 台ずつ問い合わせる（``_TimePages.add``）ので、
        健全なホストの段の期限（前段の要求と、ホストごとの問い合わせの前の確かめの両方）を上限までの
        残りの ``1 - HOST_READ_SUSPECT_SHARE`` にし、残りを suspect に使う。suspect は 1 台の問い合わせが
        遅い・失敗したホストなので、健全なホストに混ぜず、時間を分けて読む。健全なホストを読み切れ
        なかった回でも suspect は読む。打ち切り（続けて 3 台の失敗・前段の接続の失敗）と vCenter の
        時刻の失敗のときは読まない（``result.error``・``_TimePages.time_error``・``server_error``）。
        続けての失敗の数は suspect の段の前に 0 に戻す（健全な段の最後の失敗と suspect の 1 台目の失敗を
        続けて数えて打ち切らない）。
        """
        healthy_deadline = deadline
        ordered = self.order(hosts)
        healthy = [moid for moid in ordered if moid not in self.suspect]
        suspects = [moid for moid in ordered if moid in self.suspect]
        if suspects:
            healthy_deadline = deadline - (deadline - monotonic()) * HOST_READ_SUSPECT_SHARE
        pages = _TimePages(self, content, hosts, healthy_deadline)
        try:
            result = read_host_pages(
                content, healthy, HOST_TIME_PATHS, deadline=healthy_deadline, on_page=pages.add
            )
            if (
                suspects
                and result.error is None
                and pages.time_error is None
                and pages.server_error is None
            ):
                healthy_complete = result.complete and not pages.timed_out
                # 健全なホストの段の「上限超え」は suspect の段の問い合わせを止めない。
                pages.deadline, pages.timed_out = deadline, False
                pages.consecutive = 0
                rest = read_host_pages(
                    content,
                    suspects,
                    HOST_TIME_PATHS,
                    deadline=deadline,
                    on_page=pages.add,
                    page_size=1,
                )
                result.failed.update(rest.failed)
                result.complete = healthy_complete and rest.complete
                result.error = rest.error
            elif suspects and pages.server_error is not None:
                # vCenter の時刻を読めなかった回は、suspect も時刻を問い合わせずに持ち越す。
                pages.server_skipped.update(suspects)
        except Exception as exc:
            return pages.outcome(complete=False, error=exc)
        for moid, exc in result.failed.items():
            pages.failed.setdefault(moid, exc)
        return pages.outcome(complete=result.complete, error=result.error)


def read_time_rows(
    content: Any, hosts: Sequence[str], *, deadline: float, threshold_seconds: int
) -> tuple[HostReadOutcome, float]:
    """道具（``scripts/probe_entity_state.py --time``）用。本体と同じ読み取りで、かかった秒数も返す。"""
    started = monotonic()
    outcome = HostTimeRead(threshold_seconds=threshold_seconds).read(
        content, hosts, deadline=deadline
    )
    return outcome, monotonic() - started


def read_health_rows(
    content: Any, hosts: Sequence[str], *, deadline: float
) -> tuple[list[PropertyRow], bool]:
    """道具（``scripts/probe_entity_state.py``）用。本体と同じ要求で読み、行をすべて返す。"""
    rows: list[PropertyRow] = []
    result = read_host_pages(
        content, list(hosts), HOST_SENSOR_PATHS, deadline=deadline, on_page=rows.extend
    )
    if result.error is not None:
        raise result.error
    return rows, result.complete and not result.failed


# --- ホストの証明書の期限（Issue #565 の 2 つ目、計画書 3.9） ---------------------------------

_CERT_MANAGER = HOST_CERTIFICATE_PATHS[0]
_CERT_INFO = CERTIFICATE_INFO_PATHS[0]


def _utc_or_none(value: Any) -> tuple[datetime | None, bool]:
    """aware の UTC の時刻と、時刻帯が無かったか。datetime でない・範囲外は None。"""
    if not isinstance(value, datetime):
        return None, False
    try:
        return as_utc(value), value.tzinfo is None
    except (OverflowError, ValueError):
        return None, False


def normalize_certificate_info(info: Any) -> tuple[StateValue, bool]:
    """``CertificateInfo`` を ``{not_after, status}`` にする。時刻帯の無い時刻だったかも返す。

    ``subject`` と ``issuer`` はホスト名や組織名を含むので持たない。``notAfter`` が無い・時刻でない
    ときは None（期限の一覧には出さない）。``status`` は vCenter が判定した値（列挙値は ``unknown``・
    ``good``・``expiring``・``expiringShortly``・``expirationImminent``・``expired``）を文字列のまま残す。
    """
    not_after, naive = _utc_or_none(getattr(info, "notAfter", None))
    return {
        "not_after": utc_text(not_after) if not_after is not None else None,
        "status": _cut(getattr(info, "status", None)),
    }, naive


class _CertificatePages:
    """証明書の読み取りの状態。前段（窓口の moid）のページごとに、窓口の ``certificateInfo`` を読む。

    pyVmomi の値は持ち続けず、窓口の moid（文字列）だけをページの間で使う。複数のホストが同じ窓口を
    返したら、どのホストの証明書かを決められないので、どのホストにも割り当てない。
    """

    def __init__(self, content: Any, hosts: Sequence[str], deadline: float) -> None:
        self.collector = content.propertyCollector
        self.hosts = list(hosts)
        self.deadline = deadline
        self.responded: set[str] = set()
        self.manager_of: dict[str, str] = {}
        self.values: dict[str, StateValue] = {}
        self.no_manager: set[str] = set()
        self.missing: set[str] = set()
        self.empty: set[str] = set()
        self.timed_out = False
        self.naive = self.failed_normalize = 0

    def add(self, rows: Iterable[PropertyRow]) -> None:
        owners: dict[str, list[str]] = {}
        for row in rows:
            moid = row.ref._moId
            self.responded.add(moid)
            manager = None if _CERT_MANAGER in row.missing else getattr(
                row.props.get(_CERT_MANAGER), "_moId", None
            )
            if manager is None:
                self.no_manager.add(moid)
                continue
            self.manager_of[moid] = str(manager)
            owners.setdefault(str(manager), []).append(moid)
        if not owners or self.timed_out:
            return
        if monotonic() >= self.deadline:
            self.timed_out = True
            return
        infos: list[PropertyRow] = []
        if not _read_host_chunk(
            self.collector,
            sorted(owners),
            CERTIFICATE_INFO_PATHS,
            deadline=self.deadline,
            on_page=infos.extend,
            kind=vim.host.CertificateManager,
        ):
            self.timed_out = True
        for info_row in infos:
            for moid in owners.get(info_row.ref._moId, ()):
                self._value(moid, info_row)

    def _value(self, moid: str, row: PropertyRow) -> None:
        if _CERT_INFO in row.missing:
            self.missing.add(moid)
            return
        info = row.props.get(_CERT_INFO)
        if info is None:
            self.empty.add(moid)
            return
        try:
            value, naive = normalize_certificate_info(info)
        except Exception:
            logger.warning("host certificate normalization failed", exc_info=True)
            self.failed_normalize += 1
            return
        self.naive += naive
        self.values[moid] = value

    def outcome(
        self,
        *,
        complete: bool,
        error: BaseException | None = None,
        failed: Mapping[str, BaseException] | None = None,
    ) -> HostReadOutcome:
        complete = complete and not self.timed_out
        managers: dict[str, list[str]] = {}
        for moid, manager in self.manager_of.items():
            managers.setdefault(manager, []).append(moid)
        shared = {moid for owners in managers.values() if len(owners) > 1 for moid in owners}
        patches = {
            moid: HostPatch(frozenset(HOST_CERTIFICATE_KEYS), {("host.certificate", ""): value})
            for moid, value in self.values.items()
            if moid not in shared
        }
        failed = {moid: exc for moid, exc in (failed or {}).items() if moid not in patches}
        settled = (
            set(self.values) | self.no_manager | self.missing | self.empty | shared | set(failed)
        )
        pending = len(set(self.hosts) - settled) - self.failed_normalize
        warnings: list[str] = []
        if error is not None:
            warnings.append(
                f"ホストの証明書を読めませんでした（{_fault_name(error)}）。"
                f"{max(pending, 0)} 台のホストは前回の値を引き継ぎました。"
            )
        elif pending > 0:
            warnings.append(
                f"証明書の応答に無かったホストが {pending} 台あり、前回の値を引き継ぎました。"
                if complete
                else f"ホストの証明書の読み取りが上限の時間を超えたため、{pending} 台のホストは"
                "前回の値を引き継ぎました（次の回はこれらのホストから読みます）。"
            )
        if failed:
            names = "・".join(sorted({_fault_name(exc) for exc in failed.values()}))
            warnings.append(
                f"証明書を読めなかったホストが {len(failed)} 台あり（{names}）、前回の値を引き継ぎました"
                "（次の回は後に回します）。"
            )
        if self.missing:
            warnings.append(
                f"証明書（certificateInfo）を読めなかったホストが {len(self.missing)} 台あり、前回の値を"
                "引き継ぎました（読むには Certificate.Manage の権限が要ります）。"
            )
        if self.no_manager:
            warnings.append(
                f"証明書の窓口（certificateManager）を返さなかったホストが {len(self.no_manager)} 台あり、"
                "前回の値を引き継ぎました。"
            )
        if self.empty:
            warnings.append(
                f"証明書の情報を返さなかったホストが {len(self.empty)} 台あり、前回の値を引き継ぎました。"
            )
        if shared:
            warnings.append(
                f"証明書の窓口を複数のホストで共有していたため、{len(shared)} 台のホストの証明書は"
                "前回の値を引き継ぎました。"
            )
        if self.failed_normalize:
            warnings.append(
                f"証明書の値を正規化できなかったホストが {self.failed_normalize} 台あり、"
                "前回の値を引き継ぎました。"
            )
        if self.naive:
            logger.info("host certificate without timezone read as UTC hosts=%d", self.naive)
        return HostReadOutcome(
            patches=patches,
            warnings=tuple(warnings),
            finished_at=utcnow(),
            hosts=len(self.hosts),
            elements=0,
            failed=tuple(failed),
        )


@dataclass
class HostCertificateRead:
    """ホストの証明書の期限（``host.certificate``）の追加の読み取り。

    ``certificateInfo`` は HostSystem ではなく ``vim.host.CertificateManager`` のプロパティなので、
    20 台ずつのページごとに 2 つの要求で読む。

    1. 前段: ``configManager.certificateManager`` を ``read_host_pages`` で読む。
    2. 後段: そのページの窓口の moid を明示した要求で ``certificateInfo`` を読む（Certificate.Manage の
       権限。読み取り専用のロールでは missingSet になる見込み）。

    上限の時間はページの間と後段の前で見る。後段の要求が失敗したら、前段の 1 台ずつの読み直しで
    失敗したホストを絞り込む（``read_host_pages`` の決まり）。読む順と前回失敗したホストの扱いは
    センサーと同じ。
    """

    last_read: Mapping[str, datetime] = field(default_factory=dict)
    suspect: frozenset[str] = frozenset()
    name: str = "certificate"
    label: str = "ホストの証明書"
    keys: tuple[str, ...] = HOST_CERTIFICATE_KEYS
    forget_key: str | None = None

    def order(self, hosts: Iterable[str]) -> list[str]:
        return sorted(
            hosts,
            key=lambda moid: (
                moid in self.suspect,
                as_utc(self.last_read.get(moid, _NEVER)),
                moid,
            ),
        )

    def read(self, content: Any, hosts: Sequence[str], *, deadline: float) -> HostReadOutcome:
        ordered = self.order(hosts)
        healthy = [moid for moid in ordered if moid not in self.suspect]
        suspects = [moid for moid in ordered if moid in self.suspect]
        healthy_deadline = deadline
        if suspects:
            healthy_deadline = deadline - (deadline - monotonic()) * HOST_READ_SUSPECT_SHARE
        pages = _CertificatePages(content, hosts, healthy_deadline)
        try:
            result = read_host_pages(
                content, healthy, HOST_CERTIFICATE_PATHS, deadline=healthy_deadline, on_page=pages.add
            )
            if suspects and result.error is None:
                healthy_complete = result.complete and not pages.timed_out
                pages.deadline, pages.timed_out = deadline, False
                rest = read_host_pages(
                    content,
                    suspects,
                    HOST_CERTIFICATE_PATHS,
                    deadline=deadline,
                    on_page=pages.add,
                    page_size=1,
                )
                result.failed.update(rest.failed)
                result.complete = healthy_complete and rest.complete
                result.error = rest.error
        except Exception as exc:
            return pages.outcome(complete=False, error=exc)
        return pages.outcome(complete=result.complete, error=result.error, failed=result.failed)


# --- vCenter 単位の読み取り: ライセンスと TLS の証明書（Issue #565 の 2 つ目、計画書 3.9） ----------


class VCenterStateRead(Protocol):
    """vCenter ごとに 1 回の追加の読み取り（対象は ``ServiceInstance``）。

    ``HostStateRead`` と同じく、基本の観測と構成の後に読み取りのスレッドで呼び、結果は
    ``HostReadOutcome``（patch は ``VCENTER_MOID`` の 1 つだけ）で返す。``entities`` は関係の観測の
    moid と種類（割り当て先がホストかクラスタかを決めるのに使う）。接続中のホストが 0 台でも読む。
    """

    name: str
    label: str
    keys: tuple[str, ...]
    forget_key: str | None
    scope: str

    def read(
        self, content: Any, entities: Mapping[str, str], *, deadline: float
    ) -> HostReadOutcome: ...


type StateRead = HostStateRead | VCenterStateRead


def is_vcenter_read(read: object) -> TypeGuard[VCenterStateRead]:
    """vCenter 単位の読み取りか（``scope == "vcenter"``）。ほかはホストごとの読み取り。"""
    return getattr(read, "scope", "host") == "vcenter"


_EXPIRATION_KEY = "expirationDate"
# 期限までの残りの時間（読んだ時刻の分からない相対の値なので、期限の時刻にはしない）。
_RELATIVE_EXPIRATION_KEYS = frozenset({"expirationHours", "expirationMinutes"})
_EVALUATION_EDITION = "eval"


def is_evaluation_edition(edition: Any) -> bool:
    """``editionKey`` から評価ライセンスかを決める。"eval" を含めば評価（大文字小文字を無視）。

    vcsim は "eval" をそのまま返すが、実機（vCenter 8.0.3）の期限のある評価ライセンスは、"eval" と一致せず
    "eval" を含む形で返った。一致だけで見ると、実機の評価ライセンスを取りこぼす。
    """
    return _EVALUATION_EDITION in str(edition or "").strip().lower()


def _properties(items: Any) -> list[Any]:
    try:
        return list(items or ())
    except TypeError:
        return []


def license_expiration(property_lists: Iterable[Any]) -> tuple[str, datetime | None]:
    """KeyAnyValue の並び（割り当てとライセンスの ``properties``）から期限を読む。

    - ``expirationDate`` も ``expirationHours``・``expirationMinutes`` も無ければ ``("none", None)``
      （期限の無い永久ライセンス）。
    - 値は datetime ならそのまま、文字列なら ISO 8601 として読む。時刻帯の無い値は UTC とみなす。
      読めない値（ほかの型・範囲外）は ``("unreadable", None)``。
    - 複数あれば最も早い時刻を使う。読めた値が 1 つでもあれば ``date``。
    - ``expirationDate`` が無く ``expirationHours``・``expirationMinutes`` だけがあるときは
      ``("unreadable", None)``（期限はあるが、いつからの時間かが分からない。「期限なし」にしない）。
      実機では 3 つが並んで返るので、``expirationDate`` があればそれを使う。
    """
    found = False
    dates: list[datetime] = []
    for items in property_lists:
        for item in _properties(items):
            key = getattr(item, "key", None)
            if key in _RELATIVE_EXPIRATION_KEYS:
                found = True
                continue
            if key != _EXPIRATION_KEY:
                continue
            found = True
            raw = getattr(item, "value", None)
            if isinstance(raw, str):
                with suppress(ValueError):
                    raw = datetime.fromisoformat(raw.strip())
            value, _ = _utc_or_none(raw)
            if value is not None:
                dates.append(value)
    if dates:
        return "date", min(dates)
    return ("unreadable", None) if found else ("none", None)


@dataclass(frozen=True)
class LicenseReading:
    """割り当ての正規化の結果。``values`` は要素（entityId）ごとの値。"""

    values: dict[str, StateValue]
    summary: StateValue
    # properties のキーの名前（道具が値を出さずに名前だけを出す。保存しない）。
    property_keys: frozenset[str] = frozenset()


def _target(entity_id: str, instance_uuid: str, entity_types: Mapping[str, str]) -> str:
    if instance_uuid and entity_id == instance_uuid:
        return "vcenter"
    kind = entity_types.get(entity_id)
    if kind == "HostSystem":
        return "host"
    if kind == "ClusterComputeResource":
        return "cluster"
    return "other"


def normalize_license_assignments(
    assignments: Iterable[Any],
    *,
    instance_uuid: str,
    entity_types: Mapping[str, str],
) -> LicenseReading:
    """``QueryAssignedLicenses`` の結果を、割り当て先（entityId）ごとの値にする（純粋な関数）。

    残すのはライセンスの名前・``editionKey``・評価版か・割り当て先の種類と表示名・期限だけ。
    ライセンスキー（``licenseKey``）とラベル（``labels``）は読まない。entityId は vCenter の
    ``instanceUuid``（vCenter 自身）か、ホスト・クラスタの moid（vcsim と型の定義で確かめた）。
    entityId が無い割り当ては数えて飛ばす。並べてから重複に ``#2`` を付け、上限で切る。
    """
    items: list[tuple[str, tuple[Any, ...], StateValue]] = []
    keys: set[str] = set()
    skipped = 0
    for assignment in assignments:
        entity_id = _cut(getattr(assignment, "entityId", None))
        if not entity_id:
            skipped += 1
            continue
        info = getattr(assignment, "assignedLicense", None)
        property_lists = (
            _properties(getattr(info, "properties", None)),
            _properties(getattr(assignment, "properties", None)),
        )
        for props in property_lists:
            keys.update(key for key in (_cut(getattr(p, "key", None)) for p in props) if key)
        expiration, expires_at = license_expiration(property_lists)
        edition = _cut(getattr(info, "editionKey", None))
        value: StateValue = {
            "license_name": _cut(getattr(info, "name", None)),
            "edition_key": edition,
            "evaluation": is_evaluation_edition(edition),
            "target": _target(entity_id, instance_uuid, entity_types),
            "entity_name": _cut(getattr(assignment, "entityDisplayName", None)),
            "expires_at": utc_text(expires_at) if expires_at is not None else None,
            "expiration": expiration,
        }
        order = tuple(_sort_text(value[name]) for name in ("license_name", "edition_key", "entity_name"))
        items.append((entity_id, order, value))
    result: dict[str, StateValue] = {}
    seen: dict[str, int] = {}
    dropped = 0
    for base, _, value in sorted(items, key=lambda item: (item[0], item[1])):
        if len(result) >= MAX_LICENSE_ASSIGNMENTS:
            dropped += 1
            continue
        count = seen.get(base, 0) + 1
        element = base if count == 1 else f"{base}#{count}"
        while element in result:
            count += 1
            element = f"{base}#{count}"
        seen[base] = count
        result[element] = value
    kept = list(result.values())
    return LicenseReading(
        values=result,
        summary={
            "assignments": len(items) + skipped,
            "dated": sum(value["expiration"] == "date" for value in kept),
            "evaluation": sum(value["evaluation"] is True for value in kept),
            "unreadable": sum(value["expiration"] == "unreadable" for value in kept),
            "skipped": skipped,
            "dropped": dropped,
        },
        property_keys=frozenset(keys),
    )


_EVALUATION_PROPERTY = "Evaluation"


@dataclass(frozen=True)
class LicensePropertyProfile:
    """道具（``--expirations``）が評価版の判定を実機で確かめるための集計。保存しない。

    値そのもの（editionKey・properties の値）は持たず、件数・型の名前・どちらの側にあるかだけを持つ。
    """

    # editionKey が "eval" と一致（前後の空白と大文字小文字を無視）・それ以外・
    # "eval" を含む（大文字小文字を無視した部分一致。本体の判定 `is_evaluation_edition` と同じ）の件数。
    edition_eval: int = 0
    edition_other: int = 0
    edition_contains_eval: int = 0
    # properties のキーごとの、値の型の名前（type(v).__name__）。
    property_types: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # キーが割り当ての側（assignment）とライセンスの側（license）のどちらにあったか。
    property_sides: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # Evaluation の値が真偽なら true・false の件数、ほかの型なら "type=<型の名前>" の件数。
    evaluation_values: Mapping[str, int] = field(default_factory=dict)


def license_property_profile(assignments: Iterable[Any]) -> LicensePropertyProfile:
    """``QueryAssignedLicenses`` の生の結果から、値を持たない集計を作る（純粋な関数）。"""
    edition_eval = edition_other = contains_eval = 0
    types: dict[str, set[str]] = {}
    sides: dict[str, set[str]] = {}
    evaluation: dict[str, int] = {}
    for assignment in assignments:
        info = getattr(assignment, "assignedLicense", None)
        edition = getattr(info, "editionKey", None)
        text = edition.strip().lower() if isinstance(edition, str) else ""
        if text == _EVALUATION_EDITION:
            edition_eval += 1
        else:
            edition_other += 1
        if _EVALUATION_EDITION in text:
            contains_eval += 1
        for side, owner in (("license", info), ("assignment", assignment)):
            for item in _properties(getattr(owner, "properties", None)):
                key = _cut(getattr(item, "key", None))
                if not key:
                    continue
                raw = getattr(item, "value", None)
                types.setdefault(key, set()).add(type(raw).__name__)
                sides.setdefault(key, set()).add(side)
                if key == _EVALUATION_PROPERTY:
                    label = str(raw).lower() if isinstance(raw, bool) else f"type={type(raw).__name__}"
                    evaluation[label] = evaluation.get(label, 0) + 1
    return LicensePropertyProfile(
        edition_eval=edition_eval,
        edition_other=edition_other,
        edition_contains_eval=contains_eval,
        property_types={key: frozenset(names) for key, names in types.items()},
        property_sides={key: frozenset(names) for key, names in sides.items()},
        evaluation_values=evaluation,
    )


class LicenseAssignmentUnavailable(Exception):
    """``licenseAssignmentManager`` が無い（ESXi に直接つないだときなど）。"""


def query_assigned_licenses(content: Any) -> list[Any]:
    """``licenseAssignmentManager`` を読み、``QueryAssignedLicenses()`` を 1 回呼ぶ（System.View の権限）。

    どちらも 1 回の SOAP の呼び出しで、途中で止められない。
    """
    manager = content.licenseManager.licenseAssignmentManager
    if manager is None:
        raise LicenseAssignmentUnavailable
    return list(manager.QueryAssignedLicenses() or [])


def owned_licenses(content: Any) -> list[Any] | None:
    """``LicenseManager.licenses``（未割り当ての数を数えるためだけに読む。キーは保存しない）。

    1 回の SOAP の呼び出し（プロパティの読み取り）で、途中で止められない。
    """
    return list(content.licenseManager.licenses or [])


def tls_not_after(content: Any) -> datetime | None:
    """今の接続の相手（vCenter）の TLS の証明書の期限。読めなければ None。

    新しい接続は張らず、pyVmomi の接続の溜め（``SoapStubAdapter.pool``）にある接続のソケットから
    DER を読む（検証を無効にした接続でも ``binary_form=True`` なら返る。vcsim で確かめた）。
    TLS を終端する逆プロキシや負荷分散装置を通してつないでいると、読んだ証明書は vCenter のものでは
    なく、その装置の証明書になる（``source: "tls_peer"`` は「接続の相手」の意味）。
    """
    from cryptography import x509

    stub = getattr(getattr(content, "propertyCollector", None), "_stub", None)
    pool = getattr(stub, "pool", None)
    if pool is None:
        return None
    lock = getattr(stub, "lock", None)
    if lock is not None:
        with lock:
            connections = list(pool)
    else:
        connections = list(pool)
    for item in connections:
        conn = item[0] if isinstance(item, tuple) else item
        sock = getattr(conn, "sock", None)
        getpeercert = getattr(sock, "getpeercert", None)
        if getpeercert is None:
            continue
        try:
            der = getpeercert(binary_form=True)
            if not der:
                continue
            return x509.load_der_x509_certificate(der).not_valid_after_utc
        except Exception as exc:
            logger.info("vcenter tls certificate unreadable error=%s", type(exc).__name__)
    return None


@dataclass
class VCenterRead:
    """vCenter のライセンスの割り当て（``vcenter.license``・``vcenter.licenses``）と TLS の証明書
    （``vcenter.certificate``）の読み取り。vCenter ごとに 1 回で、ホストの台数に依らない。

    ライセンスの読み取りの実際の呼び出しは 3 つ（``licenseAssignmentManager`` の読み取り・
    ``QueryAssignedLicenses``・未割り当ての数のための ``licenses`` の読み取り）で、どれも途中で止められない。
    締め切りは呼ぶ前にだけ確かめる（割り当ての問い合わせの前と、未割り当ての数の読み取りの前）。vCenter ごとに 1 回なので、ホストごとに N 回呼ぶ時刻より前に置く
    （止まったときの巻き添えは時刻だけ）。失敗は警告にして、そのキーを持ち越す。
    割り当てが 0 件で返った回は、``vcenter.license`` を要素の無いまま観測したことにする。1 回目は前回の
    値を持ち越し、2 回続いたら消すかは、前回の行を見られる保存の側（``hold_sudden_drops``）が決める。
    """

    query_licenses: Callable[[Any], list[Any]] = query_assigned_licenses
    peer_not_after: Callable[[Any], datetime | None] = tls_not_after
    owned_licenses: Callable[[Any], list[Any] | None] = owned_licenses
    name: str = "vcenter"
    label: str = "vCenter のライセンスと証明書"
    keys: tuple[str, ...] = VCENTER_KEYS
    forget_key: str | None = None
    scope: str = "vcenter"

    def read(self, content: Any, entities: Mapping[str, str], *, deadline: float) -> HostReadOutcome:
        values: dict[tuple[str, str], StateValue] = {}
        # 値の無いまま観測したキー（割り当てが 0 件の回の vcenter.license）。
        observed: set[str] = set()
        warnings: list[str] = []
        elements = 0
        if monotonic() >= deadline:
            return HostReadOutcome(
                patches={},
                warnings=("vCenter のライセンスと証明書の読み取りが上限の時間を超えたため、"
                          "前回の値を引き継ぎました。",),
                finished_at=utcnow(),
                hosts=1,
                elements=0,
            )
        try:
            not_after = self.peer_not_after(content)
        except Exception as exc:
            warnings.append(
                f"vCenter の TLS の証明書を読めませんでした（{_fault_name(exc)}）。前回の値を引き継ぎました。"
            )
        else:
            if not_after is None:
                warnings.append("vCenter の TLS の証明書を読めませんでした。前回の値を引き継ぎました。")
            else:
                values["vcenter.certificate", ""] = {
                    "not_after": utc_text(not_after),
                    "source": "tls_peer",
                }
        try:
            assignments = self.query_licenses(content)
        except Exception as exc:
            # fault の本文（msg など）にはキーが入り得るので、型の名前だけを残す。
            logger.info("license assignments unreadable error=%s", _fault_name(exc))
            warnings.append(
                f"ライセンスの割り当てを読めませんでした（{_fault_name(exc)}）。前回の値を引き継ぎました。"
            )
        else:
            reading = normalize_license_assignments(
                assignments,
                instance_uuid=getattr(getattr(content, "about", None), "instanceUuid", None) or "",
                entity_types=entities,
            )
            assigned_keys = {
                key
                for key in (
                    getattr(getattr(item, "assignedLicense", None), "licenseKey", None)
                    for item in assignments
                )
                if key
            }
            summary = dict(reading.summary)
            # 未割り当ての数は付け足しの情報で、呼び出しは途中で止められない。割り当ての問い合わせが上限を
            # 使い切っていたら始めず、不明（None）にする（後ろの時刻の読み取りと、保存の締め切りを食わない）。
            summary["unassigned"] = (
                None if monotonic() >= deadline else self._unassigned(content, assigned_keys)
            )
            values["vcenter.licenses", ""] = summary
            # 0 件の回も vcenter.license を観測したことにする（要素なし）。1 回目は前回の値を持ち越し、
            # 2 回続いたら消すかは、前回の行を見られる保存の側（hold_sudden_drops）が決める。
            observed.add("vcenter.license")
            values.update(
                (("vcenter.license", element), value) for element, value in reading.values.items()
            )
            elements = len(reading.values)
            if reading.summary["unreadable"]:
                warnings.append(
                    f"期限を読めなかったライセンスの割り当てが {reading.summary['unreadable']} 件ありました"
                    "（期限の一覧には出ません）。"
                )
            if reading.summary["dropped"]:
                warnings.append(
                    f"ライセンスの割り当ての数が上限（{MAX_LICENSE_ASSIGNMENTS}）を超え、"
                    f"{reading.summary['dropped']} 件を記録しませんでした。"
                )
            if reading.summary["skipped"]:
                logger.info("license assignments without entity id=%d", reading.summary["skipped"])
        patches = (
            {VCENTER_MOID: HostPatch(frozenset({*(key for key, _ in values), *observed}), values)}
            if values
            else {}
        )
        return HostReadOutcome(
            patches=patches,
            warnings=tuple(warnings),
            finished_at=utcnow(),
            hosts=1,
            elements=elements,
        )

    def _unassigned(self, content: Any, assigned_keys: set[str]) -> int | None:
        """割り当てに無いライセンスの数。キーはこの関数の中だけで比べ、保存も出力もしない。"""
        try:
            licenses = self.owned_licenses(content)
        except Exception as exc:
            logger.info("license list unreadable error=%s", _fault_name(exc))
            return None
        if licenses is None:
            return None
        return sum(
            1
            for item in licenses
            if getattr(item, "licenseKey", None) and item.licenseKey not in assigned_keys
        )


def apply_vcenter_read(observation: EntityStateObservation, outcome: HostReadOutcome) -> None:
    """vCenter 単位の読み取りの結果を、基本の観測の ``ServiceInstance`` に合わせる（保存の側で呼ぶ）。

    対象が無い・種類が違う・キーを持ち越していないときは飛ばす。値にしないキーに値があれば
    ValueError（その読み取りだけを外す）。
    """
    planned: list[tuple[ObservedEntity, HostPatch]] = []
    for moid, patch in outcome.patches.items():
        entity = observation.entities.get(moid)
        if (
            moid != VCENTER_MOID
            or entity is None
            or entity.entity_type != VCENTER_ENTITY_TYPE
            or not patch.keys <= entity.carry_over
        ):
            continue
        stray = {key for key, _ in patch.values} - patch.keys
        if stray:
            raise ValueError(f"値にしないキーに値があります: {sorted(stray)}")
        planned.append((entity, patch))
    for entity, patch in planned:
        entity.carry_over.difference_update(patch.keys)
        entity.values.update(patch.values)
    observation.warnings.extend(outcome.warnings)
    if planned:
        observation.observed_at = max(observation.observed_at, outcome.finished_at)


@dataclass(frozen=True)
class ExpirationSample:
    """道具（``--expirations``）用。本体と同じ読み取りの結果と、properties のキーの名前。"""

    certificates: HostReadOutcome
    vcenter: HostReadOutcome
    property_keys: frozenset[str]
    assignments: int
    seconds: float
    # 評価版の判定を実機で確かめるための集計（値は持たない。レビュー C）。
    profile: LicensePropertyProfile = field(default_factory=LicensePropertyProfile)


def read_expiration_rows(
    content: Any, hosts: Sequence[str], entities: Mapping[str, str], *, deadline: float
) -> ExpirationSample:
    """道具（``scripts/probe_entity_state.py --expirations``）用。本体と同じ読み取りで読む。"""
    started = monotonic()
    certificates = HostCertificateRead().read(content, hosts, deadline=deadline)
    seen: list[Any] = []

    def query(target: Any) -> list[Any]:
        seen.extend(query_assigned_licenses(target))
        return seen

    vcenter = VCenterRead(query_licenses=query).read(content, entities, deadline=deadline)
    keys = normalize_license_assignments(
        seen,
        instance_uuid=getattr(getattr(content, "about", None), "instanceUuid", None) or "",
        entity_types=entities,
    ).property_keys
    return ExpirationSample(
        certificates, vcenter, keys, len(seen), monotonic() - started, license_property_profile(seen)
    )
