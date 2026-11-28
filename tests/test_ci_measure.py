import importlib.util
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "ci_measure.py"
spec = importlib.util.spec_from_file_location("ci_measure", SCRIPT)
ci_measure = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ci_measure
spec.loader.exec_module(ci_measure)


def test_timing_includes_queue_and_parallel_job_sum_and_incomplete_jobs():
    run = {
        "id": 7,
        "html_url": "https://example/run/7",
        "event": "push",
        "conclusion": "success",
        "created_at": "2026-01-01T00:00:00Z",
    }
    jobs = [
        {
            "id": 1,
            "name": "pytest shard 1",
            "status": "completed",
            "conclusion": "success",
            "created_at": "2026-01-01T00:00:05Z",
            "started_at": "2026-01-01T00:00:10Z",
            "completed_at": "2026-01-01T00:00:40Z",
        },
        {
            "id": 2,
            "name": "pytest shard 2",
            "status": "in_progress",
            "conclusion": None,
            "created_at": "2026-01-01T00:00:20Z",
            "started_at": None,
            "completed_at": None,
        },
        {
            "id": 3,
            "name": "documentation-only-preview",
            "status": "completed",
            "conclusion": "skipped",
            "created_at": "2026-01-01T00:00:05Z",
            "started_at": None,
            "completed_at": "2026-01-01T00:00:06Z",
        },
    ]

    result = ci_measure.summarize_run(run, jobs)

    assert result["wall_seconds"] == 40
    assert result["job_execution_seconds"] == 30
    assert result["last_job_at"] == "2026-01-01T00:00:40Z"
    assert result["last_job"] == "pytest shard 1"
    assert result["jobs"][0]["queue_seconds"] == 5
    assert result["jobs"][1]["queue_seconds"] is None
    assert result["jobs"][1]["execution_seconds"] is None
    assert result["skipped_jobs"] == [
        {"name": "documentation-only-preview", "status": "completed"}
    ]


def test_skipped_completed_job_execution_and_outcome_count():
    result = ci_measure.summarize_run(
        {"id": 1, "created_at": "2026-01-01T00:00:00Z"},
        [
            {
                "name": "skipped",
                "conclusion": "skipped",
                "status": "completed",
                "created_at": "2026-01-01T00:00:01Z",
                "started_at": "2026-01-01T00:00:02Z",
                "completed_at": "2026-01-01T00:00:07Z",
            }
        ],
    )
    assert result["job_execution_seconds"] == 5
    assert result["wall_seconds"] == 7
    cases, _ = ci_measure.testcase_results(
        ET.fromstring(
            b'<testsuite><testcase classname="s" name="skip"><skipped/></testcase></testsuite>'
        )
    )
    assert ci_measure.outcome_counts(cases) == {"skipped": 1}


def test_comparison_reports_missing_and_changed_outcomes():
    baseline = {
        ("suite", "same", "test.py"): "passed",
        ("suite", "gone", "test.py"): "passed",
    }
    candidate = {
        ("suite", "same", "test.py"): "failure",
        ("suite", "new", "test.py"): "passed",
    }
    result = ci_measure.compare_cases(baseline, candidate)
    assert not result["matches"]
    assert result["missing"] == ["suite::gone::test.py"]
    assert result["added"] == ["suite::new::test.py"]
    assert result["changed"] == [
        {"testcase": "suite::same::test.py", "expected": "passed", "actual": "failure"}
    ]


def test_junit_duplicate_identity_is_rejected_even_with_different_outcomes(tmp_path):
    xml = b'<testsuite><testcase classname="s" name="n"/><testcase classname="s" name="n"><failure/></testcase></testsuite>'
    path = tmp_path / "duplicate.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("junit.xml", xml)
    cases, duplicates, errors = ci_measure.read_artifact_cases(
        [{"name": path.name, "path": path}]
    )
    assert cases[("s", "n", "")] == "passed"
    assert duplicates == ["s::n::"]
    assert errors == []


def test_missing_or_empty_artifacts_are_evidence_errors(tmp_path):
    cases, duplicates, errors = ci_measure.read_artifact_cases([])
    assert cases == {}
    assert duplicates == []
    assert errors

    path = tmp_path / "empty.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("junit.xml", b"<testsuite/>")
    _, _, errors = ci_measure.read_artifact_cases([{"name": path.name, "path": path}])
    assert "empty.zip: no non-empty JUnit testcase data found" in errors


