"""ページ送りのカーソル（URL に使える base64 の JSON の配列）。

対象の状態の API のモジュールから、状態の表を読まないモジュールでも使えるように分けた（Issue #555 の PR C2。
生成した文のまたぐ一覧が使う）。状態の表を読むモジュールを import しないこと（tests/test_storage_nfs_not_exported.py）。
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Sequence
from typing import Any

#: DB の整数（int4）の上限。カーソルの数は行の id にだけ使う。
MAX_ROW_ID = 2**31 - 1


class InvalidCursor(ValueError):
    """続きを取るためのカーソルが読めない。"""


def encode_cursor(position: Sequence[Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(position)).encode()).decode()


def decode_cursor(cursor: str, types: tuple[type, ...]) -> list[Any]:
    """``alarms.py`` のカーソルと同じ形（URL に使える base64 の JSON の配列）を読む。"""
    try:
        position = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise InvalidCursor from exc
    if not isinstance(position, list) or len(position) != len(types):
        raise InvalidCursor
    for value, kind in zip(position, types, strict=True):
        # bool は int の部分型なので、数の位置に真偽が来たら拒む。
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise InvalidCursor
        # 数は行の id にだけ使う。DB の整数（int4）に入らない値は、問い合わせの前に拒む。
        if kind is int and not 1 <= value <= MAX_ROW_ID:
            raise InvalidCursor
    return position
