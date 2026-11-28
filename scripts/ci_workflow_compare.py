"""Compare release and benchmark CI workflows, reversing reviewed instrumentation."""

from __future__ import annotations

import argparse
from difflib import unified_diff
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


WORKFLOW = ".github/workflows/ci.yml"


def read_workflow(ref: str) -> bytes:
    revision = (
        subprocess.check_output(
            ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        )
        .strip()
        .decode("ascii")
    )
    return subprocess.check_output(["git", "show", f"{revision}:{WORKFLOW}"])


def remove_instrumentation(workflow: bytes, patch: Path) -> bytes:
    with TemporaryDirectory(prefix="ci-workflow-compare-") as directory:
        workflow_path = Path(directory) / WORKFLOW
        workflow_path.parent.mkdir(parents=True)
        workflow_path.write_bytes(workflow)
        git_apply = ["git", "-C", directory, "apply", "--reverse"]
        env = {
            **os.environ,
            "GIT_CEILING_DIRECTORIES": str(Path(directory).resolve().parent),
        }
        changes = subprocess.check_output(
            [*git_apply, "--numstat", "-z", patch], env=env
        )
        entries = changes.rstrip(b"\0").split(b"\0")
        if len(entries) != 1 or entries[0].split(b"\t", 2)[-1] != WORKFLOW.encode():
            raise ValueError(f"instrumentation patch must modify only {WORKFLOW}")
        subprocess.run([*git_apply, patch], check=True, env=env)
        return workflow_path.read_bytes()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "benchmark_ref", help="commit used for the successful benchmark"
    )
    parser.add_argument("implementation_ref", help="commit to publish")
    parser.add_argument(
        "--instrumentation-patch",
        type=Path,
        help=f"reviewed Git diff that adds only the measurement changes to {WORKFLOW}",
    )
    args = parser.parse_args(argv)

    try:
        benchmark = read_workflow(args.benchmark_ref)
        implementation = read_workflow(args.implementation_ref)
        if args.instrumentation_patch:
            benchmark = remove_instrumentation(
                benchmark, args.instrumentation_patch.resolve()
            )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Workflow comparison failed: {exc}", file=sys.stderr)
        return 2

    if benchmark == implementation:
        print(f"Workflow matches: {WORKFLOW}")
        return 0

    changes = unified_diff(
        benchmark.decode("utf-8", errors="replace").splitlines(),
        implementation.decode("utf-8", errors="replace").splitlines(),
        fromfile=f"{args.benchmark_ref}:{WORKFLOW} (benchmark without instrumentation)",
        tofile=f"{args.implementation_ref}:{WORKFLOW}",
        lineterm="",
    )
    print("Workflow differs after removing instrumentation:", file=sys.stderr)
    for line in changes:
        print(line, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
