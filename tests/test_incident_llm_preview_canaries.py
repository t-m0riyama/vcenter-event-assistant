"""プレビューの送る構造の全体を目印で確かめる（Issue #555 の PR D1。計画書 2 章・9.1・9.4）。

本物の組み立て（``build_incident_timeline_view``）を通し、インシデントの写し・経過・診断・保存した結果・
イベントの表・ログの表に目印を入れる。目印は、送る構造・``refs``・``input_summary`` に 1 つも出ない。
送る構造の文字列は、トークン・時刻・材料の短い ID・決まった一覧の値・イベントの種別のどれかに限る
（新しい欄が分類表を通らずに素通りしたら落ちる）。
"""

from __future__ import annotations

import io
import itertools
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from sqlalchemy import select

from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewResponse
from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertHistory,
    AlertRule,
    EventRecord,
    Incident,
    IncidentAlert,
    IncidentDiagnosticRun,
    IncidentEntry,
    IncidentEvent,
    IncidentLlmPreview,
    IncidentLog,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
    LogRecord,
    VCenter,
)
from vcenter_event_assistant.services import incident_llm_preview as preview_service
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.asyncio
_KEYS = itertools.count(10_000)
TOKEN = re.compile(r"__LM_[A-Z0-9_]+_\d+__")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(\+00:00|Z)")
SHORT_ID = re.compile(r"[A-Z]\d+")
FIELD_NAME = re.compile(r"[a-z][a-z0-9_]*")
# イベントの種別はそのまま送る（13.16 の U1）。目印は入れない（通知の context_key もイベントの種別）。
EVENT_TYPE_KEYS = {"event_type", "event_types", "context_key"}
# 送ってよい決まった値（型の Literal と、材料の一覧の値）。目印の材料に出るものだけを並べる。
LISTED_VALUES = {
    "HostSystem", "VirtualMachine", "Datastore", "error", "critical", "warning", "info", "firing", "event_score",
    "open", "note", "llm", "change", "custom", "esxi", "succeeded", "event", "alert", "log", "metric", "manual",
    "vmkernel", "primary", "host", "ok",
}

EVENT_TYPE = "VmFailedToPowerOnEvent"
# 対象を列に持つ event_score の通知（Issue #576）の condition。``ref.event_type`` でだけ送ってよい。
COLUMN_EVENT_TYPE = "HostColumnConditionEvent"
CANARIES = [
    "CANARY-VCNAME", "canary-vchost.example.jp", "CANARY-VCUSER",
    "CANARY-ENT-HOST.example.jp", "CANARY-ENT-VM", "CANARY-EVMSG", "10.99.88.77", "00:50:56:aa:bb:cc",
    "CANARY-USER@vsphere.local", "CANARY-DS", "canary@mail.example", "https://canary.example/x",
    "CANARY-TITLE", "CANARY-SUMMARY", "CANARY-ASSIGNEE", "CANARY-CREATOR", "CANARY-NOTE", "CANARY-LLMCOPY",
    "CANARY-RULE", "CANARY-LOGHOST", "CANARY-LOGMSG", "CANARY-CMDLINE", "CANARY-CMDREF", "CANARY-CMDTITLE",
    "CANARY-PARAM", "CANARY-STDOUT", "CANARY-STDERR", "CANARY-SSHUSER", "CANARY-DIAGHOST", "CANARY-OPNOTE",
    "CANARY-SAVED-ENT", "CANARY-SAVED-VC", "CANARY-SAVED-USER", "CANARY-LABEL", "CANARY-COPY-VC", "CANARY-ALERTNAME",
    "CANARY-COMMENT", "CANARY-FAULT", "vm-canary-777", "host-canary-1", "esx1-canary", "ＣＡＮＡＲＹ全角",
    # 対象を列に持つ通知（Issue #576 の PR B1b）。履歴の行と、インシデントの写し。
    "CANARY-COL-SCORE-NAME", "CANARY-COL-SCORE-LABEL", "CANARY-COL-SCORE-STAGE", "CANARY-COL-SCORE-KEY",
    "CANARY-COL-STATE-NAME", "CANARY-COL-STATE-LABEL", "CANARY-COL-STATE-STAGE", "CANARY-COL-STATE-KEY",
    "CANARY-COL-STATE-COND", "CANARY-COL-NONAME-LABEL", "CANARY-COL-NONAME-STAGE", "CANARY-COL-NONAME-KEY",
    "CANARY-COL-NONAME-COND", "CANARY-COL-COPY-SCORE", "CANARY-COL-COPY-STATE",
    # 写しの条件と段（PR B1c）。event_score の種別も、写しからは送らない。
    "CANARY-COPY-SCORE-COND", "CANARY-COPY-SCORE-STAGE", "CANARY-COPY-STATE-COND", "CANARY-COPY-STATE-STAGE",
    "CANARY-COPY-NONAME-COND", "CANARY-COPY-NONAME-STAGE",
]
# イベントの対象（名前・種類・moid）。トークンの形を含む名前は送らない。
ENTITIES = [
    ("CANARY-ENT-HOST.example.jp", "HostSystem", "host-canary-1"), ("CANARY-ENT-VM", "VirtualMachine", "vm-canary-777"),
    ("esx1-canary", "HostSystem", "host-2"), ("ＣＡＮＡＲＹ全角", "VirtualMachine", "vm-7"),
    ("evil__LM_HOST_001__name", "VirtualMachine", "vm-9"), ("Datastore CANARY-DS", "Datastore", "datastore-1"),
]


