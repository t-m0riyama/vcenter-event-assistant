"""本物の LLM のクライアント（ChatOpenAI と openai のライブラリ）の経路で、ログに材料と出力が出ないこと
（Issue #555 の PR D2b。計画書 8.4・9.3）。

外部の LLM は呼ばない。127.0.0.1 に偽の OpenAI 互換サーバーを立て、そこへ送らせる。``LOG_LEVEL=DEBUG`` の
ロガーのレベル（``build_logging_dict``）を当て、全ロガーの記録に、トークン・材料の区切り・LLM の出力の目印・
元の名前が出ないことを、成功・400・読めない出力・時間切れで確かめる。
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
import time
from typing import Any

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from vcenter_event_assistant.logging_config import build_logging_dict
from vcenter_event_assistant.mocks.mock_llm import mock_incident_summary_reply
from vcenter_event_assistant.services import incident_llm_generate as generate_service
from vcenter_event_assistant.services.llm import incident_llm_prompt as prompt
from vcenter_event_assistant.settings import Settings, get_settings
from tests import test_incident_llm_preview_api as preview_api
from tests.test_incident_llm_preview_canaries import CANARIES, _seed

pytestmark = [pytest.mark.asyncio, pytest.mark.needs_loopback]
enabled = preview_api.enabled
OUT = "OUTCANARY-5150"
API_KEY = "sk-REAL-CLIENT-KEY"
STATE: dict[str, Any] = {}
#: 時間切れの試験で LLM の時間切れにする秒数。負荷が高いと、偽のサーバーが応答の見出しを返すまでに 0.5 秒を超えることがあり、
#: そのときは要求が届く前に時間切れになって httpx の行も出ない。見出しを返すまでの余裕を十分に取る。
SLOW_TIMEOUT_SECONDS = 3.0
#: 起きたことを待つ上限（固定の時間で待たず、イベントが立つまで待つ。立たなければ失敗）。
EVENT_WAIT_SECONDS = 60.0


def _chunk(content: str | None, finish: str | None = None) -> str:
    delta = {} if content is None else {"role": "assistant", "content": content}
    body = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return "data: " + json.dumps(body) + "\n\n"


async def _completions(request: Request) -> Response:
    raw = await request.json()
    STATE["requests"].append(raw)
    user = raw["messages"][-1]["content"]
    mode = STATE["mode"]
    if mode == "error400":
        # 要求の本文をそのまま返すサーバー（よくある形）。
        return JSONResponse({"error": {"message": f"bad request {OUT} echo: {user[:4000]}"}}, status_code=400)
    if mode == "slow":
        async def slow():
            # 接続が切られるまで送り続ける（自然に終わって「切れた」と数えないよう、上限は試験の待ちより長くする）。
            try:
                yield ": keep\n\n"
                STATE["streaming"].set()
                for _ in range(int(EVENT_WAIT_SECONDS * 2 / 0.1)):
                    await asyncio.sleep(0.1)
                    yield ": keep\n\n"
            finally:
                STATE["disconnected"].set()
        return StreamingResponse(slow(), media_type="text/event-stream")
    if mode == "invalid":
        reply = f"not json {OUT}"
    else:
        data = json.loads(mock_incident_summary_reply(prompt.material_of(user)))
        data["period_summary"][0]["text"] += f" {OUT}"
        reply = json.dumps(data, ensure_ascii=False)

    async def stream():
        yield _chunk(reply)
        yield _chunk(None, "stop")
        yield "data: [DONE]\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream")


_APP = Starlette(routes=[Route("/v1/chat/completions", _completions, methods=["POST"])])


@pytest.fixture(scope="module")
def server():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(_APP, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(5)


@pytest.fixture
def debug_levels():
    """``LOG_LEVEL=DEBUG`` のときのロガーのレベルを当てる。dictConfig は caplog のハンドラを外すので使わない。"""
    config = build_logging_dict(Settings(log_level="DEBUG"))
    saved = {name: logging.getLogger(name).level for name in config["loggers"]}
    for name, spec in config["loggers"].items():
        logging.getLogger(name).setLevel(spec["level"])
    yield
    for name, level in saved.items():
        logging.getLogger(name).setLevel(level)


@pytest.fixture
def real_llm(monkeypatch, server, enabled, debug_levels):
    STATE.update(mode="ok", requests=[], streaming=threading.Event(), disconnected=threading.Event())
    monkeypatch.setenv("LLM_CHAT_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_CHAT_BASE_URL", server + "/v1")
    monkeypatch.setenv("LLM_CHAT_API_KEY", API_KEY)
    monkeypatch.setenv("LLM_CHAT_MODEL", "m")
    # トレースは外へ送らない。
    monkeypatch.setenv("LANGSMITH_TRACING_ENABLED", "false")
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "OPENAI_LOG"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    return server


async def _run(client, caplog) -> tuple[Any, str, list[str]]:
    incident_id = await _seed()
    preview = (await client.post(f"/api/incidents/{incident_id}/llm-texts/preview",
                                 json={"kind": "investigation_summary"})).json()
    originals = [t["original"] for t in preview["token_map"]]
    assert originals and "__LM_" in json.dumps(preview["payload"])
    with caplog.at_level(logging.DEBUG):
        response = await asyncio.wait_for(client.post(
            f"/api/incidents/{incident_id}/llm-texts",
            json={"preview_id": preview["preview_id"], "input_sha256": preview["input_sha256"]}), EVENT_WAIT_SECONDS)
    logs = "\n".join(f"[{r.name}] {r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    # 外部のロガーの記録も捕まえていること（空振りでないこと）を、httpx の INFO の行で確かめる。
    assert "[httpx] HTTP Request: POST http://127.0.0.1:" in logs
    assert STATE["requests"], "偽のサーバーに届いていない"
    return response, logs, originals


def _leaks(logs: str, originals: list[str]) -> list[str]:
    markers = ["__LM_", "<<<材料", OUT, API_KEY, *CANARIES, *originals]
    return [m for m in markers if m in logs]


async def test_success_logs_no_material_or_output(real_llm, client, caplog):
    response, logs, originals = await _run(client, caplog)
    assert response.status_code == 201, response.text
    assert OUT in response.text  # 保存した文には出る（目印が働いている）
    assert _leaks(logs, originals) == []


@pytest.mark.parametrize(("mode", "status"), [("error400", 502), ("invalid", 502)])
async def test_failures_log_no_material_or_output(real_llm, client, caplog, mode, status):
    STATE["mode"] = mode
    response, logs, originals = await _run(client, caplog)
    assert response.status_code == status
    assert _leaks(response.text, originals) == [] and _leaks(logs, originals) == []


async def test_timeout_logs_nothing_and_closes_the_connection(real_llm, client, caplog, monkeypatch):
    STATE["mode"] = "slow"
    monkeypatch.setattr(generate_service, "llm_timeout_seconds", lambda settings: SLOW_TIMEOUT_SECONDS)
    response, logs, originals = await _run(client, caplog)
    assert STATE["streaming"].is_set(), "偽のサーバーが送り始める前に時間切れになった"
    assert response.status_code == 504
    assert _leaks(logs, originals) == []
    # 接続を閉じたことは、偽のサーバーの送る処理が終わったこと（イベント）で待つ。
    assert await asyncio.to_thread(STATE["disconnected"].wait, EVENT_WAIT_SECONDS)
