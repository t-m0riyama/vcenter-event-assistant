"""LUN とパスの今の値の形（案 C。Issue #562 の PR E2a）を試験する。"""

from vcenter_event_assistant.collectors import storage_path_values as spv
from vcenter_event_assistant.collectors.storage_paths import LunReading, PathReading


def lun(key, name, *, local=None, lun_type="disk", paths=(), operational=("ok",), policy="VMW_PSP_RR"):
    return LunReading(
        key=key,
        canonical_name=name,
        lun_type=lun_type,
        local_disk=local,
        operational=tuple(operational),
        policy=policy,
        paths=tuple(PathReading(n, s, a) for n, s, a in paths),
    )


def test_keys_and_rules_live_in_one_place():
    assert spv.STORAGE_PATH_KEY == "storage.path"
    assert spv.STORAGE_LUN_KEY == "storage.lun"
    assert set(spv.STORAGE_PATH_RULES) == {"storage.path", "storage.lun"}
    path_rule = spv.STORAGE_PATH_RULES["storage.path"]
    assert path_rule.elements and path_rule.history
    assert path_rule.hash_fields == ("state",) and path_rule.refresh_value
    assert path_rule.entity_types == frozenset({"HostSystem"})
    assert path_rule.removal_summary_over == spv.REMOVAL_SUMMARY_OVER
    lun_rule = spv.STORAGE_PATH_RULES["storage.lun"]
    assert lun_rule.elements and lun_rule.history and lun_rule.hash_fields is None
    assert lun_rule.removal_summary_over == spv.REMOVAL_SUMMARY_OVER


def test_host_values_have_the_shape_of_plan_c():
    shared = lun(
        "lun-1",
        "NAA.600A",
        local=False,
        paths=[("vmhba2:C0:T0:L1", "active", "vmhba2"), ("vmhba3:C0:T0:L1", "dead", "vmhba3")],
    )
    local = lun("lun-2", "mpx.vmhba0:C0:T0:L0", local=True, paths=[("vmhba0:C0:T0:L0", "active", "vmhba0")])
    result = spv.host_values("host-1", [shared, local])
    assert result.values == {
        ("storage.lun", "naa.600a"): {
            "lun_type": "disk",
            "operational": ["ok"],
            "policy": "VMW_PSP_RR",
            "path_count": 2,
        },
        ("storage.path", "vmhba2:C0:T0:L1"): {"state": "active", "lun": "naa.600a", "adapter": "vmhba2"},
        ("storage.path", "vmhba3:C0:T0:L1"): {"state": "dead", "lun": "naa.600a", "adapter": "vmhba3"},
        ("storage.lun", "host-1/mpx.vmhba0:c0:t0:l0"): {
            "lun_type": "disk",
            "operational": ["ok"],
            "policy": "VMW_PSP_RR",
            "path_count": 1,
        },
        ("storage.path", "vmhba0:C0:T0:L0"): {
            "state": "active",
            "lun": "host-1/mpx.vmhba0:c0:t0:l0",
            "adapter": "vmhba0",
        },
    }
    assert (result.luns, result.paths, result.skipped_luns, result.duplicate_paths) == (2, 3, 0, 0)


def test_non_disk_luns_are_skipped_and_luns_without_a_name_use_the_key():
    cdrom = lun("lun-3", "mpx.vmhba32:C0:T0:L0", lun_type="cdrom", paths=[("vmhba32:C0:T0:L0", "active", "vmhba32")])
    unnamed = lun("Key-9", None, lun_type=None, paths=[("vmhba1:C0:T0:L9", "active", None)])
    nothing = lun(None, None, lun_type=None)
    result = spv.host_values("host-1", [cdrom, unnamed, nothing])
    assert set(result.values) == {("storage.lun", "host-1/key-9"), ("storage.path", "vmhba1:C0:T0:L9")}
    assert result.values["storage.lun", "host-1/key-9"]["lun_type"] is None
    assert result.skipped_luns == 2


def test_duplicate_path_names_keep_the_first_and_are_counted():
    a = lun("lun-1", "naa.1", paths=[("p", "active", "vmhba1")])
    b = lun("lun-2", "naa.2", paths=[("p", "dead", "vmhba1")])
    result = spv.host_values("host-1", [a, b])
    assert result.values["storage.path", "p"]["lun"] == "naa.1"
    assert result.duplicate_paths == 1
    assert result.values["storage.lun", "naa.2"]["path_count"] == 1


def test_paths_without_a_name_are_skipped_and_counted():
    result = spv.host_values("host-1", [lun("lun-1", "naa.1", paths=[("", "dead", "vmhba1"), ("p", "active", "vmhba1")])])
    assert ("storage.path", "") not in result.values
    assert result.unnamed_paths == 1 and result.paths == 1
    assert result.values["storage.lun", "naa.1"]["path_count"] == 2


def test_path_distributions_count_states_and_name_shapes_only():
    result = spv.host_values(
        "host-1",
        [lun("lun-1", "naa.1", paths=[("vmhba1:C0:T0:L1", "active", "vmhba1"), ("iqn.x:1-naa.1", "dead", "vmhba64")])],
    )
    states, shapes = spv.path_distributions([result])
    assert states == {"active": 1, "dead": 1}
    assert shapes == {"runtime": 1, "iqn": 1}


def test_enum_texts_are_cut_and_unknown_states_are_kept():
    long = "x" * 200
    result = spv.host_values(
        "host-1", [lun("lun-1", "naa.1", policy=long, operational=[long], paths=[("p", "weird\x00", "a")])]
    )
    value = result.values["storage.lun", "naa.1"]
    assert len(value["policy"]) == 64 and len(value["operational"][0]) == 64
    assert result.values["storage.path", "p"]["state"] == "weird"


def test_path_name_shape_returns_only_known_prefixes():
    assert spv.path_name_shape("vmhba1:C0:T0:L0") == "runtime"
    assert spv.path_name_shape("fc.20000000c9a1b2c3:10000000c9a1b2c3-fc.500a:500a-naa.600a") == "fc"
    assert spv.path_name_shape("iqn.1998-01.com.vmware:esx-1-00023d000001,iqn.2000-01.example:t,t,1-naa.1") == "iqn"
    assert spv.path_name_shape("sas.5000-sas.5001-naa.1") == "sas"
    assert spv.path_name_shape("secret-host.example") == "other"
    assert spv.path_name_shape("") == "other"
