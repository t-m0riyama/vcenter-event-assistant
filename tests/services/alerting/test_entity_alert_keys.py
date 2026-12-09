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
    keys = entity_alert_keys(VID, "vm-1")
    assert keys[0] == ("metric_threshold", f"{VID}:vm-1")
    assert keys[1:] == [("event_pattern", f"{VID}:vm-1:{pattern.id}") for pattern in BUILTIN_PATTERNS]


def test_moid_with_colon_keeps_the_whole_moid_in_each_key() -> None:
    keys = entity_alert_keys(VID, "x:y")
    assert ("metric_threshold", f"{VID}:x:y") in keys
    assert all(key.startswith(f"{VID}:x:y") for _, key in keys)


def test_condition_compiles_against_either_table() -> None:
    for column in (AlertHistory.context_key, AlertState.context_key):
        sql = str(entity_alert_condition(column, VID, "vm-1"))
        assert "alert_rules.rule_type" in sql
        assert "context_key IN" in sql
        assert "LIKE" not in sql
