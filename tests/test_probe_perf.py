"""データストアの遅延の確かめの道具（``scripts/probe_perf.py --datastores``。Issue #563 の PR B1）を試験する。

``main`` を、要求の直列化まで本物で流す偽の vCenter に当てる。名前・moid・URL・識別子が、標準出力・標準エラー・
ログのどこにも出ないことを毎回確かめる。
"""

import asyncio
import re
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from scripts import _probe_vcenter, probe_perf
from tests.fixtures.perf_vcenter import COUNTERS, PerfVCenter
from vcenter_event_assistant.collectors import datastore_latency, vm_perf
from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.plugins import runtime
from vcenter_event_assistant.settings import Settings

VMFS, SPARE, NFS = "5ec4e7a1-1a2b3c4d-77e1-005056c0ffee", "5ec4e7a2-1a2b3c4d-77e2-005056c0ffee", "9fd6a3bd-9c1b7e44"
VSAN = "vsan:52aa77e3c0ffeeaa-bb77e4c0ffee0001"
_PRIVATE = re.compile(
    r"secret|name-|volumes|倉庫|\b[a-z]+-\d+\b|5ec4e7|1a2b3c4d|77e\d|c0ffee|9fd6a3bd|9c1b7e44", re.IGNORECASE)
_READ_ONLY = {
    "RetrieveContent", "CreateContainerView", "RetrievePropertiesEx", "Destroy", "currentSession", "Logout",
    "perfCounter", "QueryProviderSummary", "QueryStats",
}


def _url(identifier):
    return f"ds:///vmfs/volumes/{identifier}/"


class _VCenter(PerfVCenter):
    """``datastores`` は ``(種別, URL)`` の並び。``samples`` は、ホストごとの ``{インスタンス: (読み, 書き)}``。"""

    def __init__(self, datastores=(), *samples):
        super().__init__()
        self.hosts = [f"host-{index + 1}" for index in range(len(samples))]
        self.samples = dict(zip(self.hosts, samples, strict=True))
        self.datastores = [f"datastore-{index + 1}" for index in range(len(datastores))]
        del self.values["datastore-1", "summary.url"]
        for moid, (kind, url) in zip(self.datastores, datastores, strict=True):
            self.values |= {(moid, "summary.type"): kind, (moid, "summary.url"): url, (moid, "info.url"): url}
        self._currentSession = lambda mo, args: Obj(key="secret-session")

    def _RetrieveContent(self, mo, args):
        content = super()._RetrieveContent(mo, args)
        content.about = Obj(version="8.0.3", apiVersion="8.0.3.0", name="secret-about")
        return content

    def _QueryStats(self, mo, args):
        (spec,) = args[0]
        return [Obj(entity=spec.entity, value=[
            Obj(id=vim.PerfMetricId(counterId=counter, instance=instance), value=list(values))
            for instance, pair in self.samples.get(spec.entity._moId, {}).items()
            for counter, values in zip((3, 4), pair, strict=True)
        ])]


def _usual():
    """VMFS は 2 つで、片方は -1 だけ。NFS は 1 つ。2 台のホストが使う。"""
    return _VCenter(
        [("VMFS", _url(VMFS)), ("VMFS", _url(SPARE)), ("NFS", _url(NFS))],
        {VMFS: ((3, -1), (9,)), SPARE: ((-1, -1), (-1,)), NFS: ((0,), (0,)), "": ((50,), (50,))},
        {VMFS: ((-1,), (5,)), NFS: ((0,), (2,))},
    )


@pytest.fixture
def run(monkeypatch, capsys, caplog):
    def call(vcenter):
        async def lookup(*_):
            return VCenter(host="secret-vc", username="secret-user", password="secret-password")

        monkeypatch.setattr(probe_perf, "_find_vcenter", lookup)
        monkeypatch.setattr(probe_perf, "_connect", lambda *_: vim.ServiceInstance("ServiceInstance", vcenter))
        code = probe_perf.main(["secret-vcenter", "--datastores"])
        captured = capsys.readouterr()
        assert not _PRIVATE.search(captured.out + captured.err)
        # 本体の警告には、ホストの moid と fault の中身が入る。
        assert caplog.records == []
        assert {name for name, _, _ in vcenter.calls} <= _READ_ONLY
        return code, captured.out.splitlines()

    return call


def _starting(lines, prefix):
    found = [line for line in lines if line.startswith(prefix)]
    assert found, (prefix, lines)
    return found[0]


