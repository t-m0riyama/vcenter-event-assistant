"""場面 timeline-alarm-lanes: タイムラインの件数の推移の下に並ぶ、アラームの帯。

デモデータは、起動時のスクリーンショット用のシード（``SCREENSHOT_E2E_SEED``）が入れる。
直近 1 時間に重なる 4 つの区間（状態不明・解消・不明・期間より前から）が並ぶ。
"""

SERVER_ENV = {"SCREENSHOT_E2E_SEED": "1"}
