"""Read-only GitHub Actions run timing and pytest artifact comparison."""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any


def valid_repo(value: str) -> str:
    parts = value.split("/")
    if len(parts) != 2 or any(
        part in ("", ".", "..")
        or not re.fullmatch(r"[A-Za-z0-9_.-]+", part, flags=re.ASCII)
        for part in parts
    ):
        raise argparse.ArgumentTypeError("repo must be OWNER/REPO path components")
    return value


def valid_run_id(value: str) -> str:
    if not re.fullmatch(r"[0-9]+", value, flags=re.ASCII) or int(value) <= 0:
        raise argparse.ArgumentTypeError("run ID must be a positive ASCII integer")
    return value


def parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def seconds_between(start: str | None, end: str | None) -> float | None:
    first, last = parse_time(start), parse_time(end)
    return round((last - first).total_seconds(), 3) if first and last else None


def summarize_run(run: dict[str, Any], jobs: list[dict[str, Any]]) -> dict[str, Any]:
    completed_jobs = [job for job in jobs if job.get("completed_at")]
    last_job = (
        max(completed_jobs, key=lambda job: datetime.fromisoformat(job["completed_at"]))
        if completed_jobs
        else None
    )
    details = []
    execution_sum = 0.0
    for job in jobs:
        started, completed = job.get("started_at"), job.get("completed_at")
        duration = seconds_between(started, completed)
        if duration is not None:
            execution_sum += max(0, duration)
        details.append(
            {
                "id": job.get("id"),
                "name": job.get("name"),
                "conclusion": job.get("conclusion"),
                "status": job.get("status"),
                "created_at": job.get("created_at"),
                "started_at": started,
                "completed_at": completed,
                "queue_seconds": seconds_between(job.get("created_at"), started),
                "execution_seconds": duration,
            }
        )
    return {
        "run_id": run.get("id"),
        "attempt": run.get("run_attempt", 1),
        "url": run.get("html_url"),
        "event": run.get("event"),
        "conclusion": run.get("conclusion"),
        "created_at": run.get("created_at"),
        "last_job": last_job.get("name") if last_job else None,
        "last_job_at": last_job.get("completed_at") if last_job else None,
        "wall_seconds": seconds_between(
            run.get("created_at"), last_job.get("completed_at")
        )
        if last_job
        else None,
        "job_execution_seconds": round(execution_sum, 3),
        "skipped_jobs": [
            {"name": job.get("name"), "status": job.get("status")}
            for job in jobs
            if job.get("conclusion") == "skipped"
        ],
        "jobs": details,
    }


def testcase_results(
    root: ET.Element,
) -> tuple[dict[tuple[str, str, str], str], list[str]]:
    cases: dict[tuple[str, str, str], str] = {}
    duplicates: list[str] = []
    for case in root.iter("testcase"):
        identity = (
            case.get("classname", ""),
            case.get("name", ""),
            case.get("file", ""),
        )
        outcome = "passed"
        for child in case:
            if child.tag in ("failure", "error"):
                outcome = child.tag
                break
            if child.tag == "skipped":
                outcome = "skipped"
        if identity in cases:
            duplicates.append("::".join(identity))
        else:
            cases[identity] = outcome
    return cases, duplicates


def outcome_counts(cases: dict[tuple[str, str, str], str]) -> dict[str, int]:
    return dict(sorted(Counter(cases.values()).items()))


def compare_cases(
    reference: dict[tuple[str, str, str], str],
    candidate: dict[tuple[str, str, str], str],
) -> dict[str, Any]:
    missing = sorted("::".join(key) for key in reference.keys() - candidate.keys())
    added = sorted("::".join(key) for key in candidate.keys() - reference.keys())
    changed = [
        {
            "testcase": "::".join(key),
            "expected": reference[key],
            "actual": candidate[key],
        }
        for key in sorted(reference.keys() & candidate.keys())
        if reference[key] != candidate[key]
    ]
    return {
        "missing": missing,
        "added": added,
        "changed": changed,
        "matches": not missing and not added and not changed,
    }


