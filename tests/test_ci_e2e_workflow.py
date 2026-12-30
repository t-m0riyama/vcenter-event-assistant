"""ci.yml の e2e ジョブの分け方・ブラウザのキャッシュ・apt の時間切れを、実行せずに確かめる。"""

import json
import re
import shutil
import subprocess
from typing import Any

import pytest

from scripts import ci_postgres_local

PATHS_GATE = "github.event_name == 'push' || steps.changes.outputs.e2e == 'true'"


def _job() -> dict[str, Any]:
    return ci_postgres_local.load_workflow()["jobs"]["e2e"]


def _index(fragment: str) -> int:
    """その文字列をコマンドかアクションに含む手順は、ちょうど 1 つである。"""
    steps = _job()["steps"]
    found = [i for i, step in enumerate(steps) if fragment in step.get("run", "") or fragment in step.get("uses", "")]
    assert len(found) == 1, (fragment, found)
    return found[0]


def _step(fragment: str) -> dict[str, Any]:
    return _job()["steps"][_index(fragment)]


def test_every_shard_runs_and_the_count_comes_from_the_matrix():
    """分母は matrix の数から取る。ほかの軸を足すと job-total が分母とずれ、流れないテストが出る。"""
    strategy = _job()["strategy"]
    assert strategy["fail-fast"] is False
    assert set(strategy["matrix"]) == {"shard"}
    shards = strategy["matrix"]["shard"]
    assert len(shards) > 1 and shards == list(range(1, len(shards) + 1))
    step = _step("npm run e2e")
    assert step["run"].strip() == 'npm run e2e -- --shard="${E2E_SHARD}/${E2E_SHARD_TOTAL}"'
    assert step["env"]["E2E_SHARD"] == "${{ matrix.shard }}"
    assert step["env"]["E2E_SHARD_TOTAL"] == "${{ strategy.job-total }}"


def test_preparation_does_not_depend_on_the_cache():
    """当たっても OS の依存（フォントなど）を入れ、ブラウザの取得も流す（中身の足りないキャッシュから直るように）。"""
    for step in _job()["steps"][2:]:
        assert step["if"] == PATHS_GATE, step


def test_a_stalled_or_failed_job_is_not_hidden():
    job = _job()
    assert job["timeout-minutes"] == 30
    assert "continue-on-error" not in job
    assert "continue-on-error" not in _step("npm run e2e")


def test_browser_cache_key_names_the_runner_and_the_locked_version():
    step = _step("actions/cache@")
    version_id = _step("GITHUB_OUTPUT")["id"]
    assert step["with"] == {
        "path": "~/.cache/ms-playwright",
        "key": f"playwright-chromium-{_job()['runs-on']}-${{{{ runner.arch }}}}-"
        f"${{{{ steps.{version_id}.outputs.version }}}}",
    }
    assert _index("GITHUB_OUTPUT") < _index("actions/cache@") < _index("npx playwright install chromium")


@pytest.mark.skipif(not (shutil.which("bash") and shutil.which("node")), reason="手順が bash と node を使う")
def test_version_step_writes_the_locked_playwright_version(tmp_path, monkeypatch):
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    frontend = ci_postgres_local.REPOSITORY_ROOT / "frontend"
    step = _step("GITHUB_OUTPUT")
    assert step["working-directory"] == "frontend"
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=frontend, check=True)
    lock = json.loads((frontend / "package-lock.json").read_text(encoding="utf-8"))
    locked = lock["packages"]["node_modules/@playwright/test"]["version"]
    assert output.read_text(encoding="utf-8") == f"version={locked}\n"


def test_apt_limits_are_set_before_installing_os_dependencies():
    config = _step("/etc/apt/apt.conf.d/")["run"]
    values = dict(re.findall(r'^(Acquire::\S+) "(\d+)";$', config, re.MULTILINE))
    assert values == {"Acquire::http::Timeout": "20", "Acquire::https::Timeout": "20", "Acquire::Retries": "3"}
    assert _index("/etc/apt/apt.conf.d/") < _index("npx playwright install-deps chromium")
    # 少しずつ届く遅い取得は apt の時間切れに掛からないので、手順の上限で止める。
    assert _step("npx playwright install-deps chromium")["timeout-minutes"] == 10
