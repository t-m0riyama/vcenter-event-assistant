"""ログのホストの表記と、インベントリのホストの対応の API（Issue #569）。

プラグイン管理（``VEA_PLUGIN_MANAGEMENT_ENABLED``）が無効でも使える。TOML で収集を設定した環境でも対応を付けるため。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import Principal, RequireAdmin, get_current_principal
from vcenter_event_assistant.api.deps import get_session
from vcenter_event_assistant.api.schemas.log_hosts import LogHostLinkInput, LogHostLinkRead, LogHostListRead
from vcenter_event_assistant.auth.audit import audit
from vcenter_event_assistant.db.models import LogHostLink
from vcenter_event_assistant.services.log_host_links import (
    LogHostLinkError,
    delete_link,
    list_log_hosts,
    save_link,
)

router = APIRouter(prefix="/log-hosts", tags=["log hosts"], dependencies=[RequireAdmin])

Session = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[Principal, Depends(get_current_principal)]


def _http_error(exc: LogHostLinkError) -> HTTPException:
    return HTTPException(exc.status_code, exc.message, headers={"X-VEA-Error-Code": exc.code})


async def _commit_and_audit(
    session: AsyncSession, request: Request, actor: Principal, event: str, link: LogHostLink,
) -> None:
    # 確定してから記録する（``commit_audit`` と同じ順）。
    await session.commit()
    audit(
        f"log_host_link.{event}",
        username=actor.username,
        user_id=actor.user_id,
        ip=request.client.host if request.client else None,
        link_id=link.id,
        vcenter_id=link.vcenter_id,
        host=link.host,
        host_moid=link.host_moid,
        host_name=link.host_name,
    )


@router.get("")
async def get_log_hosts(session: Session) -> LogHostListRead:
    """ホストの表記の一覧に、今の対応・対応の状態・候補を付ける。候補は確定しない。"""
    return LogHostListRead.model_validate(await list_log_hosts(session))


@router.put("/links", responses={201: {"model": LogHostLinkRead}})
async def put_link(
    body: LogHostLinkInput, request: Request, response: Response, session: Session, actor: Actor,
) -> LogHostLinkRead:
    """対応を作る（201）か、``revision`` を付けて付け替える（200）。"""
    try:
        link = await save_link(session, **body.model_dump(), actor=actor.username)
    except LogHostLinkError as exc:
        raise _http_error(exc) from None
    result = LogHostLinkRead.model_validate(link)
    created = body.revision is None
    await _commit_and_audit(session, request, actor, "created" if created else "updated", link)
    if created:
        response.status_code = 201
    return result


@router.delete("/links/{identifier}", status_code=204)
async def remove_link(
    identifier: UUID, revision: UUID, request: Request, session: Session, actor: Actor,
) -> None:
    try:
        link = await delete_link(session, identifier, revision)
    except LogHostLinkError as exc:
        raise _http_error(exc) from None
    await _commit_and_audit(session, request, actor, "deleted", link)
