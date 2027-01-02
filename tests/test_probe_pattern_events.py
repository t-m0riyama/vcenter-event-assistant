"""再接続と失敗したタスクの確かめの道具（``scripts/probe_pattern_events.py``。Issue #575 の PR I）を試験する。

``main`` を、要求の直列化まで本物で流す偽の vCenter に当てる。名前・moid・本文・利用者の名前が、標準出力・
標準エラー・ログのどこにも出ないことを毎回確かめる。
"""

import asyncio
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl
from pyVmomi.VmomiSupport import UnknownManagedMethod
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from scripts import _probe_vcenter, probe_pattern_events as probe
from tests.fixtures.fake_vcenter import FakeVCenter
from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings import Settings

NOW = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)
LOST, CONNECTED, DISCONNECTED, FAILED, REMOVED, SHUTDOWN = (
    f"vim.event.Host{name}Event"
    for name in ("ConnectionLost", "Connected", "Disconnected", "ReconnectionFailed", "Removed", "Shutdown")
)
_PRIVATE = re.compile(r"secret|name-|倉庫|\b[a-z]+-\d+\b", re.IGNORECASE)
_READ_ONLY = {
    "RetrieveContent", "CreateContainerView", "RetrievePropertiesEx", "Destroy", "currentSession", "Logout",
    "CurrentTime", "CreateCollector", "ReadNext", "Remove",
}


def _ago(minutes):
    return NOW - timedelta(minutes=minutes)


def _event(kind, minutes, host="host-1", *, user="", key=1, reason="userRequest"):
    """``host`` が None なら、名前だけで参照の無いホスト。種別が pyVmomi の型でなければ EventEx にする。"""
    argument = vim.event.HostEventArgument(name="secret-esx")
    if host:
        argument.host = vim.HostSystem(host)
    common = dict(
        key=key, chainId=key, createdTime=_ago(minutes), userName=user, host=argument,
        fullFormattedMessage="secret message 倉庫", datacenter=vim.event.DatacenterEventArgument(
            name="secret-dc", datacenter=vim.Datacenter("datacenter-9")),
    )
    if kind in (DISCONNECTED, SHUTDOWN):
        common["reason"] = reason if kind == DISCONNECTED else "secret reason"
    typed = getattr(vim.event, kind.removeprefix("vim.event."), None)
    return typed(**common) if typed else vim.event.EventEx(
        eventTypeId=kind, objectId=host, objectType=vim.HostSystem, objectName="secret-esx", **common)


def _task(minutes, operation="VirtualMachine.relocate", vm="vm-7", *, canceled=False, locked=("vm",), key=1,
          reason=None, entity=True):
    refs = {"vm": vim.VirtualMachine(vm), "host": vim.HostSystem("host-3")}
    info = vim.TaskInfo(
        key=f"task-{key}", state="error", cancelled=canceled, cancelable=True, completeTime=_ago(minutes),
        queueTime=_ago(minutes + 1), startTime=_ago(minutes + 1), eventChainId=key, entityName="secret-vm",
        reason=reason or vim.TaskReasonUser(userName="secret-user"), locked=[refs[name] for name in locked],
        error=vmodl.fault.RequestCanceled(msg="secret") if canceled else vim.fault.NoDiskSpace(
            msg="secret fault", datastore="secret-ds", file="secret-file"),
    )
    if operation:
        info.descriptionId = operation
    if entity:
        info.entity = refs["vm"]
    return info


class _VCenter(FakeVCenter):
    """履歴のコレクタを、絞り込み・古い順・ページ分けまで真似る。"""

    def __init__(self, events=(), tasks=(), hosts=3):
        super().__init__(hosts)
        self.events, self.tasks = list(events), list(tasks)
        self.open, self.filters, self.reads = {}, [], 0
        self.on_read = lambda number: None
        # 型のあるイベントを、種別の絞り込みと照らすときの名前。
        self.type_name = lambda name: name

    def _RetrieveContent(self, mo, args):
        content = super()._RetrieveContent(mo, args)
        content.about = Obj(version="8.0.3", apiVersion="8.0.3.0", name="secret-about")
        content.eventManager = vim.event.EventManager("events", self)
        content.taskManager = vim.TaskManager("tasks", self)
        return content

    def _currentSession(self, mo, args):
        return Obj(key="secret-session")

    def _CurrentTime(self, mo, args):
        return NOW

    def _CreateCollector(self, mo, args):
        spec = args[0]
        self.filters.append(spec)
        moid = f"collector-{len(self.filters)}"
        if isinstance(mo, vim.TaskManager):
            found = sorted(
                (row for row in self.tasks if row.state in spec.state
                 and spec.time.beginTime <= row.completeTime <= spec.time.endTime), key=lambda row: row.completeTime)
            self.open[moid] = found
            return vim.TaskHistoryCollector(moid, self)
        self.open[moid] = sorted(
            (row for row in self.events if spec.time.beginTime <= row.createdTime <= spec.time.endTime
             and (not spec.eventTypeId or (
                 getattr(row, "eventTypeId", None) or self.type_name(type(row).__name__)) in spec.eventTypeId)
             and (not spec.entity or spec.entity.entity._moId == getattr(row.host.host, "_moId", None))),
            key=lambda row: (row.createdTime, row.key))
        return vim.event.EventHistoryCollector(moid, self)

    def _ReadNext(self, mo, args):
        self.reads += 1
        self.on_read(self.reads)
        rows = self.open[mo._moId]
        self.open[mo._moId] = rows[args[0]:]
        return rows[:args[0]]

    def _Remove(self, mo, args):
        del self.open[mo._moId]


