"""DB に送った値を、例外の文と連鎖した例外に残さずに失敗を伝える（Issue #555）。

``exc.hide_parameters = True`` は、SQLAlchemy の文の ``[parameters: ...]`` を隠すだけである。PostgreSQL
（asyncpg）は検査制約・NOT NULL の違反の文に ``DETAIL: Failing row contains (...)`` で行の値をすべて入れ、
SQLAlchemy の asyncpg の方言はその文を自分の例外の文に写し、元の例外を ``__cause__`` に残す。生成した文の本文・
根拠、プレビューの対応表の原文を送る書き込みでは、例外を作り直し、``except`` の外で送出して連鎖を切る。

残すのは、元の DB の例外の型の名前と、読み取れたときの制約の名前だけ。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable
from typing import TypeVar

from sqlalchemy.exc import DBAPIError, StatementError

T = TypeVar("T")

# SQLite の違反の文は値を含まない（「CHECK constraint failed: 名前」）。名前の形だけを拾う。
_SQLITE_CONSTRAINT = re.compile(r"constraint failed: ([\w.]+)")
_NAME = re.compile(r"[\w.]+")


class RedactedDatabaseError(Exception):
    """値を落とした DB の失敗。文は型の名前と制約の名前だけ。"""


def _constraint_name(exc: StatementError) -> str | None:
    orig = exc.orig
    for candidate in (orig, getattr(orig, "__cause__", None)):
        name = getattr(candidate, "constraint_name", None)
        if isinstance(name, str) and _NAME.fullmatch(name):
            return name
    match = _SQLITE_CONSTRAINT.search(str(orig)) if orig is not None else None
    return match[1] if match else None


def redact_statement_error(exc: StatementError) -> StatementError:
    """同じ種類（``IntegrityError`` など）の例外を、値を含まない文で作り直す。連鎖は持たない。"""
    kind = type(exc.orig).__name__ if exc.orig is not None else type(exc).__name__
    constraint = _constraint_name(exc)
    message = f"{kind} (constraint {constraint})" if constraint else kind
    if isinstance(exc, DBAPIError):
        return type(exc)(None, None, RedactedDatabaseError(message), hide_parameters=True, code=exc.code)
    return StatementError(message, None, None, RedactedDatabaseError(message), hide_parameters=True)


async def without_values(operation: Awaitable[T]) -> T:
    """``operation`` を待ち、``StatementError`` は値を落として送り直す（``except`` の外で送出し、連鎖を切る）。"""
    try:
        return await operation
    except StatementError as exc:
        failure = redact_statement_error(exc)
    raise failure
