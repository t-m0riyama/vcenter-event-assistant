"""分散スイッチ（DVS）と分散ポートグループ（DVPG）の構成の読み取りと正規化を試験する（Issue #567 の PR D1a）。

規則の正本は ``docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md`` の 2.1・2.2 である。
値は ``tests/fixtures/dvs_samples.py`` だけに置く。**実機の値（``real``）は、まだ 1 件も無い。**
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from pyVmomi import SoapAdapter, VmomiSupport, vim, vmodl

from tests.fixtures import dvs_samples as samples
from vcenter_event_assistant.collectors.config_values import diff_config, value_hash
from vcenter_event_assistant.collectors.dvs_config import DVS_PATHS, DvsReadTimeout, read_dvs_config

INF = float("inf")
DVS = vim.dvs.VmwareDistributedVirtualSwitch("dvs-1")
DVPG = vim.dvs.DistributedVirtualPortgroup("dvportgroup-1")
CONFIG = "config"
PORT_CONFIG = "config.defaultPortConfig"


def row(ref, name=None, missing=(), **props):
    values = {"name": name or ref._moId, **{path.replace("__", "."): value for path, value in props.items()}}
    return Obj(
        obj=ref,
        propSet=[Obj(name=path, val=value) for path, value in values.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def switch_row(config, ref=DVS):
    return row(ref, config=config)


def portgroup_row(setting, ref=DVPG):
    return row(ref, config__defaultPortConfig=setting)


def content_of(*pages):
    """``pages`` を 1 ページずつ返す偽の接続。"""
    results = [
        Obj(objects=list(rows), token=f"token-{index}" if index < len(pages) else None)
        for index, rows in enumerate(pages, 1)
    ]
    content = Mock()
    content.about.instanceUuid = "vc-1"
    content.viewManager.CreateContainerView.return_value = Mock(spec=vim.view.ContainerView)
    content.propertyCollector.RetrievePropertiesEx.return_value = results[0]
    content.propertyCollector.ContinueRetrievePropertiesEx.side_effect = results[1:]
    return content


def read(*rows):
    return read_dvs_config(content_of(rows), deadline=INF)


def by_id(items):
    return [pytest.param(item, id=item.id) for item in items]


def diffs(category, before, after):
    return [
        (diff.attribute, diff.old_value, diff.new_value)
        for diff in diff_config(category, before, after)
    ]


def assert_sample(sample, observation, key):
    assert set(observation.objects) == {key[0]}, "持ち越す対象も、見えた対象として残す"
    if isinstance(sample.expected, str):
        assert observation.values == {}
        assert observation.carry_over == {key}
        assert observation.unknown_types == ({key} if sample.expected == "unknown-type" else set())
    else:
        assert observation.values == {key: sample.expected}
        assert observation.carry_over == observation.unknown_types == set()


@pytest.mark.parametrize("sample", by_id(samples.PORTGROUPS))
def test_portgroup_sample(sample):
    observation = read(portgroup_row(sample.build()))
    assert_sample(sample, observation, ("dvportgroup-1", "dvs_portgroup"))


@pytest.mark.parametrize("sample", by_id(samples.SWITCHES))
def test_switch_sample(sample):
    observation = read(switch_row(sample.build()))
    assert_sample(sample, observation, ("dvs-1", "dvs"))


@pytest.mark.parametrize(
    ("category", "sample"),
    [
        pytest.param(category, item, id=f"{category}-{item.id}")
        for category, items in (("dvs_portgroup", samples.PORTGROUPS), ("dvs", samples.SWITCHES))
        for item in items
        if item.soap
    ],
)
def test_sample_reads_the_same_after_soap(category, sample):
    """応答の XML から pyVmomi が組み立てた値でも、結果が変わらない。"""
    make, moid, declared_type = (
        (switch_row, "dvs-1", vim.DistributedVirtualSwitch.ConfigInfo)
        if category == "dvs"
        else (portgroup_row, "dvportgroup-1", vim.dvs.DistributedVirtualPort.Setting)
    )
    xml = SoapAdapter.Serialize(sample.build(), version=VmomiSupport.newestVersions.Get("vim"))
    assert_sample(sample, read(make(SoapAdapter.Deserialize(xml, declared_type))), (moid, category))


@pytest.mark.parametrize(
    ("category", "change"),
    [
        *(pytest.param("dvs_portgroup", item, id=f"portgroup-{item.id}") for item in samples.PORTGROUP_CHANGES),
        *(pytest.param("dvs", item, id=f"switch-{item.id}") for item in samples.SWITCH_CHANGES),
    ],
)
def test_change_becomes_diff_rows(category, change):
    make, moid = (switch_row, "dvs-1") if category == "dvs" else (portgroup_row, "dvportgroup-1")
    before, after = (read(make(build())).values[moid, category] for build in (change.before, change.after))
    assert diffs(category, before, after) == change.diffs
    # 保存の処理は、ハッシュが同じなら差分を作らない。
    assert (value_hash(before) == value_hash(after)) is (change.diffs == [])


def test_default_change_is_recorded_only_on_the_switch():
    """既定の変更は DVS の 1 行だけになり、継承している DVPG には並ばない。"""
    default, inherited = (
        next(item for item in items if item.id == name)
        for items, name in (
            (samples.SWITCH_CHANGES, "default-vlan-marked-inherited"),
            (samples.PORTGROUP_CHANGES, "effective-values-behind-inherited"),
        )
    )
    before = read(switch_row(default.before()), portgroup_row(inherited.before())).values
    after = read(switch_row(default.after()), portgroup_row(inherited.after())).values
    assert before.keys() == after.keys() == {("dvs-1", "dvs"), ("dvportgroup-1", "dvs_portgroup")}
    changed = [(moid, *diff) for moid, category in sorted(before) for diff in
               diffs(category, before[moid, category], after[moid, category])]
    assert changed == [("dvs-1", *default.diffs[0])]


@pytest.mark.parametrize(
    ("bad", "key"),
    [
        pytest.param(row(DVS, missing=[CONFIG]), ("dvs-1", "dvs"), id="switch-missing-set"),
        pytest.param(row(DVS), ("dvs-1", "dvs"), id="switch-absent"),
        pytest.param(
            switch_row(samples.switch(defaultPortConfig=None)), ("dvs-1", "dvs"), id="switch-without-defaults"
        ),
        pytest.param(
            row(DVPG, missing=[PORT_CONFIG], config__defaultPortConfig=samples.setting(False)),
            ("dvportgroup-1", "dvs_portgroup"),
            id="portgroup-value-and-missing-set",
        ),
        pytest.param(row(DVPG, missing=[PORT_CONFIG]), ("dvportgroup-1", "dvs_portgroup"), id="portgroup-missing-set"),
        pytest.param(row(DVPG), ("dvportgroup-1", "dvs_portgroup"), id="portgroup-absent"),
        pytest.param(portgroup_row(None), ("dvportgroup-1", "dvs_portgroup"), id="portgroup-none"),
    ],
)
def test_object_without_value_is_carried_over_alone(bad, key):
    good = vim.dvs.DistributedVirtualPortgroup("dvportgroup-2")
    observation = read(bad, portgroup_row(samples.setting(False), good))
    assert observation.carry_over == {key}
    assert observation.unknown_types == set(), "値が無いことと、知らない型は分ける"
    assert set(observation.values) == {("dvportgroup-2", "dvs_portgroup")}
    assert set(observation.objects) == {key[0], "dvportgroup-2"}


@pytest.mark.parametrize(
    "ref",
    [
        pytest.param(vim.DistributedVirtualSwitch("dvs-1"), id="base-as-vcsim"),
        pytest.param(vim.dvs.VmwareDistributedVirtualSwitch("dvs-1"), id="vmware"),
    ],
)
def test_switch_keeps_the_returned_type_name(ref):
    observation = read(switch_row(samples.switch(), ref))
    assert set(observation.values) == {("dvs-1", "dvs")}
    assert observation.objects["dvs-1"].entity_type == ref._wsdlName
    assert observation.objects["dvs-1"].name == "dvs-1"


def test_values_are_plain_json_types():
    """pyVmomi の配列と文字列の型を、保存する値に残さない。"""
    value = read(switch_row(samples.switch())).values["dvs-1", "dvs"]
    for item in (value["uplinks"], value["default_active_uplinks"]):
        assert type(item) is list and {type(name) for name in item} == {str}


def declared(kind, path):
    """宣言の型だけをたどって、パスの終わりまで属性があるか。"""
    for name in path.split("."):
        try:
            kind = kind._GetPropertyInfo(name).type
        except AttributeError:
            return False
    return True


def test_paths_exist_on_the_declared_types():
    """部分型にだけある属性をパスに書くと、実機で拒まれるおそれがある（計画書 1.5）。"""
    assert [(kind, path) for kind, paths in DVS_PATHS.items() for path in paths if not declared(kind, path)] == []
    # 反例。部分型だけの属性は、この確かめで見つかる。
    assert not declared(vim.DistributedVirtualSwitch, "config.maxMtu")
    assert not declared(vim.dvs.DistributedVirtualPortgroup, "config.defaultPortConfig.vlan")


def test_one_request_reads_switches_and_portgroups(serialize_retrieve_call, monkeypatch):
    content = content_of([switch_row(samples.switch())], [portgroup_row(samples.setting(True))])
    collector = content.propertyCollector
    # 始まりは要求を送る前、観測は最後のページを受け取った後の時刻にする（差分の幅の両端になる）。
    before = datetime(2026, 12, 31, tzinfo=timezone.utc)
    after = before + timedelta(seconds=9)
    for module in ("inventory_config", "dvs_config"):
        monkeypatch.setattr(
            f"vcenter_event_assistant.collectors.{module}.utcnow",
            lambda: after if collector.ContinueRetrievePropertiesEx.called else before,
        )
    observation = read_dvs_config(content, deadline=INF)
    assert observation.instance_uuid == "vc-1"
    assert (observation.started_at, observation.observed_at) == (before, after)
    assert Counter(category for _, category in observation.values) == {"dvs": 1, "dvs_portgroup": 1}

    collector.RetrievePropertiesEx.assert_called_once()
    collector.ContinueRetrievePropertiesEx.assert_called_once_with("token-1")
    content.viewManager.CreateContainerView.assert_called_once()
    content.viewManager.CreateContainerView.return_value.Destroy.assert_called_once_with()
    serialize_retrieve_call(collector)
    (spec,) = collector.RetrievePropertiesEx.call_args.kwargs["specSet"]
    assert {prop.type._wsdlName: list(prop.pathSet) for prop in spec.propSet} == {
        "DistributedVirtualSwitch": ["name", "config"],
        "DistributedVirtualPortgroup": ["name", "config.defaultPortConfig"],
    }


def test_deadline_between_pages_discards_the_partial_read(monkeypatch):
    clock = iter([0.0, 10.0])
    monkeypatch.setattr("vcenter_event_assistant.collectors.inventory_config.monotonic", lambda: next(clock))
    content = content_of([switch_row(samples.switch())], [portgroup_row(samples.setting(True))])
    with pytest.raises(DvsReadTimeout):
        read_dvs_config(content, deadline=5.0)
    content.propertyCollector.CancelRetrievePropertiesEx.assert_called_once_with("token-1")
    content.viewManager.CreateContainerView.return_value.Destroy.assert_called_once_with()


def test_rejected_path_is_raised():
    content = content_of([])
    content.propertyCollector.RetrievePropertiesEx.side_effect = vmodl.query.InvalidProperty(name=CONFIG)
    with pytest.raises(vmodl.query.InvalidProperty):
        read_dvs_config(content, deadline=INF)
    content.viewManager.CreateContainerView.return_value.Destroy.assert_called_once_with()


def test_samples_are_labelled():
    groups = (samples.PORTGROUPS, samples.SWITCHES, samples.PORTGROUP_CHANGES, samples.SWITCH_CHANGES)
    for group in groups:
        ids = [item.id for item in group]
        assert len(ids) == len(set(ids))
        assert {item.origin for item in group} <= {"real", "vcsim", "guess"}
