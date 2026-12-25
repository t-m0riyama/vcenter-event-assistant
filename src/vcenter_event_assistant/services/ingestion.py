"""Persist collected events and metrics."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import exists, delete, null, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from vcenter_event_assistant_plugin_api import EventEntityInput, EventInput, limits
from vcenter_event_assistant_plugin_api.vmware import entity_priority

from vcenter_event_assistant.collectors.events import fetch_events_blocking
from vcenter_event_assistant.collectors.perf import sample_hosts_blocking
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertDelivery,
    AlertHistory,
    AlertNotificationOutbox,
    AlertState,
    DigestRecord,
    EventEntity,
    EventPatternDetectionRecord,
    EventPatternRecordCursor,
    EventRecord,
    Incident,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
    IngestionState,
    MetricSample,
    VCenter,
    VCenterAlarmInterval,
)
from vcenter_event_assistant.mocks.mock_collectors import (
    fetch_mock_events_blocking,
    sample_mock_hosts_blocking,
)
from vcenter_event_assistant.plugins.builtin import EventsCollector, _event
from vcenter_event_assistant.rules.notable import clamp_notable_total, score_event
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.services.baseline.dirty import DirtyKey, dirty_keys, mark_dirty_hours, upsert_dirty_hours
from vcenter_event_assistant.services.event_patterns.record_bound import recording_lower_bound, remember_event_purge
from vcenter_event_assistant.services.event_scores import load_event_score_delta_map
from vcenter_event_assistant.settings import Settings


logger = logging.getLogger(__name__)


async def _insert_on_conflict_do_nothing(
    session: AsyncSession,
    model: type[Any],
    values: dict[str, Any],
    *,
    index_elements: list[str],
    returning: tuple[Any, ...] = (),
):
    """PostgreSQL / SQLite 向け INSERT ... ON CONFLICT DO NOTHING を実行する。"""
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    else:
        from sqlalchemy.dialects.sqlite import insert as dialect_insert

    stmt = dialect_insert(model).values(**values).on_conflict_do_nothing(
        index_elements=index_elements
    )
    if returning:
        stmt = stmt.returning(*returning)
    return await session.execute(stmt)


def _within_limit(value: str | None, limit: int) -> str | None:
    return value if isinstance(value, str) and len(value) <= limit else None


def _event_arguments_for_storage(event: EventInput) -> tuple[dict[str, Any] | None, bool | None]:
    """引数を上限に収める。プラグインの値が JSON にできなくても、行の挿入を失敗させない。

    引数が無く、切った印も無ければ両方 ``None``。組でないものは捨て、捨てたことを「切った」として
    記録する。プラグインやワーカーが先に切った印（``arguments_truncated``）も引き継ぐ。
    """
    raw = event.arguments if isinstance(event.arguments, (tuple, list)) else ()
    marked = event.arguments_truncated is True
    if not raw and not marked:
        return None, None
    pairs = [(pair[0], pair[1]) for pair in raw if isinstance(pair, (tuple, list)) and len(pair) == 2]
    arguments, truncated = limits.fit_event_arguments(pairs)
    return arguments, truncated or len(pairs) != len(raw) or marked


def _event_entities_for_storage(
    event: EventInput, entity_moid: str | None,
) -> tuple[EventEntityInput, ...]:
    """子の型・列長・重複を整え、残った対象で主な対象の指定を補正する。"""
    entities: dict[tuple[str, int], EventEntityInput] = {}
    for entity in event.entities:
        role = entity.role
        if not isinstance(role, str) or not 1 <= len(role) <= limits.MAX_EVENT_ENTITY_ROLE:
            logger.warning("discarded event entity with invalid role: vmware_key=%s", event.vmware_key)
            continue
        position = entity.position
        if not isinstance(position, int) or isinstance(position, bool) or not 0 <= position <= 2**31 - 1:
            logger.warning("discarded event entity with invalid position: vmware_key=%s", event.vmware_key)
            continue
        key = (role, position)
        if key in entities:
            continue
        entities[key] = replace(
            entity,
            entity_moid=_within_limit(entity.entity_moid, limits.MAX_ENTITY_MOID),
            entity_type=_within_limit(entity.entity_type, limits.MAX_EVENT_ENTITY_TYPE),
            entity_name=limits.truncate(entity.entity_name, limits.MAX_ENTITY_NAME)
            if isinstance(entity.entity_name, str) else None,
            is_primary=bool(entity.is_primary),
        )

    if not entities or sum(entity.is_primary for entity in entities.values()) == 1:
        return tuple(entities.values())

    if entity_moid:
        candidates: Iterable[EventEntityInput] = (entity for entity in entities.values() if entity.entity_moid == entity_moid)
    elif event.entity_name is not None:
        candidates = (entity for entity in entities.values() if entity.entity_name == event.entity_name)
    else:
        candidates = iter(())
    primary = min(candidates, key=entity_priority, default=None)
    return tuple(replace(entity, is_primary=entity is primary) for entity in entities.values())


async def persist_events(
    session: AsyncSession,
    vcenter_id: UUID,
    collector_id: str,
    events: Iterable[EventInput],
    *,
    settings: Settings,
    dirty: set[DirtyKey] | None = None,
) -> int:
    """イベントを 1 行ずつ入れ、新規イベントの対象だけをまとめて保存する。

    入れた行の時間帯には、同じトランザクションで平常時との比較の数え直しの印を付ける。
    ``dirty`` を渡したときは、印を付けずにキーをそこへ足す（呼び出し側がほかの印とまとめて付ける）。
    """
    deltas = await load_event_score_delta_map(session)
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    insert_event = insert(EventRecord).on_conflict_do_nothing(
        index_elements=["vcenter_id", "collector_id", "vmware_key"],
    ).returning(EventRecord.id)

    inserted = 0
    inserted_at: list[datetime] = []
    entity_rows: list[dict[str, Any]] = []
    for event in events:
        notable = score_event(
            event_type=event.event_type,
            severity=event.severity,
            message=event.message,
        )
        entity_moid = _within_limit(event.entity_moid, limits.MAX_ENTITY_MOID)
        arguments, arguments_truncated = _event_arguments_for_storage(event)
        event_id = await session.scalar(insert_event.values(
            collector_id=collector_id,
            vcenter_id=vcenter_id,
            # SQLite は時刻を UTC に直さずに書くので、印の時間帯と行の位置がずれないよう UTC に揃える。
            occurred_at=as_utc(event.occurred_at),
            event_type=event.event_type,
            message=event.message,
            severity=event.severity,
            user_name=event.user_name,
            entity_name=event.entity_name,
            entity_type=event.entity_type,
            entity_moid=entity_moid,
            vmware_key=event.vmware_key,
            chain_id=event.chain_id,
            notable_score=clamp_notable_total(notable.score, deltas.get(event.event_type, 0)),
            notable_tags=notable.tags,
            arguments=arguments,
            arguments_truncated=arguments_truncated,
            fault_type=_within_limit(event.fault_type, limits.MAX_FAULT_TYPE),
        ))
        if event_id is None:
            continue
        inserted += 1
        inserted_at.append(event.occurred_at)
        entity_rows.extend({
            "event_id": event_id,
            "vcenter_id": vcenter_id,
            "role": entity.role,
            "position": entity.position,
            "is_primary": entity.is_primary,
            "entity_type": entity.entity_type,
            "entity_moid": entity.entity_moid,
            "entity_name": entity.entity_name,
        } for entity in _event_entities_for_storage(event, entity_moid))

    if entity_rows:
        # 1 行分の文を executemany で実行し、SQLite のバインド変数上限を避ける。
        stmt = insert(EventEntity.__table__).on_conflict_do_nothing()
        await session.execute(stmt, entity_rows)
    keys = dirty_keys(settings, vcenter_id, "event", inserted_at)
    if dirty is None:
        await upsert_dirty_hours(session, keys)
    else:
        dirty |= keys
    return inserted


async def ingest_events_for_vcenter(
    session: AsyncSession, vcenter: VCenter, *, settings: Settings
) -> int:
    """Fetch and store new events. Returns number of rows inserted."""
    state = await session.execute(
        select(IngestionState).where(
            IngestionState.vcenter_id == vcenter.id,
            IngestionState.kind == "events",
        )
    )
    row = state.scalar_one_or_none()
    since: datetime | None = None
    fetch_since: datetime | None = None
    if row and row.cursor_value:
        since = datetime.fromisoformat(row.cursor_value)
        # advance window slightly to reduce duplicates at boundary
        fetch_since = since - timedelta(seconds=1)

    if settings.mock_mode:
        normalized, max_ts = await asyncio.to_thread(
            fetch_mock_events_blocking,
            since=fetch_since,
        )
    else:
        normalized, max_ts = await asyncio.to_thread(
            fetch_events_blocking,
            host=vcenter.host,
            protocol=vcenter.protocol,
            port=vcenter.port,
            username=vcenter.username,
            password=vcenter.password,
            since=fetch_since,
            proxy_url=settings.vcenter_http_proxy,
            verify_ssl=vcenter.verify_ssl,
            ca_bundle_path=settings.vcenter_ca_bundle,
        )

    inserted = await persist_events(
        session, vcenter.id, EventsCollector.manifest.id, (_event(row) for row in normalized),
        settings=settings,
    ) if normalized else 0

    if row is None:
        row = IngestionState(vcenter_id=vcenter.id, kind="events", cursor_value=None)
        session.add(row)
        await session.flush()

    if max_ts is not None:
        row.cursor_value = max_ts.isoformat()
    elif since is None:
        row.cursor_value = datetime.now(timezone.utc).isoformat()

    return inserted


async def ingest_metrics_for_vcenter(
    session: AsyncSession, vcenter: VCenter, *, settings: Settings
) -> int:
    """Sample host metrics and store rows."""
    if settings.mock_mode:
        rows = await asyncio.to_thread(sample_mock_hosts_blocking)
    else:
        rows = await asyncio.to_thread(
            sample_hosts_blocking,
            host=vcenter.host,
            protocol=vcenter.protocol,
            port=vcenter.port,
            username=vcenter.username,
            password=vcenter.password,
            proxy_url=settings.vcenter_http_proxy,
            verify_ssl=vcenter.verify_ssl,
            ca_bundle_path=settings.vcenter_ca_bundle,
        )

    inserted = 0
    inserted_at: list[datetime] = []
    for r in rows:
        result = await _insert_on_conflict_do_nothing(
            session,
            MetricSample,
            {
                "vcenter_id": vcenter.id,
                "sampled_at": as_utc(r["sampled_at"]),
                "entity_type": r["entity_type"],
                "entity_moid": r["entity_moid"],
                "entity_name": r["entity_name"],
                "metric_key": r["metric_key"],
                "value": float(r["value"]),
            },
            index_elements=["vcenter_id", "sampled_at", "entity_moid", "metric_key"],
        )
        if result.rowcount:
            inserted += result.rowcount
            inserted_at.append(r["sampled_at"])
    await mark_dirty_hours(session, settings, vcenter.id, "metric", inserted_at)
    return inserted


async def purge_old_events(session: AsyncSession, *, settings: Settings, now: datetime | None = None) -> int:
    """保持期間を超えたイベント行を削除する。

    Args:
        session: 非同期 DB セッション。

    Returns:
        削除した行数。
    """
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=settings.event_retention_days)
    res = await session.execute(delete(EventRecord).where(EventRecord.occurred_at < cutoff))
    # 検知の記録が、消したイベントの期間を「記録した」と告げないよう、締め切りを残す（PR #668。保持期間を
    # 後から延ばしても、設定の値からは消した期間が分からない）。削除と同じトランザクション。
    await remember_event_purge(session, cutoff)
    return res.rowcount or 0


async def purge_old_metrics(session: AsyncSession, *, settings: Settings) -> int:
    """保持期間を超えたメトリクスサンプル行を削除する。

    Args:
        session: 非同期 DB セッション。

    Returns:
        削除した行数。
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.metric_retention_days)
    res = await session.execute(delete(MetricSample).where(MetricSample.sampled_at < cutoff))
    return res.rowcount or 0


