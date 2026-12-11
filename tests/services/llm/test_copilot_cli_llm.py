"""Copilot CLI 経由チャット（github-copilot-sdk）のユニットテスト。"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from vcenter_event_assistant.api.schemas import ChatMessage
from vcenter_event_assistant.services.chat.chat_llm import run_period_chat
from vcenter_event_assistant.services.llm.copilot_cli_llm import (
    format_copilot_chat_prompt,
    run_copilot_cli_chat_completion,
)
from vcenter_event_assistant.services.digest.digest_context import DigestContext
from vcenter_event_assistant.settings import Settings


def _minimal_ctx() -> DigestContext:
    t0 = datetime(2026, 3, 22, 0, 0, tzinfo=timezone.utc)
    return DigestContext(
        from_utc=t0,
        to_utc=t0,
        vcenter_count=0,
        total_events=0,
        notable_events_count=0,
        top_notable_event_groups=[],
        top_event_types=[],
        high_cpu_hosts=[],
        high_mem_hosts=[],
    )


def test_format_copilot_chat_prompt_includes_block_and_turns() -> None:
    block = '{"digest_context":{"total_events":1}}'
    msgs = [
        ChatMessage(role="user", content="hello"),
        ChatMessage(role="assistant", content="hi"),
        ChatMessage(role="user", content="bye"),
    ]
    out = format_copilot_chat_prompt(block, msgs)
    assert block in out
    assert "ユーザー: hello" in out
    assert "アシスタント: hi" in out
    assert "ユーザー: bye" in out


@pytest.mark.asyncio
async def test_run_copilot_cli_session_auth_omits_github_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI セッション認証時は SubprocessConfig に github_token を渡さない。"""
    from copilot.client import SubprocessConfig as RealSubprocessConfig

    captured: dict[str, object] = {}

    def _spy(*_a: object, **kw: object) -> object:
        captured.update(kw)
        return RealSubprocessConfig(**kw)

    monkeypatch.setattr(
        "vcenter_event_assistant.services.llm.copilot_cli_llm.SubprocessConfig",
        _spy,
    )

    class _FakeSession:
        class _Data:
            content = "ok"

        type_name = "assistant.message"

        def __init__(self) -> None:
            self.data = _FakeSession._Data()

        async def send_and_wait(self, *_a: object, **_k: object) -> _FakeSession:
            return self

        async def disconnect(self) -> None:
            return None

    class _FakeClient:
        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def create_session(self, **_kwargs: object) -> _FakeSession:
            return _FakeSession()

    monkeypatch.setattr(
        "vcenter_event_assistant.services.llm.copilot_cli_llm.CopilotClient",
        lambda *_a, **_k: _FakeClient(),
    )

    s = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        llm_digest_api_key=None,
        llm_digest_provider="openai_compatible",
        llm_digest_base_url="https://api.openai.com/v1",
        llm_digest_model="gpt-4o-mini",
        llm_chat_provider="copilot_cli",  # type: ignore[arg-type]
        llm_chat_model="claude-haiku-4.5",
        llm_copilot_cli_session_auth=True,
    )
    out = await run_copilot_cli_chat_completion(
        s,
        system_prompt="sys",
        block="{}",
        messages=[ChatMessage(role="user", content="hi")],
    )
    assert out == "ok"
    assert captured.get("github_token") is None
    assert captured.get("use_logged_in_user") is True


@pytest.mark.asyncio
async def test_run_copilot_cli_disconnects_when_send_and_wait_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """send_and_wait が失敗しても session.disconnect は呼ばれ、元の例外が潰れない。"""
    disconnect_mock = AsyncMock()

    class _FakeSession:
        async def send_and_wait(self, *_a: object, **_k: object) -> None:
            raise TimeoutError("copilot session idle timeout")

        async def disconnect(self) -> None:
            await disconnect_mock()

    class _FakeClient:
        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def create_session(self, **_kwargs: object) -> _FakeSession:
            return _FakeSession()

    monkeypatch.setattr(
        "vcenter_event_assistant.services.llm.copilot_cli_llm.CopilotClient",
        lambda *_a, **_k: _FakeClient(),
    )

    s = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        llm_digest_api_key="k",
        llm_digest_provider="openai_compatible",
        llm_digest_base_url="https://api.openai.com/v1",
        llm_digest_model="gpt-4o-mini",
        llm_chat_provider="copilot_cli",  # type: ignore[arg-type]
        llm_chat_api_key="ghp_test",
        llm_chat_model="gpt-4.1",
    )
    with pytest.raises(TimeoutError, match="copilot session"):
        await run_copilot_cli_chat_completion(
            s,
            system_prompt="sys",
            block="{}",
            messages=[ChatMessage(role="user", content="hi")],
        )
    disconnect_mock.assert_awaited_once()


