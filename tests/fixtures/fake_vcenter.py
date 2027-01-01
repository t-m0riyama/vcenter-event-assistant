"""同期の本体を、要求の直列化まで本物で流すための偽の vCenter（Issue #567 の PR C1a）。

``SoapStubAdapter`` の送受信（``InvokeMethod``）だけを差し替える。要求は本物の ``SerializeRequest`` で XML に
組み立てるので、組み立てられない要求（配列のタプルなど。PR #399）はここで例外になる。``wire`` を立てるまで通信はしない。
"""

from __future__ import annotations

import ssl
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from typing import Any

from pyVmomi import SoapAdapter, vim, vmodl

PC = vmodl.query.PropertyCollector
CERTIFICATE_END = datetime(2035, 1, 1, tzinfo=timezone.utc)
# main（9c4dc86b）のコードで、同じ偽の vCenter に送った要求の列。ホスト 2 台、追加の読み取りはすべて有効。
REQUESTS_BEFORE = [
    "RetrieveContent", "CreateContainerView", "RetrievePropertiesEx name", "Destroy",
    "CreateContainerView", "RetrievePropertiesEx name", "Destroy",
    "CreateContainerView", "RetrievePropertiesEx name", "Destroy",
    "RetrievePropertiesEx runtime.healthSystemRuntime",
    "RetrievePropertiesEx configManager.certificateManager", "RetrievePropertiesEx certificateInfo",
    "licenseAssignmentManager", "QueryAssignedLicenses", "licenses",
    "RetrievePropertiesEx configManager.dateTimeSystem", "CurrentTime", "QueryDateTime", "QueryDateTime",
    "RetrieveContent", "Logout",
]
# 同じく main の、基本の状態の要求（6 番目）が読むパス。
BASE_PATHS_BEFORE = (
    "name", "summary.config.template", "runtime.connectionState", "runtime.powerState",
    "guest.toolsRunningStatus", "guest.toolsVersionStatus2", "guestHeartbeatStatus", "snapshot",
    "name", "runtime.connectionState", "runtime.bootTime", "runtime.inMaintenanceMode", "overallStatus",
    "name", "overallStatus",
)


