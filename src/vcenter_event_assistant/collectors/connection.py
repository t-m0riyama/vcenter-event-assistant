"""pyVmomi 接続ヘルパー（ブロッキング; ``asyncio.to_thread`` 経由で呼び出す）。

vCenter への SmartConnect / Disconnect と接続テスト用情報の取得を担う。
"""

from __future__ import annotations

import socket
import ssl
from contextlib import suppress
from dataclasses import dataclass
from threading import Lock, Timer
from time import monotonic
from typing import Any
from urllib.parse import urlparse

from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim, vmodl

from vcenter_event_assistant.services.vcenter_host_validation import (
    resolve_vcenter_target,
    validate_vcenter_host,
)
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings


VCENTER_HTTPS_REQUIRED = "APP_ENV=production では vCenter protocol は https のみ許可されます"


class VCenterProtocolPolicyError(ValueError):
    def __init__(self) -> None:
        super().__init__(VCENTER_HTTPS_REQUIRED)


def validate_vcenter_protocol(protocol: str, settings: Settings) -> None:
    if settings.is_production and protocol != "https":
        raise VCenterProtocolPolicyError()


@dataclass(frozen=True, slots=True)
class ConnectionInfo:
    """接続テスト API の応答に使う vCenter 製品情報。"""

    product_name: str
    product_version: str
    api_version: str
    instance_uuid: str


def parse_proxy_url(url: str | None) -> tuple[str | None, int | None]:
    """プロキシ URL を (host, port) に分解する。空の場合は (None, None)。"""
    if not url:
        return None, None
    parsed = urlparse(url)
    host = parsed.hostname
    port = parsed.port
    if host and port is None:
        port = 80
    return host, port


class _PinnedAddressSSLContext(ssl.SSLContext):
    """Keep the original TLS server name when pyVmomi connects to a numeric address."""

    def __new__(cls, server_name: str) -> _PinnedAddressSSLContext:
        context = super().__new__(cls, ssl.PROTOCOL_TLS_CLIENT)
        context._server_name = server_name
        return context

    def wrap_socket(
        self,
        sock: socket.socket,
        server_side: bool = False,
        do_handshake_on_connect: bool = True,
        suppress_ragged_eofs: bool = True,
        server_hostname: str | bytes | None = None,
        session: ssl.SSLSession | None = None,
    ) -> ssl.SSLSocket:
        return super().wrap_socket(
            sock, server_side, do_handshake_on_connect, suppress_ragged_eofs,
            server_hostname=self._server_name, session=session,
        )


def build_ssl_context(
    *, verify_ssl: bool, ca_bundle_path: str | None = None, server_name: str | None = None
) -> ssl.SSLContext:
    """HTTPS 接続用 ``SSLContext`` を組み立てる。"""
    ctx = (
        _PinnedAddressSSLContext(server_name)
        if server_name is not None
        else ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    )
    if verify_ssl:
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        if ca_bundle_path:
            ctx.load_verify_locations(cafile=ca_bundle_path)
        else:
            ctx.load_default_certs()
    else:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def connect_vcenter(
    *,
    host: str,
    protocol: str = "https",
    port: int,
    username: str,
    password: str,
    proxy_url: str | None = None,
    verify_ssl: bool = True,
    ca_bundle_path: str | None = None,
    http_connection_timeout: int | None = None,
):
    """vCenter セッションを確立する。呼び出し元で ``Disconnect(si)`` すること。

    pyVmomi の制約により、HTTP タイムアウトは SmartConnect の最初の
    API バージョン探索（vimServiceVersions.xml の取得）には効かない。
    探索で専用スレッドが止まることがある。インベントリ収集は空きがなければ
    待たずに失敗を記録して次の vCenter に進む。イベント取り込みは別の枠で動く。
    """
    if protocol not in {"https", "http"}:
        raise ValueError("プロトコルは https か http を指定してください。")
    # pyVmomi は負のポートを平文 HTTP の指定として扱う。
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("ポートは 1〜65535 の整数で指定してください。")
    settings = require_settings()
    validate_vcenter_protocol(protocol, settings)
    proxy_host, proxy_port = parse_proxy_url(proxy_url)
    suffixes = settings.vcenter_allowed_host_suffix_list or None
    addresses: tuple[str, ...] = ()
    if protocol == "https" and not verify_ssl and proxy_host is None:
        host, addresses = resolve_vcenter_target(host, allowed_suffixes=suffixes)
    else:
        host = validate_vcenter_host(host, allowed_suffixes=suffixes)
    kwargs: dict = dict(host=host, user=username, pwd=password, port=port, protocol=protocol)
    if http_connection_timeout is not None:
        kwargs["httpConnectionTimeout"] = http_connection_timeout
    if protocol == "https":
        kwargs["sslContext"] = build_ssl_context(
            verify_ssl=verify_ssl,
            ca_bundle_path=ca_bundle_path,
            server_name=host if addresses else None,
        )
    if proxy_host is not None:
        kwargs["httpProxyHost"] = proxy_host
        kwargs["httpProxyPort"] = proxy_port
    if addresses:
        authority = f"[{host}]" if ":" in host else host
        kwargs["customHeaders"] = {"Host": authority if port == 443 else f"{authority}:{port}"}
        for address in addresses[:-1]:
            try:
                return SmartConnect(**{**kwargs, "host": address})
            except OSError:
                continue
        kwargs["host"] = addresses[-1]
    return SmartConnect(**kwargs)


