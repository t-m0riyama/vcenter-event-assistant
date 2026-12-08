"""調査資料（タイムラインとインシデント）の出力で共有する書式と無害化。

外から来た文字列を Markdown に入れるときの規則は、``docs/plans/2026-11-24-investigation-export.md`` の 2 章
（外から来た文字列の無害化）にある。タイムラインの出力（``incident_timeline_export``）とインシデントの出力
（``incident_export``）は、同じ関数を使う。
"""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from collections.abc import Iterable
from datetime import datetime
from itertools import islice
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
from zoneinfo import ZoneInfo

from vcenter_event_assistant.api.datetime_utils import to_utc

ExportFormat = Literal["md", "zip"]


class ExportResultTooLarge(Exception):
    """ZIP に入れる結果の JSON が上限を超えた（API は 413 にする）。"""


# 表のセル（すべてのセル）の文字数の上限
CELL_LIMIT = 200
# 表の外の 1 行（ハイライトの項目、条件など）の文字数の上限
HIGHLIGHT_LIMIT = 300

_LINE_BREAKS = frozenset("\r\n\u2028\u2029\t")
_BACKTICKS = re.compile(r"`+")


def _printable(char: str) -> bool:
    return unicodedata.category(char) not in {"Cc", "Cf"}


def _fence(value: str, *, minimum: int) -> str:
    return "`" * max(
        minimum, max((len(run[0]) for run in _BACKTICKS.finditer(value)), default=0) + 1
    )


def code_span(
    value: str | None, *, limit: int = HIGHLIGHT_LIMIT, cell: bool = False
) -> str:
    """外から来た文字列を 1 行に正規化し、切り詰めてコードスパンに入れる。空なら ``-``。

    表のセル（``cell=True``）では ``|`` を全角の ``｜`` に置き換える。
    """
    normalized = (
        " " if char in _LINE_BREAKS else char
        for char in (value or "")
        if char in _LINE_BREAKS or _printable(char)
    )
    text = "".join(islice(normalized, limit + 1))
    if len(text) > limit:
        text = text[:limit] + "…"
    if not text.strip():
        return "-"
    if cell:
        text = text.replace("|", "｜")
    fence = _fence(text, minimum=1)
    return f"{fence} {text} {fence}"


def note_block(value: str) -> str:
    """複数行の文字列（メモなど）を、改行を残したままフェンスのコードブロックに入れる。"""
    cleaned = "".join(
        char
        for char in value.replace("\r\n", "\n").replace("\r", "\n")
        if char in "\n\t" or _printable(char)
    )
    fence = _fence(cleaned, minimum=3)
    trailing_newline = "" if not cleaned or cleaned.endswith("\n") else "\n"
    return f"{fence}\n{cleaned}{trailing_newline}{fence}"


def csv_time(value: datetime | None, zone: ZoneInfo) -> tuple[str, str]:
    """CSV の時刻（``YYYY/MM/DD HH:MM:SS``）と UTC からのずれ（``+09:00``）。無ければ空の 2 つ。"""
    if value is None:
        return "", ""
    local = to_utc(value).astimezone(zone).isoformat(sep=" ", timespec="seconds")
    return local[:19].replace("-", "/"), local[19:]


def format_time(value: datetime | None, zone: ZoneInfo) -> str:
    """報告書の時刻。``YYYY/MM/DD HH:MM:SS +09:00`` のように、時刻ごとに UTC からのずれを付ける。"""
    return " ".join(csv_time(value, zone)) if value is not None else "-"


def csv_bytes(columns: tuple[str, ...], rows: Iterable[dict[str, object]]) -> bytes:
    """UTF-8 の BOM 付きの CSV。数式の無害化は、呼び出し側が文字列の列に当てる。"""
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8-sig")


def json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def zip_bytes(files: Iterable[tuple[str, bytes]], local_time: datetime) -> bytes:
    """固定の名前のファイルを ZIP にする。各ファイルの時刻は、出力のタイムゾーンでの時刻にそろえる。"""
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in files:
            info = ZipInfo(name, date_time=local_time.timetuple()[:6])
            archive.writestr(info, content, compress_type=ZIP_DEFLATED)
    return output.getvalue()
