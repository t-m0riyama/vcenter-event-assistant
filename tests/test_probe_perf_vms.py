"""VM の性能値の確かめの道具（``scripts/probe_perf.py --vms``。Issue #563 の PR B2）を試験する。

``main`` を、要求の直列化まで本物で流す偽の vCenter に当てる。名前・moid・例外の本文が、標準出力・標準エラー・ログの
どこにも出ないことを毎回確かめる。
"""

import re
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl

from scripts import probe_perf
from tests.fixtures.perf_vcenter import COUNTERS, PerfVCenter
from tests.test_probe_perf import _PRIVATE, _READ_ONLY, _reject, _starting
from vcenter_event_assistant.collectors import datastore_latency, vm_perf
from vcenter_event_assistant.db.models import VCenter

# CPU Ready、バルーン、スワップ、ディスクの読み取りと書き込み。
ALL = {1: [2000, -1], 6: [0], 7: [8], 8: [3], 9: [-1, 4]}
NAME = "倉庫 secret\nname-vm " + "長い" * 200


class _VCenter(PerfVCenter):
    """``hosts`` は、ホストごとの VM の数。VM は ``vm-1`` から順に載せ、どれも 4 つの指標を返す。"""

    def __init__(self, *hosts):
        super().__init__()
        self.hosts, self.vms = [f"host-{index + 1}" for index in range(len(hosts))], []
        self.samples = {}
        for host, count in zip(self.hosts, hosts, strict=True):
            self.values |= {
                (host, "summary.quickStats"): vim.host.Summary.QuickStats(overallCpuUsage=100),
                (host, "summary.hardware.cpuMhz"): 1000, (host, "hardware.cpuInfo.numCpuCores"): 2,
            }
            for _ in range(count):
                moid = f"vm-{len(self.vms) + 1}"
                self.add_vm(moid, host, name=NAME)
                self.samples[moid] = dict(ALL)
        self._currentSession = lambda mo, args: Obj(key="secret-session")

    def _RetrieveContent(self, mo, args):
        content = super()._RetrieveContent(mo, args)
        content.about = Obj(version="8.0.3", apiVersion="8.0.3.0", name="secret-about")
        return content

    def _QueryStats(self, mo, args):
        self.on_query([spec.entity._moId for spec in args[0]])
        metric = vim.PerformanceManager
        return [
            metric.EntityMetric(entity=spec.entity, value=[
                metric.IntSeries(
                    id=metric.MetricId(counterId=wanted.counterId, instance=wanted.instance and "scsi0:0"),
                    value=found[wanted.counterId])
                for wanted in spec.metricId if wanted.counterId in found])
            for spec in args[0] if (found := self.samples.get(spec.entity._moId)) is not None
        ]

    def sizes(self):
        """QueryPerf ごとの VM の数。"""
        return [len(moids) for moids in self.queried()]


@pytest.fixture
def run(monkeypatch, capsys, caplog):
    def call(vcenter, *options):
        async def lookup(*_):
            return VCenter(host="secret-vc", username="secret-user", password="secret-password")

        monkeypatch.setattr(probe_perf, "_find_vcenter", lookup)
        monkeypatch.setattr(probe_perf, "_connect", lambda *_: vim.ServiceInstance("ServiceInstance", vcenter))
        code = probe_perf.main(["secret-vcenter", "--vms", *options])
        captured = capsys.readouterr()
        assert not re.search(_PRIVATE.pattern + "|長い|scsi", captured.out + captured.err, re.IGNORECASE)
        assert caplog.records == []
        assert {name for name, _, _ in vcenter.calls} <= _READ_ONLY
        return code, captured.out.splitlines()

    return call


def _verdict(lines):
    return _starting(lines, "[3.3-5] verdict=").split("=")[1].split()[0]


