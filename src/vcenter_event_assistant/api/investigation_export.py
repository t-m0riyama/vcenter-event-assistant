"""調査資料の出力の API で共有する処理（タイムラインとインシデント）。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from threading import Lock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, Response

from vcenter_event_assistant.services.investigation_export_format import ExportFormat, ExportResultTooLarge

logger = logging.getLogger(__name__)

# インシデントの出力を同時に作る数の上限（プロセスごと）。上限いっぱいのインシデントでは、
# ZIP の生成 1 本の山がおよそ 100 MB になる。レート制限（IP ごとに 1 分 20 回）だけでは、
# 同時の要求の数を抑えられない。タイムラインの集計の枠（``timeline_aggregation_slot``）とは
# 別に数え、タイムラインの自動更新や案 10 の出力とは取り合わない。
INCIDENT_EXPORT_CONCURRENCY = 2
_BUSY_RETRY_AFTER_SECONDS = 5


class _ExportSlots:
    def __init__(self) -> None:
        self._lock = Lock()
        self._used = 0

    def try_acquire(self, limit: int) -> bool:
        with self._lock:
            if self._used >= limit:
                return False
            self._used += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._used = max(0, self._used - 1)


_incident_export_slots = _ExportSlots()


@contextmanager
def incident_export_slot() -> Iterator[None]:
    """インシデントの出力の枠を待たずに 1 つ取る。空きが無ければ 503 と ``Retry-After`` を返す。"""
    if not _incident_export_slots.try_acquire(INCIDENT_EXPORT_CONCURRENCY):
        raise HTTPException(
            status_code=503,
            detail="調査資料の出力が混み合っています。しばらく待ってから再度お試しください。",
            headers={"Retry-After": str(_BUSY_RETRY_AFTER_SECONDS)},
        )
    try:
        yield
    finally:
        _incident_export_slots.release()


def export_time_zone(time_zone: str) -> ZoneInfo:
    """``time_zone`` の IANA 名を読む。不正なら、画面が理由を出せるよう本文に理由を持つ 422 にする。"""
    try:
        return ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(
            status_code=422,
            detail="time_zone に有効な IANA タイムゾーン名を指定してください",
        ) from None


async def run_export(
    slot: ExitStack,
    generate: Callable[[], tuple[str, bytes]],
    export_format: ExportFormat,
    what: str,
    source: str,
) -> Response:
    """資料をスレッドで作り、添付ファイルとして返す。

    ``slot`` には、生成のあいだ持っておく同時実行の枠を入れる（無ければ空の ``ExitStack``）。
    要求が取り消されてもスレッドは走り続けるので、生成が終わるまで枠を返さない。
    """
    worker = asyncio.create_task(asyncio.to_thread(generate))
    try:
        filename, content = await asyncio.shield(worker)
    except asyncio.CancelledError:
        held_slot = slot.pop_all()

        def release_when_done(done: asyncio.Task[tuple[str, bytes]]) -> None:
            held_slot.close()
            if not done.cancelled():
                done.exception()

        worker.add_done_callback(release_when_done)
        raise
    except ExportResultTooLarge:
        raise HTTPException(
            status_code=413,
            detail="出力する結果が大きすぎます。期間を狭めるか、種別を減らしてください",
        ) from None
    logger.info(
        "%s export: source=%s format=%s bytes=%d",
        what,
        source,
        export_format,
        len(content),
    )
    return Response(
        content,
        media_type="text/markdown; charset=utf-8"
        if export_format == "md"
        else "application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )
