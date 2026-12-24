"""状態のアラート（Issue #576 の計画書 2.3 の ③）の、状態の記録の読み取りと判定。

``services.alerting`` は状態の表を読めない決まりなので（``tests/test_storage_nfs_not_exported.py``）、評価に要る項目だけを
ここで読む。返すのは判定・時刻・対象の名前・差の秒数・数・期限と、ライセンスの名前・評価版か・割り当て先、センサーの決まった
種類だけで、**NTP のサーバー名、データストア名、ライセンスの要素の ID と ``editionKey``、センサーの名前と ID は返さない**。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import (
    InventoryEntityState,
    InventoryObject,
    InventoryStorageSyncState,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.services.entity_state import VCENTER_MOID
from vcenter_event_assistant.services.entity_state_judgement import (
    EXPIRY_CONDITIONS,
    LICENSE_CONDITION,
    MOUNT_CONDITION,
    SENSOR_CONDITION,
    SENSOR_STAGES,
    TIME_CONDITIONS,
    ExpiryJudgement,
    SensorStage,
    StateJudgement,
    count_field,
    flag_field,
    expiry_date,
    judge_expiry,
    judge_mount_inaccessible,
    judge_ntp_no_servers,
    judge_ntp_not_running,
    judge_sensors,
    judge_time_skew,
    text_field,
)
from vcenter_event_assistant.services.state_recording import inventory_state_enabled, storage_mount_enabled
from vcenter_event_assistant.settings import Settings

# 条件ごとの、判定に使うキーと関数。
_TIME_JUDGES = {
    "time_skew": ("host.time", judge_time_skew),
    "ntp_no_servers": ("host.ntp", judge_ntp_no_servers),
    "ntp_not_running": ("host.ntp", judge_ntp_not_running),
}
_EXPIRY_KEYS = {
    "host_certificate": "host.certificate",
    "vcenter_certificate": "vcenter.certificate",
    LICENSE_CONDITION: "vcenter.license",
}
_LICENSES_KEY = "vcenter.licenses"  # ライセンスの割り当ての一覧を読めたかの印（件数の要約）
# 同じ割り当て先の 2 件目からに、収集が付ける。名前の順番で、同じライセンスの印ではない（増減で別のライセンスに移る）。
_DUPLICATE_SUFFIX = re.compile(r"#\d+$")
# 通知に出してよいセンサーの種類（pyVmomi の ``vim.host.NumericSensorInfo.SensorType`` の列挙値）。``sensorType`` は文字列なので
# 列挙値に無い値も記録に入る。何が書かれているか分からないので、ほかはまとめて数える。
SENSOR_KINDS = frozenset({
    "fan", "power", "temperature", "voltage", "other", "processor", "memory", "storage", "systemBoard", "battery", "bios",
    "cable", "watchdog",
})
HARDWARE_KINDS = frozenset({"memory", "cpu", "storage"})  # 収集が付ける、ハードウェアの状態の分類


@dataclass(frozen=True)
class LicenseText:
    """通知に書く、1 つのライセンス。"""

    name: str | None
    evaluation: bool
    expires_at: datetime | None


@dataclass(frozen=True)
class SensorCounts:
    """1 台のホストの、センサー（``host.sensor``）とハードウェアの状態（``host.hardware_status``）の数。"""

    # 今回読めた要素。
    red: int = 0
    yellow: int = 0
    green: int = 0
    # 状態の分からない要素と、持ち越した要素。``carried`` は、そのうち持ち越したものだけ。
    unknown: int = 0
    carried: int = 0
    # 指定した重さ以上の要素の種類と数。種類は（ハードウェアの状態か、種類の ID）で、決まった種類でなければ ID は None。
    kinds: tuple[tuple[bool, str | None, int], ...] = ()


@dataclass(frozen=True)
class ConditionState:
    """1 つの対象の、1 つの条件の判定。"""

    vcenter_name: str
    # 対象の moid と名前。vCenter 単位の期限と、moid の分からないライセンスの割り当て先では、どちらも None。
    entity_moid: str | None
    entity_name: str | None
    judgement: StateJudgement
    # 判定に使った観測の時刻。不明のときは None。
    observed_at: datetime | None = None
    # マウントの行が 0 件のホストだけ: ホストが残っていると確かめた同期の時刻。
    host_seen_at: datetime | None = None
    # マウントとセンサーの非該当と、``absent`` のときだけ: 読めていないものがあるかもしれないときの、記録を始めた（やり直した）
    # 時刻。これより前に判定した行の回復の証拠にはならない。
    recorded_since: datetime | None = None
    skew_seconds: float | None = None
    threshold_seconds: int | None = None
    inaccessible_mounts: int = 0
    expiry: ExpiryJudgement | None = None
    # 最後に読めた期限。持ち越した値と古い値からも取る（判定には使わない）。ライセンスは最も早いもので、読めない値で
    # 書き直されたものが 1 つでもあれば None（残るほかのライセンスの期限を、それと取り違えないため）。
    last_expiry: datetime | None = None
    # ライセンスだけ: 割り当て先の種類（host・cluster・vcenter・other）と名前、該当するライセンス（期限の早い順。
    # 該当が無ければ、最も早く切れる 1 つ）。
    assignee_kind: str | None = None
    assignee: str | None = None
    licenses: tuple[LicenseText, ...] = ()
    # センサーだけ: 該当のうち最も重い段と、数。
    stage: SensorStage | None = None
    sensors: SensorCounts = SensorCounts()
    # センサーの不明だけ: 分からないのは状態の分からない要素だけで、全部の要素が今回返り、その中に該当が無い。
    absent: bool = False
    # ライセンス: 同じ割り当て先に、不明のものが残っている。センサー: 今回返らなかったか、記録しなかった要素がある（状態の
    # 分からない要素は数えない）。該当のときも入る。
    partly_unknown: bool = False


# 鍵の元: (vCenter, 状態の行の moid, 条件の ID, ライセンスの割り当て先の ID)。割り当て先の種類は回によって分からないことがある
# ので、ライセンスの moid はいつも vCenter 単位のもの（ServiceInstance）にし、鍵が変わらないようにする。
Unit = tuple[UUID, str, str, str | None]


class Conditions(NamedTuple):
    units: dict[Unit, ConditionState]
    # ライセンスの割り当ての一覧がそろっていない vCenter → 消えたホストの moid。``units`` に無い割り当ても、消えたホストの
    # もののほかは、外れたとは限らない（不明）。
    unread_licenses: dict[UUID, set[str]]


async def read_host_conditions(
    session: AsyncSession, settings: Settings, conditions: Collection[str], *,
    now: datetime, sync_max_age: timedelta, mount_max_age: timedelta, expiry_days: int,
    sensor_level: SensorStage,
) -> Conditions:
    """判定の対象になっている、対象（ホスト、vCenter、ライセンスの割り当て先）と条件の組の全部を返す。

    **返さない組は、対象から外れている**: vCenter が無い・無効、記録を設定で止めた、``conditions`` に無い、ホストが
    消えた、ライセンスの割り当てが外れた。値を読めないだけの組は「不明」で返すので、呼ぶ側は、返らない組を（不明と
    分けて）解消できる。例外はライセンスで、割り当ての一覧がそろっていない vCenter を ``unread_licenses`` で返す。

    ``sync_max_age``（VM とホストの同期）と ``mount_max_age``（マウントのジョブ）は、観測が古すぎて「不明」とする長さ。
    止まると、古い値がそのまま残るためである。``expiry_days`` は、期限の何日前から「近い」とするか。
    ``sensor_level`` は、センサーのどの重さから該当とするか。
    """
    def fresh(at: datetime | None, limit: timedelta) -> bool:
        return at is not None and now - as_utc(at) < limit

    time_conditions = [name for name in TIME_CONDITIONS if name in conditions]
    if not (inventory_state_enabled(settings) and settings.inventory_state_time_enabled):
        # 時刻と NTP だけを止める設定は、同期の記録の状態には出ない。
        time_conditions = []
    expiries = [name for name in EXPIRY_CONDITIONS if name in conditions]
    if not (inventory_state_enabled(settings) and settings.inventory_state_expiry_enabled):
        expiries = []
    mounts = MOUNT_CONDITION in conditions and storage_mount_enabled(settings)
    sensors = (
        SENSOR_CONDITION in conditions and inventory_state_enabled(settings) and settings.inventory_state_sensors_enabled
    )
    found: dict[Unit, ConditionState] = {}
    unread_licenses: dict[UUID, set[str]] = {}
    if not time_conditions and not expiries and not mounts and not sensors:
        return Conditions({}, {})
    # 同期の記録を、値より先に読む。逆だと、間に終わった同期の後で、読んだばかりの値が持ち越しに見える。時刻と NTP と期限は、
    # 観測の時刻をその値の行から取るので、間に次の回が保存されても、持ち越した値が新しい観測にはならない。
    vcenters = (await session.execute(
        select(
            VCenter.id, VCenter.name, InventorySyncState.last_started_at, InventorySyncState.last_success_at,
            InventorySyncState.state_last_started_at,
        )
        .outerjoin(InventorySyncState, InventorySyncState.vcenter_id == VCenter.id)
        .where(VCenter.is_enabled.is_(True))
        .order_by(VCenter.name)
    )).all()
    for vcenter_id, vcenter_name, seen_at, sync_success_at, state_started_at in vcenters:
        # ``last_started_at`` は失敗した同期でも進む（``state_*`` と ``mount_*`` は成功だけ）。最後の同期が失敗なら、
        # ホストが今も残っているかは分からない。
        if seen_at is None or sync_success_at is None or as_utc(sync_success_at) < as_utc(seen_at):
            seen_at = None
        live, removed = await _hosts(session, vcenter_id)

        def current(verified_at: datetime | None, started_at: datetime | None = state_started_at) -> bool:
            """最後に成功した同期で読めた、古くない値か。持ち越した値と古い値は、判定に使わない。"""
            return (
                verified_at is not None and started_at is not None and as_utc(verified_at) >= as_utc(started_at)
                and fresh(verified_at, sync_max_age)
            )

        if expiries:
            units, licenses_read = await _expiry_units(
                session, vcenter_id, vcenter_name, expiries, live=live, removed=removed, current=current, now=now,
                warn_days=expiry_days,
            )
            found.update(units)
            if not licenses_read:
                unread_licenses[vcenter_id] = removed
        if time_conditions:
            rows = await _time_rows(session, vcenter_id)
            for moid in (live.keys() | rows.keys()) - removed:
                values = rows.get(moid, {})
                for condition in time_conditions:
                    key, judge = _TIME_JUDGES[condition]
                    name, value, verified_at = values.get(key, (None, None, None))
                    if verified_at is None or not current(verified_at):
                        value = None
                    judgement = judge(value)
                    found[vcenter_id, moid, condition, None] = ConditionState(
                        vcenter_name, moid, live.get(moid) or name, judgement,
                        observed_at=None if judgement is StateJudgement.UNKNOWN else as_utc(verified_at),
                        skew_seconds=_number(value, "skew_seconds") if condition == "time_skew" else None,
                        threshold_seconds=count_field(value, "threshold_seconds") if condition == "time_skew" else None,
                    )
        if mounts:
            record, counts = await _mount_counts(session, vcenter_id)
            total = sum(count.total for count in counts.values())
            observed_at = record.started_at
            for moid in (live.keys() | counts.keys()) - removed:
                count = counts.get(moid, _MountCount(None, 0, 0, 0))
                judgement = StateJudgement.UNKNOWN
                # 記録の状態は一度成功すれば ok のままなので、最後の成功が古ければ、判定の関数を呼ばずに不明にする。
                # 行の無いホストは、消えたのかもしれない。ホストの一覧が古ければ、同じく決めない。
                if fresh(observed_at, mount_max_age) and (count.total or fresh(seen_at, sync_max_age)):
                    judgement = judge_mount_inaccessible(
                        "ok", vcenter_rows=total, inaccessible=count.inaccessible, unknown=count.unknown,
                    )
                known = judgement is not StateJudgement.UNKNOWN
                # 切断中のホストの読めなかったマウントは警告にも出ないので、行が 0 件なら警告が無くても疑う。
                doubtful = judgement is StateJudgement.NOT_MET and (record.warned or not count.total)
                found[vcenter_id, moid, MOUNT_CONDITION, None] = ConditionState(
                    vcenter_name, moid, live.get(moid) or count.name, judgement,
                    observed_at=observed_at if known else None,
                    host_seen_at=as_utc(seen_at) if known and not count.total and seen_at else None,
                    recorded_since=record.first_success_at if doubtful else None,
                    inaccessible_mounts=count.inaccessible,
                )
        if sensors:
            hosts = await _sensor_hosts(session, vcenter_id, sensor_level)
            for moid in (live.keys() | hosts.keys()) - removed:
                host = hosts.get(moid, _SensorHost())
                judgement, stage, absent = StateJudgement.UNKNOWN, None, False
                partly_unread = host.counts.carried > 0 or host.dropped != 0
                if fresh(host.started_at, sync_max_age):
                    judgement, stage = judge_sensors(
                        available=host.available, dropped=host.dropped, red=host.counts.red, yellow=host.counts.yellow,
                        green=host.counts.green, unknown=host.counts.unknown, level=sensor_level,
                    )
                    absent = (
                        judgement is StateJudgement.UNKNOWN and host.available is True and not partly_unread
                        and host.counts.yellow + host.counts.green > 0
                    )
                found[vcenter_id, moid, SENSOR_CONDITION, None] = ConditionState(
                    vcenter_name, moid, live.get(moid) or host.name, judgement,
                    observed_at=None if judgement is StateJudgement.UNKNOWN else host.started_at,
                    recorded_since=(
                        host.first_success_at
                        if (judgement is StateJudgement.NOT_MET or absent) and host.keys < len(_SENSOR_KEYS) else None
                    ),
                    stage=stage, sensors=host.counts, absent=absent, partly_unknown=partly_unread,
                )
    return Conditions(found, unread_licenses)


async def _expiry_units(
    session: AsyncSession, vcenter_id: UUID, vcenter_name: str, conditions: Collection[str], *,
    live: dict[str, str | None], removed: set[str], current: Callable[[datetime | None], bool], now: datetime,
    warn_days: int,
) -> tuple[dict[Unit, ConditionState], bool]:
    """期限の条件の組と、ライセンスの割り当ての一覧がそろっているか。

    **割り当ての行と、一覧の要約は 1 つの問い合わせで読む。** 分けると、間に vCenter の入れ替わりの保存（行を全部
    消す）が入ったとき、読めていないだけの割り当てを「外れた」とみなしてしまう。
    """
    state = InventoryEntityState
    keys = [_EXPIRY_KEYS[name] for name in conditions]
    rows = (await session.execute(
        select(state.moid, state.key, state.element, state.entity_name, state.value, state.verified_at).where(
            state.vcenter_id == vcenter_id, state.key.in_([*keys, _LICENSES_KEY]),
        )
    )).all()
    values = {(row.key, row.moid, row.element): row for row in rows}
    units: dict[Unit, ConditionState] = {}

    def judge(condition: str, row: Any) -> ExpiryJudgement:
        return judge_expiry(condition, row.value if row and current(row.verified_at) else None, now, warn_days)

    def add(condition: str, moid: str, entity_moid: str | None = None, entity_name: str | None = None) -> None:
        row = values.get((_EXPIRY_KEYS[condition], moid, ""))
        expiry = judge(condition, row)
        known = expiry.judgement is not StateJudgement.UNKNOWN
        units[vcenter_id, moid, condition, None] = ConditionState(
            vcenter_name, entity_moid, entity_name, expiry.judgement,
            observed_at=as_utc(row.verified_at) if row and known else None, expiry=expiry,
            last_expiry=expiry_date(condition, row.value) if row else None,
        )

    # 行の無い対象も「不明」で返す（vCenter の入れ替わりの後や、まだ読めていないとき）。
    if "host_certificate" in conditions:
        names = {row.moid: row.entity_name for row in rows if row.key == _EXPIRY_KEYS["host_certificate"]}
        for moid in (live.keys() | names.keys()) - removed:
            add("host_certificate", moid, moid, live.get(moid) or names.get(moid))
    if "vcenter_certificate" in conditions:
        add("vcenter_certificate", VCENTER_MOID)
    if LICENSE_CONDITION not in conditions:
        return units, True
    # ライセンスは割り当て先ごとに 1 件とし、1 つでも該当すれば該当とする。要素ごとに分けると、同じ割り当て先の
    # ライセンスが増減したときに要素が別のライセンスを指し、切れたままなのに回復を知らせてしまう。
    assignees: dict[str, list[Any]] = {}
    for row in rows:
        if row.key == _EXPIRY_KEYS[LICENSE_CONDITION]:
            assignees.setdefault(_DUPLICATE_SUFFIX.sub("", row.element), []).append(row)
    for moid, group in assignees.items():
        if moid in removed:
            continue  # 一覧を読めずに持ち越している、消えたホストの割り当て
        # 期限の早い順。期限の無いものは最後。
        judged = sorted(((judge(LICENSE_CONDITION, row), row) for row in group), key=lambda item: (
            item[0].expires_at is None, item[0].expires_at or now, text_field(item[1].value, "license_name") or "",
        ))
        by = {
            kind: [item for item in judged if item[0].judgement is kind]
            for kind in (StateJudgement.MET, StateJudgement.UNKNOWN, StateJudgement.NOT_MET)
        }
        shown = by[StateJudgement.MET] or by[StateJudgement.UNKNOWN][:1] or by[StateJudgement.NOT_MET][:1]
        expiry, first = shown[0]
        kind, name = text_field(first.value, "target"), text_field(first.value, "entity_name")
        # 割り当て先の ID は、vCenter では instance UUID になる。moid と分かるものだけを対象にし、ほかは外に出さない。
        is_moid = kind in ("host", "cluster")
        entity_name = live.get(moid) or name or None if is_moid else None
        dates = [at for row in group if (at := expiry_date(LICENSE_CONDITION, row.value))]
        lost = any(
            judge_expiry(LICENSE_CONDITION, row.value, now, warn_days).judgement is StateJudgement.UNKNOWN for row in group
        )
        units[vcenter_id, VCENTER_MOID, LICENSE_CONDITION, moid] = ConditionState(
            vcenter_name, moid if is_moid else None, entity_name, expiry.judgement,
            observed_at=None if expiry.judgement is StateJudgement.UNKNOWN else as_utc(first.verified_at), expiry=expiry,
            last_expiry=None if lost else min(dates, default=None), assignee_kind=kind,
            assignee=entity_name or moid if is_moid else name if name != moid else None,
            licenses=tuple(LicenseText(
                text_field(row.value, "license_name"), flag_field(row.value, "evaluation") is True, item.expires_at,
            ) for item, row in shown),
            partly_unknown=bool(by[StateJudgement.UNKNOWN]),
        )
    summary = values.get((_LICENSES_KEY, VCENTER_MOID, ""))
    # 記録しなかった割り当て（上限を超えた、割り当て先の ID が無い）があれば、行の無いことが、外れた証拠にならない。
    # 要約が古くてもよい。割り当ての行と必ず一緒に書かれ、行の無いことは、最後に読めた一覧で分かっている。
    return units, summary is not None and not any(count_field(summary.value, name) for name in ("dropped", "skipped"))


def _number(value: dict[str, Any] | None, field: str) -> float | None:
    raw = value.get(field) if isinstance(value, dict) else None
    return float(raw) if isinstance(raw, int | float) and not isinstance(raw, bool) else None


async def _hosts(session: AsyncSession, vcenter_id: UUID) -> tuple[dict[str, str | None], set[str]]:
    """（残っているホストの名前、消えたホストの moid）。どちらにも無いホストは、まだ関係の同期が見ていない。"""
    rows = await session.execute(
        select(InventoryObject.moid, InventoryObject.name, InventoryObject.removed_at).where(
            InventoryObject.vcenter_id == vcenter_id, InventoryObject.entity_type == "HostSystem",
        )
    )
    live: dict[str, str | None] = {}
    removed: set[str] = set()
    for moid, name, removed_at in rows:
        if removed_at is None:
            live[moid] = name or None
        else:
            removed.add(moid)
    return live, removed


async def _time_rows(
    session: AsyncSession, vcenter_id: UUID,
) -> dict[str, dict[str, tuple[str | None, dict[str, Any], datetime]]]:
    """ホストごとの、キー →（名前、値、確かめた時刻）。"""
    state = InventoryEntityState
    rows = await session.execute(
        select(state.moid, state.key, state.entity_name, state.value, state.verified_at).where(
            state.vcenter_id == vcenter_id, state.key.in_(("host.time", "host.ntp")), state.element == "",
        )
    )
    hosts: dict[str, dict[str, tuple[str | None, dict[str, Any], datetime]]] = {}
    for moid, key, name, value, verified_at in rows:
        hosts.setdefault(moid, {})[key] = (name or None, value, verified_at)
    return hosts


@dataclass(frozen=True)
class _MountCount:
    name: str | None
    total: int
    inaccessible: int
    not_met: int

    @property
    def unknown(self) -> int:
        return self.total - self.inaccessible - self.not_met


@dataclass(frozen=True)
class _MountRecord:
    """マウントのジョブの記録。どれも、まだ成功していなければ None・偽。"""

    # 最後に成功した観測の読み始め。
    started_at: datetime | None = None
    first_success_at: datetime | None = None
    # 最後の読み取りに警告がある。読めなかったマウントは、前の行が無ければ行が作られず、警告だけが残る（警告の種類は
    # 分けていない）。
    warned: bool = False


async def _mount_counts(session: AsyncSession, vcenter_id: UUID) -> tuple[_MountRecord, dict[str, _MountCount]]:
    """ジョブの記録と、ホストごとのマウントの行の数。行は多いので、判定は DB の中で行う（``judge_mount_row`` と同じ条件）。

    該当と非該当だけを数え、残り（null、持ち越した行）を不明とする。**記録と行は 1 つの問い合わせで読む。** 分けると、
    間に次の回が保存されたとき、持ち越した行を前の回の基準で数え、次の回の観測とみなしてしまう。
    """
    state, sync = InventoryEntityState, InventoryStorageSyncState
    mounted, accessible = state.value["mounted"].as_boolean(), state.value["accessible"].as_boolean()
    current = state.verified_at >= sync.mount_last_started_at
    rows = (await session.execute(
        select(
            sync.mount_last_started_at, sync.mount_first_success_at, sync.mount_last_success_at,
            sync.mount_last_warning_at, state.moid, func.min(state.entity_name), func.count(state.id),
            func.sum(case((and_(current, mounted.is_(True), accessible.is_(False)), 1), else_=0)),
            func.sum(case((and_(current, or_(mounted.is_(False), accessible.is_(True))), 1), else_=0)),
        )
        .select_from(sync)
        .outerjoin(state, and_(state.vcenter_id == sync.vcenter_id, state.key == "storage.mount"))
        .where(sync.vcenter_id == vcenter_id)
        .group_by(sync.vcenter_id, state.moid)
    )).all()
    record = _MountRecord()
    counts: dict[str, _MountCount] = {}
    for started_at, first_at, success_at, warning_at, moid, name, total, met, not_met in rows:
        # 記録の列は、どの行も同じ。
        record = _MountRecord(
            as_utc(started_at) if started_at else None,
            as_utc(first_at) if first_at else None,
            warning_at is not None and (success_at is None or as_utc(warning_at) >= as_utc(success_at)),
        )
        if moid is not None:  # マウントの行が 1 件も無いときは、記録だけの行が返る
            counts[moid] = _MountCount(name or None, total, int(met), int(not_met))
    return record, counts


_SENSOR_KEYS = ("host.sensor", "host.hardware_status")


@dataclass(frozen=True)
class _SensorHost:
    """1 台のホストの、取得の要約と要素の数。要約の行が無いホストは既定の値（何も分からない）。"""

    name: str | None = None
    # 最後に成功した同期の読み始めと、記録を始めた（やり直した）時刻。
    started_at: datetime | None = None
    first_success_at: datetime | None = None
    # 取得の要約の値。今回読めていなければ None。
    available: bool | None = None
    dropped: int | None = None
    counts: SensorCounts = SensorCounts()
    keys: int = 0  # 要素の行があるキーの数


async def _sensor_hosts(session: AsyncSession, vcenter_id: UUID, level: SensorStage) -> dict[str, _SensorHost]:
    """取得の要約の行があるホストごとの数。要素は多いので、DB の中で数える。

    **同期の記録・要約・要素を 1 つの問い合わせで読む。** 2 つのキーは別々に持ち越されるので、分けると、間に次の回が保存された
    とき、持ち越した赤を前の回の基準で数え、次の回の観測とみなしてしまう（``_mount_counts`` と同じ）。状態と種類は文字列の
    まま比べる（数や真偽に変換すると、型の違う値が 1 つあるだけで PostgreSQL の問い合わせが失敗する）。
    """
    state, summary, sync = InventoryEntityState, aliased(InventoryEntityState), InventorySyncState

    def text(sensor: str, hardware: str) -> Any:
        return case(
            (state.key == "host.sensor", state.value[sensor].as_string()), else_=state.value[hardware].as_string(),
        )

    # 式に束縛した値は PostgreSQL では別の引数になり、GROUP BY の式と同じとみなされないので、列にしてから集計する。
    element = (
        select(
            state.moid.label("moid"), state.key.label("key"), text("health", "status").label("health"),
            text("type", "category").label("kind"), (state.verified_at >= sync.state_last_started_at).label("current"),
        )
        .join(sync, sync.vcenter_id == state.vcenter_id)
        .where(state.vcenter_id == vcenter_id, state.key.in_(_SENSOR_KEYS))
        .subquery()
    )
    columns = (element.c.moid, element.c.key, element.c.health, element.c.kind, element.c.current)
    count = select(*columns, func.count().label("total")).group_by(*columns).subquery()
    rows = (await session.execute(
        select(
            sync.state_last_started_at, sync.state_first_success_at, summary.moid, summary.entity_name, summary.value,
            summary.verified_at, count.c.key, count.c.health, count.c.kind, count.c.current, count.c.total,
        )
        .select_from(sync)
        .join(summary, and_(summary.vcenter_id == sync.vcenter_id, summary.key == "host.sensors", summary.element == ""))
        .outerjoin(count, count.c.moid == summary.moid)
        .where(sync.vcenter_id == vcenter_id)
    )).all()
    by_host: dict[str, list[Any]] = {}
    for row in rows:
        by_host.setdefault(row.moid, []).append(row)
    hosts: dict[str, _SensorHost] = {}
    for moid, group in by_host.items():
        first = group[0]  # 記録と要約の列は、どの行も同じ
        totals = dict.fromkeys(("red", "yellow", "green", "unknown", "carried"), 0)
        kinds: dict[tuple[bool, str | None], int] = {}
        for row in group:
            if row.key is None:  # 要素の行が 1 件も無い
                continue
            health = row.health if row.current and row.health in ("red", "yellow", "green") else "unknown"
            totals[health] += row.total
            if not row.current:
                totals["carried"] += row.total
            if health in SENSOR_STAGES[SENSOR_STAGES.index(level):]:
                hardware = row.key != "host.sensor"
                known = row.kind if row.kind in (HARDWARE_KINDS if hardware else SENSOR_KINDS) else None
                kinds[hardware, known] = kinds.get((hardware, known), 0) + row.total
        started_at = as_utc(first.state_last_started_at) if first.state_last_started_at else None
        value = first.value if started_at and as_utc(first.verified_at) >= started_at else None
        hosts[moid] = _SensorHost(
            first.entity_name or None, started_at,
            as_utc(first.state_first_success_at) if first.state_first_success_at else None,
            flag_field(value, "available"), count_field(value, "dropped"),
            SensorCounts(**totals, kinds=tuple(
                (hardware, kind, total)
                for (hardware, kind), total in sorted(kinds.items(), key=lambda item: (-item[1], item[0][0], item[0][1] or "~"))
            )),
            len({row.key for row in group if row.key is not None}),
        )
    return hosts
