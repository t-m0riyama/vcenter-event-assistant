"""ワーカーとの受け渡しで、取りきった範囲（``event_range``）を運ぶ（Issue #443）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from vcenter_event_assistant_plugin_api import CollectedRange, CollectionBatch

from vcenter_event_assistant.plugins.wire import batch_from_json, batch_to_json

_RANGE = CollectedRange(
    datetime(2026, 3, 1, 10, tzinfo=timezone.utc), datetime(2026, 3, 1, 11, tzinfo=timezone.utc)
)


def test_event_range_round_trips() -> None:
    batch = CollectionBatch(next_cursor="c", event_range=_RANGE)
    assert batch_from_json(json.loads(json.dumps(batch_to_json(batch)))) == batch


def test_json_without_the_key_reads_as_no_range() -> None:
    """範囲を知らない版のワーカーが返した JSON。"""
    raw = batch_to_json(CollectionBatch(next_cursor="c"))
    del raw["event_range"]
    assert batch_from_json(raw).event_range is None


@pytest.mark.parametrize(
    "bad",
    [
        "2026-03-01T10:00:00+00:00",
        {"start": "2026-03-01T10:00:00+00:00"},
        {"start": "2026-03-01T10:00:00", "end": "2026-03-01T11:00:00+00:00"},
        {"start": "not a time", "end": "2026-03-01T11:00:00+00:00"},
    ],
)
def test_an_unreadable_range_is_dropped_without_failing_the_batch(bad, caplog: pytest.LogCaptureFixture) -> None:
    raw = batch_to_json(CollectionBatch(next_cursor="c"))
    raw["event_range"] = bad
    batch = batch_from_json(raw)
    assert batch.event_range is None
    assert batch.next_cursor == "c"
    assert "unreadable event_range" in caplog.text, "作者が誤りに気づけるように残す"


def test_a_range_of_non_datetimes_is_not_sent() -> None:
    """ワーカーの中で ``isoformat`` が落ちると、バッチもカーソルも失う。"""
    batch = CollectionBatch(
        next_cursor="c",
        event_range=CollectedRange("2026-03-01T10:00:00+00:00", _RANGE.end),  # type: ignore[arg-type]
    )
    raw = batch_to_json(batch)
    assert raw["event_range"] is None
    assert batch_from_json(raw).next_cursor == "c"
