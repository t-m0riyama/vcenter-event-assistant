"""Webhook の送信（Issue #576 の PR E2a）。手元のサーバーだけにつなぎ、名前の解決は差し替える。

``local_network_only`` が、手元のほかの名前の解決と接続を塞ぐ（送信の側が壊れても、外へは出ない）。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import logging.config
import socket
import ssl
import subprocess
import sys
import threading
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from vcenter_event_assistant.logging_config import build_logging_dict, configure_logging
from vcenter_event_assistant.services.alerting.notification import webhook_channel
from vcenter_event_assistant.services.alerting.notification.webhook_channel import WebhookChannel, WebhookOutcome
from vcenter_event_assistant.services.alerting.notification.webhook_config import WebhookTarget, load_webhook_targets
from vcenter_event_assistant.settings import Settings, get_settings

pytestmark = pytest.mark.needs_loopback

NAME = "hook.example.test"
CANARY = "canary-7d1f"
BODY = '{"version":1,"subject":"負荷"}'
_REAL_RESOLVE = webhook_channel._resolve
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"

# conftest が全部のテストで差し替えるので、その前の本物を取っておく。
_REAL_GETADDRINFO = socket.getaddrinfo
# 相手を待つ所の上限。壊れたときに、止まらずに失敗して終わらせる。
WAIT_SECONDS = 5

Reply = Callable[[asyncio.StreamWriter], Awaitable[None]]


class Server:
    def __init__(self) -> None:
        self.port = 0
        self.requests: list[tuple[str, dict[str, str], bytes]] = []

    async def wait_for_request(self) -> None:
        async with asyncio.timeout(WAIT_SECONDS):
            while not self.requests:
                await asyncio.sleep(0.01)


@asynccontextmanager
async def serve(reply: bytes | Reply = OK, *, tls: ssl.SSLContext | None = None) -> AsyncIterator[Server]:
    server = Server()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii").split("\r\n")
            headers = {k.lower(): v for k, v in (line.split(": ", 1) for line in head[1:] if line)}
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            server.requests.append((head[0], headers, body))
            if callable(reply):
                await reply(writer)
            else:
                writer.write(reply)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()

    listener = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=tls)
    server.port = listener.sockets[0].getsockname()[1]
    try:
        yield server
    finally:
        listener.close()


@pytest.fixture(autouse=True)
def local_network_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """手元だけを通す。ほかの名前を引こうとするか、ほかへつなごうとしたテストは失敗させる。"""
    refused: list[str] = []
    real_connect = socket.socket.connect

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if host != "localhost":
                refused.append(f"resolve {host}")
                raise socket.gaierror("refused by the test") from None
        return _REAL_GETADDRINFO(host, *args, **kwargs)

    def connect(self: socket.socket, address: Any) -> None:
        if self.family != socket.AF_UNIX and not ipaddress.ip_address(address[0]).is_loopback:
            refused.append(f"connect {address[0]}")
            raise ConnectionRefusedError("refused by the test")
        real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    yield
    assert refused == []


@pytest.fixture(autouse=True)
def resolved(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """名前の解決の結果。テストは中身を書き換える（外の DNS は引かない）。"""
    addresses = ["127.0.0.1"]

    async def resolve(host: str, port: int) -> list[str]:
        return list(addresses)

    monkeypatch.setattr(webhook_channel, "_resolve", resolve)
    return addresses


def _channel(**values: object) -> WebhookChannel:
    return WebhookChannel(Settings(**{"alert_webhook_allow_loopback": True, **values}))


def _target(url: str, **values: object) -> WebhookTarget:
    items = [{"name": "ops", "url": url, **values}]
    return load_webhook_targets(Settings(alert_webhooks=json.dumps(items), alert_webhook_allow_loopback=True))[0]


def _reply(status: str, headers: str = "") -> bytes:
    return f"HTTP/1.1 {status}\r\n{headers}Content-Length: {len(CANARY)}\r\n\r\n{CANARY}".encode()


async def test_request_is_pinned_and_signed(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1797938799.9]
    monkeypatch.setattr(webhook_channel.time, "time", lambda: clock[0])
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    async with serve() as server:
        target = _target(f"http://{NAME}:{server.port}/a%2Fb?t=1", secret="鍵", authorization="Bearer x")
        assert await _channel().send(target, BODY) == WebhookOutcome("succeeded")
        clock[0] += 60
        await _channel().send(target, BODY)
    for (line, headers, body), at in zip(server.requests, ("1797938799", "1797938859"), strict=True):
        assert line == "POST /a%2Fb?t=1 HTTP/1.1"
        assert headers["host"] == f"{NAME}:{server.port}"
        assert headers["content-type"] == "application/json"
        assert headers["authorization"] == "Bearer x"
        assert body == BODY.encode()
        assert headers["x-vea-timestamp"] == at
        expected = hmac.new("鍵".encode(), f"{at}.".encode() + body, hashlib.sha256).hexdigest()
        assert headers["x-vea-signature"] == f"v1={expected}"


async def test_no_authentication_headers_without_settings() -> None:
    async with serve() as server:
        assert (await _channel().send(_target(f"http://{NAME}:{server.port}/"), BODY)).result == "succeeded"
    assert not {"authorization", "x-vea-signature", "x-vea-timestamp"} & server.requests[0][1].keys()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("200 OK", "succeeded"), ("202 Accepted", "succeeded"),
        ("301 Moved", "failed"), ("302 Found", "failed"), ("307 Temporary Redirect", "failed"),
        ("400 Bad Request", "failed"), ("401 Unauthorized", "failed"), ("404 Not Found", "failed"), ("410 Gone", "failed"),
        ("408 Request Timeout", "retry"), ("429 Too Many Requests", "retry"),
        ("500 Internal Server Error", "retry"), ("503 Service Unavailable", "retry"),
    ],
    ids=lambda value: value.split(" ")[0],
)
async def test_result_by_status(status: str, expected: str) -> None:
    async with serve() as elsewhere:
        location = f"Location: http://127.0.0.1:{elsewhere.port}/{CANARY}\r\n"
        async with serve(_reply(status, location)) as server:
            outcome = await _channel().send(_target(f"http://{NAME}:{server.port}/"), BODY)
    assert outcome.result == expected
    assert outcome.error_message == (None if expected == "succeeded" else f"HTTP {status.split(' ')[0]}")
    assert len(server.requests) == 1 and elsewhere.requests == []


@pytest.mark.parametrize("name", ["teams", "slack"])
async def test_chat_is_sent_and_judged_by_the_status_alone(name: str, log: Callable[[], str]) -> None:
    """Workflows は 202、Slack は 200 で受ける。応答の本文は読まず、ログにも出さない。"""
    async with serve(_reply("202 Accepted")) as good, serve(_reply("404 Not Found")) as bad:
        outcomes = [
            await _channel().send(_target(f"http://{NAME}:{server.port}/", format=name), BODY) for server in (good, bad)
        ]
    assert outcomes == [WebhookOutcome("succeeded"), WebhookOutcome("failed", "HTTP 404")]
    ((_, headers, body),) = good.requests
    assert body == BODY.encode() and headers["content-type"] == "application/json"
    assert not {"authorization", "x-vea-signature", "x-vea-timestamp"} & headers.keys()
    assert CANARY not in log()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("30", 30), (" 7 ", 7), ("0", 0), ("0" * 50 + "9", 9), ("9" * 5000, 3600), ("3601", 3600),
        ("Sat, 26 Dec 2026 00:02:00 GMT", 120), ("Sat, 26 Dec 2026 00:02:00 -0000", 120),
        ("Fri, 31 Dec 9999 23:59:59 GMT", 3600), ("Fri, 25 Dec 2026 00:00:00 GMT", None),
        ("-5", None), ("1.5", None), ("٣", None), ("", None), (CANARY, None), ("Sat, 99 Dec 2026 00:02:00 GMT", None),
    ],
    ids=["seconds", "spaces", "zero", "leading-zeros", "huge", "over-the-limit", "date", "date-without-zone", "far-date",
         "past-date", "negative", "fraction", "other-digits", "empty", "broken", "broken-date"],
)
def test_retry_after_value(monkeypatch: pytest.MonkeyPatch, value: str, expected: int | None) -> None:
    now = datetime(2026, 12, 26, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(webhook_channel.time, "time", lambda: now)
    assert webhook_channel._retry_after(value, 3600) == expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [("429 x", 90), ("503 x", 90), ("500 x", None), ("400 x", None), ("200 x", None)], ids=lambda v: str(v)[:3],
)
async def test_retry_after_is_read_from_429_and_503(status: str, expected: int | None) -> None:
    async with serve(_reply(status, "Retry-After: 90\r\n")) as server:
        target = _target(f"http://{NAME}:{server.port}/")
        assert (await _channel().send(target, BODY)).retry_after == expected
        if expected:  # 上限は、再送の間隔の上限。
            assert (await _channel(alert_retry_max_seconds=60).send(target, BODY)).retry_after == 60


@pytest.mark.parametrize(
    "addresses",
    [["169.254.169.254"], ["127.0.0.1", "169.254.169.254"], ["127.0.0.1", "fd00:ec2::254"], ["127.0.0.1", "::ffff:169.254.169.254"]],
    ids=["metadata", "one-of-two", "one-of-two-ipv6", "one-of-two-mapped"],
)
async def test_nothing_is_sent_when_any_address_is_refused(resolved: list[str], addresses: list[str]) -> None:
    resolved[:] = addresses
    async with serve() as server:
        outcome = await _channel().send(_target(f"http://{NAME}:{server.port}/"), BODY)
    assert outcome.result == "retry" and "アドレス" in (outcome.error_message or "")
    assert server.requests == []


async def test_loopback_is_refused_by_default() -> None:
    async with serve() as server:
        channel = _channel(alert_webhook_allow_loopback=False)
        assert (await channel.send(_target(f"http://{NAME}:{server.port}/"), BODY)).result == "retry"
    assert server.requests == []


async def test_name_that_does_not_resolve(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(host: str, port: int) -> list[str]:
        raise OSError(CANARY)

    monkeypatch.setattr(webhook_channel, "_resolve", fail)
    outcome = await _channel().send(_target(f"http://{NAME}/"), BODY)
    assert outcome == WebhookOutcome("retry", "送り先の名前を解決できませんでした")


def _channel_with_real_resolver(monkeypatch: pytest.MonkeyPatch) -> WebhookChannel:
    monkeypatch.setattr(webhook_channel, "_resolve", _REAL_RESOLVE)
    return _channel()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "2130706433"])
async def test_real_name_resolution(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    channel = _channel_with_real_resolver(monkeypatch)
    if host == "2130706433":  # OS は IP として読む。差し替えの側では名前に見えるので、ここだけ通す。
        monkeypatch.setattr(socket, "getaddrinfo", _REAL_GETADDRINFO)
    async with serve() as server:
        assert (await channel.send(_target(f"http://{host}:{server.port}/"), BODY)).result == "succeeded"
    assert len(server.requests) == 1


async def test_failure_of_real_name_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> object:
        raise socket.gaierror(CANARY)

    channel = _channel_with_real_resolver(monkeypatch)
    monkeypatch.setattr(socket, "getaddrinfo", fail)
    outcome = await channel.send(_target(f"http://{NAME}/"), BODY)
    assert outcome == WebhookOutcome("retry", "送り先の名前を解決できませんでした")


async def test_stuck_resolver_does_not_use_the_shared_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """メールの送信などが使う共用の枠（``asyncio.to_thread``）を、止まった DNS がふさがない。"""
    monkeypatch.setattr(webhook_channel, "WEBHOOK_TIMEOUT_SECONDS", 0.2)
    released = threading.Event()
    calls: list[str] = []

    def stuck(host: str, *args: object, **kwargs: object) -> object:
        calls.append(host)
        released.wait(WAIT_SECONDS * 2)
        raise socket.gaierror("stuck")

    channel = _channel_with_real_resolver(monkeypatch)
    monkeypatch.setattr(socket, "getaddrinfo", stuck)
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
    limit = webhook_channel.MAX_NAME_LOOKUPS
    try:
        outcomes = await asyncio.gather(*(channel.send(_target(f"http://{NAME}/"), BODY) for _ in range(limit)))
        assert {outcome.error_message for outcome in outcomes} == {"時間切れ（0.2 秒）"}
        async with asyncio.timeout(WAIT_SECONDS / 2):
            assert await asyncio.to_thread(lambda: "ran") == "ran"
        # 上限まで止まっている間は、待たずに断る（スレッドを増やし続けない）。
        assert "名前" in str(await channel.send(_target(f"http://{NAME}/"), BODY))
        assert len(calls) == limit
    finally:
        released.set()
    # 止まった問い合わせが終われば、また引ける。
    monkeypatch.setattr(socket, "getaddrinfo", _REAL_GETADDRINFO)
    monkeypatch.setattr(webhook_channel, "WEBHOOK_TIMEOUT_SECONDS", WAIT_SECONDS)
    async with serve() as server, asyncio.timeout(WAIT_SECONDS):
        while (await channel.send(_target(f"http://127.0.0.1:{server.port}/"), BODY)).result != "succeeded":
            await asyncio.sleep(0.01)


def test_stuck_resolver_does_not_delay_the_exit() -> None:
    code = """
