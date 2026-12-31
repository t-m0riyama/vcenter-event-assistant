"""vcsim の実際の SOAP 経路で、同期の本体（sync_inventory）から状態を読んで保存する（Issue #564）。

CI には vcsim が無いので、このファイルは CI では常に skip される（手元で vcsim と govc を入れたときだけ流れる）。
接続の守り（``connect_vcenter`` の SSRF の検査）はループバックを拒むので、ほかの vcsim のテストと同じく
``SmartConnect`` で直接つなぐ。接続の差し替えのほかは、読み取り・正規化・保存の本体のコードを通る。
vcsim の値は実機と同じとは限らないので、値が返ることと形を確かめる。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
from datetime import timedelta
from types import SimpleNamespace as Obj

import pytest
from pyVim.connect import SmartConnect
from sqlalchemy import select

from tests.fixtures.pnic_samples import SAMPLES
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.models import (
    InventoryConfigDiff,
    InventoryConfigState,
    InventoryEntityState,
    InventoryEntityStateChange,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services.entity_state_alert_source import read_host_conditions
from vcenter_event_assistant.services.entity_state_judgement import StateJudgement
from vcenter_event_assistant.settings_binding import require_settings

pytestmark = [
    pytest.mark.needs_loopback,
    pytest.mark.skipif(shutil.which("vcsim") is None, reason="vcsim is not installed"),
    pytest.mark.skipif(shutil.which("govc") is None, reason="govc is not installed"),
]


@pytest.fixture(autouse=True)
def _mock_vcenter_host_dns() -> None:
    """共通の DNS の差し替えは socket.getaddrinfo 全体を替えるので、vcsim への接続のために無効にする。"""


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    monkeypatch.setattr(inventory, "_reads", {})
    monkeypatch.setattr(inventory, "_reads_closed", False)


@pytest.fixture
def vcsim(request):
    proc = subprocess.Popen(
        [shutil.which("vcsim"), "-l", "127.0.0.1:0", *getattr(request, "param", ())],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={"TZ": "UTC", "PATH": "/usr/bin:/bin"},
    )
    try:
        match = None
        deadline = time.monotonic() + 15
        while match is None and time.monotonic() < deadline:
            line = proc.stdout.readline()
            match = re.search(r"GOVC_URL=(https://([^:]+):([^@]+)@127\.0\.0\.1:(\d+)/sdk)", line)
        assert match, "vcsim did not report its URL"
        yield Obj(url=match[1], user=match[2], pwd=match[3], port=int(match[4]))
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def govc(sim, *args):
    subprocess.run(
        [shutil.which("govc"), *args],
        check=True,
        capture_output=True,
        timeout=30,
        env={**os.environ, "GOVC_URL": sim.url, "GOVC_INSECURE": "1"},
    )


async def stored():
    async with session_scope() as session:
        rows = (await session.scalars(select(InventoryEntityState))).all()
        changes = (
            await session.scalars(select(InventoryEntityStateChange).order_by(InventoryEntityStateChange.id))
        ).all()
        status = (await session.scalars(select(InventorySyncState))).one()
        # センサーの要素（Issue #561）は要素ごとの行なので、ここでは要素の無いキーだけを返す。
        return {(row.entity_name, row.key): row for row in rows if row.element == ""}, changes, status


async def _check_vcenter_rows(host_names):
    """vCenter 単位の行（Issue #565 の 2 つ目）。vcsim の割り当てはすべて評価版で、期限の項目は無い。"""
    async with session_scope() as session:
        rows = (
            await session.scalars(
                select(InventoryEntityState).where(InventoryEntityState.moid == "ServiceInstance")
            )
        ).all()
    assert rows and all(row.entity_type == "ServiceInstance" and row.entity_name == "vcsim" for row in rows)
    by_key = {}
    for row in rows:
        by_key.setdefault(row.key, []).append(row)
    licenses = by_key["vcenter.license"]
    targets = sorted(row.value["target"] for row in licenses)
    # entityId は vCenter が instanceUuid、ホストが moid、vSAN のクラスタがクラスタの moid。
    assert targets == sorted(["vcenter", "cluster", *["host"] * len(host_names)])
    for row in licenses:
        assert row.value["evaluation"] is True and row.value["edition_key"] == "eval"
        assert row.value["expiration"] == "none" and row.value["expires_at"] is None
        assert "licenseKey" not in row.value and "license_key" not in row.value
    (summary,) = by_key["vcenter.licenses"]
    assert summary.value["assignments"] == len(licenses)
    assert summary.value["dated"] == 0 and summary.value["unassigned"] == 0
    # vCenter の TLS の証明書は、溜めた接続のソケットから読める（検証を無効にした接続でも DER は返る）。
    (certificate,) = by_key["vcenter.certificate"]
    assert certificate.value["source"] == "tls_peer" and certificate.value["not_after"].endswith("Z")


