"""タイムラインの結果を保存する形（手動の保存と、発火時の材料の 2 段目（Issue #577）で共有する）。"""

from __future__ import annotations

import json
from typing import cast

from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewResponse
from vcenter_event_assistant.services.incident_timeline_export import DETAIL_MAX_CHARS, RESULT_MAX_BYTES

# 保存する結果の各行の detail の文字数の上限（超えたら切って印を付ける。保存用のコピーだけに適用する）。
SNAPSHOT_DETAIL_MAX_CHARS = DETAIL_MAX_CHARS
DETAIL_CUT_MARK = "…（保存時に切り詰めました）"
# 保存する結果の JSON（UTF-8）のバイト数の上限。
MAX_SNAPSHOT_RESULT_BYTES = RESULT_MAX_BYTES


def truncate_details_for_storage(value: object) -> object:
    """結果の中の ``detail``（文字列）をすべて上限で切る。行・``highlights.first_signal`` など同じ形の場所に効く。"""
    if isinstance(value, dict):
        return {
            key: (
                item[:SNAPSHOT_DETAIL_MAX_CHARS] + DETAIL_CUT_MARK
                if key == "detail" and isinstance(item, str) and len(item) > SNAPSHOT_DETAIL_MAX_CHARS
                else truncate_details_for_storage(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [truncate_details_for_storage(item) for item in value]
    return value


def json_utf8_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def storage_payload(result: IncidentTimelineViewResponse) -> dict[str, object]:
    return cast(dict[str, object], truncate_details_for_storage(result.model_dump(mode="json")))
