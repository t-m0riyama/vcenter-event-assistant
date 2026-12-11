"""LLM に送る前のプレビュー（Issue #555 の PR D1。計画書 3.2・3.3・4.1・5.1.1）。

インシデントの写しから期間・vCenter・対象を決め、タイムラインを区画ごとに組み立て、材料の分類表
（``services.llm.incident_llm_material``）だけを通して送る構造を作る。送る構造は一時保存（``incident_llm_previews``）
に入れ、生成（PR D2）はそれをそのまま送る。プレビューの応答の ``payload`` も同じ値で、``input_sha256`` は
``canonical_payload_json`` の SHA-256 である。

対応表（トークン → 原文）は一時保存と応答（画面に出すだけ。計画書 13.12）にだけ入り、ログには出さない。
一時保存の書き込みは ``without_values`` で包む（失敗の文と連鎖した例外に原文を出さない。9.4）。
"""

from __future__ import annotations

import hashlib
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID

import tiktoken
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineViewRequest,
    IncidentTimelineViewResponse,
)
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    Incident,
    IncidentAlert,
    IncidentDiagnosticRun,
    IncidentEntry,
    IncidentEvent,
    IncidentLlmPreview,
    IncidentLog,
    IncidentSnapshot,
    IncidentTimelineManualSnapshot,
)
from vcenter_event_assistant.db.redacted_errors import without_values
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.incident_llm_previews import (
    PREVIEW_TTL,
    canonical_payload_json,
    purge_expired_llm_previews_committed,
)
from vcenter_event_assistant.services.incident_timeline_view import build_incident_timeline_view
from vcenter_event_assistant.services.llm.incident_llm_material import (
    TABLE_FIELDS,
    TIMELINE_FIELDS,
    IncidentMaterialSource,
    build_incident_material,
)
from vcenter_event_assistant.settings import Settings

#: 計画書 3.2 の上限（13.8 と改訂 6）。
MAX_PERIOD = timedelta(days=90)
MAX_VCENTERS = 3
MAX_TARGETS = 5


class PreviewRefused(Exception):
    """プレビューを作れない（409）。``code`` は ``X-VEA-Error-Code``。"""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class IncidentGone(LookupError):
    """インシデントが無い（404）。"""


@dataclass(frozen=True)
class Target:
    vcenter_id: UUID
    entity_moid: str
    entity_name: str | None


@dataclass(frozen=True)
class Period:
    start: datetime
    end: datetime
    # 90 日で切ったときの、切る前の始まり。
    clipped_from: datetime | None


@dataclass
class IncidentCopies:
    incident: Incident
    entries: Sequence[IncidentEntry] = ()
    events: Sequence[IncidentEvent] = ()
    alerts: Sequence[IncidentAlert] = ()
    logs: Sequence[IncidentLog] = ()
    diagnostic_runs: Sequence[IncidentDiagnosticRun] = ()
    snapshots: Sequence[tuple[IncidentSnapshot, IncidentTimelineManualSnapshot]] = ()
    #: 発火時の材料の行のある自動のスナップショットで、結果があるのに渡さなかった数（Issue #577 の PR E1b）。
    excluded_alert_evidence_results: int = 0


@dataclass
class Preview:
    row: IncidentLlmPreview
    period: Period
    vcenters: list[UUID]
    vcenters_dropped: list[UUID]
    targets: list[Target]
    targets_dropped: list[Target]
    unidentified_copies: int
    omitted_sections: list[dict[str, Any]]
    unreadable_saved_results: int
    copies_only: bool
    max_input_tokens: int
    token_trimmed: dict[str, int] = field(default_factory=dict)
    excluded_alert_evidence_results: int = 0


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("cl100k_base")


def estimate_tokens(text: str) -> int:
    """チャットの見積もりと同じ tiktoken（cl100k_base）で数える目安（計画書 8.2）。"""
    return len(_encoding().encode(text))


def not_sent_fields() -> dict[str, list[str]]:
    """区分 N（送らない）の欄の名前（応答に出す。計画書 4.1 の 7）。"""
    tables = {**TABLE_FIELDS, **TIMELINE_FIELDS}
    return {owner: sorted(n for n, rule in rules.items() if rule == "N") for owner, rules in sorted(tables.items())}


