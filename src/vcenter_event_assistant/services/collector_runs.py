"""収集の実行の履歴（``collector_runs``）の記録と削除（Issue #571）。

記録は ``plugins.runtime.run_collector_for_vcenter`` の 1 か所から呼ぶ。組み込みの収集処理も
外部プラグインもそこを通るので、収集処理ごとに書き足さない。履歴の書き込みは収集のデータとは
別のトランザクションで行い、失敗しても収集の結果（データ・カーソル・最新の 1 件）を巻き戻さない。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.models import CollectorRun
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

#: ``collector_runs.error_type`` の列長。
MAX_ERROR_TYPE = 128


async def record_collector_run(
    settings: Settings,
    *,
    vcenter_id: uuid.UUID,
    collector_id: str,
    collector_version: str,
    started_at: datetime,
    finished_at: datetime,
    status: Literal["ok", "failed"],
    events_inserted: int = 0,
    metrics_inserted: int = 0,
    logs_inserted: int = 0,
    truncated: bool = False,
    error_type: str | None = None,
    error_message: str | None = None,
) -> None:
    """実行 1 回分の行を足す。書き込みに失敗しても例外を投げず、ログに残すだけにする。"""
    try:
        async with session_scope(settings=settings) as session:
            session.add(
                CollectorRun(
                    vcenter_id=vcenter_id,
                    collector_id=collector_id,
                    collector_version=collector_version,
                    started_at=started_at,
                    finished_at=finished_at,
                    status=status,
                    events_inserted=events_inserted,
                    metrics_inserted=metrics_inserted,
                    logs_inserted=logs_inserted,
                    truncated=truncated,
                    error_type=error_type[:MAX_ERROR_TYPE] if error_type else None,
                    error_message=error_message,
                )
            )
    except Exception:
        # 収集そのものは終わっている。履歴が 1 行欠けるだけで、収集は止めない。
        logger.exception(
            "failed to record collector run history plugin_id=%s vcenter_id=%s",
            collector_id,
            vcenter_id,
        )


async def purge_old_collector_runs(session: AsyncSession, *, settings: Settings) -> int:
    """開始から保持期間を超えた実行の履歴を削除する。``0`` なら削除しない。"""
    days = settings.collector_run_retention_days
    if days <= 0:
        return 0
    cutoff = utcnow() - timedelta(days=days)
    res = await session.execute(delete(CollectorRun).where(CollectorRun.started_at < cutoff))
    return res.rowcount or 0