@pytest.fixture
def run(monkeypatch, capsys, caplog):
    def call(vcenter, *args):
        async def lookup(*_):
            return VCenter(host="secret-vc", username="secret-user", password="secret-password")

        monkeypatch.setattr(probe, "_find_vcenter", lookup)
        monkeypatch.setattr(probe, "_connect", lambda *_: vim.ServiceInstance("ServiceInstance", vcenter))
        code = probe.main(["secret-vcenter", *args])
        captured = capsys.readouterr()
        assert not _PRIVATE.search(captured.out + captured.err), captured.out + captured.err
        assert caplog.records == []
        assert {name for name, _, _ in vcenter.calls} <= _READ_ONLY
        # vCenter に履歴のコレクタを残さない。
        assert vcenter.open == {}
        return code, captured.out.splitlines()

    return call


def _line(lines, prefix):
    found = [line for line in lines if line.startswith(prefix)]
    assert len(found) == 1, (prefix, lines)
    return found[0]


def _verdicts(lines):
    found = (re.match(r"\[(\S+)\] verdict=(\S+) ", line) for line in lines)
    return {match[1]: match[2] for match in found if match}


def _reject(error):
    def answer(*_):
        raise error

    return answer


def test_reconnects_are_paired_by_host_and_measured(run, monkeypatch):
    spy = Mock(wraps=probe.normalize_event)
    monkeypatch.setattr(probe, "normalize_event", spy)
    code, lines = run(_VCenter([
        _event(LOST, 600), _event(CONNECTED, 598),
        _event(LOST, 500, "host-2"), _event(FAILED, 480, "host-2"), _event(CONNECTED, 460, "host-2"),
        _event(CONNECTED, 400, "host-3"),
    ]), "--reconnect", "--days", "3")
    assert code == 0
    assert spy.called
    assert f"[8-1] event type={LOST} count=2 host_moid=2" in lines
    assert ("[8-1] episodes start=vim.event.HostConnectionLostEvent total=2 reconnected=2 removed=0 no_event=0"
            " still_down=0 waiting=0 unknown=0 repeated_starts=0") in lines
    assert ("[8-1] reconnect_seconds start=vim.event.HostConnectionLostEvent min=120 median=2400 max=2400 over_30min=1"
            ) in lines
    assert f"[8-1] next start={LOST} next={FAILED} count=1" in lines
    assert f"[8-1] next start={LOST} next={CONNECTED} count=1" in lines
    assert "[1.5] role type=vim.event.HostConnectionLostEvent role=host entity_type=HostSystem count=2" in lines
    assert "[8-2] connected_without_start=1 max_hosts_in_60s=1" in lines
    assert _verdicts(lines) == {
        "8-1": "確かめられた", "8-2a": "該当なし", "8-2b": "該当なし", "8-2c": "判断できない", "8-3": "該当なし"}


@pytest.mark.parametrize("prefix", ["", "vim.event."], ids=["full-name", "short-name"])
def test_both_forms_of_the_type_filter_find_the_events(run, prefix):
    """vcsim は接頭辞の無い名前だけを照合する。実機は未確認なので、両方を渡す。"""
    vcenter = _VCenter([_event(LOST, 60), _event(CONNECTED, 59)])
    vcenter.type_name = lambda name: name.removeprefix(prefix)
    _, lines = run(vcenter, "--reconnect")
    assert _verdicts(lines)["8-1"] == "確かめられた"


@pytest.mark.parametrize("option", ["--reconnect", "--task-failures"])
def test_nothing_found_is_never_called_confirmed(run, option):
    code, lines = run(_VCenter(), option)
    assert code == 0
    assert set(_verdicts(lines).values()) == {"該当なし"}


@pytest.mark.parametrize("option", ["--reconnect", "--task-failures"])
def test_nothing_read_before_a_failure_is_not_called_absent(run, option):
    vcenter = _VCenter()
    vcenter.on_read = _reject(vim.fault.NoPermission(msg="secret", privilegeId="secret", object=vim.Folder("group-1")))
    code, lines = run(vcenter, option)
    assert code == 1
    assert set(_verdicts(lines).values()) == {"判断できない"}
    assert sum(" stopped_by=vim.fault.NoPermission " in line for line in lines) == 1


