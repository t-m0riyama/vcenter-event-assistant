"""Issue #555 の材料（LLM に送る構造）を、欄の許可リストで組み立てる（計画書 2 章・3.3）。

JSON 全体には匿名化をかけない。分類表で欄ごとに送り方を決め、表に無い欄は送らない。規則:

- ``P``: そのまま送る。出どころを ``STRING_SOURCES`` に書いていない欄は、数値・真偽・時刻の値だけを送り、
  文字列・配列・辞書の値は落とす（型どおりでない値は送らない）。
- ``N``: 送らない。
- ``M``: 入れ子の型。型の名前で、この表をたどる。配列は 20 件まで（``M+`` は切らない）。
- ``I:<区分>``: 値の全体を区分ごとのトークンに置き換える。配列は要素ごと。
- ``E``: 対象の名前。同じ型の ``entity_type`` がホストなら ``host``、それ以外は ``entity`` の区分。
- ``V:<一覧>``: 組み込みの値の一覧（``incident_llm_values.ALLOWED_VALUES``）に有る値だけを送る。配列は要素ごと。
- ``C:<表>``: 応答の値を使わず、鍵の欄から定数の表（``incident_llm_values.CONSTANTS``）を引き直して送る。
  鍵が表に無ければ送らない。
- ``S:<名前>``: 欄ごとの読み方（``_Builder._s_<名前>``）。

P の文字列の欄の出どころ（計画書 2.1 の総則）は ``STRING_SOURCES`` に持つ。``literal`` の欄は型の
``Literal`` の値だけを送る。出どころの無い欄の型違いの値も落とすので、``model_construct`` で作り直した応答が
来ても、一覧の外の文字列は出ない。

原文がトークンの形（``__LM_HOST_001__`` など）を含む値は、識別子の欄でもイベントの種別の欄でも送らない。
LLM が本物のトークンと見分けられず、戻すときに別の値へ連鎖するのを防ぐ（偽装の防止）。

型の欄が分類表とそろっていることは、``tests/services/llm/test_incident_llm_material.py`` で固定する。
"""

from __future__ import annotations

import math
import re
import types
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ValidationError

from vcenter_event_assistant.api.schemas import incident_timeline_view as timeline_schema
from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineViewItem,
    IncidentTimelineViewResponse,
)
from vcenter_event_assistant.db.models import (
    Incident,
    IncidentAlert,
    IncidentDiagnosticRun,
    IncidentEntry,
    IncidentEvent,
    IncidentLog,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
)
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    EventPatternScope,
    parse_event_pattern_context_key,
    parse_event_pattern_scope,
)
from vcenter_event_assistant.services.diagnostics.catalog import normalize_parameter
from vcenter_event_assistant.services.llm import incident_llm_values as values
from vcenter_event_assistant.services.llm.llm_anonymization import LlmAnonymizer

# 件数の上限（計画書 13.9 と 3.3）。overview はサーバーが 120 本以下に決めるので切らない。
CLUE_LIMIT = 20
EVENT_LIMIT = 50
ALERT_LIMIT = 20
LOG_LIMIT = 20
ENTRY_LIMIT = 50
DIAGNOSTIC_LIMIT = 10
SAVED_RESULT_LIMIT = 3


def _rules(rule: str, *names: str) -> dict[str, str]:
    return dict.fromkeys(names, rule)


