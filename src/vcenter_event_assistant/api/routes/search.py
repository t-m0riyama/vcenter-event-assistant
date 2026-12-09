"""ヘッダーの横断検索（Issue #552）。"""

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireViewer
from vcenter_event_assistant.api.deps import get_session
from vcenter_event_assistant.api.schemas.search import SearchResponse
from vcenter_event_assistant.services.global_search import (
    DEFAULT_GROUP_LIMIT,
    MAX_GROUP_LIMIT,
    QUERY_MAX_LENGTH,
    QUERY_MIN_LENGTH,
    search_all,
)

router = APIRouter(prefix="/search", tags=["search"])

# C0 の制御文字（NUL を含む）と DEL
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


@router.get(
    "",
    dependencies=[RequireViewer],
    response_model=SearchResponse,
    description=(
        "対象（VM・ホスト・データストア・クラスタ・ネットワーク。名前の部分一致と moid の完全一致）、"
        "イベント種別（種別の名前と、種別ガイドの説明の部分一致）、インシデント（件名の部分一致。全状態）を、"
        "種類ごとに上限 limit 件まで返す。大文字と小文字は区別しない。並びは完全一致・前方一致・部分一致の順で、"
        "同じ順位は名前。total は上限で切る前の件数。q は前後の空白を除いて 2〜100 文字（コードポイントで数える）で、"
        "制御文字（C0 と DEL）を含むと 422。"
    ),
)
async def search(
    q: Annotated[str, Query(max_length=QUERY_MAX_LENGTH)],
    limit: Annotated[int, Query(ge=1, le=MAX_GROUP_LIMIT)] = DEFAULT_GROUP_LIMIT,
    session: AsyncSession = Depends(get_session),
) -> SearchResponse:
    query = q.strip()
    if len(query) < QUERY_MIN_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"q must contain at least {QUERY_MIN_LENGTH} characters after trimming spaces",
        )
    # PostgreSQL は NUL を含む文字列を受け付けず 500 になる。ほかの制御文字も名前には現れないので、まとめて断る
    if _CONTROL_CHARS.search(query):
        raise HTTPException(status_code=422, detail="q must not contain control characters")
    return await search_all(session, query, limit=limit)