async def purge_old_alert_history(session: AsyncSession, *, settings: Settings) -> int:
    """保持期間を超えた通知履歴行を削除する。

    まとめの列が終わった値でも、送信待ちの配送が 1 つでも残る履歴は消さない（消すと、送信待ちも CASCADE で消える）。
    """
    days = settings.alert_history_retention_days
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    statement = delete(AlertHistory).where(
        AlertHistory.notified_at < cutoff,
        AlertHistory.delivery_status.notin_(["pending", "retrying"]),
        ~exists().where(
            AlertDelivery.history_id == AlertHistory.id, AlertNotificationOutbox.delivery_id == AlertDelivery.id,
        ),
    )
    # 既定では、EXISTS のある条件だと RETURNING で消した ID を全部読み、読み込んだ行と合わせる。ここでは要らない。
    res = await session.execute(statement.execution_options(synchronize_session=False))
    return res.rowcount or 0


async def purge_old_alert_states(session: AsyncSession, *, settings: Settings) -> int:
    """発火していないまま、通知履歴の保持期間を過ぎた状態の行を削除する（Issue #576 の計画書 2.2 の「たまる行」）。

    対象を列に持つ行だけ（今の 3 種類の行は ``vcenter_id`` が NULL で、消さない）。行のどの時刻も締め切りより前の
    ときに消す。評価の窓より新しい行は、保持期間が窓より短くても残す（解消の後に、数え終えたイベントで再発火しない）。
    """
    days = settings.alert_history_retention_days
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - max(
        timedelta(days=days), timedelta(hours=settings.alert_event_eval_lookback_hours)
    )
    times = (
        AlertState.resolved_at, AlertState.last_notified_at, AlertState.last_judged_at, AlertState.candidate_since,
    )
    res = await session.execute(delete(AlertState).where(
        AlertState.vcenter_id.is_not(None),
        AlertState.state.in_(["resolved", "stale", "pending"]),
        AlertState.fired_at < cutoff,
        *(or_(column.is_(None), column < cutoff) for column in times),
    ))
    return res.rowcount or 0


