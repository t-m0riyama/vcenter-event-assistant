"""組み込みコレクタの単発実行を、vCenter に接続せず検証する。"""

import asyncio
import json
import logging
import warnings
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from vcenter_event_assistant_plugin_api import CollectorManifest, EventInput, MetricSampleInput
from vcenter_event_assistant_plugin_api.collector import CollectorBase, FetchedEvents

from scripts import _probe_vcenter, probe_collector
from vcenter_event_assistant.db.models import Base, VCenter
from vcenter_event_assistant.plugins.builtin import EventsCollector, HostQuickStatsCollector
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings

AT = datetime(2026, 1, 1, tzinfo=UTC)
PASSWORD = "hidden-password"


@pytest.fixture
def configured_probe(tmp_path, monkeypatch):
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'existing db.sqlite'}", mock_mode=True)

    async def prepare():
        engine = create_async_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine)() as session:
                session.add(VCenter(name="lab", host="vc.example", username="reader", password=PASSWORD))
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(prepare())
    monkeypatch.setattr(probe_collector, "get_settings", lambda: settings)
    connection = object()
    connect = Mock(return_value=connection)
    disconnect = Mock()
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", connect)
    monkeypatch.setattr(probe_collector, "disconnect", disconnect)
    return settings, connection, connect, disconnect


def test_metric_probe_opens_db_read_only_and_passes_string_config(configured_probe, monkeypatch, capsys):
    settings, connection, connect, disconnect = configured_probe
    opened = []

    def capture_engine(url):
        assert require_settings() is settings
        opened.append(url)
        return create_async_engine(url)

    monkeypatch.setattr(_probe_vcenter, "create_async_engine", capture_engine)

    class Collector(HostQuickStatsCollector):
        def sample(self, si, context):
            assert si is connection
            assert context.config == {"enabled": "false", "limit": "01", "message": "a=b", "empty": ""}
            assert context.mock_mode is False and context.previous_cursor is None
            assert (context.target.name, context.target.host) == ("lab", "vc.example")
            logging.getLogger(__name__).warning("hidden-password")
            for _ in range(6):
                yield MetricSampleInput(AT, "HostSystem", "host-1", PASSWORD, "host.cpu.usage_pct", 12.5)

    collector = Collector()
    sample = Mock(wraps=collector.sample)
    monkeypatch.setattr(collector, "sample", sample)
    monkeypatch.setattr(probe_collector, "builtin_collectors", lambda: (collector,))
    assert probe_collector.main([
        collector.manifest.id, "lab", "--config", "enabled=false", "--config", "limit=01",
        "--config", "message=a=b", "--config", "empty=", "--json",
    ]) == 0

    output = capsys.readouterr()
    assert PASSWORD not in output.out and output.err == ""
    result = json.loads(output.out)
    assert result["collector_id"] == collector.manifest.id
    assert result["kind"] == "metric" and result["count"] == 6
    assert result["counts_by_key"] == {"host.cpu.usage_pct": 6}
    assert result["preview"] == [
        {"metric_key": "host.cpu.usage_pct", "sampled_at": AT.isoformat(), "value": 12.5}
    ] * 5
    assert result["event_range"] is None
    assert result["elapsed_seconds"] >= 0
    sample.assert_called_once()
    connect.assert_called_once()
    assert connect.call_args.kwargs["password"] == PASSWORD
    disconnect.assert_called_once_with(connection)
    assert len(opened) == 1

    async def verify_read_only():
        engine = create_async_engine(opened[0])
        try:
            async with engine.begin() as conn:
                with pytest.raises(OperationalError, match="readonly"):
                    await conn.execute(VCenter.__table__.delete())
        finally:
            await engine.dispose()

    asyncio.run(verify_read_only())


@pytest.mark.parametrize("complete", [True, False])
def test_event_probe_uses_collect_window_and_reports_event_range(configured_probe, monkeypatch, capsys, complete):
    from urllib3.exceptions import InsecureRequestWarning

    _, connection, connect, disconnect = configured_probe
    collector = EventsCollector()
    event = EventInput(AT, f"event.{PASSWORD}", "private message", 123)
    collect = AsyncMock(wraps=collector.collect)
    fetch = Mock(side_effect=AssertionError("probe called fetch directly"))

    def fetch_window(si, context, *, since):
        assert si is connection and context.previous_cursor is None
        assert isinstance(since, datetime) and since > datetime.now(UTC) - timedelta(days=2)
        warnings.warn("unverified connection to vc.example", InsecureRequestWarning)
        covered["until"] = since + timedelta(minutes=5)
        return FetchedEvents((event,), complete=complete, covered_until=covered["until"])

    covered: dict[str, datetime] = {}
    window = Mock(side_effect=fetch_window)
    monkeypatch.setattr(collector, "collect", collect)
    monkeypatch.setattr(collector, "fetch", fetch)
    monkeypatch.setattr(collector, "fetch_window", window)
    monkeypatch.setattr(probe_collector, "builtin_collectors", lambda: (collector,))

    with warnings.catch_warnings(record=True) as emitted:
        warnings.simplefilter("always")
        assert probe_collector.main([collector.manifest.id, "lab"]) == 0
    assert not emitted
    output = capsys.readouterr()
    assert "(event) 1 件" in output.out and "event.[redacted]: 1 件" in output.out
    assert '"vmware_key": 123' in output.out
    # 取り切れた回は取得の時刻まで、切った回は読めたところ（covered_until）までを出す。
    line = next(row for row in output.out.splitlines() if row.startswith("取得できた範囲: "))
    end = datetime.fromisoformat(line.rsplit(" 〜 ", 1)[1])
    assert (end > covered["until"]) if complete else (end == covered["until"])
    assert "private message" not in output.out and PASSWORD not in output.out
    assert "vc.example" not in output.err
    collect.assert_awaited_once()
    fetch.assert_not_called()
    window.assert_called_once()
    connect.assert_called_once()
    disconnect.assert_called_once_with(connection)