def test_settings_allows_copilot_cli_for_digest_provider() -> None:
    """ダイジェスト用 LLM に copilot_cli を指定できるようになった。"""
    s = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        llm_digest_provider="copilot_cli",
        llm_digest_api_key="ghp_test",
    )
    assert s.llm_digest_provider == "copilot_cli"


@pytest.mark.asyncio
async def test_run_period_chat_copilot_cli_calls_completion_and_returns_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        llm_digest_api_key="sk-digest",
        llm_digest_provider="openai_compatible",
        llm_digest_base_url="https://api.openai.com/v1",
        llm_digest_model="gpt-4o-mini",
        llm_chat_provider="copilot_cli",  # type: ignore[arg-type]
        llm_chat_api_key="ghp_chat_token",
        llm_chat_model="gpt-4.1",
    )
    async def _fake_completion(
        *args: object,
        **kwargs: object,
    ) -> str:
        assert kwargs.get("system_prompt")
        assert kwargs.get("block")
        assert kwargs.get("messages")
        return "copilot応答"

    monkeypatch.setattr(
        "vcenter_event_assistant.services.chat.chat_llm.run_copilot_cli_chat_completion",
        _fake_completion,
        raising=True,
    )

    monkeypatch.setattr("vcenter_event_assistant.services.chat.chat_llm.require_settings", lambda: s)
    out, err, meta, _, _ = await run_period_chat(
        
        context=_minimal_ctx(),
        messages=[ChatMessage(role="user", content="質問")],
    )
    assert err is None
    assert out == "copilot応答"
    assert meta is not None


@pytest.mark.asyncio
async def test_run_copilot_cli_falls_back_without_tools_when_registration_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """カスタムツール登録に失敗した場合はツールなしで応答生成を継続する。"""
    from copilot.tools import define_tool

    create_calls: list[dict[str, object]] = []

    class _FakeSession:
        class _Data:
            content = "ツールなし応答"

        def __init__(self) -> None:
            self.data = _FakeSession._Data()

        async def send_and_wait(self, *_a: object, **_k: object) -> _FakeSession:
            return self

        async def disconnect(self) -> None:
            return None

    class _FakeClient:
        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def create_session(self, **kwargs: object) -> _FakeSession:
            create_calls.append(kwargs)
            if kwargs.get("tools"):
                raise RuntimeError("tools not supported by this CLI version")
            return _FakeSession()

    monkeypatch.setattr(
        "vcenter_event_assistant.services.llm.copilot_cli_llm.CopilotClient",
        lambda *_a, **_k: _FakeClient(),
    )

    s = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        llm_digest_api_key="k",
        llm_digest_provider="openai_compatible",
        llm_digest_base_url="https://api.openai.com/v1",
        llm_digest_model="gpt-4o-mini",
        llm_chat_provider="copilot_cli",  # type: ignore[arg-type]
        llm_chat_api_key="ghp_test",
        llm_chat_model="gpt-4.1",
    )
    tool = define_tool(
        "web_search",
        description="d",
        handler=lambda params, _inv: "r",
        params_type=None,
    )
    out = await run_copilot_cli_chat_completion(
        s,
        system_prompt="sys",
        block="{}",
        messages=[ChatMessage(role="user", content="hi")],
        tools=[tool],
    )
    assert out == "ツールなし応答"
    # 1 回目はツール付きで失敗し、2 回目はツールなしで成功する
    assert len(create_calls) == 2
    assert create_calls[0].get("tools")
    # カスタムツールは available_tools の allowlist にも載せる（[] だと隠れる）
    assert create_calls[0].get("available_tools") == ["web_search"]
    assert create_calls[1].get("tools") is None
    assert create_calls[1].get("available_tools") == []