def test_every_metric_of_every_vm_is_confirmed_with_the_app_functions(run, monkeypatch):
    spies = [Mock(wraps=getattr(vm_perf, name)) for name in (
        "_read_properties", "_vm_targets", "_vm_groups", "_read_groups", "_vm_values", "_metric_values")]
    for spy in spies:
        monkeypatch.setattr(vm_perf, spy._mock_wraps.__name__, spy)
    vcenter = _VCenter(2, 1)
    vcenter.samples["vm-3"][1] = [0]
    code, lines = run(vcenter)
    assert code == 0
    assert all(spy.called for spy in spies)
    assert vcenter.queried() == [["vm-1", "vm-2"], ["vm-3"]]
    assert _starting(lines, "[8-6] vms visible=3 eligible=3 unknown=0 limit=10 selected=3 truncated=no seconds=")
    assert _starting(lines, "[8-5] query size=50 planned=2 capped=0 sent=2 failed=0 errors=- unsent=0 ")
    assert _starting(lines, "[8-5] query_ms size=50 first=")
    assert int(re.search(r"min=(\d+)", _starting(lines, "[8-5] response_json_bytes size=50 "))[1]) > 100
    for expected in (
        "[3.3-7] vcenter version=8.0.3 api_version=8.0.3.0",
        "[8-6] selected_vms readable=3 no_host=0 disconnected_host=0 unreadable_host=0 no_vcpu=0 hosts=2",
        "[8-5] query_vms size=50 min=1 median=2 max=2 total=3",
        "[8-5] response size=50 series=15 samples=20",
        "[8-6] metrics vms=3 of4=3 of3=0 of2=0 of1=0 of0=0 absent=0",
        "[8-6] counter name=cpu.ready defined=yes value=3 positive=2 zero=1 missing=0 no_vcpu=0"
        " unused_instance=0 only_minus_one=0 no_sample=0 no_series=0",
        "[8-6] counter name=mem.vmmemctl defined=yes value=3 positive=0 zero=3 missing=0 no_vcpu=0"
        " unused_instance=0 only_minus_one=0 no_sample=0 no_series=0",
        # 50 台の組と同じになる組は、もう一度送らない。
        "[8-5] query size=10 planned=0（size=50 の組と同じなので送らない。VM の数は size=50 の query_vms を見る）",
        "[8-5] query size=200 planned=0（size=50 の組と同じなので送らない。VM の数は size=50 の query_vms を見る）",
        "[8-3] session_after_reconnect=kept",
        "[3.3-5] verdict=ok truncated=no selected=3 confirmed=3 largest_query_vms=2",
    ):
        assert expected in lines
    assert _starting(lines, "[8-3] logout ok ")


def test_the_requests_are_the_same_as_the_app(run):
    probed, app = _VCenter(55, 2), _VCenter(55, 2)
    run(probed, "56")
    reading = vm_perf.sample_host_top_vms(
        vim.ServiceInstance("ServiceInstance", app), {"vm_metrics_enabled": True, "vm_metrics_limit": 56},
        vcenter_id="vc", warnings=datastore_latency.RepeatedWarnings())
    requests = [
        [xml for name, _, xml in vcenter.calls if name == "QueryStats" and b"VirtualMachine" in xml]
        for vcenter in (probed, app)]
    assert reading.truncated and len(requests[1]) == 3
    assert requests[0][:3] == requests[1]


def test_group_sizes_are_compared_by_host_without_repeating_a_group(run):
    vcenter = _VCenter(60, 3)
    code, lines = run(vcenter, "200")
    assert code == 0
    # 50 の組を先に全部読む。10 の組は 6 つ（51〜60 台目は 50 の組と同じなので 5 つ）、200 の組は 60 台が 1 つ。
    assert vcenter.sizes() == [50, 10, 3, *[10] * 5, 60]
    assert "[8-5] query_vms size=10 min=10 median=10 max=10 total=50" in lines
    assert "[8-5] query_vms size=200 min=60 median=60 max=60 total=60" in lines
    # 同じ VM を、組の大きさの数だけ重ねて数えない。
    assert _starting(lines, "[8-6] metrics vms=63 of4=63 ")
    assert _starting(lines, "[3.3-5] verdict=ok ").endswith("largest_query_vms=60")


