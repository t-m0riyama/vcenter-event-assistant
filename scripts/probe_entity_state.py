"""登録済みの vCenter で VM とホストの状態を読み、パス・件数・大きさ・時間だけを表示する。

Issue #564 の PR B（計画書 docs/plans/2026-12-08-entity-state.md の 9 章）。
Issue #561 で、ホストとデータストアの overallStatus と、``--sensors`` でホストのセンサー
（runtime.healthSystemRuntime）の件数・種類・状態の分布・大きさ・時間を足した（計画書 3.7 節）。
Issue #565 で、``--time`` でホストと vCenter の時刻の差と NTP の設定を、本体と同じ読み取り
（HostTimeRead）で読み、差の分布・往復の最大・NTP サーバーの数と動作の分布・時間を足した（3.8 節）。
NTP サーバーの名前は出さない。
Issue #565 の 2 つ目で、``--expirations`` でホストの証明書・ライセンスの割り当て・vCenter の TLS の
証明書を本体と同じ読み取り（HostCertificateRead・VCenterRead）で読み、台数・残りの日数の分布・status の
分布・割り当ての件数・properties のキーの名前・時間を足した（3.9 節）。ライセンスキーとライセンスの
名前は出さない。評価版の判定を実機で確かめるため、editionKey の分布（eval と一致・それ以外・eval を含む
の件数）、properties のキーごとの値の型の名前とどちらの側にあるか、Evaluation の真偽の件数も出す
（editionKey と properties の値そのものは出さない）。
Issue #567 で、``--pnic`` で接続中のホストの物理 NIC だけを本体と同じ読み取り（read_host_pnics）で読み、
NIC の数・linkSpeed の返り方・速度ごとの数・大きさ・要求の時間・セッションが続くか・2 回の差を出す。行の頭の
[8-7] などは、計画書 docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md の章と項目の番号。装置名は出さない。
- 本体のチェックアウト（.env と DB があるところ）を作業ディレクトリにして動かす。
- vCenter にもアプリの DB にも書き込まない（DB は読み取り専用で開く）。
- 対象の名前、moid、スナップショットの名前、ホスト名、センサーの名前は出さない。値は既知の
  列挙値だけを出し、ほかは other にまとめる。センサーの種類だけは、除外リストに当たるもの（本体が
  要素にしないもの）を excluded、列挙値に無いが本体が記録するものを unlisted として数える（どちらも
  値は出さない。列挙値の other と混ぜない）。type_groups の行に、列挙値・unlisted・excluded の合計を出す。
- 既定では 300 秒おきに 3 回読むので、終わるまで約 10 分かかる。
"""

from __future__ import annotations

import argparse
import asyncio
import math
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any

from pyVmomi import vim, vmodl

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.connection import disconnect
from vcenter_event_assistant.collectors.config_values import encode
from vcenter_event_assistant.collectors.entity_state import (
    ENTITY_STATE_PATHS,
    HOST_SENSOR_PATHS,
    SENSOR_PAGE_SIZE,
    ExpirationSample,
    is_non_hardware_sensor_type,
    HostReadOutcome,
    LicensePropertyProfile,
    connected_hosts as app_connected_hosts,
    normalize_health_runtime,
    read_entity_states,
    read_expiration_rows,
    read_health_rows,
    read_time_rows,
)
from vcenter_event_assistant.collectors.inventory import read_inventory
from vcenter_event_assistant.collectors.inventory_config import (
    PropertyRow,
    read_overview,
)
from vcenter_event_assistant.collectors.pnic_state import PNIC_PATH, PnicRead, read_host_pnics
from vcenter_event_assistant.services.entity_state_judgement import expiry_state
from vcenter_event_assistant.services.inventory import _TAIL_READ_FRACTION
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

if TYPE_CHECKING or __package__:
    from ._probe_vcenter import (
        LimitedRead,
        _find_vcenter,
        distribution,
        json_size,
        limited_read,
        session_key,
        session_status,
        connect as _connect,
    )
else:
    from _probe_vcenter import (
        LimitedRead,
        _find_vcenter,
        distribution,
        json_size,
        limited_read,
        session_key,
        session_status,
        connect as _connect,
    )

_NO_DEADLINE = float("inf")
MAX_SNAPSHOT_DEPTH = 64
_MAX_DIFF_VALUES = 20
# 待ちの間にセッションが切れないよう、この間隔で CurrentTime を呼ぶ。
_KEEPALIVE_SECONDS = 60
# パスごとの確かめで外してよい例外（パスや型を vCenter が受け付けなかった）。それ以外は止める。
_REJECTED_PATH_ERRORS = (vmodl.query.InvalidProperty, vmodl.fault.InvalidType)
# 道具だけで読むパス。guest.guestState は GuestInfo の必須の項目なので、入れ子のパスの返り方を
# これと並べて数え、親の guest が未設定のときの返り方を見分ける材料にする（vcsim では
# guestState が返らずに toolsRunningStatus だけが返ったので、親の有無とはみなさない）。
_PROBE_ONLY_PATHS: dict[Any, tuple[str, ...]] = {
    vim.VirtualMachine: ("guest.guestState",)
}

_POWER = "runtime.powerState"
_CONNECTION = "runtime.connectionState"
_TEMPLATE = "summary.config.template"
_TOOLS_RUNNING = "guest.toolsRunningStatus"
_TOOLS_VERSION = "guest.toolsVersionStatus2"
_HEARTBEAT = "guestHeartbeatStatus"
_GUEST_STATE = "guest.guestState"
_SNAPSHOT = "snapshot"
_BOOT = "runtime.bootTime"
_MAINTENANCE = "runtime.inMaintenanceMode"
_OVERALL = "overallStatus"
_HEALTH = HOST_SENSOR_PATHS[0]
_NOT_READ = "not_read"
# シリアル番号らしい部分（数字を含む 8 文字以上の英数字の並び）。名前そのものは出さず、件数だけ。
_SERIAL_LIKE = re.compile(r"(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{8,}")


def _enum(kind: Any) -> set[str]:
    return {str(value) for value in kind.values}


