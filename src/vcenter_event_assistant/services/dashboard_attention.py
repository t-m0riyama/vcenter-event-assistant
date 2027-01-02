"""概要の「対処が必要なもの」（Issue #542）。発火中のアラートと、直近 24 時間に検知した障害パターン。

重大アラームと未解決のインシデントは、既存の API（``/api/alarms/active``・``/api/incidents``）を画面がそのまま使う。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import AlertHistory, AlertRule, AlertState, VCenterAlarmInterval
from vcenter_event_assistant.services.alert_history_read import (
    AlertHistoryTarget,
    AlertTargetSource,
    resolve_alert_history_targets,
    resolve_alert_targets,
)
from vcenter_event_assistant.services.event_patterns.catalog import read_pattern_catalog
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
from vcenter_event_assistant.services.event_patterns.group_relations import GroupRelations, read_group_relations_safely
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
                state.resource_label if rule.rule_type == "event_pattern" or state.vcenter_id is not None else None,
                state.vcenter_id, state.entity_moid, state.entity_name,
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
        catalog = await read_pattern_catalog(session)
        now = datetime.now(timezone.utc)
        found = await query_event_patterns(
            session, now - DETECTED_PATTERNS_WINDOW, now, vcenter_id=None, entity_moid=None, patterns=catalog.active,
            now=now,
        )
        detections = found.detections
        sort_detections_for_display(detections)
        # タイムラインと同じく、検知ごとの first_utc の時点の関係でまとめる（クラスタでまとまりうる検知が無ければ読まない）。
        # 読み取りが例外でも、概要の全体は失敗させない（読めた分でまとめる）。この結果も
        # DETECTED_PATTERNS_CACHE_SECONDS の間は使い回す。
        relations = await read_group_relations_safely(session, detections, context="概要の障害パターン")
        result = DetectedPatterns(
            evaluated_at=now, detections=detections, omitted=found.omitted, pattern_count=len(catalog.active),
            rows=group_detections(detections, relations.clusters, relations.local_devices), relations=relations,
        )
        _cache = (time.monotonic(), result)
        return result


# 新しいアラートの知らせ（Issue #556）で一度に返す行の数。件数は total で別に数える。
NEW_ALERT_ROWS_LIMIT = 20
# 新しいアラートとして知らせる発火の行。再通知の間隔の中の再発火（``cooldown``）は、すでに知らせたアラートなので、メールと
# 同じく知らせない（Issue #576 の計画書 2.6）。まとめ先が変わったことを Webhook にだけ伝えた行（``webhook_only``）も除く。
# 上限で送らなかった行（``rate_limit``）は、画面が唯一の知らせなので含める。普通の行は NULL なので、別に見る。
_NEWS = (
    AlertHistory.state == "firing",
    or_(AlertHistory.notify_reason.is_(None), AlertHistory.notify_reason.not_in(("cooldown", "webhook_only"))),
)


async def latest_fired_history_id(session: AsyncSession) -> int | None:
    """知らせる発火の行（``_NEWS``）の最大の id。``notified_at`` は配信のやり直しで進むので、新しさは id で見る。"""
    return await session.scalar(select(func.max(AlertHistory.id)).where(*_NEWS))


async def latest_fired_occurred_at(session: AsyncSession) -> datetime | None:
    """通知履歴の行の、遷移の時刻（``occurred_at``）の最大。

    ``occurred_at`` は発火・回復を評価したときのアプリの時計で、配信のやり直しでは動かない。行は配信の順に作るので、
    id の順と入れ替わることがある。そのため最大の id の行の時刻ではなく、時刻の最大を基準にする
    （基準以前の行を新しいと数えないため）。状態で絞らないのは、索引の端を読むだけで済ませるため
    （回復の行の時刻が基準になっても、基準が少し後ろへ寄るだけで、基準以前の行を数えないことは変わらない）。
    """
    latest = await session.scalar(select(func.max(AlertHistory.occurred_at)))
    return None if latest is None else as_utc(latest)


async def latest_alarm_seen_at(session: AsyncSession, after: datetime | None = None) -> datetime | None:
    """アラームの区間を初めて見た時刻（アプリの時計）の最大。

    基準 ``after`` を渡したときは、``last_seen_at > after`` の区間だけから取り、無ければ ``after`` を返す。
    ``last_seen_at`` は常に ``first_seen_at`` 以上なので、基準より後に見えた区間を取りこぼさず、
    その索引（``ix_vcenter_alarm_intervals_last_seen_at``）で引ける。全件を読むのは基準の無い要求
    （ブラウザのタブの最初の 1 回）だけになる。アラームの時刻はアプリの時計なので、DB を作り直しても戻らない。
    """
    model = VCenterAlarmInterval
    if after is None:
        return await session.scalar(select(func.max(model.first_seen_at)))
    latest = await session.scalar(select(func.max(model.first_seen_at)).where(model.last_seen_at > after))
    # SQLite の集計は時刻の型を落として naive で返る
    return after if latest is None else max(as_utc(latest), as_utc(after))


@dataclass(frozen=True)
class NewFired:
    total: int
    rows: list[tuple[AlertHistory, AlertHistoryTarget]]


async def read_new_fired(
    session: AsyncSession,
    after_id: int,
    perf_sample_interval_seconds: int,
    after_at: datetime | None = None,
    *,
    upto_id: int | None,
    upto_at: datetime | None,
) -> NewFired:
    """基準より後の発火の行の数と、新しい順の先頭の行。対象は通知履歴と同じ関数で解決する。

    新しい行は「id が基準の id より大きい」行。基準の発火の時刻 ``after_at`` を渡したときは、「id は基準以下だが、
    発火の時刻が基準より後」の行も加える。SQLite は消した最大の id を次の行に使い回す（表に
    ``sqlite_autoincrement`` が無い）ため、通知履歴の最新の行を消した後の発火は、基準と同じ id になりうる。
    2 つの条件は重ならないので、それぞれ主キーと ``occurred_at`` の索引で引いて足す。

    行は発火の時刻の新しい順（同じ時刻は id の大きい順）の先頭。id の順と時刻の順は入れ替わりうる（配信の順で
    行を作る）ので、どちらの区分も先頭を切る前に同じ ``(occurred_at, id)`` の順で並べる。id の側は基準より後の
    範囲（新しい行だけ）を主キーで引いてから並べ替える。

    同じ応答で返す基準（``upto_id`` = ``latest_fired_history_id``、``upto_at`` = ``latest_fired_occurred_at``）を
    先に読んで渡し、結果をその基準で上から区切る。基準を読んだ後に確定した行は、次の問い合わせ（この基準より後）で
    数える。区切らないと、その行を返しながら基準はその行より前になり、次の問い合わせでもう一度数える。
    ``upto_at`` で区切るのは ``after_at`` を渡したときだけ（id だけの基準の読み手は、時刻の条件で拾い直さないため）。
    """
    if upto_id is None:
        # 基準を読んだ時点で発火の行が無い。その後の行は、次の問い合わせで数える
        return NewFired(total=0, rows=[])
    firing, news = _NEWS
    newest_first = (AlertHistory.occurred_at.desc(), AlertHistory.id.desc())
    upper = (AlertHistory.occurred_at <= upto_at,) if after_at is not None and upto_at is not None else ()
    parts = [(firing, news, AlertHistory.id > after_id, AlertHistory.id <= upto_id, *upper)]
    if after_at is not None:
        # 状態と id は式にして索引を使わせず、``occurred_at`` の索引の範囲（基準より後）だけで引かせる。
        # 状態の索引を選ばれると、基準以前の発火の行を全部たどることになる
        time_part = (
            (AlertHistory.state + "") == "firing",
            news,
            (AlertHistory.id + 0) <= after_id,
            AlertHistory.occurred_at > after_at,
            *upper,
        )
        parts.append(time_part)
    total = 0
    items: list[AlertHistory] = []
    for where in parts:
        total += int(await session.scalar(select(func.count()).select_from(AlertHistory).where(*where)) or 0)
        items.extend(
            (
                await session.scalars(
                    select(AlertHistory)
                    .options(selectinload(AlertHistory.rule))
                    .where(*where)
                    .order_by(*newest_first)
                    .limit(NEW_ALERT_ROWS_LIMIT)
                )
            ).all()
        )
    items.sort(key=lambda item: (as_utc(item.occurred_at), item.id), reverse=True)
    items = items[:NEW_ALERT_ROWS_LIMIT]
    targets = await resolve_alert_history_targets(session, items, perf_sample_interval_seconds)
    return NewFired(total=total, rows=[(item, targets[item.id]) for item in items])


# 新しい重大アラームの区間の id と時刻（``marks``）を返す数の上限。行（``rows``）より多く返し、画面が遡った幅の中で
# 見た区間を id で除けるようにする（行に入らなかった区間を数え続けないため）。
NEW_ALARM_MARKS_LIMIT = 500


@dataclass(frozen=True)
class NewRedAlarms:
    total: int
    rows: list[VCenterAlarmInterval]
    # (区間の id, 初めて見た時刻) を新しい順に上限まで
    marks: list[tuple[uuid.UUID, datetime]]


async def read_new_red_alarms(session: AsyncSession, after: datetime, *, upto: datetime) -> NewRedAlarms:
    """基準の時刻より後に初めて見えた、開いている重大のアラームの区間。

    基準ちょうどの区間は含めない（排他の境界）。区間の ``first_seen_at`` は保存の直前の時刻で、2 台の vCenter の
    保存が並ぶと、基準より前の時刻の区間が後から確定することがある。画面はそれを拾うため基準を少し遡らせて渡し、
    重複は区間の id で除く。そのため行（上限 ``NEW_ALERT_ROWS_LIMIT``）とは別に、区間の id と時刻を
    ``NEW_ALARM_MARKS_LIMIT`` まで返す。
    警告から重大に上がった区間は ``first_seen_at`` が動かないので含まない。
    同じ応答で返す基準 ``upto``（``latest_alarm_seen_at``）を先に読んで渡し、``first_seen_at`` がそれ以下の区間だけを
    返す（基準を読んだ後に見えた区間は、次の問い合わせで返す。区切らないと、次の問い合わせでもう一度数える）。
    ``last_seen_at`` は常に ``first_seen_at`` 以上なので、``last_seen_at > after`` を足しても結果は変わらず、
    その索引（``ix_vcenter_alarm_intervals_last_seen_at``）で引ける（全タブから 60 秒ごとに呼ばれる）。
    """
    model = VCenterAlarmInterval
    where = (
        model.last_seen_at > after,
        model.first_seen_at > after,
        model.first_seen_at <= upto,
        model.ended_at.is_(None),
        model.last_severity == "red",
    )
    total = await session.scalar(select(func.count()).select_from(model).where(*where))
    rows = list(
        (
            await session.scalars(
                select(model).where(*where).order_by(model.first_seen_at.desc(), model.id).limit(NEW_ALERT_ROWS_LIMIT)
            )
        ).all()
    )
    marks = [
        (row_id, as_utc(seen))
        for row_id, seen in (
            await session.execute(
                select(model.id, model.first_seen_at)
                .where(*where)
                .order_by(model.first_seen_at.desc(), model.id)
                .limit(NEW_ALARM_MARKS_LIMIT)
            )
        ).all()
    ]
    return NewRedAlarms(total=int(total or 0), rows=rows, marks=marks)
