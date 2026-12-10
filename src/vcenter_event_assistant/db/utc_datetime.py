"""保存の前に UTC へそろえる日時の列の型（Issue #555 の PR C1）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


class UtcAwareDateTime(TypeDecorator[datetime]):
    """``DateTime(timezone=True)`` の列に、UTC にそろえた値だけを入れる型。DDL は ``DateTime(timezone=True)`` と同じ。

    SQLite は tz 付きの値を、その地域の壁時計の時刻のまま tz の無い文字列で保存し、比べるのも文字列としてである。
    UTC 以外の tz の値（日本時間など）を入れると、UTC の値との比べ方が時差の分だけずれる。そこで次のようにする。

    - 保存と条件の値: tz 付きの値は UTC に直す。tz の無い値は、どの地域の時刻か分からないので ``ValueError`` で断る
      （SQLAlchemy の ``StatementError`` に包まれて出る）。
    - 読み出し: SQLite が返す tz の無い値は UTC とみなし、PostgreSQL が返す値は UTC に直す。
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("tz の無い時刻は保存できません（UTC の tz 付きの値を渡してください）")
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
