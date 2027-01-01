"""``builtin.vcenter.host_top_vms`` を、要求の直列化まで本物で流すための偽の vCenter（Issue #563 の PR D1）。"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from types import SimpleNamespace as Obj
from typing import Any

from pyVmomi import vim

from tests.fixtures.fake_vcenter import FakeVCenter

COUNTERS = {
    1: ("cpu", "ready", "summation"),
    2: ("disk", "maxTotalLatency", "latest"),
    3: ("datastore", "totalReadLatency", "average"),
    4: ("datastore", "totalWriteLatency", "average"),
    5: ("cpu", "costop", "summation"),
    6: ("mem", "vmmemctl", "average"),
    7: ("mem", "swapped", "average"),
    8: ("virtualDisk", "totalReadLatency", "average"),
    9: ("virtualDisk", "totalWriteLatency", "average"),
}
# ① が無効の回（この PR より前のコード）が送る要求の列。（QueryPerf は、pyVmomi の中では QueryStats）
REQUESTS_BEFORE = [
    "RetrieveContent", "CreateContainerView", "RetrievePropertiesEx name", "Destroy", "perfCounter",
    *["QueryProviderSummary", "QueryStats"] * 2, "QueryStats", "RetrieveContent", "Logout",
]
DATASTORE_REQUESTS = ["CreateContainerView", "RetrievePropertiesEx name", "Destroy"]


class PerfVCenter(FakeVCenter):
    """ホスト 2 台が、データストア 1 つ（``datastore-1``）を使う vCenter。``host-1`` は高負荷で、``vm-1`` も読む。

    ``hang_at`` に ``(メソッド, 回)`` を入れると、その要求から後は 127.0.0.1 の ``port`` へ本当に送る。
    ``hang_once`` なら、その 1 つだけを送る。``perf`` は VM ごとの、カウンタの番号から値への対応（既定は CPU Ready
    だけ）。``on_query`` は QueryPerf のたびに対象の moid で呼ぶ（例外を投げれば、その問い合わせが失敗する）。
    """

    def __init__(
        self, *, port: int = 1, hang_at: tuple[str, int] | None = None, hang_once: bool = False,
    ) -> None:
        super().__init__(port=port)
        self.hang_at = hang_at
        self.hang_once = hang_once
        self.perf: dict[str, dict[int, int]] = {}
        self.on_query: Callable[[list[str]], None] = lambda moids: None
        self.sent: Counter[str] = Counter()
        self.latencies = {"host-1": (3, 9), "host-2": (7, 5)}
        for moid in self.hosts:
            self.values |= {
                (moid, "summary.quickStats"): vim.host.Summary.QuickStats(
                    overallCpuUsage=2000 if moid == "host-1" else 100),
                (moid, "summary.hardware.cpuMhz"): 1000,
                (moid, "hardware.cpuInfo.numCpuCores"): 2,
            }
        self.values["vm-1", "config.hardware.numCPU"] = 2
        self.values["datastore-1", "summary.url"] = "ds:///vmfs/volumes/secret-volume/"

    def InvokeMethod(self, mo: Any, info: Any, args: Any, outerStub: Any = None) -> Any:
        self.sent[info.name] += 1
        if self.hang_at == (info.name, self.sent[info.name]):
            self.wire = True
        try:
            return super().InvokeMethod(mo, info, args, outerStub)
        finally:
            self.wire = self.wire and not self.hang_once

    def add_vm(self, moid: str, host: str = "host-1", *, perf: dict[int, int] | None = None, **values: Any) -> None:
        """VM を足す（``vm-1`` なら上書き）。``values`` は、パスの ``.`` を ``__`` にした名前で渡す。"""
        if moid not in self.vms:
            self.vms.append(moid)
        self.values |= {(moid, "runtime.host"): vim.HostSystem(host, self), (moid, "config.hardware.numCPU"): 2}
        self.values |= {(moid, path.replace("__", ".")): value for path, value in values.items()}
        if perf is not None:
            self.perf[moid] = perf

    def queried(self) -> list[list[str]]:
        """QueryPerf ごとの、対象の moid。"""
        return [
            [found.decode() for found in re.findall(rb"<entity [^>]*>([^<]+)</entity>", xml)]
            for name, _, xml in self.calls if name == "QueryStats"
        ]

    def _RetrieveContent(self, mo: Any, args: Any) -> Any:
        content = super()._RetrieveContent(mo, args)
        content.perfManager = vim.PerformanceManager("perf", self)
        return content

    def _perfCounter(self, mo: Any, args: Any) -> Any:
        return [
            Obj(key=key, groupInfo=Obj(key=group), nameInfo=Obj(key=name), rollupType=rollup)
            for key, (group, name, rollup) in COUNTERS.items()
        ]

    def _QueryProviderSummary(self, mo: Any, args: Any) -> Any:
        return Obj(refreshRate=20)

    def _QueryStats(self, mo: Any, args: Any) -> Any:
        def series(counter: int, value: int, instance: str = "") -> Any:
            return Obj(id=vim.PerfMetricId(counterId=counter, instance=instance), value=[value])

        self.on_query([spec.entity._moId for spec in args[0]])
        results = []
        for spec in args[0]:
            if isinstance(spec.entity, vim.VirtualMachine):
                found = self.perf.get(spec.entity._moId, {1: 2000})
                results.append(Obj(entity=spec.entity, value=[
                    series(metric.counterId, found[metric.counterId], metric.instance and "scsi0:0")
                    for metric in spec.metricId if metric.counterId in found]))
                continue
            read, write = self.latencies[spec.entity._moId]
            ready = [series(1, 2000)] if spec.entity._moId == "host-1" else []
            results.append(Obj(entity=spec.entity, value=[
                *ready, series(2, 4), series(3, read, "secret-volume"), series(4, write, "secret-volume"),
            ]))
        return results


def many() -> PerfVCenter:
    """高負荷の ``host-1`` に VM が 55 台、``host-2`` に 5 台。"""
    stub = PerfVCenter()
    for i in range(1, 61):
        stub.add_vm(f"vm-{i}", "host-1" if i <= 55 else "host-2", perf={
            1: i * 40, 5: i % 7 * 30, 6: i % 3, 7: i % 5 * 8, 8: i % 11, 9: i % 13})
    return stub
