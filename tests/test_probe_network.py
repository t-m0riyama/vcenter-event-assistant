"""分散スイッチと物理 NIC の確かめの道具（``--dvs`` と ``--pnic``。Issue #567 の PR B）を試験する。

``main`` を、要求の直列化まで本物で流す偽の vCenter に当てる。値は名前・moid・VLAN の番号などに
``secret`` か、ほかの数と重ならない番号を入れ、出力に 1 つも出ないことを毎回確かめる。
"""

import re
from time import monotonic
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import VmomiSupport, vim, vmodl

from scripts import _probe_vcenter, probe_entity_state, probe_inventory_config
from tests.fixtures.dvs_samples import (
    flag,
    flags,
    mac,
    order,
    security,
    setting,
    switch,
    teaming,
    text,
    trunk,
    uplink_names,
    vlan_id,
)
from tests.fixtures.fake_vcenter import PC, FakeVCenter
from tests.fixtures.pnic_samples import link, pnic, pnic_array
from vcenter_event_assistant.db.models import VCenter

_PROXY = "config.network.proxySwitch"
_PNIC = "config.network.pnic"
_READ_ONLY = {
    "RetrieveContent", "CreateContainerView", "RetrievePropertiesEx", "Destroy", "currentSession", "Logout",
    "CurrentTime",
}
# moid の形（host-1、dvportgroup-1 など）は、偽の vCenter のどの対象のものも出てはいけない。
_PRIVATE = re.compile(r"secret|name-|\b(?:3907|3908|3911|vmnic\d*|[a-z]+-\d+|00:00:00:00:00:00)\b", re.IGNORECASE)
_STOPPING = [TimeoutError("secret"), ConnectionResetError("secret"), vim.fault.NotAuthenticated(msg="secret")]
_STOPPING_IDS = ["timeout", "connection-reset", "not-authenticated"]


class _VCenter(FakeVCenter):
    def __init__(self, hosts=2):
        super().__init__(hosts, uuid="secret-instance-uuid")
        self.sessions = iter(())
        self._currentSession = lambda mo, args: Obj(key=next(self.sessions, "secret-session"))

    def _RetrieveContent(self, mo, args):
        content = super()._RetrieveContent(mo, args)
        content.about = Obj(instanceUuid=self.uuid, version="8.0.3", apiVersion="8.0.3.0", build="secret-build",
                            fullName="secret-full-name", name="secret-about")
        return content


@pytest.fixture
def run(monkeypatch, capsys):
    """道具の ``main`` を流し、終了コードと標準出力の行を返す。どの場合も、漏れと書き込みが無いことを確かめる。"""

    def call(probe, vcenter, *argv, pause=None):
        async def lookup(*_):
            return VCenter(host="secret-vc", username="secret-user", password="secret-password")

        monkeypatch.setattr(probe, "_find_vcenter", lookup)
        monkeypatch.setattr(probe, "_connect", lambda *_: vim.ServiceInstance("ServiceInstance", vcenter))
        monkeypatch.setattr(probe, "sleep", pause or Mock())
        code = probe.main(["secret-vcenter", *argv])
        captured = capsys.readouterr()
        assert not _PRIVATE.search(captured.out + captured.err)
        assert {name for name, _, _ in vcenter.calls} <= _READ_ONLY
        return code, captured.out.splitlines()

    return call


def _starting(lines, prefix):
    found = [line for line in lines if line.startswith(prefix)]
    assert found, (prefix, lines)
    return found[0]


def _reject(error):
    def answer(moids):
        raise error

    return answer


def _denied(kind, moid, path):
    """権限が無く、値の代わりに missingSet を返す応答。"""
    fault = vim.fault.NoPermission(object=vim.Folder("secret-folder"), privilegeId="secret-privilege", msg="secret")
    row = PC.ObjectContent(obj=kind(moid), missingSet=[PC.MissingProperty(path=path, fault=fault)])
    return lambda moids: PC.RetrieveResult(objects=[row])


def _reads(vcenter):
    return sum(name == "RetrievePropertiesEx" for name, _, _ in vcenter.calls)


