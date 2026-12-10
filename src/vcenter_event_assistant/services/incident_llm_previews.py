"""LLM のプレビューの一時保存（``incident_llm_previews``）の期限と、期限切れの行の物理的な削除（Issue #555）。

期限（``expires_at``）を過ぎた行は生成で消費できないが、行には対応表（``reverse_map``）の原文が残る。
原文が DB に残る時間を短くするため、次の 2 つで消す（計画書 5.1.1）。

1. 定期ジョブ ``purge_llm_previews``（``jobs/scheduler.py``）が ``PREVIEW_PURGE_INTERVAL_SECONDS`` ごとに消す。
   アプリが動いている間は、期限から 1 分以内に消える。
2. プレビューの作成と生成の要求が、先に ``purge_expired_llm_previews_committed`` で消してコミットする
   （プレビューは PR D1、生成は PR D2 で呼ぶ）。``SCHEDULER_ENABLED=false`` でジョブが動かない構成でも、次の要求で消える。

アプリが止まっている間はどちらも動かないので、行は次の起動のジョブの最初の実行まで残る。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.models import IncidentLlmPreview
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.settings import Settings

#: プレビューを作ってから生成で消費できるまでの時間。
PREVIEW_TTL = timedelta(minutes=15)
#: 期限切れの行を消すジョブの間隔（秒）。
PREVIEW_PURGE_INTERVAL_SECONDS = 60


async def purge_expired_llm_previews(session: AsyncSession, *, now: datetime | None = None) -> int:
    """``expires_at <= now`` の一時保存を、全利用者の分だけ消す。コミットは呼び出し元が行う。

    SQLite は時刻を tz の無い文字列で比べるので、``now`` は UTC にそろえてから比べる。
    """
    now = (now or utcnow()).astimezone(timezone.utc)
    result = await session.execute(delete(IncidentLlmPreview).where(IncidentLlmPreview.expires_at <= now))
    return int(getattr(result, "rowcount", 0) or 0)


async def purge_expired_llm_previews_committed(
    *, settings: Settings | None = None, now: datetime | None = None,
) -> int:
    """専用の短いセッションで期限切れの一時保存を消し、コミットする。

    要求の処理の後の手順が失敗しても、削除は残る（計画書 4.1 の 6、4.2 の 2）。SAVEPOINT は使わない。
    """
    async with session_scope(settings=settings) as session:
        return await purge_expired_llm_previews(session, now=now)
