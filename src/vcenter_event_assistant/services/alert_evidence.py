"""アラートの発火時の材料を集めるジョブ（Issue #577 の PR E1a・E1b）。

計画書 docs/plans/2026-12-10-detection-history-and-evidence.md の 4.3 の 2〜5。発火の経路は ``pending`` の軽い行
だけを作り（PR D）、ここで「今の値しか残らないもの」を集めて ``partial`` にし（1 段目）、``capture_due_at`` を
過ぎたらタイムラインの結果をスナップショットに書いて ``complete`` にする（2 段目）。

- 1 回の実行: 先に期限切れを ``failed`` にし、それから ``pending`` の行を古い順に 5 件まで、時間の予算の中で集め、
  予算が残っていれば 2 段目を 1 件だけ集める。
- 2 段目は ``evidence_payload`` に書かない（1 段目の材料をそのまま残す）。集めた期間はスナップショットの期間の欄に、
  求めた期間は ``requested_from``・``requested_to`` に置く。行数の上限で狭めたかは、この 2 つの食い違いで決まる。
- ``capture_error`` は ``failed``・``skipped`` の理由と、``pending``・``partial`` の行の直近の失敗だけに使う
  （``complete`` の行では NULL）。``failed`` は「材料が無い」という意味ではない。有無は ``evidence_payload`` と節の
  状態で見る。
  期限切れが無いときは読むだけで、書き込みのトランザクションを始めない（SQLite の書き込みのロックを取らない）。
- 集める処理は、行ごと・節ごとに短い読み取りのセッションで行う。書き込みは最後に別の短いセッションで 1 回だけにし、
  集計のあいだ書き込みのロック（SQLite）を持たない（評価と配信の書き込みを待たせない）。
- 節ごとに状態（集めた・集めていない・失敗）と理由を持つ。材料が無いことを「何も無かった」と読ませない。
- ``evidence_payload`` は、``collected`` の節が 1 つでもあるときだけ ``failed`` の行に残す（材料の無い ``failed`` を
  上限に数えない。PR D の ``count_alert_evidence_captures``）。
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
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import case, func, null, select, update
from sqlalchemy.exc import DBAPIError, StatementError
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.incident_timeline_view import (
    IncidentTimelineViewRequest,
    IncidentTimelineViewResponse,
)
from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    EventPatternDetectionRecord,
    IncidentTimelineManualSnapshot,
)
from vcenter_event_assistant.db.redacted_errors import redact_statement_error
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
from vcenter_event_assistant.services.event_patterns.catalog import read_pattern_catalog
from vcenter_event_assistant.services.event_patterns.history import pattern_recording_states
from vcenter_event_assistant.services.incident_timeline_storage import (
    MAX_SNAPSHOT_RESULT_BYTES,
    json_utf8_size,
    storage_payload,
)
from vcenter_event_assistant.services.incident_timeline_view import build_incident_timeline_view
from vcenter_event_assistant.services.inventory_impact import get_inventory_impact
from vcenter_event_assistant.services.running_tasks import running_task_observations
from vcenter_event_assistant.services.timeline_context import fit_timeline_context, read_alarm_intervals
from vcenter_event_assistant.services.top_vms import get_top_vms
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
FIRST_STAGE_BATCH = 5
SECOND_STAGE_BATCH = 1
#: タイムラインの集計の枠を取る所有者の鍵（4.3。利用者と別に数える）。
OWNER_KEY = "system:alert-evidence"
#: 行数の上限（422）のとき、1 段だけ狭める期間の始まり（発火の何分前から）。
NARROW_BEFORE = timedelta(minutes=30)
MAX_ATTEMPTS = 3
RUN_BUDGET_SECONDS = 30.0
JOB_INTERVAL_SECONDS = 60
EVIDENCE_MAX_BYTES = 8 * 1024 * 1024
DETECTION_RECORD_LIMIT = 20
_ENTITY_MOID_MAX = 256

#: 節の名前（``evidence_payload`` の最上位で、状態を持つもの）。
SECTIONS = (
    "running_tasks", "entity_states", "state_changes", "storage", "impact", "top_vms", "alarm_intervals",
    "detection_records",
)
#: 大きさの上限で外す順（計画書 4.2: 対象の状態から先に外し、今しか取れない実行中のタスクを最後まで残す）。
DROP_ORDER = (
    "state_changes", "storage", "entity_states", "detection_records", "impact", "top_vms", "alarm_intervals",
    "running_tasks",
)

EXPIRED_EMPTY = "期限切れ: 期限までに材料を集められませんでした。この行に材料はありません（何も無かったという意味ではありません）。"
EXPIRED_PARTIAL = "期限切れ: 期限までにタイムラインを集められませんでした。1 段目の材料は残しています。"


def too_large_marker() -> dict[str, Any]:
    """1 段目の材料が、全部の節を外しても大きさの上限を超えたときに残す印。

    材料は保存しないが、NULL（保持期間の掃除で消した行）と見分けられるようにする。集めた節は無いので
    ``has_material`` は False（上限に数えず、期限切れ・失敗の文も「材料なし」の側）。``capture_error`` は使わない。
    """
    return {"schema_version": SCHEMA_VERSION, "too_large": True, "omitted": list(SECTIONS)}


#: 2 段目の失敗の理由（材料の有無の文は ``failure_text`` で足す）。
ROW_LIMIT_FAILED = "失敗: タイムラインの行数の上限のため、期間を狭めても集められませんでした。"
TIMELINE_TOO_LARGE = "失敗: タイムラインの結果が大きさの上限（8 MiB）を超えたため、保存していません。"
TIMELINE_INVALID = "失敗: タイムラインの条件が正しくないため、集められませんでした。"
MATERIAL_KEPT = "1 段目の材料は残しています。"
MATERIAL_NONE = "この行に材料はありません（何も無かったという意味ではありません）。"


def failure_text(reason: str, material: bool) -> str:
    return reason + (MATERIAL_KEPT if material else MATERIAL_NONE)


def _attempt_error(exc: BaseException, *, stage: int = 1) -> str:
    label = "1 段目" if stage == 1 else "2 段目（タイムライン）"
    return f"{label}の収集に失敗しました（{type(exc).__name__}）。"


def error_names(exc: BaseException) -> str:
    """例外の型の名前と、その連鎖（``__cause__``・``__context__``）の型の名前。値は含めない。"""
    names = [type(exc).__name__]
    current: BaseException | None = exc
    while len(names) < 4:
        current = None if current is None else (current.__cause__ or current.__context__)
        if current is None:
            break
        names.append(type(current).__name__)
    return "<-".join(names)


#: 一時的な DB の失敗（ロック・直列化の失敗）。回数に数えず、次の回に回す（計画書 4.3 の 5）。
_TRANSIENT_SQLSTATES = {"40001", "40P01", "55P03"}


class TransientDatabaseError(Exception):
    """一時的な DB の失敗（値は持たない。元の DB の例外の型の名前だけ）。"""


def is_transient(exc: BaseException) -> bool:
    """SQLite のロック（``database is locked``）と、PostgreSQL の直列化の失敗・デッドロック・ロックの待ちの打ち切り。

    asyncpg の方言はこれらを ``DBAPIError`` に写し、``orig.sqlstate`` に SQLSTATE を残す。
    """
    if isinstance(exc, TransientDatabaseError):
        return True
    if not isinstance(exc, DBAPIError):
        return False
    orig = exc.orig
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    text = str(orig).lower()
    return code in _TRANSIENT_SQLSTATES or "database is locked" in text or "database is busy" in text


async def _write(operation: Awaitable[Any]) -> Any:
    """書き込みを待つ。一時的な失敗は ``TransientDatabaseError`` に、ほかは ``without_values`` と同じく値を落とす。

    ``without_values`` は文を型の名前に作り直すので、先に一時的かを見分ける。どちらも ``except`` の外で送出し、
    連鎖（値を含みうる）を切る。
    """
    try:
        return await operation
    except StatementError as exc:
        failure: Exception = (
            TransientDatabaseError(type(exc.orig).__name__) if is_transient(exc) else redact_statement_error(exc)
        )
    raise failure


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
    - そのほか（``event_score`` など）: タイムラインと同じ対象。対象を列に持つ通知（Issue #576）だけが値を持ち、
      対象を持たない ``event_score`` はどちらも None。
    - ルールが消えて種類が分からない行: vCenter だけ（分かれば）。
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
    return EvidenceSubject(view_vcenter_id, None if rule_type is None else view_entity_moid, None)


# ---- 節 -----------------------------------------------------------------------------------------


def collected(data: Any, *, as_of: str | None = None) -> dict[str, Any]:
    """集めた節。``as_of`` は「集めた時点の今の値」（実行中のタスク・今の状態）の時刻。"""
    section: dict[str, Any] = {"status": "collected"}
    if as_of is not None:
        section["as_of"] = as_of
    section["data"] = data
    return section


def not_collected(reason: str) -> dict[str, Any]:
    return {"status": "not_collected", "reason": reason}


def section_failed(exc: BaseException) -> dict[str, Any]:
    """失敗した節。文は型の名前だけ。一時的な DB の失敗（``is_transient``）なら ``transient`` を付ける。

    一時的かどうかは、ここ（値を捨てる前）で見分けて節に載せ、``collect_first_stage`` の判断まで運ぶ。
    """
    section: dict[str, Any] = {"status": "failed", "reason": f"集める処理が失敗しました（{type(exc).__name__}）。"}
    if is_transient(exc):
        section["transient"] = True
    return section


def has_material(evidence: Any) -> bool:
    """``collected`` の節が 1 つでもあるか（材料の有無は ``capture_status`` ではなく、これで見る）。"""
    return isinstance(evidence, dict) and any(
        isinstance(evidence.get(name), dict) and evidence[name].get("status") == "collected" for name in SECTIONS
    )


NO_VCENTER = "通知の対象から vCenter が分からないため、集めていません（何も無かったという意味ではありません）。"
NO_ENTITY = "通知の対象を 1 つの対象に決められないため、集めていません（何も無かったという意味ではありません）。"
VCENTER_GONE = "vCenter が見つかりません（削除されたため、集めていません）。"
NOT_PATTERN = "障害パターンのルールのときだけ集めます。"
NO_RECORD_KEY = "通知の鍵から検知の記録の鍵を決められないため、集めていません。"
NOT_STORAGE = "対象がホストかデータストアのときだけ集めます。"
NO_ENTITY_TYPE = "対象の種類が分からないため（在庫に無いなど）、集めていません。"
STATES_UNREADABLE = "対象の状態を読めなかったため、対象の種類が分からず、集めていません。"
NOT_HOST = "対象がホストのときだけ集めます。"
NO_RECORDING_STATE = "vCenter の記録の状態が見つかりませんでした（記録が始まっていない可能性があります）。"
RECORD_LAG_NOTE = "記録のジョブは 5 分ごとのため、今の 1 回分はまだ記録されていないことがあります。"
STATE_CHANGES_ORDER = "newest_first"
TOO_LARGE = "材料の大きさの上限（8 MiB）のため、入れていません。"


@dataclass(frozen=True)
class _Work:
    """1 件の行を集めるのに要る値（読み取りのセッションで読み、セッションの外へ持ち出す）。"""

    capture_id: uuid.UUID
    rule_id: int
    fired_at: datetime
    due_at: datetime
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
    return collected(
        {"vcenter": _dump(vcenters[0]), "items": [_dump(item) for item in items]}, as_of=now.isoformat(),
    )


async def _entity_states(session: AsyncSession, settings: Settings, work: _Work, now: datetime) -> dict[str, Any]:
    subject = work.subject
    if subject.vcenter_id is None or subject.entity_moid is None:
        return not_collected(NO_ENTITY)
    result = await get_entity_states(session, settings, vcenter_id=subject.vcenter_id, moid=subject.entity_moid)
    return not_collected(VCENTER_GONE) if result is None else collected(_dump(result), as_of=now.isoformat())


async def _state_changes(session: AsyncSession, settings: Settings, work: _Work, now: datetime) -> dict[str, Any]:
    """期間の始まりから集めた時刻までの変化。API の 1 ページ（新しい順の 200 件）までで、切れたら ``next_cursor``。"""
    subject = work.subject
    if subject.vcenter_id is None or subject.entity_moid is None:
        return not_collected(NO_ENTITY)
    result = await get_entity_state_changes(
        session, settings, vcenter_id=subject.vcenter_id, moid=subject.entity_moid,
        from_time=work.from_time, to_time=max(now, work.to_time), cursor=None,
    )
    if result is None:
        return not_collected(VCENTER_GONE)
    return collected({**_dump(result), "order": STATE_CHANGES_ORDER, "truncated": result.next_cursor is not None})


async def _storage(
    session: AsyncSession, settings: Settings, work: _Work, now: datetime, entity_type: str | None,
) -> dict[str, Any]:
    subject = work.subject
    if subject.vcenter_id is None or subject.entity_moid is None:
        return not_collected(NO_ENTITY)
    if entity_type is None:
        return not_collected(NO_ENTITY_TYPE)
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


async def _impact(session: AsyncSession, settings: Settings, work: _Work) -> dict[str, Any]:
    """影響範囲（5.5 と同じ関数）。対象の時点は発火の時刻。LUN のグループは入れない。"""
    subject = work.subject
    if subject.vcenter_id is None:
        return not_collected(NO_VCENTER)
    if subject.entity_moid is None:
        return not_collected(NO_ENTITY)
    impact = await get_inventory_impact(
        session, settings, vcenter_id=subject.vcenter_id, moid=subject.entity_moid,
        at=work.fired_at, from_time=work.from_time, to_time=work.to_time,
    )
    if impact is None:
        return not_collected(VCENTER_GONE)
    impact.luns = None
    return collected(_dump(impact))


async def _top_vms(session: AsyncSession, work: _Work) -> dict[str, Any]:
    subject = work.subject
    if subject.vcenter_id is None:
        return not_collected(NO_VCENTER)
    if subject.entity_moid is None:
        return not_collected(NO_ENTITY)
    vms = await get_top_vms(
        session, vcenter_id=subject.vcenter_id, host_moid=subject.entity_moid,
        from_time=work.from_time, to_time=work.to_time,
    )
    if vms is None:
        return not_collected(VCENTER_GONE)
    return collected(_dump(vms)) if vms.is_host else not_collected(NOT_HOST)


async def _alarm_intervals(session: AsyncSession, settings: Settings, work: _Work) -> dict[str, Any]:
    """期間に重なるアラームの区間。vCenter が分からないときは集めない（全 vCenter の区間を、この発火の材料と
    して残さない）。対象が決まっていればその対象だけ、決まっていなければその vCenter の区間。"""
    subject = work.subject
    if subject.vcenter_id is None:
        return not_collected(NO_VCENTER)
    intervals = await read_alarm_intervals(
        session, settings, vcenter_id=subject.vcenter_id, entity_moid=subject.entity_moid,
        from_time=work.from_time, to_time=work.to_time,
    )
    if not intervals.observations:
        return not_collected(VCENTER_GONE)
    return collected(_dump(intervals))


async def _detection_records(
    session: AsyncSession, settings: Settings, work: _Work, now: datetime, rule_type: str | None,
) -> dict[str, Any]:
    """障害パターンのルールのとき、同じ鍵の検知の記録（発火の時刻までに始まったもの）と記録の状態（3.5）。

    デバイスが主語のパターンの記録はデバイスの ID も鍵に持つが、通知の鍵には無いので、デバイスを問わずに引く。
    """
    if rule_type != "event_pattern":
        return not_collected(NOT_PATTERN)
    key = work.subject.record_key
    if key is None:
        return not_collected(NO_RECORD_KEY)
    # 記録の始まりは、このパターンのもの（後から足した・条件を変えた・上限で省いたパターンは vCenter より遅い）。
    known = (await read_pattern_catalog(session)).known
    state = (await pattern_recording_states(
        session, {key.vcenter_id}, {key.pattern_id: known.get(key.pattern_id)}, settings=settings, now=now,
    )).get((key.vcenter_id, key.pattern_id))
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
        "recording": {"recording": None, "reason": NO_RECORDING_STATE} if state is None else {
            "recording": state.recording,
            "recorded_since": None if state.recorded_since is None else state.recorded_since.isoformat(),
            "reason": state.reason,
        },
        "note": RECORD_LAG_NOTE,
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
            "Alert evidence section failed capture_id=%s section=%s error=%s", capture_id, name, error_names(exc),
        )
        return section_failed(exc)


def evidence_size(payload: dict[str, Any]) -> int:
    """手動の保存（``_json_utf8_size``）と同じ測り方。"""
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def fit_evidence(payload: dict[str, Any], limit: int) -> dict[str, Any] | None:
    """上限を超えたら ``DROP_ORDER`` の順に節を外し、外した名前を ``omitted`` に書く（計画書 4.2）。

    前に外した名前は残す。全部外しても超えるなら None（保存しない）。
    """
    fitted = dict(payload)
    omitted: list[str] = list(payload.get("omitted") or [])
    for name in DROP_ORDER:
        if evidence_size({**fitted, "omitted": omitted}) <= limit:
            break
        if fitted.get(name, {}).get("status") == "collected":
            fitted[name] = not_collected(TOO_LARGE)
            omitted.append(name)
    fitted["omitted"] = omitted
    return fitted if evidence_size(fitted) <= limit else None


class AllSectionsFailed(Exception):
    """集めた節が 1 つも無く、失敗した節がある（行の失敗として数え、``pending`` のまま次の回に回す）。"""


class TransientSections(TransientDatabaseError):
    """節の読み取りが一時的な DB の失敗に当たった。この回は保存せず、数えずに次の回に回す。"""


async def collect_first_stage(
    settings: Settings, work: _Work, *, now: datetime, rule_type: str | None,
) -> dict[str, Any]:
    """今の値しか残らないもの（実行中のタスク・対象の状態）と、影響範囲・区間・検知の記録を集める。

    ``now`` はこの行を集めた時刻（``captured_at``）。``capture_due_at`` を過ぎて集めたときは ``late`` に遅れを書く。
    """

    async def section(name: str, body: Section) -> dict[str, Any]:
        return await _run_section(settings, work.capture_id, name, body)

    states = await section("entity_states", lambda s: _entity_states(s, settings, work, now))
    entity_type = (states.get("data") or {}).get("target", {}).get("entity_type")
    if states["status"] == "collected":
        storage = await section("storage", lambda s: _storage(s, settings, work, now, entity_type))
    elif states["status"] == "not_collected":
        storage = states
    else:
        storage = not_collected(STATES_UNREADABLE)
    late = now > work.due_at
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "fired_at": work.fired_at.isoformat(),
        "captured_at": now.isoformat(),
        "late": {"delay_seconds": int((now - work.fired_at).total_seconds())} if late else None,
        "running_tasks": await section("running_tasks", lambda s: _running_tasks(s, settings, work, now)),
        "entity_states": states,
        "state_changes": await section("state_changes", lambda s: _state_changes(s, settings, work, now)),
        "storage": storage,
        "impact": await section("impact", lambda s: _impact(s, settings, work)),
        "top_vms": await section("top_vms", lambda s: _top_vms(s, work)),
        "alarm_intervals": await section("alarm_intervals", lambda s: _alarm_intervals(s, settings, work)),
        "detection_records": await section(
            "detection_records", lambda s: _detection_records(s, settings, work, now, rule_type),
        ),
    }
    statuses = {payload[name]["status"] for name in SECTIONS}
    transient = any(payload[name].get("transient") for name in SECTIONS)
    # 一時的な失敗の節が 1 つでもあれば、取り直す機会を捨てない（保存せず、数えずに次の回へ）。ただし
    # capture_due_at を過ぎてもロックが続くなら、集められた節だけで進める（2 段目を止めないため）。集めた節が
    # 1 つも無いうちは進めず、期限（deadline_at）まで取り直す。
    if transient and ("collected" not in statuses or now < work.due_at):
        raise TransientSections()
    if "collected" not in statuses and "failed" in statuses:
        raise AllSectionsFailed()
    return payload


async def _read_work(settings: Settings, capture_id: uuid.UUID) -> tuple[_Work, str | None] | None:
    async with session_scope(settings=settings) as session:
        row = (await session.execute(
            # 種類は行に写した値を読む（ルールの表は引かない。消したルールの ID を、SQLite では別の種類の新しい
            # ルールが使い回すことがあるため）。移行の前に消えたルールの行は None（種類で決まる節は集めない）。
            select(AlertEvidenceCapture, IncidentTimelineManualSnapshot, AlertEvidenceCapture.rule_type)
            .join(IncidentTimelineManualSnapshot, IncidentTimelineManualSnapshot.id == AlertEvidenceCapture.snapshot_id)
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
            due_at=as_utc(capture.capture_due_at), from_time=as_utc(snapshot.from_time),
            to_time=as_utc(snapshot.to_time), subject=subject,
        )
        return work, rule_type


async def _save_first_stage(
    settings: Settings, capture_id: uuid.UUID, payload: dict[str, Any] | None, now: datetime,
) -> int:
    """``pending`` のままの行だけを ``partial`` にする。戻り値は書いた行の数（先に閉じられていれば 0）。

    ``payload`` が None（全部外しても大きさの上限を超えた）なら材料は保存せず、``too_large_marker`` の印を残す。
    """
    values: dict[str, Any] = {
        "capture_status": "partial", "updated_at": now, "capture_error": None,
        "evidence_payload": too_large_marker() if payload is None else payload,
    }
    async with session_scope(settings=settings) as session:
        result = await _write(session.execute(
            update(AlertEvidenceCapture)
            .where(AlertEvidenceCapture.id == capture_id, AlertEvidenceCapture.capture_status == "pending")
            .values(**values)
        ))
        return int(getattr(result, "rowcount", 0) or 0)


async def _count_failure(
    settings: Settings, capture_id: uuid.UUID, exc: BaseException, now: datetime, *,
    status: str = "pending", material: bool = False,
) -> None:
    """行の失敗を数える（SQL の ``capture_attempts + 1``）。3 回で ``failed``。``status`` でない行には触らない。

    2 段目（``partial``）の 3 回目は、材料の有無（``material``）で文を分け、材料の無い行は ``evidence_payload`` を
    SQL の NULL にする（期限切れと同じ。上限に数えない）。
    """
    capture = AlertEvidenceCapture
    attempts = capture.capture_attempts + 1
    last = attempts >= MAX_ATTEMPTS
    stage = 1 if status == "pending" else 2
    attempt = _attempt_error(exc, stage=stage)
    values: dict[str, Any] = {
        "capture_attempts": attempts, "updated_at": now,
        "capture_status": case((last, "failed"), else_=status),
        # 3 回目（failed）の文は、材料の有無の文にそろえる（1 段目の行には材料が無い）。
        "capture_error": case((last, failure_text(f"失敗: {attempt}", material)), else_=attempt),
    }
    if stage == 2 and not material:
        values["evidence_payload"] = case((last, null()), else_=capture.evidence_payload)
    async with session_scope(settings=settings) as session:
        await _write(session.execute(
            update(capture).where(capture.id == capture_id, capture.capture_status == status).values(**values)
        ))


async def _first_stage_one(settings: Settings, capture_id: uuid.UUID, rule_id: int, now: datetime) -> str:
    """1 件を集めて ``partial`` にする。戻り値は ``done``（書いた）・``gone``（先に閉じられた）・``failed``。

    行の失敗は回数を増やす（3 回で ``failed``）。一時的な DB の失敗（ロック）は数えない。
    """
    try:
        read = await _read_work(settings, capture_id)
        if read is None:
            return "gone"
        work, rule_type = read
        payload = await collect_first_stage(settings, work, now=now, rule_type=rule_type)
        saved = await _save_first_stage(settings, capture_id, fit_evidence(payload, EVIDENCE_MAX_BYTES), now)
        return "done" if saved == 1 else "gone"
    except Exception as exc:
        logger.error(
            "Alert evidence first stage failed capture_id=%s rule_id=%s error=%s",
            capture_id, rule_id, error_names(exc),
        )
        if is_transient(exc):
            return "failed"
        try:
            await _count_failure(settings, capture_id, exc, now)
        except Exception as count_exc:
            logger.error(
                "Alert evidence failure count failed capture_id=%s error=%s", capture_id, error_names(count_exc),
            )
        return "failed"


# ---- 2 段目 -------------------------------------------------------------------------------------


class _Busy(Exception):
    """集計の枠が空いていない（503）。回数を増やさず次の回に回す。"""


class _Permanent(Exception):
    """決まって失敗する（行数の上限・大きさ・条件）。すぐ ``failed`` にする。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _TimelineWork:
    capture_id: uuid.UUID
    snapshot_id: uuid.UUID
    fired_at: datetime
    due_at: datetime
    view: IncidentTimelineViewRequest
    build_request: dict[str, Any]
    material: bool


