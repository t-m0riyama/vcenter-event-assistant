"""LLM が生成した文（``incident_llm_texts``）の保存・一覧・削除（Issue #555 の PR C2）。

保存は生成の処理（PR D2）の中だけで行う。外から任意の文を保存できる入口は作らない（公開の POST は D2 で
生成と一緒に足す）。保存は 1 インシデントあたり ``MAX_LLM_TEXTS_PER_INCIDENT`` 件まで（計画書 13.9）。

一覧は要点だけを返し、本文（``body``）と根拠（``evidence``）は 1 件の取得だけで返す。``input_sha256`` と
``input_summary`` は監査と費用の目安のための値で、応答に出さない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.base import to_utc_or_value_error
from vcenter_event_assistant.db.models import Incident, IncidentLlmText
from vcenter_event_assistant.db.redacted_errors import without_values
from vcenter_event_assistant.services.incidents import fits_integer_id, lock_incident
from vcenter_event_assistant.services.page_cursor import InvalidCursor, decode_cursor, encode_cursor

#: 1 インシデントあたりの保存の上限（計画書 13.9）。
MAX_LLM_TEXTS_PER_INCIDENT = 200
#: 上限に達したときの 409 の符号（``X-VEA-Error-Code``）。プレビューの期限切れ（``preview_expired``）と分ける。
LLM_TEXT_LIMIT_ERROR_CODE = "incident_llm_text_limit"
#: 文が無いときの 404 の文（1 件・削除・経過への写しで同じ）。
LLM_TEXT_NOT_FOUND_MESSAGE = "生成した文が見つかりません"

# 一覧で返す列。本文と根拠の JSON は読まない。
SUMMARY_COLUMNS = (
    IncidentLlmText.id,
    IncidentLlmText.incident_id,
    IncidentLlmText.kind,
    IncidentLlmText.input_sha256,
    IncidentLlmText.target_scope,
    IncidentLlmText.period_from,
    IncidentLlmText.period_to,
    IncidentLlmText.generated_by,
    IncidentLlmText.generated_at,
)


class IncidentNotFound(LookupError):
    """保存の先のインシデントが無い（生成の間に削除された）。"""


class LlmTextLimitReached(Exception):
    """インシデントの生成した文が上限に達している。"""

    code = LLM_TEXT_LIMIT_ERROR_CODE


async def count_llm_texts(session: AsyncSession, incident_id: UUID) -> int:
    """インシデントの生成した文の件数。ロックを取らないので、生成の前の確かめ（計画書 4.2 の 3）にも使える。"""
    statement = select(func.count()).select_from(IncidentLlmText).where(IncidentLlmText.incident_id == incident_id)
    return int(await session.scalar(statement) or 0)


async def save_llm_text(session: AsyncSession, row: IncidentLlmText) -> IncidentLlmText:
    """インシデントの行をロックしてから件数を数え、上限の内なら ``row`` を足す（計画書 4.2 の 5）。

    最初の文が書き込み（``lock_incident`` の ``UPDATE ... RETURNING``）なので、並行の保存は PostgreSQL では
    行のロックで、SQLite ではデータベースの書き込みのロックで直列になり、上限を超えない。SAVEPOINT は使わない。
    インシデントの ``revision`` と ``updated_at`` は変えない。コミットは呼び出し元が行う。

    インシデントが無ければ ``IncidentNotFound``、上限に達していれば ``LlmTextLimitReached`` を送出する。
    """
    if not await lock_incident(session, row.incident_id):
        raise IncidentNotFound
    if await count_llm_texts(session, row.incident_id) >= MAX_LLM_TEXTS_PER_INCIDENT:
        raise LlmTextLimitReached
    session.add(row)
    # 送った値（本文・根拠・入力の指紋・生成した人）を、例外の文と連鎖した例外に出さない（計画書 9.4）。
    # PostgreSQL は違反の文の DETAIL に行の値を入れるので、hide_parameters だけでは足りない。
    await without_values(session.flush())
    return row


async def incident_exists(session: AsyncSession, incident_id: UUID) -> bool:
    return await session.scalar(select(Incident.id).where(Incident.id == incident_id)) is not None


async def list_incident_llm_texts(session: AsyncSession, incident_id: UUID) -> list[Row[Any]]:
    """インシデントの生成した文の要点を、新しい順に上限の件数まで返す。"""
    statement = (
        select(*SUMMARY_COLUMNS)
        .where(IncidentLlmText.incident_id == incident_id)
        .order_by(IncidentLlmText.generated_at.desc(), IncidentLlmText.id.desc())
        .limit(MAX_LLM_TEXTS_PER_INCIDENT)
    )
    return list((await session.execute(statement)).all())


async def get_incident_llm_text(session: AsyncSession, incident_id: UUID, text_id: int) -> IncidentLlmText | None:
    """同じインシデントの文だけを返す。ほかのインシデントの文の id と、整数の範囲の外の id は None。"""
    if not fits_integer_id(session, text_id):
        return None
    return await session.scalar(
        select(IncidentLlmText).where(IncidentLlmText.id == text_id, IncidentLlmText.incident_id == incident_id)
    )


async def delete_incident_llm_text(session: AsyncSession, incident_id: UUID, text_id: int) -> str | None:
    """同じインシデントの文を行ごと消し、消した文の種類を返す。無ければ None。コミットは呼び出し元が行う。"""
    if not fits_integer_id(session, text_id):
        return None
    return await session.scalar(
        delete(IncidentLlmText)
        .where(IncidentLlmText.id == text_id, IncidentLlmText.incident_id == incident_id)
        .returning(IncidentLlmText.kind)
    )


@dataclass(frozen=True)
class LlmTextPage:
    rows: list[Row[Any]]
    next_cursor: str | None


def _cursor_position(cursor: str) -> tuple[datetime, int]:
    raw = decode_cursor(cursor, (str, int))
    try:
        at = to_utc_or_value_error(datetime.fromisoformat(raw[0]))
    except (ValueError, OverflowError) as exc:
        raise InvalidCursor from exc
    return at, raw[1]


async def list_llm_texts_across(session: AsyncSession, *, cursor: str | None, limit: int) -> LlmTextPage:
    """インシデントをまたいで、生成した文の要点を新しい順に返す（チャットのタブ。計画書 5.2）。

    並びは ``(generated_at, id)`` の降順で、索引 ``ix_incident_llm_texts_generated_at_id`` で引く。カーソルは
    前のページの最後の行の ``(generated_at, id)`` で、同じ時刻の行も ``id`` で順が決まる。送っている間に足された
    行（より新しい時刻）は続きのページに出ず、消された行は飛ばす。読めないカーソルは ``InvalidCursor``。
    """
    after = _cursor_position(cursor) if cursor is not None else None
    statement = (
        select(*SUMMARY_COLUMNS, Incident.title.label("incident_title"), Incident.status.label("incident_status"))
        .join(Incident, Incident.id == IncidentLlmText.incident_id)
        .order_by(IncidentLlmText.generated_at.desc(), IncidentLlmText.id.desc())
        .limit(limit + 1)
    )
    if after is not None:
        at, row_id = after
        statement = statement.where(
            # 行の値の比べ方にすると、SQLite も索引の範囲で引く（``or_`` の形では全体を読む）。
            tuple_(IncidentLlmText.generated_at, IncidentLlmText.id) < tuple_(at, row_id)
        )
    rows = list((await session.execute(statement)).all())
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]
        next_cursor = encode_cursor([last.generated_at.isoformat(), last.id])
    return LlmTextPage(rows=rows, next_cursor=next_cursor)