async def read_copies(session: AsyncSession, incident_id: UUID) -> IncidentCopies | None:
    incident = await session.get(Incident, incident_id)
    if incident is None:
        return None

    async def rows(model: Any) -> list[Any]:
        return list((await session.scalars(select(model).where(model.incident_id == incident_id))).all())

    snapshots = await session.execute(
        select(IncidentSnapshot, IncidentTimelineManualSnapshot, AlertEvidenceCapture.id)
        .join(IncidentTimelineManualSnapshot, IncidentTimelineManualSnapshot.id == IncidentSnapshot.snapshot_id)
        .outerjoin(AlertEvidenceCapture, AlertEvidenceCapture.snapshot_id == IncidentTimelineManualSnapshot.id)
        .where(IncidentSnapshot.incident_id == incident_id)
    )
    # 発火時の材料の行のある自動のスナップショットは、結果も材料も LLM に渡さない（Issue #577 の計画書 10 章の
    # 「材料を LLM に渡すことは範囲外」と、Issue #555 の「迷えば渡さない」）。渡すかは別に決める。結果のあった
    # ものの数だけを返す（名前は出さない）。
    kept: list[tuple[IncidentSnapshot, IncidentTimelineManualSnapshot]] = []
    excluded = 0
    for link, snapshot, capture_id in snapshots.tuples():
        if capture_id is None:
            kept.append((link, snapshot))
        elif snapshot.result_payload:
            excluded += 1
    return IncidentCopies(
        incident=incident,
        entries=await rows(IncidentEntry),
        events=await rows(IncidentEvent),
        alerts=await rows(IncidentAlert),
        logs=await rows(IncidentLog),
        diagnostic_runs=await rows(IncidentDiagnosticRun),
        snapshots=kept,
        excluded_alert_evidence_results=excluded,
    )


def decide_period(copies: IncidentCopies, now: datetime) -> Period:
    """始まりは ``started_at``、無ければ写しの最も早い時刻。終わりは ``resolved_at``、無ければ今（3.2）。"""
    incident = copies.incident
    times = [e.occurred_at for e in copies.events] + [a.occurred_at for a in copies.alerts]
    times += [log.effective_at for log in copies.logs]
    start = incident.started_at or (min(times, key=as_utc) if times else None)
    if start is None:
        raise PreviewRefused("incident_llm_period_unknown", "期間を決められません")
    start = as_utc(start)
    end = as_utc(incident.resolved_at) if incident.resolved_at is not None else as_utc(now)
    # タイムラインは秒に切りそろえて比べるので、1 秒に満たない期間も決められないとする。
    if end.replace(microsecond=0) <= start.replace(microsecond=0):
        raise PreviewRefused("incident_llm_period_unknown", "期間を決められません")
    if end - start > MAX_PERIOD:
        return Period(end - MAX_PERIOD, end, start)
    return Period(start, end, None)


def _newest_first(rows: Sequence[Any], time_of: Any) -> list[Any]:
    """時刻の新しい順、同じ時刻なら id の大きい順（DB の返す並びに依らない）。"""
    return sorted(rows, key=lambda r: (as_utc(time_of(r)), r.id if r.id is not None else -1), reverse=True)


def _vcenter_counts(copies: IncidentCopies) -> Counter[UUID]:
    counts: Counter[UUID] = Counter()
    for row in (*copies.events, *copies.alerts, *copies.logs):
        if row.vcenter_id is not None:
            counts[row.vcenter_id] += 1
    return counts


def _vcenter_names(copies: IncidentCopies) -> dict[UUID, str]:
    """vCenter の名前は、写しに残る名前のうち最も新しい写しのもの（並べる順にだけ使い、送らない）。"""
    names: dict[UUID, str] = {}
    rows = [*_newest_first(copies.events, lambda r: r.occurred_at), *_newest_first(copies.alerts, lambda r: r.occurred_at),
            *_newest_first(copies.logs, lambda r: r.effective_at)]
    for row in rows:
        if row.vcenter_id is not None and row.vcenter_name:
            names.setdefault(row.vcenter_id, row.vcenter_name)
    return names


def _name_key(name: str | None) -> tuple[bool, str]:
    """名前の順。名前の無いものは後ろ。"""
    return (name is None, name or "")


def _ranked_vcenters(copies: IncidentCopies) -> list[UUID]:
    """写しの多い順。同じ数なら vCenter の名前の順、名前も同じなら ID の順（利用者が画面で追える順）。"""
    counts, names = _vcenter_counts(copies), _vcenter_names(copies)
    return sorted(counts, key=lambda vc: (-counts[vc], _name_key(names.get(vc)), str(vc)))


def choose_vcenters(copies: IncidentCopies) -> tuple[list[UUID], list[UUID]]:
    ranked = _ranked_vcenters(copies)
    return ranked[:MAX_VCENTERS], ranked[MAX_VCENTERS:]


