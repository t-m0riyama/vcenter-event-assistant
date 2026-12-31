"""分散スイッチ（DVS）と分散ポートグループ（DVPG）の見本（Issue #567）。

正規化のテストの値は、ここだけに置く。実機の値が届いたら ``origin="real"`` の見本を足し、食い違う
``guess`` を消して、落ちたテストに沿って正規化を直す（計画書
``docs/plans/2026-12-31-dvs-config-and-nic-link-speed.md`` の 3.2）。

``origin`` は ``real``（実機）・``vcsim``（vcsim 0.52.0 が返した形）・``guess``（推測）。**今は ``real`` が
1 件も無い。** テストが通っても、実機の値の返り方に合っている根拠にはならない。

見本は pyVmomi の型で作る（型に無い属性を書くと例外になる）。テストの間で書き換えが漏れないよう、
読むたびに作り直す。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from pyVmomi import vim

VMW = vim.dvs.VmwareDistributedVirtualSwitch
Origin = Literal["real", "vcsim", "guess"]
Expected = dict[str, Any]
Carried = Literal["unknown-type", "no-value"]


@dataclass(frozen=True)
class Sample:
    """1 つの対象の値と、正規化した結果か、持ち越す理由（知らない型、値なし）。

    ``soap`` が偽の見本は、型の定義で必須の項目が無く、直列化できない。
    """

    id: str
    origin: Origin
    build: Callable[[], Any]
    expected: Expected | Carried
    soap: bool = True


@dataclass(frozen=True)
class Change:
    """2 回の観測と、差分の行（項目、前、後）。"""

    id: str
    origin: Origin
    before: Callable[[], Any]
    after: Callable[[], Any]
    diffs: list[tuple[str, str, str]]


def vlan_id(number: int, inherited: bool = False) -> Any:
    return VMW.VlanIdSpec(inherited=inherited, vlanId=number)


def trunk(*ranges: tuple[int, int], inherited: bool = False) -> Any:
    return VMW.TrunkVlanSpec(
        inherited=inherited, vlanId=[vim.NumericRange(start=start, end=end) for start, end in ranges]
    )


def pvlan(number: int) -> Any:
    return VMW.PvlanSpec(inherited=False, pvlanId=number)


def unknown_vlan(inherited: bool) -> Any:
    """知らない型の代わり。3 つの型のどれでもない、基底の型を使う。"""
    return VMW.VlanSpec(inherited=inherited)


def text(value: str | None, inherited: bool = False) -> Any:
    return vim.StringPolicy(inherited=inherited, value=value)


def flag(value: bool | None, inherited: bool = False) -> Any:
    return vim.BoolPolicy(inherited=inherited, value=value)


def order(active: list[str], standby: list[str], inherited: bool = False) -> Any:
    return VMW.UplinkPortOrderPolicy(inherited=inherited, activeUplinkPort=active, standbyUplinkPort=standby)


def teaming(inherited: bool = False, **fields: Any) -> Any:
    return VMW.UplinkPortTeamingPolicy(inherited=inherited, **fields)


def security(inherited: bool = False, **fields: Any) -> Any:
    return VMW.SecurityPolicy(inherited=inherited, **fields)


def mac(inherited: bool = False, **fields: Any) -> Any:
    return VMW.MacManagementPolicy(inherited=inherited, **fields)


def flags(promiscuous: bool, changes: bool, forged: bool) -> dict[str, bool]:
    return {"allowPromiscuous": promiscuous, "macChanges": changes, "forgedTransmits": forged}


def port_setting(**fields: Any) -> Any:
    return VMW.VmwarePortConfigPolicy(**fields)


def setting(inherited: bool, **over: Any) -> Any:
    """すべての項目を埋めた値。``inherited`` が真でも、中には実効値が入っていると推測する。"""
    return port_setting(
        **{
            "vlan": vlan_id(10, inherited),
            "uplinkTeamingPolicy": teaming(
                inherited,
                policy=text("loadbalance_srcid", inherited),
                notifySwitches=flag(True, inherited),
                uplinkPortOrder=order(["Uplink 1"], ["Uplink 2"], inherited),
            ),
            "securityPolicy": security(
                inherited, **{key: flag(value, inherited) for key, value in flags(False, True, True).items()}
            ),
            "macManagementPolicy": mac(inherited, **flags(False, True, True)),
            "blocked": flag(False, inherited),
            **over,
        }
    )


def inheriting(**over: Any) -> Callable[[], Any]:
    """すべてを継承している DVPG の、一部の項目だけを替えた値。"""
    return lambda: setting(True, **over)


def overriding(**over: Any) -> Callable[[], Any]:
    return lambda: setting(False, **over)


INHERITED: Expected = dict.fromkeys(
    (
        "vlan",
        "teaming_policy",
        "active_uplinks",
        "standby_uplinks",
        "allow_promiscuous",
        "mac_changes",
        "forged_transmits",
        "blocked",
    ),
    "inherited",
)
NO_VALUE: Expected = dict.fromkeys(INHERITED)
OVERRIDDEN: Expected = {
    "vlan": "10",
    "teaming_policy": "loadbalance_srcid",
    "active_uplinks": ["Uplink 1"],
    "standby_uplinks": ["Uplink 2"],
    "allow_promiscuous": False,
    "mac_changes": True,
    "forged_transmits": True,
    "blocked": False,
}


def _security_only(sec: Any, management: Any) -> Callable[[], Any]:
    return inheriting(securityPolicy=sec, macManagementPolicy=management)


def _vlan_sample(name: str, origin: Origin, spec: Any, expected: str | None) -> Sample:
    return Sample(name, origin, lambda: port_setting(vlan=spec), {**NO_VALUE, "vlan": expected})


# DVPG の config.defaultPortConfig
PORTGROUPS = [
    # vcsim が返した形。値の無い項目は、印も値も無い（セキュリティ、ブロック、アップリンクの並び）。
    _vlan_sample("vlan-id", "vcsim", vlan_id(20), "20"),
    Sample("no-items", "vcsim", port_setting, NO_VALUE),
    Sample(
        "uplink-portgroup-full-trunk",
        "vcsim",
        lambda: port_setting(
            vlan=trunk((0, 4094)),
            uplinkTeamingPolicy=teaming(
                policy=text("loadbalance_srcid"),
                reversePolicy=flag(True),
                notifySwitches=flag(True),
                rollingOrder=flag(True),
            ),
        ),
        {**NO_VALUE, "vlan": "trunk 0-4094", "teaming_policy": "loadbalance_srcid"},
    ),
    # VLAN
    _vlan_sample("vlan-none", "guess", vlan_id(0), "0"),
    _vlan_sample("vlan-private", "guess", pvlan(101), "pvlan 101"),
    _vlan_sample("vlan-trunk-sorted-and-joined", "guess", trunk((10, 10), (4, 5), (1, 3), (2, 4)), "trunk 1-5,10"),
    _vlan_sample("vlan-trunk-range-inside-another", "guess", trunk((1, 10), (2, 3)), "trunk 1-10"),
    _vlan_sample("vlan-trunk-without-ranges", "guess", trunk(), "trunk"),
    _vlan_sample("vlan-unknown-type-inherited", "guess", unknown_vlan(True), "inherited"),
    Sample("vlan-unknown-type-overridden", "guess", inheriting(vlan=unknown_vlan(False)), "unknown-type"),
    Sample("setting-of-base-type", "guess", vim.dvs.DistributedVirtualPort.Setting, "unknown-type"),
    # 継承の印
    Sample("all-inherited", "guess", inheriting(), INHERITED),
    Sample("all-overridden", "guess", overriding(), OVERRIDDEN),
    Sample(
        "item-overrides-inherited-teaming",
        "guess",
        inheriting(
            uplinkTeamingPolicy=teaming(
                True,
                policy=text("failover_explicit"),
                uplinkPortOrder=order(["lag1"], []),
            )
        ),
        {**INHERITED, "teaming_policy": "failover_explicit", "active_uplinks": ["lag1"], "standby_uplinks": []},
    ),
    Sample(
        "item-inherits-in-overridden-teaming",
        "guess",
        inheriting(
            uplinkTeamingPolicy=teaming(
                policy=text("loadbalance_ip", True), uplinkPortOrder=order(["Uplink 1"], [], True)
            )
        ),
        INHERITED,
    ),
    Sample("inherited-teaming-without-items", "guess", inheriting(uplinkTeamingPolicy=teaming(True)), INHERITED),
    Sample(
        "overridden-without-value",
        "guess",
        inheriting(blocked=flag(None), uplinkTeamingPolicy=teaming(policy=text(None))),
        {**INHERITED, "blocked": None, "teaming_policy": None, "active_uplinks": None, "standby_uplinks": None},
    ),
    # セキュリティの 2 つの入れ物
    Sample(
        "security-only-old-container-overridden",
        "guess",
        _security_only(
            security(True, allowPromiscuous=flag(True), macChanges=flag(False, True)), mac(True, **flags(False, True, True))
        ),
        {**INHERITED, "allow_promiscuous": True},
    ),
    Sample(
        "security-only-new-container-overridden",
        "guess",
        _security_only(
            security(True, **{key: flag(False, True) for key in flags(False, False, False)}),
            mac(**flags(True, False, True)),
        ),
        {**INHERITED, "allow_promiscuous": True, "mac_changes": False, "forged_transmits": True},
    ),
    Sample(
        "security-new-container-wins",
        "guess",
        _security_only(
            security(**{key: flag(value) for key, value in flags(True, True, True).items()}),
            mac(**flags(False, False, False)),
        ),
        {**INHERITED, "allow_promiscuous": False, "mac_changes": False, "forged_transmits": False},
    ),
    Sample(
        "security-new-container-without-value-uses-old",
        "guess",
        _security_only(security(allowPromiscuous=flag(True), macChanges=flag(None)), mac()),
        {**INHERITED, "allow_promiscuous": True, "mac_changes": None, "forged_transmits": None},
    ),
    Sample(
        "security-new-container-without-value-and-old-inherited",
        "guess",
        _security_only(
            security(True, **{key: flag(value, True) for key, value in flags(False, True, True).items()}), mac()
        ),
        {**INHERITED, "allow_promiscuous": None, "mac_changes": None, "forged_transmits": None},
    ),
    Sample("security-only-old-container-inherited", "guess", _security_only(security(True), None), INHERITED),
    Sample("security-only-new-container-inherited", "guess", _security_only(None, mac(True)), INHERITED),
]


def switch(**over: Any) -> Any:
    """DVS の config。既定の値の印は、実機でどう返るか分からない（ここでは上書き）。

    None を渡した項目は入れない。``defaultPortConfig`` と ``uplinkPortPolicy`` は型の定義では必須で、
    None を代入できない。vcsim は、既定の DVS では両方とも、``govc`` で足した DVS では
    ``defaultPortConfig`` だけを、入れずに返した。
    """
    fields = {**_switch_fields(), "maxMtu": 1500, **over}
    return VMW.ConfigInfo(**{key: value for key, value in fields.items() if value is not None})


def _switch_fields() -> dict[str, Any]:
    """基底の型にもある項目。正規化で読まない項目も、必須なら入れる（無いと直列化できない）。"""
    return {
        "uuid": "00 11",
        "name": "dvs",
        "productInfo": vim.dvs.ProductSpec(),
        "contact": vim.DistributedVirtualSwitch.ContactInfo(),
        "createTime": datetime(2026, 12, 31, tzinfo=timezone.utc),
        "uplinkPortPolicy": uplink_names("Uplink 1", "Uplink 2"),
        "defaultPortConfig": setting(False),
        "numPorts": 8,
        "configVersion": "1",
    }


def uplink_names(*names: str) -> Any:
    return vim.DistributedVirtualSwitch.NameArrayUplinkPortPolicy(uplinkPortName=list(names))


def _defaults(values: Expected) -> Expected:
    return {f"default_{key}": value for key, value in values.items()}


SWITCH_EXPECTED: Expected = {"mtu": 1500, "uplinks": ["Uplink 1", "Uplink 2"], **_defaults(OVERRIDDEN)}

# DVS の config
SWITCHES = [
    # govc で足した DVS に vcsim が返した形。既定の DVS は、アップリンクの名前も返さなかった。
    Sample(
        "without-defaults",
        "vcsim",
        lambda: switch(maxMtu=9000, defaultPortConfig=None, numPorts=0, configVersion=""),
        "no-value",
        soap=False,
    ),
    Sample("overridden-defaults", "guess", switch, SWITCH_EXPECTED),
    Sample(
        "defaults-marked-inherited-keep-values",
        "guess",
        lambda: switch(defaultPortConfig=setting(True)),
        SWITCH_EXPECTED,
    ),
    Sample(
        "uplink-names-keep-order",
        "guess",
        lambda: switch(uplinkPortPolicy=uplink_names("b", "a")),
        {**SWITCH_EXPECTED, "uplinks": ["b", "a"]},
    ),
    Sample(
        "defaults-without-items-and-uplink-policy",
        "guess",
        lambda: switch(uplinkPortPolicy=None, defaultPortConfig=port_setting()),
        {"mtu": 1500, "uplinks": None, **_defaults(NO_VALUE)},
        soap=False,
    ),
    Sample(
        "default-security-prefers-new-container",
        "guess",
        lambda: switch(
            defaultPortConfig=setting(
                False,
                securityPolicy=security(allowPromiscuous=flag(False), macChanges=flag(False)),
                macManagementPolicy=mac(True, allowPromiscuous=True),
            )
        ),
        {
            **SWITCH_EXPECTED,
            "default_allow_promiscuous": True,
            "default_mac_changes": False,
            "default_forged_transmits": None,
        },
    ),
    Sample(
        "default-vlan-of-unknown-type-even-if-inherited",
        "guess",
        lambda: switch(defaultPortConfig=setting(True, vlan=unknown_vlan(True))),
        "unknown-type",
    ),
    Sample(
        "uplink-policy-of-unknown-type",
        "guess",
        lambda: switch(uplinkPortPolicy=vim.DistributedVirtualSwitch.UplinkPortPolicy()),
        "unknown-type",
    ),
    Sample(
        "defaults-of-base-type",
        "guess",
        lambda: switch(defaultPortConfig=vim.dvs.DistributedVirtualPort.Setting()),
        "unknown-type",
    ),
    Sample(
        "config-of-base-type",
        "guess",
        lambda: vim.DistributedVirtualSwitch.ConfigInfo(**_switch_fields()),
        "unknown-type",
    ),
]

def _teaming_change(policy: str, active: str, standby: str) -> Callable[[], Any]:
    return overriding(
        uplinkTeamingPolicy=teaming(policy=text(policy), uplinkPortOrder=order([active], [standby]))
    )


PORTGROUP_CHANGES = [
    # 受け入れ条件 1（VLAN とチーミングの変更が、前後の値を持つ）
    Change(
        "vlan-id", "guess", overriding(vlan=vlan_id(10)), overriding(vlan=vlan_id(20)), [("vlan", '"10"', '"20"')]
    ),
    Change(
        "vlan-type",
        "guess",
        overriding(vlan=vlan_id(20)),
        overriding(vlan=trunk((1, 5), (10, 10))),
        [("vlan", '"20"', '"trunk 1-5,10"')],
    ),
    Change(
        "teaming",
        "guess",
        _teaming_change("loadbalance_srcid", "Uplink 1", "Uplink 2"),
        _teaming_change("failover_explicit", "Uplink 2", "Uplink 1"),
        [
            ("active_uplinks", '["Uplink 1"]', '["Uplink 2"]'),
            ("standby_uplinks", '["Uplink 2"]', '["Uplink 1"]'),
            ("teaming_policy", '"loadbalance_srcid"', '"failover_explicit"'),
        ],
    ),
    Change(
        "active-uplink-order",
        "guess",
        overriding(uplinkTeamingPolicy=teaming(uplinkPortOrder=order(["Uplink 1", "Uplink 2"], []))),
        overriding(uplinkTeamingPolicy=teaming(uplinkPortOrder=order(["Uplink 2", "Uplink 1"], []))),
        [("active_uplinks", '["Uplink 1","Uplink 2"]', '["Uplink 2","Uplink 1"]')],
    ),
    # 継承・上書き・値なしは、互いに別の値
    Change(
        "inherited-to-override", "guess", inheriting(), inheriting(vlan=vlan_id(20)), [("vlan", '"inherited"', '"20"')]
    ),
    Change(
        "inherited-to-override-with-the-default-value",
        "guess",
        inheriting(),
        inheriting(vlan=vlan_id(10)),
        [("vlan", '"inherited"', '"10"')],
    ),
    Change(
        "override-to-inherited", "guess", inheriting(vlan=vlan_id(20)), inheriting(), [("vlan", '"20"', '"inherited"')]
    ),
    Change(
        "inherited-to-no-value",
        "guess",
        inheriting(),
        inheriting(blocked=flag(None)),
        [("blocked", '"inherited"', "null")],
    ),
    # 差分にしないもの
    Change(
        "trunk-ranges-written-differently",
        "guess",
        overriding(vlan=trunk((1, 5), (10, 10))),
        overriding(vlan=trunk((10, 10), (4, 5), (1, 3))),
        [],
    ),
    Change(
        "unrecorded-teaming-items",
        "guess",
        inheriting(uplinkTeamingPolicy=teaming(True, notifySwitches=flag(True))),
        inheriting(uplinkTeamingPolicy=teaming(True, notifySwitches=flag(False), rollingOrder=flag(True))),
        [],
    ),
    # 継承している DVPG では、DVS の既定に合わせて中の実効値が変わっても差分にしない。
    Change(
        "effective-values-behind-inherited",
        "guess",
        inheriting(),
        inheriting(
            vlan=vlan_id(99, True),
            uplinkTeamingPolicy=teaming(
                True, policy=text("failover_explicit", True), uplinkPortOrder=order(["Uplink 9"], [], True)
            ),
            securityPolicy=security(True, allowPromiscuous=flag(True, True)),
            macManagementPolicy=mac(True, **flags(True, False, False)),
            blocked=flag(True, True),
        ),
        [],
    ),
]

SWITCH_CHANGES = [
    Change("mtu", "guess", switch, lambda: switch(maxMtu=9000), [("mtu", "1500", "9000")]),
    Change(
        "uplink-name",
        "guess",
        switch,
        lambda: switch(uplinkPortPolicy=uplink_names("Uplink 1", "Uplink B")),
        [("uplinks", '["Uplink 1","Uplink 2"]', '["Uplink 1","Uplink B"]')],
    ),
    Change(
        "default-vlan-marked-inherited",
        "guess",
        lambda: switch(defaultPortConfig=setting(True)),
        lambda: switch(defaultPortConfig=setting(True, vlan=vlan_id(99, True))),
        [("default_vlan", '"10"', '"99"')],
    ),
    Change(
        "ports-version-and-hosts",
        "guess",
        switch,
        lambda: switch(
            numPorts=64,
            configVersion="2",
            description="changed",
            host=[vim.dvs.HostMember(uplinkPortKey=["1"], status="up")],
        ),
        [],
    ),
]
