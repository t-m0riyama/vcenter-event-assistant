"""CI のローカル実行計画を外部コマンドなしで検証する。"""

import shlex
import tomllib
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest

from scripts import ci_local, ci_postgres_local


PYTEST_JOBS = ("python-tests", "auth-postgres", "data-postgres")


@pytest.fixture(autouse=True)
def isolated_lock(monkeypatch, tmp_path):
    """ci_local の中で流れるこのテストが、外側の ci_local の排他に当たらないようにする。"""
    monkeypatch.setenv(ci_postgres_local.LOCK_ENV, str(tmp_path / "ci-local.lock"))


def test_frontend_lint_matches_ci_unit_test_conditions():
    steps = ci_postgres_local.load_workflow()["jobs"]["frontend-unit"]["steps"]
    lint = next(step for step in steps if step.get("run") == "npm run lint")
    test = next(step for step in steps if step.get("run") == "npm run test")
    install = next(step for step in steps if step.get("run") == "npm ci")
    assert lint["if"] == test["if"] == install["if"]
    assert lint["working-directory"] == test["working-directory"] == install["working-directory"] == "frontend"
    assert steps.index(install) < steps.index(lint)


@pytest.mark.parametrize("xdist", [True, False])
def test_workflow_commands_and_exclusions(xdist):
    workflow = ci_postgres_local.load_workflow()
    steps = ci_local.workflow_steps(workflow, xdist=xdist)
    assert not [step for step in steps if step.unclassified]
    runnable = [step for step in steps if not step.exclusion]
    ruff, mypy, pytest_step, lint, unit, e2e, *postgres = runnable
    assert ruff.run.startswith("uv run ruff check")
    assert mypy.run == "uv run mypy"
    assert pytest_step.run == "uv run python -m pytest --durations=30" + (" -n auto --dist loadfile" if xdist else "")
    assert pytest_step.env == {"VEA_REQUIRE_LOOPBACK": "1"}
    assert [step.run for step in (lint, unit, e2e)] == ["npm run lint", "npm run test", "npm run e2e"]
    assert all(step.directory == "frontend" for step in (lint, unit, e2e))
    assert e2e.env == {"CI": "true", "VEA_REQUIRE_LOOPBACK": "1"}
    postgres_steps = ci_postgres_local.postgres_steps(workflow, ci_postgres_local.DEFAULT_PORT)
    assert [(step.job, step.env) for step in postgres] == [
        (step.job, {**workflow["env"], **step.env}) for step in postgres_steps
    ]
    if xdist:
        assert [step.run for step in postgres] == [step.run for step in postgres_steps]
    else:
        # xdist を読み込めない環境では、並列の引数だけを外す（残すと pytest が引数の誤りで止まる）。
        assert [shlex.split(step.run) for step in postgres] == [
            shlex.split(step.run.replace(" -n 4 --dist loadfile", "")) for step in postgres_steps
        ]

    excluded = {(step.job, step.name) for step in steps if step.exclusion}
    assert {
        ("python-tests", "actions/checkout@v4"),
        ("python-checks", "Sync Python dependencies"),
        ("python-checks", "Build and verify the plugin API package"),
        ("frontend-unit", "Install frontend dependencies"),
        ("e2e", "Install frontend dependencies"),
        ("e2e", "Read the locked Playwright version"),
        ("e2e", "Cache Playwright Chromium"),
        ("e2e", "Limit apt waits"),
        ("e2e", "Install OS dependencies for Chromium"),
        ("e2e", "Download Playwright Chromium"),
        ("plugin-compose", "Verify plugin service isolation"),
        *((job, f"Disk space {when} tests") for job in PYTEST_JOBS for when in ("before", "after")),
    } <= excluded


@pytest.mark.parametrize("job", PYTEST_JOBS)
def test_disk_space_is_recorded_around_every_pytest_step_without_deciding_the_result(job):
    steps = ci_postgres_local.load_workflow()["jobs"][job]["steps"]
    before, after = ([step for step in steps if step.get("name") == f"Disk space {when} tests"] for when in ("before", "after"))
    assert len(before) == len(after) == 1
    assert before[0]["run"] == after[0]["run"] and before[0]["run"].startswith("df -h ")
    assert before[0]["continue-on-error"] is after[0]["continue-on-error"] is True
    assert after[0]["if"] == "always()" and "if" not in before[0]
    tests = [index for index, step in enumerate(steps) if "pytest" in step.get("run", "") and step not in (before[0], after[0])]
    assert tests and steps.index(before[0]) < tests[0] and tests[-1] < steps.index(after[0])


