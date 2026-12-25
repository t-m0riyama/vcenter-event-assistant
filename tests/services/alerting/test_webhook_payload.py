"""Webhook の固定の JSON（Issue #576 の PR E2a）。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest

from vcenter_event_assistant.services.alerting.alert_eval_common import PendingAlertNotification
from vcenter_event_assistant.services.alerting.notification.webhook_payload import (
    MAX_WEBHOOK_BODY_BYTES,
    build_webhook_body,
)

VCENTER = uuid.UUID("11111111-1111-1111-1111-111111111111")
ALERT = uuid.UUID("22222222-2222-2222-2222-222222222222")
AT = datetime(2026, 12, 26, 1, 2, 3, tzinfo=timezone.utc)


def _pending(**values: Any) -> PendingAlertNotification:
    base: dict[str, Any] = {
        "rule_id": 77, "rule_name": "CPU 高負荷", "rule_type": "event_score", "alert_level": "critical", "state": "firing",
        "context_key": "TARGET-key", "fired_at": AT, "resolved_at": None,
        "extra_context": {"resource_label": "TARGET-label", "details": "TARGET-event", "omitted_count": 3},
        "vcenter_id": VCENTER, "entity_moid": "TARGET-moid", "entity_name": "TARGET-name", "condition": "TARGET-condition",
    }
    return PendingAlertNotification(**base | values)


def _build(pending: PendingAlertNotification | None = None, **values: Any) -> str:
    base: dict[str, Any] = {
        "delivery_id": 5, "alert_uid": ALERT, "sequence": 9, "reason": None, "occurred_at": AT,
        "subject": "TARGET-subject", "text": "TARGET-text", "vcenter_name": "TARGET-vcenter",
        "include_details": False, "link": "https://vea.example.test/#/alerts",
    }
    return build_webhook_body(pending or _pending(), **base | values)


def test_default_body_has_no_target() -> None:
    body = _build()
    assert json.loads(body) == {
        "version": 1,
        "delivery_id": 5,
        "alert_uid": str(ALERT),
        "sequence": 9,
        "event": "firing",
        "reason": None,
        "occurred_at": "2026-12-26T01:02:03+00:00",
        "rule": {"name": "CPU 高負荷"},
        "alert_level": "critical",
        "fired_at": "2026-12-26T01:02:03+00:00",
        "resolved_at": None,
        "omitted_count": 3,
        "link": "https://vea.example.test/#/alerts",
        "subject": "[FIRING][critical] CPU 高負荷",
    }
    assert "TARGET" not in body and str(VCENTER) not in body


def test_detailed_body_has_every_field() -> None:
    detailed = json.loads(_build(include_details=True))
    assert detailed == {
        **json.loads(_build()),
        "rule": {"id": 77, "name": "CPU 高負荷", "type": "event_score"},
        "context_key": "TARGET-key",
        "resource": "TARGET-label",
        "vcenter": {"id": str(VCENTER), "name": "TARGET-vcenter"},
        "subject": "TARGET-subject",
        "text": "TARGET-text",
    }


def test_missing_values() -> None:
    pending = _pending(state="resolved", resolved_at=AT.replace(tzinfo=None), extra_context={}, vcenter_id=None, entity_name=None)
    body = json.loads(_build(pending, alert_uid=None, sequence=None, reason="recovered", link=None, include_details=True))
    assert "link" not in body
    assert (body["alert_uid"], body["sequence"], body["omitted_count"]) == (None, None, 0)
    assert (body["resource"], body["vcenter"]) == (None, None)
    assert (body["event"], body["reason"], body["resolved_at"]) == ("resolved", "recovered", "2026-12-26T01:02:03+00:00")


@pytest.mark.parametrize("character", ["a", "あ", "\x01", "😀"], ids=["ascii", "kana", "escaped", "emoji"])
def test_long_text_is_cut_by_encoded_size(character: str) -> None:
    body = _build(text=character * 100_000, include_details=True)
    size = len(body.encode())
    assert MAX_WEBHOOK_BODY_BYTES - 10 <= size <= MAX_WEBHOOK_BODY_BYTES
    text = json.loads(body)["text"]
    assert text.startswith(character) and text.endswith("（長いため、ここで切りました）")


def test_text_that_just_fits_is_not_cut() -> None:
    room = MAX_WEBHOOK_BODY_BYTES - len(_build(text="", include_details=True).encode())
    assert json.loads(_build(text="a" * room, include_details=True))["text"] == "a" * room
    assert json.loads(_build(text="a" * (room + 1), include_details=True))["text"].endswith("切りました）")


def test_long_subject_and_labels_fit() -> None:
    long = "\x01" * 100_000
    body = _build(
        _pending(rule_name="\x01" * 255, context_key="\x01" * 512, extra_context={"resource_label": long}),
        subject=long, text=long, vcenter_name=long, include_details=True,
    )
    assert len(body.encode()) <= MAX_WEBHOOK_BODY_BYTES
    assert json.loads(body)["subject"].endswith("…")