@pytest.mark.parametrize(("limit", "truncated", "selected"), [
    ("2", "yes", ["vm-1", "vm-2"]), ("3", "no", ["vm-1", "vm-2", "vm-3"]), ("4", "no", ["vm-1", "vm-2", "vm-3"]),
], ids=["over", "exact", "under"])
def test_the_limit_selects_like_the_app_and_says_whether_it_cut(run, limit, truncated, selected):
    vcenter = _VCenter(5)
    vcenter.values |= {("vm-4", "runtime.powerState"): "poweredOff", ("vm-5", "summary.config.template"): True}
    code, lines = run(vcenter, limit)
    assert code == 0
    assert vcenter.queried() == [selected]
    assert _starting(lines, f"[8-6] vms visible=5 eligible=3 unknown=0 limit={limit} selected={len(selected)}"
                     f" truncated={truncated} ")
    assert _starting(lines, f"[3.3-5] verdict=ok truncated={truncated} selected={len(selected)} ")


def test_the_number_of_queries_is_capped_and_unread_vms_are_not_ok(run):
    vcenter = _VCenter(*[1] * 90, 11)
    code, lines = run(vcenter, "101")
    assert code == 0
    assert len(vcenter.sizes()) == 80 + 2
    assert _starting(lines, "[8-5] query size=50 planned=80 capped=21 sent=80 ")
    assert _starting(lines, "[3.3-5] verdict=unverified truncated=no selected=101 confirmed=80 ")
    crowded = _VCenter(150)
    run(crowded, "150")
    assert crowded.sizes() == [50] * 3 + [10] * 10 + [150]


@pytest.mark.parametrize("values", [None, [], [-1, -1]], ids=["no_series", "no_sample", "only_minus_one"])
@pytest.mark.parametrize("counter", [1, 6, 7, 8, 9], ids=["ready", "balloon", "swapped", "read", "write"])
@pytest.mark.parametrize(("everywhere", "verdict"), [(True, "no_value"), (False, "partial")], ids=["all", "one"])
def test_one_missing_metric_is_not_ok(run, request, values, counter, everywhere, verdict):
    vcenter = _VCenter(2)
    for moid in vcenter.vms[:2 if everywhere else 1]:
        if values is None:
            del vcenter.samples[moid][counter]
        else:
            vcenter.samples[moid][counter] = values
    code, lines = run(vcenter)
    assert code == 1 and _verdict(lines) == verdict
    line = _starting(lines, "[8-6] counter name=" + ".".join(COUNTERS[counter][:2]) + " ")
    missing = 2 if everywhere else 1
    reason = "no_series" if values is None else "no_sample" if values == [] else "only_minus_one"
    assert f" value={2 - missing} " in line and f" missing={missing} " in line and f" {reason}={missing}" in line
    # ディスクは、片方だけでもアプリの行はできる。行の数は、アプリと同じ数え方で出す。
    rows = 2 if counter in (8, 9) else 2 - missing
    assert _starting(lines, f"[8-6] metrics vms=2 of4={rows} of3={2 - rows} ")


def test_vcsim_answers_are_called_no_value(run):
    """vcsim は CPU Ready とスワップだけを返す（計画書 1.6）。"""
    vcenter = _VCenter(1)
    vcenter.samples["vm-1"] = {1: [5], 6: [], 7: [5], 8: [], 9: []}
    code, lines = run(vcenter)
    assert code == 1 and _verdict(lines) == "no_value"
    assert "[8-6] metrics vms=1 of4=0 of3=0 of2=1 of1=0 of0=0 absent=0" in lines


def test_an_undefined_counter_is_no_value(run, monkeypatch):
    monkeypatch.delitem(COUNTERS, 6)
    code, lines = run(_VCenter(1))
    assert code == 1 and _verdict(lines) == "no_value"
    assert _starting(lines, "[8-6] counter name=mem.vmmemctl defined=no value=0 ")


def test_no_counter_at_all_is_not_called_unverified(run, monkeypatch):
    for counter in ALL:
        monkeypatch.delitem(COUNTERS, counter)
    vcenter = _VCenter(1)
    code, lines = run(vcenter)
    assert code == 1 and _verdict(lines) == "no_value" and vcenter.sizes() == []


def test_a_vm_missing_from_the_answer_is_counted(run):
    vcenter = _VCenter(2)
    del vcenter.samples["vm-2"]
    code, lines = run(vcenter)
    assert code == 1 and _verdict(lines) == "partial"
    assert "[8-6] metrics vms=2 of4=1 of3=0 of2=0 of1=0 of0=1 absent=1" in lines


