"""モックモード用の決定論的 ChatModel（``bind_tools`` 対応）。"""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

_MOCK_DIGEST_REPLY = (
    "## （モック）ダイジェスト要約\n"
    "- これは MOCK_MODE の固定応答です。外部 LLM API は呼び出していません。\n"
    "- 要注意イベントやホスト負荷の傾向を確認してください。\n"
)

_MOCK_CHAT_REPLY = (
    "（モック応答）これは MOCK_MODE の固定チャット応答です。"
    "外部 LLM には接続していません。シード／合成データを元に UI 操作を確認できます。"
)

_MOCK_SEARCH_QUERY = "vSphere host connection lost troubleshooting"


class MockChatModel(BaseChatModel):
    """固定テキストを返す。ツールが bind された初回呼び出しでは 1 回 web_search を要求する。"""

    response_text: str
    tools_bound: bool = False
    mock_search_query: str = _MOCK_SEARCH_QUERY

    @property
    def _llm_type(self) -> str:
        return "vea-mock"

    def bind_tools(self, tools: Any, **kwargs: Any) -> MockChatModel:
        """ツール定義は保持せず、フラグだけ立てた同一応答モデルを返す。"""
        _ = tools, kwargs
        return self.model_copy(update={"tools_bound": True})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        _ = stop, run_manager, kwargs
        if self.tools_bound and not any(isinstance(m, ToolMessage) for m in messages):
            msg = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "web_search",
                        "args": {"query": self.mock_search_query},
                        "id": "mock-web-search-1",
                        "type": "tool_call",
                    }
                ],
            )
        else:
            msg = AIMessage(content=self.response_text)
        return ChatResult(generations=[ChatGeneration(message=msg)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def build_mock_chat_model(*, purpose: str = "chat") -> BaseChatModel:
    """ダイジェスト／チャット向けの固定応答モデルを返す。"""
    text = _MOCK_DIGEST_REPLY if purpose == "digest" else _MOCK_CHAT_REPLY
    return MockChatModel(response_text=text)


# 材料の行の ``id``（E1・A2・T3 など）と、名前を置き換えたトークン。
_MATERIAL_ID = re.compile(r'"id":"([A-Z]\d+)"')
_TOKEN = re.compile(r"__LM_[A-Z0-9_]+?_\d+__")


def mock_incident_summary_reply(material: str) -> str:
    """材料の ID を読み、検証（Issue #555 の計画書 6.2）を通る JSON を返す。ID が無ければ根拠の無い文になる。"""
    ids = list(dict.fromkeys(_MATERIAL_ID.findall(material)))
    token = next(iter(_TOKEN.findall(material)), "対象")
    reply = {
        "period_summary": [{"text": f"（モック）{token} に関わる出来事が {len(ids)} 件あります。", "refs": ids[:3]}],
        "suspects": [{"rank": 1, "text": "（モック）最初の出来事を疑います。", "refs": ids[:1]}],
        "next_checks": [{"text": "（モック）根拠の行を確かめてください。", "refs": ids[-1:]}],
    }
    return json.dumps(reply, ensure_ascii=False)


class MockIncidentSummaryModel(BaseChatModel):
    """インシデントの生成のモック。最後の文（材料を含む）から ID を読んで返す。外部の LLM は呼ばない。"""

    @property
    def _llm_type(self) -> str:
        return "vea-mock-incident-summary"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        _ = stop, run_manager, kwargs
        text = mock_incident_summary_reply(str(messages[-1].content) if messages else "")
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


def build_mock_incident_summary_model() -> BaseChatModel:
    return MockIncidentSummaryModel()