def second_stage_margin(settings: Settings) -> timedelta:
    """2 段目を ``capture_due_at`` からさらに待つ幅（取り込みの遅れの分。期間の終わりは延ばさない）。"""
    return timedelta(seconds=settings.alert_evidence_second_stage_margin_seconds)


def _whole_seconds(value: datetime) -> datetime:
    return as_utc(value).replace(microsecond=0)


def _with_window(
    view: IncidentTimelineViewRequest, *, from_time: datetime, to_time: datetime,
) -> IncidentTimelineViewRequest:
    """期間を差し替えて検証し直す（90 日の上限などに当たれば ``ValidationError``）。

    期間は秒に切り捨てる。発火の時刻に秒未満が付いていても、スナップショットの 4 つの欄・求めた期間・結果の
    期間を一致させ、狭めたかどうか（求めた期間とスナップショットの期間の食い違い）を秒未満で誤らないため。
    """
    raw = view.model_dump(mode="json", by_alias=True)
    return IncidentTimelineViewRequest.model_validate(
        {**raw, "from": _whole_seconds(from_time).isoformat(), "to": _whole_seconds(to_time).isoformat()}
    )


def requested_view(view: IncidentTimelineViewRequest, due_at: datetime) -> IncidentTimelineViewRequest:
    """終わりを ``max(元の to, capture_due_at)`` にする（期間を縮めない。4.3 の 3）。"""
    return _with_window(view, from_time=view.from_time, to_time=max(as_utc(view.to_time), due_at))