def context_fields(prefix: str, now: datetime) -> dict[str, Any]:
    """PR #671（Issue #578 の G1）が保存の結果に足す 4 欄を、本物の型に合う値で作る（名前・moid・vCenter 名は目印）。

    分類表ではどれも N（送らない）。``IncidentTimelineViewResponse`` で読めること（「読めない」に回らないこと）を
    呼び出し側で確かめる。
    """
    vc = str(uuid4())
    target = {"moid": f"{prefix}-moid-target", "entity_type": "HostSystem", "name": f"{prefix}-IMPACT-TARGET"}
    return {
        "impact": {
            "target": target, "at": now, "status": "ok", "recorded_since": now, "last_success_at": now,
            "observed_before": now, "observed_after": None,
            "groups": [{"relation": "vms", "total": 1, "items": [
                {"moid": f"{prefix}-moid-vm", "entity_type": "VirtualMachine", "name": f"{prefix}-IMPACT-VM",
                 "removed": False}]}],
            "changes": {"total": 1, "items": [{"kind": "host_vm", "other": {
                "moid": f"{prefix}-moid-other", "entity_type": "VirtualMachine", "name": f"{prefix}-IMPACT-OTHER"},
                "at": now, "action": "opened"}]},
        },
        "top_vms": {
            "host_moid": f"{prefix}-moid-target", "is_host": True,
            "host_peaks": [{"metric_key": "host.cpu.usage_pct", "peak_value": 90.0, "peak_at_utc": now}],
            "metrics": [{"metric_key": "vm.cpu.usage_pct", "vms": [
                {"vm_moid": f"{prefix}-moid-topvm", "name": f"{prefix}-TOPVM", "peak_value": 80.0, "peak_at_utc": now,
                 "points": 3}]}],
        },
        "alarm_intervals": {
            "total": 1, "truncated": False,
            "items": [{
                "id": str(uuid4()), "vcenter_id": vc, "vcenter_name": f"{prefix}-ALARM-VC", "alarm_key": "alarm-1",
                "alarm_name": f"{prefix}-ALARM-NAME", "alarm_moid": f"{prefix}-moid-alarm",
                "entity_name": f"{prefix}-ALARM-ENTITY", "entity_moid": f"{prefix}-moid-alarm-entity",
                "entity_type": "HostSystem", "triggered_at": now, "last_triggered_at": now, "first_seen_at": now,
                "last_seen_at": now, "ended_at": None, "end_reason": None, "gap_count": 0, "max_severity": "red",
                "last_severity": "red", "acknowledged": None, "state": "open",
            }],
            "observations": [{"vcenter_id": vc, "vcenter_name": f"{prefix}-OBS-VC", "status": "ready"}],
        },
        "omitted_sections": [],
    }


def context_canaries(prefix: str) -> list[str]:
    """``context_fields`` に入れた目印（moid を含む）。"""
    return [f"{prefix}-{suffix}" for suffix in (
        "moid-target", "IMPACT-TARGET", "moid-vm", "IMPACT-VM", "moid-other", "IMPACT-OTHER", "moid-topvm", "TOPVM",
        "ALARM-VC", "ALARM-NAME", "moid-alarm", "ALARM-ENTITY", "OBS-VC",
    )]


CANARIES += context_canaries("CANARY-CTX")


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


