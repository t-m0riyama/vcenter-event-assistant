"""生成（``POST /api/incidents/{id}/llm-texts``）のテスト（Issue #555 の PR D2b。計画書 4.2・8 章・9.3・9.4）。

外部の LLM は呼ばない。``build_chat_model`` と copilot_cli の入口を差し替え、受け取った要求を全部記録する。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import Depends
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import OperationalError

from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import Incident, IncidentLlmPreview, IncidentLlmText
from vcenter_event_assistant.mocks.mock_llm import mock_incident_summary_reply
from vcenter_event_assistant.services import incident_llm_generate as generate_service
from vcenter_event_assistant.services import incident_llm_preview as preview_service
from vcenter_event_assistant.services.incident_llm_previews import canonical_payload_json
from vcenter_event_assistant.services.llm import incident_llm_prompt as prompt
from vcenter_event_assistant.settings import get_settings
from tests import test_incident_llm_preview_api as preview_api
from tests.test_incident_llm_preview_api import HOST_NAME, _add, _event, _incident, _now, _preview
from tests.test_incident_llm_preview_canaries import CANARIES, _seed

pytestmark = pytest.mark.asyncio
# プレビューのテストのフィクスチャ（機能の有効化と、組み立ての記録）を使う。
enabled = preview_api.enabled
builds = preview_api.builds
CANARY = "CANARY-LLM-ERROR-9f2c"
#: LLM の出力の目印。保存した文には出てよいが、ログと監査には出ない。
OUT = "OUTCANARY-7788"


@pytest.fixture(autouse=True)
async def _no_leftover_generation():
    """切断のテストや止まった変異で残った生成のタスクを、上限つきで止める（次のテストを止めない）。"""
    yield
    tasks = list(generate_service._tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=5)
    generate_service._running.clear()
    # 取り出しのセッションの中で LLM を呼ぶ変異（M10）では、取り消された接続の close が戻らず、conftest の
    # 後片付けが止まる。ここで上限つきで片付け、止まったら DB を捨てて落とす（conftest の後片付けは空振りになる）。
    try:
        await asyncio.wait_for(db.reset_db(), 5)
    except TimeoutError:
        db._engine = db._isolated_memory_engine = db._session_factory = None
        pytest.fail("DB の後片付けが 5 秒で終わらない（生成が DB の接続を持ったまま止まった）")


class FakeLlm:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.configs: list[Any] = []
        self.reply: Callable[[str], str] = mock_incident_summary_reply
        self.error: BaseException | None = None
        self.started = asyncio.Event()
        self.release: asyncio.Event | None = None
        self.during: Callable[[], Awaitable[None]] | None = None

    async def answer(self, contents: list[str]) -> str:
        self.calls.append(contents)
        self.started.set()
        if self.during is not None:
            # 取り出しのセッションを持ったまま LLM を呼ぶと（変異 M10）、ここでの書き込みが SQLite のロックを待って
            # 止まり、取り消された接続の後片付けも戻らない。書き込む前に、取り出し用のプールの接続が返っていることを見る。
            isolated = db._isolated_memory_engine
            assert isolated is None or isolated.pool.checkedout() == 0, "LLM を呼ぶ間に DB の接続を持っている"
            await self.during()
        if self.release is not None:
            await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.reply(prompt.material_of(contents[-1]))


@pytest.fixture
def llm(monkeypatch) -> FakeLlm:
    fake = FakeLlm()

    class Model(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "fake"

        def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
            raise NotImplementedError

        async def _agenerate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kw: Any) -> ChatResult:
            reply = await fake.answer([str(m.content) for m in messages])
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply))])

    def build(settings, *, purpose, config=None):
        assert purpose == "chat"
        return Model()

    async def copilot(settings, *, system_prompt: str, prompt: str) -> str:
        return await fake.answer([system_prompt, prompt])

    real_config = generate_service.build_llm_runnable_config

    def config(settings, **kw):
        fake.configs.append(real_config(settings, **kw))
        return fake.configs[-1]

    monkeypatch.setattr(generate_service, "build_chat_model", build)
    monkeypatch.setattr(generate_service, "run_copilot_cli_incident_completion", copilot)
    monkeypatch.setattr(generate_service, "build_llm_runnable_config", config)
    return fake


def _path(incident_id: UUID) -> str:
    return f"/api/incidents/{incident_id}/llm-texts"


async def _prepared(client, *, scope: str = "all") -> tuple[UUID, dict[str, Any]]:
    now = _now()
    incident_id = await _incident(started_at=now - timedelta(hours=1))
    await _add(_event(incident_id, uuid4(), "host-1", at=now - timedelta(minutes=30)))
    response = await _preview(client, incident_id, target_scope=scope)
    assert response.status_code == 200, response.text
    return incident_id, response.json()


#: 1 つの要求を待つ上限。時間切れや取り消しが効かないときに、テストが止まったままにならず落ちるようにする。
WAIT_SECONDS = 5


async def _generate(client, incident_id: UUID, preview: dict[str, Any], **override: Any):
    body = {"preview_id": preview["preview_id"], "input_sha256": preview["input_sha256"], **override}
    return await asyncio.wait_for(client.post(_path(incident_id), json=body), WAIT_SECONDS)


async def _count(model: Any) -> int:
    async with db.session_scope() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def _texts() -> list[IncidentLlmText]:
    async with db.session_scope() as session:
        return list((await session.scalars(select(IncidentLlmText))).all())


def _audits(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "vcenter_event_assistant.audit"]


def _assert_no_material(caplog, preview: dict[str, Any], *extra: str) -> None:
    """監査を含むすべてのロガーに、トークン・材料の区切り・LLM の出力の目印・元の名前が出ないこと（8.4）。"""
    assert "__LM_" in json.dumps(preview["payload"]), "材料にトークンが無いと確かめにならない"
    logs = "\n".join(f"[{r.name}] {r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    # 1〜3 字の名前（テストの利用者の ``t`` など）は、ほかの語の一部と区別できないので外す。
    originals = [t["original"] for t in preview["token_map"] if len(t["original"]) >= 4]
    assert HOST_NAME in originals or HOST_NAME not in json.dumps(preview["token_map"], ensure_ascii=False)
    assert [m for m in ("__LM_", "<<<材料", OUT, CANARY, *originals, *extra) if m in logs] == []


def _reply_with_host(preview: dict[str, Any]) -> Callable[[str], str]:
    [host] = [t["token"] for t in preview["token_map"] if t["original"] == HOST_NAME]
    return lambda material: json.dumps({"period_summary": [{"text": f"{host} が切断 {OUT}", "refs": ["E1"]}]})


async def _fill(incident_id: UUID, n: int) -> None:
    now = _now()
    await _add(*[IncidentLlmText(
        incident_id=incident_id, kind="report_draft", target_scope="all", body={}, period_from=now, period_to=now,
        evidence=[], provider="p", model="m", input_sha256="0" * 64, input_summary={}, estimated_input_tokens=1,
        output_chars=1, generated_by="t", generated_at=now) for _ in range(n)])


# --- 送るものと保存するもの（4.0・4.2・9.4） ---


async def test_generation_sends_the_previewed_payload_and_saves(enabled, client, builds, llm, caplog, monkeypatch):
    incident_id, preview = await _prepared(client)
    # プレビューの後に期間の中のイベントが届いても（取り込みの遅れ）、送るのはプレビューの構造である。
    await _add(_event(incident_id, uuid4(), "host-9", at=_now() - timedelta(minutes=10), name="LATE-HOST"))
    async with db.session_scope() as session:
        before = await session.get(Incident, incident_id)
        assert before is not None
        revision, updated_at = before.revision, before.updated_at

    async def no_rebuild(*args: Any, **kw: Any) -> Any:
        raise AssertionError("生成ではタイムラインを組み立て直さない")

    monkeypatch.setattr(preview_service, "build_incident_timeline_view", no_rebuild)
    llm.reply = _reply_with_host(preview)
    with caplog.at_level(logging.DEBUG):
        response = await _generate(client, incident_id, preview)
    assert response.status_code == 201, response.text
    [contents] = llm.calls
    material = prompt.material_of(contents[-1])
    assert material == canonical_payload_json(preview["payload"])
    assert hashlib.sha256(material.encode()).hexdigest() == preview["input_sha256"]
    assert "LATE-HOST" not in "".join(contents)
    data = response.json()
    [row] = await _texts()
    assert data["id"] == row.id and data["body"] == row.body and data["kind"] == "investigation_summary"
    stored = json.dumps([row.body, row.evidence], ensure_ascii=False)
    assert "__LM_" not in stored and row.body["period_summary"][0]["text"] == f"{HOST_NAME} が切断 {OUT}"
    assert data["dropped_sentences"] == 0
    assert row.input_sha256 == preview["input_sha256"]
    assert row.estimated_input_tokens == preview["estimated_input_tokens"]
    # 何をもとに作ったか（区画ごとの件数・外した区画・写しだけか）を、プレビューから写す。
    assert row.input_summary["sections"]["events"] == 1
    assert row.input_summary["token_trimmed"] == preview["token_trimmed"]
    assert row.input_summary["omitted_sections"] == 0 and row.input_summary["copies_only"] is False
    assert row.generated_by and row.provider and row.model and row.output_chars > 0
    assert await _count(IncidentLlmPreview) == 0
    async with db.session_scope() as session:
        after = await session.get(Incident, incident_id)
        assert after is not None and (after.revision, after.updated_at) == (revision, updated_at)
    [audit] = [a for a in _audits(caplog) if "incident.llm_text.generate " in a + " "]
    assert "sentences=" in audit and f"input_sha256={preview['input_sha256']}" in audit
    _assert_no_material(caplog, preview)
    assert llm.configs[0]["metadata"]["run_kind"] == "incident_summary"


async def test_linked_preview_is_saved_as_linked(enabled, client, builds, llm):
    incident_id, preview = await _prepared(client, scope="linked")
    assert (await _generate(client, incident_id, preview)).status_code == 201
    assert [row.target_scope for row in await _texts()] == ["linked"]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_a_preview_is_consumed_once_even_concurrently(incident_db, enabled, client, builds, llm, monkeypatch):
    monkeypatch.setattr(generate_service, "MAX_CONCURRENT_PER_OWNER", 2)
    incident_id, preview = await _prepared(client)
    responses = await asyncio.gather(_generate(client, incident_id, preview), _generate(client, incident_id, preview))
    assert sorted(r.status_code for r in responses) == [201, 409]
    [refused] = [r for r in responses if r.status_code == 409]
    assert refused.headers["X-VEA-Error-Code"] == "preview_expired"
    assert len(llm.calls) == 1 and await _count(IncidentLlmText) == 1
    again = await _generate(client, incident_id, preview)
    assert again.status_code == 409 and len(llm.calls) == 1


@pytest.mark.parametrize("case", ["expired", "other_owner", "other_incident", "hash", "replaced"])
async def test_unusable_previews_are_409_without_calling_the_llm(
    enabled, client, operator_client, builds, llm, caplog, case,
):
    incident_id, preview = await _prepared(client)
    target, override, caller = incident_id, {}, client
    if case == "expired":
        async with db.session_scope() as session:
            await session.execute(update(IncidentLlmPreview).values(expires_at=_now() - timedelta(seconds=1)))
    elif case == "other_owner":
        caller = operator_client
    elif case == "other_incident":
        target = await _incident(started_at=_now() - timedelta(hours=1))
    elif case == "hash":
        override = {"input_sha256": "0" * 64}
    else:
        await _preview(client, incident_id, kind="report_draft")
    with caplog.at_level(logging.DEBUG):
        response = await _generate(caller, target, preview, **override)
    assert response.status_code == 409 and response.headers["X-VEA-Error-Code"] == "preview_expired"
    assert llm.calls == [] and await _count(IncidentLlmText) == 0
    _assert_no_material(caplog, preview)


async def test_the_taken_payload_is_checked_against_the_hash(enabled, client, builds, llm):
    """取り出した ``payload`` のハッシュが ``input_sha256`` と違えば（行の書き換え）、送らずに断る（4.2 の 4）。"""
    incident_id, preview = await _prepared(client)
    changed = {**preview["payload"], "events": []}
    async with db.session_scope() as session:
        await session.execute(update(IncidentLlmPreview).values(payload=changed))
    response = await _generate(client, incident_id, preview)
    assert response.status_code == 409 and response.headers["X-VEA-Error-Code"] == "preview_expired"
    assert llm.calls == [] and await _count(IncidentLlmText) == 0


async def test_an_expired_preview_is_refused_even_if_the_purge_failed(enabled, client, builds, llm, monkeypatch):
    """期限切れの削除は失敗しても要求を落とさない。そのときも、期限の条件で断る（4.2 の 2・3）。"""
    incident_id, preview = await _prepared(client)
    async with db.session_scope() as session:
        await session.execute(update(IncidentLlmPreview).values(expires_at=_now() - timedelta(seconds=1)))

    async def purge_failed(**kw: Any) -> int:
        return 0

    monkeypatch.setattr(generate_service, "purge_expired_llm_previews_committed", purge_failed)
    response = await _generate(client, incident_id, preview)
    assert response.status_code == 409 and response.headers["X-VEA-Error-Code"] == "preview_expired"
    assert llm.calls == [] and await _count(IncidentLlmPreview) == 1


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_a_preview_consumed_between_the_check_and_the_take_is_not_sent_twice(
    incident_db, enabled, client, builds, llm, monkeypatch,
):
    """確かめた後、取り出す前に、ほかの要求が同じプレビューを消費して確定させた場合（交互に入った場合を手で作る）。"""
    monkeypatch.setattr(generate_service, "MAX_CONCURRENT_PER_OWNER", 2)
    incident_id, preview = await _prepared(client)
    real_take = generate_service._take
    inner: list[Any] = []
    entered: list[bool] = []

    async def take(request, settings):
        if not entered:  # 外側の要求だけが割り込ませる（内側の要求はそのまま取り出す）
            entered.append(True)
            inner.append(await _generate(client, incident_id, preview))
        return await real_take(request, settings)

    monkeypatch.setattr(generate_service, "_take", take)
    outer = await _generate(client, incident_id, preview)
    assert inner[0].status_code == 201
    assert outer.status_code == 409 and outer.headers["X-VEA-Error-Code"] == "preview_expired"
    assert len(llm.calls) == 1 and await _count(IncidentLlmText) == 1


@pytest.mark.parametrize("incident_db", ["postgres"], indirect=True)
async def test_a_take_waiting_on_the_row_lock_gets_nothing(incident_db, enabled, client, builds, llm, monkeypatch):
    """ほかの取り出しが行を消して確定する前に取り出しに入ると、行のロックを待ち、確定の後は 0 行で断る。"""
    incident_id, preview = await _prepared(client)
    real_take = generate_service._take
    seen: dict[str, bool] = {}

    async def take(request, settings):
        async with db.session_scope(isolate_memory=True) as other:
            await other.execute(delete(IncidentLlmPreview).where(IncidentLlmPreview.id == request.preview_id))
            waiting = asyncio.create_task(real_take(request, settings))
            await asyncio.sleep(0.5)
            seen["waited"] = not waiting.done()
        return await asyncio.wait_for(waiting, 5)

    monkeypatch.setattr(generate_service, "_take", take)
    response = await _generate(client, incident_id, preview)
    assert seen["waited"], "行のロックを待っていない"
    assert response.status_code == 409 and response.headers["X-VEA-Error-Code"] == "preview_expired"
    assert llm.calls == []


async def test_the_limit_is_checked_before_consuming(enabled, client, builds, llm):
    incident_id, preview = await _prepared(client)
    await _fill(incident_id, 200)
    response = await _generate(client, incident_id, preview)
    assert response.status_code == 409 and response.headers["X-VEA-Error-Code"] == "incident_llm_text_limit"
    assert llm.calls == [] and await _count(IncidentLlmPreview) == 1
    # 古い文を消せば、同じプレビューで生成できる。
    async with db.session_scope() as session:
        await session.execute(IncidentLlmText.__table__.delete().where(IncidentLlmText.id.in_(
            select(IncidentLlmText.id).limit(1).scalar_subquery())))
    assert (await _generate(client, incident_id, preview)).status_code == 201


async def test_the_limit_reached_during_the_call_saves_nothing(enabled, client, builds, llm):
    incident_id, preview = await _prepared(client)

    async def fill() -> None:
        await _fill(incident_id, 200)

    llm.during = fill
    response = await _generate(client, incident_id, preview)
    # 消費の前の上限（同じプレビューで送り直せる）と分け、消費して LLM も呼んだ後だと分かる符号にする。
    assert response.status_code == 409
    assert response.headers["X-VEA-Error-Code"] == "incident_llm_text_limit_after_generate"
    assert "保存していません" in response.json()["detail"]
    assert await _count(IncidentLlmText) == 200 and await _count(IncidentLlmPreview) == 0


async def test_an_oversized_preview_is_409_and_kept(enabled, client, builds, llm, monkeypatch):
    incident_id, preview = await _prepared(client)
    async with db.session_scope() as session:
        await session.execute(update(IncidentLlmPreview).values(estimated_input_tokens=10**9))
    response = await _generate(client, incident_id, preview)
    assert response.status_code == 409 and response.headers["X-VEA-Error-Code"] == "incident_llm_input_too_large"
    assert llm.calls == [] and await _count(IncidentLlmPreview) == 1


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_an_incident_deleted_during_the_call_is_404(incident_db, enabled, client, builds, llm):
    incident_id, preview = await _prepared(client)

    async def delete() -> None:
        async with db.session_scope(isolate_memory=True) as session:
            await session.execute(Incident.__table__.delete().where(Incident.id == incident_id))

    llm.during = delete
    assert (await _generate(client, incident_id, preview)).status_code == 404
    assert await _count(IncidentLlmText) == 0


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_no_transaction_is_held_during_the_call(incident_db, enabled, open_client, builds, llm):
    """認証の依存関係のセッションも含め、LLM を呼ぶ間はトランザクションを持たない（9.4）。"""
    from vcenter_event_assistant.api import deps
    from vcenter_event_assistant.main import create_app

    app = create_app()
    sessions: list[Any] = []

    async def recording(settings=Depends(deps.get_app_settings)):
        async for session in deps.get_session(settings):
            sessions.append(session)
            yield session

    seen: dict[str, Any] = {}

    async def during() -> None:
        seen["open"] = [s.in_transaction() for s in sessions]
        # 呼び出しの間に、インシデントの編集（書き込み）が通る。
        async with db.session_scope(isolate_memory=True) as session:
            await session.execute(update(Incident).values(title="edited"))
        if get_settings().database_url.startswith("postgresql"):
            async with db.session_scope(isolate_memory=True) as session:
                seen["idle"] = await session.scalar(text(
                    "select count(*) from pg_stat_activity where datname = current_database() "
                    "and state = 'idle in transaction' and pid <> pg_backend_pid()"))

    app.dependency_overrides[deps.get_session] = recording
    llm.during = during
    async with open_client("operator", app=app) as c:
        incident_id, preview = await _prepared(c)
        sessions.clear()
        assert (await _generate(c, incident_id, preview)).status_code == 201
    assert seen["open"] and not any(seen["open"])
    assert seen.get("idle", 0) == 0


# --- 失敗（8.1）。決まった文だけを返し、一時保存は消費したまま ---


@pytest.mark.parametrize(("case", "status", "code"), [
    ("error", 502, "incident_llm_failed"),
    ("timeout", 504, "incident_llm_timeout"),
    ("invalid", 502, "incident_llm_invalid_output"),
    ("ungrounded", 422, "incident_llm_no_grounded_text"),
])
async def test_failures_return_fixed_messages(enabled, client, builds, llm, caplog, monkeypatch, case, status, code):
    incident_id, preview = await _prepared(client)
    if case == "error":
        llm.error = RuntimeError(f"bad request {CANARY} {OUT} {HOST_NAME} __LM_HOST_001__ <<<材料")
    elif case == "timeout":
        monkeypatch.setattr(generate_service, "llm_timeout_seconds", lambda settings: 0.05)
        llm.release = asyncio.Event()
    elif case == "invalid":
        llm.reply = lambda material: f"not json {CANARY} {OUT}"
    else:
        llm.reply = lambda material: json.dumps({"period_summary": [{"text": f"{CANARY} {OUT}", "refs": ["Z9"]}]})
    with caplog.at_level(logging.DEBUG):
        response = await _generate(client, incident_id, preview)
    assert response.status_code == status and response.headers["X-VEA-Error-Code"] == code
    detail = response.json()["detail"]
    assert detail in generate_service.FAILURE_MESSAGES.values()
    if case == "ungrounded":
        assert "問題が無かったという意味ではありません" in detail
    assert CANARY not in response.text and OUT not in response.text
    _assert_no_material(caplog, preview)
    assert any(f"reason={code}" in a and "generate_failed" in a for a in _audits(caplog))
    assert await _count(IncidentLlmText) == 0
    # 送った後の失敗では、一時保存は戻らない。プレビューからやり直す（4.2 の注意点）。
    llm.error, llm.release, llm.reply = None, None, mock_incident_summary_reply
    assert (await _generate(client, incident_id, preview)).headers["X-VEA-Error-Code"] == "preview_expired"


async def test_an_unexpected_error_is_a_fixed_message(enabled, client, builds, llm, caplog, monkeypatch):
    """保存の時点の DB の失敗など、想定外の例外も決まった文と符号で返し、例外の文は出さない。"""
    incident_id, preview = await _prepared(client)
    llm.reply = _reply_with_host(preview)

    async def broken(session, row):
        raise OperationalError(f"UPDATE incidents {CANARY}", {"p": HOST_NAME}, Exception("database is locked"))

    monkeypatch.setattr(generate_service, "save_llm_text", broken)
    with caplog.at_level(logging.DEBUG):
        response = await _generate(client, incident_id, preview)
    assert response.status_code == 500
    assert response.headers["X-VEA-Error-Code"] == "incident_llm_generate_error"
    assert response.json()["detail"] == generate_service.FAILURE_MESSAGES["incident_llm_generate_error"]
    assert "プレビューからやり直してください" in response.text and CANARY not in response.text
    assert any("reason=OperationalError" in a for a in _audits(caplog))
    _assert_no_material(caplog, preview, "database is locked")
    assert not generate_service._running and await _count(IncidentLlmText) == 0


async def test_a_disconnected_request_still_saves(enabled, client, builds, llm, caplog):
    """利用者が切断しても LLM への要求は止めず、返った文を保存する（画面は一覧を読み直す。4.2）。"""
    incident_id, preview = await _prepared(client)
    llm.release = asyncio.Event()
    llm.reply = _reply_with_host(preview)
    with caplog.at_level(logging.DEBUG):
        request = asyncio.create_task(_generate(client, incident_id, preview))
        await asyncio.wait_for(llm.started.wait(), 5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        llm.release.set()
        for _ in range(100):
            if await _count(IncidentLlmText):
                break
            await asyncio.sleep(0.05)
    assert await _count(IncidentLlmText) == 1
    assert any("incident.llm_text.generate " in a + " " for a in _audits(caplog))
    _assert_no_material(caplog, preview)


async def test_a_cancelled_generation_is_audited_without_material(enabled, client, builds, llm, caplog):
    """停止で生成のタスクが取り消されたときも、監査とログに材料と出力が出ない。"""
    incident_id, preview = await _prepared(client)
    llm.release = asyncio.Event()
    with caplog.at_level(logging.DEBUG):
        request = asyncio.create_task(_generate(client, incident_id, preview))
        await asyncio.wait_for(llm.started.wait(), 5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        [inner] = list(generate_service._tasks)
        inner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(inner, 5)
    assert any("reason=cancelled" in a for a in _audits(caplog))
    _assert_no_material(caplog, preview)
    assert not generate_service._running


async def test_one_generation_per_user_at_a_time(enabled, client, operator_client, builds, llm, caplog):
    first_incident, first = await _prepared(client)
    second_incident, second = await _prepared(client)
    llm.release = asyncio.Event()
    running = asyncio.create_task(_generate(client, first_incident, first))
    await asyncio.wait_for(llm.started.wait(), 5)
    with caplog.at_level(logging.DEBUG):
        busy = await _generate(client, second_incident, second)
    assert busy.status_code == 429 and busy.headers["X-VEA-Error-Code"] == "incident_llm_generate_busy"
    _assert_no_material(caplog, second)
    # ほかの利用者は待たない。断った要求の一時保存は残る。
    other_incident, other = await _prepared(operator_client)
    other_task = asyncio.create_task(_generate(operator_client, other_incident, other))

    async def both_called() -> None:
        while len(llm.calls) < 2:
            await asyncio.sleep(0.01)

    # 1 人目の生成が終わる前に、ほかの利用者の LLM が呼ばれる。
    await asyncio.wait_for(both_called(), 5)
    llm.release.set()
    assert (await running).status_code == 201 and (await other_task).status_code == 201
    assert (await _generate(client, second_incident, second)).status_code == 201


# --- 確かめる順・権限・設定（9.5） ---


async def test_generation_is_404_while_the_feature_is_off(monkeypatch, client, llm):
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "false")
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    assert (await client.post(_path(uuid4()), json={"bogus": 1})).status_code == 404
    assert llm.calls == []


async def test_generation_is_503_without_llm_and_409_without_anonymization(monkeypatch, client, llm):
    monkeypatch.setenv("INCIDENT_LLM_SUMMARY_ENABLED", "true")
    get_settings.cache_clear()
    body = {"preview_id": str(uuid4()), "input_sha256": "0" * 64}
    unset = await client.post(_path(uuid4()), json=body)
    assert unset.status_code == 503 and unset.headers["X-VEA-Error-Code"] == "llm_not_configured"
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_ANONYMIZATION_ENABLED", "false")
    get_settings.cache_clear()
    response = await client.post(_path(uuid4()), json=body)
    assert response.status_code == 409 and response.headers["X-VEA-Error-Code"] == "llm_anonymization_disabled"


@pytest.mark.parametrize(("role", "status"), [(None, 401), ("viewer", 403)])
async def test_generation_needs_an_operator(enabled, open_client, llm, role, status):
    async with open_client(role) as c:
        response = await c.post(_path(uuid4()), json={"preview_id": str(uuid4()), "input_sha256": "0" * 64})
    assert response.status_code == status


@pytest.mark.parametrize("body", [{}, {"preview_id": "x", "input_sha256": "0" * 64},
                                  {"preview_id": str(uuid4()), "input_sha256": "ABC"},
                                  {"preview_id": str(uuid4()), "input_sha256": "0" * 64, "extra": 1}])
async def test_generation_rejects_bad_bodies(enabled, client, llm, body):
    assert (await client.post(_path(uuid4()), json=body)).status_code == 422


async def test_generation_rate_limit_shares_the_chat_bucket() -> None:
    from vcenter_event_assistant.main import _rate_limit_spec

    assert _rate_limit_spec("POST", "/api/incidents/abc/llm-texts") == ("chat", 60)
    assert _rate_limit_spec("GET", "/api/incidents/abc/llm-texts") is None


# --- 最終の要求に目印が出ないこと（9.1・9.3） ---


@pytest.mark.parametrize("provider", ["openai_compatible", "copilot_cli"])
async def test_canaries_do_not_reach_the_final_request(enabled, client, llm, caplog, monkeypatch, provider):
    monkeypatch.setenv("LLM_CHAT_PROVIDER", provider)
    monkeypatch.setenv("LLM_CHAT_API_KEY", "sk-CANARY-KEY")
    get_settings.cache_clear()
    incident_id = await _seed()
    preview = (await client.post(f"/api/incidents/{incident_id}/llm-texts/preview",
                                 json={"kind": "investigation_summary"})).json()
    with caplog.at_level(logging.DEBUG):
        response = await _generate(client, incident_id, preview)
    assert response.status_code == 201, response.text
    [contents] = llm.calls
    sent = json.dumps([contents, llm.configs], default=str, ensure_ascii=False)
    assert [c for c in (*CANARIES, "sk-CANARY-KEY") if c in sent] == []
    assert prompt.material_of(contents[-1]) == canonical_payload_json(preview["payload"])
    logs = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    assert [c for c in (*CANARIES, "sk-CANARY-KEY") if c in logs] == []
    _assert_no_material(caplog, preview)


async def test_mock_mode_uses_the_incident_mock() -> None:
    from vcenter_event_assistant.settings import Settings

    material = json.dumps({"events": [{"id": "E1"}]}, separators=(",", ":"))
    raw, provider, model = await generate_service.invoke_llm(
        Settings(mock_mode=True, database_url="sqlite+aiosqlite:///:memory:"), "report_draft", material)
    assert json.loads(raw)["period_summary"][0]["refs"] == ["E1"]
    assert (provider, model) == ("mock", "vea-mock-incident-summary")
