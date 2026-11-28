from pathlib import Path
import subprocess
import tempfile

import pytest

from scripts.ci_workflow_compare import WORKFLOW, main


def test_workflow_comparison_reverses_only_the_reviewed_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args])

    def commit(message: str) -> None:
        git("add", WORKFLOW)
        git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            message,
        )

    git("init", "-q")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    workflow = tmp_path / WORKFLOW
    workflow.parent.mkdir(parents=True)
    release = "jobs:\n  tests:\n    name: pytest-shard-${{ github.run_attempt }}\n"
    instrumented = release + "    steps:\n      - run: echo benchmark\n"
    workflow.write_text(release, encoding="utf-8")
    commit("implementation")
    git("tag", "implementation")
    workflow.write_text(instrumented, encoding="utf-8")
    commit("instrumentation")
    git("tag", "benchmark")
    patch = tmp_path / "instrumentation.patch"
    patch.write_bytes(
        git(
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "implementation",
            "benchmark",
            "--",
            WORKFLOW,
        )
    )

    assert main(["benchmark", "implementation"]) == 1
    assert "echo benchmark" in capsys.readouterr().err
    assert (
        main(["benchmark", "implementation", "--instrumentation-patch", str(patch)])
        == 0
    )

    workflow.write_text(
        release.replace("-${{ github.run_attempt }}", ""), encoding="utf-8"
    )
    commit("artifact name missing the attempt")
    assert main(["benchmark", "HEAD", "--instrumentation-patch", str(patch)]) == 1
    assert (
        "-    name: pytest-shard-${{ github.run_attempt }}" in capsys.readouterr().err
    )

    assert main(["implementation", "HEAD", "--instrumentation-patch", str(patch)]) == 2
