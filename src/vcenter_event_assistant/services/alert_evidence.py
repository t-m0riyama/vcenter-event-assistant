"""アラートの発火時の材料を集めるジョブ（Issue #577 の PR E1a）。

計画書 docs/plans/2026-12-10-detection-history-and-evidence.md の 4.3 の 2（1 段目）と 4（期限）。発火の経路は
``pending`` の軽い行だけを作り（PR D）、ここで「今の値しか残らないもの」を集めて ``partial`` にする。タイムラインの
結果（2 段目）は後続の PR E1b で足す。

- 1 回の実行: 先に期限切れを ``failed`` にし、それから ``pending`` の行を古い順に 5 件まで、時間の予算の中で集める。
- 集める処理は、行ごと・節ごとに短い読み取りのセッションで行う。書き込みは最後に別の短いセッションで 1 回だけにし、
  集計のあいだ書き込みのロック（SQLite）を持たない（評価と配信の書き込みを待たせない）。
- 節ごとに状態（集めた・集めていない・失敗）と理由を持つ。材料が無いことを「何も無かった」と読ませない。
- ログ・``capture_error`` には、行の ID・ルールの ID・例外の型の名前だけを書く。鍵（vCenter の UUID と moid）・
  対象の名前・SQL のパラメータは書かない（DB の失敗は ``without_values`` で値を落とす）。
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.routes.running_tasks import _observations as running_task_observations
from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewRequest
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertRule,
    EventPatternDetectionRecord,
    IncidentTimelineManualSnapshot,
)
from vcenter_event_assistant.db.redacted_errors import without_values
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    RESERVED_MOID_PREFIX,
    parse_event_pattern_context_key,
    parse_event_pattern_scope,
)
from vcenter_event_assistant.services.entity_state_views import (
    get_entity_state_changes,
    get_entity_states,
    get_storage_mounts,
)
from vcenter_event_assistant.services.event_patterns.history import recording_states
from vcenter_event_assistant.services.timeline_context import collect_timeline_context
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

FIRST_STAGE_BATCH = 5
MAX_ATTEMPTS = 3
RUN_BUDGET_SECONDS = 30.0
JOB_INTERVAL_SECONDS = 60
EVIDENCE_MAX_BYTES = 8 * 1024 * 1024
DETECTION_RECORD_LIMIT = 20
_ENTITY_MOID_MAX = 256

#: 大きさの上限で外す順（計画書 4.2: 対象の状態から先に外す）。
DROP_ORDER = ("state_changes", "storage", "entity_states", "detection_records", "context", "running_tasks")

EXPIRED_EMPTY = "期限切れ: 期限までに材料を集められませんでした。この行に材料はありません（何も無かったという意味ではありません）。"
EXPIRED_PARTIAL = "期限切れ: 期限までにタイムラインを集められませんでした。1 段目の材料は残しています。"


def _attempt_error(exc: BaseException) -> str:
    return f"1 段目の収集に失敗しました（{type(exc).__name__}）。"


# ---- 対象 ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RecordKeyPrefix:
    """検知の記録の鍵のうち、通知の鍵から分かる部分（デバイスの ID は鍵に無いので含めない）。"""

    vcenter_id: uuid.UUID
    pattern_id: str
    unit_kind: str
    subject_key: str


@dataclass(frozen=True)
class EvidenceSubject:
    """材料の対象。``entity_moid`` は状態と影響範囲の対象で、タイムラインの絞り方（4.6）とは別に決める。"""

    vcenter_id: uuid.UUID | None
    entity_moid: str | None
    record_key: RecordKeyPrefix | None


def evidence_subject(
    *, rule_type: str | None, context_key: str, view_vcenter_id: uuid.UUID | None, view_entity_moid: str | None,
) -> EvidenceSubject:
    """計画書 4.6。

    - ``metric_threshold``: タイムラインと同じ対象（スナップショットの ``view_request_payload``）。
    - ``event_pattern``: ホストの鍵はそのホスト、``@cluster/`` はそのクラスタ、``@device/`` は対象を決めない。
      検知の記録の鍵も鍵から作る。
    - そのほか（``event_score`` など）と、ルールが消えて種類が分からない行: vCenter だけ（分かれば）。
    """
    if rule_type == "metric_threshold":
        return EvidenceSubject(view_vcenter_id, view_entity_moid, None)
    if rule_type == "event_pattern":
        parsed = parse_event_pattern_context_key(context_key)
        if parsed is None:
            return EvidenceSubject(view_vcenter_id, None, None)
        vcenter_id, moid, pattern_id = parsed
        scope = parse_event_pattern_scope(moid)
        if scope is not None:
            entity = scope.value if scope.kind == "cluster" else None
            record = RecordKeyPrefix(vcenter_id, pattern_id, scope.kind, scope.value)
        elif moid.startswith(RESERVED_MOID_PREFIX):
            entity, record = None, None
        else:
            entity, record = moid, RecordKeyPrefix(vcenter_id, pattern_id, "entity", moid)
        if entity is not None and len(entity) > _ENTITY_MOID_MAX:
            entity = None
        return EvidenceSubject(vcenter_id, entity, record)
    return EvidenceSubject(view_vcenter_id, None, None)


# ---- 節 -----------------------------------------------------------------------------------------


def collected(data: Any) -> dict[str, Any]:
    return {"status": "collected", "data": data}


def not_collected(reason: str) -> dict[str, Any]:
    return {"status": "not_collected", "reason": reason}


def section_failed(exc: BaseException) -> dict[str, Any]:
    return {"status": "failed", "reason": f"集める処理が失敗しました（{type(exc).__name__}）。"}


NO_VCENTER = "通知の対象から vCenter が分からないため、集めていません（何も無かったという意味ではありません）。"
NO_ENTITY = "通知の対象を 1 つの対象に決められないため、集めていません（何も無かったという意味ではありません）。"
VCENTER_GONE = "vCenter が見つかりません（削除されたため、集めていません）。"
NOT_PATTERN = "障害パターンのルールのときだけ集めます。"
NO_RECORD_KEY = "通知の鍵から検知の記録の鍵を決められないため、集めていません。"
NOT_STORAGE = "対象がホストかデータストアのときだけ集めます。"
TOO_LARGE = "材料の大きさの上限（8 MiB）のため、入れていません。"


@dataclass(frozen=True)
class _Work:
    """1 件の行を集めるのに要る値（読み取りのセッションで読み、セッションの外へ持ち出す）。"""

    capture_id: uuid.UUID
    rule_id: int
    fired_at: datetime
    from_time: datetime
    to_time: datetime
    subject: EvidenceSubject


def _dump(model: Any) -> Any:
    return model.model_dump(mode="json")


async def _running_tasks(session: AsyncSession, settings: Settings, work: _Work, now: datetime) -> dict[str, Any]:
    if work.subject.vcenter_id is None:
        return not_collected(NO_VCENTER)
    vcenters, items = await running_task_observations(session, settings, work.subject.vcenter_id, None, now)
    if not vcenters:
        return not_collected(VCENTER_GONE)
    # vCenter の観測の状態（stale・failed など）も残す。一覧が空でも「タスクが無かった」とは限らない。
    return collected({"vcenter": _dump(vcenters[0]), "items": [_dump(item) for item in items]})


async def _entity_states(session: AsyncSession, settings: Settings, work: _Work) -> dict[str, Any]:
    subject = work.subject
    if subject.vcenter_id is None or subject.entity_moid is None:
        return not_collected(NO_ENTITY)
    result = await get_entity_states(session, settings, vcenter_id=subject.vcenter_id, moid=subject.entity_moid)
    return not_collected(VCENTER_GONE) if result is None else collected(_dump(result))


async def _state_changes(session: AsyncSession, settings: Settings, work: _Work, now: datetime) -> dict[str, Any]:
    subject = work.subject
    if subject.vcenter_id is None or subject.entity_moid is None:
        return not_collected(NO_ENTITY)
    result = await get_entity_state_changes(
        session, settings, vcenter_id=subject.vcenter_id, moid=subject.entity_moid,
        from_time=work.from_time, to_time=max(now, work.to_time), cursor=None,
    )
    return not_collected(VCENTER_GONE) if result is None else collected(_dump(result))


async def _storage(
    session: AsyncSession, settings: Settings, work: _Work, now: datetime, entity_type: str | None,
) -> dict[str, Any]:
    subject = work.subject
    if subject.vcenter_id is None or subject.entity_moid is None:
        return not_collected(NO_ENTITY)
    # マウントの状態だけを残す。LUN とパス（IQN・WWN・デバイス ID）と NFS の接続先は、材料が調査資料の出力
    # （PR E2）に入るので集めない（Issue #562 の線引き。tests/test_storage_nfs_not_exported.py）。
    if entity_type not in ("HostSystem", "Datastore"):
        return not_collected(NOT_STORAGE)
    host = entity_type == "HostSystem"
    mounts = await get_storage_mounts(
        session, settings, vcenter_id=subject.vcenter_id,
        host_moid=subject.entity_moid if host else None, datastore_moid=None if host else subject.entity_moid,
        from_time=work.from_time, to_time=max(now, work.to_time),
    )
    return not_collected(VCENTER_GONE) if mounts is None else collected({"mounts": _dump(mounts)})


async def _context(session: AsyncSession, settings: Settings, work: _Work) -> dict[str, Any]:
    """影響範囲・原因 VM・アラームの区間（5.5 の共通の関数）。影響範囲は発火の時刻で引く。"""
    subject = work.subject
    context = await collect_timeline_context(
        session, settings, vcenter_id=subject.vcenter_id, entity_moid=subject.entity_moid,
        at=work.fired_at, from_time=work.from_time, to_time=work.to_time,
    )
    return collected({
        "impact": None if context.impact is None else _dump(context.impact),
        "top_vms": None if context.top_vms is None else _dump(context.top_vms),
        "alarm_intervals": None if context.alarm_intervals is None else _dump(context.alarm_intervals),
    })


async def _detection_records(
    session: AsyncSession, settings: Settings, work: _Work, now: datetime, rule_type: str | None,
) -> dict[str, Any]:
    """障害パターンのルールのとき、同じ鍵の検知の記録（発火の時刻までに始まったもの）と記録の状態（3.5）。

    デバイスが主語のパターンの記録はデバイスの ID も鍵に持つが、通知の鍵には無いので、デバイスを問わずに引く。
    記録のジョブは 5 分ごとなので、今の 1 回分はまだ記録されていないことがある。
    """
    if rule_type != "event_pattern":
        return not_collected(NOT_PATTERN)
    key = work.subject.record_key
    if key is None:
        return not_collected(NO_RECORD_KEY)
    state = (await recording_states(session, {key.vcenter_id}, settings=settings, now=now)).get(key.vcenter_id)
    record = EventPatternDetectionRecord
    scope = [
        record.vcenter_id == key.vcenter_id, record.pattern_id == key.pattern_id,
        record.unit_kind == key.unit_kind, record.subject_key == key.subject_key,
        record.first_utc <= work.fired_at,
    ]
    total = int(await session.scalar(select(func.count()).select_from(record).where(*scope)) or 0)
    rows = (await session.scalars(
        select(record).where(*scope).order_by(record.last_utc.desc(), record.id.desc()).limit(DETECTION_RECORD_LIMIT)
    )).all()
    return collected({
        "recording": None if state is None else {
            "recording": state.recording,
            "recorded_since": None if state.recorded_since is None else state.recorded_since.isoformat(),
            "reason": state.reason,
        },
        "total": total,
        "truncated": total > len(rows),
        "records": [
            {
                "id": row.id, "device_key": row.device_key, "first_utc": as_utc(row.first_utc).isoformat(),
                "last_utc": as_utc(row.last_utc).isoformat(), "event_count": row.event_count,
            }
            for row in rows
        ],
    })


# ---- 1 段目 -------------------------------------------------------------------------------------


Section = Callable[[AsyncSession], Awaitable[dict[str, Any]]]


async def _run_section(settings: Settings, capture_id: uuid.UUID, name: str, section: Section) -> dict[str, Any]:
    """節を短い読み取りのセッションで集める。失敗はその節だけにとどめる（ほかの節と行は続ける）。"""
    try:
        async with session_scope(settings=settings) as session:
            return await section(session)
    except Exception as exc:
        logger.warning(
            "Alert evidence section failed capture_id=%s section=%s error=%s", capture_id, name, type(exc).__name__,
        )
        return section_failed(exc)


def evidence_size(payload: dict[str, Any]) -> int:
    """手動の保存（``_json_utf8_size``）と同じ測り方。"""
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def fit_evidence(payload: dict[str, Any], limit: int) -> dict[str, Any]:
    """上限を超えたら ``DROP_ORDER`` の順に節を外し、外した名前を ``omitted`` に書く（計画書 4.2）。"""
    fitted = dict(payload)
    omitted: list[str] = []
    for name in DROP_ORDER:
        if evidence_size({**fitted, "omitted": omitted}) <= limit:
            break
        if fitted.get(name, {}).get("status") == "collected":
            fitted[name] = not_collected(TOO_LARGE)
            omitted.append(name)
    fitted["omitted"] = omitted
    return fitted


async def collect_first_stage(settings: Settings, work: _Work, *, now: datetime, rule_type: str | None) -> dict[str, Any]:
    """今の値しか残らないもの（実行中のタスク・対象の状態）と、影響範囲・区間・検知の記録を集める。"""

    async def section(name: str, body: Section) -> dict[str, Any]:
        return await _run_section(settings, work.capture_id, name, body)

    states = await section("entity_states", lambda s: _entity_states(s, settings, work))
    entity_type = (states.get("data") or {}).get("target", {}).get("entity_type")
    payload: dict[str, Any] = {
        "fired_at": work.fired_at.isoformat(),
        "captured_at": now.isoformat(),
        "running_tasks": await section("running_tasks", lambda s: _running_tasks(s, settings, work, now)),
        "entity_states": states,
        "state_changes": await section("state_changes", lambda s: _state_changes(s, settings, work, now)),
        "storage": (
            await section("storage", lambda s: _storage(s, settings, work, now, entity_type))
            if states["status"] == "collected" else states if states["status"] == "not_collected"
            else not_collected("対象の種類を読めなかったため、集めていません。")
        ),
        "context": await section("context", lambda s: _context(s, settings, work)),
        "detection_records": await section(
            "detection_records", lambda s: _detection_records(s, settings, work, now, rule_type),
        ),
    }
    return fit_evidence(payload, EVIDENCE_MAX_BYTES)


async def _read_work(settings: Settings, capture_id: uuid.UUID) -> tuple[_Work, str | None] | None:
    async with session_scope(settings=settings) as session:
        row = (await session.execute(
            select(AlertEvidenceCapture, IncidentTimelineManualSnapshot, AlertRule.rule_type)
            .join(IncidentTimelineManualSnapshot, IncidentTimelineManualSnapshot.id == AlertEvidenceCapture.snapshot_id)
            .outerjoin(AlertRule, AlertRule.id == AlertEvidenceCapture.rule_id)
            .where(AlertEvidenceCapture.id == capture_id, AlertEvidenceCapture.capture_status == "pending")
        )).one_or_none()
        if row is None:
            return None
        capture, snapshot, rule_type = row
        view = IncidentTimelineViewRequest.model_validate(snapshot.view_request_payload or {
            "from": as_utc(snapshot.from_time), "to": as_utc(snapshot.to_time),
        })
        subject = evidence_subject(
            rule_type=rule_type, context_key=capture.context_key,
            view_vcenter_id=view.vcenter_id, view_entity_moid=view.entity_moid,
        )
        work = _Work(
            capture_id=capture.id, rule_id=capture.rule_id, fired_at=as_utc(capture.fired_at),
            from_time=as_utc(snapshot.from_time), to_time=as_utc(snapshot.to_time), subject=subject,
        )
        return work, rule_type


async def _save_first_stage(settings: Settings, capture_id: uuid.UUID, payload: dict[str, Any], now: datetime) -> None:
    async with session_scope(settings=settings) as session:
        await without_values(session.execute(
            update(AlertEvidenceCapture)
            .where(AlertEvidenceCapture.id == capture_id, AlertEvidenceCapture.capture_status == "pending")
            .values(evidence_payload=payload, capture_status="partial", capture_error=None, updated_at=now)
        ))


async def _count_failure(settings: Settings, capture_id: uuid.UUID, exc: BaseException, now: datetime) -> None:
    """行の失敗を数える。3 回で ``failed``。値を落とすため、DB の失敗は型の名前だけを残す。"""
    async with session_scope(settings=settings) as session:
        attempts = await session.scalar(
            select(AlertEvidenceCapture.capture_attempts).where(
                AlertEvidenceCapture.id == capture_id, AlertEvidenceCapture.capture_status == "pending",
            )
        )
        if attempts is None:
            return
        attempts += 1
        await without_values(session.execute(
            update(AlertEvidenceCapture)
            .where(AlertEvidenceCapture.id == capture_id, AlertEvidenceCapture.capture_status == "pending")
            .values(
                capture_attempts=attempts, capture_error=_attempt_error(exc), updated_at=now,
                capture_status="failed" if attempts >= MAX_ATTEMPTS else "pending",
            )
        ))


async def _first_stage_one(settings: Settings, capture_id: uuid.UUID, rule_id: int, now: datetime) -> bool:
    """1 件を集めて ``partial`` にする。集めた（または消えていた）なら True、行の失敗なら False。"""
    try:
        read = await _read_work(settings, capture_id)
        if read is None:
            return True
        work, rule_type = read
        payload = await collect_first_stage(settings, work, now=now, rule_type=rule_type)
        await _save_first_stage(settings, capture_id, payload, now)
        return True
    except Exception as exc:
        logger.error(
            "Alert evidence first stage failed capture_id=%s rule_id=%s error=%s",
            capture_id, rule_id, type(exc).__name__,
        )
        try:
            await _count_failure(settings, capture_id, exc, now)
        except Exception as count_exc:
            logger.error(
                "Alert evidence failure count failed capture_id=%s error=%s", capture_id, type(count_exc).__name__,
            )
        return False


# ---- 期限とジョブ ---------------------------------------------------------------------------------


async def expire_overdue_captures(session: AsyncSession, *, now: datetime) -> int:
    """期限（``deadline_at``）を過ぎた ``pending``・``partial`` を ``failed`` にする。集めた材料は残す（4.3 の 4）。"""
    capture = AlertEvidenceCapture
    count = 0
    for status, reason in (("pending", EXPIRED_EMPTY), ("partial", EXPIRED_PARTIAL)):
        result = await without_values(session.execute(
            update(capture)
            .where(capture.capture_status == status, capture.deadline_at <= now)
            .values(capture_status="failed", capture_error=reason, updated_at=now)
        ))
        count += int(getattr(result, "rowcount", 0) or 0)
    return count


@dataclass(frozen=True)
class EvidenceRunSummary:
    expired: int
    first_stage: int
    failed: int


async def capture_alert_evidence(
    settings: Settings,
    *,
    now: datetime | None = None,
    budget_seconds: float = RUN_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> EvidenceRunSummary:
    """1 回の実行。期限切れを先に閉じ、``pending`` を古い順に 5 件まで集める（時間の予算を超えたら次の回へ）。

    通知の評価・配信とは別のジョブで、配信のロックも取らない。取り消し（停止）はそのまま伝え、回数を増やさない。
    """
    now = as_utc(now or utcnow())
    started = clock()
    async with session_scope(settings=settings) as session:
        expired = await expire_overdue_captures(session, now=now)
    async with session_scope(settings=settings) as session:
        targets = (await session.execute(
            select(AlertEvidenceCapture.id, AlertEvidenceCapture.rule_id)
            .where(AlertEvidenceCapture.capture_status == "pending")
            .order_by(AlertEvidenceCapture.created_at, AlertEvidenceCapture.id)
            .limit(FIRST_STAGE_BATCH)
        )).all()
    done = failed = 0
    for capture_id, rule_id in targets:
        if clock() - started > budget_seconds:
            break
        if await _first_stage_one(settings, capture_id, rule_id, now):
            done += 1
        else:
            failed += 1
    return EvidenceRunSummary(expired=expired, first_stage=done, failed=failed)
