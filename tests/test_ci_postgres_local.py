"""CI の PostgreSQL の手順を手元で流すスクリプトのテスト。"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

import scripts.ci_postgres_local as ci_postgres_local
from scripts.pytest_ci_shard import _case_files, _read_profile


def test_reads_postgres_steps_from_the_real_workflow():
    """ci.yml の PostgreSQL の手順を取り出し、ポートの式を手元のポートに置き換える。"""
    workflow = ci_postgres_local.load_workflow()
    steps = ci_postgres_local.postgres_steps(workflow, 55432)

    assert steps
    for step in steps:
        assert step.run.startswith("uv run")
        assert "${{" not in step.run and "PYTEST_SHARD" not in step.run
        assert all("${{" not in value for value in step.env.values())
        assert any("127.0.0.1:55432" in value for value in step.env.values())
    # 認証の手順は別の環境変数で URL を受け取るので、それも取り出す。
    assert {key for step in steps for key in step.env} >= {"VEA_TEST_POSTGRES_URL", "VEA_TEST_AUTH_POSTGRES_URL"}

    service = ci_postgres_local.postgres_service(workflow)
    assert service.image.startswith("postgres:")
    assert (service.user, service.password, service.database) == ("vea_ci", "vea_ci", "vea_ci")


def test_published_ports_reads_docker_port_output():
    assert ci_postgres_local.published_ports("0.0.0.0:55432\n[::]:55432\n") == {55432}
    assert ci_postgres_local.published_ports("") == set()


def test_rejects_a_running_container_published_on_another_port(monkeypatch):
    """既定のポートで残したコンテナを、別のポートの指定で使わない。"""
    calls = []

    def fake_docker(*args, check=True):
        calls.append(args)
        outputs = {"ps": f"{ci_postgres_local.CONTAINER}\n", "port": "0.0.0.0:55432\n[::]:55432\n"}
        return subprocess.CompletedProcess(args, 0, stdout=outputs.get(args[0], ""), stderr="")

    monkeypatch.setattr(ci_postgres_local, "_docker", fake_docker)
    service = ci_postgres_local.PostgresService("postgres:16-alpine", "u", "p", "d")

    with pytest.raises(RuntimeError, match="6000"):
        ci_postgres_local.ensure_container(service, 6000)
    assert [call[0] for call in calls] == ["ps", "port"]

    calls.clear()
    ci_postgres_local.ensure_container(service, 55432)
    assert [call[0] for call in calls] == ["ps", "port", "exec"]


def test_skips_steps_that_do_not_use_the_postgres_service():
    workflow = {
        "jobs": {
            "python": {"steps": [{"run": "uv run pytest", "env": {"X": "1"}}]},
            "db": {
                "services": {"postgres": {"image": "postgres:16", "env": {
                    "POSTGRES_USER": "u", "POSTGRES_PASSWORD": "p", "POSTGRES_DB": "d",
                }}},
                "steps": [
                    {"uses": "actions/checkout@v4"},
                    {"run": "uv sync --locked"},
                    {
                        "name": "Postgres tests",
                        "run": "uv run pytest -k postgres\n",
                        "env": {"URL": "postgresql://u:p@127.0.0.1:${{ job.services.postgres.ports['5432'] }}/d"},
                    },
                ],
            },
        }
    }

    steps = ci_postgres_local.postgres_steps(workflow, 6000)

    assert steps == [
        ci_postgres_local.PostgresStep(
            job="db",
            name="Postgres tests",
            run="uv run pytest -k postgres",
            env={"URL": "postgresql://u:p@127.0.0.1:6000/d"},
        )
    ]


def test_sharded_step_runs_whole_locally():
    """CI で分けた手順も、手元では分けずに 1 回で全部流す。"""
    step = {
        "name": "Sharded",
        "run": 'uv run python -m pytest -p scripts.pytest_ci_shard --ci-shard "${PYTEST_SHARD}/3" '
        "--ci-shard-timings scripts/t.json -q -n 4 a.py -k postgres",
        "env": {
            "PYTEST_SHARD": "${{ matrix.shard }}",
            "URL": "postgresql://u:p@127.0.0.1:${{ job.services.postgres.ports['5432'] }}/d",
        },
    }
    workflow = {"jobs": {"db": {"services": {"postgres": {}}, "steps": [step]}}}

    assert ci_postgres_local.postgres_steps(workflow, 6000) == [
        ci_postgres_local.PostgresStep(
            job="db", name="Sharded", run="uv run python -m pytest -q -n 4 a.py -k postgres",
            env={"URL": "postgresql://u:p@127.0.0.1:6000/d"},
        )
    ]


def test_sharded_jobs_run_every_shard():
    """matrix の番号と --ci-shard の分母がずれると、流れないテストが出る。"""
    jobs = ci_postgres_local.load_workflow()["jobs"]
    sharded = {}
    for name, job in jobs.items():
        for step in job["steps"]:
            if total := re.search(r'--ci-shard "\$\{PYTEST_SHARD\}/(\d+)"', step.get("run", "")):
                sharded[name] = int(total.group(1))
                assert step["env"]["PYTEST_SHARD"] == "${{ matrix.shard }}", name
                assert job["strategy"]["fail-fast"] is False, name
                assert job["strategy"]["matrix"] == {"shard": list(range(1, int(total.group(1)) + 1))}, name
    assert set(sharded) == {"python-tests", "data-postgres"}


def test_data_postgres_splits_the_heaviest_file_by_case():
    """この設定が外れても抜けは出ないが、重いファイルが 1 つのジョブに戻り、CI が黙って遅くなる。"""
    steps = ci_postgres_local.load_workflow()["jobs"]["data-postgres"]["steps"]
    run = next(step["run"] for step in steps if "PYTEST_SHARD" in step.get("env", {}))
    timings = re.search(r"--ci-shard-timings (\S+)", run)
    assert timings is not None
    profile = _read_profile(ci_postgres_local.REPOSITORY_ROOT / timings.group(1))
    assert _case_files(profile) == {"tests/services/alerting/test_baseline_unusual_alerts.py"}


# PostgreSQL の URL を受け取るテストの目印。conftest.py の incident_db は URL を代わりに読む。
_POSTGRES_MARKERS = ("VEA_TEST_POSTGRES_URL", "incident_db")


def _postgres_test_files() -> set[str]:
    root = ci_postgres_local.REPOSITORY_ROOT
    return {
        str(path.relative_to(root))
        for path in (root / "tests").rglob("test_*.py")
        if path.name != Path(__file__).name and any(marker in path.read_text() for marker in _POSTGRES_MARKERS)
    }


def test_every_postgres_test_file_runs_in_ci():
    """PostgreSQL の URL を読むテストファイルが、ci.yml の PostgreSQL の手順に載っている。

    載せ忘れると、PostgreSQL での確認は CI で一度も流れない（Issue #443 の集計のテストで起きた）。
    """
    runs = " ".join(step.run for step in ci_postgres_local.postgres_steps(ci_postgres_local.load_workflow(), 55432))
    missing = sorted(path for path in _postgres_test_files() if path not in runs)
    assert not missing, f".github/workflows/ci.yml の auth-postgres か data-postgres に足す: {missing}"


def test_postgres_steps_select_tests_only_by_the_postgres_keyword():
    """語を足して -k を絞ると、名前の合わない新しい PostgreSQL のテストが漏れる。"""
    for step in ci_postgres_local.postgres_steps(ci_postgres_local.load_workflow(), 55432):
        if "VEA_TEST_POSTGRES_URL" not in step.env:
            continue
        expression = re.search(r'-k\s+("[^"]*"|\S+)', step.run)
        assert expression is not None, step.name
        terms = expression.group(1).strip('"').split(" or ")
        assert "postgres" in terms and " and " not in expression.group(1), (step.name, expression.group(1))


def test_parallel_postgres_steps_can_use_a_database_per_worker():
    """作業プロセスごとに DB を分けるのは VEA_TEST_POSTGRES_URL だけなので、ほかの URL の手順は並列にしない。"""
    steps = ci_postgres_local.postgres_steps(ci_postgres_local.load_workflow(), 55432)
    parallel = [step for step in steps if " -n " in step.run]
    assert parallel
    for step in parallel:
        assert "VEA_TEST_POSTGRES_URL" in step.env and "--dist loadfile" in step.run, step.name


@pytest.mark.skipif(ci_postgres_local.fcntl is None, reason="flock の無い環境では排他を取らない")
def test_standalone_run_stops_while_ci_local_holds_the_lock(monkeypatch, tmp_path, capsys):
    """単独で流しても、ci_local の実行中は同じコンテナとポートに触らずに止まる。"""
    monkeypatch.setenv(ci_postgres_local.LOCK_ENV, str(tmp_path / "ci-local.lock"))
    run = pytest.fail
    monkeypatch.setattr(ci_postgres_local, "_run", lambda *args, **kwargs: run("排他を持たずに流した"))
    with ci_postgres_local.exclusive_run(ci_postgres_local.lock_path()):
        assert ci_postgres_local.main([]) == ci_postgres_local.LOCKED_EXIT
    assert "が実行中です" in capsys.readouterr().err
