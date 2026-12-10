"""検知のまとめ（Issue #573 の PR B1・B2）を純粋な関数で確かめる。"""

import hashlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.grouping import (
    DetectionGroup,
    cluster_candidates,
    cluster_key,
    device_key,
    group_detections,
    shared_device_id,
)
from vcenter_event_assistant.services.event_patterns.query import sort_detections_for_display

T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)
VC = UUID(int=1)
VC2 = UUID(int=2)
PATTERNS = {p.id: p for p in BUILTIN_PATTERNS}
PDL = PATTERNS["pdl"]
_ids = iter(range(1, 100_000))


def _det(
    host="host-1", minute=0.0, *, device="naa.600a", pattern=PDL, vc=VC, last=None, events=1,
) -> PatternDetection:
    first = T0 + timedelta(minutes=minute)
    return PatternDetection(
        pattern, vc, host, f"esx-{host}", "HostSystem", first,
        first + timedelta(minutes=last or 0), tuple(next(_ids) for _ in range(events)),
        device if pattern.subject == "device" else None,
    )


def _groups(rows):
    return [row for row in rows if isinstance(row, DetectionGroup)]


def test_group_by_values_of_builtin_patterns():
    assert {p.id: p.group_by for p in BUILTIN_PATTERNS} == {
        "host-conn-flapping": "cluster",
        "host-reconnect-failed": "cluster",
        "apd-timeout": "device_or_cluster",
        "apd-repeated": "device_or_cluster",
        "nic-link-flapping": "cluster",
        "ha-failover": None,
        "vmotion-failures": "cluster",
        "pdl": "device_or_cluster",
    }


@pytest.mark.parametrize(("device", "expected"), [
    ("naa.600A", "naa.600a"),
    ("NAA.600a", "naa.600a"),
    ("eui.0011", "eui.0011"),
    ("mpx.vmhba1:C0:T0:L0", None),
    ("t10.ATA___X", None),
    ("vml.0200", None),
    (None, None),
])
def test_shared_device_id_only_accepts_naa_and_eui(device, expected):
    assert shared_device_id(_det(device=device)) == expected


def test_same_naa_device_on_three_hosts_becomes_one_group_across_clusters():
    # クラスタの関係は読まないので、どのクラスタのホストかに関係なくまとまる。
    members = [_det("host-1", 0), _det("host-2", 1), _det("host-30", 2, events=3)]
    [group] = group_detections(members)
    assert isinstance(group, DetectionGroup)
    assert (group.scope.kind, group.scope.value) == ("device", "naa.600a")
    assert group.host_count == 3
    assert group.event_count == 5
    assert group.first_utc == T0
    assert group.last_utc == T0 + timedelta(minutes=2)
    assert set(group.members) == set(members)


def test_device_ids_differing_only_in_case_are_the_same_device():
    [group] = group_detections([_det("host-1", device="naa.A1"), _det("host-2", device="naa.a1")])
    assert isinstance(group, DetectionGroup)
    assert group.scope.value == "naa.a1"


@pytest.mark.parametrize("device", ["mpx.vmhba1:C0:T0:L0", "t10.ATA___X", "vml.0200", None])
def test_local_or_unknown_devices_are_not_grouped(device):
    rows = group_detections([_det("host-1", device=device), _det("host-2", device=device)])
    assert len(rows) == 2
    assert _groups(rows) == []


def test_two_detections_of_one_host_are_not_a_group():
    rows = group_detections([_det("host-1", 0), _det("host-1", 4)])
    assert len(rows) == 2 and _groups(rows) == []


def test_host_count_counts_distinct_hosts():
    [group] = group_detections([_det("host-1", 0), _det("host-1", 4), _det("host-2", 2)])
    assert isinstance(group, DetectionGroup)
    assert group.host_count == 2
    assert len(group.members) == 3