@pytest.mark.parametrize(("events", "down", "outcome", "verdict"), [
    ([_event(LOST, 60)], False, "no_event", "違った"),
    ([_event(LOST, 60)], True, "still_down", "判断できない"),
    ([_event(LOST, 10)], False, "waiting", "判断できない"),
    ([_event(LOST, 60, "host-9")], False, "unknown", "判断できない"),
    ([_event(LOST, 60), _event(REMOVED, 50)], False, "removed", "判断できない"),
    # 参照の無い再接続は、どのホストのものか分からない。
    ([_event(LOST, 60), _event(CONNECTED, 50, None)], False, "unknown", "判断できない"),
], ids=["connected-now", "still-down", "just-now", "invisible-host", "removed", "reconnect-without-moid"])
def test_a_missing_reconnect_is_judged_with_the_current_state(run, events, down, outcome, verdict):
    vcenter = _VCenter(events)
    if down:
        vcenter.disconnected.add("host-1")
    _, lines = run(vcenter, "--reconnect")
    assert sum(line.startswith(f"[8-1] next start={LOST} next=") for line in lines) == 1
    assert (f"[8-1] next start={LOST} next=none count=1" in lines) == (outcome != "removed")
    assert f" {outcome}=1 " in _line(lines, f"[8-1] episodes start={LOST} total=1 ")
    assert _verdicts(lines)["8-1"] == verdict


def test_an_unread_state_does_not_prove_a_missing_reconnect(run):
    vcenter = _VCenter([_event(LOST, 60)])
    vcenter.on_request = {"runtime.connectionState": _reject(vmodl.query.InvalidProperty(name="secret"))}
    code, lines = run(vcenter, "--reconnect")
    assert code == 1
    assert _line(lines, "[read] what=host_state vmodl.query.InvalidProperty ")
    assert _verdicts(lines)["8-1"] == "判断できない"


_NORMAL = [_event(LOST, 900, "host-3"), _event(CONNECTED, 899, "host-3")]
_MANUAL = [_event(DISCONNECTED, 800, "host-3"), _event(CONNECTED, 799, "host-3")]
_RESTART = [_event(SHUTDOWN, 701, "host-3"), _event(LOST, 700, "host-3"), _event(CONNECTED, 690, "host-3")]


@pytest.mark.parametrize(("first", "second", "repeated", "automatic", "manual"), [
    (LOST, LOST, 1, "判断できない", "確かめられた"), (DISCONNECTED, DISCONNECTED, 1, "確かめられた", "判断できない"),
    (DISCONNECTED, LOST, 1, "判断できない", "判断できない"),
    # 切れたままのホストを、手動で切り離しただけ。
    (LOST, DISCONNECTED, 0, "判断できない", "確かめられた"),
], ids=["lost-lost", "manual-manual", "manual-lost", "lost-manual"])
def test_only_a_manual_disconnect_follows_without_a_recovery(run, first, second, repeated, automatic, manual):
    _, lines = run(_VCenter([*_NORMAL, *_MANUAL, _event(first, 220), _event(second, 200), _event(CONNECTED, 199)]), "--reconnect")
    assert _line(lines, f"[8-1] episodes start={first} ").endswith(f" repeated_starts={repeated}")
    assert (_verdicts(lines)["8-1"], _verdicts(lines)["8-2a"]) == (automatic, manual)


@pytest.mark.parametrize("normal", [[], _NORMAL + _MANUAL + _RESTART], ids=["alone", "with-normal-ones"])
@pytest.mark.parametrize("kind", [LOST, DISCONNECTED])
def test_a_start_without_a_moid_leaves_the_reconnects_undecided(run, kind, normal):
    _, lines = run(_VCenter([*normal, _event(kind, 300, None)]), "--reconnect")
    for item in ("8-1", "8-2a", "8-2b"):
        assert _verdicts(lines)[item] == "判断できない"
        assert " without_moid=1 " in _line(lines, f"[{item}] verdict=")


@pytest.mark.parametrize(("doubtful", "shown"), [
    ([_event(LOST, 600), _event(DISCONNECTED, 300), _event(CONNECTED, 299)], " detached=1 "),
    ([_event(DISCONNECTED, 600), _event(LOST, 300), _event(CONNECTED, 299)], " detached=1 "),
    ([_event(LOST, 600), _event(REMOVED, 300)], " removed=1 "),
], ids=["manual-disconnect-later", "lost-after-manual", "removed-later"])
def test_an_episode_that_may_have_recovered_silently_blocks_the_automatic_one(run, doubtful, shown):
    """間に再接続のイベントなしで復旧していたかもしれない回は、正常な回が別にあっても黙って外さない。"""
    _, lines = run(_VCenter(_NORMAL + doubtful), "--reconnect")
    assert _verdicts(lines)["8-1"] == "判断できない"
    assert shown in _line(lines, "[8-1] verdict=")


def test_a_detached_episode_without_a_reconnect_is_not_an_automatic_failure(run):
    _, lines = run(_VCenter([_event(LOST, 600), _event(DISCONNECTED, 300)]), "--reconnect")
    assert (_verdicts(lines)["8-1"], _verdicts(lines)["8-2a"]) == ("判断できない", "違った")


