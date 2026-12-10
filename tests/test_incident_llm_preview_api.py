"""プレビュー（``POST /api/incidents/{id}/llm-texts/preview``）と設定のテスト（Issue #555 の PR D1。計画書 9.4・9.4.1・9.5）。

タイムラインの組み立ては、区画の決め方を確かめるために差し替える（組み立て自体は既存のテストで固める）。
実際の組み立てを通す経路は ``test_preview_with_the_real_timeline_builder`` だけで確かめる。
"""

from __future__ import annotations

import asyncio
import itertools
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewResponse
from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    Incident,
    IncidentAlert,
    IncidentEvent,
    IncidentLlmPreview,
    IncidentLog,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
)
from vcenter_event_assistant.services import incident_llm_preview as preview_service
from vcenter_event_assistant.services.incident_llm_previews import purge_expired_llm_previews
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.asyncio

JST = timezone(timedelta(hours=9))
HOST_NAME = "CANARY-HOST-esx01.example.jp"
VC_NAME = "CANARY-VC-name"
_KEYS = itertools.count(1)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def enabled(monkeypatch):
    """機能を有効にし、LLM を設定済みにする（キーは使わない。LLM は呼ばない）。"""
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def builds(monkeypatch) -> list[dict[str, Any]]:
    """組み立ての要求を記録し、空の応答を返す。"""
    calls: list[dict[str, Any]] = []

    async def fake(session, body, *, owner_key):
        calls.append(body.model_dump())
        return _response(body.from_time, body.to_time)

    monkeypatch.setattr(preview_service, "build_incident_timeline_view", fake)
    return calls


def _response(start: datetime, end: datetime, **kw: Any) -> IncidentTimelineViewResponse:
    data = dict(from_utc=start, to_utc=end, bucket_seconds=60, overview=[], items=[], truncated=False,
                total_items=0, highlights={})
    return IncidentTimelineViewResponse.model_validate(data | kw)


async def _incident(*, started_at: datetime | None = None, resolved_at: datetime | None = None) -> UUID:
    now = _now()
    incident_id = uuid4()
    async with db.session_scope() as session:
        session.add(Incident(
            id=incident_id, title="CANARY-TITLE", status="resolved" if resolved_at else "open", summary="",
            created_by="t", updated_by="t", started_at=started_at, resolved_at=resolved_at,
            created_at=now, updated_at=now,
        ))
    return incident_id


def _event(incident_id: UUID, vcenter_id: UUID, moid: str | None, *, at: datetime, name: str = HOST_NAME) -> IncidentEvent:
    return IncidentEvent(
        incident_id=incident_id, event_id=1, vcenter_id=vcenter_id, collector_id="events", vmware_key=next(_KEYS),
        vcenter_name=VC_NAME, occurred_at=at, event_type="HostConnectionLostEvent", severity="error",
        notable_score=50, entity_type="HostSystem", entity_name=name, entity_moid=moid, user_name=None,
        message="CANARY-MESSAGE", user_comment=None, added_by="t", added_at=at,
    )


def _log(incident_id: UUID, vcenter_id: UUID, *, at: datetime) -> IncidentLog:
    return IncidentLog(
        incident_id=incident_id, log_id=1, vcenter_id=vcenter_id, vcenter_name=VC_NAME, collector_id="c",
        source_id="s", log_kind="vmkernel", file_generation="g", byte_offset=next(_KEYS), host=HOST_NAME, severity="error",
        occurred_at=at, collected_at=at, effective_at=at, message="CANARY-LOG", message_truncated=False,
        added_by="t", added_at=at,
    )


async def _add(*rows: Any) -> None:
    async with db.session_scope() as session:
        session.add_all(rows)


async def _rows() -> list[IncidentLlmPreview]:
    async with db.session_scope() as session:
        return list((await session.scalars(select(IncidentLlmPreview))).all())


def _path(incident_id: UUID) -> str:
    return f"/api/incidents/{incident_id}/llm-texts/preview"


