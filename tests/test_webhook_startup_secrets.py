"""起動の失敗で、Webhook の URL と鍵が出ないこと（Issue #576 の PR E2a）。実際に別のプロセスで起動して確かめる。"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from pydantic import AliasChoices, ValidationError

from vcenter_event_assistant.settings import Settings

CANARY = "canary-7d1f"
GOOD = json.dumps([{
    "name": "ops", "url": f"https://hooks.example.test/{CANARY}", "secret": CANARY, "authorization": f"Bearer {CANARY}",
}])


def _setting_names() -> set[str]:
    names = {name.upper() for name in Settings.model_fields}
    for field in Settings.model_fields.values():
        alias = field.validation_alias
        choices = alias.choices if isinstance(alias, AliasChoices) else [alias]
        names |= {choice.upper() for choice in choices if isinstance(choice, str)}
    return names


_SETTING_NAMES = _setting_names()


def _start(**env: str) -> subprocess.CompletedProcess[str]:
    # 親の設定の環境変数は渡さない（あると、誤りの文に出る「入力」の最後が変わる）。
    inherited = {name: value for name, value in os.environ.items() if name.upper() not in _SETTING_NAMES}
    code = "from vcenter_event_assistant.main import create_app; create_app(); print('started')"
    return subprocess.run(
        [sys.executable, "-c", code],
        env={**inherited, **env},
        capture_output=True, text=True, timeout=60, check=False,
    )


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"ALERT_WEBHOOKS": GOOD[:-1]}, "ALERT_WEBHOOKS"),
        ({"ALERT_WEBHOOKS": GOOD.replace("https", "ftp")}, "ops"),
        # ほかの設定の誤り。設定の全体にかかる検証では、pydantic が全体を「入力」として文に書く。長いと途中を省き、
        # 出るのは最初と最後だけなので、ALERT_WEBHOOKS の終わりの鍵が最後に来る組にしてある。
        ({"ALERT_WEBHOOKS": GOOD, "VEA_DIAGNOSTICS_ENABLED": "1", "VEA_AUTH_ENABLED": "0"}, "VEA_DIAGNOSTICS_ENABLED"),
        ({"SMTP_PORT": CANARY}, "smtp_port"),
        ({"ALERT_WEBHOOKS": GOOD, "ALERT_WEBHOOK_CA_BUNDLE": "/nonexistent.pem"}, "ALERT_WEBHOOK_CA_BUNDLE"),
    ],
    ids=["not-json", "bad-url", "other-setting", "field", "ca-bundle"],
)
def test_startup_failure_does_not_show_secrets(env: dict[str, str], expected: str) -> None:
    result = _start(**env)
    assert result.returncode != 0
    assert "Traceback" in result.stderr and expected in result.stderr
    assert CANARY not in result.stdout + result.stderr


def test_startup_with_webhooks_does_not_show_secrets() -> None:
    result = _start(ALERT_WEBHOOKS=GOOD, SCHEDULER_ENABLED="false", LOG_LEVEL="DEBUG")
    assert (result.returncode, result.stdout.strip()) == (0, "started")
    assert CANARY not in result.stderr


def test_values_are_hidden_in_every_settings_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_DIGEST_API_KEY", CANARY)
    with pytest.raises(ValidationError) as caught:
        Settings(smtp_port=CANARY)
    text = str(caught.value)
    # 項目の名前と理由は残る。
    assert "smtp_port" in text and "valid integer" in text
    assert CANARY not in text + repr(caught.value)
