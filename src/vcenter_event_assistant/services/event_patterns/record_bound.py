"""検知の記録の始まり（確かな下限）を決める規則を 1 か所に集める（Issue #574 の PR B、PR #668 の指摘）。

カーソルの ``recorded_since`` は「それより後に終わった検知は、元のイベントから作れるものをすべて記録した」と
言える下限。書く箇所（記録のジョブの最初の回と穴の回、記録の削除のジョブ）と読む箇所（``recording_states``）は、
すべて ``recording_lower_bound`` を通す。パターンごとの始まりは ``starts.py`` に持ち、読む側が遅いほうを使う。

- 記録の保持期間の始まりより前は告げない（その行は消える・消えた）。0 は消さないので無し。
- 元のイベントから範囲を作る・作り直す回（最初の回と穴の回）だけ、実際にイベントが残っている始まりに、
  問い合わせが範囲の前に読む幅（``read_back``）を足した時刻より前を告げない。イベントより記録の行を長く残すので、
  読む側と記録の削除ではイベントの保持期間を見ない（見ると、過去の回数がイベントの保持期間までしか数えられない）。
- 今の値より後ろへは戻さない（書く側が SQL の中で比べる）。

イベントが残っている始まりは、設定の保持期間の始まりと、イベントの削除のジョブが実際に使った締め切りの遅いほう。
保持期間を後から延ばしても、設定の値からは、すでに消したイベントの期間が分からないため、削除のジョブが締め切りを
``ingestion_state`` に残す（vCenter ごと。種類はプラグインの ID に使えない ``:`` を含む名前）。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import IngestionState, VCenter
from vcenter_event_assistant.services.event_patterns.definitions import EventPattern
from vcenter_event_assistant.settings import Settings

# イベントの削除のジョブが使った締め切り（ISO 8601、UTC、マイクロ秒まで固定の幅）を残す ``ingestion_state`` の種類。
EVENT_PURGE_KIND = "event-purge:cutoff"
_CUTOFF_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"


def read_back(patterns: Sequence[EventPattern], settings: Settings) -> timedelta:
    """問い合わせ（``query_event_patterns``）が範囲の始まりより前に読む幅（``within_minutes``）の最大。

    この幅より前のイベントが消えていると、範囲の始まりの直後に終わる検知を作れない。

    イベントの保持期間の半分を上限にする。幅が保持期間と同じだと、``safe_event_floor`` が今の時刻になり、毎回
    「読めなかった範囲がある」と判定して、全パターンの記録の始まりが進み続ける。上限に掛かった幅の広いパターンは、
    記録の始まりの直後に終わる検知を作れないことがある。
    """
    widest = max((timedelta(minutes=p.within_minutes) for p in patterns), default=timedelta(0))
    return min(widest, timedelta(days=settings.event_retention_days) / 2)


def recording_lower_bound(
    since: datetime, *, now: datetime, settings: Settings, event_floor: datetime | None = None,
) -> datetime:
    """``since``（その回の読めた範囲の始まり・今の値・削除の締め切り）を、告げてよい下限まで切り上げる。

    ``event_floor`` は、元のイベントから範囲を作る・作り直す回（最初の回と穴の回）だけ渡す
    （``safe_event_floor()`` の値）。
    """
    bound = since
    if settings.detection_record_retention_days > 0:
        bound = max(bound, now - timedelta(days=settings.detection_record_retention_days))
    if event_floor is not None:
        bound = max(bound, event_floor)
    return bound


def safe_event_floor(
    events_kept_from: datetime, patterns: Sequence[EventPattern], settings: Settings,
) -> datetime:
    """これより後に終わる検知なら、残っているイベントから作れる時刻。"""
    return events_kept_from + read_back(patterns, settings)


async def events_kept_from(session: AsyncSession, vcenter_id: UUID, *, settings: Settings, now: datetime) -> datetime:
    """この vCenter のイベントが残っている始まり（設定の保持期間の始まりと、削除のジョブの締め切りの遅いほう）。

    記録のジョブは、イベントを読み終えてから呼ぶ。読んでいる間に削除が確定しても、その締め切りが見える
    （締め切りは削除と同じトランザクションで書く）。
    """
    floor = now - timedelta(days=settings.event_retention_days)
    stored = await session.scalar(
        select(IngestionState.cursor_value).where(
            IngestionState.vcenter_id == vcenter_id, IngestionState.kind == EVENT_PURGE_KIND,
        )
    )
    if stored:
        floor = max(floor, as_utc(datetime.fromisoformat(stored)))
    return floor


async def remember_event_purge(session: AsyncSession, cutoff: datetime) -> None:
    """イベントの削除の締め切りを、すべての vCenter の ``ingestion_state`` に残す（今の値より前には戻さない）。

    削除と同じトランザクションで呼ぶ。保持期間を延ばした後の削除は締め切りが前に戻るが、それより前は
    すでに消えているので、残す値は変えない。
    """
    value = as_utc(cutoff).strftime(_CUTOFF_FORMAT)
    rows = {
        row.vcenter_id: row
        for row in (await session.scalars(select(IngestionState).where(IngestionState.kind == EVENT_PURGE_KIND))).all()
    }
    vcenter_ids: Iterable[UUID] = (await session.scalars(select(VCenter.id))).all()
    for vcenter_id in vcenter_ids:
        row = rows.get(vcenter_id)
        if row is None:
            session.add(IngestionState(vcenter_id=vcenter_id, kind=EVENT_PURGE_KIND, cursor_value=value))
        elif not row.cursor_value or as_utc(datetime.fromisoformat(row.cursor_value)) < as_utc(cutoff):
            row.cursor_value = value
    await session.flush()
