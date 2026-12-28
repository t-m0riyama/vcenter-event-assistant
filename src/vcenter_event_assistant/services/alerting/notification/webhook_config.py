"""Webhook の送り先の設定（Issue #576 の PR E2a）。

URL は、それだけで投稿できるトークンを含むことがある。誤りの文に出すのは送り先の名前だけにし、名前が使えないときは
何件目かを書く。例外の連鎖にも値を残さないよう、値を持つ例外（``JSONDecodeError`` など）は受けた所で捨てる。
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from dataclasses import dataclass
from typing import Any, Literal, cast

import httpx
from pydantic import SecretStr

from vcenter_event_assistant.services.address_checks import IpAddress
from vcenter_event_assistant.services.alerting.notification.webhook_address import refused_address_reason
from vcenter_event_assistant.settings import Settings

WebhookFormat = Literal["json", "teams", "slack"]

MAX_WEBHOOK_TARGETS = 10
# ルールの通知先（``alert_rules.notify_targets``）での、Webhook の名前の前に付ける印。
WEBHOOK_NOTIFY_PREFIX = "webhook:"
# 名前は配送の ``destination``（64 文字）に入る。通知先の一覧では ``webhook:名前`` と書くので、``:`` は使えない。
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# 履歴の ``channel`` と、メールの通知先の名前。
_RESERVED_NAMES = frozenset({"email", "webhook", "mock", "none", "multiple"})
_FORMATS = ("json", "teams", "slack")
_KEYS = frozenset({"name", "url", "format", "secret", "authorization", "include_details"})
# ヘッダーに書ける値。前後の空白、改行、ASCII でない文字は、送るときに値の入った例外になる。
_HEADER_VALUE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?")


def is_webhook_name(name: str) -> bool:
    """送り先の名前に使える文字列か（設定にあるかは見ない）。"""
    return _NAME.fullmatch(name) is not None and name.lower() not in _RESERVED_NAMES


class WebhookConfigurationError(ValueError):
    """設定の誤り。文には、送り先の名前か何件目かだけを書く。"""


@dataclass(frozen=True)
class WebhookTarget:
    """1 つの送り先。秘密の値は ``SecretStr`` で持ち、``repr`` に出さない。"""

    name: str
    url: SecretStr
    format: WebhookFormat = "json"
    secret: SecretStr | None = None
    authorization: SecretStr | None = None
    include_details: bool = False


def load_webhook_targets(settings: Settings) -> tuple[WebhookTarget, ...]:
    """``ALERT_WEBHOOKS`` を読む。未設定なら空。

    Raises:
        WebhookConfigurationError: 形が違うか、使えない値があるとき。
    """
    raw = settings.alert_webhooks.get_secret_value().strip() if settings.alert_webhooks else ""
    if not raw:
        return ()
    items = _parse_json(raw)
    if not isinstance(items, list):
        raise WebhookConfigurationError("ALERT_WEBHOOKS を JSON の配列として読めません")
    if len(items) > MAX_WEBHOOK_TARGETS:
        raise WebhookConfigurationError(f"ALERT_WEBHOOKS の送り先は {MAX_WEBHOOK_TARGETS} 件までです")
    targets: list[WebhookTarget] = []
    seen: set[str] = set()
    for number, item in enumerate(items, start=1):
        if isinstance(item, _RepeatedKeys):
            raise WebhookConfigurationError(f"ALERT_WEBHOOKS の {number} 件目に、同じ項目が 2 回以上あります")
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise WebhookConfigurationError(
                f"ALERT_WEBHOOKS の {number} 件目の name が使えません"
                "（英数字で始まる 64 文字までの英数字・「.」・「_」・「-」）"
            )
        if name.lower() in _RESERVED_NAMES or name.lower() in seen:
            raise WebhookConfigurationError(f"ALERT_WEBHOOKS の {number} 件目の name は、予約の名前か、ほかの項目と同じです")
        seen.add(name.lower())
        if problem := _problem(item, settings):
            raise WebhookConfigurationError(f"ALERT_WEBHOOKS の {name}: {problem}")
        targets.append(WebhookTarget(
            name=name,
            url=SecretStr(item["url"]),
            format=cast(WebhookFormat, item.get("format", "json")),
            secret=_secret(item.get("secret")),
            authorization=_secret(item.get("authorization")),
            include_details=item.get("include_details", False),
        ))
    return tuple(targets)


def alerts_page_url(settings: Settings) -> str | None:
    """本文に入れる、通知履歴の画面の URL。``APP_PUBLIC_URL`` が未設定なら None。"""
    if settings.app_public_url is None:
        return None
    url = _parse_url(settings.app_public_url)
    if url is None or url.scheme not in ("http", "https") or "?" in settings.app_public_url:
        raise WebhookConfigurationError(
            "APP_PUBLIC_URL は、https:// か http:// で始まる URL にしてください（利用者名・? ・# は使えません）"
        )
    return f"{str(url).rstrip('/')}/#/alerts"


def is_development_only_url(target: WebhookTarget) -> bool:
    """本番では使えない ``http://`` の送り先か。"""
    return httpx.URL(target.url.get_secret_value()).scheme != "https"


