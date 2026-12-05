"""scripts/pr_screenshots/scenarios の書き方の約束を確かめる。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "scripts" / "pr_screenshots" / "scenarios"
SNAPSHOTS_LIB = ROOT / "scripts" / "pr_screenshots" / "lib" / "snapshots.mjs"
SEED = ROOT / "src" / "vcenter_event_assistant" / "dev" / "screenshot_e2e_seed.py"


def _seed_note() -> str:
    match = re.search(r'operator_note="([^"]+)"', SEED.read_text(encoding="utf-8"))
    assert match
    return match.group(1)


def test_snapshots_lib_matches_seed_note() -> None:
    """共通の関数が探す名前は、シードのスナップショットの名前と一致する。"""
    assert f"export const SEEDED_SNAPSHOT_NOTE = '{_seed_note()}'" in SNAPSHOTS_LIB.read_text(encoding="utf-8")


@pytest.mark.parametrize("scenario", sorted(SCENARIOS.glob("*.mjs")), ids=lambda path: path.name)
def test_scenarios_select_seeded_snapshot_through_lib(scenario: Path) -> None:
    """名前を正規表現や部分一致で探すとほかのボタンにも当たるので、場面は lib/snapshots.mjs を使う。"""
    source = scenario.read_text(encoding="utf-8")
    # 名前の全体と、正規表現に書きがちな後ろ半分（「デモ:」を除いた部分）の両方を探す。
    for fragment in (_seed_note(), _seed_note().removeprefix("デモ: ")[:6]):
        assert fragment not in source
