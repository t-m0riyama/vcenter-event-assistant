"""概要の「対処が必要なもの」（Issue #542）。発火中のアラートと、直近 24 時間に検知した障害パターン。

重大アラームと未解決のインシデントは、既存の API（``/api/alarms/active``・``/api/incidents``）を画面がそのまま使う。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertRule, AlertState
from vcenter_event_assistant.services.alert_history_read import (
    AlertHistoryTarget,
    AlertTargetSource,
    resolve_alert_targets,
)
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.group_relations import GroupRelations, read_group_relations
from vcenter_event_assistant.services.event_patterns.grouping import DetectionRow, group_detections
from vcenter_event_assistant.services.event_patterns.query import (
    query_event_patterns,
    sort_detections_for_display,
)

# 区画ごとに返す先頭の行数。1366×768 で 4 種類の件数が最初の画面に入るよう、高さを抑える。
ATTENTION_ROWS_LIMIT = 3
DETECTED_PATTERNS_WINDOW = timedelta(hours=24)
# 障害パターンの判定を覚えておく秒数。概要を開いている画面の数だけ判定を走らせないため。
DETECTED_PATTERNS_CACHE_SECONDS = 60

# 発火中のアラートの数え方。概要・タブの印・対象の詳細画面（``services/entity_alerts.py``）で同じにする。
FIRING_ALERT_CONDITIONS = (AlertState.state == "firing", AlertRule.is_enabled.is_(True))

logger = logging.getLogger(__name__)


async def count_firing_alerts(session: AsyncSession) -> int:
    """有効なルールで発火中のアラートの数。タブの印（``/api/dashboard/attention``）と同じ数え方。"""
    result = await session.execute(
        select(func.count()).select_from(AlertState).join(AlertRule, AlertRule.id == AlertState.rule_id).where(*FIRING_ALERT_CONDITIONS)
    )
    return int(result.scalar_one() or 0)


@dataclass(frozen=True)
class FiringAlertRow:
    state: AlertState
    rule: AlertRule
    target: AlertHistoryTarget


@dataclass(frozen=True)
class FiringAlerts:
    total: int
    enabled_rule_count: int
    rows: list[FiringAlertRow]


async def read_firing_alerts(session: AsyncSession, perf_sample_interval_seconds: int) -> FiringAlerts:
    """発火中のアラートの数と、重大度の高い順・新しい順の先頭の行。対象は通知履歴と同じ関数で解決する。"""
    total = await count_firing_alerts(session)
    enabled = await session.scalar(select(func.count()).select_from(AlertRule).where(AlertRule.is_enabled.is_(True)))
    level_rank = case(
        (AlertRule.alert_level == "critical", 0),
        (AlertRule.alert_level == "error", 1),
        else_=2,
    )
    rows = (
        await session.execute(
            select(AlertState, AlertRule)
            .join(AlertRule, AlertRule.id == AlertState.rule_id)
            .where(*FIRING_ALERT_CONDITIONS)
            .order_by(level_rank, AlertState.fired_at.desc(), AlertState.id)
            .limit(ATTENTION_ROWS_LIMIT)
        )
    ).tuples().all()
    targets = await resolve_alert_targets(
        session,
        [
            AlertTargetSource(
                # 共通の対象の鍵の行は、行の今のメンバーの表記（台数つき）を出す（Issue #573 の PR F2）。行に
                # 持つので、配信のやり直しで時刻が進んだ前の発火の通知や、解消の通知の表記は当たらない。表記の
                # 無い行（列を足す前の行）は NULL で、台数の無い名前を出す。
                rule.rule_type, state.context_key, rule.config, state.fired_at,
                state.resource_label if rule.rule_type == "event_pattern" else None,
            )
            for state, rule in rows
        ],
        perf_sample_interval_seconds,
    )
    return FiringAlerts(
        total=total,
        enabled_rule_count=int(enabled or 0),
        rows=[FiringAlertRow(state, rule, target) for (state, rule), target in zip(rows, targets, strict=True)],
    )


@dataclass(frozen=True)
class DetectedPatterns:
    evaluated_at: datetime
    # 表示の順（レベルの高い順、新しい順）に並べた、直近 24 時間の検知のすべて
    detections: list[PatternDetection]
    omitted: list[str]
    pattern_count: int
    # 検知をまとめた行（Issue #573 の PR D）。まとまりを 1 件と数え、表示の順に並べる。
    rows: list[DetectionRow]
    # まとまりのクラスタの名前を引くための関係（検知の first_utc の時点）。
    relations: GroupRelations


_cache: tuple[float, DetectedPatterns] | None = None
# 使い回しが切れた瞬間に要求が重なっても判定を 1 回にまとめる錠。asyncio.Lock はイベントループに結び付くので、
# ループが替わったら（テストなど）作り直す
_lock: asyncio.Lock | None = None
_lock_loop: asyncio.AbstractEventLoop | None = None


def _detection_lock() -> asyncio.Lock:
    global _lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock = asyncio.Lock()
        _lock_loop = loop
    return _lock


def _fresh_cache() -> DetectedPatterns | None:
    cached = _cache
    if cached is not None and time.monotonic() - cached[0] < DETECTED_PATTERNS_CACHE_SECONDS:
        return cached[1]
    return None


def reset_detected_patterns_cache() -> None:
    """テスト用: 覚えている判定を捨てる。"""
    global _cache, _lock, _lock_loop
    _cache = None
    _lock = None
    _lock_loop = None


async def _group_relations_or_empty(session: AsyncSession, detections: list[PatternDetection]) -> GroupRelations:
    """関係の読み取りが例外になっても、概要の障害パターンの全体は失敗させない（Issue #573 の PR D）。

    関係なしでまとめる（デバイスのまとまりだけになり、クラスタではまとめない）。本文は機微な値を含みうるので、型の名前だけをログに残す。
    読み取りはセーブポイントの中で行う。PostgreSQL ではデータベースの例外でトランザクションが中断し、
    このあとの問い合わせ（vCenter の名前の読み取りなど）まで失敗するため、セーブポイントまで戻す。
    この結果も ``DETECTED_PATTERNS_CACHE_SECONDS`` の間は使い回す（関係なしのまとめが最長でその間続く）。
    """
    if not detections:
        return GroupRelations()
    try:
        async with session.begin_nested():
            return await read_group_relations(session, detections)
    except Exception as exc:  # noqa: BLE001 - まとまりは付け足しの情報なので、検知の一覧は返す
        logger.warning("概要の障害パターンで、クラスタの関係を読めなかったため、関係なしでまとめました: %s", type(exc).__name__)
        return GroupRelations()


async def detected_patterns_last_24h(session: AsyncSession) -> DetectedPatterns:
    """全 vCenter の直近 24 時間の検知。``DETECTED_PATTERNS_CACHE_SECONDS`` の間は前の判定を返す。

    判定はタイムラインと同じ ``query_event_patterns``（パターンごとに索引を使う問い合わせ 1 本、行数の上限つき）。
    覚えるのはプロセスの中だけで、複数のワーカーではワーカーごとに判定する。
    使い回しが切れたときに要求が重なっても、判定は 1 回にまとめ、待っていた要求はその結果を返す。
    判定が例外になったときは覚えない（待っていた要求は、それぞれ判定し直す）。
    """
    global _cache
    cached = _fresh_cache()
    if cached is not None:
        return cached
    async with _detection_lock():
        cached = _fresh_cache()
        if cached is not None:
            return cached
        now = datetime.now(timezone.utc)
        detections, omitted = await query_event_patterns(
            session, now - DETECTED_PATTERNS_WINDOW, now, vcenter_id=None, entity_moid=None
        )
        sort_detections_for_display(detections)
        # タイムラインと同じく、検知ごとの first_utc の時点の関係でまとめる（クラスタでまとまりうる検知が無ければ読まない）。
        relations = await _group_relations_or_empty(session, detections)
        result = DetectedPatterns(
            evaluated_at=now, detections=detections, omitted=omitted, pattern_count=len(BUILTIN_PATTERNS),
            rows=group_detections(detections, relations.clusters), relations=relations,
        )
        _cache = (time.monotonic(), result)
        return result
