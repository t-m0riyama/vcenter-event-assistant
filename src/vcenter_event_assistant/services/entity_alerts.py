"""1 つの対象の発火中のアラート（Issue #553 の詳細画面、``GET /api/entities/alerts``）。

- 行はタイムラインと同じ ``entity_alert_row_condition``（対象の列か、鍵の完全一致の ``IN`` とルールの種類の組）で引く。
- 行の数え方は概要の発火中のアラートとタブの印と同じ（``state = 'firing'`` かつ有効なルール）。``stale`` は出さない。
- ``enabled_rule_count`` は、対象の鍵を持ちうるルール（``metric_threshold``・``event_pattern``・対象ごとの
  ``event_score``・状態のアラートの ``entity_state``）の有効なものだけを数える。平常との比較（``baseline_unusual``）は
  vCenter と種別だけで発火し、対象を持たないので数えない。
- 並びは発火の新しい順、同じなら ``AlertState.id`` の順。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertRule, AlertState, VCenter
from vcenter_event_assistant.services.alerting.alert_eval_event_score_config import EVENT_SCORE_KEY_BY_ENTITY
from vcenter_event_assistant.services.alerting.entity_alert_keys import (
    EVENT_PATTERN_RULE_TYPE,
    METRIC_RULE_TYPE,
    entity_alert_row_condition,
)
from vcenter_event_assistant.services.dashboard_attention import FIRING_ALERT_CONDITIONS

# 1 つの対象のアラートを持ちうるルール。種別ごとの ``event_score`` は、有っても対象を確かめない。
_ENTITY_RULES = or_(
    AlertRule.rule_type.in_((METRIC_RULE_TYPE, EVENT_PATTERN_RULE_TYPE, "entity_state")),
    and_(AlertRule.rule_type == "event_score", AlertRule.config["key_by"].as_string() == EVENT_SCORE_KEY_BY_ENTITY),
)


@dataclass(frozen=True)
class EntityAlerts:
    enabled_rule_count: int
    rows: list[tuple[AlertState, AlertRule]]


async def read_entity_alerts(session: AsyncSession, vcenter_id: uuid.UUID, entity_moid: str) -> EntityAlerts | None:
    """対象の発火中のアラート。vCenter が登録されていなければ None。

    状態はルールと鍵の組で 1 行（``uq_alert_states_rule_id_context_key``）で、1 つの対象の鍵は metric の鍵 1 つと
    組み込みのパターンの数だけなので、行はルールの数 × 鍵の数で抑えられる。対象を列に持つ行は、ルールごとに
    その対象の条件（イベントの種別など）の数だけある。ページに分けずに全部返す。
    """
    if await session.get(VCenter, vcenter_id) is None:
        return None
    enabled = await session.scalar(
        select(func.count()).select_from(AlertRule).where(AlertRule.is_enabled.is_(True), _ENTITY_RULES)
    )
    rows = (
        await session.execute(
            select(AlertState, AlertRule)
            .join(AlertRule, AlertRule.id == AlertState.rule_id)
            .where(*FIRING_ALERT_CONDITIONS, entity_alert_row_condition(AlertState, vcenter_id, entity_moid))
            .order_by(AlertState.fired_at.desc(), AlertState.id)
        )
    ).tuples().all()
    return EntityAlerts(enabled_rule_count=int(enabled or 0), rows=list(rows))
