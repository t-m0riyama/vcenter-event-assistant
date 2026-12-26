"""バックグラウンド定期ジョブ。

イベント取り込み・メトリクス収集・アラート評価・保持期間パージ・
ダイジェスト生成を APScheduler でスケジュールする。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
from datetime import timedelta
from typing import TYPE_CHECKING

from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.executors.base import run_coroutine_job, run_job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.util import iscoroutinefunction_partial
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import text

from vcenter_event_assistant.auth.service import session_policy
from vcenter_event_assistant.auth.sessions import purge_expired_sessions
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alert_evidence import JOB_INTERVAL_SECONDS as ALERT_EVIDENCE_INTERVAL_SECONDS
from vcenter_event_assistant.services.alert_evidence import capture_alert_evidence
from vcenter_event_assistant.services.alert_evidence import error_names as evidence_error_names
from vcenter_event_assistant.services.alarms import ALARM_INTERVAL_SECONDS, AlarmPoller
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.baseline.rollup import (
    ROLLUP_INTERVAL_SECONDS,
    purge_old_baseline,
    rollup_hourly,
)
from vcenter_event_assistant.services.alerting.notification_outbox import deliver_notifications
from vcenter_event_assistant.services.alerting.webhook_outbox import deliver_webhooks
from vcenter_event_assistant.services.digest.digest_run import run_digest_once
from vcenter_event_assistant.services.digest.digest_timezone import (
    resolve_digest_timezone,
)
from vcenter_event_assistant.services.digest.digest_window import (
    zoned_previous_calendar_month_window,
    zoned_previous_week_window,
    zoned_yesterday_window,
)
from vcenter_event_assistant.services.incident_llm_previews import (
    PREVIEW_PURGE_INTERVAL_SECONDS,
    purge_expired_llm_previews,
)
from vcenter_event_assistant.services.ingest_runner import (
    run_ingest_events,
    run_ingest_metrics,
)
from vcenter_event_assistant.services.ingestion import (
    lock_incident_snapshot_links_for_purge,
    purge_old_alert_history,
    purge_old_alert_states,
    purge_old_alarm_intervals,
    purge_old_detection_records,
    purge_old_digest_records,
    purge_old_events,
    purge_old_logs,
    purge_old_incident_timeline_snapshot_results,
    purge_old_incident_timeline_snapshots,
    purge_old_incidents,
    purge_old_metrics,
)
from vcenter_event_assistant.services.inventory import (
    purge_old_inventory,
    sync_inventory,
)
from vcenter_event_assistant.services.event_patterns.history import record_all_vcenters
from vcenter_event_assistant.services.log_patterns.backfill import log_pattern_backfill
from vcenter_event_assistant.services.state_recording import storage_mount_enabled
from vcenter_event_assistant.services.storage_mapping import (
    storage_mapping_enabled,
    sync_storage_mapping,
)
from vcenter_event_assistant.services.storage_mounts import sync_storage_mounts
from vcenter_event_assistant.services.storage_paths import (
    storage_paths_enabled,
    sync_storage_paths,
)
from vcenter_event_assistant.services.log_patterns.retention import purge_old_log_patterns
from vcenter_event_assistant.services.research.research_job import run_research_cycle
from vcenter_event_assistant.services.research.search_provider import (
    build_search_provider,
)
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.plugins.registry import (
    build_collector_registry,
    set_collector_registry,
)
from vcenter_event_assistant.services.collector_runs import purge_old_collector_runs
from vcenter_event_assistant.services.ingest_runner import run_registered_collector

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)
PURGE_RETENTION_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"VEA retention purge").digest()[:8], "big", signed=True
)

# 全スケジュールジョブに共通の APScheduler オプション（misfire_grace_time はジョブ種別ごとに付与）
_BASE_JOB_OPTIONS = {"coalesce": True, "max_instances": 1}
_DIGEST_CRON_MISFIRE_GRACE_SECONDS = 3600


def _interval_misfire_grace_seconds(interval_seconds: int) -> int:
    """interval ジョブの misfire 猶予（秒）。既定は間隔の半分。"""
    return max(1, interval_seconds // 2)


def _job_options_for_interval(interval_seconds: int) -> dict[str, object]:
    return {
        **_BASE_JOB_OPTIONS,
        "misfire_grace_time": _interval_misfire_grace_seconds(interval_seconds),
    }


def _job_options_for_cron(
    *, misfire_grace_time: int = _DIGEST_CRON_MISFIRE_GRACE_SECONDS
) -> dict[str, object]:
    return {**_BASE_JOB_OPTIONS, "misfire_grace_time": misfire_grace_time}


# 最初の 2 コレクタはプラグイン化以前からのジョブ ID を保つ（既存ジョブストア互換のため）。
_LEGACY_COLLECTOR_JOB_IDS = {
    "builtin.vcenter.events": "poll_events",
    "builtin.vcenter.host_quickstats": "poll_perf",
}
_COLLECTOR_JOB_ID_PREFIX = "collector:"


def _collector_job_id(plugin_id: str) -> str:
    """コレクタプラグインに対応する APScheduler ジョブ ID。"""
    return _LEGACY_COLLECTOR_JOB_IDS.get(
        plugin_id, f"{_COLLECTOR_JOB_ID_PREFIX}{plugin_id}"
    )


def _is_collector_job_id(job_id: str) -> bool:
    return job_id in _LEGACY_COLLECTOR_JOB_IDS.values() or job_id.startswith(
        _COLLECTOR_JOB_ID_PREFIX
    )


async def poll_events(settings: Settings) -> None:
    """有効 vCenter からイベントを取り込む。"""
    await run_ingest_events(settings)


async def poll_perf(settings: Settings) -> None:
    """有効 vCenter からメトリクスを取り込む。"""
    await run_ingest_metrics(settings)


async def purge_retention(settings: Settings) -> None:
    """保持期間を超えたイベント・メトリクス・履歴系データを削除する。"""
    try:
        async with session_scope(settings=settings) as session:
            if session.get_bind().dialect.name == "postgresql":
                # 複数の保持期間ジョブが SHARE を持ったまま CASCADE を始めると、互いのロックを待つ。
                acquired = await session.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": PURGE_RETENTION_LOCK_KEY}
                )
                if not acquired:
                    logger.info("skipping retention purge: another transaction holds the retention lock")
                    return
            await purge_old_logs(session, settings=settings)
            await purge_old_log_patterns(session, settings=settings)
            await purge_old_inventory(session, settings=settings)
            n_ev = await purge_old_events(session, settings=settings)
            if n_ev:
                logger.info("purged old events count=%s", n_ev)
            n_m = await purge_old_metrics(session, settings=settings)
            if n_m:
                logger.info("purged old metric samples count=%s", n_m)
            n_ah = await purge_old_alert_history(session, settings=settings)
            if n_ah:
                logger.info("purged old alert history count=%s", n_ah)
            n_as = await purge_old_alert_states(session, settings=settings)
            if n_as:
                logger.info("purged old alert states count=%s", n_as)
            n_al = await purge_old_alarm_intervals(session, settings=settings)
            if n_al:
                logger.info("purged old alarm intervals count=%s", n_al)
            n_dr = await purge_old_detection_records(session, settings=settings)
            if n_dr:
                logger.info("purged old event pattern detection records count=%s", n_dr)
            n_cr = await purge_old_collector_runs(session, settings=settings)
            if n_cr:
                logger.info("purged old collector runs count=%s", n_cr)
            n_bl = await purge_old_baseline(session, settings=settings)
            if n_bl:
                logger.info("purged old baseline rollups count=%s", n_bl)
            n_dg = await purge_old_digest_records(session, settings=settings)
            if n_dg:
                logger.info("purged old digest records count=%s", n_dg)
            n_inc = await purge_old_incidents(session, settings=settings)
            if n_inc:
                logger.info("purged old incidents count=%s", n_inc)
            n_ss = await purge_expired_sessions(session, session_policy(settings))
            if n_ss:
                logger.info("purged expired login sessions count=%s", n_ss)
            if (
                settings.incident_timeline_snapshot_retention_days > 0
                or settings.incident_timeline_snapshot_result_retention_days > 0
            ):
                # インシデントの行を先に処理し、紐付けとロック順をそろえてデッドロックを避ける。
                await lock_incident_snapshot_links_for_purge(session)
            n_sn = await purge_old_incident_timeline_snapshots(
                session, settings=settings
            )
            if n_sn:
                logger.info("purged old incident timeline snapshots count=%s", n_sn)
            n_sr = await purge_old_incident_timeline_snapshot_results(
                session, settings=settings
            )
            if n_sr:
                logger.info("cleared old incident timeline snapshot results count=%s", n_sr)
    except Exception:
        logger.exception("purge failed")


async def purge_llm_previews(settings: Settings) -> None:
    """期限切れの LLM のプレビューの一時保存を消す（Issue #555）。

    対応表の原文が DB に残る時間を短くするため、``purge_retention`` とは別に 60 秒ごとに回す。
    停止で取り消されたときは、コミットの前ならロールバックされ、次の実行で消える。
    """
    try:
        async with session_scope(settings=settings) as session:
            count = await purge_expired_llm_previews(session, now=utcnow())
        if count:
            logger.info("purged expired llm previews count=%s", count)
    except Exception:
        logger.exception("llm preview purge failed")


async def collect_alert_evidence(settings: Settings) -> None:
    """発火時の材料を集める（Issue #577）。評価と配信とは別のジョブで、通知を待たせない。

    取り消し（停止）はそのまま伝える（行は確定前のまま残り、次の起動で拾う）。
    """
    try:
        summary = await capture_alert_evidence(settings)
        if summary.expired or summary.first_stage or summary.failed or summary.second_stage:
            logger.info(
                "alert evidence run expired=%s first_stage=%s failed=%s second_stage=%s",
                summary.expired, summary.first_stage, summary.failed, summary.second_stage,
            )
    except Exception as exc:
        logger.error("alert evidence run failed error=%s", evidence_error_names(exc))


async def evaluate_alerts(settings: Settings) -> None:
    """全アラートルールを評価する。"""
    try:
        evaluator = AlertEvaluator(settings)
        await evaluator.evaluate_all()
    except Exception:
        logger.exception("alert evaluation job failed")


async def record_event_pattern_detections(settings: Settings) -> None:
    """障害パターンの検知を記録する（Issue #574）。アラートの評価とは独立に動く。"""
    try:
        await record_all_vcenters(settings)
    except Exception:
        logger.exception("event pattern detection record job failed")


