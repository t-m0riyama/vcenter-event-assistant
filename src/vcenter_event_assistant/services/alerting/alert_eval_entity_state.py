"""状態のアラート（``rule_type: "entity_state"``）の評価（Issue #576 の計画書 2.3・2.6）。

対象と条件の組ごとに 1 行を持つ。判定は ``entity_state_alert_source`` が、該当・非該当・不明の 3 つで返す。時刻の差・NTP・
届かないマウント・センサー（段の黄 → 赤を含む）は、発火も解消も **2 回続けた観測**で同じ判定になってから行う。証明書とライセンスの期限は、日付を読めれば 1 回で
決め、段（近い → 切れた）が進んだらもう一度知らせる。例外は、日付の無いホストの証明書の該当と、ライセンスの解消・段の戻り。
不明では何も変えず、続けば ``stale`` にする。例外はセンサーで、``stale`` の間に、読めた範囲に該当が無ければ段を消し、次の該当を
もう一度知らせる（状態の分からないセンサーが残るホストは、解消できないため）。行は ``notify_rules`` の関数だけで変える（版の比較をすり抜けないため）。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from time import perf_counter
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import AlertRule, AlertState
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting import notification_outbox
from vcenter_event_assistant.services.alerting.alert_entity_resolution import IN_CHUNK_SIZE, chunks
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    AlertEvaluationDeps,
    as_utc,
    entity_condition_context_key,
)
from vcenter_event_assistant.services.alerting.notify_rules import (
    FiringCandidate,
    close_rows_silently,
    register_closing,
    register_firings,
    stale_already_notified,
    write_state,
)
from vcenter_event_assistant.services.entity_state_alert_source import ConditionState, Unit, read_host_conditions
from vcenter_event_assistant.services.entity_state_judgement import (
    EXPIRY_CONDITIONS,
    EXPIRY_STAGES,
    DEFAULT_SENSOR_LEVEL,
    LICENSE_CONDITION,
    MOUNT_CONDITION,
    SENSOR_CONDITION,
    SENSOR_STAGES,
    STATE_CONDITIONS,
    SensorStage,
    StateJudgement,
    is_expiry_days,
)
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

# 元の値は同期の間隔（既定 600 秒）でしか変わらないので、評価のジョブ（既定 60 秒）のたびには評価しない。
EVALUATION_INTERVAL = timedelta(seconds=600)
# 判定できない時間が、観測の間隔のこの倍だけ続いたら ``stale`` にする（既定 30 分）。
_STALE_INTERVALS = 3
# 段の変化の 1 回目の ``candidate_since`` に足す印。解消の 1 回目（観測の時刻そのもの）と見分ける（``_is_stage_candidate``）。
_STAGE_CANDIDATE_MARK = timedelta(microseconds=1)
# 不明の時間は、起動より前にさかのぼって数えない。止まっていた間は判定していないだけで、読めなかったのではない。
_PROCESS_STARTED_AT = datetime.now(timezone.utc)
# ルールの ID →（版、評価を終えた時刻）。``AlertEvaluator`` は毎回作り直されるので、ここに持つ。
_last_evaluations: dict[int, tuple[UUID, datetime]] = {}

_LABELS = {
    "time_skew": "ホストの時刻のずれ",
    "ntp_no_servers": "NTP サーバーの設定なし",
    "ntp_not_running": "NTP サービスの停止",
    MOUNT_CONDITION: "届かないマウント",
    SENSOR_CONDITION: "センサーの異常",
    "host_certificate": "ホストの証明書の期限",
    "vcenter_certificate": "vCenter の証明書の期限",
    LICENSE_CONDITION: "ライセンスの期限",
}
# ``stale`` の理由の後半。同期が止まったとは限らないので、ほかの場合があることを書く。
_STALE_NOTES = {
    "time_skew": "時刻の差がしきい値に近く判定できない場合を含みます",
    "ntp_no_servers": "NTP の設定を読めない場合を含みます",
    "ntp_not_running": "NTP の設定を読めない場合を含みます",
    MOUNT_CONDITION: "vCenter のマウントの記録が 1 件も無い場合を含みます",
    **dict.fromkeys(EXPIRY_CONDITIONS, "期限を読めない場合を含みます"),
    SENSOR_CONDITION: "センサーの情報が返らない場合や、状態の分からないセンサーがある場合を含みます",
}
_SENSOR_KIND_LABELS: dict[str | None, str] = {
    "fan": "ファン", "power": "電源", "temperature": "温度", "voltage": "電圧", "other": "その他（other）", "processor": "プロセッサ",
    "memory": "メモリ", "storage": "ストレージ", "systemBoard": "システムボード", "battery": "バッテリー", "bios": "BIOS",
    "cable": "ケーブル", "watchdog": "ウォッチドッグ", "cpu": "CPU", None: "ほかの種類",
}
# 段の順。後ろほど進んでいる。1 つの条件の段は、どちらか片方の並びだけを使う。
_STAGE_RANKS: dict[str, int] = {stage: rank for stages in (EXPIRY_STAGES, SENSOR_STAGES) for rank, stage in enumerate(stages, 1)}
_MAX_LICENSES_IN_TEXT = 10
_ASSIGNEE_KINDS = {"host": "ホスト ", "cluster": "クラスタ "}


def _conditions(rule: AlertRule) -> list[str]:
    """ルールの条件のうち、この版で判定できるもの。API は断るが、版を戻したときなどに残りうる。"""
    raw = rule.config.get("conditions")
    stored = raw if isinstance(raw, list) else []
    known = [name for name in STATE_CONDITIONS if name in stored]
    if not known or len(known) < len(stored):
        logger.warning("entity_state rule has conditions that cannot be judged rule_id=%s", rule.id)
    return known


def _expiry_days(rule: AlertRule, settings: Settings) -> int:
    """期限の何日前から知らせるか。省略と、API が断る前に入った使えない値は、設定の値。"""
    days = rule.config.get("expiry_days", settings.inventory_state_expiry_warn_days)
    if is_expiry_days(days):
        return days
    logger.warning("entity_state rule has unusable expiry_days; using the setting rule_id=%s", rule.id)
    return settings.inventory_state_expiry_warn_days


def _sensor_level(rule: AlertRule) -> SensorStage:
    """センサーのどの重さから知らせるか。省略と、API が断る前に入った使えない値は、赤だけ。"""
    raw = rule.config.get("sensor_level", DEFAULT_SENSOR_LEVEL)
    for level in SENSOR_STAGES:
        if raw == level:
            return level
    logger.warning("entity_state rule has unusable sensor_level; using the default rule_id=%s", rule.id)
    return DEFAULT_SENSOR_LEVEL


def _max_ages(settings: Settings) -> tuple[timedelta, timedelta]:
    """（VM とホストの同期、マウントのジョブ）の、不明を ``stale`` にするまでの時間。

    観測の間隔が評価の間隔より短くても、評価の間隔で数える。評価の 1 回だけの不明で ``stale`` にしないため。
    """
    sync, mount = (
        _STALE_INTERVALS * max(timedelta(seconds=seconds), EVALUATION_INTERVAL)
        for seconds in (settings.inventory_sync_interval_seconds, settings.storage_mount_interval_seconds)
    )
    return sync, mount


def _utc_text(at: datetime | None) -> str:
    return f"{as_utc(at):%Y-%m-%d %H:%M:%S} UTC" if at is not None else "分かりません"


def _condition_text(condition: str) -> str:
    return f"条件: {_LABELS[condition]}（{condition}）"


def _expiry_text(condition: str, seen: ConditionState, days: int) -> str:
    """期限の本文。解消は、期限が延びたときのほか、日数の設定を減らしたときにも起きるので、延びたとは書かない。"""
    assert seen.expiry is not None
    expires_at, left = seen.expiry.expires_at, seen.expiry.days_left
    if seen.expiry.stage == "expired":
        text = "期限が切れています"
    else:
        text = "期限が近づいています" if seen.expiry.stage else "期限が近い状態ではなくなりました"
        if seen.expiry.stage is None or left is not None:  # vCenter の判定だけで決めたときは、日数を使っていない
            text += f"（{'残り 1 日未満。' if left == 0 else '' if left is None else f'残り {left} 日。'}しきい値 {days} 日）"
    if expires_at is not None:
        text += f"\n期限: {_utc_text(expires_at)}"
    else:
        # 期限の無いライセンスか、notAfter が無く vCenter の判定だけがあるホストの証明書。
        text += "\n期限: 不明（vCenter の判定）" if seen.expiry.stage else "\n期限: なし"
    if seen.licenses:
        names = [f"{item.name or '名前を読めません'}{'（評価版）' if item.evaluation else ''}" for item in seen.licenses]
        kind, assignee = seen.assignee_kind, seen.assignee or "名前を読めません"
        text += f"\nライセンス: {names[0]}"
        text += f"\n割り当て先: {'vCenter' if kind == 'vcenter' else _ASSIGNEE_KINDS.get(kind or '', '') + assignee}"
        others = list(zip(names, seen.licenses, strict=True))[1:]
        if others:
            text += "\n同じ割り当て先で、期限が近いか切れたライセンス:"
            text += "".join(f"\n- {name}（期限: {_utc_text(item.expires_at)}）" for name, item in others[:_MAX_LICENSES_IN_TEXT])
            if len(others) > _MAX_LICENSES_IN_TEXT:
                text += f"\n- ほか {len(others) - _MAX_LICENSES_IN_TEXT} 件"
    if condition == "vcenter_certificate":
        text += "\n接続の相手の証明書です。間に負荷分散装置などがあれば、その証明書かもしれません"
    return text


def _sensor_text(seen: ConditionState, level: SensorStage) -> str:
    """センサーの本文。名前にはシリアル番号が入りうるので、種類と件数だけを書く。

    非該当は、直ったときのほか、そのセンサーが記録から消えたときにも起きるので、直ったとは書かない。
    """
    counts = seen.sensors
    if seen.judgement is not StateJudgement.MET:
        return f"{'赤' if level == 'red' else '黄か赤'}のセンサーとハードウェアの状態は、記録にありません"
    totals = [f"{name}が {total} 件" for name, total in (("赤", counts.red), ("黄", counts.yellow if level == "yellow" else 0)) if total]
    text = f"センサーとハードウェアの状態のうち、{'、'.join(totals)}あります"
    text += "\n種類: " + "、".join(
        f"{_SENSOR_KIND_LABELS[kind]}{'（ハードウェアの状態）' if hardware else ' '}{total} 件" for hardware, kind, total in counts.kinds
    )
    if counts.unknown:
        text += f"\n状態の分からないセンサーが {counts.unknown} 件あります。この状態が残る間は、回復を知らせられません"
    return text


def _details(condition: str, seen: ConditionState, expiry_days: int, sensor_level: SensorStage) -> str:
    """発火と解消の本文。NTP のサーバー名・データストア名・センサーの名前は、読み取りの側が渡さない。"""
    met = seen.judgement is StateJudgement.MET
    if condition in EXPIRY_CONDITIONS:
        text = _expiry_text(condition, seen, expiry_days)
    elif condition == SENSOR_CONDITION:
        text = _sensor_text(seen, sensor_level)
    elif condition == "time_skew":
        text = "ホストの時刻が vCenter とずれています" if met else "ホストの時刻のずれは、しきい値以内に戻りました"
        if seen.skew_seconds is not None:
            size = f"{abs(seen.skew_seconds):.2f} 秒"
            text = (
                f"ホストの時刻が vCenter より {size}{'進んで' if seen.skew_seconds > 0 else '遅れて'}います" if met
                else f"ホストの時刻と vCenter の差は {size}です"
            )
        if seen.threshold_seconds is not None:
            text += f"（しきい値 {seen.threshold_seconds} 秒）"
    elif condition == "ntp_no_servers":
        text = "NTP サーバーが設定されていません" if met else "NTP サーバーの設定があるか、PTP で時刻を合わせています"
    elif condition == "ntp_not_running":
        text = (
            "NTP サーバーの設定はありますが、NTP のサービスが動いていません" if met
            else "NTP のサービスが止まっている状態ではなくなりました"
        )
    else:
        text = (
            f"マウントしているのに届かないデータストアが {seen.inaccessible_mounts} 件あります" if met
            else "届かないデータストアはありません"
        )
    return f"{_condition_text(condition)}\n{text}\n確かめた時刻: {_utc_text(seen.observed_at)}"


async def _read_states(session: AsyncSession, rule: AlertRule, keys: list[str]) -> dict[str, AlertState]:
    """解消していない行の全部と、``keys`` の行。解消した行は通知履歴の保持期間まで残るので、全部は読まない。"""
    rows = await session.scalars(
        select(AlertState).where(AlertState.rule_id == rule.id, AlertState.state != "resolved").order_by(AlertState.id)
    )
    states = {row.context_key: row for row in rows}
    for batch in chunks([key for key in keys if key not in states], IN_CHUNK_SIZE):
        rows = await session.scalars(
            select(AlertState).where(AlertState.rule_id == rule.id, AlertState.context_key.in_(batch))
        )
        states.update((row.context_key, row) for row in rows)
    return states


async def _write_changes(session: AsyncSession, state: AlertState, values: Mapping[str, Any]) -> None:
    """変わる列があるときだけ行を変える。"""
    def same(old: Any, new: Any) -> bool:
        return (as_utc(old) if isinstance(old, datetime) else old) == new

    changed = {name: value for name, value in values.items() if not same(getattr(state, name), value)}
    if changed:
        await write_state(session, state, changed)


def _is_next_observation(state: AlertState, seen: ConditionState) -> bool:
    """``candidate_since`` の観測より新しい観測か。

    マウントの行の無いホストは、ホストが残っていることも、``candidate_since`` より後の同期で確かめる。マウントのジョブは
    同期より間隔が短く、ホストが消えたことを先に知るので、確かめずに解消すると、消えたホストの回復を知らせてしまう。
    """
    assert state.candidate_since is not None and seen.observed_at is not None
    since = as_utc(state.candidate_since)
    return seen.observed_at > since and (seen.host_seen_at is None or seen.host_seen_at > since)


def _is_stage_candidate(state: AlertState) -> bool:
    """``candidate_since`` が、段の変化の 1 回目か（解消の 1 回目ではなく）。

    同じ列を使うので、段の変化では観測の時刻より ``_STAGE_CANDIDATE_MARK`` だけ後の時刻を入れる。1 回目を記録したときは
    ``last_judged_at`` も同じ観測の時刻にし、不明ではどちらも変えず、ほかの判定では ``candidate_since`` を消すか入れ直す。
    """
    return (
        state.candidate_since is not None and state.last_judged_at is not None
        and as_utc(state.candidate_since) > as_utc(state.last_judged_at)
    )


def _is_before_the_record(state: AlertState, seen: ConditionState) -> bool:
    """行を最後に判定した後に、マウントの記録をやり直したか（vCenter の入れ替わり）。

    やり直すと行が全部消え、読めなかったマウントには持ち越す行が無い。直ったのか読めないだけなのかを、分けられない。
    見るのは回復を知らせうる行だけ。``pending`` に掛けると、最初に成功した読み取りだけで作った行が、
    入れ替わりが無くても当たる（判定は読み始め、記録の始まりは読み終わりの時刻なので）。
    """
    return (
        state.state in ("firing", "stale") and seen.recorded_since is not None
        and seen.recorded_since >= as_utc(state.last_judged_at or state.fired_at)
    )


def _stage_advanced(before: str | None, after: str | None) -> bool:
    """知らせた段（``stale`` の間は最後の段）より進んだか。"""
    return _STAGE_RANKS.get(after or "", 0) > _STAGE_RANKS.get(before or "", 0)


def _is_below_level(state: AlertState, level: SensorStage) -> bool:
    """センサーの行の段が、ルールの重さより軽いか。重さを黄から赤に変えた後の、黄の行。"""
    return (
        state.condition == SENSOR_CONDITION and state.stage in SENSOR_STAGES
        and _STAGE_RANKS[state.stage] < _STAGE_RANKS[level]
    )


def _label(seen: ConditionState, entity_name: str | None) -> str:
    """件名などに出す表記。moid の無い対象は、割り当て先の名前か vCenter の名前だけにする。"""
    assignee = seen.assignee if seen.assignee_kind != "vcenter" else None
    name = entity_name or seen.entity_moid or assignee
    return f"{name}（{seen.vcenter_name}）" if name else seen.vcenter_name


async def evaluate_entity_state_rule(deps: AlertEvaluationDeps, rule: AlertRule) -> tuple[int, int]:
    """1 件のルールを評価し、知らせた発火の数と、解消した数（知らせずに解消したものを含む）を返す。"""
    now = notification_outbox.utc_now()
    revision, evaluated_at = _last_evaluations.get(rule.id, (None, now))
    # 時計を戻したとき（経過が負）は、追いつくまで待たない。
    if revision == rule.revision and timedelta(0) <= now - evaluated_at < EVALUATION_INTERVAL:
        return 0, 0
    started = perf_counter()
    async with session_scope(settings=deps.settings) as session:
        units, firings, resolutions = await _evaluate(deps, session, rule, now)
    # 確定した後に進める。失敗した回は、次の評価のジョブでやり直す。
    _last_evaluations[rule.id] = (rule.revision, now)
    logger.info(
        "entity state alerts evaluated rule_id=%s units=%d firings=%d resolutions=%d elapsed_ms=%d",
        rule.id, units, firings, resolutions, (perf_counter() - started) * 1000,
    )
    return firings, resolutions


async def _evaluate(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, now: datetime,
) -> tuple[int, int, int]:
    sync_max_age, mount_max_age = _max_ages(deps.settings)
    expiry_days, sensor_level = _expiry_days(rule, deps.settings), _sensor_level(rule)
    found, unread_licenses = await read_host_conditions(
        session, deps.settings, _conditions(rule), now=now, sync_max_age=sync_max_age, mount_max_age=mount_max_age,
        expiry_days=expiry_days, sensor_level=sensor_level,
    )
    units: dict[str, tuple[Unit, ConditionState]] = {
        entity_condition_context_key(*unit): (unit, seen) for unit, seen in found.items()
    }
    states = await _read_states(
        session, rule, [key for key, (_, seen) in units.items() if seen.judgement is StateJudgement.MET],
    )
    firing: list[FiringCandidate] = []
    going_stale: list[tuple[AlertState, str, timedelta, datetime | None]] = []

    def keep_unknown(state: AlertState, condition: str, last_expiry: datetime | None = None) -> None:
        # ``pending`` には期限を付けない。付けると、時々しか読めないホストが、該当し続けても発火しなくなる。
        if state.state == "firing":
            limit = mount_max_age if condition == MOUNT_CONDITION else sync_max_age
            since = max(as_utc(state.last_judged_at or state.fired_at), _PROCESS_STARTED_AT)
            if now - since >= limit:
                going_stale.append((state, condition, limit, last_expiry))

    # 判定の対象から外れた行を、先に知らせずに解消する。後にすると、不明として ``stale`` を知らせてしまう。
    # 種類を変えたルールに残った、対象を列に持たない行もここで閉じる。
    gone: list[AlertState] = []
    for state in [state for key, state in states.items() if key not in units]:
        removed_hosts = unread_licenses.get(state.vcenter_id) if state.vcenter_id else None
        if state.condition == LICENSE_CONDITION and removed_hosts is not None and state.entity_moid not in removed_hosts:
            keep_unknown(state, LICENSE_CONDITION)  # 一覧がそろっていないので、割り当てが外れたのかは分からない
        else:
            gone.append(state)
    # 重さを黄から赤に変えたときの黄の行も、条件から外したときと同じく閉じる。``pending`` は、今回が赤でも閉じ、下で 1 回目から
    # 数え直す（黄の 1 回目を、赤の 1 回目にしないため）。発火中で今回が赤なら、段の進みとして扱う。
    gone += [
        state for key, state in states.items()
        if key in units and _is_below_level(state, sensor_level)
        and (state.state == "pending" or units[key][1].judgement is not StateJudgement.MET)
    ]
    resolutions = await close_rows_silently(deps, session, rule, gone)

    for key, (unit, seen) in units.items():
        existing = states.get(key)
        if existing is None and seen.judgement is not StateJudgement.MET:
            continue
        vcenter_id, _, condition, _ = unit
        state = existing or AlertState(rule_id=rule.id, context_key=key, vcenter_id=vcenter_id, condition=condition)
        name = (seen.entity_name or state.entity_name) if seen.entity_moid else None
        label = _label(seen, name)
        if seen.judgement is StateJudgement.UNKNOWN or _is_before_the_record(state, seen):
            keep_unknown(state, condition, seen.last_expiry)
            if state.state == "stale" and seen.absent and not _is_before_the_record(state, seen):
                # 次の該当が、段の進みとして知らせる対象になる。1 回の観測で決めてよいのは、もう ``stale`` を知らせていて、
                # 発火には 2 回続けた該当が別に要るため。誤っても、増えるのは発火の 1 通だけで、回復にはならない。
                await _write_changes(session, state, {"stage": None})
            continue

        # 期限は時刻が進むだけで揺れないので、1 回の観測で決める。例外は 2 つ。ホストの証明書の日付が無く、vCenter の
        # 判定だけで該当にしたとき（日数の基準が違うので、日付が 1 回欠けただけで発火しないように）と、ライセンスの
        # 解消と段の戻り（中身や一部の割り当てが欠けて返ると、切れたものが消えたように見えるので）。
        is_expiry = condition in EXPIRY_CONDITIONS
        stage = seen.expiry.stage if seen.expiry else seen.stage
        met_at_once = is_expiry and seen.expiry is not None and seen.expiry.expires_at is not None
        resolved_at_once = is_expiry and condition != LICENSE_CONDITION
        observed = {
            "last_judged_at": seen.observed_at, "entity_moid": seen.entity_moid, "entity_name": name,
            "resource_label": label, "stage": stage,
        }
        context = {"resource_label": label, "details": _details(condition, seen, expiry_days, sensor_level)}
        if seen.judgement is StateJudgement.MET:
            advanced = _stage_advanced(state.stage, stage)
            stage_at_once = met_at_once and (advanced or condition != LICENSE_CONDITION)
            # 1 回目の観測。段が進むほうは通知になるので、センサーでは、解消の 1 回目を段の変化の 1 回目に数えない（「黄で
            # 発火中 → 非該当 1 回 → 赤 1 回」で知らせないため）。
            first = state.candidate_since
            if condition == SENSOR_CONDITION and advanced and not _is_stage_candidate(state):
                first = None
            confirmed = first is not None and _is_next_observation(state, seen)
            # 読めないものが残る回は、重いものが無くなった証拠にはならない。進むほうは、読めたものだけで決まる。センサーでは、
            # 状態の分からない要素だけなら戻す（戻さないと、それが残るホストで、2 回目からの赤を知らせられないため）。
            doubtful = seen.partly_unknown and not advanced
            if (
                state.state in ("firing", "stale") and stage != state.stage and not stage_at_once
                and (doubtful or not confirmed)
            ):
                # 1 回目では、段を進めも戻しもしない（戻すと、読めたときに「切れた」をもう一度知らせてしまう）。読めない
                # ライセンスや、返らなかったセンサーが残る回は、段の戻りの 1 回目にも数えない。
                assert seen.observed_at is not None
                since = as_utc(first) if first else seen.observed_at + _STAGE_CANDIDATE_MARK
                await _write_changes(session, state, {
                    **observed, "state": "firing", "stage": state.stage,
                    "candidate_since": None if doubtful else since,
                })
            elif state.state in ("firing", "stale") and advanced:
                # 発火の時刻も進める。履歴・タイムライン・スナップショットの時刻になるため。``stale`` の間に進んだときも、
                # まだ知らせていないので知らせる。
                firing.append(FiringCandidate(
                    state, "stage", {**observed, "fired_at": now, "candidate_since": None}, context,
                ))
            elif state.state in ("firing", "stale"):
                # ``stale`` から戻るときは知らせない。同期が止まるたびに、ホストの数だけ 2 通ずつ出るのを避ける。
                await _write_changes(session, state, {**observed, "state": "firing", "candidate_since": None})
            elif state.state != "pending" and not met_at_once:
                # 1 回目の観測。発火の時刻はまだ無いので、観測の時刻を仮に入れる（列は NULL を許さない）。
                await write_state(session, state, {
                    **observed, "state": "pending", "fired_at": seen.observed_at, "candidate_since": seen.observed_at,
                    "resolved_at": None,
                })
            elif met_at_once or _is_next_observation(state, seen):
                firing.append(FiringCandidate(
                    state, "new", {**observed, "fired_at": now, "candidate_since": None}, context,
                ))
        elif state.state == "pending":
            await write_state(session, state, {
                **observed, "state": "resolved", "resolved_at": now, "candidate_since": None,
            })
        elif state.state in ("firing", "stale"):
            # 解消するまでは段を変えない（消すと、該当に戻ったときに、段が進んだとみなしてもう一度知らせてしまう）。
            if (state.candidate_since is None or _is_stage_candidate(state)) and not resolved_at_once:
                await write_state(session, state, {
                    **observed, "stage": state.stage, "candidate_since": seen.observed_at,
                })
            elif resolved_at_once or _is_next_observation(state, seen):
                resolutions += 1
                await register_closing(
                    deps, session, rule, state, to="resolved", extra_context=context,
                    values={**observed, "candidate_since": None},
                )
            else:
                await _write_changes(session, state, {**observed, "stage": state.stage})
    notified = await stale_already_notified(
        session, rule.id, [state for state, _, _, _ in going_stale], batch_size=IN_CHUNK_SIZE,
    )
    for state, condition, limit, last_expiry in going_stale:
        if state.context_key in notified:
            # 同じ発火の中の 2 回目から。読めたり読めなかったりするホストで、繰り返し知らせない。
            await write_state(session, state, {"state": "stale", "candidate_since": None})
        else:
            await _to_stale(deps, session, rule, state, condition, limit, _last_expiry_text(condition, last_expiry, now))
    return len(units), await register_firings(deps, session, rule, firing), resolutions


def _last_expiry_text(condition: str, at: datetime | None, now: datetime) -> str:
    """読めない間に切れても「切れた」とは知らせない（替えたのかもしれない）ので、``stale`` の本文に期限を書く。"""
    if condition not in EXPIRY_CONDITIONS:
        return ""
    if at is None:
        return "\n最後に読めた期限: 記録に残っていません"
    return f"\n最後に読めた期限: {_utc_text(at)}{'（過ぎています）' if at < now else ''}"


async def _to_stale(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, state: AlertState, condition: str,
    limit: timedelta, note: str,
) -> None:
    minutes = round(limit / timedelta(minutes=1))
    await register_closing(
        deps, session, rule, state, to="stale", values={"candidate_since": None},
        extra_context={
            "resource_label": state.resource_label,
            "stale_reason": f"{minutes} 分以上、状態を判定できていません。{_STALE_NOTES[condition]}",
            "details": f"{_condition_text(condition)}\n最後に判定できた観測: {_utc_text(state.last_judged_at)}{note}",
        },
    )