import asyncio, json, socket, time
from vcenter_event_assistant.services.alerting.notification import webhook_channel as w
from vcenter_event_assistant.services.alerting.notification.webhook_config import load_webhook_targets
from vcenter_event_assistant.settings import Settings
socket.getaddrinfo = lambda *a, **k: time.sleep(60)
w.WEBHOOK_TIMEOUT_SECONDS = 0.2
settings = Settings(alert_webhooks=json.dumps([{"name": "ops", "url": "https://hook.example.test/"}]))
print(asyncio.run(w.WebhookChannel(settings).send(load_webhook_targets(settings)[0], "{}")).result)
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, check=False)
    assert (result.returncode, result.stdout.strip()) == (0, "retry"), result.stderr


async def test_body_that_is_not_text_fails_without_an_exception() -> None:
    outcome = await _channel().send(_target(f"http://{NAME}/"), f"{CANARY}\ud800")
    assert outcome.result == "failed" and CANARY not in repr(outcome)


async def test_next_address_is_tried_only_when_connecting_fails(resolved: list[str]) -> None:
    resolved[:] = ["::1", "127.0.0.1"]  # サーバーは IPv4 だけで待つ。
    async with serve() as server:
        assert (await _channel().send(_target(f"http://{NAME}:{server.port}/"), BODY)).result == "succeeded"

    async def drop(writer: asyncio.StreamWriter) -> None:
        writer.close()

    resolved[:] = ["127.0.0.1", "127.0.0.1"]
    async with serve(drop) as server:
        assert (await _channel().send(_target(f"http://{NAME}:{server.port}/"), BODY)).result == "retry"
    assert len(server.requests) == 1


