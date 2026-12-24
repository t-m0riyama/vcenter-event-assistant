"""対象と条件を含む鍵の形（Issue #576 の計画書 2.2「鍵の形」、PR B1a）。"""

from __future__ import annotations

import hashlib
import uuid

import pytest

from vcenter_event_assistant.services.alerting.alert_eval_common import (
    entity_condition_context_key,
    event_pattern_context_key,
    metric_context_key,
)

VC = uuid.UUID("11111111-2222-3333-4444-555555555555")
PREFIX = f"{VC}:"


def test_ordinary_values_are_kept_as_is() -> None:
    key = entity_condition_context_key(VC, "host-12", "vim.event.HostConnectionLostEvent")
    assert key == f"{VC}:host-12:vim.event.HostConnectionLostEvent"


@pytest.mark.parametrize(("moid", "condition", "rest"), [
    ("vm:42", "Alarm", "vm%3A42:Alarm"),
    ("vm", "42:Alarm", "vm:42%3AAlarm"),
    # 値の中の %3A と、符号化でできた %3A を見分ける。
    ("vm%3A42", "Alarm", "vm%253A42:Alarm"),
    ("vm%", "100%", "vm%25:100%25"),
    ("%h", "x", "%25h:x"),
])
def test_separators_and_percent_signs_are_escaped(moid: str, condition: str, rest: str) -> None:
    assert entity_condition_context_key(VC, moid, condition) == PREFIX + rest


def test_missing_moid_is_an_empty_part() -> None:
    """moid の無いイベントは、vCenter と種別の単位で 1 件にする。"""
    assert entity_condition_context_key(VC, None, "Alarm") == f"{VC}::Alarm"
    assert entity_condition_context_key(VC, "", "Alarm") == f"{VC}::Alarm"


def test_element_is_appended_after_the_condition() -> None:
    """ライセンスの割り当て先のように、条件の後ろに要素の ID を付ける。"""
    assert entity_condition_context_key(VC, "host-1", "license", "a:b%") == f"{VC}:host-1:license:a%3Ab%25"


def test_key_over_512_characters_replaces_everything_after_the_vcenter() -> None:
    longest = 512 - len(PREFIX) - len("vm:")
    kept = entity_condition_context_key(VC, "vm", "x" * longest)
    assert kept == f"{VC}:vm:{'x' * longest}" and len(kept) == 512

    hashed = entity_condition_context_key(VC, "vm", "x" * (longest + 1))
    digest = hashlib.sha256(f"vm:{'x' * (longest + 1)}".encode()).hexdigest()
    assert hashed == f"{VC}:%h{digest}" and len(hashed) == 36 + 1 + 2 + 64


def test_length_limit_counts_characters_not_bytes() -> None:
    """列の長さは文字数（PostgreSQL の VARCHAR も文字数）。512 バイトを超えても、512 文字以下ならハッシュにしない。"""
    condition = "あ" * 200
    assert len(f"vm:{condition}".encode()) > 512
    assert entity_condition_context_key(VC, "vm", condition) == f"{VC}:vm:{condition}"


def test_long_keys_stay_distinct() -> None:
    """moid だけでも符号化で 768 文字になる。後ろだけの違い、区切りの位置の違い、vCenter の違いを見分ける。"""
    moid = ":" * 256
    keys = {
        entity_condition_context_key(VC, moid, "Alarm"),
        entity_condition_context_key(VC, moid, "Alarm2"),
        entity_condition_context_key(VC, moid, "Alarm", ""),
        entity_condition_context_key(VC, moid[1:], ":Alarm"),
        entity_condition_context_key(uuid.UUID(int=1), moid, "Alarm"),
        entity_condition_context_key(VC, "vm", "あ" * 512),
    }
    assert len(keys) == 6
    assert all(len(key) == 103 for key in keys)


def test_existing_keys_do_not_change() -> None:
    assert metric_context_key(VC, "vm:42%") == f"{VC}:vm:42%"
    assert event_pattern_context_key(VC, "vm:42%", "pdl") == f"{VC}:vm:42%:pdl"
