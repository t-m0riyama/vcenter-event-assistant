"""Webhook の送り先の設定と、宛先のアドレスの判定（Issue #576 の PR E2a）。"""

from __future__ import annotations

import ipaddress
import json
import socket

import pytest

from vcenter_event_assistant.security_startup import SecurityConfigurationError, validate_startup_settings
from vcenter_event_assistant.services.alerting.notification.webhook_address import refused_address_reason
from vcenter_event_assistant.services.alerting.notification.webhook_config import (
    WebhookConfigurationError,
    alerts_page_url,
    load_webhook_targets,
)
from vcenter_event_assistant.settings import Settings

CANARY = "canary-7d1f"
URL = f"https://hooks.example.test/{CANARY}"


def _settings(items: object = None, **values: object) -> Settings:
    if items is not None:
        values["alert_webhooks"] = items if isinstance(items, str) else json.dumps(items)
    return Settings(**values)


def _item(**values: object) -> dict[str, object]:
    return {"name": "ops", "url": URL, **values}


def test_defaults_and_all_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_webhook_targets(_settings()) == ()
    assert load_webhook_targets(_settings("  ")) == ()
    assert load_webhook_targets(_settings([])) == ()

    items = [_item(), _item(
        name="chat-1", format="json", secret="s", authorization="Bearer x", include_details=True,
    ), _item(name="chat-2", format="slack", secret=None, authorization=None), _item(name="chat-3", format="teams")]
    monkeypatch.setenv("ALERT_WEBHOOKS", json.dumps(items))
    first, second, *chats = load_webhook_targets(Settings())
    assert (first.name, first.format, first.secret, first.authorization, first.include_details) == (
        "ops", "json", None, None, False,
    )
    assert first.url.get_secret_value() == URL
    assert second.secret is not None and second.authorization is not None
    assert (second.format, second.include_details) == ("json", True)
    assert [(c.format, c.secret, c.authorization) for c in chats] == [("slack", None, None), ("teams", None, None)]
    assert (second.secret.get_secret_value(), second.authorization.get_secret_value()) == ("s", "Bearer x")


