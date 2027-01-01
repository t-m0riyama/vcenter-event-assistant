"""データストアごとの遅延（``collectors/datastore_latency.py``。Issue #563 の PR D1）。"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import SimpleNamespace as Obj
from typing import Any
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl

from tests.fixtures.datastore_perf_samples import SAMPLES
from vcenter_event_assistant.collectors import datastore_latency as latency

PC = vmodl.query.PropertyCollector
NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
READ, WRITE = "datastore.latency.read_ms", "datastore.latency.write_ms"
IDS = {1: READ, 2: WRITE}


def content_of(*datastores: tuple[str, str | None]) -> Any:
    """``(moid, URL)`` のデータストアがある vCenter。URL が None なら、読めない項目として返す。"""
    view = Mock(spec=vim.view.ContainerView)
    content = Obj(
        viewManager=Mock(CreateContainerView=Mock(return_value=view)), rootFolder=vim.Folder("root"),
        propertyCollector=Mock())
    content.propertyCollector.RetrievePropertiesEx.return_value = Obj(token=None, objects=[
        PC.ObjectContent(
            obj=vim.Datastore(moid),
            propSet=[vmodl.DynamicProperty(name="name", val=f"Secret {moid}"), *(
                [] if url is None else [vmodl.DynamicProperty(name="summary.url", val=url)])],
            missingSet=[] if url is not None else [
                PC.MissingProperty(path="summary.url", fault=vmodl.fault.SystemError())],
        ) for moid, url in datastores])
    return content


def host(*series: tuple[int, str, tuple[float, ...]]) -> Any:
    return Obj(value=[Obj(id=Obj(counterId=counter, instance=name), value=list(samples))
                      for counter, name, samples in series])


def rows_of(content: Any, found: latency.Latencies, warnings: Any = None, vcenter_id: Any = "vc-1") -> Any:
    rows = latency.datastore_samples(
        content, found, sampled_at=NOW, vcenter_id=vcenter_id, warnings=warnings or latency.RepeatedWarnings())
    assert all((row.entity_type, row.sampled_at) == ("Datastore", NOW) for row in rows)
    return {(row.entity_moid, row.metric_key): row.value for row in rows}


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda sample: f"{sample.origin}-{sample.id}")
def test_only_an_exact_match_with_the_last_part_of_the_url_is_saved(sample):
    found = {sample.instance: {READ: 4.0}}
    assert rows_of(content_of(("datastore-1", sample.url)), found) == (
        {("datastore-1", READ): 4} if sample.matches else {})


def test_each_datastore_gets_the_worst_value_of_all_hosts_and_samples():
    found: latency.Latencies = {}
    for result in (
        host((1, "a", (3, 8.126, -1)), (2, "a", (30,)), (1, "b", (0, 0)), (2, "b", (-1, -1))),
        host((1, "a", (5,)), (2, "a", (31, 2)), (1, "c", (-1,)), (1, "", (99,)), (1, "*", (99,)), (9, "a", (99,))),
        host(),
    ):
        latency.add_latencies(found, result, IDS)
    content = content_of(("datastore-1", "ds:///x/a/"), ("datastore-2", "ds:///x/b/"), ("datastore-3", "ds:///x/c/"))
    # 0 は行にする。-1 だけのカウンタとデータストアは、0 とはせず、行を作らない。
    assert rows_of(content, found) == {
        ("datastore-1", READ): 8.13, ("datastore-1", WRITE): 31, ("datastore-2", READ): 0}


@pytest.mark.parametrize("instance", ["", "*"], ids=["empty", "asterisk"])
def test_an_aggregate_value_never_becomes_a_datastore_without_an_identifier(caplog, instance):
    """識別子の無いデータストアが 1 つだけのとき、空のインスタンスと一致させない。"""
    content, found = content_of(("datastore-1", None), ("datastore-2", "ds:///x/a/")), {}
    latency.add_latencies(found, host((1, instance, (99,)), (1, "a", (1,))), IDS)
    assert rows_of(content, found) == {("datastore-2", READ): 1}
    assert caplog.records == []
    # 集約の値がここまで来ても、識別子の無いデータストアは相手にしない。
    assert rows_of(content, {instance: {READ: 99.0}}) == {}


def test_no_value_sends_no_request():
    content = content_of(("datastore-1", "ds:///x/a/"))
    assert rows_of(content, {}) == {}
    content.viewManager.CreateContainerView.assert_not_called()


def test_the_request_serializes_and_reads_only_the_name_and_the_url(serialize_retrieve_call):
    content = content_of(("datastore-1", "ds:///x/a/"))
    assert rows_of(content, {"a": {READ: 1}}) == {("datastore-1", READ): 1}
    xml = serialize_retrieve_call(content.propertyCollector)
    assert xml.count(b"<pathSet>") == 2
    assert b"<pathSet>name</pathSet>" in xml and b"<pathSet>summary.url</pathSet>" in xml
    content.viewManager.CreateContainerView.assert_called_once_with(content.rootFolder, [vim.Datastore], True)
    content.viewManager.CreateContainerView.return_value.Destroy.assert_called_once_with()


def test_unmatched_and_ambiguous_instances_are_dropped_and_counted(caplog):
    content = content_of(
        ("datastore-1", "ds:///x/a/"), ("datastore-2", "ds:///dc-1/shared/"), ("datastore-3", "ds:///dc-2/shared/"),
        # 識別子の無いデータストアどうしは、重なりと数えない。
        ("datastore-4", None), ("datastore-5", None))
    found = {"a": {READ: 1.0, WRITE: 2.0}, "shared": {READ: 3.0}, "gone-1": {READ: 4.0}, "gone-2": {WRITE: 5.0}}
    assert rows_of(content, found) == {("datastore-1", READ): 1, ("datastore-1", WRITE): 2}
    (record,) = caplog.records
    assert (record.levelname, record.getMessage()) == (
        "WARNING", "datastore latency vcenter_id=vc-1 instances=4 matched=1 unmatched=2 ambiguous=1")


@pytest.mark.parametrize("error", [
    vmodl.query.InvalidProperty(name="Secret datastore-1"), OSError("Secret"), TimeoutError("Secret"), KeyError("Secret"),
], ids=lambda error: type(error).__name__.rpartition(".")[2])
@pytest.mark.parametrize("step", ["create-view", "retrieve", "destroy-view"])
def test_a_failed_read_is_logged_by_type_once_until_it_recovers(caplog, error, step):
    caplog.set_level(logging.INFO)
    content, warnings = content_of(("datastore-1", "ds:///x/a/")), latency.RepeatedWarnings()
    call = {
        "create-view": content.viewManager.CreateContainerView,
        "retrieve": content.propertyCollector.RetrievePropertiesEx,
        "destroy-view": content.viewManager.CreateContainerView.return_value.Destroy,
    }[step]
    call.side_effect = error
    for _ in range(3):
        assert rows_of(content, {"a": {READ: 1}}, warnings) == {}
    call.side_effect = None
    assert rows_of(content, {"a": {READ: 1}}, warnings) == {("datastore-1", READ): 1}
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", f"datastore latency read failed vcenter_id=vc-1 error={type(error).__name__}"),
        ("INFO", "datastore latency read recovered vcenter_id=vc-1"),
    ]
    assert not any(record.exc_info for record in caplog.records) and "Secret" not in caplog.text


def test_the_same_counts_warn_once_a_day_for_each_vcenter(caplog):
    caplog.set_level(logging.INFO)
    clock = [1000.0]
    content, warnings = content_of(("datastore-1", "ds:///x/a/")), latency.RepeatedWarnings(lambda: clock[0])

    def logged(*instances: str, vcenter_id: str = "vc-1") -> list[tuple[str, str]]:
        caplog.clear()
        rows_of(content, {name: {READ: 1.0} for name in instances}, warnings, vcenter_id)
        return [(r.levelname, r.getMessage().partition(" instances=")[2]) for r in caplog.records]

    assert logged("a") == []
    assert logged("a", "x") == [("WARNING", "2 matched=1 unmatched=1 ambiguous=0")]
    clock[0] += 86399
    # 対応の取れた数だけが変わっても、出し直さない。
    assert logged("a", "x") == [] and logged("x") == []
    # ほかの vCenter の回や、値の無い回（要求を送らない）は、前に出した数を変えない。
    assert logged("a", "x", vcenter_id="vc-2") == [("WARNING", "2 matched=1 unmatched=1 ambiguous=0")]
    assert logged() == [] and logged("a", "x") == []
    clock[0] += 1
    assert logged("a", "x") == [("WARNING", "2 matched=1 unmatched=1 ambiguous=0")]
    assert logged("a", "x", "y") == [("WARNING", "3 matched=1 unmatched=2 ambiguous=0")]
    assert logged("a") == [("INFO", "1 matched=1 unmatched=0 ambiguous=0")]
    assert logged("a") == []
    assert logged("a", "x") == [("WARNING", "2 matched=1 unmatched=1 ambiguous=0")]