async def test_whole_attempt_has_a_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webhook_channel, "WEBHOOK_TIMEOUT_SECONDS", 0.5)

    async def drip(writer: asyncio.StreamWriter) -> None:
        # 1 回の読み取りは短い間隔で進むので、操作ごとの時間切れには当たらない。
        writer.write(b"HTTP/1.1 200 OK\r\n")
        for number in range(100):
            writer.write(f"X-{number}: x\r\n".encode())
            await writer.drain()
            await asyncio.sleep(0.1)

    async with serve(drip) as server:
        async with asyncio.timeout(3):
            outcome = await _channel().send(_target(f"http://{NAME}:{server.port}/"), BODY)
    assert outcome == WebhookOutcome("retry", "時間切れ（0.5 秒）")

    async def slow(host: str, port: int) -> list[str]:
        await asyncio.sleep(10)
        return []

    monkeypatch.setattr(webhook_channel, "_resolve", slow)
    async with asyncio.timeout(3):
        assert (await _channel().send(_target(f"http://{NAME}/"), BODY)).result == "retry"


async def test_response_body_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webhook_channel, "WEBHOOK_TIMEOUT_SECONDS", 1)

    async def endless(writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
        for _ in range(100):
            writer.write(b"1\r\nx\r\n")
            await writer.drain()
            await asyncio.sleep(0.1)

    async with serve(endless) as server:
        assert (await _channel().send(_target(f"http://{NAME}:{server.port}/"), BODY)).result == "succeeded"


async def test_cancellation_passes_through() -> None:
    async def hang(writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(5)

    async with serve(hang) as server:
        task = asyncio.create_task(_channel().send(_target(f"http://{NAME}:{server.port}/"), BODY))
        await server.wait_for_request()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# --- 証明書の検証（IP に固定した接続） ---


class Authority:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test CA")])
        usage = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
        self._cert = (
            self._builder(name, name, self._key)
            .add_extension(x509.BasicConstraints(True, None), True)
            .add_extension(usage, True)
            .sign(self._key, hashes.SHA256())
        )
        self.path = folder / "ca.pem"
        self.path.write_bytes(self._cert.public_bytes(serialization.Encoding.PEM))

    def _builder(self, subject: x509.Name, issuer: x509.Name, key: ec.EllipticCurvePrivateKey) -> x509.CertificateBuilder:
        now = datetime.now(timezone.utc)
        return (
            x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self._key.public_key()), False)
        )

    def server_context(self, name: x509.GeneralName) -> ssl.SSLContext:
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test server")])
        cert = (
            self._builder(subject, self._cert.subject, key)
            .add_extension(x509.SubjectAlternativeName([name]), False)
            .sign(self._key, hashes.SHA256())
        )
        path = self._folder / "server.pem"
        path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path)
        return context