@pytest.mark.parametrize(("gap_seconds", "grouped"), [(300, True), (301, False)])
def test_chain_joins_when_start_gap_is_within_the_pattern_width(gap_seconds, grouped):
    rows = group_detections([_det("host-1", 0), _det("host-2", gap_seconds / 60)])
    assert bool(_groups(rows)) is grouped


def test_chain_is_bounded_to_three_times_the_width_from_the_first_member():
    # 5 分おきに順に落ちる。最初から 15 分ちょうどまではつながり、20 分のホストは新しいまとまりになる。
    rows = group_detections([_det(f"host-{i}", 5 * i) for i in range(6)])
    groups = sorted(_groups(rows), key=lambda g: g.first_utc)
    assert [sorted(m.entity_moid for m in g.members) for g in groups] == [
        ["host-0", "host-1", "host-2", "host-3"],
        ["host-4", "host-5"],
    ]


def test_long_repeat_detection_does_not_absorb_a_later_host():
    flapping = PATTERNS["host-conn-flapping"]
    # デバイスのまとめで確かめる。1 台目は 3 時間続く。
    long = _det("host-1", 0, last=180)
    later = _det("host-2", 60)
    rows = group_detections([long, later])
    assert _groups(rows) == []
    # クラスタの関係を渡さなければ、クラスタのパターンはまとめない。
    assert _groups(group_detections([_det("host-1", 0, pattern=flapping), _det("host-2", 0, pattern=flapping)])) == []


def test_other_vcenter_and_other_pattern_are_separate():
    other = replace(PDL, id="pdl-copy")
    rows = group_detections([
        _det("host-1", vc=VC), _det("host-1", vc=VC2), _det("host-2", pattern=other),
    ])
    assert _groups(rows) == []
    rows = group_detections([
        _det("host-1", vc=VC), _det("host-2", vc=VC), _det("host-1", vc=VC2), _det("host-2", vc=VC2),
    ])
    assert sorted((g.vcenter_id, g.host_count) for g in _groups(rows)) == [(VC, 2), (VC2, 2)]


def test_pattern_without_group_by_is_never_grouped():
    ha = PATTERNS["ha-failover"]
    rows = group_detections([_det("domain-c1", pattern=ha), _det("domain-c2", pattern=ha)])
    assert len(rows) == 2 and _groups(rows) == []


def test_group_id_is_stable_and_derived_from_scope_and_first_time():
    [group] = group_detections([_det("host-1", 0), _det("host-2", 1)])
    assert isinstance(group, DetectionGroup)
    raw = f"{VC}:pdl:device:naa.600a:{int(T0.timestamp())}"
    assert group.group_id == hashlib.sha256(raw.encode()).hexdigest()[:16]


def test_ongoing_group_is_ordered_by_its_latest_time():
    apd = PATTERNS["apd-timeout"]
    # 古く始まったが最後の時刻が新しいまとまりは、新しい単独の検知より前に並ぶ（同じ critical）。
    group_members = [_det("host-1", 0), _det("host-2", 1, last=100)]
    single = _det("host-9", 50, pattern=apd)
    rows = group_detections([single, *group_members])
    assert isinstance(rows[0], DetectionGroup)
    assert rows[1] is single


def test_without_groups_rows_keep_the_detection_order():
    flapping = PATTERNS["host-conn-flapping"]
    detections = [
        _det("host-1", 0, pattern=flapping), _det("host-2", 0, pattern=flapping),
        _det("host-3", 10, device="mpx.a"), _det("host-4", 10, device=None),
        _det("host-5", 30, pattern=PATTERNS["nic-link-flapping"]),
    ]
    expected = list(detections)
    sort_detections_for_display(expected)
    assert group_detections(detections) == expected


def test_members_are_in_display_order():
    members = [_det("host-1", 0), _det("host-2", 1, last=3), _det("host-3", 2)]
    [group] = group_detections(members)
    expected = list(members)
    sort_detections_for_display(expected)
    assert isinstance(group, DetectionGroup)
    assert list(group.members) == expected


