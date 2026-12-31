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
from collections.abc import Callable, Iterator, Mapping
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
    from . import _probe_vcenter as lib
    from ._probe_vcenter import _find_vcenter, connect as _connect
else:
    import _probe_vcenter as lib
    from _probe_vcenter import _find_vcenter, connect as _connect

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
        size = lib.json_size(props)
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


def _mac_without_values(setting: Any) -> bool:
    policy = getattr(setting, "macManagementPolicy", None)
    return policy is not None and not policy.inherited and all(
        getattr(policy, attr) is None for attr in _SECURITY_ITEMS
    )


def _setting_lines(scope: str, found: list[Any]) -> list[str]:
    """``defaultPortConfig`` の集計。VLAN は型の名前だけを数え、番号は出さない。"""
    settings = [setting for setting in found if setting is not None]
    vlans = [getattr(setting, "vlan", None) for setting in settings]
    return [
        *lib.counted(f"[8-2] setting scope={scope}", lambda: (f"type={_type_name(item)}" for item in found)),
        *lib.counted(f"[8-2] vlan scope={scope}", lambda: (f"type={_type_name(vlan)}" for vlan in vlans)),
        *lib.guarded(f"[8-2] zero_or_missing scope={scope}", lambda: [
            f"item=vlanId count={sum(getattr(vlan, 'vlanId', None) == 0 for vlan in vlans)}"
            "（0 は「VLAN なし」か、応答に欠けていたか）"
        ]),
        *lib.counted(f"[8-4] marks scope={scope}", lambda: (
            f"item={item} whole={whole} item_mark={mark} has_value={'yes' if has_value else 'no'}"
            for setting in settings for item, whole, mark, has_value in _marks(setting)
        )),
        *lib.counted(f"[8-5] security scope={scope}", lambda: (
            f"item={item} containers={containers}"
            for setting in settings for item, containers in _security_containers(setting)
        )),
        *lib.guarded(f"[8-5] mac_overridden_without_values scope={scope}", lambda: [
            f"count={sum(map(_mac_without_values, settings))}"
        ]),
    ]


def _uplink_portgroups(configs: list[Any], portgroups: list[PropertyRow] | None) -> list[str]:
    uplinks = [{ref._moId for ref in config.uplinkPortgroup or ()} for config in configs]
    seen = {row.ref._moId for row in portgroups or ()}
    return [
        f"switches_with={sum(map(bool, uplinks))} switches_without={sum(not refs for refs in uplinks)}"
        f" seen_in_portgroups={'unread' if portgroups is None else len(set().union(*uplinks) & seen)}"
    ]