def choose_targets(copies: IncidentCopies) -> tuple[list[Target], list[Target], int]:
    """紐付けた写し（イベント、通知）の ``(vcenter_id, entity_moid)`` の組を写しの多い順に 5 つまで（3.2）。

    選んだ組の vCenter が 3 台を超えたら、写しの多い vCenter の組を残す。moid の無い写しとログの写しは数だけ返す。
    """
    counts: Counter[tuple[UUID, str]] = Counter()
    names: dict[tuple[UUID, str], str] = {}
    unidentified = len(copies.logs)
    # 名前は最も新しいイベントの写しのもの。共通の対象の鍵の通知の entity_name は対象の名前ではないので、
    # イベントの名前が無いときだけ、最も新しい通知の写しの名前を使う。
    for row in (*_newest_first(copies.events, lambda r: r.occurred_at),
                *_newest_first(copies.alerts, lambda r: r.occurred_at)):
        if row.vcenter_id is None or not row.entity_moid:
            unidentified += 1
            continue
        key = (row.vcenter_id, row.entity_moid)
        counts[key] += 1
        if row.entity_name:
            names.setdefault(key, row.entity_name)
    vcenter_names = _vcenter_names(copies)
    # 写しの多い順。同じ数なら vCenter の名前、対象の名前、moid の順。
    ranked = sorted(counts, key=lambda key: (
        -counts[key], _name_key(vcenter_names.get(key[0])), _name_key(names.get(key)), key[1], str(key[0]),
    ))
    chosen, dropped = ranked[:MAX_TARGETS], ranked[MAX_TARGETS:]
    vcenter_rank = _ranked_vcenters(copies)
    if len({vc for vc, _ in chosen}) > MAX_VCENTERS:
        kept_vcenters = [vc for vc in vcenter_rank if vc in {v for v, _ in chosen}][:MAX_VCENTERS]
        dropped = [key for key in chosen if key[0] not in kept_vcenters] + dropped
        chosen = [key for key in chosen if key[0] in kept_vcenters]

    def target(key: tuple[UUID, str]) -> Target:
        return Target(key[0], key[1], names.get(key))

    return [target(k) for k in chosen], [target(k) for k in dropped], unidentified


async def build_sections(
    session: AsyncSession, period: Period, sections: list[dict[str, Any]], owner_key: str,
) -> tuple[list[IncidentTimelineViewResponse], list[dict[str, Any]]]:
    """区画ごとに順に組み立てる。422（行数の上限）の区画は省き、503（混雑）はそのまま送る（3.2、8.1）。"""
    built: list[IncidentTimelineViewResponse] = []
    omitted: list[dict[str, Any]] = []
    for section in sections:
        body = IncidentTimelineViewRequest.model_validate(
            {"from": period.start, "to": period.end, **{k: v for k, v in section.items() if v is not None}}
        )
        try:
            built.append(await build_incident_timeline_view(session, body, owner_key=owner_key))
        except HTTPException as exc:
            if exc.status_code != 422:
                raise
            omitted.append({"vcenter_id": section.get("vcenter_id"), "entity_moid": section.get("entity_moid")})
    return built, omitted


def _trim_to_budget(payload: dict[str, Any], max_tokens: int) -> tuple[int, dict[str, int]]:
    """見積もりが上限を超えるとき、手掛かりの区画を後ろから、次に保存した結果を古い側から外す（8.2）。"""
    trimmed = {"timelines": 0, "saved_results": 0}
    tokens = estimate_tokens(canonical_payload_json(payload))
    for key in ("timelines", "saved_results"):
        while tokens > max_tokens and payload[key]:
            payload[key].pop()
            trimmed[key] += 1
            tokens = estimate_tokens(canonical_payload_json(payload))
    return tokens, trimmed


def _input_summary(payload: dict[str, Any], reverse_map: dict[str, str], built: dict[str, Any]) -> dict[str, Any]:
    """欄の区分ごとの件数と、組み立ての事情（本文と名前は残さない）。生成の行にそのまま写す（4.2 の 5）。

    ``built`` は、外した区画の数・切り詰めた区画の数・写しだけで作ったか・読めなかった保存の結果の数など、
    保存した文が何をもとに作られたかを後から確かめるための数と真偽（PR D2b で足した）。
    """
    sections = {key: len(value) for key, value in payload.items() if isinstance(value, list)}
    identifiers = Counter(token[len("__LM_"):].rstrip("_").rsplit("_", 1)[0].lower() for token in reverse_map)
    return {"sections": sections, "identifiers": dict(sorted(identifiers.items())), **built}