def _paths(vcenter):
    return {path for _, paths, _ in vcenter.calls for path in paths}


def _reject(error):
    def answer(*_):
        raise error

    return answer


def test_matched_datastores_are_counted_by_kind_with_the_app_functions(run, monkeypatch):
    spies = []
    for module, name in (
        (vm_perf, "_read_properties"), (vm_perf, "_query_perf"), (datastore_latency, "add_latencies"),
        (datastore_latency, "read_datastores"), (datastore_latency, "match_datastores"),
    ):
        spies.append(Mock(wraps=getattr(module, name)))
        monkeypatch.setattr(module, name, spies[-1])
    code, lines = run(_usual())
    assert code == 0
    assert all(spy.called for spy in spies)
    assert lines[1] == "[3.3-7] vcenter version=8.0.3 api_version=8.0.3.0"
    assert _starting(lines, "[8-1] hosts visible=2 queried=2 disconnected=0 unreadable=0 failed=0 errors=- interval_failed=0 ")
    for expected in (
        "[8-4] instances counter=totalReadLatency defined=yes series=6 aggregate=1 distinct=3"
        " valid=2 positive=1 zero=1 only_minus_one=1 no_sample=0",
        "[8-4] instances counter=totalWriteLatency defined=yes series=6 aggregate=1 distinct=3"
        " valid=2 positive=2 zero=0 only_minus_one=1 no_sample=0",
        "[8-3] session_after_reconnect=kept",
        "[8-2] match scope=with_value instances=2 matched=2 unmatched=0 ambiguous=0",
        "[8-2] match scope=all instances=3 matched=3 unmatched=0 ambiguous=0",
        "[8-2] match type=NFS datastores=1 matched=1 ambiguous=0 no_value=0 no_instance=0 no_url=0 read=1 write=1",
        "[8-2] match type=VMFS datastores=2 matched=1 ambiguous=0 no_value=1 no_instance=0 no_url=0 read=1 write=1",
        "[8-2] url type=VMFS summary_url=2 info_url=2 same=2 same_identifier=2",
        '[8-1] instance_shape "xxxxxxxx-xxxxxxxx-xxxx-xxxxxxxxxxxx" length=35 letters=lower count=2',
        "[8-2] match source=info.url scope=all instances=3 matched=3 unmatched=0 ambiguous=0",
        '[8-2] url_shape type=NFS source=summary.url "xx:///xxxx/xxxxxxx/xxxxxxxx-xxxxxxxx/" length=37'
        " letters=lower slashes=6 count=1",
        '[8-2] identifier_shape type=NFS source=summary.url "xxxxxxxx-xxxxxxxx" length=17 letters=lower count=1',
    ):
        assert expected in lines
    assert _starting(lines, "[8-3] datastore_read ok objects=3 seconds=").endswith("limit_seconds=30.0")
    assert _starting(lines, "[8-3] logout ok seconds=").endswith("limit_seconds=5.0")
    assert _starting(lines, "[3.3-2] verdict=ok vmfs=yes nfs=yes ")


@pytest.mark.parametrize(("url", "instance", "hint"), [
    (_url(NFS.upper()), NFS, "case"), (_url(NFS.replace("-", "")), NFS, "separators"),
    (_url(NFS + ":secret"), NFS, "part"), (_url(NFS), "name-datastore-2", "name"),
    (_url(NFS), "datastore-2", "moid"), (_url(NFS), "倉庫A", "none"), (_url(NFS + "/secret"), NFS, "url_part"),
    # URL は vsan:<16 桁>-<16 桁>、インスタンスは普通の UUID の形。
    (_url(VSAN), "52aa77e3-c0ff-eeaa-bb77-e4c0ffee0001", "part_without_separators"),
    # 短い文字列は、たまたま含まれるので、近いと言わない。
    (_url(NFS), "9fd", "none"),
], ids=["case", "separators", "part", "name", "moid", "japanese", "url-part", "vsan", "too-short"])
def test_an_unmatched_instance_fails_with_the_kind_of_difference(run, url, instance, hint):
    vcenter = _VCenter([("VMFS", _url(VMFS)), ("NFS", url)], {VMFS: ((1,), (1,)), instance: ((1,), (1,))})
    code, lines = run(vcenter)
    assert code == 1
    assert _starting(lines, "[3.3-2] verdict=not_matched vmfs=yes nfs=no ")
    assert "[8-2] match scope=with_value instances=2 matched=1 unmatched=1 ambiguous=0" in lines
    assert "[8-2] match type=NFS datastores=1 matched=0 ambiguous=0 no_value=0 no_instance=1 no_url=0 read=0 write=0" in lines
    near = "-" if hint == "none" else "NFS"
    assert f"[8-2] unmatched_instance difference={hint} near_type={near} count=1" in lines