def narrowed_view(view: IncidentTimelineViewRequest, fired_at: datetime) -> IncidentTimelineViewRequest:
    """行数の上限のとき、始まりを発火の 30 分前に寄せる（終わりは変えない）。"""
    return _with_window(view, from_time=max(as_utc(view.from_time), fired_at - NARROW_BEFORE), to_time=view.to_time)


async def _read_second(settings: Settings, capture_id: uuid.UUID) -> _TimelineWork | None:
    async with session_scope(settings=settings) as session:
        row = (await session.execute(
            select(AlertEvidenceCapture, IncidentTimelineManualSnapshot)
            .join(IncidentTimelineManualSnapshot, IncidentTimelineManualSnapshot.id == AlertEvidenceCapture.snapshot_id)
            .where(AlertEvidenceCapture.id == capture_id, AlertEvidenceCapture.capture_status == "partial")
        )).one_or_none()
        if row is None:
            return None
        capture, snapshot = row
        material = has_material(capture.evidence_payload)
        try:
            view = IncidentTimelineViewRequest.model_validate(snapshot.view_request_payload or {
                "from": as_utc(snapshot.from_time), "to": as_utc(snapshot.to_time),
            })
        except ValidationError:
            raise _Permanent(TIMELINE_INVALID) from None
        return _TimelineWork(
            capture_id=capture.id, snapshot_id=snapshot.id, fired_at=as_utc(capture.fired_at),
            due_at=as_utc(capture.capture_due_at), view=view, build_request=dict(snapshot.build_request_payload or {}),
            material=material,
        )