async def _seed() -> UUID:
    now = _now()
    vc, incident_id, snapshot_id = uuid4(), uuid4(), uuid4()
    message = "CANARY-EVMSG 10.99.88.77 00:50:56:aa:bb:cc canary@mail.example https://canary.example/x"
    async with db.session_scope() as s:
        s.add(VCenter(id=vc, name="CANARY-VCNAME", host="canary-vchost.example.jp", port=443, username="CANARY-VCUSER",
                      password="p"))
        await s.flush()
        for i, (name, etype, moid) in enumerate(ENTITIES):
            s.add(EventRecord(
                vcenter_id=vc, occurred_at=now - timedelta(minutes=30 - i), event_type=EVENT_TYPE, message=message,
                severity="error", user_name="CANARY-USER@vsphere.local", entity_name=name, entity_type=etype,
                entity_moid=moid, vmware_key=next(_KEYS), notable_score=90, user_comment="CANARY-COMMENT",
                arguments={"ds": "CANARY-DS"}, fault_type="CANARY-FAULT",
            ))
        s.add(LogRecord(vcenter_id=vc, collector_id="c", source_id="s", host="CANARY-LOGHOST", log_kind="vmkernel",
                        file_generation="g", byte_offset=1, occurred_at=now - timedelta(minutes=10), collected_at=now,
                        effective_at=now - timedelta(minutes=10), severity="error", message="CANARY-LOGMSG 10.99.88.77"))
        rule = AlertRule(name="CANARY-RULE", rule_type="event_score", alert_level="critical", config={})
        s.add(rule)
        await s.flush()
        s.add(AlertHistory(rule_id=rule.id, alert_level="critical", state="firing", context_key=EVENT_TYPE,
                           notified_at=now - timedelta(minutes=5), channel="none"))
        # 対象を列に持つ通知（Issue #576 の PR B1b）: 種別ごとの event_score、まだ受け付けていない種類、名前も moid も無い行。
        state_rule = AlertRule(name="CANARY-RULE-STATE", rule_type="entity_state", alert_level="critical", config={})
        s.add(state_rule)
        await s.flush()
        for n, (rule_id, mark, moid, name, condition) in enumerate((
            (rule.id, "SCORE", "host-canary-1", "CANARY-COL-SCORE-NAME", COLUMN_EVENT_TYPE),
            (state_rule.id, "STATE", "host-canary-1", "CANARY-COL-STATE-NAME", "CANARY-COL-STATE-COND"),
            (state_rule.id, "NONAME", None, None, "CANARY-COL-NONAME-COND"),
        )):
            s.add(AlertHistory(
                rule_id=rule_id, alert_level="critical", state="firing", channel="none",
                context_key=f"{vc}:{moid or ''}:CANARY-COL-{mark}-KEY", resource_label=f"CANARY-COL-{mark}-LABEL",
                vcenter_id=vc, entity_moid=moid, entity_name=name, condition=condition,
                stage=f"CANARY-COL-{mark}-STAGE", occurred_at=now - timedelta(minutes=9 - n),
                notified_at=now - timedelta(minutes=9 - n),
            ))
        s.add(Incident(id=incident_id, title="CANARY-TITLE", status="open", summary="CANARY-SUMMARY",
                       assignee="CANARY-ASSIGNEE", created_by="CANARY-CREATOR", updated_by="CANARY-CREATOR",
                       started_at=now - timedelta(hours=1), created_at=now, updated_at=now))
        await s.flush()
        s.add_all([
            IncidentEntry(incident_id=incident_id, kind="note", body="CANARY-NOTE esx1-canary 10.99.88.77",
                          author="CANARY-CREATOR", created_at=now),
            # 生成した文を経過へ写した行（PR F1）。本文は、もう一度 LLM に送らない。
            IncidentEntry(incident_id=incident_id, kind="llm", body="CANARY-LLMCOPY esx1-canary 10.99.88.77",
                          author="CANARY-CREATOR", created_at=now),
            IncidentEntry(incident_id=incident_id, kind="change", body="件名を「CANARY-TITLE」から「CANARY-TITLE2」に変えました。",
                          author="CANARY-CREATOR", created_at=now),
        ])
        for i, (name, etype, moid) in enumerate(ENTITIES):
            s.add(IncidentEvent(
                incident_id=incident_id, event_id=i + 1, vcenter_id=vc, collector_id="events", vmware_key=next(_KEYS),
                vcenter_name="CANARY-COPY-VC", occurred_at=now - timedelta(minutes=30 - i), event_type=EVENT_TYPE,
                severity="error", notable_score=90, entity_type=etype, entity_name=name, entity_moid=moid,
                user_name="CANARY-USER@vsphere.local", message="CANARY-EVMSG 10.99.88.77", user_comment="CANARY-COMMENT",
                added_by="CANARY-CREATOR", added_at=now,
            ))
        s.add(IncidentAlert(incident_id=incident_id, alert_history_id=1, rule_id=rule.id, rule_name="CANARY-RULE",
                            rule_type="event_score", alert_level="critical", state="firing", context_key=EVENT_TYPE,
                            occurred_at=now - timedelta(minutes=5), vcenter_id=vc, vcenter_name="CANARY-COPY-VC",
                            entity_moid="host-canary-1", entity_name="CANARY-ALERTNAME", added_by="CANARY-CREATOR",
                            added_at=now))
        for n, (rule_type, mark, moid, name) in enumerate((
            ("event_score", "SCORE", "host-canary-1", "CANARY-COL-COPY-SCORE"),
            ("entity_state", "STATE", "host-canary-1", "CANARY-COL-COPY-STATE"),
            # 名前も moid も無い通知の写しは、entity_name に表記が入る
            ("entity_state", "NONAME", None, "CANARY-COL-NONAME-LABEL"),
        )):
            s.add(IncidentAlert(
                incident_id=incident_id, alert_history_id=n + 2, rule_id=rule.id, rule_name="CANARY-RULE",
                rule_type=rule_type, alert_level="critical", state="firing",
                context_key=f"{vc}:{moid or ''}:CANARY-COL-{mark}-KEY", occurred_at=now - timedelta(minutes=9 - n),
                vcenter_id=vc, vcenter_name="CANARY-COPY-VC", entity_moid=moid, entity_name=name,
                condition=f"CANARY-COPY-{mark}-COND", stage=f"CANARY-COPY-{mark}-STAGE",
                added_by="CANARY-CREATOR", added_at=now,
            ))
        s.add(IncidentLog(incident_id=incident_id, log_id=1, vcenter_id=vc, vcenter_name="CANARY-COPY-VC",
                          collector_id="c", source_id="s", log_kind="vmkernel", file_generation="g",
                          byte_offset=next(_KEYS), host="CANARY-LOGHOST", severity="error",
                          occurred_at=now - timedelta(minutes=10), collected_at=now,
                          effective_at=now - timedelta(minutes=10), message="CANARY-LOGMSG", message_truncated=False,
                          added_by="CANARY-CREATOR", added_at=now))
        s.add(IncidentDiagnosticRun(
            incident_id=incident_id, command_kind="custom", command_ref="CANARY-CMDREF", command_title="CANARY-CMDTITLE",
            command_line="CANARY-CMDLINE 10.99.88.77", executed=True, params={"a": "CANARY-PARAM", "ip": "10.99.88.77"},
            product="esxi", host_name="CANARY-DIAGHOST", ssh_host="CANARY-DIAGHOST", ssh_port=22,
            ssh_username="CANARY-SSHUSER", status="succeeded", exit_status=0, stdout="CANARY-STDOUT",
            stderr="CANARY-STDERR", stdout_truncated=False, stderr_truncated=False, elapsed_ms=1, started_at=now,
            finished_at=now, run_by="CANARY-CREATOR",
        ))
        saved = IncidentTimelineViewResponse.model_validate(dict(
            **context_fields("CANARY-CTX", now),
            from_utc=now - timedelta(hours=1), to_utc=now, bucket_seconds=60, overview=[], items=[], truncated=False,
            total_items=0, highlights={
                "top_entities": [{"entity_name": "CANARY-SAVED-ENT", "entity_moid": "vm-canary-777",
                                  "entity_type": "VirtualMachine", "vcenter_name": "CANARY-SAVED-VC", "item_count": 3,
                                  "first_seen_utc": now}],
                "config_changes": [{"kind": "vm_reconfigured", "label": "CANARY-LABEL", "first_utc": now, "last_utc": now,
                                    "user_names": ["CANARY-SAVED-USER"], "entity_name": "CANARY-SAVED-ENT",
                                    "event_types": [EVENT_TYPE]}],
            },
        ))
        s.add(IncidentTimelineManualSnapshot(
            id=snapshot_id, from_time=now, to_time=now, timestamp_utc=now, operator_note="CANARY-OPNOTE",
            build_request_payload={"entity": "CANARY-SAVED-ENT"}, result_payload=json.loads(saved.model_dump_json()),
            created_at=now))
        await s.flush()
        s.add(IncidentSnapshot(incident_id=incident_id, snapshot_id=snapshot_id, added_by="CANARY-CREATOR", added_at=now))
    return incident_id


