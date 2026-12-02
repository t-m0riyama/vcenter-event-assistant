"""UI スクリーンショット取得時の画像選択と復元を確かめる。"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "capture_ui_screenshots.py"
_spec = importlib.util.spec_from_file_location("capture_ui_screenshots", SCRIPT)
assert _spec and _spec.loader
capture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(capture)


@pytest.fixture
def fake_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    frontend = tmp_path / "frontend"
    spec = frontend / "e2e" / "screenshots.spec.ts"
    spec.parent.mkdir(parents=True)
    (frontend / "package.json").write_text("{}", encoding="utf-8")
    spec.write_text(
        """const names = ['timeline-baseline.png', "metrics-baseline.png", 'nested/ignored.png'];""",
        encoding="utf-8",
    )
    monkeypatch.setattr(capture, "_repo_root", lambda: tmp_path)
    return tmp_path


def test_only_normalizes_and_accepts_spec_names(
    fake_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    images = fake_repo / "docs" / "images"
    monkeypatch.setattr(
        sys, "argv",
        ["capture_ui_screenshots.py", "--spawn-server", "--only", " timeline-baseline, metrics-baseline.png "],
    )

    def run(cmd: list[str], *, cwd: Path, extra_env: dict[str, str]) -> int:
        images.mkdir(parents=True)
        for name in ("timeline-baseline.png", "metrics-baseline.png"):
            (images / name).write_bytes(b"captured")
        return 0

    monkeypatch.setattr(capture, "_run", run)
    capture.main()

    assert {path.name for path in images.iterdir()} == {"timeline-baseline.png", "metrics-baseline.png"}


@pytest.mark.parametrize(
    ("names", "message"),
    [
        pytest.param(
            "timeline-baseline,typo",
            "--only に不明な画像名があります: typo.png。指定できる画像名: metrics-baseline.png, timeline-baseline.png",
            id="unknown",
        ),
        pytest.param("nested/ignored.png", "画像名に / は使えません: nested/ignored.png", id="slash"),
    ],
)
def test_only_rejects_invalid_names_before_running(
    fake_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    names: str, message: str,
) -> None:
    monkeypatch.setattr(sys, "argv", ["capture_ui_screenshots.py", "--spawn-server", "--only", names])

    def run(*args: object, **kwargs: object) -> int:
        pytest.fail("画像名が無効な場合は Playwright を実行しません。")

    monkeypatch.setattr(capture, "_run", run)
    with pytest.raises(SystemExit) as exc:
        capture.main()

    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_only_keeps_selected_and_cleans_up_unselected_images(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    images = tmp_path / "docs" / "images"
    images.mkdir(parents=True)
    selected = images / "selected.png"
    edited = images / "local-edits.png"
    untracked = images / "untracked.png"
    unchanged = images / "unchanged.png"
    new = images / "new.png"
    before = {
        selected: b"original selection",
        edited: b"local edits\x00\xff",
        untracked: b"original untracked\x00\xfe",
        unchanged: b"unchanged",
    }
    for path, content in before.items():
        path.write_bytes(content)
    unchanged_mtime = unchanged.stat().st_mtime_ns
    for path in (selected, edited, untracked, new):
        path.write_bytes(b"captured")

    capture._restore_unselected_images(images, before, {"selected.png"})

    assert selected.read_bytes() == b"captured"
    assert edited.read_bytes() == before[edited]
    assert untracked.read_bytes() == before[untracked]
    assert unchanged.read_bytes() == before[unchanged]
    assert unchanged.stat().st_mtime_ns == unchanged_mtime
    assert not new.exists()
    output = capsys.readouterr()
    assert output.out == "docs/images: kept 1, restored 2, removed 1\n"
    assert output.err == ""


def test_only_warns_on_stderr_for_each_missing_image(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    images = tmp_path / "docs" / "images"

    capture._restore_unselected_images(images, {}, {"missing.png", "other.png"})

    output = capsys.readouterr()
    assert output.out == "docs/images: kept 0, restored 0, removed 0\n"
    assert output.err.splitlines() == [
        "警告: docs/images/missing.png が見つかりません。",
        "警告: docs/images/other.png が見つかりません。",
    ]


@pytest.mark.parametrize("interrupted", [True, False], ids=["keyboard-interrupt", "nonzero-exit"])
def test_only_restores_after_unsuccessful_capture(
    fake_repo: Path, monkeypatch: pytest.MonkeyPatch, interrupted: bool
) -> None:
    images = fake_repo / "docs" / "images"
    images.mkdir(parents=True)
    edited = images / "metrics-baseline.png"
    edited.write_bytes(b"local edits")
    monkeypatch.setattr(
        sys, "argv", ["capture_ui_screenshots.py", "--spawn-server", "--only", "timeline-baseline"],
    )

    def run(cmd: list[str], *, cwd: Path, extra_env: dict[str, str]) -> int:
        edited.write_bytes(b"captured")
        if interrupted:
            raise KeyboardInterrupt
        return 7

    monkeypatch.setattr(capture, "_run", run)
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            capture.main()
    else:
        with pytest.raises(SystemExit) as exc:
            capture.main()
        assert exc.value.code == 7

    assert edited.read_bytes() == b"local edits"


def test_top_vms_screenshot_disables_animations_for_both_themes() -> None:
    spec = SCRIPT.parents[1] / "frontend" / "e2e" / "screenshots.spec.ts"
    source = spec.read_text(encoding="utf-8")
    assert re.search(
        r"timeline-top-vms-dark\.png[^;]*?await page\.screenshot\(\{[^}]*animations: 'disabled'",
        source,
    )


def test_top_vms_screenshots_are_documented() -> None:
    docs = SCRIPT.parents[1] / "docs"
    guide = (docs / "userguide/timeline.md").read_text(encoding="utf-8")
    section = guide.split("### 負荷の高い VM\n", 1)[1].split("\n### ", 1)[0]
    assert re.search(r"!\[[^\]]+\]\(\.\./images/timeline-top-vms\.png\)", section)
    assert "timeline-top-vms-dark.png" not in section
    development = (docs / "development/development.md").read_text(encoding="utf-8")
    output = development.split("### 出力ファイル", 1)[1]
    for name in ("timeline-top-vms.png", "timeline-top-vms-dark.png"):
        assert f"| `{name}` |" in output


def test_top_vms_changelog_entry_is_in_the_additions_list() -> None:
    changelog = (SCRIPT.parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")
    additions = changelog.split("### 追加\n\n", 1)[1]
    assert re.search(r"^- [^\n]*負荷の高い VM[^\n]*\n- viewer 以上", additions, re.MULTILINE)


def test_graph_guide_describes_inferred_vm_sample_interval() -> None:
    guide = (SCRIPT.parents[1] / "docs/userguide/graph.md").read_text(encoding="utf-8")
    section = guide.split("### VM の指標と欠け", 1)[1].split("\n### ", 1)[0]
    assert "同じ VM の最短の観測間隔の 1.5 倍" in section
