"""プレビューの一時保存を消費して LLM に送り、生成した文を保存する（Issue #555 の PR D2b。計画書 4.2・8 章）。

流れ（どの段階でも、LLM を呼ぶ間は DB のセッションもトランザクションも持たない）:

1. 期限切れの一時保存を、全利用者の分だけ消して確定させる（失敗しても先へ進む）。
2. 同じ利用者の生成は、このプロセスで同時に ``MAX_CONCURRENT_PER_OWNER`` 件まで（429。一時保存は消費しない）。
3. 短いセッションで件数の上限を確かめ（409。消費しない）、一時保存を条件つきの ``DELETE`` で 1 回だけ取り出す。
4. 取り出した ``payload`` の正規化した JSON（ハッシュが一致するもの）だけを送る。材料は組み直さない。
5. 出力を検証して元の名前に戻し（``incident_llm_output``）、短いセッションで ``save_llm_text`` で保存する。
6. 確定してから監査に記録する。失敗は ``incident.llm_text.generate_failed``。

利用者の切断（要求の取り消し）では LLM への要求を止めない。処理は別のタスクで続け、返った文を保存する
（画面は一覧を読み直して探す。4.2 の注意点）。送った後の失敗では一時保存は戻らず、プレビューからやり直す。
ログ・監査・例外の文・応答には、材料・対応表・LLM の出力・API キーを出さない。例外は型の名前だけを残す。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import Counter
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select

from vcenter_event_assistant.auth.audit import audit
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.models import IncidentLlmPreview, IncidentLlmText
from vcenter_event_assistant.db.redacted_errors import without_values
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.mocks.mock_llm import build_mock_incident_summary_model
from vcenter_event_assistant.services.incident_llm_previews import (
    canonical_payload_json,
    purge_expired_llm_previews_committed,
)
from vcenter_event_assistant.services.incident_llm_texts import (
    LLM_TEXT_LIMIT_ERROR_CODE,
    MAX_LLM_TEXTS_PER_INCIDENT,
    IncidentNotFound,
    LlmTextLimitReached,
    count_llm_texts,
    save_llm_text,
)
from vcenter_event_assistant.services.llm.copilot_cli_llm import run_copilot_cli_incident_completion
from vcenter_event_assistant.services.llm.incident_llm_output import NoGroundedText, OutputInvalid, validate_output
from vcenter_event_assistant.services.llm.incident_llm_prompt import build_messages, build_prompt
from vcenter_event_assistant.services.llm.llm_factory import build_chat_model
from vcenter_event_assistant.services.llm.llm_invoke import stream_chat_to_text
from vcenter_event_assistant.services.llm.llm_profile import resolve_llm_profile
from vcenter_event_assistant.services.llm.llm_tracing import build_llm_runnable_config
from vcenter_event_assistant.services.llm.llm_user_errors import _is_timeout_like
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

#: 同じ利用者が同時に走らせられる生成の数（このプロセスの中）。
MAX_CONCURRENT_PER_OWNER = 1
_AGAIN = "プレビューからやり直してください。"
#: 利用者に返す決まった文（符号 → 文）。LLM の出力や例外の文は入れない。
FAILURE_MESSAGES = {
    "preview_expired": f"プレビューの期限が切れたか、すでに使われています。{_AGAIN}",
    LLM_TEXT_LIMIT_ERROR_CODE: f"このインシデントの生成した文が上限（{MAX_LLM_TEXTS_PER_INCIDENT} 件）に達しています。"
    "古い文を削除してから生成してください。",
    "incident_llm_text_limit_after_generate": "生成した文を保存する前に、このインシデントの文が上限"
    f"（{MAX_LLM_TEXTS_PER_INCIDENT} 件）に達したため、保存していません。古い文を削除してから、{_AGAIN}",
    "incident_llm_input_too_large": "送る内容が入力の上限を超えています。対象を絞ってプレビューを作り直してください。",
    "incident_llm_generate_busy": "生成を実行中です。終わってから再度お試しください。",
    "incident_llm_timeout": f"LLM の応答が時間内に返りませんでした。生成した文はありません。{_AGAIN}",
    "incident_llm_failed": f"LLM の呼び出しに失敗しました。生成した文はありません。{_AGAIN}",
    "incident_llm_invalid_output": f"LLM の応答を読めませんでした。生成した文はありません。{_AGAIN}",
    "incident_llm_no_grounded_text": "根拠の行を示せる文を LLM が返さなかったため、保存しませんでした。"
    f"問題が無かったという意味ではありません。{_AGAIN}",
    "incident_gone": "インシデントが見つかりません。",
    "incident_llm_generate_error": f"生成に失敗しました。生成した文はありません。{_AGAIN}",
}
_STATUS = {
    "incident_llm_generate_busy": 429, "incident_llm_timeout": 504, "incident_llm_failed": 502,
    "incident_llm_invalid_output": 502, "incident_llm_no_grounded_text": 422, "incident_gone": 404,
    "incident_llm_generate_error": 500,
}

_running: Counter[str] = Counter()
# 切断で要求が取り消されても、生成のタスクを最後まで持っておく。
_tasks: set[asyncio.Task[Any]] = set()


class GenerateRefused(Exception):
    """生成を断る・失敗した。``detail`` は決まった文、``code`` は ``X-VEA-Error-Code``。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
        self.status = _STATUS.get(code, 409)
        self.detail = FAILURE_MESSAGES[code]


