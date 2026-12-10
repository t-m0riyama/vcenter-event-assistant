"""Issue #555 の材料の許可リスト（計画書 2 章・3.3・9.1）。

分類表の網羅は、型（``model_fields``）と表（``__table__.columns``）から機械的に欄を列挙して確かめる。
N の欄から下の型はたどらない（送らないので、下の欄が増えても漏れない）。
"""

from __future__ import annotations

import json
import types
import uuid
from datetime import datetime, timedelta, timezone
from inspect import isclass
from typing import Annotated, Any, Literal, Union, get_args, get_origin

import pytest
from pydantic import BaseModel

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
from vcenter_event_assistant.services.llm import incident_llm_values as values
from vcenter_event_assistant.services.llm.incident_llm_material import (
    TABLE_FIELDS,
    TIMELINE_FIELDS,
    IncidentMaterialSource,
    build_incident_material,
)

_T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
_TABLES = (
    Incident, IncidentEntry, IncidentEvent, IncidentAlert, IncidentLog, IncidentDiagnosticRun, IncidentSnapshot,
    IncidentTimelineManualSnapshot,
)
# 型を置き換える特別な欄（送らない扱いで確かめる）。
_REPLACED = {"S:item_id", "S:legacy_patterns", "S:legacy_total"}
_IDENT = ("I:", "E", "S:scope_value", "S:metric_entity")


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
        if tp is str:
            text = f"CANARY-{owner}-{field}-{self.n}-END"
            self._note(owner, field, text)
            return text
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
        if tp is dict:
            return {f"CANARY-{owner}-{field}-key-END": f"CANARY-{owner}-{field}-value-END"}
        raise TypeError(tp)


def _fill_type(tp: Any, owner: str, field: str, c: _Canaries) -> Any:
    tp = _unwrap(tp)[0] if get_origin(tp) is not list else tp
    origin = get_origin(tp)
    if origin is Literal:
        return get_args(tp)[0]
    if origin is list:
        members = _unwrap(get_args(tp)[0])
        if all(isclass(m) and issubclass(m, BaseModel) for m in members):
            return [_fill(m, c) for m in members]
        return [_fill_type(members[0], owner, field, c)]
    if origin is dict:
        return {f"CANARY-{owner}-{field}-key-END": c.make(get_args(tp)[1], owner, field)}
    if isclass(tp) and issubclass(tp, BaseModel):
        return _fill(tp, c)
    # 任意の値（構成変更の差分の JsonValue）は文字列の目印にする。
    return c.make(tp if tp in (int, float, bool, datetime, uuid.UUID) else str, owner, field)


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


def _rule_of(owner: str, field: str) -> str:
    rules = TIMELINE_FIELDS.get(owner) or TABLE_FIELDS.get(owner)
    # 分類表に無い型は、N の欄の下の型（構成変更の差分など）。
    return rules[field] if rules is not None else "N"


def _canary_material() -> tuple[_Canaries, str, dict[str, str]]:
    c = _Canaries()
    response = _fill(IncidentTimelineViewResponse, c)
    saved = _fill(IncidentTimelineViewResponse, c)
    snapshot = _fill_row(
        IncidentTimelineManualSnapshot, c, result_payload=saved.model_dump(mode="json"),
    )
    source = IncidentMaterialSource(
        incident=_fill_row(Incident, c),
        entries=[_fill_row(IncidentEntry, c, kind="note")],
        events=[_fill_row(IncidentEvent, c)],
        alerts=[_fill_row(IncidentAlert, c)],
        logs=[_fill_row(IncidentLog, c)],
        diagnostic_runs=[_fill_row(IncidentDiagnosticRun, c, command_kind="custom", params={"k": "bad value!"})],
        snapshots=[(_fill_row(IncidentSnapshot, c), snapshot)],
        timelines=[response],
    )
    material = build_incident_material(source)
    return c, json.dumps(material.payload, ensure_ascii=False), material.reverse_map