def raw_license_keys(sim):
    """vcsim が実際に返すライセンスキー（生の QueryAssignedLicenses と LicenseManager.licenses）。"""
    si = SmartConnect(
        host="127.0.0.1", port=sim.port, user=sim.user, pwd=sim.pwd,
        sslContext=ssl._create_unverified_context(),
    )
    manager = si.content.licenseManager
    assigned = manager.licenseAssignmentManager.QueryAssignedLicenses()
    keys = {item.assignedLicense.licenseKey for item in assigned if item.assignedLicense.licenseKey}
    keys |= {item.licenseKey for item in manager.licenses if item.licenseKey}
    return keys


async def _check_no_license_keys(keys):
    """保存した値・要素・変化の行のどこにも、生のライセンスキーが無い（レビュー D）。"""
    # 陽性の対照: 生の結果にキーがあること（無ければ下の確かめは空振りになる）。
    assert keys, "vcsim がライセンスキーを返していない"
    async with session_scope() as session:
        rows = (await session.scalars(select(InventoryEntityState))).all()
        changes = (await session.scalars(select(InventoryEntityStateChange))).all()
    texts = [
        *(f"{row.element}\n{json.dumps(row.value, ensure_ascii=False)}\n{row.value_hash}" for row in rows),
        *(f"{c.element}\n{c.old_value}\n{c.new_value}" for c in changes),
    ]
    assert texts
    for key in keys:
        # キーの区切りを外した形でも探す（区切りの無い形で残していないか）。
        compact = key.replace("-", "")
        for text in texts:
            assert key not in text and compact not in text.replace("-", "")