def test_probe_rejects_unknown_metric_key_without_revealing_secret(configured_probe, monkeypatch, capsys):
    _, connection, _, disconnect = configured_probe
    collector = HostQuickStatsCollector()
    points = (MetricSampleInput(AT, "HostSystem", "host-1", "host", f"undeclared.{PASSWORD}", 12.5),)
    monkeypatch.setattr(collector, "sample", Mock(return_value=points))
    monkeypatch.setattr(probe_collector, "builtin_collectors", lambda: (collector,))

    assert probe_collector.main([collector.manifest.id, "lab", "--json"]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "undeclared metric key: undeclared.[redacted]" in output.err
    assert PASSWORD not in output.err
    disconnect.assert_called_once_with(connection)


def test_collector_error_closes_the_connection_and_only_prints_type(configured_probe, monkeypatch, capsys):
    _, connection, connect, disconnect = configured_probe

    class Collector(HostQuickStatsCollector):
        async def collect(self, context):
            async with context.open_vcenter_connection() as si:
                assert si is connection
                raise LookupError(f"vc.example {PASSWORD}")

    collector = Collector()
    monkeypatch.setattr(probe_collector, "builtin_collectors", lambda: (collector,))
    assert probe_collector.main([collector.manifest.id, "lab"]) == 1
    output = capsys.readouterr()
    assert output.err == "LookupError\n" and not output.out
    connect.assert_called_once()
    disconnect.assert_called_once_with(connection)


def test_unsupported_collector_does_not_open_database_or_vcenter(configured_probe, monkeypatch, capsys):
    _, _, connect, _ = configured_probe
    settings = Mock()
    monkeypatch.setattr(probe_collector, "get_settings", settings)

    class Logs(CollectorBase):
        manifest = CollectorManifest("test.logs", "Logs", "1.0.0", data_kinds=frozenset({"log"}))

    monkeypatch.setattr(probe_collector, "builtin_collectors", lambda: (Logs(),))
    assert probe_collector.main(["test.logs", "lab"]) == 1
    assert capsys.readouterr().err == "TypeError\n"
    settings.assert_not_called()
    connect.assert_not_called()


@pytest.mark.parametrize("value", ["missing_equals", "=value"])
def test_rejects_malformed_config(value):
    with pytest.raises(SystemExit, match="2"):
        probe_collector.main(["collector", "lab", "--config", value])


def test_unknown_collector_does_not_read_db(monkeypatch, capsys):
    settings = Mock()
    monkeypatch.setattr(probe_collector, "get_settings", settings)
    assert probe_collector.main(["missing", "lab"]) == 1
    settings.assert_not_called()
    assert "組み込みコレクタが見つかりません" in capsys.readouterr().err


def test_connection_failure_hides_details(configured_probe, capsys):
    _, _, connect, _ = configured_probe
    connect.side_effect = OSError(PASSWORD)
    assert probe_collector.main([EventsCollector.manifest.id, "lab"]) == 1
    assert capsys.readouterr().err == "OSError\n"


async def test_postgres_lookup_starts_with_a_read_only_transaction(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    settings = Settings(database_url="postgresql+asyncpg://reader@db.example/vea")
    center = object()
    order = []
    session = MagicMock()
    session.get_bind.return_value = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def execute(statement):
        order.append(str(statement))

    async def scalar(statement):
        order.append("SELECT")
        assert statement.compile().params == {"name_1": "lab"}
        return center

    session.execute = execute
    session.scalar = scalar
    session.__aenter__.return_value = session
    dispose = AsyncMock()
    engine = SimpleNamespace(dispose=dispose)
    create = Mock(return_value=engine)
    monkeypatch.setattr(_probe_vcenter, "create_async_engine", create)
    monkeypatch.setattr(_probe_vcenter, "async_sessionmaker", lambda *args, **kwargs: lambda: session)

    assert await _probe_vcenter._find_vcenter("lab", settings) is center
    assert order == ["SET TRANSACTION READ ONLY", "SELECT"]
    create.assert_called_once_with(settings.database_url)
    dispose.assert_awaited_once()
