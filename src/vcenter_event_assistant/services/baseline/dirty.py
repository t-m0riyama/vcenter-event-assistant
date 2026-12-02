"""数え直しが要る時間帯の印（``baseline_dirty_hours``）。

生データを書くトランザクションの中で印を付ける。印はデータと一緒にコミットされるので、PostgreSQL で
採番の順とコミットの順が食い違っても、集計のジョブは取りこぼさない。

印は ``ON CONFLICT DO UPDATE`` で付け、``version`` を進める。``DO UPDATE`` は既存の印の行をロックするので、
集計のジョブは書き込み中のトランザクションがコミットするまで印を消せず、コミットの後は ``version`` の違いで
新しい書き込みに気づける（``DO NOTHING`` ではコミット前の書き込みの印を消してしまう）。

``BASELINE_ENABLED=false`` の間も印は付ける。止めていた間の時間帯を、再び有効にしたときに数え直すため。
印は時間帯ごとに 1 行なので、止めている間も保持期間の分しか増えない。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.models import BaselineDirtyHour
from vcenter_event_assistant.services.baseline.hours import hour_start
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.settings import Settings

Source = Literal["event", "metric", "log"]
SOURCES: tuple[Source, ...] = ("event", "metric", "log")


DirtyKey = tuple[UUID, Source, datetime]


def dirty_keys(
    settings: Settings, vcenter_id: UUID, source: Source, timestamps: Iterable[datetime]
) -> set[DirtyKey]:
    """書いた行の時刻が属する時間帯の印のキー。"""
    tz, _ = resolve_digest_timezone(settings)
    return {(vcenter_id, source, hour_start(ts, tz)) for ts in timestamps}


async def mark_dirty_hours(
    session: AsyncSession,
    settings: Settings,
    vcenter_id: UUID,
    source: Source,
    timestamps: Iterable[datetime],
) -> None:
    """書いた行の時刻が属する時間帯に印を付ける。"""
    await upsert_dirty_hours(session, dirty_keys(settings, vcenter_id, source, timestamps))


async def upsert_dirty_hours(
    session: AsyncSession, keys: Iterable[DirtyKey]
) -> None:
    """印を付ける。デッドロックを避けるため、キーの順に並べてから書く。

    1 つのトランザクションで種類の違う印を付けるときも、まとめて 1 回で呼ぶ（種類ごとに呼ぶと、
    最初の追いつきなど全部の印をキーの順に付ける処理と、ロックの順が逆になる）。
    """
    ordered = sorted(set(keys), key=lambda key: (str(key[0]), key[1], key[2]))
    if not ordered:
        return
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    stmt = insert(BaselineDirtyHour)
    stmt = stmt.on_conflict_do_update(
        index_elements=["vcenter_id", "source", "hour_start"],
        set_={"version": BaselineDirtyHour.version + 1, "marked_at": stmt.excluded.marked_at},
    )
    now = utcnow()
    await session.execute(stmt, [
        {"vcenter_id": vcenter_id, "source": source, "hour_start": hour, "version": 1, "marked_at": now}
        for vcenter_id, source, hour in ordered
    ])