def _dvs_vcenter():
    vcenter = _VCenter()
    vcenter.switches = {
        "secret-dvs": switch(
            name="secret-switch",
            uplinkPortPolicy=uplink_names("secret-up-1", "secret-up-2"),
            uplinkPortgroup=[vim.dvs.DistributedVirtualPortgroup("secret-pg-uplink")],
            defaultPortConfig=setting(True, vlan=vlan_id(3911, True)),
            host=[vim.dvs.HostMember(uplinkPortKey=["secret-key"], status="up")],
        ),
    }
    vcenter.portgroups = {
        "secret-pg-1": setting(
            True,
            vlan=vlan_id(3907),
            uplinkTeamingPolicy=teaming(
                True, policy=text("loadbalance_srcid"), uplinkPortOrder=order(["secret-up-1"], [], True)
            ),
        ),
        # MAC の側だけが上書きで、3 項目の値が無い。
        "secret-pg-2": setting(True, securityPolicy=security(True, allowPromiscuous=flag(True, True)),
                               macManagementPolicy=mac()),
        "secret-pg-uplink": setting(False, vlan=trunk((3907, 3908)), macManagementPolicy=mac(**flags(True, True, True))),
    }
    backing = vim.dvs.HostMember.PnicBacking(pnicSpec=[
        vim.dvs.HostMember.PnicSpec(pnicDevice="vmnic0", uplinkPortKey="secret-port-1"),
        vim.dvs.HostMember.PnicSpec(pnicDevice="vmnic1", uplinkPortKey="secret-port-lost"),
    ])
    # 応答の値は型の付いた配列で返る。
    vcenter.values["host-1", _PROXY] = VmomiSupport.GetVmodlType("vim.host.HostProxySwitch[]")([vim.host.HostProxySwitch(
        dvsName="secret-switch", dvsUuid="secret-uuid", key="secret-proxy",
        uplinkPort=[vim.KeyValue(key="secret-port-1", value="secret-up-1")],
        spec=vim.host.HostProxySwitch.Specification(backing=backing),
    )])
    return vcenter


def test_dvs_prints_the_verdict_first_and_counts_without_names(run, monkeypatch):
    vcenter = _dvs_vcenter()
    app_read = Mock(wraps=probe_inventory_config.read_dvs_config)
    monkeypatch.setattr(probe_inventory_config, "read_dvs_config", app_read)
    waits = []

    def change_vlan(seconds):
        waits.append(seconds)
        vcenter.portgroups["secret-pg-1"] = setting(True, vlan=vlan_id(3908))

    code, lines = run(probe_inventory_config, vcenter, "--dvs", pause=change_vlan)
    assert code == 0
    assert app_read.call_count == 2
    # 待ちの間もセッションを保つ。
    assert waits == [60] * 5
    assert [name for name, _, _ in vcenter.calls].count("CurrentTime") == 4
    assert lines[1] == "[3.4-8] vcenter version=8.0.3 api_version=8.0.3.0"
    # 判定の材料が最初に並ぶ。
    assert lines[0].startswith("== 判定の材料")
    end = next(index for index, line in enumerate(lines) if line.startswith("== 内訳"))
    verdict, details = lines[1:end], lines[end:]
    assert "[8-1] objects dvs=1 dvs_portgroup=3" in verdict
    assert _starting(verdict, "[8-2] path DistributedVirtualSwitch config ok propSet=1 missingSet=0")
    assert _starting(verdict, "[8-2] path DistributedVirtualPortgroup config.defaultPortConfig ok propSet=3")
    assert "[8-2] app_read ok app_sync=ok" in verdict
    assert "[8-2] app_read dvs recorded=1 carried=0 unknown_type=0" in verdict
    assert "[8-2] app_read dvs_portgroup recorded=3 carried=0 unknown_type=0" in verdict
    assert "[8-2] normalized dvs_portgroup vlan inherited=1 none=0 value=2" in verdict
    assert "[8-3] app_would_read=yes relation_portgroups=3" in verdict
    assert re.fullmatch(r"\[8-6\] app_read seconds=\d+\.\d{3} limit_seconds=30\.0", _starting(verdict, "[8-6] app_read"))
    assert "[8-7] session_after_reconnect=kept" in verdict
    assert "[8-9] missing_set objects=0 faults=-" in verdict

    for expected in (
        "[8-2] vlan scope=dvs_portgroup type=VlanIdSpec count=2",
        "[8-2] vlan scope=dvs_portgroup type=TrunkVlanSpec count=1",
        "[8-2] uplink_port_policy type=NameArrayUplinkPortPolicy count=1",
        "[8-3] uplink_portgroup switches_with=1 switches_without=0 seen_in_portgroups=1",
        "[8-4] marks scope=dvs_portgroup item=teaming_policy whole=true item_mark=false has_value=yes count=1",
        "[8-4] marks scope=dvs_portgroup item=uplink_order whole=true item_mark=true has_value=yes count=2",
        "[8-4] marks scope=dvs_default item=vlan whole=- item_mark=true has_value=yes count=1",
        "[8-5] security scope=dvs_portgroup item=allowPromiscuous containers=same count=1",
        "[8-5] security scope=dvs_portgroup item=allowPromiscuous containers=different count=1",
        "[8-5] security scope=dvs_portgroup item=allowPromiscuous containers=only_securityPolicy count=1",
        "[8-5] mac_overridden_without_values scope=dvs_portgroup count=1",
        "[5.1-1] proxy_switch hosts=2 hosts_with=1 switches=1 pnics=2 uplink_names_resolved=1",
        "[3.4-6] changed dvs_portgroup vlan count=1",
    ):
        assert expected in details
    assert _starting(verdict, "[8-6] size DistributedVirtualPortgroup objects=3 bytes_per_object min=")
    assert _starting(details, "[8-6] size host_members per_dvs min=1 median=1 max=1 total=1 bytes=")


