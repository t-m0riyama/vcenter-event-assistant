"""プレビュー（``POST /api/incidents/{id}/llm-texts/preview``）と設定のテスト（Issue #555 の PR D1。計画書 9.4・9.4.1・9.5）。

タイムラインの組み立ては、区画の決め方を確かめるために差し替える（組み立て自体は既存のテストで固める）。
実際の組み立てを通す経路は ``test_preview_with_the_real_timeline_builder`` だけで確かめる。
"""

from __future__ import annotations

import asyncio
import itertools
from contextlib import contextmanager
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import Depends, HTTPException
from sqlalchemy import delete, func, select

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
from vcenter_event_assistant.services import incident_timeline_view as timeline_view_module
from vcenter_event_assistant.services.chat.aggregation_limiter import AggregationBusy
from vcenter_event_assistant.services.incident_llm_previews import purge_expired_llm_previews
from vcenter_event_assistant.settings import get_settings
from tests.test_incident_llm_preview_canaries import context_canaries, context_fields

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
def disabled(monkeypatch):
    """LLM は設定済みのまま、機能だけを無効にする。"""
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "false")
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


async def test_config_reports_the_feature_on_by_default(monkeypatch, client):
    """既定は有効。LLM が未設定なら使えず、ダイジェスト用の LLM だけを設定した環境では使える（PR F3）。"""
    monkeypatch.delenv("INCIDENT_LLM_SUMMARY_ENABLED", raising=False)
    get_settings.cache_clear()
    data = (await client.get("/api/config")).json()
    assert data["incident_llm_summary_enabled"] is True
    assert data["incident_llm_summary_available"] is False
    assert data["incident_llm_summary_timeout_seconds"] > 0
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    data = (await client.get("/api/config")).json()
    assert data["incident_llm_summary_enabled"] is True
    assert data["incident_llm_summary_available"] is True


async def test_config_reports_the_feature_off_when_disabled(disabled, client):
    """LLM と匿名化が設定済みでも、環境変数で無効にできる。"""
    data = (await client.get("/api/config")).json()
    assert data["incident_llm_summary_enabled"] is False
    assert data["incident_llm_summary_available"] is False


@pytest.mark.parametrize(("env", "available"), [({}, True), ({"LLM_ANONYMIZATION_ENABLED": "false"}, False)])
async def test_config_reports_available_only_with_anonymization(enabled, monkeypatch, client, env, available):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    data = (await client.get("/api/config")).json()
    assert data["incident_llm_summary_enabled"] is True
    assert data["incident_llm_summary_available"] is available


# --- 確かめる順と権限（4.1 の 1、9.5） ---


async def test_preview_is_404_while_the_feature_is_off(disabled, client, builds):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    assert (await _preview(client, incident_id)).status_code == 404
    assert builds == [] and await _rows() == []


@pytest.mark.parametrize("body", [{"kind": "bogus"}, {"kind": "report_draft", "extra": 1}])
async def test_preview_is_404_before_checking_the_body_while_the_feature_is_off(disabled, client, builds, body):
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    assert (await client.post(_path(incident_id), json=body)).status_code == 404


async def test_preview_rate_limit_shares_the_timeline_bucket() -> None:
    """プレビューはタイムラインを区画の数だけ組み立てるので、タイムラインの表示と同じ枠で数える（8 章）。"""
    from vcenter_event_assistant.main import _rate_limit_spec

    assert _rate_limit_spec("POST", "/api/incidents/abc/llm-texts/preview") == ("incident_timeline_view", 60)
    assert _rate_limit_spec("POST", "/api/incidents//llm-texts/preview") is None
    assert _rate_limit_spec("GET", "/api/incidents/abc/llm-texts/preview") is None


async def test_auth_session_is_committed_before_the_preview_is_built(enabled, open_client, monkeypatch):
    """認証の依存関係のセッションを確定させてから組み立てる（4.1 の 2。ファイルの SQLite で書き込みを塞がない）。"""
    from vcenter_event_assistant.api import deps
    from vcenter_event_assistant.api.routes import incident_llm_texts as route
    from vcenter_event_assistant.main import create_app

    app = create_app()
    sessions: list[Any] = []

    async def recording_session(settings=Depends(deps.get_app_settings)):
        async for session in deps.get_session(settings):
            sessions.append(session)
            yield session

    open_transactions: list[bool] = []

    async def fake_create_preview(**kw: Any):
        open_transactions.extend(session.in_transaction() for session in sessions)
        raise preview_service.IncidentGone

    app.dependency_overrides[deps.get_session] = recording_session
    monkeypatch.setattr(route, "create_preview", fake_create_preview)
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    async with open_client("operator", app=app) as c:
        assert (await _preview(c, incident_id)).status_code == 404
    assert open_transactions == [False]