def disconnect(si) -> None:
    """pyVmomi セッションを切断する。"""
    Disconnect(si)


class RequestDeadline:
    """``with`` の中で送る要求の全体を、``seconds`` 秒で必ず終わらせる（Issue #567 の計画書 2.4）。

    ソケットの時間切れは「データが途切れた長さ」しか縛れず、少しずつ届き続ける応答や、失敗の後の片付けの
    要求で延びる。そこで、pyVmomi の ``SoapStubAdapter`` が接続を開くところを包み、

    - 接続ごとに、締め切りまでの残りを時間切れにする。残りが無ければ、開かずに ``TimeoutError`` にする。
    - 締め切りの時刻に、開いている接続を別のスレッドから切る。接続の複製（``dup``）を持っておくので、TLS の
      握手の途中（元のソケットは切り離される）でも切れる。

    出入りで溜めてある接続を閉じ、次の要求で開き直させる（ログインは Cookie で続く。**実機では未確認**）。
    締め切りを過ぎた後の例外は、切られた接続の読み残しなど形がさまざまなので、``TimeoutError`` に揃える。
    ホスト名の問い合わせ（``getaddrinfo``）は途中で止められず、締め切りの外にある。
    入れ子にせず、1 つの stub を 1 つのスレッドだけで使う。
    """

    def __init__(self, stub: Any, seconds: float) -> None:
        self._stub = stub
        self._seconds = seconds
        self._lock = Lock()
        self._opened: list[socket.socket] = []
        self._expired = False

    def __enter__(self) -> RequestDeadline:
        self._end = monotonic() + self._seconds
        self._stub.DropConnections()
        self._timer = Timer(max(0.0, self._seconds), self._cut)
        self._timer.daemon = True
        self._timer.start()
        self._scheme = self._stub.scheme
        self._stub.scheme = self._connection
        return self

    def __exit__(self, kind: Any, exc: BaseException | None, trace: Any) -> None:
        self._stub.scheme = self._scheme
        self._timer.cancel()
        expired = monotonic() >= self._end
        try:
            self._stub.DropConnections()
        finally:
            with self._lock:
                self._expired = True
                opened, self._opened = self._opened, []
            for copy in opened:
                copy.close()
        if expired and isinstance(exc, Exception) and not isinstance(exc, TimeoutError):
            raise TimeoutError from exc

    def _remaining(self) -> float:
        remaining = self._end - monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def _connection(self, *args: Any, **kwargs: Any) -> Any:
        connection = self._scheme(*args, **kwargs)
        connection._create_connection = self._open
        return connection

    def _open(self, address: tuple[str, int], _timeout: Any = None, source_address: Any = None) -> socket.socket:
        # ホスト名の問い合わせは途中で止められないので、締め切りの後には始めない。
        self._remaining()
        # 宛先が複数あっても合計が延びないよう、1 つずつ残りの時間で開く。受信の時間切れにも同じ値が残る。
        error: OSError = OSError("no address")
        for *_, target in socket.getaddrinfo(*address, type=socket.SOCK_STREAM):
            try:
                opened = socket.create_connection(target[:2], self._remaining(), source_address)
            except OSError as exc:
                error = exc
                continue
            with self._lock:
                if self._expired:
                    opened.close()
                    raise TimeoutError
                try:
                    self._opened.append(opened.dup())
                except OSError:
                    opened.close()
                    raise
            return opened
        raise error

    def _cut(self) -> None:
        with self._lock:
            self._expired = True
            for copy in self._opened:
                with suppress(OSError):
                    copy.shutdown(socket.SHUT_RDWR)


def read_connection_info(si) -> ConnectionInfo:
    """接続済みセッションから vCenter 製品情報を読み取る。

    Args:
        si: ``SmartConnect`` が返した ServiceInstance。

    Returns:
        製品名・バージョン・API バージョン・インスタンス UUID。
    """
    content = si.RetrieveContent()
    about = content.about
    return ConnectionInfo(
        product_name=about.name or "",
        product_version=about.version or "",
        api_version=about.apiVersion or "",
        instance_uuid=about.instanceUuid or "",
    )


def _exception_reason(exc: BaseException) -> str:
    """例外の理由を 1 行の文にする。

    pyVmomi の fault は ``str()`` がオブジェクトのダンプになるため、``msg`` か型名を使う。
    よくあるログインの失敗は日本語の固定の文にする。
    """
    if isinstance(exc, vim.fault.InvalidLogin):
        return "ユーザー名またはパスワードが正しくありません。"
    if isinstance(exc, vmodl.MethodFault):
        msg = (getattr(exc, "msg", None) or "").strip()
        return msg or type(exc).__name__
    return str(exc)


def format_connection_error_detail(
    *,
    protocol: str,
    host: str,
    port: int,
    exc: BaseException,
) -> str:
    """接続失敗メッセージを API 向けに整形する（画面にそのまま出すので日本語）。"""
    endpoint = f"{protocol}://{host}:{port}"
    if isinstance(exc, ssl.SSLError):
        return f"SSL 証明書を検証できませんでした（{endpoint}）: {exc}"
    cause = exc.__cause__
    if isinstance(cause, ssl.SSLError):
        return f"SSL 証明書を検証できませんでした（{endpoint}）: {cause}"
    return f"vCenter に接続できませんでした（{endpoint}）: {_exception_reason(exc)}"