@dataclass(frozen=True)
class GenerateRequest:
    incident_id: UUID
    preview_id: UUID
    input_sha256: str
    owner_key: str
    generated_by: str
    username: str
    user_id: Any
    ip: str | None


@dataclass(frozen=True)
class GenerateResult:
    row: IncidentLlmText
    #: 出力の項目のうち保存しなかった数（``GeneratedText.dropped_sentences``）。
    dropped_sentences: int


@dataclass(frozen=True)
class _Consumed:
    kind: str
    target_scope: str
    period_from: Any
    period_to: Any
    payload: dict[str, Any]
    reverse_map: dict[str, str]
    refs: dict[str, Any]
    input_sha256: str
    input_summary: dict[str, Any]
    estimated_input_tokens: int


def llm_timeout_seconds(settings: Settings) -> float:
    """LLM の呼び出しの時間切れ（``GET /config`` の ``incident_llm_summary_timeout_seconds`` と同じ値）。"""
    return resolve_llm_profile(settings, purpose="chat").timeout_seconds


async def generate_llm_text(request: GenerateRequest, settings: Settings) -> GenerateResult:
    """生成して保存した行を返す。断るときと失敗したときは ``GenerateRefused``。"""
    await purge_expired_llm_previews_committed(settings=settings)
    if _running[request.owner_key] >= MAX_CONCURRENT_PER_OWNER:
        _audit_failed(request, None, "incident_llm_generate_busy")
        raise GenerateRefused("incident_llm_generate_busy")
    _running[request.owner_key] += 1
    task = asyncio.ensure_future(_run(request, settings))
    _tasks.add(task)
    task.add_done_callback(_finished)
    # 要求が取り消されても（利用者の切断）、生成のタスクは止めない。
    return await asyncio.shield(task)


def _finished(task: asyncio.Task[Any]) -> None:
    """切断で待つ側がいなくなっても、例外を取り出しておく（失敗は ``_run`` で監査に記録済み）。"""
    _tasks.discard(task)
    if not task.cancelled():
        task.exception()


