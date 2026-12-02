"""待ち受けの可否に応じた共通のテスト設定。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from scripts.ci_postgres_local import load_workflow


@pytest.fixture
def loopback(request):
    path = Path(__file__).resolve().parents[1] / "conftest.py"
    return request.config.pluginmanager.get_plugin(str(path))


@pytest.mark.parametrize("required", [False, True])
def test_restricted_loopback_is_checked_once_and_skips_or_fails(monkeypatch, loopback, required):
    create_socket = Mock(side_effect=PermissionError(1, "Operation not permitted"))
    monkeypatch.setattr(loopback.socket, "socket", create_socket)
    monkeypatch.delenv("VEA_REQUIRE_LOOPBACK", raising=False)
    if required:
        monkeypatch.setenv("VEA_REQUIRE_LOOPBACK", "1")
    item = SimpleNamespace(
        get_closest_marker=lambda name: name == "needs_loopback" or None,
        session=SimpleNamespace(stash=pytest.Stash()),
    )
    unmarked = SimpleNamespace(get_closest_marker=lambda name: None)
    loopback.pytest_runtest_setup(unmarked)
    create_socket.assert_not_called()
    expected = pytest.fail.Exception if required else pytest.skip.Exception
    for _ in range(2):
        with pytest.raises(
            (pytest.fail.Exception, pytest.skip.Exception), match="127.0.0.1.*Operation not permitted"
        ) as caught:
            loopback.pytest_runtest_setup(item)
        assert isinstance(caught.value, expected)
    create_socket.assert_called_once_with(loopback.socket.AF_INET, loopback.socket.SOCK_STREAM)


def test_accessible_loopback_can_run_even_in_strict_mode(monkeypatch, loopback):
    listener = MagicMock()
    monkeypatch.setattr(loopback.socket, "socket", Mock(return_value=listener))
    connection = MagicMock()
    connect = Mock(return_value=connection)
    monkeypatch.setattr(loopback.socket, "create_connection", connect)
    monkeypatch.setenv("VEA_REQUIRE_LOOPBACK", "1")
    item = SimpleNamespace(
        get_closest_marker=lambda name: True,
        session=SimpleNamespace(stash=pytest.Stash()),
    )
    active = listener.__enter__.return_value
    peer = Mock()
    active.accept.return_value = (peer, ("127.0.0.1", 12345))
    active.getsockname.return_value = ("127.0.0.1", 32123)
    loopback.pytest_runtest_setup(item)
    active.bind.assert_called_once_with(("127.0.0.1", 0))
    active.listen.assert_called_once_with()
    connect.assert_called_once_with(("127.0.0.1", 32123), timeout=1)
    active.accept.assert_called_once_with()
    peer.close.assert_called_once_with()
    connection.__exit__.assert_called_once()


@pytest.mark.parametrize("failed_operation", ["connect", "accept"])
def test_rejects_loopback_when_listen_succeeds_but_exchange_fails(monkeypatch, loopback, failed_operation):
    listener = MagicMock()
    active = listener.__enter__.return_value
    active.getsockname.return_value = ("127.0.0.1", 32123)
    connect = MagicMock()
    operation = connect if failed_operation == "connect" else active.accept
    operation.side_effect = PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(loopback.socket, "socket", Mock(return_value=listener))
    monkeypatch.setattr(loopback.socket, "create_connection", connect)

    assert "Operation not permitted" in loopback._loopback_error()
    operation.assert_called_once()


def test_ci_requires_loopback_for_the_whole_workflow():
    workflow = load_workflow()
    assert workflow["env"]["VEA_REQUIRE_LOOPBACK"] == "1"
    steps = workflow["jobs"]["python-tests"]["steps"]
    assert all("VEA_REQUIRE_LOOPBACK" not in step.get("env", {}) for step in steps)
