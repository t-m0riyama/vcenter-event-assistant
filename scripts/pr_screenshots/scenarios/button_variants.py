"""場面 button-variants: 修飾の付いたボタン（運用メモの編集・ページ送り・インシデント・ダイアログの ×）。

デモデータは起動時のスクリーンショット用のシード（``SCREENSHOT_E2E_SEED``）が入れる。運用メモの欄が
詰まって見えないかを見るため、先頭のイベントに複数行の長い運用メモを API で入れる。
"""

from __future__ import annotations

from pathlib import Path

import httpx

SERVER_ENV = {"SCREENSHOT_E2E_SEED": "1"}

MEMO = "（デモ）ホストの再起動後に再接続を確認。\nNIC の統計にエラーの増加は無し。\n次の保守の時間帯に firmware を更新する予定。"


def seed(client: httpx.Client, _db_path: Path) -> None:
    response = client.get("/api/events", params={"limit": 1})
    response.raise_for_status()
    first = response.json()["items"][0]
    client.patch(f"/api/events/{first['id']}", json={"user_comment": MEMO}).raise_for_status()
