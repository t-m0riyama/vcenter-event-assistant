"""LLM が生成した文の保存・一覧・1 件・削除と、チャットのタブ用のまたぐ一覧（Issue #555 の PR C2）。"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from vcenter_event_assistant.api.schemas.incident_llm_texts import IncidentLlmKind, IncidentLlmTargetScope
from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    INCIDENT_LLM_KINDS,
    INCIDENT_LLM_TARGET_SCOPES,
    Incident,
    IncidentEntry,
    IncidentLlmText,
    User,
)
from vcenter_event_assistant.services import incident_llm_texts as texts_service
from vcenter_event_assistant.services.incident_llm_texts import (
    LLM_TEXT_LIMIT_ERROR_CODE,
    MAX_LLM_TEXTS_PER_INCIDENT,
    IncidentNotFound,
    LlmTextLimitReached,
    count_llm_texts,
    save_llm_text,
)
from vcenter_event_assistant.services.page_cursor import encode_cursor
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.asyncio

ACROSS = "/api/incident-llm-texts"
CANARY_BODY = "CANARY-BODY-7f3a"
CANARY_EVIDENCE = "CANARY-EVIDENCE-7f3a"
CANARY_TITLE = "CANARY-TITLE-7f3a"
SUMMARY_KEYS = {
    "id", "incident_id", "kind", "target_scope", "period_from", "period_to", "generated_by", "generated_at",
    "input_sha256",
}
DETAIL_KEYS = SUMMARY_KEYS | {"body", "evidence", "provider", "model", "estimated_input_tokens", "output_chars"}
ACROSS_KEYS = SUMMARY_KEYS | {"incident_title", "incident_status"}


def _now() -> datetime:
    # 日付をまたいでも落ちないよう、今の時刻からの相対の値で作る。
    return datetime.now(timezone.utc).replace(microsecond=0)


async def _incident(*, title: str = CANARY_TITLE, status: str = "open") -> UUID:
    now = _now()
    incident_id = uuid4()
    async with db.session_scope() as session:
        session.add(Incident(
            id=incident_id, title=title, status=status, summary="", created_by="t", updated_by="t",
            resolved_at=now if status == "resolved" else None, created_at=now, updated_at=now,
        ))
    return incident_id


def _text(incident_id: UUID, *, generated_at: datetime | None = None, kind: str = "investigation_summary") -> IncidentLlmText:
    at = generated_at or _now()
    return IncidentLlmText(
        incident_id=incident_id, kind=kind, target_scope="all",
        body={"period_summary": [{"text": CANARY_BODY, "refs": ["E1"]}]},
        period_from=at - timedelta(hours=2), period_to=at - timedelta(hours=1),
        evidence=[{"ref": {"kind": "incident_event", "id": 1}, "label": CANARY_EVIDENCE}],
        provider="openai_compatible", model="m", input_sha256="f" * 64, input_summary={"I": 1},
        estimated_input_tokens=10, output_chars=20, generated_by="担当（op）", generated_at=at,
    )


async def _add(*rows: IncidentLlmText) -> list[int]:
    async with db.session_scope() as session:
        session.add_all(rows)
        await session.flush()
        return [row.id for row in rows]


async def _count_all() -> int:
    async with db.session_scope() as session:
        return int(await session.scalar(select(func.count()).select_from(IncidentLlmText)) or 0)


def _path(incident_id: UUID, text_id: int | None = None) -> str:
    base = f"/api/incidents/{incident_id}/llm-texts"
    return base if text_id is None else f"{base}/{text_id}"


# --- 型と表の一覧の一致 ---


async def test_schema_literals_match_the_table_constraints():
    from typing import get_args

    assert get_args(IncidentLlmKind) == INCIDENT_LLM_KINDS
    assert get_args(IncidentLlmTargetScope) == INCIDENT_LLM_TARGET_SCOPES


# --- 権限（認証なし・viewer・operator・admin × 各経路） ---


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (None, {"list": 401, "one": 401, "across": 401, "delete": 401}),
        ("viewer", {"list": 200, "one": 200, "across": 403, "delete": 403}),
        ("operator", {"list": 200, "one": 200, "across": 200, "delete": 403}),
        ("admin", {"list": 200, "one": 200, "across": 200, "delete": 204}),
    ],
)
async def test_routes_by_role(open_client, role, expected):
    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    async with open_client(role) as client:
        got = {
            "list": (await client.get(_path(incident_id))).status_code,
            "one": (await client.get(_path(incident_id, text_id))).status_code,
            "across": (await client.get(ACROSS)).status_code,
            "delete": (await client.delete(_path(incident_id, text_id))).status_code,
        }
    assert got == expected
    assert await _count_all() == (0 if role == "admin" else 1)


# --- インシデントごとの一覧と 1 件 ---


async def test_incident_list_is_newest_first_summary_only(client):
    incident_id = await _incident()
    other = await _incident()
    at = _now()
    older, same_a, same_b = await _add(
        _text(incident_id, generated_at=at - timedelta(minutes=5)),
        _text(incident_id, generated_at=at),
        _text(incident_id, generated_at=at, kind="report_draft"),
    )
    await _add(_text(other, generated_at=at + timedelta(minutes=1)))

    response = await client.get(_path(incident_id))
    assert response.status_code == 200
    items = response.json()["items"]
    # 同じ時刻の行は id の大きい順。ほかのインシデントの行は入らない。
    assert [item["id"] for item in items] == [same_b, same_a, older]
    assert all(set(item) == SUMMARY_KEYS for item in items)
    assert all(item["input_sha256"] == "f" * 64 for item in items)
    assert items[0]["kind"] == "report_draft"
    assert items[0]["generated_by"] == "担当（op）"
    assert items[0]["generated_at"] == at.isoformat().replace("+00:00", "Z")
    assert CANARY_BODY not in response.text and CANARY_EVIDENCE not in response.text


async def test_incident_list_of_incident_without_texts_is_empty(client):
    incident_id = await _incident()
    assert (await client.get(_path(incident_id))).json() == {"items": []}


async def test_incident_list_returns_at_most_the_limit_newest_first(client):
    """保存の上限を超えて行があっても（移行や手で足した行）、一覧は上限の件数の新しい分だけを返す。"""
    incident_id = await _incident()
    await _fill(incident_id, MAX_LLM_TEXTS_PER_INCIDENT + 1)
    async with db.session_scope() as session:
        oldest = await session.scalar(
            select(IncidentLlmText.id)
            .where(IncidentLlmText.incident_id == incident_id)
            .order_by(IncidentLlmText.generated_at.asc())
            .limit(1)
        )
    response = await client.get(_path(incident_id))
    assert response.status_code == 200
    ids = [item["id"] for item in response.json()["items"]]
    assert len(ids) == MAX_LLM_TEXTS_PER_INCIDENT == 200
    assert oldest not in ids


# 一覧が読む列。本文・根拠・入力の要約は、要点の一覧では DB からも読まない。入力の指紋（``input_sha256``）は
# 材料の SHA-256 で材料そのものではないので、応答が届かなかった生成の文を画面が見分けるために返す（PR E2a-0）。
SUMMARY_COLUMN_NAMES = {
    "id", "incident_id", "kind", "target_scope", "period_from", "period_to", "generated_by", "generated_at",
    "input_sha256",
}
NOT_IN_LISTS = ("body", "evidence", "input_summary", "provider", "model")


async def test_list_queries_read_only_the_summary_columns(client):
    from sqlalchemy import event

    assert {column.key for column in texts_service.SUMMARY_COLUMNS} == SUMMARY_COLUMN_NAMES
    incident_id = await _incident()
    await _add(_text(incident_id))
    statements: list[str] = []
    engines = [db.get_engine()]
    if db._isolated_memory_engine is not None:
        engines.append(db._isolated_memory_engine)

    def record(conn, cursor, statement, params, context, executemany):
        if "incident_llm_texts" in statement:
            statements.append(statement)

    for engine in engines:
        event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        assert (await client.get(_path(incident_id))).status_code == 200
        assert (await client.get(ACROSS)).status_code == 200
    finally:
        for engine in engines:
            event.remove(engine.sync_engine, "before_cursor_execute", record)
    assert len(statements) == 2
    for statement in statements:
        for column in NOT_IN_LISTS:
            assert f"incident_llm_texts.{column}" not in statement, (column, statement)


@pytest.mark.parametrize("incident", ["missing", "not-a-uuid"])
async def test_incident_list_of_missing_incident_is_404(client, incident):
    target = str(uuid4()) if incident == "missing" else incident
    response = await client.get(f"/api/incidents/{target}/llm-texts")
    assert response.status_code == 404


async def test_get_one_returns_body_and_evidence(viewer_client):
    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    response = await viewer_client.get(_path(incident_id, text_id))
    assert response.status_code == 200
    item = response.json()
    assert set(item) == DETAIL_KEYS
    assert item["body"] == {"period_summary": [{"text": CANARY_BODY, "refs": ["E1"]}]}
    assert item["evidence"] == [{"ref": {"kind": "incident_event", "id": 1}, "label": CANARY_EVIDENCE}]
    assert item["incident_id"] == str(incident_id)
    assert (item["provider"], item["model"], item["estimated_input_tokens"], item["output_chars"]) == (
        "openai_compatible", "m", 10, 20,
    )
    assert item["input_sha256"] == "f" * 64


async def test_get_one_rejects_other_incident_missing_and_out_of_range_ids(client):
    incident_id = await _incident()
    other = await _incident()
    [text_id] = await _add(_text(other))
    for path in (
        _path(incident_id, text_id),  # 別のインシデントの文
        _path(incident_id, text_id + 1000),
        _path(incident_id, 2**31),
        _path(incident_id, 2**63),
        _path(uuid4(), text_id),
        f"/api/incidents/not-a-uuid/llm-texts/{text_id}",
    ):
        response = await client.get(path)
        assert response.status_code == 404, path
        assert CANARY_BODY not in response.text


# --- 削除と監査 ---


async def test_delete_removes_row_and_audits_without_body(client, caplog):
    incident_id = await _incident()
    [text_id, kept_id] = await _add(_text(incident_id), _text(incident_id))
    async with db.session_scope() as session:
        before = await session.get(Incident, incident_id)
        assert before is not None
        revision, updated_at = before.revision, before.updated_at

    with caplog.at_level(logging.INFO, logger="vcenter_event_assistant.audit"):
        response = await client.delete(_path(incident_id, text_id))
    assert response.status_code == 204
    records = [r.getMessage() for r in caplog.records if r.name == "vcenter_event_assistant.audit"]
    assert len(records) == 1
    [message] = records
    assert "event=incident.llm_text.delete" in message
    assert f"incident_id={incident_id}" in message
    assert f"text_id={text_id}" in message
    assert "kind=investigation_summary" in message
    assert "username=test-admin" in message
    for secret in (CANARY_BODY, CANARY_EVIDENCE, CANARY_TITLE, "担当", "f" * 64):
        assert secret not in message

    assert [item["id"] for item in (await client.get(_path(incident_id))).json()["items"]] == [kept_id]
    # 削除は生成と同じく、インシデントの updated_at と revision を変えない。
    async with db.session_scope() as session:
        after = await session.get(Incident, incident_id)
        assert after is not None
        assert (after.revision, after.updated_at) == (revision, updated_at)


async def test_delete_of_missing_or_other_incident_text_is_404_without_audit(client, caplog):
    incident_id = await _incident()
    other = await _incident()
    [text_id] = await _add(_text(other))
    with caplog.at_level(logging.INFO, logger="vcenter_event_assistant.audit"):
        for path in (
            _path(incident_id, text_id),
            _path(incident_id, text_id + 1000),
            _path(incident_id, 2**63),
            _path(uuid4(), text_id),
        ):
            assert (await client.delete(path)).status_code == 404, path
    assert not [r for r in caplog.records if r.name == "vcenter_event_assistant.audit"]
    assert await _count_all() == 1


async def test_delete_whose_commit_fails_keeps_the_row_and_writes_no_audit(client, caplog, monkeypatch):
    """削除の経路の確定だけを失敗させる。確定してから監査を残す順なので、行は残り監査は出ない。"""
    from sqlalchemy.ext.asyncio import AsyncSession

    from vcenter_event_assistant.api.routes import incident_llm_texts as route

    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    real_delete, real_commit = route.delete_incident_llm_text, AsyncSession.commit

    async def marked_delete(session, incident_id, text_id):
        session.info["llm_text_delete"] = True
        return await real_delete(session, incident_id, text_id)

    async def commit(self):
        if self.info.get("llm_text_delete"):
            raise RuntimeError("commit failed on the delete route")
        return await real_commit(self)

    monkeypatch.setattr(route, "delete_incident_llm_text", marked_delete)
    monkeypatch.setattr(AsyncSession, "commit", commit)
    with caplog.at_level(logging.INFO, logger="vcenter_event_assistant.audit"):
        with pytest.raises(RuntimeError, match="commit failed"):
            # ASGITransport はアプリの例外をそのまま上げる（実際の応答は 500）。
            await client.delete(_path(incident_id, text_id))
    monkeypatch.setattr(AsyncSession, "commit", real_commit)
    assert await _count_all() == 1
    assert not [r for r in caplog.records if r.name.endswith("audit") and "llm_text.delete" in r.getMessage()]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_deleting_the_incident_deletes_its_texts(incident_db, client):
    incident_id = await _incident()
    other = await _incident()
    await _add(_text(incident_id), _text(incident_id), _text(other))
    assert (await client.delete(f"/api/incidents/{incident_id}")).status_code == 204
    assert await _count_all() == 1
    assert (await client.get(_path(incident_id))).status_code == 404


# --- チャットのタブ用のまたぐ一覧 ---


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_across_list_pages_newest_first_with_incident_title_and_status(incident_db, operator_client):
    first = await _incident(title="件名 1", status="resolved")
    second = await _incident(title="件名 2")
    at = _now()
    ids = await _add(
        _text(first, generated_at=at - timedelta(minutes=3)),
        _text(second, generated_at=at - timedelta(minutes=2)),
        _text(first, generated_at=at - timedelta(minutes=2)),
        _text(second, generated_at=at - timedelta(minutes=2)),
        _text(first, generated_at=at),
    )
    expected = [ids[4], ids[3], ids[2], ids[1], ids[0]]

    seen: list[int] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, str | int] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        response = await operator_client.get(ACROSS, params=params)
        assert response.status_code == 200
        page = response.json()
        assert set(page) == {"items", "next_cursor"}
        assert all(set(item) == ACROSS_KEYS for item in page["items"])
        assert CANARY_BODY not in response.text and CANARY_EVIDENCE not in response.text
        seen += [item["id"] for item in page["items"]]
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == expected
    assert pages == 3

    head = (await operator_client.get(ACROSS)).json()["items"][0]
    assert (head["incident_id"], head["incident_title"], head["incident_status"]) == (str(first), "件名 1", "resolved")


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_across_list_cursor_survives_rows_added_and_removed_while_paging(incident_db, operator_client):
    incident_id = await _incident()
    at = _now()
    ids = await _add(*[_text(incident_id, generated_at=at - timedelta(minutes=i)) for i in range(5)])

    first = (await operator_client.get(ACROSS, params={"limit": 2})).json()
    assert [item["id"] for item in first["items"]] == ids[:2]
    # 送っている間に、新しい行が足され、次のページの先頭の行が消える。
    [added] = await _add(_text(incident_id, generated_at=at + timedelta(minutes=1)))
    async with db.session_scope() as session:
        await session.delete(await session.get(IncidentLlmText, ids[2]))

    rest: list[int] = []
    cursor = first["next_cursor"]
    while cursor is not None:
        page = (await operator_client.get(ACROSS, params={"limit": 2, "cursor": cursor})).json()
        rest += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
    # 足した行は先頭より新しいので、続きのページには出ない。消した行は飛ばし、重複も抜けも無い。
    assert rest == ids[3:]
    assert added not in rest


async def test_across_list_with_no_rows(operator_client):
    assert (await operator_client.get(ACROSS)).json() == {"items": [], "next_cursor": None}


def _raw_cursor(value: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode()


@pytest.mark.parametrize(
    "cursor",
    [
        "%%%",
        "bm90IGpzb24",  # base64 だが JSON でない
        _raw_cursor({"at": "x"}),
        _raw_cursor(["2026-01-01T00:00:00+00:00"]),
        _raw_cursor([1, 2]),
        _raw_cursor(["2026-01-01T00:00:00+00:00", True]),
        _raw_cursor(["2026-01-01T00:00:00+00:00", 0]),
        _raw_cursor(["2026-01-01T00:00:00+00:00", 2**31]),
        _raw_cursor(["2026-01-01T00:00:00+00:00", "1"]),
        _raw_cursor(["not a time", 1]),
        _raw_cursor(["0001-01-01T00:00:00+01:00", 1]),  # UTC に直すと範囲を外れる
        "A" * 600,
    ],
)
async def test_across_list_rejects_broken_cursor_with_422(operator_client, cursor):
    response = await operator_client.get(ACROSS, params={"cursor": cursor})
    assert response.status_code == 422


async def test_across_list_cursor_without_offset_is_read_as_utc(operator_client):
    incident_id = await _incident()
    at = _now()
    newer, older = await _add(
        _text(incident_id, generated_at=at), _text(incident_id, generated_at=at - timedelta(minutes=1)),
    )
    naive = encode_cursor([at.replace(tzinfo=None).isoformat(), newer])
    tokyo = encode_cursor([at.astimezone(timezone(timedelta(hours=9))).isoformat(), newer])
    for cursor in (naive, tokyo):
        page = (await operator_client.get(ACROSS, params={"cursor": cursor})).json()
        assert [item["id"] for item in page["items"]] == [older]


@pytest.mark.parametrize("limit", [0, 101, -1])
async def test_across_list_rejects_out_of_range_limit(operator_client, limit):
    assert (await operator_client.get(ACROSS, params={"limit": limit})).status_code == 422


# --- 保存の関数（生成の処理だけが呼ぶ。公開の POST は PR D2） ---


async def _fill(incident_id: UUID, count: int) -> None:
    at = _now()
    await _add(*[_text(incident_id, generated_at=at - timedelta(seconds=i + 1)) for i in range(count)])


@pytest.mark.parametrize(("existing", "saved"), [(0, True), (199, True), (200, False), (201, False)])
async def test_save_respects_the_limit_per_incident(existing, saved):
    assert MAX_LLM_TEXTS_PER_INCIDENT == 200
    incident_id = await _incident()
    other = await _incident()
    await _fill(incident_id, existing)
    await _fill(other, 200)  # ほかのインシデントの行は数えない

    async with db.session_scope(isolate_memory=True) as session:
        if saved:
            row = await save_llm_text(session, _text(incident_id))
            assert row.id is not None
        else:
            with pytest.raises(LlmTextLimitReached) as caught:
                await save_llm_text(session, _text(incident_id))
            assert caught.value.code == LLM_TEXT_LIMIT_ERROR_CODE == "incident_llm_text_limit"
    async with db.session_scope() as session:
        assert await count_llm_texts(session, incident_id) == existing + (1 if saved else 0)


async def test_save_to_missing_incident_raises_and_saves_nothing():
    async with db.session_scope(isolate_memory=True) as session:
        with pytest.raises(IncidentNotFound):
            await save_llm_text(session, _text(uuid4()))
    assert await _count_all() == 0


async def test_save_does_not_change_incident_revision_or_updated_at():
    incident_id = await _incident()
    async with db.session_scope() as session:
        before = await session.get(Incident, incident_id)
        assert before is not None
        revision, updated_at = before.revision, before.updated_at
    async with db.session_scope(isolate_memory=True) as session:
        await save_llm_text(session, _text(incident_id))
    async with db.session_scope() as session:
        after = await session.get(Incident, incident_id)
        assert after is not None
        assert (after.revision, after.updated_at) == (revision, updated_at)


async def test_save_locks_the_incident_before_counting(monkeypatch):
    """数える前にインシデントの行をロックする（並行の保存を直列にするため）。"""
    calls: list[str] = []
    real_lock, real_count = texts_service.lock_incident, texts_service.count_llm_texts

    async def lock(session, incident_id, **kwargs):
        calls.append("lock")
        return await real_lock(session, incident_id, **kwargs)

    async def count(session, incident_id):
        calls.append("count")
        return await real_count(session, incident_id)

    monkeypatch.setattr(texts_service, "lock_incident", lock)
    monkeypatch.setattr(texts_service, "count_llm_texts", count)
    incident_id = await _incident()
    async with db.session_scope(isolate_memory=True) as session:
        await save_llm_text(session, _text(incident_id))
    assert calls == ["lock", "count"]


def _exception_texts(exc: BaseException) -> str:
    """例外と、連鎖した例外（``__cause__``・``__context__``）の ``str`` と ``repr`` をつなぐ。"""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    parts: list[str] = []
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        parts += [str(current), repr(current)]
        pending += [e for e in (current.__cause__, current.__context__) if e is not None]
    return "\n".join(parts)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_save_failure_message_hides_body_evidence_and_fingerprint(incident_db):
    """DB が保存を拒んだとき（ここでは種類の検査制約）、例外の文に本文・根拠・入力の指紋を出さない（計画書 9.4）。"""
    from sqlalchemy.exc import IntegrityError

    incident_id = await _incident()
    with pytest.raises(IntegrityError) as caught:
        async with db.session_scope(isolate_memory=True) as session:
            await save_llm_text(session, _text(incident_id, kind="bogus_kind"))
    message = _exception_texts(caught.value)
    assert "ck_incident_llm_texts_kind" in message  # 何が起きたか（制約の名前）は読める
    for canary in (CANARY_BODY, CANARY_EVIDENCE, "f" * 64, "担当（op）"):
        assert canary not in message
    assert await _count_all() == 0


async def test_save_failure_hides_the_failing_row_postgres_puts_in_detail(monkeypatch):
    """PostgreSQL（asyncpg）は検査制約の違反の文に ``DETAIL: Failing row contains (...)`` で行の値を入れ、
    SQLAlchemy はそれを自分の文に写して、元の例外を ``__cause__`` に残す。``hide_parameters`` だけでは隠れない。
    手元では PostgreSQL を流さないので、その形の例外を ``flush`` から送って確かめる。"""
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import AsyncSession

    class CheckViolationError(Exception):  # asyncpg の例外の形（文に DETAIL、属性に制約の名前）
        constraint_name = "ck_incident_llm_texts_kind"

    async def failing_flush(self, objects=None):
        driver = CheckViolationError(f"violates check constraint\nDETAIL:  Failing row contains ({CANARY_BODY}).")
        adapted = Exception(f"<class 'asyncpg.exceptions.CheckViolationError'>: {driver}")
        adapted.__cause__ = driver
        raise IntegrityError("INSERT INTO incident_llm_texts ...", {"body": CANARY_EVIDENCE}, adapted)

    incident_id = await _incident()
    monkeypatch.setattr(AsyncSession, "flush", failing_flush)
    with pytest.raises(IntegrityError) as caught:
        async with db.session_scope(isolate_memory=True) as session:
            await save_llm_text(session, _text(incident_id))
    message = _exception_texts(caught.value)
    assert "ck_incident_llm_texts_kind" in message
    assert CANARY_BODY not in message and CANARY_EVIDENCE not in message


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_concurrent_saves_do_not_exceed_the_limit(incident_db, monkeypatch):
    incident_id = await _incident()
    await _fill(incident_id, MAX_LLM_TEXTS_PER_INCIDENT - 1)
    real_count = texts_service.count_llm_texts
    counted = 0

    async def count_then_wait_for_the_other(session, target):
        # 数え終えたら、もう片方が数え終えるまで（ロックで待たされていれば時間切れまで）書くのを待つ。
        # ロックが無いと、2 つとも 199 件と数えてから書き、上限を超える（か SQLite では書き込みがぶつかる）。
        nonlocal counted
        result = await real_count(session, target)
        counted += 1
        for _ in range(30):
            if counted >= 2:
                break
            await asyncio.sleep(0.01)
        return result

    monkeypatch.setattr(texts_service, "count_llm_texts", count_then_wait_for_the_other)

    async def save() -> str:
        try:
            async with db.session_scope(isolate_memory=True) as session:
                await save_llm_text(session, _text(incident_id))
        except LlmTextLimitReached:
            return "limit"
        return "saved"

    results = await asyncio.gather(save(), save())
    assert sorted(results) == ["limit", "saved"]
    async with db.session_scope() as session:
        assert await count_llm_texts(session, incident_id) == MAX_LLM_TEXTS_PER_INCIDENT


# --- 経過への写し（PR F1。計画書 5.5・9.5.1） ---

CANARY_COPY = "CANARY-COPY-7f3a"


def _entries_path(incident_id: UUID) -> str:
    return f"/api/incidents/{incident_id}/entries"


def _audits(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "vcenter_event_assistant.audit"]


async def _user_id(username: str) -> object:
    async with db.session_scope() as session:
        found = await session.scalar(select(User.id).where(User.username == username))
    assert found is not None
    return found


async def _entries(incident_id: UUID) -> list[IncidentEntry]:
    async with db.session_scope() as session:
        return list(await session.scalars(
            select(IncidentEntry).where(IncidentEntry.incident_id == incident_id).order_by(IncidentEntry.id)
        ))


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_copy_to_entries_is_marked_by_the_server(incident_db, operator_client, caplog):
    """写しは編集後の本文のまま ``kind="llm"`` で保存し、確定の後に本文なしの監査を残す。"""
    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    path = _entries_path(incident_id)
    body = f"  {CANARY_COPY}\n2 行目  "
    with caplog.at_level(logging.INFO, logger="vcenter_event_assistant.audit"):
        copied = await operator_client.post(path, json={"body": body, "llm_text_id": text_id})
        first_audits = _audits(caplog)
        # 省いても null でも、今までどおりのメモ。監査は残さない。
        note = await operator_client.post(path, json={"body": "メモ"})
        null = await operator_client.post(path, json={"body": "メモ", "llm_text_id": None})
        assert _audits(caplog) == first_audits
        # 同じ文をもう一度写せる（区画ごとに写すので、1 つの文から何行でも作れる）。
        again = await operator_client.post(path, json={"body": body, "llm_text_id": text_id})
    detail = (await operator_client.get(f"/api/incidents/{incident_id}")).json()
    assert [r.status_code for r in (copied, note, null, again)] == [201] * 4
    assert [r.json()["kind"] for r in (copied, note, null, again)] == ["llm", "note", "note", "llm"]
    entry = copied.json()
    assert set(entry) == {"id", "incident_id", "kind", "body", "author", "created_at", "deleted_by", "deleted_at"}
    assert (entry["body"], entry["author"], entry["deleted_at"]) == (body, "test-operator", None)
    assert detail["entries"][0] == entry
    assert (detail["updated_at"], detail["updated_by"]) == (again.json()["created_at"], "test-operator")

    [message] = first_audits
    for part in (
        "event=incident.llm_text.copy", "username=test-operator", f"incident_id={incident_id}",
        f"text_id={text_id}", f"entry_id={entry['id']}", "kind=investigation_summary", "ip=127.0.0.1",
        f"user_id={await _user_id('test-operator')}",
    ):
        # 項目の名前ごと照らす（ほかの項目の一部に当たらないように、空白で区切る）。
        assert part in message.split(" ")
    for secret in (CANARY_COPY, CANARY_BODY, CANARY_EVIDENCE, CANARY_TITLE):
        assert secret not in message


@pytest.mark.parametrize(("role", "expected"), [(None, 401), ("viewer", 403), ("operator", 201), ("admin", 201)])
async def test_copy_to_entries_by_role(open_client, role, expected):
    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    async with open_client(role) as client:
        response = await client.post(_entries_path(incident_id), json={"body": "写し", "llm_text_id": text_id})
    assert response.status_code == expected
    assert len(await _entries(incident_id)) == (1 if expected == 201 else 0)


async def test_saved_texts_are_readable_and_copyable_while_the_feature_is_off(monkeypatch, client):
    """機能を無効にしても、保存済みの文は読めて、写せて、消せる（計画書 7.1・5.5。既定は有効）。"""
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "false")
    get_settings.cache_clear()
    assert (await client.get("/api/config")).json()["incident_llm_summary_enabled"] is False
    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    for path in (_path(incident_id), ACROSS):
        assert [item["id"] for item in (await client.get(path)).json()["items"]] == [text_id]
    assert (await client.get(_path(incident_id, text_id))).json()["body"]
    copied = await client.post(_entries_path(incident_id), json={"body": "写し", "llm_text_id": text_id})
    assert (copied.status_code, copied.json()["kind"]) == (201, "llm")
    assert (await client.delete(_path(incident_id, text_id))).status_code == 204


async def test_copy_body_keeps_the_note_length_limit(client):
    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    for length, expected in ((4000, 201), (4001, 422)):
        response = await client.post(
            _entries_path(incident_id), json={"body": "あ" * length, "llm_text_id": text_id},
        )
        assert response.status_code == expected, length
    # 本文の形は、文の有無より先に確かめる。
    blank = await client.post(_entries_path(incident_id), json={"body": " \n", "llm_text_id": text_id + 1000})
    assert blank.status_code == 422
    # 自動では切らない。
    assert [len(entry.body) for entry in await _entries(incident_id)] == [4000]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_copy_of_other_incident_missing_or_deleted_text_is_404(incident_db, client, caplog):
    incident_id, other = await _incident(), await _incident()
    [others_text, deleted] = await _add(_text(other), _text(incident_id))
    assert (await client.delete(_path(incident_id, deleted))).status_code == 204
    before = (await client.get(f"/api/incidents/{incident_id}")).json()
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="vcenter_event_assistant.audit"):
        for text_id in (others_text, deleted, others_text + 1000, 0, -1, 2**31, 2**63):
            response = await client.post(
                _entries_path(incident_id), json={"body": CANARY_COPY, "llm_text_id": text_id},
            )
            assert response.status_code == 404, text_id
            assert response.json()["detail"] == "生成した文が見つかりません"
            assert response.headers["X-VEA-Error-Code"] == "incident_llm_text_not_found"
        # インシデントが無いときの 404 には、この符号を付けない（本文の形より先に確かめる）。
        missing = await client.post(_entries_path(uuid4()), json={"body": "", "llm_text_id": others_text})
        assert missing.status_code == 404 and "X-VEA-Error-Code" not in missing.headers
        assert (await client.get(f"/api/incidents/{incident_id}")).json() == before
        assert _audits(caplog) == []
        # 監査の記録を捕まえられていること（空振りでないこと）。
        kept = await client.post(_entries_path(other), json={"body": "写し", "llm_text_id": others_text})
        assert kept.status_code == 201 and len(_audits(caplog)) == 1


async def test_notes_and_copies_share_one_limit(client):
    from vcenter_event_assistant.services.incidents import MAX_NOTES

    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    async with db.session_scope() as session:
        session.add_all([
            # 自動の記録（change）は数えない。
            IncidentEntry(incident_id=incident_id, kind=kind, body="x", author="t", created_at=_now())
            for kind in ["note"] * 600 + ["llm"] * (MAX_NOTES - 601) + ["change"] * 5
        ])
    path = _entries_path(incident_id)
    assert (await client.post(path, json={"body": "最後の 1 件", "llm_text_id": text_id})).status_code == 201
    # 上限に達していても、文が無いことを先に返す。
    missing = await client.post(path, json={"body": "超過", "llm_text_id": text_id + 1000})
    assert (missing.status_code, missing.headers["X-VEA-Error-Code"]) == (404, "incident_llm_text_not_found")
    for extra in ({}, {"llm_text_id": text_id}):
        response = await client.post(path, json={"body": "超過", **extra})
        assert response.status_code == 409
        assert response.headers["X-VEA-Error-Code"] == "incident_entry_limit"
    assert len(await _entries(incident_id)) == MAX_NOTES + 5


async def test_copy_remains_after_the_text_is_deleted_and_follows_the_incident(client):
    """元の文を消しても写しは残る。写しは admin が本文を消せ、インシデントの削除で一緒に消える。"""
    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    path = _entries_path(incident_id)
    kept = (await client.post(path, json={"body": CANARY_COPY, "llm_text_id": text_id})).json()
    erased = (await client.post(path, json={"body": CANARY_COPY, "llm_text_id": text_id})).json()
    assert (await client.delete(_path(incident_id, text_id))).status_code == 204
    assert (await client.delete(f"{path}/{erased['id']}")).status_code == 204
    entries = (await client.get(f"/api/incidents/{incident_id}")).json()["entries"]
    assert entries[0] == kept
    assert (entries[1]["kind"], entries[1]["body"], entries[1]["deleted_by"]) == ("llm", "", "test-admin")
    assert (await client.delete(f"/api/incidents/{incident_id}")).status_code == 204
    assert await _entries(incident_id) == []


async def test_copy_is_purged_with_the_incident_retention(client):
    from vcenter_event_assistant.services.ingestion import purge_old_incidents
    from vcenter_event_assistant.settings import Settings

    incident_id = await _incident(status="resolved")
    [text_id] = await _add(_text(incident_id))
    assert (await client.post(
        _entries_path(incident_id), json={"body": "写し", "llm_text_id": text_id},
    )).status_code == 201
    async with db.session_scope() as session:
        incident = await session.get(Incident, incident_id)
        assert incident is not None
        incident.resolved_at = _now() - timedelta(days=91)
    async with db.session_scope() as session:
        await purge_old_incidents(session, settings=Settings(incident_retention_days=90))
    assert await _entries(incident_id) == [] and await _count_all() == 0


async def test_copy_whose_commit_fails_leaves_no_entry_and_no_audit(client, caplog, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    from vcenter_event_assistant.api.routes import incidents as route

    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    real_mark, real_commit = route.mark_incident_updated, AsyncSession.commit

    async def mark(session, *args):
        session.info["entry_copy"] = True
        await real_mark(session, *args)

    async def commit(self):
        if self.info.get("entry_copy"):
            raise RuntimeError("commit failed on the copy")
        return await real_commit(self)

    monkeypatch.setattr(route, "mark_incident_updated", mark)
    monkeypatch.setattr(AsyncSession, "commit", commit)
    with caplog.at_level(logging.INFO, logger="vcenter_event_assistant.audit"):
        with pytest.raises(RuntimeError, match="commit failed"):
            await client.post(_entries_path(incident_id), json={"body": "写し", "llm_text_id": text_id})
    monkeypatch.undo()
    assert _audits(caplog) == [] and await _entries(incident_id) == []


@pytest.mark.parametrize("value", [True, False, "1", 1.0, 1.5, [1]])
async def test_copy_text_id_must_be_an_integer(client, value):
    """``true``・``"1"``・``1.0`` を、ID が 1 の文と読まない。"""
    incident_id = await _incident()
    assert await _add(_text(incident_id)) == [1]
    response = await client.post(_entries_path(incident_id), json={"body": "写し", "llm_text_id": value})
    assert response.status_code == 422
    assert await _entries(incident_id) == []


@pytest.mark.parametrize("kind", ["llm", "note"])
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_entry_write_failure_hides_the_body(incident_db, client, caplog, kind):
    """DB が経過の行を拒んだとき、本文（写しには元に戻した名前が入る）を、例外の文にもログにも出さない。

    例外はそのまま上がり、サーバーが 500 と例外の全文（連鎖を含む）をログに出す。保存の関数 ``save_llm_text`` と
    同じく、型の名前だけにする。
    """
    import traceback

    from sqlalchemy import text as sql
    from sqlalchemy.exc import DBAPIError

    incident_id = await _incident()
    [text_id] = await _add(_text(incident_id))
    body = f"{CANARY_COPY} esx-secret.example"
    async with db.session_scope() as session:
        if session.get_bind().dialect.name == "postgresql":
            body += "\u0000"  # PostgreSQL の文字列に入れられない
        else:
            await session.execute(sql(
                "CREATE TRIGGER refuse_entries BEFORE INSERT ON incident_entries "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            ))
    payload = {"body": body} | ({"llm_text_id": text_id} if kind == "llm" else {})
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(DBAPIError) as caught:
            await client.post(_entries_path(incident_id), json=payload)
    shown = _exception_texts(caught.value) + "".join(traceback.format_exception(caught.value)) + caplog.text
    assert CANARY_COPY not in shown and "esx-secret" not in shown
    assert _audits(caplog) == [] and await _entries(incident_id) == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_concurrent_copies_do_not_exceed_the_limit(incident_db, open_client, monkeypatch, tmp_path, request):
    """999 件から同時に 6 本送っても、1 本だけ入る（インシデントの行のロック）。SQLite はファイルの DB で確かめる。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from vcenter_event_assistant.api.routes import incidents as route
    from vcenter_event_assistant.db.base import Base
    from vcenter_event_assistant.services.incidents import MAX_NOTES

    engine = None
    if request.node.callspec.params["incident_db"] == "sqlite":
        engine = db._sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'copies.db'}")
        monkeypatch.setattr(db, "_session_factory", async_sessionmaker(engine, expire_on_commit=False))
        monkeypatch.setattr(db, "_isolated_memory_engine", None)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    real_mark = route.mark_incident_updated

    async def mark_slowly(*args):
        # 数えてから確定するまでを延ばす。ロックが無いと、待つ間にほかの要求も 999 件と数える。
        await asyncio.sleep(0.05)
        await real_mark(*args)

    try:
        incident_id = await _incident()
        [text_id] = await _add(_text(incident_id))
        async with db.session_scope() as session:
            session.add_all([
                IncidentEntry(incident_id=incident_id, kind="llm", body="x", author="t", created_at=_now())
                for _ in range(MAX_NOTES - 1)
            ])
        monkeypatch.setattr(route, "mark_incident_updated", mark_slowly)
        async with open_client("operator") as client:
            responses = await asyncio.gather(*[
                client.post(_entries_path(incident_id), json={"body": "写し", "llm_text_id": text_id})
                for _ in range(6)
            ])
        assert sorted(r.status_code for r in responses) == [201] + [409] * 5
        assert len(await _entries(incident_id)) == MAX_NOTES
    finally:
        if engine is not None:
            await engine.dispose()


