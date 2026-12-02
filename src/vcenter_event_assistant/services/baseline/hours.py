"""時間帯（DIGEST_DISPLAY_TIMEZONE の正時から 1 時間）の計算。

時間帯の始まりは、地方時の正時を UTC で表した時刻で持つ。オフセットが 15 分刻みの地域（+5:45 など）では
UTC の正時とずれるが、夏時間の切り替えは 1 時間単位なので、時間帯はどれもちょうど 1 時間になる。
夏時間で 30 分だけずれる地域（ロード・ハウ島）は範囲外とする。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from vcenter_event_assistant.auth.timeutil import as_utc

HOUR = timedelta(hours=1)


def hour_start(ts: datetime, tz: ZoneInfo) -> datetime:
    """``ts`` を含む時間帯の始まり（UTC）を返す。夏時間の終わりの 2 回ある時刻も ``fold`` で区別される。"""
    local = as_utc(ts).astimezone(tz)
    return local.replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def hour_starts(start: datetime, end: datetime, tz: ZoneInfo) -> Iterator[datetime]:
    """``start`` を含む時間帯から、``end`` より前に始まる時間帯までの始まりを順に返す。"""
    current = hour_start(start, tz)
    end = as_utc(end)
    while current < end:
        yield current
        current = hour_start(current + HOUR, tz)


def sub_hour_offset_seconds(tz: ZoneInfo, at: datetime) -> int:
    """``at`` 時点の UTC オフセットの、1 時間未満の端数（秒）。時間帯の区切りの位置を決める。"""
    offset = as_utc(at).astimezone(tz).utcoffset() or timedelta(0)
    return int(offset.total_seconds()) % 3600
