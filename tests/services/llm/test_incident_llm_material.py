"""Issue #555 の材料の許可リスト（計画書 2 章・3.3・9.1）。タイムラインの応答の欄。

分類表の網羅は、型（``model_fields``）から機械的に欄を列挙して確かめる。N の欄から下の型はたどらない
（送らないので、下の欄が増えても漏れない）。
"""

from __future__ import annotations

import json
import re
import types
import uuid
from datetime import datetime, timedelta, timezone
from inspect import isclass
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

import pytest
from pydantic import BaseModel, JsonValue

import vcenter_event_assistant
from vcenter_event_assistant.rules.config_changes import CONFIG_CHANGE_LABELS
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
from vcenter_event_assistant.services.incidents import apply_incident_patch
from vcenter_event_assistant.services.llm import incident_llm_values as values
from vcenter_event_assistant.services.llm.incident_llm_material import (
    EVENT_TYPE_FIELDS,
    STRING_SOURCES,
    TABLE_FIELDS,
    TEMPLATES,
    TIMELINE_FIELDS,
    IncidentMaterialSource,
    build_incident_material,
    literal_values,
)

_T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
_TABLES = (
    Incident, IncidentEntry, IncidentEvent, IncidentAlert, IncidentLog, IncidentDiagnosticRun, IncidentSnapshot,
    IncidentTimelineManualSnapshot,
)
# 送らないか、トークンに置き換えるかのどちらか（読めないときは送らない）特別な欄。
_NOT_PLAIN = ("N", "V:", "C:", "S:")
# 目印を入れた材料では、どれもトークンになる欄（通知の名前は鍵が読めないので対象名、診断の題はカスタム）。
_TOKENIZED = ("I:", "E", "S:metric_entity", "S:alert_name", "S:command_title")


# --- 型の列挙 ---------------------------------------------------------------------------------------------------


def _unwrap(tp: Any) -> list[Any]:
    origin = get_origin(tp)
    if origin is Annotated:
        return _unwrap(get_args(tp)[0])
    if origin in (Union, types.UnionType):
        return [inner for arg in get_args(tp) if arg is not type(None) for inner in _unwrap(arg)]
    return [tp]


def _models_in(tp: Any) -> list[type[BaseModel]]:
    found: list[type[BaseModel]] = []
    for arg in _unwrap(tp):
        if isclass(arg) and issubclass(arg, BaseModel):
            found.append(arg)
        elif get_origin(arg) in (list, dict):
            for inner in get_args(arg):
                found.extend(_models_in(inner))
    return found


_SCALARS = (int, float, bool, datetime, type(None))


def _only_scalars(tp: Any) -> bool:
    """型の注釈を開いた結果が int・float・bool・datetime・None だけか。それ以外（str・Any・JsonValue・list・
    dict など）は、文字列を含みうるとみなす。"""
    origin = get_origin(tp)
    if origin is Annotated:
        return _only_scalars(get_args(tp)[0])
    if origin in (Union, types.UnionType):
        return all(_only_scalars(arg) for arg in get_args(tp))
    return tp in _SCALARS


def test_timeline_fields_are_all_classified() -> None:
    seen: set[str] = set()
    stack: list[type[BaseModel]] = [IncidentTimelineViewResponse]
    while stack:
        cls = stack.pop()
        if cls.__name__ in seen:
            continue
        seen.add(cls.__name__)
        rules = TIMELINE_FIELDS.get(cls.__name__)
        assert rules is not None, f"{cls.__name__} が分類表に無い"
        assert set(cls.model_fields) == set(rules), cls.__name__
        for name, info in cls.model_fields.items():
            if rules[name] != "N":
                stack.extend(_models_in(info.annotation))
    assert seen == set(TIMELINE_FIELDS), "たどれない型が分類表に残っている"


def test_table_columns_are_all_classified() -> None:
    assert set(TABLE_FIELDS) == {model.__tablename__ for model in _TABLES}
    for model in _TABLES:
        assert {column.key for column in model.__table__.columns} == set(TABLE_FIELDS[model.__tablename__]), model


def _table_problems(fields: dict[str, dict[str, str]], sources: dict[str, dict[str, str]]) -> list[str]:
    """DB の列は型が値を検査しないので、literal にできない。出どころの無い P の列は、数値・真偽・時刻の列に限る
    （文字列と JSON の列には出どころが要る）。S の文字列の列にも出どころが要る。"""
    problems: list[str] = []
    for model in _TABLES:
        table = model.__tablename__
        owned = sources.get(table, {})
        for column in model.__table__.columns:
            rule, source = fields[table][column.key], owned.get(column.key)
            python_type = column.type.python_type
            if rule == "P" and source is None and python_type not in (int, float, bool, datetime):
                problems.append(f"{table}.{column.key}: 出どころの無い P の列が {python_type.__name__}")
            if rule.startswith("S:") and python_type is str and source is None:
                problems.append(f"{table}.{column.key}: 出どころが無い")
            if source == "literal":
                problems.append(f"{table}.{column.key}: DB の列は literal にできない")
            if source == "event_type_exception" and column.key not in EVENT_TYPE_FIELDS:
                problems.append(f"{table}.{column.key}: イベントの種別の欄でないのに例外が付いている")
        problems += [f"{table}.{name}: 表に無い列" for name in owned if name not in fields[table]]
    return problems


def test_table_string_columns_have_sources() -> None:
    assert _table_problems(TABLE_FIELDS, STRING_SOURCES) == []


@pytest.mark.parametrize("table, column, expected", [
    ("incident_diagnostic_runs", "params", "出どころの無い P の列が dict"),
    ("incident_timeline_manual_snapshots", "trigger_evidence", "出どころの無い P の列が dict"),
    ("incident_entries", "body", "出どころの無い P の列が str"),
])
def test_table_problems_catch_plain_json_and_text_columns(table: str, column: str, expected: str) -> None:
    fields = {name: dict(rules) for name, rules in TABLE_FIELDS.items()}
    fields[table][column] = "P"
    sources = {name: {k: v for k, v in owned.items() if (name, k) != (table, column)}
               for name, owned in STRING_SOURCES.items()}
    assert any(expected in problem for problem in _table_problems(fields, sources))


# --- P の文字列の欄の出どころ（2.1 の総則、9.1） -------------------------------------------------------------------