@pytest.mark.asyncio
async def test_run_copilot_cli_does_not_retry_on_unrelated_session_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """モデル未対応等ツールと無関係なセッション生成失敗ではツールなし再試行をしない。"""
    from copilot.tools import define_tool

    create_calls: list[dict[str, object]] = []

    class _FakeClient:
        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def create_session(self, **kwargs: object) -> object:
            create_calls.append(kwargs)
            raise RuntimeError(
                'JSON-RPC Error -32603: Request session.create failed with message: '
                'Model "gpt-4o-mini" is not available.'
            )

    monkeypatch.setattr(
        "vcenter_event_assistant.services.llm.copilot_cli_llm.CopilotClient",
        lambda *_a, **_k: _FakeClient(),
    )

    s = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        llm_digest_api_key="k",
        llm_digest_provider="openai_compatible",
        llm_digest_base_url="https://api.openai.com/v1",
        llm_digest_model="gpt-4o-mini",
        llm_chat_provider="copilot_cli",  # type: ignore[arg-type]
        llm_chat_api_key="ghp_test",
        llm_chat_model="gpt-4o-mini",
    )
    tool = define_tool(
        "web_search",
        description="d",
        handler=lambda params, _inv: "r",
        params_type=None,
    )
    with pytest.raises(RuntimeError, match="is not available"):
        await run_copilot_cli_chat_completion(
            s,
            system_prompt="sys",
            block="{}",
            messages=[ChatMessage(role="user", content="hi")],
            tools=[tool],
        )
    # ツールなしでの再試行は行われない
    assert len(create_calls) == 1


def test_llm_failure_detail_guides_copilot_model_unavailable() -> None:
    from vcenter_event_assistant.services.llm.llm_user_errors import (
        _llm_failure_detail_for_user,
    )

    exc = RuntimeError(
        'JSON-RPC Error -32603: Request session.create failed with message: '
        'Model "gpt-4o-mini" is not available.'
    )
    detail = _llm_failure_detail_for_user(exc)
    assert "gpt-4o-mini" in detail
    assert "LLM_CHAT_MODEL" in detail


@pytest.mark.parametrize("fails", [False, True])
async def test_incident_completion_deletes_the_session_data(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fails: bool,
) -> None:
    """生成（Issue #555）では、ディスクに残るセッションのデータ（匿名化した材料と出力）を消す。失敗しても消す。"""
    import logging

    from vcenter_event_assistant.services.llm.copilot_cli_llm import run_copilot_cli_incident_completion

    calls: list[str] = []

    class _FakeSession:
        session_id = "s-1"

        class _Data:
            content = "応答"

        async def send_and_wait(self, *_a: object, **_k: object) -> object:
            if fails:
                raise TimeoutError("idle")
            return type("Ev", (), {"data": self._Data()})()

        async def disconnect(self) -> None:
            calls.append("disconnect")

    class _FakeClient:
        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            calls.append("stop")

        async def create_session(self, **_kwargs: object) -> _FakeSession:
            return _FakeSession()

        async def delete_session(self, session_id: str) -> None:
            calls.append(f"delete:{session_id}")
            raise RuntimeError("delete failed CANARY-COPILOT")

    monkeypatch.setattr(
        "vcenter_event_assistant.services.llm.copilot_cli_llm.CopilotClient", lambda *_a, **_k: _FakeClient(),
    )
    s = Settings(
        database_url="sqlite+aiosqlite:///:memory:", llm_chat_provider="copilot_cli",  # type: ignore[arg-type]
        llm_chat_api_key="ghp_test", llm_chat_model="gpt-4.1",
    )
    with caplog.at_level(logging.DEBUG):
        if fails:
            with pytest.raises(TimeoutError):
                await run_copilot_cli_incident_completion(s, system_prompt="sys", prompt="p")
        else:
            assert await run_copilot_cli_incident_completion(s, system_prompt="sys", prompt="p") == "応答"
    # 削除の失敗は要求を落とさない（元の結果か例外のまま）。ログには例外の型の名前だけを出す。
    assert calls == ["disconnect", "delete:s-1", "stop"]
    assert "CANARY-COPILOT" not in caplog.text and "RuntimeError" in caplog.text