@pytest.mark.parametrize(("item", "starts"), [
    ("8-1", [LOST]), ("8-2a", [DISCONNECTED]), ("8-2b", [SHUTDOWN, LOST]),
], ids=["automatic", "manual", "restart"])
@pytest.mark.parametrize(("seconds", "normal", "verdict", "late"), [
    (1800, [], "確かめられた", 0), (1801, [], "判断できない", 1), (1801, _NORMAL + _MANUAL + _RESTART, "確かめられた", 1),
], ids=["30-minutes", "just-over", "with-normal-ones"])
def test_a_late_reconnect_is_shown_but_not_counted(run, item, starts, seconds, normal, verdict, late):
    events = [_event(kind, 600) for kind in starts] + [_event(CONNECTED, 600 - seconds / 60)]
    _, lines = run(_VCenter(normal + events), "--reconnect")
    assert _verdicts(lines)[item] == verdict
    assert f" over_30min={late} " in _line(lines, f"[{item}] verdict=")


@pytest.mark.parametrize("events", [
    [_event(SHUTDOWN, 300), _event(CONNECTED, 290)],
    [_event(SHUTDOWN, 300), _event(LOST, 260), _event(CONNECTED, 250)],
    [_event(SHUTDOWN, 300)], [_event(SHUTDOWN, 300, None)],
    [_event(LOST, 300), _event(SHUTDOWN, 200), _event(CONNECTED, 190)],
], ids=["no-disconnect", "forty-minutes-before", "nothing-after", "without-moid", "long-after-the-disconnect"])
@pytest.mark.parametrize("normal", [[], _RESTART], ids=["alone", "with-a-normal-one"])
def test_a_shutdown_without_an_episode_is_undecided(run, events, normal):
    _, lines = run(_VCenter(normal + events), "--reconnect")
    assert _verdicts(lines)["8-2b"] == "判断できない"
    assert " unlinked_shutdowns=1 " in _line(lines, "[8-2b] verdict=")


def test_an_unknown_episode_blocks_the_confirmation(run):
    _, lines = run(_VCenter([*_NORMAL, _event(LOST, 300, "host-9")]), "--reconnect")
    assert _verdicts(lines)["8-1"] == "判断できない"
    assert " unknown=1 " in _line(lines, "[8-1] verdict=")


@pytest.mark.parametrize(("events", "noted"), [([], True), ([_event(CONNECTED, 9)], True), (_NORMAL, False)],
                         ids=["nothing", "no-start", "with-a-start"])
def test_no_starts_come_with_a_note_about_the_filter(run, events, noted):
    _, lines = run(_VCenter(events), "--reconnect")
    notes = [line for line in lines if line.startswith("[8-1] note ")]
    assert (["絞り込み" in line for line in notes]) == [True] * noted


def test_a_disconnect_that_no_user_asked_for_is_not_manual(run):
    _, lines = run(_VCenter([
        _event(DISCONNECTED, 300, reason="agentUpgrade"), _event(CONNECTED, 299),
        _event(DISCONNECTED, 200, reason="secret-reason"), _event(CONNECTED, 199)]), "--reconnect")
    assert "[8-2] disconnected reason=agentUpgrade count=1" in lines
    assert "[8-2] disconnected reason=other count=1" in lines
    assert (_verdicts(lines)["8-1"], _verdicts(lines)["8-2a"]) == ("該当なし", "該当なし")


def test_repeated_disconnects_are_one_episode_and_block_the_confirmation(run):
    """切断が、間に再接続の無いまま 2 回続くと、1 回目の復旧で再接続が出なかったのかもしれない。"""
    _, lines = run(_VCenter([_event(LOST, 300), _event(LOST, 200), _event(CONNECTED, 199)]), "--reconnect")
    assert _line(lines, f"[8-1] episodes start={LOST} total=1 reconnected=1 ").endswith(" repeated_starts=1")
    assert f"[8-1] next start={LOST} next={LOST} count=1" in lines
    assert " min=6060 " in _line(lines, "[8-1] reconnect_seconds ")
    assert _verdicts(lines)["8-1"] == "判断できない"


def test_a_reconnect_by_a_user_is_not_an_automatic_recovery(run):
    events = [_event(LOST, 300), _event(CONNECTED, 290, user="secret-user")]
    _, lines = run(_VCenter(events), "--reconnect")
    assert f"[8-1] reconnected_by start={LOST} user=yes count=1" in lines
    assert _verdicts(lines)["8-1"] == "判断できない"


def test_manual_and_restart_reconnects_have_their_own_verdicts(run):
    _, lines = run(_VCenter([
        _event(DISCONNECTED, 300, user="secret-user"), _event(CONNECTED, 299, user="secret-user"),
        _event(SHUTDOWN, 202, "host-2"), _event(LOST, 200, "host-2"), _event(CONNECTED, 190, "host-2"),
        # 停止のイベントは、次の切断の理由にしない。
        _event(LOST, 185, "host-2"), _event(CONNECTED, 184, "host-2"),
    ]), "--reconnect")
    assert " episodes=1 " in _line(lines, "[8-2b] verdict=")
    assert _verdicts(lines) == {
        "8-1": "確かめられた", "8-2a": "確かめられた", "8-2b": "確かめられた", "8-2c": "判断できない", "8-3": "該当なし"}


