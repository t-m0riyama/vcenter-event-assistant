"""チャット LLM 向け payload 構築とトークン予算調整（LLM 呼び出し非依存）。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

import tiktoken

from vcenter_event_assistant.api.schemas import (
    ChatAttachment,
    ChatLlmContextMeta,
    ChatMessage,
)
from vcenter_event_assistant.services.chat.chat_attachments import (
    ATTACHMENT_TRUNCATION_SUFFIX,
    estimate_image_tokens,
    image_attachments,
    render_attachment_text_block,
    text_attachments,
)
from vcenter_event_assistant.services.chat.chat_event_time_buckets import EventTimeBucketsPayload
from vcenter_event_assistant.services.chat.chat_incident_timeline import IncidentTimelinePayload
from vcenter_event_assistant.services.chat.chat_period_metrics import PeriodMetricsPayload
from vcenter_event_assistant.services.digest.digest_context import DigestContext
from vcenter_event_assistant.services.digest.digest_llm import _trim_context_json
from vcenter_event_assistant.services.llm.llm_anonymization import anonymize_chat_for_llm
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings

MAX_CHAT_MESSAGES = 20

# digest_llm._trim_context_json の切り詰め末尾と同一（二分探索で使用）
_JSON_TRUNCATION_SUFFIX = "\n…（JSON 長のため切り詰め）"

# メッセージ境界のオーバーヘッド（tiktoken 推定に加算する概算。OpenAI / Gemini いずれも厳密ではない）
_CHAT_MESSAGE_OVERHEAD_TOKENS_PER_TURN = 4

CHAT_SYSTEM_PROMPT = (
    "あなたは vCenter 運用のアシスタントです。入力 JSON の構造を次のように解釈してください。\n"
    "\n"
    "【digest_context】"
    " 集計期間は from_utc〜to_utc（他ブロックと同じ）。"
    " top_notable_event_groups には種別ごとに occurred_at_first / occurred_at_last などの時刻フィールドがある"
    "（全件の発生時刻リストではないが、時刻情報が無いと誤解しないこと）。"
    " top_event_types は種別ごとの件数サマリ。total_events は期間内の合計です。\n"
    "\n"
    "【period_metrics】（キーがある場合のみ）"
    " 同じ期間のメトリクスをホスト等ごとに時間バケット平均したもの（利用者がオンにしたカテゴリのみ）。"
    " 値は常に「高負荷」を意味するわけではなく、通常範囲や一部指標だけの場合もある。"
    " bucket_start_utc はバケット開始時刻。digest_context のイベントとは別集計であり、"
    "イベント 1 件とメトリクス 1 点を同一レコードで結合したデータではない。\n"
    "\n"
    "【event_time_buckets】（キーがある場合のみ）"
    " 同じ期間のイベントを、period_metrics と同一の bucket 幅（bucket_minutes / bucket_start_utc の刻み）で"
    " 件数集計したもの。digest の top_notable 等とは別クエリ。行単位でメトリクスと結合したデータではないが、"
    " 時刻軸は揃っているため粗い対照として言及できる。\n"
    "\n"
    "【相関について】"
    " メトリクスとイベントを時刻で 1 対 1 に結びつけ、「負荷の瞬間にどのイベントが起きたか」を厳密に証明する情報は通常含まれない。"
    " period_metrics の値は高負荷を前提としない。ただし occurred_at_* や event_time_buckets と"
    " 同一期間・同一バケット刻みで粗く並べて対照として言及することはできる。"
    " 近接や傾向から因果を断定しない。\n"
    "\n"
    "【回答の原則】\n"
    "- 事実・数値は、与えられた JSON（および会話内で明示された内容）に根ざして答える。推測で新しい事実を加えない。\n"
    "- JSON に無い情報は「不明」「入力に含まれていません」と述べる。\n"
    "- top_notable_event_groups に時刻フィールドがあるのに「イベントに時刻がない」と述べない。\n"
    "- 日本語で簡潔に答える。不要に長い Markdown やコードフェンスは避ける。"
    " ユーザーが出力形式（見出し・箇条書き・セクション構成）を明示した場合はその形式に従う。"
    " その場合でも事実・数値は JSON に根ざし、コードフェンスは使わない。\n"
    "- ホスト名・イベント種別・件数などを引用するときは、JSON の値と矛盾させない。\n"
    "- 応答に `__LM_` で始まる内部識別子（匿名化用プレースホルダ）を出力しない。"
    " 入力 JSON や会話に現れるホスト名等は、その表記をそのまま引用する。\n"
    "- ホスト名や識別子に括弧で別名・補足を付けて二重に表現しない（同一ホストを短縮名と FQDN で対照しない）。\n"
)

# enable_web_search 時のみ CHAT_SYSTEM_PROMPT に連結する指針（ハードゲートは別途）。

WebSearchScope = Literal["incidents", "vsphere_ops", "vmware_ecosystem"]
WebSearchAggressiveness = Literal["conservative", "balanced", "aggressive"]

DEFAULT_WEB_SEARCH_SCOPE: WebSearchScope = "vmware_ecosystem"
DEFAULT_WEB_SEARCH_AGGRESSIVENESS: WebSearchAggressiveness = "balanced"

_WEB_SEARCH_SCOPE_BLURBS: dict[WebSearchScope, str] = {
    "incidents": (
        "障害・イベントの原因と対処、および関連する KB・公式ドキュメント"
    ),
    "vsphere_ops": (
        "障害・イベントの原因と対処、KB・公式ドキュメント、設定手順、"
        "ベストプラクティス、互換性・バージョン（vSphere 運用全般）"
    ),
    "vmware_ecosystem": (
        "障害・イベントの原因と対処、KB・公式ドキュメント、設定手順、"
        "ベストプラクティス、互換性・バージョン、および ESXi / vCenter / NSX / vSAN "
        "など関連製品の一般的な運用情報"
    ),
}

_WEB_SEARCH_AGGRESSIVENESS_GUIDANCE: dict[WebSearchAggressiveness, str] = {
    "conservative": (
        "- 検索してよい例: 一般的な KB・手順が明確に必要で、入力 JSON や会話だけでは"
        " 答えられないとき。\n"
        "- 検索しない例: 入力イベント JSON や会話コンテキストで足りそうな要約・列挙・"
        " 数値確認、環境固有の事実確認、推測で補える程度の一般知識。"
    ),
    "balanced": (
        "- 検索してよい例: 入力 JSON だけでは足りない一般的な手順・KB・互換性の確認が"
        " 必要なとき。\n"
        "- 検索しない例: 入力イベント JSON や会話コンテキストだけで答えられる要約・列挙・"
        " 数値確認、環境固有の事実確認だけのとき。"
    ),
    "aggressive": (
        "- 検索してよい例: 一般知識・手順・KB で答えの質が上がりそうなとき"
        "（設定手順・互換性・原因調査を含む）。\n"
        "- 検索しない例: 入力 JSON の要約・件数やホストの単純列挙、環境固有の事実確認だけ"
        " のとき。"
    ),
}


def web_search_tool_description(
    scope: WebSearchScope = DEFAULT_WEB_SEARCH_SCOPE,
) -> str:
    """LLM に渡す ``web_search`` ツール説明（scope のみで切替）。"""
    blurb = _WEB_SEARCH_SCOPE_BLURBS[scope]
    return (
        f"VMware / vSphere 関連の運用に関する一般情報を WEB 検索する。\n"
        f"\n"
        f"対象: {blurb}。\n"
        f"\n"
        f"クエリには固有のホスト名・IP アドレス・環境固有の識別子（匿名化トークンを含む）を"
        f"含めず、製品名・イベント種別・エラーメッセージ等の汎用語のみを使うこと。"
    )


def compose_web_search_guidance(
    *,
    scope: WebSearchScope = DEFAULT_WEB_SEARCH_SCOPE,
    aggressiveness: WebSearchAggressiveness = DEFAULT_WEB_SEARCH_AGGRESSIVENESS,
) -> str:
    """システムプロンプト末尾に付ける WEB 検索指針。"""
    blurb = _WEB_SEARCH_SCOPE_BLURBS[scope]
    tips = _WEB_SEARCH_AGGRESSIVENESS_GUIDANCE[aggressiveness]
    return (
        "\n"
        "【WEB 検索ツール】\n"
        f" web_search が利用可能です。対象は次のとおり: {blurb}。\n"
        f"{tips}\n"
        "- クエリには固有名・IP・匿名化トークンを含めないこと。\n"
    )


# 後方互換: 既定（vmware_ecosystem + balanced）の指針文言
CHAT_WEB_SEARCH_GUIDANCE = compose_web_search_guidance()


def compose_chat_system_prompt(
    *,
    enable_web_search: bool = False,
    scope: WebSearchScope = DEFAULT_WEB_SEARCH_SCOPE,
    aggressiveness: WebSearchAggressiveness = DEFAULT_WEB_SEARCH_AGGRESSIVENESS,
) -> str:
    """チャット用システムプロンプトを組み立てる。

    ``enable_web_search`` が真のときだけ WEB 検索の利用指針を末尾に付ける。
    """
    if enable_web_search:
        return CHAT_SYSTEM_PROMPT + compose_web_search_guidance(
            scope=scope, aggressiveness=aggressiveness
        )
    return CHAT_SYSTEM_PROMPT


@lru_cache(maxsize=1)
def _chat_token_encoding() -> tiktoken.Encoding:
    """チャット入力のトークン目安（Gemini 公式のトークン数と一致しない場合がある）。"""
    return tiktoken.get_encoding("cl100k_base")


def _trim_json_raw(raw: str, max_chars: int) -> str:
    """単一の JSON 文字列を切り詰める（`json.dumps` は呼び出し側で1回にまとめる）。"""
    if len(raw) <= max_chars:
        return raw
    return raw[:max_chars] + _JSON_TRUNCATION_SUFFIX


def estimate_chat_input_tokens(
    block: str,
    trimmed: list[ChatMessage],
    attachment_block: str | None = None,
    image_count: int = 0,
) -> int:
    """
    システムプロンプト + コンテキストブロック + 会話 + 添付のトークン数の目安。

    OpenAI 互換・Gemini ともに同一の文字列集合を想定した近似（Gemini 公式とは一致しない）。
    画像は tiktoken で測れないため 1 枚あたりの定数で加算する。
    """
    enc = _chat_token_encoding()
    n = len(enc.encode(CHAT_SYSTEM_PROMPT)) + len(enc.encode(block))
    for m in trimmed:
        n += len(enc.encode(m.content))
    turns = 2 + len(trimmed)
    if attachment_block:
        n += len(enc.encode(attachment_block))
        turns += 1
    n += estimate_image_tokens(image_count)
    n += _CHAT_MESSAGE_OVERHEAD_TOKENS_PER_TURN * turns
    return n


def _best_json_string_for_budget(
    raw_json: str,
    trimmed: list[ChatMessage],
    max_tokens: int,
    attachment_block: str | None = None,
    image_count: int = 0,
) -> tuple[str, bool]:
    """
    `raw_json` を短くしつつ、推定トークンが `max_tokens` 以下になるよう調整する。

    Returns:
        (ctx_json, truncated)。全文が収まるときは truncated=False。
    """
    full = raw_json
    block = merged_context_user_block(full)
    if estimate_chat_input_tokens(block, trimmed, attachment_block, image_count) <= max_tokens:
        return full, False

    lo, hi = 1, max(1, len(full) - 1)
    best: str | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        ctx = _trim_json_raw(full, mid)
        blk = merged_context_user_block(ctx)
        if estimate_chat_input_tokens(blk, trimmed, attachment_block, image_count) <= max_tokens:
            best = ctx
            lo = mid + 1
        else:
            hi = mid - 1

    if best is None:
        return _trim_json_raw(full, 1), True
    return best, True


def _best_attachment_block_for_budget(
    attachment_block: str,
    block: str,
    trimmed: list[ChatMessage],
    max_tokens: int,
    image_count: int,
) -> tuple[str | None, bool]:
    """添付ブロックを予算に収まる長さまで切り詰める。

    Returns:
        (attachment_block, truncated)。どれだけ削っても収まらないときは (None, True)。
    """

    def fits(candidate: str | None) -> bool:
        return (
            estimate_chat_input_tokens(block, trimmed, candidate, image_count) <= max_tokens
        )

    if fits(attachment_block):
        return attachment_block, False

    lo, hi = 1, max(1, len(attachment_block) - 1)
    best: str | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = attachment_block[:mid] + ATTACHMENT_TRUNCATION_SUFFIX
        if fits(candidate):
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1

    if best is None:
        return None, True
    return best, True


def fit_chat_payload_to_token_budget(
    payload: dict[str, Any],
    messages: list[ChatMessage],
    *,
    settings: Settings | None = None,
    attachment_block: str | None = None,
    image_count: int = 0,
) -> tuple[str, list[ChatMessage], bool, str | None, bool]:
    """
    集約 JSON・会話・添付を `llm_chat_max_input_tokens` 以下に収める。

    削る順序は ① JSON ② 古い会話（最後のターンは残す） ③ 添付テキスト。
    添付は利用者がいま尋ねている対象なので最後まで残す。

    Returns:
        (ctx_json, trimmed_messages, json_truncated, attachment_block, attachment_truncated)
    """
    settings = settings or require_settings()
    max_tokens = settings.llm_chat_max_input_tokens
    trimmed = messages[-MAX_CHAT_MESSAGES:]
    json_truncated = False
    attachment_truncated = False

    while True:
        raw_json = json.dumps(payload, ensure_ascii=False)
        ctx_json, jtrunc = _best_json_string_for_budget(
            raw_json, trimmed, max_tokens, attachment_block, image_count
        )
        json_truncated = json_truncated or jtrunc
        block = merged_context_user_block(ctx_json)
        if (
            estimate_chat_input_tokens(block, trimmed, attachment_block, image_count)
            <= max_tokens
        ):
            return ctx_json, trimmed, json_truncated, attachment_block, attachment_truncated
        if len(trimmed) > 1:
            trimmed = trimmed[1:]
            continue
        if attachment_block:
            attachment_block, attachment_truncated = _best_attachment_block_for_budget(
                attachment_block, block, trimmed, max_tokens, image_count
            )
            if (
                estimate_chat_input_tokens(block, trimmed, attachment_block, image_count)
                <= max_tokens
            ):
                return (
                    ctx_json,
                    trimmed,
                    json_truncated,
                    attachment_block,
                    attachment_truncated,
                )
        if trimmed:
            trimmed = []
            continue
        ctx_json = _trim_context_json(payload, max_chars=1)
        return ctx_json, [], True, attachment_block, attachment_truncated


def merged_context_user_block(ctx_json: str) -> str:
    """マージ済み JSON（`digest_context` ± `period_metrics` ± `event_time_buckets`）のユーザーブロック。"""
    return (
        "以下は同一指定期間の vCenter 集約 JSON です。"
        " `digest_context` はイベントの件数・種別サマリと、要注意グループ（occurred_at_first / occurred_at_last 等を含む）。"
        " チャットではホスト別 CPU/メモリのピーク一覧は省いています。"
        " `period_metrics` がある場合はメトリクスのバケット平均（digest と別クエリ。行単位の結合ではない。"
        " 値は常に高負荷を意味するわけではない）。"
        " `event_time_buckets` がある場合はイベント件数の時間バケット（period_metrics と同一時刻軸だが行単位結合ではない）。"
        " システムプロンプトの【digest_context】【period_metrics】【event_time_buckets】の説明に従って解釈してください。\n\n"
        f"```json\n{ctx_json}\n```"
    )


def prepare_chat_payload(
    context: DigestContext,
    messages: list[ChatMessage],
    period_metrics: PeriodMetricsPayload | None,
    event_time_buckets: EventTimeBucketsPayload | None,
    incident_timeline: IncidentTimelinePayload | None,
    extra_vcenter_strings: Sequence[str] | None,
    *,
    settings: Settings | None = None,
    attachments: Sequence[ChatAttachment] | None = None,
    extra_entity_strings: Sequence[str] | None = None,
) -> tuple[dict[str, Any], list[ChatMessage], str | None, dict[str, str]]:
    """digest_context から high_cpu/mem を除外 → payload 構築 → 匿名化。

    テキスト添付の本文とファイル名は会話本文と同一の匿名化トークン体系に載せる（画像は匿名化できない）。

    Returns:
        (payload, trimmed_messages, attachment_block, reverse_map)
    """
    settings = settings or require_settings()
    digest_obj = context.model_dump(mode="json")
    digest_obj.pop("high_cpu_hosts", None)
    digest_obj.pop("high_mem_hosts", None)
    payload: dict[str, Any] = {"digest_context": digest_obj}
    if period_metrics is not None:
        payload["period_metrics"] = period_metrics.model_dump(mode="json")
    if event_time_buckets is not None:
        payload["event_time_buckets"] = event_time_buckets.model_dump(mode="json")

    trimmed_msgs = messages[-MAX_CHAT_MESSAGES:]
    attachment_list = text_attachments(attachments or [])
    attachment_bodies = [a.text or "" for a in attachment_list]
    reverse_map: dict[str, str] = {}
    if settings.llm_anonymization_enabled:
        payload, contents, attachment_bodies, filenames, reverse_map = anonymize_chat_for_llm(
            payload,
            [m.content for m in trimmed_msgs],
            extra_vcenter_strings=extra_vcenter_strings,
            extra_entity_strings=extra_entity_strings,
            attachment_texts=attachment_bodies,
            attachment_filenames=[a.filename for a in attachment_list],
            incident_timeline=incident_timeline,
        )
        trimmed_msgs = [
            ChatMessage(role=m.role, content=c) for m, c in zip(trimmed_msgs, contents, strict=True)
        ]
        attachment_list = [
            attachment.model_copy(update={"filename": filename})
            for attachment, filename in zip(attachment_list, filenames, strict=True)
        ]
    elif incident_timeline is not None:
        payload["incident_timeline"] = incident_timeline.model_dump(mode="json")

    attachment_block = render_attachment_text_block(attachment_list, attachment_bodies)
    return payload, trimmed_msgs, attachment_block, reverse_map


@dataclass(frozen=True)
class ChatLlmContext:
    """LLM 呼び出し直前に確定する入力一式。"""

    block: str
    """集約 JSON のユーザーブロック。"""

    trimmed: list[ChatMessage]
    """トークン予算適用後の会話履歴。"""

    attachment_block: str | None
    """テキスト添付のユーザーブロック（無ければ None）。"""

    images: list[ChatAttachment]
    """LLM に渡す画像添付（プロバイダ非対応時は空）。"""

    meta: ChatLlmContextMeta
    """トークン予算・切り詰めの統計。"""

    reverse_map: dict[str, str]
    """匿名化トークン → 原文。"""


def build_chat_llm_context(
    context: DigestContext,
    messages: list[ChatMessage],
    period_metrics: PeriodMetricsPayload | None,
    event_time_buckets: EventTimeBucketsPayload | None,
    incident_timeline: IncidentTimelinePayload | None,
    extra_vcenter_strings: Sequence[str] | None,
    *,
    settings: Settings | None = None,
    attachments: Sequence[ChatAttachment] | None = None,
    supports_images: bool = True,
    extra_entity_strings: Sequence[str] | None = None,
) -> ChatLlmContext:
    """LLM 呼び出し前のコンテキストブロック・会話・添付・メタデータを構築する。

    ``supports_images`` が偽のとき、画像添付は渡さずメタに理由を残す。
    """
    settings = settings or require_settings()
    attachment_list = list(attachments or [])
    payload, trimmed_msgs, attachment_block, reverse_map = prepare_chat_payload(
        context,
        messages,
        period_metrics,
        event_time_buckets,
        incident_timeline,
        extra_vcenter_strings,
        settings=settings,
        attachments=attachment_list,
        extra_entity_strings=extra_entity_strings,
    )

    dropped_reason: str | None = None
    images = image_attachments(attachment_list)
    if images and not supports_images:
        dropped_reason = (
            "現在の LLM プロバイダは画像を扱えないため、画像の添付は無視しました"
        )
        images = []

    ctx_json, trimmed, json_truncated, attachment_block, attachment_truncated = (
        fit_chat_payload_to_token_budget(
            payload,
            trimmed_msgs,
            settings=settings,
            attachment_block=attachment_block,
            image_count=len(images),
        )
    )
    block = merged_context_user_block(ctx_json)
    est_tokens = estimate_chat_input_tokens(block, trimmed, attachment_block, len(images))
    text_count = len(text_attachments(attachment_list)) if attachment_block else 0
    meta = ChatLlmContextMeta(
        json_truncated=json_truncated,
        estimated_input_tokens=est_tokens,
        max_input_tokens=settings.llm_chat_max_input_tokens,
        message_turns=len(trimmed),
        attachment_count=text_count + len(images),
        attachment_text_chars=len(attachment_block or ""),
        attachment_truncated=attachment_truncated,
        attachments_dropped_reason=dropped_reason,
    )
    return ChatLlmContext(
        block=block,
        trimmed=trimmed,
        attachment_block=attachment_block,
        images=images,
        meta=meta,
        reverse_map=reverse_map,
    )
