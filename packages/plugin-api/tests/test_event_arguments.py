"""イベントの引数と fault の型の取り出し、上限、検証の warning。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from pyVmomi import SoapAdapter, VmomiSupport, vim, vmodl
from vcenter_event_assistant_plugin_api import (
    CollectionBatch,
    CollectorManifest,
    EventInput,
    limits,
    vmware,
)
from vcenter_event_assistant_plugin_api.testing import fake_event
from vcenter_event_assistant_plugin_api.validation import check_batch

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)


def _round_trip(obj):
    """応答の側と同じ型にするため、SOAP の XML に直列化してから戻す。"""
    return SoapAdapter.Deserialize(SoapAdapter.Serialize(obj, version="vim.version.version9"))


def _event_ex(*arguments, fault=None, message="Device naa.600 has been removed or is permanently inaccessible."):
    return _round_trip(vim.event.EventEx(
        key=1, chainId=1, createdTime=NOW, userName="u",
        eventTypeId="esx.problem.scsi.device.state.permanentloss",
        fullFormattedMessage=message,
        arguments=[vmodl.KeyAnyValue(key=key, value=value) for key, value in arguments],
        fault=fault,
    ))


def test_event_arguments_converts_pyvmomi_values_to_json_scalars() -> None:
    event = _event_ex(
        ("1", "naa.600"),
        ("count", 5),
        ("flag", True),
        ("ratio", 1.5),
        ("host", vim.HostSystem("host-10")),
        ("when", datetime(2026, 1, 1, tzinfo=timezone.utc)),
        ("names", VmomiSupport.GetVmodlType("string[]")(["ds1", "ds2"])),
        ("nested", vim.event.HostEventArgument(name="esxi-01", host=vim.HostSystem("host-11"))),
    )

    pairs = vmware.event_arguments(event)

    values = dict(pairs)
    assert [key for key, _ in pairs] == ["1", "count", "flag", "ratio", "host", "when", "names", "nested"]
    assert values["1"] == "naa.600"
    assert values["count"] == 5 and type(values["count"]) is int
    assert values["flag"] is True
    assert values["ratio"] == 1.5 and type(values["ratio"]) is float
    assert values["host"] == "host-10"
    assert values["when"] == "2026-01-01T00:00:00+00:00"
    assert values["names"] == '["ds1", "ds2"]'
    assert isinstance(values["nested"], str) and "esxi-01" in values["nested"]
    for value in values.values():
        assert value is None or type(value) in (str, int, float, bool)
    # PR #399 のように、実機の値の型で直列化に失敗しないことを確かめる。
    fitted, truncated = limits.fit_event_arguments(pairs)
    json.dumps(fitted, ensure_ascii=False, allow_nan=False)
    assert truncated is False


def test_event_arguments_is_empty_without_arguments() -> None:
    assert vmware.event_arguments(_event_ex()) == ()
    assert vmware.event_arguments(_round_trip(vim.event.VmPoweredOnEvent(key=2, chainId=2, createdTime=NOW))) == ()
    assert vmware.event_arguments(vim.HostSystem("host-1")) == ()


def test_event_arguments_reads_fake_events() -> None:
    event = fake_event(
        event_type="EventEx",
        arguments=[SimpleNamespace(key="1", value="eui.1"), SimpleNamespace(key=None, value="x")],
    )
    assert vmware.event_arguments(event) == (("1", "eui.1"),)


def test_event_fault_type_reads_fault_and_reason() -> None:
    assert vmware.event_fault_type(_event_ex(fault=vim.fault.InvalidState(msg="bad"))) == "vim.fault.InvalidState"
    failed = _round_trip(vim.event.VmFailedToPowerOnEvent(
        key=3, chainId=3, createdTime=NOW, reason=vim.fault.InsufficientResourcesFault(msg="no"),
    ))
    assert vmware.event_fault_type(failed) == "vim.fault.InsufficientResourcesFault"
    migration = _round_trip(vim.event.MigrationHostErrorEvent(
        key=4, chainId=4, createdTime=NOW, fault=vmodl.fault.SystemError(reason="x"),
        dstHost=vim.event.HostEventArgument(name="esxi-02", host=vim.HostSystem("host-12")),
    ))
    assert vmware.event_fault_type(migration) == "vmodl.fault.SystemError"


def test_event_fault_type_ignores_string_reasons_and_missing_faults() -> None:
    shutdown = _round_trip(vim.event.HostShutdownEvent(key=5, chainId=5, createdTime=NOW, reason="maintenance"))
    assert vmware.event_fault_type(shutdown) is None
    assert vmware.event_fault_type(_event_ex()) is None
    assert vmware.event_fault_type(fake_event()) is None


def test_fit_event_arguments_keeps_small_arguments_as_is() -> None:
    assert limits.fit_event_arguments([("1", "naa.1"), ("2", 3)]) == ({"1": "naa.1", "2": 3}, False)
    assert limits.fit_event_arguments([]) == ({}, False)


def test_fit_event_arguments_marks_dropped_duplicates_as_truncated() -> None:
    """何かを落としたら必ず「切った」にする。重複したキーの値も同じ。"""
    assert limits.fit_event_arguments([("1", "naa.1"), ("2", 3), ("2", "dup")]) == ({"1": "naa.1", "2": 3}, True)


def test_fit_event_arguments_keeps_small_arguments_after_an_oversized_one() -> None:
    """大きな値が上限に当たっても、後ろの入る引数は残す。"""
    big = "あ" * limits.MAX_EVENT_ARGUMENT_VALUE  # 1 つで 3 KiB を超える
    fitted, truncated = limits.fit_event_arguments([("a", big), ("b", big), ("1", "naa.1"), ("2", "ds1")])
    assert list(fitted) == ["a", "1", "2"]
    assert truncated is True
    assert len(json.dumps(fitted, ensure_ascii=False).encode("utf-8")) <= limits.MAX_EVENT_ARGUMENTS_BYTES


def test_fit_event_arguments_replaces_lone_surrogates() -> None:
    """UTF-8 にできない文字で保存が例外にならない（カーソルが同じイベントで止まり続けない）。"""
    fitted, truncated = limits.fit_event_arguments([("k", "a\ud800b"), ("\udc00", "v")])
    assert fitted == {"k": "a?b", "?": "v"}
    assert truncated is False
    json.dumps(fitted, ensure_ascii=False).encode("utf-8")


def test_fit_event_arguments_converts_non_json_values() -> None:
    fitted, truncated = limits.fit_event_arguments([
        ("nan", float("nan")), ("inf", float("inf")), (7, object.__new__(object)), ("b", b"x"),
    ])
    assert fitted["nan"] == "nan" and fitted["inf"] == "inf"
    assert isinstance(fitted["7"], str) and fitted["b"] == "b'x'"
    json.dumps(fitted, allow_nan=False)
    assert truncated is False


def test_fit_event_arguments_cuts_long_keys_and_values() -> None:
    fitted, truncated = limits.fit_event_arguments([
        ("k" * (limits.MAX_EVENT_ARGUMENT_KEY + 1), "v"),
        ("long", "x" * (limits.MAX_EVENT_ARGUMENT_VALUE + 10)),
    ])
    assert truncated is True
    key = next(iter(fitted))
    assert len(key) == limits.MAX_EVENT_ARGUMENT_KEY and key.endswith("…")
    assert len(fitted["long"]) == limits.MAX_EVENT_ARGUMENT_VALUE and fitted["long"].endswith("…")


def test_fit_event_arguments_drops_arguments_over_the_count() -> None:
    pairs = [(str(i), i) for i in range(limits.MAX_EVENT_ARGUMENTS + 5)]
    fitted, truncated = limits.fit_event_arguments(pairs)
    assert len(fitted) == limits.MAX_EVENT_ARGUMENTS
    assert list(fitted) == [str(i) for i in range(limits.MAX_EVENT_ARGUMENTS)]
    assert truncated is True
    assert limits.fit_event_arguments(pairs[: limits.MAX_EVENT_ARGUMENTS])[1] is False


@pytest.mark.parametrize("char", ["a", "あ"])
def test_fit_event_arguments_keeps_the_json_within_the_byte_limit(char: str) -> None:
    value = char * limits.MAX_EVENT_ARGUMENT_VALUE
    fitted, truncated = limits.fit_event_arguments((str(i), value) for i in range(limits.MAX_EVENT_ARGUMENTS))
    assert truncated is True
    stored = json.dumps(fitted, ensure_ascii=False).encode("utf-8")
    assert len(stored) <= limits.MAX_EVENT_ARGUMENTS_BYTES
    # 次の 1 つを足すと上限を超える（数え方が実際の JSON と合っている）。
    extra = dict(fitted, **{str(len(fitted)): value})
    assert len(json.dumps(extra, ensure_ascii=False).encode("utf-8")) > limits.MAX_EVENT_ARGUMENTS_BYTES


def test_event_input_defaults_keep_old_constructors_working() -> None:
    event = EventInput(NOW, "VmPoweredOnEvent", "on", 1, "info", "u", "vm", "VirtualMachine", 7)
    assert event.arguments == ()
    assert event.arguments_truncated is False
    assert event.fault_type is None


def test_fault_type_name_uses_the_full_pyvmomi_name() -> None:
    assert vmware.fault_type_name(vim.fault.InvalidState(msg="bad")) == "vim.fault.InvalidState"
    assert vmware.fault_type_name(_round_trip(vmodl.fault.RequestCanceled())) == "vmodl.fault.RequestCanceled"
    assert vmware.fault_type_name(None) is None
    assert vmware.fault_type_name("vim.fault.InvalidState") is None


MANIFEST = CollectorManifest(
    id="example.events", display_name="Example", version="1.0.0", data_kinds=frozenset({"event"}),
)


def _event(**fields) -> EventInput:
    return EventInput(NOW, "EventEx", "m", 1, **fields)


def test_check_batch_warns_about_unusable_arguments_and_long_fault_types() -> None:
    issues = list(check_batch(MANIFEST, CollectionBatch(events=(_event(
        arguments=(("ok", "v"), (1, "v"), ("obj", object()), ("bad",)),  # type: ignore[arg-type]
        fault_type="x" * (limits.MAX_FAULT_TYPE + 1),
        arguments_truncated="yes",  # type: ignore[arg-type]
    ),))))
    assert {(issue.code, issue.field) for issue in issues} == {
        ("field_too_long", "fault_type"),
        ("invalid_event_arguments_truncated", "arguments_truncated"),
        ("invalid_event_argument_key", "arguments[1].key"),
        ("invalid_event_argument_value", "arguments[2].value"),
        ("invalid_event_argument", "arguments[3]"),
    }
    assert all(issue.severity == "warning" for issue in issues)


def test_check_batch_does_not_warn_about_arguments_the_app_cuts() -> None:
    many = tuple((str(i), "x" * (limits.MAX_EVENT_ARGUMENT_VALUE + 1)) for i in range(limits.MAX_EVENT_ARGUMENTS + 1))
    assert check_batch(MANIFEST, CollectionBatch(events=(_event(arguments=many),))) == ()
