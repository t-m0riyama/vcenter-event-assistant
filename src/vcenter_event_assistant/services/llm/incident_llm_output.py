"""インシデントの LLM の出力の検証・逆変換・根拠の変換（Issue #555 の PR D2a。計画書 5.3・6.1・6.2）。

LLM の出力は信用しない。JSON として読み、形を確かめ、根拠の ID は送った構造に出る ID だけを受け付ける。
逆変換は、対応表のトークンだけを 1 つの正規表現で 1 回だけ置き換え、置き換えた結果を再び置き換えない
（チャットの ``deanonymize_text`` は変えない）。対応表に無いトークンの形や、崩れたトークン（大文字小文字・
分かち書き・全角・``_`` の欠け）が残る文は捨てる。本文は文字列として保存し、Markdown と HTML は解釈しない。
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, ValidationError

#: 文ごとの字数（戻した後の文で数える）と、全体の文の数（13.9）。
MAX_SENTENCE_CHARS = 300
MAX_SENTENCES = 12
#: 読む前の出力の字数の上限。12 文 × 300 字に、JSON の形と根拠の ID を足しても十分に収まる大きさ。
MAX_RAW_OUTPUT_CHARS = 60_000
#: 根拠の ``label`` の字数（5.3）。
MAX_LABEL_CHARS = 80
SECTIONS = ("period_summary", "suspects", "next_checks")

# 置き換えた後のトークンの名残。NFKC で全角をそろえ、大文字小文字を問わずに探す。
_REMNANT = re.compile(r"_\s*lm\s*_|(?<![a-z0-9])lm_[a-z0-9_]*?\d+\s*__", re.IGNORECASE)
# 改行とタブのほかの制御文字（端末の装飾や NUL）は保存しない。
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_FENCE = re.compile(r"\A\s*```[a-zA-Z]*\s*\n(.*)\n\s*```\s*\Z", re.DOTALL)
_TIME_KEYS = ("occurred_at", "effective_at", "timestamp_utc", "started_at", "created_at", "added_at")
_KIND_LABELS = {
    "incident_event": "イベント",
    "incident_alert": "通知",
    "incident_log": "ログ",
    "incident_diagnostic_run": "診断",
    "timeline_item": "タイムラインの項目",
    "incident_snapshot": "保存した結果",
}


class OutputInvalid(ValueError):
    """出力を JSON として読めない、または形が合わない。文には出力の中身を入れない。"""


class NoGroundedText(ValueError):
    """根拠のある文が 1 つも残らない（6.2 の 4）。"""


class _Sentence(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: StrictStr
    refs: list[StrictStr]


class _Suspect(_Sentence):
    rank: StrictInt | None = None


class _Output(BaseModel):
    model_config = ConfigDict(extra="ignore")
    period_summary: list[_Sentence] = []
    suspects: list[_Suspect] = []
    next_checks: list[_Sentence] = []


@dataclass(frozen=True)
class GeneratedText:
    body: dict[str, list[dict[str, Any]]]
    evidence: list[dict[str, Any]]
    sentence_count: int
    output_chars: int


def restore_tokens(text: str, reverse_map: dict[str, str]) -> str | None:
    """対応表のトークンを原文に戻す。崩れたトークンや対応表に無いトークンが残れば None。

    名残の確かめは、対応表のトークンを外した LLM の文で行う（原文に ``__LM_`` が入っていても捨てない）。
    """
    pattern = _token_pattern(reverse_map)
    rest = pattern.sub("\x00", text) if pattern else text
    if _REMNANT.search(unicodedata.normalize("NFKC", rest)):
        return None
    return pattern.sub(lambda m: reverse_map[m[0]], text) if pattern else text


def _token_pattern(reverse_map: dict[str, str]) -> re.Pattern[str] | None:
    if not reverse_map:
        return None
    return re.compile("|".join(re.escape(token) for token in sorted(reverse_map, key=len, reverse=True)))


def sent_ref_ids(payload: Any, refs: dict[str, Any]) -> set[str]:
    """送った構造の行の ``id`` に出る、材料の短い ID。切り詰めで外した区画の ID は入らない。"""
    found: set[str] = set()
    for row in _rows(payload):
        value = row.get("id")
        if isinstance(value, str) and value in refs:
            found.add(value)
    return found


def _rows(node: Any) -> Any:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _rows(value)
    elif isinstance(node, list):
        for value in node:
            yield from _rows(value)


def _parse(raw: str) -> _Output:
    if len(raw) > MAX_RAW_OUTPUT_CHARS:
        raise OutputInvalid("output too long")
    fenced = _FENCE.match(raw)
    try:
        return _Output.model_validate(json.loads(fenced[1] if fenced else raw))
    except (ValueError, ValidationError):
        # 例外の文に出力の中身が入るので、連鎖させない。
        pass
    raise OutputInvalid("output is not the expected json")


def validate_output(
    raw: str, *, payload: dict[str, Any], refs: dict[str, dict[str, Any]], reverse_map: dict[str, str],
) -> GeneratedText:
    """出力を検証して、保存する本文と根拠に変える（6.2）。根拠のある文が残らなければ ``NoGroundedText``。"""
    parsed = _parse(raw)
    allowed = sent_ref_ids(payload, refs)
    body: dict[str, list[dict[str, Any]]] = {section: [] for section in SECTIONS}
    count = 0
    suspects = sorted(parsed.suspects, key=lambda s: (s.rank is None, s.rank or 0))
    for section, sentences in zip(SECTIONS, (parsed.period_summary, suspects, parsed.next_checks)):
        for sentence in sentences:
            if count >= MAX_SENTENCES:
                break
            kept = _sentence(sentence, allowed, reverse_map)
            if kept is not None:
                body[section].append(kept)
                count += 1
    if count == 0:
        raise NoGroundedText
    for rank, suspect in enumerate(body["suspects"], start=1):
        body["suspects"][rank - 1] = {"rank": rank, **suspect}
    used = list(dict.fromkeys(ref for section in SECTIONS for s in body[section] for ref in s["refs"]))
    # 同じ ID の行が何度も出るとき（手掛かりの中の項目など）は、時刻のある最初の行を使う。
    rows: dict[str, dict[str, Any]] = {}
    for row in _rows(payload):
        key = row.get("id")
        if isinstance(key, str) and key in allowed and (key not in rows or not _time_of(rows[key]) and _time_of(row)):
            rows[key] = row
    evidence = [_evidence(ref, refs[ref], rows.get(ref, {})) for ref in used]
    chars = sum(len(s["text"]) for section in SECTIONS for s in body[section])
    return GeneratedText(body, evidence, count, chars)


def _sentence(sentence: _Sentence, allowed: set[str], reverse_map: dict[str, str]) -> dict[str, Any] | None:
    refs = list(dict.fromkeys(sentence.refs))
    if not refs or any(ref not in allowed for ref in refs):
        return None
    restored = restore_tokens(sentence.text, reverse_map)
    if restored is None:
        return None
    text = _CONTROL.sub("", restored).strip()
    if not text:
        return None
    return {"text": text[:MAX_SENTENCE_CHARS], "refs": refs, "truncated": len(text) > MAX_SENTENCE_CHARS}


def _time_of(row: dict[str, Any]) -> str | None:
    return next((row[key] for key in _TIME_KEYS if isinstance(row.get(key), str)), None)


def _evidence(short_id: str, ref: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """根拠を 5.3 の形にする。``label`` は送った行の時刻・種類・イベントの種別だけで作る（名前は入れない）。"""
    at = _time_of(row)
    parts = [at[:16].replace("T", " ") + " UTC" if at else None, _KIND_LABELS.get(ref.get("kind"), "材料")]
    if isinstance(row.get("event_type"), str):
        parts.append(row["event_type"])
    label = " ".join(p for p in parts if p)[:MAX_LABEL_CHARS]
    return {"id": short_id, "ref": dict(ref), "label": label, "occurred_at_utc": at}
