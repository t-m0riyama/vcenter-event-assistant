"""ストレージのパスと LUN の読み取りの共有部品（Issue #562）。

計画書 ``docs/plans/2026-12-08-storage-paths.md`` の 2.3・2.5 の読み方と値の形である。PR B では
実機の確かめの道具（``scripts/probe_storage_paths.py``）だけが使う。後続の PR C（データストアと
LUN の対応）と PR E（LUN とパスの今の値と変化）が、同じパスの一覧と正規化を使う。道具が実機で
確かめたものと、本体が読むものを同じにするためである。

- パスの一覧は ``property_specs.property_spec`` に渡す（``pathSet`` を list にするため）。
- ``path.adapter`` と ``LogicalUnit.lun`` はリンクで、pyVmomi は解決せずにキーの文字列で返す
  （計画書 1.2）。アダプタの名前はキーの末尾から取り、パスの名前の形には頼らない。
- 要素（デバイスの同一性）の規則（計画書 2.2）は ``device_element`` の 1 つだけにし、ホスト側と
  データストア側、道具の 3 か所で同じ関数を使う。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pyVmomi import vim

from vcenter_event_assistant.collectors.config_values import Value, encode

# 軽い読み取り（light）: パスの名前と状態の組だけ（計画書 2.5）。
HOST_LIGHT_PATHS: tuple[str, ...] = ("config.multipathState",)
# 全体の読み取り（full）: ホスト 1 台の LUN・マルチパス・HBA（計画書 2.5）。
HOST_FULL_PATHS: tuple[str, ...] = (
    "config.storageDevice.scsiLun",
    "config.storageDevice.multipathInfo",
    "config.storageDevice.hostBusAdapter",
)
# データストアの読み取り（計画書 2.3）。派生型を経由するパス（info.vmfs.extent など）は避け、
# info をオブジェクト全体で読む。summary.type は VMFS と NFS の内訳に使う。
DATASTORE_PATHS: tuple[str, ...] = ("name", "summary.type", "summary.accessible", "info", "host")
# パスの状態（vim.host.MultipathInfo.PathState の 5 つ）。保存する値の counts のキーなので、
# pyVmomi の列挙からは作らず固定で持つ（版で列挙が増えても値の形を変えない）。ほかは other。
PATH_STATES: tuple[str, ...] = ("standby", "active", "disabled", "dead", "unknown")
# 修飾なしの要素にしてよいデバイス ID の接頭辞（計画書 2.2。Issue #573 の計画書 3.2 と同じ）。
SHARED_DEVICE_PREFIXES: tuple[str, ...] = ("naa.", "eui.")
# storage.lun の値の上限（Issue #564 の計画のキーごとの上限）。
MAX_LUN_VALUE_BYTES = 16 * 1024
# デバイス ID の接頭辞（device_ids.py の _STORAGE_ID_ARGUMENT と同じ並び）。
DEVICE_PREFIXES: tuple[str, ...] = ("naa.", "eui.", "t10.", "mpx.", "vml.")

_ADAPTER_KEY = re.compile(r"key-vim\.host\.[A-Za-z]+-(.+)")
_RUNTIME_PATH_NAME = re.compile(r"vmhba\d+:C\d+:T\d+:L\d+")


def device_prefix(name: Any) -> str | None:
    """デバイス ID の既知の接頭辞（小文字）。既知でなければ None。"""
    if not isinstance(name, str):
        return None
    lowered = name.lower()
    return next((prefix for prefix in DEVICE_PREFIXES if lowered.startswith(prefix)), None)


def device_element(device_id: str, *, host_moid: str, local: bool | None) -> str:
    """デバイスの要素（計画書 2.2）。ホスト側とデータストア側の両方に、この 1 つの規則を当てる。

    修飾なし（小文字のデバイス ID）にするのは、接頭辞が ``naa.``・``eui.`` で、``local``
    （ホスト側は ``ScsiDisk.localDisk``、データストア側は ``VmfsVolume.local``）が真でないものだけ。
    それ以外はすべて ``{host_moid}/{小文字のデバイス ID}`` にし、ほかのホストと結ばない。
    """
    lowered = device_id.lower()
    if local is not True and lowered.startswith(SHARED_DEVICE_PREFIXES):
        return lowered
    return f"{host_moid}/{lowered}"


def nfs_server_key(nas: Any) -> str | None:
    """同じ NFS サーバーを使うデータストアをまとめる鍵（計画書 2.9）。

    NFS 4.1 で ``remoteHostNames`` があれば、小文字にして並べ替え、``,`` でつなぐ。無ければ
    小文字にした ``remoteHost``。どちらも無ければ None。
    """
    if nas is None:
        return None
    names = [n.lower() for n in (getattr(nas, "remoteHostNames", None) or ()) if isinstance(n, str) and n]
    if getattr(nas, "type", None) == "NFS41" and names:
        return ",".join(sorted(set(names)))
    remote = getattr(nas, "remoteHost", None)
    return remote.lower() if isinstance(remote, str) and remote else None


def adapter_name(key: Any) -> str | None:
    """``key-vim.host.BlockHba-vmhba1`` の形のリンクのキーから、アダプタの名前を取る。"""
    if not isinstance(key, str):
        return None
    match = _ADAPTER_KEY.fullmatch(key)
    return match.group(1) if match else None


def is_runtime_path_name(name: Any) -> bool:
    """パスの名前が ``vmhba1:C0:T0:L0`` の形（runtime name）か。"""
    return isinstance(name, str) and _RUNTIME_PATH_NAME.fullmatch(name) is not None


def path_counts(states: Iterable[Any]) -> dict[str, int]:
    """パスの状態を、列挙の値ごとと ``other`` に数える（計画書 2.5 の ``counts``）。"""
    counts = dict.fromkeys(PATH_STATES, 0)
    counts["other"] = 0
    for state in states:
        key = state if isinstance(state, str) and state in counts and state != "other" else "other"
        counts[key] += 1
    return counts


@dataclass(frozen=True, slots=True)
class PathReading:
    name: str
    state: str | None
    adapter: str | None


@dataclass(frozen=True, slots=True)
class LunReading:
    """1 つの LUN の full の読み取りの結果（pyVmomi の値は持たない）。"""

    key: str | None
    canonical_name: str | None
    lun_type: str | None
    # ScsiDisk.localDisk。ScsiDisk でない LUN と、返らなかったときは None。
    local_disk: bool | None
    operational: tuple[str, ...]
    policy: str | None
    paths: tuple[PathReading, ...]


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _lun(scsi: Any, key: str | None, mp: Any) -> LunReading:
    local = getattr(scsi, "localDisk", None) if isinstance(scsi, vim.host.ScsiDisk) else None
    paths = tuple(
        PathReading(
            name=str(getattr(path, "name", "") or ""),
            state=_text(getattr(path, "pathState", None)),
            adapter=adapter_name(getattr(path, "adapter", None)),
        )
        for path in (getattr(mp, "path", None) or ())
    )
    return LunReading(
        key=key,
        canonical_name=_text(getattr(scsi, "canonicalName", None)),
        lun_type=_text(getattr(scsi, "lunType", None)),
        local_disk=local if isinstance(local, bool) else None,
        operational=tuple(str(s) for s in (getattr(scsi, "operationalState", None) or ())),
        policy=_text(getattr(getattr(mp, "policy", None), "policy", None)),
        paths=paths,
    )


def read_luns(scsi_luns: Any, multipath_info: Any) -> list[LunReading]:
    """``scsiLun`` と ``multipathInfo.lun`` を、``LogicalUnit.lun``（ScsiLun のキー）で結ぶ。

    マルチパスの項目の順に並べ、マルチパスに無い LUN（パス 0 本）を後ろに足す。``scsiLun`` に
    無いキーを指すマルチパスの項目も、LUN の項目を空にして残す（件数を数えるため）。
    """
    by_key = {getattr(lun, "key", None): lun for lun in (scsi_luns or ())}
    result: list[LunReading] = []
    used: set[Any] = set()
    for mp in getattr(multipath_info, "lun", None) or ():
        key = getattr(mp, "lun", None)
        used.add(key)
        result.append(_lun(by_key.get(key), _text(key), mp))
    for key, scsi in by_key.items():
        if key not in used:
            result.append(_lun(scsi, _text(key), None))
    return result


def lun_value(lun: LunReading, *, full_verified_at: str) -> dict[str, Value]:
    """計画書 2.5 の ``storage.lun`` の値の形。"""
    return {
        "lun_type": lun.lun_type,
        "operational": list(lun.operational),
        "policy": lun.policy,
        "paths": {p.name: {"state": p.state, "adapter": p.adapter} for p in lun.paths},
        "counts": dict(path_counts(p.state for p in lun.paths)),
        "full_verified_at": full_verified_at,
    }


def _size(value: dict[str, Value]) -> int:
    return len(encode(value).encode("utf-8"))


def fit_lun_value(
    value: dict[str, Value], limit: int = MAX_LUN_VALUE_BYTES
) -> tuple[dict[str, Value], int]:
    """上限を超えた値を、計画書 2.5 の要約 1・要約 2 に置き換える（切り詰めない）。

    返すのは値と段（0 = そのまま、1 = ``paths`` を省いた、2 = ``path_names`` も省いた）。
    """
    if _size(value) <= limit:
        return value, 0
    paths = value.get("paths")
    names = sorted(paths) if isinstance(paths, dict) else []
    first = {k: v for k, v in value.items() if k != "paths"}
    first["paths_omitted"] = True
    first["path_names"] = list(names)
    if _size(first) <= limit:
        return first, 1
    second = {k: v for k, v in first.items() if k != "path_names"}
    second["path_names_omitted"] = True
    return second, 2
