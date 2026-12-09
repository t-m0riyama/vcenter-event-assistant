"""クエリの値の共通の検証（Issue #553）。

識別子（moid など）を受け取るクエリで、C0 の制御文字（U+0000〜U+001F）と DEL（U+007F）を 422 にする。
NUL は PostgreSQL の文字列に入らず、問い合わせの途中で 500 になる。ほかの制御文字も、moid に入ることは無い。
ほかの API（検索の ``/api/search`` など）でも、この関数か型を使って同じ規則にする。
"""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import Query
from pydantic import AfterValidator

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def reject_control_characters(value: str | None) -> str | None:
    """C0 の制御文字か DEL を含むなら ``ValueError``（FastAPI が 422 にする）。``None`` はそのまま返す。"""
    if value is not None and _CONTROL_CHARACTERS.search(value):
        raise ValueError("制御文字（U+0000〜U+001F、U+007F）は使えません。")
    return value


EntityMoidQuery = Annotated[
    str,
    Query(min_length=1, max_length=256, description="対象の moid（vCenter の中で一意）"),
    AfterValidator(reject_control_characters),
]
"""必須の ``entity_moid`` クエリ（1〜256 文字、制御文字なし）。"""

OptionalEntityMoidQuery = Annotated[
    str | None,
    Query(min_length=1, max_length=256, description="対象の moid（vCenter の中で一意）"),
    AfterValidator(reject_control_characters),
]
"""省略できる ``entity_moid`` クエリ（指定したときは 1〜256 文字、制御文字なし）。"""
