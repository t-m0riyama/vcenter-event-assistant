"""Webhook の送信（Issue #576 の PR E2a。計画書 2.5 の「送り先の制限」「送り方」「秘密の値を漏らさない」）。

配送のジョブ（``webhook_outbox.py``）が呼ぶ。ルールからの登録は PR E3 でつなぐので、それまでは送るものが無い。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import logging
import math
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx

from vcenter_event_assistant.http_client_log_guard import http_client_logs_hidden
from vcenter_event_assistant.services.alerting.notification.webhook_address import refused_address_reason
from vcenter_event_assistant.services.alerting.notification.webhook_config import WebhookTarget
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

# 名前の解決から応答のヘッダーを読むまでの、1 回の送信の全体の上限。httpx の時間切れは操作ごとにしか効かない。
WEBHOOK_TIMEOUT_SECONDS: float = 10
_MIN_CONNECT_SECONDS = 2.0
# 同時に引く名前の数。送り先の上限（10）が一度に送っても足りる数。止まった問い合わせは時間切れの後も OS が諦める
# まで残るので、それを含めて数え、埋まっている間は引かずに断る（スレッドを増やし続けない）。
MAX_NAME_LOOKUPS = 10
_lookup_slots = threading.BoundedSemaphore(MAX_NAME_LOOKUPS)


@dataclass(frozen=True)
class WebhookOutcome:
    """1 回の送信の結果。``failed`` は、送り直しても届かないもの。

    ``error_message`` は通知履歴で viewer が読むので、応答の番号・例外の型・固定の文だけにする。``retry_after`` は、
    受け側が求めた待ちの秒数（``ALERT_RETRY_MAX_SECONDS`` まで）。
    """

    result: Literal["succeeded", "retry", "failed"]
    error_message: str | None = None
    retry_after: int | None = None


class _AddressRefused(Exception):
    """宛先に、送ってはいけないアドレスがある。"""


class _NameNotResolved(Exception):
    """送り先の名前を解決できない。"""


def webhook_ssl_context(settings: Settings) -> ssl.SSLContext:
    """OS 既定の CA に ``ALERT_WEBHOOK_CA_BUNDLE`` を足したもの（``cafile=`` で作ると、渡した CA だけになる）。"""
    context = ssl.create_default_context()
    if settings.alert_webhook_ca_bundle:
        context.load_verify_locations(cafile=settings.alert_webhook_ca_bundle)
    return context


async def _resolve(host: str, port: int) -> list[str]:
    """名前を、専用の daemon のスレッドで引く。

    ``loop.getaddrinfo()`` は ``asyncio.to_thread()`` と同じ枠を使うので、DNS が止まると、メールの送信や vCenter の
    収集まで待たせる。``ThreadPoolExecutor`` を別に作っても、プロセスの終了のときに Python が全部のスレッドを待つ。
    daemon のスレッドは待たれないので、アプリの停止も遅らせない。
    """
    loop = asyncio.get_running_loop()
    found: asyncio.Future[list[str]] = loop.create_future()

    def finish(addresses: list[str] | None) -> None:
        if found.done():  # 時間切れか取り消しの後。
            return
        if addresses is None:
            found.set_exception(OSError("name lookup failed"))
        else:
            found.set_result(addresses)

    def look_up() -> None:
        addresses: list[str] | None = None
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = [str(info[4][0]) for info in infos]
        except (OSError, UnicodeError):  # UnicodeError は、長すぎるラベルなど。
            pass
        finally:
            _lookup_slots.release()
            try:
                loop.call_soon_threadsafe(finish, addresses)
            except RuntimeError:  # 待つ側のイベントループが、もう閉じている。
                pass

    if not _lookup_slots.acquire(blocking=False):
        raise OSError("too many name lookups in progress")
    try:
        threading.Thread(target=look_up, name="webhook-name-lookup", daemon=True).start()
    except BaseException:
        _lookup_slots.release()
        raise
    return await found


def _retry_after(value: str, longest: int) -> int | None:
    """``Retry-After`` の秒数か日付を、``longest`` 秒までの待ちにする。負・過去・壊れた値は None。"""
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        digits = value.lstrip("0") or "0"
        return min(int(digits), longest) if len(digits) < 10 else longest  # 長すぎる数字は、int() が断る。
    try:
        at = parsedate_to_datetime(value)
        seconds = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp() - time.time()
    except (ValueError, TypeError, IndexError, OverflowError):
        return None
    return min(math.ceil(seconds), longest) if seconds >= 0 else None


def _outcome_for_response(response: httpx.Response, longest_wait: int) -> WebhookOutcome:
    """どの形でも番号だけで決め、応答の本文は読まない（製品の文書は、計画書 2.5 の「Teams と Slack の形」）。"""
    status = response.status_code
    if 200 <= status < 300:
        return WebhookOutcome("succeeded")
    again = status in (408, 429) or status >= 500
    wait = _retry_after(response.headers.get("Retry-After", ""), longest_wait) if status in (429, 503) else None
    return WebhookOutcome("retry" if again else "failed", f"HTTP {status}", wait)


def _is_certificate_error(exc: BaseException) -> bool:
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        current = current.__cause__ or current.__context__
    return False


class WebhookChannel:
    """設定の CA とアドレスの制限で送る。送り先ごとの状態は持たない。"""

    def __init__(self, settings: Settings) -> None:
        self._allow_loopback = settings.alert_webhook_allow_loopback
        self._ssl_context = webhook_ssl_context(settings)
        self._longest_wait = settings.alert_retry_max_seconds

    async def send(self, target: WebhookTarget, body: str) -> WebhookOutcome:
        """保存した本文を 1 回送る。取り消し（応答を受ける前）のほかは、例外を出さずに結果で返す。"""
        try:
            content = body.encode("utf-8")
        except UnicodeEncodeError:  # 単独のサロゲート。保存した本文は変わらないので、送り直しても直らない。
            outcome = WebhookOutcome("failed", "本文に、UTF-8 にできない文字があります")
        else:
            with http_client_logs_hidden():
                outcome = await self._attempt(target, content)
        if outcome.result != "succeeded":
            logger.warning(
                "Webhook not delivered: destination=%s result=%s reason=%s",
                target.name, outcome.result, outcome.error_message,
            )
        return outcome

    async def _attempt(self, target: WebhookTarget, content: bytes) -> WebhookOutcome:
        responses: list[WebhookOutcome] = []  # 応答を受けた後に、閉じる所で失敗や時間切れになっても、結果は応答で決める。
        try:
            async with asyncio.timeout(WEBHOOK_TIMEOUT_SECONDS):
                await self._post(target, content, responses)
        except asyncio.CancelledError:
            if not responses:
                raise  # 応答を受けた後の取り消しでは、届いたことを捨てない（捨てると、もう一度送る）。
        except TimeoutError:
            outcome = WebhookOutcome("retry", f"時間切れ（{WEBHOOK_TIMEOUT_SECONDS} 秒）")
        except _AddressRefused as exc:
            # 名前の解決の結果は後で変わりうるので、送り直す（つないではいない）。
            outcome = WebhookOutcome("retry", f"送り先のアドレスに送れません（{exc}）")
        except _NameNotResolved:
            outcome = WebhookOutcome("retry", "送り先の名前を解決できませんでした")
        except Exception as exc:
            # 例外の文には URL やヘッダーの値が入りうる。
            if _is_certificate_error(exc):
                outcome = WebhookOutcome(
                    "retry", "サーバーの証明書を検証できませんでした（社内の CA なら ALERT_WEBHOOK_CA_BUNDLE を設定する）"
                )
            else:
                outcome = WebhookOutcome("retry", f"送信に失敗しました（{type(exc).__name__}）")
        return responses[0] if responses else outcome

    async def _addresses(self, host: str, port: int) -> list[str]:
        """つないでよいアドレス。1 つでも送ってはいけないものがあれば、全部を断る。"""
        try:
            found = list(dict.fromkeys(await _resolve(host, port)))
        except OSError:
            found = []
        if not found:
            raise _NameNotResolved
        for address in found:
            if reason := refused_address_reason(ipaddress.ip_address(address), allow_loopback=self._allow_loopback):
                raise _AddressRefused(reason)
        return found

    async def _post(self, target: WebhookTarget, content: bytes, responses: list[WebhookOutcome]) -> None:
        url = httpx.URL(target.url.get_secret_value())
        host = url.raw_host.decode("ascii")
        addresses = await self._addresses(host, url.port or (443 if url.scheme == "https" else 80))
        headers = {
            "Host": url.netloc.decode("ascii"),
            "Content-Type": "application/json",
            "User-Agent": "vcenter-event-assistant",
            **self._authentication(target, content),
        }
        # つながらないアドレスが全体の時間を使い切らないようにする。
        connect = max(_MIN_CONNECT_SECONDS, WEBHOOK_TIMEOUT_SECONDS / len(addresses))
        timeout = httpx.Timeout(WEBHOOK_TIMEOUT_SECONDS, connect=connect)
        async with httpx.AsyncClient(verify=self._ssl_context, trust_env=False, timeout=timeout) as client:
            for position, address in enumerate(addresses, start=1):
                try:
                    # 確かめた IP につなぎ、証明書は元の名前で検証する（もう一度名前を引かせない）。
                    # 応答の本文は読まない。
                    async with client.stream(
                        "POST", url.copy_with(host=address), content=content, headers=headers,
                        extensions={"sni_hostname": host.rstrip(".")}, follow_redirects=False,
                    ) as response:
                        responses.append(_outcome_for_response(response, self._longest_wait))
                        return
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    # 要求を送る前の失敗だけ、次のアドレスを試す。
                    if position == len(addresses):
                        raise

    @staticmethod
    def _authentication(target: WebhookTarget, content: bytes) -> dict[str, str]:
        headers: dict[str, str] = {}
        if target.authorization is not None:
            headers["Authorization"] = target.authorization.get_secret_value()
        if target.secret is not None:
            timestamp = str(int(time.time()))
            key = target.secret.get_secret_value().encode("utf-8")
            signature = hmac.new(key, f"{timestamp}.".encode() + content, hashlib.sha256).hexdigest()
            headers |= {"X-VEA-Timestamp": timestamp, "X-VEA-Signature": f"v1={signature}"}
        return headers