async def upsert_preview(session: AsyncSession, values: dict[str, Any]) -> None:
    """同じ利用者・同じインシデントの行を、新しい ``id`` と値で置き換える（5.1.1）。原文を失敗の文に出さない。"""
    dialect = postgresql if session.get_bind().dialect.name == "postgresql" else sqlite
    statement = dialect.insert(IncidentLlmPreview).values(**values)
    statement = statement.on_conflict_do_update(
        index_elements=[IncidentLlmPreview.owner_key, IncidentLlmPreview.incident_id],
        set_={k: v for k, v in values.items() if k not in ("owner_key", "incident_id")},
    )
    await without_values(session.execute(statement))


async def create_preview(
    *, incident_id: UUID, kind: str, target_scope: str, owner_key: str, settings: Settings,
) -> Preview:
    """プレビューを作り、一時保存に入れる。認証のセッションは呼び出しの前に確定させておく（4.1 の 2）。"""
    # 書き込みを始める前に、全利用者の期限切れの行を消して確定させる（4.1 の 6。失敗しても先へ進む）。
    await purge_expired_llm_previews_committed(settings=settings)
    now = utcnow()
    async with session_scope(settings=settings) as session:
        copies = await read_copies(session, incident_id)
        if copies is None:
            raise IncidentGone
        period = decide_period(copies, now)
        vcenters, vcenters_dropped = choose_vcenters(copies)
        targets, targets_dropped, unidentified = choose_targets(copies)
        if target_scope == "linked":
            if not targets:
                raise PreviewRefused("incident_llm_no_targets", "絞る対象がありません")
            sections = [
                {"vcenter_id": t.vcenter_id, "entity_moid": t.entity_moid, "entity": t.entity_name} for t in targets
            ]
        else:
            sections = [{"vcenter_id": vc} for vc in vcenters] or [{}]
        timelines, omitted = await build_sections(session, period, sections, owner_key)
        material = build_incident_material(IncidentMaterialSource(
            incident=copies.incident, entries=copies.entries, events=copies.events, alerts=copies.alerts,
            logs=copies.logs, diagnostic_runs=copies.diagnostic_runs, snapshots=copies.snapshots,
            timelines=timelines,
        ))
    payload = material.payload
    tokens, trimmed = _trim_to_budget(payload, settings.llm_chat_max_input_tokens)
    text = canonical_payload_json(payload)
    # 切った区画にだけ出ていたトークンは、対応表から外す（トークンは前後の ``__`` で区切れる）。
    reverse_map = {token: value for token, value in material.reverse_map.items() if token in text}
    copies_only = period.end <= now - timedelta(days=settings.event_retention_days)
    built = {
        "omitted_sections": len(omitted), "token_trimmed": trimmed, "copies_only": copies_only,
        "unreadable_saved_results": material.unreadable_saved_results, "period_clipped": period.clipped_from is not None,
        "vcenters_dropped": len(vcenters_dropped) if target_scope == "all" else 0,
        "targets_dropped": len(targets_dropped) if target_scope == "linked" else 0,
    }
    values = {
        "id": uuid.uuid4(), "incident_id": incident_id, "owner_key": owner_key, "kind": kind,
        "target_scope": target_scope, "period_from": period.start, "period_to": period.end, "payload": payload,
        "reverse_map": reverse_map, "refs": material.refs,
        "input_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "input_summary": _input_summary(payload, reverse_map, built), "estimated_input_tokens": tokens,
        "created_at": now, "expires_at": now + PREVIEW_TTL,
    }
    try:
        async with session_scope(settings=settings, isolate_memory=True) as session:
            await upsert_preview(session, values)
    except IntegrityError:
        # 読んだ後にインシデントが削除されると、外部キーの違反になる。そのときだけ 404 にする。
        async with session_scope(settings=settings) as session:
            if await session.get(Incident, incident_id) is None:
                raise IncidentGone from None
        raise
    # 範囲ごとに、選び方に使ったほうだけを返す。絞らないときは vCenter ごとの区画で、対象では選ばない
    # （5 つを超えた対象の行も区画に入る）。絞るときは対象ごとの区画で、vCenter では選ばない。
    linked = target_scope == "linked"
    return Preview(
        row=IncidentLlmPreview(**values), period=period, vcenters=[] if linked else vcenters,
        vcenters_dropped=[] if linked else vcenters_dropped, targets=targets if linked else [],
        targets_dropped=targets_dropped if linked else [], unidentified_copies=unidentified if linked else 0,
        omitted_sections=omitted,
        unreadable_saved_results=material.unreadable_saved_results, copies_only=copies_only,
        excluded_alert_evidence_results=copies.excluded_alert_evidence_results,
        max_input_tokens=settings.llm_chat_max_input_tokens, token_trimmed=trimmed,
    )