async def deliver_alert_notifications(settings: Settings) -> None:
    """SMTP retries are independent of rule evaluation."""
    try:
        await deliver_notifications(settings)
    except Exception:
        logger.exception("alert notification delivery job failed")


async def deliver_alert_webhooks(settings: Settings) -> None:
    """Webhook の配送。メールとは別のジョブにし、互いを待たせない。"""
    try:
        await deliver_webhooks(settings)
    except asyncio.CancelledError:
        # 停止のとき（``_CANCELLED_AT_SHUTDOWN``）。ここから出すと、APScheduler が ERROR と
        # トレースバックで記録する。
        logger.info("webhook delivery cancelled for shutdown; unsent rows stay queued")
    except Exception:
        logger.exception("alert webhook delivery job failed")


async def run_web_research(settings: Settings) -> None:
    """高スコア event_type の WEB 事前調査を 1 サイクル実行する。"""
    try:
        await run_research_cycle(settings)
    except Exception:
        logger.exception("web research job failed")


async def run_daily_digest(settings: Settings) -> None:
    """設定 TZ の直前暦日を対象に日次ダイジェストを 1 件生成する。"""
    try:
        tz, _ = resolve_digest_timezone(settings)
        fr, to = zoned_yesterday_window(None, tz)
        async with session_scope(settings=settings) as session:
            row = await run_digest_once(
                session,
                kind="daily",
                from_utc=fr,
                to_utc=to,
                settings=settings,
            )
        logger.info(
            "digest created kind=daily id=%s period=%s..%s",
            row.id,
            fr.isoformat(),
            to.isoformat(),
        )
    except Exception:
        logger.exception("daily digest job failed")


