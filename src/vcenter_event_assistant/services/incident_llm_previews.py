"""LLM のプレビューの一時保存（``incident_llm_previews``）の期限と、期限切れの行の削除（Issue #555）。

期限（``expires_at``）を過ぎた行は生成で消費できないが、行には対応表（``reverse_map``）の原文が残る。
原文が DB の行に残る時間を短くするため、次の 2 つで行を消す（計画書 5.1.1）。

1. 定期ジョブ ``purge_llm_previews``（``jobs/scheduler.py``）が ``PREVIEW_PURGE_INTERVAL_SECONDS`` ごとに消す。
   アプリが動いている間は、期限からおおむね 1 分で消える（書き込みのロックを待つと遅れ、失敗した回は次の回）。
2. プレビューの作成と生成の要求が、先に ``purge_expired_llm_previews_committed`` で消してコミットする
   （プレビューは PR D1、生成は PR D2 で呼ぶ）。``SCHEDULER_ENABLED=false`` でジョブが動かない構成でも、次の要求で消える。

アプリが止まっている間はどちらも動かないので、行は次の起動のジョブの最初の実行まで残る。

消すのは行で、原文の文字列は SQLite のファイルの空き領域と、起動時の移行の前のバックアップ（停止中に残った
期限切れの行も含む）に残りうる。PostgreSQL では VACUUM まで残る。``secure_delete`` は使わない。対応表の原文
（対象の名前など）は、同じ DB のほかの表にもともと平文で入っていて新しい露出にならず、全表の削除を重くしないため。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.models import IncidentLlmPreview
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

#: プレビューを作ってから生成で消費できるまでの時間。
PREVIEW_TTL = timedelta(minutes=15)
#: 期限切れの行を消すジョブの間隔（秒）。
PREVIEW_PURGE_INTERVAL_SECONDS = 60


def canonical_payload_json(payload: dict[str, Any]) -> str:
    """送る構造の文字列。キーを並べ、余分な空白を入れない。プレビューのハッシュと、生成で送る材料の元。

    生成（``incident_llm_generate``）がタイムラインの組み立てに届かないよう、プレビューのモジュールではなく
    ここに置く（計画書 9.1）。
    """
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _utc(now: datetime | None) -> datetime:
    if now is None:
        return utcnow()
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now には tz 付きの時刻を渡してください")
    return now.astimezone(timezone.utc)


async def purge_expired_llm_previews(session: AsyncSession, *, now: datetime | None = None) -> int:
    """``expires_at <= now`` の一時保存を、全利用者の分だけ消す。コミットは呼び出し元が行う。

    ``now`` は tz 付きの時刻（省略すると今の UTC）。tz の無い値は ``ValueError`` で断る。列は保存の前に UTC に
    そろえてある（``UtcAwareDateTime``）ので、``now`` も UTC にそろえて比べる。
    """
    cutoff = _utc(now)
    result = await session.execute(delete(IncidentLlmPreview).where(IncidentLlmPreview.expires_at <= cutoff))
    return int(getattr(result, "rowcount", 0) or 0)


async def purge_expired_llm_previews_committed(
    *, settings: Settings | None = None, now: datetime | None = None,
) -> int:
    """専用の短いセッションで期限切れの一時保存を消し、コミットする。消した件数を返す。

    前提: 呼び出し元のセッションで書き込みを始める前に呼ぶ。書き込みのセッションの中で呼ばない。先に書き込みを
    始めていると、ファイルの SQLite では書き込みのロックを待って（30 秒）失敗する。SAVEPOINT は使わない。

    要求の処理の後の手順が失敗しても、削除は残る（計画書 4.1 の 6、4.2 の 2）。削除に失敗しても要求は落とさず、
    例外の型の名前だけを警告に残して 0 を返す（例外の文とパラメータは出さない）。期限切れの行は、読む側が
    ``expires_at`` を見て使わないことと、60 秒ごとのジョブで守る。取り消し（``CancelledError``）はそのまま伝える。
    ``now`` に tz の無い値を渡したときは ``ValueError`` を送出する（呼び出し元の誤り）。
    """
    cutoff = _utc(now)
    try:
        # テストの :memory: の DB でも、インシデントの書き込みのセッションと別の接続を借りる。
        async with session_scope(settings=settings, isolate_memory=True) as session:
            return await purge_expired_llm_previews(session, now=cutoff)
    except Exception as exc:
        logger.warning("could not purge expired llm previews; continuing error_type=%s", type(exc).__name__)
        return 0