TIMELINE_FIELDS: dict[str, dict[str, str]] = {
    "IncidentTimelineViewResponse": {
        **_rules("P", "from_utc", "to_utc", "anchor_utc", "bucket_seconds", "truncated", "total_items",
                 "config_change_items_total", "config_change_items_shown", "config_change_items_truncated"),
        "overview": "M+", "items": "S:items", "highlights": "M", "omitted_sources": "M",
        # 影響範囲・原因 VM・アラームの区間（Issue #578）は送らない（計画書 docs/plans/2026-12-10-detection-history-and-evidence.md の 9 章）。
        **_rules("N", "impact", "top_vms", "alarm_intervals", "omitted_sections"),
        # ログをどう絞ったか（Issue #569）は画面と調査資料の注記に使う値で、送らない。
        "log_scope": "N",
    },
    "IncidentTimelineOverviewBucket": _rules(
        "P", "bucket_start_utc", "event_total", "event_notable", "alert", "metric_breach", "log_error",
    ),
    "IncidentTimelineOmittedSource": _rules("P", "source", "reason"),
    "IncidentTimelineViewItem": {
        "id": "S:item_id",
        **_rules("P", "kind", "timestamp_utc", "end_utc", "level", "score", "count", "entity_match"),
        "config_change_kind": "V:config_change_kind",
        # 題は通知のルール名・ログのホスト名を含み、detail は本文（13.5）。
        **_rules("N", "title", "detail", "vcenter_id"),
        "entity_name": "E", "entity_type": "V:entity_type", "vcenter_name": "I:vcenter", "ref": "M",
    },
    "IncidentTimelineItemRef": {
        **_rules("P", "event_type", "scope_kind", "threshold_pct", "peak_value", "peak_at_utc", "sample_count",
                 "continues_from_before", "continues_after"),
        "alert_rule_type": "V:alert_rule_type", "alert_state": "V:alert_state",
        "metric_key": "V:metric_key", "entity_moid": "I:moid", "scope_value": "S:scope_value",
        "log_host": "I:host", "log_kind": "V:log_kind",
        **_rules("N", "alert_rule_name", "event_id", "alert_history_id", "alert_rule_id", "log_id", "log_link_unused"),
    },
    "IncidentTimelineHighlights": {
        **_rules("M", "first_signal", "top_entities", "new_event_types", "new_log_patterns",
                 "log_patterns_warming_up", "detected_pattern_rows", "config_changes", "unusual_event_types",
                 "unusual_metrics", "unusual_log_hosts"),
        # 単独の検知の並び。まとめた行と重なるので、まとめた行の無い古い保存の結果でだけ送る（3.3）。
        "detected_patterns": "S:legacy_patterns", "detected_patterns_total": "S:legacy_total",
        "omitted_patterns": "V:pattern_id", "config_change_counts": "S:config_change_counts",
        **_rules("P", "new_log_patterns_total", "log_patterns_backfill_pending", "log_patterns_warming_up_total",
                 "new_log_patterns_out_of_retention", "detected_pattern_rows_total", "config_changes_total",
                 "config_changes_truncated", "baseline_status", "baseline_weeks", "unusual_event_types_total",
                 "unusual_metrics_total", "unusual_metrics_omitted", "unusual_log_hosts_total"),
    },
    "IncidentTimelineTopEntity": {
        "entity_name": "E", "entity_moid": "I:moid", "entity_type": "V:entity_type", "vcenter_id": "N",
        "vcenter_name": "I:vcenter", **_rules("P", "item_count", "first_seen_utc"),
    },
    "IncidentTimelineNewEventType": _rules("P", "event_type", "count", "first_seen_utc", "max_score", "member_count"),
    "IncidentTimelineNewLogPattern": {
        # 型と鍵はログの本文から作る。
        **_rules("N", "vcenter_id", "pattern_key", "template"),
        "vcenter_name": "I:vcenter", "log_kind": "V:log_kind", "hosts": "I:host",
        **_rules("P", "count", "first_utc", "max_severity_rank", "first_seen_at", "warning_first_seen_at"),
    },
    "IncidentTimelineLogPatternWarmup": {
        **_rules("N", "vcenter_id", "source_id"), "vcenter_name": "I:vcenter", "host": "I:host",
        "log_kind": "V:log_kind", "warmup_ends_at": "P",
    },
    "IncidentTimelineDetectedPatternDetectionRow": {"kind": "P", "detection": "M"},
    "IncidentTimelineDetectedPatternGroupRow": {"kind": "P", "group": "M"},
    "IncidentTimelineDetectedPattern": {
        "pattern_id": "V:pattern_id", "title": "C:pattern_title", "description": "C:pattern_description",
        **_rules("P", "level", "first_utc", "last_utc", "event_count", "subject"),
        # 過去の回数（Issue #574）は LLM に渡さない（計画書 docs/plans/2026-12-10-detection-history-and-evidence.md の 3.5）。
        **_rules("N", "vcenter_id", "event_ids", "history"),
        "vcenter_name": "I:vcenter", "entity_moid": "I:moid", "entity_name": "E", "entity_type": "V:entity_type",
        "device_id": "I:device",
    },
    "IncidentTimelineDetectedPatternGroup": {
        **_rules("N", "group_id", "vcenter_id", "history"),
        "pattern_id": "V:pattern_id", "title": "C:pattern_title", "description": "C:pattern_description",
        **_rules("P", "level", "host_count", "first_utc", "last_utc", "event_count", "members_total",
                 "relations_observed_at", "relations_status", "relations_unobserved_hosts"),
        "vcenter_name": "I:vcenter", "scope": "M", "members": "M",
        # データストアは Issue #555 の生成でだけ匿名化して送る（2026-12-10 の利用者の決定。計画書 13.16 の U2）。
        "candidate_datastores": "M", "device_datastores": "M",
    },
    "IncidentTimelineDetectedPatternScope": {"kind": "P", "moid": "I:moid", "name": "I:entity", "device_id": "I:device"},
    "IncidentTimelineCandidateDatastores": {"total": "P", "items": "M"},
    "IncidentTimelineDeviceDatastores": {"total": "P", "items": "M", "stale": "P"},
    "IncidentTimelineCandidateDatastore": {"moid": "I:moid", "name": "I:datastore"},
    "IncidentTimelineConfigChange": {
        # diffs の値は任意（ポートグループ名など）。
        "kind": "V:config_change_kind", "label": "C:config_change_label",
        **_rules("P", "first_utc", "last_utc", "event_types", "event_count", "diffs_total",
                 "diffs_first_success_at", "diffs_multiple_targets"),
        **_rules("N", "vcenter_id", "event_ids", "diffs"),
        "vcenter_name": "I:vcenter", "entity_name": "E", "entity_moid": "I:moid", "entity_type": "V:entity_type",
        "user_names": "I:user",
    },
    "IncidentTimelineUnusualEventType": {
        "vcenter_id": "N", "vcenter_name": "I:vcenter", **_rules("P", "event_type", "count", "hour_start_utc"),
        "band": "M",
    },
    "BaselineBand": _rules("P", "low", "median", "high", "weeks"),
    "IncidentTimelineUnusualMetric": {
        "vcenter_id": "N", "vcenter_name": "I:vcenter", "entity_moid": "I:moid", "entity_name": "S:metric_entity",
        "metric_key": "V:metric_key", **_rules("P", "value", "direction", "hour_start_utc"), "band": "M",
    },
    "IncidentTimelineUnusualLogHost": {
        "vcenter_id": "N", "vcenter_name": "I:vcenter", "host": "I:host",
        **_rules("P", "error_count", "hour_start_utc"), "band": "M",
    },
}

