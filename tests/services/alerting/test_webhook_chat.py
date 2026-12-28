"""Teams と Slack の本文の見本と、記法が働かないこと（Issue #576 の PR E2c）。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta, timezone
from typing import Any

import pytest

from tests.services.alerting.test_webhook_payload import ALERT, AT, VCENTER, _build, _pending

LINK = "https://vea.example.test/#/alerts"
IDS = f"照合用: 通知 5 / アラート {ALERT} / 番号 9"
CHATS = ("teams", "slack")
CUT = "…（長いため、ここで切りました）"
# 全員への呼びかけ、リンク、書式、Teams の呼びかけと日付の関数。
MARKUP = "<!channel> <!here> <@U1> <at>all</at> @channel <https://evil.test|x> [x](https://evil.test) *a* _b_ `c` & {{DATE(2026-12-26T00:00:00Z)}}"
ESCAPED = MARKUP.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _chat(name: str, pending: Any = None, **values: Any) -> dict[str, Any]:
    return json.loads(_build(pending, format=name, **values))


def _objects(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
    for child in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _objects(child)


def _line(text: str, **block: Any) -> dict[str, Any]:
    return {"type": "RichTextBlock", "inlines": [{"type": "TextRun", "text": text}], **block}


def _teams(*body: Any, **card: Any) -> dict[str, Any]:
    return {"type": "message", "attachments": [{
        "contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
        "content": {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.2",
            "body": [
                {"type": "RichTextBlock", "inlines": [
                    {"type": "TextRun", "text": "【発火】CPU 高負荷", "size": "large", "weight": "bolder"},
                ]},
                *body,
            ],
            **card,
        },
    }]}


def _section(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "plain_text", "text": text, "emoji": False}}


def _slack(*blocks: Any) -> dict[str, Any]:
    return {
        "text": "【発火】CPU 高負荷（クリティカル）", "mrkdwn": False, "unfurl_links": False, "unfurl_media": False,
        "blocks": [{"type": "header", "text": {"type": "plain_text", "text": "【発火】", "emoji": False}}, *blocks],
    }


DEFAULT_LINES = [
    "重大度: クリティカル", "時刻: 2026-12-26 01:02:03 UTC", "ほかに 3 件が発火しています。画面で確かめてください", IDS,
]
DETAIL_LINES = ["対象: TARGET-label", "vCenter: TARGET-vcenter", "件名: TARGET-subject"]


def test_teams_samples() -> None:
    action = {"type": "Action.OpenUrl", "title": "通知履歴を開く", "url": LINK}
    assert _chat("teams") == _teams(*(_line(line, spacing="none") for line in DEFAULT_LINES), actions=[action])
    detailed = _chat("teams", include_details=True, link=None, text="一行目\n\n二行目")
    assert detailed == _teams(
        *(_line(line, spacing="none") for line in [*DEFAULT_LINES[:3], *DETAIL_LINES, IDS]),
        _line("一行目", spacing="medium"), _line("二行目", spacing="none"),
    )


def test_slack_samples() -> None:
    link = {"type": "section", "text": {"type": "mrkdwn", "text": f"<{LINK}|通知履歴を開く>", "verbatim": True}}
    assert _chat("slack") == _slack(_section("\n".join(["ルール: CPU 高負荷", *DEFAULT_LINES])), link)
    detailed = _chat("slack", include_details=True, link=None, text="一行目\n\n二行目")
    assert detailed == _slack(
        _section("\n".join(["ルール: CPU 高負荷", *DEFAULT_LINES[:3], *DETAIL_LINES, IDS])), _section("一行目\n\n二行目"),
    )


@pytest.mark.parametrize("name", CHATS)
def test_default_has_no_target_and_missing_values_are_left_out(name: str) -> None:
    body = _build(format=name)
    assert "TARGET" not in body and str(VCENTER) not in body
    pending = _pending(extra_context={}, vcenter_id=None, entity_name=None)
    body = _build(pending, format=name, alert_uid=None, sequence=None, link=None, text=" \n", include_details=True)
    assert "None" not in body and "件が発火" not in body and "対象:" not in body and "vCenter:" not in body
    assert "http" not in body.replace("http://adaptivecards.io/schemas/adaptive-card.json", "")
    # 空の文字のブロックは、Slack が断る。
    assert all(found["text"] for found in _objects(json.loads(body)) if "text" in found)


@pytest.mark.parametrize(
    ("state", "reason", "heading"),
    [
        ("firing", None, "発火"), ("resolved", "recovered", "回復"), ("resolved", "manual", "手動で解消"),
        ("resolved", "quiet", "解消（条件に当たる発生なし）"), ("resolved", "out_of_scope", "解消（対象から外れた）"),
        ("resolved", "moved", "解消（まとめ先が変わった）"), ("firing", "moved", "継続中（まとめ先が変わった）"),
        ("stale", None, "データが途切れた"), ("resolved", None, "解消"), ("resolved", "later-added", "解消"),
    ],
)
def test_headings(state: str, reason: str | None, heading: str) -> None:
    pending = _pending(state=state, resolved_at=AT)
    teams, slack = (_chat(name, pending, reason=reason) for name in CHATS)
    card = teams["attachments"][0]["content"]
    assert card["body"][0]["inlines"][0]["text"] == f"【{heading}】CPU 高負荷"
    assert slack["blocks"][0]["text"]["text"] == f"【{heading}】" and slack["text"].startswith(f"【{heading}】")


def test_teams_markup_does_not_work() -> None:
    """利用者とイベントの文字は、Markdown を読まない TextRun だけに入れ、呼びかけの対象（entities）を付けない。"""
    pending = _pending(rule_name=MARKUP, extra_context={"resource_label": MARKUP})
    body = _chat("teams", pending, include_details=True, subject=MARKUP, text=MARKUP, vcenter_name=MARKUP)
    carriers = [found for found in _objects(body) if MARKUP in str(found.get("text"))]
    assert len(carriers) == 5 and {found["type"] for found in carriers} == {"TextRun"}
    assert {"TextBlock", "FactSet"}.isdisjoint(found.get("type") for found in _objects(body))
    assert not any({"msteams", "entities"} & found.keys() for found in _objects(body))


def test_slack_markup_does_not_work() -> None:
    pending = _pending(rule_name=MARKUP, extra_context={"resource_label": MARKUP})
    body = _chat("slack", pending, include_details=True, subject=MARKUP, text=MARKUP, vcenter_name=MARKUP)
    texts = [found for found in _objects(body) if isinstance(found.get("text"), str)]
    carriers = [found for found in texts if ESCAPED in found["text"]]
    assert sum(found["text"].count(ESCAPED) for found in carriers) == 6 and MARKUP not in str(body)
    # 記法を読む欄は、アプリが作るリンクだけ。通知に使う外側の text は、記法を切る。
    assert [found["text"] for found in texts if found.get("type") == "mrkdwn"] == [f"<{LINK}|通知履歴を開く>"]
    assert body["mrkdwn"] is False and "link_names" not in body and "parse" not in body


def test_link_cannot_break_out_of_the_slack_markup() -> None:
    body = _chat("slack", link="https://vea.example.test/a|b>c&d/#/alerts")
    assert body["blocks"][-1]["text"]["text"] == "<https://vea.example.test/a%7Cb&gt;c&amp;d/#/alerts|通知履歴を開く>"


@pytest.mark.parametrize("character", ["a", "あ", "&", "😀", '"', "\x01", "\n", "x\n"], ids=[
    "ascii", "kana", "entity", "emoji", "quote", "control", "newline", "many-lines",
])
@pytest.mark.parametrize("name", CHATS)
def test_long_values_stay_within_the_limits(name: str, character: str) -> None:
    long = character * 20_000
    pending = _pending(rule_name=character * 255, extra_context={"resource_label": long, "omitted_count": 9})
    body = _build(pending, format=name, include_details=True, subject=long, text=long, vcenter_name=long)
    # Teams は約 28 KB。測り方は書かれていないので、UTF-8 と UTF-16 のどちらでも収める。
    assert max(len(body.encode()), len(body.encode("utf-16-le"))) < 28_000
    if name == "teams":
        return
    slack = json.loads(body)
    texts = [found["text"] for found in _objects(slack) if isinstance(found.get("text"), str)]
    assert all(1 <= len(text.encode("utf-16-le")) // 2 <= 3000 for text in texts)
    assert len(slack["blocks"][0]["text"]["text"]) <= 150
    if character == "&":  # 実体参照の途中で切らない。
        assert all(text.replace("&amp;", "").count("&") == 0 for text in texts)
    if character == "あ":
        assert any(text.endswith(CUT) for text in texts)


def test_teams_limit_holds_for_the_worst_mix() -> None:
    """UTF-16 で 4 バイトになる引用符、行ごとのブロック、長いリンクを、同時に上限まで使う。"""
    long = ('"' * 74 + "\n") * 100
    pending = _pending(rule_name='"' * 255, extra_context={"resource_label": long, "omitted_count": 9})
    link = "https://vea.example.test/".ljust(2000, "a")
    body = _build(pending, format="teams", include_details=True, subject=long, text=long, vcenter_name=long, link=link)
    assert link in body and max(len(body.encode()), len(body.encode("utf-16-le"))) < 28_000


def _shown_lines(name: str, body: dict[str, Any]) -> list[str]:
    """画面で 1 行に見えるもの。"""
    kind = "TextRun" if name == "teams" else "plain_text"
    return [line for found in _objects(body) if found.get("type") == kind for line in found["text"].splitlines()]


@pytest.mark.parametrize("text", [
    "".join(f"line {number:03}\r\n" for number in range(400)), "x" * 2990 + " " * 100 + "tail", " " * 4000 + "x" * 4000,
    "x\n" * 41,
], ids=["crlf", "spaces-at-the-cut", "spaces-first", "41-lines"])
@pytest.mark.parametrize("name", CHATS)
def test_lost_text_is_always_marked(name: str, text: str) -> None:
    lines = _shown_lines(name, _chat(name, include_details=True, text=text))
    assert (lines[-1] == CUT) == (name == "teams" or len(text) > 100)  # 41 行は、Slack には全部入る。
    assert lines[-2].startswith(("line", "x"))


@pytest.mark.parametrize("name", CHATS)
def test_text_that_fits_has_no_mark(name: str) -> None:
    text = "\r\n".join(["x" * 40] * 40)
    lines = _shown_lines(name, _chat(name, include_details=True, text=f"\r\n {text} \r\n" + " " * 5000))
    assert lines[-40:] == ["x" * 40] * 40


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r", "\x0b", "\x85", "\u2028"], ids=[
    "lf", "crlf", "cr", "vt", "nel", "line-separator",
])
@pytest.mark.parametrize("name", ["json", *CHATS])
def test_values_cannot_forge_a_line(name: str, newline: str) -> None:
    forged = f"値{newline}重大度: 情報"
    pending = _pending(rule_name=forged, extra_context={"resource_label": forged})
    raw = _build(pending, format=name, include_details=True, subject=forged, vcenter_name=forged)
    body = json.loads(raw)
    if name == "json":  # 機械が読む形。値は変えず、それぞれの項目の中に収まる。
        assert (body["rule"]["name"], body["resource"], body["vcenter"]["name"], body["subject"]) == (forged,) * 4
        assert body["alert_level"] == "critical" and "\n" not in raw and "\r" not in raw
        return
    lines = _shown_lines(name, body)
    assert [line for line in lines if line.startswith("重大度")] == ["重大度: クリティカル"]
    assert sum("値 重大度: 情報" in line for line in lines) == 4
    assert name == "teams" or len(body["text"].splitlines()) == 1


@pytest.mark.parametrize("name", CHATS)
def test_ids_are_kept_when_labels_grow_by_escaping(name: str) -> None:
    heavy = "&<>" * 1000
    pending = _pending(rule_name=heavy[:255], extra_context={"resource_label": heavy, "omitted_count": 9})
    body = _chat(name, pending, include_details=True, subject=heavy, vcenter_name=heavy)
    lines = _shown_lines(name, body)
    assert IDS in lines and sum(line.endswith("…") for line in lines) == 4
    if name == "slack":
        rest = str(body).replace("&amp;", "").replace("&lt;", "").replace("&gt;", "")
        assert "&" not in rest


@pytest.mark.parametrize("name", CHATS)
def test_bidirectional_controls_are_removed(name: str) -> None:
    controls = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u061c"
    family = "👨\u200d👩"  # 絵文字の結合は残す。
    value = f"a{controls}b{family}"
    pending = _pending(rule_name=value, extra_context={"resource_label": value})
    values: dict[str, Any] = {"include_details": True, "subject": value, "text": value, "vcenter_name": value}
    body = _build(pending, format=name, **values)
    assert not set(controls) & set(body) and body.count(f"ab{family}") == (5 if name == "teams" else 6)
    assert json.loads(_build(pending, **values))["text"] == value


@pytest.mark.parametrize("name", CHATS)
def test_link_that_is_too_long_is_left_out(name: str) -> None:
    assert "vea.example.test" not in _build(format=name, link=f"https://vea.example.test/{'a' * 3000}")


def test_link_that_grows_too_long_by_escaping_is_left_out() -> None:
    link = f"https://vea.example.test/{'&' * 900}"
    body = _chat("slack", link=link)
    assert len(body["blocks"]) == 2 and "vea.example.test" not in str(body)
    assert link in _build(format="teams", link=link)


def test_time_is_shown_in_utc() -> None:
    assert "時刻: 2026-12-26 01:02:03 UTC" in _build(format="slack", occurred_at=AT.astimezone(timezone(timedelta(hours=9))))


def test_json_is_the_default_format() -> None:
    assert _build(format="json") == _build()
