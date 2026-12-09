"""計画書の判定例と、対象ごとの集約を確かめる。"""

import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import ceil
from uuid import UUID

import pytest

from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS, PatternStep
from vcenter_event_assistant.services.event_patterns.detection import PatternEvent, detect_pattern
from vcenter_event_assistant.device_ids import extract_storage_device_id, storage_device_id

T0 = datetime(2026, 3, 22, tzinfo=timezone.utc)
VC = UUID(int=1)
PATTERNS = {p.id: p for p in BUILTIN_PATTERNS}
REPEAT = replace(PATTERNS["host-conn-flapping"], steps=(PatternStep(frozenset({"A"})),))
SEQUENCE = replace(
    PATTERNS["host-reconnect-failed"],
    steps=(PatternStep(frozenset({"A"})), PatternStep(frozenset({"B"}))),
)


def _event(event_id, minute, kind="A", moid="host-1", name=None, **kwargs):
    return PatternEvent(event_id, VC, T0 + timedelta(minutes=minute), kind, moid, name, "HostSystem", **kwargs)


@pytest.mark.parametrize(("gap", "expected"), [(0.5, [(1, 2)]), (300, [(1, 2)]), (301, [(1,), (2,)])])
def test_pdl_collapses_same_device_from_first_occurrence(gap, expected):
    first = _event(1, 0, "esx.problem.scsi.device.state.permanentloss", message="Device naa.A012 has been removed or is permanently inaccessible")
    second = _event(2, gap / 60, "esx.problem.psastor.device.state.permanentloss", message="Device naa.a012 has been removed or is permanently inaccessible")
    detections = detect_pattern(PATTERNS["pdl"], [second, first])
    assert [d.event_ids for d in detections] == expected
    assert detections[0].device_id == "naa.A012"


def test_builtin_event_pattern_definitions():
    assert len(PATTERNS) == len(BUILTIN_PATTERNS) == 8
    for pattern in BUILTIN_PATTERNS:
        assert re.fullmatch(r"[a-z0-9-]{1,32}", pattern.id)
        assert 1 <= pattern.within_minutes <= 1440
        assert pattern.description and pattern.title
        assert all(step.event_types and all(step.event_types) for step in pattern.steps)
        if pattern.kind == "repeat":
            assert len(pattern.steps) == 1
            assert pattern.min_count is not None and pattern.min_count >= 2
            assert pattern.collapse_seconds >= 0
        elif pattern.kind == "sequence":
            assert len(pattern.steps) >= 2
            assert pattern.min_count is None and pattern.collapse_seconds == 0
        else:
            assert pattern.kind == "occurrence"
            assert len(pattern.steps) == 1 and pattern.min_count is None
            assert pattern.collapse_seconds >= 1
            assert pattern.within_minutes == ceil(pattern.collapse_seconds / 60)
        assert pattern.subject == ("device" if pattern.id == "pdl" else None)
        # まとめる層（Issue #573）。すでにクラスタ単位の ha-failover だけはまとめない。
        assert (pattern.group_by is None) == (pattern.id == "ha-failover")
        if pattern.id == "ha-failover":
            assert pattern.target.roles == {"computeResource"}
            assert pattern.target.entity_types == {"ClusterComputeResource"}
        else:
            assert pattern.target.roles == {"host", "object", "managedObject"}
            assert pattern.target.entity_types == {"HostSystem"}


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Device t10.ATA___X has been removed or is permanently inaccessible", "t10.ATA___X"),
        ("Device mpx.vmhba1:C0:T0:L0 has been removed or is permanently inaccessible", "mpx.vmhba1:C0:T0:L0"),
        ("Device naa.A(X) has been removed or is permanently inaccessible. naa.B", None),
        ("Device t10.ATA___X(Y) has been removed or is permanently inaccessible. naa.B", None),
        ("Device t10.ATA WITH SPACE has been removed or is permanently inaccessible", None),
        ("Device naa.123 disk A has been removed or is permanently inaccessible", None),
        ("Device t10.ATA WITH SPACE has been removed or is permanently inaccessible. Affected datastores: naa.other", None),
        ("(vim.event.EventEx) {fullFormattedMessage = 'Disk naa.a'}", "naa.a"),
        ("Disk eui.001", "eui.001"),
        ("Disk naa.a, NAA.A", "naa.a"),
        ("Disk naa.a, eui.1", None),
        ("Disk ds-naa.a", None),
        ("Disk naa.a.", "naa.a"),
        ("Disk naa.a. Next", "naa.a"),
        ("Disk naa.a, affected datastores", "naa.a"),
        ("Disk naa.", None),
        ("Disk naa." + "a" * 124, "naa." + "a" * 124),
        ("Disk naa." + "a" * 125, None),
        ("Disk naa.a(abc)", None),
        ("Disk naa.a/abc", None),
        ("Disk naa.a+abc", None),
        ("Disk naa.a/naa.b", None),
        ("Disk naa.a(naa.b)", None),
        ("Disk naa.a+naa.b", None),
        ("Disk t10.ATA___X/naa.b", None),
        ("Disk t10.ATA___X", None),
        ("Disk /vmfs/devices/disks/naa.b", "naa.b"),
        ("Disk (naa.a)", "naa.a"),
        ("Disk naa.a/abc, eui.01", "eui.01"),
        ("失ったデバイス naa.a。", "naa.a"),
        ("失ったデバイス（naa.a）", "naa.a"),
    ],
)
def test_device_id_extraction(message, expected):
    assert extract_storage_device_id(message) == expected