async def run_weekly_digest(settings: Settings) -> None:
    """設定 TZ の日曜 0:00 始まりの直前暦週を対象に週次ダイジェストを 1 件生成する。"""
    try:
        tz, _ = resolve_digest_timezone(settings)
        fr, to = zoned_previous_week_window(None, tz)
        async with session_scope(settings=settings) as session:
            row = await run_digest_once(
                session,
                kind="weekly",
                from_utc=fr,
                to_utc=to,
                settings=settings,
            )
        logger.info(
            "digest created kind=weekly id=%s period=%s..%s",
            row.id,
            fr.isoformat(),
            to.isoformat(),
        )
    except Exception:
        logger.exception("weekly digest job failed")


async def run_monthly_digest(settings: Settings) -> None:
    """設定 TZ の直前暦月を対象に月次ダイジェストを 1 件生成する。"""
    try:
        tz, _ = resolve_digest_timezone(settings)
        fr, to = zoned_previous_calendar_month_window(None, tz)
        async with session_scope(settings=settings) as session:
            row = await run_digest_once(
                session,
                kind="monthly",
                from_utc=fr,
                to_utc=to,
                settings=settings,
            )
        logger.info(
            "digest created kind=monthly id=%s period=%s..%s",
            row.id,
            fr.isoformat(),
            to.isoformat(),
        )
    except Exception:
        logger.exception("monthly digest job failed")