async def purge_old_alarm_intervals(session: AsyncSession, *, settings: Settings) -> int:
    """閉じてから保持期間を超えたアラームの区間を削除する。開いている区間は消さない。"""
    days = settings.alarm_history_retention_days
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    res = await session.execute(
        delete(VCenterAlarmInterval).where(
            VCenterAlarmInterval.ended_at.is_not(None),
            VCenterAlarmInterval.ended_at < cutoff,
        )
    )
    return res.rowcount or 0


async def purge_old_detection_records(
    session: AsyncSession, *, settings: Settings, now: datetime | None = None,
) -> int:
    """終わり（``last_utc``）から保持期間を超えた、障害パターンの検知の記録を削除する（Issue #574）。

    消す前に、各 vCenter のカーソルの記録の始まり（``recorded_since``: それより後に終わった検知はすべて記録した
    確かな下限）を締め切りまで進める（PR #668 の指摘）。締め切りより前に終わった行は消える（0 件でも消す対象）
    ので、後から保持期間を延ばしたり 0（消さない）にしたりしても、消した過去を「記録した」と告げない。
    締め切りが今の値より前なら動かさない。カーソルの無い vCenter には作らない。
    カーソルを先に更新するのは、記録のジョブと同じ順（カーソル → 記録の行）でロックを取り、PostgreSQL で
    互いに待ち合わないようにするため。削除と同じトランザクションで確定する（呼ぶ側）。
    """
    days = settings.detection_record_retention_days
    if days <= 0:
        return 0
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    # 下限の規則は record_bound に集める（記録の保持期間の始まり = 締め切り）。
    bound = recording_lower_bound(cutoff, now=now, settings=settings)
    await session.execute(
        update(EventPatternRecordCursor)
        .where(EventPatternRecordCursor.recorded_since < bound)
        .values(recorded_since=bound)
    )
    res = await session.execute(
        delete(EventPatternDetectionRecord).where(EventPatternDetectionRecord.last_utc < cutoff)
    )
    return res.rowcount or 0


