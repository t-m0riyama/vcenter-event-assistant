"""モックモードとシードで共有するインベントリの構成。"""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.entity_state import utc_text
from vcenter_event_assistant.collectors.config_values import ConfigValue, Value, value_hash
from vcenter_event_assistant.collectors.dvs_config import (
    DVS_PORTGROUP_TYPE,
    INHERITED,
    DvsObservation,
)
from vcenter_event_assistant.collectors.inventory import (
    InventoryObjectData,
    InventoryObservation,
)
from vcenter_event_assistant.collectors.inventory_config import (
    ConfigBaseline,
    ConfigObservation,
    select_vm_details,
)
from vcenter_event_assistant.collectors.pnic_state import PnicRead
from vcenter_event_assistant.collectors.storage_mapping import (
    MappingDatastore,
    StorageMappingRead,
)
from vcenter_event_assistant.collectors.storage_mounts import (
    MountDatastore,
    MountHost,
    StorageMountRead,
)
from vcenter_event_assistant.collectors.storage_path_reads import (
    HostFull,
    PathHost,
    StoragePathRead,
)
from vcenter_event_assistant.collectors.storage_path_values import host_values
from vcenter_event_assistant.collectors.storage_paths import LunReading, MountReading, PathReading
from vcenter_event_assistant.mocks.mock_collectors import MOCK_HOST_MOID, MOCK_VM_MOID
from vcenter_event_assistant.services.entity_state import (
    VCENTER_ENTITY_TYPE,
    VCENTER_MOID,
    EntityStateObservation,
    ObservedEntity,
    StateValue,
)

MOCK_INVENTORY_SLOT_SECONDS = 30 * 60
MOCK_INSTANCE_UUID = "3a7754a0-6b11-42b7-bef5-d97c254dc3ff"

SCREENSHOT_VCENTER_NAME = "screenshot-e2e-vc"
SCREENSHOT_HOSTS = (("host-9001", "demo-esxi-01"), ("host-9002", "demo-esxi-02"))
SCREENSHOT_VMS = (
    ("vm-9001", "demo-vm-01"),
    ("vm-9002", "demo-vm-02"),
    ("vm-9003", "demo-vm-03"),
    ("vm-9004", "demo-vm-04"),
)
SCREENSHOT_DATASTORE = ("datastore-1001", "demo-datastore")

_CLUSTER = "domain-c-mock-01"
# モックのインベントリのホスト（moid, 名前）。開発用の種のイベントもこのホストを対象にする。
MOCK_HOSTS = ((MOCK_HOST_MOID, "esxi-mock-01"), ("host-mock-02", "esxi-mock-02"))
_HOSTS = MOCK_HOSTS
_VMS = (
    (MOCK_VM_MOID, "vm-mock-web-01"),
    ("vm-mock-02", "vm-mock-app-02"),
    ("vm-mock-03", "vm-mock-db-03"),
    ("vm-mock-04", "vm-mock-cache-04"),
    ("vm-mock-05", "vm-mock-worker-05"),
    ("vm-mock-06", "vm-mock-search-06"),
    ("vm-mock-07", "vm-mock-queue-07"),
    ("vm-mock-08", "vm-mock-api-08"),
    ("vm-mock-09", "vm-mock-monitor-09"),
    ("vm-mock-10", "vm-mock-batch-10"),
    ("vm-mock-11", "vm-mock-files-11"),
    ("vm-mock-12", "vm-mock-backup-12"),
    ("vm-mock-13", "vm-mock-report-13"),
)
_DATASTORES = (
    ("datastore-mock-01", "mock-datastore"),
    ("datastore-mock-02", "mock-datastore-02"),
)
_NETWORKS = ("network-mock-01", "dvportgroup-mock-02")


