"""調査資料の「平常との比較」の節を検証する。"""

from __future__ import annotations

import uuid
from zoneinfo import ZoneInfo

import pytest

from vcenter_event_assistant.api.schemas.incident_timeline_view import IncidentTimelineViewResponse
from vcenter_event_assistant.services.incident_timeline_export import _baseline_highlight, _highlights

UTC = ZoneInfo("UTC")
VC = str(uuid.uuid4())
BAND = {"low": 1.0, "median": 2.5, "high": 4.0, "weeks": 4}


def _result(**highlights: object) -> IncidentTimelineViewResponse:
    return IncidentTimelineViewResponse.model_validate({
        "from_utc": "2026-11-24T00:00:00Z", "to_utc": "2026-11-24T06:00:00Z", "bucket_seconds": 60,
        "overview": [], "items": [], "truncated": False, "total_items": 0, "highlights": highlights,
    })


def test_section_is_in_highlights() -> None:
    assert "### 平常との比較" in _highlights(_result(), UTC)


def test_old_snapshot_is_not_judged() -> None:
    assert _baseline_highlight(_result(), UTC) == ["判定していません（この機能の前に保存した結果）"]


@pytest.mark.parametrize(
    ("status", "text"),
    [
        ("disabled", "BASELINE_ENABLED=false"),
        ("warming_up", "ならし中"),
        ("window_too_long", "7 日を超える"),
        ("out_of_range", "保持期間より古い"),
    ],
)
def test_statuses_without_judgement(status: str, text: str) -> None:
    [line] = _baseline_highlight(_result(baseline_status=status, baseline_weeks=4), UTC)
    assert text in line


def test_ok_lists_items_totals_and_unrequested_sources() -> None:
    lines = _baseline_highlight(_result(
        baseline_status="ok", baseline_weeks=4,
        unusual_event_types=[{"vcenter_id": VC, "vcenter_name": "vc1", "event_type": "vim.event.A", "count": 12,
                              "band": BAND, "hour_start_utc": "2026-11-24T03:00:00Z"}],
        unusual_event_types_total=3,
        unusual_metrics=[{"vcenter_id": VC, "vcenter_name": "vc1", "entity_moid": "host-1:vmnic0",
                          "entity_name": "esx01", "metric_key": "host.net.bytes_rx_kbps", "value": 100.25,
                          "direction": "low", "band": BAND}],
        unusual_metrics_total=1,
        unusual_log_hosts=None,
    ), UTC)
    text = "\n".join(lines)
    assert "- 平常の範囲: 直近 4 週の同じ曜日・同じ時間帯" in text
    assert "vim.event.A" in text and "12 件" in text and "平常 1〜4 件（中央値 2.5、4 週）" in text
    assert "- 総数 3 件" in text
    assert "期間全体" in text and "100.2" in text and "平常より少ない" in text
    assert text.endswith("判定していません（種別が選ばれていない）")


def test_empty_lists_and_omitted_metrics() -> None:
    text = "\n".join(_baseline_highlight(_result(
        baseline_status="ok", baseline_weeks=4, unusual_event_types=[], unusual_metrics_omitted=True,
        unusual_log_hosts=[],
    ), UTC))
    assert text.count("なし") == 2
    assert "系列が多すぎるため判定を省きました" in text