_PDL_SCSI = "esx.problem.scsi.device.state.permanentloss"
_PDL_PSASTOR = "esx.problem.psastor.device.state.permanentloss"


@pytest.mark.parametrize(
    ("event_type", "arguments", "message", "expected"),
    [
        # 本文から ID が取れればそれを使う。引数と食い違っても本文を採る（既存の検知の結果を変えない）。
        (_PDL_SCSI, {"1": "naa.arg", "2": "ds1"}, "Device naa.body has been removed or is permanently inaccessible", "naa.body"),
        (_PDL_SCSI, {"1": "naa.body"}, "Device naa.body has been removed or is permanently inaccessible", "naa.body"),
        # 本文から取れないときだけ、デバイス ID の形の引数を使う（接頭辞は大文字小文字を問わない）。
        (_PDL_PSASTOR, {"1": "t10.ATA_____disk"}, "書式の変わった本文", "t10.ATA_____disk"),
        (_PDL_SCSI, {"1": "NAA.600"}, "Gerät entfernt", "NAA.600"),
        (_PDL_SCSI, {"1": "eui.1"}, "", "eui.1"),
        (_PDL_SCSI, {"1": "mpx.vmhba1:C0:T0:L0"}, None, "mpx.vmhba1:C0:T0:L0"),
        (_PDL_SCSI, {"1": "vml.0200"}, "Gerät entfernt", "vml.0200"),
        # デバイス ID の形でない値（ホスト名・利用者名など）は使わない。
        (_PDL_SCSI, {"1": "esxi-01.example.com"}, "Gerät entfernt", None),
        (_PDL_SCSI, {"1": "root"}, "Gerät entfernt", None),
        (_PDL_SCSI, {"1": "naa."}, "Gerät entfernt", None),
        # 引数が無い・規則に合わない・文字列でないときは本文から取り出す。
        (_PDL_SCSI, None, "Device naa.body has been removed or is permanently inaccessible", "naa.body"),
        (_PDL_SCSI, {}, "Device naa.body has been removed or is permanently inaccessible", "naa.body"),
        (_PDL_SCSI, {"1": "naa.a b"}, "Gerät entfernt", None),
        (_PDL_SCSI, {"1": 5}, "disk eui.body", "eui.body"),
        (_PDL_SCSI, {"device": "naa.other"}, "", None),
        # 根拠の無い種別では、キー 1 を見ない（APD の {1} はファイルシステムのこともある）。
        ("esx.problem.storage.apd.start", {"1": "naa.arg"}, "Device or filesystem naa.body", "naa.body"),
        (None, {"1": "naa.arg"}, "", None),
    ],
)
def test_storage_device_id_falls_back_to_the_argument(event_type, arguments, message, expected):
    assert storage_device_id(message, event_type=event_type, arguments=arguments) == expected