def test_dvs_reports_other_paths_when_one_is_rejected(run):
    vcenter = _dvs_vcenter()
    fault = vmodl.query.InvalidProperty(name="secret-path", msg="secret-message")
    vcenter.on_request = {"config": _reject(fault), "config.maxMtu": _reject(fault)}
    code, lines = run(probe_inventory_config, vcenter, "--dvs", "--interval-seconds", "0")
    # 同期なら失敗になる読み取りなので、読めたパスがあっても 1 で終わる。
    assert code == 1
    assert "[8-2] app_read vmodl.query.InvalidProperty app_sync=fail" in lines
    assert _starting(lines, "[8-2] path DistributedVirtualSwitch config vmodl.query.InvalidProperty")
    assert _starting(lines, "[8-2] path DistributedVirtualSwitch config.maxMtu vmodl.query.InvalidProperty")
    assert _starting(lines, "[8-2] path DistributedVirtualPortgroup config.defaultPortConfig ok propSet=3")
    # 読めたほうの集計は出る。読めなかったほうは 0 件と言わない。
    assert "[8-1] objects dvs=unread dvs_portgroup=3" in lines
    assert "[8-2] vlan scope=dvs_portgroup type=VlanIdSpec count=2" in lines
    assert not any("switches_with=" in line for line in lines)
    assert _starting(lines, "[3.4-6] changed not_compared")


def test_dvs_ends_normally_without_any_switch(run):
    pause = Mock()
    code, lines = run(probe_inventory_config, _VCenter(), "--dvs", pause=pause)
    assert code == 0
    assert "[8-1] objects dvs=0 dvs_portgroup=0" in lines
    assert "[8-3] app_would_read=no relation_portgroups=0" in lines
    assert any("1 つも見えません" in line for line in lines)
    assert sum("unverified objects=0" in line for line in lines) == 2
    pause.assert_not_called()


def test_dvs_fails_when_nothing_could_be_read(run):
    vcenter = _dvs_vcenter()
    vcenter.on_request = {"name": _reject(vim.fault.NoPermission(privilegeId="secret-privilege", msg="secret"))}
    code, lines = run(probe_inventory_config, vcenter, "--dvs")
    assert code == 1
    assert "[8-1] objects dvs=unread dvs_portgroup=unread" in lines
    assert not any("1 つも見えません" in line for line in lines)