def _switch_lines(rows: list[PropertyRow], portgroups: list[PropertyRow] | None) -> list[str]:
    configs = [config for row in rows if (config := row.get("config")) is not None]
    return [
        *lib.counted("[8-2] switch_config", lambda: (f"type={_type_name(config)}" for config in configs)),
        *lib.counted("[8-2] uplink_port_policy", lambda: (
            f"type={_type_name(config.uplinkPortPolicy)}" for config in configs
        )),
        *lib.guarded("[8-2] zero_or_missing scope=dvs", lambda: [
            f"item=maxMtu count={sum(getattr(config, 'maxMtu', None) == 0 for config in configs)}"
            "（0 なら、応答に欠けていた見込み）"
        ]),
        *lib.guarded("[8-3] uplink_portgroup", lambda: _uplink_portgroups(configs, portgroups)),
        *_setting_lines("dvs_default", [config.defaultPortConfig for config in configs]),
        *lib.guarded("[8-6] size host_members", lambda: [
            f"per_dvs {lib.distribution(len(config.host or ()) for config in configs)}"
            f" bytes={sum(lib.json_size(config.host or []) for config in configs)}"
        ]),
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


def _proxy_switches(rows: list[PropertyRow]) -> list[str]:
    found = [switches for row in rows if (switches := row.get(_PROXY_SWITCH))]
    pnics = resolved = 0
    for switch in (switch for switches in found for switch in switches):
        names = {port.key for port in switch.uplinkPort or () if port.value}
        specs = getattr(getattr(switch.spec, "backing", None), "pnicSpec", None) or ()
        pnics += len(specs)
        resolved += sum(spec.uplinkPortKey in names for spec in specs)
    return [
        f"hosts={len(rows)} hosts_with={len(found)} switches={sum(map(len, found))}"
        f" pnics={pnics} uplink_names_resolved={resolved}"
    ]


def _recorded(observation: DvsObservation | None) -> bool:
    """この読み取りを同期が成功とするか（対象が見えたのに値を 1 つも読めなければ失敗）。"""
    return observation is not None and bool(observation.values or not observation.objects)


def _dvs_app_lines(app: lib.LimitedRead[DvsObservation]) -> list[str]:
    lines = [f"[8-2] app_read {app.status} app_sync={'ok' if _recorded(app.value) else 'fail'}"]
    if app.value is not None:
        for category in ("dvs", "dvs_portgroup"):
            recorded, carried, unknown = (
                sum(key[1] == category for key in keys)
                for keys in (app.value.values, app.value.carry_over, app.value.unknown_types)
            )
            lines.append(
                f"[8-2] app_read {category} recorded={recorded} carried={carried} unknown_type={unknown}"
            )
        # 値が空のままの項目が分かるよう、正規化した後の項目ごとの数も判定の側に出す。
        lines += _normalized_lines(app.value)
    return [*lines, f"[8-6] app_read {app.timing}"]


class _Stopped(Exception):
    """時間切れ・接続の失敗・ログインの切れ。残りの読み取りを送らない。"""


class _DvsProbe:
    """読み取りを 1 つずつ送り、結果をすぐに出す。"""

    def __init__(self, si: Any, content: Any, timeout: float) -> None:
        self.si, self.content, self.timeout = si, content, timeout
        self.limit = timeout * _TAIL_READ_FRACTION
        # まだ送っていない読み取り: 本体の 2 回、本体のパス、関係、狭いパス、proxySwitch。
        self.unsent = 4 + len(DVS_PATHS) + sum(map(len, _DVS_NARROW_PATHS.values()))

    def read[T](self, limit: float, read: Callable[[float], T]) -> lib.LimitedRead[T]:
        self.unsent -= 1
        return lib.limited_read(self.content, limit, read)

    def app_read(self) -> lib.LimitedRead[DvsObservation]:
        return self.read(self.limit, lambda deadline: read_dvs_config(self.content, deadline=deadline))

    def path(self, kind: Any, path: str, limit: float, label: str = "") -> tuple[list[PropertyRow] | None, Counter[str]]:
        copy, recorder = lib.recording(self.content)
        read = self.read(
            limit, lambda deadline: read_overview(copy, {kind: ("name", path)}, deadline=deadline)[0]
        )
        line = f"{label or '[8-2] path'} {kind._wsdlName} {path} "
        if read.value is None:
            line += str(read.error)
        elif not read.value:
            line += "unverified objects=0（0 件なので、パスが通るかは未確認）"
        else:
            line += f"ok {_path_stats(read.value, path)}"
        faults = f" faults={lib.fault_names(recorder.faults)}" if recorder.faults else ""
        lib.emit(f"{line}{faults} seconds={read.seconds:.3f}")
        self.stop_if_fatal(read)
        return read.value, recorder.faults

    def stop_if_fatal(self, read: lib.LimitedRead[Any]) -> None:
        if read.fatal:
            raise _Stopped(read.error)

    def run(self, interval: int) -> int:
        login = lib.read_login(self.content)
        lib.emit("== 判定の材料（計画書 3.4 の 4）。これだけでは有効にできない（6.1）", lib.version_line(self.content))
        try:
            return self._run(login, interval)
        except _Stopped as stopped:
            lib.emit(f"== 中止 {stopped}。残りの読み取りを送らずに止めた skipped_reads={self.unsent}")
            return 1

    def _run(self, login: tuple[str | None, str], interval: int) -> int:
        app = self.app_read()
        lib.emit(*_dvs_app_lines(app))
        lib.emit(lib.session_line(self.content, login, self.limit))
        self.stop_if_fatal(app)
        # 本体の上限の近くでも大きさを測れるよう、本体のパスは同期の全体の上限まで待つ。
        raw: dict[Any, list[PropertyRow] | None] = {}
        faults: Counter[str] = Counter()
        for kind, paths in DVS_PATHS.items():
            path = paths[-1]
            rows, found = self.path(kind, path, self.timeout)
            raw[kind] = rows
            faults += found
            if rows is not None:
                lib.emit(*lib.guarded(f"[8-6] size {kind._wsdlName}", lambda: [
                    f"objects={len(rows)} bytes_per_object {lib.distribution(lib.json_size(row.get(path)) for row in rows)}"
                ]))
        switches, portgroups = raw[_DVS], raw[_DVPG]
        counts = ["unread" if rows is None else str(len(rows)) for rows in (switches, portgroups)]
        missing = sum(bool(row.missing) for rows in raw.values() for row in rows or ())
        lib.emit(
            f"[8-1] objects dvs={counts[0]} dvs_portgroup={counts[1]}",
            f"[8-9] missing_set objects={missing} faults={lib.fault_names(faults)}",
        )
        relations = self.read(self.timeout, lambda deadline: read_inventory(self.content))
        if relations.value is None:
            condition = f"unknown relation_read={relations.error}"
        else:
            # 記録が無い環境で、本体が要求を送る条件（計画書 2.1）。
            visible = sum(obj.entity_type == DVS_PORTGROUP_TYPE for obj in relations.value.objects.values())
            condition = f"{'yes' if visible else 'no'} relation_portgroups={visible}"
        lib.emit(f"[8-3] app_would_read={condition}")
        self.stop_if_fatal(relations)
        if switches == [] and portgroups == []:
            lib.emit("[8-1] 分散スイッチも分散ポートグループも 1 つも見えません。パスと値は確かめられていません。")
            return 0 if app.value is not None else 1

        lib.emit("== 内訳")
        if app.value is not None:
            objects = app.value.objects.values()
            lib.emit(*lib.counted("[8-2] object", lambda: (f"type={obj.entity_type}" for obj in objects)))
        if switches is not None:
            lib.emit(*_switch_lines(switches, portgroups))
        if portgroups is not None:
            lib.emit(*_setting_lines("dvs_portgroup", [row.get(_PORT_CONFIG) for row in portgroups]))
        for kind, paths in _DVS_NARROW_PATHS.items():
            for path in paths:
                self.path(kind, path, self.limit)
        hosts, _ = self.path(vim.HostSystem, _PROXY_SWITCH, self.limit, "[5.1-1] path")
        if hosts is not None:
            lib.emit(*lib.guarded("[5.1-1] proxy_switch", lambda: _proxy_switches(hosts)))
        if app.value is None or not _recorded(app.value):
            lib.emit("[3.4-6] changed not_compared（本体の読み取りが同期なら失敗になるため、2 回目は読まない）")
            return 1
        lib.keep_alive_wait(self.si, interval, sleep)
        again = self.app_read()
        lib.emit(f"[8-6] app_read2 {again.status} app_sync={'ok' if _recorded(again.value) else 'fail'} {again.timing}")
        if again.value is None or not _recorded(again.value):
            # 対象は見えたが値を 1 つも読めない回は、同期なら失敗になる。比べると「全部が消えた」と読めてしまう。
            lib.emit("[3.4-6] changed not_compared（2 回目の本体の読み取りが同期なら失敗になるため）")
            return 1
        before, after = app.value.values, again.value.values
        lib.emit(
            f"[3.4-6] compared={len(before.keys() & after.keys())}"
            f" only_before={len(before.keys() - after.keys())} only_after={len(after.keys() - before.keys())}",
            *(f"[3.4-6] {line}" for line in _changed_lines(before, after)),
        )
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
                probe = _DvsProbe(si, content, settings.inventory_sync_timeout_seconds)
                return probe.run(args.interval_seconds)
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