def test_info_url_is_named_when_only_it_matches(run):
    vcenter = _VCenter([("NFS", _url("secret-other"))], {NFS: ((1,), (1,))})
    vcenter.values["datastore-1", "info.url"] = _url(NFS)
    code, lines = run(vcenter)
    assert code == 1
    assert "[8-2] url type=NFS summary_url=1 info_url=1 same=0 same_identifier=0" in lines
    assert "[8-2] unmatched_instance difference=info_url near_type=NFS count=1" in lines
    assert "[8-2] match source=info.url scope=all instances=1 matched=1 unmatched=0 ambiguous=0" in lines


@pytest.mark.parametrize(("urls", "nfs", "counts"), [
    ([_url(NFS), _url(NFS)], "no", "matched=0 ambiguous=2 no_value=0 no_instance=0 no_url=0"),
    ([_url(NFS), None], "partial", "matched=1 ambiguous=0 no_value=0 no_instance=0 no_url=1"),
    ([_url(NFS), _url("secret")], "yes", "matched=1 ambiguous=0 no_value=0 no_instance=1 no_url=0"),
], ids=["same-identifier", "no-url", "unused"])
def test_ambiguous_and_missing_urls_fail_but_an_unused_datastore_does_not(run, urls, nfs, counts):
    code, lines = run(_VCenter([("NFS", url) for url in urls], {NFS: ((1,), (1,))}))
    assert code == (0 if nfs == "yes" else 1)
    assert _starting(lines, "[3.3-2] verdict=").split()[2:4] == ["vmfs=none", f"nfs={nfs}"]
    assert _starting(lines, f"[8-2] match type=NFS datastores=2 {counts} ")


def test_an_unmatched_instance_of_another_kind_does_not_fail_vmfs_and_nfs(run):
    vcenter = _usual()
    vcenter.datastores.append("datastore-4")
    vcenter.values |= {("datastore-4", "summary.type"): "vsan", ("datastore-4", "summary.url"): _url(VSAN.upper())}
    vcenter.samples["host-1"][VSAN] = ((1,), (1,))
    code, lines = run(vcenter)
    assert code == 0
    assert _starting(lines, "[3.3-2] verdict=ok vmfs=yes nfs=yes unmatched_instances=1 ")
    assert "[8-2] url type=vSAN summary_url=1 info_url=0 same=0 same_identifier=0" in lines


@pytest.mark.parametrize(("datastores", "samples", "code", "verdict"), [
    ([], [{}], 0, "unverified vmfs=none nfs=none"),
    ([("VMFS", _url(VMFS))], [], 0, "unverified vmfs=no_value nfs=none"),
    # vcsim の返し方（計画書 1.6）。
    ([("OTHER", "/tmp/secret/secret-ds")], [{"*": ((), ())}], 0, "unverified vmfs=none nfs=none"),
    ([("secret-kind", _url(VMFS))], [{}], 0, "unverified vmfs=none nfs=none"),
    ([("VMFS", _url(VMFS))], [{"*": ((), ())}], 1, "no_value vmfs=no_value nfs=none"),
    ([("VMFS", _url(VMFS))], [{VMFS: ((-1,), ())}], 1, "no_value vmfs=no_value nfs=none"),
    # 権限が無くてデータストアが見えず、値だけが返る。
    ([], [{VMFS: ((1,), (1,))}], 1, "not_matched vmfs=none nfs=none"),
], ids=["no-datastore", "no-host", "vcsim", "unknown-kind", "no-instance", "only-minus-one", "invisible"])
def test_nothing_to_check_ends_normally_but_missing_values_do_not(run, datastores, samples, code, verdict):
    found, lines = run(_VCenter(datastores, *samples))
    assert found == code
    assert _starting(lines, f"[3.3-2] verdict={verdict} ")
    assert _starting(lines, f"[8-3] datastore_read ok objects={len(datastores)} ")