def add_digest_cron_jobs(scheduler: AsyncIOScheduler, settings: Settings) -> None:
    """
    設定に応じて日次・週次・月次のダイジェスト cron ジョブだけを ``scheduler`` に登録する。

    ``poll_events`` 等とは独立している。
    """
    if settings.effective_digest_daily_enabled:
        scheduler.add_job(
            run_daily_digest,
            CronTrigger.from_crontab(settings.effective_digest_daily_cron),
            id="digest_daily",
            kwargs={"settings": settings},
            **_job_options_for_cron(),
        )
    if settings.digest_weekly_enabled:
        scheduler.add_job(
            run_weekly_digest,
            CronTrigger.from_crontab(settings.digest_weekly_cron),
            id="digest_weekly",
            kwargs={"settings": settings},
            **_job_options_for_cron(),
        )
    if settings.digest_monthly_enabled:
        scheduler.add_job(
            run_monthly_digest,
            CronTrigger.from_crontab(settings.digest_monthly_cron),
            id="digest_monthly",
            kwargs={"settings": settings},
            **_job_options_for_cron(),
        )


#: 停止のとき、実行中の定期ジョブの終わりを待つ上限（秒）。診断の停止の待ちと並べて待つ。
SCHEDULER_SHUTDOWN_TIMEOUT = 10.0
#: 取り消したジョブの後始末を待つ上限（秒）。通知の送信は、取り消されても送信中の 1 件を
#: 送りきろうとする（notification_outbox.py）。待ちきれないものは残したまま停止を進める。
_CANCEL_GRACE_SECONDS = 5.0
#: 停止のとき、終わりを待たずに取り消すジョブ。取り消されても DB の処理を途中で切らないものだけを入れる。
#: Webhook は、送信だけを取り消す（送信待ちの行が残り、起動の後に送り直す）。
_CANCELLED_AT_SHUTDOWN = frozenset({"deliver_alert_webhooks"})


