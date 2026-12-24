"""インシデントタイムラインスナップショットの永続化ヘルパー。"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.schemas.chat import IncidentTimelineBuildRequest
from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewRequest
from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertRule,
    AlertState,
    IncidentTimelineManualSnapshot,
)
from vcenter_event_assistant.services.alerting.alert_entity_resolution import metric_probe
from vcenter_event_assistant.services.alerting.alert_eval_common import parse_event_pattern_context_key
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

_CONTEXT_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slug_alert_context_key(context_key: str) -> str:
    """AlertState.context_key を trigger_id 用の snake_case 断片に正規化する。"""
    slug = _CONTEXT_SLUG_RE.sub("_", context_key.lower()).strip("_")
    return slug or "unknown"


def format_alert_rule_trigger_id(*, rule_id: int, context_key: str) -> str:
    """AlertRule 発火スナップショット用の trigger_id を生成する。"""
    trigger_id = f"alert_rule_{rule_id}_{slug_alert_context_key(context_key)}"
    if len(trigger_id) <= 128:
        return trigger_id
    suffix = hashlib.sha256(context_key.encode("utf-8")).hexdigest()[:16]
    return f"{trigger_id[:111]}_{suffix}"


def build_alert_rule_snapshot_build_request(
    *,
    fired_at: datetime,
    to_time: datetime,
    lookback_hours: int,
) -> IncidentTimelineBuildRequest:
    """自動スナップショットに保存する条件（``build_request_payload``）を組み立てる。期間は firing の前 ``lookback_hours`` 時間から ``to_time`` まで。"""
    return IncidentTimelineBuildRequest(
        from_time=fired_at - timedelta(hours=lookback_hours),
        to_time=to_time,
        include_period_metrics_cpu=True,
        include_period_metrics_memory=True,
        top_notable_min_score=1,
    )


async def persist_alert_rule_firing_snapshot(
    *,
    session: AsyncSession,
    rule: AlertRule,
    state: AlertState,
    details: str,
    to_time: datetime,
    lookback_hours: int,
    evidence_target: AlertEvidenceTarget | None = None,
    resource_label: str | None = None,
) -> IncidentTimelineManualSnapshot | None:
    """AlertRule の firing 時に auto スナップショットを 1 件保存し、作った行を返す（重複・firing でないときは None）。

    ``evidence_target`` は発火時の材料を集めるルール（Issue #577）のときだけ渡す。そのときは、通知の対象で絞った
    ``view_request_payload`` も保存し、``build_request_payload`` の ``vcenter_id`` も合わせる。渡さないときの行は
    今までと同じ（``view_request_payload`` は保存しない）。

    対象を列に持つ通知（``state.vcenter_id`` か ``state.condition`` がある。Issue #576）では、鍵に UUID が入るので、メモは「表記 / 条件」に
    し、根拠に ``target_label``・``condition`` を足す。``resource_label`` は通知に出した表記で、そのときだけ使う
    （障害パターンの共通の対象の鍵も表記を持つが、メモと根拠は鍵のまま変えない）。
    """
    if state.state != "firing":
        return None

    fired_at = state.fired_at
    if fired_at.tzinfo is None:
        fired_at = fired_at.replace(tzinfo=timezone.utc)

    build_body = build_alert_rule_snapshot_build_request(
        fired_at=fired_at,
        to_time=to_time,
        lookback_hours=lookback_hours,
    )
    view_request_payload: dict[str, Any] | None = None
    if evidence_target is not None:
        try:
            view_request_payload = IncidentTimelineViewRequest(
                from_time=build_body.from_time,
                to_time=build_body.to_time,
                vcenter_id=evidence_target.vcenter_id,
                entity_moid=evidence_target.entity_moid,
                anchor_time=fired_at.astimezone(timezone.utc),
            ).model_dump(mode="json", by_alias=True)
        except Exception as exc:
            # 材料の条件を作れないときは、材料を集めない今までのスナップショットにする（材料の失敗は
            # スナップショットと通知を止めない）。値は書かず、例外の型だけ残す。
            logger.error(
                "Alert evidence view request failed rule_id=%s error=%s", rule.id, type(exc).__name__,
            )
        else:
            build_body.vcenter_id = evidence_target.vcenter_id
    trigger_id = format_alert_rule_trigger_id(rule_id=rule.id, context_key=state.context_key)
    normalized_timestamp = fired_at.astimezone(timezone.utc)

    model = IncidentTimelineManualSnapshot
    exists = await session.execute(
        select(model.id).where(
            and_(
                model.snapshot_kind == "auto",
                model.timestamp_utc == normalized_timestamp,
                model.trigger_id == trigger_id,
                or_(
                    and_(model.from_time == build_body.from_time, model.to_time == build_body.to_time),
                    # 材料の行のある行は、2 段目（PR E1b）で期間を延ばす・狭めるので、期間では比べない。
                    # 同じ発火（時刻と trigger_id）で保存し直しても 1 件のままにする。
                    model.id.in_(select(AlertEvidenceCapture.snapshot_id)),
                ),
            )
        ).limit(1)
    )
    if exists.scalar_one_or_none() is not None:
        return None

    target: dict[str, str] = {}
    if state.vcenter_id is not None or state.condition:
        label = resource_label or state.entity_name or state.entity_moid
        target = {
            name: value for name, value in (("target_label", label), ("condition", state.condition)) if value
        }
    snapshot = IncidentTimelineManualSnapshot(
        from_time=build_body.from_time,
        to_time=build_body.to_time,
        timestamp_utc=normalized_timestamp,
        operator_note=f"自動スナップショット: {rule.name} ({' / '.join(target.values()) or state.context_key})",
        build_request_payload=build_body.model_dump(mode="json", by_alias=True, exclude_none=True),
        snapshot_kind="auto",
        trigger_id=trigger_id,
        trigger_evidence={
            "trigger_type": "alert_rule",
            "rule_id": rule.id,
            "rule_name": rule.name,
            "context_key": state.context_key,
            "state": state.state,
            "fired_at_utc": normalized_timestamp.isoformat().replace("+00:00", "Z"),
            "details": details,
            **target,
        },
    )
    if view_request_payload is not None:
        # None を代入すると JSON の null が入るので、作れたときだけ設定する（モデルの注記）。
        snapshot.view_request_payload = view_request_payload
    session.add(snapshot)
    return snapshot


# ---- 発火時の材料（Issue #577。計画書 4.3〜4.6） -------------------------------------------------

#: 上限に数える状態。``failed`` は材料か結果が残るときだけ数える（4.5）。
EVIDENCE_COUNTED_STATUSES = ("pending", "partial", "complete")
_ENTITY_MOID_MAX = 256  # ``IncidentTimelineViewRequest.entity_moid`` の上限


@dataclass(frozen=True)
class AlertEvidenceTarget:
    """材料のタイムラインを絞る対象（4.6）。どちらも None なら絞らない。"""

    vcenter_id: uuid.UUID | None
    entity_moid: str | None


def alert_evidence_target(
    *, rule_type: str, context_key: str, rule_config: Any, fired_at: datetime,
    vcenter_id: uuid.UUID | None = None, entity_moid: str | None = None,
) -> AlertEvidenceTarget:
    """通知の対象から、材料のタイムラインを絞る条件を作る。DB は読まない。

    - 対象を列に持つ通知（``vcenter_id`` を渡したとき。Issue #576）: その vCenter と moid。moid が無ければ vCenter だけ。
      鍵は分解しない。
    - ``metric_threshold``: 指標の対象（vCenter と moid）。通知履歴の「タイムラインで見る」と同じ。
    - ``event_pattern``: vCenter だけで絞り、moid では絞らない（ホストの鍵も、まとまりの鍵も）。moid で絞ると
      検知に使ったイベント（HA のフェイルオーバーのクラスタのイベントなど）が一覧から消える。通知履歴の
      「タイムラインで見る」も同じ理由で moid を渡さない（``AlertHistoryPanel.tsx``）。計画書 4.6 を改めた。
    - そのほかの種類と、鍵を読めない行: 絞らない。
    """
    if vcenter_id is not None:
        return AlertEvidenceTarget(vcenter_id, entity_moid or None)
    if rule_type == "metric_threshold":
        probe = metric_probe(context_key, rule_config, fired_at)
        if probe is not None:
            moid = probe[1]
            return AlertEvidenceTarget(probe[0], moid if len(moid) <= _ENTITY_MOID_MAX else None)
    elif rule_type == "event_pattern":
        parsed = parse_event_pattern_context_key(context_key)
        if parsed is not None:
            return AlertEvidenceTarget(parsed[0], None)
    return AlertEvidenceTarget(None, None)


def alert_rule_captures_evidence(rule_config: Any) -> bool:
    """ルールの ``config.capture_evidence`` が真（True そのもの）のときだけ材料を集める。既定はオフ（8.1 の (b)）。"""
    return isinstance(rule_config, dict) and rule_config.get("capture_evidence") is True


async def count_alert_evidence_captures(
    session: AsyncSession,
    *,
    since: datetime,
    rule_id: int | None = None,
    context_key: str | None = None,
    rule_created_at: datetime | None = None,
) -> int:
    """``since`` 以後に作った材料の行のうち、上限に数えるものの数（4.5）。

    数えるのは ``pending``・``partial``・``complete`` と、``evidence_payload`` かスナップショットの
    ``result_payload`` が残る ``failed``。``skipped`` と、材料も結果も空の ``failed`` は数えない。
    ``rule_id`` と ``context_key`` を渡すと、そのルールと鍵だけを数える。``rule_created_at`` も渡すと、その時刻に
    作ったルールの行だけを数える（SQLite で ID を使い回した、消したルールの行を数えない）。
    """
    capture = AlertEvidenceCapture
    snapshot = IncidentTimelineManualSnapshot
    stmt = (
        select(func.count())
        .select_from(capture)
        .join(snapshot, snapshot.id == capture.snapshot_id)
        .where(
            capture.created_at >= since,
            or_(
                capture.capture_status.in_(EVIDENCE_COUNTED_STATUSES),
                and_(
                    capture.capture_status == "failed",
                    or_(capture.evidence_payload.is_not(None), snapshot.result_payload.is_not(None)),
                ),
            ),
        )
    )
    if rule_id is not None:
        stmt = stmt.where(capture.rule_id == rule_id, capture.context_key == context_key)
        if rule_created_at is not None:
            stmt = stmt.where(capture.rule_created_at == rule_created_at)
    return int(await session.scalar(stmt) or 0)


async def add_alert_evidence_capture(
    session: AsyncSession,
    *,
    snapshot: IncidentTimelineManualSnapshot,
    rule_id: int,
    context_key: str,
    fired_at: datetime,
    alert_history_id: int | None,
    settings: Settings,
    now: datetime,
    rule_type: str | None = None,
    rule_created_at: datetime | None = None,
) -> AlertEvidenceCapture:
    """発火時の材料の空の行を作る（4.3 の流れの 1）。上限（4.5）を超えていれば ``skipped`` で作る。

    ここでは集計しない。材料は ``pending`` の行を別のジョブ（PR E1）が集める。``snapshot`` は flush 済みであること。
    ``rule_type``・``rule_created_at`` は、行を作った時点のルールの種類と作成の時刻（行に写す）。
    """
    fired = fired_at if fired_at.tzinfo is not None else fired_at.replace(tzinfo=timezone.utc)
    since = now - timedelta(hours=24)
    per_key = settings.alert_evidence_max_per_key_per_day
    overall = settings.alert_evidence_max_per_day
    reason: str | None = None
    if await count_alert_evidence_captures(
        session, since=since, rule_id=rule_id, context_key=context_key, rule_created_at=rule_created_at,
    ) >= per_key:
        reason = f"上限: 同じルールと対象の材料は 24 時間に {per_key} 件まで"
    elif await count_alert_evidence_captures(session, since=since) >= overall:
        reason = f"上限: 材料は全体で 24 時間に {overall} 件まで"
    row = AlertEvidenceCapture(
        snapshot_id=snapshot.id,
        alert_history_id=alert_history_id,
        rule_id=rule_id,
        context_key=context_key,
        capture_status="pending" if reason is None else "skipped",
        fired_at=fired,
        capture_due_at=fired + timedelta(minutes=settings.alert_evidence_after_minutes),
        deadline_at=fired + timedelta(hours=settings.alert_evidence_deadline_hours),
        capture_attempts=0,
        capture_error=reason,
        rule_type=rule_type,
        rule_created_at=rule_created_at,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    return row