async def _run(request: GenerateRequest, settings: Settings) -> GenerateResult:
    consumed: _Consumed | None = None
    try:
        consumed = await _consume(request, settings)
        material = canonical_payload_json(consumed.payload)
        if hashlib.sha256(material.encode("utf-8")).hexdigest() != consumed.input_sha256:
            raise GenerateRefused("preview_expired")
        raw, provider, model = await _call(settings, consumed.kind, material)
        generated = _validated(raw, consumed)
        row = await _save(request, settings, consumed, generated, provider, model)
    except GenerateRefused as exc:
        _audit_failed(request, consumed, exc.code)
        raise
    except asyncio.CancelledError:
        _audit_failed(request, consumed, "cancelled")
        raise
    except Exception as exc:
        # 想定外の例外（保存の時点の DB の失敗など）も決まった文で返す。例外の文は応答とログに出さない。
        _audit_failed(request, consumed, type(exc).__name__)
        raise GenerateRefused("incident_llm_generate_error") from None
    finally:
        _running[request.owner_key] -= 1
        if _running[request.owner_key] <= 0:
            del _running[request.owner_key]
    audit(
        "incident.llm_text.generate", **_audit_fields(request, consumed),
        provider=provider, model=model, sentences=generated.sentence_count,
    )
    return GenerateResult(row, generated.dropped_sentences)


def _conditions(request: GenerateRequest) -> tuple[Any, ...]:
    """使ってよい一時保存の条件（4.2 の 3）。期限は、先の削除が失敗していても、ここで確かめる。"""
    return (
        IncidentLlmPreview.id == request.preview_id,
        IncidentLlmPreview.incident_id == request.incident_id,
        IncidentLlmPreview.owner_key == request.owner_key,
        IncidentLlmPreview.expires_at > utcnow(),
        IncidentLlmPreview.input_sha256 == request.input_sha256,
    )


async def _consume(request: GenerateRequest, settings: Settings) -> _Consumed:
    """消費の前に断るものを確かめてから、一時保存を 1 回だけ取り出す（4.2 の 3）。"""
    await _precheck(request, settings)
    return await _take(request, settings)


async def _precheck(request: GenerateRequest, settings: Settings) -> None:
    """件数の上限と入力の上限を、消費せずに確かめる（読むだけの短いセッション）。"""
    async with session_scope(settings=settings, isolate_memory=True) as session:
        if await count_llm_texts(session, request.incident_id) >= MAX_LLM_TEXTS_PER_INCIDENT:
            raise GenerateRefused(LLM_TEXT_LIMIT_ERROR_CODE)
        tokens = await session.scalar(
            select(IncidentLlmPreview.estimated_input_tokens).where(*_conditions(request))
        )
    if tokens is None:
        raise GenerateRefused("preview_expired")
    if tokens > settings.llm_chat_max_input_tokens:
        raise GenerateRefused("incident_llm_input_too_large")


async def _take(request: GenerateRequest, settings: Settings) -> _Consumed:
    """条件つきの ``DELETE ... RETURNING`` で取り出して確定させる。送る値は、消した行から返った値だけを使う。

    並行の要求は、PostgreSQL では行のロックで、SQLite では書き込みのロックで直列になり、後の側は 0 行になる。
    """
    table = IncidentLlmPreview.__table__
    statement = delete(table).where(*_conditions(request)).returning(
        table.c.kind, table.c.target_scope, table.c.period_from, table.c.period_to, table.c.payload,
        table.c.reverse_map, table.c.refs, table.c.input_sha256, table.c.input_summary,
        table.c.estimated_input_tokens,
    )
    async with session_scope(settings=settings, isolate_memory=True) as session:
        row = (await without_values(session.execute(statement))).mappings().first()
    if row is None:
        raise GenerateRefused("preview_expired")
    return _Consumed(**row)


async def _call(settings: Settings, kind: str, material: str) -> tuple[str, str, str]:
    """時間切れつきで呼ぶ。例外の文は残さず、型の名前だけをログに出す（要求や応答の文を含みうるため）。"""
    code: str | None = None
    try:
        async with asyncio.timeout(llm_timeout_seconds(settings)):
            return await invoke_llm(settings, kind, material)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        code = "incident_llm_timeout" if _is_timeout_like(exc) else "incident_llm_failed"
        logger.warning("incident llm call failed error_type=%s", type(exc).__name__)
    raise GenerateRefused(code)