def test_pdl_groups_by_the_argument_device_when_the_body_has_none():
    """本文から ID を取り出せないイベントは、引数のデバイスでまとめる。本文に ID があれば本文を採る。"""
    first = _event(1, 0, _PDL_SCSI, message="Gerät entfernt", arguments={"1": "naa.A1"})
    second = _event(2, 1, _PDL_PSASTOR, message="Gerät entfernt", arguments={"1": "naa.a1"})
    other = _event(3, 1, _PDL_SCSI, message="Device naa.b2 has been removed or is permanently inaccessible",
                   arguments={"1": "naa.a1"})
    unknown = _event(4, 1, _PDL_SCSI, message="Gerät entfernt")
    detections = detect_pattern(PATTERNS["pdl"], [first, second, other, unknown])
    assert [(d.device_id, d.event_ids) for d in detections] == [
        ("naa.A1", (1, 2)), ("naa.b2", (3,)), (None, (4,)),
    ]


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        ((0, 20, 40), [(1, 2, 3)]),
        ((0, 20, 40, 70, 90), [(1, 2, 3, 4, 5)]),
        ((0, 20, 61), []),
        ((0, 30, 60), [(1, 2, 3)]),
        ((0, 1, 2, 75, 76, 77), [(1, 2, 3), (4, 5, 6)]),
    ],
)
def test_repeat_windows(minutes, expected):
    events = [_event(i, m) for i, m in enumerate(minutes, 1)]
    assert [d.event_ids for d in detect_pattern(REPEAT, events)] == expected


@pytest.mark.parametrize(
    ("collapse", "seconds", "expected"),
    [
        (0, (0, 0, 0), [(1, 2, 3)]),
        (1, (0, 0, 1), []),
        (1, (0, 1, 1.5, 2, 3), [(1, 2, 3, 4, 5)]),
        (120, (0, 0, 120, 121), [(1, 2, 3, 4)]),
        (60, (0, 0, 60, 61, 122), [(1, 2, 3, 4, 5)]),
    ],
)
def test_repeat_collapse_boundary(collapse, seconds, expected):
    pattern = replace(REPEAT, collapse_seconds=collapse, min_count=2 if collapse == 120 else 3)
    events = [_event(i, s / 60) for i, s in enumerate(seconds, 1)]
    assert [d.event_ids for d in detect_pattern(pattern, events)] == expected


@pytest.mark.parametrize(
    ("specs", "expected"),
    [
        (((1, 0, "A"), (2, 25, "A"), (3, 40, "B")), [(2, 3)]),
        (((1, 0, "A"), (2, 30, "B")), [(1, 2)]),
        (((1, 0, "B"), (2, 10, "A")), []),
        (((2, 0, "A"), (1, 0, "B")), []),
        (((2, 0, "B"), (1, 0, "A")), [(1, 2)]),
        (((1, 0, "A"), (2, 5, "B"), (3, 40, "A"), (4, 45, "B")), [(1, 2), (3, 4)]),
        (((1, 0, "A"), (2, 10, "B"), (3, 14, "A"), (4, 30, "B"), (5, 31, "B")), [(1, 2, 4)]),
    ],
)
def test_sequence_order_and_last_step(specs, expected):
    assert [d.event_ids for d in detect_pattern(SEQUENCE, [_event(*s) for s in specs])] == expected


def test_sequence_with_three_steps_uses_earliest_middle_event():
    pattern = replace(SEQUENCE, steps=(*SEQUENCE.steps, PatternStep(frozenset({"C"}))))
    events = [_event(i, i, kind) for i, kind in enumerate("ABBCACABC", 1)]
    assert [d.event_ids for d in detect_pattern(pattern, events)] == [(1, 2, 4, 6, 9)]


