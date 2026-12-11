"""インシデントタイムライン専用 API。"""

from __future__ import annotations

import logging
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from functools import partial
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import defer
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import (
    Principal,
    RequireOperator,
    RequireViewer,
    get_current_principal,
    principal_owner_key,
)
from vcenter_event_assistant.api.deps import get_session
from vcenter_event_assistant.api.investigation_export import export_time_zone, run_export
from vcenter_event_assistant.api.schemas.chat import (
    IncidentTimelineBuildRequest,
    IncidentTimelineGraphContext,
    IncidentTimelineManualSnapshotCreateRequest,
    IncidentTimelineManualSnapshotCreateResponse,
    AlertEvidenceView,
    IncidentTimelineManualSnapshotDetail,
    IncidentTimelineManualSnapshotListItem,
    IncidentTimelineManualSnapshotListResponse,
)
from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineAlarmClues,
    IncidentTimelineAlarmCluesRequest,
    IncidentTimelineSavedViewRequest,
    IncidentTimelineViewRequest,
    IncidentTimelineViewResponse,
)
from vcenter_event_assistant.db.models import IncidentTimelineManualSnapshot, VCenter
from vcenter_event_assistant.services.alert_evidence_report import (
    CaptureState,
    EvidenceSource,
    evidence_view,
    read_capture_states,
    read_evidence_sources,
)
from vcenter_event_assistant.services.incident_timeline_storage import (
    json_utf8_size as _json_utf8_size,
)
from vcenter_event_assistant.services.incident_timeline_storage import (
    storage_payload as _storage_payload,
)
from vcenter_event_assistant.services.incident_timeline_export import (
    RESULT_MAX_BYTES,
    ExportFormat,
    SavedSnapshotSource,
    generate_investigation_export,
)
from vcenter_event_assistant.services.snapshot_links import snapshot_linkable
from vcenter_event_assistant.services.timeline_context import fit_timeline_context
from vcenter_event_assistant.services.incident_timeline_view import (
    build_alarm_clues,
    build_incident_timeline_view,
    timeline_aggregation_slot,
)

router = APIRouter(prefix="/incident-timeline", tags=["incident-timeline"])
logger = logging.getLogger(__name__)

# 保存する結果の JSON（UTF-8）のバイト数の上限。超えたら保存せず 413 にする（テストが差し替えるので、この名前で持つ）。
MAX_SNAPSHOT_RESULT_BYTES = RESULT_MAX_BYTES


def _normalize_utc_datetime(value: datetime) -> datetime:
    """SQLite 等で tzinfo が落ちた日時を UTC として補正する。"""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _build_request_payload_for_response(snapshot: IncidentTimelineManualSnapshot) -> IncidentTimelineBuildRequest:
    """保存した条件。読めないとき（UTC に直せない日時を含む古い行など）は列の期間から作る（一覧・詳細を壊さない）。

    列の期間から作ると ``vcenter_id`` など保存した他の項目は失われるが、読めない行なので許容する。
    """
    if snapshot.build_request_payload:
        try:
            return IncidentTimelineBuildRequest.model_validate(snapshot.build_request_payload)
        except ValidationError as exc:
            # 入力値はログに出さない。どの項目がなぜ読めないかだけを残す。
            reasons = [(e["loc"], e["type"]) for e in exc.errors(include_input=False, include_url=False)]
            logger.warning(
                "snapshot %s has an unreadable build_request_payload; falling back to the stored range: %s",
                snapshot.id,
                reasons,
            )
    return IncidentTimelineBuildRequest(
        from_time=_normalize_utc_datetime(snapshot.from_time),
        to_time=_normalize_utc_datetime(snapshot.to_time),
    )