_KNOWN = {
    _POWER: _enum(vim.VirtualMachine.PowerState),
    "vm_connection": _enum(vim.VirtualMachine.ConnectionState),
    "host_connection": _enum(vim.HostSystem.ConnectionState),
    _HEARTBEAT: _enum(vim.ManagedEntity.Status),
    _TOOLS_RUNNING: _enum(vim.vm.GuestInfo.ToolsRunningStatus),
    _TOOLS_VERSION: _enum(vim.vm.GuestInfo.ToolsVersionStatus),
    _GUEST_STATE: _enum(vim.vm.GuestInfo.GuestState),
    _OVERALL: _enum(vim.ManagedEntity.Status),
    "sensor_type": _enum(vim.host.NumericSensorInfo.SensorType),
    "sensor_health": _enum(vim.host.NumericSensorInfo.HealthState),
    # HostHardwareElementStatus（Unknown など先頭が大文字）。正規化と同じく小文字で比べる。
    "hardware_status": {value.lower() for value in _enum(vim.host.HardwareStatusInfo.Status)},
}
# 戻り（A→B→A）を数えるキーと、VmState の属性の対応。
_FLICKER_KEYS = (
    ("vm.heartbeat", "heartbeat"),
    ("vm.tools.running", "tools_running"),
    ("vm.tools.version", "tools_version"),
)


def probe_paths() -> dict[Any, tuple[str, ...]]:
    """本体と共有するパスに、道具だけで読むパスを後ろに足した一覧。"""
    return {
        kind: paths + _PROBE_ONLY_PATHS.get(kind, ())
        for kind, paths in ENTITY_STATE_PATHS.items()
    }


def classify(row: PropertyRow, path: str, read: set[str] | None = None) -> str:
    """パスの返り方。読んでいないパスは not_read、次に missingSet を見る
    （PropertyRow.get は missingSet と propSet に無いことを、どちらも None にするため）。"""
    if read is not None and path not in read:
        return _NOT_READ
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


def path_stats(rows: Iterable[PropertyRow], path: str) -> str:
    counts = Counter(classify(row, path) for row in rows)
    present = counts["value"] + counts["none"] + counts["empty"]
    return (
        f"propSet={present} missingSet={counts['missing']} absent={counts['absent']}"
        f" none={counts['none']} empty_array={counts['empty']}"
    )


def _token(
    row: PropertyRow, path: str, read: set[str], known: set[str] | None = None
) -> str:
    """値を出してよい文字列にする。既知の列挙値でなければ other。"""
    kind = classify(row, path, read)
    if kind != "value":
        return kind
    value = row.props[path]
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    return text if known is not None and text in known else "other"


def count_snapshots(info: Any) -> tuple[int, bool]:
    """スナップショットの木の節の数と、深さの上限で打ち切ったか。"""
    stack = [(tree, 1) for tree in getattr(info, "rootSnapshotList", None) or ()]
    count = 0
    truncated = False
    while stack:
        tree, depth = stack.pop()
        if depth > MAX_SNAPSHOT_DEPTH:
            truncated = True
            continue
        count += 1
        stack.extend(
            (child, depth + 1) for child in getattr(tree, "childSnapshotList", None) or ()
        )
    return count, truncated


@dataclass(frozen=True, slots=True)
class VmState:
    connection: str
    power: str
    heartbeat: str
    tools_running: str
    tools_version: str
    guest_state: str
    guest_state_returned: str
    nested_running: str
    snapshot_returned: str
    snapshot_count: int
    snapshot_truncated: bool


@dataclass(frozen=True, slots=True)
class HostState:
    connection: str
    maintenance: str
    boot_returned: str
    boot_time: datetime | None
    overall: str = _NOT_READ


@dataclass(slots=True)
class Sample:
    # moid は突き合わせにだけ使い、表示しない。
    vms: dict[str, VmState] = field(default_factory=dict)
    hosts: dict[str, HostState] = field(default_factory=dict)
    # データストアの overallStatus（既知の値か other など）。
    datastores: dict[str, str] = field(default_factory=dict)
    templates: int = 0
    # 種類ごとの、受け付けられて読んだパス。
    paths: dict[Any, tuple[str, ...]] = field(default_factory=dict)


def _vm_state(row: PropertyRow, read: set[str]) -> VmState:
    snapshot = classify(row, _SNAPSHOT, read)
    count, truncated = 0, False
    if snapshot == "value":
        count, truncated = count_snapshots(row.props[_SNAPSHOT])
        if count == 0:
            # SnapshotInfo はあるが節が 0。パスの行の empty_array（空の配列）とは別に数える。
            snapshot = "zero_nodes"
    return VmState(
        connection=_token(row, _CONNECTION, read, _KNOWN["vm_connection"]),
        power=_token(row, _POWER, read, _KNOWN[_POWER]),
        heartbeat=_token(row, _HEARTBEAT, read, _KNOWN[_HEARTBEAT]),
        tools_running=_token(row, _TOOLS_RUNNING, read, _KNOWN[_TOOLS_RUNNING]),
        tools_version=_token(row, _TOOLS_VERSION, read, _KNOWN[_TOOLS_VERSION]),
        guest_state=_token(row, _GUEST_STATE, read, _KNOWN[_GUEST_STATE]),
        guest_state_returned=classify(row, _GUEST_STATE, read),
        nested_running=classify(row, _TOOLS_RUNNING, read),
        snapshot_returned=snapshot,
        snapshot_count=count,
        snapshot_truncated=truncated,
    )


def _host_state(row: PropertyRow, read: set[str]) -> HostState:
    boot = classify(row, _BOOT, read)
    value = row.props.get(_BOOT) if boot == "value" else None
    return HostState(
        connection=_token(row, _CONNECTION, read, _KNOWN["host_connection"]),
        maintenance=_token(row, _MAINTENANCE, read),
        boot_returned=boot,
        boot_time=as_utc(value) if isinstance(value, datetime) else None,
        overall=_token(row, _OVERALL, read, _KNOWN[_OVERALL]),
    )


def _is_template(row: PropertyRow) -> bool:
    return row.ref._wsdlName == "VirtualMachine" and bool(row.get(_TEMPLATE))