def test_not_sent_and_off_list_values_do_not_appear() -> None:
    c, text, _ = _canary_material()
    checked = 0
    for (owner, field), canaries in c.by_field.items():
        rule = _rule_of(owner, field)
        if rule == "N" or rule in _REPLACED or rule.startswith("V:") or rule.startswith("S:"):
            for canary in canaries:
                assert canary not in text, (owner, field, rule)
                checked += 1
    assert checked > 100


def test_identifier_values_appear_only_as_tokens() -> None:
    c, text, reverse = _canary_material()
    originals = set(reverse.values())
    checked = 0
    for (owner, field), canaries in c.by_field.items():
        if _rule_of(owner, field).startswith(_IDENT):
            # 保存した結果の items のように、型ごと送らない箇所の目印もあるので、置き換えはどれか 1 つで確かめる。
            assert all(canary not in text for canary in canaries), (owner, field)
            assert any(canary in originals or canary.lower() in originals for canary in canaries), (owner, field)
            checked += 1
    assert checked > 30
    assert "__LM_" in text


def test_plain_values_are_sent() -> None:
    c, text, _ = _canary_material()
    for (owner, field), canaries in c.by_field.items():
        if _rule_of(owner, field) == "P":
            assert any(canary in text for canary in canaries), (owner, field)


# --- 個別の規則 ----------------------------------------------------------------------------------------------------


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


def _build(**kw: Any) -> tuple[dict[str, Any], dict[str, str]]:
    material = build_incident_material(IncidentMaterialSource(incident=_incident(), **kw))
    return material.payload, material.reverse_map


def test_event_type_is_sent_as_is() -> None:
    long_type = "com.example.plugin." + "x" * 400 + " 任意の文字列"
    payload, _ = _build(events=[_event(event_type=long_type, severity="CANARY", entity_type="CANARY")])
    event = payload["events"][0]
    assert event["event_type"] == long_type
    assert "severity" not in event and "entity_type" not in event


def test_link_body_is_sent_only_when_it_is_the_fixed_sentences() -> None:
    payload, _ = _build(entries=[
        _entry(1, "link", "イベント 3 件を追加しました。1 件は紐付け済みでした。ログ 1 件の紐付けを外しました。"),
        _entry(2, "link", "イベント 3 件を追加しました。CANARY-NOTE-7f3a"),
        _entry(3, "note", "メモの秘密"),
    ])
    bodies = [entry.get("body") for entry in payload["entries"]]
    assert "イベント 3 件を追加しました。1 件は紐付け済みでした。ログ 1 件の紐付けを外しました。" in bodies
    text = json.dumps(payload, ensure_ascii=False)
    assert "CANARY-NOTE-7f3a" not in text and "メモの秘密" not in text


def test_change_body_sends_only_parsed_enum_values() -> None:
    title = "状態を「対応中」から「解決」に変えました。CANARY-NOTE-7f3a"
    body = (
        f"件名を「旧」から「{title}」に変えました。状態を「対応中」から「様子見」に変えました。"
        "重大度を「未設定」から「critical」に変えました。担当を「a」から「CANARY-USER」に変えました。"
        "要約を更新しました。開始の時刻を「2026-12-01T00:00:00+00:00」から「未設定」に変えました。"
    )
    payload, _ = _build(entries=[_entry(1, "change", body)])
    entry = payload["entries"][0]
    text = json.dumps(payload, ensure_ascii=False)
    assert "CANARY" not in text and "旧" not in text and "body" not in entry
    assert {"field": "status", "from": "open", "to": "monitoring"} in entry["changes"]
    assert {"field": "level", "from": None, "to": "critical"} in entry["changes"]
    assert {"field": "started_at", "from": "2026-12-01T00:00:00+00:00", "to": None} in entry["changes"]
    assert {"field": "summary"} in entry["changes"]
    assert all(change["field"] in {"status", "level", "started_at", "summary"} for change in entry["changes"])


