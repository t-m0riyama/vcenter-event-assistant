"""アプリの停止のとき、実行中の定期ジョブを待ってからスケジューラを止める。"""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace

import pytest

from vcenter_event_assistant.jobs.scheduler import new_scheduler, shutdown_scheduler


def _app(scheduler) -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(scheduler=scheduler))


async def _start(job, *, job_id: str):
    """ジョブをすぐ 1 回動かし、実行が始まるまで待つ。"""
    started = asyncio.Event()

    async def wrapped() -> None:
        started.set()
        await job()

    scheduler = new_scheduler()
    scheduler.add_job(wrapped, id=job_id)
    scheduler.start()
    await asyncio.wait_for(started.wait(), timeout=5)
    return scheduler


async def test_waits_for_a_running_job_to_finish() -> None:
    finished = asyncio.Event()

    async def job() -> None:
        await asyncio.sleep(0.3)
        finished.set()

    scheduler = await _start(job, job_id="rollup_hourly")
    await shutdown_scheduler(_app(scheduler), timeout=5)
    assert finished.is_set()
    assert not scheduler.running


async def test_cancels_a_job_that_outlasts_the_timeout(caplog: pytest.LogCaptureFixture) -> None:
    cancelled = asyncio.Event()

    async def job() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    scheduler = await _start(job, job_id="digest_daily")
    begin = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="vcenter_event_assistant.jobs.scheduler"):
        await shutdown_scheduler(_app(scheduler), timeout=0.2)
    assert time.monotonic() - begin < 3
    # 取り消しが終わるまで待ってから戻る（ロールバックなどの後始末をループの中で済ませる）。
    assert cancelled.is_set()
    assert "digest_daily" in caplog.text


async def test_starts_no_new_job_while_waiting() -> None:
    runs = 0

    async def job() -> None:
        nonlocal runs
        runs += 1
        await asyncio.sleep(0.5)

    scheduler = await _start(job, job_id="slow")
    scheduler.add_job(job, "interval", seconds=0.05, id="frequent")
    await shutdown_scheduler(_app(scheduler), timeout=5)
    assert runs == 1


async def test_does_nothing_without_a_scheduler() -> None:
    await shutdown_scheduler(SimpleNamespace(state=SimpleNamespace()), timeout=1)


async def test_stops_waiting_for_a_job_that_ignores_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取り消された後も後始末を続けるジョブを、上限を超えて待たない。"""
    from vcenter_event_assistant.jobs import scheduler as scheduler_module

    monkeypatch.setattr(scheduler_module, "_CANCEL_GRACE_SECONDS", 0.2)
    release = asyncio.Event()

    async def job() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await release.wait()  # 送信中の 1 件を送りきるような後始末
            raise

    scheduler = await _start(job, job_id="deliver_alert_notifications")
    begin = time.monotonic()
    try:
        await shutdown_scheduler(_app(scheduler), timeout=0.2)
        assert time.monotonic() - begin < 2
    finally:
        release.set()
        await asyncio.sleep(0)
