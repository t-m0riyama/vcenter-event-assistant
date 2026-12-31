"""登録済みの vCenter の構成を 2 回読み、件数・大きさ・時間だけを表示する。

``--dvs`` は、分散スイッチ（DVS）と分散ポートグループ（DVPG）だけを読む（Issue #567 の PR B）。読み取りと正規化は
本体（``read_dvs_config``）を呼び、生の値からは件数・型の名前・大きさだけを数える。名前・moid・VLAN の番号は出さない。
行の頭の ``[8-2]`` などは、計画書 docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md の章と項目の番号である。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from collections.abc import Iterator, Mapping
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any

from pyVmomi import vim

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.config_values import (
    ConfigValue,
    VM_DETAIL_PATHS,
    diff_config,
    disk_backing_root,
    normalize_disk_uuid,
)
from vcenter_event_assistant.collectors.connection import disconnect
from vcenter_event_assistant.collectors.dvs_config import (
    DVS_PATHS,
    DVS_PORTGROUP_TYPE,
    INHERITED,
    DvsObservation,
    read_dvs_config,
)
from vcenter_event_assistant.collectors.inventory import read_inventory
from vcenter_event_assistant.collectors.inventory_config import (
    ConfigObservation,
    PropertyRow,
    normalize_details,
    normalize_overview,
    overview_paths,
    read_overview,
    read_vm_details,
)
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


def _path_stats(rows: list[PropertyRow], path: str) -> str:
    present = missing = absent = empty = 0
    for row in rows:
        if path in row.props:
            present += 1
            value = row.props[path]
            empty += isinstance(value, list) and not value
        if path in row.missing:
            missing += 1
        if path not in row.props and path not in row.missing:
            absent += 1
    return f"propSet={present} missingSet={missing} absent={absent} empty_array={empty}"


def _size_by_type(stage: str, rows: list[PropertyRow], *types: str) -> None:
    by_type: dict[str, list[dict]] = {kind: [] for kind in types}
    for row in rows:
        by_type.setdefault(row.ref._wsdlName, []).append(row.props)
    for kind, props in sorted(by_type.items()):
        size = json_size(props)
        print(f"{stage} {kind} objects={len(props)} bytes={size}")


def _probe_paths(content) -> tuple[dict, str]:
    new = "configurationEx"
    old = "configuration"
    paths: dict[type, list[str]] = {}
    cluster_failures = False
    for kind, attrs in overview_paths(new).items():
        for path in attrs:
            try:
                rows, _ = read_overview(
                    content,
                    {kind: ("name",) if path == "name" else ("name", path)},
                    deadline=_NO_DEADLINE,
                )
            except Exception as exc:
                print(f"stage1 {kind._wsdlName} {path} {type(exc).__name__}")
                cluster_failures |= path.startswith(new + ".")
            else:
                print(f"stage1 {kind._wsdlName} {path} ok {_path_stats(rows, path)}")
                paths.setdefault(kind, []).append(path)

    if cluster_failures:
        for kind, attrs in overview_paths(old).items():
            legacy_paths = [path for path in attrs if path.startswith(old + ".")]
            if not legacy_paths:
                continue
            paths[kind] = [
                path for path in paths.get(kind, []) if not path.startswith(new + ".")
            ]
            for path in legacy_paths:
                try:
                    rows, _ = read_overview(
                        content, {kind: ("name", path)}, deadline=_NO_DEADLINE
                    )
                except Exception as exc:
                    print(f"stage1 {kind._wsdlName} {path} {type(exc).__name__}")
                else:
                    print(
                        f"stage1 {kind._wsdlName} {path} ok {_path_stats(rows, path)}"
                    )
                    paths[kind].append(path)
    return {
        kind: tuple(attrs) for kind, attrs in paths.items() if attrs
    }, old if cluster_failures else new


def _report_disk_backings(rows: list[PropertyRow]) -> None:
    with_parent = different_thin = 0
    with_uuid = without_root_uuid = different_uuid = 0
    for row in rows:
        for device in row.get("config.hardware.device") or ():
            if not isinstance(device, vim.vm.device.VirtualDisk):
                continue
            backing = device.backing
            try:
                parent = getattr(backing, "parent", None)
            except Exception:
                continue
            if parent is not None:
                with_parent += 1
            root = disk_backing_root(backing)
            if root is None:
                continue
            root_uuid = normalize_disk_uuid(getattr(root, "uuid", None))
            if root_uuid is None:
                without_root_uuid += 1
            else:
                with_uuid += 1
            # 差分ディスクの UUID が元のディスクと違うか（親を付け替える操作の見積もり）。
            current_uuid = normalize_disk_uuid(getattr(backing, "uuid", None))
            if (
                parent is not None
                and root_uuid is not None
                and current_uuid is not None
                and current_uuid != root_uuid
            ):
                different_uuid += 1
            if parent is not None and getattr(
                backing, "thinProvisioned", None
            ) != getattr(root, "thinProvisioned", None):
                different_thin += 1
    print(
        f"stage2 disks_with_parent={with_parent} disks_with_different_thin={different_thin}"
    )

    print(
        f"stage2 disks_with_uuid={with_uuid} disks_without_root_uuid={without_root_uuid}"
        f" disks_with_different_uuid={different_uuid}"
    )


def _sample(content, paths: dict, cluster_path: str) -> ConfigObservation:
    start = monotonic()
    rows, started_at = read_overview(content, paths, deadline=_NO_DEADLINE)
    print(f"stage1 seconds={monotonic() - start:.3f}")
    _size_by_type(
        "stage1", rows, "HostSystem", "ClusterComputeResource", "VirtualMachine"
    )
    sample = ConfigObservation("", started_at, started_at, cluster_path)
    readable = normalize_overview(rows, sample)
    refs = [
        row.ref
        for row in rows
        if row.ref._wsdlName == "VirtualMachine" and row.ref._moId in sample.objects
    ]
    start = monotonic()
    try:
        details = read_vm_details(content, refs, deadline=_NO_DEADLINE)
    except Exception as exc:
        print(f"stage2 seconds={monotonic() - start:.3f} {type(exc).__name__}")
        return sample
    print(f"stage2 seconds={monotonic() - start:.3f} requested={len(refs)}")
    print(f"stage2 ManagedObjectNotFound={len(details.removed)}")
    detail_rows = list(details.rows.values())
    _report_disk_backings(detail_rows)
    _size_by_type("stage2", detail_rows, vim.VirtualMachine._wsdlName)
    for path in VM_DETAIL_PATHS:
        print(f"stage2 VirtualMachine {path} {_path_stats(detail_rows, path)}")
    overview_versions = {
        row.ref._moId: str(version)
        for row in rows
        if row.ref._wsdlName == "VirtualMachine"
        and row.ref._moId in sample.objects
        and (version := row.get("config.changeVersion")) is not None
    }
    normalize_details(sample, readable, details)
    sample.change_versions = overview_versions
    sample.observed_at = utcnow()
    return sample


_Values = Mapping[tuple[str, str], ConfigValue]


def _changed_lines(before: _Values, after: _Values) -> list[str]:
    counts: Counter[tuple[str, str | None]] = Counter()
    for moid, category in before.keys() & after.keys():
        key = moid, category
        for diff in diff_config(category, before[key], after[key]):
            counts[category, diff.attribute] += 1
    return [
        f"changed {category} {attribute or 'element'} count={count}"
        for (category, attribute), count in sorted(
            counts.items(), key=lambda item: (item[0][0], item[0][1] or "")
        )
    ]


def _compare(before: ConfigObservation, after: ConfigObservation) -> None:
    for line in _changed_lines(before.values, after.values):
        print(line)

    common = before.change_versions.keys() & after.change_versions.keys()
    changed = sum(
        before.change_versions[vm] != after.change_versions[vm] for vm in common
    )
    print(f"changed config.changeVersion count={changed}")


# --- 分散スイッチ（Issue #567 の ①） ---

_DVS = vim.DistributedVirtualSwitch
_DVPG = vim.dvs.DistributedVirtualPortgroup
_PORT_CONFIG = "config.defaultPortConfig"
_PROXY_SWITCH = "config.network.proxySwitch"
# 本体は読まない狭いパス。``config`` の全体が大きすぎるときに、替えられるかを見る。
_DVS_NARROW_PATHS: dict[Any, tuple[str, ...]] = {
    _DVS: ("config.maxMtu", "config.uplinkPortPolicy", "config.uplinkPortgroup", _PORT_CONFIG),
    _DVPG: (
        *(
            f"{_PORT_CONFIG}.{attr}"
            for attr in ("vlan", "uplinkTeamingPolicy", "securityPolicy", "macManagementPolicy", "blocked")
        ),
        "config.uplink",
    ),
}
_SECURITY_ITEMS = ("allowPromiscuous", "macChanges", "forgedTransmits")


def _type_name(value: Any) -> str:
    return "none" if value is None else type(value).__name__.rsplit(".", 1)[-1]


def _mark(holder: Any) -> str:
    return "-" if holder is None else str(bool(holder.inherited)).lower()


def _marks(setting: Any) -> Iterator[tuple[str, str, str, bool]]:
    """項目ごとの、全体の印、項目の印、値の有無。解釈（継承か上書きか）は本体だけが行う。"""
    vlan, blocked = getattr(setting, "vlan", None), setting.blocked
    teaming = getattr(setting, "uplinkTeamingPolicy", None)
    policy, order = getattr(teaming, "policy", None), getattr(teaming, "uplinkPortOrder", None)
    security = getattr(setting, "securityPolicy", None)
    management = getattr(setting, "macManagementPolicy", None)
    yield "vlan", "-", _mark(vlan), vlan is not None
    yield "blocked", "-", _mark(blocked), getattr(blocked, "value", None) is not None
    yield "teaming_policy", _mark(teaming), _mark(policy), getattr(policy, "value", None) is not None
    yield (
        "uplink_order", _mark(teaming), _mark(order),
        order is not None and bool(order.activeUplinkPort or order.standbyUplinkPort),
    )
    for attr in _SECURITY_ITEMS:
        item = getattr(security, attr, None)
        yield (
            f"securityPolicy.{attr}", _mark(security), _mark(item),
            getattr(item, "value", None) is not None,
        )
        yield (
            f"macManagementPolicy.{attr}", _mark(management), "-",
            getattr(management, attr, None) is not None,
        )


def _security_containers(setting: Any) -> Iterator[tuple[str, str]]:
    for attr in _SECURITY_ITEMS:
        old = getattr(getattr(getattr(setting, "securityPolicy", None), attr, None), "value", None)
        new = getattr(getattr(setting, "macManagementPolicy", None), attr, None)
        if old is not None and new is not None:
            yield attr, "same" if old == new else "different"
        elif old is not None:
            yield attr, "only_securityPolicy"
        else:
            yield attr, "none" if new is None else "only_macManagementPolicy"


def _setting_lines(scope: str, settings: list[Any]) -> list[str]:
    """``defaultPortConfig`` の集計。VLAN は型の名前だけを数え、番号は出さない。"""
    types = Counter(_type_name(setting) for setting in settings)
    settings = [setting for setting in settings if setting is not None]
    vlans = Counter(_type_name(getattr(setting, "vlan", None)) for setting in settings)
    marks = Counter(mark for setting in settings for mark in _marks(setting))
    containers = Counter(pair for setting in settings for pair in _security_containers(setting))
    managements = [getattr(setting, "macManagementPolicy", None) for setting in settings]
    without_values = sum(
        item is not None
        and not item.inherited
        and all(getattr(item, attr) is None for attr in _SECURITY_ITEMS)
        for item in managements
    )
    return [
        *(f"[8-2] setting scope={scope} type={name} count={n}" for name, n in sorted(types.items())),
        *(f"[8-2] vlan scope={scope} type={name} count={n}" for name, n in sorted(vlans.items())),
        *(
            f"[8-4] marks scope={scope} item={item} whole={whole} item_mark={mark}"
            f" has_value={'yes' if has_value else 'no'} count={n}"
            for (item, whole, mark, has_value), n in sorted(marks.items())
        ),
        *(
            f"[8-5] security scope={scope} item={item} containers={found} count={n}"
            for (item, found), n in sorted(containers.items())
        ),
        f"[8-5] mac_overridden_without_values scope={scope} count={without_values}",
    ]


def _switch_lines(rows: list[PropertyRow], portgroups: list[PropertyRow] | None) -> list[str]:
    configs = [config for row in rows if (config := row.get("config")) is not None]
    policies = Counter(_type_name(config.uplinkPortPolicy) for config in configs)
    uplinks = [{ref._moId for ref in config.uplinkPortgroup or ()} for config in configs]
    seen = {row.ref._moId for row in portgroups or ()}
    members = [len(config.host or ()) for config in configs]
    return [
        *(f"[8-2] switch_config type={name} count={n}"
          for name, n in sorted(Counter(map(_type_name, configs)).items())),
        *(f"[8-2] uplink_port_policy type={name} count={n}" for name, n in sorted(policies.items())),
        f"[8-3] uplink_portgroup switches_with={sum(map(bool, uplinks))}"
        f" switches_without={sum(not refs for refs in uplinks)}"
        f" seen_in_portgroups={'unread' if portgroups is None else len(set().union(*uplinks) & seen)}",
        *_setting_lines("dvs_default", [config.defaultPortConfig for config in configs]),
        f"[8-6] size host_members per_dvs {distribution(members)}"
        f" bytes={sum(json_size(config.host or []) for config in configs)}",
    ]


def _normalized_lines(observation: DvsObservation) -> list[str]:
    """本体が正規化した値の、項目ごとの継承・値なし・値ありの数。"""
    counts: dict[tuple[str, str], Counter[str]] = {}
    for (_, category), values in observation.values.items():
        for item, value in values.items():
            kind = "none" if value is None else "inherited" if value == INHERITED else "value"
            counts.setdefault((category, item), Counter())[kind] += 1
    return [
        f"[8-2] normalized {category} {item}"
        f" inherited={found['inherited']} none={found['none']} value={found['value']}"
        for (category, item), found in sorted(counts.items())
    ]


def _proxy_switch_line(content: Any, limit: float) -> str:
    read = limited_read(
        content, limit,
        lambda deadline: read_overview(content, {vim.HostSystem: ("name", _PROXY_SWITCH)}, deadline=deadline)[0],
    )
    if read.value is None:
        return f"[5.1-1] proxy_switch {read.error}"
    found = [switches for row in read.value if (switches := row.get(_PROXY_SWITCH))]
    pnics = resolved = 0
    for switch in (switch for switches in found for switch in switches):
        names = {port.key for port in switch.uplinkPort or () if port.value}
        specs = getattr(switch.spec.backing, "pnicSpec", None) or ()
        pnics += len(specs)
        resolved += sum(spec.uplinkPortKey in names for spec in specs)
    return (
        f"[5.1-1] proxy_switch hosts={len(read.value)} hosts_with={len(found)} switches={sum(map(len, found))}"
        f" pnics={pnics} uplink_names_resolved={resolved}"
    )


def _dvs_path(
    content: Any, kind: Any, path: str, limit: float
) -> tuple[list[PropertyRow] | None, str]:
    read = limited_read(
        content, limit,
        lambda deadline: read_overview(content, {kind: ("name", path)}, deadline=deadline)[0],
    )
    stats = "" if read.value is None else f" {_path_stats(read.value, path)}"
    line = f"[8-2] path {kind._wsdlName} {path} {read.status}{stats} seconds={read.seconds:.3f}"
    return read.value, line


def _dvs_app_lines(app: LimitedRead[DvsObservation]) -> list[str]:
    lines = [f"[8-2] app_read {app.status}"]
    if app.value is not None:
        for category in ("dvs", "dvs_portgroup"):
            recorded, carried, unknown = (
                sum(key[1] == category for key in keys)
                for keys in (app.value.values, app.value.carry_over, app.value.unknown_types)
            )
            lines.append(
                f"[8-2] app_read {category} recorded={recorded} carried={carried} unknown_type={unknown}"
            )
    return lines


def probe_dvs(content: Any, *, timeout: float, interval: int) -> int:
    """本体の読み取りと、生の値の集計を出す。パスが拒まれても、読めたものの結果を出す。"""
    limit = timeout * _TAIL_READ_FRACTION

    def app_read() -> LimitedRead[DvsObservation]:
        return limited_read(content, limit, lambda deadline: read_dvs_config(content, deadline=deadline))

    login = session_key(content, limit)
    app = app_read()
    session = session_status(login, session_key(content, limit))
    # 本体の上限を超える環境でも大きさを測れるよう、本体のパスは同期の全体の上限まで待つ。
    raw: dict[Any, list[PropertyRow] | None] = {}
    path_lines = []
    for kind, paths in DVS_PATHS.items():
        raw[kind], line = _dvs_path(content, kind, paths[-1], timeout)
        path_lines.append(line)
    relations = limited_read(content, timeout, lambda deadline: read_inventory(content))
    if relations.value is None:
        condition = f"unknown relation_read={relations.error}"
    else:
        # 記録が無い環境で、本体が要求を送る条件（計画書 2.1）。
        visible = sum(obj.entity_type == DVS_PORTGROUP_TYPE for obj in relations.value.objects.values())
        condition = f"{'yes' if visible else 'no'} relation_portgroups={visible}"
    switches, portgroups = raw[_DVS], raw[_DVPG]
    counts = ["unread" if rows is None else str(len(rows)) for rows in (switches, portgroups)]
    readable = [rows for rows in (switches, portgroups) if rows is not None]
    empty = len(readable) == 2 and not any(readable)

    print("== 判定の材料（計画書 3.4 の 4）。これだけでは有効にできない（6.1）")
    print(f"[8-1] objects dvs={counts[0]} dvs_portgroup={counts[1]}")
    if empty:
        print("[8-1] 分散スイッチも分散ポートグループも 1 つも見えません。パスと値は確かめられていません。")
    # 値が空のままの項目が分かるよう、正規化した後の項目ごとの数も判定の側に出す。
    values = [] if app.value is None else _normalized_lines(app.value)
    for line in (*path_lines, *_dvs_app_lines(app), *values):
        print(line)
    print(f"[8-3] app_would_read={condition}")
    print(f"[8-6] app_read {app.timing}")
    for kind, rows in raw.items():
        if rows is not None:
            sizes = distribution(json_size(row.get(DVS_PATHS[kind][-1])) for row in rows)
            print(f"[8-6] size {kind._wsdlName} objects={len(rows)} bytes_per_object {sizes}")
    print(f"[8-7] session_after_reconnect={session}")
    print(f"[8-9] missing_set objects={sum(bool(row.missing) for rows in readable for row in rows)}")
    if empty:
        return 0

    print("== 内訳")
    for kind, paths in _DVS_NARROW_PATHS.items():
        for path in paths:
            print(_dvs_path(content, kind, path, limit)[1])
    if app.value is not None:
        types = Counter(obj.entity_type for obj in app.value.objects.values())
        for name, count in sorted(types.items()):
            print(f"[8-2] object type={name} count={count}")
    if switches is not None:
        for line in _switch_lines(switches, portgroups):
            print(line)
    if portgroups is not None:
        for line in _setting_lines("dvs_portgroup", [row.get(_PORT_CONFIG) for row in portgroups]):
            print(line)
    print(_proxy_switch_line(content, limit))
    if not readable:
        return 1
    if app.value is None:
        print("[3.4-6] changed not_compared（本体の読み取りが失敗したため、2 回目は読まない）")
        return 0
    sys.stdout.flush()
    sleep(interval)
    again = app_read()
    print(f"[8-6] app_read2 {again.status} {again.timing}")
    if again.value is None:
        return 1
    before, after = app.value.values, again.value.values
    print(
        f"[3.4-6] compared={len(before.keys() & after.keys())}"
        f" only_before={len(before.keys() - after.keys())} only_after={len(after.keys() - before.keys())}"
    )
    for line in _changed_lines(before, after):
        print(f"[3.4-6] {line}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("vcenter_name", help="登録済みの vCenter の名前")
    parser.add_argument(
        "--interval-seconds", type=int, default=300, help="観測の間隔（既定 300 秒）"
    )
    parser.add_argument(
        "--dvs", action="store_true", help="分散スイッチと分散ポートグループだけを読む"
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
            if args.dvs:
                return probe_dvs(
                    content,
                    timeout=settings.inventory_sync_timeout_seconds,
                    interval=args.interval_seconds,
                )
            paths, cluster_path = _probe_paths(content)
            if not paths:
                print("段 1 のパスを 1 つも読めなかったため、ここで止めます。", file=sys.stderr)
                return 1
            before = _sample(content, paths, cluster_path)
            sleep(args.interval_seconds)
            after = _sample(content, paths, cluster_path)
            _compare(before, after)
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
