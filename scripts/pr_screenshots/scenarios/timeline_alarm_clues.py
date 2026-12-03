"""場面 timeline-alarm-clues: アラームを選んで、調査の手掛かりをそのアラーム基準にする。

デモデータは、起動時のスクリーンショット用のシード（``SCREENSHOT_E2E_SEED``）が入れる。
帯の区間を押すと、手掛かりが開き、そのアラームの発生の 1 時間前〜30 分後の内容に替わる。
"""

SERVER_ENV = {"SCREENSHOT_E2E_SEED": "1"}
