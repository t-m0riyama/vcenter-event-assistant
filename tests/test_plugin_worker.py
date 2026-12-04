"""外部プラグインのプロセス分離（プラグイン管理フェーズ 2）。

実際にワーカープロセスを起動するため、テスト用のプラグイン配布物を tmp_path に
組み立てる。``uv build`` は使わず ``.dist-info`` を直接書くことで、CI での実行時間と
ネットワーク依存を避ける。
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from vcenter_event_assistant_plugin_api import CollectedRange, CollectionContext
from vcenter_event_assistant_plugin_api.testing import (
    make_context,
    make_target,
    stub_plugin_source,
)

from vcenter_event_assistant.plugins.remote import (
    CollectorWorkerError,
    build_remote_plugins,
    plugin_search_paths,
)
from vcenter_event_assistant.plugins.wire import ConnectionParams
from vcenter_event_assistant.collectors.connection import VCENTER_HTTPS_REQUIRED
from vcenter_event_assistant.settings import get_settings

COLLECT_TIMEOUT = 30.0


def _install_test_plugin(root, *, distribution="example-collector", version="0.1.0"):
    """``<root>/<distribution>/<version>/`` に import 可能な配布物を書き出す。"""
    target = root / distribution / version
    target.mkdir(parents=True)
    (target / "example_collector.py").write_text(
        stub_plugin_source(
            fault_env_var="VEA_TEST_PLUGIN_MODE",
            noisy_stdout=True,
            raise_message="do-not-leak-secret-value",
        ),
        encoding="utf-8",
    )

    dist_info = target / f"{distribution.replace('-', '_')}-{version}.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        textwrap.dedent(
            f"""\
            Metadata-Version: 2.1
            Name: {distribution}
            Version: {version}
            """
        ),
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        "[vcenter_event_assistant.collectors]\n"
        "example.temperature = example_collector:build_collector\n",
        encoding="utf-8",
    )
    (dist_info / "RECORD").write_text("", encoding="utf-8")
    return target


@pytest.fixture(autouse=True)
def _pass_fault_switch_to_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    # ワーカーには許可した環境変数しか渡らないので、障害注入の切り替えを明示的に許す。
    monkeypatch.setenv("VEA_PLUGIN_WORKER_ENV_PASSTHROUGH", "VEA_TEST_PLUGIN_MODE")
    get_settings.cache_clear()


@pytest.fixture
def plugin_dir(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    _install_test_plugin(root)
    return str(root)


def _context(*, mock_mode: bool = True) -> CollectionContext:
    """ワーカーへ送る収集コンテキスト。

    ``open_vcenter_connection`` はワーカー側で組み立て直される（親から子へ渡るのは
    接続情報だけで、呼び出し可能オブジェクトは渡せない）ため、ここで指定するものは
    使われない。
    """
    return make_context(
        target=make_target(name="Alpha", host="vc.example.com", username="user"),
        config={"sensor": "system-board"},
        mock_mode=mock_mode,
    )


def _params() -> ConnectionParams:
    return ConnectionParams(
        host="vc.example.com",
        protocol="https",
        port=443,
        username="user",
        password="do-not-leak-secret-value",
        verify_ssl=True,
    )


def test_plugin_search_paths_lists_distribution_versions(plugin_dir, tmp_path) -> None:
    (Path(plugin_dir) / ".staging" / "pending").mkdir(parents=True)
    paths = plugin_search_paths(plugin_dir)
    assert len(paths) == 1
    assert paths[0].endswith("example-collector/0.1.0")
    # ディレクトリが無い / 未設定でも失敗しない。
    assert plugin_search_paths(str(tmp_path / "missing")) == []
    assert plugin_search_paths(None) == []


def test_discovery_returns_manifest_without_importing_in_parent(plugin_dir) -> None:
    import sys

    plugins, failures = build_remote_plugins(plugin_dir, include_environment=False)
    assert failures == {}
    assert [p.manifest.id for p in plugins] == ["example.temperature"]
    manifest = plugins[0].manifest
    assert manifest.data_kinds == frozenset({"metric"})
    assert manifest.metric_definitions[0].key == "example.host.temperature_c"
    # プラグインは親プロセスへ import されていない（分離が効いている証拠）。
    assert "example_collector" not in sys.modules


async def test_remote_collect_round_trip(plugin_dir) -> None:
    plugins, _ = build_remote_plugins(plugin_dir, include_environment=False)
    plugin = plugins[0]
    await plugin.start()
    try:
        batch = await plugin.collect_with_connection(
            _context(), _params(), timeout=COLLECT_TIMEOUT
        )
    finally:
        await plugin.stop()

    assert batch.next_cursor == "cursor-1"
    assert len(batch.metrics) == 1
    sample = batch.metrics[0]
    assert sample.metric_key == "example.host.temperature_c"
    assert sample.value == 42.5
    # context がワーカー側へ正しく渡っている。
    assert sample.entity_name == "Alpha"
    assert sample.sampled_at.tzinfo is not None


async def test_event_range_crosses_the_worker(tmp_path) -> None:
    """プラグインが返した ``event_range`` が、ワーカーを通っても残る（Issue #443）。"""
    root = tmp_path / "plugins"
    root.mkdir()
    target = _install_test_plugin(root)
    module = target / "example_collector.py"
    source = module.read_text(encoding="utf-8")
    claim = (
        "next_cursor='cursor-1', event_range=__import__('vcenter_event_assistant_plugin_api').CollectedRange("
        "__import__('datetime').datetime(2026, 3, 1, 10, tzinfo=__import__('datetime').timezone.utc), "
        "__import__('datetime').datetime(2026, 3, 1, 11, tzinfo=__import__('datetime').timezone.utc))"
    )
    assert "next_cursor='cursor-1'" in source
    module.write_text(source.replace("next_cursor='cursor-1'", claim), encoding="utf-8")

    plugins, _ = build_remote_plugins(str(root), include_environment=False)
    plugin = plugins[0]
    await plugin.start()
    try:
        batch = await plugin.collect_with_connection(_context(), _params(), timeout=COLLECT_TIMEOUT)
    finally:
        await plugin.stop()

    assert batch.event_range == CollectedRange(
        datetime(2026, 3, 1, 10, tzinfo=timezone.utc), datetime(2026, 3, 1, 11, tzinfo=timezone.utc)
    )