async def test_vcsim_sync_records_current_states_and_power_off_change(vcsim, monkeypatch):
    def connect(**kwargs):
        return SmartConnect(
            host="127.0.0.1",
            port=vcsim.port,
            user=vcsim.user,
            pwd=vcsim.pwd,
            sslContext=ssl._create_unverified_context(),
        )

    monkeypatch.setattr(inventory, "connect_vcenter", connect)
    async with session_scope() as session:
        session.add(VCenter(name="vcsim", host="vc.example", username="u", password="p"))
    settings = require_settings().model_copy(update={"inventory_sync_timeout_seconds": 60})

    await inventory.sync_inventory(settings)
    rows, changes, status = await stored()
    assert status.last_error is None and status.state_last_error is None, (
        status.last_error,
        status.state_last_error,
    )
    assert status.state_last_success_at is not None and status.state_object_count > 0
    assert not changes
    # ホストの時刻（Issue #565）: vcsim は dateTimeSystem の moid をすべてのホストで同じにし、
    # QueryDateTime は ManagedObjectNotFound になる。時刻は持ち越し（初回なので行は無い）、警告に残す。
    # 続けて 3 台失敗したら打ち切るので、残りのホストは問い合わせない。状態の観測は成功のまま。
    assert "ホストの時刻を読めなかったホストが 3 台あり（ManagedObjectNotFound）" in status.state_last_warning
    vm_names = {name for name, key in rows if key == "vm.power"}
    host_names = {name for name, key in rows if key == "host.connection"}
    assert "DC0_H0_VM0" in vm_names and host_names
    for name in vm_names:
        assert {key for n, key in rows if n == name} == {"vm.power", "vm.tools", "vm.heartbeat", "vm.snapshots"}
        # 値の形はどの VM でも同じキーを持つ（reason は常にある）。
        assert set(rows[name, "vm.heartbeat"].value) == {"status", "reason"}
        assert set(rows[name, "vm.tools"].value) == {"running", "version", "reason"}
    for name in host_names:
        assert {key for n, key in rows if n == name} == {
            "host.boot", "host.maintenance", "host.connection", "host.overall_status", "host.sensors",
            "host.ntp", "host.certificate",
        }
        # ホストの証明書（Issue #565 の 2 つ目）: vcsim はホストごとに別の CertificateManager を返し、
        # certificateInfo の status は unknown。subject と issuer は保存しない。
        certificate = rows[name, "host.certificate"].value
        assert set(certificate) == {"not_after", "status"}
        assert certificate["status"] == "unknown"
        assert certificate["not_after"].endswith("Z")
        # vcsim は config.dateTimeInfo を返さない（サーバーは不明）。ntpd のサービスは止まっている。
        assert rows[name, "host.ntp"].value == {
            "protocol": None, "servers": None, "server_count": None,
            "running": False, "policy": "off", "ptp_running": None,
        }
        assert rows[name, "host.boot"].value["boot_time"].endswith("Z")
        # overallStatus とセンサーの要約の形（Issue #561）。vcsim の値は実機と同じとは限らない。
        assert set(rows[name, "host.overall_status"].value) == {"status"}
        assert set(rows[name, "host.sensors"].value) == {
            "available", "runtime", "numeric_sensors", "hardware_elements", "dropped", "non_hardware_sensors"
        }
    datastores = {name for name, key in rows if key == "datastore.overall_status"}
    assert datastores
    for name in datastores:
        assert rows[name, "datastore.overall_status"].value["status"] in {"green", "yellow", "red", "gray"}
    # vcsim はホストごとに数値のセンサー（ID 無し）とハードウェアの状態を返す。センサーの種類は
    # system・Processors・Software Components で、どれも pyVmomi の列挙値に無い。ハードウェアで
    # ないと分かっている Software Components だけを外して件数（non_hardware_sensors）を残し、
    # system・Processors は要素として記録する。ハードウェアの状態も要素になる。
    async with session_scope() as session:
        elements = (
            await session.scalars(
                select(InventoryEntityState).where(
                    InventoryEntityState.key.in_(["host.sensor", "host.hardware_status"])
                )
            )
        ).all()
    sensors = [row for row in elements if row.key == "host.sensor"]
    assert {row.value["type"] for row in sensors} == {"system", "Processors"}
    for row in sensors:
        assert row.element.startswith(f"{row.value['type']}/") and not row.truncated
    hardware = [row for row in elements if row.key == "host.hardware_status"]
    assert hardware
    for row in hardware:
        assert set(row.value) == {"category", "name", "status"}
        assert row.element.startswith(f"{row.value['category']}/")
        assert not row.truncated
    for name in host_names:
        summary = rows[name, "host.sensors"].value
        assert summary["available"] is True and summary["numeric_sensors"] > 0
        recorded = sum(1 for row in sensors if row.entity_name == name)
        assert summary["non_hardware_sensors"] > 0
        assert recorded + summary["non_hardware_sensors"] == summary["numeric_sensors"]
    # センサーのアラートの判定（Issue #576 の PR C4）: vcsim の値はどれも緑なので、黄も含めても非該当になる。
    async with session_scope() as session:
        found = await read_host_conditions(
            session, settings.model_copy(update={"scheduler_enabled": True}), ["sensor"], now=utcnow(),
            sync_max_age=timedelta(minutes=30), mount_max_age=timedelta(minutes=30), expiry_days=30, sensor_level="yellow",
        )
    assert {(seen.entity_name, seen.judgement) for seen in found.units.values()} == {
        (name, StateJudgement.NOT_MET) for name in host_names
    }
    assert rows["DC0_H0_VM0", "vm.power"].value == {"power_state": "poweredOn"}
    assert rows["DC0_H0_VM1", "vm.snapshots"].value == {"count": 0, "oldest_created_at": None}
    await _check_vcenter_rows(host_names)
    keys = raw_license_keys(vcsim)
    await _check_no_license_keys(keys)

    govc(vcsim, "vm.power", "-off", "-force", "DC0_H0_VM0")
    govc(vcsim, "snapshot.create", "-vm", "DC0_H0_VM1", "vea-test")
    await inventory.sync_inventory(settings)
    rows, changes, status = await stored()
    assert status.state_last_error is None
    by_key = {(change.entity_name, change.key): change for change in changes}
    power = by_key["DC0_H0_VM0", "vm.power"]
    assert json.loads(power.old_value) == {"power_state": "poweredOn"}
    assert json.loads(power.new_value) == {"power_state": "poweredOff"}
    assert rows["DC0_H0_VM0", "vm.heartbeat"].value == {"status": None, "reason": "powered_off"}
    tools = rows["DC0_H0_VM0", "vm.tools"].value
    assert set(tools) == {"running", "version", "reason"}
    assert tools["running"] is None and tools["reason"] == "powered_off"
    snapshots = rows["DC0_H0_VM1", "vm.snapshots"].value
    assert snapshots["count"] == 1 and snapshots["oldest_created_at"].endswith("Z")
    assert ("DC0_H0_VM1", "vm.snapshots") in by_key
    # センサーとハードウェアの状態は、2 回目の同期で変化を作らない（並べ方と ID が安定している）。
    assert not [c for c in changes if c.key in ("host.sensor", "host.hardware_status")]
    # NTP の設定も変わらないので変化を作らない。時刻は 2 回目も読めない。
    assert not [c for c in changes if c.key in ("host.time", "host.ntp")]
    assert not [key for key in rows if key[1] == "host.time"]
    # 変化の行ができた後も、キーはどこにも無い。
    await _check_no_license_keys(keys)