def _graph_context_for_response(snapshot: IncidentTimelineManualSnapshot) -> IncidentTimelineGraphContext | None:
    """保存したグラフ再生用メタ。読めないとき（UTC に直せない日時を含む古い行など）は None（一覧・詳細を壊さない）。"""
    raw = snapshot.graph_context
    if not raw:
        return None
    try:
        return IncidentTimelineGraphContext.model_validate(raw)
    except ValidationError as exc:
        # 入力値はログに出さない。どの項目がなぜ読めないかだけを残す。
        reasons = [(e["loc"], e["type"]) for e in exc.errors(include_input=False, include_url=False)]
        logger.warning("snapshot %s has an unreadable graph_context: %s", snapshot.id, reasons)
        return None


def _view_request_for_response(snapshot: IncidentTimelineManualSnapshot) -> IncidentTimelineSavedViewRequest | None:
    """保存した view のリクエスト。将来スキーマが変わって読めないときは None（一覧・詳細を壊さない）。"""
    raw = snapshot.view_request_payload
    if not raw:
        return None
    try:
        return IncidentTimelineSavedViewRequest.model_validate(raw)
    except ValidationError:
        logger.warning("snapshot %s has an unreadable view_request_payload", snapshot.id)
        return None


def _result_for_response(snapshot: IncidentTimelineManualSnapshot) -> IncidentTimelineViewResponse | None:
    """保存した view の結果。無い、または保存時のスキーマと合わないときは None（画面は再集計に落ちる）。"""
    raw = snapshot.result_payload
    if not raw:
        return None
    try:
        return IncidentTimelineViewResponse.model_validate(raw)
    except ValidationError:
        logger.warning("snapshot %s has a result_payload that no longer matches the schema", snapshot.id)
        return None


def _list_item(
    snapshot: IncidentTimelineManualSnapshot, *, has_result: bool, capture: CaptureState | None = None,
    result_stored: bool | None = None,
) -> IncidentTimelineManualSnapshotListItem:
    """``result_stored`` は結果の列が残っているか（詳細では、読めない結果も残っていれば紐付けられる）。"""
    stored = has_result if result_stored is None else result_stored
    return IncidentTimelineManualSnapshotListItem(
        capture_status=capture.capture_status if capture else None,
        capture_error=capture.capture_error if capture else None,
        evidence_saved=capture.evidence_saved if capture else False,
        linkable=capture.linkable if capture else snapshot_linkable(
            has_result=stored, capture_status=None, evidence_saved=False,
        ),
        snapshot_id=str(snapshot.id),
        from_time=_normalize_utc_datetime(snapshot.from_time),
        to_time=_normalize_utc_datetime(snapshot.to_time),
        operator_note=snapshot.operator_note,
        timestamp_utc=_normalize_utc_datetime(snapshot.timestamp_utc),
        build_request_payload=_build_request_payload_for_response(snapshot),
        snapshot_kind=snapshot.snapshot_kind,
        trigger_id=snapshot.trigger_id,
        trigger_evidence=snapshot.trigger_evidence,
        graph_context=_graph_context_for_response(snapshot),
        has_result=has_result,
        view_request=_view_request_for_response(snapshot),
        created_at=_normalize_utc_datetime(snapshot.created_at) if snapshot.created_at else None,
    )


@router.post("/view", dependencies=[RequireViewer], response_model=IncidentTimelineViewResponse)
async def post_incident_timeline_view(
    body: IncidentTimelineViewRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
) -> IncidentTimelineViewResponse:
    return await build_incident_timeline_view(
        session, body, owner_key=principal_owner_key(principal)
    )


@router.post("/alarm-clues", dependencies=[RequireViewer], response_model=IncidentTimelineAlarmClues)
async def post_incident_timeline_alarm_clues(
    body: IncidentTimelineAlarmCluesRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
) -> IncidentTimelineAlarmClues:
    """アラーム区間の発生の前後（1 時間前〜30 分後）と対象に絞った手掛かり。"""
    return await build_alarm_clues(session, body, owner_key=principal_owner_key(principal))