def test_a_failed_host_is_counted_and_fails(run, monkeypatch):
    vcenter = _usual()
    answer = vcenter._QueryStats
    fault = vim.fault.NoPermission(object=vim.HostSystem("host-1"), privilegeId="secret", msg="secret")
    monkeypatch.setattr(vcenter, "_QueryStats", lambda mo, args: (
        _reject(fault)() if args[0][0].entity._moId == "host-1" else answer(mo, args)))
    monkeypatch.setattr(vcenter, "_QueryProviderSummary", _reject(fault))
    code, lines = run(vcenter)
    assert code == 1
    assert _starting(lines, "[8-1] hosts visible=2 queried=2 disconnected=0 unreadable=0 failed=1"
                     " errors=vim.fault.NoPermission:1 interval_failed=2 interval_errors=vim.fault.NoPermission:2 ")
    # 残ったホストでは、VMFS の読み取りが -1 だけ。
    assert _starting(lines, "[3.3-2] verdict=failed vmfs=no_read nfs=yes ")


@pytest.mark.parametrize(("path", "expected", "verdict", "url"), [
    ("summary.url", "[8-3] datastore_read vmodl.query.InvalidProperty objects=unread",
     "failed vmfs=unread nfs=unread unmatched_instances=unread",
     "type=NFS summary_url=unread info_url=1 same=unread same_identifier=unread"),
    ("summary.type", "[8-2] path summary.type vmodl.query.InvalidProperty",
     "failed vmfs=unread nfs=unread unmatched_instances=0",
     "type=unread summary_url=3 info_url=3 same=3 same_identifier=3"),
    ("info.url", "[8-2] path info.url vmodl.query.InvalidProperty",
     "ok vmfs=yes nfs=yes unmatched_instances=0",
     "type=NFS summary_url=1 info_url=unread same=unread same_identifier=unread"),
], ids=["summary-url", "type", "info-url"])
def test_a_rejected_path_is_unread_and_does_not_hide_the_others(run, path, expected, verdict, url):
    vcenter = _usual()
    vcenter.on_request = {path: _reject(vmodl.query.InvalidProperty(name="secret", msg="secret"))}
    code, lines = run(vcenter)
    # アプリは info.url を読まない。
    assert code == (0 if path == "info.url" else 1)
    assert _starting(lines, expected)
    # 読めなかった分を、0 件や「対応なし」と言わない。
    assert _starting(lines, f"[3.3-2] verdict={verdict} ")
    assert f"[8-2] url {url}" in lines
    assert any(line.startswith("[8-2] match scope=") for line in lines) == (path != "summary.url")
    assert not any("unmatched_instance " in line for line in lines)
    # summary.url が拒まれても、info.url に選び直せるかが分かる。
    assert _starting(lines, "[8-2] match source=info.url ").endswith(
        "source=info.url unread" if path == "info.url" else "matched=3 unmatched=0 ambiguous=0")
    assert sum(line.startswith("[8-2] path ") and " ok " in line for line in lines) == 2


@pytest.mark.parametrize("error", [
    TimeoutError("secret"), ConnectionResetError("secret"), vim.fault.NotAuthenticated(msg="secret"),
], ids=["timeout", "connection-reset", "not-authenticated"])
@pytest.mark.parametrize("step", ["host-query", "datastore-read", "type-read"])
def test_no_more_reads_are_sent_after_a_fatal_error(run, error, step):
    vcenter = _usual()
    if step == "host-query":
        vcenter._QueryStats = _reject(error)
    else:
        vcenter.on_request = {"summary.url" if step == "datastore-read" else "summary.type": _reject(error)}
    code, lines = run(vcenter)
    assert code == 1
    assert _starting(lines, f"== 中止 {type(error).__name__} ")
    assert sum(name == "QueryStats" for name, _, _ in vcenter.calls) == (1 if step == "host-query" else 2)
    sent = [paths for _, paths, _ in vcenter.calls]
    assert (("summary.type",) in sent, ("info.url",) in sent) == (step == "type-read", False)
    assert _starting(lines, "[8-3] logout ok ")


def test_a_login_lost_by_the_reconnect_is_reported(run):
    vcenter = _usual()
    lost = _reject(vim.fault.NotAuthenticated(msg="secret"))

    def session(mo, args):
        return lost() if vcenter.dropped else Obj(key="secret-session")

    vcenter._currentSession, vcenter._Logout = session, lost
    vcenter.on_request = {"summary.url": lost}
    code, lines = run(vcenter)
    assert code == 1
    assert "[8-3] session_after_reconnect=lost" in lines
    assert _starting(lines, "[8-3] logout vim.fault.NotAuthenticated ")


