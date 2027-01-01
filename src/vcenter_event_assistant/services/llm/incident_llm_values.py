"""Issue #555 の材料で、そのまま送ってよい組み込みの値の一覧と、引き直す定数の表（計画書 2.1・2.1.1）。

プラグインや外部が任意の文字列を入れられる欄と、型が ``str`` の欄は、ここに有る値だけを送る。

- コードの型と定数から作れる一覧は、出どころを import して作る（漏れ止めのテストの守りに触れないことを
  確かめた。``tests/test_storage_nfs_not_exported.py``）。
- 収集やプラグインのパッケージにある一覧は、import が収集の処理へ広がらないよう写して持ち、出どころとの
  一致を ``tests/services/llm/test_incident_llm_material.py`` で固定する。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, get_args

from vcenter_event_assistant.api.schemas.alerts import AlertRuleCreate, AlertRuleType
from vcenter_event_assistant.api.schemas.chat import IncidentTimelineManualSnapshotCreateResponse
from vcenter_event_assistant.api.schemas.diagnostics import DiagnosticRunRead
from vcenter_event_assistant.api.schemas.incidents import EntryKind, IncidentLevel
from vcenter_event_assistant.rules.config_changes import CONFIG_CHANGE_LABELS
from vcenter_event_assistant.services.diagnostics.catalog import BUILTIN_COMMANDS
from vcenter_event_assistant.services.diagnostics.ssh import ErrorCode, Product
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.incidents import CHANGE_LABELS, LINK_NAMES, STATUS_LABELS, IncidentStatus

# vSphere の EventSeverity を小文字にした値（collectors/events.py が小文字にそろえる）。
EVENT_SEVERITIES = frozenset({"error", "warning", "info", "user"})
# 遠隔のログのコレクタの重大度（parser.py の LEVEL。warn は warning にそろえる）。
LOG_SEVERITIES = frozenset({"panic", "critical", "error", "warning", "info", "debug", "verbose"})
# 遠隔のログのコレクタの組み込みの種類（config.py の PRESETS）。
LOG_KINDS = frozenset({"vmkernel", "hostd", "vpxa", "vobd", "fdm", "vpxd"})
# ホストの対応の無い、タイムラインのログの項目の entity_type（incident_timeline_view.py の _LOG_ENTITY_TYPE）。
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
    "datastore.latency.read_ms", "datastore.latency.write_ms",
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
    # 状態と期限のルールの種類（``entity_state``）も送る（2026-12-25 の利用者の決定）。条件の ID と段は送らない。
    # 平常との比較（``baseline_unusual``）も、種類の欄でだけ送る（2026-12-25 の利用者の決定）。種別・件数・平常の幅は送らない。
    "alert_rule_type": frozenset(get_args(AlertRuleType)),
    "alert_state": ALERT_STATES,
    "config_change_kind": frozenset(CONFIG_CHANGE_LABELS),
    "pattern_id": frozenset(PATTERN_TITLES),
    # インシデントの写し（DB の文字列の列。型が値を検査しないので一覧で確かめる）。
    "event_severity": EVENT_SEVERITIES,
    "log_severity": LOG_SEVERITIES,
    "incident_status": frozenset(get_args(IncidentStatus)),
    "incident_level": frozenset(get_args(IncidentLevel)),
    # 生成した文の写し（llm）を含む。
    "entry_kind": frozenset(get_args(EntryKind)),
    "alert_level": frozenset(get_args(AlertRuleCreate.model_fields["alert_level"].annotation)),
    "command_kind": frozenset(get_args(DiagnosticRunRead.model_fields["command_kind"].annotation)),
    "diagnostic_status": frozenset(get_args(DiagnosticRunRead.model_fields["status"].annotation)),
    "product": frozenset(get_args(Product)),
    "error_code": frozenset(get_args(ErrorCode)),
    "snapshot_kind": frozenset(
        get_args(IncidentTimelineManualSnapshotCreateResponse.model_fields["snapshot_kind"].annotation),
    ),
}

# 欄の規則（``C:<名前>``）から引く定数の表: 鍵の欄の名前と、鍵 → 送る値。応答の値は使わない。
CONSTANTS: dict[str, tuple[str, dict[str, str]]] = {
    "pattern_title": ("pattern_id", PATTERN_TITLES),
    "pattern_description": ("pattern_id", PATTERN_DESCRIPTIONS),
    "config_change_label": ("kind", CONFIG_CHANGE_LABELS),
}

# 経過の定型の文の語（services/incidents.py と api/routes/incidents.py）。紐付けの結果の語は関数の中の
# 定数なので写して持ち、文字列が元のコードにあることをテストで確かめる。
INCIDENT_STATUS_LABELS = STATUS_LABELS
INCIDENT_CHANGE_LABELS = CHANGE_LABELS
INCIDENT_LEVELS = get_args(IncidentLevel)
INCIDENT_LINK_NAMES = tuple(LINK_NAMES.values())
LINK_REASONS = ("紐付け済みでした", "見つかりませんでした", "結果がありませんでした", "上限を超えました")
# 組み込みの診断コマンドの題（command_ref から引き直す）と、引数の名前 → 型。
COMMAND_TITLES = {ref: command.title for ref, command in BUILTIN_COMMANDS.items()}
COMMAND_PARAMS = {
    ref: {d["name"]: d["type"] for d in command.param_definitions} for ref, command in BUILTIN_COMMANDS.items()
}
# 出どころの表（``STRING_SOURCES`` の ``constant:<名前>``）の名前 → 表。名前が実在することをテストで確かめる。
NAMED_CONSTANTS: dict[str, Mapping[str, Any]] = {
    **{name: table for name, (_, table) in CONSTANTS.items()},
    "command_titles": COMMAND_TITLES,
    "command_params": COMMAND_PARAMS,
}
