"""ci.yml のチェックを手元で順に流す。実行前に --list で手順を確認できる。"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING or __package__:
    from . import ci_postgres_local as postgres
else:
    import ci_postgres_local as postgres

JOB_ORDER = ("python-checks", "python-tests", "frontend-unit", "e2e")
EXCLUDED_ACTIONS = {
    "actions/cache",
    "actions/checkout",
    "actions/setup-node",
    "actions/upload-artifact",
    "astral-sh/setup-uv",
    "dorny/paths-filter",
}
SETUP_RUNS = {
    "uv sync --all-groups",
    "uv sync --locked --all-groups",
    "npm ci",
    "npx playwright install-deps chromium",
    "npx playwright install chromium",
}
# 全文で比べる。手順に検査が足されたとき、準備とみなして黙って省かないため。
E2E_SETUP_RUNS = {
    """version="$(node -p 'require("./package-lock.json").packages["node_modules/@playwright/test"].version')"
echo "version=${version}" >> "$GITHUB_OUTPUT\"""",
    """sudo tee /etc/apt/apt.conf.d/99-ci-acquire <<'EOF'
Acquire::http::Timeout "20";
Acquire::https::Timeout "20";
Acquire::Retries "3";
EOF""",
}
# これも全文で比べる。
DISK_SPACE_RUN = """df -h || true
du -sh "${TMPDIR:-/tmp}"/pytest-of-* 2>/dev/null || echo "pytest の一時フォルダは無い\""""
E2E_SHARDED_RUN = 'npm run e2e -- --shard="${E2E_SHARD}/${E2E_SHARD_TOTAL}"'


@dataclass(frozen=True)
class Step:
    job: str
    name: str
    run: str
    directory: str = "."
    env: dict[str, str] = field(default_factory=dict)
    exclusion: str = ""
    unclassified: bool = False


def unshard(command: str, *, xdist: bool) -> str:
    args = iter(shlex.split(command))
    local_args: list[str] = []
    distribution = "loadfile"
    for arg in args:
        if arg in {"-p", "--ci-shard", "-n", "--dist"}:
            value = next(args)
            if arg == "-p" and value != "scripts.pytest_ci_shard":
                local_args.extend((arg, value))
            elif arg == "--dist":
                distribution = value
        elif arg == "--junitxml=${RUNNER_TEMP}/pytest-${PYTEST_SHARD}.xml":
            continue
        else:
            local_args.append(arg)
    if xdist:
        local_args.extend(("-n", "auto", "--dist", distribution))
    return shlex.join(local_args)


def workflow_steps(workflow: dict[str, Any], *, xdist: bool) -> list[Step]:
    pg_runs = {(step.job, step.run): step for step in postgres.postgres_steps(workflow, postgres.DEFAULT_PORT)}
    jobs = workflow["jobs"]
    ordered_jobs = [job for job in JOB_ORDER if job in jobs]
    ordered_jobs.extend(job for job in jobs if job not in JOB_ORDER)
    steps = []
    for job in ordered_jobs:
        job_env = {**workflow.get("env", {}), **jobs[job].get("env", {})}
        for index, definition in enumerate(jobs[job].get("steps", []), 1):
            command = str(definition.get("run", "")).strip()
            directory = definition.get("working-directory", ".")
            name = definition.get("name") or definition.get("uses") or f"{job} の手順 {index}"
            env = {key: str(value) for key, value in {**job_env, **definition.get("env", {})}.items()}
            excluded = ""
            unknown = False
            if "uses" in definition:
                action = definition["uses"].partition("@")[0]
                if action in EXCLUDED_ACTIONS:
                    excluded = "GitHub Actions のセットアップまたは成果物の処理"
                else:
                    unknown = True
            elif command in SETUP_RUNS:
                excluded = "依存関係と Playwright は手元で準備済みとする"
            elif command == DISK_SPACE_RUN:
                excluded = "CI のランナーの空き容量の記録"
            elif job == "e2e" and command in E2E_SETUP_RUNS:
                excluded = "CI のランナーでの、ブラウザのキャッシュと apt の準備"
            elif job == "e2e" and command == E2E_SHARDED_RUN:
                command = "npm run e2e"  # 手元では分けずに 1 回で全部流す
                env.pop("E2E_SHARD", None)
                env.pop("E2E_SHARD_TOTAL", None)
            elif job == "changes" and definition.get("id") == "diff":
                excluded = "GitHub 上の差分判定"
            elif job == "plugin-compose" and command.startswith(
                "PYTHONPATH=packages/plugin-api/src python3 tests/compose_plugin_isolation.py "
            ):
                excluded = "Docker Compose によるサービス分離の検証"
            elif job == "python-checks" and command.startswith(
                "set -euo pipefail\nrm -rf dist/plugin-api-ci\nuv build --package vcenter-event-assistant-plugin-api "
            ):
                excluded = "配布用 wheel とスキャフォールドの検証"
            elif (pg_step := pg_runs.get((job, postgres.whole_run(command)))) is not None:
                command = pg_step.run if xdist else unshard(pg_step.run, xdist=False)
                env.update(pg_step.env)
                env.pop("PYTEST_SHARD", None)
            elif job == "python-tests" and (
                command == "uv run python -m pytest" or command.startswith("uv run python -m pytest ")
            ):
                command = unshard(command, xdist=xdist)
                env.pop("PYTEST_SHARD", None)
            elif job == "skills-check" and command in {
                "python3 scripts/link_skills.py",
                "python3 scripts/link_skills.py --check",
            }:
                excluded = "スキルのリンクを更新・検証する専用ジョブ"
            else:
                unknown = not (
                    (job == "python-checks" and (command == "uv run mypy" or command.startswith("uv run ruff check ")))
                    or (job == "frontend-unit" and command in {"npm run lint", "npm run test"})
                )
            steps.append(Step(job, name, command, directory, env, excluded, unknown))
    return steps


