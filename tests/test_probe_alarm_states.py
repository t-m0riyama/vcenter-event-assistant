"""アラーム状態の記録と抜き出しの調査スクリプトを試験する。"""

import importlib.util
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pyVmomi import vim
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from scripts import _probe_vcenter
from scripts import probe_alarm_states as probe
from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import require_settings

_conftest = importlib.util.spec_from_file_location(
    "collectors_conftest", Path(__file__).parent / "collectors" / "conftest.py"
)
_helpers = importlib.util.module_from_spec(_conftest)
_conftest.loader.exec_module(_helpers)
serialize_retrieve_call = _helpers._serialize_retrieve_call

ROOT = "group-d1"


def _state(key, status, time, ack=False, ack_time=None, alarm="alarm-1", entity="vm-1"):
    return {
        "key": key,
        "alarm": alarm,
        "entity": entity,
        "status": status,
        "time": time,
        "acknowledged": ack,
        "acknowledged_time": ack_time,
    }


def _entry(key, status="red", time=None, ack_time=None):
    return SimpleNamespace(
        key=key,
        alarm=vim.alarm.Alarm("alarm-9"),
        entity=vim.VirtualMachine("vm-9"),
        overallStatus=status,
        time=time,
        acknowledged=False,
        acknowledgedTime=ack_time,
    )


def _content(*, entries=(), missing=(), props="default", rows="default", uuid="uuid-1"):
    root = vim.Folder(ROOT)
    if props == "default":
        props = [SimpleNamespace(name="triggeredAlarmState", val=list(entries))]
    if rows == "default":
        rows = [
            SimpleNamespace(
                obj=root,
                propSet=props,
                missingSet=[SimpleNamespace(path=p) for p in missing],
            )
        ]
    collector = Mock()
    collector.RetrievePropertiesEx.return_value = SimpleNamespace(
        token=None, objects=rows
    )
    return SimpleNamespace(
        rootFolder=root,
        propertyCollector=collector,
        about=SimpleNamespace(instanceUuid=uuid),
    )


def test_record_writes_start_and_lines_reconnects_after_error_and_hides_names(
    monkeypatch, tmp_path, capsys
):
    center = VCenter(
        host="secret-host.example",
        username="secret-user",
        password="secret-password",
        protocol="https",
        port=443,
        verify_ssl=True,
    )
    settings = require_settings()

    async def lookup(name, app_settings):
        assert (name, app_settings) == ("secret-vcenter-name", settings)
        return center

    first, second = Mock(name="first"), Mock(name="second")
    first.RetrieveContent.return_value = _content()
    second.RetrieveContent.return_value = _content(
        entries=[_entry("alarm-9.vm-9", "green", datetime(2026, 12, 1, tzinfo=UTC))]
    )
    first.RetrieveContent.return_value.propertyCollector.RetrievePropertiesEx.side_effect = OSError(
        "secret-host.example secret-password"
    )
    connect = Mock(side_effect=[first, second])
    disconnect = Mock(side_effect=[RuntimeError("secret"), None])
    pause = Mock()
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(probe, "get_settings", lambda: settings)
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", connect)
    monkeypatch.setattr(probe, "disconnect", disconnect)
    monkeypatch.setattr(probe, "sleep", pause)
    # start=0, 先頭の判定、1 回目の後、2 回目の判定と後。
    ticks = iter([0, 0, 1, 6, 11])
    monkeypatch.setattr(probe, "monotonic", lambda: next(ticks))

    out = tmp_path / "out.jsonl"
    argv = ["record", "secret-vcenter-name", str(out)]
    argv += ["--interval-seconds", "5", "--duration-seconds", "10"]
    assert probe.main(argv) == 0
    assert connect.call_count == 2
    assert connect.call_args.kwargs["host"] == "secret-host.example"
    # 1 回目は 1 秒時点で次の 5 秒まで 4 秒、2 回目は期限を過ぎたので待たない。
    assert [c.args for c in pause.call_args_list] == [(4,)]
    assert [c.args[0] for c in disconnect.call_args_list] == [first, second]

    captured = capsys.readouterr()
    text = out.read_text(encoding="utf-8")
    assert "secret" not in text + captured.out + captured.err
    lines = [json.loads(line) for line in text.splitlines()]
    assert lines[0]["start"] == {"instance_uuid": "uuid-1", "interval": 5}
    assert lines[1]["error"] == "OSError" and "states" not in lines[1]
    assert lines[2]["states"][0]["status"] == "green"
    assert lines[2]["instance_uuid"] == "uuid-1" and lines[2]["dup_keys"] == 0
    assert set(lines[2]) == {"at", "instance_uuid", "dup_keys", "states"}
    datetime.fromisoformat(lines[2]["at"])


