"""登録済みの vCenter で VM とホストの状態を読み、パス・件数・大きさ・時間だけを表示する。

Issue #564 の PR B（計画書 docs/plans/2026-12-08-entity-state.md の 9 章）。
- 本体のチェックアウト（.env と DB があるところ）を作業ディレクトリにして動かす。
- vCenter にもアプリの DB にも書き込まない（DB は読み取り専用で開く）。
- 対象の名前、moid、スナップショットの名前、ホスト名は出さない。値は既知の列挙値だけを出し、
  ほかは other にまとめる。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any

from pyVmomi import vim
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

_KNOWN = {
    _POWER: {"poweredOn", "poweredOff", "suspended"},
    "vm_connection": {
        "connected",
        "disconnected",
        "orphaned",
        "inaccessible",
        "invalid",
    },
    "host_connection": {"connected", "notResponding", "disconnected"},
    _HEARTBEAT: {"gray", "green", "yellow", "red"},
    _TOOLS_RUNNING: {
        "guestToolsNotRunning",
        "guestToolsRunning",
        "guestToolsExecutingScripts",
    },
    _TOOLS_VERSION: {
        "guestToolsNotInstalled",
        "guestToolsNeedUpgrade",
        "guestToolsCurrent",
        "guestToolsUnmanaged",
        "guestToolsTooOld",
        "guestToolsSupportedOld",
        "guestToolsSupportedNew",
        "guestToolsTooNew",
    },
    _GUEST_STATE: {
        "running",
        "notRunning",
        "shuttingDown",
        "resetting",
        "standby",
        "unknown",
    },
}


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


def classify(row: PropertyRow, path: str) -> str:
    """パスの返り方。missingSet を先に見る（PropertyRow.get は両方を None にするため）。"""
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


def _token(row: PropertyRow, path: str, known: set[str] | None = None) -> str:
    """値を出してよい文字列にする。既知の列挙値でなければ other。"""
    kind = classify(row, path)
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


def _vm_state(row: PropertyRow) -> VmState:
    snapshot = classify(row, _SNAPSHOT)
    count, truncated = 0, False
    if snapshot == "value":
        count, truncated = count_snapshots(row.props[_SNAPSHOT])
        if count == 0:
            snapshot = "empty"
    return VmState(
        connection=_token(row, _CONNECTION, _KNOWN["vm_connection"]),
        power=_token(row, _POWER, _KNOWN[_POWER]),
        heartbeat=_token(row, _HEARTBEAT, _KNOWN[_HEARTBEAT]),
        tools_running=_token(row, _TOOLS_RUNNING, _KNOWN[_TOOLS_RUNNING]),
        tools_version=_token(row, _TOOLS_VERSION, _KNOWN[_TOOLS_VERSION]),
        guest_state=_token(row, _GUEST_STATE, _KNOWN[_GUEST_STATE]),
        guest_state_returned=classify(row, _GUEST_STATE),
        nested_running=classify(row, _TOOLS_RUNNING),
        snapshot_returned=snapshot,
        snapshot_count=count,
        snapshot_truncated=truncated,
    )


def _host_state(row: PropertyRow) -> HostState:
    boot = classify(row, _BOOT)
    value = row.props.get(_BOOT) if boot == "value" else None
    return HostState(
        connection=_token(row, _CONNECTION, _KNOWN["host_connection"]),
        maintenance=_token(row, _MAINTENANCE),
        boot_returned=boot,
        boot_time=as_utc(value) if isinstance(value, datetime) else None,
    )


def _is_template(row: PropertyRow) -> bool:
    return row.ref._wsdlName == "VirtualMachine" and bool(row.get(_TEMPLATE))


def summarize(rows: Iterable[PropertyRow]) -> Sample:
    sample = Sample()
    for row in rows:
        kind = row.ref._wsdlName
        if kind == "VirtualMachine":
            if _is_template(row):
                sample.templates += 1
                continue
            sample.vms[row.ref._moId] = _vm_state(row)
        elif kind == "HostSystem":
            sample.hosts[row.ref._moId] = _host_state(row)
    return sample


def _print_counts(prefix: str, counts: Counter) -> None:
    for key, count in sorted(counts.items()):
        print(f"{prefix} {' '.join(key)} count={count}")


def report(label: str, rows: list[PropertyRow], sample: Sample) -> None:
    """1 回の読み取りの集計を出す。名前と moid は出さない。"""
    print(f"{label} VirtualMachine templates={sample.templates}")
    targets = [row for row in rows if not _is_template(row)]
    for kind, paths in probe_paths().items():
        kind_rows = [row for row in targets if row.ref._wsdlName == kind._wsdlName]
        for path in paths:
            if path == "name":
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


def compare(before: Sample, after: Sample) -> None:
    """2 回の読み取りの差を数える。ちらつきと電源の操作を分けるため、電源の変化で分ける。"""
    vms = before.vms.keys() & after.vms.keys()
    hosts = before.hosts.keys() & after.hosts.keys()
    print(
        f"compared vms={len(vms)} hosts={len(hosts)}"
        f" vms_only_before={len(before.vms.keys() - after.vms.keys())}"
        f" vms_only_after={len(after.vms.keys() - before.vms.keys())}"
    )
    changed: Counter[str] = Counter()
    transitions: Counter[tuple[str, str]] = Counter()
    for moid in vms:
        old, new = before.vms[moid], after.vms[moid]
        power = "yes" if old.power != new.power else "no"
        changed["vm.power"] += power == "yes"
        if old.heartbeat != new.heartbeat:
            changed[f"vm.heartbeat power_changed={power}"] += 1
            transitions[
                f"vm.heartbeat power_changed={power}", f"{old.heartbeat}->{new.heartbeat}"
            ] += 1
        if (old.tools_running, old.tools_version) != (
            new.tools_running,
            new.tools_version,
        ):
            changed[f"vm.tools power_changed={power}"] += 1
            if old.tools_running != new.tools_running:
                transitions[
                    f"vm.tools.running power_changed={power}",
                    f"{old.tools_running}->{new.tools_running}",
                ] += 1
        changed["vm.snapshots"] += (old.snapshot_returned, old.snapshot_count) != (
            new.snapshot_returned,
            new.snapshot_count,
        )
    for key in (
        "vm.power",
        "vm.heartbeat power_changed=no",
        "vm.heartbeat power_changed=yes",
        "vm.tools power_changed=no",
        "vm.tools power_changed=yes",
        "vm.snapshots",
    ):
        print(f"changed {key} count={changed[key]}")
    for (key, change), count in sorted(transitions.items()):
        print(f"transition {key} {change} count={count}")

    boot_changed = maintenance = connection = 0
    diffs: list[float] = []
    for moid in hosts:
        old_host, new_host = before.hosts[moid], after.hosts[moid]
        if (old_host.boot_returned, old_host.boot_time) != (
            new_host.boot_returned,
            new_host.boot_time,
        ):
            boot_changed += 1
            if old_host.boot_time is not None and new_host.boot_time is not None:
                diffs.append(
                    abs((new_host.boot_time - old_host.boot_time).total_seconds())
                )
        maintenance += old_host.maintenance != new_host.maintenance
        connection += old_host.connection != new_host.connection
    print(f"changed host.boot count={boot_changed}")
    if diffs:
        diffs.sort()
        values = ",".join(_seconds(diff) for diff in diffs[:_MAX_DIFF_VALUES])
        print(f"host.boot diff_seconds max={_seconds(diffs[-1])} values={values}")
    print(f"changed host.maintenance count={maintenance}")
    print(f"changed host.connection count={connection}")


def check_paths(content: Any) -> dict[Any, tuple[str, ...]]:
    """パスを 1 つずつ読み、受け付けられたパスだけの一覧を返す。"""
    accepted: dict[Any, list[str]] = {}
    for kind, attrs in probe_paths().items():
        for path in attrs:
            try:
                rows, _ = read_overview(
                    content,
                    {kind: ("name",) if path == "name" else ("name", path)},
                    deadline=_NO_DEADLINE,
                )
            except Exception as exc:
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
    result = summarize(rows)
    report(label, rows, result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vcenter_name", help="登録済みの vCenter の名前")
    parser.add_argument(
        "--interval-seconds", type=int, default=300, help="2 回の読み取りの間隔（既定 300 秒）"
    )
    parser.add_argument(
        "--once", action="store_true", help="1 回だけ読み、差を比べない"
    )
    args = parser.parse_args(argv)
    if args.interval_seconds < 0:
        parser.error("--interval-seconds は 0 以上にしてください。")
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
            before = sample(content, paths, "read1")
            if not args.once:
                sleep(args.interval_seconds)
                after = sample(content, paths, "read2")
                compare(before, after)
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