async def purge_old_digest_records(session: AsyncSession, *, settings: Settings) -> int:
    """保持期間を超えたダイジェスト行を削除する。"""
    days = settings.digest_retention_days
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    res = await session.execute(delete(DigestRecord).where(DigestRecord.created_at < cutoff))
    return res.rowcount or 0


async def purge_old_incidents(session: AsyncSession, *, settings: Settings) -> int:
    """解決から保持期間を超えたインシデントを削除する。"""
    days = settings.incident_retention_days
    if days == 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    res = await session.execute(delete(Incident).where(Incident.resolved_at < cutoff))
    return res.rowcount or 0


async def lock_incident_snapshot_links_for_purge(session: AsyncSession) -> None:
    if session.get_bind().dialect.name == "postgresql":
        # インシデントの削除後に取る。別の文で待つと、後続の削除から確定済みの紐付けが見える。
        await session.execute(text("LOCK TABLE incident_snapshots IN SHARE MODE"))


_SNAPSHOT_IS_UNLINKED = ~select(IncidentSnapshot.id).where(
    IncidentSnapshot.snapshot_id == IncidentTimelineManualSnapshot.id,
).exists()


async def purge_old_incident_timeline_snapshots(session: AsyncSession, *, settings: Settings) -> int:
    """保持期間を超えたインシデントタイムラインスナップショット行を削除する。"""
    days = settings.incident_timeline_snapshot_retention_days
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    res = await session.execute(
        delete(IncidentTimelineManualSnapshot).where(
            IncidentTimelineManualSnapshot.created_at < cutoff,
            _SNAPSHOT_IS_UNLINKED,
        )
    )
    return res.rowcount or 0