async def test_tail_read_keeps_the_session_after_the_socket_timeout_changes(vcsim, monkeypatch):
    """最後の読み取り（TailRead。Issue #567 の PR C1a）が接続を開き直しても、同じログインのまま読める。"""
    seen = []
    connections = []

    def connect(**_):
        si = SmartConnect(
            host="127.0.0.1", port=vcsim.port, user=vcsim.user, pwd=vcsim.pwd,
            sslContext=ssl._create_unverified_context(), httpConnectionTimeout=600,
        )
        connections.append(si)
        return si

    def read(content, observation, hosts, deadline):
        stub = content.propertyCollector._stub
        # currentSession は、ログインが続いていなければ None になる。
        seen.append((deadline, len(stub.pool), len(hosts)))
        session = content.sessionManager.currentSession
        (conn, _), = stub.pool
        seen.append((session.userName, conn.sock.gettimeout()))
        return []

    async def persist(session, vcenter_id, observation, result):
        pass

    tail = inventory.TailRead(TimeoutError, LookupError, read, lambda observation: [], persist)

    async def prepare(settings, vcenter_id):
        return tail

    monkeypatch.setattr(inventory, "_TAIL_SOURCES", {"state_pnic": prepare})
    monkeypatch.setattr(inventory, "connect_vcenter", connect)
    async with session_scope() as session:
        session.add(VCenter(name="vcsim", host="vc.example", port=443, username="u", password="p"))
    await inventory.sync_inventory(require_settings())
    _, _, status = await stored()
    assert status.state_pnic_last_error is None and status.state_last_error is None
    (_, pooled, hosts), (user, socket_timeout) = seen
    assert pooled == 0 and hosts > 0 and user == vcsim.user
    # 開き直した接続の時間切れは、締め切り（0.1T の 30 秒）までの残り。元の設定は変えない。
    assert 0 < socket_timeout <= 30
    assert connections[0]._stub.schemeArgs["timeout"] == 600


