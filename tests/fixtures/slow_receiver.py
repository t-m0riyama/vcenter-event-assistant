"""127.0.0.1 で待ち受け、応答しないか、終わらない応答を送り続ける受け側。

共通の DNS の差し替え（``tests/conftest.py``）は 127.0.0.1 も外の番地にするので、使うテストは
``socket.getaddrinfo`` を ``REAL_GETADDRINFO`` に戻す。
"""

from __future__ import annotations

import socket
import ssl
from contextlib import suppress
from threading import Event, Thread
from typing import Any

REAL_GETADDRINFO = socket.getaddrinfo


class Receiver:
    """応答の仕方の悪い受け側。``silent`` は何も返さず、ほかは終わらない応答を少しずつ送り続ける。

    ``dribble-status`` は最初の行、``dribble-body`` は本文、``dribble-tls`` は TLS の握手の途中で遅くなる。
    本文の長さの伝え方を変えたものが、``dribble-length``（Content-Length）と ``dribble-chunked``（chunked）。
    """

    def __init__(self, mode: str, context: ssl.SSLContext | None) -> None:
        self.mode, self.context = mode, context
        self.closed = Event()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with suppress(OSError):
            while True:
                conn, _ = self.server.accept()
                Thread(target=self._answer, args=(conn,), daemon=True).start()

    def _answer(self, conn: Any) -> None:
        with suppress(OSError):
            if self.mode == "dribble-tls":
                conn.recv(65536)
                # 長さ 16 KB の握手のレコードの、頭だけを送って続きを遅らせる。
                conn.sendall(b"\x16\x03\x03\x40\x00\x02\x00\x3f\xfc")
            elif self.context is not None:
                conn = self.context.wrap_socket(conn, server_side=True)
            if self.mode != "dribble-tls":
                conn.recv(65536)
            if self.mode == "dribble-body":
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/xml\r\n\r\n<")
            if self.mode in ("dribble-length", "dribble-chunked"):
                framing = b"Content-Length: 999999" if self.mode == "dribble-length" else b"Transfer-Encoding: chunked"
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/xml\r\n" + framing + b"\r\n\r\n")
                conn.sendall(b"1\r\n<\r\n" if self.mode == "dribble-chunked" else b"<")
            while not self.closed.wait(0.02):
                if self.mode != "silent":
                    conn.sendall(b"1\r\na\r\n" if self.mode == "dribble-chunked" else b"a")
        conn.close()

    def close(self) -> None:
        self.closed.set()
        self.server.close()