async def test_certificate_is_checked_by_name_while_pinned(tmp_path: Path) -> None:
    authority = Authority(tmp_path)
    context = authority.server_context(x509.DNSName(NAME))
    server_names: list[str | None] = []
    context.sni_callback = lambda _socket, name, _context: server_names.append(name)
    async with serve(tls=context) as server:
        # 名前の最後の「.」は、証明書の名前とは比べない。
        for host in (NAME, f"{NAME}."):
            outcome = await _channel(alert_webhook_ca_bundle=str(authority.path)).send(
                _target(f"https://{host}:{server.port}/"), BODY
            )
            assert outcome.result == "succeeded"
        assert server_names == [NAME, NAME]
        assert server.requests[0][1]["host"] == f"{NAME}:{server.port}"
        # CA を足さなければ信頼しない。
        assert "ALERT_WEBHOOK_CA_BUNDLE" in str(await _channel().send(_target(f"https://{NAME}:{server.port}/"), BODY))
    assert len(server.requests) == 2


@pytest.mark.parametrize(
    "name",
    [x509.DNSName("other.example.test"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))],
    ids=["other-name", "only-the-pinned-address"],
)
async def test_certificate_for_another_name_is_refused(tmp_path: Path, name: x509.GeneralName) -> None:
    authority = Authority(tmp_path)
    async with serve(tls=authority.server_context(name)) as server:
        outcome = await _channel(alert_webhook_ca_bundle=str(authority.path)).send(
            _target(f"https://{NAME}:{server.port}/"), BODY
        )
    assert outcome.result == "retry" and "証明書" in (outcome.error_message or "")
    assert server.requests == []