def test_values_are_not_in_repr() -> None:
    settings = _settings([_item(secret=CANARY, authorization=CANARY)])
    assert CANARY not in repr(settings) + str(settings) + repr(load_webhook_targets(settings))


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        pytest.param("{" + CANARY, "JSON", id="not-json"),
        pytest.param("[" * 100_000, "JSON", id="too-deep"),
        pytest.param({"name": "ops", "url": URL}, "JSON", id="not-a-list"),
        pytest.param([CANARY], "1 件目", id="not-an-object"),
        pytest.param([_item(), {"url": URL}], "2 件目", id="no-name"),
        pytest.param([_item(name=URL)], "1 件目", id="url-in-name"),
        pytest.param([_item(name="n" * 65)], "1 件目", id="name-too-long"),
        pytest.param([_item(name="Email")], "1 件目", id="reserved-name"),
        pytest.param([_item(), _item(name="OPS")], "2 件目", id="duplicate-name"),
        pytest.param([_item(name=f"t{i}") for i in range(11)], "10", id="too-many"),
        pytest.param([_item(**{CANARY: 1})], "ops", id="unknown-key"),
        pytest.param([_item(url=None)], "ops", id="no-url"),
        pytest.param([_item(url=f"ftp://h.test/{CANARY}")], "https", id="other-scheme"),
        pytest.param([_item(url=f"https:///{CANARY}")], "ops", id="no-host"),
        pytest.param([_item(url=f"https://u:{CANARY}@h.test/")], "ops", id="userinfo"),
        pytest.param([_item(url=f"{URL}#x")], "ops", id="fragment"),
        pytest.param([_item(url=f"{URL}\n")], "ops", id="control-character"),
        pytest.param([_item(url=f"https://h.test:99999/{CANARY}")], "ops", id="bad-port"),
        pytest.param([_item(url=f"https://169.254.169.254/{CANARY}")], "ops", id="refused-ip"),
        pytest.param([_item(url=f"https://[::1]/{CANARY}")], "ops", id="loopback-ip"),
        pytest.param([_item(format=CANARY)], "ops", id="bad-format"),
        pytest.param([_item(format=[CANARY])], "ops", id="unhashable-format"),
        pytest.param([_item(secret="")], "ops", id="empty-secret"),
        pytest.param([_item(secret=1)], "ops", id="secret-not-string"),
        pytest.param([_item(authorization=f"Bearer {CANARY}\r\nX: y")], "ops", id="header-injection"),
        pytest.param([_item(authorization=f"Bearer {CANARY}あ")], "ops", id="header-not-ascii"),
        pytest.param([_item(include_details="false")], "ops", id="details-not-boolean"),
        # Teams と Slack は、署名も固定の Authorization も確かめない（Teams の「だれでも」は、付いていると失敗する）。
        *(
            pytest.param([_item(format=chat, **{key: CANARY})], f"ops: format が {chat} ", id=f"{chat}-{key}")
            for chat in ("teams", "slack") for key in ("secret", "authorization")
        ),
        # JSON の \\ud800 は、UTF-8 にできない文字になる。
        pytest.param([_item(url=f"{URL}/\ud800")], "ops", id="surrogate-in-path"),
        pytest.param([_item(url=f"{URL}?t=\ud800")], "ops", id="surrogate-in-query"),
        pytest.param([_item(url=f"https://\ud800.test/{CANARY}")], "ops", id="surrogate-in-host"),
        pytest.param([_item(secret=f"{CANARY}\ud800")], "ops", id="surrogate-in-secret"),
        pytest.param([_item(authorization=f"{CANARY}\ud800")], "ops", id="surrogate-in-authorization"),
        pytest.param([_item(), _item(name=f"{CANARY}\ud800")], "2 件目", id="surrogate-in-name"),
        pytest.param([_item(format="\ud800")], "ops", id="surrogate-in-format"),
        pytest.param([_item(**{f"{CANARY}\ud800": 1})], "ops", id="surrogate-in-key"),
        pytest.param(f'[{{"name":"ops","url":"{URL}","secret":"{CANARY}","secret":null}}]', "1 件目", id="repeated-key"),
        pytest.param(f'[{{"name":"ops","name":"{CANARY}","url":"{URL}"}}]', "1 件目", id="repeated-name"),
        # OS が IP として読む書き方と、localhost。
        *(
            pytest.param([_item(url=f"https://{host}/{CANARY}")], "ops", id=f"host-{host}")
            for host in (
                "2130706433", "0x7f.1", "127.1", "127.0.0.1.", "169.254.169.254.", "0xa9fea9fe", "0251.0376.0251.0376",
                "localhost", "LOCALHOST.", "a.localhost",
            )
        ),
    ],
)
def test_errors_name_the_target_but_not_the_values(items: object, expected: str) -> None:
    with pytest.raises(WebhookConfigurationError) as caught:
        load_webhook_targets(_settings(items))
    assert expected in str(caught.value)
    # 例外の連鎖にも、読もうとした値を残さない（JSONDecodeError.doc は全文を持つ）。
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert CANARY not in repr(caught.value)


def test_name_of_64_characters_is_accepted() -> None:
    assert load_webhook_targets(_settings([_item(name="n" * 64)]))[0].name == "n" * 64


def test_http_is_only_for_non_production() -> None:
    items = [_item(url="http://hooks.example.test/x")]
    assert len(load_webhook_targets(_settings(items))) == 1
    with pytest.raises(WebhookConfigurationError, match="https"):
        load_webhook_targets(_settings(items, app_env="production"))


@pytest.mark.parametrize("host", ["127.0.0.1", "127.1", "localhost", "a.localhost."])
def test_loopback_url_needs_the_setting(host: str) -> None:
    items = [_item(url=f"http://{host}:8080/x")]
    assert len(load_webhook_targets(_settings(items, alert_webhook_allow_loopback=True))) == 1


def test_names_are_not_looked_up_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> object:
        raise AssertionError("名前を引いた")

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, fail)
    hosts = ("hooks.example.test", "10.0.0.5", "10.5", "notlocalhost", "localhost.example.test")
    items = [_item(name=f"t{number}", url=f"https://{host}/x") for number, host in enumerate(hosts)]
    validate_startup_settings(_settings(items))


