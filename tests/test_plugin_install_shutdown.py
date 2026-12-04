"""アプリの停止でのプラグインのインストールの扱い（Issue #484）。"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from functools import partial
from pathlib import Path

import pytest
from sqlalchemy import select

from vcenter_event_assistant.db.models import InstalledPlugin
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins import installer
from vcenter_event_assistant.services import plugin_installs
from vcenter_event_assistant.settings import get_settings

_INSTALLER_WITH_CHILD = """
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open(sys.argv[1], "w") as f:
    f.write(f"{os.getpid()} {child.pid}")
time.sleep(60)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def _read_pids(path: Path) -> list[int]:
    for _ in range(200):
        if path.exists() and path.read_text():
            return [int(pid) for pid in path.read_text().split()]
        await asyncio.sleep(0.05)
    raise AssertionError("the fake installer did not start")


def _local_settings():
    return get_settings().model_copy(update={"plugin_service_socket_dir": None})


def _track(task: asyncio.Task) -> None:
    plugin_installs._tasks.add(task)
    task.add_done_callback(plugin_installs._tasks.discard)


async def test_cancel_installs_stops_the_installer_and_its_children(tmp_path: Path) -> None:
    pids_file = tmp_path / "pids"
    task = asyncio.create_task(
        installer._run_install([sys.executable, "-c", _INSTALLER_WITH_CHILD, str(pids_file)])
    )
    _track(task)
    pids: list[int] = []
    try:
        pids = await _read_pids(pids_file)

        await plugin_installs.cancel_installs(_local_settings())

        assert task.cancelled()
        for _ in range(100):
            if not any(_alive(pid) for pid in pids):
                break
            await asyncio.sleep(0.05)
        assert [pid for pid in pids if _alive(pid)] == []
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for pid in pids:
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)


async def test_cancel_installs_waits_for_protected_installs() -> None:
    """置き換えと記録に入ったインストールは取り消さず、終わるまで待つ。"""

    async def replacing() -> str:
        installer.protect_current_task_from_shutdown()
        await asyncio.sleep(0.3)
        return "recorded"

    task = asyncio.create_task(replacing())
    _track(task)
    await asyncio.sleep(0)

    await plugin_installs.cancel_installs(_local_settings())

    assert task.done() and not task.cancelled()
    assert task.result() == "recorded"


async def test_cancel_installs_gives_up_waiting_after_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(plugin_installs, "INSTALL_SHUTDOWN_TIMEOUT_SECONDS", 0.2)

    async def stuck() -> None:
        installer.protect_current_task_from_shutdown()
        await asyncio.sleep(30)

    task = asyncio.create_task(stuck())
    _track(task)
    await asyncio.sleep(0)
    started = time.monotonic()
    try:
        await plugin_installs.cancel_installs(_local_settings())
        assert time.monotonic() - started < 2
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_cancel_installs_does_nothing_in_the_separated_mode() -> None:
    task = asyncio.create_task(asyncio.sleep(0.2))
    _track(task)
    settings = get_settings().model_copy(update={"plugin_service_socket_dir": "/sockets"})

    await plugin_installs.cancel_installs(settings)

    assert not task.cancelled()
    await task


async def test_directory_replacement_finishes_even_when_cancelled(tmp_path: Path) -> None:
    done = tmp_path / "done"

    def replace() -> None:
        time.sleep(0.3)
        done.write_text("1")

    async def replace_then_record() -> str:
        await installer._finish_in_thread(partial(replace))
        # 置き換えの後の記録（await を含む）まで進む。
        await asyncio.sleep(0)
        return "recorded"

    task = asyncio.create_task(replace_then_record())
    await asyncio.sleep(0.05)
    task.cancel()

    assert await task == "recorded"
    assert done.read_text() == "1"


async def test_startup_marks_interrupted_local_installs_as_failed(tmp_path: Path) -> None:
    settings = _local_settings().model_copy(update={"plugin_dir": str(tmp_path / "plugins")})
    async with session_scope(settings=settings) as session:
        session.add(InstalledPlugin(distribution="example", status="installing", source="upload"))
        session.add(InstalledPlugin(distribution="other", status="installed", source="upload"))

    await plugin_installs.recover_plugin_publication(settings)

    async with session_scope(settings=settings) as session:
        rows = {row.distribution: row for row in await session.scalars(select(InstalledPlugin))}
    assert rows["example"].status == "failed"
    assert rows["example"].error_message == "installation was interrupted"
    assert rows["other"].status == "installed"


async def test_registry_shutdown_stops_plugins_in_parallel() -> None:
    """1 つの停止に時間がかかっても、プラグインの数だけ停止の時間が延びない（Issue #483）。"""
    from vcenter_event_assistant.plugins.config import CollectorConfig
    from vcenter_event_assistant.plugins.registry import (
        CollectorRegistration,
        CollectorRegistry,
        shutdown_collector_registry,
    )

    stopped: list[str] = []

    class SlowStop:
        def __init__(self, name: str) -> None:
            self.name = name

        async def stop(self) -> None:
            await asyncio.sleep(0.5)
            stopped.append(self.name)

    class FailingStop:
        async def stop(self) -> None:
            raise RuntimeError("stop failed")

    registrations = {
        name: CollectorRegistration(name, plugin, "test", CollectorConfig(True, 60), "enabled")
        for name, plugin in {
            "a": SlowStop("a"),
            "b": SlowStop("b"),
            "c": SlowStop("c"),
            "broken": FailingStop(),
        }.items()
    }
    started = time.monotonic()

    await shutdown_collector_registry(CollectorRegistry(registrations))

    assert sorted(stopped) == ["a", "b", "c"]
    assert time.monotonic() - started < 1.2


async def test_interrupted_registry_start_stops_started_workers() -> None:
    """再読み込みが停止で打ち切られたら、起動済みと起動中のワーカーを止める（どこにも登録されないため）。"""
    from vcenter_event_assistant.plugins.config import CollectorConfig
    from vcenter_event_assistant.plugins.registry import (
        CollectorRegistration,
        CollectorRegistry,
        start_collector_registry,
    )

    stopped: list[str] = []
    second_starting = asyncio.Event()

    class Plugin:
        def __init__(self, name: str, *, hang: bool) -> None:
            self.name = name
            self.hang = hang

        async def start(self) -> None:
            if self.hang:
                second_starting.set()
                await asyncio.sleep(30)

        async def stop(self) -> None:
            stopped.append(self.name)

    registrations = {
        name: CollectorRegistration(name, Plugin(name, hang=hang), "test", CollectorConfig(True, 60), "enabled")
        for name, hang in (("first", False), ("second", True))
    }
    task = asyncio.create_task(start_collector_registry(CollectorRegistry(registrations)))
    await second_starting.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped == ["first", "second"]
