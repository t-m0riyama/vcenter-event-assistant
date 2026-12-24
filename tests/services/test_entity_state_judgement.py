"""状態のアラートの判定（該当・非該当・不明）と、要注意のホストの理由（Issue #576 の PR C1a）。"""

import itertools
from datetime import datetime, timedelta, timezone

import pytest

from vcenter_event_assistant.services.entity_state_judgement import (
    ExpiryJudgement,
    StateJudgement,
    judge_expiry,
    judge_mount_inaccessible,
    judge_mount_row,
    judge_ntp_no_servers,
    judge_ntp_not_running,
    judge_time_skew,
)
from vcenter_event_assistant.services.entity_state_views import host_attention_reasons

MET = StateJudgement.MET
NOT_MET = StateJudgement.NOT_MET
UNKNOWN = StateJudgement.UNKNOWN

class _Missing:
    """キーが無いことの目印。テストの名前に使うので、表記を固定する（既定の表記はメモリ上の番地を含み、
    並列のプロセスごとに名前が食い違って、テストを集める段階で止まる）。"""

    def __repr__(self) -> str:
        return "MISSING"


MISSING = _Missing()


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


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"exceeds": True}, MET),
        ({"exceeds": False}, NOT_MET),
        ({"exceeds": None}, UNKNOWN),
        ({}, UNKNOWN),
        (None, UNKNOWN),  # 行が無い
        # 真偽値でない値は、読めなかったのと同じに扱う。
        ({"exceeds": "true"}, UNKNOWN),
        ({"exceeds": 0}, UNKNOWN),
        # 差の符号も秒数も見ない。記録したときのしきい値で決めた exceeds だけで決める。
        ({"exceeds": True, "skew_seconds": -45.5, "threshold_seconds": 30}, MET),
        ({"exceeds": True, "skew_seconds": 45.5, "threshold_seconds": 30}, MET),
        ({"exceeds": False, "skew_seconds": -29.0, "threshold_seconds": 30}, NOT_MET),
        ({"exceeds": False, "skew_seconds": 45.5, "threshold_seconds": 60}, NOT_MET),
        ({"exceeds": None, "skew_seconds": 45.5, "threshold_seconds": 30}, UNKNOWN),
    ],
)
def test_time_skew(value, expected):
    assert judge_time_skew(value) is expected


def _ntp(servers, count, running, *, protocol="ntp", ptp_running=None):
    return {"protocol": protocol, "servers": servers, "server_count": count, "running": running,
            "policy": "on", "ptp_running": ptp_running}


@pytest.mark.parametrize(
    ("value", "no_servers", "not_running"),
    [
        (None, UNKNOWN, UNKNOWN),  # 行が無い
        ({}, UNKNOWN, UNKNOWN),
        # サーバーがある。
        (_ntp(["ntp1"], 1, True), NOT_MET, NOT_MET),
        (_ntp(["ntp1"], 1, False), NOT_MET, MET),
        (_ntp(["ntp1"], 1, None), NOT_MET, UNKNOWN),
        # 一覧と件数の片方だけでも、有無は決まる（長い値の要約では、一覧が null で件数が残る）。
        (_ntp(None, 16, False), NOT_MET, MET),
        (_ntp(["ntp1"], None, False), NOT_MET, MET),
        (_ntp(None, 0, False), MET, NOT_MET),
        (_ntp([], None, False), MET, NOT_MET),
        # サーバーが無ければ、「サーバーがあるのに動いていない」は、動作が分からなくても当たらない。
        (_ntp([], 0, True), MET, NOT_MET),
        (_ntp([], 0, False), MET, NOT_MET),
        (_ntp([], 0, None), MET, NOT_MET),
        # サーバーが分からない。動いていることが分かっていれば「動いていない」は当たらない。
        (_ntp(None, None, True), UNKNOWN, NOT_MET),
        (_ntp(None, None, False), UNKNOWN, UNKNOWN),
        (_ntp(None, None, None), UNKNOWN, UNKNOWN),
        # PTP で合わせているホストは、ほかの値が悪くても読めなくても、どちらも当たらない。
        (_ntp([], 0, False, protocol="ptp"), NOT_MET, NOT_MET),
        (_ntp(None, None, None, protocol="ptp"), NOT_MET, NOT_MET),
        (_ntp(["ntp1"], 1, False, protocol=None, ptp_running=True), NOT_MET, NOT_MET),
        (_ntp(None, None, None, protocol=None, ptp_running=True), NOT_MET, NOT_MET),
        # PTP か分からないときは、一覧と同じく PTP ではないとみなす。
        (_ntp([], 0, True, protocol=None), MET, NOT_MET),
        (_ntp(["ntp1"], 1, False, protocol=None), NOT_MET, MET),
        (_ntp(["ntp1"], 1, False, ptp_running=False), NOT_MET, MET),
    ],
)
def test_ntp(value, no_servers, not_running):
    assert judge_ntp_no_servers(value) is no_servers
    assert judge_ntp_not_running(value) is not_running


