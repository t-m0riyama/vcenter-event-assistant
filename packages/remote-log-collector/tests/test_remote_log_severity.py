"""vobd と fdm の重大度と 1 件の区切り。行の見本は fixtures/esxi_log_lines.json だけに書く。"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import vea_remote_log_collector as module
from vea_remote_log_collector import RemoteLogCollector
from vea_remote_log_collector import parser, severity
from vea_remote_log_collector.config import PRESETS
from vea_remote_log_collector.parser import records
from vea_remote_log_collector.transport import RemoteFile

SAMPLES = json.loads((Path(__file__).parent / "fixtures" / "esxi_log_lines.json").read_text(encoding="utf-8"))
OLD_KINDS = ("vmkernel", "hostd", "vpxa", "vpxd")
NEW_KINDS = ("vobd", "fdm")
NOW = datetime(2026, 12, 1, 2, tzinfo=timezone.utc)
SOURCE = SimpleNamespace(id="esxi-1", host="esxi.local", product="esxi")

# 区切りと位置のテストに使う、中身に依らない短い行。
A = b"2026-12-01T01:00:00Z Er(163) a\n"
A2 = b"2026-12-01T01:00:01Z Er(163)+ a2\n"
A3 = b"2026-12-01T01:00:02Z Er(163)+ a3\n"
B = b"2026-12-01T01:01:00Z In(166) b\n"
B2 = b"2026-12-01T01:01:01Z In(166)+ b2\n"
C = b"2026-12-01T01:02:00Z In(166) c\n"
C2 = b"2026-12-01T01:02:01Z In(166)+ c2\n"
# 接続先 11 台で 5 種を集めるときの、1 種あたりの読み取りと送信の枠。
STREAMS = 11 * 5


def by_id(sample):
    return sample["id"]


def sample_raw(sample_id):
    return next(s["raw"] for s in SAMPLES if s["id"] == sample_id).encode()


def parse(data, kind, *, eof=True):
    return list(records(data, 0, eof=eof, kind=kind))


def texts(rows):
    return [row[2] for row in rows]


def text(*lines):
    return b"".join(lines).decode().rstrip("\n")


# --- 重大度 ---------------------------------------------------------------------------------------


def test_samples_are_described_and_not_claimed_as_real_without_a_version():
    assert len({s["id"] for s in SAMPLES}) == len(SAMPLES)
    assert {s["kind"] for s in SAMPLES} == set(NEW_KINDS)
    for sample in SAMPLES:
        assert sample["origin"] in {"real", "public", "guess"}, sample["id"]
        assert sample["origin"] != "real" or sample["esxi"], sample["id"]


@pytest.mark.parametrize("sample", SAMPLES, ids=by_id)
def test_sample_becomes_one_record_with_time_and_severity(sample):
    raw = sample["raw"].encode() + b"\n"
    assert parse(raw, sample["kind"]) == [
        (0, len(raw), sample["raw"], datetime.fromisoformat(sample["occurred_at"]), sample["severity"])
    ]


@pytest.mark.parametrize("kind", [None, *OLD_KINDS])
def test_existing_kinds_ignore_marks_and_keep_continuations_apart(kind):
    word = sample_raw("vobd-error-word-in-observation-id") + b"\n"
    rows = parse(A + A2 + word, kind)
    assert [(row[2], row[4]) for row in rows] == [
        (text(A), None),
        (text(A2), None),
        (text(word), "error"),
    ]


@pytest.mark.parametrize("sample", SAMPLES, ids=by_id)
def test_cut_or_undecodable_lines_do_not_raise(sample):
    raw = sample["raw"].split("\n")[0].encode()
    for length in range(1, len(raw)):
        assert len(parse(raw[:length], sample["kind"])) == 1
        broken = raw[:length] + b"\xff\xfe" + raw[length:] + b"\n"
        assert len(parse(broken, sample["kind"])) == 1


def test_undecodable_message_keeps_the_severity():
    raw = sample_raw("vobd-problem-marked-info") + b" \xff\xfe\n"
    (row,) = parse(raw, "vobd")
    assert row[2].endswith("\ufffd\ufffd")
    assert row[4] == "error"


def test_mark_is_read_only_after_a_timestamp():
    assert parse(b" Er(163) x\n", "fdm")[0][3:] == (None, None)
    assert parse(b" Er(163) x\n", "vobd")[0][3:] == (None, "info")


def test_vob_id_search_is_linear_in_the_line_length():
    """閉じ括弧の無い ID が繰り返す行で、試す範囲の合計が行の長さを超えない。"""
    body, closed, _ = severity._VOB_ID.pattern.rpartition(r")\]")
    assert closed
    attempt = re.compile(body + ")")
    for unit in ("[esx.a", "[vob.a", "["):
        for count in (100, 1000):
            line = unit * count
            assert severity._VOB_ID.search(line) is None
            tried = sum(len(m[0]) for i in range(len(line)) if (m := attempt.match(line, i)))
            assert tried <= len(line)


# --- 続きの行の印（+） ----------------------------------------------------------------------------


@pytest.mark.parametrize("kind", NEW_KINDS)
def test_marked_continuations_join_the_previous_record(kind):
    rows = parse(A + A2 + b" stack\n" + A3 + B, kind)
    assert texts(rows) == [text(A, A2, b" stack\n", A3), text(B)]
    assert rows[0][:2] == (0, len(A + A2 + b" stack\n" + A3))
    assert rows[0][3:] == (datetime(2026, 12, 1, 1, tzinfo=timezone.utc), "error")


@pytest.mark.parametrize("kind", NEW_KINDS)
def test_continuations_without_a_previous_record_become_one_record(kind):
    rows = parse(A2 + A3 + B, kind)
    assert texts(rows) == [text(A2, A3), text(B)]
    assert rows[0][3:] == (datetime(2026, 12, 1, 1, 0, 1, tzinfo=timezone.utc), "error")


def test_unknown_mark_does_not_continue_a_record():
    other = A2.replace(b"Er", b"Zz")
    assert texts(parse(A + other, "fdm")) == [text(A), text(other)]


def test_continuation_of_another_submission_stays_apart():
    first = sample_raw("fdm-mark-in") + b"\n"
    other = sample_raw("fdm-continuation-alone") + b"\n"
    rows = parse(first + other + A3, "fdm")
    assert [(row[2], row[4]) for row in rows] == [(text(first), "info"), (text(other, A3), "error")]


def test_marks_of_the_same_severity_do_not_join_each_other():
    lines = A.replace(b"Er", b"Em"), A2.replace(b"Er", b"Al")
    assert texts(parse(b"".join(lines), "fdm")) == [text(line) for line in lines]


def test_joined_record_is_split_at_the_size_limit_without_loss(monkeypatch):
    monkeypatch.setattr(parser, "MAX_JOINED_BYTES", len(A + A2))
    rows = parse(A + A2 + A3 + A2 + A3 + B, "fdm")
    assert texts(rows) == [text(A, A2), text(A3), text(A2), text(A3), text(B)]
    assert [row[1] for row in rows[:-1]] == [row[0] for row in rows[1:]]
    assert [row[4] for row in rows] == ["error"] * 4 + ["info"]


# --- 読み取りの位置 -------------------------------------------------------------------------------


class Reader:
    """大きさと更新の時刻が、書き込みに合わせて変わる 1 本のログ。"""

    def __init__(self, kind, data):
        self.active = f"/var/run/log/{kind}.log"
        self.archive = f"/var/run/log/{kind}.0"
        self.clock = 0
        self.content = {}
        self.write(self.active, "inode-1", data)

    def write(self, path, identity, data, *, tick=1):
        self.clock += tick
        self.content[path] = (identity, data, self.clock)

    def append(self, data, *, tick=1):
        identity, old, _ = self.content[self.active]
        self.write(self.active, identity, old + data, tick=tick)

    def rotate(self, data):
        self.content[self.archive] = self.content.pop(self.active)
        self.write(self.active, "inode-2", data)

    async def files(self, kind, previous=None):
        rows = [
            RemoteFile(path, identity, len(data), modified, data[:256], path == self.active, len(data))
            for path, (identity, data, modified) in self.content.items()
        ]
        return sorted(rows, key=lambda file: file.active)

    async def read(self, path, offset, length):
        return self.content[path][1][offset : offset + length]

    async def verify(self, file):
        pass


class Collection:
    def __init__(self, kind, data):
        self.kind = kind
        self.reader = Reader(kind, data)
        self.state = None

    async def collect(self, allowance=1024 * 1024, wire=None):
        state = json.loads(json.dumps(self.state))
        rows, self.state = await RemoteLogCollector()._stream(
            self.reader, SOURCE, self.kind, state, allowance, NOW, wire
        )
        return [row.message for row in rows]


async def test_vobd_last_record_is_saved_once_when_the_file_stays_unchanged():
    log = Collection("vobd", A + B)
    assert await log.collect() == [text(A)]
    assert await log.collect() == [text(B)]
    assert await log.collect() == []
    log.reader.append(C)
    assert await log.collect() == []
    assert await log.collect() == [text(C)]


@pytest.mark.parametrize("kind", ["fdm", *OLD_KINDS])
async def test_other_kinds_keep_holding_the_last_record(kind):
    log = Collection(kind, A + B)
    assert await log.collect() == [text(A)]
    assert await log.collect() == []
    assert await log.collect() == []


async def test_vobd_last_record_waits_while_the_file_changes():
    log = Collection("vobd", A)
    assert await log.collect() == []
    log.reader.append(A2)
    assert await log.collect() == []
    # 大きさが同じでも、更新の時刻が変われば待つ。
    log.reader.append(b"")
    assert await log.collect() == []
    assert await log.collect() == [text(A, A2)]


async def test_vobd_last_record_waits_when_only_the_size_changes():
    """更新の時刻は秒の単位なので、同じ秒の追記では大きさだけが変わる。"""
    log = Collection("vobd", A)
    assert await log.collect() == []
    log.reader.append(A2, tick=0)
    assert await log.collect() == []
    assert await log.collect() == [text(A, A2)]


async def test_vobd_unterminated_last_line_is_not_saved():
    log = Collection("vobd", A + B + B2.rstrip(b"\n"))
    assert await log.collect() == [text(A)]
    # 書きかけの行の前にある B も、終わりが分からないので保留する。
    assert await log.collect() == []
    log.reader.append(b"\n")
    assert await log.collect() == []
    assert await log.collect() == [text(B, B2)]


async def test_vobd_record_at_a_budget_cut_is_not_finalized():
    log = Collection("vobd", A + B + C + C2)
    assert await log.collect(len(A + B)) == [text(A)]
    # ファイルは変わっていないが、C の直後で割り当てを使い切る。続きの C2 をまだ見ていない。
    assert await log.collect(len(B + C)) == [text(B)]
    assert await log.collect() == [text(C, C2)]
    assert await log.collect() == []


async def test_vobd_finalized_file_rotates_without_loss_or_duplicates():
    log = Collection("vobd", A + B)
    await log.collect()
    assert await log.collect() == [text(B)]
    # 確定した後の続きは、別の 1 件になる。
    log.reader.append(A2)
    log.reader.rotate(C)
    assert await log.collect() == [text(A2)]
    assert await log.collect() == [text(C)]
    assert await log.collect() == []


async def test_long_marked_submission_does_not_exceed_the_read_budget():
    allowance = 80 * 1024
    line = b"2026-12-01T01:00:01Z Er(163)+ " + b"x" * 1000 + b"\n"
    data = A + line * 200 + B
    assert len(data) > 2 * allowance
    log = Collection("fdm", data)
    messages = [message for _ in range(6) for message in await log.collect(allowance)]
    assert "\n".join(messages) == text(A, line * 200)
    assert all(len(message) <= parser.MAX_JOINED_BYTES for message in messages)


@pytest.mark.parametrize("kind", NEW_KINDS)
@pytest.mark.parametrize(
    "tail",
    [
        (b"2026-12-01T01:00:01Z Er(163)+ " + b"\xff" * 990 + b"\n") * 200,
        (b"2026-12-01T01:00:01Z Er(163)+ " + b"x" * 970 + b"\n") * 15 + (b" " + b"y" * 1000 + b"\n") * 63,
        (b" " + b"y" * 1000 + b"\n") * 100,
    ],
    ids=["undecodable-continuations", "untimed-lines-after-continuations", "untimed-lines"],
)
async def test_long_submission_passes_the_real_budgets_without_loss(kind, tail):
    allowance = module.MAX_READ_BYTES // STREAMS
    wire = (module.MAX_BATCH_BYTES - 1024 * 1024) // STREAMS
    log = Collection(kind, A + tail + B)
    messages = [message for _ in range(20) for message in await log.collect(allowance, wire)]
    expected = A + tail + (B if kind == "vobd" else b"")
    assert "\n".join(messages) == expected.decode(errors="replace").rstrip("\n")


async def test_bootstrap_inside_a_marked_submission_keeps_its_tail(monkeypatch):
    monkeypatch.setattr(module, "BOOTSTRAP_BYTES", len(A2 + A3 + B) + 5)
    log = Collection("fdm", A + A2 + A2 + A3 + B)
    assert await log.collect() == [text(A2, A3)]


async def test_preview_uses_the_kind(monkeypatch):
    data = A + A2 + B

    class PreviewReader:
        async def command(self, script):
            return str(len(data)).encode()

        async def read(self, path, offset, length):
            return data[offset : offset + length]

    @asynccontextmanager
    async def open_fake(source):
        yield PreviewReader()

    monkeypatch.setattr(module, "open_reader", open_fake)
    monkeypatch.setattr(module, "sources_from_config", lambda _: [SOURCE])
    monkeypatch.setitem(PRESETS, "esxi", {"fdm": "/var/run/log/fdm.log"})
    result = await RemoteLogCollector().setup(
        SimpleNamespace(config={"sources": []}, target=SimpleNamespace(id="vc")), "preview"
    )
    assert [(row["message"], row["severity"]) for row in result.samples] == [
        (text(A, A2), "error"),
        (text(B), "info"),
    ]
