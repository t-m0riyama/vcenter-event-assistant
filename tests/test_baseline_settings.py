"""平常時との比較の設定（BASELINE_*）の検証。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from vcenter_event_assistant.settings import Settings


def test_baseline_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.baseline_enabled is True
    assert s.baseline_weeks == 4
    assert s.baseline_retention_days == 58
    assert s.baseline_retention_days_value() == 58
    assert s.baseline_metric_key_patterns() == ("host.*",)


def test_baseline_retention_follows_weeks() -> None:
    s = Settings(_env_file=None, baseline_weeks=13)
    assert s.baseline_retention_days_value() == 13 * 7 + 30


def test_baseline_retention_minimum_is_accepted() -> None:
    s = Settings(_env_file=None, baseline_weeks=4, baseline_retention_days=35)
    assert s.baseline_retention_days_value() == 35


def test_baseline_retention_below_minimum_raises() -> None:
    with pytest.raises(ValidationError, match="BASELINE_RETENTION_DAYS"):
        Settings(_env_file=None, baseline_weeks=4, baseline_retention_days=34)


@pytest.mark.parametrize("weeks", [1, 14])
def test_baseline_weeks_out_of_range_raises(weeks: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, baseline_weeks=weeks)


def test_baseline_metric_key_patterns_are_trimmed() -> None:
    s = Settings(_env_file=None, baseline_metric_keys=" host.cpu.*, ,host.mem.usage_pct ")
    assert s.baseline_metric_key_patterns() == ("host.cpu.*", "host.mem.usage_pct")


@pytest.mark.parametrize("keys", ["", " , ,"])
def test_baseline_metric_keys_empty_raises(keys: str) -> None:
    with pytest.raises(ValidationError, match="BASELINE_METRIC_KEYS"):
        Settings(_env_file=None, baseline_metric_keys=keys)