def test_detections_in_the_top_twenty_stay_reachable_with_ties_at_the_boundary():
    # 同じ last_utc の検知が 20 件の境目にまたがっても、上位 20 件の検知は、行か、行のメンバーとして残る。
    apd = PATTERNS["apd-timeout"]
    detections = [_det(f"host-{i:02}", 0, pattern=apd) for i in range(15)]
    detections += [_det(f"host-{i:02}", 0, device="naa.b") for i in range(20, 30)]
    detections += [_det(f"host-{i:02}", 0, device="mpx.x") for i in range(30, 40)]
    top = list(detections)
    sort_detections_for_display(top)
    rows = group_detections(detections)[:20]
    reachable = set()
    for row in rows:
        reachable.update(row.members if isinstance(row, DetectionGroup) else (row,))
    assert set(top[:20]) <= reachable


def test_display_device_id_keeps_the_case_of_the_representative_member():
    # まとめる鍵は小文字、表示は代表のメンバー（表示の順の先頭）の元の大小文字。
    [group] = group_detections([_det("host-1", 1, device="naa.600A"), _det("host-2", 0, device="NAA.600a")])
    assert isinstance(group, DetectionGroup)
    assert group.scope.value == "naa.600a"
    assert group.display_device_id == group.members[0].device_id == "naa.600A"


def _shape(rows):
    return [
        ("group", tuple(m.event_ids for m in row.members), row.group_id) if isinstance(row, DetectionGroup)
        else ("detection", row.event_ids)
        for row in rows
    ]


def test_result_does_not_depend_on_the_input_order():
    detections = [
        _det("host-3", 0), _det("host-1", 2), _det("host-2", 2), _det("host-5", 20), _det("host-4", 30),
        _det("host-6", 1, device="mpx.vmhba0:C0:T0:L0"), _det("host-7", 0, device="eui.0011"), _det("host-8", 3, device="eui.0011"),
    ]
    expected = _shape(group_detections(detections))
    assert _shape(group_detections(list(reversed(detections)))) == expected
    assert _shape(group_detections(detections[3:] + detections[:3])) == expected


def test_a_host_left_alone_after_the_chain_breaks_returns_to_a_single_detection():
    # 0・5・10・15 分の 4 台がまとまり、上限を超えた 20 分の 1 台は単独の検知に戻る。
    alone = _det("host-4", 20)
    rows = group_detections([_det(f"host-{i}", 5 * i) for i in range(4)] + [alone])
    [group] = _groups(rows)
    assert group.host_count == 4
    assert alone in rows


def test_members_starting_at_the_same_time_are_ordered_by_host_moid():
    rows = group_detections([_det("host-c", 0), _det("host-a", 0), _det("host-b", 0)])
    [group] = _groups(rows)
    assert [m.entity_moid for m in group.members] == ["host-a", "host-b", "host-c"]


# --- クラスタでのまとめ（PR B2） ---

FLAPPING = PATTERNS["host-conn-flapping"]
APD_TIMEOUT = PATTERNS["apd-timeout"]


def _clusters(detections, cluster_by_host):
    """検知ごとの ``first_utc`` の時点のクラスタ（関係を読んだ結果）を、ホストの対応から作る。"""
    return {
        cluster_key(d): cluster_by_host[d.entity_moid]
        for d in detections if cluster_by_host.get(d.entity_moid) is not None
    }


