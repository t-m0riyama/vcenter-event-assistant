"""起動の失敗で、Webhook の URL と鍵が出ないこと（Issue #576 の PR E2a）。実際に別のプロセスで起動して確かめる。"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

CANARY = "canary-7d1f"
GOOD = json.dumps([{
    "name": "ops", "url": f"https://hooks.example.test/{CANARY}", "secret": CANARY, "authorization": f"Bearer {CANARY}",
}])


def _start(**env: str) -> subprocess.CompletedProcess[str]:
    code = "from vcenter_event_assistant.main import create_app; create_app(); print('started')"
    return subprocess.run(
        [sys.executable, "-c", code],
        env={
            **os.environ, "DATABASE_URL": "sqlite+aiosqlite:///:memory:", "SCHEDULER_ENABLED": "false",
            "LOG_LEVEL": "DEBUG", **env,
        },
        capture_output=True, text=True, timeout=60, check=False,
    )


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"ALERT_WEBHOOKS": GOOD[:-1]}, "ALERT_WEBHOOKS"),
        ({"ALERT_WEBHOOKS": GOOD.replace("https", "ftp")}, "ops"),
        # ほかの設定の誤り。後で走る検証では、pydantic が設定の全体を「入力」とみなす（文には途中を省いて書く）。
        ({"ALERT_WEBHOOKS": GOOD, "ALERT_RETRY_INITIAL_SECONDS": "7200"}, "alert retry intervals"),
        ({"ALERT_WEBHOOKS": GOOD, "ALERT_EVIDENCE_AFTER_MINUTES": "60", "ALERT_EVIDENCE_DEADLINE_HOURS": "1"}, "ALERT_EVIDENCE"),
        ({"ALERT_WEBHOOKS": GOOD, "SMTP_PORT": "0"}, "smtp_port"),
        ({"ALERT_WEBHOOKS": GOOD, "ALERT_WEBHOOK_CA_BUNDLE": "/nonexistent.pem"}, "ALERT_WEBHOOK_CA_BUNDLE"),
    ],
    ids=["not-json", "bad-url", "other-setting", "another-setting", "field", "ca-bundle"],
)
def test_startup_failure_does_not_show_secrets(env: dict[str, str], expected: str) -> None:
    result = _start(**env)
    assert result.returncode != 0
    assert "Traceback" in result.stderr and expected in result.stderr
    assert CANARY not in result.stdout + result.stderr


def test_startup_with_webhooks_does_not_show_secrets() -> None:
    result = _start(ALERT_WEBHOOKS=GOOD)
    assert (result.returncode, result.stdout.strip()) == (0, "started")
    assert CANARY not in result.stderr


def test_values_are_hidden_in_every_settings_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    from vcenter_event_assistant.settings import Settings

    monkeypatch.setenv("LLM_DIGEST_API_KEY", CANARY)
    with pytest.raises(ValidationError) as caught:
        Settings(smtp_port=CANARY)
    text = str(caught.value)
    # 項目の名前と理由は残る。
    assert "smtp_port" in text and "valid integer" in text
    assert CANARY not in text + repr(caught.value)
