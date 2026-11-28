from __future__ import annotations

import json

import pytest

from scripts.pytest_ci_shard import _assign, _group_key, _parse_shard, _read_profile


def test_parse_shard_validates_bounds() -> None:
    assert _parse_shard("2/5") == (1, 5)
    for value in ("0/2", "3/2", "1/0", "1", "a/2", "1/2/3"):
        with pytest.raises(pytest.UsageError, match="invalid --ci-shard"):
            _parse_shard(value)


def test_assignment_is_deterministic_and_keeps_known_placement_when_unknowns_grow() -> (
    None
):
    profile = {"a.py": 100, "b.py": 80, "c.py": 60}
    before = _assign(set(profile), profile, 2)
    after = _assign(set(profile) | {"new.py", "another.py"}, profile, 2)
    assert {key: after[key] for key in profile} == before
    assert before == {"a.py": 0, "b.py": 1, "c.py": 1}


def test_only_route_policy_is_grouped_by_case() -> None:
    route = "tests/test_route_policy.py::test_route_enforces_role[example]"
    assert _group_key(route) == route
    assert (
        _group_key("packages/plugin-api/tests/test_api.py::f[example]")
        == "packages/plugin-api/tests/test_api.py"
    )


def test_assignment_covers_each_group_once() -> None:
    keys = {"a.py", "b.py", "tests/test_route_policy.py::case1"}
    assignment = _assign(keys, {"a.py": 15, "tests/test_route_policy.py::case1": 50}, 3)
    assert set(assignment) == keys
    assert all(0 <= index < 3 for index in assignment.values())


@pytest.mark.parametrize(
    "payload", [[], {"a.py": 0}, {"a.py": -1}, {"a.py": True}, {"": 1}, {"a.py": "12"}]
)
def test_profile_rejects_invalid_data(tmp_path, payload) -> None:
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(pytest.UsageError, match="invalid CI shard timing profile"):
        _read_profile(profile)


def test_profile_requires_timing_data_file(tmp_path) -> None:
    with pytest.raises(pytest.UsageError, match="cannot read CI shard timing profile"):
        _read_profile(tmp_path / "missing.json")