class _DrainingAsyncIOExecutor(AsyncIOExecutor):
    """停止のときに、実行中のジョブの終わりを待てる ``AsyncIOExecutor``。

    元の ``shutdown`` は ``wait`` の値によらず実行中のジョブを取り消す。終わりを待つため、
    実行中のジョブをジョブ ID 付きで覚えておく。

    同期関数のジョブ（``run_in_executor``）は、取り消してもスレッドは止まらない。今の定期
    ジョブはすべてコルーチンなので、この経路は元の実装に合わせて残しているだけである。
    ジョブが自分で起こしたタスク（``AlarmPoller.poll`` の読み取りなど）は待たない。
    """

    def start(self, scheduler, alias):
        super().start(scheduler, alias)
        self._running: dict[asyncio.Future, str] = {}

    def _do_submit_job(self, job, run_times):
        # 元の実装に、ジョブ ID の記録とタスクの名前を足したもの。
        def callback(f):
            self._pending_futures.discard(f)
            self._running.pop(f, None)
            try:
                events = f.result()
            except BaseException:
                self._run_job_error(job.id, *sys.exc_info()[1:])
            else:
                self._run_job_success(job.id, events)

        if iscoroutinefunction_partial(job.func):
            coro = run_coroutine_job(job, job._jobstore_alias, run_times, self._logger.name)
            f = self._eventloop.create_task(coro, name=f"scheduled job {job.id}")
        else:
            f = self._eventloop.run_in_executor(
                None, run_job, job, job._jobstore_alias, run_times, self._logger.name
            )
        f.add_done_callback(callback)
        self._pending_futures.add(f)
        self._running[f] = job.id

    async def drain(self, timeout: float) -> None:
        """実行中のジョブを ``timeout`` 秒まで待ち、終わらないものは取り消して後始末を待つ。"""
        running = dict(self._running)
        if not running:
            return
        for f, job_id in running.items():
            if job_id in _CANCELLED_AT_SHUTDOWN:
                f.cancel()
        _, pending = await asyncio.wait(running, timeout=timeout)
        for f in pending:
            logger.warning(
                "scheduled job did not finish before shutdown; cancelling job=%s", running[f]
            )
            f.cancel()
        if pending:
            # 取り消しの後始末（ロールバックなど）を、ループが動いているうちに済ませる。
            _, stuck = await asyncio.wait(pending, timeout=_CANCEL_GRACE_SECONDS)
            for f in stuck:
                logger.warning(
                    "scheduled job is still cleaning up after cancellation; not waiting job=%s",
                    running[f],
                )


def new_scheduler() -> AsyncIOScheduler:
    """停止のときに実行中のジョブを待てる ``AsyncIOScheduler`` を作る。"""
    return AsyncIOScheduler(executors={"default": _DrainingAsyncIOExecutor()})