def summarize(
    rows: Iterable[PropertyRow], paths: dict[Any, tuple[str, ...]]
) -> Sample:
    """読んだ行をまとめる。``paths`` に無いパスは not_read として扱う。"""
    sample = Sample(paths=dict(paths))
    read = {kind._wsdlName: set(attrs) for kind, attrs in paths.items()}
    for row in rows:
        kind = row.ref._wsdlName
        if kind == "VirtualMachine":
            if _is_template(row):
                sample.templates += 1
                continue
            sample.vms[row.ref._moId] = _vm_state(row, read.get(kind, set()))
        elif kind == "HostSystem":
            sample.hosts[row.ref._moId] = _host_state(row, read.get(kind, set()))
        elif kind == "Datastore":
            sample.datastores[row.ref._moId] = _token(
                row, _OVERALL, read.get(kind, set()), _KNOWN[_OVERALL]
            )
    return sample


def _print_counts(prefix: str, counts: Counter) -> None:
    for key, count in sorted(counts.items()):
        print(f"{prefix} {' '.join(key)} count={count}")


def report(label: str, rows: list[PropertyRow], sample: Sample) -> None:
    """1 回の読み取りの集計を出す。名前と moid は出さない。テンプレートは数えない。"""
    print(f"{label} VirtualMachine templates={sample.templates}")
    targets = [row for row in rows if not _is_template(row)]
    for kind, paths in probe_paths().items():
        kind_rows = [row for row in targets if row.ref._wsdlName == kind._wsdlName]
        read = sample.paths.get(kind, ())
        for path in paths:
            if path == "name":
                continue
            if path not in read:
                print(f"{label} {kind._wsdlName} {path} {_NOT_READ}")
                continue
            print(f"{label} {kind._wsdlName} {path} {path_stats(kind_rows, path)}")

    vms = sample.vms.values()
    for name in ("heartbeat", "tools_running", "tools_version", "guest_state"):
        _print_counts(
            f"{label} vm",
            Counter(
                (
                    f"connection={vm.connection}",
                    f"power={vm.power}",
                    f"{name}={getattr(vm, name)}",
                )
                for vm in vms
            ),
        )
    _print_counts(
        label, Counter((f"tools_version={vm.tools_version}",) for vm in vms)
    )
    _print_counts(
        f"{label} nested",
        Counter(
            (
                f"{_GUEST_STATE}={vm.guest_state_returned}",
                f"{_TOOLS_RUNNING}={vm.nested_running}",
            )
            for vm in vms
        ),
    )
    _print_counts(
        f"{label} snapshot",
        Counter(
            (f"connection={vm.connection}", f"returned={vm.snapshot_returned}")
            for vm in vms
        ),
    )
    counts = [vm.snapshot_count for vm in vms]
    print(
        f"{label} snapshot vms_with={sum(c > 0 for c in counts)}"
        f" snapshots_total={sum(counts)} max_per_vm={max(counts, default=0)}"
        f" depth_truncated={sum(vm.snapshot_truncated for vm in vms)}"
    )
    _print_counts(
        f"{label} host",
        Counter(
            (
                f"connection={host.connection}",
                f"maintenance={host.maintenance}",
                f"boot_time={host.boot_returned}",
            )
            for host in sample.hosts.values()
        ),
    )
    _print_counts(
        f"{label} host",
        Counter((f"overall_status={host.overall}",) for host in sample.hosts.values()),
    )
    _print_counts(
        f"{label} datastore",
        Counter((f"overall_status={status}",) for status in sample.datastores.values()),
    )