async def _preview(client, incident_id: UUID, **body: Any):
    return await client.post(_path(incident_id), json={"kind": "investigation_summary", **body})


# --- 設定と /config（7.1） ---


async def test_config_reports_the_feature_off_by_default(client):
    data = (await client.get("/api/config")).json()
    assert data["incident_llm_summary_enabled"] is False
    assert data["incident_llm_summary_available"] is False
    assert data["incident_llm_summary_timeout_seconds"] > 0


@pytest.mark.parametrize(("env", "available"), [({}, True), ({"LLM_ANONYMIZATION_ENABLED": "false"}, False)])
async def test_config_reports_available_only_with_anonymization(enabled, monkeypatch, client, env, available):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    data = (await client.get("/api/config")).json()
    assert data["incident_llm_summary_enabled"] is True
    assert data["incident_llm_summary_available"] is available


# --- 確かめる順と権限（4.1 の 1、9.5） ---


async def test_preview_is_404_while_the_feature_is_off(client, builds):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    assert (await _preview(client, incident_id)).status_code == 404
    assert builds == [] and await _rows() == []


async def test_preview_is_503_without_llm(monkeypatch, client, builds):
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    get_settings.cache_clear()
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    assert (await _preview(client, incident_id)).status_code == 503


async def test_preview_is_409_with_anonymization_off(enabled, monkeypatch, client, builds):
    monkeypatch.setenv("LLM_ANONYMIZATION_ENABLED", "false")
    get_settings.cache_clear()
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    response = await _preview(client, incident_id)
    assert response.status_code == 409
    assert response.headers["X-VEA-Error-Code"] == "llm_anonymization_disabled"


@pytest.mark.parametrize(("role", "status"), [(None, 401), ("viewer", 403), ("operator", 200), ("admin", 200)])
async def test_preview_roles(enabled, open_client, builds, role, status):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    async with open_client(role) as c:
        assert (await _preview(c, incident_id)).status_code == status


@pytest.mark.parametrize("incident", ["missing", "not-a-uuid"])
async def test_preview_of_missing_incident_is_404(enabled, client, builds, incident):
    target = uuid4() if incident == "missing" else "not-a-uuid"
    assert (await client.post(f"/api/incidents/{target}/llm-texts/preview", json={"kind": "report_draft"})).status_code == 404


@pytest.mark.parametrize("body", [{}, {"kind": "bogus"}, {"kind": "report_draft", "target_scope": "x"},
                                  {"kind": "report_draft", "extra": 1}])
async def test_preview_rejects_bad_bodies(enabled, client, builds, body):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    assert (await client.post(_path(incident_id), json=body)).status_code == 422


# --- 送る構造と一時保存（4.0・4.1・13.12） ---


async def test_preview_stores_exactly_what_it_shows(enabled, client, builds, caplog):
    now = _now()
    vc = uuid4()
    incident_id = await _incident(started_at=now - timedelta(hours=2))
    await _add(_event(incident_id, vc, "host-1", at=now - timedelta(hours=1)))
    with caplog.at_level(logging.DEBUG):
        response = await _preview(client, incident_id)
    assert response.status_code == 200, response.text
    data = response.json()
    [row] = await _rows()
    # 画面に出す送る構造は、一時保存の行（生成で送る値）と同じで、ハッシュは同じ文字列から作る。
    assert data["payload"] == row.payload
    text = preview_service.canonical_payload_json(data["payload"])
    assert hashlib.sha256(text.encode()).hexdigest() == data["input_sha256"] == row.input_sha256
    assert data["preview_id"] == str(row.id)
    assert data["target_scope"] == "all" and row.target_scope == "all"
    assert row.owner_key.startswith("user:")
    assert as_utc(row.expires_at) - as_utc(row.created_at) == timedelta(minutes=15)
    # 原文は送る構造に出ず、対応表（画面だけ）に出る。ログにも出ない。
    for original in (HOST_NAME, VC_NAME, "host-1", "CANARY-MESSAGE", "CANARY-TITLE"):
        assert original not in text
    assert {item["original"] for item in data["token_map"]} >= {HOST_NAME, VC_NAME, "host-1"}
    assert {item["token"]: item["original"] for item in data["token_map"]} == row.reverse_map
    # アプリのロガーは DEBUG でも原文を出さない。第三者の aiosqlite は DEBUG で SQL のパラメータごと記録するので
    # 対象から外す（LOG_LEVEL=DEBUG の SQLite での既知の挙動。計画書 9.4）。
    app_records = [r for r in caplog.records if r.name.startswith("vcenter_event_assistant")]
    assert all(HOST_NAME not in r.getMessage() for r in app_records)
    assert data["estimated_input_tokens"] == row.estimated_input_tokens > 0
    assert row.input_summary["sections"]["events"] == 1
    assert data["copies_only"] is False
    assert "message" in data["not_sent_fields"]["incident_events"]