async def purge_old_incident_timeline_snapshot_results(session: AsyncSession, *, settings: Settings) -> int:
    """保持期間を超えたスナップショットの保存結果（``result_payload``）だけを SQL の NULL にする。

    インシデントに紐付いたものは対象外。行・``view_request_payload``・運用メモは残す。消したあとは ``has_result`` が false になり、
    画面は保存した条件で再集計する。1 回の UPDATE で済ませ、結果の本体は読まない。
    ``None`` を値にすると JSON の null が入るので、``null()`` で SQL の NULL にする。

    同じ条件のスナップショットに付いた発火時の材料（Issue #577）の ``evidence_payload`` も NULL にする。行と
    ``capture_status`` は残す（計画書 4.7）。返す件数はスナップショットの結果を消した行の数だけ。
    """
    days = settings.incident_timeline_snapshot_result_retention_days
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    res = await session.execute(
        update(IncidentTimelineManualSnapshot)
        .where(
            IncidentTimelineManualSnapshot.created_at < cutoff,
            _SNAPSHOT_IS_UNLINKED,
            IncidentTimelineManualSnapshot.result_payload.is_not(None),
        )
        .values(result_payload=null())
        .execution_options(synchronize_session=False)
    )
    old_unlinked = select(IncidentTimelineManualSnapshot.id).where(
        IncidentTimelineManualSnapshot.created_at < cutoff, _SNAPSHOT_IS_UNLINKED,
    )
    await session.execute(
        update(AlertEvidenceCapture)
        .where(AlertEvidenceCapture.snapshot_id.in_(old_unlinked), AlertEvidenceCapture.evidence_payload.is_not(None))
        .values(evidence_payload=null())
        .execution_options(synchronize_session=False)
    )
    return res.rowcount or 0


async def list_enabled_vcenters(session: AsyncSession) -> list[VCenter]:
    """``is_enabled=True`` の vCenter 行をすべて返す。

    Args:
        session: 非同期 DB セッション。

    Returns:
        有効な vCenter モデルのリスト。
    """
    q = await session.execute(select(VCenter).where(VCenter.is_enabled.is_(True)))
    return list(q.scalars().all())


async def purge_old_logs(session: AsyncSession, *, settings: Settings) -> int:
    from vcenter_event_assistant.db.models import LogRecord
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.log_retention_days)
    result = await session.execute(delete(LogRecord).where(LogRecord.effective_at < cutoff))
    return result.rowcount or 0