def _seconds(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _print_diffs(prefix: str, diffs: list[float]) -> None:
    if not diffs:
        return
    diffs = sorted(diffs)
    values = ",".join(_seconds(diff) for diff in diffs[:_MAX_DIFF_VALUES])
    print(f"{prefix} host.boot diff_seconds max={_seconds(diffs[-1])} values={values}")


def _boot_changes(before: Sample, after: Sample) -> tuple[list[float], int]:
    """bootTime の値どうしの変化の差（秒）と、返り方の変化（value↔none など）の件数。"""
    returned = 0
    diffs: list[float] = []
    for moid in before.hosts.keys() & after.hosts.keys():
        old, new = before.hosts[moid], after.hosts[moid]
        if old.boot_time is not None and new.boot_time is not None:
            if old.boot_time != new.boot_time:
                diffs.append(abs((new.boot_time - old.boot_time).total_seconds()))
        elif old.boot_returned != new.boot_returned:
            returned += 1
    return diffs, returned


def _print_boot(label: str, before: Sample, after: Sample) -> list[float]:
    diffs, returned = _boot_changes(before, after)
    print(f"{label} changed host.boot.value count={len(diffs)}")
    print(f"{label} changed host.boot.returned count={returned}")
    _print_diffs(label, diffs)
    return diffs


def compare(before: Sample, after: Sample, label: str) -> list[float]:
    """隣どうしの 2 回の差を数え、bootTime の差の秒数を返す。

    ちらつきと電源の操作を分けるため、電源の変化の有無で分ける。
    """
    vms = before.vms.keys() & after.vms.keys()
    hosts = before.hosts.keys() & after.hosts.keys()
    print(
        f"{label} compared vms={len(vms)} hosts={len(hosts)}"
        f" vms_only_before={len(before.vms.keys() - after.vms.keys())}"
        f" vms_only_after={len(after.vms.keys() - before.vms.keys())}"
        f" hosts_only_before={len(before.hosts.keys() - after.hosts.keys())}"
        f" hosts_only_after={len(after.hosts.keys() - before.hosts.keys())}"
    )
    changed: Counter[str] = Counter()
    transitions: Counter[tuple[str, str]] = Counter()
    for moid in vms:
        old, new = before.vms[moid], after.vms[moid]
        power = "yes" if old.power != new.power else "no"
        changed["vm.power"] += power == "yes"
        for key, attr in _FLICKER_KEYS:
            old_value, new_value = getattr(old, attr), getattr(new, attr)
            if old_value != new_value:
                changed[f"{key} power_changed={power}"] += 1
                transitions[
                    f"{key} power_changed={power}", f"{old_value}->{new_value}"
                ] += 1
        changed["vm.snapshots"] += (old.snapshot_returned, old.snapshot_count) != (
            new.snapshot_returned,
            new.snapshot_count,
        )
    keys = ["vm.power"]
    for key, _ in _FLICKER_KEYS:
        keys += [f"{key} power_changed=no", f"{key} power_changed=yes"]
    for key in [*keys, "vm.snapshots"]:
        print(f"{label} changed {key} count={changed[key]}")
    for (key, change), count in sorted(transitions.items()):
        print(f"{label} transition {key} {change} count={count}")

    diffs = _print_boot(label, before, after)
    maintenance = sum(
        before.hosts[moid].maintenance != after.hosts[moid].maintenance
        for moid in hosts
    )
    connection = sum(
        before.hosts[moid].connection != after.hosts[moid].connection for moid in hosts
    )
    overall = sum(
        before.hosts[moid].overall != after.hosts[moid].overall for moid in hosts
    )
    datastores = before.datastores.keys() & after.datastores.keys()
    datastore_overall = sum(
        before.datastores[moid] != after.datastores[moid] for moid in datastores
    )
    print(f"{label} changed host.maintenance count={maintenance}")
    print(f"{label} changed host.connection count={connection}")
    print(f"{label} changed host.overall_status count={overall}")
    print(
        f"{label} changed datastore.overall_status count={datastore_overall}"
        f" compared={len(datastores)}"
    )
    return diffs


def _print_reverts(samples: Sequence[Sample]) -> None:
    """続く 3 回で、変わった後に次の回で元の値に戻った（A→B→A）件数を数える。"""
    reverted: Counter[str] = Counter()
    windows = max(len(samples) - 2, 0)
    for first, middle, last in zip(samples, samples[1:], samples[2:], strict=False):
        for moid in first.vms.keys() & middle.vms.keys() & last.vms.keys():
            a, b, c = first.vms[moid], middle.vms[moid], last.vms[moid]
            power = "yes" if len({a.power, b.power, c.power}) > 1 else "no"
            for key, attr in _FLICKER_KEYS:
                old, mid, new = getattr(a, attr), getattr(b, attr), getattr(c, attr)
                if old != mid and new == old:
                    reverted[f"{key} power_changed={power}"] += 1
    print(f"reverted windows={windows}")
    for key, _ in _FLICKER_KEYS:
        for power in ("no", "yes"):
            name = f"{key} power_changed={power}"
            print(f"reverted {name} count={reverted[name]}")


def compare_all(samples: Sequence[Sample]) -> None:
    """隣どうしの差、戻りの件数、bootTime の差（すべての隣どうしと、最初と最後）を出す。"""
    diffs: list[float] = []
    for index in range(1, len(samples)):
        diffs += compare(
            samples[index - 1], samples[index], f"read{index}->read{index + 1}"
        )
    _print_reverts(samples)
    if diffs:
        _print_diffs("adjacent", diffs)
    else:
        print("adjacent host.boot diff_seconds none")
    _print_boot(f"first_last read1->read{len(samples)}", samples[0], samples[-1])


def check_paths(content: Any) -> dict[Any, tuple[str, ...]]:
    """パスを 1 つずつ読み、受け付けられたパスだけの一覧を返す。

    パスが拒まれた例外だけを外す。接続やセッションの例外は外へ投げ、そこで止める。
    """
    accepted: dict[Any, list[str]] = {}
    for kind, attrs in probe_paths().items():
        for path in attrs:
            try:
                rows, _ = read_overview(
                    content,
                    {kind: ("name",) if path == "name" else ("name", path)},
                    deadline=_NO_DEADLINE,
                )
            except _REJECTED_PATH_ERRORS as exc:
                print(f"path {kind._wsdlName} {path} {type(exc).__name__}")
            else:
                print(f"path {kind._wsdlName} {path} ok {path_stats(rows, path)}")
                accepted.setdefault(kind, []).append(path)
    return {kind: tuple(attrs) for kind, attrs in accepted.items()}


def _size_by_type(label: str, rows: list[PropertyRow]) -> None:
    by_type: dict[str, list[dict]] = {"HostSystem": [], "VirtualMachine": []}
    for row in rows:
        by_type.setdefault(row.ref._wsdlName, []).append(row.props)
    for kind, props in sorted(by_type.items()):
        print(f"{label} {kind} objects={len(props)} bytes={json_size(props)}")


def sample(content: Any, paths: dict[Any, tuple[str, ...]], label: str) -> Sample:
    start = monotonic()
    rows, _ = read_overview(content, paths, deadline=_NO_DEADLINE)
    print(f"{label} seconds={monotonic() - start:.3f}")
    _size_by_type(label, rows)
    result = summarize(rows, paths)
    report(label, rows, result)
    return result


# --- センサー（Issue #561）。本体と同じ別の要求（ページ分け）と正規化を使う -------------


@dataclass(slots=True)
class HostHealth:
    """1 台のホストのセンサーの集計。名前と要素は突き合わせにだけ使い、表示しない。"""

    returned: str
    system_info: str = "none"
    numeric: int = 0
    with_id: int = 0
    hardware_info: bool = False
    hardware: Counter = field(default_factory=Counter)
    types: Counter = field(default_factory=Counter)
    healths: Counter = field(default_factory=Counter)
    duplicates: int = 0
    dropped: int = 0
    max_name: int = 0
    serial_like: int = 0
    value_bytes: list[int] = field(default_factory=list)
    # 要素 → (状態, 読み値)。差の比べにだけ使う。
    elements: dict[str, tuple[Any, Any]] = field(default_factory=dict)


@dataclass(slots=True)
class SensorSample:
    hosts: dict[str, HostHealth] = field(default_factory=dict)
    complete: bool = True


def _known(value: Any, known: set[str]) -> str:
    if value is None:
        return "none"
    return str(value) if str(value) in known else "other"


def _sensor_type(value: Any) -> str:
    """列挙値はそのまま。除外リストに当たる種類は excluded（本体は要素にせず件数だけを残す）、
    列挙値に無いが本体が記録する種類は unlisted（値は出さない）。"""
    if value is None:
        return "none"
    if is_non_hardware_sensor_type(value):
        return "excluded"
    return str(value) if str(value) in _KNOWN["sensor_type"] else "unlisted"


def _key(description: Any) -> str | None:
    key = getattr(description, "key", None)
    return str(key).lower() if key is not None else None


def host_health(row: PropertyRow) -> HostHealth:
    kind = classify(row, _HEALTH)
    health = HostHealth(returned=kind)
    if kind != "value":
        return health
    runtime = row.props[_HEALTH]
    system = getattr(runtime, "systemHealthInfo", None)
    sensors = list(getattr(system, "numericSensorInfo", None) or ()) if system else []
    health.system_info = "value" if system is not None else "none"
    health.numeric = len(sensors)
    for info in sensors:
        name = str(getattr(info, "name", None) or "")
        health.with_id += bool(getattr(info, "id", None))
        health.max_name = max(health.max_name, len(name))
        health.serial_like += bool(_SERIAL_LIKE.search(name))
        health.types[_sensor_type(getattr(info, "sensorType", None))] += 1
        health.healths[
            _known(_key(getattr(info, "healthState", None)), _KNOWN["sensor_health"])
        ] += 1
    hardware = getattr(runtime, "hardwareStatusInfo", None)
    health.hardware_info = hardware is not None
    for category, attr in (
        ("memory", "memoryStatusInfo"),
        ("cpu", "cpuStatusInfo"),
        ("storage", "storageStatusInfo"),
    ):
        for info in getattr(hardware, attr, None) or ():
            status = _known(_key(getattr(info, "status", None)), _KNOWN["hardware_status"])
            health.hardware[category, status] += 1
    reading = normalize_health_runtime(runtime)
    health.duplicates, health.dropped = reading.duplicates, reading.dropped
    for prefix, values in (("sensor", reading.sensors), ("hardware", reading.hardware)):
        for element, value in (values or {}).items():
            health.value_bytes.append(len(encode(value).encode("utf-8")))
            state = value.get("health", value.get("status"))
            health.elements[f"{prefix}:{element}"] = (state, value.get("reading"))
    return health


def summarize_sensors(rows: Iterable[PropertyRow], complete: bool = True) -> SensorSample:
    result = SensorSample(complete=complete)
    for row in rows:
        if row.ref._wsdlName == "HostSystem":
            result.hosts[row.ref._moId] = host_health(row)
    return result


def report_sensors(label: str, sample: SensorSample) -> None:
    """センサーの集計を出す。名前・moid・ホスト名・センサーの名前は出さない。"""
    hosts = list(sample.hosts.values())
    print(f"{label} sensors complete={'yes' if sample.complete else 'no'} hosts={len(hosts)}")
    _print_counts(f"{label} sensors", Counter((f"runtime={h.returned}",) for h in hosts))
    _print_counts(
        f"{label} sensors",
        Counter(
            (f"system_health_info={h.system_info}", f"zero={'yes' if h.numeric == 0 else 'no'}")
            for h in hosts
            if h.returned == "value"
        ),
    )
    print(f"{label} sensors numeric_per_host {distribution([h.numeric for h in hosts])}")
    print(
        f"{label} sensors with_id={sum(h.with_id for h in hosts)}"
        f" without_id={sum(h.numeric - h.with_id for h in hosts)}"
        f" duplicates={sum(h.duplicates for h in hosts)}"
        f" dropped={sum(h.dropped for h in hosts)}"
        f" max_name_length={max((h.max_name for h in hosts), default=0)}"
        f" serial_like_names={sum(h.serial_like for h in hosts)}"
    )
    _print_counts(
        f"{label} sensors", Counter((f"type={k}",) for h in hosts for k in h.types.elements())
    )
    types = Counter(k for h in hosts for k in h.types.elements())
    # 種類の比べ方を実機で見直す材料（列挙値にある・列挙値に無いが記録する・除外リストに当たる）。
    print(
        f"{label} sensors type_groups"
        f" enum={sum(c for k, c in types.items() if k in _KNOWN['sensor_type'])}"
        f" unlisted={types['unlisted']} excluded={types['excluded']}"
    )
    _print_counts(
        f"{label} sensors",
        Counter((f"health={k}",) for h in hosts for k in h.healths.elements()),
    )
    print(
        f"{label} hardware_status_info present={sum(h.hardware_info for h in hosts)}"
        f" absent={sum(not h.hardware_info for h in hosts if h.returned == 'value')}"
    )
    _print_counts(
        f"{label} hardware",
        Counter(
            (f"category={c}", f"status={st}")
            for h in hosts
            for (c, st) in h.hardware.elements()
        ),
    )
    sizes = [size for h in hosts for size in h.value_bytes]
    print(
        f"{label} rows elements={len(sizes)} value_bytes_max={max(sizes, default=0)}"
        f" value_bytes_total={sum(sizes)}"
    )


def compare_sensors(before: SensorSample, after: SensorSample, label: str) -> None:
    """読み値だけの変化と状態の変化を分けて数える（保存の負荷と変化の行の見積もり）。"""
    hosts = before.hosts.keys() & after.hosts.keys()
    reading = health = only_before = only_after = same = 0
    for moid in hosts:
        old, new = before.hosts[moid].elements, after.hosts[moid].elements
        only_before += len(old.keys() - new.keys())
        only_after += len(new.keys() - old.keys())
        for element in old.keys() & new.keys():
            if old[element][0] != new[element][0]:
                health += 1
            elif old[element][1] != new[element][1]:
                reading += 1
            else:
                same += 1
    print(
        f"{label} sensors compared_hosts={len(hosts)} health_changed={health}"
        f" reading_only_changed={reading} unchanged={same}"
        f" elements_only_before={only_before} elements_only_after={only_after}"
    )


def connected_hosts(sample: Sample) -> list[str]:
    """本体と同じく、接続中のホストだけのセンサーを読む。"""
    return sorted(moid for moid, host in sample.hosts.items() if host.connection == "connected")


def sample_sensors(content: Any, label: str, hosts: list[str]) -> SensorSample:
    start = monotonic()
    rows, complete = read_health_rows(content, hosts, deadline=_NO_DEADLINE)
    seconds = monotonic() - start
    pages = math.ceil(len(rows) / SENSOR_PAGE_SIZE) if rows else 0
    print(
        f"{label} sensors seconds={seconds:.3f} pages={pages} page_size={SENSOR_PAGE_SIZE}"
        f" bytes={json_size([row.props for row in rows])}"
    )
    result = summarize_sensors(rows, complete)
    report_sensors(label, result)
    return result


_NTP_POLICIES = frozenset({"on", "off", "automatic"})
_NTP_PROTOCOLS = frozenset({"ntp", "ptp"})


def _label(value: Any, known: frozenset[str]) -> str:
    if value is None:
        return "unknown"
    return value if value in known else "other"


def _flag_label(value: Any) -> str:
    return "unknown" if value is None else ("true" if value else "false")


def _seconds_of(value: Any) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def report_time(label: str, outcome: HostReadOutcome, *, seconds: float, threshold: int) -> None:
    """時刻の差と NTP の集計を出す。名前・moid・ホスト名・NTP サーバーの名前は出さない。"""
    times = [
        patch.values["host.time", ""]
        for patch in outcome.patches.values()
        if ("host.time", "") in patch.values
    ]
    ntps = [
        patch.values["host.ntp", ""]
        for patch in outcome.patches.values()
        if ("host.ntp", "") in patch.values
    ]
    print(
        f"{label} time hosts={outcome.hosts} time_read={len(times)} ntp_read={len(ntps)}"
        f" failed={len(outcome.failed)} deferred={len(outcome.deferred)} seconds={seconds:.3f}"
    )
    skews = sorted(abs(_seconds_of(value.get("skew_seconds"))) for value in times)
    over = sum(bool(value.get("exceeds")) for value in times)
    if skews:
        print(
            f"{label} time skew max_abs={skews[-1]:.2f} median_abs={skews[len(skews) // 2]:.2f}"
            f" over_threshold={over} threshold={threshold}"
        )
        rtt = max(_seconds_of(value.get("round_trip_seconds")) for value in times)
        print(f"{label} time round_trip_max={rtt:.3f}")
    else:
        print(f"{label} time skew max_abs=- median_abs=- over_threshold=0 threshold={threshold}")
        print(f"{label} time round_trip_max=-")
    _print_counts(
        f"{label} ntp",
        Counter(
            (f"server_count={'unknown' if v.get('server_count') is None else v['server_count']}",)
            for v in ntps
        ),
    )
    _print_counts(f"{label} ntp", Counter((f"running={_flag_label(v.get('running'))}",) for v in ntps))
    _print_counts(
        f"{label} ntp", Counter((f"protocol={_label(v.get('protocol'), _NTP_PROTOCOLS)}",) for v in ntps)
    )
    _print_counts(
        f"{label} ntp", Counter((f"policy={_label(v.get('policy'), _NTP_POLICIES)}",) for v in ntps)
    )
    _print_counts(
        f"{label} ntp", Counter((f"ptp_running={_flag_label(v.get('ptp_running'))}",) for v in ntps)
    )
    # 本体の警告は件数と例外の型の名前だけで、名前を含まない。
    for warning in outcome.warnings:
        print(f"{label} time warning {warning}")


def sample_time(content: Any, label: str, hosts: list[str], *, threshold: int) -> HostReadOutcome:
    """本体と同じ読み取り（HostTimeRead）で、接続中のホストの時刻と NTP を読む（上限の時間なし）。"""
    outcome, seconds = read_time_rows(
        content, hosts, deadline=_NO_DEADLINE, threshold_seconds=threshold
    )
    report_time(label, outcome, seconds=seconds, threshold=threshold)
    return outcome


_CERTIFICATE_STATUSES = frozenset(
    {"unknown", "good", "expiring", "expiringShortly", "expirationImminent", "expired"}
)
_LICENSE_TARGETS = frozenset({"vcenter", "host", "cluster", "other"})
# properties のキーの名前は出すが、長い名前は先頭だけ・数は上限まで（値は出さない）。
_MAX_PROPERTY_KEYS = 50
_PROPERTY_KEY_CHARS = 60


def _days_left(text: Any, now: datetime) -> int | None:
    if not isinstance(text, str):
        return None
    try:
        days_left, _ = expiry_state(datetime.fromisoformat(text), now, 1)
    except (ValueError, OverflowError):
        return None
    return days_left


def report_expirations(label: str, result: ExpirationSample, *, now: datetime) -> None:
    """証明書とライセンスの期限の集計を出す。

    名前・moid・ホスト名・ライセンスキー・ライセンスの名前は出さない。出すのは台数・残りの日数の
    分布・status の分布（既知の列挙値だけ、ほかは other）・件数・properties のキーの名前・時間。
    """
    certificates = result.certificates
    values = [
        patch.values["host.certificate", ""]
        for patch in certificates.patches.values()
        if ("host.certificate", "") in patch.values
    ]
    print(
        f"{label} expirations hosts={certificates.hosts} certificates_read={len(values)}"
        f" failed={len(certificates.failed)} seconds={result.seconds:.3f}"
    )
    left = sorted(d for d in (_days_left(v.get("not_after"), now) for v in values) if d is not None)
    if left:
        print(
            f"{label} certificate days_left min={left[0]} median={left[len(left) // 2]}"
            f" within_30={sum(d <= 30 for d in left)} expired={sum(d < 0 for d in left)}"
            f" without_not_after={len(values) - len(left)}"
        )
    else:
        print(
            f"{label} certificate days_left min=- median=- within_30=0 expired=0"
            f" without_not_after={len(values)}"
        )
    _print_counts(
        f"{label} certificate",
        Counter((f"status={_label(v.get('status'), _CERTIFICATE_STATUSES)}",) for v in values),
    )
    vcenter_values = next(iter(result.vcenter.patches.values()), None)
    found = vcenter_values.values if vcenter_values is not None else {}
    licenses = [value for (key, _), value in found.items() if key == "vcenter.license"]
    dated = [d for d in (_days_left(v.get("expires_at"), now) for v in licenses) if d is not None]
    print(
        f"{label} license assignments={result.assignments} recorded={len(licenses)}"
        f" dated={len(dated)} min_days_left={min(dated) if dated else '-'}"
        f" evaluation={sum(v.get('evaluation') is True for v in licenses)}"
    )
    _print_counts(
        f"{label} license",
        Counter((f"target={_label(v.get('target'), _LICENSE_TARGETS)}",) for v in licenses),
    )
    _print_counts(
        f"{label} license",
        Counter((f"expiration={_label(v.get('expiration'), frozenset({'date', 'none', 'unreadable'}))}",)
                for v in licenses),
    )
    summary = found.get(("vcenter.licenses", ""), {})
    print(f"{label} license unassigned={summary.get('unassigned', '-')}")
    keys = sorted(result.property_keys)
    shown = ",".join(key[:_PROPERTY_KEY_CHARS] for key in keys[:_MAX_PROPERTY_KEYS])
    print(f"{label} license property_keys count={len(keys)} names={shown or '-'}")
    report_license_profile(label, result.profile)
    certificate = found.get(("vcenter.certificate", ""))
    vc_left = _days_left(certificate.get("not_after"), now) if certificate else None
    print(
        f"{label} vcenter_certificate read={'true' if certificate else 'false'}"
        f" days_left={'-' if vc_left is None else vc_left}"
    )
    # 本体の警告は件数と例外の型の名前だけで、名前を含まない。
    for warning in (*certificates.warnings, *result.vcenter.warnings):
        print(f"{label} expirations warning {warning}")


def report_license_profile(label: str, profile: LicensePropertyProfile) -> None:
    """評価版の判定（editionKey が eval か）を実機で確かめるための集計を出す（レビュー C）。

    editionKey と properties の値そのものは出さない。出すのは件数・キーの名前・値の型の名前・
    キーが割り当て（assignment）とライセンス（license）のどちらの側にあったか、Evaluation の真偽の件数。
    """
    print(
        f"{label} license edition eval={profile.edition_eval} other={profile.edition_other}"
        f" contains_eval={profile.edition_contains_eval}"
    )
    for key in sorted(profile.property_types)[:_MAX_PROPERTY_KEYS]:
        types = ",".join(sorted(name[:_PROPERTY_KEY_CHARS] for name in profile.property_types[key]))
        sides = ",".join(sorted(profile.property_sides.get(key, ())))
        print(f"{label} license property name={key[:_PROPERTY_KEY_CHARS]} types={types} sides={sides or '-'}")
    values = profile.evaluation_values
    others = ",".join(
        f"{name.removeprefix('type=')[:_PROPERTY_KEY_CHARS]}:{count}"
        for name, count in sorted(values.items())
        if name.startswith("type=")
    )
    print(
        f"{label} license property_evaluation true={values.get('true', 0)} false={values.get('false', 0)}"
        f" other_types={others or '-'}"
    )


def sample_expirations(content: Any, label: str, hosts: list[str]) -> ExpirationSample:
    """本体と同じ読み取り（HostCertificateRead・VCenterRead）で読む（上限の時間なし）。

    割り当て先の種類を決めるため、関係の読み取り（本体と同じ read_inventory）で moid と種類を読む。
    """
    entities = {moid: obj.entity_type for moid, obj in read_inventory(content).objects.items()}
    result = read_expiration_rows(content, hosts, entities, deadline=_NO_DEADLINE)
    report_expirations(label, result, now=datetime.now(timezone.utc))
    return result


# --- 物理 NIC（Issue #567 の ②） ---

_PNIC_ITEMS = ("link", "speed_mb", "duplex", "configured_speed_mb", "configured_duplex", "max_speed_mb")


class _RecordingCollector:
    """本体の読み取りに渡し、要求ごとの時間と、返った生の値を控える。要求の中身は変えない。"""

    def __init__(self, collector: Any) -> None:
        self._collector = collector
        self.rows: dict[str, PropertyRow] = {}
        # 要求ごとの、ホストの数（続きのページは 0）、秒数、例外の型の名前。
        self.requests: list[tuple[int, float, str | None]] = []

    def _call(self, hosts: int, send: Callable[[], Any]) -> Any:
        started, error = monotonic(), None
        try:
            page = send()
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            self.requests.append((hosts, monotonic() - started, error))
        for item in page.objects if page is not None else ():
            self.rows[item.obj._moId] = PropertyRow(
                item.obj,
                {prop.name: prop.val for prop in item.propSet},
                {prop.path for prop in item.missingSet},
            )
        return page

    def RetrievePropertiesEx(self, *, specSet: Any, options: Any) -> Any:
        return self._call(
            len(specSet[0].objectSet),
            lambda: self._collector.RetrievePropertiesEx(specSet=specSet, options=options),
        )

    def ContinueRetrievePropertiesEx(self, token: str) -> Any:
        return self._call(0, lambda: self._collector.ContinueRetrievePropertiesEx(token))

    def CancelRetrievePropertiesEx(self, token: str) -> Any:
        return self._collector.CancelRetrievePropertiesEx(token)


@dataclass(frozen=True, slots=True)
class _PnicContent:
    """``read_host_pnics`` が使うのは propertyCollector だけである。"""

    propertyCollector: _RecordingCollector


def _read_pnics(
    content: Any, hosts: list[str], limit: float
) -> tuple[LimitedRead[PnicRead], _RecordingCollector]:
    recorder = _RecordingCollector(content.propertyCollector)
    read = limited_read(
        content, limit, lambda deadline: read_host_pnics(_PnicContent(recorder), hosts, deadline=deadline)
    )
    return read, recorder


def _pnic_verdict(
    read: LimitedRead[PnicRead], recorder: _RecordingCollector, hosts: int, session: str
) -> list[str]:
    result = f"[8-7] app_read {read.status} hosts={hosts}"
    if read.value is not None:
        reasons = ",".join(read.value.reasons) or "-"
        result += f" read={len(read.value.hosts)} unread={read.value.unread} reasons={reasons}"
    returned = Counter(classify(row, PNIC_PATH) for row in recorder.rows.values())
    lines = [
        result,
        "[8-7] returned " + " ".join(
            f"{kind}={returned[kind]}" for kind in ("value", "none", "empty", "missing", "absent")
        ),
    ]
    if read.value is not None:
        links = Counter(nic["link"] for nics in read.value.hosts.values() for nic in nics.values())
        lines.append(f"[8-7] nics total={links.total()} up={links['up']} down={links['down']}")
    sizes = [json_size(row.get(PNIC_PATH)) for row in recorder.rows.values() if row.get(PNIC_PATH)]
    return [
        *lines,
        f"[8-6] app_read {read.timing} requests={len(recorder.requests)}"
        f" failed_requests={sum(error is not None for _, _, error in recorder.requests)}"
        f" request_seconds_max={max((seconds for _, seconds, _ in recorder.requests), default=0.0):.3f}",
        f"[8-6] size bytes_per_host {distribution(sizes)}",
        f"[8-7] session_after_reconnect={session}",
    ]


def _pnic_details(recorder: _RecordingCollector) -> list[str]:
    """生の値の返り方。本体は linkSpeed が無いか 0 ならリンクなしと読む（推測）ので、分けて数える。"""
    links: Counter[tuple[str, str]] = Counter()
    speeds: Counter[tuple[int, str]] = Counter()
    configured: Counter[tuple[str, str]] = Counter()
    for nic in (nic for row in recorder.rows.values() for nic in row.get(PNIC_PATH) or ()):
        now, fixed = nic.linkSpeed, getattr(nic.spec, "linkSpeed", None)
        state = "none" if now is None else "positive" if now.speedMb > 0 else "zero"
        links[state, "yes" if nic.validLinkSpecification else "no"] += 1
        if now is not None:
            speeds[now.speedMb, str(bool(now.duplex)).lower()] += 1
        same = now is not None and fixed is not None and (
            (now.speedMb, now.duplex) == (fixed.speedMb, fixed.duplex)
        )
        configured["none" if fixed is None else "same" if same else "different", state] += 1
    return [
        *(f"[8-7] link_speed={state} valid_specification={valid} count={n}"
          for (state, valid), n in sorted(links.items())),
        *(f"[8-7] speed_mb={speed} duplex={duplex} count={n}" for (speed, duplex), n in sorted(speeds.items())),
        *(f"[8-8] configured={kind} link_speed={state} count={n}"
          for (kind, state), n in sorted(configured.items())),
        *(f"[8-6] request hosts={hosts or 'continued'} seconds={seconds:.3f} {error or 'ok'}"
          for hosts, seconds, error in recorder.requests),
    ]


def _pnic_changes(before: PnicRead, after: PnicRead) -> list[str]:
    old, new = (
        {(moid, device): value for moid, nics in read.hosts.items() for device, value in nics.items()}
        for read in (before, after)
    )
    both = old.keys() & new.keys()
    return [
        f"[3.4-2] compared nics={len(both)} only_before={len(old.keys() - new.keys())}"
        f" only_after={len(new.keys() - old.keys())}",
        *(f"[3.4-2] changed {item} count={sum(old[key][item] != new[key][item] for key in both)}"
          for item in _PNIC_ITEMS),
    ]


def probe_pnics(si: Any, content: Any, *, timeout: float, interval: int, reads: int) -> int:
    """接続中のホストを本体と同じく選び、物理 NIC を本体の読み取りで ``reads`` 回読む。"""
    limit = timeout * _TAIL_READ_FRACTION
    base = limited_read(
        content, timeout,
        lambda deadline: read_entity_states(content, share_deadline=deadline, deadline=deadline),
    )
    if base.value is None:
        print(f"ホストの一覧を読めませんでした: {base.error}", file=sys.stderr)
        return 1
    hosts = app_connected_hosts(base.value, ())
    if not hosts:
        print("[8-7] 接続中のホストがありません。物理 NIC は確かめられていません。")
        return 0
    login = session_key(content, limit)
    before, recorder = _read_pnics(content, hosts, limit)
    session = session_status(login, session_key(content, limit))
    print("== 判定の材料（計画書 3.4 の 2）。これだけでは有効にできない（6.1）")
    for line in _pnic_verdict(before, recorder, len(hosts), session):
        print(line)
    print("== 内訳")
    for line in _pnic_details(recorder):
        print(line)
    if before.value is None:
        return 1
    for index in range(2, reads + 1):
        sys.stdout.flush()
        _wait(si, interval)
        after, recorder = _read_pnics(content, hosts, limit)
        print(f"[8-6] app_read{index} {after.status} {after.timing} requests={len(recorder.requests)}")
        if after.value is None:
            return 1
        assert before.value is not None
        for line in _pnic_changes(before.value, after.value):
            print(line)
        before = after
    return 0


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
        default=None,
        help="読む回数（既定 3、最小 2。--pnic では既定 2）。既定の 3 回・300 秒では約 10 分かかる",
    )
    parser.add_argument(
        "--once", action="store_true", help="1 回だけ読み、差を比べない"
    )
    parser.add_argument(
        "--sensors",
        action="store_true",
        help="ホストのセンサー（runtime.healthSystemRuntime）も、本体と同じ別の要求で読む",
    )
    parser.add_argument(
        "--time",
        action="store_true",
        help="ホストと vCenter の時刻の差と NTP の設定も、本体と同じ読み取りで読む（ホストごとに 1 回の呼び出し）",
    )
    parser.add_argument(
        "--expirations",
        action="store_true",
        help="ホストの証明書・ライセンスの割り当て・vCenter の TLS の証明書の期限も、本体と同じ読み取りで読む",
    )
    parser.add_argument(
        "--pnic",
        action="store_true",
        help="接続中のホストの物理 NIC だけを、本体と同じ読み取りで読む（ほかの読み取りとは一緒に使えない）",
    )
    args = parser.parse_args(argv)
    if args.interval_seconds < 0:
        parser.error("--interval-seconds は 0 以上にしてください。")
    if args.pnic and (args.sensors or args.time or args.expirations):
        parser.error("--pnic は単独で使ってください（--sensors・--time・--expirations は別に流す）。")
    if args.reads is None:
        args.reads = 2 if args.pnic else 3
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
            if args.pnic:
                return probe_pnics(
                    si,
                    content,
                    timeout=settings.inventory_sync_timeout_seconds,
                    interval=args.interval_seconds,
                    reads=reads,
                )
            paths = check_paths(content)
            if not paths:
                print("パスを 1 つも読めなかったため、ここで止めます。", file=sys.stderr)
                return 1
            samples = [sample(content, paths, "read1")]
            threshold = settings.inventory_state_time_skew_seconds
            if args.time:
                sample_time(content, "read1", connected_hosts(samples[0]), threshold=threshold)
            if args.expirations:
                # 期限は日の単位でしか変わらないので、--reads でも最初の 1 回だけ読む。
                sample_expirations(content, "read1", connected_hosts(samples[0]))
            sensors = (
                [sample_sensors(content, "read1", connected_hosts(samples[0]))]
                if args.sensors
                else []
            )
            for index in range(2, reads + 1):
                _wait(si, args.interval_seconds)
                samples.append(sample(content, paths, f"read{index}"))
                if args.time:
                    sample_time(
                        content, f"read{index}", connected_hosts(samples[-1]), threshold=threshold
                    )
                if args.sensors:
                    sensors.append(
                        sample_sensors(content, f"read{index}", connected_hosts(samples[-1]))
                    )
            if len(samples) > 1:
                compare_all(samples)
            for index in range(1, len(sensors)):
                compare_sensors(
                    sensors[index - 1], sensors[index], f"read{index}->read{index + 1}"
                )
        finally:
            disconnect(si)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
