"""Execution and persistence boundary for collector plugins."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic
from typing import Any

from sqlalchemy import select

from vcenter_event_assistant_plugin_api import (
    CollectionBatch,
    CollectionContext,
    VCenterTarget,
)
from vcenter_event_assistant_plugin_api.validation import (
    BatchValidationError,
    check_batch,
    raise_for_issues,
    usable_event_range,
)

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.collection_deadline import collection_deadline
from vcenter_event_assistant.collectors.connection import (
    VCENTER_HTTPS_REQUIRED,
    RequestDeadline,
    VCenterProtocolPolicyError,
    connect_vcenter,
    disconnect,
)
from vcenter_event_assistant.db.models import (
    CollectorRunState,
    IngestionState,
    MetricSample,
    LogRecord,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins.registry import CollectorRegistration
from vcenter_event_assistant.plugins.remote import (
    CollectorWorkerError,
    RemoteCollectorPlugin,
)
from vcenter_event_assistant.plugins.wire import ConnectionParams
from vcenter_event_assistant.services.baseline.dirty import DirtyKey, dirty_keys, upsert_dirty_hours
from vcenter_event_assistant.services.baseline.spans import record_event_range
from vcenter_event_assistant.services.collector_runs import MAX_ERROR_TYPE, record_collector_run
from vcenter_event_assistant.services.ingestion import _insert_on_conflict_do_nothing, persist_events
from vcenter_event_assistant.services.log_patterns.ledger import LOG_PATTERN_RETURNING, update_ledger
from vcenter_event_assistant.services.log_patterns.masking import (
    MASK_VERSION, UNPARSED, mask_message, pattern_key,
)
from vcenter_event_assistant.services.ssh_management import LegacySSHPathError
from vcenter_event_assistant.settings import Settings

_locks: dict[tuple[str, str], asyncio.Lock] = {}
_limiter: asyncio.Semaphore | None = None
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CollectorRunResult:
    plugin_id: str
    status: str
    events_inserted: int = 0
    metrics_inserted: int = 0
    error: str | None = None
    logs_inserted: int = 0


async def drain_collector_runs(plugin_ids: set[str]) -> None:
    """Wait until currently running calls for a registry generation release their locks."""
    active = [
        lock
        for (plugin_id, _), lock in tuple(_locks.items())
        if plugin_id in plugin_ids and lock.locked()
    ]
    for lock in active:
        await lock.acquire()
        lock.release()


#: 例外メッセージを ``error_message`` として表に出してよい型。
#:
#: ``plugins.worker._SAFE_DETAIL_TYPES`` と同じ基準（メッセージが import 機構か
#: コード自身からのみ生成され、認証情報・サーバ応答・扱っているデータを含みえない）で選ぶ。
#: ``KeyError`` のようにメッセージがデータそのものになる型は含めない（``LookupError`` を
#: そのまま載せると ``KeyError`` まで通ってしまう）。
#:
#: これはインプロセスで動く組み込みコレクタ用であり、外部プラグインは
#: ``CollectorWorkerError.detail`` の経路を通る（ワーカー側で同じ判定を済ませている）。
_SAFE_DETAIL_TYPES: tuple[type[BaseException], ...] = (
    ImportError,
    NotImplementedError,
    # メッセージは静的な文言と、manifest で宣言されたメトリクスキーだけから作られる。
    # vCenter 由来のデータ（エンティティ名や値）は warning 側にしか入れていない。
    BatchValidationError,
)


def is_vcenter_protocol_policy_error(exc: BaseException) -> bool:
    return type(exc) is VCenterProtocolPolicyError or (
        isinstance(exc, CollectorWorkerError)
        and str(exc) == VCenterProtocolPolicyError.__name__
        and exc.detail == VCENTER_HTTPS_REQUIRED
    )


def _safe_error(exc: BaseException) -> str:
    """`CollectorRunState.error_message` に載せる文字列を作る。

    詳細な例外文言は認証情報やレスポンス本文を含みうるため、既定では型名と定型句だけを
    返す。ただし型名すら分からないと運用者が何も追えないため、ワーカー越しの失敗では
    プラグイン側の型名を、さらに安全だと分かっている型ではメッセージも通す。
    完全な情報はコレクタワーカーの stderr にある。
    """
    if is_vcenter_protocol_policy_error(exc):
        return VCENTER_HTTPS_REQUIRED
    if isinstance(exc, LegacySSHPathError):
        return str(exc)
    if isinstance(exc, CollectorWorkerError):
        # str(exc) はワーカーが返したプラグイン側の例外型名。
        plugin_error = str(exc) or type(exc).__name__
        if exc.detail:
            return f"{plugin_error}: {exc.detail}"[:1000]
        return f"{plugin_error}: collector execution failed"
    if isinstance(exc, _SAFE_DETAIL_TYPES):
        detail = str(exc).strip()
        if detail:
            return f"{type(exc).__name__}: {detail}"[:1000]
    return f"{type(exc).__name__}: collector execution failed"


def _error_type(exc: BaseException) -> str:
    """実行の履歴の ``error_type`` に載せる型の名前（例外の文言は含めない）。

    多くの型では :func:`_safe_error` の ``型名: ...`` の型名と同じになる。ただし、
    ``_safe_error`` が型名なしの日本語の文言を返す 2 つ（HTTPS が要る vCenter の
    ``VCenterProtocolPolicyError`` と、古い SSH の参照の ``LegacySSHPathError``）でも、ここでは
    型名を返す。ワーカー越しの失敗はプラグイン側の型名（またはワーカーの定型句）で、
    ``CollectorWorkerError`` そのものではなく、``detail`` も含めない。列の長さ
    （``MAX_ERROR_TYPE``）で切る。
    """
    if is_vcenter_protocol_policy_error(exc):
        name = VCenterProtocolPolicyError.__name__
    elif isinstance(exc, CollectorWorkerError):
        name = str(exc) or type(exc).__name__
    else:
        name = type(exc).__name__
    return name[:MAX_ERROR_TYPE]


def _connection_params(vcenter: VCenter, settings: Settings) -> ConnectionParams:
    """インプロセス実行とワーカーへの転送で共有する接続パラメータ。"""
    return ConnectionParams(
        host=vcenter.host,
        protocol=vcenter.protocol,
        port=vcenter.port,
        username=vcenter.username,
        password=vcenter.password,
        verify_ssl=vcenter.verify_ssl,
        proxy_url=settings.vcenter_http_proxy,
        ca_bundle_path=settings.vcenter_ca_bundle,
    )


def _disconnect_within(si: Any, seconds: float, source: str) -> None:
    """``seconds`` 秒で必ず終わる切断。失敗しても例外にせず、先に集めた行を失わせない。"""
    started = monotonic()
    try:
        with RequestDeadline(si._stub, seconds):
            disconnect(si)
    except Exception as exc:
        logger.warning("collector disconnect failed %s error=%s", source, type(exc).__name__)
    else:
        # pyVim の Disconnect は中の例外を捨てるので、ログアウトが切れたことは経過で見分ける。
        if monotonic() - started >= seconds:
            logger.warning("collector disconnect timed out %s limit_seconds=%.1f", source, seconds)


def _open_collector_connection(
    registration: CollectorRegistration, params: ConnectionParams, vcenter_id: Any
):
    """コレクタに渡す接続。``disconnect_limit`` を持つ組み込みのコレクタだけ、切断に上限を付ける。"""
    assert registration.config is not None
    limit = getattr(registration.plugin, "disconnect_limit", None)
    return _open_connection(
        params,
        disconnect_seconds=None if limit is None else limit(registration.config.values),
        source=f"plugin_id={registration.plugin_id} vcenter_id={vcenter_id}",
    )


@asynccontextmanager
async def _open_connection(
    params: ConnectionParams, *, disconnect_seconds: float | None = None, source: str = ""
):
    si = await asyncio.to_thread(
        connect_vcenter,
        host=params.host,
        protocol=params.protocol,
        port=params.port,
        username=params.username,
        password=params.password,
        proxy_url=params.proxy_url,
        verify_ssl=params.verify_ssl,
        ca_bundle_path=params.ca_bundle_path,
    )
    try:
        yield si
    finally:
        if disconnect_seconds is None:
            await asyncio.to_thread(disconnect, si)
        else:
            await asyncio.to_thread(_disconnect_within, si, disconnect_seconds, source)


async def _state_row(
    session, vcenter_id, registration: CollectorRegistration
) -> CollectorRunState:
    result = await session.execute(
        select(CollectorRunState).where(
            CollectorRunState.vcenter_id == vcenter_id,
            CollectorRunState.collector_id == registration.plugin_id,
        )
    )
    row = result.scalar_one_or_none()
    if row is None:
        row = CollectorRunState(
            vcenter_id=vcenter_id, collector_id=registration.plugin_id, status="idle"
        )
        session.add(row)
        await session.flush()
    if registration.plugin is not None:
        row.collector_version = registration.plugin.manifest.version
    return row


async def _mark_started(
    settings: Settings, vcenter_id, registration: CollectorRegistration, started_at: datetime,
) -> None:
    async with session_scope(settings=settings) as session:
        row = await _state_row(session, vcenter_id, registration)
        row.status = "running"
        row.last_started_at = started_at
        row.error_message = None


async def _mark_failed(
    settings: Settings, vcenter_id, registration: CollectorRegistration, error: str
) -> None:
    async with session_scope(settings=settings) as session:
        row = await _state_row(session, vcenter_id, registration)
        row.status = "failed"
        row.last_failure_at = datetime.now(timezone.utc)
        row.error_message = error


def _validate_batch(
    registration: CollectorRegistration, batch: CollectionBatch
) -> None:
    """バッチを受理するかを決める。

    規則そのものは plugin-api 側にあり、プラグイン作者も同じ関数を呼べる。
    二重実装にしないことで、作者が手元で見る判定と本番の判定が必ず一致する。
    """
    assert registration.plugin is not None
    issues = check_batch(registration.plugin.manifest, batch)
    raise_for_issues(issues)

    # warning は受理を妨げないが、放置すると静かにデータが失われる（列長超過、
    # vmware_key の 32 bit 範囲外、バッチ内の重複排除キー衝突）。運用者が気づけるよう
    # ログにだけ出す。
    warnings = [issue for issue in issues if issue.severity == "warning"]
    if warnings:
        logger.warning(
            "collector batch has %d warning(s) plugin_id=%s: %s",
            len(warnings),
            registration.plugin_id,
            "; ".join(f"{issue.code}({issue.kind}[{issue.index}])" for issue in warnings[:10]),
        )


async def _persist_batch(
    settings: Settings,
    vcenter_id,
    registration: CollectorRegistration,
    batch: CollectionBatch,
) -> tuple[int, int, int]:
    assert registration.plugin is not None
    log_patterns = []
    for record in batch.logs:
        template = mask_message(record.message)
        log_patterns.append((record, pattern_key(record.log_kind, template), template))

    async with session_scope(settings=settings) as session:
        # 平常時との比較の印は、3 種類をまとめて最後に 1 回で付ける（ロックの順をキーの順に揃える）。
        dirty: set[DirtyKey] = set()
        # 取りきった範囲は、イベントを書く前に記録する（範囲の行のロックで、同じコレクタの取り込みを直列にする）。
        event_range = usable_event_range(registration.plugin.manifest, batch)
        if event_range is not None:
            dirty |= await record_event_range(
                session, settings, vcenter_id, registration.plugin_id, event_range, now=utcnow(),
            )
        events_inserted = await persist_events(
            session, vcenter_id, registration.plugin_id, batch.events, settings=settings, dirty=dirty,
        ) if batch.events else 0
        metrics_inserted = 0
        metrics_inserted_at = []
        for sample in batch.metrics:
            result = await _insert_on_conflict_do_nothing(
                session,
                MetricSample,
                {
                    "collector_id": registration.plugin_id,
                    "vcenter_id": vcenter_id,
                    "sampled_at": as_utc(sample.sampled_at),
                    "entity_type": sample.entity_type,
                    "entity_moid": sample.entity_moid,
                    "entity_name": sample.entity_name,
                    "metric_key": sample.metric_key,
                    "value": sample.value,
                },
                index_elements=[
                    "vcenter_id",
                    "sampled_at",
                    "entity_moid",
                    "metric_key",
                ],
            )
            if result.rowcount:
                metrics_inserted += result.rowcount
                metrics_inserted_at.append(sample.sampled_at)
        dirty |= dirty_keys(settings, vcenter_id, "metric", metrics_inserted_at)
        inserted_logs = []
        templates: dict[str, str] = {}
        unparsed = 0
        started_at = utcnow()
        for record, key, template in log_patterns:
            occurred_at = as_utc(record.occurred_at) if record.occurred_at is not None else None
            collected_at = as_utc(record.collected_at)
            result = await _insert_on_conflict_do_nothing(
                session, LogRecord,
                {
                    "vcenter_id": vcenter_id, "collector_id": registration.plugin_id,
                    "source_id": record.source_id, "host": record.host, "log_kind": record.log_kind,
                    "file_generation": record.file_generation, "byte_offset": record.byte_offset,
                    "occurred_at": occurred_at, "collected_at": collected_at,
                    "effective_at": occurred_at or collected_at,
                    "severity": record.severity, "message": record.message,
                    "pattern_key": key, "pattern_version": MASK_VERSION,
                },
                index_elements=[
                    "vcenter_id", "collector_id", "source_id", "log_kind", "file_generation", "byte_offset",
                ],
                returning=LOG_PATTERN_RETURNING,
            )
            row = result.one_or_none()
            if row is not None:
                inserted_logs.append(row)
                templates[key] = template
                unparsed += template == UNPARSED
        logs_inserted = len(inserted_logs)
        dirty |= dirty_keys(settings, vcenter_id, "log", (row.effective_at for row in inserted_logs))
        await upsert_dirty_hours(session, dirty)
        if unparsed:
            logger.warning(
                "log pattern masking failed count=%d plugin_id=%s vcenter_id=%s",
                unparsed, registration.plugin_id, vcenter_id,
            )
        if batch.next_cursor is not None:
            state_result = await session.execute(
                select(IngestionState).where(
                    IngestionState.vcenter_id == vcenter_id,
                    IngestionState.kind == registration.plugin_id,
                )
            )
            state = state_result.scalar_one_or_none()
            if state is None:
                state = IngestionState(
                    vcenter_id=vcenter_id, kind=registration.plugin_id
                )
                session.add(state)
            state.cursor_value = batch.next_cursor
        run_state = await _state_row(session, vcenter_id, registration)
        run_state.status = "ok"
        run_state.last_success_at = datetime.now(timezone.utc)
        run_state.events_inserted = events_inserted
        run_state.metrics_inserted = metrics_inserted
        run_state.logs_inserted = logs_inserted
        run_state.error_message = None
        await update_ledger(session, inserted_logs, templates, started_at=started_at)
        return events_inserted, metrics_inserted, logs_inserted


async def run_collector_for_vcenter(
    settings: Settings, registration: CollectorRegistration, vcenter_id
) -> CollectorRunResult:
    global _limiter
    if (
        registration.plugin is None
        or registration.config is None
        or registration.status != "enabled"
    ):
        return CollectorRunResult(
            registration.plugin_id, "failed", error=registration.error
        )
    key = (registration.plugin_id, str(vcenter_id))
    lock = _locks.setdefault(key, asyncio.Lock())
    if lock.locked():
        return CollectorRunResult(
            registration.plugin_id, "skipped", error="already running"
        )
    if _limiter is None:
        _limiter = asyncio.Semaphore(settings.ingestion_concurrency)
    async with lock, _limiter:
        started_at = utcnow()
        await _mark_started(settings, vcenter_id, registration, started_at)
        truncated = False
        error_type: str | None = None
        try:
            async with session_scope(settings=settings) as session:
                vc = (
                    await session.execute(
                        select(VCenter).where(VCenter.id == vcenter_id)
                    )
                ).scalar_one()
                state = (
                    await session.execute(
                        select(IngestionState).where(
                            IngestionState.vcenter_id == vcenter_id,
                            IngestionState.kind == registration.plugin_id,
                        )
                    )
                ).scalar_one_or_none()
                params = _connection_params(vc, settings)
                context = CollectionContext(
                    target=VCenterTarget(
                        vc.id,
                        vc.name,
                        vc.host,
                        vc.protocol,
                        vc.port,
                        vc.username,
                        vc.verify_ssl,
                    ),
                    config=registration.config.values,
                    previous_cursor=state.cursor_value if state else None,
                    open_vcenter_connection=lambda: _open_collector_connection(registration, params, vcenter_id),
                    mock_mode=settings.mock_mode,
                )
            # 収集は DB セッションの外で行う。外部プラグインは timeout まで走りうるため、
            # その間 DB 接続を占有させない。
            timeout_seconds = registration.config.timeout_seconds
            from dataclasses import replace
            from vcenter_event_assistant.services.ssh_management import materialize_ssh
            remote = isinstance(registration.plugin, RemoteCollectorPlugin)
            worker_files: dict[str, str] | None = {} if remote and settings.plugin_service_socket_dir else None
            async with materialize_ssh(
                settings, dict(context.config), registration.plugin.manifest.configuration_schema,
                vcenter_id, worker_files=worker_files,
            ) as resolved:
                context = replace(context, config=resolved)
                if isinstance(registration.plugin, RemoteCollectorPlugin):
                    # ワーカーが自前でタイムアウトを監視し、超過時はプロセスごと kill する。
                    batch = await registration.plugin.collect_with_connection(
                        context, params, timeout=timeout_seconds, worker_files=worker_files,
                    )
                else:
                    token = collection_deadline.set(monotonic() + timeout_seconds)
                    try:
                        async with asyncio.timeout(timeout_seconds):
                            batch = await registration.plugin.collect(context)
                    finally:
                        collection_deadline.reset(token)
            _validate_batch(registration, batch)
            events, metrics, logs = await _persist_batch(
                settings, vcenter_id, registration, batch
            )
            truncated = batch.truncated is True
            result = CollectorRunResult(registration.plugin_id, "ok", events, metrics, logs_inserted=logs)
        except Exception as exc:
            logger.exception(
                "collector execution failed plugin_id=%s vcenter_id=%s",
                registration.plugin_id,
                vcenter_id,
            )
            error = _safe_error(exc)
            error_type = _error_type(exc)
            await _mark_failed(settings, vcenter_id, registration, error)
            result = CollectorRunResult(registration.plugin_id, "failed", error=error)
        # 履歴は収集のデータと別のトランザクションで書く（書き込みの失敗で収集を巻き戻さない）。
        # try の外に置き、履歴の失敗が収集の失敗として記録されないようにする。
        await record_collector_run(
            settings,
            vcenter_id=vcenter_id,
            collector_id=registration.plugin_id,
            collector_version=registration.plugin.manifest.version,
            started_at=started_at,
            finished_at=utcnow(),
            status="ok" if result.status == "ok" else "failed",
            events_inserted=result.events_inserted,
            metrics_inserted=result.metrics_inserted,
            logs_inserted=result.logs_inserted,
            truncated=truncated,
            error_type=error_type,
            error_message=result.error,
        )
        return result