@pytest.mark.parametrize(("hosts", "verdict"), [
    (["host-1"], "確かめられた"), (["host-1", None], "違った"), ([None], "違った"),
], ids=["with-moid", "one-without", "without-moid"])
def test_a_removed_host_needs_its_moid(run, hosts, verdict):
    _, lines = run(_VCenter([_event(REMOVED, 60, host) for host in hosts]), "--reconnect")
    assert _verdicts(lines)["8-3"] == verdict


def test_events_around_an_episode_show_types_that_were_not_asked_for(run):
    vcenter = _VCenter([
        _event(LOST, 100, key=1), _event("esx.audit.host.boot", 98, key=2), _event(CONNECTED, 97, key=3),
        _event("com.secret.plugin-01", 97, key=4), _event("esx.problem.secret-01", 97, key=5),
        _event("esx.audit.host.boot", 97, "host-2", key=6),
    ])
    code, lines = run(vcenter, "--reconnect")
    assert code == 0
    around = _line(lines, "[8-2] episode n=1 minutes_ago=100 ")
    assert f"start={LOST} outcome=reconnected seconds=180 shutdown=no user=no truncated=no" in around
    assert "esx.audit.host.boot*1@+120s" in around and f"{CONNECTED}*1@+180s" in around
    assert "shape:xxx.xxxxxx.xxxxxx-xx*1@+180s" in around
    asked = vcenter.filters[1]
    assert (asked.entity.entity._moId, asked.entity.recursion, list(asked.eventTypeId)) == ("host-1", "self", [])


def test_episodes_read_around_are_limited_to_the_newest(run, monkeypatch):
    monkeypatch.setattr(probe, "_MAX_EPISODES", 2)
    events = [event for start in (900, 600, 300) for event in (_event(LOST, start), _event(CONNECTED, start - 1))]
    _, lines = run(_VCenter(events), "--reconnect")
    assert [line.split()[3] for line in lines if line.startswith("[8-2] episode n=")] == [
        "minutes_ago=300", "minutes_ago=600"]
    assert _line(lines, "[8-2] around ").startswith("[8-2] around episodes=3 read=2 limit=2 failed=0 stopped_by=-")


def test_an_episode_without_a_reconnect_is_read_around_first(run, monkeypatch):
    monkeypatch.setattr(probe, "_MAX_EPISODES", 2)
    events = [event for start in (300, 200, 100) for event in (
        _event(LOST, start, "host-2"), _event(CONNECTED, start - 1, "host-2"))]
    _, lines = run(_VCenter([_event(LOST, 900), *events]), "--reconnect")
    assert [line.split()[3] for line in lines if line.startswith("[8-2] episode n=")] == [
        "minutes_ago=900", "minutes_ago=100"]


@pytest.mark.parametrize(("seconds", "read", "stopped"), [(0, 0, "time_limit"), (60, 1, "TimeoutError")],
                         ids=["no-time-left", "fatal-error"])
def test_reading_around_stops_without_changing_the_verdict(run, monkeypatch, seconds, read, stopped):
    monkeypatch.setattr(probe, "_AROUND_SECONDS", seconds)
    vcenter = _VCenter(_NORMAL + _MANUAL)
    # 最初の読み取りは、行と空のページの 2 回。
    vcenter.on_read = lambda number: number > 2 and _reject(TimeoutError("secret"))()
    code, lines = run(vcenter, "--reconnect")
    assert code == 0
    assert f" read={read} " in _line(lines, "[8-2] around ") and f" stopped_by={stopped} " in _line(lines, "[8-2] around ")
    assert _verdicts(lines)["8-1"] == "確かめられた"


def test_nothing_is_read_around_after_a_fatal_error(run):
    vcenter = _VCenter(_NORMAL)
    vcenter.on_read = lambda number: number > 1 and _reject(TimeoutError("secret"))()
    _, lines = run(vcenter, "--reconnect")
    assert _line(lines, "[8-2] around ") == "[8-2] around skipped stopped_by=TimeoutError"
    assert len(vcenter.filters) == 1


@pytest.mark.parametrize("option", ["--reconnect", "--task-failures"])
def test_a_collector_that_cannot_be_removed_fails(run, option):
    vcenter = _VCenter()

    def remove(mo, args):
        vcenter.open.clear()
        raise vmodl.fault.SystemError(msg="secret")

    vcenter._Remove = remove
    code, lines = run(vcenter, option)
    assert code == 1
    assert sum(line.endswith(" destroy=vmodl.fault.SystemError") for line in lines) == 1