def _source_problems(
    fields: dict[str, dict[str, str]], sources: dict[str, dict[str, str]], schema: Any,
) -> list[str]:
    """分類表と出どころの表の食い違い。空なら総則を守っている。"""
    problems: list[str] = []
    for owner, rules in fields.items():
        model = getattr(schema, owner)
        owned = sources.get(owner, {})
        for name, rule in rules.items():
            annotation = model.model_fields[name].annotation
            source = owned.get(name)
            if rule.startswith("C:"):
                if source != f"constant:{rule[2:]}":
                    problems.append(f"{owner}.{name}: C の欄の出どころが constant:{rule[2:]} でない")
            elif rule == "P" and not _only_scalars(annotation) and source is None:
                problems.append(f"{owner}.{name}: P の文字列の欄に出どころが無い")
            if source is None:
                continue
            kind, _, source_name = source.partition(":")
            if kind == "constant" and source_name not in values.NAMED_CONSTANTS:
                problems.append(f"{owner}.{name}: 定数の表 {source_name} が無い")
            if kind == "template" and source_name not in TEMPLATES:
                problems.append(f"{owner}.{name}: 定型の読み方 {source_name} が無い")
            if rule not in ("P",) and not rule.startswith("C:"):
                problems.append(f"{owner}.{name}: P・C でない欄に出どころがある")
            if source == "literal" and literal_values(annotation) is None:
                problems.append(f"{owner}.{name}: 型が Literal・Enum でない")
            if source == "event_type_exception" and name not in EVENT_TYPE_FIELDS:
                problems.append(f"{owner}.{name}: イベントの種別の欄でないのに例外が付いている")
            kind = source.split(":", 1)[0]
            if kind not in ("literal", "constant", "template", "event_type_exception"):
                problems.append(f"{owner}.{name}: 出どころの種類 {source} が無い")
    for owner, owned in sources.items():
        for name in owned:
            if name not in fields.get(owner, {}):
                problems.append(f"{owner}.{name}: 分類表に無い欄の出どころ")
    return problems


def test_string_fields_have_sources() -> None:
    timeline_sources = {owner: owned for owner, owned in STRING_SOURCES.items() if owner not in TABLE_FIELDS}
    assert _source_problems(TIMELINE_FIELDS, timeline_sources, timeline_schema) == []


class _Fake(BaseModel):
    plain: str
    status: Literal["a", "b"] | None = None
    event_type: str = ""
    extra_any: Any = None
    extra_json: JsonValue = None
    count: int | None = None


class _FakeSchema:
    Fake = _Fake


@pytest.mark.parametrize(
    "rules, sources, expected",
    [
        ({"plain": "P", "status": "P", "event_type": "P"}, {"status": "literal", "event_type": "event_type_exception"},
         "P の文字列の欄に出どころが無い"),
        ({"plain": "P", "status": "P", "event_type": "N"}, {"plain": "literal", "status": "literal"},
         "型が Literal・Enum でない"),
        ({"plain": "P", "status": "P", "event_type": "N"}, {"plain": "event_type_exception", "status": "literal"},
         "イベントの種別の欄でないのに例外が付いている"),
        ({"plain": "C:pattern_title", "status": "P", "event_type": "N"}, {"status": "literal"},
         "C の欄の出どころが constant:pattern_title でない"),
        ({"extra_any": "P"}, {}, "P の文字列の欄に出どころが無い"),
        ({"extra_json": "P"}, {}, "P の文字列の欄に出どころが無い"),
        ({"plain": "C:no_such_table"}, {"plain": "constant:no_such_table"}, "定数の表 no_such_table が無い"),
        ({"plain": "P"}, {"plain": "template:no_such_regex"}, "定型の読み方 no_such_regex が無い"),
    ],
)
def test_source_problems_catch_broken_tables(rules: dict[str, str], sources: dict[str, str], expected: str) -> None:
    problems = _source_problems({"Fake": rules}, {"Fake": sources}, _FakeSchema)
    assert any(expected in problem for problem in problems), problems


def test_scalar_fields_need_no_source() -> None:
    assert _source_problems({"Fake": {"count": "P"}}, {}, _FakeSchema) == []


def test_literal_values_follow_the_type() -> None:
    assert literal_values(Literal["a", "b"] | None) == {"a", "b"}
    assert literal_values(str) is None
    assert literal_values(str | None) is None


# --- 目印を入れた材料 ---------------------------------------------------------------------------------------------


class _Canaries:
    """欄ごとに一意の目印。文字列は前後を区切り、整数は 9 桁にそろえて、部分一致で取り違えない。"""

    def __init__(self) -> None:
        self.n = 0
        self.by_field: dict[tuple[str, str], list[str]] = {}

    def _note(self, owner: str, field: str, text: str) -> None:
        self.by_field.setdefault((owner, field), []).append(text)

    def make(self, tp: Any, owner: str, field: str) -> Any:
        self.n += 1
        if tp is int:
            self._note(owner, field, str(900_000_000 + self.n))
            return 900_000_000 + self.n
        if tp is float:
            self._note(owner, field, str(900_000_000 + self.n))
            return 900_000_000 + self.n + 0.5
        if tp is bool:
            return True
        if tp is datetime:
            return _T0 + timedelta(minutes=self.n)
        if tp is uuid.UUID:
            value = uuid.UUID(int=0xC0FFEE << 64 | self.n)
            self._note(owner, field, str(value))
            return value
        # 文字列と、型の Literal の欄（一覧に無い値を入れる）と、任意の値（構成変更の差分の JsonValue）。
        text = f"CANARY-{owner}-{field}-{self.n}-END"
        self._note(owner, field, text)
        return text


def _fill_type(tp: Any, owner: str, field: str, c: _Canaries) -> Any:
    tp = _unwrap(tp)[0] if get_origin(tp) is not list else tp
    origin = get_origin(tp)
    if origin is list:
        members = _unwrap(get_args(tp)[0])
        if all(isclass(m) and issubclass(m, BaseModel) for m in members):
            return [_fill(m, c) for m in members]
        return [_fill_type(members[0], owner, field, c)]
    if origin is dict:
        return {f"CANARY-{owner}-{field}-key-END": c.make(get_args(tp)[1], owner, field)}
    if isclass(tp) and issubclass(tp, BaseModel):
        return _fill(tp, c)
    return c.make(tp, owner, field)


def _fill(cls: type[BaseModel], c: _Canaries) -> BaseModel:
    data = {name: _fill_type(info.annotation, cls.__name__, name, c) for name, info in cls.model_fields.items()}
    return cls.model_construct(**data)


def _fill_row(model: type, c: _Canaries, **fixed: Any) -> Any:
    data: dict[str, Any] = {}
    for column in model.__table__.columns:  # type: ignore[attr-defined]
        data[column.key] = fixed[column.key] if column.key in fixed else c.make(
            column.type.python_type, model.__tablename__, column.key,  # type: ignore[attr-defined]
        )
    return model(**data)


def _canary_material() -> tuple[_Canaries, str, dict[str, str]]:
    c = _Canaries()
    snapshot = _fill_row(IncidentTimelineManualSnapshot, c, result_payload=_response().model_dump(mode="json"))
    source = IncidentMaterialSource(
        incident=_fill_row(Incident, c),
        entries=[_fill_row(IncidentEntry, c, kind="note")],
        events=[_fill_row(IncidentEvent, c)],
        alerts=[_fill_row(IncidentAlert, c)],
        logs=[_fill_row(IncidentLog, c)],
        diagnostic_runs=[_fill_row(IncidentDiagnosticRun, c, command_kind="custom", params={"k": "bad value!"})],
        snapshots=[(_fill_row(IncidentSnapshot, c), snapshot)],
        timelines=[_fill(IncidentTimelineViewResponse, c)],
    )
    material = build_incident_material(source)
    return c, json.dumps(material.payload, ensure_ascii=False), material.reverse_map


