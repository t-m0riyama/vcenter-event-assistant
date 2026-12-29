from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.pytest_ci_shard import _assign, _case_files, _group_key, _parse_shard, _read_profile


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
    case_files = _case_files(_read_profile())
    assert case_files == {"tests/test_route_policy.py"}
    route = "tests/test_route_policy.py::test_route_enforces_role[example]"
    assert _group_key(route, case_files) == route
    assert (
        _group_key("packages/plugin-api/tests/test_api.py::f[example]", case_files)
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


def test_shards_with_a_keyword_run_every_matching_test_once(tmp_path) -> None:
    """-k と合わせて分けても、抜けと重なりが無い。時間の表に無いファイルも、ケースごとに分けるファイルも。"""
    source = """import pytest

@pytest.mark.parametrize("db", ["sqlite", "postgres"])
@pytest.mark.parametrize("n", range(3))
def test_case(db, n):
    pass
"""
    for name in ("test_known.py", "test_split.py", "test_new_a.py", "test_new_b.py"):
        (tmp_path / name).write_text(source, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    profile = tmp_path / "profile.json"
    split = {f"test_split.py::test_case[{n}-postgres]": 40 + n for n in range(2)}  # 1 件は表に無い
    profile.write_text(json.dumps({"test_known.py": 100, **split}), encoding="utf-8")

    def collect(*args: str) -> list[str]:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "scripts.pytest_ci_shard", "-p", "no:cacheprovider",
             "--rootdir", str(tmp_path), "-c", str(tmp_path / "pytest.ini"), str(tmp_path),
             "--ci-shard-timings", str(profile), "-k", "postgres", "--collect-only", "-q", *args],
            cwd=Path(__file__).parent.parent, capture_output=True, text=True, timeout=60, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return [line for line in result.stdout.splitlines() if "::" in line]

    whole = collect()
    shards = [collect("--ci-shard", f"{shard}/3") for shard in (1, 2, 3)]
    assert len(whole) == 12
    assert sorted(sum(shards, [])) == sorted(whole)
    assert all(shards)
    # 表がケースごとの時間を持つファイルだけを分け、ほかのファイルは 1 つのジョブに置く。
    homes = {
        name: sum(any(line.startswith(name) for line in shard) for shard in shards)
        for name in ("test_known.py", "test_split.py", "test_new_a.py", "test_new_b.py")
    }
    assert homes.pop("test_split.py") > 1
    assert set(homes.values()) == {1}


@pytest.mark.parametrize("skipped", [2, 3], ids=["as_many_skipped_as_passed", "more_skipped_than_passed"])
def test_rewriting_the_profile_keeps_cases_and_stops_when_most_tests_are_skipped(tmp_path, skipped) -> None:
    """DB の URL を付け忘れると、ほとんどが skip のまま成功する。そのときは、元の表を残して止める。"""
    (tmp_path / "test_split.py").write_text(
        "import pytest\n\n@pytest.mark.parametrize('n', range(2))\ndef test_case(n):\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "test_skipped.py").write_text(
        f"import pytest\n\n@pytest.mark.parametrize('n', range({skipped}))\ndef test_skip(n):\n    pytest.skip()\n",
        encoding="utf-8",
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    profile = tmp_path / "profile.json"
    before = json.dumps({"test_split.py::test_case[0]": 5000, "test_old.py": 1})
    profile.write_text(before, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "scripts.pytest_ci_shard", "-p", "no:cacheprovider", "-q",
         "--rootdir", str(tmp_path), "-c", str(tmp_path / "pytest.ini"), str(tmp_path),
         "--ci-shard-timings", str(profile), "--ci-write-timings", str(profile)],
        cwd=Path(__file__).parent.parent, capture_output=True, text=True, timeout=60, check=False,
    )

    if skipped > 2:
        assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
        assert "timing profile not written" in result.stderr
        assert profile.read_text(encoding="utf-8") == before
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        # 分けていたファイルは、作り直した後もテストごとの行を持つ。
        assert set(json.loads(profile.read_text(encoding="utf-8"))) == {
            "test_split.py::test_case[0]", "test_split.py::test_case[1]", "test_skipped.py",
        }