@pytest.mark.parametrize(("path", "value", "field", "code", "verdict"), [
    (("vm-1", "runtime.host"), None, "no_host=1", 1, "failed"),
    (("host-1", "summary.quickStats"), None, "unreadable_host=1", 1, "failed"),
    (("host-1", "runtime.connectionState"), "disconnected", "disconnected_host=1", 0, "unverified"),
    (("vm-1", "config.hardware.numCPU"), None, "no_vcpu=1", 1, "partial"),
    (("vm-1", "runtime.powerState"), None, "readable=1", 1, "failed"),
    (("vm-1", "summary.config.template"), None, "readable=1", 1, "failed"),
], ids=["no-host", "unreadable-host", "disconnected-host", "no-vcpu", "no-power", "no-template"])
def test_an_unconfirmed_vm_is_never_ok(run, path, value, field, code, verdict):
    vcenter = _VCenter(1, 1)
    vcenter.values[path] = value
    found, lines = run(vcenter)
    assert (found, _verdict(lines)) == (code, verdict)
    assert f" {field}" in _starting(lines, "[8-6] selected_vms ")
    if field == "readable=1":
        assert _starting(lines, "[8-6] vms visible=2 eligible=1 unknown=1 ")


@pytest.mark.parametrize(("hosts", "vms", "hidden", "code", "verdict"), [
    ([], 0, False, 0, "unverified"), ([0], 0, False, 0, "unverified"), ([1], 1, "all", 0, "unverified"),
    # 権限が無くて、VM の載るホストの 1 台だけが見えない。
    ([1, 1], 2, "one", 1, "failed"),
], ids=["nothing", "no-vm", "no-host", "one-hidden-host"])
def test_nothing_to_check_ends_normally(run, hosts, vms, hidden, code, verdict):
    vcenter = _VCenter(*hosts)
    if hidden:
        vcenter.hosts = vcenter.hosts[1:]
    found, lines = run(vcenter)
    assert (found, _verdict(lines)) == (code, verdict)
    assert _starting(lines, f"[8-6] vms visible={vms} ") and _starting(lines, "[8-3] logout ok ")


@pytest.mark.parametrize("sizes", [(50,), (10,), (60,)], ids=["app-size", "small", "large"])
def test_a_failed_query_fails_and_the_rest_is_still_read(run, sizes):
    vcenter = _VCenter(60)

    def reject(moids):
        if len(moids) in sizes and "vm-1" in moids:
            raise vmodl.fault.ManagedObjectNotFound(obj=vim.VirtualMachine("vm-1"), msg="secret 倉庫\nvm-1")

    vcenter.on_query = reject
    code, lines = run(vcenter, "60")
    assert code == 1 and _verdict(lines) == "failed"
    assert vcenter.sizes() == [50, 10, *[10] * 5, 60]
    size = {50: 50, 10: 10, 60: 200}[sizes[0]]
    assert " failed=1 errors=vmodl.fault.ManagedObjectNotFound:1 unsent=0 " in _starting(lines, f"[8-5] query size={size} ")
    assert _starting(lines, f"[8-6] metrics vms={10 if size == 50 else 60} ")


@pytest.mark.parametrize("error", [
    TimeoutError("secret"), ConnectionResetError("secret"), vim.fault.NotAuthenticated(msg="secret"),
], ids=["timeout", "connection-reset", "not-authenticated"])
@pytest.mark.parametrize("step", ["interval", "query"])
def test_no_more_queries_are_sent_after_a_fatal_error(run, error, step):
    vcenter = _VCenter(1, 1, 1)
    if step == "interval":
        vcenter._QueryProviderSummary = _reject(error)
    else:
        vcenter.on_query = _reject(error)
    code, lines = run(vcenter)
    assert code == 1
    assert _starting(lines, f"== 中止 {type(error).__name__} stage={'intervals' if step == 'interval' else 'vm_query'}。")
    sent = [sum(name == wanted for name, _, _ in vcenter.calls) for wanted in ("QueryProviderSummary", "QueryStats")]
    assert sent == ([1, 0] if step == "interval" else [3, 1])
    if step == "query":
        assert _starting(lines, "[8-5] query size=50 planned=3 capped=0 sent=1 failed=1 ").count("unsent=2") == 1
    assert _starting(lines, "[8-3] logout ok ")