def _is_literal(owner: str, field: str) -> bool:
    return STRING_SOURCES.get(owner, {}).get(field) == "literal"


def _rule_of(owner: str, field: str) -> str:
    # 分類表に無い型は、N の欄の下の型（構成変更の差分など）。
    return (TIMELINE_FIELDS.get(owner) or TABLE_FIELDS.get(owner) or {}).get(field, "N")


def test_not_sent_and_off_list_values_do_not_appear() -> None:
    """N・一覧の規則・引き直す定数・型の Literal の欄に入れた、一覧に無い目印が出ないこと。"""
    c, text, _ = _canary_material()
    checked = 0
    for (owner, field), canaries in c.by_field.items():
        rule = _rule_of(owner, field)
        if rule.startswith(_NOT_PLAIN) or rule.startswith(_TOKENIZED) or _is_literal(owner, field):
            for canary in canaries:
                assert canary not in text, (owner, field, rule)
                checked += 1
    assert checked > 80


def test_identifier_values_appear_only_as_tokens() -> None:
    c, text, reverse = _canary_material()
    originals = set(reverse.values())
    checked = 0
    for (owner, field), canaries in c.by_field.items():
        if _rule_of(owner, field).startswith(_TOKENIZED):
            assert all(canary not in text for canary in canaries), (owner, field)
            assert any(canary in originals or canary.lower() in originals for canary in canaries), (owner, field)
            checked += 1
    assert checked > 25
    assert "__LM_" in text


def test_plain_values_are_sent() -> None:
    c, text, _ = _canary_material()
    for (owner, field), canaries in c.by_field.items():
        if _rule_of(owner, field) == "P" and not _is_literal(owner, field):
            assert any(canary in text for canary in canaries), (owner, field)


# --- 個別の規則 ----------------------------------------------------------------------------------------------------


def _response(**kw: Any) -> IncidentTimelineViewResponse:
    data: dict[str, Any] = dict(
        from_utc=_T0, to_utc=_T0 + timedelta(hours=1), bucket_seconds=60, overview=[], items=[], truncated=False,
        total_items=0, highlights={},
    )
    return IncidentTimelineViewResponse.model_validate(data | kw)


def _build(*responses: IncidentTimelineViewResponse) -> tuple[list[dict[str, Any]], dict[str, str]]:
    material = build_incident_material(IncidentMaterialSource(timelines=responses))
    return material.payload["timelines"], material.reverse_map


def _detection(**kw: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "pattern_id": "pdl", "title": "PDL", "description": "d", "level": "critical", "vcenter_id": str(uuid.uuid4()),
        "entity_moid": "host-1", "first_utc": _T0, "last_utc": _T0, "event_count": 1, "event_ids": [1],
    }
    return data | kw


def _config_change(**kw: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "kind": "host_config", "label": "ホストの設定の変更", "first_utc": _T0, "last_utc": _T0,
        "event_types": ["vim.event.HostConfigChangedEvent"], "event_count": 1, "event_ids": [1],
        "vcenter_id": str(uuid.uuid4()),
    }
    return data | kw


def test_literal_values_are_sent() -> None:
    item = IncidentTimelineViewItem(
        id="event:1", kind="event", timestamp_utc=_T0, level="error", title="t", entity_match="primary",
    )
    sent, _ = _build(_response(items=[item], highlights={"baseline_status": "ok"}))
    assert {"kind": "event", "level": "error", "entity_match": "primary"}.items() <= sent[0]["items"][0].items()
    assert sent[0]["highlights"]["baseline_status"] == "ok"


def test_constant_fields_are_looked_up_again() -> None:
    """題・説明・構成変更の名前は、応答の値を使わず、鍵から今の定数を引き直す。鍵が一覧に無ければ送らない。"""
    highlights = {
        "detected_pattern_rows": [
            {"kind": "detection", "detection": _detection(title="CANARY-T", description="CANARY-D")},
            {"kind": "detection", "detection": _detection(pattern_id="CANARY-ID")},
        ],
        "config_changes": [_config_change(label="CANARY-L"), _config_change(kind="CANARY-K")],
        "omitted_patterns": ["apd-timeout", "CANARY-OMIT"],
        "config_change_counts": {"host_config": 2, "CANARY-COUNT": 3},
    }
    sent, _ = _build(_response(highlights=highlights))
    text = json.dumps(sent, ensure_ascii=False)
    assert "CANARY" not in text
    sent_highlights = sent[0]["highlights"]
    known, unknown = (row["detection"] for row in sent_highlights["detected_pattern_rows"])
    assert known["pattern_id"] == "pdl"
    assert known["title"] == values.PATTERN_TITLES["pdl"] and known["description"] == values.PATTERN_DESCRIPTIONS["pdl"]
    assert not {"pattern_id", "title", "description"} & set(unknown)
    labelled, unlabelled = sent_highlights["config_changes"]
    assert labelled["kind"] == "host_config" and labelled["label"] == CONFIG_CHANGE_LABELS["host_config"]
    assert "kind" not in unlabelled and "label" not in unlabelled
    assert sent_highlights["omitted_patterns"] == ["apd-timeout"]
    assert sent_highlights["config_change_counts"] == {"host_config": 2}


def test_event_type_is_sent_as_is() -> None:
    long_type = "com.example.plugin." + "x" * 400 + " 任意の文字列"
    item = IncidentTimelineViewItem(
        id="event:1", kind="event", timestamp_utc=_T0, level="info", title="t",
        ref={"event_type": long_type, "metric_key": "CANARY", "alert_state": "CANARY", "alert_rule_type": "CANARY"},
    )
    highlights = {
        "new_event_types": [{"event_type": long_type, "count": 1, "first_seen_utc": _T0, "max_score": 1}],
        "config_changes": [_config_change(event_types=[long_type])],
    }
    sent, _ = _build(_response(items=[item], highlights=highlights))
    assert sent[0]["items"][0]["ref"] == {"event_type": long_type}
    assert sent[0]["highlights"]["new_event_types"][0]["event_type"] == long_type
    assert sent[0]["highlights"]["config_changes"][0]["event_types"] == [long_type]


def test_alert_ref_sends_listed_values() -> None:
    item = IncidentTimelineViewItem(
        id="alert:1", kind="alert", timestamp_utc=_T0, level="error", title="ルールの秘密",
        ref={"alert_rule_type": "event_pattern", "alert_state": "stale", "alert_rule_name": "ルールの秘密",
             "scope_kind": "cluster", "scope_value": "domain-c8"},
    )
    sent, reverse = _build(_response(items=[item]))
    ref = sent[0]["items"][0]["ref"]
    assert ref["alert_rule_type"] == "event_pattern" and ref["alert_state"] == "stale"
    assert ref["scope_kind"] == "cluster" and reverse[ref["scope_value"]] == "domain-c8"
    assert "ルールの秘密" not in json.dumps(sent, ensure_ascii=False)


