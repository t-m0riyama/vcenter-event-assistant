"""登録済みの vCenter で VM とホストの状態を読み、パス・件数・大きさ・時間だけを表示する。

Issue #564 の PR B（計画書 docs/plans/2026-12-08-entity-state.md の 9 章）。
- 本体のチェックアウト（.env と DB があるところ）を作業ディレクトリにして動かす。
- vCenter にもアプリの DB にも書き込まない（DB は読み取り専用で開く）。
- 対象の名前、moid、スナップショットの名前、ホスト名は出さない。値は既知の列挙値だけを出し、
  ほかは other にまとめる。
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
from datetime import datetime
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any

from pyVmomi import vim, vmodl
from pyVmomi.VmomiJSONEncoder import VmomiJSONEncoder
from pyVmomi.VmomiSupport import ManagedObject

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.connection import disconnect
from vcenter_event_assistant.collectors.entity_state import ENTITY_STATE_PATHS
from vcenter_event_assistant.collectors.inventory_config import (
    PropertyRow,
    read_overview,
)
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

if TYPE_CHECKING or __package__:
    from ._probe_vcenter import _find_vcenter, connect as _connect
else:
    from _probe_vcenter import _find_vcenter, connect as _connect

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
_NOT_READ = "not_read"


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
}
# 戻り（A→B→A）を数えるキーと、VmState の属性の対応。
_FLICKER_KEYS = (
    ("vm.heartbeat", "heartbeat"),
    ("vm.tools.running", "tools_running"),
    ("vm.tools.version", "tools_version"),
)


class _PropertyEncoder(VmomiJSONEncoder):
    def default(self, obj):
        if isinstance(obj, ManagedObject):
            # サイズの測定中に参照先の属性を追加で取りに行かない。
            return str(obj)
        return super().default(obj)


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


@dataclass(slots=True)
class Sample:
    # moid は突き合わせにだけ使い、表示しない。
    vms: dict[str, VmState] = field(default_factory=dict)
    hosts: dict[str, HostState] = field(default_factory=dict)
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
    print(f"{label} changed host.maintenance count={maintenance}")
    print(f"{label} changed host.connection count={connection}")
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
        # SOAP の通信量ではなく、読んだ値を JSON にした大きさ（目安）。
        size = len(
            json.dumps(
                props, cls=_PropertyEncoder, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        )
        print(f"{label} {kind} objects={len(props)} bytes={size}")


def sample(content: Any, paths: dict[Any, tuple[str, ...]], label: str) -> Sample:
    start = monotonic()
    rows, _ = read_overview(content, paths, deadline=_NO_DEADLINE)
    print(f"{label} seconds={monotonic() - start:.3f}")
    _size_by_type(label, rows)
    result = summarize(rows, paths)
    report(label, rows, result)
    return result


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
    parser.add_argument(
        "--once", action="store_true", help="1 回だけ読み、差を比べない"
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
            paths = check_paths(content)
            if not paths:
                print("パスを 1 つも読めなかったため、ここで止めます。", file=sys.stderr)
                return 1
            samples = [sample(content, paths, "read1")]
            for index in range(2, reads + 1):
                _wait(si, args.interval_seconds)
                samples.append(sample(content, paths, f"read{index}"))
            if len(samples) > 1:
                compare_all(samples)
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