def test_a_removed_managed_object_does_not_stop_the_other_episodes(run):
    vcenter = _VCenter([
        _event(LOST, 300), _event(CONNECTED, 299), _event(LOST, 100, "host-2"), _event(CONNECTED, 99, "host-2")])
    create = vcenter._CreateCollector

    def answer(mo, args):
        if args[0].entity and args[0].entity.entity._moId == "host-2":
            raise vmodl.fault.ManagedObjectNotFound(obj=vim.HostSystem("host-2"), msg="secret")
        return create(mo, args)

    vcenter._CreateCollector = answer
    code, lines = run(vcenter, "--reconnect")
    assert code == 0
    assert _line(lines, "[8-2] episode n=1 ").endswith(" unread vmodl.fault.ManagedObjectNotFound")
    assert _line(lines, "[8-2] episode n=2 ")
    assert " failed=1 " in _line(lines, "[8-2] around ")


def test_the_row_limit_is_shown_and_the_unread_side_is_unknown(run, monkeypatch):
    """読み残すのは新しい側なので、上限で切れた後の再接続は「無い」と言えない。"""
    monkeypatch.setattr(probe, "_MAX_PAGES", 1)
    vcenter = _VCenter(
        [_event(FAILED, 900, "host-2", key=key) for key in range(1, 500)]
        + [_event(LOST, 800, key=600), _event(SHUTDOWN, 700, "host-2", key=601), _event(CONNECTED, 100, key=602)])
    code, lines = run(vcenter, "--reconnect")
    assert code == 1
    read = _line(lines, "[read] what=events ")
    assert " stopped_by=row_limit " in read and " read_until_minutes_ago=700 " in read and " max_rows=500 " in read
    assert " unknown=1 " in _line(lines, f"[8-1] episodes start={LOST} ")
    assert _verdicts(lines)["8-1"] == "判断できない"


def test_a_partial_read_confirms_no_statement_about_every_case(run, monkeypatch):
    """読めた分がすべて合っていても、読んでいない側に外れがあるかもしれない。"""
    monkeypatch.setattr(probe, "_MAX_PAGES", 1)
    events = [_event(LOST, 900), _event(CONNECTED, 899), _event(REMOVED, 800, "host-2")]
    tasks = [_task(900, key=key) for key in range(1, 502)]
    _, lines = run(_VCenter(events + [_event(FAILED, 700, "host-3", key=key) for key in range(1, 499)]), "--reconnect")
    assert (_verdicts(lines)["8-1"], _verdicts(lines)["8-3"]) == ("判断できない", "判断できない")
    _, lines = run(_VCenter(tasks=tasks), "--task-failures")
    found = _verdicts(lines)
    # 「ある」ことは、読めた分だけで言える。
    assert (found["8-4b"], found["8-4c"], found["1.4"]) == ("確かめられた", "判断できない", "判断できない")


def test_hosts_reconnecting_together_are_counted_within_a_minute(run):
    _, lines = run(_VCenter([
        _event(CONNECTED, 103, "host-3"), _event(CONNECTED, 101), _event(CONNECTED, 101), _event(CONNECTED, 100, "host-2"),
    ]), "--reconnect")
    assert "[8-2] connected_without_start=4 max_hosts_in_60s=2" in lines


@pytest.mark.parametrize(("option", "counted"), [
    ("--reconnect", f"[8-1] event type={FAILED} count=500 host_moid=500"),
    ("--task-failures", "[8-4] operation=VirtualMachine.relocate result=error count=500"),
])
def test_rows_read_before_a_timeout_are_kept(run, option, counted):
    vcenter = _VCenter(
        [_event(FAILED, 60, key=key) for key in range(1, 700)], [_task(60, key=key) for key in range(1, 700)])
    vcenter.on_read = lambda number: number > 1 and _reject(TimeoutError("secret"))()
    code, lines = run(vcenter, option)
    assert code == 1
    assert counted in lines
    assert " stopped_by=TimeoutError " in _line(lines, "[read] what=" + (
        "events" if option == "--reconnect" else "tasks"))


def test_every_request_is_cut_by_a_deadline(run, monkeypatch):
    guard, limits = _probe_vcenter.RequestDeadline, []

    def spy(stub, seconds):
        limits.append(seconds)
        return guard(stub, seconds)

    monkeypatch.setattr(_probe_vcenter, "RequestDeadline", spy)
    run(_VCenter([_event(LOST, 300), _event(CONNECTED, 299)]), "--reconnect")
    assert limits[:3] == [probe._STATE_SECONDS, probe._SHORT_SECONDS, probe._READ_SECONDS]
    assert max(limits[3:]) <= probe._SHORT_SECONDS