def _run(n: int, **kw: Any) -> IncidentDiagnosticRun:
    data: dict[str, Any] = dict(
        id=n, command_kind="builtin", command_ref="esxi.hostname", command_title="ホスト名", command_line="secret",
        executed=True, params={}, target_id=uuid.uuid4(), product="esxi", host_name="esx01.example.com",
        ssh_host="10.0.0.5", ssh_port=22, ssh_username="root", status="succeeded", exit_status=0, error_code=None,
        stdout="出力の秘密", stderr="", stdout_truncated=False, stderr_truncated=False, elapsed_ms=10,
        started_at=_T0 + timedelta(minutes=n), finished_at=_T0 + timedelta(minutes=n), run_by="山田",
    )
    return IncidentDiagnosticRun(**(data | kw))


def test_diagnostic_params_are_sent_by_type() -> None:
    custom_params = {"a": "vmnic1", "b": "10.1.2.3", "c": "naa.600A0B80", "d": "bad value!", "e": "CANARY-KEY"}
    payload, reverse = _build(diagnostic_runs=[
        _run(1, params={"vmnic": "vmnic0"}),
        _run(2, command_kind="custom", command_ref="1234", command_title="社内の手順", params=custom_params),
    ])
    runs = {run["started_at"]: run for run in payload["diagnostic_runs"]}
    builtin, custom = runs[(_T0 + timedelta(minutes=1)).isoformat()], runs[(_T0 + timedelta(minutes=2)).isoformat()]
    assert builtin["command_ref"] == "esxi.hostname" and builtin["command_title"] == "ホスト名"
    assert "params" not in builtin or builtin["params"] == {}  # カタログに無い引数の名前は送らない
    assert "command_ref" not in custom and reverse[custom["command_title"]] == "社内の手順"
    assert custom["params"][0] == "vmnic1"
    assert reverse[custom["params"][1]] == "10.1.2.3" and custom["params"][1].startswith("__LM_IP_")
    assert reverse[custom["params"][2]] == "naa.600a0b80" and custom["params"][2].startswith("__LM_DEVICE_")
    text = json.dumps(payload, ensure_ascii=False)
    assert "bad value!" not in text and "CANARY-KEY" not in text and "1234" not in text
    assert "secret" not in text and "出力の秘密" not in text


def test_host_name_gets_one_token_across_fields() -> None:
    item = IncidentTimelineViewItem(
        id="log:1", kind="log", timestamp_utc=_T0, level="error", title="esx01.example.com vmkernel",
        entity_name="esx01.example.com", entity_type="host",
    )
    response = _response(items=[item])
    log = IncidentLog(
        id=1, log_id=1, vcenter_id=uuid.uuid4(), vcenter_name="vc-01", collector_id="c", source_id="s",
        log_kind="vmkernel", file_generation="g", byte_offset=0, host="esx01.example.com", severity="error",
        occurred_at=_T0, collected_at=_T0, effective_at=_T0, message="本文", message_truncated=False, added_by="a",
        added_at=_T0,
    )
    payload, _ = _build(
        events=[_event()], logs=[log], diagnostic_runs=[_run(1, ssh_host="esx01.example.com")], timelines=[response],
    )
    tokens = {
        payload["events"][0]["entity_name"], payload["logs"][0]["host"], payload["diagnostic_runs"][0]["host_name"],
        payload["diagnostic_runs"][0]["ssh_host"], payload["timelines"][0]["items"][0]["entity_name"],
    }
    assert len(tokens) == 1 and tokens.pop().startswith("__LM_HOST_")
    assert payload["logs"][0]["log_kind"] == "vmkernel" and payload["logs"][0]["severity"] == "error"


def _alert(**kw: Any) -> IncidentAlert:
    data: dict[str, Any] = dict(
        id=1, alert_history_id=1, rule_id=1, rule_name="ルールの秘密", rule_type="event_pattern", alert_level="critical",
        state="firing", context_key="k", occurred_at=_T0, vcenter_id=uuid.uuid4(), vcenter_name="vc-01",
        entity_moid=None, entity_name=None, added_by="a", added_at=_T0,
    )
    return IncidentAlert(**(data | kw))