async def _build_timeline(settings: Settings, view: IncidentTimelineViewRequest) -> dict[str, object]:
    """手動の保存（``post_manual_snapshot``）と同じ集計・切り詰め・大きさの判定で、保存する形を返す。"""
    async with session_scope(settings=settings) as session:
        try:
            result = await build_incident_timeline_view(session, view, owner_key=OWNER_KEY, collect_context=True)
        except HTTPException as exc:
            if exc.status_code == 503:
                raise _Busy() from None
            if exc.status_code == 422:
                raise
            raise _Permanent(TIMELINE_INVALID) from None
    measured: list[tuple[IncidentTimelineViewResponse, dict[str, object]]] = []

    def fits(candidate: IncidentTimelineViewResponse) -> bool:
        payload = storage_payload(candidate)
        if json_utf8_size(payload) > MAX_SNAPSHOT_RESULT_BYTES:
            return False
        measured[:] = [(candidate, payload)]
        return True

    fitted = fit_timeline_context(result, fits)
    if fitted is None:
        raise _Permanent(TIMELINE_TOO_LARGE)
    return measured[0][1] if measured and measured[0][0] is fitted else storage_payload(fitted)


@dataclass(frozen=True)
class CollectedTimeline:
    requested: IncidentTimelineViewRequest
    collected: IncidentTimelineViewRequest
    result: dict[str, object]


