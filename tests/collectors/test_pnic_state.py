"""物理 NIC のリンクの読み取りと正規化を試験する（Issue #567 の PR C1b）。値の見本は pnic_samples だけに置く。"""

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl

from tests.fixtures.pnic_samples import SAMPLES, link, pnic, pnic_array
from vcenter_event_assistant.collectors import pnic_state
from vcenter_event_assistant.collectors.pnic_state import (
    PnicReadMissing,
    PnicReadTimeout,
    normalize_pnics,
    read_host_pnics,
)

PC = vmodl.query.PropertyCollector
PATH = "config.network.pnic"
FOREVER = float("inf")


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda sample: f"{sample.origin}-{sample.id}")
def test_samples_are_normalized(sample):
    assert normalize_pnics(sample.pnics) == sample.expected


def content_of(*bad, error=KeyError("x"), silent=()):
    """``bad`` のホストを含む要求が ``error`` になり、``silent`` のホストが missingSet を返す偽の接続。"""

    def retrieve(*, specSet, options):
        moids = [item.obj._moId for item in specSet[0].objectSet]
        if set(bad) & set(moids):
            raise error
        return PC.RetrieveResult(objects=[
            PC.ObjectContent(
                obj=vim.HostSystem(moid),
                missingSet=[PC.MissingProperty(path=PATH, fault=vim.fault.NoPermission())] if moid in silent else [],
                propSet=[] if moid in silent else [
                    vmodl.DynamicProperty(name=PATH, val=pnic_array([pnic(now=link(10_000))]))])
            for moid in moids
        ])

    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = retrieve
    return Obj(propertyCollector=collector)


def sizes(content):
    return [len(call.kwargs["specSet"][0].objectSet) for call in
            content.propertyCollector.RetrievePropertiesEx.call_args_list]


def names(count):
    return [f"host-{index:03}" for index in range(count)]


def test_101_hosts_are_read_with_two_requests_for_exactly_one_path(serialize_retrieve_call):
    content, hosts = content_of(), names(101)
    read = read_host_pnics(content, hosts, deadline=FOREVER)
    assert sizes(content) == [100, 1]
    for call in content.propertyCollector.RetrievePropertiesEx.call_args_list:
        (spec,) = call.kwargs["specSet"]
        # 要求の全体: 計画書 2.4 の表の型とパスだけを、明示したホストから読む。
        assert [(prop.type, prop.pathSet) for prop in spec.propSet] == [
            (vim.HostSystem, ["config.network.pnic"])]
        assert not any(prop.all for prop in spec.propSet)
        assert {type(item.obj) for item in spec.objectSet} == {vim.HostSystem}
        # 1 組を 1 回の応答で受け取る（組ごとに往復 1 回）。
        assert call.kwargs["options"].maxObjects == 100
    assert b"<pathSet>config.network.pnic</pathSet>" in serialize_retrieve_call(content.propertyCollector)
    assert list(read.hosts) == hosts and (read.unread, read.reasons) == (0, ())


@pytest.mark.parametrize("bad", ["host-000", "host-057", "host-099"])
@pytest.mark.parametrize("error", [KeyError("x"), vmodl.fault.SystemError()], ids=["undecodable", "server-fault"])
def test_one_broken_host_never_costs_the_rest_of_its_batch(bad, error):
    """pyVmomi は応答の全体を先に解釈するので、1 台の値の異常が組の全体の例外になる。"""
    content, hosts = content_of(bad, error=error), names(150)
    read = read_host_pnics(content, hosts, deadline=FOREVER)
    assert [moid for moid in hosts if moid not in read.hosts] == [bad]
    assert (read.unread, read.reasons) == (1, (type(error).__name__.rsplit(".", 1)[-1],))
    # ほかの組を先に読み、絞り込みの読み直しは 14 回まで。
    assert sizes(content)[:3] == [100, 50, 50] and len(sizes(content)) <= 2 + 14


def test_rereads_stop_early_when_no_host_can_be_read():
    """どのホストも同じ理由で読めない環境では、離れた 5 台を 1 台ずつ試してやめる。"""
    content = content_of(*names(250), error=vim.fault.NoPermission())
    with pytest.raises(vim.fault.NoPermission):
        read_host_pnics(content, names(250), deadline=FOREVER)
    assert sizes(content) == [100, 100, 50, 1, 1, 1, 1, 1]
    tried = [call.kwargs["specSet"][0].objectSet[0].obj._moId for call in
             content.propertyCollector.RetrievePropertiesEx.call_args_list[3:]]
    assert tried == ["host-000", "host-062", "host-124", "host-186", "host-249"]


