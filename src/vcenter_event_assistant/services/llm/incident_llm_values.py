"""Issue #555 の材料で、そのまま送ってよい組み込みの値の一覧と、引き直す定数の表（計画書 2.1・2.1.1）。

プラグインや外部が任意の文字列を入れられる欄と、型が ``str`` の欄は、ここに有る値だけを送る。

- コードの型と定数から作れる一覧は、出どころを import して作る（漏れ止めのテストの守りに触れないことを
  確かめた。``tests/test_storage_nfs_not_exported.py``）。
- 収集やプラグインのパッケージにある一覧は、import が収集の処理へ広がらないよう写して持ち、出どころとの
  一致を ``tests/services/llm/test_incident_llm_material.py`` で固定する。
"""

from __future__ import annotations

from typing import get_args

from vcenter_event_assistant.api.schemas.alerts import AlertRuleType
from vcenter_event_assistant.rules.config_changes import CONFIG_CHANGE_LABELS
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS

# 遠隔のログのコレクタの組み込みの種類（config.py の PRESETS）。
LOG_KINDS = frozenset({"vmkernel", "hostd", "vpxa", "vpxd"})
# タイムラインのログの項目の entity_type（incident_timeline_view.py の _LOG_ENTITY_TYPE）。
LOG_ENTITY_TYPE = "host"
# 対象の種類: プラグイン API が受け付ける vSphere の管理対象の型と、ログの項目の値。
ENTITY_TYPES = frozenset({
    "ClusterComputeResource", "ComputeResource", "Datacenter", "Datastore", "DistributedVirtualPortgroup",
    "DistributedVirtualSwitch", "Folder", "HostSystem", "ManagedEntity", "Network", "OpaqueNetwork",
    "ResourcePool", "StoragePod", "VirtualApp", "VirtualMachine", "VmwareDistributedVirtualSwitch",
    LOG_ENTITY_TYPE,
})
# 名前をホスト名の区分（host）で置き換える対象の種類。
HOST_ENTITY_TYPES = frozenset({"HostSystem", LOG_ENTITY_TYPE})
# 組み込みのコレクタのメトリクスのキー。
METRIC_KEYS = frozenset({
    "datastore.space.used_bytes", "datastore.space.used_pct", "host.cpu.ready_pct", "host.cpu.usage_pct",
    "host.disk.max_latency_ms", "host.disk.read_kbps", "host.disk.usage_kbps", "host.disk.write_kbps",
    "host.mem.state", "host.mem.usage_pct", "host.net.bytes_rx_kbps", "host.net.bytes_tx_kbps",
    "host.net.dropped_rx_total", "host.net.dropped_tx_total", "host.net.errors_rx_total",
    "host.net.errors_tx_total", "host.net.usage_kbps", "vm.cpu.costop_pct", "vm.cpu.ready_pct",
    "vm.disk.latency_ms", "vm.mem.balloon_bytes", "vm.mem.swapped_bytes",
})
# 通知履歴の状態（db/models.py の AlertHistory.state。型の Literal が無いので、書く箇所から集めた）。
ALERT_STATES = frozenset({"firing", "resolved", "stale"})

# 組み込みの障害パターンの題と説明（pattern_id から引き直す）。
PATTERN_TITLES = {pattern.id: pattern.title for pattern in BUILTIN_PATTERNS}
PATTERN_DESCRIPTIONS = {pattern.id: pattern.description for pattern in BUILTIN_PATTERNS}

# 欄の規則（``V:<名前>``）から引く一覧。
ALLOWED_VALUES: dict[str, frozenset[str]] = {
    "log_kind": LOG_KINDS,
    "entity_type": ENTITY_TYPES,
    "metric_key": METRIC_KEYS,
    "alert_rule_type": frozenset(get_args(AlertRuleType)),
    "alert_state": ALERT_STATES,
    "config_change_kind": frozenset(CONFIG_CHANGE_LABELS),
    "pattern_id": frozenset(PATTERN_TITLES),
}

# 欄の規則（``C:<名前>``）から引く定数の表: 鍵の欄の名前と、鍵 → 送る値。応答の値は使わない。
CONSTANTS: dict[str, tuple[str, dict[str, str]]] = {
    "pattern_title": ("pattern_id", PATTERN_TITLES),
    "pattern_description": ("pattern_id", PATTERN_DESCRIPTIONS),
    "config_change_label": ("kind", CONFIG_CHANGE_LABELS),
}

# 出どころの表（``STRING_SOURCES`` の ``constant:<名前>``）の名前 → 表。名前が実在することをテストで確かめる。
NAMED_CONSTANTS: dict[str, dict[str, str]] = {name: table for name, (_, table) in CONSTANTS.items()}