async def test_second_preview_replaces_the_first_with_a_new_id(enabled, client, operator_client, builds):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    other = await _incident(started_at=_now() - timedelta(hours=1))
    first = (await _preview(client, incident_id)).json()["preview_id"]
    second = (await _preview(client, incident_id, kind="report_draft")).json()["preview_id"]
    assert first != second
    # ほかのインシデントと、ほかの利用者のプレビューは置き換えない。
    await _preview(client, other)
    await _preview(operator_client, incident_id)
    rows = await _rows()
    assert len(rows) == 3
    assert any(str(r.id) == second and r.kind == "report_draft" and r.incident_id == incident_id for r in rows)
    assert all(str(r.id) != first for r in rows)
    assert len({(r.owner_key, r.incident_id) for r in rows}) == 3


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_concurrent_previews_of_one_user_leave_one_row(incident_db, enabled, client, builds):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    responses = await asyncio.gather(_preview(client, incident_id), _preview(client, incident_id))
    assert [r.status_code for r in responses] == [200, 200]
    [row] = await _rows()
    assert str(row.id) in {r.json()["preview_id"] for r in responses}


async def test_preview_purges_expired_rows_of_every_owner(enabled, client, builds):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    await _preview(client, incident_id)
    async with db.session_scope() as session:
        row = (await session.scalars(select(IncidentLlmPreview))).one()
        row.owner_key = "user:someone-else"
        row.expires_at = _now() - timedelta(seconds=1)
    await _preview(client, incident_id)
    rows = await _rows()
    assert [r.owner_key for r in rows] != ["user:someone-else"] and len(rows) == 1


async def test_preview_survives_a_failed_purge(enabled, client, builds, monkeypatch):
    calls: list[int] = []

    async def broken(session, *, now=None):
        calls.append(1)
        raise RuntimeError("purge failed")

    monkeypatch.setattr("vcenter_event_assistant.services.incident_llm_previews.purge_expired_llm_previews", broken)
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    assert (await _preview(client, incident_id)).status_code == 200
    assert calls == [1]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_upsert_failure_does_not_show_the_originals(incident_db):
    """一時保存の書き込みが DB に拒まれても、例外の文と連鎖に対応表の原文を出さない（9.4）。"""
    from sqlalchemy.exc import IntegrityError

    incident_id = await _incident()
    now = _now()
    values = {
        "id": uuid4(), "incident_id": incident_id, "owner_key": "user:1", "kind": "bogus_kind", "target_scope": "all",
        "period_from": now, "period_to": now, "payload": {}, "reverse_map": {"__LM_HOST_001__": HOST_NAME},
        "refs": {}, "input_sha256": "0" * 64, "input_summary": {}, "estimated_input_tokens": 1,
        "created_at": now, "expires_at": now,
    }
    with pytest.raises(IntegrityError) as caught:
        async with db.session_scope(isolate_memory=True) as session:
            await preview_service.upsert_preview(session, values)
    texts, current = [], caught.value
    seen: set[int] = set()
    pending: list[BaseException] = [current]
    while pending:
        exc = pending.pop()
        if id(exc) in seen:
            continue
        seen.add(id(exc))
        texts += [str(exc), repr(exc)]
        pending += [e for e in (exc.__cause__, exc.__context__) if e is not None]
    assert HOST_NAME not in "\n".join(texts)
    assert "ck_incident_llm_previews_kind" in "\n".join(texts)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_purge_compares_jst_times_in_utc(incident_db):
    """日本時間で書いた期限と日本時間の ``now`` を、UTC にそろえて比べる（PostgreSQL でも流す）。"""
    incident_id = await _incident()
    now = datetime.now(JST).replace(microsecond=0)

    def row(owner: str, expires_at: datetime) -> IncidentLlmPreview:
        return IncidentLlmPreview(
            incident_id=incident_id, owner_key=owner, kind="report_draft", target_scope="all", period_from=now,
            period_to=now, payload={}, reverse_map={}, refs={}, input_sha256="0" * 64, input_summary={},
            estimated_input_tokens=1, created_at=now, expires_at=expires_at,
        )

    await _add(row("past", now - timedelta(seconds=1)), row("edge", now), row("future", now + timedelta(seconds=1)))
    async with db.session_scope() as session:
        assert await purge_expired_llm_previews(session, now=now.astimezone(timezone.utc)) == 2
    assert [r.owner_key for r in await _rows()] == ["future"]