def test_an_interval_that_is_refused_falls_back_like_the_app(run):
    vcenter = _VCenter(1)
    vcenter._QueryProviderSummary = _reject(vim.fault.NoPermission(privilegeId="secret", msg="secret"))
    code, lines = run(vcenter)
    assert code == 0
    assert _starting(lines, "[8-5] intervals hosts=1 failed=1 errors=vim.fault.NoPermission:1 ")


def test_the_queries_end_with_the_budget_of_the_app(run, monkeypatch):
    """本体と同じく、予算の終わりの 30 秒前に読み終える。"""
    vcenter, now, ends = _VCenter(1, 1), [1000.0], []
    for module in (vm_perf, probe_perf):
        monkeypatch.setattr(module, "monotonic", lambda: now[0])
    read = vm_perf._read_groups
    monkeypatch.setattr(vm_perf, "_read_groups", lambda *args: ends.append(args[3]) or read(*args))

    def slow(moids):
        now[0] += 210

    vcenter.on_query = slow
    code, lines = run(vcenter)
    assert code == 1 and _verdict(lines) == "failed"
    assert ends[0] == 1210
    assert _starting(lines, "[8-5] query size=50 planned=2 capped=0 sent=1 failed=0 errors=- unsent=1 ")
    assert "[8-5] vm_read seconds=210.000 limit_seconds=210.0" in lines


@pytest.mark.parametrize(("session", "status"), [
    (lambda vcenter: Obj(key=f"secret-session-{len(vcenter.dropped)}"), "changed"),
    (lambda vcenter: None if vcenter.dropped else Obj(key="secret-session"), "lost"),
], ids=["changed", "lost"])
def test_a_login_that_did_not_continue_is_not_ok(run, session, status):
    vcenter = _VCenter(1)
    vcenter._currentSession = lambda mo, args: session(vcenter)
    code, lines = run(vcenter)
    assert code == 1 and _verdict(lines) == "session_not_kept"
    assert f"[8-3] session_after_reconnect={status}" in lines


@pytest.mark.parametrize("stage", ["properties", "perf_counters"])
def test_a_failed_stage_is_named_before_logging_out(run, stage):
    vcenter = _VCenter(1)
    fault = _reject(vim.fault.NoPermission(privilegeId="secret", msg="secret 倉庫\nvm-1"))
    if stage == "properties":
        vcenter.on_request = {"summary.quickStats": fault}
    else:
        vcenter._perfCounter = fault
    code, lines = run(vcenter)
    assert code == 1
    assert _starting(lines, f"== 中止 vim.fault.NoPermission stage={stage}。")
    assert _starting(lines, "[8-3] logout ok ")


def test_a_failed_logout_and_an_interrupt_keep_the_printed_lines(run):
    vcenter = _VCenter(1)
    vcenter._Logout = _reject(vmodl.fault.SystemError(msg="secret"))
    code, lines = run(vcenter)
    assert code == 1 and _verdict(lines) == "ok"
    interrupted = _VCenter(60)
    interrupted.on_query = lambda moids: _reject(KeyboardInterrupt())() if moids == interrupted.vms else None
    code, lines = run(interrupted, "60")
    assert code == 130
    assert _starting(lines, "[8-6] metrics vms=60 of4=60 ") and _starting(lines, "[8-5] query_ms size=10 ")


@pytest.mark.parametrize("options", [
    ["--vms", "0"], ["--vms", "2001"], ["--vms", "many"], ["--vms", "--datastores"],
], ids=["zero", "too-many", "word", "both"])
def test_a_wrong_choice_is_refused_before_connecting(monkeypatch, capsys, options):
    connect = Mock()
    monkeypatch.setattr(probe_perf, "_connect", connect)
    with pytest.raises(SystemExit) as stopped:
        probe_perf.main(["lab", *options])
    assert stopped.value.code == 2 and not connect.called
    assert "--vms" in capsys.readouterr().err