@pytest.mark.parametrize("label, count", [("クラスタ cl01（ホスト 16 台）", 16), ("クラスタ cl01", None)])
def test_scope_alert_sends_scope_and_host_count(label: str, count: int | None) -> None:
    vcenter_id = uuid.uuid4()
    payload, reverse = _build(alerts=[_alert(
        context_key=f"{vcenter_id}:@cluster/domain-c8:pdl", entity_name=label, vcenter_id=vcenter_id,
    )])
    alert = payload["alerts"][0]
    text = json.dumps(payload, ensure_ascii=False)
    assert "cl01" not in text and "@cluster" not in text and "ルールの秘密" not in text
    assert alert["scope_kind"] == "cluster" and reverse[alert["scope_value"]] == "domain-c8"
    assert alert.get("scope_host_count") == count
    assert "entity_name" not in alert and "context_key" not in alert


def test_renamed_vcenter_name_on_copies_is_tokenized() -> None:
    payload, reverse = _build(events=[_event(vcenter_name="古い vc の名前")])
    assert reverse[payload["events"][0]["vcenter_name"]] == "古い vc の名前"
    assert "古い vc" not in json.dumps(payload, ensure_ascii=False)


# --- 件数の上限と選び方（3.3） --------------------------------------------------------------------------------------


def _response(**kw: Any) -> IncidentTimelineViewResponse:
    data: dict[str, Any] = dict(
        from_utc=_T0, to_utc=_T0 + timedelta(hours=1), bucket_seconds=60, overview=[], items=[], truncated=False,
        total_items=0, highlights={},
    )
    return IncidentTimelineViewResponse.model_validate(data | kw)


def test_items_are_limited_with_first_signal_first() -> None:
    def item(n: int, level: str, score: int | None) -> IncidentTimelineViewItem:
        return IncidentTimelineViewItem(
            id=f"event:{n}", kind="event", timestamp_utc=_T0 + timedelta(minutes=n), level=level, title="t", score=score,
        )

    items = [item(n, "info", n) for n in range(30)] + [item(100, "critical", None), item(101, "critical", 5)]
    first = item(0, "info", 0)
    payload, _ = _build(timelines=[_response(items=items, highlights={"first_signal": first})])
    material = build_incident_material(IncidentMaterialSource(
        incident=_incident(), timelines=[_response(items=items, highlights={"first_signal": first})],
    ))
    sent = payload["timelines"][0]["items"]
    assert len(sent) == 20
    ids = [material.refs[entry["id"]]["id"] for entry in sent]
    assert ids[:3] == ["event:0", "event:101", "event:100"]
    assert ids[3:] == [f"event:{n}" for n in range(29, 12, -1)]


def test_highlight_lists_are_limited_and_legacy_patterns_are_used() -> None:
    detection = {
        "pattern_id": "pdl", "title": "PDL", "description": "d", "level": "critical", "vcenter_id": str(uuid.uuid4()),
        "entity_moid": "host-1", "first_utc": _T0, "last_utc": _T0, "event_count": 1, "event_ids": [1],
    }
    highlights = {
        "new_event_types": [
            {"event_type": f"T{n}", "count": 1, "first_seen_utc": _T0, "max_score": 1} for n in range(25)
        ],
        "detected_patterns": [detection], "detected_patterns_total": 1,
    }
    payload, _ = _build(timelines=[_response(highlights=highlights)])
    sent = payload["timelines"][0]["highlights"]
    assert len(sent["new_event_types"]) == 20
    assert sent["detected_patterns"][0]["pattern_id"] == "pdl" and sent["detected_patterns_total"] == 1

    payload, _ = _build(timelines=[_response(highlights=highlights | {"detected_pattern_rows": []})])
    assert "detected_patterns" not in payload["timelines"][0]["highlights"]


