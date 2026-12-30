"""Severity rules for vobd and fdm; the other kinds keep the word search in parser.py.

The grammar comes from "Log File Formats" (vSphere 8.0, Broadcom TechDocs). The layout of
vobd messages and the exact form of both files are not confirmed with real logs.
See docs/plans/2026-12-29-log-kinds-and-host-moid.md, sections 2.1 and 3.
"""

import re

MARKED_KINDS = frozenset({"vobd", "fdm"})
MARKS = {
    "Em": "critical",
    "Al": "critical",
    "Cr": "critical",
    "Er": "error",
    "Wa": "warning",
    # "Notice" has no equivalent among the severities the application knows.
    "No": "info",
    "In": "info",
    "Db": "debug",
}
_ORDER = ("debug", "info", "warning", "error", "critical")
# Follows the timestamp: "Er(163)", "Db(5)", "Wa()" or "Er", then "+" on each later
# line of a multi-line submission.
_MARK = re.compile(rb"[ \t]+([A-Z][a-z])(?:\(\d*\))?(\+?)(?=\s|$)")
_VOB_ID = re.compile(r"\[((?:esx|vob)\.[^\]\s]+)\]")


def read_mark(after_timestamp: bytes) -> tuple[str | None, bool]:
    """Return (severity, is_continuation). An unknown mark counts as no mark."""
    match = _MARK.match(after_timestamp)
    severity = MARKS.get(match[1].decode()) if match else None
    return severity, bool(match and severity and match[2])


def marked_kind_severity(kind: str, line: str, mark: str | None, word: str | None) -> str | None:
    """Decide from the first line, its mark, and the severity word used as fdm's fallback."""
    if kind == "fdm":
        return mark or word
    severity = mark or "info"
    vob_id = _VOB_ID.search(line)
    if vob_id and vob_id[1].startswith("esx.problem."):
        # The mark of a problem line may be as low as "In".
        severity = max(severity, "error", key=_ORDER.index)
    return severity
