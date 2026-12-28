"""起動時セキュリティ設定の検証。"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from sqlalchemy import Integer, cast, select

from vcenter_event_assistant.db.models import AlertRule, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.notification.webhook_channel import webhook_ssl_context
from vcenter_event_assistant.services.alerting.notification.webhook_config import (
    WebhookConfigurationError,
    alerts_page_url,
    is_development_only_url,
    load_webhook_targets,
)
from vcenter_event_assistant.services.alerting.notify_rules import EMAIL_TARGET
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

_WEAK_DB_PASSWORDS = frozenset({"postgres", "vea", "changeme", "password", "admin"})
_POSTGRES_URL_RE = re.compile(
    r"postgresql\+asyncpg://[^:]+:(?P<pw>[^@]+)@",
    re.IGNORECASE,
)


class SecurityConfigurationError(RuntimeError):
    """本番向け必須設定が満たされていない。"""


async def warn_invalid_vcenter_transports(settings: Settings) -> None:
    """本番で接続を拒否する既存の設定を、認証情報を取得せずに案内する。"""
    if not settings.is_production:
        return
    requires_https = VCenter.protocol != "https"
    # SQLite では INTEGER 列にも小数を保存できる。
    invalid_port = ~VCenter.port.between(1, 65535) | (VCenter.port != cast(VCenter.port, Integer))
    async with session_scope(settings=settings) as session:
        rows = await session.execute(
            select(VCenter.id, VCenter.is_enabled, requires_https).where(requires_https | invalid_port)
        )
        for identifier, enabled, missing_https in rows:
            logger.warning(
                "vCenter requires %s in production: vcenter_id=%s enabled=%s. "
                "Update the protocol and port, then test the connection.",
                "HTTPS" if missing_https else "a valid port",
                identifier,
                enabled,
            )


async def warn_rules_without_email(settings: Settings) -> None:
    """メールの届かないルール（通知先に ``email`` が無い）の数を、1 行で案内する（Issue #576 の PR E3b）。

    通知先は、効かない間に保存されていることがある。名前は書かず、件数だけにする。無効のルールも数える。
    """
    async with session_scope(settings=settings) as session:
        saved = (await session.scalars(select(AlertRule.notify_targets).where(AlertRule.notify_targets.is_not(None)))).all()
    unsent = sum(targets == [] for targets in saved)
    webhook_only = sum(bool(targets) and EMAIL_TARGET not in targets for targets in saved)
    if unsent or webhook_only:
        logger.warning(
            "Alert rules whose notify_targets do not include email: webhook_only=%d empty=%d. "
            "They send no mail; empty ones notify nobody. Check GET /api/alerts/rules if this is not intended.",
            webhook_only, unsent,
        )


def passwords_may_be_stored(settings: Settings) -> bool:
    """vCenter パスワードを DB に保存してよいか（暗号化または明示許可）。"""
    if settings.vea_secret_key:
        return True
    if settings.mock_mode:
        return True
    if settings.vea_allow_plaintext_passwords:
        return True
    return False


def validate_startup_settings(settings: Settings) -> None:
    """アプリ起動前にセキュリティ関連設定を検証する。"""
    if settings.is_production:
        if settings.mock_mode:
            raise SecurityConfigurationError(
                "MOCK_MODE must not be enabled when APP_ENV=production"
            )
        if not settings.vea_secret_key:
            raise SecurityConfigurationError(
                "VEA_SECRET_KEY is required when APP_ENV=production"
            )
        if settings.vea_allow_plaintext_passwords:
            raise SecurityConfigurationError(
                "VEA_ALLOW_PLAINTEXT_PASSWORDS must not be enabled when APP_ENV=production"
            )
        if not settings.vcenter_allowed_host_suffix_list:
            raise SecurityConfigurationError(
                "VCENTER_ALLOWED_HOST_SUFFIXES is required when APP_ENV=production"
            )
        if not settings.auth_enabled:
            raise SecurityConfigurationError(
                "VEA_AUTH_ENABLED must not be disabled when APP_ENV=production"
            )
        _validate_production_database_url(settings.database_url)
        if settings.plugin_management_enabled:
            logger.warning(
                "VEA_PLUGIN_MANAGEMENT_ENABLED is enabled in production; "
                "plugin install and reload APIs allow arbitrary code execution. "
                "Grant the admin role only to trusted users."
            )
            if settings.plugin_allow_index_install:
                logger.warning(
                    "VEA_PLUGIN_ALLOW_INDEX_INSTALL is enabled in production; "
                    "plugins will be fetched from a package index at runtime."
                )
    _validate_smtp_tls(settings)
    _validate_webhooks(settings)
    if not settings.auth_enabled:
        logger.warning(
            "VEA_AUTH_ENABLED=false: authentication is disabled and every request is treated as admin. "
            "Use this only for local development."
        )
    if settings.is_production:
        return
    if not settings.vea_secret_key and not settings.mock_mode:
        if not settings.vea_allow_plaintext_passwords:
            logger.warning(
                "VEA_SECRET_KEY is not set and VEA_ALLOW_PLAINTEXT_PASSWORDS is false; "
                "vCenter password create/update API will be rejected until a key is configured."
            )


def _validate_smtp_tls(settings: Settings) -> None:
    if settings.smtp_ca_bundle and not Path(settings.smtp_ca_bundle).is_file():
        raise SecurityConfigurationError(
            f"SMTP_CA_BUNDLE does not point to a file: {settings.smtp_ca_bundle}"
        )
    # 本番でも禁止しない（自己署名の SMTP で CA を用意できるまで通知を止めないため）。
    if settings.smtp_host and settings.smtp_use_tls and not settings.smtp_tls_verify:
        logger.warning(
            "SMTP_TLS_VERIFY=false: the SMTP server certificate is not verified, "
            "so SMTP credentials and alert contents are exposed to man-in-the-middle attacks. "
            "Set SMTP_CA_BUNDLE instead where possible."
        )


def _validate_webhooks(settings: Settings) -> None:
    """Webhook の設定（Issue #576 の PR E2a）。文には、送り先の名前だけを出す（URL と鍵は出さない）。"""
    if settings.is_production and settings.alert_webhook_allow_loopback:
        raise SecurityConfigurationError(
            "ALERT_WEBHOOK_ALLOW_LOOPBACK must not be enabled when APP_ENV=production"
        )
    try:
        targets = load_webhook_targets(settings)
        alerts_page_url(settings)
    except WebhookConfigurationError as exc:
        raise SecurityConfigurationError(str(exc)) from None
    # APP_ENV を書き忘れた本番では、どちらも黙って通ってしまう。
    unsafe = [target.name for target in targets if is_development_only_url(target)]
    if unsafe or settings.alert_webhook_allow_loopback:
        logger.warning(
            "Webhook settings that APP_ENV=production rejects are in use: "
            "ALERT_WEBHOOKS with http://=[%s] ALERT_WEBHOOK_ALLOW_LOOPBACK=%s. Set APP_ENV=production in production.",
            ", ".join(unsafe), settings.alert_webhook_allow_loopback,
        )
    if settings.alert_webhook_ca_bundle:
        try:
            webhook_ssl_context(settings)
        except OSError as exc:  # ssl.SSLError を含む。
            raise SecurityConfigurationError(
                f"ALERT_WEBHOOK_CA_BUNDLE could not be loaded: {settings.alert_webhook_ca_bundle}"
            ) from exc


def _validate_production_database_url(database_url: str) -> None:
    match = _POSTGRES_URL_RE.search(database_url)
    if not match:
        return
    password = match.group("pw")
    if password.lower() in _WEAK_DB_PASSWORDS:
        raise SecurityConfigurationError(
            "DATABASE_URL contains a weak default password; set a strong credential for production"
        )
