"""インシデントの読み取り、経過と紐付けを扱う。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from sqlite3 import SQLITE_CONSTRAINT_FOREIGNKEY, SQLITE_CONSTRAINT_UNIQUE
from typing import Literal, Protocol, TypeVar
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, joinedload

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.constraints import is_constraint
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertHistory,
    EventRecord,
    Incident,
    IncidentAlert,
    IncidentDiagnosticRun,
    IncidentEntry,
    IncidentEvent,
    IncidentLog,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
    LogRecord,
    VCenter,
)
from vcenter_event_assistant.services.alert_history_read import resolve_alert_history_targets
from vcenter_event_assistant.services.snapshot_links import snapshot_linkable
from vcenter_event_assistant.services.sql_like import contains_case_insensitive

# 利用者が保存する経過の種類（メモと、LLM が生成した文の写し）。上限はこの 2 つを合わせて数える。
NOTE_KINDS = ("note", "llm")
MAX_NOTES = 1000
COPY_TEXT_LIMIT = 2000
Link = IncidentEvent | IncidentAlert | IncidentSnapshot | IncidentLog
LinkModel = type[IncidentEvent] | type[IncidentAlert] | type[IncidentSnapshot] | type[IncidentLog]
IncidentStatus = Literal["open", "monitoring", "resolved"]
LinkOutcome = Literal["added", "already_linked", "not_found", "no_result", "limit_exceeded"]


class TimedSource(Protocol):
    @property
    def id(self) -> int: ...

    def matches(self, occurred_at: datetime) -> bool: ...


Source = TypeVar("Source", bound=TimedSource | UUID)


@dataclass(frozen=True)
class LinkDecision:
    id: int | UUID
    result: LinkOutcome
    link_id: int | None = None


@dataclass(frozen=True)
class LinkBatch:
    results: list[LinkDecision]
    added: int


@dataclass(frozen=True)
class IncidentListRow:
    incident: Incident
    event_count: int
    alert_count: int
    snapshot_count: int
    log_count: int
    # ``list_incidents`` に ``entity`` を渡したときだけ入る、その対象に一致した写しの数（Issue #553 の詳細画面）。
    entity_event_count: int | None = None
    entity_alert_count: int | None = None


@dataclass(frozen=True)
class IncidentPage:
    items: list[IncidentListRow]
    total: int


@dataclass(frozen=True)
class IncidentDetails:
    incident: Incident
    entries: Sequence[IncidentEntry]
    diagnostic_runs: Sequence[IncidentDiagnosticRun]
    events: Sequence[tuple[IncidentEvent, bool]]
    alerts: Sequence[tuple[IncidentAlert, bool]]
    snapshots: Sequence[tuple[int, IncidentTimelineManualSnapshot, bool]]
    logs: Sequence[tuple[IncidentLog, bool]]


# ログの写しは 1 件おおよそ 10.5 KB（文字列の列を上限まで、1 文字 3 バイト）で、イベントと同じ 500 件にそろえる。
LINK_LIMITS: dict[LinkModel, int] = {IncidentEvent: 500, IncidentAlert: 200, IncidentSnapshot: 10, IncidentLog: 500}
LOG_SOURCE_KEY_FIELDS = ("vcenter_id", "collector_id", "source_id", "log_kind", "file_generation", "byte_offset")
LINK_KEY_FIELDS: dict[LinkModel, tuple[str, ...]] = {
    IncidentEvent: ("vcenter_id", "collector_id", "vmware_key"),
    IncidentAlert: ("alert_history_id", "occurred_at"),
    IncidentSnapshot: ("snapshot_id",),
    IncidentLog: LOG_SOURCE_KEY_FIELDS,
}
LINK_NAMES: dict[LinkModel, str] = {
    IncidentEvent: "イベント", IncidentAlert: "通知", IncidentSnapshot: "スナップショット", IncidentLog: "ログ",
}
# 経過の change の本文は、この順に文を書く。自由記述の件名と担当を末尾に置き、その前の定型の文を
# Issue #555 の材料が読めるようにする（services/llm/incident_llm_material.py の _changes）。
CHANGE_LABELS = {
    "status": "状態", "level": "重大度", "summary": "要約", "started_at": "開始の時刻", "title": "件名",
    "assignee": "担当",
}
STATUS_LABELS = {"open": "対応中", "monitoring": "様子見", "resolved": "解決"}


def _entity_link_count(model: type[IncidentEvent] | type[IncidentAlert], vcenter_id: UUID, moid: str):
    """写しの表のうち、対象（vCenter と moid の完全一致）の行を数える問い合わせ（インシデントごと）。"""
    return (
        select(model.incident_id, func.count())
        .where(model.vcenter_id == vcenter_id, model.entity_moid == moid)
        .group_by(model.incident_id)
    )


async def list_incidents(
    session: AsyncSession, statuses: list[IncidentStatus], q: str | None, limit: int, offset: int,
    *, entity: tuple[UUID, str] | None = None,
) -> IncidentPage:
    """インシデントの一覧（更新の新しい順、同じなら id の順）。

    ``entity``（vCenter の ID と moid）を渡すと、その対象を写したイベントか通知を持つインシデントに絞り、
    各行に一致した写しの数を入れる（対象の詳細画面、Issue #553）。写しは ``(vcenter_id, entity_moid)`` の
    完全一致で引く（``incident_alerts.vcenter_id`` が NULL の行は一致しない）。
    """
    filters = [Incident.status.in_(statuses)]
    if q:
        filters.append(contains_case_insensitive(Incident.title, q))
    if entity is not None:
        vcenter_id, moid = entity
        linked = (
            select(IncidentEvent.incident_id)
            .where(IncidentEvent.vcenter_id == vcenter_id, IncidentEvent.entity_moid == moid)
            .union(
                select(IncidentAlert.incident_id)
                .where(IncidentAlert.vcenter_id == vcenter_id, IncidentAlert.entity_moid == moid)
            )
        )
        filters.append(Incident.id.in_(linked))
    total = await session.scalar(select(func.count()).select_from(Incident).where(*filters))
    incidents = (await session.scalars(
        select(Incident)
        .options(defer(Incident.summary))
        .where(*filters)
        .order_by(Incident.updated_at.desc(), Incident.id)
        .limit(limit)
        .offset(offset)
    )).all()
    ids = [row.id for row in incidents]
    counts: dict[LinkModel, dict[UUID, int]] = {}
    if ids:
        for model in (IncidentEvent, IncidentAlert, IncidentSnapshot, IncidentLog):
            result = await session.execute(
                select(model.incident_id, func.count()).where(model.incident_id.in_(ids)).group_by(model.incident_id)
            )
            counts[model] = dict(result.tuples().all())
    entity_counts: dict[LinkModel, dict[UUID, int]] = {}
    if ids and entity is not None:
        for model in (IncidentEvent, IncidentAlert):
            result = await session.execute(
                _entity_link_count(model, *entity).where(model.incident_id.in_(ids))
            )
            entity_counts[model] = dict(result.tuples().all())

    return IncidentPage(
        items=[
            IncidentListRow(
                incident=row,
                event_count=counts[IncidentEvent].get(row.id, 0),
                alert_count=counts[IncidentAlert].get(row.id, 0),
                snapshot_count=counts[IncidentSnapshot].get(row.id, 0),
                log_count=counts[IncidentLog].get(row.id, 0),
                entity_event_count=entity_counts[IncidentEvent].get(row.id, 0) if entity is not None else None,
                entity_alert_count=entity_counts[IncidentAlert].get(row.id, 0) if entity is not None else None,
            )
            for row in incidents
        ],
        total=total or 0,
    )


async def read_incident_detail(session: AsyncSession, incident: Incident) -> IncidentDetails:
    entries = await session.scalars(
        select(IncidentEntry).where(IncidentEntry.incident_id == incident.id)
        .order_by(IncidentEntry.created_at, IncidentEntry.id)
    )
    event_exists = select(EventRecord.id).where(
        EventRecord.vcenter_id == IncidentEvent.vcenter_id,
        EventRecord.collector_id == IncidentEvent.collector_id,
        EventRecord.vmware_key == IncidentEvent.vmware_key,
    ).exists()
    events = await session.execute(
        select(IncidentEvent, event_exists).where(IncidentEvent.incident_id == incident.id)
        .order_by(IncidentEvent.occurred_at, IncidentEvent.id)
    )
    alerts = (await session.scalars(
        select(IncidentAlert).where(IncidentAlert.incident_id == incident.id)
        .order_by(IncidentAlert.occurred_at, IncidentAlert.id)
    )).all()
    existing_alerts: set[tuple[int, int, datetime]] = set()
    if alerts:
        sources = await session.execute(
            select(AlertHistory.id, AlertHistory.rule_id, AlertHistory.occurred_at)
            .where(AlertHistory.id.in_({alert.alert_history_id for alert in alerts}))
        )
        existing_alerts = {(id, rule_id, as_utc(at)) for id, rule_id, at in sources.tuples()}
    snapshot = IncidentTimelineManualSnapshot
    snapshots = await session.execute(
        select(IncidentSnapshot.id, snapshot, snapshot.result_payload.is_not(None))
        .join(snapshot, snapshot.id == IncidentSnapshot.snapshot_id)
        .options(
            defer(snapshot.result_payload, raiseload=True),
            defer(snapshot.build_request_payload),
            defer(snapshot.view_request_payload),
            defer(snapshot.trigger_evidence),
            defer(snapshot.graph_context),
        )
        .where(IncidentSnapshot.incident_id == incident.id)
        .order_by(IncidentSnapshot.id)
    )
    log_exists = select(LogRecord.id).where(
        *(getattr(LogRecord, field) == getattr(IncidentLog, field) for field in LOG_SOURCE_KEY_FIELDS),
    ).exists()
    logs = await session.execute(
        select(IncidentLog, log_exists).where(IncidentLog.incident_id == incident.id)
        .order_by(IncidentLog.effective_at, IncidentLog.id)
    )
    diagnostic_runs = await session.scalars(
        select(IncidentDiagnosticRun)
        .options(
            defer(IncidentDiagnosticRun.stdout, raiseload=True),
            defer(IncidentDiagnosticRun.stderr, raiseload=True),
        )
        .where(IncidentDiagnosticRun.incident_id == incident.id)
        .order_by(IncidentDiagnosticRun.id)
    )
    return IncidentDetails(
        incident=incident,
        entries=entries.all(),
        diagnostic_runs=diagnostic_runs.all(),
        events=events.tuples().all(),
        alerts=[
            (row, (row.alert_history_id, row.rule_id, as_utc(row.occurred_at)) in existing_alerts)
            for row in alerts
        ],
        snapshots=snapshots.tuples().all(),
        logs=logs.tuples().all(),
    )


async def lock_incident(
    session: AsyncSession, incident_id: UUID, *, revision: UUID | None = None,
) -> bool:
    """集計や変更前の読み取りより先に、値を据え置く更新文でロックする。"""
    statement = update(Incident).where(Incident.id == incident_id)
    if revision is not None:
        statement = statement.where(Incident.revision == revision)
    touched = await session.scalar(
        statement.values(revision=Incident.revision).returning(Incident.id)
    )
    return touched is not None


async def mark_incident_updated(session: AsyncSession, incident_id: UUID, now: datetime, actor: str) -> None:
    await session.execute(update(Incident).where(Incident.id == incident_id).values(updated_at=now, updated_by=actor))


def apply_incident_patch(
    session: AsyncSession, incident: Incident, fields: Mapping[str, object], now: datetime, actor: str,
) -> None:
    changes: list[str] = []
    for field, label in CHANGE_LABELS.items():
        if field not in fields:
            continue
        previous = getattr(incident, field)
        current = fields[field]
        if field == "summary" and current is None:
            current = ""
        if isinstance(previous, datetime):
            previous = as_utc(previous)
        if previous == current:
            continue
        setattr(incident, field, current)
        if field == "status":
            incident.resolved_at = now if current == "resolved" else None
        if field == "summary":
            changes.append("要約を更新しました。")
        else:
            changes.append(f"{label}を「{_change_value(field, previous)}」から「{_change_value(field, current)}」に変えました。")
    if changes:
        incident.revision = uuid4()
        incident.updated_at = now
        incident.updated_by = actor
        session.add(IncidentEntry(
            incident_id=incident.id, kind="change", body="".join(changes), author=actor, created_at=now,
        ))


def _change_value(field: str, value: object) -> str:
    if value is None:
        return "未設定"
    if field == "status":
        return STATUS_LABELS[str(value)]
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def fits_integer_id(session: AsyncSession, id: int) -> bool:
    # PostgreSQL の Integer と SQLite の ROWID の範囲外は、存在しない ID として扱う。
    bits = 32 if session.get_bind().dialect.name == "postgresql" else 64
    return -(2 ** (bits - 1)) <= id < 2 ** (bits - 1)


async def copy_event(session: AsyncSession, source: TimedSource) -> IncidentEvent | LinkOutcome:
    row = (await session.execute(
        select(EventRecord, VCenter.name).join(VCenter, VCenter.id == EventRecord.vcenter_id)
        .where(EventRecord.id == source.id)
    )).tuples().one_or_none()
    if row is None:
        return "not_found"
    event, vcenter_name = row
    occurred_at = as_utc(event.occurred_at)
    if not source.matches(occurred_at):
        return "not_found"
    return IncidentEvent(
        event_id=event.id, vcenter_id=event.vcenter_id, collector_id=event.collector_id, vmware_key=event.vmware_key,
        vcenter_name=vcenter_name, occurred_at=occurred_at, event_type=event.event_type, severity=event.severity,
        notable_score=event.notable_score, entity_type=event.entity_type, entity_name=event.entity_name,
        entity_moid=event.entity_moid, user_name=event.user_name, message=event.message[:COPY_TEXT_LIMIT],
        user_comment=event.user_comment[:COPY_TEXT_LIMIT] if event.user_comment is not None else None,
    )


async def copy_log(session: AsyncSession, source: TimedSource) -> IncidentLog | LinkOutcome:
    """ログの行の要点を写す。時刻の確認は、NULL にならない ``effective_at`` と比べる。"""
    row = (await session.execute(
        select(LogRecord, VCenter.name).join(VCenter, VCenter.id == LogRecord.vcenter_id)
        .where(LogRecord.id == source.id)
    )).tuples().one_or_none()
    if row is None:
        return "not_found"
    log, vcenter_name = row
    effective_at = as_utc(log.effective_at)
    if not source.matches(effective_at):
        return "not_found"
    return IncidentLog(
        log_id=log.id, vcenter_id=log.vcenter_id, vcenter_name=vcenter_name, collector_id=log.collector_id,
        source_id=log.source_id, log_kind=log.log_kind, file_generation=log.file_generation,
        byte_offset=log.byte_offset, host=log.host, severity=log.severity,
        occurred_at=as_utc(log.occurred_at) if log.occurred_at is not None else None,
        collected_at=as_utc(log.collected_at), effective_at=effective_at,
        message=log.message[:COPY_TEXT_LIMIT], message_truncated=len(log.message) > COPY_TEXT_LIMIT,
    )


async def _copy_alerts(
    session: AsyncSession, sources: Sequence[TimedSource], perf_sample_interval_seconds: int,
) -> dict[int, IncidentAlert]:
    first_by_id: dict[int, TimedSource] = {}
    for source in sources:
        if fits_integer_id(session, source.id):
            first_by_id.setdefault(source.id, source)
    if not first_by_id:
        return {}

    rows = await session.scalars(
        select(AlertHistory).options(joinedload(AlertHistory.rule)).where(AlertHistory.id.in_(first_by_id))
    )
    alerts = [row for row in rows if first_by_id[row.id].matches(as_utc(row.occurred_at))]
    if not alerts:
        return {}

    targets = await resolve_alert_history_targets(session, alerts, perf_sample_interval_seconds)
    vcenter_ids = {target.vcenter_id for target in targets.values() if target.vcenter_id is not None}
    names = {}
    if vcenter_ids:
        vcenters = await session.execute(select(VCenter.id, VCenter.name).where(VCenter.id.in_(vcenter_ids)))
        names = dict(vcenters.tuples().all())

    copies = {}
    for alert in alerts:
        target = targets[alert.id]
        copies[alert.id] = IncidentAlert(
            alert_history_id=alert.id, rule_id=alert.rule_id, rule_name=alert.rule.name if alert.rule else None,
            rule_type=alert.rule.rule_type if alert.rule else "", alert_level=alert.alert_level, state=alert.state,
            context_key=alert.context_key, occurred_at=as_utc(alert.occurred_at), vcenter_id=target.vcenter_id,
            vcenter_name=names.get(target.vcenter_id), entity_moid=target.entity_moid,
            # 共通の対象の鍵（Issue #573 の PR F）は moid を写さず、「クラスタ cl01」のような表記を名前に写す。
            # 対象を列に持つ通知（Issue #576）で moid も名前も無いもの（vCenter の単位など）は、通知の表記を写す。
            entity_name=target.scope_name or target.entity_name
            or (target.target_label[:1024] if target.target_label and target.entity_moid is None else None)
            # 条件の無い行は、写しでは今の種類と見分けられず、名前が無いと鍵（UUID を含む）が出る。moid を名前の代わりにする。
            or (alert.entity_moid if alert.vcenter_id is not None and not alert.condition else None),
            condition=alert.condition, stage=alert.stage,
        )
    return copies


async def add_alert_links(
    session: AsyncSession, incident_id: UUID, sources: Sequence[TimedSource], perf_sample_interval_seconds: int,
    actor: str, now: datetime,
) -> LinkBatch:
    copies = await _copy_alerts(session, sources, perf_sample_interval_seconds)

    async def load(_session: AsyncSession, source: TimedSource) -> IncidentAlert | LinkOutcome:
        return copies.get(source.id, "not_found")

    return await add_links(session, incident_id, IncidentAlert, sources, load, actor, now)


async def reference_snapshot(session: AsyncSession, source: UUID) -> IncidentSnapshot | LinkOutcome:
    """結果か発火時の材料のどちらかがあれば紐付けられる（Issue #577 の計画書 4.8。条件は ``snapshot_linkable``）。

    集めている途中の行も先に紐付けられ、紐付いた行は保持期間で消えない。材料の無い ``skipped`` と、結果の無い
    自動の行は今までどおり ``no_result``。結果と材料は読まず、残っているかだけを DB で判定する。
    """
    snapshot = IncidentTimelineManualSnapshot
    capture = AlertEvidenceCapture
    row = (
        await session.execute(
            select(
                snapshot.result_payload.is_not(None), capture.capture_status, capture.evidence_payload.is_not(None),
            )
            .select_from(snapshot)
            .outerjoin(capture, capture.snapshot_id == snapshot.id)
            .where(snapshot.id == source)
        )
    ).first()
    if row is None:
        return "not_found"
    has_result, capture_status, evidence_saved = row
    # 材料の行が無いとき（外部結合で NULL）、状態は None。保存の有無の式は方言によらず真偽で返る。
    if not snapshot_linkable(
        has_result=bool(has_result), capture_status=capture_status, evidence_saved=bool(evidence_saved),
    ):
        return "no_result"
    return IncidentSnapshot(snapshot_id=source)


async def add_links(
    session: AsyncSession,
    incident_id: UUID,
    model: LinkModel,
    sources: Sequence[Source],
    load: Callable[[AsyncSession, Source], Awaitable[Link | LinkOutcome]],
    actor: str,
    now: datetime,
) -> LinkBatch:
    results: list[LinkDecision] = []
    if not sources:
        return LinkBatch(results=results, added=0)
    if model is IncidentSnapshot and session.get_bind().dialect.name == "postgresql":
        # 保持期間の削除と順序をそろえ、インシデントの行を確保してから表をロックする。
        # 表のロックを取るまで、スナップショットの結果の有無は読まない。
        await session.execute(text("LOCK TABLE incident_snapshots IN ROW EXCLUSIVE MODE"))
    fields = LINK_KEY_FIELDS[model]
    columns = [getattr(model, field) for field in fields]
    rows = await session.execute(select(model.id, *columns).where(model.incident_id == incident_id))
    existing = {_link_key(values): link_id for link_id, *values in rows}
    remaining = LINK_LIMITS[model] - len(existing)
    added = 0
    seen: set[UUID | int] = set()
    for source in sources:
        source_id = source if isinstance(source, UUID) else source.id
        if source_id in seen:
            continue
        seen.add(source_id)
        if isinstance(source_id, int) and not fits_integer_id(session, source_id):
            results.append(LinkDecision(id=source_id, result="not_found"))
            continue
        link = await load(session, source)
        if isinstance(link, str):
            results.append(LinkDecision(id=source_id, result=link))
            continue

        key = _link_key(getattr(link, field) for field in fields)
        if key in existing:
            results.append(LinkDecision(id=source_id, result="already_linked", link_id=existing[key]))
            continue
        if added >= remaining:
            results.append(LinkDecision(id=source_id, result="limit_exceeded"))
            continue

        link.incident_id = incident_id
        link.added_by = actor
        link.added_at = now
        try:
            async with session.begin_nested():
                session.add(link)
                await session.flush()
        except IntegrityError as exc:
            if is_constraint(exc, "23505", SQLITE_CONSTRAINT_UNIQUE):
                existing_id = await session.scalar(select(model.id).where(
                    model.incident_id == incident_id, *(column == value for column, value in zip(columns, key, strict=True)),
                ))
                if existing_id is not None:
                    results.append(LinkDecision(id=source_id, result="already_linked", link_id=existing_id))
                    continue
            if model is IncidentSnapshot and is_constraint(exc, "23503", SQLITE_CONSTRAINT_FOREIGNKEY):
                results.append(LinkDecision(id=source_id, result="not_found"))
                continue
            raise
        results.append(LinkDecision(id=source_id, result="added", link_id=link.id))
        existing[key] = link.id
        added += 1
    return LinkBatch(results=results, added=added)


def _link_key(values: Iterable[object]) -> tuple[object, ...]:
    return tuple(as_utc(value) if isinstance(value, datetime) else value for value in values)


def record_link_additions(
    session: AsyncSession, incident_id: UUID, actor: str, now: datetime, *batches: tuple[LinkModel, LinkBatch],
) -> None:
    if not any(batch.added for _, batch in batches):
        return
    descriptions: list[str] = []
    for model, batch in batches:
        if batch.results:
            descriptions.append(f"{LINK_NAMES[model]} {batch.added} 件を追加しました。")
            counts = Counter(item.result for item in batch.results)
            for result, message in (
                ("already_linked", "紐付け済みでした"),
                ("not_found", "見つかりませんでした"),
                ("no_result", "結果がありませんでした"),
                ("limit_exceeded", "上限を超えました"),
            ):
                if count := counts[result]:
                    descriptions.append(f"{count} 件は{message}。")
    session.add(IncidentEntry(
        incident_id=incident_id, kind="link", body="".join(descriptions), author=actor, created_at=now,
    ))
