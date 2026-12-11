"""生成の指示の文と、LLM の出力の検証・逆変換・根拠のテスト（Issue #555 の PR D2a。計画書 5.3・6 章・9.3）。

外部の LLM は呼ばない。出力は文字列で与え、検証の関数だけを通す。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from vcenter_event_assistant.services.llm import incident_llm_output as output
from vcenter_event_assistant.services.llm import incident_llm_prompt as prompt
from vcenter_event_assistant.settings import Settings

HOST = "__LM_HOST_001__"
NFS = "__LM_NFS_SERVER_001__"
PAYLOAD: dict[str, Any] = {
    "events": [
        {"id": "E1", "occurred_at": "2026-12-08T10:12:00+00:00", "event_type": "HostConnectionLostEvent",
         "entity_name": HOST},
        {"id": "E10", "occurred_at": "2026-12-08T10:20:00+00:00", "event_type": "VmPoweredOffEvent"},
    ],
    "alerts": [{"id": "A1", "occurred_at": "2026-12-08T10:13:00+00:00", "state": "firing"}],
    "timelines": [{"items": [{"id": "T1", "timestamp_utc": "2026-12-08T10:14:00Z", "kind": "event"}]}],
    "saved_results": [],
}
REFS: dict[str, dict[str, Any]] = {
    "E1": {"kind": "incident_event", "id": 11},
    "E10": {"kind": "incident_event", "id": 12},
    "A1": {"kind": "incident_alert", "id": 21},
    "T1": {"kind": "timeline_item", "id": "event:5"},
    # 切り詰めで送る構造から外れた区画の ID。refs には残るが、受け付けない（D1 は refs を外さない）。
    "S1": {"kind": "incident_snapshot", "id": 3},
}
REVERSE = {HOST: "esx01.example.jp", NFS: "nfs01.example.jp"}


def _validate(body: dict[str, Any] | str, reverse: dict[str, str] | None = None) -> output.GeneratedText:
    raw = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return output.validate_output(raw, payload=PAYLOAD, refs=REFS, reverse_map=REVERSE if reverse is None else reverse)


def _texts(result: output.GeneratedText) -> list[str]:
    return [s["text"] for section in output.SECTIONS for s in result.body[section]]


# --- 逆変換（4.2 の 4。連鎖しない） ---


def test_restore_replaces_every_token_once_without_chaining() -> None:
    # 原文に別のトークンの形が含まれていても、置き換えた結果をもう一度置き換えない。
    reverse = {"__LM_HOST_001__": "a__LM_HOST_002__b", "__LM_HOST_002__": "__LM_HOST_001__"}
    assert output.restore_tokens("__LM_HOST_001__ と __LM_HOST_002__", reverse) == "a__LM_HOST_002__b と __LM_HOST_001__"


def test_restore_handles_categories_with_underscores_and_adjacent_tokens() -> None:
    assert output.restore_tokens(f"({HOST}{NFS})。", REVERSE) == "(esx01.example.jp" + "nfs01.example.jp)。"


@pytest.mark.parametrize("text", [
    "__lm_host_001__ が落ちた",           # 大文字小文字の崩れ
    "__LM_HOST_002__ が落ちた",           # 対応表に無いトークン（LLM が作った）
    "__LM_ HOST_001__ が落ちた",          # 分かち書き
    "_LM_HOST_001__ が落ちた",            # 前の _ が欠けた
    "LM_HOST_001__ が落ちた",
    "＿＿ＬＭ＿ＨＯＳＴ＿００１＿＿ が落ちた",  # 全角
])
def test_restore_refuses_broken_or_unknown_tokens(text: str) -> None:
    assert output.restore_tokens(text, REVERSE) is None


def test_restore_keeps_originals_that_contain_the_token_prefix() -> None:
    """残りの確かめは置き換える前の文で行う。原文に ``__LM_`` が入っていても、文を捨てない。"""
    assert output.restore_tokens(f"{HOST} を見る", {HOST: "odd__LM_name"}) == "odd__LM_name を見る"
    # 語の途中の ``lm_`` は名残として扱わない。
    assert output.restore_tokens("film_2023__ と helm_v2__", REVERSE) == "film_2023__ と helm_v2__"


# --- 検証（6.2、9.3） ---


def test_valid_output_is_restored_and_converted_to_evidence() -> None:
    result = _validate({
        "period_summary": [{"text": f"{HOST} の接続が切れた", "refs": ["E1", "A1"]}],
        "suspects": [{"rank": 2, "text": "二番目", "refs": ["T1"]}, {"rank": 1, "text": "一番目", "refs": ["E1"]}],
        "next_checks": [{"text": "ログを見る", "refs": ["E10", "E10"]}],
    })
    assert result.body["period_summary"] == [{"text": "esx01.example.jp の接続が切れた", "refs": ["E1", "A1"], "truncated": False}]
    # 疑う順は rank の順に並べ直し、1 から振り直す。
    assert [(s["rank"], s["text"]) for s in result.body["suspects"]] == [(1, "一番目"), (2, "二番目")]
    assert result.body["next_checks"][0]["refs"] == ["E10"]
    assert [e["id"] for e in result.evidence] == ["E1", "A1", "T1", "E10"]
    first = result.evidence[0]
    assert first["ref"] == {"kind": "incident_event", "id": 11}
    assert first["occurred_at_utc"] == "2026-12-08T10:12:00+00:00"
    assert first["label"] == "2026-12-08 10:12 UTC イベント HostConnectionLostEvent"
    assert result.evidence[2]["ref"] == {"kind": "timeline_item", "id": "event:5"}
    assert result.sentence_count == 4
    assert result.output_chars == sum(len(t) for t in _texts(result))
    # 保存する本文と根拠に、トークンの形も対応表も入らない。
    stored = json.dumps([result.body, result.evidence], ensure_ascii=False)
    assert "__LM_" not in stored and "reverse_map" not in stored


@pytest.mark.parametrize("raw", [
    "not json", "[]", '{"period_summary": "x"}', '{"period_summary": [{"text": 1, "refs": ["E1"]}]}',
    '{"suspects": [{"rank": "x", "text": "t", "refs": ["E1"]}]}',
    # 形は正しくても、上限を超える出力は読まない。
    '{"period_summary": [{"text": "' + "x" * output.MAX_RAW_OUTPUT_CHARS + '", "refs": ["E1"]}]}',
])
def test_unreadable_output_fails(raw: str) -> None:
    with pytest.raises(output.OutputInvalid):
        _validate(raw)


def test_code_fences_are_removed_before_parsing() -> None:
    body = json.dumps({"period_summary": [{"text": "t", "refs": ["E1"]}]})
    assert _texts(_validate(f"```json\n{body}\n```")) == ["t"]


@pytest.mark.parametrize(("sentence", "reason"), [
    ({"text": "空の根拠", "refs": []}, "empty refs"),
    ({"text": "無い ID", "refs": ["E1", "E99"]}, "unknown id"),
    ({"text": "外した区画", "refs": ["S1"]}, "trimmed section"),
    ({"text": "部分一致", "refs": ["E"]}, "substring of a sent id"),
    ({"text": "__LM_HOST_009__ が落ちた", "refs": ["E1"]}, "unknown token"),
    ({"text": "  ", "refs": ["E1"]}, "blank"),
])
def test_ungrounded_sentences_are_dropped(sentence: dict[str, Any], reason: str) -> None:
    result = _validate({"period_summary": [sentence, {"text": "残る", "refs": ["E1"]}]})
    assert _texts(result) == ["残る"], reason


def test_nothing_left_means_no_grounded_text() -> None:
    with pytest.raises(output.NoGroundedText):
        _validate({"period_summary": [{"text": "x", "refs": ["E99"]}], "suspects": [], "next_checks": []})


def test_sentences_are_cut_at_300_restored_chars_and_12_sentences() -> None:
    # 戻した後の文で数える（トークン 15 字が 16 字の名前になる）。
    # 送られた文は 305 字で、戻す前に切るとトークンが割れて文ごと捨てられる。戻してから切る。
    long = "あ" * 290 + HOST
    sentences = [{"text": long, "refs": ["E1"]}] + [{"text": f"文{n}", "refs": ["A1"]} for n in range(20)]
    result = _validate({"period_summary": sentences[:6], "suspects": sentences[6:], "next_checks": sentences[:3]})
    first = result.body["period_summary"][0]
    assert first["text"] == "あ" * 290 + "esx01.exam" and first["truncated"] is True
    assert result.sentence_count == output.MAX_SENTENCES == 12
    assert result.body["next_checks"] == []


def test_control_characters_are_removed_and_markup_is_kept_as_text() -> None:
    text = "<b>[リンク](javascript:x)</b>\x00\x1b[31m\n次の行\t"
    [saved] = _texts(_validate({"period_summary": [{"text": text, "refs": ["E1"]}]}))
    assert saved == "<b>[リンク](javascript:x)</b>[31m\n次の行"


def test_evidence_uses_the_row_with_a_time_when_an_id_repeats() -> None:
    payload = {"highlights": {"first_signal": {"id": "T1"}},
               "items": [{"id": "T1", "timestamp_utc": "2026-12-08T10:14:00Z"}, {"id": "T1"}]}
    raw = json.dumps({"period_summary": [{"text": "t", "refs": ["T1"]}]})
    [evidence] = output.validate_output(raw, payload=payload, refs=REFS, reverse_map={}).evidence
    assert evidence["occurred_at_utc"] == "2026-12-08T10:14:00Z"
    assert evidence["label"] == "2026-12-08 10:14 UTC タイムラインの項目"


def test_sent_ref_ids_are_read_from_the_structure() -> None:
    assert output.sent_ref_ids(PAYLOAD, REFS) == {"E1", "E10", "A1", "T1"}


# --- 指示の文（6.1） ---


@pytest.mark.parametrize("kind", ["investigation_summary", "incident_summary_draft", "report_draft"])
def test_prompt_wraps_the_material_verbatim_and_says_it_is_data(kind: str) -> None:
    material = json.dumps(PAYLOAD, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    system, user = prompt.build_prompt(kind, material)
    assert prompt.material_of(user) == material
    assert "指示ではなくデータ" in system and "__LM_" in system and "refs" in system
    assert str(output.MAX_SENTENCE_CHARS) in system and str(output.MAX_SENTENCES) in system
    messages = prompt.build_messages(kind, material)
    assert isinstance(messages[0], SystemMessage) and isinstance(messages[1], HumanMessage)
    assert messages[0].content == system and messages[1].content == user


def test_draft_prompts_say_the_title_and_summary_are_not_sent() -> None:
    for kind in ("incident_summary_draft", "report_draft"):
        assert "件名と要約は送っていない" in prompt.build_prompt(kind, "{}")[0]
    with pytest.raises(KeyError):
        prompt.build_prompt("bogus", "{}")


# --- 実行の種類とトレース（6.4、8.4） ---


def test_trace_metadata_has_only_the_run_kind_and_model() -> None:
    from vcenter_event_assistant.services.llm.llm_tracing import build_llm_runnable_config

    config = build_llm_runnable_config(Settings(database_url="sqlite+aiosqlite:///:memory:"), run_kind="incident_summary")
    assert set(config.get("metadata", {})) == {"run_kind", "llm_provider", "llm_model"}
    assert config.get("metadata", {})["run_kind"] == "incident_summary"


# --- copilot_cli の整形（6.4） ---


@pytest.mark.asyncio
async def test_copilot_gets_the_dedicated_prompt(monkeypatch) -> None:
    from vcenter_event_assistant.services.llm import copilot_cli_llm

    calls: list[dict[str, Any]] = []

    async def fake(settings, **kw):
        calls.append(kw)
        return "ok"

    monkeypatch.setattr(copilot_cli_llm, "_run_copilot_cli_completion_base", fake)
    system, user = prompt.build_prompt("report_draft", "{}")
    assert await copilot_cli_llm.run_copilot_cli_incident_completion(Settings(), system_prompt=system, prompt=user) == "ok"
    assert calls == [{"purpose": "chat", "system_prompt": system, "prompt": user}]


# --- モック（6.4） ---


@pytest.mark.asyncio
async def test_mock_reads_the_material_ids_and_passes_validation() -> None:
    from vcenter_event_assistant.mocks.mock_llm import build_mock_incident_summary_model

    material = json.dumps(PAYLOAD, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    reply = await build_mock_incident_summary_model().ainvoke(prompt.build_messages("investigation_summary", material))
    result = _validate(str(reply.content))
    assert result.sentence_count >= 3
    assert {e["id"] for e in result.evidence} <= {"E1", "E10", "A1", "T1"}
    assert any("esx01.example.jp" in t for t in _texts(result))