def test_development_only_settings_are_warned(caplog: pytest.LogCaptureFixture) -> None:
    items = [_item(name="plain", url=f"http://hooks.example.test/{CANARY}"), _item(name="tls")]
    validate_startup_settings(_settings(items))
    (line,) = [record.getMessage() for record in caplog.records if "ALERT_WEBHOOK" in record.getMessage()]
    assert "plain" in line and "tls" not in line and "APP_ENV" in line and CANARY not in line
    caplog.clear()
    validate_startup_settings(_settings(alert_webhook_allow_loopback=True))
    assert caplog.text.count("ALERT_WEBHOOK_ALLOW_LOOPBACK") == 1
    caplog.clear()
    validate_startup_settings(_settings([_item()]))
    assert "ALERT_WEBHOOK" not in caplog.text


def _production(**values: object) -> Settings:
    return _settings(
        app_env="production", vea_secret_key="prod-secret", vea_allow_plaintext_passwords=False,
        vcenter_allowed_host_suffixes=".corp.local", **values,
    )


def test_startup_rejects_wrong_settings(tmp_path) -> None:
    validate_startup_settings(_production(alert_webhooks=json.dumps([_item()])))
    with pytest.raises(SecurityConfigurationError, match="ALERT_WEBHOOK_ALLOW_LOOPBACK"):
        validate_startup_settings(_production(alert_webhook_allow_loopback=True))
    with pytest.raises(SecurityConfigurationError, match="ALERT_WEBHOOKS") as caught:
        validate_startup_settings(_settings("{" + CANARY))
    assert caught.value.__cause__ is None and CANARY not in repr(caught.value.__context__)

    not_pem = tmp_path / "ca.pem"
    not_pem.write_text("x")
    for path in (tmp_path / "missing.pem", not_pem):
        with pytest.raises(SecurityConfigurationError, match="ALERT_WEBHOOK_CA_BUNDLE"):
            validate_startup_settings(_settings(alert_webhook_ca_bundle=str(path)))


def test_alerts_page_url() -> None:
    assert alerts_page_url(_settings()) is None
    assert alerts_page_url(_settings(app_public_url=" ")) is None
    for given in ("https://vea.example.test/app", "https://vea.example.test/app/"):
        assert alerts_page_url(_settings(app_public_url=given)) == "https://vea.example.test/app/#/alerts"


@pytest.mark.parametrize(
    "value",
    ["vea.example.test", "ftp://vea.example.test", "https://", "https://u:p@vea.example.test", "https://h.test/?", "https://h.test/#a"],
    ids=["no-scheme", "scheme", "no-host", "userinfo", "query", "fragment"],
)
def test_wrong_public_url_is_rejected_at_startup(value: str) -> None:
    with pytest.raises(SecurityConfigurationError, match="APP_PUBLIC_URL"):
        validate_startup_settings(_settings(app_public_url=value))


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254", "fd00:ec2::254", "fd00:ec2::254%eth0", "64:ff9b::a9fe:a9fe", "::ffff:169.254.169.254",
        "2002:a9fe:a9fe::1", "2001:0:1:1::5601:5601", "169.254.1.1", "fe80::1", "224.0.0.1", "ff02::1", "0.0.0.0", "::",
        "240.0.0.1", "255.255.255.255", "::a00:1", "::ffff:0.0.0.0",
        "100.100.100.200", "168.63.129.16", "192.0.0.192", "fd20:ce::254",
        "::ffff:100.100.100.200", "::ffff:168.63.129.16", "2002:c000:c0::1", "::ffff:192.0.0.192",
    ],
)
@pytest.mark.parametrize("allow_loopback", [False, True])
def test_refused_addresses(address: str, allow_loopback: bool) -> None:
    assert refused_address_reason(ipaddress.ip_address(address), allow_loopback=allow_loopback)


@pytest.mark.parametrize("address", ["127.0.0.1", "127.1.2.3", "::1", "::ffff:127.0.0.1"])
def test_loopback_addresses(address: str) -> None:
    ip = ipaddress.ip_address(address)
    assert refused_address_reason(ip, allow_loopback=False)
    assert refused_address_reason(ip, allow_loopback=True) is None


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.5", "172.16.0.1", "192.168.1.1", "fd12::1", "::ffff:10.0.0.5", "93.184.216.34", "2606:4700::1",
        # 断る一覧の隣。
        "100.100.100.201", "168.63.129.17", "192.0.0.193", "fd20:ce::255", "100.64.0.1",
    ],
)
def test_private_and_public_addresses_are_allowed(address: str) -> None:
    assert refused_address_reason(ipaddress.ip_address(address), allow_loopback=False) is None
