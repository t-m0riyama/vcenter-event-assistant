"""Deterministic pytest collection sharding for CI."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Generator
from pathlib import Path
from statistics import median

import pytest

PROFILE = Path(__file__).with_name("pytest_ci_shard_timings.json")
SHARD = pytest.StashKey[tuple[int, int, dict[str, int]]]()


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("ci shard")
    group.addoption(
        "--ci-shard", metavar="N/TOTAL", help="Run one deterministic CI test shard"
    )
    group.addoption(
        "--ci-shard-timings",
        type=Path,
        default=PROFILE,
        metavar="FILE",
        help="Timing profile in milliseconds; files with per-case entries are split by case",
    )
    group.addoption(
        "--ci-write-timings",
        type=Path,
        metavar="FILE",
        help="Write measured test group durations in milliseconds after a successful run",
    )


def pytest_configure(config: pytest.Config) -> None:
    raw = config.getoption("--ci-shard")
    if raw is not None:
        shard, total = _parse_shard(raw)
        profile = _read_profile(config.getoption("--ci-shard-timings"))
        config.stash[SHARD] = shard, total, profile

    output = config.getoption("--ci-write-timings")
    if output is not None and not hasattr(config, "workerinput"):
        profile = _read_profile(config.getoption("--ci-shard-timings"))
        config.pluginmanager.register(_TimingRecorder(output, _case_files(profile)))


def _parse_shard(value: str) -> tuple[int, int]:
    try:
        parts = value.split("/")
        if len(parts) != 2:
            raise ValueError
        shard, total = (int(part) for part in parts)
        if shard < 1 or total < 1 or shard > total:
            raise ValueError
    except (TypeError, ValueError):
        raise pytest.UsageError(
            f"invalid --ci-shard {value!r}; expected N/TOTAL with 1 <= N <= TOTAL"
        ) from None
    return shard - 1, total


def _read_profile(path: Path = PROFILE) -> dict[str, int]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise pytest.UsageError(
            f"cannot read CI shard timing profile {path}: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise pytest.UsageError(
            f"invalid CI shard timing profile {path}: expected an object"
        )
    for key, value in data.items():
        if not isinstance(key, str) or not key or type(value) is not int or value <= 0:
            raise pytest.UsageError(
                f"invalid CI shard timing profile {path}: expected non-empty keys and positive integer milliseconds"
            )
    return data


def _case_files(profile: dict[str, int]) -> frozenset[str]:
    """Files too heavy for one shard: the profile lists their cases instead of the file."""
    return frozenset(key.partition("::")[0] for key in profile if "::" in key)


def _group_key(nodeid: str, case_files: frozenset[str]) -> str:
    path = nodeid.partition("::")[0]
    return nodeid if path in case_files else path


class _TimingRecorder:
    def __init__(self, output: Path, case_files: frozenset[str]) -> None:
        self.output = output
        self.case_files = case_files
        self.seconds: dict[str, float] = defaultdict(float)
        self.passed_minus_skipped = 0

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.seconds[_group_key(report.nodeid, self.case_files)] += report.duration
        if report.skipped:
            self.passed_minus_skipped -= 1
        elif report.when == "call" and report.passed:
            self.passed_minus_skipped += 1

    def pytest_sessionfinish(self, exitstatus: int) -> None:
        if exitstatus == pytest.ExitCode.OK:
            if self.passed_minus_skipped < 0:
                raise pytest.UsageError(
                    "most tests were skipped; timing profile not written (is VEA_TEST_POSTGRES_URL set?)"
                )
            milliseconds = {
                key: max(1, round(seconds * 1000))
                for key, seconds in self.seconds.items()
            }
            self.output.write_text(
                json.dumps(milliseconds, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )


def _assign(keys: set[str], profile: dict[str, int], total: int) -> dict[str, int]:
    """Return key -> zero-based shard; profile-known keys are placed independently first."""
    observed_files = [weight for key, weight in profile.items() if "::" not in key]
    observed_cases = [weight for key, weight in profile.items() if "::" in key]
    file_fallback = int(median(observed_files)) if observed_files else 1
    case_fallback = int(median(observed_cases)) if observed_cases else 1
    weights = {
        key: profile.get(key, case_fallback if "::" in key else file_fallback)
        for key in keys
    }
    loads = [0] * total
    assignment: dict[str, int] = {}
    for key in sorted(keys, key=lambda k: (k not in profile, -weights[k], k)):
        shard = min(range(total), key=lambda i: (loads[i], i))
        assignment[key] = shard
        loads[shard] += weights[key]
    return assignment


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> Generator[None, None, None]:
    # Apply the existing mark and keyword filters before allocating the remaining items.
    yield
    if SHARD not in config.stash:
        return
    shard, total, profile = config.stash[SHARD]
    case_files = _case_files(profile)
    keyed_items = [(_group_key(item.nodeid, case_files), item) for item in items]
    assignment = _assign({key for key, _ in keyed_items}, profile, total)
    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for key, item in keyed_items:
        (selected if assignment[key] == shard else deselected).append(item)
    if deselected:
        items[:] = selected
        config.hook.pytest_deselected(items=deselected)