@pytest.mark.parametrize("when", ["before", "after"])
def test_command_added_to_a_disk_space_step_is_unclassified(when):
    workflow = ci_postgres_local.load_workflow()
    step = next(step for step in workflow["jobs"]["python-tests"]["steps"] if step.get("name") == f"Disk space {when} tests")
    step["run"] = step["run"].rstrip() + "\nuv run new-check\n"
    steps = ci_local.workflow_steps(workflow, xdist=True)
    assert [step.name for step in steps if step.unclassified] == [f"Disk space {when} tests"]


def test_only_and_skip_list_selected_jobs_without_running(monkeypatch, capsys):
    runner = Mock()
    monkeypatch.setattr(ci_local.subprocess, "run", runner)
    assert ci_local.main(["--list", "--only", "frontend-unit,e2e", "--skip", "e2e"]) == 0
    out = capsys.readouterr().out
    assert "npm run lint" in out and "npm run test" in out
    assert "除外 frontend-unit / Install frontend dependencies" in out
    assert "e2e" not in out and "python-tests" not in out
    runner.assert_not_called()


def test_run_reports_each_result(monkeypatch, capsys):
    runner = Mock(side_effect=[CompletedProcess([], 4), CompletedProcess([], 0)])
    monkeypatch.setattr(ci_local.subprocess, "run", runner)
    assert ci_local.main(["--only", "frontend-unit"]) == 1
    result = capsys.readouterr()
    assert "結果\n失敗（終了コード 4） frontend-unit / Lint\n成功 frontend-unit / Unit tests" in result.out
    assert [call.args[0][-1] for call in runner.call_args_list] == ["npm run lint", "npm run test"]


@pytest.mark.parametrize("step", [
    {"name": "New check", "run": "npm run new-check"},
    {"uses": "./.github/actions/new-check"},
    {"uses": "actions/checkout-extra@v4"},
])
@pytest.mark.parametrize("list_only", [True, False])
def test_unknown_steps_fail_before_running_any_command(monkeypatch, capsys, step, list_only):
    workflow = ci_postgres_local.load_workflow()
    workflow["jobs"]["e2e"]["steps"].append(step)
    monkeypatch.setattr(ci_postgres_local, "load_workflow", lambda: workflow)
    runner = Mock()
    monkeypatch.setattr(ci_local.subprocess, "run", runner)

    argv = ["--only", "frontend-unit"] + (["--list"] if list_only else [])
    assert ci_local.main(argv) == 1
    result = capsys.readouterr()
    assert "警告: 未分類の手順 e2e" in result.err
    assert next(iter(step.values())) in result.err
    runner.assert_not_called()


@pytest.mark.parametrize("name", [
    "Read the locked Playwright version",
    "Limit apt waits",
    "Install OS dependencies for Chromium",
    "Download Playwright Chromium",
    "E2E",
])
def test_command_added_to_a_known_e2e_step_is_unclassified(name):
    """知っている手順の末尾に足した検査を、準備や E2E の一部とみなして黙って省かない。"""
    workflow = ci_postgres_local.load_workflow()
    step = next(step for step in workflow["jobs"]["e2e"]["steps"] if step.get("name") == name)
    step["run"] = step["run"].rstrip() + "\nnpm run new-check\n"
    steps = ci_local.workflow_steps(workflow, xdist=True)
    assert [step.name for step in steps if step.unclassified] == [name]


