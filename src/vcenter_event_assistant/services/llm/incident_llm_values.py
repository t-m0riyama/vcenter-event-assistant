"""Issue #555 の材料で、そのまま送ってよい組み込みの値の一覧（計画書 2.1.1）。

プラグインや外部が任意の文字列を入れられる欄は、ここに有る値だけを送る。一覧は出どころを import せずに
写して持ち（材料のモジュールから収集や DB の処理へ import が広がらないように）、出どころとの一致は
``tests/services/llm/test_incident_llm_material.py`` で固定する。
"""

from __future__ import annotations

# vSphere の EventSeverity を小文字にした値（collectors/events.py が小文字にそろえる）。
EVENT_SEVERITIES = frozenset({"error", "warning", "info", "user"})
# 遠隔のログのコレクタの重大度（parser.py の LEVEL。warn は warning にそろえる）。
LOG_SEVERITIES = frozenset({"panic", "critical", "error", "warning", "info", "debug", "verbose"})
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

# 欄の規則（``V:<名前>``）から引く一覧。
ALLOWED_VALUES: dict[str, frozenset[str]] = {
    "event_severity": EVENT_SEVERITIES,
    "log_severity": LOG_SEVERITIES,
    "log_kind": LOG_KINDS,
    "entity_type": ENTITY_TYPES,
    "metric_key": METRIC_KEYS,
}

# 経過の定型の文の語（services/incidents.py と routes/incidents.py）。
STATUS_LABELS = {"open": "対応中", "monitoring": "様子見", "resolved": "解決"}
CHANGE_LABELS = {
    "title": "件名", "status": "状態", "level": "重大度", "assignee": "担当", "summary": "要約",
    "started_at": "開始の時刻",
}
INCIDENT_LEVELS = ("critical", "error", "warning")
LINK_NAMES = ("イベント", "通知", "スナップショット", "ログ")
LINK_REASONS = ("紐付け済みでした", "見つかりませんでした", "結果がありませんでした", "上限を超えました")