def test_host_name_gets_one_token_across_fields() -> None:
    host = "esx01.example.com"
    item = IncidentTimelineViewItem(
        id="log:1", kind="log", timestamp_utc=_T0, level="error", title=f"{host} vmkernel",
        entity_name=host, entity_type="host",
    )
    highlights = {
        "top_entities": [{"entity_name": host, "entity_type": "HostSystem", "item_count": 1, "first_seen_utc": _T0}],
        "log_patterns_warming_up": [{"vcenter_id": str(uuid.uuid4()), "vcenter_name": "vc", "source_id": "s", "host": host,
                                     "log_kind": "vmkernel", "warmup_ends_at": _T0}],
        "unusual_log_hosts": [{"vcenter_id": str(uuid.uuid4()), "host": host, "error_count": 9,
                               "hour_start_utc": _T0, "band": {"low": 0, "median": 1, "high": 2, "weeks": 4}}],
        "unusual_metrics": [{"vcenter_id": str(uuid.uuid4()), "entity_moid": "host-1", "entity_name": host,
                             "metric_key": "host.cpu.usage_pct", "value": 99, "direction": "high",
                             "hour_start_utc": _T0, "band": {"low": 0, "median": 1, "high": 2, "weeks": 4}}],
    }
    sent, _ = _build(_response(items=[item], highlights=highlights))
    h = sent[0]["highlights"]
    tokens = {
        sent[0]["items"][0]["entity_name"], h["top_entities"][0]["entity_name"],
        h["log_patterns_warming_up"][0]["host"], h["unusual_log_hosts"][0]["host"],
        h["unusual_metrics"][0]["entity_name"],
    }
    assert len(tokens) == 1 and tokens.pop().startswith("__LM_HOST_")
    assert host not in json.dumps(sent, ensure_ascii=False)


@pytest.mark.parametrize("name, tokens", [("10.0.0.5", 1), ("esx01.example.com", 2)], ids=["same_as_log_host", "inventory_name"])
def test_log_host_and_kind_on_the_ref(name: str, tokens: int) -> None:
    """ログの行のホストの表記（Issue #569 の PR C1a）はトークンにし、種類は一覧にある値だけを送る。"""
    items = [
        IncidentTimelineViewItem(
            id=f"log:{i}", kind="log", timestamp_utc=_T0, level="error", title=f"10.0.0.5 {kind}", entity_name=name,
            entity_type="host", ref={"log_id": i, "log_host": "10.0.0.5", "log_kind": kind},
        )
        for i, kind in enumerate(("vmkernel", "secret-kind"), 1)
    ]
    sent, reverse = _build(_response(items=items))
    listed, unlisted = sent[0]["items"]
    assert listed["ref"]["log_kind"] == "vmkernel" and "log_kind" not in unlisted["ref"]
    assert reverse[listed["ref"]["log_host"]] == "10.0.0.5" and reverse[listed["entity_name"]] == name
    assert len({listed["ref"]["log_host"], listed["entity_name"]}) == tokens
    assert all(token.startswith("__LM_HOST_") for token in (listed["ref"]["log_host"], listed["entity_name"]))
    text = json.dumps(sent, ensure_ascii=False)
    assert "10.0.0.5" not in text and "esx01" not in text and "secret-kind" not in text


def test_linked_log_row_and_log_scope() -> None:
    """対応のある行（Issue #569 の PR C1b）の名前・表記・moid はトークンにし、絞り方（log_scope）は送らない。"""
    item = IncidentTimelineViewItem(
        id="log:1", kind="log", timestamp_utc=_T0, level="error", title="10.0.0.5 vmkernel", entity_name="esx01.example.com",
        entity_type="HostSystem", ref={"log_id": 1, "entity_moid": "host-77", "log_host": "10.0.0.5", "log_kind": "vmkernel",
                                 "log_link_unused": True},
    )
    sent, reverse = _build(_response(items=[item], log_scope="linked"))
    (row,) = sent[0]["items"]
    assert [reverse[token] for token in (row["entity_name"], row["ref"]["log_host"], row["ref"]["entity_moid"])] == [
        "esx01.example.com", "10.0.0.5", "host-77",
    ]
    text = json.dumps(sent, ensure_ascii=False)
    assert not [raw for raw in ("esx01", "10.0.0.5", "host-77", "log_scope", "linked", "log_link") if raw in text]


# --- 件数の上限と選び方（3.3） --------------------------------------------------------------------------------------


def test_items_are_limited_with_first_signal_first() -> None:
    def item(n: int, level: str, score: int | None) -> IncidentTimelineViewItem:
        return IncidentTimelineViewItem(
            id=f"event:{n}", kind="event", timestamp_utc=_T0 + timedelta(minutes=n), level=level, title="t", score=score,
        )

    items = [item(n, "info", n) for n in range(30)] + [item(100, "critical", None), item(101, "critical", 5)]
    first = item(0, "info", 0)
    material = build_incident_material(IncidentMaterialSource(
        timelines=[_response(items=items, highlights={"first_signal": first})],
    ))
    sent = material.payload["timelines"][0]["items"]
    assert len(sent) == 20
    ids = [material.refs[entry["id"]]["id"] for entry in sent]
    assert ids[:3] == ["event:0", "event:101", "event:100"]
    assert ids[3:] == [f"event:{n}" for n in range(29, 12, -1)]


def test_highlight_lists_are_limited_and_legacy_patterns_are_used() -> None:
    highlights = {
        "new_event_types": [
            {"event_type": f"T{n}", "count": 1, "first_seen_utc": _T0, "max_score": 1} for n in range(25)
        ],
        "detected_patterns": [_detection()], "detected_patterns_total": 1,
    }
    sent, _ = _build(_response(highlights=highlights))
    assert len(sent[0]["highlights"]["new_event_types"]) == 20
    legacy = sent[0]["highlights"]["detected_patterns"][0]
    assert legacy["pattern_id"] == "pdl" and sent[0]["highlights"]["detected_patterns_total"] == 1

    sent, _ = _build(_response(highlights=highlights | {"detected_pattern_rows": []}))
    assert "detected_patterns" not in sent[0]["highlights"]


@pytest.mark.parametrize("span", [timedelta(seconds=1), timedelta(minutes=29), timedelta(hours=1),
                                  timedelta(days=7), timedelta(days=90), timedelta(days=400)])