def test_a_failed_logout_fails_even_when_everything_matched(run):
    vcenter = _usual()
    vcenter._Logout = _reject(vmodl.fault.SystemError(msg="secret"))
    code, lines = run(vcenter)
    assert code == 1
    assert _starting(lines, "[3.3-2] verdict=ok ")


def test_printed_lines_remain_when_interrupted(run):
    vcenter = _usual()
    vcenter.on_request = {"summary.type": _reject(KeyboardInterrupt())}
    code, lines = run(vcenter)
    assert code == 130
    assert _starting(lines, "[8-3] datastore_read ok objects=3 ")
    assert "[8-2] match scope=with_value instances=2 matched=2 unmatched=0 ambiguous=0" in lines
    # 直し方を決める材料は、データストアを読む前に出る。
    assert lines.index(_starting(lines, "[8-1] instance_shape")) < lines.index(_starting(lines, "[8-3] datastore_read"))


@pytest.mark.parametrize("path", ["summary.url", "info.url"])
def test_a_timeout_after_the_verdict_keeps_it(run, path):
    """判定に使わない読み取りは、失敗の仕方によらず、判定と終了コードを変えない。"""
    vcenter = _usual()
    vcenter.on_request = {path: lambda moids: (
        _reject(TimeoutError("secret"))() if "summary.type" in _paths(vcenter) else None)}
    code, lines = run(vcenter)
    assert code == 0
    assert _starting(lines, "[8-2] match type=VMFS ") and _starting(lines, "[3.3-2] verdict=ok ")
    assert _starting(lines, f"[8-2] path {path} TimeoutError ")
    assert ("info.url" in _paths(vcenter)) == (path == "info.url")
    assert _starting(lines, "[8-2] url type=NFS ").count("unread") >= 3


@pytest.mark.parametrize(("lacking", "states"), [
    ((1, 0), "vmfs=no_read nfs=no_read"), ((0, 1), "vmfs=no_write nfs=no_write"),
], ids=["read", "write"])
@pytest.mark.parametrize("cause", ["only-minus-one", "undefined-counter"])
def test_a_kind_needs_both_read_and_write_values(run, monkeypatch, lacking, states, cause):
    pair = tuple((-1,) if missing and cause == "only-minus-one" else (1,) for missing in lacking)
    if cause == "undefined-counter":
        monkeypatch.delitem(COUNTERS, 3 if lacking[0] else 4)
    code, lines = run(_VCenter([("VMFS", _url(VMFS)), ("NFS", _url(NFS))], {VMFS: pair, NFS: pair}))
    assert code == 1
    assert _starting(lines, f"[3.3-2] verdict=no_value {states} ")


@pytest.mark.parametrize(("broken", "hosts", "code", "verdict"), [
    ({"host-1": "disconnected"}, "queried=1 disconnected=1 unreadable=0", 0, "ok"),
    ({"host-1": "disconnected", "host-2": "disconnected"}, "queried=0 disconnected=2 unreadable=0", 0, "unverified"),
    ({"host-1": "unreadable"}, "queried=1 disconnected=0 unreadable=1", 1, "failed"),
    ({"host-1": "unreadable", "host-2": "unreadable"}, "queried=0 disconnected=0 unreadable=2", 1, "failed"),
], ids=["one-disconnected", "all-disconnected", "one-unreadable", "all-unreadable"])
def test_unreadable_hosts_are_not_called_disconnected(run, broken, hosts, code, verdict):
    values = {VMFS: ((1,), (1,)), NFS: ((1,), (1,))}
    vcenter = _VCenter([("VMFS", _url(VMFS)), ("NFS", _url(NFS))], values, values)
    for moid, how in broken.items():
        if how == "disconnected":
            vcenter.disconnected.add(moid)
        else:
            vcenter.values[moid, "summary.quickStats"] = None
    found, lines = run(vcenter)
    assert found == code
    assert _starting(lines, f"[8-1] hosts visible=2 {hosts} ")
    assert _starting(lines, f"[3.3-2] verdict={verdict} ").count(f"unreadable_hosts={hosts[-1]}") == 1


@pytest.mark.parametrize(("method", "stage"), [
    ("host-properties", "host_properties"), ("_perfCounter", "perf_counters"),
])
def test_a_failed_stage_is_named_before_logging_out(run, method, stage):
    vcenter = _usual()
    fault = _reject(vim.fault.NoPermission(privilegeId="secret", msg="secret"))
    if method == "_perfCounter":
        vcenter._perfCounter = fault
    else:
        vcenter.on_request = {"summary.quickStats": fault}
    code, lines = run(vcenter)
    assert code == 1
    assert _starting(lines, f"== 中止 vim.fault.NoPermission stage={stage}。")
    assert _starting(lines, "[8-3] logout ok ")