def test_record_returns_130_on_keyboard_interrupt(monkeypatch, tmp_path, capsys):
    async def lookup(*_):
        return VCenter(host="h", username="u", password="p")

    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    connection = Mock()
    connection.RetrieveContent.return_value = _content()
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", Mock(return_value=connection))
    disconnect = Mock()
    monkeypatch.setattr(probe, "disconnect", disconnect)
    monkeypatch.setattr(probe, "sleep", Mock(side_effect=KeyboardInterrupt))
    assert probe.main(["record", "x", str(tmp_path / "o")]) == 130
    captured = capsys.readouterr()
    assert captured.out + captured.err == ""
    disconnect.assert_called_once_with(connection)


def test_read_states_uses_moids_utc_dedupes_and_keeps_every_status():
    naive = datetime(2026, 12, 1, 9, 0)
    acked = datetime(2026, 12, 1, 18, 0, tzinfo=timezone(timedelta(hours=9)))
    content = _content(
        entries=[
            _entry("b", "gray"),
            _entry("a", "yellow", naive, acked),
            _entry("a", "red", naive),
        ]
    )
    states, dups = probe.read_states(content)
    assert dups == 1
    assert [s["key"] for s in states] == ["a", "b"]
    assert states[0]["status"] == "yellow"
    assert states[0]["time"] == "2026-12-01T09:00:00+00:00"
    assert states[0]["acknowledged_time"] == "2026-12-01T09:00:00+00:00"
    assert states[0]["alarm"] == "alarm-9" and states[0]["entity"] == "vm-9"
    assert states[1]["status"] == "gray" and states[1]["time"] is None
    assert set(states[0]) == set(_state("k", "red", None))


def test_read_states_request_serializes_for_the_soap_call():
    content = _content(entries=[_entry("a")])
    probe.read_states(content)
    xml = serialize_retrieve_call(content.propertyCollector)
    assert b"triggeredAlarmState" in xml and ROOT.encode() in xml


def test_read_states_accepts_empty_array():
    assert probe.read_states(_content()) == ([], 0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"missing": ["triggeredAlarmState"], "props": []},
        {"rows": []},
        {"props": None},
        {"props": []},
        {"props": [SimpleNamespace(name="triggeredAlarmState", val="x")]},
    ],
)
def test_read_states_fails_when_property_is_not_readable(kwargs):
    with pytest.raises(probe.AlarmReadError):
        probe.read_states(_content(**kwargs))


def test_missing_property_is_written_as_error_line(monkeypatch, tmp_path):
    async def lookup(*_):
        return VCenter(host="h", username="u", password="p")

    connection = Mock()
    connection.RetrieveContent.return_value = _content(missing=["triggeredAlarmState"])
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", Mock(return_value=connection))
    monkeypatch.setattr(probe, "disconnect", Mock())
    monkeypatch.setattr(probe, "sleep", Mock())
    ticks = iter([0, 0, 100])
    monkeypatch.setattr(probe, "monotonic", lambda: next(ticks))
    out = tmp_path / "o"
    assert probe.main(["record", "x", str(out), "--duration-seconds", "10"]) == 0
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert lines[-1]["error"] == "AlarmReadError"


def _write(path, records):
    path.write_text(
        "\n".join(r if isinstance(r, str) else json.dumps(r) for r in records) + "\n"
    )