def test_overview_is_capped_by_the_server(span: timedelta) -> None:
    """overview は切らずに送る。棒の数はサーバーが 120 本以下に決める（計画書 13.9）。"""
    from vcenter_event_assistant.services.incident_timeline_view import (
        choose_bucket_seconds,
        overview_bucket_count,
    )

    assert overview_bucket_count(_T0, _T0 + span, choose_bucket_seconds(_T0, _T0 + span)) <= 120


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numbers_are_not_sent(bad: float) -> None:
    """有限でない数（NaN・無限大）は送らない。JSON の値として正しくなく、LLM にも意味が無い。"""
    metric = {
        "vcenter_id": str(uuid.uuid4()), "entity_moid": "host-1", "metric_key": "host.cpu.usage_pct", "value": bad,
        "direction": "high", "band": {"low": bad, "median": 1.5, "high": 2.0, "weeks": 4},
    }
    [timeline], _ = _build(_response(highlights={"unusual_metrics": [metric]}))
    json.dumps(timeline, allow_nan=False)  # 有限でない数が残ると ValueError
    [sent] = timeline["highlights"]["unusual_metrics"]
    assert sent["band"]["median"] == 1.5 and sent["band"]["weeks"] == 4


def test_datastore_names_are_tokenized() -> None:
    group = {
        "group_id": "g", "pattern_id": "pdl", "title": "PDL", "description": "d", "level": "critical",
        "vcenter_id": str(uuid.uuid4()), "scope": {"kind": "device", "device_id": "naa.600a"}, "host_count": 2,
        "first_utc": _T0, "last_utc": _T0, "event_count": 2, "members": [], "members_total": 2,
        "candidate_datastores": {"total": 1, "items": [{"moid": "datastore-1", "name": "DS-本番-01"}]},
        "device_datastores": {"total": 1, "items": [{"moid": "datastore-2", "name": "DS-本番-02"}]},
    }
    sent, reverse = _build(_response(highlights={"detected_pattern_rows": [{"kind": "group", "group": group}]}))
    text = json.dumps(sent, ensure_ascii=False)
    assert "DS-本番" not in text and "naa.600a" not in text and "datastore-2" not in text
    row = sent[0]["highlights"]["detected_pattern_rows"][0]["group"]
    assert reverse[row["device_datastores"]["items"][0]["name"]] == "DS-本番-02"
    assert row["device_datastores"]["items"][0]["name"].startswith("__LM_DATASTORE_")
    assert row["scope"]["device_id"].startswith("__LM_DEVICE_")


# --- 組み込みの値の一覧と出どころ（2.1.1） -------------------------------------------------------------------------


def test_copied_value_lists_match_their_sources() -> None:
    from vcenter_event_assistant_plugin_api import vmware
    from vea_remote_log_collector.config import PRESETS

    from vcenter_event_assistant.plugins.builtin import builtin_collectors
    from vcenter_event_assistant.services import incident_timeline_view

    assert values.LOG_KINDS == frozenset(kind for kinds in PRESETS.values() for kind in kinds)
    assert values.LOG_ENTITY_TYPE == incident_timeline_view._LOG_ENTITY_TYPE
    assert values.ENTITY_TYPES == vmware._MANAGED_ENTITY_TYPES | {incident_timeline_view._LOG_ENTITY_TYPE}
    assert values.METRIC_KEYS == frozenset(
        d.key for collector in builtin_collectors() for d in collector.manifest.metric_definitions
    )


def test_alert_states_match_the_writers() -> None:
    """通知の状態には型が無いので、通知の処理が状態に書く値をすべて洗い、一覧と一致することを確かめる。"""
    root = Path(vcenter_event_assistant.__file__).parent / "services" / "alerting"
    written = {
        match[1]
        for path in root.rglob("*.py")
        for match in re.finditer(r"(?:\.state = |\bstate=)\"([a-z_]+)\"", path.read_text(encoding="utf-8"))
    }
    assert written == values.ALERT_STATES


# --- インシデントの写し（2.2） ---------------------------------------------------------------------------------------


def _incident() -> Incident:
    return Incident(
        id=uuid.uuid4(), title="件名の秘密", status="open", level="error", assignee="山田 (yamada)", summary="要約の秘密",
        started_at=_T0, resolved_at=None, created_by="a", updated_by="b", created_at=_T0, updated_at=_T0,
        revision=uuid.uuid4(),
    )


def _event(n: int = 1, **kw: Any) -> IncidentEvent:
    data: dict[str, Any] = dict(
        id=n, event_id=n, vcenter_id=uuid.uuid4(), collector_id="c", vmware_key=n, vcenter_name="vc-01",
        occurred_at=_T0 + timedelta(minutes=n), event_type="HostConnectionLostEvent", severity="error",
        notable_score=50, entity_type="HostSystem", entity_name="esx01.example.com", entity_moid="host-12",
        user_name=None, message="本文", user_comment=None, added_by="a", added_at=_T0,
    )
    return IncidentEvent(**(data | kw))


def _entry(n: int, kind: str, body: str) -> IncidentEntry:
    return IncidentEntry(id=n, kind=kind, body=body, author="a", created_at=_T0 + timedelta(minutes=n))


def _run(n: int, **kw: Any) -> IncidentDiagnosticRun:
    data: dict[str, Any] = dict(
        id=n, command_kind="builtin", command_ref="esxi.hostname", command_title="ホスト名", command_line="secret",
        executed=True, params={}, target_id=uuid.uuid4(), product="esxi", host_name="esx01.example.com",
        ssh_host="10.0.0.5", ssh_port=22, ssh_username="root", status="succeeded", exit_status=0, error_code=None,
        stdout="出力の秘密", stderr="", stdout_truncated=False, stderr_truncated=False, elapsed_ms=10,
        started_at=_T0 + timedelta(minutes=n), finished_at=_T0 + timedelta(minutes=n), run_by="山田",
    )
    return IncidentDiagnosticRun(**(data | kw))


def _alert(**kw: Any) -> IncidentAlert:
    data: dict[str, Any] = dict(
        id=1, alert_history_id=1, rule_id=1, rule_name="ルールの秘密", rule_type="event_pattern", alert_level="critical",
        state="firing", context_key="k", occurred_at=_T0, vcenter_id=uuid.uuid4(), vcenter_name="vc-01",
        entity_moid=None, entity_name=None, added_by="a", added_at=_T0,
    )
    return IncidentAlert(**(data | kw))


def _copies(**kw: Any) -> tuple[dict[str, Any], dict[str, str]]:
    material = build_incident_material(IncidentMaterialSource(incident=_incident(), **kw))
    return material.payload, material.reverse_map


def test_copy_string_columns_send_only_listed_values() -> None:
    payload, _ = _copies(
        events=[_event(severity="CANARY", entity_type="CANARY")],
        alerts=[_alert(alert_level="CANARY", state="CANARY", rule_type="CANARY")],
        diagnostic_runs=[_run(1, product="CANARY", status="CANARY", error_code="CANARY")],
        entries=[_entry(1, "CANARY", "x")],
    )
    assert "CANARY" not in json.dumps(payload, ensure_ascii=False)
    payload, _ = _copies(alerts=[_alert(state="stale")], diagnostic_runs=[_run(1, error_code="timeout")])
    assert payload["incident"]["status"] == "open" and payload["incident"]["level"] == "error"
    assert payload["alerts"][0]["state"] == "stale" and payload["alerts"][0]["alert_level"] == "critical"
    assert payload["diagnostic_runs"][0]["error_code"] == "timeout"


