"""インシデントの LLM の出力の検証・逆変換・根拠の変換（Issue #555 の PR D2a。計画書 5.3・6.1・6.2）。

LLM の出力は信用しない。JSON として読み、形を確かめ、根拠の ID は送った構造に出る ID だけを受け付ける。
逆変換は、対応表のトークンだけを 1 つの正規表現で 1 回だけ置き換え、置き換えた結果を再び置き換えない
（チャットの ``deanonymize_text`` は変えない）。対応表に無いトークンの形や、崩れたトークン（大文字小文字・
区切りの字の欠けや取り違え・全角・ゼロ幅の字・似た形の字）が残る文は捨てる。本文は文字列として保存し、
Markdown と HTML は解釈しない。文を字数で切るときは、戻した名前を途中で切らない。
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, ValidationError

from vcenter_event_assistant.services.llm.llm_anonymization import TOKEN_CATEGORIES

#: 項目ごとの字数（戻した後の文で、Python の文字の数で数える）。切ったときは末尾の「…」も含める。
MAX_SENTENCE_CHARS = 300
#: 区画ごとの項目の数。合計が全体の上限（13.9 の 12）。
SECTION_LIMITS = {"period_summary": 4, "suspects": 5, "next_checks": 3}
MAX_SENTENCES = sum(SECTION_LIMITS.values())
SECTIONS = tuple(SECTION_LIMITS)
#: 読む前の出力の字数の上限。12 項目 × 300 字に、JSON の形と根拠の ID を足しても十分に収まる大きさ。
MAX_RAW_OUTPUT_CHARS = 60_000
#: 根拠の ``label`` の字数（5.3）。
MAX_LABEL_CHARS = 80
_ELLIPSIS = "…"
_DECODER = json.JSONDecoder()

# 改行とタブのほかの制御文字（C0・C1）と、双方向の制御文字は保存しない。
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f؜‎‏‪-‮⁦-⁩]")
_SURROGATE = re.compile("[\ud800-\udfff]")
#: 名残の判定で無視する字の種類（制御・書式・結合文字）。``_CONTROL`` の字はすべてこのどれかに入る。
_FOLD_IGNORED = frozenset({"Cc", "Cf", "Mn", "Me"})
# ギリシャ文字とキリル文字の、ラテン文字に似た字（名残の判定でだけ使う）。
_HOMOGLYPHS = str.maketrans(
    "АВЕКМНОРСТХаеорсухΑΒΕΖΗΙΚΜΝΟΡΤΥΧοιν",
    "ABEKMHOPCTXaeopcyxABEZHIKMNOPTYXoiv",
)
_GREEK_CYRILLIC = "Ͱ-ϿЀ-ӿ"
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
    """保存する本文と根拠。``repr`` に本文と根拠を出さない（ログに出さないため）。"""

    body: dict[str, list[dict[str, Any]]] = field(repr=False)
    evidence: list[dict[str, Any]] = field(repr=False)
    sentence_count: int
    output_chars: int
    #: 出力の項目のうち保存しなかった数（根拠の誤り・名残・空・重複・区画の上限を超えた分）。
    dropped_sentences: int = 0


def restore_tokens(text: str, reverse_map: dict[str, str]) -> str | None:
    """対応表のトークンを原文に戻す。崩れたトークンや対応表に無いトークンが残れば None。

    名残の確かめは、対応表のトークンを外した LLM の文で行う（原文に ``__LM_`` が入っていても捨てない）。
    トークンの前後に字が付いていても（``x__LM_HOST_001__y``）戻す。
    """
    segments = _restore_segments(text, reverse_map)
    return None if segments is None else "".join(value for value, _ in segments)


def _restore_segments(text: str, reverse_map: dict[str, str]) -> list[tuple[str, bool]] | None:
    """``(文字列, 戻した名前か)`` の並びにする。名残があれば None。

    LLM の文の側は、保存の前に消す字（``_CONTROL``）を先に消してから名残を見る（消す → 名残を見る）。
    消した結果がトークンの形になるもの（対応表にある正しいトークンになる場合も）は戻さずに捨てる。
    戻した名前の区間は名残の検査から外し、名前の字はここでは変えない。
    """
    pattern = _token_pattern(reverse_map)
    pieces = pattern.split(text) if pattern else [text]
    remnant = _remnant(reverse_map)
    segments: list[tuple[str, bool]] = []
    # split は区切り（トークン）を奇数番目に返す。LLM の文の区間は 1 つずつ確かめ、区間をまたいでつながない。
    for index, piece in enumerate(pieces):
        if index % 2:
            segments.append((reverse_map[piece], True))
            continue
        piece = _CONTROL.sub("", piece)
        if remnant.search(_fold(piece)):
            return None
        if piece:
            segments.append((piece, False))
    return segments


def _token_pattern(reverse_map: dict[str, str]) -> re.Pattern[str] | None:
    if not reverse_map:
        return None
    return re.compile("(" + "|".join(re.escape(token) for token in sorted(reverse_map, key=len, reverse=True)) + ")")


def _fold(text: str) -> str:
    """名残を探すための形にそろえる。NFKD で互換の字（全角・数学用の字）をそろえて結合文字を分け、制御文字
    （改行とタブも）・書式の文字・結合文字を無視し、似た形の字をラテン文字にする。

    保存の前に消す字（``_CONTROL``）は Cc と Cf の部分集合なので、ここで無視する字に必ず含まれる。
    """
    decomposed = unicodedata.normalize("NFKD", text)
    kept = "".join(ch for ch in decomposed if unicodedata.category(ch) not in _FOLD_IGNORED)
    return kept.translate(_HOMOGLYPHS).lower()


def _remnant(reverse_map: dict[str, str]) -> re.Pattern[str]:
    """``lm`` と区分名と数字が、区切りの字（``_`` や記号）だけを挟んで並ぶ形。

    区分名は既知の一覧（``TOKEN_CATEGORIES``）と対応表のトークンから取る。``lm`` の 2 字は、ギリシャ文字か
    キリル文字に置き換わっていても名残とする（似た形の字の表に無い字も拾う）。
    """
    categories = set(TOKEN_CATEGORIES)
    for token in reverse_map:
        middle = token.strip("_")[len("LM_"):]
        categories.add(middle.rsplit("_", 1)[0].lower())
    names = "|".join(r"[\W_]*".join(map(re.escape, c.split("_"))) for c in sorted(categories, key=len, reverse=True))
    return re.compile(rf"[l{_GREEK_CYRILLIC}][m{_GREEK_CYRILLIC}][\W_]*(?:{names})[\W_]*\d")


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
    """最初の ``{`` から、それに対応する ``}`` までを JSON として読む（囲み・前置き・後書き・BOM を許す）。

    後ろの文は読まない（後書きに ``}`` があってもよい）。形は厳しく見る。
    """
    if len(raw) > MAX_RAW_OUTPUT_CHARS:
        raise OutputInvalid("output too long")
    start = raw.find("{")
    try:
        if start >= 0:
            return _Output.model_validate(_DECODER.raw_decode(raw, start)[0])
    except (ValueError, ValidationError, RecursionError):
        # 例外の文に出力の中身が入るので、連鎖させない。深い入れ子は RecursionError になる。
        pass
    raise OutputInvalid("output is not the expected json")


def validate_output(
    raw: str, *, payload: dict[str, Any], refs: dict[str, dict[str, Any]], reverse_map: dict[str, str],
) -> GeneratedText:
    """出力を検証して、保存する本文と根拠に変える（6.2）。根拠のある文が残らなければ ``NoGroundedText``。"""
    parsed = _parse(raw)
    allowed = sent_ref_ids(payload, refs)
    body: dict[str, list[dict[str, Any]]] = {section: [] for section in SECTIONS}
    seen: set[str] = set()
    suspects = sorted(parsed.suspects, key=lambda s: (s.rank is None, s.rank or 0))
    for section, sentences in zip(SECTIONS, (parsed.period_summary, suspects, parsed.next_checks)):
        for sentence in sentences:
            if len(body[section]) >= SECTION_LIMITS[section]:
                break
            kept = _sentence(sentence, allowed, reverse_map)
            if kept is not None and kept["text"] not in seen:
                seen.add(kept["text"])
                body[section].append(kept)
    count = sum(len(body[section]) for section in SECTIONS)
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
    total = len(parsed.period_summary) + len(parsed.suspects) + len(parsed.next_checks)
    return GeneratedText(body, evidence, count, chars, total - count)


def _sentence(sentence: _Sentence, allowed: set[str], reverse_map: dict[str, str]) -> dict[str, Any] | None:
    refs = list(dict.fromkeys(sentence.refs))
    if not refs or any(ref not in allowed for ref in refs):
        return None
    segments = _restore_segments(sentence.text, reverse_map)
    if segments is None:
        return None
    # LLM の文の側は ``_restore_segments`` で消してある。戻した名前の制御文字も保存しない。
    segments = [(_CONTROL.sub("", value), is_name) for value, is_name in segments]
    if any(_SURROGATE.search(value) for value, _ in segments):
        # 片割れのサロゲートは UTF-8 にできず、保存した行が読めなくなる。
        return None
    segments = _strip(segments)
    if not segments:
        return None
    text, truncated = _cut(segments, MAX_SENTENCE_CHARS)
    return {"text": text, "refs": refs, "truncated": truncated}


def _strip(segments: list[tuple[str, bool]]) -> list[tuple[str, bool]]:
    """前後の空白を除く（戻した名前の中の空白には触れない）。"""
    segments = [s for s in segments if s[0]]
    if segments and not segments[0][1]:
        segments[0] = (segments[0][0].lstrip(), False)
    if segments and not segments[-1][1]:
        segments[-1] = (segments[-1][0].rstrip(), False)
    return [s for s in segments if s[0]]


def _cut(segments: list[tuple[str, bool]], limit: int) -> tuple[str, bool]:
    """``limit`` 字に収める。戻した名前は丸ごと入れるか外し、結合する字の並びの途中でも切らない。"""
    whole = "".join(value for value, _ in segments)
    if len(whole) <= limit:
        return whole, False
    budget = limit - len(_ELLIPSIS)
    kept = ""
    for value, is_name in segments:
        room = budget - len(kept)
        if len(value) <= room:
            kept += value
            continue
        if not is_name:
            kept += value[:_safe_cut(value, room)]
        break
    return kept.rstrip() + _ELLIPSIS, True


def _safe_cut(value: str, index: int) -> int:
    """``value[:index]`` の切れ目を、結合文字・異体字セレクタ・肌の色・ゼロ幅の接合子の手前まで戻す。"""
    while 0 < index < len(value) and (_joins(value[index]) or value[index - 1] == "‍"):
        index -= 1
    return index


def _joins(ch: str) -> bool:
    return (
        unicodedata.category(ch) in ("Mn", "Me", "Mc")
        or ch == "‍"
        or "︀" <= ch <= "️"
        or "\U0001f3fb" <= ch <= "\U0001f3ff"
        or "\U000e0100" <= ch <= "\U000e01ef"
    )


def _time_of(row: dict[str, Any]) -> str | None:
    return next((row[key] for key in _TIME_KEYS if isinstance(row.get(key), str)), None)


def _utc(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _evidence(short_id: str, ref: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """根拠を 5.3 の形にする。``label`` は送った行の時刻（UTC）・種類・イベントの種別だけで作る（名前は入れない）。"""
    at = _utc(_time_of(row))
    parts = [at.strftime("%Y-%m-%d %H:%M UTC") if at else None, _KIND_LABELS.get(ref.get("kind"), "材料")]
    if isinstance(row.get("event_type"), str):
        parts.append(_SURROGATE.sub("", _CONTROL.sub("", row["event_type"])))
    label = " ".join(p for p in parts if p)[:MAX_LABEL_CHARS]
    return {"id": short_id, "ref": dict(ref), "label": label, "occurred_at_utc": at.isoformat() if at else None}