def test_cluster_pattern_groups_hosts_of_the_same_cluster():
    detections = [
        _det("host-1", 0, pattern=FLAPPING), _det("host-2", 1, pattern=FLAPPING), _det("host-3", 2, pattern=FLAPPING),
        _det("host-4", 0, pattern=FLAPPING), _det("host-5", 1, pattern=FLAPPING),
        # スタンドアロンのホスト（クラスタの関係が無い）。
        _det("host-6", 0, pattern=FLAPPING), _det("host-7", 0, pattern=FLAPPING),
    ]
    clusters = _clusters(detections, {
        "host-1": "domain-c1", "host-2": "domain-c1", "host-3": "domain-c1",
        "host-4": "domain-c2", "host-5": "domain-c2",
    })
    rows = group_detections(detections, clusters)
    groups = sorted(_groups(rows), key=lambda g: g.scope.value)
    assert [(g.scope.kind, g.scope.value, g.host_count) for g in groups] == [
        ("cluster", "domain-c1", 3), ("cluster", "domain-c2", 2),
    ]
    singles = [row.entity_moid for row in rows if not isinstance(row, DetectionGroup)]
    assert sorted(singles) == ["host-6", "host-7"]
    assert all(g.display_device_id is None for g in groups)


def test_without_relations_cluster_patterns_stay_single_as_in_b1():
    detections = [_det("host-1", 0, pattern=FLAPPING), _det("host-2", 0, pattern=FLAPPING)]
    assert _groups(group_detections(detections)) == []
    assert _groups(group_detections(detections, {})) == []


def test_each_member_uses_the_cluster_at_its_own_first_time():
    # host-2 は障害の後に domain-c2 へ移った。障害の時点（first_utc）の domain-c1 でまとまる。
    h1, h2 = _det("host-1", 0, pattern=FLAPPING), _det("host-2", 3, pattern=FLAPPING)
    later = _det("host-2", 60, pattern=FLAPPING)
    clusters = {cluster_key(h1): "domain-c1", cluster_key(h2): "domain-c1", cluster_key(later): "domain-c2"}
    rows = group_detections([h1, h2, later], clusters)
    [group] = _groups(rows)
    assert group.scope.value == "domain-c1"
    assert set(group.members) == {h1, h2}
    assert later in rows


@pytest.mark.parametrize("device", ["mpx.vmhba1:C0:T0:L0", "t10.ATA___X", None])
def test_storage_detection_without_a_shared_device_falls_back_to_the_cluster(device):
    detections = [_det("host-1", 0, device=device), _det("host-2", 1, device=device)]
    rows = group_detections(detections, _clusters(detections, {"host-1": "domain-c1", "host-2": "domain-c1"}))
    [group] = _groups(rows)
    assert (group.scope.kind, group.scope.value) == ("cluster", "domain-c1")


def test_apd_without_device_falls_back_to_the_cluster():
    detections = [_det("host-1", 0, pattern=APD_TIMEOUT), _det("host-2", 1, pattern=APD_TIMEOUT)]
    rows = group_detections(detections, _clusters(detections, {"host-1": "domain-c1", "host-2": "domain-c1"}))
    [group] = _groups(rows)
    assert (group.pattern.id, group.scope.kind) == ("apd-timeout", "cluster")


def test_shared_device_stays_on_the_device_even_when_alone():
    # naa. の検知はデバイスでまとめる。相手がいなくても、クラスタには落とさない。
    naa = _det("host-1", 0, device="naa.600a")
    local = _det("host-2", 0, device="mpx.vmhba1:C0:T0:L0")
    rows = group_detections([naa, local], _clusters([naa, local], {"host-1": "domain-c1", "host-2": "domain-c1"}))
    assert _groups(rows) == []
    # 同じ naa. の 2 台は、クラスタが違ってもデバイスでまとまる。
    other = _det("host-3", 1, device="naa.600A")
    rows = group_detections([naa, other], _clusters([naa, other], {"host-1": "domain-c1", "host-3": "domain-c2"}))
    [group] = _groups(rows)
    assert (group.scope.kind, group.scope.value) == ("device", "naa.600a")


def test_ha_failover_is_not_grouped_by_cluster():
    ha = PATTERNS["ha-failover"]
    detections = [_det("host-1", 0, pattern=ha), _det("host-2", 0, pattern=ha)]
    rows = group_detections(detections, _clusters(detections, {"host-1": "domain-c1", "host-2": "domain-c1"}))
    assert _groups(rows) == []