def test_same_event_counts_once_per_target():
    events = [_event(i, i, moid=moid) for i in (1, 2, 3) for moid in ("host-1", "host-1", "host-2")]
    detections = detect_pattern(REPEAT, events)
    assert [(d.entity_moid, d.event_ids) for d in detections] == [
        ("host-1", (1, 2, 3)),
        ("host-2", (1, 2, 3)),
    ]
    assert detections == detect_pattern(REPEAT, events)


_APD_START = "esx.problem.storage.apd.start"
_APD_TIMEOUT = "esx.problem.storage.apd.timeout"
_FS_UUID = "5f3a1c2e-8b7d4e6f-1a2b-001122334455"


@pytest.mark.parametrize(
    ("start", "timeout", "expected"),
    [
        # 本文に naa. の ID が 1 つ。表示は最初に出た表記、まとめは小文字で比べる。
        ("Device naa.600A0001 has entered the All Paths Down state.", "Device naa.600a0001 has entered the All Paths Down Timeout state.", "naa.600A0001"),
        # 本文に naa. の ID が 2 つ。どちらとも決めない。
        ("Paths to naa.600a0001 and naa.600a0002 are down.", "Paths to naa.600a0001 and naa.600a0002 timed out.", None),
        # 本文に ID が無い。
        ("All paths are down.", "All paths are down. Timeout.", None),
        # mpx. だけ。ホストをまたいで同じ名前になりうるので使わない（共有の ID だけを持つ）。
        ("Device mpx.vmhba32:C0:T0:L0 has entered the All Paths Down state.", "All paths are down. Timeout.", None),
        # ファイルシステムの UUID だけ。デバイス ID の形でないので取り出さない。
        (f"Device or filesystem with identifier {_FS_UUID} has entered the All Paths Down state.", f"Device or filesystem with identifier {_FS_UUID} has entered the All Paths Down Timeout state.", None),
        # 片方の本文に ID が 2 つ。もう片方に 1 つあっても、誤ってまとめないよう使わない（クラスタに落とす）。
        ("Paths to naa.600a0001 and naa.600a0002 are down.", "Device naa.600a0001 has entered the All Paths Down Timeout state.", None),
        # 開始とタイムアウトで別の ID。
        ("Device naa.600a0001 has entered the All Paths Down state.", "Device naa.600a0002 has entered the All Paths Down Timeout state.", None),
        # ID が取れるのは片方だけ。もう片方はデバイスも UUID も名指ししないので、取れた ID を使う。
        ("Device eui.0011 has entered the All Paths Down state.", "All paths are down. Timeout.", "eui.0011"),
        # 別のデバイス（t10.・vml.・mpx.）やファイルシステムの UUID を名指しする本文があれば、決められない側に倒す。
        ("Device t10.ATA_____DISK1 has entered the All Paths Down state.", "Device naa.a1 has entered the All Paths Down Timeout state.", None),
        ("Device vml.0200000000 has entered the All Paths Down state.", "Device naa.a1 has entered the All Paths Down Timeout state.", None),
        ("Device mpx.vmhba32:C0:T0:L0 has entered the All Paths Down state.", "Device naa.a1 has entered the All Paths Down Timeout state.", None),
        (f"Device or filesystem with identifier {_FS_UUID} has entered the All Paths Down state.", "Device naa.a1 has entered the All Paths Down Timeout state.", None),
        # デバイスも UUID も名指ししない本文と naa.a1 の本文なら、naa.a1 を使う。
        ("All paths are down.", "Device naa.a1 has entered the All Paths Down Timeout state.", "naa.a1"),
    ],
)
def test_apd_detection_keeps_the_device_id_only_for_grouping(start, timeout, expected):
    """APD の検知の単位はホストのまま。本文のデバイス ID はまとめるときだけ使う（Issue #573 の PR C）。"""
    events = [_event(1, 0, _APD_START, message=start), _event(2, 5, _APD_TIMEOUT, message=timeout)]
    [detection] = detect_pattern(PATTERNS["apd-timeout"], events)
    assert detection.event_ids == (1, 2)
    assert detection.device_id is None
    assert detection.group_device_id == expected