def mock_inventory(
    now: datetime, *, vcenter_name: str = "", screenshot_before_move: bool = False
) -> InventoryObservation:
    """通常は 30 分ごとに VM が移り、スクリーンショット用には移動方向を固定する。"""
    hosts, vms, datastores = _HOSTS, _VMS, _DATASTORES
    if vcenter_name == SCREENSHOT_VCENTER_NAME:
        moving_host = 0 if screenshot_before_move else 1
        # タイムラインとグラフにある対象の moid を使う。
        hosts, vms, datastores = (
            SCREENSHOT_HOSTS,
            SCREENSHOT_VMS,
            (SCREENSHOT_DATASTORE, _DATASTORES[1]),
        )
    else:
        moving_host = (int(now.timestamp()) // MOCK_INVENTORY_SLOT_SECONDS) % len(hosts)

    objects = {
        _CLUSTER: InventoryObjectData("ClusterComputeResource", "mock-cluster"),
        _NETWORKS[0]: InventoryObjectData("Network", "mock-management"),
        _NETWORKS[1]: InventoryObjectData(
            "DistributedVirtualPortgroup", "mock-workload"
        ),
    }
    for kind, entries in (
        ("HostSystem", hosts),
        ("VirtualMachine", vms),
        ("Datastore", datastores),
    ):
        objects.update(
            {moid: InventoryObjectData(kind, name) for moid, name in entries}
        )

    relations = {("host_cluster", host, _CLUSTER) for host, _ in hosts}
    relations.update(
        ("host_datastore", host, ds) for host, _ in hosts for ds, _ in datastores
    )
    relations.update(
        ("host_network", host, net) for host, _ in hosts for net in _NETWORKS
    )
    for index, (vm, _) in enumerate(vms):
        host_index = moving_host if index == 0 else index % len(hosts)
        relations.add(("vm_host", vm, hosts[host_index][0]))
        relations.add(("vm_datastore", vm, datastores[index % len(datastores)][0]))
        relations.add(("vm_network", vm, _NETWORKS[1]))
    return InventoryObservation(MOCK_INSTANCE_UUID, objects, relations, set())


def mock_inventory_config(
    now: datetime,
    *,
    observation: InventoryObservation,
    vcenter_name: str = "",
    baselines: dict[str, ConfigBaseline] | None = None,
) -> ConfigObservation:
    """関係のモックと同じ対象の構成を返す。"""
    started_at = utcnow()
    result = ConfigObservation(
        observation.instance_uuid, started_at, started_at, "configurationEx"
    )
    screenshot = vcenter_name == SCREENSHOT_VCENTER_NAME
    slot = int(now.timestamp()) // MOCK_INVENTORY_SLOT_SECONDS
    vm_values: dict[str, ConfigValue] = {}
    for moid, obj in observation.objects.items():
        match obj.entity_type:
            case "HostSystem":
                result.values[moid, "host_build"] = {
                    "version": "8.0.2",
                    "build": "21997540",
                }
                result.values[moid, "host_vswitch"] = {
                    "vSwitch0": {
                        "mtu": 1500,
                        "uplinks": ["vmnic0", "vmnic1"],
                        "teaming_policy": "loadbalance_srcid",
                        "active_nics": ["vmnic0"],
                        "standby_nics": ["vmnic1"],
                        "allow_promiscuous": False,
                        "mac_changes": False,
                        "forged_transmits": False,
                    }
                }
                result.values[moid, "host_portgroup"] = {
                    "VM Network": {
                        "vlan_id": 20
                        if screenshot and moid == SCREENSHOT_HOSTS[0][0]
                        else 0,
                        "vswitch": "vSwitch0",
                        "teaming_policy": None,
                        "active_nics": None,
                        "standby_nics": None,
                        "allow_promiscuous": None,
                        "mac_changes": None,
                        "forged_transmits": None,
                    }
                }
            case "ClusterComputeResource":
                result.values[moid, "cluster_ha"] = {
                    "enabled": True,
                    "host_monitoring": "enabled",
                    "vm_monitoring": None,
                    "admission_control_enabled": False,
                    "admission_control_policy": None,
                    "failover_level": None,
                    "auto_compute": None,
                    "cpu_failover_percent": None,
                    "memory_failover_percent": None,
                    "failover_hosts": None,
                    "restart_priority": "medium",
                    "isolation_response": None,
                }
                result.values[moid, "cluster_drs"] = {
                    "enabled": True,
                    "default_vm_behavior": "fullyAutomated",
                    "vmotion_rate": 3,
                }
            case "VirtualMachine":
                demo_vm = screenshot and moid == SCREENSHOT_VMS[0][0]
                changing = moid == _VMS[0][0]
                vm_values[moid] = {
                    "num_cpu": 4 if demo_vm or (changing and slot % 2 == 1) else 2,
                    "cores_per_socket": 1,
                    "memory_mb": 8192 if demo_vm else 4096,
                    "hardware_version": "vmx-21",
                    "guest_id": "otherGuest64",
                    "cpu_reservation_mhz": 0,
                    "cpu_limit_mhz": -1,
                    "cpu_shares": "normal",
                    "memory_reservation_mb": 0,
                    "memory_limit_mb": -1,
                    "memory_shares": "normal",
                    "devices": {},
                }
            case _:
                continue
        result.objects[moid] = obj

    result.change_versions = {
        moid: value_hash(value) for moid, value in vm_values.items()
    }
    selected = select_vm_details(result.change_versions, baselines or {})
    result.values.update({(moid, "vm_config"): vm_values[moid] for moid in selected})
    result.unchanged_vms = vm_values.keys() - set(selected)
    result.observed_at = utcnow()
    return result


def mock_dvs_config(observation: InventoryObservation, *, now: datetime | None = None) -> DvsObservation:
    """分散スイッチ 1 つと、関係のモックにある分散ポートグループの構成。VLAN は 30 分ごとに変わる。"""
    started_at = now or utcnow()
    slot = int(started_at.timestamp()) // MOCK_INVENTORY_SLOT_SECONDS
    defaults: ConfigValue = {
        "vlan": "0",
        "teaming_policy": "loadbalance_srcid",
        "active_uplinks": ["Uplink 1", "Uplink 2"],
        "standby_uplinks": [],
        "allow_promiscuous": False,
        "mac_changes": False,
        "forged_transmits": False,
        "blocked": False,
    }
    result = DvsObservation(observation.instance_uuid, started_at, started_at)
    result.objects["dvs-mock-01"] = InventoryObjectData("VmwareDistributedVirtualSwitch", "mock-dvs")
    result.values["dvs-mock-01", "dvs"] = {
        "mtu": 1500,
        "uplinks": ["Uplink 1", "Uplink 2"],
        **{f"default_{key}": value for key, value in defaults.items()},
    }
    for moid, obj in observation.objects.items():
        if obj.entity_type == DVS_PORTGROUP_TYPE:
            result.objects[moid] = obj
            result.values[moid, "dvs_portgroup"] = {
                **dict.fromkeys(defaults, INHERITED), "vlan": "20" if slot % 2 else "10"
            }
    return result


# 状態のモックの固定の時刻。ホストの起動時刻とスナップショットの作成日時に使う。
MOCK_HOST_BOOT_TIME = "2026-11-01T03:00:00Z"
MOCK_SNAPSHOT_CREATED_AT = "2026-11-15T01:00:00Z"


# センサーの情報を返さないホストの要約（正規化の normalize_health_runtime と同じ形）。
MOCK_SENSORS_UNAVAILABLE: StateValue = {
    "available": False,
    "runtime": True,
    "numeric_sensors": 0,
    "hardware_elements": None,
    "dropped": 0,
    "non_hardware_sensors": 0,
}
MOCK_FAN_SENSOR = "id:0.29.0.1"


def mock_host_sensors(*, fan_health: str = "green") -> dict[tuple[str, str], StateValue]:
    """センサーを持つホストの値（温度・ファン・電源の 3 つと、メモリと CPU の状態）。"""

    def sensor(name: str, kind: str, health: str, reading: int, modifier: int, unit: str) -> StateValue:
        return {
            "name": name,
            "type": kind,
            "health": health,
            "reading": reading,
            "unit_modifier": modifier,
            "base_units": unit,
            "rate_units": None,
        }

    return {
        ("host.sensor", "id:0.32.0.1"): sensor("CPU1 Temp", "temperature", "green", 4500, -2, "Degrees C"),
        ("host.sensor", MOCK_FAN_SENSOR): sensor("Fan 1", "fan", fan_health, 5400, 0, "RPM"),
        ("host.sensor", "id:0.10.0.1"): sensor("Power Supply 1", "power", "green", 230, 0, "Watts"),
        ("host.hardware_status", "memory/DIMM A1"): {
            "category": "memory", "name": "DIMM A1", "status": "green",
        },
        ("host.hardware_status", "cpu/CPU 1"): {"category": "cpu", "name": "CPU 1", "status": "green"},
        ("host.sensors", ""): {
            "available": True,
            "runtime": True,
            "numeric_sensors": 3,
            "hardware_elements": 2,
            "dropped": 0,
            "non_hardware_sensors": 0,
        },
    }


def mock_host_time(*, drifting: bool) -> dict[tuple[str, str], StateValue]:
    """ホストの時刻の差と NTP の設定（正規化の measure_skew・normalize_ntp と同じ形。Issue #565）。

    ``drifting`` のホストは、時刻がしきい値（30 秒）を超えて進み、NTP のサービスが止まっている
    （要注意のホストの API に必ず 1 台出る）。
    """
    return {
        ("host.time", ""): {
            "skew_seconds": 42.5 if drifting else 0.06,
            "round_trip_seconds": 0.05,
            "uncertainty_seconds": 0.03,
            "exceeds": drifting,
            "threshold_seconds": 30,
        },
        ("host.ntp", ""): {
            "protocol": "ntp",
            "servers": ["ntp1.example.com", "ntp2.example.com"],
            "server_count": 2,
            "running": not drifting,
            "policy": "off" if drifting else "on",
            "ptp_running": None,
        },
    }


# 証明書の期限のモック（Issue #565 の 2 つ目）。1 台目は十分に先、2 台目は切れている（期限の一覧に必ず出る）。
MOCK_CERTIFICATE_GOOD = "2035-01-01T00:00:00Z"
MOCK_CERTIFICATE_EXPIRED = "2026-01-15T00:00:00Z"
MOCK_VCENTER_CERTIFICATE = "2031-06-30T00:00:00Z"
# 評価版のライセンスの残りの日数（基準の日の 0 時から数える。既定の 30 日以内なので「期限が近い」に出る）。
MOCK_EVALUATION_DAYS = 20
# 評価版の期限の基準（プロセスを起動した日の UTC の 0 時）。読んだ時刻から決めると、回の間に UTC の 0 時が
# 入ったときに期限が 1 日ずれて変化の行ができる（シードとその後のモックの収集も同じ基準を使う）。
# 同じプロセスの中では毎回同じ値になる。再起動すると基準が進み、日が変わっていれば変化が 1 つできる。
MOCK_LICENSE_ANCHOR = utcnow().astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def mock_host_certificate(*, expired: bool) -> dict[tuple[str, str], StateValue]:
    """ホストの証明書（正規化の normalize_certificate_info と同じ形）。"""
    return {
        ("host.certificate", ""): {
            "not_after": MOCK_CERTIFICATE_EXPIRED if expired else MOCK_CERTIFICATE_GOOD,
            "status": "expired" if expired else "good",
        }
    }


def mock_vcenter_entity(
    hosts: list[tuple[str, str]], vcenter_name: str, *, license_anchor: datetime | None = None
) -> ObservedEntity:
    """vCenter 単位の対象（ライセンスと TLS の証明書。VCenterRead と同じ形）。

    vCenter は期限の無いライセンス、1 台目のホストは評価版（基準の日の 0 時 + 20 日で切れる）。
    基準は ``license_anchor``（省くと ``MOCK_LICENSE_ANCHOR``）で、読んだ時刻には依らないので、
    UTC の 0 時をまたぐ回でも変化の行を作らない。
    """
    anchor = license_anchor if license_anchor is not None else MOCK_LICENSE_ANCHOR
    day = anchor.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    licenses: dict[tuple[str, str], StateValue] = {
        ("vcenter.license", MOCK_INSTANCE_UUID): {
            "license_name": "VMware vCenter Server Standard",
            "edition_key": "vc.standard.instance",
            "evaluation": False,
            "target": "vcenter",
            "entity_name": vcenter_name or "mock-vcenter",
            "expires_at": None,
            "expiration": "none",
        },
    }
    if hosts:
        moid, name = hosts[0]
        licenses["vcenter.license", moid] = {
            "license_name": "Evaluation Mode",
            "edition_key": "eval",
            "evaluation": True,
            "target": "host",
            "entity_name": name,
            "expires_at": utc_text(day + timedelta(days=MOCK_EVALUATION_DAYS)),
            "expiration": "date",
        }
    return ObservedEntity(
        VCENTER_ENTITY_TYPE,
        vcenter_name or None,
        {
            **licenses,
            ("vcenter.licenses", ""): {
                "assignments": len(licenses),
                "dated": len(licenses) - 1,
                "evaluation": len(licenses) - 1,
                "unreadable": 0,
                "skipped": 0,
                "dropped": 0,
                "unassigned": 0,
            },
            ("vcenter.certificate", ""): {
                "not_after": MOCK_VCENTER_CERTIFICATE,
                "source": "tls_peer",
            },
        },
    )


def _vm_state(
    *, powered_on: bool, snapshots: int, tools_stopped: bool = False
) -> dict[tuple[str, str], StateValue]:
    tools: StateValue
    heartbeat: StateValue
    if powered_on and tools_stopped:
        # 要注意の VM（Tools が動いていない）の例。Tools が止まるとハートビートは gray になる。
        tools = {"running": "guestToolsNotRunning", "version": "guestToolsCurrent", "reason": None}
        heartbeat = {"status": "gray", "reason": None}
    elif powered_on:
        tools = {"running": "guestToolsRunning", "version": "guestToolsCurrent", "reason": None}
        heartbeat = {"status": "green", "reason": None}
    else:
        # 電源が切れた VM は、正規化（collectors/entity_state.py）と同じ値にする。
        tools = {"running": None, "version": "guestToolsCurrent", "reason": "powered_off"}
        heartbeat = {"status": None, "reason": "powered_off"}
    return {
        ("vm.power", ""): {"power_state": "poweredOn" if powered_on else "poweredOff"},
        ("vm.tools", ""): tools,
        ("vm.heartbeat", ""): heartbeat,
        ("vm.snapshots", ""): {
            "count": snapshots,
            "oldest_created_at": MOCK_SNAPSHOT_CREATED_AT if snapshots else None,
        },
    }


def mock_entity_states(
    now: datetime,
    *,
    observation: InventoryObservation,
    vcenter_name: str = "",
    license_anchor: datetime | None = None,
) -> EntityStateObservation:
    """関係のモックと同じ VM とホストの状態を返す。

    ``license_anchor`` は評価版のライセンスの期限の基準（省くとプロセスの起動の日。``mock_vcenter_entity``）。

    通常は 30 分ごとに 2 台目の VM の電源とスナップショットの数、1 台目のホストのファンの状態
    （緑と黄）が入れ替わる（変化の行が入る）。2 台目のホストはセンサーの情報を返さない。
    スクリーンショット用の値は時刻で変えない（シードが変化を作る）。
    どちらでも 3 台目の VM は Tools が動いていない（要注意の VM の API に必ず 1 台出る）。
    """
    started_at = utcnow()
    result = EntityStateObservation(observation.instance_uuid, started_at, started_at, {})
    screenshot = vcenter_name == SCREENSHOT_VCENTER_NAME
    odd_slot = (int(now.timestamp()) // MOCK_INVENTORY_SLOT_SECONDS) % 2 == 1
    for moid, obj in observation.objects.items():
        if obj.entity_type == "HostSystem":
            # 1 台目のホストはセンサーを持ち、2 台目はセンサーの情報を返さない（受け入れ条件 3 の形）。
            with_sensors = moid in (_HOSTS[0][0], SCREENSHOT_HOSTS[0][0])
            fan_health = "yellow" if not screenshot and odd_slot else "green"
            result.entities[moid] = ObservedEntity(
                "HostSystem",
                obj.name,
                {
                    ("host.boot", ""): {"boot_time": MOCK_HOST_BOOT_TIME},
                    ("host.maintenance", ""): {"in_maintenance": False},
                    ("host.connection", ""): {"connection_state": "connected"},
                    ("host.overall_status", ""): {"status": "green"},
                    **(
                        mock_host_sensors(fan_health=fan_health)
                        if with_sensors
                        else {("host.sensors", ""): MOCK_SENSORS_UNAVAILABLE}
                    ),
                    # 2 台目のホストは時刻がずれ、NTP が止まっている（要注意のホストの例）。
                    **mock_host_time(drifting=not with_sensors),
                    # 2 台目のホストは証明書が切れている（期限の一覧の例）。
                    **mock_host_certificate(expired=not with_sensors),
                },
                # 情報が無いホストは、要素のキーを持ち越す（正規化と同じ）。
                carry_over=set() if with_sensors else {"host.sensor", "host.hardware_status"},
            )
        elif obj.entity_type == "Datastore":
            result.entities[moid] = ObservedEntity(
                "Datastore", obj.name, {("datastore.overall_status", ""): {"status": "green"}}
            )
        elif obj.entity_type == "VirtualMachine":
            changing = not screenshot and moid == _VMS[1][0] and odd_slot
            # スクリーンショット用は 2 台目の VM がスナップショットを 1 つ持つ。
            snapshots = 1 if changing or (screenshot and moid == SCREENSHOT_VMS[1][0]) else 0
            stopped = moid in (_VMS[2][0], SCREENSHOT_VMS[2][0])
            result.entities[moid] = ObservedEntity(
                "VirtualMachine",
                obj.name,
                _vm_state(powered_on=not changing, snapshots=snapshots, tools_stopped=stopped),
            )
    hosts = [
        (moid, obj.name)
        for moid, obj in observation.objects.items()
        if obj.entity_type == "HostSystem"
    ]
    result.entities[VCENTER_MOID] = mock_vcenter_entity(hosts, vcenter_name, license_anchor=license_anchor)
    result.observed_at = utcnow()
    return result


def mock_host_pnics(observation: InventoryObservation) -> PnicRead:
    """ホストごとに、10 Gbps でつながった NIC と、使っていない NIC を 1 つずつ（Issue #567）。時刻で変えない。

    最後のホストは、1 つ目が最大より遅く、手で半二重に決めた NIC を 1 つ持つ（画面の印の例）。
    """
    now = utcnow()
    common: dict[str, Value] = {"configured_speed_mb": None, "configured_duplex": None, "max_speed_mb": 10_000}
    nics: dict[str, dict[str, Value]] = {
        "vmnic0": {"link": "up", "speed_mb": 10_000, "duplex": True, **common},
        "vmnic1": {"link": "down", "speed_mb": None, "duplex": None, **common},
    }
    hosts = [moid for moid, item in observation.objects.items() if item.entity_type == "HostSystem"]
    slow: dict[str, dict[str, Value]] = {
        **nics,
        "vmnic0": {**nics["vmnic0"], "speed_mb": 1_000},
        "vmnic2": {**nics["vmnic0"], "speed_mb": 100, "duplex": False, "configured_speed_mb": 100, "configured_duplex": False},
    }
    return PnicRead(now, now, {moid: slow if moid == hosts[-1] else nics for moid in hosts})


def mock_storage_mounts(now: datetime, *, vcenter_name: str = "") -> StorageMountRead:
    """関係のモックと同じホストとデータストアの、ホストごとのマウントの状態（Issue #562 の PR E1）。

    すべてのホストがすべてのデータストアをマウントする（関係のモックの host_datastore と同じ）。
    1 つ目のデータストアは VMFS、2 つ目は NFS。通常は 30 分ごとに、2 台目のホストの NFS の
    マウントが届かなくなる（APD の始まり。変化の行が入る）。スクリーンショット用の値は時刻で変えない。
    """
    started_at = utcnow()
    screenshot = vcenter_name == SCREENSHOT_VCENTER_NAME
    hosts = SCREENSHOT_HOSTS if screenshot else _HOSTS
    datastores = (SCREENSHOT_DATASTORE, _DATASTORES[1]) if screenshot else _DATASTORES
    odd_slot = (int(now.timestamp()) // MOCK_INVENTORY_SLOT_SECONDS) % 2 == 1
    result = StorageMountRead(
        MOCK_INSTANCE_UUID,
        started_at,
        started_at,
        hosts={moid: MountHost(name, "connected") for moid, name in hosts},
    )
    for index, (ds, _) in enumerate(datastores):
        nfs = index == 1
        mounts = []
        for host_index, (host, _) in enumerate(hosts):
            down = nfs and host_index == 1 and odd_slot and not screenshot
            mounts.append(
                MountReading(
                    host=host,
                    info=True,
                    mounted=True,
                    accessible=not down,
                    inaccessible_reason="AllPathsDown_Start" if down else None,
                    access_mode="readWrite",
                    mount_failed_reason=None,
                    vmknic_name=nfs,
                    # 検証用の実機と同じく、NFS でも届いている間は偽（計画書 1.5）。
                    vmknic_active=False if nfs else None,
                    tcp_connections=1 if nfs else None,
                )
            )
        result.datastores[ds] = MountDatastore("NFS" if nfs else "VMFS", True, True, mounts)
    result.observed_at = utcnow()
    return result


# 模擬の共有の LUN とローカルの LUN（計画書 2.3 の「模擬のモード」）。
MOCK_SHARED_DEVICE = "naa.600a0b80001234560000000000000001"
MOCK_LOCAL_DEVICE = "mpx.vmhba0:C0:T0:L0"


def mock_storage_mapping(*, vcenter_name: str = "") -> StorageMappingRead:
    """関係のモックと同じデータストアの、LUN の対応と NFS の接続先（Issue #562 の PR C）。

    1 つ目のデータストア（VMFS）は、共有の LUN 1 つとローカルの LUN 1 つ（ホストごとに修飾した要素）を
    エクステントに持つ。2 つ目（NFS）は模擬の接続先を持つ。値は時刻で変えない（時刻の引数は取らない）。
    """
    started_at = utcnow()
    screenshot = vcenter_name == SCREENSHOT_VCENTER_NAME
    hosts = SCREENSHOT_HOSTS if screenshot else _HOSTS
    datastores = (SCREENSHOT_DATASTORE, _DATASTORES[1]) if screenshot else _DATASTORES
    (vmfs_moid, vmfs_name), (nfs_moid, nfs_name) = datastores[0], datastores[1]
    devices = {MOCK_SHARED_DEVICE: MOCK_SHARED_DEVICE}
    for host, _ in hosts:
        devices[f"{host}/{MOCK_LOCAL_DEVICE.lower()}"] = MOCK_LOCAL_DEVICE
    result = StorageMappingRead(MOCK_INSTANCE_UUID, started_at, started_at)
    result.datastores[vmfs_moid] = MappingDatastore(
        name=vmfs_name,
        datastore_type="VMFS",
        accessible=True,
        readable=True,
        kind="vmfs",
        vmfs_present=True,
        devices=devices,
    )
    result.datastores[nfs_moid] = MappingDatastore(
        name=nfs_name,
        datastore_type="NFS",
        accessible=True,
        readable=True,
        kind="nas",
        nfs={
            "type": "NFS",
            "security_type": None,
            "protocol_endpoint": False,
            "remote_host": "nfs-mock.example",
            "remote_path": "/export/mock",
            "remote_host_names": None,
            "remote_host_names_count": 0,
            "server_key": "nfs-mock.example",
        },
    )
    result.observed_at = utcnow()
    return result


# 2 つ目の模擬の共有の LUN（計画書 2.5 の「模擬のモード」: 共有の LUN 2 つとローカルの LUN 1 つ）。
MOCK_SHARED_DEVICE_2 = "naa.600a0b80001234560000000000000002"


def _mock_luns(host_index: int, *, down: bool) -> list[LunReading]:
    def path(adapter: str, target: int, lun: int, state: str = "active") -> PathReading:
        return PathReading(f"{adapter}:C0:T{target}:L{lun}", state, adapter)

    def disk(key: str, name: str, paths: tuple[PathReading, ...], *, local: bool) -> LunReading:
        return LunReading(key, name, "disk", local, ("ok",), "VMW_PSP_RR" if not local else "VMW_PSP_FIXED", paths)

    return [
        disk(
            "key-vim.host.ScsiDisk-1",
            MOCK_SHARED_DEVICE,
            (path("vmhba2", 0, 1), path("vmhba3", 0, 1, "dead" if down and host_index == 1 else "active")),
            local=False,
        ),
        disk("key-vim.host.ScsiDisk-2", MOCK_SHARED_DEVICE_2, (path("vmhba2", 0, 2), path("vmhba3", 0, 2)), local=False),
        disk("key-vim.host.ScsiDisk-0", MOCK_LOCAL_DEVICE, (path("vmhba0", 0, 0),), local=True),
    ]


def mock_storage_paths(
    now: datetime,
    *,
    vcenter_name: str = "",
    select_due: Callable[..., list[str]],
) -> StoragePathRead:
    """関係のモックと同じホストの、LUN とパスの full の読み取り（Issue #562 の PR E2a）。

    ホストごとに共有の LUN 2 つ（パス 2 本ずつ）とローカルの LUN 1 つ（パス 1 本）。通常は 30 分ごとに、
    2 台目のホストの 1 つ目の LUN の 2 本目のパスが dead になる（full の時期が来たときだけ変化の行が入る）。
    読むホストは本物と同じく ``select_due`` で選ぶ。light（PR E2b）は読まない（変化は full の時期にだけ入る）。
    スクリーンショット用の値は時刻で変えない。
    """
    started_at = utcnow()
    screenshot = vcenter_name == SCREENSHOT_VCENTER_NAME
    hosts = SCREENSHOT_HOSTS if screenshot else _HOSTS
    odd_slot = (int(now.timestamp()) // MOCK_INVENTORY_SLOT_SECONDS) % 2 == 1
    result = StoragePathRead(
        MOCK_INSTANCE_UUID,
        started_at,
        started_at,
        hosts={moid: PathHost(name, "connected", False) for moid, name in hosts},
    )
    result.due = list(select_due(MOCK_INSTANCE_UUID, result.hosts))
    index = {moid: i for i, (moid, _) in enumerate(hosts)}
    for moid in result.due:
        luns = _mock_luns(index[moid], down=odd_slot and not screenshot)
        result.full[moid] = HostFull("ok", host_values(moid, luns))
    result.observed_at = utcnow()
    return result