async def collect_timeline(settings: Settings, work: _TimelineWork) -> CollectedTimeline:
    """タイムラインを集める。行数の上限（422）なら 1 段だけ狭めて集め直し、それでも超えたら失敗にする。"""
    try:
        requested = requested_view(work.view, work.due_at)
    except ValidationError:
        raise _Permanent(TIMELINE_INVALID) from None
    try:
        return CollectedTimeline(requested, requested, await _build_timeline(settings, requested))
    except HTTPException:
        pass  # 422（行数の上限）。下で 1 段だけ狭める。
    try:
        narrowed = narrowed_view(requested, work.fired_at)
    except ValidationError:
        raise _Permanent(ROW_LIMIT_FAILED) from None
    if narrowed.from_time == requested.from_time:
        raise _Permanent(ROW_LIMIT_FAILED)
    try:
        return CollectedTimeline(requested, narrowed, await _build_timeline(settings, narrowed))
    except HTTPException:
        raise _Permanent(ROW_LIMIT_FAILED) from None


async def _save_second_stage(
    settings: Settings, work: _TimelineWork, timeline: CollectedTimeline, now: datetime,
) -> bool:
    """材料の行を ``partial`` から ``complete`` にし、同じトランザクションでスナップショットに結果を書く。

    スナップショットの期間・``view_request_payload``・``build_request_payload`` は、実際に集めた期間にそろえる
    （狭めたときに、画面と報告書が「求めた期間の全部を見た」と読まないように）。求めた期間は材料の行に残す。
    ``evidence_payload`` には触らない。
    """
    view, requested = timeline.collected, timeline.requested
    dumped = view.model_dump(mode="json", by_alias=True)
    window = {"from": dumped["from"], "to": dumped["to"]}
    async with session_scope(settings=settings) as session:
        moved = await _write(session.execute(
            update(AlertEvidenceCapture)
            .where(AlertEvidenceCapture.id == work.capture_id, AlertEvidenceCapture.capture_status == "partial")
            .values(
                capture_status="complete", capture_error=None, updated_at=now,
                requested_from=as_utc(requested.from_time), requested_to=as_utc(requested.to_time),
            )
        ))
        if int(getattr(moved, "rowcount", 0) or 0) != 1:
            return False  # 期限切れなどで先に閉じられた。スナップショットには触らない。
        await _write(session.execute(
            update(IncidentTimelineManualSnapshot)
            .where(IncidentTimelineManualSnapshot.id == work.snapshot_id)
            .values(
                from_time=as_utc(view.from_time), to_time=as_utc(view.to_time), result_payload=timeline.result,
                view_request_payload=dumped,
                build_request_payload={**work.build_request, **window},
            )
        ))
        return True