def _unexpected_strings(node: Any, key: str = "", path: str = "") -> list[tuple[str, str]]:
    """送る構造の文字列（辞書の鍵を含む）のうち、許した形でないものを返す。"""
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for k, v in node.items():
            if not (FIELD_NAME.fullmatch(k) or TOKEN.fullmatch(k)):
                found.append((f"{path}.{k}", k))
            found += _unexpected_strings(v, k, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            found += _unexpected_strings(v, key, f"{path}[{i}]")
    elif isinstance(node, str):
        allowed = (
            TOKEN.fullmatch(node) or TIME.fullmatch(node) or SHORT_ID.fullmatch(node) or node in LISTED_VALUES
            or (key in EVENT_TYPE_KEYS and node == EVENT_TYPE)
            or (path.endswith(".ref.event_type") and node == COLUMN_EVENT_TYPE)
            # 状態と期限のルールの種類は、種類の欄でだけ送ってよい（2026-12-25 の決定）。条件の ID と段は送らない。
            or (node == "entity_state" and path.endswith((".rule_type", ".ref.alert_rule_type")))
        )
        if not allowed:
            found.append((path, node))
    return found


@pytest.mark.parametrize("scope", ["all", "linked"])
async def test_canaries_do_not_reach_what_is_sent(enabled, client, scope):
    incident_id = await _seed()
    response = await client.post(f"/api/incidents/{incident_id}/llm-texts/preview",
                                 json={"kind": "investigation_summary", "target_scope": scope})
    assert response.status_code == 200, response.text
    data = response.json()
    [row] = (await _rows())
    text = preview_service.canonical_payload_json(row.payload)
    assert row.payload == data["payload"]
    assert [c for c in CANARIES if c in text] == []
    side = json.dumps([row.refs, row.input_summary], default=str, ensure_ascii=False)
    assert [c for c in CANARIES if c in side] == []
    unexpected = _unexpected_strings(row.payload)
    assert not unexpected, json.dumps(unexpected, ensure_ascii=False)
    # 材料が実際に入っていること（空の構造で通っていないこと）。
    assert len(row.payload["timelines"]) == (1 if scope == "all" else 5)
    assert all(row.payload[key] for key in ("events", "alerts", "logs", "diagnostic_runs", "entries", "saved_results"))
    assert len(row.payload["saved_results"]) == 1 and data["unreadable_saved_results"] == 0
    assert row.payload["timelines"][0]["items"]
    # 対象を列に持つ通知（Issue #576）も入っている。名前はトークンにし、ホストの区分をほかの行とそろえる。
    originals = {item["token"]: item["original"] for item in data["token_map"]}
    rows = {
        originals.get(item.get("entity_name", "")): item
        for timeline in row.payload["timelines"] for item in timeline["items"] if item["kind"] == "alert"
    }
    assert rows["CANARY-COL-SCORE-NAME"]["ref"]["event_type"] == COLUMN_EVENT_TYPE
    assert "event_type" not in rows["CANARY-COL-STATE-NAME"]["ref"]
    for name in ("CANARY-COL-SCORE-NAME", "CANARY-COL-STATE-NAME"):
        assert rows[name]["entity_name"].startswith("__LM_HOST_")
        assert originals[rows[name]["ref"]["entity_moid"]] == "host-canary-1"
        assert originals[rows[name]["vcenter_name"]] == "CANARY-VCNAME"
    copied_names = {originals[alert["entity_name"]] for alert in row.payload["alerts"]}
    assert {"CANARY-COL-COPY-SCORE", "CANARY-COL-COPY-STATE", "CANARY-COL-NONAME-LABEL"} <= copied_names
    # 経過へ写した文は、種類と時刻と書いた人のトークンだけを送り、本文は対応表にも入らない（計画書 2.2）。
    [copied] = [entry for entry in row.payload["entries"] if entry["kind"] == "llm"]
    assert set(copied) == {"kind", "author", "created_at"} and TOKEN.fullmatch(copied["author"])
    assert "CANARY-LLMCOPY" not in json.dumps([row.reverse_map, data["token_map"]], ensure_ascii=False)
    # トークンの形を含む名前は、対応表にも入らない。
    assert "evil__LM_HOST_001__name" not in {item["original"] for item in data["token_map"]}


async def _rows() -> list[IncidentLlmPreview]:
    async with db.session_scope() as session:
        return list((await session.scalars(select(IncidentLlmPreview))).all())


async def _link_auto_snapshot(
    incident_id: UUID, *, capture: bool = True, note: str = "auto", trigger: dict[str, Any] | None = None,
) -> None:
    """自動のスナップショット（結果に目印）を、インシデントに紐付ける。``capture`` は発火時の材料の行を付けるか。"""
    now = _now()
    snapshot_id = uuid4()
    saved = IncidentTimelineViewResponse.model_validate(dict(
        **context_fields("CANARY-AUTO-CTX", now),
        from_utc=now - timedelta(hours=1), to_utc=now, bucket_seconds=60, overview=[], items=[], truncated=False,
        total_items=0, highlights={
            "top_entities": [{"entity_name": "CANARY-AUTO-ENT", "entity_moid": "vm-canary-auto",
                              "entity_type": "VirtualMachine", "vcenter_name": "CANARY-AUTO-VC", "item_count": 3,
                              "first_seen_utc": now}],
        },
    ))
    async with db.session_scope() as s:
        s.add(IncidentTimelineManualSnapshot(
            id=snapshot_id, from_time=now, to_time=now, timestamp_utc=now, operator_note=note,
            snapshot_kind="auto", trigger_evidence=trigger, build_request_payload={}, result_payload=json.loads(saved.model_dump_json()),
            created_at=now - timedelta(minutes=1)))
        await s.flush()
        if capture:
            s.add(AlertEvidenceCapture(
                snapshot_id=snapshot_id, rule_id=1, context_key=EVENT_TYPE, capture_status="complete", fired_at=now,
                capture_due_at=now, deadline_at=now, capture_attempts=0, created_at=now, updated_at=now,
                evidence_payload={"schema_version": 1, "running_tasks": {"status": "collected", "data": {
                    "note": "CANARY-AUTO-EVIDENCE"}}},
            ))
        s.add(IncidentSnapshot(incident_id=incident_id, snapshot_id=snapshot_id, added_by="u", added_at=now))


AUTO_CANARIES = ["CANARY-AUTO-ENT", "vm-canary-auto", "CANARY-AUTO-VC", "CANARY-AUTO-EVIDENCE",
                 *context_canaries("CANARY-AUTO-CTX")]


async def test_results_of_alert_evidence_snapshots_are_not_sent(enabled, client):
    """発火時の材料の行のある自動のスナップショットの結果は、LLM の材料に渡さない（Issue #577 の PR E1b）。

    除いた件数だけを応答に出す（名前は出さない）。目印は、送る構造・対応表・``refs``・``input_summary`` に出ない。
    """
    incident_id = await _seed()
    await _link_auto_snapshot(incident_id)
    response = await client.post(f"/api/incidents/{incident_id}/llm-texts/preview",
                                 json={"kind": "investigation_summary", "target_scope": "all"})
    assert response.status_code == 200, response.text
    data = response.json()
    [row] = await _rows()
    everything = json.dumps([row.payload, row.refs, row.input_summary, data["token_map"]], default=str,
                            ensure_ascii=False)
    assert [c for c in AUTO_CANARIES if c in everything] == []
    assert len(row.payload["saved_results"]) == 1  # 手動の保存は今までどおり送る
    assert (data["unreadable_saved_results"], data["excluded_alert_evidence_results"]) == (0, 1)
    # 同じ材料は、インシデントの調査資料の出力（ZIP の evidence/）には入る（Issue #577 の PR E2）。出力に入れても、
    # LLM の材料には届かない。
    exported = await client.get(f"/api/incidents/{incident_id}/export", params={"format": "zip"})
    assert exported.status_code == 200, exported.text
    with ZipFile(io.BytesIO(exported.content)) as archive:
        evidence = [archive.read(name) for name in archive.namelist() if name.startswith("evidence/")]
    assert len(evidence) == 1 and b"CANARY-AUTO-EVIDENCE" in evidence[0]


async def test_note_and_trigger_of_an_auto_snapshot_are_not_sent(enabled, client):
    """材料の行の無い自動のスナップショットは結果を送るが、メモと根拠（表記・条件・鍵）は送らない（Issue #576 の PR B1c）。

    分類を ``P`` に変えただけでは落ちない（出どころの無い文字列と辞書は ``_scalar`` が落とす）。値を送る処理を足すか、
    トークンに替える分類（``I``）にすると、送る構造か対応表に目印が出て落ちる。
    """
    incident_id = await _seed()
    canaries = [f"CANARY-TRIGGER-{name}" for name in ("NOTE", "LABEL", "COND", "KEY", "RULE", "DETAILS")]
    note, label, condition, key, rule_name, details = canaries
    await _link_auto_snapshot(incident_id, capture=False, note=note, trigger={
        "trigger_type": "alert_rule", "rule_id": 1, "rule_name": rule_name, "context_key": key, "state": "firing",
        "details": details, "target_label": label, "condition": condition,
    })
    response = await client.post(f"/api/incidents/{incident_id}/llm-texts/preview",
                                 json={"kind": "investigation_summary", "target_scope": "all"})
    assert response.status_code == 200, response.text
    data = response.json()
    [row] = await _rows()
    # 自動の行の結果が実際に入っていること（除かれて通っていないこと）
    assert {saved.get("snapshot_kind") for saved in row.payload["saved_results"]} == {"auto", "manual"}
    assert "CANARY-AUTO-ENT" in {item["original"] for item in data["token_map"]}
    everything = json.dumps([row.payload, row.refs, row.input_summary, row.reverse_map, data["token_map"]],
                            default=str, ensure_ascii=False)
    assert [c for c in canaries if c in everything] == []
    # ほかに増えた文字列は、保存の種類（一覧の値）の "auto" だけ
    assert [value for _, value in _unexpected_strings(row.payload)] == ["auto"]


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
async def test_db_drivers_do_not_log_values_at_any_level(enabled, client, monkeypatch, level):
    """``LOG_LEVEL=DEBUG`` でも、DB のドライバ（aiosqlite・asyncpg・SQLAlchemy）は SQL とパラメータを記録しない（9.4）。"""
    from vcenter_event_assistant.logging_config import configure_logging

    incident_id = await _seed()
    monkeypatch.setenv("LOG_LEVEL", level)
    get_settings.cache_clear()
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    root = logging.getLogger()
    saved = (root.level, {name: logging.getLogger(name).level for name in _DRIVER_LOGGERS})
    configure_logging(get_settings())
    root.addHandler(handler)
    try:
        response = await client.post(f"/api/incidents/{incident_id}/llm-texts/preview",
                                     json={"kind": "investigation_summary"})
        assert response.status_code == 200
    finally:
        root.removeHandler(handler)
        root.setLevel(saved[0])
        for name, value in saved[1].items():
            logging.getLogger(name).setLevel(value)
    out = buffer.getvalue()
    assert [c for c in ("CANARY-ENT-HOST.example.jp", "CANARY-VCNAME", "CANARY-TITLE") if c in out] == []
    assert "INSERT INTO" not in out and "SELECT " not in out


_DRIVER_LOGGERS = ("aiosqlite", "asyncpg", "sqlalchemy.engine", "sqlalchemy.pool", "sqlalchemy.dialects")


def test_logging_dicts_quiet_the_db_drivers() -> None:
    """アプリとコレクタのワーカーのログの構成の両方で、DB のドライバのロガーを INFO より上にしない。"""
    from vcenter_event_assistant.logging_config import build_logging_dict, build_worker_logging_dict
    from vcenter_event_assistant.settings import Settings

    settings = Settings(log_level="DEBUG")
    for config in (build_logging_dict(settings), build_worker_logging_dict(settings, stream=io.StringIO())):
        loggers = config["loggers"]
        assert loggers["aiosqlite"]["level"] == "INFO"
        assert loggers["asyncpg"]["level"] == "INFO"
        assert loggers["sqlalchemy.engine"]["level"] == "WARNING"
        # LLM のクライアントは DEBUG で要求と応答の本文を出すので、INFO に固定する（PR D2b。計画書 8.4）。
        for name in ("openai", "httpx", "httpcore", "langsmith", "langchain_core", "langchain_openai",
                     "langchain_google_genai", "google_genai", "google", "copilot"):
            assert loggers[name]["level"] == "INFO", name