@pytest.mark.parametrize(
    ("mounted", "accessible", "expected"),
    [
        (True, False, MET),
        (True, True, NOT_MET),
        (False, True, NOT_MET),
        (False, False, NOT_MET),
        # 片方が読めていなくても、マウントしていないか届くと分かれば、当たらないと決まる。
        (False, None, NOT_MET),
        (None, True, NOT_MET),
        (False, MISSING, NOT_MET),
        (MISSING, True, NOT_MET),
        # もう片方しだいで当たりうる。
        (True, None, UNKNOWN),
        (None, False, UNKNOWN),
        (None, None, UNKNOWN),
        (True, MISSING, UNKNOWN),
        (MISSING, False, UNKNOWN),
        # 真偽値でない値は、読めなかったのと同じに扱う。
        (True, 0, UNKNOWN),
        ("true", False, UNKNOWN),
    ],
)
def test_mount_row(mounted, accessible, expected):
    assert judge_mount_row(_value(mounted=mounted, accessible=accessible)) is expected


def test_mount_row_without_a_value():
    assert judge_mount_row(None) is UNKNOWN


@pytest.mark.parametrize(
    ("recording", "vcenter_rows", "inaccessible", "unknown", "expected"),
    [
        ("ok", 9, 1, 0, MET),
        ("ok", 9, 1, 3, MET),  # 読めない行があっても、届かない行が 1 つあれば該当
        ("ok", 1, 1, 0, MET),
        # ホストの行が全部読めて届く。ホストの行が 0 件でも、vCenter のほかの行があれば同じ。
        ("ok", 9, 0, 0, NOT_MET),
        ("ok", 1, 0, 0, NOT_MET),
        ("ok", 9, 0, 1, UNKNOWN),
        # vCenter 全体で 0 件なら、応答の欠けで行が消えたのかもしれない。
        ("ok", 0, 0, 0, UNKNOWN),
        # ジョブがまだ成功していなければ、「届かないマウントは無い」とは言えない。
        ("not_recorded", 9, 0, 0, UNKNOWN),
        ("not_recorded", 9, 0, 1, UNKNOWN),
        ("not_recorded", 9, 1, 0, MET),  # 要注意のホストの一覧も、この行を理由に出す
        # ジョブを止めているときの行は、止まった古い値。
        ("disabled", 9, 0, 0, UNKNOWN),
        ("disabled", 9, 0, 1, UNKNOWN),
        ("disabled", 9, 1, 0, UNKNOWN),
        # 想定外の状態は、黙って非該当（回復の側）にしない。
        ("stale", 9, 0, 0, UNKNOWN),
        ("stale", 9, 1, 0, UNKNOWN),
        ("", 9, 0, 0, UNKNOWN),
    ],
)
def test_mount_inaccessible(recording, vcenter_rows, inaccessible, unknown, expected):
    judgement = judge_mount_inaccessible(
        recording, vcenter_rows=vcenter_rows, inaccessible=inaccessible, unknown=unknown
    )
    assert judgement is expected