@router.post("/export", dependencies=[RequireViewer], response_class=Response)
async def post_incident_timeline_export(
    body: IncidentTimelineViewRequest,
    format: ExportFormat,
    time_zone: str = Query(default="UTC", max_length=128),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
) -> Response:
    zone = export_time_zone(time_zone)
    owner_key = principal_owner_key(principal)
    result = await build_incident_timeline_view(session, body, owner_key=owner_key, collect_context=True)
    aggregated_at = datetime.now(timezone.utc)
    # 集計が枠を返してから生成用に取り直す。間に await を入れない。
    # 入れると、集計を終えた後に 503 になる窓ができる。
    with ExitStack() as slot:
        slot.enter_context(timeline_aggregation_slot(owner_key))
        vcenter_name = None
        if body.vcenter_id is not None:
            vcenter_name = await session.scalar(
                select(VCenter.name).where(VCenter.id == body.vcenter_id)
            )
        return await run_export(
            slot,
            partial(
                generate_investigation_export,
                result,
                body,
                format,
                zone,
                datetime.now(timezone.utc),
                aggregated_at=aggregated_at,
                current_vcenter_name=vcenter_name,
            ),
            format,
            "Incident timeline",
            "current",
        )


@router.post("/snapshots/manual", dependencies=[RequireOperator], response_model=IncidentTimelineManualSnapshotCreateResponse, status_code=201)
async def post_manual_snapshot(
    body: IncidentTimelineManualSnapshotCreateRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
) -> IncidentTimelineManualSnapshotCreateResponse:
    from_time, to_time = body.from_time, body.to_time
    build_request_payload = body.build_request_payload
    view_request_payload: dict[str, object] | None = None
    result_payload: dict[str, object] | None = None
    if body.view_request is not None:
        # 結果はサーバ側で集計する。同時実行の上限（503）と行数の上限（422）は view と同じ関数の中で効き、
        # 失敗したら例外のままここを抜けるので、スナップショットは保存されない。
        # 影響範囲・原因 VM・アラームの区間（Issue #578）も集める。集める指定は要求（view_request_payload）に残さない。
        result = await build_incident_timeline_view(
            session, body.view_request, owner_key=principal_owner_key(principal), collect_context=True
        )
        view_request_payload = body.view_request.model_dump(mode="json", by_alias=True)
        # 足す前の結果で超えるなら今と同じく 413。収まるなら、上限に収まる節だけを足す（計画書 5.3）。
        # 収まった最後の候補の保存用の形を覚え、保存に使う（8 MiB の結果を直列化し直さない）。
        measured: list[tuple[IncidentTimelineViewResponse, dict[str, object]]] = []

        def fits(candidate: IncidentTimelineViewResponse) -> bool:
            payload = _storage_payload(candidate)
            if _json_utf8_size(payload) > MAX_SNAPSHOT_RESULT_BYTES:
                return False
            measured[:] = [(candidate, payload)]
            return True

        fitted = fit_timeline_context(result, fits)
        if fitted is None:
            raise HTTPException(
                status_code=413,
                detail="保存する結果が大きすぎます。期間を狭めるか、種別を減らしてからもう一度保存してください。",
            )
        result_payload = measured[0][1] if measured and measured[0][0] is fitted else _storage_payload(fitted)
        from_time, to_time = body.view_request.from_time, body.view_request.to_time
        # 旧形式の表示（結果を読めないときの再集計）用に、条件を build_request_payload にも写す。
        build_request_payload = build_request_payload or IncidentTimelineBuildRequest(
            from_time=from_time,
            to_time=to_time,
            vcenter_id=body.view_request.vcenter_id,
        )
    build_request_payload = build_request_payload or IncidentTimelineBuildRequest(
        from_time=from_time,
        to_time=to_time,
    )
    graph_context_dict: dict[str, object] | None = None
    if body.graph_context is not None:
        graph_context_dict = body.graph_context.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
        )
    snapshot = IncidentTimelineManualSnapshot(
        from_time=from_time,
        to_time=to_time,
        timestamp_utc=body.timestamp_utc,
        operator_note=body.operator_note,
        build_request_payload=build_request_payload.model_dump(mode="json", by_alias=True, exclude_none=True),
        graph_context=graph_context_dict,
    )
    # 無いときは属性を設定しない（None を代入すると SQL の NULL ではなく JSON の null になる）。
    if view_request_payload is not None:
        snapshot.view_request_payload = view_request_payload
        snapshot.result_payload = result_payload
    session.add(snapshot)
    await session.commit()
    return IncidentTimelineManualSnapshotCreateResponse(
        snapshot_id=str(snapshot.id),
        operator_note=snapshot.operator_note,
        timestamp_utc=_normalize_utc_datetime(snapshot.timestamp_utc),
        build_request_payload=_build_request_payload_for_response(snapshot),
        snapshot_kind=snapshot.snapshot_kind,
        trigger_id=snapshot.trigger_id,
        graph_context=_graph_context_for_response(snapshot),
        created_at=_normalize_utc_datetime(snapshot.created_at) if snapshot.created_at else None,
    )