def test_dvs_fails_when_the_second_read_returns_no_value(run):
    """2 回目だけ、対象は見えるが値を 1 つも読めない。同期なら失敗になる回を、成功の比較として出さない。"""
    vcenter = _dvs_vcenter()

    def lose_values(_seconds):
        vcenter.switches = {}
        vcenter.on_request = {
            "config.defaultPortConfig": _denied(
                vim.dvs.DistributedVirtualPortgroup, "secret-pg-1", "config.defaultPortConfig")}

    code, lines = run(probe_inventory_config, vcenter, "--dvs", pause=Mock(side_effect=lose_values))
    assert code == 1
    assert "[8-2] app_read ok app_sync=ok" in lines
    assert _starting(lines, "[8-6] app_read2 ok app_sync=fail")
    assert _starting(lines, "[3.4-6] changed not_compared")
    assert not any(line.startswith("[3.4-6] compared=") for line in lines)


def test_dvs_fails_when_no_value_is_returned_and_counts_the_reason(run):
    vcenter = _dvs_vcenter()
    vcenter.switches = {}
    vcenter.on_request = {
        "config.defaultPortConfig": _denied(
            vim.dvs.DistributedVirtualPortgroup, "secret-pg-1", "config.defaultPortConfig")}
    code, lines = run(probe_inventory_config, vcenter, "--dvs")
    assert code == 1
    assert "[8-2] app_read ok app_sync=fail" in lines
    assert "[8-9] missing_set objects=1 faults=vim.fault.NoPermission:1" in lines
    assert _starting(lines, "[3.4-6] changed not_compared")


def test_dvs_marks_the_paths_of_an_invisible_kind_and_missing_numbers(run):
    vcenter = _dvs_vcenter()
    vcenter.switches = {}
    vcenter.portgroups["secret-pg-1"] = setting(False, vlan=vlan_id(0))
    code, lines = run(probe_inventory_config, vcenter, "--dvs")
    assert code == 0
    assert _starting(lines, "[8-2] path DistributedVirtualSwitch config unverified objects=0")
    assert _starting(lines, "[8-2] zero_or_missing scope=dvs_portgroup item=vlanId count=1")


@pytest.mark.parametrize("error", _STOPPING, ids=_STOPPING_IDS)
@pytest.mark.parametrize(
    ("path", "sent", "skipped"), [("config", 1, 15), ("config.uplinkPortPolicy", 6, 10)],
    ids=["app-read", "narrow-path"],
)
def test_dvs_sends_no_more_reads_after_a_fatal_error(run, error, path, sent, skipped):
    vcenter = _dvs_vcenter()
    vcenter.on_request = {path: _reject(error)}
    code, lines = run(probe_inventory_config, vcenter, "--dvs")
    assert (code, _reads(vcenter)) == (1, sent)
    assert lines[-1].startswith(f"== 中止 {type(error).__name__}。")
    assert lines[-1].endswith(f"skipped_reads={skipped}")


def test_a_broken_summary_does_not_stop_the_probe(run, monkeypatch):
    monkeypatch.setattr(probe_inventory_config, "_proxy_switches", Mock(side_effect=AttributeError("secret")))
    code, lines = run(probe_inventory_config, _dvs_vcenter(), "--dvs")
    assert code == 0
    assert "[5.1-1] proxy_switch unknown AttributeError" in lines
    assert _starting(lines, "[3.4-6] compared=4")


@pytest.mark.parametrize("probe", [probe_inventory_config, probe_entity_state], ids=["dvs", "pnic"])
def test_reads_are_cut_at_the_sync_limits(run, monkeypatch, probe):
    dvs = probe is probe_inventory_config
    limits, deadlines = [], []
    guard, name = _probe_vcenter.RequestDeadline, "read_dvs_config" if dvs else "read_host_pnics"
    app = getattr(probe, name)

    def spy(*args, deadline):
        deadlines.append(began + 30 <= deadline <= monotonic() + 30)
        return app(*args, deadline=deadline)

    monkeypatch.setattr(_probe_vcenter, "RequestDeadline", lambda stub, s: limits.append(s) or guard(stub, s))
    monkeypatch.setattr(probe, name, spy)
    began = monotonic()
    run(probe, _dvs_vcenter() if dvs else _pnic_vcenter(), "--dvs" if dvs else "--pnic")
    assert deadlines == [True, True]
    assert limits == ([30, 30, 300, 300, 300, *[30] * 12] if dvs else [300, 30, 30, 30])