def test_a_judgement_cannot_be_used_as_a_truth_value():
    """「不明」と「非該当」も if で真になる取り違えを、黙って通さない。"""
    for judgement in StateJudgement:
        with pytest.raises(TypeError):
            bool(judgement)


# --- 期限（PR C2） ---

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
TIMES = [
    MISSING, None, 5, "", "2026-13-01", "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00", "2020-01-01T00:00:00Z",
    "2026-12-23T23:59:59Z", "2026-12-24T00:00:00Z", "2026-12-24T09:00:00+09:00", "2027-01-23T00:00:00Z", "2027-01-23T00:00:01Z",
    "2027-01-01", "9999-12-31T23:59:59Z",
]


def _stage_before_c2(condition, value):
    """判定を共通にする前（PR C2 の前）の、期限の一覧に出す段。書き換えない（範囲外の時刻で例外になる点だけを除く）。"""
    def text(name):
        raw = value.get(name) if isinstance(value, dict) else None
        return raw if isinstance(raw, str) else None

    if condition == "license" and text("expiration") != "date":
        return None
    raw = text("expires_at" if condition == "license" else "not_after")
    try:
        at = None if raw is None else datetime.fromisoformat(raw)
        at = at and (at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc))
    except (ValueError, OverflowError):
        at = None
    if at is None:
        status = text("status") if condition == "host_certificate" else None
        return status if status in ("expired", "expiring") else None
    left = at - NOW
    return "expired" if left < timedelta(0) else "expiring" if left <= timedelta(days=30) else None


@pytest.mark.parametrize("condition", ["host_certificate", "vcenter_certificate", "license"])
def test_expiry_is_met_exactly_when_the_list_showed_it(condition: str) -> None:
    values = [None, {}, *(
        _value(**{"expires_at" if condition == "license" else "not_after": at, name: extra})
        for at, (name, extra) in itertools.product(TIMES, [
            *(("status", status) for status in (MISSING, None, "good", "unknown", "expiring", "expiringShortly", "expired", 1)),
            *(("expiration", kind) for kind in ("date", "none", "unreadable", 1)),
        ])
    )]
    stages = set()
    for value in values:
        found = judge_expiry(condition, value, NOW, 30)
        assert found.stage == _stage_before_c2(condition, value), value
        assert (found.judgement is MET) == (found.stage is not None), value
        stages.add(found.stage)
    assert stages == {None, "expiring", "expired"}


@pytest.mark.parametrize(("condition", "value", "judgement"), [
    ("host_certificate", {"not_after": None, "status": "good"}, UNKNOWN),
    ("host_certificate", {"not_after": "2030-01-01T00:00:00Z", "status": "expiring"}, NOT_MET),
    ("host_certificate", {"not_after": None, "status": "expired"}, MET),
    ("vcenter_certificate", {"not_after": None, "status": "expired"}, UNKNOWN),
    ("license", {"expiration": "none", "expires_at": None, "license_name": "x"}, NOT_MET),
    ("license", {"expiration": "none", "expires_at": None, "edition_key": "x"}, NOT_MET),
    # 収集は、中身（assignedLicense）の返らなかった割り当ても none と記録する
    ("license", {"expiration": "none", "expires_at": None, "license_name": None, "edition_key": None}, UNKNOWN),
    ("license", {"expiration": "none", "truncated": True, "license_name": "", "edition_key": None}, UNKNOWN),
    ("license", {"expiration": "unreadable", "expires_at": None}, UNKNOWN),
    ("license", {"expiration": "date", "expires_at": "x"}, UNKNOWN),
    ("license", {"truncated": True, "bytes": 5000}, UNKNOWN),
    ("license", None, UNKNOWN),
])
def test_unreadable_expiry_is_not_taken_as_far(condition: str, value, judgement) -> None:
    assert judge_expiry(condition, value, NOW, 30).judgement is judgement


def test_unknown_expiry_has_no_days() -> None:
    assert judge_expiry("license", None, NOW, 30) == ExpiryJudgement(UNKNOWN)
