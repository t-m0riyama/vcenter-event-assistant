"""状態のアラートの判定（該当・非該当・不明）と、要注意のホストの理由（Issue #576 の PR C1a）。"""

import itertools

import pytest

from vcenter_event_assistant.services.entity_state_views import host_attention_reasons

MISSING = object()


def _reasons_before_c1a(values):
    """判定を 3 つの値に分ける前（PR C1a の前）の ``host_attention_reasons`` の写し。書き換えない。"""

    def field(value, name, kind):
        raw = value.get(name) if isinstance(value, dict) else None
        return raw if isinstance(raw, kind) and (kind is bool or not isinstance(raw, bool)) else None

    reasons = []
    if field(values.get("host.time"), "exceeds", bool) is True:
        reasons.append("time_skew")
    ntp = values.get("host.ntp")
    ptp = field(ntp, "protocol", str) == "ptp" or field(ntp, "ptp_running", bool) is True
    servers = field(ntp, "servers", list)
    servers = None if servers is None else [item for item in servers if isinstance(item, str)]
    count = field(ntp, "server_count", int)
    if ntp is not None and not ptp and (servers is not None or count is not None):
        if not servers and not count:
            reasons.append("ntp_no_servers")
        elif field(ntp, "running", bool) is False:
            reasons.append("ntp_not_running")
    return reasons


def _value(**fields):
    return {name: value for name, value in fields.items() if value is not MISSING}


TIME_VALUES = [MISSING, None, {}, *(_value(exceeds=value) for value in (None, True, False, "true", 1))]
NTP_VALUES = [
    MISSING,
    None,
    {},
    *(
        _value(protocol=protocol, servers=servers, server_count=count, running=running, ptp_running=ptp)
        for protocol, servers, count, running, ptp in itertools.product(
            (MISSING, None, "ntp", "ptp"),
            (MISSING, None, [], ["ntp1"], [None], "ntp1"),
            (MISSING, None, 0, 1, True),
            (MISSING, None, True, False, "false"),
            (MISSING, None, True, False),
        )
    ),
]


@pytest.mark.parametrize("time_value", TIME_VALUES, ids=repr)
def test_host_attention_reasons_do_not_change(time_value):
    """値の形の総当たりで、要注意の理由（中身と並び）が PR C1a の前と同じ。"""
    for ntp_value in NTP_VALUES:
        values = _value(**{"host.time": time_value, "host.ntp": ntp_value})
        assert host_attention_reasons(values) == _reasons_before_c1a(values), values
