"""電源の入った VM の 4 つの指標の常時の取得（``collectors/vm_perf.py``。Issue #563 の PR V2）。

要求の組み立てまで本物で流す偽の vCenter（``tests/fixtures/perf_vcenter.py``）を使う。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import socket
from collections import Counter
from contextlib import asynccontextmanager
from threading import Barrier, Timer
from time import monotonic
from types import SimpleNamespace as Obj
from typing import Any

import pytest
from pyVmomi import vim, vmodl
from vcenter_event_assistant_plugin_api.config import ConfigError

from tests.fixtures.perf_vcenter import PerfVCenter, many
from tests.fixtures.slow_receiver import REAL_GETADDRINFO, Receiver
from vcenter_event_assistant.collectors import datastore_latency, vm_perf
from vcenter_event_assistant.collectors.collection_deadline import collection_deadline
from vcenter_event_assistant.plugins.builtin import HostTopVmCollector

READY, COSTOP, BALLOON, SWAPPED, DISK = (
    "vm.cpu.ready_pct", "vm.cpu.costop_pct", "vm.mem.balloon_bytes", "vm.mem.swapped_bytes", "vm.disk.latency_ms")
ALWAYS = {READY, BALLOON, SWAPPED, DISK}
ON = {"vm_metrics_enabled": "true"}
# 偽の vCenter の host-1 は CPU Ready が 5% なので、高負荷の条件から外す。
QUIET = ON | {"cpu_ready_threshold_pct": "99"}
ZERO = {1: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0}


def context(stub: Any, config: dict[str, Any], *, vcenter_id: str = "vc-1", mock: bool = False) -> Any:
    @asynccontextmanager
    async def connection():
        yield vim.ServiceInstance("ServiceInstance", stub)

    return Obj(config=config, mock_mode=mock, open_vcenter_connection=connection,
               target=Obj(id=vcenter_id, name=vcenter_id))


async def collect(stub: Any, config: dict[str, Any] | None = None, plugin: Any = None) -> Any:
    return await (plugin or HostTopVmCollector()).collect(context(stub, ON if config is None else config))


def values(batch: Any, kind: str = "VirtualMachine") -> dict[tuple[str, str], float]:
    found = [((row.entity_moid, row.metric_key), row.value) for row in batch.metrics if row.entity_type == kind]
    assert len(dict(found)) == len(found), "同じ (moid, キー) の行が重なっている"
    return dict(found)


def moids(batch: Any) -> set[str]:
    return {moid for moid, _ in values(batch)}


def messages(caplog: Any) -> list[tuple[str, str]]:
    return [(record.levelname, record.getMessage()) for record in caplog.records]


def quiet() -> PerfVCenter:
    """高負荷のホストが 1 台も無い vCenter。"""
    stub = PerfVCenter()
    stub.latencies["host-1"] = (1, 1)
    stub.values["host-1", "summary.quickStats"] = vim.host.Summary.QuickStats(overallCpuUsage=100)
    stub.add_vm("vm-1", perf=ZERO)
    return stub


@pytest.mark.parametrize(("build", "config", "expected"), [
    (PerfVCenter, {}, ("6cda419414b203b6", "684391fb0b806f6d")),
    (PerfVCenter, {"datastore_latency_enabled": "false"}, ("2916f3849879f7fa", "1134b50a46d0226f")),
    (many, {}, ("c37c86e9b64269f1", "1e3dbf51f0eac0bd")),
    (many, {"datastore_latency_enabled": "false"}, ("4f04b7732e91b6b4", "bb1e42d4de95c5fa")),
    (many, {"vm_metrics_enabled": "false", "vm_metrics_limit": "1", "read_budget_seconds": "60"},
     ("c37c86e9b64269f1", "1e3dbf51f0eac0bd")),
], ids=["default", "no-datastores", "many-vms", "many-vms-no-datastores", "off-ignores-limit-and-budget"])
async def test_while_off_the_requests_and_the_rows_are_the_same_as_before(build, config, expected):
    """ハッシュは、この PR の前のコード（PR D1 と V1 を合わせたもの）に同じ偽の vCenter を通して採った。"""
    stub = build()
    batch = await collect(stub, config)
    rows = [(row.entity_moid, row.entity_name, row.metric_key, row.value) for row in batch.metrics]
    sent = b"\n".join(xml for *_, xml in stub.calls)
    assert tuple(hashlib.sha256(data).hexdigest()[:16] for data in (sent, json.dumps(rows).encode())) == expected
    assert batch.truncated is False


async def test_every_powered_on_vm_is_recorded_without_a_busy_host_even_at_zero():
    stub = quiet()
    stub.add_vm("vm-2", "host-2", perf={1: 400, 6: 3, 7: 5, 8: 2, 9: 7})
    stub.add_vm("vm-3", "host-2", runtime__powerState="poweredOff")
    stub.add_vm("vm-4", "host-2", summary__config__template=True)
    stub.add_vm("vm-5", "host-2", runtime__powerState="suspended")
    stub.add_vm("vm-6", "host-2", perf={1: 0, 6: -1, 7: 0})  # 取れなかった指標は、0 とせず行を作らない
    batch = await collect(stub, QUIET)
    assert values(batch) == {("vm-1", key): 0 for key in ALWAYS} | {
        ("vm-2", READY): 1, ("vm-2", BALLOON): 3072, ("vm-2", SWAPPED): 5120, ("vm-2", DISK): 7,
        ("vm-6", READY): 0, ("vm-6", SWAPPED): 0}
    assert stub.queried() == [["host-1"], ["host-2"], ["vm-1"], ["vm-2", "vm-6"]]
    # 高負荷でないホストの問い合わせには、Co-Stop（5）が無い。
    (xml, *_) = [xml for name, _, xml in stub.calls if name == "QueryStats" and b">vm-1<" in xml]
    assert b"<counterId>1</counterId>" in xml and b"<counterId>5</counterId>" not in xml
    assert batch.truncated is False


@pytest.mark.parametrize("top_n", ["1", "5", "20"])
async def test_a_busy_host_is_read_once_for_both_and_keeps_the_same_top_vms(top_n):
    """高負荷のホストの 55 台は 2 回の問い合わせで両方を兼ね、上位の行は無効のときと同じ値ですべて残る。"""
    stub = many()
    before, after = await collect(many(), {"top_n": top_n}), await collect(stub, ON | {"top_n": top_n, "vm_metrics_limit": "3"})
    top, always = values(before), {(f"vm-{i}", key) for i in (1, 2, 3) for key in ALWAYS}
    assert values(after).keys() == top.keys() | always
    assert values(after).items() >= top.items() and any(key == COSTOP for _, key in top)
    assert values(after, "HostSystem") == values(before, "HostSystem")
    assert stub.queried()[2:] == [[f"vm-{i}" for i in range(1, 51)], [f"vm-{i}" for i in range(51, 56)]]


async def test_one_failed_group_keeps_the_other_group_and_ranks_what_is_left(caplog):
    caplog.set_level(logging.INFO)
    stub, plugin = many(), HostTopVmCollector()

    def fail(entities: list[str]) -> None:
        if "vm-55" in entities:
            raise vmodl.fault.ManagedObjectNotFound(msg="secret vm-55")

    stub.on_query = fail
    for _ in range(3):
        batch = await collect(stub, ON | {"top_n": "1"}, plugin)
        found = values(batch)
        assert moids(batch) == {f"vm-{i}" for i in [*range(1, 51), *range(56, 61)]}
        # 読めた 50 台の中の 1 位（vm-6・13・… の最大は同じ値なので、moid の順で決まる）。
        assert [moid for moid, key in found if key == COSTOP] == ["vm-13"]
        assert batch.truncated is False  # 失敗では立てない
    stub.on_query = lambda entities: None
    assert len(moids(await collect(stub, None, plugin))) == 60
    assert messages(caplog) == [
        ("WARNING", "VM metrics QueryPerf failed vcenter_id=vc-1 failed=1 queries=3 "
         f"error={vmodl.fault.ManagedObjectNotFound.__name__}"),
        ("INFO", "VM metrics QueryPerf recovered vcenter_id=vc-1"),
    ]
    assert "secret" not in caplog.text and "vm-55" not in caplog.text


async def test_the_limit_keeps_the_lowest_numbers_and_is_recorded(caplog):
    stub = quiet()
    for moid in ("vm-1000", "vm-999", "vm-x", "vm-20"):
        stub.add_vm(moid, "host-2", perf=ZERO)
    plugin = HostTopVmCollector()
    for _ in range(2):
        batch = await collect(stub, QUIET | {"vm_metrics_limit": "3"}, plugin)
        assert (moids(batch), batch.truncated) == ({"vm-1", "vm-20", "vm-999"}, True)
    assert messages(caplog) == [("WARNING", "VM metrics limited vcenter_id=vc-1 eligible=5 limit=3 unknown=0")]
    batch = await collect(stub, QUIET | {"vm_metrics_limit": "4"})
    assert (moids(batch), batch.truncated) == ({"vm-1", "vm-20", "vm-999", "vm-1000"}, True)
    caplog.clear()
    batch = await collect(stub, QUIET | {"vm_metrics_limit": "5"})  # ちょうど上限
    assert (len(moids(batch)), batch.truncated, caplog.records) == (5, False, [])


@pytest.mark.parametrize(("change", "unread"), [
    (lambda stub: stub.disconnected.add("host-1"), {"vm-1"}),
    (lambda stub: stub.values.update({("vm-1", "runtime.host"): None}), {"vm-1"}),
    (lambda stub: stub.values.update({("vm-1", "runtime.host"): vim.HostSystem("host-2", stub)}), set()),
    (lambda stub: stub.values.update({("vm-1", "name"): None}), set()),
    (lambda stub: stub.values.update({("vm-1", "config.hardware.numCPU"): None}), set()),
    (lambda stub: stub.perf.update({"vm-3": {1: 19000, 5: 9000, 6: 9, 7: 9, 8: 99, 9: 99}}), set()),
], ids=["host-disconnected", "no-host", "vmotion", "no-name", "no-vcpus", "load"])
async def test_the_selected_vms_do_not_change_with_the_state_of_the_host_or_the_load(change, unread):
    """読めない VM も枠に数え、代わりの VM（``vm-3``）を入れない。"""
    stub = quiet()
    for moid in ("vm-2", "vm-3"):
        stub.add_vm(moid, "host-2", perf=ZERO)
    change(stub)
    batch = await collect(stub, QUIET | {"vm_metrics_limit": "2"})
    assert (moids(batch), batch.truncated) == ({"vm-1", "vm-2"} - unread, True)


async def test_a_vm_without_a_vcpu_count_loses_only_cpu_ready_and_never_ranks():
    """高負荷のホストでも、CPU Ready のほかの 3 つは残る。上位とホストの割り算には入れない。"""
    stub = PerfVCenter()
    stub.add_vm("vm-2", config__hardware__numCPU=None, name=None, perf={1: 9000, 5: 9000, 6: 9, 7: 9, 8: 9, 9: 9})
    batch = await collect(stub)
    assert values(batch) == {("vm-1", READY): 5, ("vm-2", BALLOON): 9216, ("vm-2", SWAPPED): 9216, ("vm-2", DISK): 9}
    assert {row.entity_name for row in batch.metrics if row.entity_moid == "vm-2"} == {"vm-2"}
    assert values(batch, "HostSystem")["host-1", "host.cpu.ready_pct"] == 5
    # 上限の外なら、上位の候補にもならない。
    assert moids(await collect(stub, ON | {"vm_metrics_limit": "1"})) == {"vm-1"}


@pytest.mark.parametrize("path", ["runtime__powerState", "summary__config__template"])
async def test_a_vm_that_may_not_be_a_target_is_only_counted(caplog, path):
    stub = quiet()
    stub.add_vm("vm-0", "host-2", perf=ZERO, **{path: None})
    # 片方だけで対象でないと分かる VM は、分からない数に入れない。
    stub.add_vm("vm-5", "host-2", runtime__powerState="poweredOff", summary__config__template=None)
    stub.add_vm("vm-6", "host-2", runtime__powerState=None, summary__config__template=True)
    batch = await collect(stub, QUIET | {"vm_metrics_limit": "1"})
    assert (moids(batch), batch.truncated) == ({"vm-1"}, False)
    assert messages(caplog) == [
        ("WARNING", "VM metrics targets unknown vcenter_id=vc-1 eligible=1 limit=1 unknown=1")]


async def test_only_the_limited_one_of_two_parallel_vcenters_is_marked():
    plugin, both = HostTopVmCollector(), Barrier(2, timeout=30)
    stubs = {"vc-1": quiet(), "vc-2": quiet()}
    stubs["vc-1"].add_vm("vm-2", perf=ZERO)
    for stub in stubs.values():
        def together(entities: list[str]) -> None:
            if "vm-1" in entities:
                both.wait()  # 2 台とも、絞った後で VM を読んでいる

        stub.on_query = together
    first, second = await asyncio.gather(*(
        plugin.collect(context(stub, QUIET | {"vm_metrics_limit": "1"}, vcenter_id=vcenter_id))
        for vcenter_id, stub in stubs.items()))
    assert (first.truncated, second.truncated) == (True, False)


def clocked(monkeypatch: Any, stub: PerfVCenter, costs: dict[str, float]) -> float:
    """``costs`` の対象を含む QueryPerf の間にだけ、その秒数だけ進む時計にする。今の時刻を返す。

    始まりは整数の秒にする（端数があると、足し引きの丸めで「残り 0 秒」がわずかに正になる）。本物の時計で締め切りを見る
    モジュール（``inventory_config``）もあるので、固定の値にはしない。
    """
    start = float(math.floor(monotonic()))
    now = [start]
    for module in (vm_perf, datastore_latency):
        monkeypatch.setattr(module, "monotonic", lambda: now[0])

    def spend(entities: list[str]) -> None:
        now[0] += sum(cost for moid, cost in costs.items() if moid in entities)

    stub.on_query = spend
    return start


def limits_of(monkeypatch: Any) -> list[tuple[str, float]]:
    found: list[tuple[str, float]] = []
    for module, name in ((vm_perf, "vms"), (datastore_latency, "datastores")):
        def record(stub: Any, seconds: float, name: str = name, guard: Any = module.RequestDeadline) -> Any:
            found.append((name, seconds))
            return guard(stub, seconds)

        monkeypatch.setattr(module, "RequestDeadline", record)
    return found


@pytest.mark.parametrize(("costs", "config", "collector_seconds", "limits", "read"), [
    ({}, {}, None, [("vms", 210), ("datastores", 30)], 60),
    ({"host-1": 20}, {"read_budget_seconds": "100"}, None, [("vms", 50), ("datastores", 30)], 60),
    ({"vm-51": 200}, {}, None, [("vms", 210), ("datastores", 30)], 60),
    ({"vm-1": 220}, {}, None, [("vms", 210), ("datastores", 20)], 50),
    ({"vm-51": 210}, {}, None, [("vms", 210), ("datastores", 30)], 55),
    ({"vm-1": 300}, {}, None, [("vms", 210)], 50),
    ({"host-1": 215}, {}, None, [("vms", 12.5), ("datastores", 25)], 60),
    ({"host-1": 215, "vm-1": 15}, {}, None, [("vms", 12.5), ("datastores", 10)], 50),
    ({"host-1": 240}, {}, None, [], 0),
    ({"vm-1": 220}, {"datastore_latency_enabled": "false"}, None, [("vms", 240)], 60),
    ({}, {}, 100, [("vms", 63), ("datastores", 30)], 60),
    ({}, {}, 37, [("vms", 15), ("datastores", 30)], 60),
    ({}, {}, 7, [], 0),
], ids=["default", "slow-host", "within-the-budget", "stop-after-the-first-group", "stop-after-the-busy-host",
        "budget-used-up-by-vms", "slow-hosts-split-the-rest", "slow-hosts-and-vms", "hosts-used-everything", "no-datastores",
        "short-collector-timeout", "split-collector-timeout", "no-time-in-the-collector-timeout"])
async def test_the_budget_keeps_what_was_read_and_time_for_the_datastores(
    monkeypatch, caplog, costs, config, collector_seconds, limits, read,
):
    stub = many()
    start = clocked(monkeypatch, stub, costs)
    found = limits_of(monkeypatch)
    token = collection_deadline.set(None if collector_seconds is None else start + collector_seconds)
    try:
        batch = await collect(stub, ON | config)
    finally:
        collection_deadline.reset(token)
    assert found == [(name, pytest.approx(seconds)) for name, seconds in limits]
    assert len(moids(batch)) == read  # 高負荷の host-1 の 50 台・5 台の組、host-2 の 5 台の組の順に読む
    assert (values(batch, "Datastore") != {}) == any(name == "datastores" for name, _ in limits)
    assert len(values(batch, "HostSystem")) == 3
    assert batch.truncated is (read < 60)
    stopped = f"VM metrics stopped by the time budget vcenter_id=vc-1 read={read} skipped={60 - read}"
    assert (("WARNING", stopped) in messages(caplog)) == (read < 60)


@pytest.mark.parametrize("values_exist", [True, False], ids=["datastore-values", "no-datastore-values"])
@pytest.mark.parametrize("collector_seconds", [30, 37, 38, 45])
async def test_a_short_collector_timeout_does_not_lose_the_top_vms(monkeypatch, collector_seconds, values_exist):
    """データストアの要求を送らない回は、その分の時間を残さない。送る回も、残りの半分までにする。"""
    stub = many()
    if not values_exist:
        stub.latencies = dict.fromkeys(stub.hosts, (-1, -1))
    start, found = clocked(monkeypatch, stub, {}), limits_of(monkeypatch)
    token = collection_deadline.set(start + collector_seconds)
    try:
        batch = await collect(stub)
    finally:
        collection_deadline.reset(token)
    left = collector_seconds - 7
    assert found[0] == ("vms", pytest.approx(left - min(30, left / 2) if values_exist else left))
    assert (len(moids(batch)), batch.truncated, len(found)) == (60, False, 1 + values_exist)


async def test_a_round_that_read_nothing_never_reports_a_recovery(monkeypatch, caplog):
    """1 つも問い合わせなかった回と、守りの側が失敗した回は、前の問題が続いているかが分からない。"""
    caplog.set_level(logging.INFO)
    stub, plugin, guard = quiet(), HostTopVmCollector(), vm_perf.RequestDeadline
    stub.latencies = dict.fromkeys(stub.hosts, (-1, -1))

    def fail(entities: list[str]) -> None:
        if "vm-1" in entities:
            raise vmodl.fault.SystemError()

    def broken(*args: Any) -> Any:
        raise RuntimeError

    async def nothing_read() -> None:
        stub.disconnected |= {"host-1", "host-2"}
        await collect(stub, QUIET, plugin)
        stub.disconnected.clear()

    clocked(monkeypatch, stub, {"host-1": 240})  # 打ち切り
    await collect(stub, QUIET, plugin)
    await nothing_read()
    clocked(monkeypatch, stub, {})
    monkeypatch.setattr(vm_perf, "RequestDeadline", broken)
    await collect(stub, QUIET, plugin)
    monkeypatch.setattr(vm_perf, "RequestDeadline", guard)
    stub.on_query = fail
    await collect(stub, QUIET, plugin)
    await nothing_read()
    await collect(stub, QUIET, plugin)
    stub.on_query = lambda entities: None
    await collect(stub, QUIET, plugin)
    assert [(level, text.partition(" vcenter_id")[0], text.partition("error=")[2]) for level, text in messages(caplog)] == [
        ("WARNING", "VM metrics stopped by the time budget", ""),
        ("WARNING", "VM metrics QueryPerf failed", "RuntimeError"),
        ("WARNING", "VM metrics QueryPerf failed", vmodl.fault.SystemError.__name__),
        ("INFO", "VM metrics finished within the time budget again", ""),
        ("INFO", "VM metrics QueryPerf recovered", ""),
    ]


async def test_a_changing_number_of_vms_over_the_limit_warns_once_a_day(caplog):
    caplog.set_level(logging.INFO)
    stub, plugin, clock = quiet(), HostTopVmCollector(), [0.0]
    plugin._warnings = datastore_latency.RepeatedWarnings(lambda: clock[0])
    for moid in ("vm-2", "vm-3"):
        stub.add_vm(moid, "host-2", perf=ZERO)
    for elapsed in (0, 300, 300, 86400):
        clock[0] += elapsed
        stub.values["vm-3", "runtime.powerState"] = "poweredOn" if clock[0] == 300 else "poweredOff"
        await collect(stub, QUIET | {"vm_metrics_limit": "1"}, plugin)
    await collect(stub, QUIET | {"vm_metrics_limit": "2"}, plugin)
    line = "VM metrics {} vcenter_id=vc-1 eligible=2 limit={} unknown=0"
    assert messages(caplog) == [("WARNING", line.format("limited", 1))] * 2 + [
        ("INFO", line.format("no longer limited", 2))]


async def test_a_zero_never_ranks_among_the_top_vms_outside_the_limit():
    stub = PerfVCenter()
    stub.add_vm("vm-2", perf=ZERO)
    stub.add_vm("vm-3", perf=ZERO | {5: 400})
    assert values(await collect(stub, ON | {"vm_metrics_limit": "1"})) == {("vm-1", READY): 5, ("vm-3", COSTOP): 1}


async def test_busy_hosts_are_read_first_and_the_budget_warning_is_not_repeated(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    stub, plugin, clock = quiet(), HostTopVmCollector(), [0.0]
    plugin._warnings = datastore_latency.RepeatedWarnings(lambda: clock[0])
    stub.add_vm("vm-2", "host-2", perf=ZERO)
    stub.add_vm("vm-3", "host-2", perf=ZERO)
    stub.values["host-2", "summary.quickStats"] = vim.host.Summary.QuickStats(overallCpuUsage=2000)
    monkeypatch.setattr(vm_perf, "VMS_PER_QUERY", 1)
    for cost, elapsed in (({"vm-2": 210}, 0), ({"vm-3": 210}, 86399), ({"vm-2": 210}, 1), ({}, 1), ({}, 1)):
        clock[0] += elapsed
        clocked(monkeypatch, stub, cost)
        await collect(stub, QUIET, plugin)
    assert [entities for entities in stub.queried() if "host" not in entities[0]] == [
        ["vm-2"], ["vm-2"], ["vm-3"], ["vm-2"], *[["vm-2"], ["vm-3"], ["vm-1"]] * 2]
    assert messages(caplog) == [
        ("WARNING", "VM metrics stopped by the time budget vcenter_id=vc-1 read=1 skipped=2"),
        ("WARNING", "VM metrics stopped by the time budget vcenter_id=vc-1 read=1 skipped=2"),
        ("INFO", "VM metrics finished within the time budget again vcenter_id=vc-1"),
    ]


@pytest.mark.needs_loopback
@pytest.mark.parametrize("mode", ["silent", "dribble-body"])
async def test_a_query_that_never_finishes_costs_only_the_rest_of_the_vms(monkeypatch, caplog, mode):
    """VM の 2 組目の応答が返らなくても、読めた VM とホストの行が残り、データストアを読む時間も残る。"""
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    monkeypatch.setattr(vm_perf, "VMS_PER_QUERY", 1)
    monkeypatch.setattr(datastore_latency, "REQUEST_SECONDS", 3)
    receiver = Receiver(mode, None)
    watchdog = Timer(30, receiver.close)  # 守りが効かないとスレッドが戻らないので、受け側を閉じて落とす
    watchdog.daemon = True
    watchdog.start()
    stub = PerfVCenter(port=receiver.port, hang_at=("QueryStats", 4), hang_once=True)
    for moid in ("vm-2", "vm-3"):
        stub.add_vm(moid)
    # 上限の残りから切断の 5 秒と余裕の 2 秒を引いた 5 秒を、VM とデータストアで分ける。
    token = collection_deadline.set(monotonic() + 12)
    try:
        batch = await collect(stub)
        assert not receiver.closed.is_set()
    finally:
        watchdog.cancel()
        collection_deadline.reset(token)
        receiver.close()
    assert (values(batch), batch.truncated) == ({("vm-1", READY): 5}, True)
    assert len(values(batch, "HostSystem")) == 3 and len(values(batch, "Datastore")) == 2
    assert messages(caplog) == [
        ("WARNING", "VM metrics stopped by the time budget vcenter_id=vc-1 read=1 skipped=2")]


async def test_a_failure_of_the_guard_itself_keeps_the_host_rows(monkeypatch, caplog):
    def broken(*args: Any) -> Any:
        raise RuntimeError("secret")

    monkeypatch.setattr(vm_perf, "RequestDeadline", broken)
    batch = await collect(PerfVCenter())
    assert (values(batch), batch.truncated, len(batch.metrics)) == ({}, False, 5)
    assert "error=RuntimeError" in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize(("config", "seconds"), [
    ({}, 5), ({"datastore_latency_enabled": "false"}, None),
    ({"datastore_latency_enabled": "false", "vm_metrics_enabled": "true"}, 5), (ON, 5),
    ({"datastore_latency_enabled": "false", "vm_metrics_enabled": "false"}, None),
], ids=["datastores-only", "neither", "vms-only", "both", "neither-as-text"])
def test_the_disconnect_is_limited_while_either_reading_is_on(config, seconds):
    assert HostTopVmCollector().disconnect_limit(config) == seconds


@pytest.mark.parametrize(("key", "value"), [
    ("vm_metrics_limit", "0"), ("vm_metrics_limit", "2001"), ("read_budget_seconds", "59"),
    ("read_budget_seconds", "3601"), ("vm_metrics_enabled", "maybe"),
], ids=["limit-0", "limit-2001", "budget-59", "budget-3601", "switch-maybe"])
async def test_a_bad_setting_fails_before_any_request(key, value):
    stub = PerfVCenter()
    with pytest.raises(ConfigError, match=key):
        await collect(stub, {key: value})
    assert stub.calls == []


async def test_the_mock_records_all_vms_and_shows_the_limit():
    plugin = HostTopVmCollector()

    async def mock(**config: str) -> Any:
        return await plugin.collect(context(None, config, mock=True))

    off, full, limited = await mock(), await mock(vm_metrics_enabled="true"), await mock(
        vm_metrics_enabled="true", vm_metrics_limit="4")
    always = Counter(moid for moid, key in values(full) if key in ALWAYS)
    assert always == {f"vm-mock-{i:02}": 4 for i in range(1, 14)}
    assert 0 in values(full).values()
    assert {f"vm-mock-{i:02}" for i in range(1, 5)} <= moids(limited) < moids(full)
    assert values(off).keys() <= values(limited).keys() <= values(full).keys()
    assert [batch.truncated for batch in (off, full, limited)] == [False, False, True]
