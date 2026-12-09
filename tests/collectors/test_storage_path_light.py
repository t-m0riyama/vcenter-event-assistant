"""LUN とパスの light の読み取り（Issue #562 の PR E2b）を試験する。

案 C の前提（light のパスの名前の集合が、full のパスの名前の集合と一致する）を実機で確かめる関数
``compare_path_names`` は、1 台のホストの light と full を読み、件数と名前の形の分布だけを返す。
"""

from __future__ import annotations

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import vim, vmodl

from vcenter_event_assistant.collectors import storage_path_light as spl
from vcenter_event_assistant.collectors import storage_path_reads as spr
from vcenter_event_assistant.collectors import storage_path_values as spv
from vcenter_event_assistant.collectors.storage_path_values import STORAGE_PATH_RULES, LightStates
from vcenter_event_assistant.collectors.storage_paths import LunReading, PathReading
from vcenter_event_assistant.services.entity_state import element_id


class ReadTimeout(TimeoutError):
    pass


def raw(ref, props, missing=()):
    return Obj(
        obj=ref,
        propSet=[Obj(name=name, val=val) for name, val in props.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def page(*rows):
    return Obj(token=None, objects=rows)


@pytest.fixture(autouse=True)
def no_view_rpc(monkeypatch):
    monkeypatch.setattr(vim.view.ContainerView, "Destroy", lambda self: None)


def pc_content(*replies):
    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = list(replies)
    view_manager = Mock()
    view_manager.CreateContainerView.return_value = vim.view.ContainerView("view-1")
    content = Obj(
        rootFolder=vim.Folder("folder-1"),
        propertyCollector=collector,
        viewManager=view_manager,
        about=Obj(instanceUuid="instance"),
    )
    return content, collector


def host(moid, connection="connected", maintenance=False):
    props = {"name": f"esx-{moid}", "runtime.connectionState": connection, "runtime.inMaintenanceMode": maintenance}
    return raw(vim.HostSystem(moid), props)


def state_info(*paths):
    return vim.host.MultipathStateInfo(
        path=[vim.host.MultipathStateInfo.Path(name=name, pathState=state) for name, state in paths]
    )


def light(moid, *paths, missing=False):
    if missing:
        return page(raw(vim.HostSystem(moid), {}, ["config.multipathState"]))
    return page(raw(vim.HostSystem(moid), {"config.multipathState": state_info(*paths)}))


def full(moid, luns):
    """luns: [(canonicalName, lunType, [(path name, state)])]"""
    scsi = []
    mps = []
    for index, (name, lun_type, paths) in enumerate(luns):
        key = f"lun-{index}"
        cls = vim.host.ScsiDisk if lun_type == "disk" else vim.host.ScsiLun
        scsi.append(cls(key=key, canonicalName=name, lunType=lun_type, operationalState=["ok"]))
        mps.append(
            vim.host.MultipathInfo.LogicalUnit(
                key=f"mp-{index}",
                id=f"id-{index}",
                lun=key,
                path=[
                    vim.host.MultipathInfo.Path(
                        key=f"k-{index}-{n}", name=p, pathState=s, adapter="key-vim.host.FibreChannelHba-vmhba2"
                    )
                    for n, (p, s) in enumerate(paths)
                ],
            )
        )
    props = {
        "config.storageDevice.scsiLun": scsi,
        "config.storageDevice.multipathInfo": vim.host.MultipathInfo(lun=mps),
    }
    return page(raw(vim.HostSystem(moid), props))


def test_light_states_are_names_and_states_only():
    result = spl.light_states(state_info(("vmhba2:C0:T0:L1", "active"), ("", "dead"), ("vmhba2:C0:T0:L1", "dead")))
    assert result.states == {"vmhba2:C0:T0:L1": "active"}
    assert (result.unnamed, result.duplicate) == (1, 1)
    assert spl.light_states(None).states == {}


def test_light_states_cut_unknown_texts():
    result = spl.light_states(state_info(("p", "weird\x00" + "x" * 100)))
    assert len(result.states["p"]) == 64 and "\x00" not in result.states["p"]


def test_compare_reads_one_host_light_and_full_and_returns_counts_only(serialize_retrieve_call):
    names = ["vmhba2:C0:T0:L1", "fc.2000:1000-fc.5000:5001-naa.600a", "vmhba64:C0:T0:L0"]
    content, collector = pc_content(
        page(host("host-2"), host("host-1"), host("host-3", "disconnected")),
        light("host-1", (names[0], "active"), (names[1], "dead"), (names[2], "active"), ("iqn.x:1-naa.700", "active")),
        full(
            "host-1",
            [
                ("naa.600a", "disk", [(names[0], "active"), (names[1], "active")]),
                ("mpx.vmhba64:C0:T0:L0", "cdrom", [(names[2], "active")]),
                ("naa.800", "disk", [("sas.1-sas.2-naa.800", "active")]),
            ],
        ),
    )
    result = spl.compare_path_names(content, deadline=float("inf"), timeout_error=ReadTimeout)
    serialize_retrieve_call(collector)  # 実機に送るときと同じく直列化できる（PR #399）
    _, light_call, full_call = collector.RetrievePropertiesEx.call_args_list
    for call, paths in (
        (light_call, ["config.multipathState"]),
        (full_call, ["config.storageDevice.scsiLun", "config.storageDevice.multipathInfo"]),
    ):
        (spec,) = call.kwargs["specSet"]
        # 読めるホストのうち moid の順で最初の 1 台だけを、1 台ずつの要求で読む。
        assert [o.obj._moId for o in spec.objectSet] == ["host-1"]
        (prop,) = spec.propSet
        assert isinstance(prop.pathSet, list) and list(prop.pathSet) == paths
    assert (result.hosts, result.readable_hosts) == (3, 2)
    assert (result.light, result.full) == ("ok", "ok")
    assert (result.light_paths, result.full_paths) == (4, 4)
    assert (result.matched, result.light_only, result.full_only) == (3, 1, 1)
    # 一致した名前のうち、状態が違う数（読む時刻の差でも起きる）。
    assert result.state_differs == 1
    # full の側で disk でない LUN のパス（E2a は記録しない）。
    assert result.full_non_disk_paths == 1
    assert result.light_shapes == {"runtime": 2, "fc": 1, "iqn": 1}
    assert result.full_shapes == {"runtime": 2, "fc": 1, "sas": 1}
    assert result.error is None
    text = repr(result)
    for secret in ("naa.600a", "fc.2000", "esx-", "host-1", "vmhba2:C0"):
        assert secret not in text


def test_compare_reads_the_given_host():
    content, collector = pc_content(
        page(host("host-1"), host("host-2")),
        light("host-2", ("p", "active")),
        full("host-2", [("naa.1", "disk", [("p", "active")])]),
    )
    result = spl.compare_path_names(content, host_moid="host-2", deadline=float("inf"), timeout_error=ReadTimeout)
    assert (result.matched, result.light_only, result.full_only) == (1, 0, 0)


def test_compare_reports_missing_and_failed_reads_by_type_name():
    content, _ = pc_content(
        page(host("host-1")),
        light("host-1", missing=True),
        vmodl.fault.SystemError(reason="secret 10.0.0.1"),
    )
    result = spl.compare_path_names(content, deadline=float("inf"), timeout_error=ReadTimeout)
    assert result.light == "missing" and result.full == "failed"
    assert result.error == "SystemError"
    assert "secret" not in repr(result)


def test_compare_without_a_readable_host():
    content, collector = pc_content(page(host("host-1", "disconnected")))
    result = spl.compare_path_names(content, deadline=float("inf"), timeout_error=ReadTimeout)
    assert (result.light, result.full) == ("not_read", "not_read")
    assert collector.RetrievePropertiesEx.call_count == 1


# --- ジョブの読み取り（read_storage_paths の light。PR E2b）-----------------------------------


def read_job(content, select_light, select_due, **kwargs):
    return spr.read_storage_paths(
        content, select_light=select_light, select_due=select_due, deadline=float("inf"),
        full_deadline=float("inf"), timeout_error=ReadTimeout, **kwargs,
    )


def all_readable(instance, hosts):
    return sorted(moid for moid, h in hosts.items() if h.readable)


def test_job_reads_light_in_pages_of_twenty_and_selects_full_from_it(serialize_retrieve_call):
    moids = [f"host-{i:02d}" for i in range(1, 26)]
    lights = [raw(vim.HostSystem(m), {"config.multipathState": state_info(("p", "active"))}) for m in moids]
    content, collector = pc_content(
        page(*(host(m) for m in moids)),
        page(*lights[:20]),
        page(*lights[20:]),
        full("host-03", [("naa.1", "disk", [("p", "dead")])]),
    )
    seen = {}

    def select_due(instance, hosts, light=None):
        seen.update(light or {})
        return ["host-03"]

    result = read_job(content, all_readable, select_due)
    serialize_retrieve_call(collector)
    _, first, second, last = collector.RetrievePropertiesEx.call_args_list
    for call, count, paths in ((first, 20, ["config.multipathState"]), (second, 5, ["config.multipathState"])):
        (spec,) = call.kwargs["specSet"]
        assert len(spec.objectSet) == count
        (prop,) = spec.propSet
        assert isinstance(prop.pathSet, list) and list(prop.pathSet) == paths
    (spec,) = last.kwargs["specSet"]
    assert [o.obj._moId for o in spec.objectSet] == ["host-03"]
    assert set(seen) == set(moids) and seen["host-01"].states == {"p": "active"}
    assert set(result.light) == set(moids) and result.light_failed == set()
    assert set(result.full) == {"host-03"}


def test_job_light_failures_and_abort_do_not_stop_full():
    error = vmodl.fault.SystemError(reason="secret")
    content, _ = pc_content(
        page(host("host-1"), host("host-2"), host("host-3"), host("host-4")),
        # 4 台の要求が失敗し、1 台ずつの読み直しが 3 台続けて失敗して打ち切る。
        error, error, error, error,
        full("host-4", [("naa.1", "disk", [("p", "active")])]),
    )
    result = read_job(content, all_readable, lambda instance, hosts, light=None: ["host-4"])
    # 打ち切りで読まなかった host-4 も、light を読めなかったホストに数える。
    assert result.light == {} and result.light_failed == {"host-1", "host-2", "host-3", "host-4"}
    assert set(result.full) == {"host-4"} and result.error is None and result.complete


def test_light_uses_at_most_half_of_the_time_and_due_full_still_runs(monkeypatch):
    # light が遅くても、full の時間を食い尽くさない（E2a の並びを飢えさせない）。light の上限は、
    # 一覧を読んだ後から full の上限までの半分。上限で読まなかったホストは light の失敗に数える。
    clock = [0.0]
    monkeypatch.setattr(spr, "monotonic", lambda: clock[0])
    monkeypatch.setattr("vcenter_event_assistant.collectors.entity_state.monotonic", lambda: clock[0])
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: clock[0])
    moids = [f"host-{i:02d}" for i in range(1, 26)]
    lights = [raw(vim.HostSystem(m), {"config.multipathState": state_info(("p", "active"))}) for m in moids]
    replies = iter([
        page(*(host(m) for m in moids)),
        page(*lights[:20]),
        full("host-01", [("naa.1", "disk", [("p", "dead")])]),
    ])

    def retrieve(*args, **kwargs):
        reply = next(replies)
        if len(kwargs["specSet"][0].objectSet) == 20:
            clock[0] = 60.0  # 1 ページ目の light で、上限 100 の半分（50）を過ぎる
        return reply

    content, collector = pc_content()
    collector.RetrievePropertiesEx.side_effect = retrieve
    result = spr.read_storage_paths(
        content, select_light=all_readable, select_due=lambda instance, hosts, light=None: ["host-01"],
        deadline=100.0, full_deadline=100.0, timeout_error=ReadTimeout,
    )
    assert collector.RetrievePropertiesEx.call_count == 3
    assert set(result.light) == set(moids[:20]) and result.light_failed == set(moids[20:])
    assert set(result.full) == {"host-01"} and result.complete


def test_job_light_missing_is_a_light_failure():
    content, _ = pc_content(
        page(host("host-1")),
        light("host-1", missing=True),
    )
    result = read_job(content, all_readable, lambda instance, hosts, light=None: [])
    assert result.light == {} and result.light_failed == {"host-1"}


def test_job_without_select_light_reads_no_light():
    content, collector = pc_content(page(host("host-1")))
    result = spr.read_storage_paths(
        content, select_due=lambda instance, hosts, light=None: [], deadline=float("inf"),
        full_deadline=float("inf"), timeout_error=ReadTimeout,
    )
    assert collector.RetrievePropertiesEx.call_count == 1 and result.light == {}


def test_progress_keeps_light_read_before_the_timeout():
    content, _ = pc_content()
    progress = spr.ReadProgress()
    seen = []
    replies = iter([page(host("host-1")), light("host-1", ("p", "dead")), None])

    def retrieve(*args, **kwargs):
        reply = next(replies)
        if reply is None:
            seen.append(progress.take())
            raise vmodl.fault.SystemError(reason="secret")
        return reply

    content.propertyCollector.RetrievePropertiesEx.side_effect = retrieve
    read_job(content, all_readable, lambda instance, hosts, light=None: ["host-1"], progress=progress)
    (taken,) = seen
    assert taken.light["host-1"].states == {"p": "dead"}
    assert taken.due == ["host-1"] and taken.failed_hosts == {"host-1"}


# --- light と保存済みの値の比べ（PR E2b）------------------------------------------------------

RULE = STORAGE_PATH_RULES["storage.path"]


def h(state):
    return RULE.digest({"state": state, "lun": "naa.1", "adapter": "vmhba2"})


def states(**paths):
    return LightStates(states=dict(paths))


def test_plan_compares_states_by_hash_and_names_by_element_id():
    long = "iqn." + "x" * 600
    stored = {
        "host-1": {"a": h("active"), "b": h("active")},
        "host-2": {"a": h("active"), element_id(long): h("active")},
        "host-3": {"a": h("active")},
    }
    light = {
        "host-1": states(a="active", b="dead"),
        "host-2": LightStates(states={"a": "active", long: "active"}),
        "host-3": states(a="active"),
    }
    plan = spv.plan_light(light, stored, ignored={}, after_full={})
    assert plan.changed == {"host-1"}
    assert plan.mismatched == {} and plan.requested == {"host-1"}


def test_plan_requests_full_once_for_the_same_mismatch_after_full():
    stored = {"host-1": {"a": h("active"), "gone": h("active")}}
    light = {"host-1": states(a="active", new="active", cd="active")}
    ignored = {"host-1": frozenset({"cd"})}
    plan = spv.plan_light(light, stored, ignored=ignored, after_full={})
    (digest,) = plan.mismatched.values()
    assert plan.requested == {"host-1"} and plan.suppressed == set()
    # full のあとも同じ食い違いなら要求しない。何回続いても、持つのはハッシュだけで増えない。
    for _ in range(100):
        again = spv.plan_light(light, stored, ignored=ignored, after_full={"host-1": digest})
        assert again.suppressed == {"host-1"} and again.requested == set()
        assert again.mismatched == {"host-1": digest}
    # 食い違いが変われば、もう一度要求する。
    light["host-1"].states["other"] = "active"
    assert spv.plan_light(light, stored, ignored=ignored, after_full={"host-1": digest}).requested == {"host-1"}


def test_plan_state_change_is_requested_even_when_the_mismatch_is_suppressed():
    stored = {"host-1": {"a": h("active"), "gone": h("active")}}
    light = {"host-1": states(a="dead")}
    first = spv.plan_light(light, stored, ignored={}, after_full={})
    plan = spv.plan_light(light, stored, ignored={}, after_full=dict(first.mismatched))
    assert plan.suppressed == {"host-1"} and plan.requested == {"host-1"}


def test_host_values_keeps_paths_of_unrecorded_luns_for_light():
    def lun(key, name, lun_type, path):
        return LunReading(
            key=key, canonical_name=name, lun_type=lun_type, local_disk=False,
            operational=("ok",), policy="FIXED", paths=(PathReading(path, "active", "vmhba2"),),
        )

    values = spv.host_values(
        "host-1", [lun("k1", "naa.1", "disk", "vmhba2:C0:T0:L1"), lun("k2", "mpx.x", "cdrom", "vmhba64:C0:T0:L0")]
    )
    assert values.ignored_paths == frozenset({"vmhba64:C0:T0:L0"})
    assert ("storage.path", "vmhba64:C0:T0:L0") not in values.values