# インシデントの写し（表の名前 → 列）。DB の文字列の列は型が値を検査しないので、P にしない（event_type を除く）。
TABLE_FIELDS: dict[str, dict[str, str]] = {
    "incidents": {
        **_rules("P", "started_at", "resolved_at", "created_at", "updated_at"),
        "status": "V:incident_status", "level": "V:incident_level",
        # 件名と要約は送らない（13.6）。
        **_rules("N", "id", "revision", "title", "summary"),
        **_rules("I:user", "assignee", "created_by", "updated_by"),
    },
    "incident_entries": {
        **_rules("N", "id", "incident_id"), **_rules("P", "created_at", "deleted_at"), "kind": "V:entry_kind",
        **_rules("I:user", "author", "deleted_by"), "body": "S:entry_body",
    },
    "incident_events": {
        # 本文は送らない（13.5）。
        **_rules("N", "id", "incident_id", "event_id", "vcenter_id", "collector_id", "vmware_key", "message",
                 "user_comment"),
        **_rules("P", "event_type", "notable_score", "occurred_at", "added_at"),
        "severity": "V:event_severity", "entity_type": "V:entity_type", "entity_name": "E", "entity_moid": "I:moid",
        "vcenter_name": "I:vcenter", **_rules("I:user", "user_name", "added_by"),
    },
    "incident_alerts": {
        # ルール名は利用者が付けた名前。
        **_rules("N", "id", "incident_id", "alert_history_id", "rule_id", "vcenter_id", "rule_name"),
        # 対象を列に持つ通知（Issue #576）の、イベントの種別か条件の ID と、段。
        **_rules("N", "condition", "stage"),
        **_rules("P", "occurred_at", "added_at"),
        "alert_level": "V:alert_level", "state": "V:alert_state", "rule_type": "V:alert_rule_type",
        "entity_moid": "I:moid", "vcenter_name": "I:vcenter", "added_by": "I:user",
        "context_key": "S:alert_scope", "entity_name": "S:alert_name",
    },
    "incident_logs": {
        **_rules("N", "id", "incident_id", "log_id", "vcenter_id", "collector_id", "source_id", "file_generation",
                 "byte_offset", "message"),
        **_rules("P", "occurred_at", "collected_at", "effective_at", "message_truncated", "added_at"),
        "log_kind": "V:log_kind", "severity": "V:log_severity", "host": "I:host", "vcenter_name": "I:vcenter",
        "added_by": "I:user",
    },
    "incident_diagnostic_runs": {
        # 機器の出力と、引数を埋め込んだコマンドの行は送らない。
        **_rules("N", "id", "incident_id", "command_line", "stdout", "stderr", "target_id"),
        **_rules("P", "executed", "exit_status", "elapsed_ms", "started_at", "finished_at", "stdout_truncated",
                 "stderr_truncated", "ssh_port"),
        "command_kind": "V:command_kind", "product": "V:product", "status": "V:diagnostic_status",
        "error_code": "V:error_code",
        "command_ref": "S:command_ref", "command_title": "S:command_title", "params": "S:params",
        **_rules("I:host", "host_name", "ssh_host"), **_rules("I:user", "ssh_username", "run_by"),
    },
    "incident_snapshots": {**_rules("N", "id", "incident_id", "snapshot_id"), "added_at": "P", "added_by": "I:user"},
    "incident_timeline_manual_snapshots": {
        **_rules("P", "from_time", "to_time", "timestamp_utc", "created_at"), "snapshot_kind": "V:snapshot_kind",
        # 自動のスナップショットのメモと根拠には、ルール名とキーが入る。
        **_rules("N", "id", "trigger_id", "operator_note", "trigger_evidence", "graph_context",
                 "build_request_payload", "view_request_payload"),
        "result_payload": "S:result_payload",
    },
}

