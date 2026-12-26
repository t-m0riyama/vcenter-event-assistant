"""Teams と Slack の本文（Issue #576 の PR E2c。計画書 2.5 の「Teams と Slack の形」に、確かめた文書がある）。

ルール名・対象・イベントの本文は、製品の記法（全員への呼びかけ、リンク、書式）として働かせない。

- Teams: Markdown を読まない ``TextRun`` だけに入れる。``TextBlock`` と ``FactSet`` は Markdown と ``<at>`` を読む。
- Slack: ``plain_text`` に入れ、``& < >`` を実体参照にする。
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from vcenter_event_assistant.alert_levels import alert_level_label_ja

_CUT_MARK = "\n…（長いため、ここで切りました）"
_LINK_TITLE = "通知履歴を開く"
# Slack の 1 つの文字の欄の上限。Teams は全体で約 28 KB なので、同じ長さで切れば収まる。UTF-16 の単位で数える。
_MAX_TEXT = 3000
_MAX_LABEL = 300
_MAX_LINK = 2000
# Teams は 1 行を 1 つのブロックにする（``TextRun`` の中の改行の扱いは、文書に無い）。
_MAX_TEAMS_LINES = 40
_HEADINGS = {
    ("firing", "moved"): "継続中（まとめ先が変わった）",
    ("resolved", "recovered"): "回復",
    ("resolved", "manual"): "手動で解消",
    ("resolved", "quiet"): "解消（新しい発生なし）",
    ("resolved", "out_of_scope"): "解消（対象から外れた）",
    ("resolved", "moved"): "解消（まとめ先が変わった）",
}
_STATE_HEADINGS = {"firing": "発火", "resolved": "解消", "stale": "データが途切れた"}


@dataclass(frozen=True)
class ChatMessage:
    """投稿に出す値。``details`` は (名前, 値) の組と本文で、詳細を足すときだけ渡す。"""

    state: str
    reason: str | None
    rule_name: str
    alert_level: str
    occurred_at: datetime
    omitted_count: int
    ids: tuple[tuple[str, object], ...]
    link: str | None
    details: tuple[tuple[str, str | None], ...] = ()
    text: str = ""

    @property
    def heading(self) -> str:
        """状態と理由の見出し。知らない理由では、状態だけで決める。"""
        found = _HEADINGS.get((self.state, self.reason or "")) or _STATE_HEADINGS.get(self.state, self.state)
        return f"【{found}】"

    @property
    def rule(self) -> str:
        return _one_line(self.rule_name)

    @property
    def level(self) -> str:
        return alert_level_label_ja(self.alert_level)

    def lines(self) -> Iterator[str]:
        yield f"重大度: {self.level}"
        yield f"時刻: {self.occurred_at.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S} UTC"
        if self.omitted_count:
            yield f"ほかに {self.omitted_count} 件が発火しています。画面で確かめてください"
        yield from (f"{name}: {_one_line(value)}" for name, value in self.details if value)
        if ids := " / ".join(f"{name} {value}" for name, value in self.ids if value is not None):
            yield f"照合用: {ids}"


def teams_body(message: ChatMessage) -> dict[str, Any]:
    """Workflows の Webhook が受ける、Adaptive Card 1 枚。"""
    title = {"text": f"{message.heading}{message.rule}", "size": "large", "weight": "bolder"}
    text = [line for line in _clip(_printable(message.text), _MAX_TEXT).splitlines() if line.strip()]
    if len(text) > _MAX_TEAMS_LINES:
        text[_MAX_TEAMS_LINES:] = [_CUT_MARK.strip()]
    card: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.2",
        "body": [
            _teams_line(title),
            *(_teams_line({"text": line}, spacing="none") for line in message.lines()),
            *(_teams_line({"text": line}, spacing="none" if at else "medium") for at, line in enumerate(text)),
        ],
    }
    if message.link is not None and len(message.link) <= _MAX_LINK:
        card["actions"] = [{"type": "Action.OpenUrl", "title": _LINK_TITLE, "url": message.link}]
    attachment = {"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}
    return {"type": "message", "attachments": [attachment]}


def slack_body(message: ChatMessage) -> dict[str, Any]:
    """Incoming Webhook の本文。外側の ``text`` は、画面の通知に使われる。"""
    blocks = [
        {"type": "header", "text": _slack_text(message.heading)},
        {"type": "section", "text": _slack_text("\n".join([f"ルール: {message.rule}", *message.lines()]))},
    ]
    if text := _printable(message.text).strip():
        blocks.append({"type": "section", "text": _slack_text(text)})
    if message.link is not None and len(message.link) <= _MAX_LINK:
        url = _clip(message.link.replace("|", "%7C"), _MAX_TEXT - 50, entities=True)
        blocks.append({"type": "section", "text": {
            "type": "mrkdwn", "text": f"<{url}|{_LINK_TITLE}>", "verbatim": True,
        }})
    return {
        "text": _clip(f"{message.heading}{message.rule}（{message.level}）", _MAX_TEXT, entities=True),
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
        "blocks": blocks,
    }


def _teams_line(run: dict[str, Any], **block: Any) -> dict[str, Any]:
    return {"type": "RichTextBlock", "inlines": [{"type": "TextRun", **run}], **block}


def _slack_text(text: str) -> dict[str, Any]:
    return {"type": "plain_text", "text": _clip(text, _MAX_TEXT, entities=True), "emoji": False}


def _printable(text: str) -> str:
    """改行のほかの制御文字を空白にする（JSON で 6 バイトになり、大きさの上限を超えうる）。"""
    return "".join(
        " " if unicodedata.category(character) == "Cc" and character != "\n" else character
        for character in text[:_MAX_TEXT + 1].replace("\r\n", "\n")
    )


def _one_line(value: str) -> str:
    """改行で、別の項目に見える行を作らせない。"""
    return _clip(" ".join(_printable(value).split()), _MAX_LABEL, mark="…")


def _clip(text: str, limit: int, *, mark: str = _CUT_MARK, entities: bool = False) -> str:
    """UTF-16 の単位で ``limit`` までにする。``entities`` なら ``& < >`` を実体参照にし、その途中では切らない。"""
    pieces: list[str] = []
    used = keep = 0  # ``keep`` は、印を足しても収まる文字の数。
    for character in text:
        piece = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}.get(character, character) if entities else character
        used += len(piece) + (ord(character) > 0xFFFF)
        if used > limit:
            return "".join(pieces[:keep]) + mark
        pieces.append(piece)
        if used <= limit - len(mark):
            keep = len(pieces)
    return "".join(pieces)