async def invoke_llm(settings: Settings, kind: str, material: str) -> tuple[str, str, str]:
    """``(出力, 呼び出し方, モデル)`` を返す。WEB 検索（ツール）は使わない（6.4）。"""
    if settings.mock_mode:
        text, _, _ = await stream_chat_to_text(build_mock_incident_summary_model(), build_messages(kind, material))
        return text, "mock", "vea-mock-incident-summary"
    profile = resolve_llm_profile(settings, purpose="chat")
    if profile.provider == "copilot_cli":
        system, user = build_prompt(kind, material)
        text = await run_copilot_cli_incident_completion(settings, system_prompt=system, prompt=user)
        return text, profile.provider, profile.model
    # トレースの metadata は実行の種類とモデルだけ（インシデントの ID と名前は入れない。8.4）。
    config = build_llm_runnable_config(settings, run_kind="incident_summary")
    model = build_chat_model(settings, purpose="chat", config=config)
    text, _, _ = await stream_chat_to_text(model, build_messages(kind, material), config=config)
    return text, str(profile.provider), profile.model


def _validated(raw: str, consumed: _Consumed) -> Any:
    code: str | None = None
    try:
        return validate_output(raw, payload=consumed.payload, refs=consumed.refs, reverse_map=consumed.reverse_map)
    except OutputInvalid:
        code = "incident_llm_invalid_output"
    except NoGroundedText:
        code = "incident_llm_no_grounded_text"
    raise GenerateRefused(code)


async def _save(
    request: GenerateRequest, settings: Settings, consumed: _Consumed, generated: Any, provider: str, model: str,
) -> IncidentLlmText:
    row = IncidentLlmText(
        incident_id=request.incident_id, kind=consumed.kind, target_scope=consumed.target_scope,
        body=generated.body, period_from=consumed.period_from, period_to=consumed.period_to,
        evidence=generated.evidence, provider=provider[:64], model=model[:256], input_sha256=consumed.input_sha256,
        input_summary=consumed.input_summary, estimated_input_tokens=consumed.estimated_input_tokens,
        output_chars=generated.output_chars, generated_by=request.generated_by, generated_at=utcnow(),
    )
    code: str | None = None
    try:
        async with session_scope(settings=settings, isolate_memory=True) as session:
            await save_llm_text(session, row)
        return row
    except IncidentNotFound:
        code = "incident_gone"
    except LlmTextLimitReached:
        # 一時保存を消費して LLM も呼んだ後。消費の前の上限（同じプレビューで送り直せる）と符号を分ける。
        code = "incident_llm_text_limit_after_generate"
    raise GenerateRefused(code)


def _audit_fields(request: GenerateRequest, consumed: _Consumed | None) -> dict[str, Any]:
    """8.4 の欄だけ（プロバイダ・モデル・文の数・失敗の種類は呼ぶ側で足す）。件数は区分の名前と数だけ。"""
    fields: dict[str, Any] = {
        "username": request.username, "user_id": request.user_id, "ip": request.ip, "incident_id": request.incident_id,
    }
    if consumed is not None:
        summary = consumed.input_summary
        fields |= {
            "kind": consumed.kind, "target_scope": consumed.target_scope, "input_sha256": consumed.input_sha256,
            "sections": _counts(summary.get("sections")),
        }
    return fields


def _counts(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    return ",".join(f"{k}:{v}" for k, v in sorted(value.items()) if isinstance(v, int)) or None


def _audit_failed(request: GenerateRequest, consumed: _Consumed | None, reason: str) -> None:
    audit("incident.llm_text.generate_failed", level=logging.WARNING, **_audit_fields(request, consumed), reason=reason)
