"""イベントのコレクタが取りこぼさずに取った範囲（``event_collection_spans``、Issue #443）。

1 回の取り込みの範囲は数分しかないので、続いている範囲を延ばしていく。次に成功した回は前回の
カーソル（取ったイベントの最大時刻）から 1 秒戻して始まるので、その始まりは前回の範囲の終わり以下になり、
範囲は続く。失敗した回は何も書かないので、復旧後に取り直せば、その間も続いた範囲に入る。

時間帯ごとの記録（``hourly_event_coverage``）は、集計のジョブが件数と同じトランザクションで書く。
ここでは、範囲が変わった時間帯に event の印を付けるだけにする。
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from vcenter_event_assistant_plugin_api import CollectedRange

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventCollectionSpan
from vcenter_event_assistant.services.baseline.dirty import DirtyKey
from vcenter_event_assistant.services.baseline.hours import hour_starts
from vcenter_event_assistant.services.baseline.rollup import freeze_boundary
from vcenter_event_assistant.services.digest.digest_timezone import resolve_digest_timezone
from vcenter_event_assistant.settings import Settings


async def record_event_range(
    session: AsyncSession,
    settings: Settings,
    vcenter_id: UUID,
    collector_id: str,
    event_range: CollectedRange,
    *,
    now: datetime,
) -> set[DirtyKey]:
    """取りきった範囲を記録し、数え直しが要る時間帯の印のキーを返す。

    データとカーソルと同じトランザクションで、イベントを書く前に呼ぶ（最新の行のロックで、同じコレクタの
    取り込みを直列にする）。
    """
    start = as_utc(event_range.start)
    # 未来の終わりは主張させない。丸めて空になる範囲（未来の始まり）は捨てる。
    end = min(as_utc(event_range.end), now)
    if start >= end:
        return set()
    postgres = session.get_bind().dialect.name == "postgresql"
    query = (
        select(EventCollectionSpan)
        .where(EventCollectionSpan.vcenter_id == vcenter_id, EventCollectionSpan.collector_id == collector_id)
        .order_by(EventCollectionSpan.span_start.desc())
        .limit(1)
    )
    if postgres:
        query = query.with_for_update()
    latest = await session.scalar(query)
    tz, _ = resolve_digest_timezone(settings)
    if latest is not None and start <= as_utc(latest.span_end):
        old_end = as_utc(latest.span_end)
        if end <= old_end:
            return set()
        latest.span_end = end
        # 時間帯を丸ごと含むかが変わりうるのは、延ばした分が触れる時間帯だけである。
        # 範囲全体に付けると、カーソルが古い静かなコレクタで毎回何百もの時間帯に印が付く。
        changed = hour_starts(old_end, end, tz)
    else:
        # 数え直せない古い時間帯は主張しない。カーソルが古い静かなコレクタ（tasks は最後にタスクが
        # 完了した時刻のまま）でも、記録の始まりが数週間前にならないようにする。
        start = max(start, freeze_boundary(settings, "event", now))
        if start >= end:
            return set()
        insert = pg_insert if postgres else sqlite_insert
        stmt = insert(EventCollectionSpan).values(
            vcenter_id=vcenter_id, collector_id=collector_id, span_start=start, span_end=end,
        )
        # 別のインスタンスが同じ始まりの行を入れていても、バッチを落とさずに終わりを延ばす。
        stmt = stmt.on_conflict_do_update(
            index_elements=["vcenter_id", "collector_id", "span_start"],
            set_={"span_end": case(
                (stmt.excluded.span_end > EventCollectionSpan.span_end, stmt.excluded.span_end),
                else_=EventCollectionSpan.span_end,
            )},
        )
        await session.execute(stmt)
        changed = hour_starts(start, end, tz)
    return {(vcenter_id, "event", hour) for hour in changed}
