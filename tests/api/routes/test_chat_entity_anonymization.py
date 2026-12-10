"""チャットの要求の ``anonymize_entity_names``（Issue #557）。

「この出来事を説明させる」の下書きに入れた対象の名前は、期間の集計に出ないと匿名化に登録されない。
画面から名前を別の項目で渡し、送信とプレビューの両方で対象（entity）として登録する。
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from vcenter_event_assistant.api.schemas import ChatMessage
from vcenter_event_assistant.settings import get_settings


def _chat_body(**overrides: object) -> dict:
    base = {
        "from": "2026-03-22T00:00:00Z",
        "to": "2026-03-23T00:00:00Z",
        "messages": [{"role": "user", "content": "質問"}],
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
async def test_post_chat_passes_entity_names_to_run_period_chat(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    captured: dict[str, object] = {}

    async def _fake_run(*a: object, **k: object) -> tuple[str, str | None, object, int | None, float | None]:
        _ = a
        captured.update(k)
        return ("ok", None, None, None, None)

    monkeypatch.setattr("vcenter_event_assistant.api.routes.chat.run_period_chat", _fake_run)

    r = await client.post(
        "/api/chat",
        json=_chat_body(anonymize_entity_names=["  vm-secret-01  ", "esxi-01.lab.local"]),
    )
    assert r.status_code == 200, r.text
    # 前後の空白は落として渡す（下書きに入れた名前と同じ文字列にする）
    assert captured["extra_entity_strings"] == ["vm-secret-01", "esxi-01.lab.local"]


@pytest.mark.asyncio
async def test_post_chat_without_entity_names_passes_empty_list(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    captured: dict[str, object] = {}

    async def _fake_run(*a: object, **k: object) -> tuple[str, str | None, object, int | None, float | None]:
        _ = a
        captured.update(k)
        return ("ok", None, None, None, None)

    monkeypatch.setattr("vcenter_event_assistant.api.routes.chat.run_period_chat", _fake_run)

    r = await client.post("/api/chat", json=_chat_body())
    assert r.status_code == 200, r.text
    assert captured["extra_entity_strings"] == []


@pytest.mark.asyncio
async def test_post_chat_preview_replaces_entity_name_absent_from_context(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """集計に出ない対象の名前も、プレビューの会話では置換後の文になる（本番の設定と同じく匿名化を有効にする）。"""
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_ANONYMIZATION_ENABLED", "true")
    get_settings.cache_clear()

    content = "次の出来事について説明してください。\n- 対象: vm-secret-01"
    r = await client.post(
        "/api/chat/preview",
        json=_chat_body(
            messages=[{"role": "user", "content": content}],
            anonymize_entity_names=["vm-secret-01"],
        ),
    )
    assert r.status_code == 200, r.text
    conversation = [ChatMessage.model_validate(m) for m in r.json()["conversation"]]
    assert "vm-secret-01" not in conversation[-1].content
    assert "__LM_ENTITY_" in conversation[-1].content


@pytest.mark.asyncio
async def test_post_chat_preview_without_entity_names_keeps_name(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """項目が無ければ、これまでどおり集計に出ない名前は置き換えない。"""
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_ANONYMIZATION_ENABLED", "true")
    get_settings.cache_clear()

    content = "対象: vm-secret-01"
    r = await client.post(
        "/api/chat/preview",
        json=_chat_body(messages=[{"role": "user", "content": content}]),
    )
    assert r.status_code == 200, r.text
    assert r.json()["conversation"][-1]["content"] == content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "names",
    [
        ["x" * 1025],
        [f"vm-{i}" for i in range(21)],
        ["   "],
        # 置換は 2 文字未満の名前を飛ばすので、受け付けると黙って原文のまま送られる（PR #658 の Codex の指摘）
        ["a"],
        ["  a\n"],
        # 匿名化のトークンの形を含む名前は、応答を元に戻す置換が連鎖する
        ["__LM_ENTITY_002__"],
        ["vm-__LM_MOID_001__-x"],
    ],
    ids=["too-long", "too-many", "blank", "one-char", "one-char-after-strip", "token", "token-inside"],
)
async def test_post_chat_preview_rejects_invalid_entity_names(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    names: list[str],
) -> None:
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()

    r = await client.post("/api/chat/preview", json=_chat_body(anonymize_entity_names=names))
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [["a"], ["__LM_ENTITY_002__"]], ids=["one-char", "token"])
async def test_post_chat_rejects_invalid_entity_names(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    names: list[str],
) -> None:
    """送信もプレビューと同じ名前を断る（LLM を呼ぶ前に 422）。"""
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    called = False

    async def _fake_run(*a: object, **k: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("呼ばれない")

    monkeypatch.setattr("vcenter_event_assistant.api.routes.chat.run_period_chat", _fake_run)
    r = await client.post("/api/chat", json=_chat_body(anonymize_entity_names=names))
    assert r.status_code == 422, r.text
    assert called is False


@pytest.mark.asyncio
async def test_post_chat_preview_accepts_two_char_name(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2 文字は置換の対象になるので受け付ける（境目）。"""
    monkeypatch.setenv("LLM_DIGEST_API_KEY", "sk-test")
    get_settings.cache_clear()
    r = await client.post("/api/chat/preview", json=_chat_body(anonymize_entity_names=["db"]))
    assert r.status_code == 200, r.text