def test_missing_shard_artifacts_match_only_exact_default_names():
    jobs = [
        {"name": "python-tests (1)"},
        {"name": "python-tests (12)"},
        {"name": "lint"},
        {"name": "other pytest diagnostics"},
    ]
    assert ci_measure.missing_default_shards(jobs, ["pytest-shard-1-1"])
    assert (
        ci_measure.missing_default_shards(jobs, ["pytest-shard-1-1", "pytest-shard-12"])
        == []
    )
    assert (
        ci_measure.missing_default_shards(jobs, ["pytest-shard-1", "pytest-shard-12-1"])
        == []
    )
    assert ci_measure.missing_default_shards(
        jobs, ["pytest-shard-1", "pytest-shard-120"]
    ) == ["python-tests (12)"]


def test_download_artifact_streams_api_stdout_and_retains_name(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ci_measure,
        "gh_json",
        lambda *args, **kwargs: [
            {"id": 9876, "name": "pytest-shard-3", "archive_download_url": "unused"},
        ],
    )
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=b"zip bytes", stderr=b"")

    monkeypatch.setattr(ci_measure.subprocess, "run", run)
    artifacts, errors = ci_measure.download_artifacts(
        "owner/repo", "42", "pytest-shard-*", tmp_path
    )

    assert errors == []
    assert artifacts[0]["name"] == "pytest-shard-3"
    assert artifacts[0]["path"].read_bytes() == b"zip bytes"
    assert calls == [["gh", "api", "repos/owner/repo/actions/artifacts/9876/zip"]]


def test_download_error_identifies_expired_listed_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ci_measure,
        "gh_json",
        lambda *args, **kwargs: [{"id": 77, "name": "pytest-shard-1", "expired": True}],
    )
    monkeypatch.setattr(
        ci_measure.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 1, stdout=b"", stderr=b"Not Found"
        ),
    )
    artifacts, errors = ci_measure.download_artifacts(
        "owner/repo", "42", "pytest-shard-*", tmp_path
    )
    assert artifacts == []
    assert "artifact pytest-shard-1 is listed but expired" in errors[0]
    assert "GitHub download failed: Not Found" in errors[0]


def test_incomplete_job_makes_comparison_unavailable():
    evidence = {
        "run_id": "1",
        "cases": {},
        "duplicates": [],
        "errors": ["run has incomplete jobs; stable test comparison is unavailable"],
        "artifact_count": 0,
        "outcome_counts": {},
    }
    result = ci_measure.compare_evidence([evidence, {**evidence, "run_id": "2"}], "1")
    assert result["comparisons"][0]["matches"] is False
    assert result["errors"]


def test_gh_paginate_slurp_flattens_api_page_objects(monkeypatch):
    pages = [
        {"jobs": [{"id": 1}, {"id": 2}], "total_count": 4},
        {"jobs": [{"id": 3}, {"id": 4}], "total_count": 4},
    ]

    def run(command, **kwargs):
        assert command[:4] == ["gh", "api", "--paginate", "--slurp"]
        return subprocess.CompletedProcess(
            command, 0, stdout=json.dumps(pages), stderr=""
        )

    monkeypatch.setattr(ci_measure.subprocess, "run", run)
    assert ci_measure.gh_json("jobs?per_page=2", payload_key="jobs") == [
        {"id": 1},
        {"id": 2},
        {"id": 3},
        {"id": 4},
    ]


def test_fetch_run_rejects_incomplete_metadata(monkeypatch):
    monkeypatch.setattr(
        ci_measure,
        "gh_json",
        lambda *args, **kwargs: {
            "run_attempt": 1,
            "status": "in_progress",
            "event": "push",
        },
    )
    try:
        ci_measure.fetch_run("owner/repo", "123")
    except RuntimeError as exc:
        assert "incomplete" in str(exc)
    else:
        raise AssertionError("incomplete run was accepted")


@pytest.mark.parametrize(
    "repo", ["../repo", "owner/../repo", "owner/repo/extra", "owner/名"]
)
def test_invalid_repo_is_rejected_before_gh(repo, monkeypatch):
    monkeypatch.setattr(
        ci_measure.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("gh should not be invoked"),
    )
    with pytest.raises(SystemExit):
        ci_measure.main([repo, "1"])


@pytest.mark.parametrize("run_id", ["0", "-2", "１２３", "1/2"])
def test_invalid_run_id_is_rejected_before_gh(run_id, monkeypatch):
    monkeypatch.setattr(
        ci_measure.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("gh should not be invoked"),
    )
    with pytest.raises(SystemExit):
        ci_measure.main(["owner/repo", run_id])


def test_rerun_error_identifies_latest_attempt(monkeypatch):
    monkeypatch.setattr(
        ci_measure,
        "gh_json",
        lambda *args, **kwargs: {
            "run_attempt": 2,
            "status": "completed",
            "event": "push",
        },
    )
    with pytest.raises(RuntimeError, match="attempt 2.*attempt 1"):
        ci_measure.fetch_run("owner/repo", "123")
