"""収集 1 回の上限（``timeout_seconds``）の時刻を、組み込みのコレクタに伝える。

上限を過ぎると、取れた行も全部失う。無くても困らない読み取りは、ここから残りを見て、先に打ち切る。
``plugins/runtime.py`` が収集の前に入れ、``asyncio.to_thread`` がスレッドへ写す。plugin-api の契約ではない。
"""

from __future__ import annotations

from contextvars import ContextVar

# ``time.monotonic()`` の値。上限の分からない呼び出し（確認の道具など）では None。
collection_deadline: ContextVar[float | None] = ContextVar("collection_deadline", default=None)