async def test_preview_is_503_without_llm(monkeypatch, client, builds):
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    get_settings.cache_clear()
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))
    response = await _preview(client, incident_id)
    assert response.status_code == 503 and response.headers["X-VEA-Error-Code"] == "llm_not_configured"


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
    before = _now()
    with caplog.at_level(logging.DEBUG):
        response = await _preview(client, incident_id)
    after = _now()
    assert response.status_code == 200, response.text
    data = response.json()
    [row] = await _rows()
    # 画面は端末の時計のずれを除くため、期限をサーバーの今（server_time）との差で数える（PR E2a-0）。
    server_time = datetime.fromisoformat(data["server_time"].replace("Z", "+00:00"))
    assert data["server_time"].endswith("Z") and before <= server_time <= after + timedelta(seconds=1)  # _now は秒に切り捨てる
    expires_at = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
    assert timedelta(minutes=14) < expires_at - server_time <= timedelta(minutes=15)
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
async def test_preview_of_an_incident_deleted_while_building_is_404(incident_db, enabled, client, monkeypatch):
    """読んだ後、書く前にインシデントが消えたら、外部キーの違反を 404 にする（行は残らない）。"""
    incident_id = await _incident(started_at=_now() - timedelta(hours=1))

    async def deleting(session, body, *, owner_key):
        async with db.session_scope(isolate_memory=True) as other:
            await other.execute(delete(Incident).where(Incident.id == incident_id))
        return _response(body.from_time, body.to_time)

    monkeypatch.setattr(preview_service, "build_incident_timeline_view", deleting)
    assert (await _preview(client, incident_id)).status_code == 404
    assert await _rows() == []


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
    # 絞らないときは対象で選ばない（区画は vCenter ごと）ので、対象の選択と特定できない写しは返さない。
    assert data["targets"] == [] and data["targets_dropped"] == [] and data["unidentified_copies"] == 0


async def test_all_scope_does_not_report_dropped_targets(enabled, client, builds):
    """対象が 5 つを超えても、絞らないときは対象を落とさない（落ちた対象の行も vCenter の区画で送られる）。"""
    now = _now()
    vc = uuid4()
    incident_id = await _incident(started_at=now - timedelta(hours=2))
    await _add(*[_event(incident_id, vc, f"host-{i}", at=now) for i in range(7)], _log(incident_id, vc, at=now))
    data = (await _preview(client, incident_id)).json()
    assert data["targets"] == [] and data["targets_dropped"] == [] and data["unidentified_copies"] == 0
    assert [b["entity_moid"] for b in builds] == [None]
    [row] = await _rows()
    assert row.input_summary["targets_dropped"] == 0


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


async def test_busy_aggregation_is_503_with_a_code_and_retry_after(enabled, client, monkeypatch):
    """集計の枠の取り合いの 503 は符号 ``aggregation_busy`` を付け、LLM が未設定の 503（``llm_not_configured``）と見分けられる。"""
    now = _now()
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    await _add(_event(incident_id, uuid4(), "host-1", at=now))

    @contextmanager
    def busy(*args: Any, **kwargs: Any):
        raise AggregationBusy()
        yield

    monkeypatch.setattr(timeline_view_module, "aggregation_slot", busy)
    r = await _preview(client, incident_id)
    assert r.status_code == 503
    assert r.headers.get("x-vea-error-code") == "aggregation_busy"
    assert r.headers.get("retry-after")


# --- 保存した結果、トークンの上限 ---