# P・C の文字列の欄の出どころ（計画書 2.1 の総則）。``literal``（型の Literal・Enum）、``constant:<表>``
# （C の欄）、``template:<正規表現>``（サーバーの定型の文）、``event_type_exception``（13.16 の U1）。
STRING_SOURCES: dict[str, dict[str, str]] = {
    "IncidentTimelineOmittedSource": _rules("literal", "source", "reason"),
    "IncidentTimelineViewItem": _rules("literal", "kind", "level", "entity_match"),
    "IncidentTimelineItemRef": {"event_type": "event_type_exception", "scope_kind": "literal"},
    "IncidentTimelineHighlights": {"baseline_status": "literal"},
    "IncidentTimelineNewEventType": {"event_type": "event_type_exception"},
    "IncidentTimelineDetectedPatternDetectionRow": {"kind": "literal"},
    "IncidentTimelineDetectedPatternGroupRow": {"kind": "literal"},
    "IncidentTimelineDetectedPattern": {
        **_rules("literal", "level", "subject"),
        "title": "constant:pattern_title", "description": "constant:pattern_description",
    },
    "IncidentTimelineDetectedPatternGroup": {
        **_rules("literal", "level", "relations_status"),
        "title": "constant:pattern_title", "description": "constant:pattern_description",
    },
    "IncidentTimelineDetectedPatternScope": {"kind": "literal"},
    "IncidentTimelineConfigChange": {"label": "constant:config_change_label", "event_types": "event_type_exception"},
    "IncidentTimelineUnusualEventType": {"event_type": "event_type_exception"},
    "IncidentTimelineUnusualMetric": {"direction": "literal"},
    # 写しの表。文字列の列を P か S で送る欄（S は読み取った定型か定数の値だけを送る）。
    "incident_events": {"event_type": "event_type_exception"},
    "incident_entries": {"body": "template:entry_body"},
    "incident_alerts": {"context_key": "template:event_pattern_context_key", "entity_name": "template:scope_hosts"},
    "incident_diagnostic_runs": {
        "command_ref": "constant:command_titles", "command_title": "constant:command_titles",
        "params": "constant:command_params",
    },
}
# ``event_type_exception`` を付けてよい欄の名前（イベントの種別の値を持つ欄）。
EVENT_TYPE_FIELDS = frozenset({"event_type", "event_types"})


def literal_values(annotation: Any) -> frozenset[Any] | None:
    """型の注釈が Literal か Enum（None との共用体を含む）なら、その値の集合。それ以外は None。"""
    if get_origin(annotation) is Annotated:
        return literal_values(get_args(annotation)[0])
    if get_origin(annotation) in (Union, types.UnionType):
        members = [arg for arg in get_args(annotation) if arg is not type(None)]
        return literal_values(members[0]) if len(members) == 1 else None
    if get_origin(annotation) is Literal:
        return frozenset(get_args(annotation))
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return frozenset(member.value for member in annotation)
    return None


def _literal_table() -> dict[tuple[str, str], frozenset[Any] | None]:
    table: dict[tuple[str, str], frozenset[Any] | None] = {}
    for owner, fields in STRING_SOURCES.items():
        model = getattr(timeline_schema, owner, None)
        for name, source in fields.items():
            if source == "literal" and model is not None:
                # Literal でない欄は None にし、値を送らない（テストが落ちて気づく）。
                table[owner, name] = literal_values(model.model_fields[name].annotation)
    return table


_LITERALS = _literal_table()
_EVENT_TYPES = frozenset(
    (owner, name) for owner, fields in STRING_SOURCES.items() for name, s in fields.items() if s == "event_type_exception"
)
# LlmAnonymizer のトークンの形（区分には ``NFS_SERVER`` のような _ も入る）。
TOKEN_SHAPE = re.compile(r"__LM_[A-Z0-9_]+_\d+__")
_LEVEL_RANK = {"critical": 0, "error": 1, "warning": 2, "info": 3}

_UNSET = "未設定"
_TIME = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?"


def _alt(words: Sequence[str]) -> str:
    return "|".join(map(re.escape, words))


def _change_re(field: str, pattern: str) -> re.Pattern[str]:
    label = re.escape(values.INCIDENT_CHANGE_LABELS[field])
    return re.compile(rf"{label}を「({pattern}|{_UNSET})」から「({pattern}|{_UNSET})」に変えました。")


