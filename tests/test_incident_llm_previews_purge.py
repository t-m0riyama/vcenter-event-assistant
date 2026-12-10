"""LLM の文とプレビューの一時保存の表、期限切れの一時保存の削除（Issue #555 の PR C1）。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, StatementError

from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import Incident, IncidentLlmPreview, IncidentLlmText
from vcenter_event_assistant.jobs import scheduler as scheduler_module
from vcenter_event_assistant.jobs.scheduler import new_scheduler, purge_llm_previews, shutdown_scheduler
from vcenter_event_assistant.services.incident_llm_previews import (
    PREVIEW_PURGE_INTERVAL_SECONDS,
    PREVIEW_TTL,
    purge_expired_llm_previews,
    purge_expired_llm_previews_committed,
)
from vcenter_event_assistant.settings import Settings, get_settings

pytestmark = pytest.mark.asyncio


def _now() -> datetime:
    # 日付をまたいでも落ちないよう、今の時刻からの相対の値で作る。
    return datetime.now(timezone.utc).replace(microsecond=0)


async def _incident(*, resolved_at: datetime | None = None) -> UUID:
    now = _now()
    incident_id = uuid4()
    async with db.session_scope() as session:
        session.add(Incident(
            id=incident_id, title="LLM", status="resolved" if resolved_at else "open", summary="",
            resolved_at=resolved_at, created_by="t", updated_by="t", created_at=now, updated_at=now,
        ))
    return incident_id


def _preview(incident_id: UUID, *, expires_at: datetime, owner_key: str = "user:1") -> IncidentLlmPreview:
    return IncidentLlmPreview(
        id=uuid4(), incident_id=incident_id, owner_key=owner_key, kind="investigation_summary",
        target_scope="all", period_from=expires_at - timedelta(hours=2), period_to=expires_at - timedelta(hours=1),
        payload={"events": []}, reverse_map={"H1": "esx01.example.local"}, refs={"E1": {"kind": "incident_event"}},
        input_sha256="0" * 64, input_summary={"I": 1}, estimated_input_tokens=10,
        created_at=expires_at - PREVIEW_TTL, expires_at=expires_at,
    )


def _text(incident_id: UUID, *, generated_at: datetime) -> IncidentLlmText:
    return IncidentLlmText(
        incident_id=incident_id, kind="investigation_summary", target_scope="all",
        body={"happened": ["文"]}, period_from=generated_at - timedelta(hours=1), period_to=generated_at,
        evidence=[], provider="openai_compatible", model="m", input_sha256="0" * 64, input_summary={},
        estimated_input_tokens=10, output_chars=1, generated_by="local:admin", generated_at=generated_at,
    )


async def _add(*rows) -> None:
    async with db.session_scope() as session:
        session.add_all(rows)


async def _count(model) -> int:
    async with db.session_scope() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def _preview_ids() -> set[UUID]:
    async with db.session_scope() as session:
        return set(await session.scalars(select(IncidentLlmPreview.id)))


async def test_purge_removes_rows_at_or_past_expiry_and_keeps_later_ones() -> None:
    now = _now()
    incident_id = await _incident()
    past, at, later = (
        _preview(incident_id, expires_at=now - timedelta(seconds=1), owner_key="a"),
        _preview(incident_id, expires_at=now, owner_key="b"),
        _preview(incident_id, expires_at=now + timedelta(seconds=1), owner_key="c"),
    )
    await _add(past, at, later)

    async with db.session_scope() as session:
        assert await purge_expired_llm_previews(session, now=now) == 2
    assert await _preview_ids() == {later.id}


async def test_purge_compares_in_utc_whatever_the_offset_of_now() -> None:
    """SQLite は時刻を tz の無い文字列で比べる。UTC 以外の now でも時差でずれない。"""
    now = _now()
    incident_id = await _incident()
    kept = _preview(incident_id, expires_at=now + timedelta(minutes=1))
    await _add(kept)
    tokyo = now.astimezone(timezone(timedelta(hours=9)))
    async with db.session_scope() as session:
        assert await purge_expired_llm_previews(session, now=tokyo) == 0
    assert await _preview_ids() == {kept.id}


async def test_purge_without_rows_returns_zero() -> None:
    async with db.session_scope() as session:
        assert await purge_expired_llm_previews(session, now=_now()) == 0


async def test_purge_removes_many_rows_for_every_owner() -> None:
    now = _now()
    incidents = [await _incident() for _ in range(5)]
    expired = [
        _preview(incident_id, expires_at=now - timedelta(seconds=i + 1), owner_key=f"user:{i}")
        for incident_id in incidents for i in range(100)
    ]
    fresh = _preview(incidents[0], expires_at=now + PREVIEW_TTL, owner_key="user:fresh")
    await _add(*expired, fresh)

    assert await purge_expired_llm_previews_committed(now=now) == 500
    assert await _preview_ids() == {fresh.id}


async def test_committed_purge_survives_a_later_failure() -> None:
    """要求のたびの削除は自分の接続でコミットし、後の書き込みのセッションが失敗しても残る（計画書 4.2 の 2）。

    書き込みのセッションは、インシデントの書き込みと同じく ``isolate_memory=True`` で別の接続を借りる。
    テストの DB（接続 1 本の :memory:）でも、2 つのセッションの分離を確かめられる。
    """
    now = _now()
    incident_id = await _incident()
    await _add(_preview(incident_id, expires_at=now - timedelta(minutes=1)))

    with pytest.raises(RuntimeError):
        async with db.session_scope(isolate_memory=True) as write:
            # 前提: 呼び出し元のセッションで書き込みを始める前に呼ぶ。
            assert await purge_expired_llm_previews_committed(now=now) == 1
            await write.execute(update(Incident).where(Incident.id == incident_id).values(title="巻き戻る"))
            raise RuntimeError("後の手順の失敗")
    assert await _count(IncidentLlmPreview) == 0
    async with db.session_scope() as session:
        assert await session.scalar(select(Incident.title).where(Incident.id == incident_id)) == "LLM"


async def test_committed_purge_failure_is_logged_without_failing_the_request(monkeypatch, caplog) -> None:
    """削除に失敗しても要求は落とさない。ログに対応表と材料を出さない（例外の文とパラメータを出さない）。"""
    from sqlalchemy.exc import OperationalError

    from vcenter_event_assistant.services import incident_llm_previews as service

    async def locked(session, *, now=None):
        raise OperationalError("DELETE ...", {"secret": "esx01.example.local"}, Exception("database is locked"))

    monkeypatch.setattr(service, "purge_expired_llm_previews", locked)
    assert await purge_expired_llm_previews_committed(now=_now()) == 0
    assert "OperationalError" in caplog.text
    assert "esx01.example.local" not in caplog.text
    assert "database is locked" not in caplog.text


async def test_committed_purge_does_not_swallow_cancellation(monkeypatch) -> None:
    from vcenter_event_assistant.services import incident_llm_previews as service

    async def cancelled(session, *, now=None):
        raise asyncio.CancelledError

    monkeypatch.setattr(service, "purge_expired_llm_previews", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await purge_expired_llm_previews_committed(now=_now())


async def test_rows_written_in_another_time_zone_expire_on_time() -> None:
    """UTC 以外の tz の時刻で入れても、UTC にそろえて保存し、期限どおりに消える。"""
    now = _now()
    jst = timezone(timedelta(hours=9))
    incident_id = await _incident()
    expired = _preview(incident_id, expires_at=(now - timedelta(minutes=1)).astimezone(jst), owner_key="a")
    live = _preview(incident_id, expires_at=(now + timedelta(minutes=1)).astimezone(jst), owner_key="b")
    await _add(expired, live)

    assert await purge_expired_llm_previews_committed(now=now) == 1
    async with db.session_scope() as session:
        row = await session.get(IncidentLlmPreview, live.id)
        assert row is not None
        await session.refresh(row)
        assert row.expires_at == now + timedelta(minutes=1)
        assert row.expires_at.utcoffset() == timedelta(0)
        assert row.created_at.utcoffset() == timedelta(0)

    text = _text(incident_id, generated_at=now.astimezone(jst))
    await _add(text)
    async with db.session_scope() as session:
        stored = await session.scalar(select(IncidentLlmText).where(IncidentLlmText.id == text.id))
        assert stored is not None
        await session.refresh(stored)
        assert (stored.generated_at, stored.generated_at.utcoffset()) == (now, timedelta(0))
        # 並びと範囲の条件も UTC で比べる。
        assert await session.scalar(select(func.count()).where(IncidentLlmText.generated_at >= now)) == 1


async def test_naive_times_are_rejected() -> None:
    """tz の無い時刻は、どの地域の時刻か分からないので断る（保存と削除の両方）。"""
    naive = datetime.now(timezone.utc).replace(tzinfo=None)
    with pytest.raises(StatementError):
        await _add(_preview(await _incident(), expires_at=naive))
    with pytest.raises(ValueError):
        await purge_expired_llm_previews_committed(now=naive)
    with pytest.raises(ValueError):
        async with db.session_scope() as session:
            await purge_expired_llm_previews(session, now=naive)


async def test_job_removes_rows_with_reverse_map_within_a_minute_of_expiry() -> None:
    """期限を過ぎた行は、60 秒ごとのジョブの 1 回で、対応表ごと消える。"""
    now = _now()
    incident_id = await _incident()
    just_expired = _preview(incident_id, expires_at=now - timedelta(seconds=1), owner_key="a")
    long_expired = _preview(incident_id, expires_at=now - timedelta(days=3), owner_key="b")
    live = _preview(incident_id, expires_at=now + timedelta(minutes=10), owner_key="c")
    await _add(just_expired, long_expired, live)

    await purge_llm_previews(get_settings())

    assert await _preview_ids() == {live.id}
    async with db.session_scope() as session:
        maps = list(await session.scalars(select(IncidentLlmPreview.reverse_map)))
    assert maps == [{"H1": "esx01.example.local"}]
    assert PREVIEW_PURGE_INTERVAL_SECONDS == 60
    assert PREVIEW_TTL == timedelta(minutes=15)


async def test_job_logs_and_swallows_database_errors(monkeypatch, caplog) -> None:
    async def broken(session, *, now=None):
        raise RuntimeError("db down")

    monkeypatch.setattr(scheduler_module, "purge_expired_llm_previews", broken)
    await purge_llm_previews(get_settings())
    assert "llm preview purge failed" in caplog.text


async def test_cancelled_job_rolls_back_and_the_next_run_purges() -> None:
    """停止で取り消されたジョブは削除を確定させず、DB を壊さない。次の実行で消える。"""
    now = _now()
    incident_id = await _incident()
    row = _preview(incident_id, expires_at=now - timedelta(minutes=1))
    await _add(row)
    started = asyncio.Event()

    async def slow(session, *, now=None):
        await purge_expired_llm_previews(session, now=now)
        started.set()
        await asyncio.sleep(60)
        return 0

    scheduler = new_scheduler()
    original = scheduler_module.purge_expired_llm_previews
    scheduler_module.purge_expired_llm_previews = slow
    try:
        scheduler.add_job(purge_llm_previews, id="purge_llm_previews", kwargs={"settings": get_settings()})
        scheduler.start()
        await asyncio.wait_for(started.wait(), timeout=5)
        await shutdown_scheduler(SimpleNamespace(state=SimpleNamespace(scheduler=scheduler)), timeout=0.2)
    finally:
        scheduler_module.purge_expired_llm_previews = original

    assert await _preview_ids() == {row.id}
    await purge_llm_previews(get_settings())
    assert await _count(IncidentLlmPreview) == 0


async def test_one_preview_per_owner_and_incident() -> None:
    now = _now()
    first, second = await _incident(), await _incident()
    await _add(_preview(first, expires_at=now + PREVIEW_TTL))
    # ほかの利用者、ほかのインシデントの行は並べて持てる。
    await _add(
        _preview(first, expires_at=now + PREVIEW_TTL, owner_key="user:2"),
        _preview(second, expires_at=now + PREVIEW_TTL),
    )
    with pytest.raises(IntegrityError):
        await _add(_preview(first, expires_at=now + PREVIEW_TTL))
    assert await _count(IncidentLlmPreview) == 3


@pytest.mark.parametrize("column", ["payload", "reverse_map", "refs", "input_summary"])
async def test_required_preview_json_rejects_none(column: str) -> None:
    """None を JSON の null として保存せず、NOT NULL で止める。"""
    row = _preview(await _incident(), expires_at=_now() + PREVIEW_TTL)
    setattr(row, column, None)
    with pytest.raises(IntegrityError):
        await _add(row)


@pytest.mark.parametrize("column", ["body", "evidence", "input_summary"])
async def test_required_text_json_rejects_none(column: str) -> None:
    row = _text(await _incident(), generated_at=_now())
    setattr(row, column, None)
    with pytest.raises(IntegrityError):
        await _add(row)


@pytest.mark.parametrize(("column", "value"), [("kind", "free_text"), ("target_scope", "some")])
async def test_kind_and_scope_are_checked(column: str, value: str) -> None:
    now = _now()
    incident_id = await _incident()
    for row in (_text(incident_id, generated_at=now), _preview(incident_id, expires_at=now + PREVIEW_TTL)):
        setattr(row, column, value)
        with pytest.raises(IntegrityError):
            await _add(row)


async def test_deleting_an_incident_removes_its_texts_and_previews(open_client) -> None:
    now = _now()
    doomed, kept = await _incident(), await _incident()
    await _add(
        _text(doomed, generated_at=now), _preview(doomed, expires_at=now + PREVIEW_TTL),
        _text(kept, generated_at=now), _preview(kept, expires_at=now + PREVIEW_TTL),
    )
    async with open_client("admin") as client:
        assert (await client.delete(f"/api/incidents/{doomed}")).status_code == 204

    async with db.session_scope() as session:
        assert set(await session.scalars(select(IncidentLlmText.incident_id))) == {kept}
        assert set(await session.scalars(select(IncidentLlmPreview.incident_id))) == {kept}


async def test_retention_purge_removes_texts_and_previews_with_the_incident() -> None:
    now = _now()
    expired = await _incident(resolved_at=now - timedelta(days=100))
    recent = await _incident(resolved_at=now - timedelta(days=1))
    await _add(
        _text(expired, generated_at=now - timedelta(days=100)),
        _preview(expired, expires_at=now + PREVIEW_TTL),
        _text(recent, generated_at=now), _preview(recent, expires_at=now + PREVIEW_TTL),
    )

    await scheduler_module.purge_retention(Settings(incident_retention_days=90))

    async with db.session_scope() as session:
        assert set(await session.scalars(select(Incident.id).where(Incident.id.in_([expired, recent])))) == {recent}
        assert set(await session.scalars(select(IncidentLlmText.incident_id))) == {recent}
        assert set(await session.scalars(select(IncidentLlmPreview.incident_id))) == {recent}


async def test_texts_are_never_reused_ids_after_delete() -> None:
    """``sqlite_autoincrement`` で、消した文の ID を別の文に使い回さない（根拠の参照を取り違えない）。"""
    now = _now()
    incident_id = await _incident()
    first = _text(incident_id, generated_at=now)
    await _add(first)
    async with db.session_scope() as session:
        await session.delete(await session.get(IncidentLlmText, first.id))
    second = _text(incident_id, generated_at=now)
    await _add(second)
    assert second.id > first.id


def test_text_index_supports_cursor_pagination() -> None:
    """チャットのタブの一覧（PR C2）は (generated_at, id) の新しい順でページを送る。"""
    indexes = {i.name: tuple(c.name for c in i.columns) for i in IncidentLlmText.__table__.indexes}
    assert indexes["ix_incident_llm_texts_generated_at_id"] == ("generated_at", "id")