def test_summarize_reports_changes_and_counts_errors(tmp_path, capsys):
    path = tmp_path / "in.jsonl"
    u = {"instance_uuid": "u1"}
    records = [
        {"at": "T0", "start": {"instance_uuid": "u1", "interval": 60}},
        {"at": "T1", "states": [], **u},
        {"at": "T2", "states": [_state("k", "yellow", "A")], **u},
        {"at": "T3", "error": "OSError"},
        {"at": "T4", "states": [_state("k", "yellow", "B")], **u},
        {"at": "T5", "states": [_state("k", "red", "B")], **u},
        {"at": "T6", "states": [_state("k", "red", "B", ack=True)], **u},
        {"at": "T6b", "states": [_state("k", "red", "B", True, "X")], **u},
        {"at": "T6c", "states": [_state("k", "red", "B", True, "X", "a2")], **u},
        {"at": "T7", "states": [_state("k", "red", "B", True, "X", "a2")], **u},
        {"at": "T8", "states": [], **u},
    ]
    _write(path, records)
    assert probe.main(["summarize", str(path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "T0 RUN       interval=60 instance_uuid=u1",
        "T2 APPEAR    k yellow time=A",
        "T3 ERROR OSError",
        "T4 CHANGE    k yellow->yellow time A -> B ack False->False",
        "T5 CHANGE    k yellow->red time B -> B ack False->False",
        "T6 CHANGE    k red->red time B -> B ack False->True",
        "T6b CHANGE    k red->red time B -> B ack True->True acknowledged_time None -> X",
        "T6c CHANGE    k red->red time B -> B ack True->True alarm alarm-1 -> a2",
        "T8 DISAPPEAR k (was red time=B)",
        "polls=9 errors=1 bad_lines=0",
    ]


def test_summarize_output_in_time_order_with_initial_run_reset_and_bad_lines(
    tmp_path, capsys
):
    path = tmp_path / "in.jsonl"
    records = [
        {"at": "T1", "states": [_state("k", "red", "A")], "instance_uuid": "u1"},
        {"at": "T2", "error": "OSError"},
        "{broken",
        {"at": "T3", "nothing": 1},
        {"at": "T4", "states": [_state("k", "red", "A")], "instance_uuid": "u1"},
        {"at": "T5", "start": {"instance_uuid": "u1", "interval": 5}},
        {"at": "T6", "states": [_state("k", "red", "A")], "instance_uuid": "u1"},
        {"at": "T7", "states": [_state("k", "red", "A")], "instance_uuid": "u2"},
        {"at": "T8", "states": [_state("k", "red", "B")], "instance_uuid": "u2"},
    ]
    _write(path, records)
    assert probe.main(["summarize", str(path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "T1 INITIAL   k red time=A",
        "T2 ERROR OSError",
        "T5 RUN       interval=5 instance_uuid=u1",
        "T6 INITIAL   k red time=A",
        "T7 RESET     instance_uuid u1 -> u2",
        "T7 INITIAL   k red time=A",
        "T8 CHANGE    k red->red time A -> B ack False->False",
        "polls=5 errors=1 bad_lines=2",
    ]


def test_summarize_prints_only_type_on_failure(monkeypatch, tmp_path, capsys):
    path = tmp_path / "in.jsonl"
    path.write_text("{}\n")
    monkeypatch.setattr(probe, "summarize", Mock(side_effect=ValueError("secret")))
    assert probe.main(["summarize", str(path)]) == 1
    captured = capsys.readouterr()
    assert captured.err == "ValueError\n" and captured.out == ""
    assert probe.main(["summarize", str(tmp_path / "missing")]) == 1
    assert capsys.readouterr().err == "FileNotFoundError\n"


def test_unknown_vcenter_returns_one(monkeypatch, tmp_path, capsys):
    async def lookup(*_):
        return None

    connect = Mock()
    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", connect)
    assert probe.main(["record", "missing", str(tmp_path / "out.jsonl")]) == 1
    connect.assert_not_called()
    assert "見つかりません" in capsys.readouterr().err


def test_record_prints_only_type_when_lookup_fails(monkeypatch, tmp_path, capsys):
    async def lookup(*_):
        raise OSError("hidden")

    monkeypatch.setattr(probe, "_find_vcenter", lookup)
    assert probe.main(["record", "hidden", str(tmp_path / "o")]) == 1
    assert capsys.readouterr().err == "OSError\n"


def test_record_rejects_non_positive_interval_and_duration(tmp_path):
    out = str(tmp_path / "o")
    for flag in ("--interval-seconds", "--duration-seconds"):
        with pytest.raises(SystemExit) as exc:
            probe.main(["record", "x", out, flag, "0"])
        assert exc.value.code == 2


async def test_probe_uses_existing_sqlite_db_read_only(tmp_path):
    db_file = tmp_path / "existing db.sqlite"
    settings = Settings(database_url=f"sqlite+aiosqlite:///{db_file}")
    setup = create_async_engine(settings.database_url)
    try:
        async with setup.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(setup)() as session:
            session.add(
                VCenter(
                    name="target", host="vc.example", username="test", password="test"
                )
            )
            await session.commit()
    finally:
        await setup.dispose()

    center = await probe._find_vcenter("target", settings)
    assert center.host == "vc.example"
    assert await probe._find_vcenter("another", settings) is None
    readonly = create_async_engine(_probe_vcenter._read_only_settings(settings).database_url)
    try:
        async with readonly.begin() as conn:
            assert await conn.scalar(select(VCenter.name)) == "target"
            with pytest.raises(OperationalError, match="readonly"):
                await conn.execute(VCenter.__table__.delete())
    finally:
        await readonly.dispose()
    missing = tmp_path / "absent.sqlite"
    with pytest.raises(OperationalError):
        await probe._find_vcenter(
            "target", Settings(database_url=f"sqlite+aiosqlite:///{missing}")
        )
    assert not missing.exists()