def test_task_failures_are_counted_by_operation_and_target(run, monkeypatch):
    spy = Mock(wraps=probe.normalize_task)
    monkeypatch.setattr(probe, "normalize_task", spy)
    vcenter = _VCenter(tasks=[
        _task(300, key=1, locked=("vm", "host")), _task(270, key=2, locked=()), _task(240, key=3),
        _task(239, "VirtualMachine.migrate", "vm-8", key=4, reason=vim.TaskReasonSystem()),
        _task(200, key=5, canceled=True),
        _task(100, "HostSystem.reconnect", key=6, reason=vim.TaskReasonSchedule(
            name="secret-schedule", scheduledTask=vim.scheduler.ScheduledTask("schedule-1"))),
    ])
    code, lines = run(vcenter, "--task-failures", "--days", "2")
    assert code == 0
    assert spy.call_count == 6
    for expected in (
        "[8-4] operation=VirtualMachine.relocate result=error count=3",
        "[8-4] operation=VirtualMachine.relocate result=canceled count=1",
        "[8-4] operation=VirtualMachine.migrate result=error count=1",
        "[8-4] reason operation=VirtualMachine.migrate reason=system count=1",
        "[8-4] reason operation=HostSystem.reconnect reason=schedule count=1",
        "[8-4] fault operation=VirtualMachine.relocate type=vim.fault.NoDiskSpace count=3",
        "[8-5] target scope=migration role=entity entity_type=VirtualMachine count=5",
        "[8-5] target scope=migration role=locked entity_type=HostSystem count=1",
        "[8-5] locked scope=migration tasks=5 empty=1 with_entity=4 items=5",
        # 60 分ちょうどを含む。取り消しは数えない。
        "[2.7] same_vm_60min operation=VirtualMachine.relocate vms=1 max=3 vms_at_3=1",
        "[2.7] same_vm_60min operation=candidates vms=2 max=3 vms_at_3=1",
    ):
        assert expected in lines
    assert _verdicts(lines) == {
        "8-4a": "確かめられた", "8-4b": "確かめられた", "8-4c": "確かめられた", "1.4": "確かめられた", "8-5": "確かめられた"}
    (spec,) = vcenter.filters
    assert (list(spec.state), spec.time.timeType, spec.time.beginTime) == (["error"], "completedTime", _ago(2880))


def test_attempts_just_over_an_hour_apart_are_not_counted_together(run):
    _, lines = run(_VCenter(tasks=[_task(161, key=1), _task(130, key=2), _task(100, key=3)]), "--task-failures")
    assert "[2.7] same_vm_60min operation=candidates vms=1 max=2 vms_at_3=0" in lines


@pytest.mark.parametrize(("task", "shown", "verdicts"), [
    (_task(9, "Drm.ExecuteVMotionLRO"), "Drm.ExecuteVMotionLRO", ("該当なし", "該当なし", "違った")),
    (_task(9, "com.secret.move-01"), "shape:xxx.xxxxxx.xxxx-xx(18)", ("該当なし", "該当なし", "判断できない")),
    (_task(9, "VirtualMachine.secret-01"), "VirtualMachine.shape:xxxxxx-xx(9)", ("該当なし", "該当なし", "判断できない")),
    (_task(9, "倉庫"), "shape:??(2)", ("該当なし", "該当なし", "判断できない")),
    (_task(9, None), "unknown", ("該当なし", "該当なし", "判断できない")),
    (_task(9, "VirtualMachineProvisioningChecker.checkMigrate"), "VirtualMachineProvisioningChecker.checkMigrate",
     ("該当なし", "該当なし", "該当なし")),
    (_task(9, canceled=True), "VirtualMachine.relocate", ("該当なし", "該当なし", "該当なし")),
], ids=["drs", "extension", "known-prefix-with-a-name", "japanese", "no-name", "check-only", "canceled-only"])
def test_operation_names_are_shown_only_when_known(run, task, shown, verdicts):
    _, lines = run(_VCenter(tasks=[task]), "--task-failures")
    assert any(line.startswith(f"[8-4] operation={shown} result=") for line in lines), lines
    found = _verdicts(lines)
    assert (found["8-4a"], found["8-4b"], found["8-4c"]) == verdicts


def test_a_method_known_to_pyvmomi_is_shown_without_a_description(run):
    task = _task(9, None)
    task.name = vim.VirtualMachine.Relocate
    _, lines = run(_VCenter(tasks=[task]), "--task-failures")
    assert "[8-4] operation=Relocate result=error count=1" in lines
    assert _verdicts(lines)["8-4c"] == "違った"


def test_a_method_unknown_to_pyvmomi_is_never_shown(run):
    task = _task(9, None)
    task.name = UnknownManagedMethod("SecretVm-migrate_01")
    _, lines = run(_VCenter(tasks=[task]), "--task-failures")
    assert "[8-4] operation=shape:xxxxxxxx-xxxxxxx_xx(19) result=error count=1" in lines
    assert _verdicts(lines)["8-4c"] == "判断できない"


_BY_DRS = _task(300, reason=vim.TaskReasonSystem(), key=90)


