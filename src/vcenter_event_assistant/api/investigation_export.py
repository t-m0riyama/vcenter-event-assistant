"""調査資料の出力の API で共有する処理（タイムラインとインシデント）。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import ExitStack
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, Response

from vcenter_event_assistant.services.incident_timeline_export import ExportResultTooLarge
from vcenter_event_assistant.services.investigation_export_format import ExportFormat

logger = logging.getLogger(__name__)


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
