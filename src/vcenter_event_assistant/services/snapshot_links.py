"""スナップショットをインシデントに紐付けられるか（Issue #577 の計画書 4.8）。

紐付け（``services.incidents.reference_snapshot``）と、画面に返す ``linkable``（スナップショットの一覧・詳細と
通知履歴の行）の両方がこの関数で決める（画面が紐付けを試す前に、受け付けられるかを同じ条件で知る）。
"""

from __future__ import annotations

#: 材料がまだ・もう集まる行。材料がまだ無くても先に紐付けられ、紐付いた行は保持期間で消えない。
CAPTURING_OR_DONE = ("pending", "partial", "complete")


def snapshot_linkable(*, has_result: bool, capture_status: str | None, evidence_saved: bool) -> bool:
    """結果か発火時の材料のどちらかがあれば紐付けられる。

    材料の行が ``pending``・``partial``・``complete`` か、材料の行（``evidence_payload``）が残っていれば受け付ける。
    材料の無い ``skipped``・``failed`` と、結果も材料の行も無い行は受け付けない。
    """
    return has_result or capture_status in CAPTURING_OR_DONE or evidence_saved
