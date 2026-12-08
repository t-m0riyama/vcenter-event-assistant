"""ホストの時刻の差と NTP の設定の読み取りと正規化を試験する（Issue #565 の 1 つ目の PR）。

規則の正本は ``docs/plans/2026-12-08-entity-state.md`` の 3.8 である。NTP の設定は本物の型で組み立て、
SOAP に直列化してから読み戻したもので正規化する（PR #399 の注意）。時刻の呼び出し（vCenter の
``CurrentTime`` とホストの ``QueryDateTime``）は、差し替えられる関数にして偽の時計で試す。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import SoapAdapter, vim, vmodl

from vcenter_event_assistant.collectors import entity_state as reader
from vcenter_event_assistant.collectors.entity_state import (
    HOST_EXTRA_KEYS,
    HOST_SENSOR_KEYS,
    HOST_TIME_KEYS,
    HOST_TIME_PATHS,
    MAX_NTP_SERVERS,
    HostTimeRead,
    apply_host_read,
    connected_hosts,
    measure_skew,
    normalize_entity_states,
    normalize_ntp,
)
from vcenter_event_assistant.collectors.inventory_config import PropertyRow
from vcenter_event_assistant.services import inventory
from vcenter_event_assistant.services.entity_state import (
    ENTITY_STATE_RULES,
    _fit,
)

NOW = datetime(2026, 12, 8, 3, 0, tzinfo=timezone.utc)
DTI = "config.dateTimeInfo"
SERVICE = "config.service"
DTS = "configManager.dateTimeSystem"


def date_time_info(servers=("ntp1.example.com",), *, protocol=None, ntp=True, roundtrip=True):
    value = vim.host.DateTimeInfo(
        timeZone=vim.host.DateTimeSystem.TimeZone(key="UTC", name="UTC", description="UTC", gmtOffset=0),
        systemClockProtocol=protocol,
        ntpConfig=vim.host.NtpConfig(server=list(servers)) if ntp else None,
    )
    if not roundtrip:
        # 制御文字（NUL など）は XML に入らないので、直列化を経ずに渡す（実機の応答では起こりにくい防御）。
        return value
    xml = SoapAdapter.Serialize(value, version="vim.version.v8_0_3_0")
    return SoapAdapter.Deserialize(xml, vim.host.DateTimeInfo)


def services(*, ntpd=True, policy="on", ptpd=None):
    items = [
        vim.host.Service(key="DCUI", label="Direct Console UI", required=False, uninstallable=False,
                         running=True, policy="on"),
    ]
    if ntpd is not None:
        items.append(vim.host.Service(key="ntpd", label="NTP Daemon", required=False, uninstallable=False,
                                      running=ntpd, policy=policy))
    if ptpd is not None:
        items.append(vim.host.Service(key="ptpd", label="PTP Daemon", required=False, uninstallable=False,
                                      running=ptpd, policy="on"))
    value = vim.host.ServiceInfo(service=items)
    xml = SoapAdapter.Serialize(value, version="vim.version.v8_0_3_0")
    return SoapAdapter.Deserialize(xml, vim.host.ServiceInfo)


def time_row(moid="host-1", *, info=None, service=None, dts="dateTimeSystem-1", missing=(), absent=()):
    props = {
        DTS: vim.host.DateTimeSystem(dts) if dts else None,
        DTI: info if info is not None else date_time_info(),
        SERVICE: service if service is not None else services(),
    }
    props = {k: v for k, v in props.items() if k not in missing and k not in absent and v is not None}
    return PropertyRow(vim.HostSystem(moid), props, set(missing))


# --- キーと規則 -----------------------------------------------------------------


def test_time_keys_are_extra_keys_and_rules_keep_only_exceeds_changes():
    assert HOST_TIME_KEYS == ("host.time", "host.ntp")
    assert HOST_EXTRA_KEYS[: len(HOST_TIME_KEYS) + len(HOST_SENSOR_KEYS)] == (*HOST_TIME_KEYS, *HOST_SENSOR_KEYS)
    # pathSet は list（タプルにしない）で作る。
    assert HOST_TIME_PATHS == ("configManager.dateTimeSystem", "config.dateTimeInfo", "config.service")
    time_rule = ENTITY_STATE_RULES["host.time"]
    assert time_rule.entity_types == frozenset({"HostSystem"}) and not time_rule.elements
    assert time_rule.history and time_rule.hash_fields == ("exceeds",) and time_rule.refresh_value
    ntp_rule = ENTITY_STATE_RULES["host.ntp"]
    assert ntp_rule.entity_types == frozenset({"HostSystem"}) and not ntp_rule.elements
    assert ntp_rule.history and ntp_rule.hash_fields is None


def test_connected_host_carries_time_keys_until_the_extra_read():
    row = PropertyRow(
        vim.HostSystem("host-1"),
        {
            "name": "esx",
            "runtime.connectionState": "connected",
            "runtime.bootTime": NOW,
            "runtime.inMaintenanceMode": False,
            "overallStatus": "green",
        },
        set(),
    )
    observation = normalize_entity_states([row], instance_uuid="i", started_at=NOW, observed_at=NOW)
    assert set(HOST_TIME_KEYS) <= observation.entities["host-1"].carry_over
    assert connected_hosts(observation, HOST_TIME_KEYS) == ["host-1"]


# --- NTP の正規化 ---------------------------------------------------------------


def test_ntp_servers_service_and_protocol_are_normalized():
    value = normalize_ntp(time_row(info=date_time_info(("ntp1.example.com", "10.0.0.1"), protocol="ntp")))
    assert value == {
        "protocol": "ntp",
        "servers": ["ntp1.example.com", "10.0.0.1"],
        "server_count": 2,
        "running": True,
        "policy": "on",
        "ptp_running": None,
    }


def test_ntp_without_servers_is_an_empty_list_not_unknown():
    assert normalize_ntp(time_row(info=date_time_info(())))["servers"] == []
    assert normalize_ntp(time_row(info=date_time_info(ntp=False)))["server_count"] == 0


def test_absent_date_time_info_is_unknown_and_missing_set_carries():
    # vcsim は config.dateTimeInfo を返さない（propSet に無い）。サーバーが無いとはみなさない。
    value = normalize_ntp(time_row(absent=(DTI,)))
    assert value["servers"] is None and value["server_count"] is None and value["protocol"] is None
    assert value["running"] is True
    # 権限などで読めなかった（missingSet）ときは持ち越す。
    assert normalize_ntp(time_row(missing=(DTI,))) is None
    assert normalize_ntp(time_row(missing=(SERVICE,))) is None


def test_service_absent_or_without_ntpd_is_unknown():
    assert normalize_ntp(time_row(absent=(SERVICE,)))["running"] is None
    value = normalize_ntp(time_row(service=services(ntpd=None)))
    assert value["running"] is None and value["policy"] is None


def test_ptp_is_recorded_so_that_an_empty_ntp_list_is_not_mistaken():
    value = normalize_ntp(
        time_row(info=date_time_info((), protocol="ptp"), service=services(ntpd=False, policy="off", ptpd=True))
    )
    assert value["protocol"] == "ptp" and value["ptp_running"] is True and value["servers"] == []


def test_server_names_are_cleaned_capped_and_counted():
    names = [f"ntp{i}\x00.example.com" for i in range(MAX_NTP_SERVERS + 3)] + ["", "x" * 500]
    value = normalize_ntp(time_row(info=date_time_info(names, roundtrip=False)))
    assert value["server_count"] == MAX_NTP_SERVERS + 4  # 空の名前は数えない
    assert len(value["servers"]) == MAX_NTP_SERVERS
    assert all("\x00" not in name and len(name) <= 200 for name in value["servers"])


def test_large_ntp_value_is_summarized_with_the_attention_fields_kept():
    names = ["n" * 200 + str(i) for i in range(MAX_NTP_SERVERS)]
    value = normalize_ntp(time_row(info=date_time_info(names)))
    rule = ENTITY_STATE_RULES["host.ntp"]
    stored, truncated = _fit(rule, value, rule.digest(value))
    assert truncated
    assert stored == {
        "truncated": True,
        "protocol": None,
        "servers": None,
        "server_count": MAX_NTP_SERVERS,
        "running": True,
        "policy": "on",
        "ptp_running": None,
    }


# --- 時刻の差 -----------------------------------------------------------------


def reference(at=NOW, mid=100.0, half=0.01):
    return reader.ClockReference(at=at, mid=mid, half=half)


def test_skew_is_measured_against_the_vcenter_clock_carried_forward_by_the_local_clock():
    # 基準は単調時計の 100.0 で NOW。ホストの呼び出しは 110.0〜110.2 で、その中点 110.1 の
    # vCenter の時刻は NOW + 10.1 秒。ホストが 12.6 秒進んでいるなら差は +2.5 秒。
    host_now = NOW + timedelta(seconds=10.1 + 2.5)
    value = measure_skew(host_now, reference(), 110.0, 110.2, threshold=30)
    assert value == {
        "skew_seconds": 2.5,
        "round_trip_seconds": 0.2,
        "uncertainty_seconds": 0.11,
        "exceeds": False,
        "threshold_seconds": 30,
    }


def test_negative_skew_and_exceeding():
    host_now = NOW + timedelta(seconds=10.1 - 45.678)
    value = measure_skew(host_now, reference(), 110.0, 110.2, threshold=30)
    assert value["skew_seconds"] == -45.68 and value["exceeds"] is True


def test_host_time_without_timezone_is_read_as_utc():
    host_now = (NOW + timedelta(seconds=10.1)).replace(tzinfo=None)
    assert measure_skew(host_now, reference(), 110.0, 110.2, threshold=30)["skew_seconds"] == 0.0


def test_host_time_in_another_timezone_is_converted():
    jst = timezone(timedelta(hours=9))
    host_now = (NOW + timedelta(seconds=10.1)).astimezone(jst)
    assert measure_skew(host_now, reference(), 110.0, 110.2, threshold=30)["skew_seconds"] == 0.0


def test_a_long_round_trip_is_recorded_when_the_skew_is_far_from_the_threshold():
    # 往復 16 秒（不確かさ 8 秒）でも、差がしきい値から不確かさより遠ければ記録する。中点 118.0 の
    # vCenter の時刻は NOW + 18 秒。
    far = measure_skew(NOW + timedelta(seconds=18 + 300), reference(half=0.0), 110.0, 126.0, threshold=30)
    assert far is not None and far["exceeds"] is True and far["skew_seconds"] == 300.0
    assert far["uncertainty_seconds"] == 8.0
    # 差 25 秒はしきい値（30 秒）から 5 秒しか離れておらず、不確かさ（8 秒）の内なので持ち越す。
    near = measure_skew(NOW + timedelta(seconds=18 + 25), reference(half=0.0), 110.0, 126.0, threshold=30)
    assert near is None


def test_a_small_threshold_still_records_skews_far_from_it():
    # しきい値 1 秒・往復 0.6 秒（不確かさ 0.3 秒）でも、差 0 秒はしきい値から遠いので記録する。
    value = measure_skew(NOW + timedelta(seconds=10.0), reference(half=0.15), 109.85, 110.15, threshold=1)
    assert value is not None and value["exceeds"] is False


def test_negative_zero_is_not_recorded():
    # -0.004 秒は丸めると 0.0（-0.0 にしない）。JSON にも "-0.0" を出さない。
    value = measure_skew(NOW + timedelta(seconds=10.1 - 0.004), reference(half=0.0), 110.1, 110.1, threshold=30)
    for field in ("skew_seconds", "round_trip_seconds", "uncertainty_seconds"):
        assert str(value[field]) == "0.0", field
        assert math.copysign(1.0, value[field]) == 1.0, field


def test_a_skew_that_rounds_to_the_threshold_is_not_decided():
    # 不確かさが小さくても、丸めるとしきい値と同じ値になる差（30.004 秒）は超えたかを決めない
    # （表示の 30.0 と exceeds の真が食い違わないように、帯の幅は 0.005 秒以上）。
    host_now = NOW + timedelta(seconds=10.0 + 30.004)
    assert measure_skew(host_now, reference(half=0.001), 110.0, 110.0, threshold=30) is None
    host_now = NOW + timedelta(seconds=10.0 + 30.006)
    assert measure_skew(host_now, reference(half=0.001), 110.0, 110.0, threshold=30)["exceeds"] is True


def test_a_skew_too_close_to_the_threshold_is_not_decided():
    # 不確かさ（0.11 秒）の幅でしきい値をまたぐ差は、超えたかを決めずに持ち越す。
    for skew, expected in ((29.8, False), (29.95, None), (30.05, None), (30.2, True)):
        host_now = NOW + timedelta(seconds=10.1 + skew)
        value = measure_skew(host_now, reference(), 110.0, 110.2, threshold=30)
        assert (value["exceeds"] if value else None) is expected, skew


# --- 読み取り（2 つの段） ---------------------------------------------------------


def raw(ref, props, missing=()):
    return Obj(
        obj=ref,
        propSet=[Obj(name=name, val=val) for name, val in props.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def page(*rows, token=None):
    return Obj(token=token, objects=rows)


def time_page(*moids):
    return page(*(
        raw(vim.HostSystem(moid), {DTS: vim.host.DateTimeSystem(f"dts-{moid}"), DTI: date_time_info(),
                                    SERVICE: services()})
        for moid in moids
    ))


def pc_content(pages):
    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = list(pages)
    content = Obj(propertyCollector=collector, about=Obj(instanceUuid="instance"))
    return content, collector


class Clocks:
    """偽の単調時計・vCenter の時計・ホストの時計。ホストの呼び出しは ``call_seconds`` かかる。"""

    def __init__(self, monkeypatch, *, skews=None, errors=None, call_seconds=0.05, start=100.0):
        self.now = start
        self.skews = skews or {}
        self.errors = errors or {}
        self.call_seconds = call_seconds
        self.host_calls: list[str] = []
        self.server_calls = 0
        monkeypatch.setattr(reader, "monotonic", lambda: self.now)

    def vcenter_at(self):
        return NOW + timedelta(seconds=self.now - 100.0)

    def server_clock(self, content):
        self.server_calls += 1
        return self.vcenter_at()

    def host_clock(self, content, dts_moid):
        moid = dts_moid.removeprefix("dts-")
        self.host_calls.append(moid)
        self.now += self.call_seconds / 2
        at = self.vcenter_at() + timedelta(seconds=self.skews.get(moid, 0.0))
        self.now += self.call_seconds / 2
        error = self.errors.get(moid)
        if error is not None:
            raise error
        return at

    def read(self, **kwargs):
        return HostTimeRead(
            server_clock=self.server_clock, host_clock=self.host_clock, threshold_seconds=30, **kwargs
        )


def test_time_read_requests_the_paths_by_page_and_calls_each_host(monkeypatch, serialize_retrieve_call):
    clocks = Clocks(monkeypatch, skews={"host-2": 42.0})
    content, collector = pc_content([time_page("host-1", "host-2")])
    outcome = clocks.read().read(content, ["host-1", "host-2"], deadline=float("inf"))
    xml = serialize_retrieve_call(collector)
    for path in HOST_TIME_PATHS:
        assert f"<pathSet>{path}</pathSet>".encode() in xml
    (call,) = collector.RetrievePropertiesEx.call_args_list
    (spec,) = call.kwargs["specSet"]
    assert all(isinstance(p.pathSet, list) for p in spec.propSet)
    assert clocks.host_calls == ["host-1", "host-2"]
    assert outcome.warnings == () and outcome.failed == () and outcome.hosts == 2
    first, second = outcome.patches["host-1"], outcome.patches["host-2"]
    assert first.keys == {"host.time", "host.ntp"}
    assert first.values["host.time", ""]["skew_seconds"] == 0.0
    assert first.values["host.time", ""]["exceeds"] is False
    assert second.values["host.time", ""]["skew_seconds"] == 42.0
    assert second.values["host.time", ""]["exceeds"] is True
    assert first.values["host.ntp", ""]["servers"] == ["ntp1.example.com"]


def test_vcenter_clock_is_read_again_for_every_page_of_hosts(monkeypatch):
    clocks = Clocks(monkeypatch)
    hosts = [f"host-{i:02d}" for i in range(reader.SENSOR_PAGE_SIZE + 1)]
    content, _ = pc_content([time_page(*hosts[:20]), time_page(*hosts[20:])])
    clocks.read().read(content, hosts, deadline=float("inf"))
    assert clocks.server_calls == 2 and len(clocks.host_calls) == 21


def test_hosts_are_read_from_the_oldest_time_read_and_failed_hosts_last(monkeypatch):
    clocks = Clocks(monkeypatch)
    last = {"host-a": NOW, "host-b": NOW - timedelta(hours=1)}
    content, _ = pc_content([time_page("host-new", "host-b", "host-a"), time_page("host-bad")])
    clocks.read(last_read=last, suspect=frozenset({"host-bad"})).read(
        content, ["host-a", "host-b", "host-bad", "host-new"], deadline=float("inf")
    )
    assert clocks.host_calls == ["host-new", "host-b", "host-a", "host-bad"]


def test_a_host_failure_does_not_stop_the_others_and_is_read_last_next_time(monkeypatch):
    clocks = Clocks(monkeypatch, errors={"host-1": vim.fault.NoPermission()})
    content, _ = pc_content([time_page("host-1", "host-2")])
    outcome = clocks.read().read(content, ["host-1", "host-2"], deadline=float("inf"))
    assert clocks.host_calls == ["host-1", "host-2"]
    assert outcome.failed == ("host-1",)
    # NTP は読めたので値にし、時刻だけを持ち越す。
    assert outcome.patches["host-1"].keys == {"host.ntp"}
    assert outcome.patches["host-2"].keys == {"host.time", "host.ntp"}
    assert outcome.warnings == (
        "ホストの時刻を読めなかったホストが 1 台あり（NoPermission）、前回の値を引き継ぎました"
        "（次の回は後に回します）。",
    )


def test_consecutive_failures_stop_the_time_calls(monkeypatch):
    hosts = [f"host-{i}" for i in range(5)]
    error = vmodl.fault.ManagedObjectNotFound()
    clocks = Clocks(monkeypatch, errors=dict.fromkeys(hosts, error))
    content, _ = pc_content([time_page(*hosts)])
    outcome = clocks.read().read(content, hosts, deadline=float("inf"))
    assert clocks.host_calls == hosts[:3]
    assert outcome.failed == tuple(hosts[:3])
    assert all(patch.keys == {"host.ntp"} for patch in outcome.patches.values())
    assert outcome.warnings == (
        "ホストの時刻を読めませんでした（ManagedObjectNotFound）。2 台のホストは前回の値を引き継ぎました。",
        "ホストの時刻を読めなかったホストが 3 台あり（ManagedObjectNotFound）、前回の値を引き継ぎました"
        "（次の回は後に回します）。",
    )


def test_the_time_calls_stop_at_the_limit_and_keep_what_was_read(monkeypatch):
    clocks = Clocks(monkeypatch, call_seconds=4.0)
    hosts = ["host-1", "host-2", "host-3"]
    content, _ = pc_content([time_page(*hosts)])
    outcome = clocks.read().read(content, hosts, deadline=105.0)
    assert clocks.host_calls == ["host-1", "host-2"]
    assert {moid for moid, patch in outcome.patches.items() if "host.time" in patch.keys} == {"host-1", "host-2"}
    assert outcome.patches["host-3"].keys == {"host.ntp"}
    assert outcome.warnings == (
        "ホストの時刻の読み取りが上限の時間を超えたため、1 台のホストは前回の値を引き継ぎました"
        "（次の回はこれらのホストから読みます）。",
    )


def test_a_slow_host_is_read_later_next_time(monkeypatch):
    clocks = Clocks(monkeypatch, call_seconds=reader.SLOW_HOST_SECONDS + 1)
    content, _ = pc_content([time_page("host-1")])
    outcome = clocks.read().read(content, ["host-1"], deadline=float("inf"))
    assert outcome.deferred == ("host-1",) and outcome.failed == ()


def test_untrusted_skews_are_carried_with_a_warning(monkeypatch):
    # 往復 20 秒（不確かさ 10 秒）で差 25 秒は、しきい値 30 秒をまたぐかを決められない。
    clocks = Clocks(monkeypatch, call_seconds=20.0, skews={"host-1": 25.0})
    content, _ = pc_content([time_page("host-1")])
    outcome = clocks.read().read(content, ["host-1"], deadline=float("inf"))
    assert outcome.patches["host-1"].keys == {"host.ntp"}
    assert outcome.warnings == (
        "時刻の差がしきい値に近く、往復の時間による誤差の内にあるため、しきい値を超えたかを"
        "決められなかったホストが 1 台あり、前回の値を引き継ぎました。",
    )


def test_vcenter_clock_failure_carries_every_time(monkeypatch):
    clocks = Clocks(monkeypatch)

    def broken(content):
        raise vim.fault.NoPermission()

    content, _ = pc_content([time_page("host-1", "host-2")])
    read = HostTimeRead(server_clock=broken, host_clock=clocks.host_clock, threshold_seconds=30)
    outcome = read.read(content, ["host-1", "host-2"], deadline=float("inf"))
    assert clocks.host_calls == []
    assert all(patch.keys == {"host.ntp"} for patch in outcome.patches.values())
    assert outcome.warnings == (
        "vCenter の時刻を読めなかったため（NoPermission）、2 台のホストの時刻の差は前回の値を引き継ぎました。",
    )


def test_missing_date_time_system_and_missing_set(monkeypatch):
    clocks = Clocks(monkeypatch)
    content, _ = pc_content([
        page(
            raw(vim.HostSystem("host-1"), {DTI: date_time_info(), SERVICE: services()}),
            raw(vim.HostSystem("host-2"), {DTS: vim.host.DateTimeSystem("dts-host-2"), SERVICE: services()},
                missing=[DTI]),
        )
    ])
    outcome = clocks.read().read(content, ["host-1", "host-2"], deadline=float("inf"))
    # dateTimeSystem が無いホストは時刻を読まずに持ち越す。missingSet の NTP は持ち越す。
    assert clocks.host_calls == ["host-2"]
    assert outcome.patches["host-1"].keys == {"host.ntp"}
    assert outcome.patches["host-2"].keys == {"host.time"}
    assert outcome.warnings == (
        "時刻の窓口（dateTimeSystem）が無いホストが 1 台あり、時刻の差は前回の値を引き継ぎました。",
    )


def test_page_failure_keeps_other_pages(monkeypatch):
    clocks = Clocks(monkeypatch)
    content, _ = pc_content([vim.fault.NoPermission()])
    outcome = clocks.read().read(content, ["host-1"], deadline=float("inf"))
    assert outcome.patches == {} and outcome.failed == ("host-1",)
    assert outcome.warnings == (
        "ホストの時刻を読めなかったホストが 1 台あり（NoPermission）、前回の値を引き継ぎました"
        "（次の回は後に回します）。",
    )


def test_outcome_merges_into_the_base_observation(monkeypatch):
    clocks = Clocks(monkeypatch)
    row = PropertyRow(
        vim.HostSystem("host-1"),
        {"name": "esx", "runtime.connectionState": "connected", "runtime.bootTime": NOW,
         "runtime.inMaintenanceMode": False, "overallStatus": "green"},
        set(),
    )
    observation = normalize_entity_states([row], instance_uuid="i", started_at=NOW, observed_at=NOW)
    content, _ = pc_content([time_page("host-1")])
    outcome = clocks.read().read(content, connected_hosts(observation, HOST_TIME_KEYS), deadline=float("inf"))
    apply_host_read(observation, outcome)
    entity = observation.entities["host-1"]
    assert not set(HOST_TIME_KEYS) & entity.carry_over
    assert entity.values["host.time", ""]["exceeds"] is False
    assert set(HOST_SENSOR_KEYS) <= entity.carry_over


def test_default_clocks_use_the_soap_stub(monkeypatch):
    calls = []

    class Stub:
        pass

    stub = Stub()

    def current_time(self):
        calls.append(("CurrentTime", self._moId, self._stub))
        return NOW

    def query(self):
        calls.append(("QueryDateTime", self._moId, self._stub))
        return NOW

    monkeypatch.setattr(vim.ServiceInstance, "CurrentTime", current_time)
    monkeypatch.setattr(vim.host.DateTimeSystem, "QueryDateTime", query)
    content = Obj(propertyCollector=Obj(_stub=stub))
    assert reader.vcenter_clock(content) == NOW
    assert reader.host_clock(content, "dateTimeSystem-9") == NOW
    assert calls == [("CurrentTime", "ServiceInstance", stub), ("QueryDateTime", "dateTimeSystem-9", stub)]


def test_vcenter_clock_is_read_again_when_the_reference_gets_old(monkeypatch):
    # 1 台 4 秒。基準（100.0）から 10 秒以上たった 4 台目の前（112.0）で、同じページの中でも読み直す。
    clocks = Clocks(monkeypatch, call_seconds=4.0)
    hosts = ["host-1", "host-2", "host-3", "host-4"]
    content, _ = pc_content([time_page(*hosts)])
    outcome = clocks.read().read(content, hosts, deadline=float("inf"))
    assert clocks.host_calls == hosts and clocks.server_calls == 2
    assert all("host.time" in outcome.patches[moid].keys for moid in hosts)


def test_suspects_are_not_read_after_the_vcenter_clock_failed(monkeypatch):
    clocks = Clocks(monkeypatch)

    def broken(content):
        raise vim.fault.NoPermission()

    content, collector = pc_content([time_page("h0"), time_page("bad")])
    read = HostTimeRead(
        server_clock=broken, host_clock=clocks.host_clock, threshold_seconds=30, suspect=frozenset({"bad"})
    )
    read.read(content, ["h0", "bad"], deadline=float("inf"))
    assert requested_hosts(collector) == [["h0"]] and clocks.host_calls == []


def test_suspects_are_not_read_after_consecutive_failures_stopped_the_calls(monkeypatch):
    error = vim.fault.NoPermission()
    clocks = Clocks(monkeypatch, errors={"h0": error, "h1": error, "h2": error})
    content, collector = pc_content([time_page("h0", "h1", "h2"), time_page("bad")])
    clocks.read(suspect=frozenset({"bad"})).read(content, ["h0", "h1", "h2", "bad"], deadline=float("inf"))
    assert requested_hosts(collector) == [["h0", "h1", "h2"]]
    assert clocks.host_calls == ["h0", "h1", "h2"]


def test_failures_at_the_end_of_healthy_hosts_do_not_stop_the_suspects(monkeypatch):
    # 健全な段の最後の 2 台の失敗と、suspect の 1 台目の失敗を続けて数えない。
    error = vim.fault.NoPermission()
    clocks = Clocks(monkeypatch, errors={"h1": error, "h2": error, "s0": error})
    last_read = {"s0": NOW - timedelta(hours=2), "s1": NOW - timedelta(hours=1)}
    content, _ = pc_content([time_page("h0", "h1", "h2"), time_page("s0"), time_page("s1")])
    outcome = clocks.read(last_read=last_read, suspect=frozenset({"s0", "s1"})).read(
        content, ["h0", "h1", "h2", "s0", "s1"], deadline=float("inf")
    )
    assert clocks.host_calls == ["h0", "h1", "h2", "s0", "s1"]
    assert "host.time" in outcome.patches["s1"].keys
    assert set(outcome.failed) == {"h1", "h2", "s0"}


def test_a_suspect_whose_time_was_not_recorded_is_still_remembered(monkeypatch):
    """NTP だけ読めた回（時刻は持ち越し）は、前回の失敗の記憶を消さない。"""
    vcenter_id = uuid4()
    before = NOW - timedelta(minutes=5)
    monkeypatch.setattr(inventory, "_host_read_failures", {(vcenter_id, "time"): {"bad": before, "ok": before}})
    # bad はしきい値ちょうどの差で持ち越し、ok は読めた。
    clocks = Clocks(monkeypatch, skews={"bad": 30.0})
    content, _ = pc_content([time_page("bad"), time_page("ok")])
    read = clocks.read(suspect=frozenset({"bad", "ok"}))
    outcome = read.read(content, ["bad", "ok"], deadline=float("inf"))
    assert outcome.patches["bad"].keys == {"host.ntp"}
    inventory._remember_host_read_failures(vcenter_id, read.name, outcome, forget_key=read.forget_key)
    assert inventory._host_read_failures[vcenter_id, "time"] == {"bad": before}


def test_a_suspect_skipped_by_the_vcenter_clock_failure_is_still_remembered(monkeypatch):
    vcenter_id = uuid4()
    before = NOW - timedelta(minutes=5)
    monkeypatch.setattr(inventory, "_host_read_failures", {(vcenter_id, "time"): {"bad": before}})
    clocks = Clocks(monkeypatch)

    def broken(content):
        raise vim.fault.NoPermission()

    content, _ = pc_content([time_page("bad")])
    read = HostTimeRead(
        server_clock=broken, host_clock=clocks.host_clock, threshold_seconds=30, suspect=frozenset({"bad"})
    )
    outcome = read.read(content, ["bad"], deadline=float("inf"))
    inventory._remember_host_read_failures(vcenter_id, read.name, outcome, forget_key=read.forget_key)
    assert inventory._host_read_failures[vcenter_id, "time"] == {"bad": before}


def requested_hosts(collector):
    return [
        [obj.obj._moId for obj in call.kwargs["specSet"][0].objectSet]
        for call in collector.RetrievePropertiesEx.call_args_list
    ]


def test_suspects_get_a_share_of_the_limit_even_when_healthy_hosts_use_it_up(monkeypatch):
    """健全なホストが上限を使い切る回でも、前回失敗・遅かったホストには残りの 1/4 を残して読む。"""
    clocks = Clocks(monkeypatch, call_seconds=1.0)
    healthy = [f"h{i}" for i in range(10)]
    content, collector = pc_content([time_page(*healthy), time_page("bad")])
    outcome = clocks.read(suspect=frozenset({"bad"})).read(
        content, [*healthy, "bad"], deadline=108.0
    )
    # 健全なホストは残り 8 秒の 3/4（106.0 まで）で 6 台、残りの 2 秒で suspect を読む。
    assert clocks.host_calls == [*healthy[:6], "bad"]
    assert requested_hosts(collector) == [healthy, ["bad"]]
    assert "host.time" in outcome.patches["bad"].keys
    assert any("上限の時間を超えた" in warning and "4 台" in warning for warning in outcome.warnings)


def test_many_suspects_rotate_oldest_first_without_starving_healthy_hosts(monkeypatch):
    """suspect が多くても健全なホストを先に読み、suspect は失敗の古い順に、残りの時間で回る。"""
    clocks = Clocks(monkeypatch, call_seconds=1.0)
    suspects = [f"s{i}" for i in range(5)]
    # 失敗した時刻（last_read に混ざる）は s4 が一番古い。
    last_read = {moid: NOW - timedelta(minutes=i) for i, moid in enumerate(suspects)}
    content, _ = pc_content(
        [time_page("h0", "h1"), *(time_page(moid) for moid in reversed(suspects))]
    )
    outcome = clocks.read(last_read=last_read, suspect=frozenset(suspects)).read(
        content, ["h0", "h1", *suspects], deadline=104.0
    )
    assert clocks.host_calls == ["h0", "h1", "s4", "s3"]
    assert {"h0", "h1", "s4", "s3"} <= {
        moid for moid, patch in outcome.patches.items() if "host.time" in patch.keys
    }


@pytest.mark.parametrize("threshold", [1, 30, 3600])
def test_threshold_is_written_into_the_value(threshold, monkeypatch):
    value = measure_skew(NOW + timedelta(seconds=10.1), reference(), 110.0, 110.2, threshold=threshold)
    assert value["threshold_seconds"] == threshold