async def test_worker_does_not_see_parent_secrets(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """プラグインのコードから、親の秘密の環境変数は見えない（監査 M-1）。"""
    root = tmp_path / "plugins"
    root.mkdir()
    target = _install_test_plugin(root)
    module = target / "example_collector.py"
    source = module.read_text(encoding="utf-8")
    probe = (
        "','.join(sorted(name for name in ('VEA_SECRET_KEY', 'DATABASE_URL', "
        "'SMTP_PASSWORD', 'VEA_TEST_PLUGIN_MODE') if name in os.environ))"
    )
    assert "next_cursor='cursor-1'" in source
    module.write_text(source.replace("next_cursor='cursor-1'", f"next_cursor={probe}"), encoding="utf-8")
    monkeypatch.setenv("VEA_SECRET_KEY", "worker-must-not-see-this")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("SMTP_PASSWORD", "smtp-secret")
    monkeypatch.setenv("VEA_TEST_PLUGIN_MODE", "ok")
    get_settings.cache_clear()

    plugins, _ = build_remote_plugins(str(root), include_environment=False)
    plugin = plugins[0]
    await plugin.start()
    try:
        batch = await plugin.collect_with_connection(_context(), _params(), timeout=COLLECT_TIMEOUT)
    finally:
        await plugin.stop()

    # 許可した変数だけが見える。
    assert batch.next_cursor == "VEA_TEST_PLUGIN_MODE"


async def test_plugin_stdout_does_not_corrupt_the_protocol(plugin_dir) -> None:
    """プラグインの print で stdout が汚れても応答は壊れない。"""
    plugins, _ = build_remote_plugins(plugin_dir, include_environment=False)
    plugin = plugins[0]
    try:
        first = await plugin.collect_with_connection(
            _context(), _params(), timeout=COLLECT_TIMEOUT
        )
        second = await plugin.collect_with_connection(
            _context(), _params(), timeout=COLLECT_TIMEOUT
        )
    finally:
        await plugin.stop()
    assert first.next_cursor == second.next_cursor == "cursor-1"


async def test_hanging_plugin_times_out_and_worker_is_killed(
    plugin_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEA_TEST_PLUGIN_MODE", "hang")
    plugins, _ = build_remote_plugins(plugin_dir, include_environment=False)
    plugin = plugins[0]
    with pytest.raises(asyncio.TimeoutError):
        await plugin.collect_with_connection(_context(), _params(), timeout=2)
    assert plugin._worker.is_running is False


async def test_worker_recovers_after_being_killed(
    plugin_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    """kill 後も、次の実行で新しいワーカーが起動して復帰する。"""
    monkeypatch.setenv("VEA_TEST_PLUGIN_MODE", "hang")
    plugins, _ = build_remote_plugins(plugin_dir, include_environment=False)
    plugin = plugins[0]
    with pytest.raises(asyncio.TimeoutError):
        await plugin.collect_with_connection(_context(), _params(), timeout=2)

    monkeypatch.setenv("VEA_TEST_PLUGIN_MODE", "ok")
    try:
        batch = await plugin.collect_with_connection(
            _context(), _params(), timeout=COLLECT_TIMEOUT
        )
    finally:
        await plugin.stop()
    assert batch.next_cursor == "cursor-1"


async def test_terminal_ctrl_c_does_not_reach_the_worker(plugin_dir) -> None:
    """端末の Ctrl+C（前面のプロセスグループへの SIGINT）がワーカーに直接届かない。

    届くとワーカーが親の停止要求より先に KeyboardInterrupt で落ち、トレースバックが出て
    停止要求も失敗する。ワーカーの停止は親が stdin を閉じて行う。
    """
    plugins, _ = build_remote_plugins(plugin_dir, include_environment=False)
    plugin = plugins[0]
    await plugin._worker.ensure_started()
    try:
        process = plugin._worker._process
        assert process is not None
        # 自分のセッションの長なら、端末（制御端末）からのシグナルは届かない。
        assert os.getsid(process.pid) == process.pid
    finally:
        await plugin.stop()


_HANGING_PARENT = """
import asyncio, sys
sys.path.insert(0, sys.argv[2])
from test_plugin_worker import _context, _params
from vcenter_event_assistant.plugins.remote import build_remote_plugins

async def main():
    plugin = build_remote_plugins(sys.argv[1], include_environment=False)[0][0]
    await plugin._worker.ensure_started()
    print(plugin._worker._process.pid, flush=True)
    await plugin.collect_with_connection(_context(), _params(), timeout=600)

asyncio.run(main())
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_worker_exits_when_its_parent_is_killed_while_a_plugin_hangs(
    plugin_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    """親が強制終了されたら、プラグインの中でハングしているワーカーも終わる。"""
    monkeypatch.setenv("VEA_TEST_PLUGIN_MODE", "hang")
    parent = subprocess.Popen(
        [sys.executable, "-c", _HANGING_PARENT, plugin_dir, str(Path(__file__).parent)],
        stdout=subprocess.PIPE,
        text=True,
    )
    worker_pid = None
    try:
        assert parent.stdout is not None
        worker_pid = int(parent.stdout.readline())
        time.sleep(2)  # ワーカーが要求を読み、プラグインの中で止まるのを待つ
        parent.kill()
        parent.wait()
        deadline = time.monotonic() + 10
        while _alive(worker_pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not _alive(worker_pid)
    finally:
        parent.kill()
        parent.wait()
        if worker_pid is not None and _alive(worker_pid):
            os.kill(worker_pid, signal.SIGKILL)


async def test_crashing_worker_surfaces_an_error(
    plugin_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEA_TEST_PLUGIN_MODE", "crash")
    plugins, _ = build_remote_plugins(plugin_dir, include_environment=False)
    plugin = plugins[0]
    with pytest.raises(CollectorWorkerError):
        await plugin.collect_with_connection(
            _context(), _params(), timeout=COLLECT_TIMEOUT
        )
    assert plugin._worker.is_running is False


async def test_plugin_exception_does_not_leak_details(
    plugin_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEA_TEST_PLUGIN_MODE", "raise")
    plugins, _ = build_remote_plugins(plugin_dir, include_environment=False)
    plugin = plugins[0]
    try:
        with pytest.raises(CollectorWorkerError) as excinfo:
            await plugin.collect_with_connection(
                _context(), _params(), timeout=COLLECT_TIMEOUT
            )
    finally:
        await plugin.stop()
    # 例外文言は認証情報やレスポンス本文を含みうるため、型名だけを返す。
    assert str(excinfo.value) == "RuntimeError"
    assert "do-not-leak-secret-value" not in str(excinfo.value)


def test_broken_entry_point_is_reported_as_a_failure(tmp_path) -> None:
    root = tmp_path / "plugins"
    target = root / "broken" / "1.0"
    target.mkdir(parents=True)
    dist_info = target / "broken-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: broken\nVersion: 1.0\n", encoding="utf-8"
    )
    (dist_info / "entry_points.txt").write_text(
        "[vcenter_event_assistant.collectors]\n"
        "broken.collector = does_not_exist:build\n",
        encoding="utf-8",
    )
    (dist_info / "RECORD").write_text("", encoding="utf-8")

    plugins, failures = build_remote_plugins(str(root), include_environment=False)
    assert plugins == []
    assert "broken.collector" in failures
    assert "ModuleNotFoundError" in failures["broken.collector"]


def test_registry_registers_discovered_plugins_as_remote(plugin_dir) -> None:
    """検出されたプラグインはレジストリに載るが、外部由来は既定で無効である。"""
    from vcenter_event_assistant.plugins.registry import build_collector_registry
    from vcenter_event_assistant.plugins.remote import RemoteCollectorPlugin
    from vcenter_event_assistant.settings import Settings

    registry = build_collector_registry(Settings(plugin_dir=plugin_dir))
    registration = registry.get("example.temperature")
    assert registration is not None
    assert registration.source == "entry_point:example.temperature"
    assert registration.status == "disabled"
    assert isinstance(registration.plugin, RemoteCollectorPlugin)

    enabled_registry = build_collector_registry(
        Settings(plugin_dir=plugin_dir),
        db_overrides={"example.temperature": {"enabled": True}},
    )
    assert enabled_registry.get("example.temperature").status == "enabled"
    # 有効化すると、宣言したメトリクスがカタログに載る。
    assert (
        "example.temperature",
        "example.host.temperature_c",
    ) in {
        (plugin_id, definition.key)
        for plugin_id, definition in enabled_registry.metric_catalog()
    }


def test_registry_skips_the_worker_when_nothing_is_installed(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """検出対象が無いときはワーカーを起動しない（起動・テストのコストを避ける）。"""
    from vcenter_event_assistant.plugins import registry as registry_module
    from vcenter_event_assistant.settings import Settings

    monkeypatch.setattr(registry_module, "entry_points", lambda **_: [])

    def _fail(*args, **kwargs):
        raise AssertionError("discovery worker must not be spawned")

    monkeypatch.setattr(
        "vcenter_event_assistant.plugins.remote.build_remote_plugins", _fail
    )
    registry = registry_module.build_collector_registry(
        Settings(plugin_dir=str(tmp_path / "absent"))
    )
    assert registry.enabled()


def test_discovery_failure_is_isolated_into_a_failed_registration(
    plugin_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    """検出が丸ごと失敗してもアプリは起動でき、失敗が可視化される。"""
    from vcenter_event_assistant.plugins.registry import build_collector_registry
    from vcenter_event_assistant.settings import Settings

    def _boom(*args, **kwargs):
        raise CollectorWorkerError("plugin discovery timed out")

    monkeypatch.setattr(
        "vcenter_event_assistant.plugins.remote.build_remote_plugins", _boom
    )
    registry = build_collector_registry(Settings(plugin_dir=plugin_dir))
    failure = registry.get("discovery")
    assert failure is not None
    assert failure.status == "failed"
    assert "plugin discovery failed" in failure.error
    # builtin は影響を受けない。
    assert registry.get("builtin.vcenter.events").status == "enabled"


def test_connection_params_repr_hides_the_password() -> None:
    """ログや例外文字列にパスワードが乗らないことを保証する。"""
    text = repr(_params())
    assert "do-not-leak-secret-value" not in text
    assert "password=***" in text


@pytest.mark.parametrize("message_size", [128 * 1024, 9 * 1024 * 1024])
async def test_log_responses_above_old_line_limit_and_over_new_limit(
    plugin_dir, message_size
):
    """Use a real worker pipe, including response envelope and JSON encoding."""
    from pathlib import Path

    target = Path(plugin_search_paths(plugin_dir)[0])
    module = target / "example_collector.py"
    module.write_text(
        textwrap.dedent(f"""
        from datetime import datetime, timezone
        from vcenter_event_assistant_plugin_api import CollectionBatch, CollectorManifest, LogRecordInput
        class Collector:
            manifest = CollectorManifest("example.temperature", "Logs", "1", data_kinds=frozenset({{"log"}}))
            async def start(self): pass
            async def stop(self): pass
            async def collect(self, context):
                return CollectionBatch(logs=(LogRecordInput("s", "host", "vmkernel", "g", 0,
                    datetime.now(timezone.utc), "x" * {message_size}),))
        build_collector = Collector
    """)
    )
    plugins, failures = build_remote_plugins(plugin_dir, include_environment=False)
    assert not failures
    plugin = plugins[0]
    try:
        if message_size > 8 * 1024 * 1024:
            with pytest.raises(CollectorWorkerError, match="ResponseTooLarge"):
                await plugin.collect_with_connection(
                    _context(), _params(), timeout=COLLECT_TIMEOUT
                )
        else:
            batch = await plugin.collect_with_connection(
                _context(), _params(), timeout=COLLECT_TIMEOUT
            )
            assert len(batch.logs[0].message) == message_size
    finally:
        await plugin.stop()


async def test_optional_setup_contract_executes_in_worker(plugin_dir):
    from vcenter_event_assistant_plugin_api.testing import make_context

    path = next(Path(plugin_dir).glob("*/*/example_collector.py"))
    source = path.read_text()
    source += """
from dataclasses import replace
from vcenter_event_assistant_plugin_api import SetupAction, SetupCheck, SetupResult
_original_factory = build_collector
async def _setup(self, context, action):
    return SetupResult((SetupCheck("setting", "設定", True),), samples=({"sensor": "board"},))
def build_collector():
    plugin = _original_factory()
    plugin.manifest = replace(plugin.manifest, configuration_schema={"type": "object", "properties": {}}, setup_actions=(SetupAction("test", "接続テスト"),))
    type(plugin).setup = _setup
    return plugin
"""
    path.write_text(source)
    plugins, failures = build_remote_plugins(plugin_dir, include_environment=False)
    assert not failures and plugins[0].manifest.setup_actions[0].id == "test"
    plugin = plugins[0]
    try:
        result = await plugin.setup_with_connection(
            make_context(), _params(), "test", timeout=30
        )
        assert result["checks"][0]["ok"] and result["samples"] == [{"sensor": "board"}]
    finally:
        await plugin.stop()


async def test_production_worker_blocks_http_in_collect_and_setup(plugin_dir, monkeypatch):
    from vcenter_event_assistant.db.models import VCenter
    from vcenter_event_assistant.db.session import session_scope
    from vcenter_event_assistant.plugins import remote
    from vcenter_event_assistant.plugins.config import CollectorConfig
    from vcenter_event_assistant.plugins.registry import CollectorRegistration
    from vcenter_event_assistant.services.plugin_configuration import run_setup

    parent = get_settings().model_copy(update={
        "app_env": "production",
        "plugin_worker_env_passthrough": "APP_ENV,app_env",
    })
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("app_env", "development")
    monkeypatch.setattr(remote, "get_settings", lambda: parent)
    path = next(Path(plugin_dir).glob("*/*/example_collector.py"))
    path.write_text(path.read_text() + """
from dataclasses import replace
from vcenter_event_assistant.collectors import connection
from vcenter_event_assistant_plugin_api import SetupAction, SetupCheck, SetupResult
_original_factory = build_collector
def _stop_at_host_validation(*args, **kwargs):
    raise AssertionError("reached host validation")
connection.validate_vcenter_host = _stop_at_host_validation
async def _setup(self, context, action):
    async with context.open_vcenter_connection():
        return SetupResult((SetupCheck("setting", "設定", True),))
def build_collector():
    plugin = _original_factory()
    original_collect = type(plugin).collect
    async def collect(self, context):
        if not context.config.get("skip_vcenter"):
            async with context.open_vcenter_connection():
                return await original_collect(self, context)
        assert format(context.target.port, "d") == context.config["expected_target_port"]
        return await original_collect(self, context)
    plugin.manifest = replace(plugin.manifest, configuration_schema={"type": "object", "properties": {}}, setup_actions=(SetupAction("test", "接続テスト"),))
    type(plugin).setup = _setup
    type(plugin).collect = collect
    return plugin
""")
    plugins, failures = build_remote_plugins(plugin_dir, include_environment=False)
    assert not failures
    plugin = plugins[0]
    params = replace(_params(), protocol="http", port=80, host="invalid host")
    try:
        with pytest.raises(CollectorWorkerError, match="VCenterProtocolPolicyError") as collect_error:
            await plugin.collect_with_connection(_context(mock_mode=False), params, timeout=COLLECT_TIMEOUT)
        assert collect_error.value.detail == VCENTER_HTTPS_REQUIRED
        with pytest.raises(CollectorWorkerError, match="VCenterProtocolPolicyError") as setup_error:
            await plugin.setup_with_connection(_context(mock_mode=False), params, "test", timeout=COLLECT_TIMEOUT)
        assert setup_error.value.detail == VCENTER_HTTPS_REQUIRED
        malformed = replace(params, protocol="https", port=65535.9)
        context = _context(mock_mode=False)
        malformed_context = replace(
            context, target=replace(context.target, protocol=malformed.protocol, port=malformed.port)
        )
        with pytest.raises(CollectorWorkerError, match="^ValueError$"):
            await plugin.collect_with_connection(malformed_context, malformed, timeout=COLLECT_TIMEOUT)
        with pytest.raises(CollectorWorkerError, match="^AssertionError$"):
            await plugin.collect_with_connection(_context(mock_mode=False), _params(), timeout=COLLECT_TIMEOUT)
        non_vcenter = replace(
            malformed_context, config={"skip_vcenter": True, "expected_target_port": "65535"}
        )
        batch = await plugin.collect_with_connection(non_vcenter, malformed, timeout=COLLECT_TIMEOUT)
        assert batch.metrics
        async with session_scope(settings=parent) as db:
            db.add(VCenter(
                name="legacy", host=params.host, protocol="http", port=80,
                username="u", password="p",
            ))
        registration = CollectorRegistration(
            plugin.manifest.id, plugin, "test", CollectorConfig(True, COLLECT_TIMEOUT), "enabled",
        )
        result = await run_setup(parent, registration, {}, "test")
        assert len(result["checks"]) == 1
        assert result["checks"][0]["ok"] is False
        assert result["checks"][0]["message"] == VCENTER_HTTPS_REQUIRED
    finally:
        await plugin.stop()