# 経過の change の本文の文（services/incidents.py の apply_incident_patch が CHANGE_LABELS の順に書く）。
_CHANGE_RES = {
    "status": _change_re("status", _alt(list(values.INCIDENT_STATUS_LABELS.values()))),
    "level": _change_re("level", _alt(values.INCIDENT_LEVELS)),
    "summary": re.compile(re.escape(f"{values.INCIDENT_CHANGE_LABELS['summary']}を更新しました。")),
    "started_at": _change_re("started_at", _TIME),
}
# 値が自由記述の文。ここから後ろは、値に書かれた定型の文と見分けられないので読まない。
_FREE_TEXT_CHANGES = ("title", "assignee")
_STATUS_BY_LABEL = {label: status for status, label in values.INCIDENT_STATUS_LABELS.items()}
_LINK_NAME, _LINK_REASON = _alt(values.INCIDENT_LINK_NAMES), _alt(values.LINK_REASONS)
_LINK_RE = re.compile(
    rf"(?:(?:{_LINK_NAME}) [0-9]+ 件を追加しました。|[0-9]+ 件は(?:{_LINK_REASON})。|(?:{_LINK_NAME}) 1 件の紐付けを外しました。)+"
)
_SCOPE_HOSTS_RE = re.compile(r".*（ホスト ([0-9]+) 台）", re.DOTALL)
# カスタムのコマンドの引数の値を、どの型の形か調べる順。
_PARAMETER_SHAPES = ("vmnic", "vmk", "ipv4", "device")
_PARAMETER_CATEGORIES = {"vmnic": "nic", "vmk": "nic", "ipv4": "ip", "device": "device"}
# カスタムのコマンドの device の形は英数字のほぼ何でも通すので、ストレージの ID の接頭辞も求める
# （ホスト名が DEVICE のトークンにならないように）。
_STORAGE_PREFIXES = ("naa.", "eui.", "t10.", "mpx.", "vml.")
# 出どころの ``template:<名前>`` の読み方（サーバーの定型の文の正規表現か、サーバーの解析の関数）。
TEMPLATES: dict[str, object] = {
    "entry_body": _LINK_RE,
    "event_pattern_context_key": parse_event_pattern_context_key,
    "scope_hosts": _SCOPE_HOSTS_RE,
}


@dataclass(frozen=True)
class _Ident:
    """トークンに置き換える前の値。組み終えてから、moid を先に登録してまとめて置き換える。"""

    category: str
    # トークンを決める値（デバイス ID は小文字にそろえる）と、戻すときの原文（最初に出た綴り）。
    key: str
    value: str


@dataclass(frozen=True)
class IncidentMaterialSource:
    """材料の元。インシデントの写しと、組み立てたタイムラインの応答（区画ごと）。"""

    incident: Incident | None = None
    entries: Sequence[IncidentEntry] = ()
    events: Sequence[IncidentEvent] = ()
    alerts: Sequence[IncidentAlert] = ()
    logs: Sequence[IncidentLog] = ()
    diagnostic_runs: Sequence[IncidentDiagnosticRun] = ()
    snapshots: Sequence[tuple[IncidentSnapshot, IncidentTimelineManualSnapshot]] = ()
    timelines: Sequence[IncidentTimelineViewResponse] = ()


@dataclass(frozen=True)
class IncidentMaterial:
    payload: dict[str, Any]
    reverse_map: dict[str, str]
    # 材料の短い ID（E1・T3 など）→ 元の行（``{"kind": ..., "id": ...}``）。計画書 5.3。
    refs: dict[str, dict[str, Any]]
    # 型として読めなかった保存の結果の数（プレビューに出す。3.3）。
    unreadable_saved_results: int = 0


def select_timeline_items(
    items: Sequence[IncidentTimelineViewItem], first_signal: IncidentTimelineViewItem | None, limit: int = CLUE_LIMIT,
) -> list[IncidentTimelineViewItem]:
    """最初の兆候を先に入れ、残りをレベル・スコア（None は後ろ）・古い順・ID の順に並べて先頭から取る（3.3）。"""
    chosen = [first_signal] if first_signal is not None else []
    seen = {item.id for item in chosen}
    ordered = sorted(
        items, key=lambda i: (_LEVEL_RANK.get(i.level, 9), i.score is None, -(i.score or 0), i.timestamp_utc, i.id),
    )
    for item in ordered:
        if len(chosen) >= limit:
            break
        if item.id not in seen:
            chosen.append(item)
            seen.add(item.id)
    return chosen


def build_incident_material(source: IncidentMaterialSource) -> IncidentMaterial:
    """写しは並べる順を決めて上限まで取る。イベントは注目度の高い順に選び、時刻の順に並べ直す。"""
    b = _Builder()
    saved, unreadable = b.saved_results(source.snapshots)
    events = sorted(source.events, key=lambda e: (-e.notable_score, _utc(e.occurred_at), e.id))[:EVENT_LIMIT]
    payload: dict[str, Any] = {
        **({"incident": b.row(source.incident)} if source.incident is not None else {}),
        "entries": [b.row(e) for e in _newest(source.entries, "created_at", ENTRY_LIMIT)],
        "entries_total": len(source.entries),
        "events": b.rows("E", "incident_event", sorted(events, key=lambda e: (_utc(e.occurred_at), e.id))),
        "events_total": len(source.events),
        "alerts": b.rows("A", "incident_alert", _oldest(source.alerts, "occurred_at", ALERT_LIMIT)),
        "alerts_total": len(source.alerts),
        "logs": b.rows("L", "incident_log", _oldest(source.logs, "effective_at", LOG_LIMIT)),
        "logs_total": len(source.logs),
        "diagnostic_runs": b.rows(
            "D", "incident_diagnostic_run", _newest(source.diagnostic_runs, "started_at", DIAGNOSTIC_LIMIT),
        ),
        "diagnostic_runs_total": len(source.diagnostic_runs),
        "timelines": [b.model(timeline) for timeline in source.timelines],
        "saved_results": saved,
    }
    tokens, reverse_map = _tokenize(payload)
    return IncidentMaterial(tokens, reverse_map, b.refs, unreadable)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _oldest(rows: Sequence[Any], attr: str, limit: int) -> list[Any]:
    return sorted(rows, key=lambda r: (_utc(getattr(r, attr)), r.id))[:limit]


