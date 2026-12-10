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
from vcenter_event_assistant.services.llm import incident_llm_values as values
from vcenter_event_assistant.services.llm.incident_llm_material import (
    EVENT_TYPE_FIELDS,
    STRING_SOURCES,
    TEMPLATES,
    TIMELINE_FIELDS,
    IncidentMaterialSource,
    build_incident_material,
    literal_values,
)

_T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
# 送らないか、トークンに置き換えるかのどちらか（読めないときは送らない）特別な欄。
_NOT_PLAIN = ("N", "V:", "C:", "S:")
_TOKENIZED = ("I:", "E", "S:metric_entity")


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
    assert _source_problems(TIMELINE_FIELDS, STRING_SOURCES, timeline_schema) == []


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


def _canary_material() -> tuple[_Canaries, str, dict[str, str]]:
    c = _Canaries()
    material = build_incident_material(IncidentMaterialSource(timelines=[_fill(IncidentTimelineViewResponse, c)]))
    return c, json.dumps(material.payload, ensure_ascii=False), material.reverse_map


def _is_literal(owner: str, field: str) -> bool:
    return STRING_SOURCES.get(owner, {}).get(field) == "literal"


def _rule_of(owner: str, field: str) -> str:
    # 分類表に無い型は、N の欄の下の型（構成変更の差分など）。
    return TIMELINE_FIELDS.get(owner, {}).get(field, "N")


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
