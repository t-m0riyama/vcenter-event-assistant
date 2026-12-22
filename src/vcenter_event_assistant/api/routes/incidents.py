"""インシデント記録の一覧、編集と紐付けの API。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import (
    Principal,
    RequireAdmin,
    RequireOperator,
    RequireViewer,
    get_current_principal,
)
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.investigation_export import export_time_zone, incident_export_slot, run_export
from vcenter_event_assistant.api.schemas.diagnostics import (
    DiagnosticRunOutput,
    ProcedureCandidateRead,
    ProcedureRead,
    ProcedureReasonRead,
    ProcedureTargetRead,
)
from vcenter_event_assistant.api.schemas.incidents import (
    CreateLinkResults,
    EntryCreate,
    EntryRead,
    IncidentCreate,
    IncidentCreateResponse,
    IncidentDetail,
    IncidentListResponse,
    IncidentPatch,
    IncidentStatus,
    LinkResponse,
    LinkResult,
    SnapshotLinksRequest,
    TimedLinksRequest,
)
from vcenter_event_assistant.auth.audit import audit
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.models import (
    Incident,
    IncidentAlert,
    IncidentDiagnosticRun,
    IncidentEntry,
    IncidentEvent,
    IncidentLog,
    IncidentSnapshot,
)
from vcenter_event_assistant.db.redacted_errors import without_values
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.diagnostics.procedures import read_procedure_candidates
from vcenter_event_assistant.services.incident_export import (
    DiagnosticOutput,
    generate_incident_export,
    read_incident_evidence,
)
from vcenter_event_assistant.services.incident_llm_texts import (
    LLM_TEXT_NOT_FOUND_MESSAGE,
    get_incident_llm_text,
)
from vcenter_event_assistant.services.incidents import (
    LINK_NAMES,
    MAX_NOTES,
    NOTE_KINDS,
    LinkBatch,
    LinkModel,
    add_alert_links,
    add_links,
    apply_incident_patch,
    copy_event,
    copy_log,
    fits_integer_id,
    list_incidents,
    lock_incident,
    mark_incident_updated,
    read_incident_detail,
    record_link_additions,
    reference_snapshot,
)
from vcenter_event_assistant.services.investigation_export_format import ExportFormat
from vcenter_event_assistant.settings import Settings

router = APIRouter(prefix="/incidents", tags=["incidents"])


async def _incident_write_session(settings: Settings = Depends(get_app_settings)) -> AsyncIterator[AsyncSession]:
    async with session_scope(settings=settings, isolate_memory=True) as session:
        yield session


ReadSession = Annotated[AsyncSession, Depends(get_session)]
WriteSession = Annotated[AsyncSession, Depends(_incident_write_session, scope="function")]
CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]


def _parse_incident_id(id: str) -> UUID:
    try:
        return UUID(id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Incident not found") from exc


IncidentId = Annotated[UUID, Depends(_parse_incident_id)]

def incident_actor_name(principal: Principal) -> str:
    username = principal.username
    display_name = principal.display_name
    if display_name and display_name != username:
        # DB の列に収まる範囲で表示名を写し、利用者を区別するユーザー名を残す。
        available = 256 - len(username) - 2
        if available > 0:
            return f"{display_name[:available]}（{username}）"
    return username


@dataclass(frozen=True)
class IncidentWrite:
    id: UUID
    session: AsyncSession
    now: datetime
    actor: str


async def _lock_incident(
    incident_id: UUID, session: AsyncSession, principal: Principal, *, revision: UUID | None = None,
) -> IncidentWrite:
    if not await lock_incident(session, incident_id, revision=revision):
        if revision is None or await session.scalar(select(Incident.id).where(Incident.id == incident_id)) is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        raise HTTPException(
            status_code=409,
            detail="Incident has changed since it was read",
            headers={"X-VEA-Error-Code": "incident_stale"},
        )
    return IncidentWrite(incident_id, session, utcnow(), incident_actor_name(principal))


async def _locked_incident(incident_id: IncidentId, session: WriteSession, principal: CurrentPrincipal) -> IncidentWrite:
    return await _lock_incident(incident_id, session, principal)


LockedIncident = Annotated[IncidentWrite, Depends(_locked_incident)]


async def _get_incident(session: AsyncSession, id: UUID) -> Incident:
    incident = await session.get(Incident, id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return incident


@router.get("", dependencies=[RequireViewer])
async def get_incidents(
    session: ReadSession,
    status: Annotated[list[IncidentStatus] | None, Query()] = None,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IncidentListResponse:
    page = await list_incidents(session, status if status is not None else ["open", "monitoring"], q, limit, offset)
    return IncidentListResponse.from_page(page)


@router.get("/{id}/diagnostic-runs/{run_id}", dependencies=[RequireViewer])
async def get_diagnostic_run(incident_id: IncidentId, run_id: int, session: ReadSession) -> DiagnosticRunOutput:
    row = None
    if fits_integer_id(session, run_id):
        row = await session.scalar(
            select(IncidentDiagnosticRun).where(
                IncidentDiagnosticRun.incident_id == incident_id, IncidentDiagnosticRun.id == run_id,
            )
        )
    if row is None:
        raise HTTPException(404, "診断の結果が見つかりません。")
    return DiagnosticRunOutput.model_validate(row)


@router.get("/{id}/procedures", dependencies=[RequireViewer])
async def get_incident_procedures(incident_id: IncidentId, session: ReadSession) -> list[ProcedureCandidateRead]:
    incident = await _get_incident(session, incident_id)
    return [
        ProcedureCandidateRead(
            procedure=ProcedureRead.from_pattern(candidate.pattern),
            reasons=[ProcedureReasonRead.model_validate(reason) for reason in candidate.reasons],
            target=ProcedureTargetRead.model_validate(candidate.target) if candidate.target is not None else None,
        )
        for candidate in await read_procedure_candidates(session, incident.id)
    ]


@router.get("/{id}/export", dependencies=[RequireViewer], response_class=Response)
async def export_incident(
    incident_id: IncidentId,
    format: ExportFormat,
    session: ReadSession,
    time_zone: Annotated[str, Query(max_length=128)] = "UTC",
    include_diagnostic_output: bool = False,
) -> Response:
    """経過と紐付けたイベント・通知・ログなどを、調査資料（Markdown か ZIP）として出力する。

    ``include_diagnostic_output`` が真のときだけ、診断の実行の出力（stdout・stderr）を入れる（Issue #578）。
    権限は出力と同じ viewer 以上。viewer は診断の結果の API でも出力を読めるので、分けない。

    同時に作る数は、インシデントの出力だけの枠（``incident_export_slot``）で抑え、空きが無ければ 503 を返す。
    タイムラインの集計をしないので、集計の枠（``timeline_aggregation_slot``）は取らない。取ると、
    タイムラインの自動更新や案 10 の出力と取り合って 503 になる。
    """
    zone = export_time_zone(time_zone)
    with ExitStack() as slot:
        # 詳細を読む前に、待たずに取る。取り消されても、スレッドの生成が終わるまで run_export が返さない。
        slot.enter_context(incident_export_slot())
        incident = await _get_incident(session, incident_id)
        # 読み込んだ行は Pydantic の値に移してから渡す。スレッドの中で遅延読み込みが起きないようにする。
        detail = IncidentDetail.from_details(await read_incident_detail(session, incident))
        outputs = await _diagnostic_outputs(session, incident_id) if include_diagnostic_output else None
        # 発火時の材料（Issue #577 の PR E2）。詳細の API の型には持たせず、出力のときだけ別に読む。
        # 材料は 1 件ずつ読んで報告書の行とファイルにし、全件を同時に持たない。
        evidence = await read_incident_evidence(session, [snapshot.snapshot_id for snapshot in detail.snapshots], zone)
        # 生成のあいだ DB の接続を握らないよう、読み終えたらトランザクションを終えてプールに返す。
        # これより後はセッションの行に触れない（expire_on_commit=False なので、触れても読み直さない）。
        await session.commit()
        return await run_export(
            slot,
            partial(generate_incident_export, detail, format, zone, utcnow(), outputs, evidence),
            format,
            "Incident",
            # 出力の本文や名前は書かず、入れたかどうかだけを残す。
            f"{incident_id} diagnostic_output={'included' if outputs is not None else 'excluded'}",
        )


async def _diagnostic_outputs(session: AsyncSession, incident_id: UUID) -> dict[int, DiagnosticOutput]:
    """診断の実行の出力を、詳細とは別に読む。詳細の API の型には出力を持たせない。

    大きさだけを先に DB で数えて、入れる実行の本文だけを読む形にはしない（PR H のレビューで検討した）。
    - 読む量には上限がある。実行は 1 インシデント 100 件まで（``diagnostics/runs.py``）、1 件は受け取った先頭
      64 KiB と 16 KiB まで保存するので、全件でも約 8 MiB（保存結果の上限と同じ桁）で、出力は同時に作る数も絞っている。
    - DB の側で UTF-8 のバイト数を安く同じ値で取る方法が無い。PostgreSQL の ``octet_length`` は DB の文字コードの
      バイト数（UTF-8 とは限らない）で、SQLite は ``length(CAST(… AS BLOB))`` と方言ごとに書き分けが要る。値がずれると、
      上限の判断と、報告書に書くバイト数・ZIP に入れる中身が食い違う。上限は Python で数えた UTF-8 のバイト数に当てる。
    """
    rows = await session.execute(
        select(IncidentDiagnosticRun.id, IncidentDiagnosticRun.stdout, IncidentDiagnosticRun.stderr)
        .where(IncidentDiagnosticRun.incident_id == incident_id)
    )
    return {run_id: DiagnosticOutput(stdout, stderr) for run_id, stdout, stderr in rows.tuples()}


@router.get("/{id}", dependencies=[RequireViewer])
async def get_incident(incident_id: IncidentId, session: ReadSession) -> IncidentDetail:
    incident = await _get_incident(session, incident_id)
    return IncidentDetail.from_details(await read_incident_detail(session, incident))


@router.post("", dependencies=[RequireOperator], status_code=201)
async def create_incident(
    body: IncidentCreate, session: WriteSession, principal: CurrentPrincipal, settings: AppSettings,
) -> IncidentCreateResponse:
    now = utcnow()
    actor = incident_actor_name(principal)
    incident = Incident(
        title=body.title, status=body.status, level=body.level, assignee=body.assignee,
        summary=body.summary, started_at=body.started_at, resolved_at=now if body.status == "resolved" else None,
        created_by=actor, updated_by=actor, created_at=now, updated_at=now,
    )
    session.add(incident)
    # 件名と要約（LLM の文の写しには元に戻した名前が入る）を、書き込みの失敗の例外とログに出さない（add_entry と同じ）。
    await without_values(session.flush())
    events = await add_links(session, incident.id, IncidentEvent, body.events, copy_event, actor, now)
    alerts = await add_alert_links(
        session, incident.id, body.alerts, settings.perf_sample_interval_seconds, actor, now,
    )
    snapshots = await add_links(
        session, incident.id, IncidentSnapshot, body.snapshot_ids, reference_snapshot, actor, now,
    )
    logs = await add_links(session, incident.id, IncidentLog, body.logs, copy_log, actor, now)
    record_link_additions(
        session, incident.id, actor, now, (IncidentEvent, events), (IncidentAlert, alerts), (IncidentSnapshot, snapshots),
        (IncidentLog, logs),
    )
    return IncidentCreateResponse(
        incident=IncidentDetail.from_details(await read_incident_detail(session, incident)),
        link_results=CreateLinkResults(
            events=[LinkResult.model_validate(item) for item in events.results],
            alerts=[LinkResult.model_validate(item) for item in alerts.results],
            snapshots=[LinkResult.model_validate(item) for item in snapshots.results],
            logs=[LinkResult.model_validate(item) for item in logs.results],
        ),
    )


@router.patch("/{id}", dependencies=[RequireOperator])
async def patch_incident(
    incident_id: IncidentId, body: IncidentPatch, session: WriteSession, principal: CurrentPrincipal,
) -> IncidentDetail:
    write = await _lock_incident(incident_id, session, principal, revision=body.revision)
    incident = await _get_incident(session, write.id)
    fields = {field: getattr(body, field) for field in body.model_fields_set - {"revision"}}
    apply_incident_patch(session, incident, fields, write.now, write.actor)
    # 後の読み取りの自動の flush で書かれると包めないので、先にここで書く。
    await without_values(session.flush())
    return IncidentDetail.from_details(await read_incident_detail(session, incident))


@router.delete("/{id}", dependencies=[RequireAdmin], status_code=204)
async def delete_incident(write: LockedIncident) -> None:
    await write.session.execute(delete(Incident).where(Incident.id == write.id))


@router.post("/{id}/entries", dependencies=[RequireOperator], status_code=201)
async def add_entry(
    body: EntryCreate, write: LockedIncident, principal: CurrentPrincipal, request: Request,
) -> EntryRead:
    """経過に、メモか、LLM が生成した文の写し（``llm_text_id`` があるとき。Issue #555 の計画書 5.5）を足す。

    写しの印（``kind="llm"``）は、同じインシデントの文があることを確かめてサーバーが付ける。本文は利用者が
    編集した後の文をそのまま保存する。文の削除もインシデントの行をロックするので、確かめた後に消えない。
    """
    text = None
    if body.llm_text_id is not None:
        text = await get_incident_llm_text(write.session, write.id, body.llm_text_id)
        if text is None:
            raise HTTPException(
                status_code=404,
                detail=LLM_TEXT_NOT_FOUND_MESSAGE,
                headers={"X-VEA-Error-Code": "incident_llm_text_not_found"},
            )
    count = await write.session.scalar(select(func.count()).select_from(IncidentEntry).where(
        IncidentEntry.incident_id == write.id, IncidentEntry.kind.in_(NOTE_KINDS),
    ))
    if count is not None and count >= MAX_NOTES:
        raise HTTPException(
            status_code=409,
            detail="メモが上限に達しました。新しいインシデントを作ってください",
            headers={"X-VEA-Error-Code": "incident_entry_limit"},
        )
    entry = IncidentEntry(
        incident_id=write.id, kind="note" if text is None else "llm", body=body.body, created_at=write.now,
        author=write.actor,
    )
    write.session.add(entry)
    # 本文（写しには元に戻した名前が入る）を、書き込みの失敗の例外とログに出さない。次の文の自動の flush で
    # 書かれると包めないので、先にここで書く。
    await without_values(write.session.flush())
    await mark_incident_updated(write.session, write.id, write.now, write.actor)
    if text is not None:
        # 行には元の文の ID を残さないので、どの文から写したかは監査にだけ残す。確定してから、本文なしで記録する。
        await write.session.commit()
        audit(
            "incident.llm_text.copy",
            username=principal.username,
            user_id=principal.user_id,
            ip=request.client.host if request.client else None,
            incident_id=write.id,
            text_id=text.id,
            entry_id=entry.id,
            kind=text.kind,
        )
    return EntryRead.model_validate(entry)


@router.delete("/{id}/entries/{entry_id}", dependencies=[RequireAdmin], status_code=204)
async def delete_entry(entry_id: int, write: LockedIncident) -> None:
    entry = None
    if fits_integer_id(write.session, entry_id):
        entry = await write.session.scalar(select(IncidentEntry).where(
            IncidentEntry.id == entry_id, IncidentEntry.incident_id == write.id,
        ))
    if entry is None:
        raise HTTPException(status_code=404, detail="Incident entry not found")
    if entry.deleted_at is None:
        entry.body = ""
        entry.deleted_by = write.actor
        entry.deleted_at = write.now
        await mark_incident_updated(write.session, write.id, write.now, write.actor)


async def _finish_link_additions(write: IncidentWrite, model: LinkModel, result: LinkBatch) -> LinkResponse:
    if result.added:
        await mark_incident_updated(write.session, write.id, write.now, write.actor)
        record_link_additions(write.session, write.id, write.actor, write.now, (model, result))
    return LinkResponse.model_validate(result)


@router.post("/{id}/events", dependencies=[RequireOperator])
async def add_events(body: TimedLinksRequest, write: LockedIncident) -> LinkResponse:
    result = await add_links(write.session, write.id, IncidentEvent, body.items, copy_event, write.actor, write.now)
    return await _finish_link_additions(write, IncidentEvent, result)


@router.post("/{id}/alerts", dependencies=[RequireOperator])
async def add_alerts(body: TimedLinksRequest, write: LockedIncident, settings: AppSettings) -> LinkResponse:
    result = await add_alert_links(
        write.session, write.id, body.items, settings.perf_sample_interval_seconds, write.actor, write.now,
    )
    return await _finish_link_additions(write, IncidentAlert, result)


@router.post("/{id}/snapshots", dependencies=[RequireOperator])
async def add_snapshots(body: SnapshotLinksRequest, write: LockedIncident) -> LinkResponse:
    result = await add_links(
        write.session, write.id, IncidentSnapshot, body.snapshot_ids, reference_snapshot, write.actor, write.now,
    )
    return await _finish_link_additions(write, IncidentSnapshot, result)


@router.post("/{id}/logs", dependencies=[RequireOperator])
async def add_logs(body: TimedLinksRequest, write: LockedIncident) -> LinkResponse:
    """ログを紐付ける。各項目の ``occurred_at`` には、ログの ``effective_at`` を送る。"""
    result = await add_links(write.session, write.id, IncidentLog, body.items, copy_log, write.actor, write.now)
    return await _finish_link_additions(write, IncidentLog, result)


async def _unlink(write: IncidentWrite, model: LinkModel, link_id: int) -> None:
    removed = None
    if fits_integer_id(write.session, link_id):
        removed = await write.session.scalar(
            delete(model).where(model.id == link_id, model.incident_id == write.id).returning(model.id)
        )
    if removed is None:
        raise HTTPException(status_code=404, detail="Incident link not found")
    await mark_incident_updated(write.session, write.id, write.now, write.actor)
    write.session.add(IncidentEntry(
        incident_id=write.id, kind="link", body=f"{LINK_NAMES[model]} 1 件の紐付けを外しました。",
        author=write.actor, created_at=write.now,
    ))


@router.delete("/{id}/events/{link_id}", dependencies=[RequireOperator], status_code=204)
async def unlink_event(link_id: int, write: LockedIncident) -> None:
    await _unlink(write, IncidentEvent, link_id)


@router.delete("/{id}/alerts/{link_id}", dependencies=[RequireOperator], status_code=204)
async def unlink_alert(link_id: int, write: LockedIncident) -> None:
    await _unlink(write, IncidentAlert, link_id)


@router.delete("/{id}/snapshots/{link_id}", dependencies=[RequireOperator], status_code=204)
async def unlink_snapshot(link_id: int, write: LockedIncident) -> None:
    await _unlink(write, IncidentSnapshot, link_id)


@router.delete("/{id}/logs/{link_id}", dependencies=[RequireOperator], status_code=204)
async def unlink_log(link_id: int, write: LockedIncident) -> None:
    await _unlink(write, IncidentLog, link_id)
