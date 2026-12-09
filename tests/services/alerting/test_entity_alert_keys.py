"""対象ごとのアラートの鍵（Issue #553 PR C）。"""

from __future__ import annotations

import uuid

from vcenter_event_assistant.db.models import AlertHistory, AlertState
from vcenter_event_assistant.services.alerting.entity_alert_keys import (
    entity_alert_condition,
    entity_alert_keys,
)
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS

VID = uuid.UUID("11111111-1111-4111-8111-111111111111")


def test_keys_pair_the_metric_key_and_every_builtin_pattern_with_their_rule_types() -> None:
    """パターンごとに、ホストの鍵と、その moid をクラスタとする共通の鍵（Issue #573 の grouping: shared）を引く。"""
    keys = entity_alert_keys(VID, "vm-1")
    assert keys[0] == ("metric_threshold", f"{VID}:vm-1")
    assert keys[1:] == [
        ("event_pattern", key)
        for pattern in BUILTIN_PATTERNS
        for key in (f"{VID}:vm-1:{pattern.id}", f"{VID}:@cluster/vm-1:{pattern.id}")
    ]


def test_moid_with_colon_keeps_the_whole_moid_in_each_key() -> None:
    keys = entity_alert_keys(VID, "x:y")
    assert ("metric_threshold", f"{VID}:x:y") in keys
    pattern_keys = [key for rule_type, key in keys if rule_type == "event_pattern"]
    assert all(key.startswith((f"{VID}:x:y:", f"{VID}:@cluster/x:y:")) for key in pattern_keys)


def test_reserved_moid_has_no_event_pattern_keys() -> None:
    """共通の対象の印（@）で始まる moid は、ホストやクラスタの moid として鍵を作らない（タイムラインと同じ規則）。"""
    keys = entity_alert_keys(VID, "@cluster/domain-c1")
    assert keys == [("metric_threshold", f"{VID}:@cluster/domain-c1")]


def test_condition_compiles_against_either_table() -> None:
    for column in (AlertHistory.context_key, AlertState.context_key):
        sql = str(entity_alert_condition(column, VID, "vm-1"))
        assert "alert_rules.rule_type" in sql
        assert "context_key IN" in sql
        assert "LIKE" not in sql