def test_ca_bundle_is_added_to_the_public_ones(tmp_path: Path) -> None:
    public = webhook_channel.webhook_ssl_context(Settings())
    added = webhook_channel.webhook_ssl_context(Settings(alert_webhook_ca_bundle=str(Authority(tmp_path).path)))
    assert added.cert_store_stats()["x509_ca"] == public.cert_store_stats()["x509_ca"] + 1
    assert added.check_hostname and added.verify_mode == ssl.CERT_REQUIRED


# --- 秘密の値を漏らさない ---


@pytest.fixture
def log(tmp_path: Path) -> Iterator[Callable[[], str]]:
    """アプリの設定のハンドラで記録し、httpcore は DEBUG まで出す。書かれた全部を返す。"""
    stream = io.StringIO()
    path = tmp_path / "app.log"
    config = build_logging_dict(Settings(log_level="DEBUG", app_log_file=str(path)))
    config["handlers"]["console"]["stream"] = stream
    logging.config.dictConfig(config)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    yield lambda: stream.getvalue() + path.read_text(encoding="utf-8")
    configure_logging(get_settings())


def _secret_target(url: str) -> WebhookTarget:
    return _target(f"{url}/{CANARY}?t={CANARY}", secret=CANARY, authorization=f"Bearer {CANARY}")