class FakeVCenter(SoapAdapter.SoapStubAdapter):
    """ホスト（``host-1`` から）と VM（既定は ``vm-1`` だけ）、データストア 1 つの vCenter。分散スイッチ（``switches``）と分散ポート
    グループ（``portgroups``）は、moid から ``config`` と ``config.defaultPortConfig`` への対応で、既定は空。

    ``calls`` に ``(メソッド, 読むパスの並び, XML)`` を送った順に残す。``values`` は ``(moid, パス)`` ごとの
    値（既定の値より優先する）。``on_request`` は、読むパスごとに応答を差し替える関数で、要求の対象の moid を
    受け取り、例外を投げるか、None 以外を返す。``dropped`` は接続を閉じたときの時間切れの設定。
    ``wire`` を真にすると、そこから後の要求は、pyVmomi の本物の経路で 127.0.0.1 の ``port`` へ送る。
    """

    def __init__(self, hosts: int = 2, *, uuid: str = "vc-1", timeout: float = 300, port: int = 1,
                 context: ssl.SSLContext | None = None) -> None:
        # 負のポートは平文 HTTP（pyVmomi の決まり）。
        super().__init__("127.0.0.1", port if context else -port, httpConnectionTimeout=timeout,
                         sslContext=context, version="vim.version.v8_0_3_0")
        self.wire = False
        self.hosts = [f"host-{index}" for index in range(1, hosts + 1)]
        self.vms = ["vm-1"]
        self.datastores = ["datastore-1"]
        self.uuid = uuid
        self.switches: dict[str, Any] = {}
        self.portgroups: dict[str, Any] = {}
        self.disconnected: set[str] = set()
        self.power = "poweredOn"
        self.values: dict[tuple[str, str], Any] = {}
        self.on_request: dict[str, Callable[[list[str]], Any]] = {}
        self.calls: list[tuple[str, tuple[str, ...], bytes]] = []
        self.dropped: list[float | None] = []

    def DropConnections(self) -> None:
        super().DropConnections()
        self.dropped.append(self.schemeArgs.get("timeout"))

    def names(self) -> list[str]:
        """送った順の、メソッドの名前と、最初のパス。"""
        return [f"{name} {paths[0]}" if paths else name for name, paths, _ in self.calls]

    def InvokeMethod(self, mo: Any, info: Any, args: Any, outerStub: Any = None) -> Any:
        xml = self.SerializeRequest(mo, info, args)
        specs = args[0] if info.name == "RetrievePropertiesEx" else []
        paths = tuple(path for spec in specs for prop in spec.propSet for path in prop.pathSet)
        self.calls.append((info.name, paths, xml))
        if specs:
            replaced = self._replaced(specs[0], paths)
            if replaced is not None:
                return replaced
        if self.wire:
            return super().InvokeMethod(mo, info, args, outerStub)
        if specs:
            return self._retrieve(specs[0], paths)
        return getattr(self, f"_{info.name}", lambda mo, args: None)(mo, args)

    def _RetrieveContent(self, mo: Any, args: Any) -> Any:
        return Obj(
            about=Obj(instanceUuid=self.uuid),
            propertyCollector=PC("collector", self),
            viewManager=vim.view.ViewManager("views", self),
            rootFolder=vim.Folder("root", self),
            licenseManager=vim.LicenseManager("licenses", self),
            sessionManager=vim.SessionManager("sessions", self),
        )

    def _CreateContainerView(self, mo: Any, args: Any) -> Any:
        return vim.view.ContainerView("view", self)

    def _licenseAssignmentManager(self, mo: Any, args: Any) -> Any:
        return vim.LicenseAssignmentManager("assignments", self)

    def _QueryAssignedLicenses(self, mo: Any, args: Any) -> Any:
        license_ = vim.LicenseManager.LicenseInfo(licenseKey="secret", editionKey="esx", name="ESX", total=1)
        return [vim.LicenseAssignmentManager.LicenseAssignment(
            entityId="host-1", entityDisplayName="esx-1", assignedLicense=license_)]

    def _CurrentTime(self, mo: Any, args: Any) -> datetime:
        return datetime.now(timezone.utc)

    _QueryDateTime = _CurrentTime

    def _replaced(self, spec: Any, paths: tuple[str, ...]) -> Any:
        moids = [item.obj._moId for item in spec.objectSet]
        answers = (self.on_request[path](moids) for path in paths if path in self.on_request)
        return next((answer for answer in answers if answer is not None), None)

    def _retrieve(self, spec: Any, paths: tuple[str, ...]) -> Any:
        first = spec.objectSet[0].obj
        if isinstance(first, vim.view.ContainerView):
            objects: Iterable[Any] = [
                *(vim.HostSystem(moid, self) for moid in self.hosts),
                *(vim.VirtualMachine(moid, self) for moid in self.vms),
                *(vim.Datastore(moid, self) for moid in self.datastores),
                vim.ClusterComputeResource("cluster-1", self),
                *(vim.DistributedVirtualSwitch(moid, self) for moid in self.switches),
                *(vim.dvs.DistributedVirtualPortgroup(moid, self) for moid in self.portgroups),
            ]
        else:
            objects = [item.obj for item in spec.objectSet]
        wanted = {prop.type: prop.pathSet for prop in spec.propSet}
        # 分散ポートグループは、関係の要求では基底の vim.Network として返る。
        rows = [self._row(obj, paths) for obj in objects for kind, paths in wanted.items() if isinstance(obj, kind)]
        # 1 つも無ければ、応答は空になる（objects は必須の項目）。
        return PC.RetrieveResult(objects=rows) if rows else None

    def _row(self, obj: Any, paths: list[str]) -> Any:
        values = {path: value for path in paths if (value := self._value(obj, path)) is not None}
        return PC.ObjectContent(
            obj=obj,
            propSet=[vmodl.DynamicProperty(name=path, val=value) for path, value in values.items()],
        )

    def _value(self, obj: Any, path: str) -> Any:
        moid = obj._moId
        connected = moid not in self.disconnected
        if (moid, path) in self.values:
            return self.values[moid, path]
        return {
            "name": f"name-{moid}",
            "config": self.switches.get(moid),
            "config.defaultPortConfig": self.portgroups.get(moid),
            "runtime.host": vim.HostSystem("host-1", self),
            "runtime.connectionState": "connected" if connected else "disconnected",
            "runtime.powerState": self.power,
            "runtime.bootTime": datetime(2026, 12, 1, tzinfo=timezone.utc),
            "runtime.inMaintenanceMode": False,
            "runtime.healthSystemRuntime": self._health(),
            "summary.config.template": False,
            "overallStatus": "green",
            "summary.config.product": vim.AboutInfo(version="8.0.3", build="1") if "host" in moid else None,
            "configManager.certificateManager": vim.host.CertificateManager(f"cert-{moid}", self),
            "certificateInfo": vim.host.CertificateManager.CertificateInfo(
                notAfter=CERTIFICATE_END, notBefore=CERTIFICATE_END - timedelta(days=1), status="good"),
            "configManager.dateTimeSystem": vim.host.DateTimeSystem(f"time-{moid}", self),
            "config.dateTimeInfo": vim.host.DateTimeInfo(
                timeZone=vim.host.DateTimeSystem.TimeZone(key="UTC", name="UTC", description="", gmtOffset=0),
                ntpConfig=vim.host.NtpConfig(server=["ntp.example"])),
        }.get(path)

    @staticmethod
    def _health() -> Any:
        state = vim.ElementDescription(key="green", label="Green", summary="")
        sensor = vim.host.NumericSensorInfo(
            name="Fan", healthState=state, currentReading=1, unitModifier=0, baseUnits="RPM", sensorType="fan",
            id="1")
        return vim.HealthSystemRuntime(
            systemHealthInfo=vim.host.SystemHealthInfo(numericSensorInfo=[sensor]))