def test_cluster_groups_do_not_cross_vcenters_or_patterns():
    link = PATTERNS["nic-link-flapping"]
    detections = [
        _det("host-1", 0, pattern=FLAPPING, vc=VC), _det("host-2", 0, pattern=FLAPPING, vc=VC2),
        _det("host-3", 0, pattern=link, vc=VC),
    ]
    clusters = _clusters(detections, {"host-1": "domain-c1", "host-2": "domain-c1", "host-3": "domain-c1"})
    assert _groups(group_detections(detections, clusters)) == []


def test_cluster_group_id_uses_the_cluster_moid():
    detections = [_det("host-1", 0, pattern=FLAPPING), _det("host-2", 1, pattern=FLAPPING)]
    [group] = group_detections(detections, _clusters(detections, {"host-1": "domain-c1", "host-2": "domain-c1"}))
    assert isinstance(group, DetectionGroup)
    raw = f"{VC}:host-conn-flapping:cluster:domain-c1:{int(T0.timestamp())}"
    assert group.group_id == hashlib.sha256(raw.encode()).hexdigest()[:16]


def test_cluster_candidates_need_two_hosts_of_one_pattern_and_vcenter():
    # 関係を読む必要があるのは、同じパターン・vCenter でクラスタに落ちうるホストが 2 台以上あるときだけ。
    assert cluster_candidates([_det("host-1", 0, pattern=FLAPPING)]) == []
    assert cluster_candidates([_det("host-1", 0, pattern=FLAPPING), _det("host-1", 9, pattern=FLAPPING)]) == []
    assert cluster_candidates([_det("host-1", 0, pattern=FLAPPING), _det("host-2", 0, pattern=FLAPPING, vc=VC2)]) == []
    assert cluster_candidates([_det("host-1", 0), _det("host-2", 0)]) == []
    ha = PATTERNS["ha-failover"]
    assert cluster_candidates([_det("host-1", 0, pattern=ha), _det("host-2", 0, pattern=ha)]) == []
    pair = [_det("host-1", 0, pattern=FLAPPING), _det("host-2", 0, pattern=FLAPPING)]
    assert cluster_candidates(pair) == pair
    local = [_det("host-1", 0, device="mpx.a"), _det("host-2", 0, device=None)]
    assert cluster_candidates(local) == local


def _apd(host, minute, device):
    return replace(_det(host, minute, pattern=APD_TIMEOUT), group_device_id=device)


def test_apd_with_the_same_naa_device_groups_by_device_across_clusters():
    """APD の本文のデバイス ID（PR C）は、クラスタより先に使う。クラスタをまたいでもまとまる。"""
    # 表示の順の先頭は、最後の時刻が新しい host-2。
    members = [_apd("host-1", 0, "naa.600a"), _apd("host-2", 1, "naa.600A")]
    clusters = {cluster_key(members[0]): "domain-c1", cluster_key(members[1]): "domain-c2"}
    [group] = group_detections(members, clusters)
    assert isinstance(group, DetectionGroup)
    assert (group.scope.kind, group.scope.value) == ("device", "naa.600a")
    # 表示は代表のメンバーの元の表記。検知の device_id（PDL だけ）は None のまま。
    assert group.display_device_id == "naa.600A"
    assert all(m.device_id is None for m in group.members)
    # 共有のデバイス ID があるので、クラスタの関係を読む対象にならない。
    assert cluster_candidates(members) == []


@pytest.mark.parametrize("device", [None, "mpx.vmhba32:C0:T0:L0"])
def test_apd_without_a_shared_device_falls_back_to_the_cluster(device):
    members = [_apd("host-1", 0, device), _apd("host-2", 1, device)]
    assert shared_device_id(members[0]) is None
    clusters = {cluster_key(m): "domain-c1" for m in members}
    [group] = group_detections(members, clusters)
    assert isinstance(group, DetectionGroup)
    assert (group.scope.kind, group.scope.value, group.display_device_id) == ("cluster", "domain-c1", None)



