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

import re
import types
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel

from vcenter_event_assistant.api.schemas import incident_timeline_view as timeline_schema
from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineViewItem,
    IncidentTimelineViewResponse,
)
from vcenter_event_assistant.services.llm import incident_llm_values as values
from vcenter_event_assistant.services.llm.llm_anonymization import LlmAnonymizer

# 手掛かりの並びの上限（計画書 13.9 と 3.3）。overview はサーバーが 120 本以下に決めるので切らない。
CLUE_LIMIT = 20


def _rules(rule: str, *names: str) -> dict[str, str]:
    return dict.fromkeys(names, rule)


TIMELINE_FIELDS: dict[str, dict[str, str]] = {
    "IncidentTimelineViewResponse": {
        **_rules("P", "from_utc", "to_utc", "anchor_utc", "bucket_seconds", "truncated", "total_items",
                 "config_change_items_total", "config_change_items_shown", "config_change_items_truncated"),
        "overview": "M+", "items": "S:items", "highlights": "M", "omitted_sources": "M",
        # 影響範囲・原因 VM・アラームの区間（Issue #578）は送らない（計画書 docs/plans/2026-12-10-detection-history-and-evidence.md の 9 章）。
        **_rules("N", "impact", "top_vms", "alarm_intervals", "omitted_sections"),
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
        **_rules("N", "alert_rule_name", "event_id", "alert_history_id", "alert_rule_id", "log_id"),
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
        **_rules("N", "vcenter_id", "event_ids"),
        "vcenter_name": "I:vcenter", "entity_moid": "I:moid", "entity_name": "E", "entity_type": "V:entity_type",
        "device_id": "I:device",
    },
    "IncidentTimelineDetectedPatternGroup": {
        **_rules("N", "group_id", "vcenter_id"),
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
}
# 出どころの ``template:<名前>`` から引く、サーバーの定型の文の正規表現。タイムラインの応答には無い。
TEMPLATES: dict[str, re.Pattern[str]] = {}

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
        model = getattr(timeline_schema, owner)
        for name, source in fields.items():
            if source == "literal":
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


@dataclass(frozen=True)
class _Ident:
    """トークンに置き換える前の値。組み終えてから、moid を先に登録してまとめて置き換える。"""

    category: str
    # トークンを決める値（デバイス ID は小文字にそろえる）と、戻すときの原文（最初に出た綴り）。
    key: str
    value: str


@dataclass(frozen=True)
class IncidentMaterialSource:
    """材料の元。組み立てたタイムラインの応答（区画ごと）。"""

    timelines: Sequence[IncidentTimelineViewResponse] = ()


@dataclass(frozen=True)
class IncidentMaterial:
    payload: dict[str, Any]
    reverse_map: dict[str, str]
    # 材料の短い ID（T3 など）→ 元の行（``{"kind": ..., "id": ...}``）。計画書 5.3。
    refs: dict[str, dict[str, Any]]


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
    b = _Builder()
    payload: dict[str, Any] = {"timelines": [b.model(timeline) for timeline in source.timelines]}
    tokens, reverse_map = _tokenize(payload)
    return IncidentMaterial(tokens, reverse_map, b.refs)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _scalar(value: Any) -> Any:
    """出どころの無い P の欄の値。数値・真偽・時刻だけを送り、文字列・配列・辞書・入れ子の型は落とす。"""
    if isinstance(value, datetime):
        return _utc(value).isoformat()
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


class _Builder:
    def __init__(self) -> None:
        self.refs: dict[str, dict[str, Any]] = {}
        self._ref_ids: dict[tuple[str, object], str] = {}
        self._ref_counts: Counter[str] = Counter()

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
