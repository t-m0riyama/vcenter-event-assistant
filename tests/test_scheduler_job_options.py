"""スケジューラジョブの APScheduler オプションと設定連動。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from unittest.mock import MagicMock

import pytest

from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.jobs.scheduler import setup_scheduler
from vcenter_event_assistant.services.ingest_runner import ingest_for_enabled_vcenters
from vcenter_event_assistant.settings import Settings

_INTERVAL_JOB_IDS = frozenset(
    {
        "poll_events",
        "poll_perf",
        "inventory_sync",
        "storage_mount_sync",
        "storage_mapping_sync",
        "evaluate_alerts",
        "purge_metrics",
        "purge_llm_previews",
        "record_event_pattern_detections",
        "collect_alert_evidence",
    },
)


_INTERVAL_JOB_MISFIRE = {
    "poll_events": 60,  # default 120s interval / 2
    "poll_perf": 150,  # default 300s / 2
    "inventory_sync": 300,  # default 600s / 2
    "storage_mount_sync": 150,  # default 300s / 2
    "storage_mapping_sync": 1800,  # default 3600s / 2
    "evaluate_alerts": 30,  # default 60s / 2
    "purge_metrics": 6 * 3600 // 2,  # default 6h / 2
    "purge_llm_previews": 30,  # 60s / 2
    "record_event_pattern_detections": 150,  # default 300s / 2
    "collect_alert_evidence": 30,  # 60s / 2
}


@pytest.mark.asyncio
async def test_setup_scheduler_interval_jobs_use_coalesce_and_max_instances_one() -> (
    None
):
    app = MagicMock()
    scheduler = setup_scheduler(app, Settings(scheduler_enabled=True))
    try:
        for job_id in _INTERVAL_JOB_IDS:
            job = scheduler.get_job(job_id)
            assert job is not None, job_id
            assert job.coalesce is True, job_id
            assert job.max_instances == 1, job_id
            assert job.misfire_grace_time == _INTERVAL_JOB_MISFIRE[job_id], job_id
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_setup_scheduler_interval_misfire_scales_with_settings() -> None:
    app = MagicMock()
    settings = Settings(
        scheduler_enabled=True,
        event_poll_interval_seconds=200,
        perf_sample_interval_seconds=400,
        inventory_sync_interval_seconds=180,
        storage_mount_interval_seconds=120,
        storage_mapping_interval_seconds=600,
        alert_eval_interval_seconds=100,
        purge_interval_hours=4,
    )
    scheduler = setup_scheduler(app, settings)
    try:
        assert scheduler.get_job("poll_events").misfire_grace_time == 100
        assert scheduler.get_job("poll_perf").misfire_grace_time == 200
        assert scheduler.get_job("inventory_sync").misfire_grace_time == 90
        assert scheduler.get_job("storage_mount_sync").misfire_grace_time == 60
        assert scheduler.get_job("storage_mapping_sync").misfire_grace_time == 300
        assert scheduler.get_job("evaluate_alerts").misfire_grace_time == 50
        assert scheduler.get_job("purge_metrics").misfire_grace_time == 4 * 3600 // 2
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_setup_scheduler_purge_uses_purge_interval_hours() -> None:
    app = MagicMock()
    settings = Settings(purge_interval_hours=12)
    scheduler = setup_scheduler(app, settings)
    try:
        job = scheduler.get_job("purge_metrics")
        assert job is not None
        assert job.trigger.interval.total_seconds() == 12 * 3600
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_ingest_for_enabled_vcenters_limits_concurrency() -> None:
    settings = Settings(ingestion_concurrency=2)
    active = 0
    peak = 0
    started: list[int] = []
    two_started = asyncio.Event()
    release = asyncio.Event()

    async with session_scope(settings=settings) as session:
        session.add_all(
            [
                VCenter(
                    name=str(vid), host=f"vc{vid}.example", username="u", password="p"
                )
                for vid in (1, 2, 3)
            ]
        )

    async def ingest_fn(session, vc, *, settings):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        started.append(int(vc.name))
        if active == 2:
            two_started.set()
        try:
            await release.wait()
            return int(vc.name)
        finally:
            active -= 1

    task = asyncio.create_task(
        ingest_for_enabled_vcenters(
            settings,
            ingest_fn,
            success_log="ok vcenter=%s count=%s",
            failure_log="fail vcenter_id=%s",
        )
    )
    try:
        await asyncio.wait_for(two_started.wait(), timeout=2)
        assert len(started) == 2
        assert peak == 2
    finally:
        release.set()
        total = await asyncio.wait_for(task, timeout=2)

    assert sorted(started) == [1, 2, 3]
    assert peak == 2
    assert active == 0
    assert total == 6


@pytest.mark.asyncio
async def test_setup_scheduler_omits_web_research_job_without_provider() -> None:
    app = MagicMock()
    scheduler = setup_scheduler(app, Settings())
    try:
        assert scheduler.get_job("web_research") is None
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_setup_scheduler_adds_web_research_job_with_provider() -> None:
    app = MagicMock()
    scheduler = setup_scheduler(
        app, Settings(tavily_api_key="tvly-test", web_research_enabled=True)
    )
    try:
        job = scheduler.get_job("web_research")
        assert job is not None
        assert job.coalesce is True
        assert job.max_instances == 1
        assert job.misfire_grace_time == 300  # default 600s interval / 2
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("disabled", ["inventory_sync_enabled", "scheduler_enabled"])
async def test_setup_scheduler_omits_inventory_when_disabled(disabled) -> None:
    flags = dict.fromkeys(("inventory_sync_enabled", "scheduler_enabled"), True)
    flags[disabled] = False
    settings = Settings(**flags)
    scheduler = setup_scheduler(MagicMock(), settings)
    try:
        assert scheduler.get_job("inventory_sync") is None
    finally:
        scheduler.shutdown(wait=False)



async def test_log_pattern_backfill_runs_every_five_minutes() -> None:
    scheduler = setup_scheduler(MagicMock(), Settings(scheduler_enabled=True))
    try:
        job = scheduler.get_job("log_pattern_backfill")
        assert job.trigger.interval.total_seconds() == 300
        assert job.max_instances == 1
        assert job.coalesce is True
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.parametrize(
    ("alarms", "tasks"), [(True, True), (True, False), (False, True), (False, False)]
)
async def test_alarm_polling_is_independent_of_inventory(alarms: bool, tasks: bool) -> None:
    """アラームとタスクは同じジョブで読む。どちらかが有効なら動く。"""
    scheduler = setup_scheduler(
        MagicMock(),
        Settings(
            scheduler_enabled=True,
            inventory_sync_enabled=False,
            alarms_enabled=alarms,
            running_tasks_enabled=tasks,
        ),
    )
    try:
        job = scheduler.get_job("poll_vcenter_alarms")
        assert scheduler.get_job("inventory_sync") is None
        if alarms or tasks:
            assert job is not None
            assert job.trigger.interval.total_seconds() == 120
            assert job.max_instances == 1
        else:
            assert job is None
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(("baseline_enabled", "registered"), [(True, True), (False, False)])
async def test_setup_scheduler_registers_baseline_rollup_only_when_enabled(baseline_enabled, registered) -> None:
    app = MagicMock()
    scheduler = setup_scheduler(app, Settings(scheduler_enabled=True, baseline_enabled=baseline_enabled))
    try:
        job = scheduler.get_job("baseline_rollup")
        assert (job is not None) is registered
        if job is not None:
            assert job.misfire_grace_time == 300
            assert job.next_run_time is not None
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("purge_interval_hours", [1, 6, 24])
async def test_llm_preview_purge_runs_every_minute_apart_from_retention(purge_interval_hours) -> None:
    """期限切れの一時保存の削除は、保持期間の削除の間隔によらず 60 秒ごと、起動直後にも回る（Issue #555）。"""
    scheduler = setup_scheduler(MagicMock(), Settings(purge_interval_hours=purge_interval_hours))
    try:
        job = scheduler.get_job("purge_llm_previews")
        assert job is not None
        assert job.trigger.interval.total_seconds() == 60
        assert job.max_instances == 1
        assert job.coalesce is True
        # 起動直後に 1 回回す（指定しないと 60 秒後になる）。
        assert (job.next_run_time - datetime.now(timezone.utc)).total_seconds() <= 5
        assert job.func.__name__ == "purge_llm_previews"
        assert scheduler.get_job("purge_metrics").func.__name__ == "purge_retention"
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_detection_record_job_follows_its_interval_and_stops_at_zero(caplog) -> None:
    """検知の記録のジョブ（Issue #574）。0 で登録しない。窓が 60 分以下なら起動時に警告する。"""
    scheduler = setup_scheduler(MagicMock(), Settings(scheduler_enabled=True, detection_record_interval_seconds=600))
    try:
        assert scheduler.get_job("record_event_pattern_detections").misfire_grace_time == 300
        assert "detection_record_window_minutes" not in caplog.text
    finally:
        scheduler.shutdown(wait=False)
    scheduler = setup_scheduler(
        MagicMock(),
        Settings(scheduler_enabled=True, detection_record_interval_seconds=0, detection_record_window_minutes=30),
    )
    try:
        assert scheduler.get_job("record_event_pattern_detections") is None
    finally:
        scheduler.shutdown(wait=False)
    with caplog.at_level(logging.WARNING, logger="vcenter_event_assistant.jobs.scheduler"):
        scheduler = setup_scheduler(MagicMock(), Settings(scheduler_enabled=True, detection_record_window_minutes=60))
    try:
        assert "detection_record_window_minutes" in caplog.text
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_alert_evidence_job_runs_every_minute_apart_from_delivery() -> None:
    """発火時の材料のジョブ（Issue #577）は、評価・配信とは別のジョブで 60 秒ごと。"""
    scheduler = setup_scheduler(MagicMock(), Settings())
    try:
        job = scheduler.get_job("collect_alert_evidence")
        assert job is not None
        assert job.trigger.interval.total_seconds() == 60
        assert (job.max_instances, job.coalesce) == (1, True)
        assert job.func.__name__ == "collect_alert_evidence"
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_alert_evidence_job_logs_only_the_error_type(caplog, monkeypatch) -> None:
    from vcenter_event_assistant.jobs import scheduler as scheduler_module

    async def boom(_settings):
        raise RuntimeError("vc-uuid:host-secret-moid")

    monkeypatch.setattr(scheduler_module, "capture_alert_evidence", boom)
    caplog.set_level(logging.ERROR)
    await scheduler_module.collect_alert_evidence(Settings())
    assert "alert evidence run failed error=RuntimeError" in caplog.text
    assert "host-secret-moid" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("window", "warns"), [(None, False), (301, False), (300, True), (299, True)])
async def test_warns_when_the_staleness_window_is_not_longer_than_the_interval(caplog, window, warns) -> None:
    """鮮度の窓が収集の間隔以下だと、メトリクスのアラートが stale と発火を行き来する（Issue #576 の PR A1）。"""
    with caplog.at_level(logging.WARNING, logger="vcenter_event_assistant.jobs.scheduler"):
        scheduler = setup_scheduler(
            MagicMock(), Settings(scheduler_enabled=True, metric_staleness_window_seconds=window),
        )
    try:
        assert ("metric_staleness_window_seconds" in caplog.text) is warns
    finally:
        scheduler.shutdown(wait=False)