def test_link_body_is_sent_only_when_it_is_the_fixed_sentences() -> None:
    fixed = "イベント 3 件を追加しました。1 件は紐付け済みでした。ログ 1 件の紐付けを外しました。"
    payload, _ = _copies(entries=[
        _entry(1, "link", fixed),
        _entry(2, "link", "イベント 3 件を追加しました。CANARY-NOTE-7f3a"),
        _entry(3, "note", "メモの秘密"),
    ])
    assert fixed in [entry.get("body") for entry in payload["entries"]]
    text = json.dumps(payload, ensure_ascii=False)
    assert "CANARY-NOTE-7f3a" not in text and "メモの秘密" not in text


@pytest.mark.parametrize("body", [
    "イベント 3 件を追加しました。", "状態を「対応中」から「様子見」に変えました。", "要約を更新しました。",
])
def test_llm_copy_body_is_not_sent_even_when_it_looks_like_an_automatic_record(body: str) -> None:
    """生成した文の写し（``kind="llm"``）の本文は、自動の記録の定型の文と同じでも送らない（PR F1）。"""
    payload, reverse_map = _copies(entries=[_entry(1, "llm", body)])
    [entry] = payload["entries"]
    assert entry["kind"] == "llm" and "body" not in entry and "changes" not in entry
    assert body not in json.dumps([payload, reverse_map], ensure_ascii=False)


def test_change_body_sends_only_parsed_enum_values() -> None:
    body = (
        "状態を「対応中」から「様子見」に変えました。重大度を「未設定」から「critical」に変えました。"
        "要約を更新しました。開始の時刻を「2026-12-01T00:00:00+00:00」から「未設定」に変えました。"
    )
    payload, _ = _copies(entries=[_entry(1, "change", body)])
    assert payload["entries"][0]["changes"] == [
        {"field": "status", "from": "open", "to": "monitoring"},
        {"field": "level", "from": None, "to": "critical"},
        {"field": "summary"},
        {"field": "started_at", "from": "2026-12-01T00:00:00+00:00", "to": None},
    ]


@pytest.mark.parametrize("body, expected", [
    # 件名の値に定型の文を書いても、件名の文から後ろは読まない（偽の状態の変化を読まない）。
    ("件名を「旧」から「x」に変えました。状態を「対応中」から「解決」に変えました。CANARY-NOTE-7f3a」に変えました。", []),
    ("件名を「旧」から「新」に変えました。状態を「対応中」から「解決」に変えました。", []),
    # 担当の値に書いた開始の時刻の文も読まない。担当より前の状態の文は読む。
    ("状態を「対応中」から「解決」に変えました。担当を「a」から「x」に変えました。"
     "開始の時刻を「2026-12-01T00:00:00」から「未設定」に変えました。CANARY-USER」に変えました。",
     [{"field": "status", "from": "open", "to": "resolved"}]),
])
def test_change_body_stops_at_free_text_sentences(body: str, expected: list[dict[str, Any]]) -> None:
    payload, _ = _copies(entries=[_entry(1, "change", body)])
    entry = payload["entries"][0]
    assert entry.get("changes", []) == expected
    text = json.dumps(payload, ensure_ascii=False)
    assert "CANARY" not in text and "旧" not in text and "body" not in entry


def test_diagnostic_params_and_titles() -> None:
    custom_params = {"a": "vmnic1", "b": "10.1.2.3", "c": "naa.600A0B80", "d": "bad value!", "e": "CANARY KEY"}
    payload, reverse = _copies(diagnostic_runs=[
        _run(1, command_ref="esxi.ping", command_title="CANARY-TITLE", params={"vmk": "vmk0", "ipv4": "x", "z": "vmk1"}),
        _run(2, command_kind="custom", command_ref="1234", command_title="社内の手順", params=custom_params),
        _run(3, command_ref="CANARY-REF", command_title="CANARY-OLD"),
    ])
    runs = {run["started_at"]: run for run in payload["diagnostic_runs"]}
    builtin, custom, unknown = (runs[(_T0 + timedelta(minutes=n)).isoformat()] for n in (1, 2, 3))
    assert builtin["command_ref"] == "esxi.ping" and builtin["command_title"] == values.COMMAND_TITLES["esxi.ping"]
    assert list(builtin["params"]) == ["vmk"] and reverse[builtin["params"]["vmk"]] == "vmk0"
    assert builtin["params"]["vmk"].startswith("__LM_NIC_")
    assert "command_ref" not in custom and reverse[custom["command_title"]] == "社内の手順"
    assert [reverse[token] for token in custom["params"]] == ["vmnic1", "10.1.2.3", "naa.600A0B80"]
    assert [token.split("_")[3] for token in custom["params"]] == ["NIC", "IP", "DEVICE"]
    assert "command_ref" not in unknown and "command_title" not in unknown
    text = json.dumps(payload, ensure_ascii=False)
    for secret in ("bad value!", "CANARY", "1234", "secret", "出力の秘密", "vmk1"):
        assert secret not in text


def test_host_name_gets_one_token_across_copies_and_timeline() -> None:
    host = "esx01.example.com"
    item = IncidentTimelineViewItem(
        id="log:1", kind="log", timestamp_utc=_T0, level="error", title=f"{host} vmkernel",
        entity_name=host, entity_type="host",
    )
    log = IncidentLog(
        id=1, log_id=1, vcenter_id=uuid.uuid4(), vcenter_name="vc-01", collector_id="c", source_id="s",
        log_kind="vmkernel", file_generation="g", byte_offset=0, host=host, severity="error",
        occurred_at=_T0, collected_at=_T0, effective_at=_T0, message="本文", message_truncated=False, added_by="a",
        added_at=_T0,
    )
    payload, _ = _copies(
        events=[_event()], logs=[log], diagnostic_runs=[_run(1, ssh_host=host)], timelines=[_response(items=[item])],
    )
    tokens = {
        payload["events"][0]["entity_name"], payload["logs"][0]["host"], payload["diagnostic_runs"][0]["host_name"],
        payload["diagnostic_runs"][0]["ssh_host"], payload["timelines"][0]["items"][0]["entity_name"],
    }
    assert len(tokens) == 1 and tokens.pop().startswith("__LM_HOST_")
    assert payload["logs"][0]["log_kind"] == "vmkernel" and payload["logs"][0]["severity"] == "error"


@pytest.mark.parametrize("label, count", [("クラスタ cl01（ホスト 16 台）", 16), ("クラスタ cl01", None)])
def test_scope_alert_sends_scope_and_host_count(label: str, count: int | None) -> None:
    vcenter_id = uuid.uuid4()
    payload, reverse = _copies(alerts=[_alert(
        context_key=f"{vcenter_id}:@cluster/domain-c8:pdl", entity_name=label, vcenter_id=vcenter_id,
    )])
    alert = payload["alerts"][0]
    text = json.dumps(payload, ensure_ascii=False)
    assert "cl01" not in text and "@cluster" not in text and "ルールの秘密" not in text
    assert alert["scope_kind"] == "cluster" and reverse[alert["scope_value"]] == "domain-c8"
    assert alert.get("scope_host_count") == count
    assert "entity_name" not in alert and "context_key" not in alert


