"""LUN とパスの今の値のキーと形（Issue #562 の PR E2a。計画書 2.5 の案 C）。

キーの名前・値の形・比べ方は、このモジュールだけで決める（保存の形を別の案に替えるときは、ここを
差し替える。計画書 8.3 の S1 は「案 C で実装。利用者の確認待ち」）。

- ``storage.path``: ``moid`` はホスト、要素はパスの名前（``multipathInfo.lun[].path[].name``）。
  値は ``{"state", "lun", "adapter"}``。比べるのは ``state`` だけで、``lun`` と ``adapter`` は
  ``refresh_value`` で比べずに新しくする。
- ``storage.lun``: ``moid`` はホスト、要素は 2.2 の要素（``device_element``）。値は
  ``{"lun_type", "operational", "policy", "path_count"}``。full の読み取りでだけ書く。
- ``cdrom`` など ``disk`` でない LUN と、そのパスは記録しない。``lunType`` が返らない LUN
  （``scsiLun`` に無いキーを指すマルチパスの項目）は記録する。

パスの名前には IQN・WWN・アドレスが入る。値と要素は LLM・調査資料の出力・通知に渡さない
（``tests/test_storage_nfs_not_exported.py``）。ログには件数だけを出す。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from vcenter_event_assistant.collectors.config_values import Value
from vcenter_event_assistant.collectors.storage_paths import (
    LunReading,
    device_element,
    is_runtime_path_name,
    mount_text,
)
from vcenter_event_assistant.services.entity_state import StateKeyRule

STORAGE_PATH_KEY = "storage.path"
STORAGE_LUN_KEY = "storage.lun"
# 比べる項目（パスの状態だけ。計画書 2.5 の案 C の (b)）。
PATH_HASH_FIELDS: tuple[str, ...] = ("state",)
# 1 つのホスト・キーで消えた要素がこの数を超えたら、removed の行を要約の 1 行にする
# （再スキャンでパスの名前が変わったときなど。センサーと同じ数）。
REMOVAL_SUMMARY_OVER = 20
_HOST = frozenset({"HostSystem"})
STORAGE_PATH_RULES = {
    STORAGE_PATH_KEY: StateKeyRule(
        elements=True,
        entity_types=_HOST,
        hash_fields=PATH_HASH_FIELDS,
        refresh_value=True,
        removal_summary_over=REMOVAL_SUMMARY_OVER,
    ),
    STORAGE_LUN_KEY: StateKeyRule(
        elements=True,
        entity_types=_HOST,
        removal_summary_over=REMOVAL_SUMMARY_OVER,
    ),
}
# 件数の確かめ（実機）で出してよいパスの名前の接頭辞。ほかは other に数える。
_NAME_PREFIXES = frozenset({"fc", "iqn", "sas", "pscsi", "ide", "sata", "nqn", "naa", "eui", "t10", "vmhba"})
_NAME_PREFIX = re.compile(r"([a-z0-9]+)[.:-]")


@dataclass(slots=True)
class HostPathValues:
    """1 台のホストの観測の値と件数（件数は実機の確かめとログに使う。名前は持たない）。"""

    values: dict[tuple[str, str], dict[str, Value]] = field(default_factory=dict)
    luns: int = 0
    paths: int = 0
    # disk でない LUN と、キーも名前も無い LUN。
    skipped_luns: int = 0
    # 同じホストで 2 回出たパスの名前（最初の 1 つを残す）。
    duplicate_paths: int = 0
    # 名前の無いパス（要素にできないので記録しない。LUN の path_count には数える）。
    unnamed_paths: int = 0


def _lun_element(lun: LunReading, host_moid: str) -> str | None:
    if lun.canonical_name:
        return device_element(lun.canonical_name, host_moid=host_moid, local=lun.local_disk)
    if lun.key:
        return f"{host_moid}/{lun.key.lower()}"
    return None


def host_values(host_moid: str, luns: Iterable[LunReading]) -> HostPathValues:
    """full の読み取りの LUN を、``storage.lun`` と ``storage.path`` の値にする。"""
    result = HostPathValues()
    for lun in luns:
        element = None if lun.lun_type not in (None, "disk") else _lun_element(lun, host_moid)
        if element is None:
            result.skipped_luns += 1
            continue
        result.luns += 1
        result.values[STORAGE_LUN_KEY, element] = {
            "lun_type": mount_text(lun.lun_type),
            "operational": [mount_text(s) for s in lun.operational],
            "policy": mount_text(lun.policy),
            "path_count": len(lun.paths),
        }
        for path in lun.paths:
            if not path.name:
                result.unnamed_paths += 1
                continue
            if (STORAGE_PATH_KEY, path.name) in result.values:
                result.duplicate_paths += 1
                continue
            result.paths += 1
            result.values[STORAGE_PATH_KEY, path.name] = {
                "state": mount_text(path.state),
                "lun": element,
                "adapter": mount_text(path.adapter),
            }
    return result


def path_name_shape(name: Any) -> str:
    """パスの名前の形（``runtime``・既知の接頭辞・``other``）。名前そのものは返さない。"""
    if is_runtime_path_name(name):
        return "runtime"
    match = _NAME_PREFIX.match(name.lower()) if isinstance(name, str) else None
    prefix = match.group(1) if match else None
    return prefix if prefix in _NAME_PREFIXES else "other"


def path_distributions(hosts: Iterable[HostPathValues]) -> tuple[dict[str, int], dict[str, int]]:
    """パスの状態の分布と、パスの名前の形の分布（実機の確かめとログ用。名前そのものは返さない）。"""
    states: Counter[str] = Counter()
    shapes: Counter[str] = Counter()
    for host in hosts:
        for (key, element), value in host.values.items():
            if key == STORAGE_PATH_KEY:
                state = value.get("state")
                states[state if isinstance(state, str) else "none"] += 1
                shapes[path_name_shape(element)] += 1
    return dict(states), dict(shapes)