async def test_context_fields_in_a_section_are_not_sent(enabled, client, monkeypatch):
    """区画の応答に PR #671 の 4 欄が入っても送らない（分類は N。今のタイムラインの組み立ては 4 欄を入れない）。"""
    now = _now()
    incident_id = await _incident(started_at=now - timedelta(hours=1))

    async def fake(session, body, *, owner_key):
        return _response(body.from_time, body.to_time, **context_fields("LIVE", now))

    monkeypatch.setattr(preview_service, "build_incident_timeline_view", fake)
    data = (await _preview(client, incident_id)).json()
    assert len(data["payload"]["timelines"]) == 1
    [row] = await _rows()
    sent = json.dumps([row.payload, row.refs, row.input_summary], default=str, ensure_ascii=False)
    assert [c for c in context_canaries("LIVE") if c in sent] == []
    assert not {"impact", "top_vms", "alarm_intervals", "omitted_sections"} & set(row.payload["timelines"][0])


async def test_saved_results_are_read_and_unreadable_ones_are_counted(enabled, client, builds):
    now = _now()
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    good, bad = uuid4(), uuid4()
    # PR #671（Issue #578 の G1）が保存の結果に足す 4 欄（本物の型に合う値）。分類は N なので、入っていても送らない。
    result = json.loads(_response(now - timedelta(hours=1), now, **context_fields("CTX", now)).model_dump_json())
    assert {"impact", "top_vms", "alarm_intervals", "omitted_sections"} <= set(result)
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
    [row] = await _rows()
    sent = json.dumps([row.payload, row.refs, row.input_summary], default=str, ensure_ascii=False)
    assert [c for c in ("CANARY-NOTE", *context_canaries("CTX")) if c in sent] == []


def _set_limit(monkeypatch, tokens: int) -> None:
    assert tokens >= 512, tokens  # 設定の下限
    monkeypatch.setenv("LLM_CHAT_MAX_INPUT_TOKENS", str(tokens))
    get_settings.cache_clear()


def _tokens_without(payload: dict[str, Any], **drop: int) -> int:
    """区画（``timelines``・``saved_results``）を後ろから ``drop`` の数だけ外したときの見積もり。"""
    trimmed = dict(payload)
    for key, n in drop.items():
        trimmed[key] = trimmed[key][: len(trimmed[key]) - n]
    return preview_service.estimate_tokens(preview_service.canonical_payload_json(trimmed))


def _assert_hash_and_map(row: IncidentLlmPreview) -> None:
    """ハッシュと見積もりは切り詰めた後の送る構造から作り、対応表は送る構造に出るトークンだけ。"""
    text = preview_service.canonical_payload_json(row.payload)
    assert hashlib.sha256(text.encode()).hexdigest() == row.input_sha256
    assert preview_service.estimate_tokens(text) == row.estimated_input_tokens
    assert all(token in text for token in row.reverse_map)


@pytest.mark.parametrize("dropped", [1, 2])
async def test_sections_are_trimmed_from_the_quietest_vcenter(enabled, monkeypatch, client, dropped):
    now = _now()
    vcs = [uuid4() for _ in range(3)]
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    # 写しの数を 3・2・1 にして、区画の順（写しの多い vCenter から）を決める。
    await _add(*[_event(incident_id, vc, f"host-{i}", at=now) for i, vc in enumerate(vcs) for _ in range(3 - i)])

    async def fake(session, body, *, owner_key):
        # 区画ごとに、その区画にだけ出る名前を持たせる。
        items = [{"id": f"event:{n}", "kind": "event", "timestamp_utc": now, "level": "error", "title": "t",
                  "entity_name": f"TRIM-ONLY-{body.vcenter_id}-{n}"} for n in range(5)]
        return _response(body.from_time, body.to_time, items=items, total_items=len(items))

    monkeypatch.setattr(preview_service, "build_incident_timeline_view", fake)
    full = (await _preview(client, incident_id)).json()
    assert len(full["payload"]["timelines"]) == 3 and full["token_trimmed"] == {"timelines": 0, "saved_results": 0}
    _set_limit(monkeypatch, _tokens_without(full["payload"], timelines=dropped))
    data = (await _preview(client, incident_id)).json()
    assert data["token_trimmed"] == {"timelines": dropped, "saved_results": 0}
    [row] = await _rows()
    assert row.payload == data["payload"] and len(row.payload["timelines"]) == 3 - dropped
    _assert_hash_and_map(row)
    # 残った区画の名前は対応表に残り、外した区画にだけ出た名前は残らない。
    names = {v.rsplit("-", 1)[0] for v in row.reverse_map.values() if v.startswith("TRIM-ONLY-")}
    assert names == {f"TRIM-ONLY-{vc}" for vc in vcs[: 3 - dropped]}