class _RepeatedKeys:
    """同じ項目が 2 回以上あるオブジェクト。後のもので黙って上書きすると、署名の鍵などが消える。"""


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any] | _RepeatedKeys:
    values = dict(pairs)
    return values if len(values) == len(pairs) else _RepeatedKeys()


def _parse_json(raw: str) -> Any:
    try:
        return json.loads(raw, object_pairs_hook=_object)
    except (ValueError, RecursionError):
        return None


def _parse_url(value: object) -> httpx.URL | None:
    """ホストのある、利用者名と ``#`` の無い URL。それ以外は None。"""
    if not isinstance(value, str):
        return None
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, UnicodeError):  # UnicodeError は、UTF-8 にできない文字（単独のサロゲート）。
        return None
    if not url.raw_host or url.userinfo or "#" in value or not (url.port is None or 1 <= url.port <= 65535):
        return None
    return url


def _literal_ip(host: str) -> IpAddress | None:
    """ホストを OS が IP として読むなら、その IP。``127.1``・``2130706433`` などの書き方と、末尾の点を含む。"""
    host = host.removesuffix(".")
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except OSError:
        return None


def _host_problem(host: str, *, allow_loopback: bool) -> str | None:
    """名前を引かずに分かる、送れないホスト。ほかの名前は、送る直前に、解決したアドレスを確かめる。"""
    ip = _literal_ip(host)
    if ip is not None:
        return refused_address_reason(ip, allow_loopback=allow_loopback)
    if not allow_loopback and f".{host.lower().removesuffix('.')}".endswith(".localhost"):
        return "ループバック"
    return None


def _is_utf8(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _secret(value: str | None) -> SecretStr | None:
    return None if value is None else SecretStr(value)


def _problem(item: dict[str, Any], settings: Settings) -> str | None:
    """使えない理由。値も、知らない項目の名前も書かない（鍵を項目の名前の所に書いた誤りがありうる）。"""
    if item.keys() - _KEYS:
        return f"知らない項目があります（使えるのは {'・'.join(sorted(_KEYS))}）"
    url = _parse_url(item.get("url"))
    if url is None:
        return "url が使えません（利用者名・# は使えません）"
    if url.scheme != "https" and (url.scheme != "http" or settings.is_production):
        return "url は https:// にしてください（http:// は、APP_ENV が production でないときだけ使えます）"
    if reason := _host_problem(url.raw_host.decode("ascii"), allow_loopback=settings.alert_webhook_allow_loopback):
        return f"url のアドレスには送れません（{reason}）"
    if item.get("format", "json") not in _FORMATS:
        return f"format は {'・'.join(_FORMATS)} のどれかにしてください"
    secret = item.get("secret")
    if secret is not None and not (isinstance(secret, str) and secret.strip() and _is_utf8(secret)):
        return "secret は、UTF-8 で書ける空でない文字列にしてください（署名しないなら項目ごと消す）"
    authorization = item.get("authorization")
    if authorization is not None and not (isinstance(authorization, str) and _HEADER_VALUE.fullmatch(authorization)):
        return "authorization に使えない文字があります（ASCII だけ。改行と前後の空白は使えません）"
    if (chat := item.get("format", "json")) != "json" and (secret is not None or authorization is not None):
        # Teams の「だれでも」は Authorization が付いていると失敗し、ほかの認証は期限のあるトークンが要る。Slack の
        # 文書には、どちらを確かめるとも書かれていない。守られていると思わせないよう、黙って送らずに断る。
        return f"format が {chat} の送り先では、secret と authorization は使えません（URL だけで送る。項目ごと消す）"
    if not isinstance(item.get("include_details", False), bool):
        return "include_details は true か false にしてください"
    return None
