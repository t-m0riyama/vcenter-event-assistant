"""ワーカーとの受け渡しで、読み残しの印（``truncated``）を運ぶ（Issue #571）。"""

from __future__ import annotations

import json

import pytest
from vcenter_event_assistant_plugin_api import CollectionBatch

from vcenter_event_assistant.plugins.wire import batch_from_json, batch_to_json


@pytest.mark.parametrize("truncated", [True, False])
def test_truncated_round_trips(truncated: bool) -> None:
    batch = CollectionBatch(next_cursor="c", truncated=truncated)
    assert batch_from_json(json.loads(json.dumps(batch_to_json(batch)))) == batch


def test_json_without_the_key_reads_as_not_truncated() -> None:
    """印を知らない版のワーカーが返した JSON。"""
    raw = batch_to_json(CollectionBatch(next_cursor="c", truncated=True))
    del raw["truncated"]
    assert batch_from_json(raw).truncated is False


@pytest.mark.parametrize("value", ["yes", 1, None, [], {}])
def test_only_a_json_true_marks_the_batch(value: object) -> None:
    """真偽値でない値は印として扱わない（バッチは落とさない）。"""
    raw = batch_to_json(CollectionBatch(next_cursor="c"))
    raw["truncated"] = value
    assert batch_from_json(raw).truncated is False