# --- 期間（3.2） ---


async def test_period_uses_started_and_resolved_and_is_returned_in_utc(enabled, client, builds):
    # インシデントの API は時刻を UTC にそろえて保存する。日本時間の 9 時は UTC の 0 時。
    start = datetime(2026, 12, 1, 9, 0, tzinfo=JST)
    end = datetime(2026, 12, 1, 12, 0, tzinfo=JST)
    incident_id = await _incident(started_at=start.astimezone(timezone.utc), resolved_at=end.astimezone(timezone.utc))
    data = (await _preview(client, incident_id)).json()
    assert data["period_from"] == "2026-12-01T00:00:00Z" and data["period_to"] == "2026-12-01T03:00:00Z"
    assert data["period_clipped_from"] is None
    assert builds[0]["from_time"] == start and builds[0]["to_time"] == end
    [row] = await _rows()
    assert as_utc(row.period_from) == start


async def test_period_without_start_uses_the_earliest_copy(enabled, client, builds):
    now = _now()
    vc = uuid4()
    incident_id = await _incident()
    await _add(_event(incident_id, vc, "host-1", at=now - timedelta(hours=3)), _log(incident_id, vc, at=now - timedelta(hours=5)))
    data = (await _preview(client, incident_id)).json()
    assert data["period_from"] == (now - timedelta(hours=5)).isoformat().replace("+00:00", "Z")


async def test_period_without_start_or_copies_is_409(enabled, client, builds):
    incident_id = await _incident()
    response = await _preview(client, incident_id)
    assert response.status_code == 409
    assert response.headers["X-VEA-Error-Code"] == "incident_llm_period_unknown"
    assert await _rows() == []


async def test_period_over_90_days_is_clipped_from_the_end(enabled, client, builds):
    end = _now() - timedelta(days=30)
    incident_id = await _incident(started_at=end - timedelta(days=120), resolved_at=end)
    data = (await _preview(client, incident_id)).json()
    assert data["period_from"] == (end - timedelta(days=90)).isoformat().replace("+00:00", "Z")
    assert data["period_clipped_from"] == (end - timedelta(days=120)).isoformat().replace("+00:00", "Z")
    assert data["copies_only"] is True  # 期間の全体がイベントの保持期間（既定 7 日）より前


# --- 対象の範囲（3.2、9.4.1） ---