@pytest.mark.parametrize(
    ("probe", "option", "path"),
    [(probe_inventory_config, "--dvs", "config"), (probe_entity_state, "--pnic", _PNIC)], ids=["dvs", "pnic"],
)
@pytest.mark.parametrize(
    ("second", "expected"), [(KeyboardInterrupt, 130), (None, 1)], ids=["interrupted", "second-read-fails"]
)
def test_the_first_read_remains_when_the_second_does_not_finish(run, probe, option, path, second, expected):
    vcenter = _dvs_vcenter() if option == "--dvs" else _pnic_vcenter()
    fail = _reject(vmodl.query.InvalidProperty(name="secret-path"))
    pause = Mock(side_effect=second or (lambda seconds: vcenter.on_request.update({path: fail})))
    code, lines = run(probe, vcenter, option, pause=pause)
    assert code == expected
    assert "== 内訳" in lines and _starting(lines, "[8-6] size")
    assert any("app_read2 vmodl.query.InvalidProperty" in line for line in lines) == (second is None)


@pytest.mark.parametrize(
    ("probe", "option", "line"),
    [(probe_inventory_config, "--dvs", "[8-2] app_read ok"), (probe_entity_state, "--pnic", "[8-7] app_read ok")],
    ids=["dvs", "pnic"],
)
def test_the_app_result_is_printed_before_the_next_request(run, probe, option, line):
    vcenter = _dvs_vcenter() if option == "--dvs" else _pnic_vcenter()

    def session(mo, args):
        if vcenter.dropped:
            raise KeyboardInterrupt
        return Obj(key="secret-session")

    vcenter._currentSession = session
    code, lines = run(probe, vcenter, option)
    assert code == 130
    assert _starting(lines, line) and _starting(lines, "[8-6] app_read seconds=")


def _pnic_vcenter():
    vcenter = _VCenter(4)
    ten, one = link(10_000), link(1_000)
    vcenter.values = {
        ("host-1", _PNIC): pnic_array([pnic("vmnic0", ten, valid=(ten, one)), pnic("vmnic1", valid=(ten,))]),
        ("host-2", _PNIC): pnic_array([pnic("vmnic0", one, configured=one), pnic("vmnic1", link(0))]),
    }
    # host-3 は値が返らず、host-4 は切断中なので読まない。
    vcenter.disconnected = {"host-4"}
    return vcenter


def test_pnic_prints_the_verdict_first_and_counts_without_names(run, monkeypatch):
    vcenter = _pnic_vcenter()
    app_read = Mock(wraps=probe_entity_state.read_host_pnics)
    monkeypatch.setattr(probe_entity_state, "read_host_pnics", app_read)

    def slow_down(seconds):
        slow = pnic("vmnic0", link(1_000), valid=(link(10_000),))
        vcenter.values["host-1", _PNIC] = pnic_array([slow])

    code, lines = run(probe_entity_state, vcenter, "--pnic", "--interval-seconds", "60", pause=slow_down)
    assert code == 0
    assert [call.args[1] for call in app_read.call_args_list] == [["host-1", "host-2", "host-3"]] * 2
    assert lines[0].startswith("== 判定の材料")
    end = next(index for index, line in enumerate(lines) if line.startswith("== 内訳"))
    verdict, details = lines[1:end], lines[end:]
    assert "[8-7] app_read ok app_sync=ok hosts=3 read=2 unread=1 reasons=値なし" in verdict
    assert "[8-7] returned value=2 none=0 empty=0 missing=0 absent=1" in verdict
    assert "[8-7] nics total=4 up=2 down=2" in verdict
    assert re.fullmatch(
        r"\[8-6\] app_read seconds=\d+\.\d{3} limit_seconds=30\.0 requests=1 failed_requests=0"
        r" request_seconds_max=\d+\.\d{3}",
        _starting(verdict, "[8-6] app_read"),
    )
    assert _starting(verdict, "[8-6] size bytes_per_host min=")
    assert "[8-7] session_after_reconnect=kept" in verdict
    for expected in (
        "[8-7] link_speed=none valid_specification=yes count=1",
        "[8-7] link_speed=zero valid_specification=no count=1",
        "[8-7] link_speed=positive valid_specification=yes count=1",
        "[8-7] speed_mb=10000 duplex=true count=1",
        "[8-7] zero_or_missing item=speedMb link_speed=1 configured=0（0 が返ったか、応答に欠けていたかは見分けられない）",
        "[8-8] configured=none link_speed=positive count=1",
        "[8-8] configured=same link_speed=positive count=1",
        "[3.4-2] changed speed_mb count=1",
        "[3.4-2] changed link count=0",
        "[3.4-2] compared nics=3 only_before=1 only_after=0",
    ):
        assert expected in details


