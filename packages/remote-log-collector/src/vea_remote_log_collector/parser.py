"""Byte positions refer to uncompressed UTF-8 data, before decoding."""

from datetime import datetime, timezone
import re

from .severity import MARKED_KINDS, marked_kind_severity, read_mark

STAMP = re.compile(rb"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?")
LEVEL = re.compile(r"\b(panic|critical|error|warning|warn|info|debug|verbose)\b", re.I)
# Joining marked continuations must not build a record larger than a stream's share of the
# read and response budgets, or collection would fail on it forever. Keep this a constant:
# the split point must not depend on how many streams are configured.
MAX_JOINED_BYTES = 16 * 1024


def timestamp(line: bytes):
    match = STAMP.match(line)
    if not match:
        return None
    try:
        value = datetime.fromisoformat(match.group().decode().replace("Z", "+00:00"))
        # Do not invent a timezone for an ambiguous timestamp.
        return value.astimezone(timezone.utc) if value.tzinfo else None
    except ValueError:
        return None


def records(data: bytes, start: int, *, eof: bool, kind: str | None = None):
    """Yield (offset, end, text, time, severity). Hold the active trailing record.

    A timestamp-looking line starts a record even when its timestamp is invalid.
    Unterminated lines remain unread; immutable rotated files may finish at EOF.
    For vobd and fdm, a line marked with "+" joins the record before it although it has
    its own timestamp. Without a record before it, it starts one like any other line.
    """
    lines = data.splitlines(keepends=True)
    if lines and not lines[-1].endswith(b"\n") and not eof:
        lines.pop()
    pending = []
    position = start
    begin = start
    for line in lines:
        starts_record = bool(STAMP.match(line)) and not (
            pending
            and kind in MARKED_KINDS
            and _mark(line)[1]
            and position + len(line) - begin <= MAX_JOINED_BYTES
        )
        if pending and starts_record:
            yield _record(begin, position, b"".join(pending), kind)
            pending = []
        if not pending:
            begin = position
        pending.append(line)
        position += len(line)
        # Unknown standalone lines can be saved immediately.
        if len(pending) == 1 and not starts_record:
            yield _record(begin, position, b"".join(pending), kind)
            pending = []
    if pending and eof:
        yield _record(begin, position, b"".join(pending), kind)


def _mark(raw):
    match = STAMP.match(raw)
    return read_mark(raw[match.end() :]) if match else (None, False)


def _record(begin, end, raw, kind):
    text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
    first_line = text.split("\n", 1)[0]
    match = LEVEL.search(first_line)
    level = match.group().lower() if match else None
    if level == "warn":
        level = "warning"
    if kind in MARKED_KINDS:
        level = marked_kind_severity(kind, first_line, _mark(raw)[0], level)
    return begin, end, text, timestamp(raw), level
