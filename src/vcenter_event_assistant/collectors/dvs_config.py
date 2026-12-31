"""分散スイッチ（DVS）と分散ポートグループ（DVPG）の構成を読み、比べる値にする（Issue #567）。

**実機では未確認の読み取りで、同期から呼ぶのは ``INVENTORY_CONFIG_DVS_ENABLED`` を有効にしたときだけ。** 値の返り方の推測と、外れたときに直す場所は、
計画書 ``docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md`` の 2.2 と 3.2 にある。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pyVmomi import vim

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.config_values import ConfigValue, Value, _scalar
from vcenter_event_assistant.collectors.inventory import InventoryObjectData
from vcenter_event_assistant.collectors.inventory_config import PropertyRow, read_overview

# 部分型にだけある属性（config.maxMtu など）はパスに書かない。vcsim は受け付けても、実機は
# InvalidProperty で拒むことがある（計画書 1.5）。部分型の値は、受け取ってから取り出す。
_CONFIG = "config"
_PORT_CONFIG = "config.defaultPortConfig"
DVS_PATHS: dict[Any, tuple[str, ...]] = {
    vim.DistributedVirtualSwitch: ("name", _CONFIG),
    vim.dvs.DistributedVirtualPortgroup: ("name", _PORT_CONFIG),
}

# 継承している項目の印。None（vCenter が値を返さなかった）とは分ける。
INHERITED = "inherited"

# 関係の観測での、分散ポートグループの種類の名前。
DVS_PORTGROUP_TYPE = "DistributedVirtualPortgroup"

_VMW = vim.dvs.VmwareDistributedVirtualSwitch


class DvsReadTimeout(TimeoutError):
    """分散スイッチの構成の読み取りの締め切りを過ぎた。"""


class DvsReadMissing(Exception):
    """値を 1 つも読めなかった。引数があれば、見えた対象の数。"""


class DvsObjectsGone(Exception):
    """前回あった分散スイッチか分散ポートグループが、1 つも返らなかった。"""


class _UnknownType(Exception):
    """知らない型の値。「値なし」と読み違えないよう、対象ごと持ち越す。"""


@dataclass(slots=True)
class DvsObservation:
    instance_uuid: str
    started_at: datetime
    observed_at: datetime
    # 見えた対象のすべて。値を読めずに持ち越すものも入る。
    objects: dict[str, InventoryObjectData] = field(default_factory=dict)
    values: dict[tuple[str, str], ConfigValue] = field(default_factory=dict)
    carry_over: set[tuple[str, str]] = field(default_factory=set)
    # carry_over のうち、知らない型だったもの（警告に数を残すため）。
    unknown_types: set[tuple[str, str]] = field(default_factory=set)


def _vlan(spec: Any) -> Value:
    if isinstance(spec, _VMW.VlanIdSpec):
        return str(spec.vlanId)
    if isinstance(spec, _VMW.PvlanSpec):
        return f"pvlan {spec.pvlanId}"
    if not isinstance(spec, _VMW.TrunkVlanSpec):
        raise _UnknownType
    merged: list[tuple[int, int]] = []
    for start, end in sorted((item.start, item.end) for item in spec.vlanId):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = merged[-1][0], max(end, merged[-1][1])
        else:
            merged.append((start, end))
    ranges = ",".join(str(start) if start == end else f"{start}-{end}" for start, end in merged)
    # 範囲が無くても、トランクであることは残す。
    return f"trunk {ranges}" if ranges else "trunk"


def _policy_value(policy: Any) -> Value:
    return _scalar(policy.value)


def _names(attr: str) -> Callable[[Any], Value]:
    # 並びには意味があるので並べ替えない。pyVmomi は、未設定の並びも空の並びとして返す。
    return lambda order: [str(name) for name in getattr(order, attr)]


def _item(
    item: Any, read: Callable[[Any], Value], *, whole: Any = None, marks: bool
) -> Value:
    """項目の値か、継承の印。項目があればその印を使い、全体の印は項目が無いときだけ使う。"""
    holder = whole if item is None else item
    if marks and holder is not None and holder.inherited:
        return INHERITED
    return None if item is None else read(item)


def _security(management: Any, policy: Any, attr: str, *, marks: bool) -> Value:
    """2 つの入れ物から選ぶ。上書きしていて値のある側を使い、両方にあれば macManagementPolicy を使う。"""
    item = getattr(policy, attr, None)
    sides = (
        (management, getattr(management, attr, None)),
        (policy if item is None else item, getattr(item, "value", None)),
    )
    present = [(holder, value) for holder, value in sides if holder is not None]
    overridden = [value for holder, value in present if not (marks and holder.inherited)]
    if present and not overridden:
        return INHERITED
    return next((_scalar(value) for value in overridden if value is not None), None)


def normalize_port_setting(setting: Any, *, marks: bool) -> ConfigValue:
    """DVPG の値か、DVS の既定の値を、比べる項目にする。

    ``marks`` が偽なら継承の印を見ずに値を取る。DVS の既定の値に使う（印にすると、既定の変更が
    DVS と DVPG のどちらにも残らない）。
    """
    if not isinstance(setting, _VMW.VmwarePortConfigPolicy):
        raise _UnknownType
    teaming = setting.uplinkTeamingPolicy
    order = getattr(teaming, "uplinkPortOrder", None)
    management, policy = setting.macManagementPolicy, setting.securityPolicy
    return {
        "vlan": _item(setting.vlan, _vlan, marks=marks),
        "teaming_policy": _item(
            getattr(teaming, "policy", None), _policy_value, whole=teaming, marks=marks
        ),
        "active_uplinks": _item(
            order, _names("activeUplinkPort"), whole=teaming, marks=marks
        ),
        "standby_uplinks": _item(
            order, _names("standbyUplinkPort"), whole=teaming, marks=marks
        ),
        "allow_promiscuous": _security(management, policy, "allowPromiscuous", marks=marks),
        "mac_changes": _security(management, policy, "macChanges", marks=marks),
        "forged_transmits": _security(management, policy, "forgedTransmits", marks=marks),
        "blocked": _item(setting.blocked, _policy_value, marks=marks),
    }


def normalize_switch(config: Any) -> ConfigValue:
    if not isinstance(config, _VMW.ConfigInfo):
        raise _UnknownType
    uplinks = config.uplinkPortPolicy
    if uplinks is not None and not isinstance(
        uplinks, vim.DistributedVirtualSwitch.NameArrayUplinkPortPolicy
    ):
        raise _UnknownType
    defaults = normalize_port_setting(config.defaultPortConfig, marks=False)
    return {
        "mtu": _scalar(config.maxMtu),
        "uplinks": None if uplinks is None else [str(name) for name in uplinks.uplinkPortName],
        **{f"default_{key}": value for key, value in defaults.items()},
    }


def _normalize_rows(rows: Iterable[PropertyRow], observation: DvsObservation) -> None:
    for row in rows:
        moid = row.ref._moId
        # 種類の名前は版や型で変わりうるので、返った名前をそのまま残し、分けるのは型で行う。
        observation.objects[moid] = InventoryObjectData(row.ref._wsdlName, row.get("name"))
        is_switch = isinstance(row.ref, vim.DistributedVirtualSwitch)
        key = moid, "dvs" if is_switch else "dvs_portgroup"
        value = row.get(_CONFIG if is_switch else _PORT_CONFIG)
        if value is None or (is_switch and value.defaultPortConfig is None):
            observation.carry_over.add(key)
            continue
        try:
            observation.values[key] = (
                normalize_switch(value) if is_switch else normalize_port_setting(value, marks=True)
            )
        except _UnknownType:
            observation.carry_over.add(key)
            observation.unknown_types.add(key)


def read_dvs_config(content: Any, *, deadline: float) -> DvsObservation:
    """DVS と DVPG を 1 つの要求で読む。締め切りを過ぎたら、途中までの観測を捨てて例外にする。"""
    rows, started_at = read_overview(
        content, DVS_PATHS, deadline=deadline, timeout_error=DvsReadTimeout
    )
    observation = DvsObservation(content.about.instanceUuid or "", started_at, utcnow())
    _normalize_rows(rows, observation)
    return observation