def test_rereads_are_limited_when_many_hosts_are_broken():
    bad = [moid for index, moid in enumerate(names(300)) if index % 3 == 1]
    content = content_of(*bad)
    read = read_host_pnics(content, names(300), deadline=FOREVER)
    assert len(sizes(content)) == 3 + pnic_state.PNIC_PROBE_HOSTS + pnic_state.PNIC_MAX_REREADS
    assert read.hosts and not set(bad) & set(read.hosts) and read.reasons == ("KeyError",)


@pytest.mark.parametrize("bad", [(0, 1, 2, 3), (0, 25, 49, 74, 98), (0,)], ids=["neighbors", "most-samples", "first"])
def test_a_few_broken_hosts_in_a_single_batch_cost_nobody_else(bad):
    hosts = names(100)
    content = content_of(*(hosts[index] for index in bad))
    read = read_host_pnics(content, hosts, deadline=FOREVER)
    assert set(hosts) - set(read.hosts) == {hosts[index] for index in bad}
    # 1 台だけの要求で失敗したホストは、もう読み直さない（後の組を巻き添えにしない）。
    requests = [[item.obj._moId for item in call.kwargs["specSet"][0].objectSet] for call in
                content.propertyCollector.RetrievePropertiesEx.call_args_list]
    for index, asked in enumerate(requests):
        assert len(asked) > 1 or not any(asked[0] in later for later in requests[index + 1:])


def test_a_host_that_answers_without_a_value_does_not_keep_the_failure_of_its_batch():
    read = read_host_pnics(content_of("host-001", silent={"host-002"}), names(4), deadline=FOREVER)
    assert (list(read.hosts), read.reasons) == (["host-000", "host-003"], ("KeyError", "値なし"))
    read = read_host_pnics(content_of("host-101", silent={"host-102"}), names(103), deadline=FOREVER)
    assert (read.unread, read.reasons) == (2, ("KeyError", "値なし"))


def test_hosts_left_when_the_rereads_run_out_are_counted_as_unread(monkeypatch):
    monkeypatch.setattr(pnic_state, "PNIC_MAX_REREADS", 1)
    monkeypatch.setattr(pnic_state, "PNIC_BATCH_SIZE", 4)
    read = read_host_pnics(content_of("host-007"), names(8), deadline=FOREVER)
    assert (list(read.hosts), read.unread, read.reasons) == (names(6), 2, ("KeyError",))


def test_a_reread_batch_leaves_no_trace_of_the_first_failure():
    """1 回だけの失敗なら、読み直しで全部読める。警告の理由にも残さない。"""
    content = content_of()
    retrieve = content.propertyCollector.RetrievePropertiesEx
    answer, failures = retrieve.side_effect, iter([KeyError("x")])

    def once(**kwargs):
        for error in failures:
            raise error
        return answer(**kwargs)

    retrieve.side_effect = once
    read = read_host_pnics(content, names(3), deadline=FOREVER)
    assert (len(read.hosts), read.unread, read.reasons) == (3, 0, ())


def test_only_unreadable_hosts_are_left_out(monkeypatch):
    """応答に無い・値が無い・空の配列・装置名が 1 つも無い・壊れた値のホストだけを、読めなかったとする。"""
    broken = Obj(device="vmnic0", linkSpeed=Obj(speedMb="fast"))
    monkeypatch.setattr(pnic_state, "_read_host_chunk", lambda *args, on_page, **kwargs: on_page([
        Obj(ref=Obj(_moId=moid), get={PATH: nics}.get)
        for moid, nics in {"ok": [pnic(now=link(1))], "none": None, "empty": [], "nameless": [pnic("")],
                           "broken": [broken]}.items()
    ]) or True)
    read = read_host_pnics(Obj(propertyCollector=None), ["ok", "none", "empty", "nameless", "broken", "absent"],
                           deadline=FOREVER)
    assert list(read.hosts) == ["ok"]
    assert (read.unread, read.reasons) == (5, ("TypeError", "値なし"))


def test_a_read_without_any_value_is_a_failure():
    """権限が無いと missingSet だけが返りうる。1 台も読めない回を成功にすると「記録中」に見える。"""
    with pytest.raises(PnicReadMissing):
        read_host_pnics(content_of(silent={"host-000"}), names(1), deadline=FOREVER)


def test_nothing_is_requested_after_the_deadline_or_without_hosts():
    content = content_of()
    with pytest.raises(PnicReadTimeout):
        read_host_pnics(content, names(1), deadline=0)
    assert read_host_pnics(content, [], deadline=0).hosts == {}
    with pytest.raises(PnicReadMissing):
        read_host_pnics(content, None, deadline=FOREVER)
    content.propertyCollector.RetrievePropertiesEx.assert_not_called()