def test_one_datastore_without_a_kind_is_a_failed_read(run):
    vcenter = _usual()
    del vcenter.values["datastore-2", "summary.type"]
    code, lines = run(vcenter)
    assert code == 1
    assert _starting(lines, "[8-2] match type=unread datastores=1 ")
    assert _starting(lines, "[3.3-2] verdict=failed vmfs=yes nfs=yes ")


def test_a_changed_login_is_not_ok_even_when_everything_matched(run):
    vcenter = _usual()
    vcenter._currentSession = lambda mo, args: Obj(key=f"secret-session-{len(vcenter.dropped)}")
    code, lines = run(vcenter)
    assert code == 1
    assert "[8-3] session_after_reconnect=changed" in lines
    assert _starting(lines, "[3.3-2] verdict=session_not_kept vmfs=yes nfs=yes ")


def test_the_host_requests_are_the_same_as_the_app(run):
    probed, app = _usual(), _usual()
    run(probed)
    vm_perf.sample_host_top_vms(
        vim.ServiceInstance("ServiceInstance", app), {}, vcenter_id="vc",
        warnings=datastore_latency.RepeatedWarnings())
    requests = [[call for call in vcenter.calls if call[0].startswith("Query")][:4] for vcenter in (probed, app)]
    assert requests[0] == requests[1] and len(requests[0]) == 4


def test_the_host_reads_keep_the_first_connection_and_the_rest_is_cut(run, monkeypatch):
    """本体と同じく、ホストの分は開き直さず、データストアの要求で初めて開き直す。"""
    vcenter, limits = _usual(), []
    guard = datastore_latency.RequestDeadline

    def spy(stub, seconds):
        limits.append((seconds, vcenter.names()[-1]))
        return guard(stub, seconds)

    for module in (datastore_latency, _probe_vcenter, runtime):
        monkeypatch.setattr(module, "RequestDeadline", spy)
    run(vcenter)
    assert [seconds for seconds, _ in limits] == [30, 30, 30, 30, 30, 5, 5]
    assert limits[0][1] == "QueryStats"


@pytest.mark.parametrize(("text", "shape", "letters"), [
    (VMFS, "xxxxxxxx-xxxxxxxx-xxxx-xxxxxxxxxxxx", "lower"), (VSAN.upper(), "xxxx:xxxxxxxxxxxxxxxx-xxxxxxxxxxxxxxxx", "upper"),
    (" Ab_1", " xx_x", "mixed"), ("倉庫\n①é", "xx?xx", "lower"), ("12", "xx", "none"),
    ("a-" * 99, "x-" * 50 + "…", "lower"),
], ids=["uuid", "upper", "mixed", "not-ascii", "digits", "long"])
def test_a_shape_keeps_only_separators_and_length(text, shape, letters):
    assert probe_perf._shape(text) == f'"{shape}" length={len(text)} letters={letters}'


def test_the_database_is_opened_read_only(tmp_path, monkeypatch, capsys):
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'existing db.sqlite'}")

    async def prepare():
        engine = create_async_engine(settings.database_url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine)() as session:
            session.add(VCenter(name="lab", host="127.0.0.1", username="secret", password="secret"))
            await session.commit()
        await engine.dispose()

    asyncio.run(prepare())
    opened = []
    monkeypatch.setattr(probe_perf, "get_settings", lambda: settings)
    monkeypatch.setattr(_probe_vcenter, "create_async_engine", lambda url: opened.append(url) or create_async_engine(url))
    connect = Mock(return_value=vim.ServiceInstance("ServiceInstance", _usual()))
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", connect)
    assert probe_perf.main(["lab", "--datastores"]) == 0
    assert probe_perf.main(["secret-absent", "--datastores"]) == 1
    assert len(opened) == 2 and all("mode=ro" in url for url in opened)
    connect.assert_called_once()
    connect.side_effect = OSError("secret")
    capsys.readouterr()
    assert probe_perf.main(["lab", "--datastores"]) == 1
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "OSError\n")


def test_what_to_read_must_be_chosen(capsys):
    with pytest.raises(SystemExit) as stopped:
        probe_perf.main(["lab"])
    assert stopped.value.code == 2
    assert "--datastores" in capsys.readouterr().err