async def test_all_scope_builds_one_section_per_vcenter_up_to_three(enabled, client, builds):
    now = _now()
    vcs = [uuid4() for _ in range(4)]
    incident_id = await _incident(started_at=now - timedelta(hours=2))
    rows = [_event(incident_id, vc, f"host-{i}", at=now - timedelta(minutes=i)) for i, vc in enumerate(vcs)
            for _ in range(4 - i)]
    await _add(*rows)
    data = (await _preview(client, incident_id)).json()
    assert data["vcenters"] == [str(vc) for vc in vcs[:3]] and data["vcenters_dropped"] == [str(vcs[3])]
    assert [(b["vcenter_id"], b["entity_moid"]) for b in builds] == [(vc, None) for vc in vcs[:3]]
    assert len(data["payload"]["timelines"]) == 3


async def test_all_scope_without_copies_builds_one_section_for_every_vcenter(enabled, client, builds):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    assert (await _preview(client, incident_id)).json()["vcenters"] == []
    assert [b["vcenter_id"] for b in builds] == [None]


async def test_linked_scope_builds_one_section_per_target_up_to_five(enabled, client, builds):
    now = _now()
    vc = uuid4()
    incident_id = await _incident(started_at=now - timedelta(hours=2))
    rows = [_event(incident_id, vc, f"host-{i}", at=now - timedelta(minutes=i), name=f"esx{i}") for i in range(6)
            for _ in range(6 - i)]
    rows += [_event(incident_id, vc, None, at=now), _log(incident_id, vc, at=now)]
    await _add(*rows)
    response = await _preview(client, incident_id, target_scope="linked")
    data = response.json()
    assert [t["entity_moid"] for t in data["targets"]] == [f"host-{i}" for i in range(5)]
    assert [t["entity_moid"] for t in data["targets_dropped"]] == ["host-5"]
    assert data["unidentified_copies"] == 2
    assert [(b["entity_moid"], b["entity"]) for b in builds] == [(f"host-{i}", f"esx{i}") for i in range(5)]
    [row] = await _rows()
    assert row.target_scope == "linked"


async def test_linked_targets_keep_the_three_busiest_vcenters(enabled, client, builds):
    now = _now()
    vcs = [uuid4() for _ in range(4)]
    incident_id = await _incident(started_at=now - timedelta(hours=2))
    await _add(*[_event(incident_id, vc, f"host-{i}", at=now) for i, vc in enumerate(vcs) for _ in range(4 - i)])
    data = (await _preview(client, incident_id, target_scope="linked")).json()
    assert [t["vcenter_id"] for t in data["targets"]] == [str(vc) for vc in vcs[:3]]
    assert [t["vcenter_id"] for t in data["targets_dropped"]] == [str(vcs[3])]


async def test_linked_scope_without_targets_is_409(enabled, client, builds):
    now = _now()
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    await _add(_log(incident_id, uuid4(), at=now))
    response = await _preview(client, incident_id, target_scope="linked")
    assert response.status_code == 409
    assert response.headers["X-VEA-Error-Code"] == "incident_llm_no_targets"


async def test_a_section_over_the_row_limit_is_omitted_and_busy_is_503(enabled, client, monkeypatch):
    now = _now()
    vcs = [uuid4(), uuid4()]
    incident_id = await _incident(started_at=now - timedelta(hours=2))
    await _add(_event(incident_id, vcs[0], "host-1", at=now), _event(incident_id, vcs[0], "host-1", at=now),
               _event(incident_id, vcs[1], "host-2", at=now))
    status = {"code": 422}

    async def fake(session, body, *, owner_key):
        if body.vcenter_id == vcs[0]:
            raise HTTPException(status_code=status["code"], detail="x")
        return _response(body.from_time, body.to_time)

    monkeypatch.setattr(preview_service, "build_incident_timeline_view", fake)
    data = (await _preview(client, incident_id)).json()
    assert data["omitted_sections"] == [{"vcenter_id": str(vcs[0]), "entity_moid": None}]
    assert len(data["payload"]["timelines"]) == 1 and data["payload"]["events_total"] == 3
    status["code"] = 503
    assert (await _preview(client, incident_id)).status_code == 503