# デバイスのまとまりに入れなかった APD は、ID の無い検知と同じくクラスタの候補に戻す（調整役の決定。B2 からの後退を防ぐ）。
def _apd_rows(members, cluster_of):
    clusters = {cluster_key(m): cluster_of[m.entity_moid] for m in members}
    return group_detections(members, clusters), cluster_candidates(members)


def _shape(rows):
    groups = sorted(
        (g.scope.kind, g.scope.value, g.display_device_id, tuple(sorted(m.entity_moid for m in g.members)))
        for g in _groups(rows)
    )
    singles = sorted(r.entity_moid for r in rows if not isinstance(r, DetectionGroup))
    return groups, singles


def test_apd_alone_on_its_device_falls_back_to_the_cluster_with_a_host_without_an_id():
    # (a) 同じクラスタの 2 台。片方は naa.X、片方は ID なし。
    members = [_apd("host-1", 0, "naa.X"), _apd("host-2", 1, None)]
    rows, candidates = _apd_rows(members, {"host-1": "domain-c1", "host-2": "domain-c1"})
    assert _shape(rows) == ([("cluster", "domain-c1", None, ("host-1", "host-2"))], [])
    assert candidates == members


def test_apd_device_group_leaves_the_host_without_an_id_alone():
    # (b) 同じクラスタの 3 台。2 台が naa.X、1 台が ID なし。クラスタの候補は 1 台だけなのでまとまらない。
    members = [_apd("host-1", 0, "naa.X"), _apd("host-2", 1, "naa.x"), _apd("host-3", 2, None)]
    rows, candidates = _apd_rows(members, {h: "domain-c1" for h in ("host-1", "host-2", "host-3")})
    assert _shape(rows) == ([("device", "naa.x", "naa.x", ("host-1", "host-2"))], ["host-3"])
    assert candidates == []


def test_apd_on_different_devices_of_one_cluster_groups_by_the_cluster_without_naming_a_device():
    # (c) 同じクラスタの 2 台が、別々の LUN（naa.X と naa.Y）で APD。同じクラスタで同じ時間帯、という B2 のまとまり。
    members = [_apd("host-1", 0, "naa.X"), _apd("host-2", 1, "naa.Y")]
    rows, candidates = _apd_rows(members, {"host-1": "domain-c1", "host-2": "domain-c1"})
    assert _shape(rows) == ([("cluster", "domain-c1", None, ("host-1", "host-2"))], [])
    assert candidates == members


def test_pdl_alone_on_its_device_still_does_not_fall_back_to_the_cluster():
    # (e) PDL はデバイスが検知の単位なので、相手がいなくてもクラスタに落とさない（B1・B2 のまま）。
    naa = _det("host-1", 0, device="naa.600a")
    other = _det("host-2", 0, device="naa.600b")
    rows, candidates = _apd_rows([naa, other], {"host-1": "domain-c1", "host-2": "domain-c1"})
    assert _shape(rows) == ([], ["host-1", "host-2"])
    assert candidates == []


def test_apd_grouping_does_not_depend_on_the_input_order():
    # (f) 入力の順を入れ替えても、まとまりと単独の行が同じ。1 つの検知が 2 つのまとまりに入らない。
    members = [
        _apd("host-1", 0, "naa.X"), _apd("host-2", 1, "naa.x"), _apd("host-3", 2, None),
        _apd("host-4", 3, "naa.Y"), _apd("host-5", 4, None), _apd("host-6", 0, "eui.Z"),
    ]
    cluster_of = {"host-1": "c1", "host-2": "c1", "host-3": "c1", "host-4": "c2", "host-5": "c2", "host-6": "c3"}
    expected = (
        [("cluster", "c2", None, ("host-4", "host-5")), ("device", "naa.x", "naa.x", ("host-1", "host-2"))],
        ["host-3", "host-6"],
    )
    for order in (members, members[::-1], members[3:] + members[:3]):
        rows, _ = _apd_rows(order, cluster_of)
        assert _shape(rows) == expected
        seen = [m.event_ids for g in _groups(rows) for m in g.members]
        assert len(seen) == len(set(seen))
        assert rows == _apd_rows(members, cluster_of)[0]



