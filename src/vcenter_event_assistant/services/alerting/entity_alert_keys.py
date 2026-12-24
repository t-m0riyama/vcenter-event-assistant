"""1 つの対象（vCenter と moid）に紐付くアラートの鍵（Issue #553）。

タイムラインの対象の絞り込みと、詳細画面の発火中のアラート（``GET /api/entities/alerts``）が同じ規則で引く。

- 鍵は前置きの検索ではなく、完全一致の ``IN`` で引く。moid はコロンを含み得る（``parse_event_pattern_context_key``）ので、
  前置き ``{vc}:x:`` で引くと、別の対象 ``x:y`` の鍵に一致してしまう。
- 鍵とルールの種類を組にして条件に入れる。metric の鍵と event_pattern の鍵を取り違えない。
- 対象を列に持つ行（Issue #576。``vcenter_id`` が NULL でない）は、種類によらず列の完全一致で引き、鍵では引かない。
- 鍵がイベントの種別だけの ``event_score`` は vCenter も対象も持たないので含めない。vCenter の無い旧形式の metric の鍵も含めない。
- event_pattern は、ホストの鍵に加えて、その moid をクラスタとする共通の鍵（Issue #573 の ``grouping: "shared"``）も引く。
  moid が共通の対象の印（``@``）で始まるときは、event_pattern の鍵を作らない。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ColumnElement, and_, or_

from vcenter_event_assistant.db.models import AlertHistory, AlertRule, AlertState
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    EventPatternScope,
    event_pattern_context_key,
    event_pattern_scope_key,
    is_reserved_moid,
    metric_context_key,
)
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS

METRIC_RULE_TYPE = "metric_threshold"
EVENT_PATTERN_RULE_TYPE = "event_pattern"


def entity_alert_keys(vcenter_id: uuid.UUID, entity_moid: str) -> list[tuple[str, str]]:
    """対象のアラートの ``(ルールの種類, context_key)``。

    metric の鍵 1 つと、組み込みのパターンごとに、ホストの鍵とその moid をクラスタとする共通の鍵。
    """
    keys = [(METRIC_RULE_TYPE, metric_context_key(vcenter_id, entity_moid))]
    if is_reserved_moid(entity_moid):
        return keys
    cluster = EventPatternScope("cluster", entity_moid)
    return keys + [
        (EVENT_PATTERN_RULE_TYPE, key)
        for pattern in BUILTIN_PATTERNS
        for key in (
            event_pattern_context_key(vcenter_id, entity_moid, pattern.id),
            event_pattern_scope_key(vcenter_id, cluster, pattern.id),
        )
    ]


def entity_alert_condition(
    context_key: ColumnElement[Any] | Any, vcenter_id: uuid.UUID, entity_moid: str
) -> ColumnElement[bool]:
    """``context_key`` の列（``AlertHistory`` か ``AlertState``）を対象の鍵で絞る条件。``AlertRule`` との結合が要る。"""
    by_type: dict[str, list[str]] = {}
    for rule_type, key in entity_alert_keys(vcenter_id, entity_moid):
        by_type.setdefault(rule_type, []).append(key)
    return or_(
        *(
            and_(AlertRule.rule_type == rule_type, context_key == keys[0] if len(keys) == 1 else context_key.in_(keys))
            for rule_type, keys in by_type.items()
        )
    )


def entity_alert_row_condition(
    model: type[AlertHistory] | type[AlertState], vcenter_id: uuid.UUID, entity_moid: str
) -> ColumnElement[bool]:
    """``model`` の行を対象で絞る条件。対象を列に持つ行は列で、ほかの行は鍵で当てる。``AlertRule`` との結合が要る。"""
    return or_(
        and_(model.vcenter_id == vcenter_id, model.entity_moid == entity_moid),
        and_(model.vcenter_id.is_(None), entity_alert_condition(model.context_key, vcenter_id, entity_moid)),
    )