# --- 保存した結果、トークンの上限 ---


async def test_saved_results_are_read_and_unreadable_ones_are_counted(enabled, client, builds):
    now = _now()
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    good, bad = uuid4(), uuid4()
    result = json.loads(_response(now - timedelta(hours=1), now).model_dump_json())
    # PR #671（Issue #578 の G1）が保存の結果に足す欄。分類は「送らない」なので、入っていても送らない。
    result |= {"impact": {"vms": ["CANARY-IMPACT"]}, "top_vms": [{"name": "CANARY-TOPVM"}],
               "alarm_intervals": [{"name": "CANARY-ALARM"}], "omitted_sections": ["CANARY-OMITTED"]}
    snapshots = [
        IncidentTimelineManualSnapshot(id=sid, from_time=now, to_time=now, timestamp_utc=now, operator_note="CANARY-NOTE",
                                       build_request_payload={}, result_payload=payload, created_at=now)
        for sid, payload in ((good, result), (bad, {"broken": True}))
    ]
    await _add(*snapshots)
    await _add(*[IncidentSnapshot(incident_id=incident_id, snapshot_id=sid, added_by="t", added_at=now) for sid in (good, bad)])
    data = (await _preview(client, incident_id)).json()
    assert len(data["payload"]["saved_results"]) == 1
    assert data["unreadable_saved_results"] == 1
    sent = json.dumps(data["payload"])
    for canary in ("CANARY-NOTE", "CANARY-IMPACT", "CANARY-TOPVM", "CANARY-ALARM", "CANARY-OMITTED"):
        assert canary not in sent


async def test_sections_are_trimmed_to_the_token_limit(enabled, monkeypatch, client):
    monkeypatch.setenv("LLM_CHAT_MAX_INPUT_TOKENS", "512")
    get_settings.cache_clear()
    now = _now()
    vcs = [uuid4() for _ in range(3)]
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    await _add(*[_event(incident_id, vc, f"host-{i}", at=now) for i, vc in enumerate(vcs)])

    async def fake(session, body, *, owner_key):
        # 区画ごとに、その区画にだけ出る名前を 1 つ持たせる。
        item = {"id": "event:1", "kind": "event", "timestamp_utc": now, "level": "error", "title": "t",
                "entity_name": f"TRIM-ONLY-{body.vcenter_id}"}
        return _response(body.from_time, body.to_time, items=[item], total_items=1)

    monkeypatch.setattr(preview_service, "build_incident_timeline_view", fake)
    data = (await _preview(client, incident_id)).json()
    assert data["token_trimmed"]["timelines"] > 0
    assert data["max_input_tokens"] == 512
    [row] = await _rows()
    assert row.payload == data["payload"]
    # 切った区画にだけ出ていたトークンは、対応表に残さない。
    text = preview_service.canonical_payload_json(row.payload)
    assert all(token in text for token in row.reverse_map)
    kept = {f"TRIM-ONLY-{vc}" for vc in vcs[: len(row.payload["timelines"])]}
    assert {v for v in row.reverse_map.values() if v.startswith("TRIM-ONLY-")} == kept


async def test_preview_with_the_real_timeline_builder(enabled, client):
    now = _now()
    vc = uuid4()
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    await _add(_event(incident_id, vc, "host-1", at=now - timedelta(minutes=5)))
    response = await _preview(client, incident_id, target_scope="linked")
    assert response.status_code == 200, response.text
    assert len(response.json()["payload"]["timelines"]) == 1


async def test_preview_does_not_change_the_incident(enabled, client, builds):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    async with db.session_scope() as session:
        before = await session.get(Incident, incident_id)
        assert before is not None
        revision, updated_at = before.revision, before.updated_at
    await _preview(client, incident_id)
    async with db.session_scope() as session:
        after = await session.get(Incident, incident_id)
        assert after is not None and (after.revision, after.updated_at) == (revision, updated_at)
        assert await session.scalar(select(func.count()).select_from(IncidentAlert)) == 0


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