def test_renamed_vcenter_name_on_copies_is_tokenized() -> None:
    payload, reverse = _copies(events=[_event(vcenter_name="古い vc の名前")])
    assert reverse[payload["events"][0]["vcenter_name"]] == "古い vc の名前"
    assert "古い vc" not in json.dumps(payload, ensure_ascii=False)


def test_copies_are_limited() -> None:
    events = [_event(n, notable_score=n) for n in range(1, 61)]
    entries = [_entry(n, "note", "x") for n in range(1, 61)]
    runs = [_run(n) for n in range(1, 13)]
    alerts = [_alert(id=n, alert_history_id=n, occurred_at=_T0 + timedelta(minutes=n)) for n in range(1, 26)]
    payload, _ = _copies(events=events, entries=entries, diagnostic_runs=runs, alerts=alerts)
    assert len(payload["events"]) == 50 and payload["events_total"] == 60
    assert min(event["notable_score"] for event in payload["events"]) == 11
    assert [event["occurred_at"] for event in payload["events"]] == sorted(e["occurred_at"] for e in payload["events"])
    assert len(payload["entries"]) == 50
    assert payload["entries"][0]["created_at"] == (_T0 + timedelta(minutes=60)).isoformat()
    assert len(payload["diagnostic_runs"]) == 10
    assert payload["diagnostic_runs"][0]["started_at"] == (_T0 + timedelta(minutes=12)).isoformat()
    assert len(payload["alerts"]) == 20 and payload["alerts_total"] == 25
    assert payload["alerts"][0]["occurred_at"] == (_T0 + timedelta(minutes=1)).isoformat()


def test_saved_results_newest_three_readable_highlights_only() -> None:
    def pair(n: int, result: dict[str, Any] | None) -> tuple[IncidentSnapshot, IncidentTimelineManualSnapshot]:
        manual = IncidentTimelineManualSnapshot(
            id=uuid.uuid4(), from_time=_T0, to_time=_T0, timestamp_utc=_T0, operator_note="メモの秘密",
            build_request_payload={}, snapshot_kind="manual", created_at=_T0 + timedelta(minutes=n),
            result_payload=result,
        )
        return IncidentSnapshot(id=n, snapshot_id=manual.id, added_by="a", added_at=_T0), manual

    result = _response(items=[IncidentTimelineViewItem(
        id="event:1", kind="event", timestamp_utc=_T0, level="info", title="t",
    )]).model_dump(mode="json")
    snapshots = [pair(n, result) for n in range(1, 5)] + [pair(9, {"broken": True}), pair(10, None)]
    material = build_incident_material(IncidentMaterialSource(incident=_incident(), snapshots=snapshots))
    saved = material.payload["saved_results"]
    assert [entry["created_at"] for entry in saved] == [(_T0 + timedelta(minutes=n)).isoformat() for n in (4, 3, 2)]
    assert material.unreadable_saved_results == 1
    assert set(saved[0]) >= {"highlights", "snapshot_kind"} and "items" not in saved[0]
    assert "メモの秘密" not in json.dumps(material.payload, ensure_ascii=False)


def test_copy_value_lists_match_their_sources() -> None:
    from pyVmomi import vim
    from vea_remote_log_collector.parser import LEVEL

    assert values.EVENT_SEVERITIES == frozenset(vim.event.Event.EventSeverity.values)
    words = LEVEL.pattern.split("(", 1)[1].split(")", 1)[0].split("|")
    assert values.LOG_SEVERITIES == frozenset(words) - {"warn"}
    root = Path(vcenter_event_assistant.__file__).parent
    incidents_source = (root / "services" / "incidents.py").read_text(encoding="utf-8")
    for reason in values.LINK_REASONS:
        assert f'"{reason}")' in incidents_source, reason
    assert "要約を更新しました。" in incidents_source
    assert "1 件の紐付けを外しました。" in (root / "api" / "routes" / "incidents.py").read_text(encoding="utf-8")
# --- 型どおりでない値と、トークンと同じ形の原文（レビューの指摘） ----------------------------------------------------


def test_plain_fields_drop_values_of_the_wrong_type() -> None:
    """出どころの無い P の欄は、型どおりの数値・真偽・時刻だけを送る（model_construct で作り直した値でも）。"""
    band = timeline_schema.BaselineBand.model_construct(low="CANARY-LOW", median=[1], high={"a": 1}, weeks=4)
    metric = timeline_schema.IncidentTimelineUnusualEventType.model_construct(
        vcenter_id=uuid.uuid4(), vcenter_name="vc", event_type="E", count="CANARY-COUNT", hour_start_utc=_T0, band=band,
    )
    highlights = timeline_schema.IncidentTimelineHighlights.model_construct(
        unusual_event_types=[metric], config_change_counts={"host_config": "CANARY-N", "vm_reconfigure": 2},
        detected_pattern_rows=None,
    )
    response = _response().model_copy(update={"highlights": highlights})
    sent, _ = _build(response)
    assert "CANARY" not in json.dumps(sent, ensure_ascii=False)
    row = sent[0]["highlights"]["unusual_event_types"][0]
    assert row["band"] == {"weeks": 4} and "count" not in row
    assert sent[0]["highlights"]["config_change_counts"] == {"vm_reconfigure": 2}


def test_token_shaped_values_are_not_sent() -> None:
    """原文がトークンの形を含むと、LLM が本物のトークンと見分けられず、戻すときに別の値へ連鎖する。

    識別子の欄はその値を送らず、対応表にも入れない。イベントの種別（13.16 の U1）も、この形を含むときだけは送らない。
    """
    forged = "__LM_HOST_002__"
    item = IncidentTimelineViewItem(
        id="event:1", kind="event", timestamp_utc=_T0, level="info", title="t", entity_name=forged,
        entity_type="HostSystem", ref={"event_type": f"x {forged} y"},
    )
    highlights = {
        "top_entities": [{"entity_name": "esx-real.corp", "entity_type": "HostSystem", "item_count": 1,
                          "first_seen_utc": _T0}],
        "new_event_types": [{"event_type": "__LM_USER_001__", "count": 1, "first_seen_utc": _T0, "max_score": 1}],
        "config_changes": [_config_change(event_types=["ok.Event", "__LM_NFS_SERVER_001__"])],
    }
    sent, reverse = _build(_response(items=[item], highlights=highlights))
    assert forged not in reverse.values()
    assert "entity_name" not in sent[0]["items"][0] and "event_type" not in sent[0]["items"][0]["ref"]
    assert "event_type" not in sent[0]["highlights"]["new_event_types"][0]
    assert sent[0]["highlights"]["config_changes"][0]["event_types"] == ["ok.Event"]
    assert reverse == {sent[0]["highlights"]["top_entities"][0]["entity_name"]: "esx-real.corp"}