async def test_physical_nic_links_are_recorded_through_the_sync(vcsim, monkeypatch):
    """物理 NIC のリンク（Issue #567 の PR C1b）。設定だけを有効にし、本体の読み取りを通す。"""
    peers = []

    def connect(**_):
        si = SmartConnect(host="127.0.0.1", port=vcsim.port, user=vcsim.user, pwd=vcsim.pwd,
                          sslContext=ssl._create_unverified_context(), httpConnectionTimeout=600)
        opened = socket.create_connection
        monkeypatch.setattr(socket, "create_connection", lambda address, *args, **kwargs: (
            peers.append(address), opened(address, *args, **kwargs))[1])
        return si

    monkeypatch.setattr(inventory, "connect_vcenter", connect)
    async with session_scope() as session:
        session.add(VCenter(name="vcsim", host="vc.example", port=443, username="u", password="p"))
    settings = require_settings().model_copy(update={"inventory_state_pnic_enabled": True})
    for _ in range(2):
        await inventory.sync_inventory(settings)
    async with session_scope() as session:
        rows = (await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.key == "host.pnic"))).all()
        hosts = set(await session.scalars(
            select(InventoryEntityState.moid).where(InventoryEntityState.key == "host.connection")))
    _, changes, status = await stored()
    assert status.state_pnic_last_error is None and status.state_pnic_last_warning is None
    assert hosts and {row.moid for row in rows} == hosts and len(rows) == status.state_pnic_object_count
    (sample,) = [sample for sample in SAMPLES if sample.origin == "vcsim"]
    for host in hosts:
        assert {row.element: row.value for row in rows if row.moid == host} == sample.expected
    assert not [change for change in changes if change.key == "host.pnic"]
    # 接続を開き直しても、宛先は 127.0.0.1 の vcsim だけである。
    assert set(peers) == {("127.0.0.1", vcsim.port)}


@pytest.mark.parametrize(("vcsim", "added"), [
    pytest.param((), ["CreateContainerView", "RetrievePropertiesEx", "Destroy"], id="one-switch"),
    pytest.param(("-pg", "0"), [], id="without-dvs"),
], indirect=["vcsim"])
async def test_dvs_config_is_recorded_through_the_sync(vcsim, monkeypatch, added):
    """分散スイッチの構成（Issue #567 の PR D1b）。vcsim は DVS の既定の値を返さないので、DVS は必ず持ち越しになる。"""
    calls = []

    def connect(**_):
        si = SmartConnect(host="127.0.0.1", port=vcsim.port, user=vcsim.user, pwd=vcsim.pwd,
                          sslContext=ssl._create_unverified_context(), httpConnectionTimeout=600)
        invoke = si._stub.InvokeMethod
        monkeypatch.setattr(si._stub, "InvokeMethod", lambda mo, info, args, outer=None: (
            calls.append(info.name), invoke(mo, info, args, outer))[1])
        return si

    monkeypatch.setattr(inventory, "connect_vcenter", connect)
    async with session_scope() as session:
        session.add(VCenter(name="vcsim", host="vc.example", port=443, username="u", password="p"))
    seen = []
    for enabled in (False, False, True):
        calls.clear()
        await inventory.sync_inventory(require_settings().model_copy(update={"inventory_config_dvs_enabled": enabled}))
        # 時刻の問い合わせの回数は、往復の速さで変わる。
        seen.append([name for name in calls if name not in {"CurrentTime", "QueryDateTime"}])
    # 1 回目は VM の詳細も読むので、比べるのは 2 回目から。RetrieveContent と Logout は切断のときの要求。
    _, disabled, enabled = seen
    assert enabled == [*disabled[:-2], *added, *disabled[-2:]]
    async with session_scope() as session:
        rows = (await session.scalars(
            select(InventoryConfigState).where(InventoryConfigState.category.like("dvs%")))).all()
        assert (await session.scalars(select(InventoryConfigDiff))).all() == []
    _, _, status = await stored()
    assert status.config_dvs_last_error is None and status.config_last_error is None
    assert [row.category for row in rows] == ["dvs_portgroup"] * (2 if added else 0)
    if added:
        assert {row.value["vlan"] for row in rows} == {"0", "trunk 0-4094"}
        assert status.config_dvs_last_warning.startswith("値を読めなかった対象が 1 件ありました（うち知らない型が 0 件）。")
    else:
        assert status.config_dvs_last_success_at is None