@router.get("/snapshots/manual", dependencies=[RequireViewer], response_model=IncidentTimelineManualSnapshotListResponse)
async def get_manual_snapshots(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> IncidentTimelineManualSnapshotListResponse:
    total_result = await session.execute(select(func.count()).select_from(IncidentTimelineManualSnapshot))
    total = int(total_result.scalar_one())

    # 結果は大きいので読まない。has_result は NULL かどうかだけを DB で判定する。
    result = await session.execute(
        select(IncidentTimelineManualSnapshot, IncidentTimelineManualSnapshot.result_payload.is_not(None))
        .options(defer(IncidentTimelineManualSnapshot.result_payload))
        .order_by(IncidentTimelineManualSnapshot.timestamp_utc.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = result.all()
    # 材料の行の状態（PR F2a）。ページの ID で 1 本だけ引き、材料そのものは読まない。
    captures = {
        state.snapshot_id: state
        for state in await read_capture_states(session, snapshot_ids=[row.id for row, _ in rows])
    }
    items = [_list_item(row, has_result=bool(has_result), capture=captures.get(row.id)) for row, has_result in rows]
    return IncidentTimelineManualSnapshotListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/snapshots/manual/{snapshot_id}",
    dependencies=[RequireViewer],
    response_model=IncidentTimelineManualSnapshotDetail,
)
async def get_manual_snapshot(
    snapshot_id: str,
    session: AsyncSession = Depends(get_session),
) -> IncidentTimelineManualSnapshotDetail:
    row = await _get_snapshot(session, _parse_snapshot_id(snapshot_id))
    # 保存時のスキーマで読めない結果は「結果なし」として返し、画面が再集計に落ちられるようにする。
    result = _result_for_response(row)
    capture = next(iter(await read_capture_states(session, snapshot_ids=[row.id])), None)
    base = _list_item(
        row, has_result=result is not None, capture=capture, result_stored=row.result_payload is not None,
    )
    return IncidentTimelineManualSnapshotDetail(**base.model_dump(), result=result)


@router.get(
    "/snapshots/manual/{snapshot_id}/evidence",
    dependencies=[RequireViewer],
    response_model=AlertEvidenceView,
)
async def get_manual_snapshot_evidence(
    snapshot_id: str,
    time_zone: str = Query(default="UTC", max_length=128),
    session: AsyncSession = Depends(get_session),
) -> AlertEvidenceView:
    """発火時の材料（Issue #577 の PR F2a）。結果の無い行（集めている途中・失敗・上限で外した行）も読める。

    詳細（``GET .../{snapshot_id}``）には足さない。画面は結果の無い行の詳細を読まず、結果のある行では大きい結果と
    一緒に読むことになるため。行は報告書と同じ書式で、画面の表示のタイムゾーンで書く。
    """
    zone = export_time_zone(time_zone)
    sid = _parse_snapshot_id(snapshot_id)
    # 材料の行から読む（タイムラインの結果は読まず、残っているかだけを見る）。行が無いときだけ、スナップショットの
    # 有無を ID だけで引いて 404 を分ける。
    source = (await read_evidence_sources(session, [sid])).get(sid)
    if source is None:
        exists = await session.scalar(
            select(IncidentTimelineManualSnapshot.id).where(IncidentTimelineManualSnapshot.id == sid)
        )
        if exists is None:
            raise HTTPException(status_code=404, detail="スナップショットが見つかりません")
        raise HTTPException(
            status_code=404,
            detail="このスナップショットには発火時の材料の行がありません",
            headers={"X-VEA-Error-Code": "snapshot_evidence_missing"},
        )
    return AlertEvidenceView.model_validate(evidence_view(source, zone))


def _parse_snapshot_id(snapshot_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(snapshot_id)
    except ValueError:
        raise HTTPException(
            status_code=404, detail="スナップショットが見つかりません"
        ) from None


async def _get_snapshot(
    session: AsyncSession, snapshot_id: uuid.UUID
) -> IncidentTimelineManualSnapshot:
    row = await session.get(IncidentTimelineManualSnapshot, snapshot_id)
    if row is None:
        raise HTTPException(status_code=404, detail="スナップショットが見つかりません")
    return row


def _generate_saved_export(
    row: IncidentTimelineManualSnapshot,
    export_format: ExportFormat,
    zone: ZoneInfo,
    exported_at: datetime,
    evidence: EvidenceSource | None = None,
) -> tuple[str, bytes]:
    """保存した結果を読み、再集計せずに資料を作る。

    自動の行（発火で作った行）も、結果があれば出力する（Issue #577 の PR E2）。アラートの根拠と、発火時の材料の
    行（``evidence``）を報告書と ``evidence.json`` に入れる。結果の無い行は、材料があっても 409（材料は
    インシデントの出力で出す）。
    """
    result = _result_for_response(row)
    if result is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "結果が保存されていません。開いて再集計してから、今の表示を出力してください。"
                "元データの保持期間（既定 7 日）を過ぎていると、再集計の結果は空か一部になります"
            ),
            headers={"X-VEA-Error-Code": "snapshot_result_missing"},
        )
    auto = row.snapshot_kind == "auto"
    snapshot = SavedSnapshotSource(
        row.id, row.created_at or row.timestamp_utc, row.operator_note,
        trigger_evidence=row.trigger_evidence if auto and isinstance(row.trigger_evidence, dict) else None,
        evidence=evidence,
    )
    return generate_investigation_export(
        result,
        _view_request_for_response(row),
        export_format,
        zone,
        exported_at,
        snapshot=snapshot,
    )


@router.get(
    "/snapshots/manual/{id}/export",
    dependencies=[RequireViewer],
    response_class=Response,
)
async def get_manual_snapshot_export(
    id: str,
    format: ExportFormat,
    time_zone: str = Query(default="UTC", max_length=128),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
) -> Response:
    zone = export_time_zone(time_zone)
    snapshot_id = _parse_snapshot_id(id)
    with ExitStack() as slot:
        slot.enter_context(timeline_aggregation_slot(principal_owner_key(principal)))
        row = await _get_snapshot(session, snapshot_id)
        # 材料の行は、セッションの中で読んで値に移す（スレッドの中で遅延読み込みをしない）。
        evidence = (await read_evidence_sources(session, [row.id])).get(row.id)
        # 要求の終了でセッションが閉じても、読み込んだ列をスレッドから参照できるようにする。
        session.expunge(row)
        return await run_export(
            slot,
            partial(
                _generate_saved_export, row, format, zone, datetime.now(timezone.utc), evidence
            ),
            format,
            "Incident timeline",
            str(row.id),
        )
