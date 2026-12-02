"""リポジトリ内の各パッケージのテストに共通の実行環境チェック。"""

import os
import socket

import pytest


_LOOPBACK_ERROR = pytest.StashKey[str | None]()


def _loopback_error() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(1)
            with socket.create_connection(listener.getsockname(), timeout=1):
                peer, _ = listener.accept()
                peer.close()
    except OSError as exc:
        return f"127.0.0.1 で待ち受けできません ({exc.strerror or exc})"
    return None


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    if item.get_closest_marker("needs_loopback") is None:
        return
    stash = item.session.stash
    if _LOOPBACK_ERROR not in stash:
        stash[_LOOPBACK_ERROR] = _loopback_error()
    if reason := stash[_LOOPBACK_ERROR]:
        if os.environ.get("VEA_REQUIRE_LOOPBACK") == "1":
            pytest.fail(f"VEA_REQUIRE_LOOPBACK=1: {reason}", pytrace=False)
        pytest.skip(reason)