def test_host_names_are_stripped_and_devices_keep_the_first_spelling() -> None:
    highlights = {
        "top_entities": [
            {"entity_name": name, "entity_type": "HostSystem", "item_count": 1, "first_seen_utc": _T0}
            for name in ("esx01.corp", " esx01.corp ")
        ],
        "detected_patterns": [_detection(device_id=device) for device in ("naa.600A", "naa.600a")],
    }
    sent, reverse = _build(_response(highlights=highlights))
    first, second = (row["entity_name"] for row in sent[0]["highlights"]["top_entities"])
    assert first == second and reverse[first] == "esx01.corp"
    one, two = (row["device_id"] for row in sent[0]["highlights"]["detected_patterns"])
    assert one == two and reverse[one] == "naa.600A"


# --- レビューの指摘（B-b） -----------------------------------------------------------------------------------------


class _Session:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)


def test_written_changes_are_all_read_back() -> None:
    """件名と担当（自由記述）は末尾に書くので、件名と状態を一度に変えても、定型の変化はすべて読める。"""
    incident = _incident()
    session = _Session()
    fields = {
        "title": "状態を「対応中」から「解決」に変えました。", "status": "monitoring", "level": "critical",
        "assignee": "CANARY-USER", "summary": "新しい要約", "started_at": _T0 + timedelta(hours=1),
    }
    apply_incident_patch(session, incident, fields, _T0, "actor")  # type: ignore[arg-type]
    body = session.added[0].body
    assert body.index("状態を") < body.index("重大度を") < body.index("要約を") < body.index("開始の時刻を")
    assert body.index("開始の時刻を") < body.index("件名を") < body.index("担当を")
    payload, _ = _copies(entries=[_entry(1, "change", body)])
    assert payload["entries"][0]["changes"] == [
        {"field": "status", "from": "open", "to": "monitoring"},
        {"field": "level", "from": "error", "to": "critical"},
        {"field": "summary"},
        {"field": "started_at", "from": _T0.isoformat(), "to": (_T0 + timedelta(hours=1)).isoformat()},
    ]
    assert "CANARY" not in json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize("body, expected", [
    # 新しい順: 件名の値に書いた偽の文は、件名の文の後ろなので読まない。
    ("状態を「対応中」から「解決」に変えました。件名を「旧」から「x」に変えました。"
     "重大度を「info」から「critical」に変えました。」に変えました。",
     [{"field": "status", "from": "open", "to": "resolved"}]),
    # 読み終えた残りが件名・担当の文でなければ、何も送らない（全体一致に近づける）。
    ("状態を「対応中」から「解決」に変えました。\n", []),
    ("状態を「対応中」から「解決」に変えました。CANARY", []),
    # 古い順（件名が先頭）は、件名の文で止まる。
    ("件名を「旧」から「新」に変えました。状態を「対応中」から「解決」に変えました。", []),
    # 古い順で担当が要約より前でも、担当より前は読む。
    ("状態を「対応中」から「解決」に変えました。担当を「a」から「b」に変えました。要約を更新しました。",
     [{"field": "status", "from": "open", "to": "resolved"}]),
])
def test_change_body_reads_new_and_old_order(body: str, expected: list[dict[str, Any]]) -> None:
    payload, _ = _copies(entries=[_entry(1, "change", body)])
    assert payload["entries"][0].get("changes", []) == expected


def test_unknown_command_kind_sends_no_params_and_custom_device_needs_a_storage_prefix() -> None:
    payload, reverse = _copies(diagnostic_runs=[
        _run(1, command_kind="CANARY-KIND", command_ref="x", params={"a": "naa.600a"}),
        _run(2, command_kind="custom", command_ref="1", command_title="手順",
             params={"a": "esx01.corp.example", "b": "eui.0011", "c": "vmhba0:C0:T0:L1"}),
    ])
    runs = {run["started_at"]: run for run in payload["diagnostic_runs"]}
    unknown, custom = (runs[(_T0 + timedelta(minutes=n)).isoformat()] for n in (1, 2))
    assert "params" not in unknown and "command_title" not in unknown
    assert [reverse[token] for token in custom["params"]] == ["eui.0011"]
    assert "esx01.corp.example" not in json.dumps(payload, ensure_ascii=False)


def test_alert_on_a_host_moid_uses_the_host_category() -> None:
    host = "esx01.corp.example"
    log = IncidentLog(
        id=1, log_id=1, vcenter_id=uuid.uuid4(), vcenter_name="vc-01", collector_id="c", source_id="s",
        log_kind="vmkernel", file_generation="g", byte_offset=0, host=host, severity="error",
        occurred_at=_T0, collected_at=_T0, effective_at=_T0, message="本文", message_truncated=False, added_by="a",
        added_at=_T0,
    )
    payload, _ = _copies(alerts=[_alert(entity_moid="host-1", entity_name=host)], logs=[log])
    assert payload["alerts"][0]["entity_name"] == payload["logs"][0]["host"]
    assert payload["alerts"][0]["entity_name"].startswith("__LM_HOST_")


def test_empty_saved_result_is_no_result() -> None:
    manual = IncidentTimelineManualSnapshot(
        id=uuid.uuid4(), from_time=_T0, to_time=_T0, timestamp_utc=_T0, build_request_payload={},
        snapshot_kind="manual", created_at=_T0, result_payload={},
    )
    link = IncidentSnapshot(id=1, snapshot_id=manual.id, added_by="a", added_at=_T0)
    material = build_incident_material(IncidentMaterialSource(incident=_incident(), snapshots=[(link, manual)]))
    assert material.unreadable_saved_results == 0 and material.payload["saved_results"] == []


def test_change_sentences_are_written_with_free_text_last() -> None:
    assert list(values.INCIDENT_CHANGE_LABELS) == ["status", "level", "summary", "started_at", "title", "assignee"]


@pytest.mark.parametrize("rule_type", ["event_score", "metric_threshold"])
def test_alert_key_is_split_only_for_event_patterns(rule_type: str) -> None:
    """まとまりの鍵の形に見える鍵でも、障害パターンでなければ分解しない（Issue #576 の PR B1b）。"""
    vcenter_id = uuid.uuid4()
    key = f"{vcenter_id}:@cluster/domain-c1:apd"
    alert = dict(context_key=key, vcenter_id=vcenter_id, entity_moid="host-1", entity_name="esx01（ホスト 3 台）")
    payload, reverse = _copies(alerts=[_alert(rule_type=rule_type, **alert)])
    [sent] = payload["alerts"]
    assert not {"scope_kind", "scope_value", "scope_host_count"} & set(sent)
    assert reverse[sent["entity_name"]] == "esx01（ホスト 3 台）" and sent["entity_name"].startswith("__LM_HOST_")
    text = json.dumps(payload, ensure_ascii=False)
    assert str(vcenter_id) not in text and "host-1" not in text and "domain-c1" not in text
    # 障害パターンは今までどおり
    payload, _ = _copies(alerts=[_alert(**alert)])
    assert (payload["alerts"][0]["scope_kind"], payload["alerts"][0]["scope_host_count"]) == ("cluster", 3)
