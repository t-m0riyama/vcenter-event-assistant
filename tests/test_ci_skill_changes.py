from pathlib import Path
import os
import shutil
import subprocess

import pytest
import yaml


@pytest.mark.skipif(shutil.which("bash") is None, reason="workflow uses Bash")
@pytest.mark.parametrize(
    ("path", "code", "skills"),
    [
        ("skills/ci-performance/SKILL.md", "false", "true"),
        ("scripts/link_skills.py", "true", "true"),
        ("scripts/link-skills.sh", "true", "true"),
        (".github/workflows/ci.yml", "true", "true"),
        ("docs/development/example.md", "false", "false"),
        ("src/example.py", "true", "false"),
        ("", "true", "true"),
    ],
)
def test_workflow_skill_gate(tmp_path: Path, path: str, code: str, skills: str) -> None:
    workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["changes"]["steps"]
    script = next(step["run"] for step in steps if step.get("id") == "diff")
    output = tmp_path / "github-output"
    # Stub Git reads so this exercises the workflow's Bash with one path at a time.
    git = """
    git() {
      case "$1" in
        merge-base) [ -n "$CHANGED_PATH" ] && printf '%s\\n' baseline ;;
        diff) printf '%s\\n' "$CHANGED_PATH" ;;
        *) return 1 ;;
      esac
    }
    """
    subprocess.run(
        ["bash", "-e"],
        input=git + script,
        text=True,
        capture_output=True,
        check=True,
        cwd=workflow_path.parents[2],
        env={
            **os.environ,
            "EVENT": "pull_request",
            "ACTION": "opened",
            "BASE": "baseline",
            "AFTER": "candidate",
            "CHANGED_PATH": path,
            "GITHUB_OUTPUT": str(output),
        },
    )
    assert output.read_text(encoding="utf-8").splitlines() == [
        f"code={code}",
        f"skills={skills}",
    ]
