"""メトリクスの点の「連なり」を測る純粋な関数（Issue #576 の計画書 2.1）。

状態を別に持たず、評価のたびに点の列から測り直す。DB と設定は読まない。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, NamedTuple

# 続いた時間の条件の項目（分）と、その上限。ルールの保存の検証と評価の両方で使う。
METRIC_DURATION_KEYS = ("for_minutes", "resolve_minutes")
MAX_DURATION_MINUTES = 1440
# 切れ目の幅を決めるのに使う、系列ごとの新しい点の数。
RECENT_POINTS = 20
# 間隔がこれより少ない系列では、普段の間隔を決めずに鮮度の窓だけを使う。
_MIN_GAPS = 3

# 普段の間隔の何倍までの欠けを、続いているとみなすか。
_GAP_FACTOR = 3

MetricAction = Literal["fire", "resolve", "resume"]


class MetricPoint(NamedTuple):
    """1 つの系列の 1 点。"""

    at: datetime
    value: float


@dataclass(frozen=True)
class MetricRun:
    """最新の点からさかのぼって、同じ側（しきい値以上か未満か）の点が続く範囲。"""

    is_above: bool
    count: int
    started_at: datetime
    latest_at: datetime
    # 渡された点の終わりまで続いた。さらに古い点を足すと、長くなりうる。
    reaches_end: bool
    # 反対の側の点を見ずに終わった（点の終わりか、欠け）。本当の始まりは分からず、長さは「少なくとも」になる。
    start_unknown: bool

    @property
    def length(self) -> timedelta:
        """最初の点から最新の点まで。評価の時刻までは数えない（収集が止まった後に伸びないように）。"""
        return self.latest_at - self.started_at

    def lasted(self, required: timedelta, tolerance: timedelta) -> bool:
        """指定の時間だけ続いたか。0 は 1 点で足り、時間を指定したら 2 点以上を要る。"""
        if required <= timedelta(0):
            return True
        return self.count >= 2 and self.length + tolerance >= required


def duration_minutes(config: Mapping[str, Any], key: str) -> int:
    """ルールの ``config`` の続いた時間の条件。

    省略と、保存の検証より前に DB に入った使えない値（前の版は知らない項目を断らなかった）は 0（条件なし）。
    """
    value = config.get(key)
    return value if type(value) is int and 0 <= value <= MAX_DURATION_MINUTES else 0


def expected_read_range(config: Mapping[str, Any], *, window: timedelta, interval: timedelta) -> timedelta:
    """条件を確かめるのに要る点の範囲（計画書 2.1）。収集の間隔どおりに点が来たときの、切れ目の幅を足す。

    条件が無ければ 0。系列ごとの実際の幅は点を読むまで分からないので、保存のときの検証はこの値で行う。
    """
    required = max(duration_minutes(config, key) for key in METRIC_DURATION_KEYS)
    return timedelta(minutes=required) + max(window, _GAP_FACTOR * interval) if required else timedelta(0)


def gap_limit(times: Sequence[datetime], window: timedelta) -> timedelta:
    """切れ目の幅。隣り合う点の間がこれを超えたら、連なりは切れる。

    鮮度の窓と「普段の間隔の 3 倍」の長いほう。普段の間隔は、新しい 20 点の間隔を短い順に並べた 4 分の 1 の
    位置の値にする（停止が何度かあっても引きずられない）。``times`` は新しい順。
    """
    recent = times[:RECENT_POINTS]
    gaps = sorted(newer - older for newer, older in zip(recent, recent[1:], strict=False))
    if len(gaps) < _MIN_GAPS:
        return window
    return max(window, _GAP_FACTOR * gaps[(len(gaps) - 1) // 4])


def measure_run(points: Sequence[MetricPoint], threshold: float, window: timedelta) -> MetricRun:
    """最新の点の連なりを測る。``points`` は新しい順で、1 点以上。"""
    limit = gap_limit([point.at for point in points[:RECENT_POINTS]], window)
    latest = points[0]
    is_above = latest.value >= threshold
    count = 1
    start_unknown = True
    for newer, older in zip(points, points[1:], strict=False):
        if newer.at - older.at > limit:
            break
        if (older.value >= threshold) != is_above:
            start_unknown = False
            break
        count += 1
    return MetricRun(
        is_above=is_above,
        count=count,
        started_at=points[count - 1].at,
        latest_at=latest.at,
        reaches_end=count == len(points),
        start_unknown=start_unknown,
    )


def next_action(state: str | None, *, is_above: bool, lasted: bool) -> MetricAction | None:
    """今の状態と、最新の点の連なりから、することを決める（計画書 2.1 の表）。``None`` は何もしない。

    ``stale`` からは、以上の点が 1 つ届けば発火に戻す（欠けの前に時間の条件を満たしていた）。未満の点が届いて
    時間が足りないときは、データは届いているので、通知せずに解消を待つ ``firing`` に戻す（``resume``）。
    """
    if is_above:
        if state == "stale" or (state != "firing" and lasted):
            return "fire"
        return None
    if state not in ("firing", "stale"):
        return None
    if lasted:
        return "resolve"
    return "resume" if state == "stale" else None