DOCKER_SKIPPED = "スキップ（Docker に接続できません）"


def run_steps(
    steps: list[Step], workflow: dict[str, Any], *, allow_loopback_skip: bool, allow_docker_skip: bool = False
) -> int:
    results: list[tuple[str, str]] = []
    postgres_ready: bool | None = None
    docker_skipped = False
    for step in steps:
        label = f"{step.job} / {step.name}"
        print(f"\n=== {label}", flush=True)
        uses_postgres = "postgres" in workflow["jobs"][step.job].get("services", {})
        try:
            if uses_postgres and postgres_ready is None and allow_docker_skip and not postgres.docker_reachable():
                postgres_ready = False
                docker_skipped = True
            if uses_postgres and postgres_ready is None:
                postgres_ready = False
                postgres.ensure_container(postgres.postgres_service(workflow), postgres.DEFAULT_PORT)
                postgres_ready = True
            if uses_postgres and docker_skipped:
                status = DOCKER_SKIPPED
            elif uses_postgres and postgres_ready is False:
                status = "失敗（PostgreSQL を起動できません）"
            else:
                env = {**os.environ, **step.env}
                if allow_loopback_skip:
                    env.pop("VEA_REQUIRE_LOOPBACK", None)
                result = subprocess.run(
                    ["bash", "-e", "-o", "pipefail", "-c", step.run],
                    cwd=postgres.REPOSITORY_ROOT / step.directory,
                    env=env,
                    check=False,
                )
                status = f"失敗（終了コード {result.returncode}）" if result.returncode else "成功"
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(exc, file=sys.stderr)
            status = "失敗"
        print(f"{status} {label}", flush=True)
        results.append((label, status))
    print("\n結果")
    if allow_loopback_skip:
        print("待ち受け不可の場合は待ち受けのテストを飛ばす設定で実行しました（--allow-loopback-skip）")
    if docker_skipped:
        print("Docker に接続できないため、PostgreSQL の手順を流していません（--allow-docker-skip）。終了コードはほかの手順で決めます")
    for label, status in results:
        print(f"{status} {label}")
    if results and all(status == DOCKER_SKIPPED for _, status in results):
        print("流した手順が 1 つもありません")
        return 1
    return int(any(status not in {"成功", DOCKER_SKIPPED} for _, status in results))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="手順とコマンドを表示するだけ")
    parser.add_argument("--only", help="実行するジョブ名（コンマ区切り）")
    parser.add_argument("--skip", help="除外するジョブ名（コンマ区切り）")
    parser.add_argument(
        "--allow-loopback-skip", action="store_true", help="待ち受けできない場合の統合テストのスキップを許可する"
    )
    parser.add_argument(
        "--allow-docker-skip",
        action="store_true",
        help="Docker に接続できない場合（サンドボックスなど）、PostgreSQL の手順を失敗にせずスキップと書く",
    )
    args = parser.parse_args(argv)
    workflow = postgres.load_workflow()
    jobs = set(workflow["jobs"])
    only = {name.strip() for name in args.only.split(",")} if args.only else jobs
    skip = {name.strip() for name in args.skip.split(",")} if args.skip else set()
    if unknown := (only | skip) - jobs:
        parser.error(f"ci.yml にないジョブ: {', '.join(sorted(unknown))}")
    selected = only - skip
    xdist = not os.environ.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD") and find_spec("xdist") is not None
    steps = workflow_steps(workflow, xdist=xdist)
    pending = []
    has_unclassified = False
    for step in steps:
        label = f"{step.job} / {step.name}"
        if step.unclassified:
            details = f"\n{step.run}" if step.run else ""
            print(f"警告: 未分類の手順 {label}{details}", file=sys.stderr)
            has_unclassified = True
            continue
        if step.job not in selected:
            continue
        if step.exclusion:
            if args.list:
                print(f"除外 {label}（{step.exclusion}）")
        else:
            pending.append(step)
            if args.list:
                print(f"{label}（{step.directory}）\n{step.run}")
    if has_unclassified:
        return 1
    if args.only:
        excluded_jobs = selected - {step.job for step in pending}
        if excluded_jobs or not pending:
            names = ", ".join(sorted(excluded_jobs or only))
            print(f"実行対象の手順がないため、何も実行しませんでした（{names}）", file=sys.stderr)
            return 1
    if args.list:
        return 0
    with postgres.exclusive_run(postgres.lock_path()) as owner:
        if owner is not None:
            return postgres.report_locked(owner)
        return run_steps(
            pending, workflow, allow_loopback_skip=args.allow_loopback_skip, allow_docker_skip=args.allow_docker_skip
        )


if __name__ == "__main__":
    sys.exit(main())