async def _fail_second_stage(
    settings: Settings, capture_id: uuid.UUID, reason: str, material: bool, now: datetime,
) -> None:
    """すぐ ``failed`` にする。文は材料の有無で分け、材料の無い行は ``evidence_payload`` を消す（上限に数えない）。"""
    values: dict[str, Any] = {
        "capture_status": "failed", "capture_error": failure_text(reason, material), "updated_at": now,
    }
    if not material:
        values["evidence_payload"] = null()
    async with session_scope(settings=settings) as session:
        await _write(session.execute(
            update(AlertEvidenceCapture)
            .where(AlertEvidenceCapture.id == capture_id, AlertEvidenceCapture.capture_status == "partial")
            .values(**values)
        ))


async def _material_of(settings: Settings, capture_id: uuid.UUID) -> bool:
    async with session_scope(settings=settings) as session:
        evidence = await session.scalar(
            select(AlertEvidenceCapture.evidence_payload).where(AlertEvidenceCapture.id == capture_id)
        )
    return has_material(evidence)


async def _second_stage_one(settings: Settings, capture_id: uuid.UUID, rule_id: int, now: datetime) -> str:
    """1 件のタイムラインを集める。戻り値は ``complete``・``failed``・``busy``・``retry``・``gone``。

    503 と一時的な DB の失敗は回数を増やさない。行数の上限（狭めても超える）・大きさ・条件は、すぐ ``failed``。
    そのほかの例外は回数を増やし、3 回で ``failed``。取り消しはそのまま伝える。
    """
    work: _TimelineWork | None = None
    try:
        work = await _read_second(settings, capture_id)
        if work is None:
            return "gone"
        timeline = await collect_timeline(settings, work)
        return "complete" if await _save_second_stage(settings, work, timeline, now) else "gone"
    except _Busy:
        return "busy"
    except _Permanent as exc:
        logger.warning("Alert evidence timeline failed capture_id=%s rule_id=%s", capture_id, rule_id)
        try:
            material = work.material if work is not None else await _material_of(settings, capture_id)
            await _fail_second_stage(settings, capture_id, exc.reason, material, now)
        except Exception as fail_exc:
            logger.error(
                "Alert evidence failure save failed capture_id=%s error=%s", capture_id, error_names(fail_exc),
            )
        return "failed"
    except Exception as exc:
        logger.error(
            "Alert evidence second stage failed capture_id=%s rule_id=%s error=%s",
            capture_id, rule_id, error_names(exc),
        )
        if is_transient(exc):
            return "retry"
        try:
            material = work.material if work is not None else await _material_of(settings, capture_id)
            await _count_failure(settings, capture_id, exc, now, status="partial", material=material)
        except Exception as count_exc:
            logger.error(
                "Alert evidence failure count failed capture_id=%s error=%s", capture_id, error_names(count_exc),
            )
        return "retry"