@pytest.mark.parametrize("operation", ["create", "patch", "change"])
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_summary_write_failure_hides_the_values(incident_db, client, caplog, operation):
    """DB が要約欄の保存（PATCH）か作成を拒んだとき、要約と件名を例外の文にもログにも出さない。

    要約欄には、LLM の文の写し（元に戻した名前が入る）を利用者が保存する（計画書 5.5）。``change`` は、変えた項目の
    値を書く経過の行が拒まれた場合。
    """
    import traceback

    from sqlalchemy import text as sql
    from sqlalchemy.exc import DBAPIError

    incident_id = await _incident()
    revision = (await client.get(f"/api/incidents/{incident_id}")).json()["revision"]
    summary, title = f"{CANARY_COPY} esx-secret.example", "件名 vm-secret.example"
    # ロックの更新文（revision だけを書く）は通し、値の書き込みだけを拒む。
    refused = {"create": "INSERT ON incidents", "patch": "UPDATE OF summary ON incidents",
               "change": "INSERT ON incident_entries"}[operation]
    async with db.session_scope() as session:
        if session.get_bind().dialect.name == "postgresql":
            summary += "\u0000"  # PostgreSQL の文字列に入れられない（3 つとも incidents への書き込みが落ちる）
        else:
            await session.execute(sql(f"CREATE TRIGGER refuse_write BEFORE {refused} BEGIN SELECT RAISE(ABORT, 'refused'); END"))
    payload = {"title": title, "summary": summary}
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(DBAPIError) as caught:
            if operation == "create":
                await client.post("/api/incidents", json=payload)
            else:
                await client.patch(f"/api/incidents/{incident_id}", json={**payload, "revision": revision})
    shown = _exception_texts(caught.value) + "".join(traceback.format_exception(caught.value)) + caplog.text
    assert CANARY_COPY not in shown and "esx-secret" not in shown and "vm-secret" not in shown