async def test_saved_results_are_trimmed_from_the_oldest(enabled, monkeypatch, client, builds):
    now = _now()
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    saved = []
    for age in (2, 1):  # 古いほうを先に足す
        result = _response(now - timedelta(hours=1), now, highlights={"top_entities": [
            {"entity_name": f"SAVED-{age}-{k}", "entity_type": "HostSystem", "item_count": 1, "first_seen_utc": now}
            for k in range(10)]})
        saved.append(IncidentTimelineManualSnapshot(
            id=uuid4(), from_time=now, to_time=now, timestamp_utc=now, operator_note="", build_request_payload={},
            result_payload=json.loads(result.model_dump_json()), created_at=now - timedelta(hours=age)))
    await _add(*saved)
    await _add(*[IncidentSnapshot(incident_id=incident_id, snapshot_id=s.id, added_by="t", added_at=now) for s in saved])
    full = (await _preview(client, incident_id)).json()
    assert len(full["payload"]["saved_results"]) == 2
    _set_limit(monkeypatch, _tokens_without(full["payload"], timelines=1, saved_results=1))
    data = (await _preview(client, incident_id)).json()
    assert data["token_trimmed"] == {"timelines": 1, "saved_results": 1}
    [row] = await _rows()
    _assert_hash_and_map(row)
    assert {v.rsplit("-", 1)[0] for v in row.reverse_map.values() if v.startswith("SAVED-")} == {"SAVED-1"}


async def test_trimming_everything_still_returns_the_rest(enabled, monkeypatch, client, builds):
    _set_limit(monkeypatch, 512)
    now = _now()
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    await _add(*[_event(incident_id, uuid4(), f"host-{i}", at=now) for i in range(30)])
    data = (await _preview(client, incident_id)).json()
    assert data["payload"]["timelines"] == [] and data["estimated_input_tokens"] > 512
    [row] = await _rows()
    _assert_hash_and_map(row)


async def test_equal_counts_are_ordered_by_vcenter_and_entity_names(enabled, client, builds):
    """写しの数が同じときは、vCenter の名前、対象の名前の順に並べる（ID の順にしない）。"""
    now = _now()
    vcs = sorted((uuid4() for _ in range(4)), key=str, reverse=True)  # ID の順と名前の順を逆にする
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    rows = []
    for n, vc in enumerate(vcs):
        row = _event(incident_id, vc, f"host-{n}", at=now, name=f"esx-{9 - n}")
        row.vcenter_name = f"vc-{n}"
        rows.append(row)
    await _add(*rows)
    data = (await _preview(client, incident_id)).json()
    assert data["vcenters"] == [str(vc) for vc in vcs[:3]] and data["vcenters_dropped"] == [str(vcs[3])]
    data = (await _preview(client, incident_id, target_scope="linked")).json()
    assert [t["vcenter_id"] for t in data["targets"]] == [str(vc) for vc in vcs[:3]]

    same_vc = uuid4()
    other = await _incident(started_at=now - timedelta(hours=1))
    await _add(*[_event(other, same_vc, f"host-{n}", at=now, name=name) for n, name in enumerate(["b", "c", "a"])])
    data = (await _preview(client, other, target_scope="linked")).json()
    assert [t["entity_name"] for t in data["targets"]] == ["a", "b", "c"]


def test_target_name_comes_from_the_latest_event_by_time_then_id() -> None:
    """同じ対象の名前は、最も新しいイベント（同じ時刻なら id の大きいほう）の名前。DB の並びに依らない。"""
    now = _now()
    vc, incident_id = uuid4(), uuid4()
    events = [_event(incident_id, vc, "host-1", at=now, name=name) for name in ("old", "new", "older")]
    for row, row_id, at in zip(events, (1, 2, 3), (now, now, now - timedelta(minutes=1))):
        row.id, row.occurred_at = row_id, at
    alert = IncidentAlert(id=9, vcenter_id=vc, entity_moid="host-1", entity_name="alert",
                          occurred_at=now + timedelta(days=1))
    for order in (events, events[::-1]):
        copies = preview_service.IncidentCopies(incident=Incident(), events=order, alerts=[alert])
        [target], _, _ = preview_service.choose_targets(copies)
        assert target.entity_name == "new"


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