def setup_scheduler(app: "FastAPI", settings: Settings, *, registry=None) -> AsyncIOScheduler:
    """APScheduler に定期ジョブを登録し、``app.state.scheduler`` に格納する。

    Args:
        app: スケジューラ参照を保持する FastAPI アプリ。
        settings: ジョブへ渡すアプリ設定。

    Returns:
        起動済みの ``AsyncIOScheduler``。
    """
    scheduler = new_scheduler()

    if registry is None:
        registry = build_collector_registry(settings)
        set_collector_registry(registry)
    for registration in registry.enabled():
        assert registration.config is not None
        interval = registration.config.interval_seconds
        scheduler.add_job(
            run_registered_collector,
            "interval",
            seconds=interval,
            id=_collector_job_id(registration.plugin_id),
            kwargs={"settings": settings, "plugin_id": registration.plugin_id},
            **_job_options_for_interval(interval),
        )
    if settings.scheduler_enabled and settings.inventory_sync_enabled:
        interval = settings.inventory_sync_interval_seconds
        scheduler.add_job(
            sync_inventory,
            "interval",
            seconds=interval,
            id="inventory_sync",
            kwargs={"settings": settings},
            **_job_options_for_interval(interval),
        )
    # ホストごとのマウントの状態（Issue #562 の PR E1）。600 秒の同期とは別のジョブで、
    # 読み取りの間は vCenter ごとのロックを持たない。
    if storage_mount_enabled(settings):
        interval = settings.storage_mount_interval_seconds
        scheduler.add_job(
            sync_storage_mounts,
            "interval",
            seconds=interval,
            id="storage_mount_sync",
            kwargs={"settings": settings},
            **_job_options_for_interval(interval),
        )
    # データストアと LUN の対応・NFS の接続先（Issue #562 の PR C）。マウントのジョブとも別のジョブ。
    if storage_mapping_enabled(settings):
        interval = settings.storage_mapping_interval_seconds
        scheduler.add_job(
            sync_storage_mapping,
            "interval",
            seconds=interval,
            id="storage_mapping_sync",
            kwargs={"settings": settings},
            **_job_options_for_interval(interval),
        )
    # LUN とパス（Issue #562 の PR E2a）。既定で無効。light の間隔で動き、時期が来たホストだけ full を読む。
    if storage_paths_enabled(settings):
        interval = settings.storage_paths_interval_seconds
        scheduler.add_job(
            sync_storage_paths,
            "interval",
            seconds=interval,
            id="storage_paths_sync",
            kwargs={"settings": settings},
            **_job_options_for_interval(interval),
        )
    # アラームとタスクは同じ子プロセスで読む。どちらかが有効なら動き、有効な方だけを読む。
    if settings.scheduler_enabled and (
        settings.alarms_enabled or settings.running_tasks_enabled
    ):
        poller = AlarmPoller(settings)
        app.state.alarm_poller = poller
        scheduler.add_job(
            poller.poll,
            "interval",
            id="poll_vcenter_alarms",
            seconds=ALARM_INTERVAL_SECONDS,
            next_run_time=utcnow(),
            **_job_options_for_interval(ALARM_INTERVAL_SECONDS),
        )
    if settings.scheduler_enabled and settings.baseline_enabled:
        scheduler.add_job(
            rollup_hourly,
            "interval",
            id="baseline_rollup",
            seconds=ROLLUP_INTERVAL_SECONDS,
            next_run_time=utcnow(),
            kwargs={"settings": settings},
            **_job_options_for_interval(ROLLUP_INTERVAL_SECONDS),
        )
    if settings.effective_metric_staleness_window_seconds <= settings.perf_sample_interval_seconds:
        logger.warning(
            "metric_staleness_window_seconds=%s は収集の間隔（perf_sample_interval_seconds=%s）以下です。"
            "メトリクスのアラートが、次の点が届くまでのあいだ stale になり、発火と行き来します",
            settings.effective_metric_staleness_window_seconds,
            settings.perf_sample_interval_seconds,
        )
    scheduler.add_job(
        evaluate_alerts,
        "interval",
        seconds=settings.alert_eval_interval_seconds,
        id="evaluate_alerts",
        kwargs={"settings": settings},
        **_job_options_for_interval(settings.alert_eval_interval_seconds),
    )
    if settings.detection_record_interval_seconds > 0:
        interval = settings.detection_record_interval_seconds
        if settings.detection_record_window_minutes <= 60:
            logger.warning(
                "detection_record_window_minutes=%s は 60 分以下です。窓の前に始まった続きの検知が延びにくくなります",
                settings.detection_record_window_minutes,
            )
        scheduler.add_job(
            record_event_pattern_detections,
            "interval",
            seconds=interval,
            id="record_event_pattern_detections",
            kwargs={"settings": settings},
            **_job_options_for_interval(interval),
        )
    scheduler.add_job(
        deliver_alert_notifications,
        "interval",
        seconds=settings.alert_delivery_interval_seconds,
        id="deliver_alert_notifications",
        kwargs={"settings": settings},
        **_job_options_for_interval(settings.alert_delivery_interval_seconds),
    )
    # 送り先の設定が無くても回す（設定から消えた送り先の行を終わらせるため）。行が無ければ問い合わせ 1 本で終わる。
    scheduler.add_job(
        deliver_alert_webhooks,
        "interval",
        seconds=settings.alert_delivery_interval_seconds,
        id="deliver_alert_webhooks",
        kwargs={"settings": settings},
        **_job_options_for_interval(settings.alert_delivery_interval_seconds),
    )
    purge_interval_seconds = settings.purge_interval_hours * 3600
    scheduler.add_job(
        purge_retention,
        "interval",
        hours=settings.purge_interval_hours,
        id="purge_metrics",
        kwargs={"settings": settings},
        **_job_options_for_interval(purge_interval_seconds),
    )
    # 期限切れのプレビューの一時保存（Issue #555）。保持期間の削除（既定 6 時間ごと）とは別に、
    # 期限から 1 分以内に消すため 60 秒ごとに回し、起動直後にも 1 回回す。
    scheduler.add_job(
        purge_llm_previews,
        "interval",
        seconds=PREVIEW_PURGE_INTERVAL_SECONDS,
        id="purge_llm_previews",
        next_run_time=utcnow(),
        kwargs={"settings": settings},
        **_job_options_for_interval(PREVIEW_PURGE_INTERVAL_SECONDS),
    )
    # 発火時の材料（Issue #577）。期限切れも pending も無ければ読み取りの問い合わせ 2 本だけで終わり、
    # 書き込みのトランザクションは始めない（SQLite の書き込みのロックを取らない）。
    scheduler.add_job(
        collect_alert_evidence,
        "interval",
        seconds=ALERT_EVIDENCE_INTERVAL_SECONDS,
        id="collect_alert_evidence",
        kwargs={"settings": settings},
        **_job_options_for_interval(ALERT_EVIDENCE_INTERVAL_SECONDS),
    )
    scheduler.add_job(
        log_pattern_backfill,
        "interval",
        seconds=300,
        id="log_pattern_backfill",
        kwargs={"settings": settings},
        **_job_options_for_interval(300),
    )
    if build_search_provider(settings) is not None:
        scheduler.add_job(
            run_web_research,
            "interval",
            seconds=settings.research_interval_seconds,
            id="web_research",
            kwargs={"settings": settings},
            **_job_options_for_interval(settings.research_interval_seconds),
        )
    add_digest_cron_jobs(scheduler, settings)
    scheduler.start()
    app.state.scheduler = scheduler
    return scheduler


