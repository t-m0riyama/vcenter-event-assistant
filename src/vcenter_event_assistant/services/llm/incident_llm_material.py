"""Issue #555 の材料（LLM に送る構造）を、欄の許可リストで組み立てる（計画書 2 章・3.3）。

JSON 全体には匿名化をかけない。分類表で欄ごとに送り方を決め、表に無い欄は送らない。規則:

- ``P``: そのまま送る（列挙・数値・時刻・組み込みの定数）。
- ``N``: 送らない。
- ``M``: 入れ子の型。型の名前で、この表をたどる。配列は 20 件まで（``M+`` は切らない）。
- ``I:<区分>``: 値の全体を区分ごとのトークンに置き換える。配列は要素ごと。
- ``E``: 対象の名前。同じ型の ``entity_type`` がホストなら ``host``、それ以外は ``entity`` の区分。
- ``V:<一覧>``: 組み込みの値の一覧（``incident_llm_values``）に有る値だけを送る。
- ``S:<名前>``: 欄ごとの読み方（``_Builder._s_<名前>``）。

型と表の欄が分類表とそろっていることは、``tests/services/llm/test_incident_llm_material.py`` で固定する。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ValidationError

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
from vcenter_event_assistant.services.diagnostics.catalog import BUILTIN_COMMANDS, BuiltinCommand, normalize_parameter
from vcenter_event_assistant.services.llm import incident_llm_values as values
from vcenter_event_assistant.services.llm.llm_anonymization import LlmAnonymizer

# 件数の上限（計画書 13.9 と 3.3）。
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
    },
    "IncidentTimelineOverviewBucket": _rules(
        "P", "bucket_start_utc", "event_total", "event_notable", "alert", "metric_breach", "log_error",
    ),
    "IncidentTimelineOmittedSource": _rules("P", "source", "reason"),
    "IncidentTimelineViewItem": {
        "id": "S:item_id",
        **_rules("P", "kind", "timestamp_utc", "end_utc", "level", "score", "count", "config_change_kind",
                 "entity_match"),
        # 題は通知のルール名・ログのホスト名を含み、detail は本文（13.5）。
        **_rules("N", "title", "detail", "vcenter_id"),
        "entity_name": "E", "entity_type": "V:entity_type", "vcenter_name": "I:vcenter", "ref": "M",
    },
    "IncidentTimelineItemRef": {
        # イベントの種別は形を見ずにそのまま送る（13.16 の U1）。
        **_rules("P", "event_type", "alert_rule_type", "alert_state", "scope_kind", "threshold_pct", "peak_value",
                 "peak_at_utc", "sample_count", "continues_from_before", "continues_after"),
        "metric_key": "V:metric_key", "entity_moid": "I:moid", "scope_value": "S:scope_value",
        **_rules("N", "alert_rule_name", "event_id", "alert_history_id", "alert_rule_id", "log_id"),
    },
    "IncidentTimelineHighlights": {
        **_rules("M", "first_signal", "top_entities", "new_event_types", "new_log_patterns",
                 "log_patterns_warming_up", "detected_pattern_rows", "config_changes", "unusual_event_types",
                 "unusual_metrics", "unusual_log_hosts"),
        # 単独の検知の並び。まとめた行と重なるので、まとめた行の無い古い保存の結果でだけ送る（3.3）。
        "detected_patterns": "S:legacy_patterns", "detected_patterns_total": "S:legacy_total",
        **_rules("P", "new_log_patterns_total", "log_patterns_backfill_pending", "log_patterns_warming_up_total",
                 "new_log_patterns_out_of_retention", "detected_pattern_rows_total", "omitted_patterns",
                 "config_changes_total", "config_change_counts", "config_changes_truncated", "baseline_status",
                 "baseline_weeks", "unusual_event_types_total", "unusual_metrics_total", "unusual_metrics_omitted",
                 "unusual_log_hosts_total"),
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
        # 題と説明は組み込みの障害パターンの定数。
        **_rules("P", "pattern_id", "title", "description", "level", "first_utc", "last_utc", "event_count",
                 "subject"),
        **_rules("N", "vcenter_id", "event_ids"),
        "vcenter_name": "I:vcenter", "entity_moid": "I:moid", "entity_name": "E", "entity_type": "V:entity_type",
        "device_id": "I:device",
    },
    "IncidentTimelineDetectedPatternGroup": {
        **_rules("N", "group_id", "vcenter_id"),
        **_rules("P", "pattern_id", "title", "description", "level", "host_count", "first_utc", "last_utc",
                 "event_count", "members_total", "relations_observed_at", "relations_status",
                 "relations_unobserved_hosts"),
        "vcenter_name": "I:vcenter", "scope": "M", "members": "M",
        # データストアは Issue #555 の生成でだけ匿名化して送る（2026-12-10 の利用者の決定。計画書 13.16 の U2）。
        "candidate_datastores": "M", "device_datastores": "M",
    },
    "IncidentTimelineDetectedPatternScope": {"kind": "P", "moid": "I:moid", "name": "I:entity", "device_id": "I:device"},
    "IncidentTimelineCandidateDatastores": {"total": "P", "items": "M"},
    "IncidentTimelineDeviceDatastores": {"total": "P", "items": "M", "stale": "P"},
    "IncidentTimelineCandidateDatastore": {"moid": "I:moid", "name": "I:datastore"},
    "IncidentTimelineConfigChange": {
        # label は構成変更の種類ごとの定数。diffs の値は任意（ポートグループ名など）。
        **_rules("P", "kind", "label", "first_utc", "last_utc", "event_types", "event_count", "diffs_total",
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

TABLE_FIELDS: dict[str, dict[str, str]] = {
    "incidents": {
        **_rules("P", "status", "level", "started_at", "resolved_at", "created_at", "updated_at"),
        # 件名と要約は送らない（13.6）。
        **_rules("N", "id", "revision", "title", "summary"),
        **_rules("I:user", "assignee", "created_by", "updated_by"),
    },
    "incident_entries": {
        **_rules("N", "id", "incident_id"), **_rules("P", "kind", "created_at", "deleted_at"),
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
        **_rules("P", "alert_level", "state", "rule_type", "occurred_at", "added_at"),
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
        **_rules("P", "command_kind", "product", "executed", "status", "exit_status", "error_code", "elapsed_ms",
                 "started_at", "finished_at", "stdout_truncated", "stderr_truncated", "ssh_port"),
        "command_ref": "S:command_ref", "command_title": "S:command_title", "params": "S:params",
        **_rules("I:host", "host_name", "ssh_host"), **_rules("I:user", "ssh_username", "run_by"),
    },
    "incident_snapshots": {**_rules("N", "id", "incident_id", "snapshot_id"), "added_at": "P", "added_by": "I:user"},
    "incident_timeline_manual_snapshots": {
        **_rules("P", "from_time", "to_time", "timestamp_utc", "snapshot_kind", "created_at"),
        # 自動のスナップショットのメモと根拠には、ルール名とキーが入る。
        **_rules("N", "id", "trigger_id", "operator_note", "trigger_evidence", "graph_context",
                 "build_request_payload", "view_request_payload"),
        "result_payload": "S:result_payload",
    },
}

_UNSET = "未設定"
_TIME = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?"


def _alt(words: Sequence[str]) -> str:
    return "|".join(map(re.escape, words))


_CHANGE_RES = {
    field: re.compile(
        rf"{re.escape(values.CHANGE_LABELS[field])}を「({pattern}|{_UNSET})」から「({pattern}|{_UNSET})」に変えました。"
    )
    for field, pattern in (
        ("status", _alt(list(values.STATUS_LABELS.values()))),
        ("level", _alt(values.INCIDENT_LEVELS)),
        ("started_at", _TIME),
    )
}
_SUMMARY_CHANGED = f"{values.CHANGE_LABELS['summary']}を更新しました。"
_STATUS_BY_LABEL = {label: status for status, label in values.STATUS_LABELS.items()}
_LINK_NAME, _LINK_REASON = _alt(values.LINK_NAMES), _alt(values.LINK_REASONS)
_LINK_RE = re.compile(
    rf"(?:(?:{_LINK_NAME}) [0-9]+ 件を追加しました。|[0-9]+ 件は(?:{_LINK_REASON})。|(?:{_LINK_NAME}) 1 件の紐付けを外しました。)+"
)
_SCOPE_HOSTS_RE = re.compile(r".*（ホスト ([0-9]+) 台）", re.DOTALL)
_LEVEL_RANK = {"critical": 0, "error": 1, "warning": 2, "info": 3}
_PARAMETER_SHAPES = ("vmnic", "vmk", "ipv4", "device")


@dataclass(frozen=True)
class _Ident:
    """トークンに置き換える前の値。組み終えてから、moid を先に登録してまとめて置き換える。"""

    category: str
    value: str


@dataclass(frozen=True)
class IncidentMaterialSource:
    """材料の元。インシデントの写しと、組み立てたタイムラインの応答（区画ごと）。"""

    incident: Incident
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
    unreadable_saved_results: int


def select_timeline_items(
    items: Sequence[IncidentTimelineViewItem], first_signal: IncidentTimelineViewItem | None, limit: int = CLUE_LIMIT,
) -> list[IncidentTimelineViewItem]:
    """最初の兆候を先に入れ、残りをレベル・スコア（None は後ろ）・古い順・ID の順に並べて先頭から取る（3.3）。"""
    chosen = [first_signal] if first_signal is not None else []
    seen = {item.id for item in chosen}
    ordered = sorted(items, key=lambda i: (_LEVEL_RANK[i.level], i.score is None, -(i.score or 0), i.timestamp_utc, i.id))
    for item in ordered:
        if len(chosen) >= limit:
            break
        if item.id not in seen:
            chosen.append(item)
            seen.add(item.id)
    return chosen


def build_incident_material(source: IncidentMaterialSource) -> IncidentMaterial:
    b = _Builder()
    saved, unreadable = b.saved_results(source.snapshots)
    events = sorted(source.events, key=lambda e: (-e.notable_score, _utc(e.occurred_at), e.id))[:EVENT_LIMIT]
    payload: dict[str, Any] = {
        "incident": b.row(source.incident),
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


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    if isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    # 入れ子の型や UUID をそのまま送らない（型は M で欄ごとにたどる）。
    raise TypeError(f"not a plain value: {type(value).__name__}")


def _ident(category: str, value: Any) -> Any:
    if isinstance(value, list):
        return [ident for v in value if (ident := _ident(category, v)) is not None]
    if not isinstance(value, str) or not value:
        return None
    # デバイス ID は大文字小文字で別のトークンにならないよう、小文字にそろえる。
    return _Ident(category, value.lower() if category == "device" else value)


def _entity_category(entity_type: object) -> str:
    return "host" if entity_type in values.HOST_ENTITY_TYPES else "entity"


def _parameter_matches(kind: str, value: str) -> bool:
    try:
        return normalize_parameter(kind, value) == value
    except ValueError:
        return False


def _parameter(kind: str, value: str) -> Any:
    if kind == "ipv4":
        return _ident("ip", value)
    if kind == "device":
        return _ident("device", value)
    return value  # vmnic・vmk は機器の番号の形だけ


def _builtin(run: IncidentDiagnosticRun) -> BuiltinCommand | None:
    return BUILTIN_COMMANDS.get(run.command_ref) if run.command_kind == "builtin" else None


def _alert_scope(alert: IncidentAlert) -> EventPatternScope | None:
    parsed = parse_event_pattern_context_key(alert.context_key or "")
    return parse_event_pattern_scope(parsed[1]) if parsed is not None else None


def _changes(body: str) -> list[dict[str, Any]]:
    """状態・重大度・開始の時刻の文だけを、一覧の値に限って読む。件名と担当の文は捨てる。"""
    found: list[tuple[int, dict[str, Any]]] = []
    for field, pattern in _CHANGE_RES.items():
        for match in pattern.finditer(body):
            old, new = (None if v == _UNSET else _STATUS_BY_LABEL.get(v, v) for v in (match[1], match[2]))
            found.append((match.start(), {"field": field, "from": old, "to": new}))
    if (position := body.find(_SUMMARY_CHANGED)) != -1:
        found.append((position, {"field": "summary"}))
    return [change for _, change in sorted(found, key=lambda pair: pair[0])]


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

    def fields(self, obj: object, rules: dict[str, str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, rule in rules.items():
            value = getattr(obj, name)
            if rule.startswith("S:"):
                extra = getattr(self, "_s_" + rule[2:])(value, obj)
                out.update((k, v) for k, v in extra.items() if v is not None)
            elif (sent := self._value(rule, value, obj)) is not None:
                out[name] = sent
        return out

    def model(self, obj: BaseModel) -> dict[str, Any]:
        return self.fields(obj, TIMELINE_FIELDS[type(obj).__name__])

    def row(self, row: object) -> dict[str, Any]:
        return self.fields(row, TABLE_FIELDS[getattr(row, "__tablename__")])

    def rows(self, prefix: str, kind: str, rows: Sequence[Any]) -> list[dict[str, Any]]:
        return [{"id": self.ref(prefix, kind, r.id), **self.row(r)} for r in rows]

    def saved_results(
        self, snapshots: Sequence[tuple[IncidentSnapshot, IncidentTimelineManualSnapshot]],
    ) -> tuple[list[dict[str, Any]], int]:
        """結果のある保存を新しい順に読み、読めた 3 件の highlights だけを送る。読めない結果は数だけ返す。"""
        readable: list[tuple[IncidentSnapshot, IncidentTimelineManualSnapshot]] = []
        unreadable = 0
        for link, snapshot in sorted(snapshots, key=lambda p: (_utc(p[1].created_at), str(p[1].id)), reverse=True):
            if snapshot.result_payload is None:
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

    def _value(self, rule: str, value: Any, owner: object) -> Any:
        if value is None or rule == "N":
            return None
        if rule == "P":
            return _plain(value)
        if rule in ("M", "M+"):
            if isinstance(value, list):
                return [self.model(v) for v in (value if rule == "M+" else value[:CLUE_LIMIT])]
            return self.model(value)
        if rule == "E":
            return _ident(_entity_category(getattr(owner, "entity_type", None)), value)
        kind, _, arg = rule.partition(":")
        if kind == "I":
            return _ident(arg, value)
        if kind == "V":
            return value if value in values.ALLOWED_VALUES[arg] else None
        raise ValueError(f"unknown rule: {rule}")

    # --- タイムラインの応答 ---

    def _s_items(self, items: list[IncidentTimelineViewItem], owner: IncidentTimelineViewResponse) -> dict[str, Any]:
        return {"items": [self.model(item) for item in select_timeline_items(items, owner.highlights.first_signal)]}

    def _s_item_id(self, value: str, owner: object) -> dict[str, Any]:
        return {"id": self.ref("T", "timeline_item", value)}

    def _s_scope_value(self, value: str | None, owner: Any) -> dict[str, Any]:
        category = {"cluster": "moid", "device": "device"}.get(owner.scope_kind)
        return {"scope_value": _ident(category, value)} if category else {}

    def _s_metric_entity(self, value: str | None, owner: Any) -> dict[str, Any]:
        # 平常との差のメトリクスには entity_type が無い。ホストの指標（host.*）ならホスト名として扱う。
        return {"entity_name": _ident("host" if owner.metric_key.startswith("host.") else "entity", value)}

    def _s_legacy_patterns(self, value: list[BaseModel], owner: Any) -> dict[str, Any]:
        if owner.detected_pattern_rows is not None:
            return {}
        return {"detected_patterns": [self.model(d) for d in value[:CLUE_LIMIT]]}

    def _s_legacy_total(self, value: int, owner: Any) -> dict[str, Any]:
        return {"detected_patterns_total": value} if owner.detected_pattern_rows is None else {}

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
            return {"entity_name": _ident("entity", value)}
        match = _SCOPE_HOSTS_RE.fullmatch(value or "")
        return {"scope_host_count": int(match[1])} if match else {}

    def _s_command_ref(self, value: str, owner: IncidentDiagnosticRun) -> dict[str, Any]:
        return {"command_ref": value} if _builtin(owner) else {}

    def _s_command_title(self, value: str, owner: IncidentDiagnosticRun) -> dict[str, Any]:
        builtin = _builtin(owner)
        return {"command_title": builtin.title if builtin else _ident("command", value)}

    def _s_params(self, value: dict[str, Any] | None, owner: IncidentDiagnosticRun) -> dict[str, Any]:
        params = {k: v for k, v in (value or {}).items() if isinstance(v, str)}
        builtin = _builtin(owner)
        if builtin is not None:
            types = {d["name"]: d["type"] for d in builtin.param_definitions}
            sent = {
                name: _parameter(types[name], v) for name, v in params.items()
                if name in types and _parameter_matches(types[name], v)
            }
            return {"params": sent or None}
        # カスタムのコマンドは、値の形で型を決め、キーは送らない。どの型にも一致しない値は送らない。
        shaped = [
            _parameter(kind, v) for v in params.values()
            if (kind := next((k for k in _PARAMETER_SHAPES if _parameter_matches(k, v)), None))
        ]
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
        return anonymizer.token_for(node.category, node.value)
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
            anonymizer.token_for("moid", ident.value)
    tokens = _replace(payload, anonymizer)
    return tokens, anonymizer.reverse_map
