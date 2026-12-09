"""登録済みの vCenter で、ストレージのパス・LUN・データストアを読み、件数・分布・大きさ・時間だけを表示する。

Issue #562 の PR B（計画書 docs/plans/2026-12-08-storage-paths.md の 4 章）。
- 本体のチェックアウト（.env と DB があるところ）を作業ディレクトリにして動かす。
- vCenter にもアプリの DB にも書き込まない（DB は読み取り専用で開く）。
- ホストは 1 台ずつ、moid を明示した要求で読む（light = config.multipathState、full = scsiLun・
  multipathInfo・hostBusAdapter）。データストアは info・host・summary を 1 つの要求で読む。
- 先にパスを 1 つずつ確かめ（ホストのパスは接続中の 1 台で）、InvalidProperty などで拒まれた
  パスは型の名前を出して外し、残りを読む。
- 出すのは件数・列挙の値・接頭辞（naa. など）・大きさ・時間・例外の型の名前だけ。ホスト名・moid・
  データストアの名前・パスの名前・NFS のリモートのホスト名とパス・WWN・IQN・URL は出さない。
  ``--show-ids`` のときだけ、デバイス ID（canonicalName と extent の diskName）を出す。
  列挙に無い値は other に数える。
- 既定では 300 秒おきに 3 回読むので、終わるまで約 10 分かかる。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any

from pyVmomi import vim, vmodl
from pyVmomi.VmomiJSONEncoder import VmomiJSONEncoder
from pyVmomi.VmomiSupport import ManagedObject

from vcenter_event_assistant.collectors.config_values import encode
from vcenter_event_assistant.collectors.connection import disconnect
from vcenter_event_assistant.collectors.entity_state import read_host_pages
from vcenter_event_assistant.collectors.inventory_config import PropertyRow, read_overview
from vcenter_event_assistant.collectors.storage_paths import (
    DATASTORE_PATHS,
    HOST_FULL_PATHS,
    HOST_LIGHT_PATHS,
    MAX_LUN_VALUE_BYTES,
    PATH_STATES,
    LunReading,
    adapter_name,
    device_element,
    device_prefix,
    fit_lun_value,
    is_runtime_path_name,
    lun_value,
    nfs_server_key,
    read_luns,
)
from vcenter_event_assistant.device_ids import DEVICE_ID_PATTERN
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

if TYPE_CHECKING or __package__:
    from ._probe_vcenter import _find_vcenter, connect as _connect
else:
    from _probe_vcenter import _find_vcenter, connect as _connect

_NO_DEADLINE = float("inf")
# 待ちの間にセッションが切れないよう、この間隔で CurrentTime を呼ぶ。
_KEEPALIVE_SECONDS = 60
# パスごとの確かめで外してよい例外（パスや型を vCenter が受け付けなかった）。それ以外は止める。
_REJECTED_PATH_ERRORS = (vmodl.query.InvalidProperty, vmodl.fault.InvalidType)
_CONNECTION = "runtime.connectionState"
_LIGHT = HOST_LIGHT_PATHS[0]
_SCSI_LUN, _MULTIPATH, _HBA = HOST_FULL_PATHS
_NOT_READ = "not_read"
# 例と比べる日時（値の大きさの見積もりだけに使う）。
_SAMPLE_TIME = "2026-12-08T01:00:00Z"


def _enum(kind: Any) -> frozenset[str]:
    return frozenset(str(value) for value in kind.values)


_KNOWN: dict[str, frozenset[str]] = {
    "connection": _enum(vim.HostSystem.ConnectionState),
    "path_state": frozenset(PATH_STATES),
    "lun_type": _enum(vim.host.ScsiLun.ScsiLunType),
    "operational": _enum(vim.host.ScsiLun.State),
    "fs_type": _enum(vim.host.FileSystemVolume.FileSystemType),
    "inaccessible": _enum(vim.host.MountInfo.InaccessibleReason),
    "access_mode": _enum(vim.host.MountInfo.AccessMode),
    "mount_failed": _enum(vim.host.MountInfo.MountFailedReason),
    "security": _enum(vim.host.NasVolume.SecurityType),
    # マルチパスのポリシーは列挙が無い。NMP と HPP のよく知られた値だけ出し、ほかは other。
    "policy": frozenset(
        {"VMW_PSP_FIXED", "VMW_PSP_MRU", "VMW_PSP_RR", "FIXED", "LB-RR", "LB-IOPS", "LB-BYTES", "LB-Latency"}
    ),
}
# UID の形のパスの名前の先頭（最初の「.」の前）。transport の種類だけを出す。
_UID_TRANSPORTS = frozenset(
    {"fc", "fcoe", "iqn", "sas", "sata", "ide", "pscsi", "parallel", "unknown", "nvme", "tcp", "rdma", "pcie"}
)


class _PropertyEncoder(VmomiJSONEncoder):
    def default(self, obj):
        if isinstance(obj, ManagedObject):
            # サイズの測定中に参照先の属性を追加で取りに行かない。
            return str(obj)
        return super().default(obj)


def _json_size(value: Any) -> int:
    # SOAP の通信量ではなく、読んだ値を JSON にした大きさ（目安）。
    return len(
        json.dumps(value, cls=_PropertyEncoder, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    )


def _type_name(exc: BaseException) -> str:
    return type(exc).__name__


def _short_name(exc: BaseException) -> str:
    # pyVmomi の例外の型の名前は vim.fault.NoPermission の形なので、最後の部分だけを出す。
    return type(exc).__name__.rsplit(".", 1)[-1]


def _label(value: Any, known: frozenset[str]) -> str:
    if value is None:
        return "none"
    return value if isinstance(value, str) and value in known else "other"


def _flag(value: Any) -> str:
    return "none" if value is None else ("true" if value else "false")


def classify(row: PropertyRow, path: str) -> str:
    """パスの返り方（missingSet・propSet に無い・None・空の配列・値）。"""
    if path in row.missing:
        return "missing"
    if path not in row.props:
        return "absent"
    value = row.props[path]
    if value is None:
        return "none"
    if isinstance(value, list) and not value:
        return "empty"
    return "value"


def path_stats(kinds: Iterable[str]) -> str:
    counts = Counter(kinds)
    present = counts["value"] + counts["none"] + counts["empty"]
    return (
        f"propSet={present} missingSet={counts['missing']} absent={counts['absent']}"
        f" none={counts['none']} empty_array={counts['empty']}"
    )


def _distribution(values: Sequence[float], digits: int = 0) -> str:
    if not values:
        return "min=- median=- max=- total=0"
    ordered = sorted(values)

    def show(value: float) -> str:
        return f"{value:.{digits}f}" if digits else str(int(value))

    return (
        f"min={show(ordered[0])} median={show(ordered[len(ordered) // 2])}"
        f" max={show(ordered[-1])} total={show(sum(ordered))}"
    )


def _print_counts(prefix: str, counts: Counter) -> None:
    for key, count in sorted(counts.items()):
        print(f"{prefix} {' '.join(key)} count={count}")


# --- データストア -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Mount:
    host: str
    mounted: str
    accessible: str
    inaccessible_reason: str
    access_mode: str
    mount_failed_reason: str
    vmknic_name: str
    vmknic_active: str
    tcp_connections: int | None


@dataclass(slots=True)
class DatastoreState:
    """1 つのデータストアの集計。moid とリモートの名前は突き合わせにだけ使い、表示しない。"""

    type: str
    accessible: str
    info: str
    kind: str  # vmfs・nfs・other（mount の内訳に使う）
    vmfs_volume: str = "-"
    vmfs_local: str = "-"
    extents: tuple[str, ...] = ()
    nas: str = "-"
    nas_type: str = "-"
    remote_host_names: str = "-"
    security_type: str = "-"
    protocol_endpoint: str = "-"
    # NFS のサーバーの名前（小文字）。サーバーごとの件数を数えるだけで、表示しない。
    server: str | None = None
    mounts: list[Mount] = field(default_factory=list)


def _info_kind(row: PropertyRow) -> str:
    kind = classify(row, "info")
    if kind != "value":
        return kind
    info = row.props["info"]
    if isinstance(info, vim.host.VmfsDatastoreInfo):
        return "vmfs"
    if isinstance(info, vim.host.NasDatastoreInfo):
        return "nas"
    return "other"


def _mounts(row: PropertyRow) -> list[Mount]:
    mounts: list[Mount] = []
    for item in row.get("host") or ():
        info = getattr(item, "mountInfo", None)
        host = getattr(getattr(item, "key", None), "_moId", None)
        connections = getattr(info, "numTcpConnections", None)
        mounts.append(
            Mount(
                host=str(host or ""),
                mounted=_flag(getattr(info, "mounted", None)),
                accessible=_flag(getattr(info, "accessible", None)),
                inaccessible_reason=_label(
                    getattr(info, "inaccessibleReason", None), _KNOWN["inaccessible"]
                ),
                access_mode=_label(getattr(info, "accessMode", None), _KNOWN["access_mode"]),
                mount_failed_reason=_label(
                    getattr(info, "mountFailedReason", None), _KNOWN["mount_failed"]
                ),
                vmknic_name="present" if getattr(info, "vmknicName", None) else "absent",
                vmknic_active=_flag(getattr(info, "vmknicActive", None)),
                tcp_connections=connections if isinstance(connections, int) else None,
            )
        )
    return mounts


def datastore_state(row: PropertyRow, read: set[str]) -> DatastoreState:
    def token(path: str, known: frozenset[str] | None = None) -> str:
        if path not in read:
            return _NOT_READ
        kind = classify(row, path)
        if kind != "value":
            return kind
        value = row.props[path]
        if isinstance(value, bool):
            return _flag(value)
        return _label(value, known or frozenset())

    info_kind = _info_kind(row) if "info" in read else _NOT_READ
    state = DatastoreState(
        type=token("summary.type", _KNOWN["fs_type"]),
        accessible=token("summary.accessible"),
        info=info_kind,
        kind={"vmfs": "vmfs", "nas": "nfs"}.get(info_kind, "other"),
        mounts=_mounts(row) if "host" in read else [],
    )
    info = row.props.get("info") if info_kind in ("vmfs", "nas") else None
    if info_kind == "vmfs":
        volume = getattr(info, "vmfs", None)
        state.vmfs_volume = "present" if volume is not None else "absent"
        if volume is not None:
            state.vmfs_local = _flag(getattr(volume, "local", None))
            state.extents = tuple(
                str(getattr(extent, "diskName", "") or "")
                for extent in (getattr(volume, "extent", None) or ())
            )
    elif info_kind == "nas":
        nas = getattr(info, "nas", None)
        state.nas = "present" if nas is not None else "absent"
        if nas is not None:
            names = getattr(nas, "remoteHostNames", None) or []
            state.nas_type = _label(getattr(nas, "type", None), _KNOWN["fs_type"])
            state.remote_host_names = str(len(names)) if len(names) < 3 else "3+"
            state.security_type = _label(getattr(nas, "securityType", None), _KNOWN["security"])
            state.protocol_endpoint = _flag(getattr(nas, "protocolEndpoint", None))
            state.server = nfs_server_key(nas)
    return state


def report_datastores(label: str, states: dict[str, DatastoreState]) -> None:
    values = list(states.values())
    _print_counts(f"{label} datastore", Counter((f"type={s.type}",) for s in values))
    _print_counts(f"{label} datastore", Counter((f"info={s.info}",) for s in values))
    _print_counts(f"{label} datastore", Counter((f"accessible={s.accessible}",) for s in values))
    vmfs = [s for s in values if s.info == "vmfs"]
    _print_counts(
        f"{label} vmfs",
        Counter((f"accessible={s.accessible}", f"volume={s.vmfs_volume}") for s in vmfs),
    )
    with_volume = [s for s in vmfs if s.vmfs_volume == "present"]
    _print_counts(f"{label} vmfs", Counter((f"local={s.vmfs_local}",) for s in with_volume))
    _print_counts(
        f"{label} vmfs",
        Counter(
            ("local=true", f"mounting_hosts={len(s.mounts) if len(s.mounts) < 2 else '2+'}")
            for s in with_volume
            if s.vmfs_local == "true"
        ),
    )
    print(f"{label} vmfs extents_per_datastore {_distribution([len(s.extents) for s in with_volume])}")
    nfs = [s for s in values if s.info == "nas"]
    _print_counts(f"{label} nfs", Counter((f"nas={s.nas}",) for s in nfs))
    present = [s for s in nfs if s.nas == "present"]
    for name in ("nas_type", "remote_host_names", "security_type", "protocol_endpoint"):
        key = "type" if name == "nas_type" else name
        _print_counts(f"{label} nfs", Counter((f"{key}={getattr(s, name)}",) for s in present))
    servers = Counter(s.server for s in present if s.server)
    print(
        f"{label} nfs servers={len(servers)}"
        f" datastores_per_server_max={max(servers.values(), default=0)}"
    )
    mounts = [(s.kind, m) for s in values for m in s.mounts]
    _print_counts(
        f"{label} mount",
        Counter(
            (
                f"datastore={kind}",
                f"mounted={m.mounted}",
                f"accessible={m.accessible}",
                f"inaccessible_reason={m.inaccessible_reason}",
            )
            for kind, m in mounts
        ),
    )
    _print_counts(
        f"{label} mount",
        Counter(
            (f"datastore={kind}", f"access_mode={m.access_mode}", f"mount_failed_reason={m.mount_failed_reason}")
            for kind, m in mounts
        ),
    )
    _print_counts(
        f"{label} mount",
        Counter(
            (f"datastore={kind}", f"vmknic_name={m.vmknic_name}", f"vmknic_active={m.vmknic_active}")
            for kind, m in mounts
        ),
    )
    for kind in sorted({kind for kind, _ in mounts}):
        counts = [m.tcp_connections for k, m in mounts if k == kind]
        known = sorted(c for c in counts if c is not None)
        print(
            f"{label} mount datastore={kind} tcp_connections none={len(counts) - len(known)}"
            f" min={known[0] if known else '-'} median={known[len(known) // 2] if known else '-'}"
            f" max={known[-1] if known else '-'}"
        )
    unreachable = [m for s in values if s.accessible == "false" for m in s.mounts]
    print(
        f"{label} mount summary_accessible=false mounts={len(unreachable)}"
        f" mounts_accessible_false={sum(m.accessible == 'false' for m in unreachable)}"
    )


def sample_datastores(content: Any, paths: tuple[str, ...], label: str) -> dict[str, DatastoreState]:
    if not paths:
        print(f"{label} datastores {_NOT_READ}")
        return {}
    start = monotonic()
    rows, _ = read_overview(content, {vim.Datastore: paths}, deadline=_NO_DEADLINE)
    print(
        f"{label} datastores seconds={monotonic() - start:.3f} objects={len(rows)}"
        f" json_bytes={_json_size([row.props for row in rows])}"
    )
    read = set(paths)
    states = {row.ref._moId: datastore_state(row, read) for row in rows}
    report_datastores(label, states)
    return states


# --- ホスト -------------------------------------------------------------------------------


@dataclass(slots=True)
class HostStorage:
    """1 台のホストの集計。パスの名前とデバイス ID は突き合わせにだけ使い、表示しない。"""

    light: str = _NOT_READ
    light_seconds: float | None = None
    light_bytes: int | None = None
    # パスの名前 → 状態（light）。None は light を読めなかった・値が無かった。
    light_paths: dict[str, str | None] | None = None
    full: dict[str, str] = field(default_factory=dict)
    full_seconds: float | None = None
    full_bytes: int | None = None
    full_read: bool = False
    luns: list[LunReading] = field(default_factory=list)
    # 正規化した後の、full で読んだ値（突き合わせに使う）。
    canonical: dict[str, bool | None] = field(default_factory=dict)
    hba_types: Counter = field(default_factory=Counter)
    # (キーの形, HBA の一覧にあるか) ごとのパスの数。
    adapters: Counter = field(default_factory=Counter)
    transports: Counter = field(default_factory=Counter)
    state_fields: Counter = field(default_factory=Counter)
    satp: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)

    def full_paths(self) -> dict[str, str | None]:
        return {p.name: p.state for lun in self.luns for p in lun.paths}


def _read_one(
    content: Any, moid: str, paths: tuple[str, ...]
) -> tuple[PropertyRow | None, float, BaseException | None]:
    rows: list[PropertyRow] = []
    start = monotonic()
    result = read_host_pages(
        content, [moid], paths, deadline=_NO_DEADLINE, on_page=rows.extend, page_size=1
    )
    seconds = monotonic() - start
    error = result.failed.get(moid) or result.error
    row = next((r for r in rows if r.ref._moId == moid), None)
    return row, seconds, error


def _adapter_key_shape(key: Any, hba_keys: set[str]) -> tuple[str, str]:
    parsed = "parsed" if adapter_name(key) is not None else "unparsed"
    matched = "matched" if isinstance(key, str) and key in hba_keys else "unmatched"
    return parsed, matched


def _read_full_extras(host: HostStorage, row: PropertyRow) -> None:
    """LunReading に入れない項目（HBA・transport・Path.state・SATP・アダプタのキー）を数える。"""
    hba_keys: set[str] = set()
    for hba in row.get(_HBA) or ():
        # pyVmomi の型の名前（vim.host.FibreChannelHba など）。値ではないので出してよい。
        host.hba_types[type(hba).__name__] += 1
        key = getattr(hba, "key", None)
        if isinstance(key, str):
            hba_keys.add(key)
    multipath = row.get(_MULTIPATH)
    for mp in getattr(multipath, "lun", None) or ():
        satp = getattr(getattr(mp, "storageArrayTypePolicy", None), "policy", None)
        host.satp[
            "absent" if satp is None else ("VMW_SATP_" if str(satp).startswith("VMW_SATP_") else "other")
        ] += 1
        for path in getattr(mp, "path", None) or ():
            transport = getattr(path, "transport", None)
            host.transports["absent" if transport is None else type(transport).__name__] += 1
            state, main = getattr(path, "state", None), getattr(path, "pathState", None)
            field_state = "absent" if state is None else ("same" if state == main else "differs")
            host.state_fields[field_state, _flag(getattr(path, "isWorkingPath", None))] += 1
            host.adapters[_adapter_key_shape(getattr(path, "adapter", None), hba_keys)] += 1


def read_host(content: Any, moid: str, light: tuple[str, ...], full: tuple[str, ...]) -> HostStorage:
    host = HostStorage()
    if light:
        row, seconds, error = _read_one(content, moid, light)
        host.light_seconds = seconds
        if error is not None:
            host.light = "failed"
            host.errors["light", _short_name(error)] += 1
        elif row is None:
            host.light = "not_returned"
        else:
            host.light = classify(row, _LIGHT)
            host.light_bytes = _json_size(row.props)
            value = row.get(_LIGHT) if host.light == "value" else None
            if value is not None:
                host.light_paths = {
                    str(getattr(p, "name", "") or ""): getattr(p, "pathState", None)
                    for p in (getattr(value, "path", None) or ())
                }
    if full:
        row, seconds, error = _read_one(content, moid, full)
        host.full_seconds = seconds
        if error is not None:
            host.errors["full", _short_name(error)] += 1
        elif row is not None:
            host.full_read = True
            host.full_bytes = _json_size(row.props)
            host.full = {path: classify(row, path) for path in full}
            host.luns = read_luns(row.get(_SCSI_LUN), row.get(_MULTIPATH))
            host.canonical = {
                lun.canonical_name: lun.local_disk for lun in host.luns if lun.canonical_name
            }
            _read_full_extras(host, row)
    return host


def _uid_shape(name: str) -> str:
    if is_runtime_path_name(name):
        return "runtime"
    head = name.split(".", 1)[0].lower() if "." in name else ""
    return f"uid:{head}" if head in _UID_TRANSPORTS else "other"


def _match(disk_name: str, host: HostStorage | None) -> tuple[str, str | None]:
    """extent の diskName と、マウントしているホストの canonicalName の突き合わせ。

    返すのは一致の形（absent・exact・case_only・prefix・none・host_not_read）と、一致した
    canonicalName。diskName が空なら、前方一致がどの名前にも当たってしまうので先に absent を返す。
    """
    if not disk_name:
        return "absent", None
    if host is None or not host.full_read:
        return "host_not_read", None
    if disk_name in host.canonical:
        return "exact", disk_name
    lowered = {name.lower(): name for name in host.canonical}
    if disk_name.lower() in lowered:
        return "case_only", lowered[disk_name.lower()]
    prefix = next(
        (n for n in host.canonical if n.startswith(disk_name) or disk_name.startswith(n)), None
    )
    return ("prefix", prefix) if prefix is not None else ("none", None)


def _local_agreement(host: HostStorage, name: str | None, local: str) -> str:
    """一致した LUN の localDisk と、データストアの VmfsVolume.local が同じか。"""
    if name is None:
        return "-"
    local_disk = host.canonical.get(name)
    if local_disk is None or local not in ("true", "false"):
        return "unknown"
    return "agree" if _flag(local_disk) == local else "disagree"


def _element_kind(lun: LunReading) -> str:
    """計画書 2.2 の規則で、ホストで修飾する要素（host）か、修飾しない要素（shared）か。"""
    element = device_element(lun.canonical_name or "", host_moid="-", local=lun.local_disk)
    return "host" if element.startswith("-/") else "shared"


def _bool(token: str) -> bool | None:
    return {"true": True, "false": False}.get(token)


def _element_agreement(
    host: HostStorage | None, host_moid: str, disk: str, found: str | None, local: str
) -> str:
    """ホスト側（canonicalName と localDisk）とデータストア側（diskName と VmfsVolume.local）に
    同じ規則（device_element）を当てて、同じ要素になるか。"""
    if host is None or found is None:
        return "-"
    host_side = device_element(found, host_moid=host_moid, local=host.canonical.get(found))
    datastore_side = device_element(disk, host_moid=host_moid, local=_bool(local))
    return "agree" if host_side == datastore_side else "disagree"


def report_hosts(
    label: str,
    hosts: dict[str, HostStorage],
    datastores: dict[str, DatastoreState],
    light: tuple[str, ...],
    full: tuple[str, ...],
    *,
    show_ids: bool,
) -> None:
    values = list(hosts.values())
    for name, read, seconds, sizes in (
        ("light", light, [h.light_seconds for h in values], [h.light_bytes for h in values]),
        ("full", full, [h.full_seconds for h in values], [h.full_bytes for h in values]),
    ):
        if not read:
            print(f"{label} host {name} {_NOT_READ}")
            continue
        print(f"{label} host {name} seconds {_distribution([s for s in seconds if s is not None], 3)}")
        print(f"{label} host {name} json_bytes {_distribution([s for s in sizes if s is not None])}")
    if light:
        print(f"{label} host light {_LIGHT} {path_stats(h.light for h in values if h.light in _RETURNED)}")
    for path in full:
        print(f"{label} host full {path} {path_stats(h.full[path] for h in values if h.full_read)}")
    errors: Counter = Counter()
    for h in values:
        errors.update(h.errors)
    _print_counts(
        f"{label} host",
        Counter({(f"read={read}", "failed", f"error={name}"): n for (read, name), n in errors.items()}),
    )
    not_returned = sum(h.light == "not_returned" for h in values)
    if not_returned:
        print(f"{label} host read=light not_returned count={not_returned}")

    luns = [lun for h in values for lun in h.luns]
    _print_counts(
        f"{label} lun",
        Counter(
            (
                f"type={_label(lun.lun_type, _KNOWN['lun_type'])}",
                "local_disk=not_disk"
                if lun.lun_type is not None and lun.lun_type != "disk" and lun.local_disk is None
                else f"local_disk={_flag(lun.local_disk)}",
                "canonical_name="
                + (
                    (device_prefix(lun.canonical_name) or "other")
                    if lun.canonical_name
                    else "absent"
                ),
            )
            for lun in luns
        ),
    )
    _print_counts(
        f"{label} lun",
        Counter(
            (f"operational={_label(state, _KNOWN['operational'])}",)
            for lun in luns
            for state in lun.operational
        ),
    )
    _print_counts(f"{label} lun", Counter((f"policy={_label(lun.policy, _KNOWN['policy'])}",) for lun in luns))
    satp: Counter = Counter()
    for h in values:
        satp.update(h.satp)
    _print_counts(f"{label} lun", Counter({(f"satp={k}",): n for k, n in satp.items()}))
    print(f"{label} lun paths_per_lun {_distribution([len(lun.paths) for lun in luns])}")
    _print_counts(
        f"{label} lun",
        Counter(
            (f"element={_element_kind(lun)}",)
            for lun in luns
            if lun.lun_type == "disk" and lun.canonical_name
        ),
    )
    orphans = sum(lun.lun_type is None and lun.canonical_name is None for lun in luns)
    print(f"{label} lun multipath_without_scsi_lun count={orphans}")

    full_paths = [p for lun in luns for p in lun.paths]
    _print_counts(
        f"{label} path",
        Counter((f"full_state={_label(p.state, _KNOWN['path_state'])}",) for p in full_paths),
    )
    _print_counts(
        f"{label} path",
        Counter(
            (f"light_state={_label(state, _KNOWN['path_state'])}",)
            for h in values
            for state in (h.light_paths or {}).values()
        ),
    )
    fields: Counter = Counter()
    for h in values:
        fields.update(h.state_fields)
    _print_counts(
        f"{label} path",
        Counter({(f"state_field={s}", f"is_working_path={w}"): n for (s, w), n in fields.items()}),
    )
    names = [p.name for p in full_paths]
    _print_counts(f"{label} path", Counter((f"name_shape={_uid_shape(n)}",) for n in names))
    print(f"{label} path name_length {_distribution([len(n) for n in names])}")
    adapters: Counter = Counter()
    for h in values:
        adapters.update(h.adapters)
    _print_counts(
        f"{label} path",
        Counter({(f"adapter_key={p}", f"hba={m}"): n for (p, m), n in adapters.items()}),
    )
    transports: Counter = Counter()
    hbas: Counter = Counter()
    for h in values:
        transports.update(h.transports)
        hbas.update(h.hba_types)
    _print_counts(f"{label} path", Counter({(f"transport={k}",): n for k, n in transports.items()}))
    _print_counts(f"{label} hba", Counter({(f"type={k}",): n for k, n in hbas.items()}))

    same = different = light_only = full_only = state_differs = 0
    for h in values:
        if h.light_paths is None or not h.full_read:
            continue
        light_paths, full_paths_map = h.light_paths, h.full_paths()
        light_only += len(light_paths.keys() - full_paths_map.keys())
        full_only += len(full_paths_map.keys() - light_paths.keys())
        if light_paths.keys() == full_paths_map.keys():
            same += 1
        else:
            different += 1
        state_differs += sum(
            light_paths[n] != full_paths_map[n] for n in light_paths.keys() & full_paths_map.keys()
        )
    print(
        f"{label} light_full hosts_same={same} hosts_different={different}"
        f" light_only_paths={light_only} full_only_paths={full_only} state_differs={state_differs}"
        f" light_none={sum(h.light == 'none' for h in values)}"
        f" light_not_read={sum(h.light == _NOT_READ and h.full_read for h in values)}"
    )

    extents: Counter = Counter()
    unmatched: set[str] = set()
    for state in datastores.values():
        for disk in state.extents:
            for mount in state.mounts:
                host = hosts.get(mount.host)
                match, found = _match(disk, host)
                agreement = "-" if host is None else _local_agreement(host, found, state.vmfs_local)
                element = _element_agreement(host, mount.host, disk, found, state.vmfs_local)
                extents[f"match={match}", f"local_agreement={agreement}", f"element={element}"] += 1
                if match == "none":
                    unmatched.add(disk)
    _print_counts(f"{label} extent", extents)

    value_sizes: list[int] = []
    levels: Counter = Counter()
    for lun in luns:
        value = lun_value(lun, full_verified_at=_SAMPLE_TIME)
        value_sizes.append(len(encode(value).encode("utf-8")))
        levels[fit_lun_value(value)[1]] += 1
    print(f"{label} lun value_json_bytes {_distribution(value_sizes)}")
    print(
        f"{label} lun value_fit summary0={levels[0]} summary1={levels[1]} summary2={levels[2]}"
        f" limit={MAX_LUN_VALUE_BYTES}"
    )

    if show_ids:
        report_device_ids(label, values, unmatched)


def _is_device_id(name: str | None) -> bool:
    """出してよいデバイス ID か。ID の形（DEVICE_ID_PATTERN）はホスト名や IP アドレスも通すので、
    既知の接頭辞（naa. など）も見る。"""
    return bool(name) and device_prefix(name) is not None and DEVICE_ID_PATTERN.fullmatch(name or "") is not None


def report_device_ids(label: str, hosts: Iterable[HostStorage], unmatched: set[str]) -> None:
    """``--show-ids`` のときだけ、デバイス ID を出す。接頭辞と形に合わない値は出さず、
    ``id=other`` に数える。"""
    types: dict[str, set[str]] = {}
    host_counts: Counter = Counter()
    others = 0
    for host in hosts:
        names = set()
        for lun in host.luns:
            name = lun.canonical_name
            if not name:
                continue
            if not _is_device_id(name):
                others += 1
                continue
            types.setdefault(name, set()).add(_label(lun.lun_type, _KNOWN["lun_type"]))
            names.add(name)
        host_counts.update(names)
    for name in sorted(types):
        print(f"{label} device id={name} lun_type={','.join(sorted(types[name]))} hosts={host_counts[name]}")
    for name in sorted(unmatched):
        if _is_device_id(name):
            print(f"{label} device unmatched_extent id={name}")
        else:
            others += 1
    if others:
        print(f"{label} device id=other count={others}")


_RETURNED = frozenset({"value", "none", "empty", "missing", "absent"})


@dataclass(slots=True)
class Sample:
    hosts: dict[str, HostStorage] = field(default_factory=dict)
    datastores: dict[str, DatastoreState] = field(default_factory=dict)


def list_hosts(content: Any) -> dict[str, str]:
    """ホストの moid と接続の状態（既知の値か other）。moid は表示しない。"""
    rows, _ = read_overview(content, {vim.HostSystem: (_CONNECTION,)}, deadline=_NO_DEADLINE)
    return {
        row.ref._moId: _label(row.get(_CONNECTION), _KNOWN["connection"])
        for row in rows
        if row.ref._wsdlName == "HostSystem"
    }


def connected(hosts: dict[str, str]) -> list[str]:
    return sorted(moid for moid, state in hosts.items() if state == "connected")


@dataclass(frozen=True, slots=True)
class Accepted:
    light: tuple[str, ...]
    full: tuple[str, ...]
    datastore: tuple[str, ...]

    def empty(self) -> bool:
        return not (self.light or self.full or self.datastore)


def check_paths(content: Any, hosts: list[str]) -> Accepted:
    """パスを 1 つずつ読み、受け付けられたパスだけを返す。

    ホストのパスは接続中の 1 台だけで確かめる（全ホストの full を読まない）。パスが拒まれた例外
    だけを外し、接続や権限などほかの例外は外へ投げて止める。
    """
    accepted: dict[str, list[str]] = {"light": [], "full": [], "datastore": []}
    if hosts:
        for group, paths in (("light", HOST_LIGHT_PATHS), ("full", HOST_FULL_PATHS)):
            for path in paths:
                row, _, error = _read_one(content, hosts[0], (path,))
                if isinstance(error, _REJECTED_PATH_ERRORS):
                    print(f"path HostSystem {path} {_type_name(error)}")
                    continue
                if error is not None:
                    raise error
                print(f"path HostSystem {path} ok")
                accepted[group].append(path)
    else:
        print("path HostSystem not_checked connected_hosts=0")
    for path in DATASTORE_PATHS:
        try:
            rows, _ = read_overview(
                content,
                {vim.Datastore: ("name",) if path == "name" else ("name", path)},
                deadline=_NO_DEADLINE,
            )
        except _REJECTED_PATH_ERRORS as exc:
            print(f"path Datastore {path} {_type_name(exc)}")
        else:
            print(f"path Datastore {path} ok {path_stats(classify(row, path) for row in rows)}")
            accepted["datastore"].append(path)
    return Accepted(
        tuple(accepted["light"]), tuple(accepted["full"]), tuple(accepted["datastore"])
    )


def sample(content: Any, accepted: Accepted, label: str, *, show_ids: bool) -> Sample:
    hosts = list_hosts(content)
    targets = connected(hosts)
    print(f"{label} hosts total={len(hosts)} connected={len(targets)}")
    _print_counts(f"{label} hosts", Counter((f"connection={state}",) for state in hosts.values()))
    result = Sample(datastores=sample_datastores(content, accepted.datastore, label))
    for moid in targets:
        result.hosts[moid] = read_host(content, moid, accepted.light, accepted.full)
    report_hosts(
        label, result.hosts, result.datastores, accepted.light, accepted.full, show_ids=show_ids
    )
    return result


def _path_states(sample: Sample) -> dict[tuple[str, str], str | None]:
    """ホストとパスの名前ごとの状態。light があればそれを、無ければ full を使う。"""
    states: dict[tuple[str, str], str | None] = {}
    for moid, host in sample.hosts.items():
        source = host.light_paths if host.light_paths is not None else host.full_paths()
        for name, state in source.items():
            states[moid, name] = state
    return states


def compare(before: Sample, after: Sample, label: str) -> None:
    """2 回の読み取りの差を数える（パスの状態・LUN の operational・データストアとマウントの到達）。"""
    hosts = before.hosts.keys() & after.hosts.keys()
    old, new = _path_states(before), _path_states(after)
    common = old.keys() & new.keys()
    print(
        f"{label} compared hosts={len(hosts)} paths={len(common)}"
        f" paths_only_before={len(old.keys() - new.keys())}"
        f" paths_only_after={len(new.keys() - old.keys())}"
    )
    transitions = Counter(
        (
            _label(old[key], _KNOWN["path_state"]),
            _label(new[key], _KNOWN["path_state"]),
        )
        for key in common
        if old[key] != new[key]
    )
    print(f"{label} changed path.state count={sum(transitions.values())}")
    for (a, b), count in sorted(transitions.items()):
        print(f"{label} transition path.state {a}->{b} count={count}")

    def operational(sample: Sample) -> dict[tuple[str, str], tuple[str, ...]]:
        return {
            (moid, lun.key or ""): lun.operational
            for moid, host in sample.hosts.items()
            if host.full_read
            for lun in host.luns
        }

    old_op, new_op = operational(before), operational(after)
    changed_op = sum(old_op[k] != new_op[k] for k in old_op.keys() & new_op.keys())
    print(f"{label} changed lun.operational count={changed_op}")
    datastores = before.datastores.keys() & after.datastores.keys()
    changed_ds = sum(
        before.datastores[k].accessible != after.datastores[k].accessible for k in datastores
    )
    print(f"{label} changed datastore.accessible count={changed_ds}")

    def mounts(sample: Sample) -> dict[tuple[str, str], str]:
        return {
            (moid, m.host): m.accessible
            for moid, state in sample.datastores.items()
            for m in state.mounts
        }

    old_m, new_m = mounts(before), mounts(after)
    changed_m = sum(old_m[k] != new_m[k] for k in old_m.keys() & new_m.keys())
    print(f"{label} changed mount.accessible count={changed_m}")


def _wait(si: Any, seconds: int) -> None:
    """``seconds`` 秒待つ。途中で CurrentTime を呼び、セッションを保つ。"""
    remaining = seconds
    while remaining > 0:
        chunk = min(_KEEPALIVE_SECONDS, remaining)
        sleep(chunk)
        remaining -= chunk
        if remaining > 0:
            si.CurrentTime()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("vcenter_name", help="登録済みの vCenter の名前")
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=300,
        help="読み取りの間隔（既定 300 秒。0 なら待たない）",
    )
    parser.add_argument(
        "--reads",
        type=int,
        default=3,
        help="読む回数（既定 3、最小 2）。既定の 3 回・300 秒では約 10 分かかる",
    )
    parser.add_argument("--once", action="store_true", help="1 回だけ読み、差を比べない")
    parser.add_argument(
        "--show-ids",
        action="store_true",
        help="デバイス ID（canonicalName と extent の diskName）も出す。ほかの名前は出さない",
    )
    args = parser.parse_args(argv)
    if args.interval_seconds < 0:
        parser.error("--interval-seconds は 0 以上にしてください。")
    if args.reads < 2:
        parser.error("--reads は 2 以上にしてください（1 回だけなら --once）。")
    reads = 1 if args.once else args.reads
    try:
        settings = get_settings()
        bind_settings(settings)
        center = asyncio.run(_find_vcenter(args.vcenter_name, settings))
        if center is None:
            print("登録済みの vCenter が見つかりません。", file=sys.stderr)
            return 1
        si = _connect(center, settings)
        try:
            content = si.RetrieveContent()
            accepted = check_paths(content, connected(list_hosts(content)))
            if accepted.empty():
                print("パスを 1 つも読めなかったため、ここで止めます。", file=sys.stderr)
                return 1
            samples = [sample(content, accepted, "read1", show_ids=args.show_ids)]
            for index in range(2, reads + 1):
                _wait(si, args.interval_seconds)
                samples.append(sample(content, accepted, f"read{index}", show_ids=False))
            for index in range(1, len(samples)):
                compare(samples[index - 1], samples[index], f"read{index}->read{index + 1}")
        finally:
            disconnect(si)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(_type_name(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
