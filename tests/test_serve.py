"""``serve.AppServer`` の停止の扱い（Issue #483・#484）。

本物のシグナルの流れを確かめるため、小さな lifespan アプリを子プロセスで起動する。
"""

from __future__ import annotations

import signal
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
import uvicorn

from vcenter_event_assistant import serve
from vcenter_event_assistant.settings import Settings

pytestmark = [
    pytest.mark.needs_loopback,
    pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="SIGHUP のない環境（Windows）"),
]

_CHILD = textwrap.dedent(
    """
    import asyncio, signal, sys, time
    from contextlib import asynccontextmanager
    from pathlib import Path

    import uvicorn
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    from vcenter_event_assistant.plugins.remote import discoveries_aborted
    from vcenter_event_assistant.serve import serve

    mode, marker, port, sighup = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    signal.signal(signal.SIGHUP, signal.SIG_IGN if sighup == "ignore" else signal.SIG_DFL)

    @asynccontextmanager
    async def lifespan(app):
        if mode == "fail":
            raise RuntimeError("startup failed")
        if mode == "slow-start":
            # 起動中の検出に見立てる。イベントループのスレッドで同期に待つ。
            Path(str(marker) + ".starting").write_text("1")
            deadline = time.monotonic() + 30
            while not discoveries_aborted() and time.monotonic() < deadline:
                time.sleep(0.05)
            Path(str(marker) + ".aborted").write_text(str(discoveries_aborted()))
        yield
        marker.write_text("stopped")

    async def ping(request):
        return PlainTextResponse("ok")

    async def slow(request):
        Path(str(marker) + ".slow").write_text("1")
        await asyncio.sleep(30)
        return PlainTextResponse("late")

    app = Starlette(routes=[Route("/ping", ping), Route("/slow", slow)], lifespan=lifespan)
    serve(uvicorn.Config(app, host="127.0.0.1", port=port, timeout_graceful_shutdown=1))
    """
)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start(
    tmp_path: Path, mode: str = "normal", *, sighup: str = "default"
) -> tuple[subprocess.Popen[str], Path, int]:
    script = tmp_path / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    marker = tmp_path / "marker"
    port = _free_port()
    process = subprocess.Popen(
        [sys.executable, str(script), mode, str(marker), str(port), sighup],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return process, marker, port


def _connect(port: int) -> socket.socket:
    """conftest は ``socket.getaddrinfo`` を差し替えるので、名前の解決を通らずにつなぐ。"""
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client.settimeout(1)
    try:
        client.connect(("127.0.0.1", port))
    except OSError:
        client.close()
        raise
    return client


def _wait_ready(process: subprocess.Popen[str], port: int) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"child exited early: {process.communicate()}")
        try:
            with _connect(port) as client:
                client.sendall(b"GET /ping HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                if client.recv(64).startswith(b"HTTP/1.1 200"):
                    return
        except OSError:
            pass
        time.sleep(0.05)
    process.kill()
    raise AssertionError(f"child did not become ready: {process.communicate()}")


def _wait_for_file(process: subprocess.Popen[str], path: Path) -> None:
    deadline = time.monotonic() + 20
    while not path.exists():
        if time.monotonic() >= deadline or process.poll() is not None:
            process.kill()
            raise AssertionError(f"{path.name} was not written: {process.communicate()}")
        time.sleep(0.05)


def _finish(process: subprocess.Popen[str], timeout: float = 15) -> tuple[int, str]:
    try:
        _, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise
    return process.returncode, stderr


def test_sighup_runs_lifespan_shutdown_then_exits_by_sighup(tmp_path: Path) -> None:
    process, marker, port = _start(tmp_path)
    _wait_ready(process, port)

    process.send_signal(signal.SIGHUP)
    returncode, stderr = _finish(process)

    assert marker.read_text() == "stopped", stderr
    assert returncode == -signal.SIGHUP


def test_ignored_sighup_stays_ignored(tmp_path: Path) -> None:
    """nohup などで無視にして起動したときは、端末を閉じても止まらない。"""
    process, marker, port = _start(tmp_path, sighup="ignore")
    _wait_ready(process, port)

    process.send_signal(signal.SIGHUP)
    time.sleep(0.5)
    assert process.poll() is None
    process.send_signal(signal.SIGTERM)
    returncode, stderr = _finish(process)

    assert marker.read_text() == "stopped", stderr
    assert returncode == -signal.SIGTERM


def test_sigint_exits_cleanly_without_traceback(tmp_path: Path) -> None:
    process, marker, port = _start(tmp_path)
    _wait_ready(process, port)

    process.send_signal(signal.SIGINT)
    returncode, stderr = _finish(process)

    assert marker.read_text() == "stopped"
    assert returncode == 0
    assert "Traceback" not in stderr


def test_startup_failure_exits_with_nonzero_status(tmp_path: Path) -> None:
    process, _, _ = _start(tmp_path, "fail")

    returncode, stderr = _finish(process)

    assert returncode == 3, stderr


def test_pending_request_is_cancelled_after_graceful_timeout(tmp_path: Path) -> None:
    process, marker, port = _start(tmp_path)
    _wait_ready(process, port)
    client = _connect(port)
    try:
        client.sendall(b"GET /slow HTTP/1.1\r\nHost: localhost\r\n\r\n")
        _wait_for_file(process, Path(str(marker) + ".slow"))
        started = time.monotonic()
        process.send_signal(signal.SIGTERM)
        returncode, stderr = _finish(process)
        elapsed = time.monotonic() - started
    finally:
        client.close()

    assert marker.read_text() == "stopped", stderr
    assert "timeout graceful shutdown exceeded" in stderr
    assert returncode == -signal.SIGTERM
    assert elapsed < 10


def test_signal_during_startup_aborts_discoveries(tmp_path: Path) -> None:
    process, marker, _ = _start(tmp_path, "slow-start")
    _wait_for_file(process, Path(str(marker) + ".starting"))

    started = time.monotonic()
    process.send_signal(signal.SIGINT)
    returncode, stderr = _finish(process)

    assert Path(str(marker) + ".aborted").read_text() == "True", stderr
    assert marker.read_text() == "stopped", stderr
    assert returncode == 0
    assert time.monotonic() - started < 10


def test_run_server_passes_settings_to_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    configs: list[uvicorn.Config] = []
    monkeypatch.setattr(serve, "serve", configs.append)

    serve.run_server(
        Settings(
            _env_file=None,
            uvicorn_host="127.0.0.1",
            uvicorn_port=9123,
            uvicorn_graceful_shutdown_seconds=12,
        )
    )

    (config,) = configs
    assert config.factory is True
    assert config.host == "127.0.0.1"
    assert config.port == 9123
    assert config.timeout_graceful_shutdown == 12


def test_sighup_handler_is_restored_after_serving() -> None:
    """付け替えた SIGHUP のハンドラは、動かし終えたら既定に戻る。"""
    previous = signal.signal(signal.SIGHUP, signal.SIG_DFL)
    try:
        server = serve.AppServer(uvicorn.Config(lambda scope, receive, send: None))
        with server.capture_signals():
            assert signal.getsignal(signal.SIGHUP) == server.handle_exit
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_DFL
    finally:
        signal.signal(signal.SIGHUP, previous)