def reconcile_collector_jobs(scheduler, settings: Settings, registry) -> dict[str, list[str]]:
    """レジストリの新世代に合わせてコレクタジョブを差分更新する。

    ``setup_scheduler`` はジョブを一度だけ登録するため、レジストリをホットスワップしても
    ジョブ集合は自動では追従しない。リロード時に本関数で追加・削除・interval 変更を反映する。

    Args:
        scheduler: 稼働中の ``AsyncIOScheduler``。
        settings: ジョブへ渡すアプリ設定。
        registry: 新世代の ``CollectorRegistry``。

    Returns:
        ``added`` / ``removed`` / ``rescheduled`` の plugin_id 一覧。
    """
    desired = {
        _collector_job_id(registration.plugin_id): registration
        for registration in registry.enabled()
        if registration.config is not None
    }
    existing = {
        job.id: job for job in scheduler.get_jobs() if _is_collector_job_id(job.id)
    }

    changes: dict[str, list[str]] = {"added": [], "removed": [], "rescheduled": []}

    for job_id in existing.keys() - desired.keys():
        scheduler.remove_job(job_id)
        changes["removed"].append(job_id)

    for job_id, registration in desired.items():
        interval = registration.config.interval_seconds
        job = existing.get(job_id)
        if job is None:
            scheduler.add_job(
                run_registered_collector,
                "interval",
                seconds=interval,
                id=job_id,
                kwargs={"settings": settings, "plugin_id": registration.plugin_id},
                **_job_options_for_interval(interval),
            )
            changes["added"].append(registration.plugin_id)
            continue
        if getattr(job.trigger, "interval", None) != timedelta(seconds=interval):
            scheduler.reschedule_job(job_id, trigger="interval", seconds=interval)
            changes["rescheduled"].append(registration.plugin_id)

    return changes


async def shutdown_scheduler(
    app: "FastAPI", *, timeout: float = SCHEDULER_SHUTDOWN_TIMEOUT
) -> None:
    """``app.state.scheduler`` があれば、実行中のジョブを待ってから止める。

    新しいジョブを始めないよう先に一時停止し、実行中のジョブを ``timeout`` 秒まで待つ。
    終わらないジョブはジョブ ID をログに残して取り消し、後始末を最大
    ``_CANCEL_GRACE_SECONDS`` 秒待つ。

    Args:
        app: ``setup_scheduler`` で scheduler を登録した FastAPI アプリ。
        timeout: 実行中のジョブを待つ上限（秒）。
    """
    sched = getattr(app.state, "scheduler", None)
    if sched is None:
        return
    sched.pause()
    try:
        for executor in sched._executors.values():
            if isinstance(executor, _DrainingAsyncIOExecutor):
                await executor.drain(timeout)
    finally:
        sched.shutdown(wait=False)
    # AsyncIOScheduler.shutdown は停止を次のループの回に回すので、済ませてから戻る。
    await asyncio.sleep(0)
