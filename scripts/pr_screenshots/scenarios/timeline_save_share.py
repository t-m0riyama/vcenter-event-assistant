"""場面 timeline-save-share。保存と共有の 4 枠と viewer の操作を明暗・2 幅で撮る。"""

from pathlib import Path

import httpx

SERVER_ENV = {"SCREENSHOT_E2E_SEED": "1"}


def seed(client: httpx.Client, _db_path: Path) -> None:
    client.post(
        "/api/auth/users",
        json={"username": "demo-viewer", "password": "demo-viewer-password-01", "role": "viewer"},
    ).raise_for_status()