def test_apd_repeated_on_two_devices_stays_one_detection_without_a_device():
    events = [
        _event(1, 0, _APD_START, message="Device naa.a1 has entered the All Paths Down state."),
        _event(2, 10, _APD_START, message="Device naa.b2 has entered the All Paths Down state."),
    ]
    [detection] = detect_pattern(PATTERNS["apd-repeated"], events)
    assert (detection.event_ids, detection.group_device_id) == ((1, 2), None)


def test_other_patterns_do_not_read_a_device_for_grouping():
    events = [_event(i, i, message="Device naa.a1 lost") for i in (1, 2, 3)]
    assert [d.group_device_id for d in detect_pattern(REPEAT, events)] == [None]
    pdl = [_event(1, 0, "esx.problem.scsi.device.state.permanentloss", message="Device naa.A1 has been removed or is permanently inaccessible")]
    [detection] = detect_pattern(PATTERNS["pdl"], pdl)
    assert (detection.device_id, detection.group_device_id) == ("naa.A1", None)



@pytest.mark.parametrize("other", [
    "Device t10.ATA_____DISK1 has entered the All Paths Down state.",
    "Device vml.0200000000 has entered the All Paths Down state.",
])
def test_apd_repeated_with_a_body_naming_another_device_has_no_group_device(other):
    events = [
        _event(1, 0, _APD_START, message=other),
        _event(2, 10, _APD_START, message="Device naa.a1 has entered the All Paths Down state."),
    ]
    [detection] = detect_pattern(PATTERNS["apd-repeated"], events)
    assert detection.group_device_id is None



# 1 つの本文の中の名指し（Issue #573 の PR C、PR #630 の Codex の指摘）。本文の中のデバイスの名指しが
# ちょうど 1 つで、それが共有の ID のときだけ使う。同じ ID が 2 回出るのは 1 つと数える。LUN のパスの名前は
# デバイス ID ではないので数えない。
_ONE_BODY_CASES = [
    ("Paths to naa.600a0001 and t10.ATA_____DISK1 are down.", None),
    ("Paths to naa.600a0001 and vml.0200000000 are down.", None),
    ("Paths to naa.600a0001 and mpx.vmhba32:C0:T0:L0 are down.", None),
    ("Paths to naa.600a0001 and naa.600a0002 are down.", None),
    (f"Device naa.600a0001 or filesystem with identifier {_FS_UUID} has entered the All Paths Down state.", None),
    ("Device naa.600a0001 (naa.600A0001) has entered the All Paths Down state.", "naa.600a0001"),
    ("Device naa.600a0001 on path vmhba1:C0:T0:L0 has entered the All Paths Down state.", "naa.600a0001"),
    # 定型の文言「Device or filesystem with identifier [...]」でも、角括弧の中が共有の ID なら使う
    # （tests/test_probe_event_types.py の実際の書式。PR #630 の Codex の 2 つ目の指摘）。
    ("Device or filesystem with identifier [naa.600a0001] has entered the All Paths Down state.", "naa.600a0001"),
    (f"Device or filesystem with identifier [{_FS_UUID}] has entered the All Paths Down state.", None),
    ("Device or filesystem with identifier [t10.ATA_____DISK1] has entered the All Paths Down state.", None),
]


@pytest.mark.parametrize(("message", "expected"), _ONE_BODY_CASES)
def test_apd_timeout_counts_every_device_named_in_one_body(message, expected):
    events = [_event(1, 0, _APD_START, message=message), _event(2, 5, _APD_TIMEOUT, message="All paths are down. Timeout.")]
    [detection] = detect_pattern(PATTERNS["apd-timeout"], events)
    assert detection.group_device_id == expected


@pytest.mark.parametrize(("message", "expected"), _ONE_BODY_CASES)
def test_apd_repeated_counts_every_device_named_in_one_body(message, expected):
    events = [_event(1, 0, _APD_START, message=message), _event(2, 10, _APD_START, message=message)]
    [detection] = detect_pattern(PATTERNS["apd-repeated"], events)
    assert detection.group_device_id == expected