def gh_json(*args: str, payload_key: str | None = None) -> Any:
    command = ["gh", "api"]
    if payload_key:
        command.extend(["--paginate", "--slurp"])
    command.extend(args)
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"gh api {' '.join(args)} failed")
    payload = json.loads(result.stdout)
    if payload_key:
        if not isinstance(payload, list):
            return payload
        return [item for page in payload for item in page.get(payload_key, [])]
    return payload


def fetch_run(repo: str, run_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    base = f"repos/{repo}/actions/runs/{run_id}"
    run = gh_json(base)
    if run.get("run_attempt", 1) != 1:
        raise RuntimeError(
            f"run {run_id} is on attempt {run.get('run_attempt')}; refusing to report latest-attempt timing as attempt 1"
        )
    if run.get("status") != "completed":
        raise RuntimeError(
            f"run {run_id} is incomplete (status {run.get('status')!r}); refusing to report canonical timing"
        )
    if run.get("event") not in ("push", "pull_request"):
        raise RuntimeError(
            f"run {run_id} event {run.get('event')!r} is not push or pull_request"
        )
    jobs = gh_json(f"{base}/attempts/1/jobs?per_page=100", payload_key="jobs")
    return run, jobs


def download_artifacts(
    repo: str, run_id: str, pattern: str, directory: Path
) -> tuple[list[dict[str, Any]], list[str]]:
    artifacts = gh_json(
        f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100",
        payload_key="artifacts",
    )
    selected = [
        artifact
        for artifact in artifacts
        if fnmatch.fnmatch(artifact.get("name", ""), pattern)
    ]
    downloaded: list[dict[str, Any]] = []
    errors: list[str] = []
    for artifact in selected:
        target = directory / f"{run_id}-{artifact['id']}.zip"
        result = subprocess.run(
            ["gh", "api", f"repos/{repo}/actions/artifacts/{artifact['id']}/zip"],
            check=False,
            capture_output=True,
        )
        if result.returncode:
            message = result.stderr.decode(errors="replace").strip()
            availability = (
                "expired" if artifact.get("expired") else "unavailable or expired"
            )
            errors.append(
                f"artifact {artifact['name']} is listed but {availability}; "
                f"GitHub download failed: {message}"
            )
            continue
        target.write_bytes(result.stdout)
        downloaded.append({"name": artifact["name"], "path": target})
    return downloaded, errors


def read_artifact_cases(
    artifacts: Iterable[dict[str, Any]],
) -> tuple[dict[tuple[str, str, str], str], list[str], list[str]]:
    aggregate: dict[tuple[str, str, str], str] = {}
    duplicates: list[str] = []
    errors: list[str] = []
    for artifact in artifacts:
        name, path = artifact["name"], artifact["path"]
        local: dict[tuple[str, str, str], str] = {}
        xml_count = 0
        try:
            with zipfile.ZipFile(path) as archive:
                for member in archive.namelist():
                    if not member.lower().endswith(".xml"):
                        continue
                    xml_count += 1
                    root = ET.fromstring(archive.read(member))
                    current, repeated = testcase_results(root)
                    duplicates.extend(repeated)
                    for identity, outcome in current.items():
                        if identity in local:
                            duplicates.append("::".join(identity))
                        else:
                            local[identity] = outcome
        except (OSError, zipfile.BadZipFile, ET.ParseError) as exc:
            errors.append(f"{name}: {exc}")
            continue
        if xml_count == 0 or not local:
            errors.append(f"{name}: no non-empty JUnit testcase data found")
        for identity, outcome in local.items():
            if identity in aggregate:
                duplicates.append("::".join(identity))
            else:
                aggregate[identity] = outcome
    if not artifacts:
        errors.append("no matching artifacts found")
    return aggregate, sorted(set(duplicates)), errors


def missing_default_shards(
    jobs: list[dict[str, Any]], artifact_names: list[str]
) -> list[str]:
    expected = {
        job["name"]
        for job in jobs
        if job.get("name", "").startswith("python-tests (")
        and job["name"].endswith(")")
    }
    available = set(artifact_names)
    missing = []
    for job_name in expected:
        shard = job_name.removeprefix("python-tests (").removesuffix(")")
        if not ({f"pytest-shard-{shard}", f"pytest-shard-{shard}-1"} & available):
            missing.append(job_name)
    return sorted(missing)


def compare_run_evidence(
    repo: str, run_id: str, jobs: list[dict[str, Any]], pattern: str, directory: Path
) -> dict[str, Any]:
    artifacts, errors = download_artifacts(repo, run_id, pattern, directory)
    cases, duplicates, parse_errors = read_artifact_cases(artifacts)
    if pattern == "pytest-shard-*":
        missing = missing_default_shards(
            jobs, [artifact["name"] for artifact in artifacts]
        )
        if missing:
            errors.append(
                "pytest shard jobs lack matching artifacts: " + ", ".join(missing)
            )
    if any(job.get("status") != "completed" for job in jobs):
        errors.append("run has incomplete jobs; stable test comparison is unavailable")
    return {
        "run_id": run_id,
        "cases": cases,
        "duplicates": duplicates,
        "errors": errors + parse_errors,
        "artifact_count": len(artifacts),
        "outcome_counts": outcome_counts(cases),
    }


def compare_evidence(
    evidence: list[dict[str, Any]], baseline_id: str
) -> dict[str, Any]:
    baseline = evidence[0]
    comparisons = []
    for item in evidence[1:]:
        comparison = compare_cases(baseline["cases"], item["cases"])
        comparison.update(
            {
                "run_id": item["run_id"],
                "duplicate_testcases": item["duplicates"],
                "evidence_errors": item["errors"],
                "artifact_count": item["artifact_count"],
                "outcome_counts": item["outcome_counts"],
            }
        )
        if (
            baseline["duplicates"]
            or item["duplicates"]
            or baseline["errors"]
            or item["errors"]
        ):
            comparison["matches"] = False
        comparisons.append(comparison)
    errors = []
    for item in evidence:
        if item["duplicates"] or item["errors"]:
            errors.append(
                f"run {item['run_id']} has invalid or unavailable test evidence"
            )
    return {
        "baseline_run_id": baseline_id,
        "baseline_outcome_counts": baseline["outcome_counts"],
        "baseline_duplicate_testcases": baseline["duplicates"],
        "baseline_evidence_errors": baseline["errors"],
        "comparisons": comparisons,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=valid_repo, help="GitHub repository as OWNER/REPO")
    parser.add_argument(
        "run_ids",
        nargs="+",
        type=valid_run_id,
        help="GitHub Actions run IDs, ordered for comparison",
    )
    parser.add_argument("--compare-tests", action="store_true")
    parser.add_argument("--artifact-pattern", default="pytest-shard-*")
    args = parser.parse_args(argv)
    output: dict[str, Any] = {"runs": [], "comparison": None, "errors": []}
    try:
        fetched = [fetch_run(args.repo, run_id) for run_id in args.run_ids]
        output["runs"] = [summarize_run(run, jobs) for run, jobs in fetched]
        if args.compare_tests:
            if len(fetched) < 2:
                raise RuntimeError("--compare-tests requires at least two run IDs")
            with tempfile.TemporaryDirectory(prefix="ci-measure-") as temporary:
                evidence = [
                    compare_run_evidence(
                        args.repo, run_id, jobs, args.artifact_pattern, Path(temporary)
                    )
                    for run_id, (_, jobs) in zip(args.run_ids, fetched)
                ]
                output["comparison"] = compare_evidence(evidence, args.run_ids[0])
                output["errors"].extend(output["comparison"].pop("errors"))
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        output["errors"].append(str(exc))
    print(json.dumps(output, indent=2, sort_keys=True))
    mismatch = output["comparison"] and any(
        not item["matches"] for item in output["comparison"]["comparisons"]
    )
    return 1 if output["errors"] or mismatch else 0


if __name__ == "__main__":
    raise SystemExit(main())