@pytest.mark.parametrize("allow_skip", [True, False])
def test_loopback_skip_requires_opt_in(monkeypatch, capsys, allow_skip):
    runner = Mock(return_value=CompletedProcess([], 0))
    monkeypatch.setattr(ci_local.subprocess, "run", runner)
    monkeypatch.setenv("VEA_REQUIRE_LOOPBACK", "9")
    argv = ["--only", "python-tests"] + (["--allow-loopback-skip"] if allow_skip else [])
    assert ci_local.main(argv) == 0
    env = runner.call_args.kwargs["env"]
    result = capsys.readouterr().out.split("結果\n", 1)[1]
    if allow_skip:
        assert "VEA_REQUIRE_LOOPBACK" not in env
        assert "待ち受けのテストを飛ばす設定" in result
    else:
        assert env["VEA_REQUIRE_LOOPBACK"] == "1"
        assert "待ち受けのテストを飛ばす設定" not in result


@pytest.mark.parametrize("list_only", [True, False])
def test_only_an_excluded_job_fails_without_running(monkeypatch, capsys, list_only):
    runner = Mock()
    monkeypatch.setattr(ci_local.subprocess, "run", runner)
    argv = ["--only", "plugin-compose"] + (["--list"] if list_only else [])
    assert ci_local.main(argv) == 1
    result = capsys.readouterr()
    assert "何も実行しませんでした（plugin-compose）" in result.err
    if list_only:
        assert "除外 plugin-compose / Verify plugin service isolation" in result.out
    runner.assert_not_called()


def test_ci_ruff_covers_scripts_and_root_conftest():
    steps = ci_postgres_local.load_workflow()["jobs"]["python-checks"]["steps"]
    ruff = next(shlex.split(step["run"]) for step in steps if step.get("name") == "Ruff")
    assert {"scripts", "conftest.py"} <= set(ruff)



def test_mypy_covers_scripts():
    with (ci_postgres_local.REPOSITORY_ROOT / "pyproject.toml").open("rb") as config:
        mypy = tomllib.load(config)["tool"]["mypy"]
    assert "scripts" in mypy["files"]
    assert mypy["explicit_package_bases"] is True


@pytest.mark.skipif(ci_postgres_local.fcntl is None, reason="flock の無い環境では排他を取らない")
def test_second_run_stops_before_running_any_command(monkeypatch, capsys):
    runner = Mock()
    monkeypatch.setattr(ci_local, "run_steps", runner)
    with ci_postgres_local.exclusive_run(ci_postgres_local.lock_path()) as owner:
        assert owner is None
        assert ci_local.main(["--only", "python-checks"]) == ci_postgres_local.LOCKED_EXIT
    runner.assert_not_called()
    err = capsys.readouterr().err
    assert "が実行中です" in err
    assert f"PID {ci_local.os.getpid()}" in err


def test_list_does_not_wait_for_a_running_ci_local(monkeypatch):
    monkeypatch.setattr(ci_local.subprocess, "run", Mock())
    with ci_postgres_local.exclusive_run(ci_postgres_local.lock_path()):
        assert ci_local.main(["--list", "--only", "python-checks"]) == 0


def test_lock_is_released_after_a_run(monkeypatch):
    monkeypatch.setattr(ci_local, "run_steps", Mock(return_value=0))
    assert ci_local.main(["--only", "python-checks"]) == 0
    with ci_postgres_local.exclusive_run(ci_postgres_local.lock_path()) as owner:
        assert owner is None


def test_lock_lives_outside_tmpdir(monkeypatch, tmp_path):
    """TMPDIR を替える環境（サンドボックスなど）からでも同じロックを取る。"""
    monkeypatch.delenv(ci_postgres_local.LOCK_ENV)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    assert ci_postgres_local.lock_path() == ci_postgres_local.Path.home() / ".cache" / "vcenter-event-assistant" / "ci-local.lock"


@pytest.mark.skipif(ci_postgres_local.fcntl is None, reason="flock の無い環境では排他を取らない")
def test_lock_directory_is_created(monkeypatch, tmp_path):
    monkeypatch.setenv(ci_postgres_local.LOCK_ENV, str(tmp_path / "missing" / "ci-local.lock"))
    with ci_postgres_local.exclusive_run(ci_postgres_local.lock_path()) as owner:
        assert owner is None


