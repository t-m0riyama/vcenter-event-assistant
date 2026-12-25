"""URL に秘密の値を含む送信の間だけ、httpx・httpcore のログを捨てる（Issue #576 の PR E2a）。

httpx は INFO で URL の全体を、httpcore は DEBUG でヘッダーも記録する。接続先を IP に固定すると、記録されるのは
書き換えた後の URL なので、設定した URL との照合では落とせない。そこで、送信中かどうかで落とす。印は
``contextvars`` なので、同時に動くほかの要求（LLM など）のログは残る。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_hidden: ContextVar[bool] = ContextVar("http_client_logs_hidden", default=False)


@contextmanager
def http_client_logs_hidden() -> Iterator[None]:
    """この中の要求を記録しない。クライアントを閉じるときも記録されるので、作る前から閉じた後までを囲む。"""
    token = _hidden.set(True)
    try:
        yield
    finally:
        _hidden.reset(token)


class HttpClientLogFilter(logging.Filter):
    """ハンドラに付けるフィルター。印のある間、``httpx``・``httpcore`` とその配下の記録だけを捨てる。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (_hidden.get() and record.name.partition(".")[0] in ("httpx", "httpcore"))