@pytest.mark.parametrize(("tasks", "shown", "verdict"), [
    ([_task(9)], "by_user=1 by_other=0", "判断できない"),
    ([_task(9, reason=vim.TaskReason())], "by_user=0 by_other=0", "判断できない"),
    ([_task(9), _BY_DRS], "by_user=1 by_other=1", "確かめられた"),
    ([_BY_DRS, _task(9, "Drm.ExecuteSomethingLRO")], "unclassified=1", "判断できない"),
    ([_BY_DRS, _task(9, "StorageResourceManager.applyRecommendation")], "unclassified=1", "判断できない"),
    ([_BY_DRS, _task(9, "ClusterComputeResource.applyRecommendation")], "unclassified=1", "判断できない"),
    ([_task(9, "Drm.ExecuteSomethingLRO")], "unclassified=1", "判断できない"),
    ([_BY_DRS, _task(9, "Drm.ExecuteSomethingLRO", canceled=True)], "unclassified=0", "確かめられた"),
], ids=["user-only", "unknown-reason", "user-and-system", "drs", "storage-drs", "cluster-recommendation", "drs-only",
        "canceled-drs"])
def test_only_the_candidates_needs_failures_not_started_by_a_user(run, tasks, shown, verdict):
    _, lines = run(_VCenter(tasks=tasks), "--task-failures")
    assert _verdicts(lines)["8-4c"] == verdict
    assert f" {shown} " in _line(lines, "[8-4c] verdict=") + " "


@pytest.mark.parametrize("tasks", [[], [_BY_DRS]], ids=["alone", "with-a-normal-one"])
def test_a_row_the_app_refuses_is_neither_logged_nor_ignored(run, tasks):
    """本体は、キーが不正なタスクをログに書いて捨てる。その警告にはキーが入る。"""
    broken = _task(9)
    broken.key = "secret-key"
    code, lines = run(_VCenter(tasks=[*tasks, broken]), "--task-failures")
    assert code == 1
    assert " dropped=1 complete=no " in _line(lines, "[read] what=tasks ")
    assert (_verdicts(lines)["8-4a"], _verdicts(lines)["8-4c"]) == ("判断できない", "判断できない")


@pytest.mark.parametrize(("known", "verdict"), [([], "判断できない"), ([_task(9)], "判断できない")], ids=["alone", "with-a-migration"])
def test_a_task_that_may_be_a_migration_leaves_the_entity_undecided(run, known, verdict):
    """移行かどうか分からない失敗が残る間は、移行のタスクの entity について言い切らない。"""
    unsure = _task(8, "Drm.ExecuteSomethingLRO", key=2, entity=False, locked=())
    _, lines = run(_VCenter(tasks=[*known, unsure]), "--task-failures")
    assert _verdicts(lines)["1.4"] == verdict
    assert " unsure=1" in _line(lines, "[1.4] verdict=")


def test_missing_targets_differ_from_the_plan(run):
    _, lines = run(_VCenter(tasks=[_task(9, locked=(), entity=False)]), "--task-failures")
    assert (_verdicts(lines)["1.4"], _verdicts(lines)["8-5"]) == ("違った", "違った")


def test_a_lost_login_and_a_failed_logout_fail(run):
    vcenter = _VCenter()
    vcenter._Logout = _reject(vmodl.fault.SystemError(msg="secret"))
    vcenter._currentSession = lambda mo, args: None if vcenter.dropped else Obj(key="secret-session")
    code, lines = run(vcenter, "--task-failures")
    assert code == 1
    assert "[session] session_after_reconnect=lost" in lines
    assert _line(lines, "[session] logout vmodl.fault.SystemError ")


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
    monkeypatch.setattr(probe, "get_settings", lambda: settings)
    monkeypatch.setattr(_probe_vcenter, "create_async_engine", lambda url: opened.append(url) or create_async_engine(url))
    connect = Mock(return_value=vim.ServiceInstance("ServiceInstance", _VCenter()))
    monkeypatch.setattr(_probe_vcenter, "connect_vcenter", connect)
    bound, closed = (Mock(wraps=getattr(probe, name)) for name in ("bind_settings", "_disconnect_within"))
    monkeypatch.setattr(probe, "bind_settings", bound)
    monkeypatch.setattr(probe, "_disconnect_within", closed)
    assert probe.main(["lab", "--reconnect"]) == 0
    bound.assert_called_once_with(settings)
    closed.assert_called_once_with(connect.return_value, probe._DISCONNECT_SECONDS, "")
    assert probe.main(["secret-absent", "--reconnect"]) == 1
    assert len(opened) == 2 and all("mode=ro" in url for url in opened)
    connect.assert_called_once()
    connect.side_effect = OSError("secret")
    capsys.readouterr()
    assert probe.main(["lab", "--reconnect"]) == 1
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "OSError\n")


@pytest.mark.parametrize("args", [
    [], ["--reconnect", "--task-failures"], ["--reconnect", "--days", "0"], ["--reconnect", "--days", "366"],
    ["--reconnect", "--days", "x"],
], ids=["no-target", "both", "zero-days", "too-many-days", "not-a-number"])
def test_bad_arguments_are_refused(args, capsys):
    with pytest.raises(SystemExit) as stopped:
        probe.main(["lab", *args])
    assert stopped.value.code == 2
    assert capsys.readouterr().err