# ---- 期限とジョブ ---------------------------------------------------------------------------------


async def expire_overdue_captures(session: AsyncSession, *, now: datetime) -> int:
    """期限（``deadline_at``）を過ぎた ``pending``・``partial`` を ``failed`` にする（4.3 の 4）。

    先に読み、当たる行があるときだけ書く（0 行でも UPDATE は SQLite の書き込みのロックを取るため）。理由の文は、
    集めた節が残るかで分ける。集めた節の無い材料（理由だけ）は消し、上限に数えない。
    """
    capture = AlertEvidenceCapture
    rows = (await session.execute(
        select(capture.id, capture.capture_status, capture.evidence_payload)
        .where(capture.capture_status.in_(("pending", "partial")), capture.deadline_at <= now)
    )).all()
    count = 0
    for capture_id, status, evidence in rows:
        values: dict[str, Any] = {"capture_status": "failed", "updated_at": now}
        if has_material(evidence):
            values["capture_error"] = EXPIRED_PARTIAL
        else:
            values["capture_error"] = EXPIRED_EMPTY
            if evidence is not None:
                values["evidence_payload"] = null()
        result = await _write(session.execute(
            update(capture).where(capture.id == capture_id, capture.capture_status == status).values(**values)
        ))
        count += int(getattr(result, "rowcount", 0) or 0)
    return count


