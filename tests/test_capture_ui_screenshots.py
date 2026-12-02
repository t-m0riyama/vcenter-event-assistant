"""UI スクリーンショット取得時の画像選択と復元を確かめる。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "capture_ui_screenshots.py"
_spec = importlib.util.spec_from_file_location("capture_ui_screenshots", SCRIPT)
assert _spec and _spec.loader
capture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(capture)


def test_only_normalizes_names_with_or_without_png() -> None:
    assert capture._parse_only(" timeline-baseline, metrics-baseline.png,timeline-baseline.png ") == {
        "timeline-baseline.png",
        "metrics-baseline.png",
    }


def test_only_keeps_selected_and_cleans_up_unselected_images(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    images = tmp_path / "docs" / "images"
    images.mkdir(parents=True)
    selected = images / "selected.png"
    tracked = images / "tracked.png"
    existing = images / "existing.png"
    new = images / "new.png"
    for path in (selected, tracked, existing):
        path.write_bytes(b"existing")
    before = capture._png_paths(images)
    for path in (selected, tracked, new):
        path.write_bytes(b"captured")

    checkouts: list[list[str]] = []

    def run_git(args: list[str], cwd: Path) -> int:
        assert cwd == tmp_path
        assert args[-1] != "docs/images/selected.png"
        if args[0] == "ls-files":
            return 0 if args[-1] == "docs/images/tracked.png" else 1
        checkouts.append(args)
        (cwd / args[-1]).write_bytes(b"from git")
        return 0

    capture._restore_unselected_images(tmp_path, images, before, {"selected.png"}, run_git)

    assert selected.read_bytes() == b"captured"
    assert tracked.read_bytes() == b"from git"
    assert checkouts == [["checkout", "--", "docs/images/tracked.png"]]
    assert not new.exists()
    assert existing.read_bytes() == b"existing"
    output = capsys.readouterr()
    assert output.out == "docs/images: kept 1, restored 1, removed 1\n"
    assert output.err == ""


def test_only_warns_on_stderr_for_each_missing_image(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    images = tmp_path / "docs" / "images"

    def run_git(args: list[str], cwd: Path) -> int:
        pytest.fail("PNG が存在しない場合は Git を呼び出しません。")

    capture._restore_unselected_images(tmp_path, images, set(), {"missing.png", "other.png"}, run_git)

    output = capsys.readouterr()
    assert output.out == "docs/images: kept 0, restored 0, removed 0\n"
    assert output.err.splitlines() == [
        "警告: docs/images/missing.png が見つかりません。",
        "警告: docs/images/other.png が見つかりません。",
    ]