async def test_secrets_are_not_logged_while_other_requests_are(
    log: Callable[[], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def resolve(host: str, port: int) -> list[str]:
        # 送信の途中（印のある文脈）で書く、アプリ自身の行。
        logging.getLogger("vcenter_event_assistant.test").info("app-line-while-sending")
        return ["127.0.0.1"]

    monkeypatch.setattr(webhook_channel, "_resolve", resolve)

    async def reply(writer: asyncio.StreamWriter) -> None:
        async with httpx.AsyncClient(trust_env=False) as client:
            await client.get(f"http://127.0.0.1:{other.port}/inside")
        writer.write(_reply("500 x", f"X-Echo: {CANARY}\r\n"))
        await writer.drain()

    async def other_request() -> None:
        async with httpx.AsyncClient(trust_env=False) as client:
            await client.get(f"http://127.0.0.1:{other.port}/outside")

    async with serve() as other, serve(reply) as server:
        outcome, _ = await asyncio.gather(
            _channel().send(_secret_target(f"http://{NAME}:{server.port}"), BODY), other_request()
        )
    text = log()
    assert outcome == WebhookOutcome("retry", "HTTP 500")
    assert "app-line-while-sending" in text
    # ほかの要求は、httpx の行も httpcore の DEBUG の行も残る。
    assert "/outside" in text and "/inside" in text and "[httpcore.http11]" in text
    assert "ops" in text and CANARY not in text

    # 送り終わったら、同じタスクの要求の行も残る。
    async with serve() as other:
        async with httpx.AsyncClient(trust_env=False) as client:
            await client.get(f"http://127.0.0.1:{other.port}/after")
    assert "/after" in log()


async def test_secrets_are_not_logged_when_sending_over_tls_fails(tmp_path: Path, log: Callable[[], str]) -> None:
    authority = Authority(tmp_path)
    async with serve(tls=authority.server_context(x509.DNSName(NAME))) as server:
        url = f"https://{NAME}:{server.port}"
        good = await _channel(alert_webhook_ca_bundle=str(authority.path)).send(_secret_target(url), BODY)
        bad = await _channel().send(_secret_target(url), BODY)
    refused = await _channel().send(_secret_target(url), BODY)
    assert [good.result, bad.result, refused.result] == ["succeeded", "retry", "retry"]
    assert CANARY not in log() + repr([good, bad, refused])


async def test_unexpected_error_shows_only_its_type(monkeypatch: pytest.MonkeyPatch, log: Callable[[], str]) -> None:
    async def fail(*args: object, **kwargs: object) -> int:
        raise RuntimeError(CANARY)

    monkeypatch.setattr(WebhookChannel, "_post", fail)
    outcome = await _channel().send(_secret_target(f"http://{NAME}"), BODY)
    assert outcome.result == "retry" and "RuntimeError" in (outcome.error_message or "")
    assert CANARY not in log() + repr(outcome)


async def test_cancelled_send_does_not_carry_secrets(log: Callable[[], str]) -> None:
    async def hang(writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(5)

    async with serve(hang) as server:
        task = asyncio.create_task(_channel().send(_secret_target(f"http://{NAME}:{server.port}"), BODY))
        await server.wait_for_request()
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as caught:
            await task
    assert CANARY not in "".join(traceback.format_exception(caught.value)) + log()