def _newest(rows: Sequence[Any], attr: str, limit: int) -> list[Any]:
    return sorted(rows, key=lambda r: (_utc(getattr(r, attr)), r.id), reverse=True)[:limit]


def _scalar(value: Any) -> Any:
    """出どころの無い P の欄の値。数値・真偽・時刻だけを送り、文字列・配列・辞書・入れ子の型は落とす。"""
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        # NaN・無限大は JSON の値として正しくなく、LLM にも意味が無いので送らない。
        return None
    if isinstance(value, int | float | bool):
        return value
    return None


def _event_type(value: Any) -> Any:
    """イベントの種別はそのまま送る（13.16 の U1）。トークンの形を含む値だけは送らない。"""
    if isinstance(value, list):
        return [v for v in value if _event_type(v) is not None]
    if not isinstance(value, str) or TOKEN_SHAPE.search(value):
        return None
    return value


def _ident(category: str, value: Any) -> Any:
    if isinstance(value, list):
        return [ident for v in value if (ident := _ident(category, v)) is not None]
    if not isinstance(value, str):
        return None
    # 前後の空白だけで別のトークンにならないようにする（大小と FQDN・短い名前の別名はそろえない）。
    value = value.strip()
    if not value or TOKEN_SHAPE.search(value):
        return None
    # デバイス ID は大文字小文字で別のトークンにならないよう、小文字にそろえる。戻す原文は元の綴り。
    return _Ident(category, value.lower() if category == "device" else value, value)


def _entity_category(entity_type: object) -> str:
    return "host" if entity_type in values.HOST_ENTITY_TYPES else "entity"


def _parameter(kind: str, value: str) -> Any:
    """引数の値が型に全体一致すれば、型の区分のトークンにする（vmnic・vmk は nic）。一致しなければ None。"""
    try:
        matches = normalize_parameter(kind, value) == value
    except ValueError:
        return None
    return _ident(_PARAMETER_CATEGORIES[kind], value) if matches else None


def _custom_parameter(value: str) -> Any:
    """カスタムのコマンドの引数の値を、形で型を決めてトークンにする。どの型にも一致しなければ None。"""
    for kind in _PARAMETER_SHAPES:
        if kind == "device" and not value.lower().startswith(_STORAGE_PREFIXES):
            continue
        if (token := _parameter(kind, value)) is not None:
            return token
    return None


def _builtin_ref(run: IncidentDiagnosticRun) -> str | None:
    """組み込みのコマンドで、ID が今のカタログに有るときだけ ID を返す。"""
    known = run.command_kind == "builtin" and run.command_ref in values.COMMAND_TITLES
    return run.command_ref if known else None


def _alert_scope(alert: IncidentAlert) -> EventPatternScope | None:
    # 鍵を分解してよいのは障害パターンだけ。ほかの種類の鍵や値が、まとまりの鍵の形に見えることがある（Issue #576）。
    if alert.rule_type != "event_pattern":
        return None
    parsed = parse_event_pattern_context_key(alert.context_key or "")
    return parse_event_pattern_scope(parsed[1]) if parsed is not None else None


def _changes(body: str) -> list[dict[str, Any]]:
    """状態・重大度・要約・開始の時刻の文を、サーバーが書く順に先頭から読む。

    件名と担当の文の値は自由記述で、値の中に定型の文を書かれると本物の文と見分けられない。サーバーは
    件名と担当の文を末尾に書くので、そこから後ろは読まない（偽の変化を読まない）。書く順を変える前の行は
    件名の文が先頭にあり、担当の文が要約より前にあるので、その文より後ろの変化は送らない。

    読み終えた残りは、空か件名・担当の文の始まりでなければならない。そうでなければ何も送らない。
    """
    found: list[dict[str, Any]] = []
    position = 0
    for field, pattern in _CHANGE_RES.items():
        match = pattern.match(body, position)
        if match is None:
            continue
        position = match.end()
        if field == "summary":
            found.append({"field": "summary"})
        else:
            old, new = (None if v == _UNSET else _STATUS_BY_LABEL.get(v, v) for v in (match[1], match[2]))
            found.append({"field": field, "from": old, "to": new})
    rest = body[position:]
    free_text = tuple(f"{values.INCIDENT_CHANGE_LABELS[field]}を「" for field in _FREE_TEXT_CHANGES)
    return found if not rest or rest.startswith(free_text) else []


