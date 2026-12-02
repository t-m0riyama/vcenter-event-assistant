"""平常の帯の作り方と、外れの判定（純粋関数）。

しきい値は計画書（docs/plans/2026-12-02-baseline-comparison.md の 3 章）に書いた値と合わせる。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Literal
from zoneinfo import ZoneInfo

from vcenter_event_assistant.auth.timeutil import as_utc

# 帯を作るのに要る過去の週の数。これより少なければ「ならし中」。
MIN_WEEKS = 2
# 件数（イベント種別・エラーログ）: 帯の最大を超え、かつ max(MIN_COUNT, 2 × 中央値, 中央値 + MIN_DELTA) 以上。
MIN_COUNT = 5
MIN_DELTA = 5
# ``_pct``: 帯の最大より、この幅（ポイント）を超えて大きい。
PCT_MARGIN = 10.0
# ``_kbps``: 帯の最大の KBPS_RATIO 倍を超え、かつ KBPS_MIN_DELTA 以上大きい。少ない方向も同じ比率と幅で見る。
KBPS_RATIO = 2.0
KBPS_MIN_DELTA = 1000.0
# ``_total``（20 秒間のエラー・破棄の数）: 件数と同じ形で、下限を TOTAL_MIN_COUNT・TOTAL_MIN_DELTA にする。
TOTAL_MIN_COUNT = 10.0
TOTAL_MIN_DELTA = 10.0

Direction = Literal["high", "low"]


@dataclass(frozen=True, slots=True)
class Band:
    """過去の週の値から作る平常の帯。"""

    low: float
    median: float
    high: float
    weeks: int


def make_band(values: Sequence[float]) -> Band | None:
    """過去の週の値から帯を作る。週が MIN_WEEKS 未満なら None。"""
    if len(values) < MIN_WEEKS:
        return None
    return Band(low=min(values), median=float(median(values)), high=max(values), weeks=len(values))


def shift_weeks(hour: datetime, weeks: int, tz: ZoneInfo) -> datetime | None:
    """時間帯の始まり（UTC）を、地方時で ``weeks`` 週前の同じ曜日・同じ時刻にずらす。

    夏時間の切り替えで存在しない時刻になったときは None（その週は使わない）。2 回ある時刻は 1 回目（``fold=0``）。
    zoneinfo は存在しない時刻でも例外を出さないので、UTC に直して戻し、地方時の数字が変わらないかで確かめる。
    """
    local = as_utc(hour).astimezone(tz).replace(tzinfo=None)
    past = (local - timedelta(weeks=weeks)).replace(tzinfo=tz, fold=0)
    utc = past.astimezone(timezone.utc)
    if utc.astimezone(tz).replace(tzinfo=None) != past.replace(tzinfo=None):
        return None
    return utc


def count_is_unusual(value: float, band: Band, *, min_count: float = MIN_COUNT, min_delta: float = MIN_DELTA) -> bool:
    """件数が平常より多いか。過去がほとんど 0 の種別で、少しの件数で騒がないよう下限を付ける。"""
    return value > band.high and value >= max(min_count, 2 * band.median, band.median + min_delta)


def metric_uses_max(metric_key: str) -> bool:
    """時間帯の値に最大を使う指標か（``_total`` は 20 秒間の数の最新値なので、平均でなく最大で見る）。"""
    return metric_key.endswith("_total")


# 判定の規則がある指標の接尾辞。ほかの接尾辞の指標は判定しない。
JUDGED_SUFFIXES = ("_pct", "_kbps", "_total")


def metric_is_judged(metric_key: str) -> bool:
    """判定の規則がある指標か。"""
    return metric_key.endswith(JUDGED_SUFFIXES)


def metric_direction(metric_key: str, value: float, band: Band, *, allow_low: bool) -> Direction | None:
    """メトリクスが平常から外れていれば向きを返す。「少ない」を出すのは ``_kbps`` だけ。

    ``allow_low`` は、終わった時間帯だけ真にする（途中の時間帯は値がまだ揺れるため「多い」だけを見る）。
    """
    if metric_key.endswith("_pct"):
        return "high" if value > band.high + PCT_MARGIN else None
    if metric_key.endswith("_kbps"):
        if value > band.high * KBPS_RATIO and value - band.high >= KBPS_MIN_DELTA:
            return "high"
        if allow_low and value * KBPS_RATIO < band.low and band.low - value >= KBPS_MIN_DELTA:
            return "low"
        return None
    if metric_key.endswith("_total"):
        unusual = count_is_unusual(value, band, min_count=TOTAL_MIN_COUNT, min_delta=TOTAL_MIN_DELTA)
        return "high" if unusual else None
    return None


def deviation(value: float, band: Band, direction: Direction) -> float:
    """外れの大きさ。並べ替えに使う（帯の端からの差を、端の値で割る）。"""
    if direction == "high":
        return (value - band.high) / max(abs(band.high), 1.0)
    return (band.low - value) / max(abs(band.low), 1.0)
