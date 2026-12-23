"""LLM が生成した文の一覧・1 件・削除と、チャットのタブ用のまたぐ一覧（Issue #555 の PR C2）。

見られるのは、インシデントを見られる viewer 以上（計画書 13.2）。またぐ一覧はチャットのタブの権限と同じ operator
以上、削除は admin だけ（13.13）。生成（PR D2b。operator 以上）はプレビューの一時保存を消費して保存する（4.2）。

プレビュー（PR D1。operator 以上）は、機能が無効なら 404、LLM が未設定なら 503、匿名化が無効なら 409 を返す
（計画書 4.1 の 1）。認証のセッションを先に確定させてから、短いセッションで読み、一時保存に書く。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from vcenter_event_assistant.api.auth_deps import RequireAdmin, RequireOperator, RequireViewer, principal_owner_key
from vcenter_event_assistant.api.deps import get_app_settings
from vcenter_event_assistant.api.routes.incidents import (
    CurrentPrincipal,
    IncidentId,
    LockedIncident,
    ReadSession,
    incident_actor_name,
)
from vcenter_event_assistant.api.schemas.incident_llm_texts import (
    IncidentLlmGenerateRequest,
    IncidentLlmGenerateResponse,
    IncidentLlmPreviewRequest,
    IncidentLlmPreviewResponse,
    IncidentLlmTextAcrossItem,
    IncidentLlmTextAcrossPage,
    IncidentLlmTextListResponse,
    IncidentLlmTextRead,
    IncidentLlmTextSummary,
)
from vcenter_event_assistant.auth.audit import audit
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.services.incident_llm_generate import (
    GenerateRefused,
    GenerateRequest,
    generate_llm_text,
)
from vcenter_event_assistant.services.incident_llm_preview import (
    IncidentGone,
    PreviewRefused,
    create_preview,
    not_sent_fields,
)
from vcenter_event_assistant.services.incident_llm_texts import (
    LLM_TEXT_NOT_FOUND_MESSAGE,
    delete_incident_llm_text,
    get_incident_llm_text,
    incident_exists,
    list_incident_llm_texts,
    list_llm_texts_across,
)
from vcenter_event_assistant.services.llm.llm_profile import is_chat_llm_configured
from vcenter_event_assistant.services.page_cursor import InvalidCursor
from vcenter_event_assistant.settings import Settings

router = APIRouter(tags=["incident-llm-texts"])


@router.get("/incidents/{id}/llm-texts", dependencies=[RequireViewer])
async def get_llm_texts(incident_id: IncidentId, session: ReadSession) -> IncidentLlmTextListResponse:
    if not await incident_exists(session, incident_id):
        raise HTTPException(status_code=404, detail="Incident not found")
    rows = await list_incident_llm_texts(session, incident_id)
    return IncidentLlmTextListResponse(items=[IncidentLlmTextSummary.model_validate(row) for row in rows])


@router.get("/incidents/{id}/llm-texts/{text_id}", dependencies=[RequireViewer])
async def get_llm_text(incident_id: IncidentId, text_id: int, session: ReadSession) -> IncidentLlmTextRead:
    row = await get_incident_llm_text(session, incident_id, text_id)
    if row is None:
        raise HTTPException(status_code=404, detail=LLM_TEXT_NOT_FOUND_MESSAGE)
    return IncidentLlmTextRead.model_validate(row)


@router.delete("/incidents/{id}/llm-texts/{text_id}", dependencies=[RequireAdmin], status_code=204)
async def delete_llm_text(
    text_id: int, write: LockedIncident, principal: CurrentPrincipal, request: Request,
) -> None:
    """行ごと消す（計画書 13.13）。インシデントの ``updated_at`` と ``revision`` は、生成と同じく変えない。"""
    kind = await delete_incident_llm_text(write.session, write.id, text_id)
    if kind is None:
        raise HTTPException(status_code=404, detail=LLM_TEXT_NOT_FOUND_MESSAGE)
    # 確定してから記録する（``commit_audit`` と同じ順）。本文・根拠・件名・生成した人の名前は記録しない。
    await write.session.commit()
    audit(
        "incident.llm_text.delete",
        username=principal.username,
        user_id=principal.user_id,
        ip=request.client.host if request.client else None,
        incident_id=write.id,
        text_id=text_id,
        kind=kind,
    )


@router.get("/incident-llm-texts", dependencies=[RequireOperator])
async def get_llm_texts_across(
    session: ReadSession,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> IncidentLlmTextAcrossPage:
    try:
        page = await list_llm_texts_across(session, cursor=cursor, limit=limit)
    except InvalidCursor as exc:
        raise HTTPException(status_code=422, detail="Invalid cursor") from exc
    return IncidentLlmTextAcrossPage(
        items=[IncidentLlmTextAcrossItem.model_validate(row) for row in page.rows],
        next_cursor=page.next_cursor,
    )


def require_llm_summary(settings: Settings) -> None:
    """プレビューと生成の前の確かめ（計画書 4.1 の 1。生成の PR D2 も使う）。"""
    if not settings.incident_llm_summary_enabled:
        raise HTTPException(status_code=404, detail="Not Found")
    if not is_chat_llm_configured(settings):
        # 符号で、集計の枠の取り合いなどのほかの 503 と見分ける（画面は文の一致で見分けない）。
        raise HTTPException(
            status_code=503, detail="LLM が未設定です。", headers={"X-VEA-Error-Code": "llm_not_configured"},
        )
    if not settings.llm_anonymization_enabled:
        raise HTTPException(
            status_code=409,
            detail="LLM の匿名化が無効なため、インシデントの情報を送れません。",
            headers={"X-VEA-Error-Code": "llm_anonymization_disabled"},
        )


def _llm_summary_gate(settings: Annotated[Settings, Depends(get_app_settings)]) -> None:
    """依存関係として、本文の検査より前に確かめる（機能が無効なら、本文が不正でも 404）。"""
    require_llm_summary(settings)


@router.post("/incidents/{id}/llm-texts/preview", dependencies=[RequireOperator, Depends(_llm_summary_gate)])
async def preview_llm_text(
    incident_id: IncidentId,
    body: IncidentLlmPreviewRequest,
    session: ReadSession,
    principal: CurrentPrincipal,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> IncidentLlmPreviewResponse:
    """送る構造・対応表・見積もりを返し、一時保存に入れる（計画書 4.1）。外部へは送らない。"""
    # 認証の依存関係のセッションを、組み立てと書き込みの前に確定させる（4.1 の 2）。
    await session.commit()
    try:
        preview = await create_preview(
            incident_id=incident_id, kind=body.kind, target_scope=body.target_scope,
            owner_key=principal_owner_key(principal), settings=settings,
        )
    except IncidentGone:
        raise HTTPException(status_code=404, detail="Incident not found") from None
    except PreviewRefused as exc:
        raise HTTPException(status_code=409, detail=exc.detail, headers={"X-VEA-Error-Code": exc.code}) from None
    row = preview.row
    return IncidentLlmPreviewResponse(
        preview_id=row.id, kind=body.kind, target_scope=body.target_scope, payload=row.payload,
        token_map=[{"token": token, "original": original} for token, original in row.reverse_map.items()],
        not_sent_fields=not_sent_fields(), input_sha256=row.input_sha256, period_from=row.period_from,
        period_to=row.period_to, period_clipped_from=preview.period.clipped_from, vcenters=preview.vcenters,
        vcenters_dropped=preview.vcenters_dropped, targets=[vars(t) for t in preview.targets],
        targets_dropped=[vars(t) for t in preview.targets_dropped], unidentified_copies=preview.unidentified_copies,
        omitted_sections=preview.omitted_sections, unreadable_saved_results=preview.unreadable_saved_results,
        excluded_alert_evidence_results=preview.excluded_alert_evidence_results,
        copies_only=preview.copies_only, estimated_input_tokens=row.estimated_input_tokens,
        max_input_tokens=preview.max_input_tokens, token_trimmed=preview.token_trimmed, expires_at=row.expires_at,
        server_time=utcnow(),
    )


@router.post(
    "/incidents/{id}/llm-texts", dependencies=[RequireOperator, Depends(_llm_summary_gate)], status_code=201,
)
async def generate_llm_text_route(
    incident_id: IncidentId,
    body: IncidentLlmGenerateRequest,
    session: ReadSession,
    principal: CurrentPrincipal,
    request: Request,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> IncidentLlmGenerateResponse:
    """プレビューの一時保存を 1 回だけ使って LLM に送り、生成した文を保存する（計画書 4.2）。"""
    # 認証の依存関係のセッションを先に確定させ、LLM を呼ぶ間はトランザクションを持たない（9.4）。
    await session.commit()
    generate = GenerateRequest(
        incident_id=incident_id, preview_id=body.preview_id, input_sha256=body.input_sha256,
        owner_key=principal_owner_key(principal), generated_by=incident_actor_name(principal),
        username=principal.username, user_id=principal.user_id,
        ip=request.client.host if request.client else None,
    )
    try:
        result = await generate_llm_text(generate, settings)
    except GenerateRefused as exc:
        raise HTTPException(
            status_code=exc.status, detail=exc.detail, headers={"X-VEA-Error-Code": exc.code},
        ) from None
    read = IncidentLlmTextRead.model_validate(result.row)
    return IncidentLlmGenerateResponse(**read.model_dump(), dropped_sentences=result.dropped_sentences)
