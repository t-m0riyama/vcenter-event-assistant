"""vCenter の履歴コレクタ（イベント・タスク）をページで読む。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

PAGE_SIZE = 500


def read_pages(
    read_next: Callable[[int], Sequence[Any] | None], max_pages: int
) -> tuple[list[Any], bool]:
    """``read_next``（``ReadNextEvents`` など）で最大 ``max_pages`` ページ読む。

    戻り値は読んだ項目と、上限で読み残したか。履歴コレクタは古い順に読む（読んだ後、位置は次の
    新しいページへ進む。vcsim でも確かめた）ので、読み残しは範囲の新しい側に残る。
    上限まで読んだときは、もう 1 件読んでみて、ちょうど上限で読みきった回を読み残しと取り違えない。
    """
    raw: list[Any] = []
    for _ in range(max_pages):
        page = read_next(PAGE_SIZE)
        if not page:
            return raw, False
        raw.extend(page)
    return raw, bool(read_next(1))