def test_apd_with_the_same_naa_on_different_vcenters_does_not_group():
    members = [_apd("host-1", 0, "naa.X"), replace(_apd("host-2", 1, "naa.X"), vcenter_id=VC2)]
    rows, candidates = _apd_rows(members, {"host-1": "domain-c1", "host-2": "domain-c1"})
    # 別の vCenter なので、デバイスでもクラスタでも（同じ moid のクラスタでも）まとまらない。
    assert _shape(rows) == ([], ["host-1", "host-2"])
    assert candidates == []


def test_apd_with_the_same_naa_far_apart_groups_neither_by_device_nor_by_cluster():
    # apd-timeout の時間幅は 10 分。開始の差が 11 分なら、同じデバイス・同じクラスタでもつながらない。
    members = [_apd("host-1", 0, "naa.X"), _apd("host-2", 11, "naa.X")]
    rows, _ = _apd_rows(members, {"host-1": "domain-c1", "host-2": "domain-c1"})
    assert _shape(rows) == ([], ["host-1", "host-2"])


# --- PR G: 対応の表でローカルと分かったデバイス --------------------------------------------------


def test_device_recorded_as_local_falls_to_the_cluster():
    """対応の表でローカル（ホストで修飾した要素）と分かった naa. は、デバイスでまとめず、クラスタに落とす。"""
    members = [_det("host-1", 0), _det("host-2", 1), _det("host-3", 2)]
    clusters = {cluster_key(m): "domain-c1" for m in members}
    local = {device_key(members[0])}
    assert shared_device_id(members[0], local) is None
    assert shared_device_id(members[1], local) == "naa.600a"
    rows = group_detections(members, clusters, local)
    # host-2・host-3 は共有のまま、デバイスでまとまる。host-1 はクラスタの候補になるが、相手がいないので単独。
    assert _shape(rows) == ([("device", "naa.600a", "naa.600a", ("host-2", "host-3"))], ["host-1"])
    assert cluster_candidates(members, local) == []
    # 3 台ともローカルなら、同じクラスタの 3 台のまとまりになる。
    all_local = {device_key(m) for m in members}
    rows = group_detections(members, clusters, all_local)
    assert _shape(rows) == ([("cluster", "domain-c1", None, ("host-1", "host-2", "host-3"))], [])
    assert cluster_candidates(members, all_local) == members


def test_local_device_key_depends_on_the_host_time_and_device():
    """鍵は vCenter・ホスト・first_utc・小文字のデバイス ID。ほかの検知には効かない。"""
    member = _det("host-1", 0, device="NAA.600A")
    assert device_key(member) == (VC, "host-1", member.first_utc, "naa.600a")
    assert device_key(_det("host-1", 0, device="mpx.vmhba1:C0:T0:L0")) is None
    assert device_key(_apd("host-1", 0, None)) is None
    assert device_key(_apd("host-1", 0, "eui.0011")) == (VC, "host-1", T0, "eui.0011")
    other = _det("host-1", 0, device="naa.600b")
    assert shared_device_id(other, {device_key(member)}) == "naa.600b"


def test_apd_with_a_local_device_falls_to_the_cluster():
    members = [_apd("host-1", 0, "naa.X"), _apd("host-2", 1, "naa.X")]
    clusters = {cluster_key(m): "domain-c1" for m in members}
    rows = group_detections(members, clusters, {device_key(members[1])})
    assert _shape(rows) == ([("cluster", "domain-c1", None, ("host-1", "host-2"))], [])