@dataclass(frozen=True)
class EvidenceRunSummary:
    expired: int
    first_stage: int
    failed: int
    second_stage: str | None = None  # 2 段目の 1 件の結果（``_second_stage_one`` の戻り値）。動かさなければ None。


async def capture_alert_evidence(
    settings: Settings,
    *,
    now: datetime | None = None,
    budget_seconds: float = RUN_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    wallclock: Callable[[], datetime] | None = None,
) -> EvidenceRunSummary:
    """1 回の実行。期限切れを先に閉じ、``pending`` を古い順に 5 件まで集める。

    時間の予算は行の前に確かめる（行の途中では止めない）。予算を超えたら残りは次の回へ。``captured_at`` は行ごとに
    ``wallclock`` で取る（``now`` を渡したときは既定でその値）。通知の評価・配信とは別のジョブで、配信のロックも
    取らない。取り消し（停止）はそのまま伝え、回数を増やさない。
    """
    given = now
    now = as_utc(given) if given is not None else utcnow()
    run_now = now
    wall = wallclock or ((lambda: run_now) if given is not None else utcnow)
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
        outcome = await _first_stage_one(settings, capture_id, rule_id, as_utc(wall()))
        done += outcome == "done"
        failed += outcome == "failed"
    second: str | None = None
    if clock() - started <= budget_seconds:
        # capture_due_at の直後は、後ろの幅のイベントと指標がまだ取り込まれていないことがある。取り込みの間隔の
        # 分だけ待ってから集める（期間の終わりは capture_due_at のまま）。
        ready = now - second_stage_margin(settings)
        async with session_scope(settings=settings) as session:
            due = (await session.execute(
                select(AlertEvidenceCapture.id, AlertEvidenceCapture.rule_id)
                .where(AlertEvidenceCapture.capture_status == "partial", AlertEvidenceCapture.capture_due_at <= ready)
                .order_by(AlertEvidenceCapture.capture_due_at, AlertEvidenceCapture.id)
                .limit(SECOND_STAGE_BATCH)
            )).all()
        for capture_id, rule_id in due:
            second = await _second_stage_one(settings, capture_id, rule_id, as_utc(wall()))
    return EvidenceRunSummary(expired=expired, first_stage=done, failed=failed, second_stage=second)