@pytest.mark.parametrize("allow_skip", [True, False])
def test_docker_skip_requires_opt_in(monkeypatch, capsys, allow_skip):
    """Docker に届かないとき、opt-in なら PostgreSQL の手順をスキップと書き、終了コードに数えない。"""
    runner = Mock(return_value=CompletedProcess([], 0))
    monkeypatch.setattr(ci_local.subprocess, "run", runner)
    monkeypatch.setattr(ci_postgres_local, "docker_reachable", Mock(return_value=False))
    ensure = Mock(side_effect=RuntimeError("permission denied"))
    monkeypatch.setattr(ci_postgres_local, "ensure_container", ensure)
    argv = ["--only", "frontend-unit,auth-postgres"] + (["--allow-docker-skip"] if allow_skip else [])

    assert ci_local.main(argv) == (0 if allow_skip else 1)
    result = capsys.readouterr().out.split("結果\n", 1)[1]
    assert "成功 frontend-unit / Lint" in result
    if allow_skip:
        ensure.assert_not_called()
        assert f"{ci_local.DOCKER_SKIPPED} auth-postgres /" in result
        assert "PostgreSQL の手順を流していません（--allow-docker-skip）" in result
        assert "失敗" not in result
    else:
        ensure.assert_called_once()
        assert "失敗（PostgreSQL を起動できません） auth-postgres /" in result
        assert "--allow-docker-skip" not in result
    assert all("auth-postgres" not in str(call.args[0]) for call in runner.call_args_list)


def test_docker_skip_runs_postgres_when_docker_is_reachable(monkeypatch, capsys):
    """Docker に届くときは、opt-in でも PostgreSQL の手順を流す。"""
    runner = Mock(return_value=CompletedProcess([], 0))
    monkeypatch.setattr(ci_local.subprocess, "run", runner)
    monkeypatch.setattr(ci_postgres_local, "docker_reachable", Mock(return_value=True))
    ensure = Mock()
    monkeypatch.setattr(ci_postgres_local, "ensure_container", ensure)

    assert ci_local.main(["--only", "auth-postgres", "--allow-docker-skip"]) == 0
    ensure.assert_called_once()
    result = capsys.readouterr().out.split("結果\n", 1)[1]
    assert ci_local.DOCKER_SKIPPED not in result and "成功 auth-postgres /" in result


def test_docker_skip_fails_when_every_step_is_skipped(monkeypatch, capsys):
    """PostgreSQL の手順だけを選び、すべてスキップになったときは、何も確かめていないので 1 を返す。"""
    monkeypatch.setattr(ci_local.subprocess, "run", Mock())
    monkeypatch.setattr(ci_postgres_local, "docker_reachable", Mock(return_value=False))
    monkeypatch.setattr(ci_postgres_local, "ensure_container", Mock())

    assert ci_local.main(["--only", "auth-postgres", "--allow-docker-skip"]) == 1
    assert "流した手順が 1 つもありません" in capsys.readouterr().out


def test_docker_skip_still_fails_when_container_does_not_start(monkeypatch, capsys):
    """Docker に届くのにコンテナが起動しないのは本当の失敗なので、opt-in でも失敗にする。"""
    monkeypatch.setattr(ci_local.subprocess, "run", Mock(return_value=CompletedProcess([], 0)))
    monkeypatch.setattr(ci_postgres_local, "docker_reachable", Mock(return_value=True))
    monkeypatch.setattr(ci_postgres_local, "ensure_container", Mock(side_effect=RuntimeError("boom")))

    assert ci_local.main(["--only", "auth-postgres", "--allow-docker-skip"]) == 1
    result = capsys.readouterr().out.split("結果\n", 1)[1]
    assert ci_local.DOCKER_SKIPPED not in result and "失敗" in result


def test_without_docker_skip_does_not_probe_docker(monkeypatch):
    """opt-in なしでは docker info を呼ばず、従来どおりコンテナの起動から始める。"""
    monkeypatch.setattr(ci_local.subprocess, "run", Mock(return_value=CompletedProcess([], 0)))
    probe = Mock(return_value=False)
    monkeypatch.setattr(ci_postgres_local, "docker_reachable", probe)
    monkeypatch.setattr(ci_postgres_local, "ensure_container", Mock())

    assert ci_local.main(["--only", "auth-postgres"]) == 0
    probe.assert_not_called()
