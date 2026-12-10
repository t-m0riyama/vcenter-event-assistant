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

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from vcenter_event_assistant.collectors.config_values import Value
from vcenter_event_assistant.collectors.storage_paths import (
    LunReading,
    device_element,
    is_runtime_path_name,
    mount_text,
)
from vcenter_event_assistant.services.entity_state import StateKeyRule, element_id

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
    # 記録しない LUN（disk でないなど）のパスの名前。light の名前と比べるときに除く（PR E2b）。
    # プロセスの中でだけ使い、ログと収集の状態には出さない。
    ignored_paths: frozenset[str] = frozenset()
    # ``localDisk`` が None（分からない）の LUN の要素。共有とローカルの食い違いに数えない（PR E3 のレビュー）。
    unknown_local: frozenset[str] = frozenset()


def _lun_element(lun: LunReading, host_moid: str) -> str | None:
    if lun.canonical_name:
        return device_element(lun.canonical_name, host_moid=host_moid, local=lun.local_disk)
    if lun.key:
        return f"{host_moid}/{lun.key.lower()}"
    return None


def host_values(host_moid: str, luns: Iterable[LunReading]) -> HostPathValues:
    """full の読み取りの LUN を、``storage.lun`` と ``storage.path`` の値にする。"""
    result = HostPathValues()
    ignored: set[str] = set()
    unknown: set[str] = set()
    for lun in luns:
        element = None if lun.lun_type not in (None, "disk") else _lun_element(lun, host_moid)
        if element is None:
            result.skipped_luns += 1
            ignored.update(path.name for path in lun.paths if path.name)
            continue
        result.luns += 1
        if lun.local_disk is None:
            unknown.add(element)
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
    result.ignored_paths = frozenset(ignored - {name for key, name in result.values if key == STORAGE_PATH_KEY})
    result.unknown_local = frozenset(unknown)
    return result


@dataclass(slots=True)
class LightStates:
    """1 台のホストの light の結果（パスの名前 → 状態。PR E2b）。"""

    states: dict[str, str | None] = field(default_factory=dict)
    # 名前の無いパスと、同じ名前の 2 本目以降（最初の 1 つを残す）。
    unnamed: int = 0
    duplicate: int = 0


def light_states(value: Any) -> LightStates:
    """``HostMultipathStateInfo`` を、パスの名前と状態の組にする（状態は full と同じ ``mount_text``）。"""
    result = LightStates()
    for path in getattr(value, "path", None) or ():
        name = getattr(path, "name", None)
        if not isinstance(name, str) or not name:
            result.unnamed += 1
            continue
        if name in result.states:
            result.duplicate += 1
            continue
        result.states[name] = mount_text(getattr(path, "pathState", None))
    return result


@dataclass(slots=True)
class LightPlan:
    """light と保存済みの ``storage.path`` の比べ（ホストの moid の集合と、食い違いの要約だけ）。"""

    # 名前が一致し、どれかのパスの状態が変わったホスト。
    changed: set[str] = field(default_factory=set)
    # 名前の集合が食い違うホストと、食い違いの要約（light だけ・保存だけの要素の集合のハッシュ）。
    mismatched: dict[str, str] = field(default_factory=dict)
    # 食い違いが、前の full のあとと同じで、full を要求しないホスト。
    suppressed: set[str] = field(default_factory=set)
    # 状態が変わったが、窓の中ですでに 2 回頼んでいるので full を頼まないホスト（呼び出し元が決める。PR E3）。
    throttled: set[str] = field(default_factory=set)

    @property
    def requested(self) -> set[str]:
        """full を要求するホスト（名前の食い違いは、状態の変化の間隔に関わらず頼む）。"""
        return (self.changed - self.throttled) | (set(self.mismatched) - self.suppressed)


def plan_light(
    light: Mapping[str, LightStates],
    stored: Mapping[str, Mapping[str, str]],
    *,
    ignored: Mapping[str, frozenset[str]],
    after_full: Mapping[str, str],
) -> LightPlan:
    """light の結果を、保存済みの要素と ``value_hash``（``stored``: moid → 要素 → ハッシュ）と比べる。

    - 要素は ``element_id`` で比べる（512 文字を超える名前はハッシュになっているため）。
    - ``ignored``（full が記録しない LUN のパスの名前）は light の側から除く。
    - 名前の集合が食い違えば full を要求する。ただし、前の full のあとの食い違い（``after_full``）と
      同じなら要求しない（full の間隔で読み直す）。数は持たないので、続いても値は増えない。
    """
    rule = STORAGE_PATH_RULES[STORAGE_PATH_KEY]
    plan = LightPlan()
    for moid, result in light.items():
        skip = ignored.get(moid, frozenset())
        seen = {element_id(name): state for name, state in result.states.items() if name not in skip}
        saved = stored.get(moid, {})
        light_only, saved_only = seen.keys() - saved.keys(), saved.keys() - seen.keys()
        if light_only or saved_only:
            text = json.dumps([sorted(light_only), sorted(saved_only)], ensure_ascii=False)
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            plan.mismatched[moid] = digest
            if after_full.get(moid) == digest:
                plan.suppressed.add(moid)
        if any(rule.digest({"state": seen[e]}) != saved[e] for e in seen.keys() & saved.keys()):
            plan.changed.add(moid)
    return plan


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