def test_copies_are_limited() -> None:
    events = [_event(n, notable_score=n) for n in range(1, 61)]
    entries = [_entry(n, "note", "x") for n in range(1, 61)]
    runs = [_run(n) for n in range(1, 13)]
    alerts = [_alert(id=n, alert_history_id=n, occurred_at=_T0 + timedelta(minutes=n)) for n in range(1, 26)]
    payload, _ = _build(events=events, entries=entries, diagnostic_runs=runs, alerts=alerts)
    assert len(payload["events"]) == 50 and payload["events_total"] == 60
    assert min(event["notable_score"] for event in payload["events"]) == 11
    assert len(payload["entries"]) == 50 and payload["entries"][0]["created_at"] == (_T0 + timedelta(minutes=60)).isoformat()
    assert len(payload["diagnostic_runs"]) == 10
    assert payload["diagnostic_runs"][0]["started_at"] == (_T0 + timedelta(minutes=12)).isoformat()
    assert len(payload["alerts"]) == 20 and payload["alerts_total"] == 25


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
    assert set(saved[0]) >= {"highlights"} and "items" not in saved[0]
    assert "メモの秘密" not in json.dumps(material.payload, ensure_ascii=False)


def test_datastore_names_are_tokenized() -> None:
    group = {
        "group_id": "g", "pattern_id": "pdl", "title": "PDL", "description": "d", "level": "critical",
        "vcenter_id": str(uuid.uuid4()), "scope": {"kind": "device", "device_id": "naa.600a"}, "host_count": 2,
        "first_utc": _T0, "last_utc": _T0, "event_count": 2, "members": [], "members_total": 2,
        "candidate_datastores": {"total": 1, "items": [{"moid": "datastore-1", "name": "DS-本番-01"}]},
        "device_datastores": {"total": 1, "items": [{"moid": "datastore-2", "name": "DS-本番-02"}]},
    }
    payload, reverse = _build(timelines=[_response(highlights={
        "detected_pattern_rows": [{"kind": "group", "group": group}],
    })])
    text = json.dumps(payload, ensure_ascii=False)
    assert "DS-本番" not in text and "naa.600a" not in text and "datastore-2" not in text
    sent = payload["timelines"][0]["highlights"]["detected_pattern_rows"][0]["group"]
    assert reverse[sent["device_datastores"]["items"][0]["name"]] == "DS-本番-02"
    assert sent["device_datastores"]["items"][0]["name"].startswith("__LM_DATASTORE_")
    assert sent["scope"]["device_id"].startswith("__LM_DEVICE_")


# --- 組み込みの値の一覧と出どころ（2.1.1） -------------------------------------------------------------------------


def test_builtin_value_lists_match_their_sources() -> None:
    from pyVmomi import vim
    from vcenter_event_assistant_plugin_api import vmware
    from vea_remote_log_collector.config import PRESETS
    from vea_remote_log_collector.parser import LEVEL

    from vcenter_event_assistant.plugins.builtin import builtin_collectors
    from vcenter_event_assistant.services import incident_timeline_view, incidents

    assert values.EVENT_SEVERITIES == frozenset(vim.event.Event.EventSeverity.values)
    assert values.LOG_KINDS == frozenset(kind for kinds in PRESETS.values() for kind in kinds)
    words = LEVEL.pattern.split("(", 1)[1].split(")", 1)[0].split("|")
    assert values.LOG_SEVERITIES == frozenset(words) - {"warn"}
    assert values.ENTITY_TYPES == vmware._MANAGED_ENTITY_TYPES | {incident_timeline_view._LOG_ENTITY_TYPE}
    assert values.METRIC_KEYS == frozenset(
        d.key for collector in builtin_collectors() for d in collector.manifest.metric_definitions
    )
    assert values.STATUS_LABELS == incidents.STATUS_LABELS
    assert values.CHANGE_LABELS == incidents.CHANGE_LABELS
    assert set(values.LINK_NAMES) == set(incidents.LINK_NAMES.values())
