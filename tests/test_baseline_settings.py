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


@pytest.mark.parametrize("patterns", ["host.*", "host.cpu.*, vm.cpu.ready_pct", "a_b*, x%y, host.mem.usage_pct"])
def test_metric_key_is_aggregated_matches_the_rollup_condition(patterns: str) -> None:
    """帯の応答の ``aggregated`` の判定と、集計の SQL の条件が同じ結果になる（Issue #553 の PR E、計画書 6.4）。

    SQL は LIKE の特殊文字（``_``・``%``）を逃がして前方一致にするので、同じ文字を含むキーでも食い違わない。
    """
    import sqlalchemy as sa

    from vcenter_event_assistant.services.baseline.rollup import metric_key_condition, metric_key_is_aggregated

    settings = Settings(_env_file=None, baseline_metric_keys=patterns)
    keys = [
        "host.cpu.usage_pct", "host.mem.usage_pct", "host.mem.usage_pctx", "vm.cpu.ready_pct", "vm.cpu.ready",
        "a_b", "a_bc", "axb", "aXbc", "x%y", "xzy", "x%yz", "host", "hostx.cpu", "datastore.space.used_pct",
    ]
    table = sa.table("t", sa.column("k", sa.String))
    engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(sa.text("CREATE TABLE t (k TEXT)"))
        conn.execute(sa.text("INSERT INTO t (k) VALUES (:k)"), [{"k": key} for key in keys])
        matched = set(conn.scalars(sa.select(table.c.k).where(metric_key_condition(settings, table.c.k))))
    assert {key for key in keys if metric_key_is_aggregated(settings, key)} == matched
    assert matched  # 何かは一致する（条件が常に偽で通っていないこと）