@pytest.mark.parametrize(
    ("error", "name"),
    [
        (vmodl.query.InvalidProperty(name="secret-path"), "vmodl.query.InvalidProperty"),
        (vim.fault.NotAuthenticated(privilegeId="secret-privilege", msg="secret"), "vim.fault.NotAuthenticated"),
    ],
    ids=["path-rejected", "session-lost"],
)
def test_pnic_prints_only_the_error_type_when_the_app_read_fails(run, error, name):
    vcenter = _pnic_vcenter()
    vcenter.on_request = {_PNIC: _reject(error)}
    pause = Mock()
    code, lines = run(probe_entity_state, vcenter, "--pnic", pause=pause)
    assert code == 1
    assert f"[8-7] app_read {name} app_sync=fail hosts=3" in lines
    assert not any("nics total" in line for line in lines)
    pause.assert_not_called()


def test_pnic_ends_normally_without_connected_hosts(run):
    vcenter = _VCenter(1)
    vcenter.disconnected = {"host-1"}
    code, lines = run(probe_entity_state, vcenter, "--pnic")
    assert code == 0
    assert any("接続中のホストがありません" in line for line in lines)
    assert not any(_PNIC in paths for _, paths, _ in vcenter.calls)


@pytest.mark.parametrize("option", ["--sensors", "--time", "--expirations"])
def test_pnic_is_used_alone(option, capsys):
    with pytest.raises(SystemExit):
        probe_entity_state.main(["secret-vcenter", "--pnic", option])
    assert "--pnic は単独で" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (["a", "a"], "kept"),
        (["a", "b"], "changed"),
        (["a", None], "lost"),
        ([None, None], "unknown before=none after=ok"),
    ],
    ids=["same-key", "another-key", "no-session-after", "no-session-before"],
)
def test_session_line_compares_the_login_across_the_reconnect(run, keys, expected):
    vcenter = _pnic_vcenter()
    found = iter(keys)
    vcenter._currentSession = lambda mo, args: None if (key := next(found)) is None else Obj(key=key)
    _, lines = run(probe_entity_state, vcenter, "--pnic", "--once")
    assert f"[8-7] session_after_reconnect={expected}" in lines


@pytest.mark.parametrize("gone", [None, vim.fault.NotAuthenticated(msg="secret")], ids=["no-session", "fault"])
@pytest.mark.parametrize(
    ("probe", "option"), [(probe_inventory_config, "--dvs"), (probe_entity_state, "--pnic")], ids=["dvs", "pnic"]
)
def test_a_login_lost_by_the_first_reconnect_is_reported_as_lost(run, probe, option, gone):
    """最初に接続を閉じた時点でログインが消える vCenter。"""
    vcenter = _dvs_vcenter() if option == "--dvs" else _pnic_vcenter()

    def session(mo, args):
        if not vcenter.dropped:
            return Obj(key="secret-session")
        if gone is not None:
            raise gone
        return None

    vcenter._currentSession = session
    vcenter.on_request = {
        "name": lambda moids: _reject(vim.fault.NotAuthenticated(msg="secret"))(moids) if vcenter.dropped else None
    }
    code, lines = run(probe, vcenter, option)
    assert code == 1
    assert "[8-7] session_after_reconnect=lost" in lines


def test_pnic_counts_the_reason_of_missing_values(run):
    vcenter = _pnic_vcenter()
    vcenter.on_request = {_PNIC: _denied(vim.HostSystem, "host-1", _PNIC)}
    code, lines = run(probe_entity_state, vcenter, "--pnic")
    assert code == 1
    assert "[8-9] missing_set objects=1 faults=vim.fault.NoPermission:1" in lines
