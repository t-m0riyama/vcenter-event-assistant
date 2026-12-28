"""起動時セキュリティ設定検証。"""

from __future__ import annotations

import pytest

from vcenter_event_assistant.db.models import AlertRule
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.security_startup import (
    SecurityConfigurationError,
    validate_startup_settings,
    warn_rules_without_email,
)
from vcenter_event_assistant.settings import Settings, get_settings


def test_production_requires_secret_key() -> None:
    settings = Settings(
        app_env="production",
        database_url="sqlite+aiosqlite:///:memory:",
        vea_secret_key=None,
        vea_allow_plaintext_passwords=False,
    )
    with pytest.raises(SecurityConfigurationError, match="VEA_SECRET_KEY"):
        validate_startup_settings(settings)


def test_production_rejects_mock_mode() -> None:
    settings = Settings(
        app_env="production",
        database_url="sqlite+aiosqlite:///:memory:",
        vea_secret_key="prod-secret",
        vea_allow_plaintext_passwords=False,
        mock_mode=True,
        vcenter_allowed_host_suffixes=".corp.local",
    )
    with pytest.raises(SecurityConfigurationError, match="MOCK_MODE"):
        validate_startup_settings(settings)


def test_production_rejects_weak_db_password() -> None:
    settings = Settings(
        app_env="production",
        database_url="postgresql+asyncpg://vea:vea@postgres:5432/vcenter_event_assistant",
        vea_secret_key="prod-secret",
        vea_allow_plaintext_passwords=False,
        vcenter_allowed_host_suffixes=".corp.local",
    )
    with pytest.raises(SecurityConfigurationError, match="weak default password"):
        validate_startup_settings(settings)


def test_production_rejects_plaintext_password_flag() -> None:
    settings = Settings(
        app_env="production",
        database_url="sqlite+aiosqlite:///:memory:",
        vea_secret_key="prod-secret",
        vea_allow_plaintext_passwords=True,
        vcenter_allowed_host_suffixes=".corp.local",
    )
    with pytest.raises(SecurityConfigurationError, match="VEA_ALLOW_PLAINTEXT_PASSWORDS"):
        validate_startup_settings(settings)


def test_production_requires_host_suffixes() -> None:
    settings = Settings(
        app_env="production",
        database_url="sqlite+aiosqlite:///:memory:",
        vea_secret_key="prod-secret",
        vea_allow_plaintext_passwords=False,
        vcenter_allowed_host_suffixes="",
    )
    with pytest.raises(SecurityConfigurationError, match="VCENTER_ALLOWED_HOST_SUFFIXES"):
        validate_startup_settings(settings)


def test_development_allows_missing_secret_with_plaintext_flag() -> None:
    settings = Settings(
        app_env="development",
        database_url="sqlite+aiosqlite:///:memory:",
        vea_allow_plaintext_passwords=True,
    )
    validate_startup_settings(settings)


def test_production_rejects_disabled_auth() -> None:
    settings = Settings(
        app_env="production",
        database_url="sqlite+aiosqlite:///:memory:",
        vea_secret_key="prod-secret",
        vea_allow_plaintext_passwords=False,
        vcenter_allowed_host_suffixes=".corp.local",
        auth_enabled=False,
    )
    with pytest.raises(SecurityConfigurationError, match="VEA_AUTH_ENABLED"):
        validate_startup_settings(settings)


def test_development_allows_disabled_auth_with_warning(caplog: pytest.LogCaptureFixture) -> None:
    settings = Settings(
        app_env="development",
        database_url="sqlite+aiosqlite:///:memory:",
        vea_allow_plaintext_passwords=True,
        auth_enabled=False,
    )
    caplog.set_level("WARNING", logger="vcenter_event_assistant.security_startup")
    validate_startup_settings(settings)
    assert "VEA_AUTH_ENABLED=false" in caplog.text


def test_auth_is_enabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VEA_AUTH_ENABLED", raising=False)
    assert Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:").auth_enabled is True


def test_smtp_ca_bundle_must_exist(tmp_path) -> None:
    settings = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        smtp_ca_bundle=str(tmp_path / "missing.pem"),
    )
    with pytest.raises(SecurityConfigurationError, match="SMTP_CA_BUNDLE"):
        validate_startup_settings(settings)


def test_smtp_tls_verify_disabled_warns(caplog) -> None:
    settings = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        smtp_host="smtp.test.com",
        smtp_tls_verify=False,
    )
    with caplog.at_level("WARNING"):
        validate_startup_settings(settings)
    assert "SMTP_TLS_VERIFY=false" in caplog.text


def test_smtp_tls_verify_disabled_is_allowed_in_production(caplog) -> None:
    settings = Settings(
        app_env="production",
        database_url="sqlite+aiosqlite:///:memory:",
        vea_secret_key="prod-secret",
        vea_allow_plaintext_passwords=False,
        vcenter_allowed_host_suffixes=".corp.local",
        smtp_host="smtp.test.com",
        smtp_tls_verify=False,
    )
    with caplog.at_level("WARNING"):
        validate_startup_settings(settings)
    assert "SMTP_TLS_VERIFY=false" in caplog.text


def test_smtp_tls_verify_warning_needs_starttls(caplog) -> None:
    settings = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        smtp_host="smtp.test.com",
        smtp_use_tls=False,
        smtp_tls_verify=False,
    )
    with caplog.at_level("WARNING"):
        validate_startup_settings(settings)
    assert "SMTP_TLS_VERIFY" not in caplog.text


@pytest.mark.parametrize("app_env", ["development", "production"])
async def test_rules_without_email_are_counted_in_one_warning(client, caplog, app_env) -> None:
    """通知先の名前は書かない。メールを含むルールと、未設定（メールだけ）のルールは数えない。"""
    settings = get_settings().model_copy(update={"app_env": app_env})

    async def warnings(*targets) -> list[str]:
        async with session_scope() as session:
            session.add_all([
                AlertRule(name=f"{app_env}-{i}-{value}", rule_type="event_score", config={}, notify_targets=value)
                for i, value in enumerate(targets)
            ])
        caplog.clear()
        with caplog.at_level("INFO"):
            await warn_rules_without_email(settings)
        return [r.getMessage() for r in caplog.records if r.name == "vcenter_event_assistant.security_startup"]

    assert await warnings(None, ["email"], ["email", "webhook:CANARY"]) == []
    (message,) = await warnings(["webhook:CANARY"], ["webhook:a", "webhook:b"], [])
    assert "webhook_only=2 empty=1" in message and "CANARY" not in message