class _Builder:
    def __init__(self) -> None:
        self.refs: dict[str, dict[str, Any]] = {}
        self._ref_ids: dict[tuple[str, object], str] = {}
        self._ref_counts: Counter[str] = Counter()
        self._saved: dict[int, IncidentTimelineViewResponse] = {}

    def ref(self, prefix: str, kind: str, id: object) -> str:
        if (kind, id) not in self._ref_ids:
            self._ref_counts[prefix] += 1
            short = f"{prefix}{self._ref_counts[prefix]}"
            self._ref_ids[kind, id] = short
            self.refs[short] = {"kind": kind, "id": id}
        return self._ref_ids[kind, id]

    def fields(self, obj: object, owner: str, rules: dict[str, str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, rule in rules.items():
            value = getattr(obj, name)
            if rule.startswith("S:"):
                extra = getattr(self, "_s_" + rule[2:])(value, obj)
                out.update((k, v) for k, v in extra.items() if v is not None)
            elif (sent := self._value(rule, value, obj, (owner, name))) is not None:
                out[name] = sent
        return out

    def model(self, obj: BaseModel) -> dict[str, Any]:
        owner = type(obj).__name__
        return self.fields(obj, owner, TIMELINE_FIELDS[owner])

    def row(self, row: object) -> dict[str, Any]:
        owner = getattr(row, "__tablename__")
        return self.fields(row, owner, TABLE_FIELDS[owner])

    def rows(self, prefix: str, kind: str, rows: Sequence[Any]) -> list[dict[str, Any]]:
        return [{"id": self.ref(prefix, kind, r.id), **self.row(r)} for r in rows]

    def saved_results(
        self, snapshots: Sequence[tuple[IncidentSnapshot, IncidentTimelineManualSnapshot]],
    ) -> tuple[list[dict[str, Any]], int]:
        """結果のある保存を新しい順に読み、読めた 3 件の highlights だけを送る。読めない結果は数だけ返す。"""
        readable: list[tuple[IncidentSnapshot, IncidentTimelineManualSnapshot]] = []
        unreadable = 0
        for link, snapshot in sorted(snapshots, key=lambda p: (_utc(p[1].created_at), str(p[1].id)), reverse=True):
            if not snapshot.result_payload:
                # 画面（routes/incident_timeline.py）と同じく、空の結果は「結果なし」として数えない。
                continue
            try:
                self._saved[id(snapshot)] = IncidentTimelineViewResponse.model_validate(snapshot.result_payload)
            except ValidationError:
                unreadable += 1
                continue
            readable.append((link, snapshot))
        return [
            {"id": self.ref("S", "incident_snapshot", link.id), **self.row(link), **self.row(snapshot)}
            for link, snapshot in readable[:SAVED_RESULT_LIMIT]
        ], unreadable

    def _value(self, rule: str, value: Any, obj: object, field: tuple[str, str]) -> Any:
        if rule.startswith("C:"):
            # 応答の値は見ない。鍵の欄から今の定数を引き直す。
            key_field, table = values.CONSTANTS[rule[2:]]
            return table.get(getattr(obj, key_field))
        if value is None or rule == "N":
            return None
        if rule == "P":
            if field in _LITERALS:
                allowed = _LITERALS[field]
                return value if allowed is not None and value in allowed else None
            if field in _EVENT_TYPES:
                return _event_type(value)
            return _scalar(value)
        if rule in ("M", "M+"):
            if isinstance(value, list):
                return [self.model(v) for v in (value if rule == "M+" else value[:CLUE_LIMIT])]
            return self.model(value)
        if rule == "E":
            return _ident(_entity_category(getattr(obj, "entity_type", None)), value)
        kind, _, arg = rule.partition(":")
        if kind == "I":
            return _ident(arg, value)
        if kind == "V":
            allowed_values = values.ALLOWED_VALUES[arg]
            if isinstance(value, list):
                return [v for v in value if v in allowed_values]
            return value if value in allowed_values else None
        raise ValueError(f"unknown rule: {rule}")

    def _s_items(self, items: list[IncidentTimelineViewItem], owner: IncidentTimelineViewResponse) -> dict[str, Any]:
        return {"items": [self.model(item) for item in select_timeline_items(items, owner.highlights.first_signal)]}

    def _s_item_id(self, value: str, owner: object) -> dict[str, Any]:
        return {"id": self.ref("T", "timeline_item", value)}

    def _s_scope_value(self, value: str | None, owner: Any) -> dict[str, Any]:
        category = {"cluster": "moid", "device": "device"}.get(owner.scope_kind)
        return {"scope_value": _ident(category, value)} if category else {}

    def _s_metric_entity(self, value: str | None, owner: Any) -> dict[str, Any]:
        # 平常との差のメトリクスには entity_type が無い。ホストの指標（host.*）ならホスト名として扱う。
        return {"entity_name": _ident("host" if str(owner.metric_key).startswith("host.") else "entity", value)}

    def _s_legacy_patterns(self, value: list[BaseModel], owner: Any) -> dict[str, Any]:
        if owner.detected_pattern_rows is not None:
            return {}
        return {"detected_patterns": [self.model(d) for d in value[:CLUE_LIMIT]]}

    def _s_legacy_total(self, value: int, owner: Any) -> dict[str, Any]:
        return {"detected_patterns_total": value} if owner.detected_pattern_rows is None else {}

    def _s_config_change_counts(self, value: dict[str, int], owner: object) -> dict[str, Any]:
        # 一覧に無い種類のキーは、件数ごと送らない。
        allowed = values.ALLOWED_VALUES["config_change_kind"]
        counts = {k: v for k, v in (value or {}).items() if k in allowed and _scalar(v) is not None}
        return {"config_change_counts": counts}

    # --- インシデントの写し ---

    def _s_entry_body(self, value: str, owner: IncidentEntry) -> dict[str, Any]:
        if owner.kind == "link" and _LINK_RE.fullmatch(value or ""):
            return {"body": value}
        if owner.kind == "change":
            return {"changes": _changes(value or "") or None}
        return {}

    def _s_alert_scope(self, value: str, owner: IncidentAlert) -> dict[str, Any]:
        scope = _alert_scope(owner)
        if scope is None:
            return {}
        return {"scope_kind": scope.kind, "scope_value": _ident("moid" if scope.kind == "cluster" else "device", scope.value)}

    def _s_alert_name(self, value: str | None, owner: IncidentAlert) -> dict[str, Any]:
        if _alert_scope(owner) is None:
            # 通知の写しには entity_type が無い。moid がホスト（host-）ならホスト名、それ以外は対象の区分にする。
            category = "host" if (owner.entity_moid or "").startswith("host-") else "entity"
            return {"entity_name": _ident(category, value)}
        match = _SCOPE_HOSTS_RE.fullmatch(value or "")
        return {"scope_host_count": int(match[1])} if match else {}

    def _s_command_ref(self, value: str, owner: IncidentDiagnosticRun) -> dict[str, Any]:
        return {"command_ref": _builtin_ref(owner)}

    def _s_command_title(self, value: str, owner: IncidentDiagnosticRun) -> dict[str, Any]:
        # 組み込みは DB の題を使わず、今のカタログから引き直す。カタログに無い ID は送らない。
        if owner.command_kind == "custom":
            return {"command_title": _ident("command", value)}
        ref = _builtin_ref(owner)
        return {"command_title": values.COMMAND_TITLES[ref] if ref else None}

    def _s_params(self, value: dict[str, Any] | None, owner: IncidentDiagnosticRun) -> dict[str, Any]:
        params = {k: v for k, v in (value or {}).items() if isinstance(v, str)}
        if owner.command_kind not in ("builtin", "custom"):
            # 一覧に無い種類は、題と同じく引数も送らない。
            return {}
        if owner.command_kind == "builtin":
            ref = _builtin_ref(owner)
            types_by_name = values.COMMAND_PARAMS[ref] if ref else {}
            # 名前はカタログの引数の名前の一覧の規則、値は型の区分のトークン。
            sent = {
                name: token for name, v in params.items()
                if name in types_by_name and (token := _parameter(types_by_name[name], v)) is not None
            }
            return {"params": sent or None}
        # カスタムのコマンドは、値の形で型を決め、キーは送らない。どの型にも一致しない値は送らない。
        shaped = [token for v in params.values() if (token := _custom_parameter(v)) is not None]
        return {"params": shaped or None}

    def _s_result_payload(self, value: object, owner: IncidentTimelineManualSnapshot) -> dict[str, Any]:
        response = self._saved.get(id(owner))
        return {"highlights": self.model(response.highlights)} if response is not None else {}


def _collect(node: Any, found: list[_Ident]) -> None:
    if isinstance(node, _Ident):
        found.append(node)
    elif isinstance(node, dict):
        for v in node.values():
            _collect(v, found)
    elif isinstance(node, list):
        for v in node:
            _collect(v, found)


def _replace(node: Any, anonymizer: LlmAnonymizer) -> Any:
    if isinstance(node, _Ident):
        return anonymizer.token_for(node.category, node.key)
    if isinstance(node, dict):
        return {k: _replace(v, anonymizer) for k, v in node.items()}
    if isinstance(node, list):
        return [_replace(v, anonymizer) for v in node]
    return node


def _tokenize(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """moid を先に登録し（名前の欄に入った moid を同じトークンにそろえる）、値の全体を置き換える。"""
    idents: list[_Ident] = []
    _collect(payload, idents)
    anonymizer = LlmAnonymizer()
    for ident in idents:
        if ident.category == "moid":
            anonymizer.token_for("moid", ident.key)
    tokens = _replace(payload, anonymizer)
    reverse_map = anonymizer.reverse_map
    spelled: set[str] = set()
    for ident in idents:
        token = anonymizer.token_for(ident.category, ident.key)
        if token not in spelled:
            spelled.add(token)
            reverse_map[token] = ident.value
    return tokens, reverse_map
