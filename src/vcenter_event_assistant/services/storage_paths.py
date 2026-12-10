"""LUN とパスのジョブ（Issue #562 の PR E2a、計画書 2.5 の案 C。full の読み取りだけ）。

- キーは ``storage.path`` と ``storage.lun``（名前・値の形・規則は ``collectors/storage_path_values.py``）。
  保存は ``apply_entity_states`` に、この 2 つのキーの規則だけを渡す。
- ジョブは light の間隔（``storage_paths_interval_seconds``、既定 300 秒）で動く。毎回ホストの一覧を
  読み、初めてのホストと、最後の full から ``storage_paths_full_interval_seconds``（既定 3600 秒）が
  過ぎたホストだけを 1 台ずつ読む。
- PR E2b: 期限の来た full のあとに、full を読んだことのあるホストの light（``config.multipathState``）を
  20 台ずつ、最後にパスの状態を読めた時刻の古い順に読む。名前が保存済みと一致するパスの状態を、
  その時点で記録する（``lun``・``adapter`` は今の値を保ち、``storage.lun`` は持ち越し、light に無い
  パスは消さない。同じ回に頼んだ full も読めたら、light の観測を先に保存してから full を当てる）。
  状態が変わったホスト・名前が食い違うホスト（同じ食い違いが full のあとも続くなら要求しない）・
  PDL と APD のイベントが最後の full の後に届いたホストは、full を要求する。
- PR E3: 状態の変化で同じホストに頼む full は、窓（既定 15 分）の中で 2 回まで（3 回目からは見送り、
  窓が明けた最初の回に 1 回読む）。要求で読む full は 1 回に合わせて 50 台までで、残りは次の回に回す。
- 保存の範囲は、この回に読めたホストと、インベントリから消えたホストだけにする。範囲の外の
  ホストの行・変化の行には触れない。消えたホストの行は、このジョブが毎回、行だけを消す
  （変化の行は書かない）。full の時期が来ないホストの行も残らない。
- 接続していない・メンテナンスモード・状態を読めないホストは読まず、行を変えない。
  ``paths_full_read_at`` からは外し、戻ったら full の間隔を待たずに読む。
- full の時期の判定には、ジョブの間隔の半分の余裕を持たせる（読み始めがジョブの時刻より遅れても、
  full の間隔に最も近い回で読む）。
- full に失敗したホストと、``config.storageDevice`` が missingSet・前の行があるのに LUN が 0 件で
  持ち越したホストは、``_retries`` に覚え、初めてのホスト・期限の来たホストより後に、続けての回数で
  延ばす間隔（上限は full の間隔）で読み直す。前の行が無い LUN 0 件のホストは 0 件として記録する。
- ホストの一覧を読めた回は、full が 1 台も読めなくても（続けての失敗の打ち切り・時間切れ）成功として
  記録し、読めた分・消えたホストの掃除・時期を保存する。読めていないホストの台数は警告に残す。
- 読み取りはジョブ専用のスレッドで、vCenter ごとのロックを持たずに行い、保存のときだけ取る。
  停止のときは新しい読み取りを始めず、実行中の 1 回は待たずに捨てる（停止の待ちは増やさない）。
- ログと収集の状態には、件数と例外の型の名前だけを出す（パスの名前・デバイス ID・ホスト名は出さない）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from itertools import batched
from datetime import UTC, datetime, timedelta
from threading import Thread
from time import monotonic
from uuid import UUID

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc, utcnow
from vcenter_event_assistant.collectors.storage_mapping import _fit_element
from vcenter_event_assistant.collectors.storage_path_light import PathNameComparison, compare_path_names
from vcenter_event_assistant.collectors.storage_path_reads import (
    PathHost,
    ReadProgress,
    StoragePathRead,
    read_storage_paths,
)
from vcenter_event_assistant.collectors.storage_path_values import (
    STORAGE_LUN_KEY,
    STORAGE_PATH_KEY,
    STORAGE_PATH_RULES,
    LightPlan,
    LightStates,
    path_distributions,
    plan_light,
)
from vcenter_event_assistant.collectors.storage_paths import SHARED_DEVICE_PREFIXES
from vcenter_event_assistant.db.models import (
    EventEntity,
    EventRecord,
    InventoryDatastoreDevice,
    InventoryEntityState,
    InventoryEntityStateChange,
    InventoryStorageSyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.mocks.mock_inventory import mock_storage_paths
from vcenter_event_assistant.services import inventory, storage_jobs
from vcenter_event_assistant.services.entity_state import (
    EntityStateObservation,
    ObservedEntity,
    apply_entity_states,
)
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.inventory import (
    EntityStateReadMissing,
    InventoryReadTimeout,
)
from vcenter_event_assistant.settings import Settings

logger = logging.getLogger(__name__)

# 実行中の 1 台の要求に残す時間の上限（秒）。次のホストの要求は、締め切りのこの時間前までに始める。
FULL_READ_RESERVE_SECONDS = 60.0
# 大量の変化の警告（Issue #564 の計画と同じしきい値）。
_WARNING_MIN_COMPARED = 20
# light・イベントの要求で読む full の、1 回あたりの台数の上限（PR E3。設定にしない）。測った値（SQLite、
# 500 × 800、全パスが一斉に落ちた回の保存）: 上限の前は full 500 台（期限 50・要求 450）と light の変化
# 450 台で 117 秒、上限の後は full 50 台と light の変化 500 台で 76 秒。差から full の保存は 1 台あたり
# 約 0.1 秒（引き算で出した値。light の台数も違い、回の揺れで 0.03〜0.2 秒の幅）。要求の 50 台なら保存は約 2〜11 秒、読み取りは
# 1 台 1〜3 秒の仮定（測っていない）で 50〜150 秒。初めて・期限の来たホストの full は上限の外で同じ回に重なる。
REQUESTED_FULLS_PER_RUN = 50
# 最短の間隔の窓の中で、light の状態の変化で同じホストに頼む full の回数（PR E3）。2 回なら、1 回落ちて
# 戻っただけの回復は両方の回で full を読む。3 回目からは、窓が明けるまで見送る。
CHANGE_FULLS_PER_WINDOW = 2

_reads: dict[UUID, Thread] = {}
_reads_closed = False


@dataclass(frozen=True, slots=True)
class HostRetry:
    """full を読めなかったホスト（失敗・持ち越し）の、続けての回数と最後に試した時刻。"""

    count: int
    at: datetime


# vCenter ごとの、full を読めなかったホスト。読めたとき・ホストが一覧から消えたときに外す。
# プロセスの中だけに持つ（再起動の後の初めの回は、失敗の続くホストも「初めてのホスト」に並ぶ）。
_retries: dict[UUID, dict[str, HostRetry]] = {}


@dataclass(slots=True)
class LightMemory:
    """vCenter ごとの light の記録（プロセスの中だけ。PR E2b）。回数は持たない。

    ホストが一覧から消えた・読めない状態になった・vCenter が入れ替わったときに外す。
    パスの名前を含むので、ログと収集の状態には出さない（件数だけ）。
    """

    # light の状態の変化・名前の食い違いで要求し、まだ full を読めていないホスト → 要求の時刻。
    requests: dict[str, datetime] = field(default_factory=dict)
    # full のあとも残った名前の食い違いの要約（同じ食い違いでは full を要求しない）。
    after_full: dict[str, str] = field(default_factory=dict)
    # 最後の full で、記録しない LUN のパスの名前（light の側から除く）。
    ignored: dict[str, frozenset[str]] = field(default_factory=dict)
    # 名前の食い違いで full を要求し、まだ読めていないホストの食い違いの要約（読めたら after_full へ）。
    mismatch: dict[str, str] = field(default_factory=dict)
    # light に失敗したホスト → 最後に失敗した時刻（次の回の light の後ろに回す。読めたら外す）。
    light_failed_at: dict[str, datetime] = field(default_factory=dict)
    # 最後に light か full でパスの状態を読めた時刻（古い順に light を読む。PR #643 の指摘 2）。
    light_read_at: dict[str, datetime] = field(default_factory=dict)
    # light の状態の変化で full を頼んだ時刻の、新しい 2 つまで（ばたつくホストに毎回 full を頼まない。PR E3）。
    change_requested_at: dict[str, tuple[datetime, ...]] = field(default_factory=dict)
    # 窓の中で full を見送ったホスト → 見送った時刻（窓が明けた最初の回に 1 回 full を読む。PR E3）。
    deferred: dict[str, datetime] = field(default_factory=dict)

    def tables(self) -> tuple[dict, ...]:
        return (
            self.requests,
            self.after_full,
            self.ignored,
            self.mismatch,
            self.light_failed_at,
            self.light_read_at,
            self.change_requested_at,
            self.deferred,
        )

    def known(self) -> set[str]:
        return {moid for table in self.tables() for moid in table}

    def forget(self, moids: set[str]) -> None:
        for table in self.tables():
            for moid in moids:
                table.pop(moid, None)

    def copy(self) -> LightMemory:
        """表ごとの写し（値は変えない型なので、表だけを写す）。"""
        return LightMemory(*(dict(table) for table in self.tables()))

    def take(self, other: LightMemory) -> None:
        """``other`` の中身で置き換える（同じ物を持っている呼び出し元にも見えるよう、表を入れ替えずに写す）。"""
        for mine, theirs in zip(self.tables(), other.tables(), strict=True):
            mine.clear()
            mine.update(theirs)


_light_memory: dict[UUID, LightMemory] = {}
# まだ light を読んでいないホストの並びの時刻（どの記録よりも前）。
_NEVER = datetime.min.replace(tzinfo=UTC)

# full を要求する PDL・APD のイベント（障害パターンの定義が正本）と、ホストを指す役割。
_STORAGE_PATTERNS = [p for p in BUILTIN_PATTERNS if p.id in {"pdl", "apd-timeout", "apd-repeated"}]
STORAGE_EVENT_TYPES = frozenset(t for p in _STORAGE_PATTERNS for step in p.steps for t in step.event_types)
_EVENT_HOST_ROLES = frozenset(role for p in _STORAGE_PATTERNS for role in p.target.roles)


def storage_paths_enabled(settings: Settings) -> bool:
    """ジョブが動く設定か（スケジューラ・インベントリの同期・パスの記録がすべて有効）。"""
    return (
        settings.scheduler_enabled
        and settings.inventory_sync_enabled
        and settings.storage_paths_enabled
    )


def start_storage_path_reads() -> None:
    """アプリの起動時に、パスの読み取りを受け付ける。"""
    global _reads_closed
    _reads_closed = False


def shutdown_storage_path_reads() -> None:
    """新しい読み取りの受付を閉じる。実行中のデーモンスレッドは終了を待たない。"""
    global _reads_closed
    _reads_closed = True


def change_full_interval(settings: Settings) -> timedelta:
    """light の状態の変化で同じホストに full を頼む回数を数える窓の長さ（PR E3）。

    full の間隔の 4 分の 1 と、ジョブの間隔の大きいほう（既定 15 分）。窓の中では
    ``CHANGE_FULLS_PER_WINDOW`` 回（2 回）まで頼み、それを超える変化の full は窓が明けた最初の回に
    1 回読む。変化の行は light で毎回記録する（抑えない）。
    """
    interval = timedelta(seconds=settings.storage_paths_interval_seconds)
    return max(interval, timedelta(seconds=settings.storage_paths_full_interval_seconds) / 4)


def _read_timeout(settings: Settings) -> float:
    # 次の回の始まりを超えて読み続けない（計画書 2.5 の「止められない呼び出し」）。
    return float(min(settings.inventory_sync_timeout_seconds, settings.storage_paths_interval_seconds))


def _full_deadline(deadline: float, settings: Settings) -> float:
    """次のホストの要求を始めてよい最後の時刻。実行中の 1 台が締め切りの内に終わる余裕を残す。"""
    return deadline - min(FULL_READ_RESERVE_SECONDS, _read_timeout(settings) / 2)


def retry_delay(count: int, *, interval: timedelta, full_interval: timedelta) -> timedelta:
    """続けて ``count`` 回読めなかったホストを、次に読むまでの間隔（ジョブの間隔から倍に延ばす）。"""
    cap = max(full_interval, interval)
    delay = interval
    # 上限に届いたら倍にするのをやめる。回数のまま累乗すると、失敗が続いたホストで timedelta に収まらず例外になる。
    for _ in range(max(count, 1) - 1):
        if delay >= cap:
            break
        delay *= 2
    return min(delay, cap)


def select_due_hosts(
    hosts: Mapping[str, PathHost],
    last_full: Mapping[str, datetime],
    *,
    now: datetime,
    full_interval: timedelta,
    interval: timedelta,
    retries: Mapping[str, HostRetry],
    requested: Mapping[str, datetime] | None = None,
    requested_limit: int | None = None,
    urgent: Mapping[str, datetime] | None = None,
) -> list[str]:
    """full を読むホストの並び: 初めてのホスト（moid の順）、期限の来たホスト（古い順）、
    light・イベントで要求されたホスト（要求の古い順。PR E2b）、読めないことが続くホスト
    （読み直しの間隔が過ぎたもの。最後に試した時刻の古い順）。

    ``requested_limit`` を渡すと、要求で読むホストをその台数までにする（残りは次の回）。``urgent``
    （PDL・APD のイベントのホスト → イベントの時刻）は要求の中で先頭に、時刻の古い順に並べる。

    要求を期限の来たホストより後ろにするのは、light が毎回 full を誘発しても、E2a の並びを
    飢えさせないため。読めないことが続くホストは、要求があっても読み直しの間隔に従う。

    読めないホストが先頭に並ぶと、続けての失敗の打ち切りで健全なホストまで読めなくなるため、
    最後に回す。時期の判定には、ジョブの間隔の半分の余裕を持たせる。
    """
    slack = interval / 2
    readable = sorted(moid for moid, host in hosts.items() if host.readable)
    healthy = [moid for moid in readable if moid not in retries]
    never = [moid for moid in healthy if moid not in last_full]
    expired = sorted(
        (moid for moid in healthy if moid in last_full and now - last_full[moid] + slack >= full_interval),
        key=lambda moid: (last_full[moid], moid),
    )
    failing = sorted(
        (
            moid
            for moid in readable
            if moid in retries
            and now - retries[moid].at + slack
            >= retry_delay(retries[moid].count, interval=interval, full_interval=full_interval)
        ),
        key=lambda moid: (retries[moid].at, moid),
    )
    asked = requested or {}
    first = urgent or {}
    picked = set(never) | set(expired)
    # PDL・APD のイベントのホスト（``urgent``。イベントの時刻の古い順）を、ほかの要求より先に並べる。
    wanted = sorted(
        (moid for moid in healthy if (moid in asked or moid in first) and moid not in picked),
        key=lambda moid: (moid not in first, first[moid] if moid in first else asked[moid], moid),
    )
    if requested_limit is not None:
        # 要求で読むホストだけを区切る（初めて・期限の来たホストは E2a の決定のまま全部読む。PR E3）。
        wanted = wanted[: max(0, requested_limit)]
    return never + expired + wanted + failing


def read_vcenter_paths(
    vcenter: VCenter,
    settings: Settings,
    *,
    deadline: float,
    select_due: Callable[[str, Mapping[str, PathHost]], list[str]],
    progress: ReadProgress | None = None,
    select_light: Callable[[str, Mapping[str, PathHost]], list[str]] | None = None,
    select_requested: Callable[[str, Mapping[str, PathHost], Mapping[str, LightStates]], list[str]]
    | None = None,
) -> StoragePathRead:
    """接続から切断までを、呼び出したスレッドで行う（ジョブは専用のスレッドから呼ぶ）。"""
    return storage_jobs.read_with_connection(
        vcenter,
        settings,
        timeout=_read_timeout(settings),
        label="storage paths",
        read=lambda content: read_storage_paths(
            content,
            select_due=select_due,
            deadline=deadline,
            full_deadline=_full_deadline(deadline, settings),
            timeout_error=InventoryReadTimeout,
            progress=progress,
            select_light=select_light,
            select_requested=select_requested,
        ),
    )


def compare_light_and_full(
    vcenter: VCenter, settings: Settings, *, host_moid: str | None = None
) -> PathNameComparison:
    """案 C の前提の確かめ（PR E2b）: 1 台のホストの light と full のパスの名前の集合を比べる。

    件数と名前の形だけを返し、vCenter にも DB にも書かない。呼び出したスレッドで接続する。
    """
    timeout = _read_timeout(settings)
    deadline = monotonic() + timeout
    return storage_jobs.read_with_connection(
        vcenter,
        settings,
        timeout=timeout,
        label="storage paths compare",
        read=lambda content: compare_path_names(
            content, deadline=deadline, timeout_error=InventoryReadTimeout, host_moid=host_moid
        ),
    )


@dataclass(slots=True)
class StoragePathResult:
    """1 回の読み取りと保存の件数（実機での確かめに使う。名前・デバイス ID は持たない）。"""

    hosts: int = 0
    readable_hosts: int = 0
    due_hosts: int = 0
    read_hosts: int = 0
    # config.storageDevice が missingSet か、前の行があるのに LUN が 0 件で持ち越したホスト。
    carried_hosts: int = 0
    failed_hosts: int = 0
    # 読めないことが続き、読み直しの間隔を延ばしているホスト（この回の後）。
    retrying_hosts: int = 0
    luns: int = 0
    paths: int = 0
    skipped_luns: int = 0
    duplicate_paths: int = 0
    unnamed_paths: int = 0
    # パスの状態の分布と、パスの名前の形（runtime・接頭辞・other）の分布。
    states: dict[str, int] = field(default_factory=dict)
    shapes: dict[str, int] = field(default_factory=dict)
    complete: bool = True
    error: str | None = None
    # light（PR E2b）: 読めたホスト・読めなかったホスト・状態を記録して変化があったホスト、
    # full のあとも名前が食い違い full を要求しなかったホスト、PDL・APD のイベントで要求したホスト、
    # この回の後に残った full の要求。
    light_hosts: int = 0
    light_failed_hosts: int = 0
    # 打ち切り・時間の上限で light を要求しなかったホスト（次の回に先に読む）。
    light_skipped_hosts: int = 0
    light_changed_hosts: int = 0
    mismatched_hosts: int = 0
    event_hosts: int = 0
    requested_hosts: int = 0
    # light で状態が変わったが、窓の中ですでに 2 回頼んでいたので full を見送ったホスト（PR E3）。
    throttled_hosts: int = 0
    # この回に full で読んだ LUN のうち、共有かローカルかの判定がデータストアの対応と食い違うもの（PR E3）。
    local_mismatched_luns: int = 0


@dataclass(frozen=True, slots=True)
class PathSave:
    """保存の結果（読めたホスト〔0 件を含む〕と、持ち越したホスト）。"""

    saved: frozenset[str]
    carried: frozenset[str]
    retrying: int
    light_changed: int = 0
    mismatched: int = 0
    requested: int = 0
    throttled: int = 0
    local_mismatched: int = 0


def _counts(
    read: StoragePathRead, save: PathSave | None, error: str | None = None, *, event_hosts: int = 0
) -> StoragePathResult:
    values = [full.values for full in read.full.values() if full.values is not None]
    states, shapes = path_distributions(values)
    unsaved = sum(full.values is None for full in read.full.values())
    return StoragePathResult(
        hosts=len(read.hosts),
        readable_hosts=sum(host.readable for host in read.hosts.values()),
        due_hosts=len(read.due),
        read_hosts=len(save.saved) if save is not None else len(values),
        carried_hosts=len(save.carried) if save is not None else unsaved,
        failed_hosts=read.failed,
        retrying_hosts=save.retrying if save is not None else 0,
        luns=sum(v.luns for v in values),
        paths=sum(v.paths for v in values),
        skipped_luns=sum(v.skipped_luns for v in values),
        duplicate_paths=sum(v.duplicate_paths for v in values),
        unnamed_paths=sum(v.unnamed_paths for v in values),
        states=states,
        shapes=shapes,
        complete=read.complete,
        error=error,
        light_hosts=len(read.light),
        light_failed_hosts=len(read.light_failed),
        light_skipped_hosts=len(read.light_skipped),
        light_changed_hosts=save.light_changed if save is not None else 0,
        mismatched_hosts=save.mismatched if save is not None else 0,
        event_hosts=event_hosts,
        requested_hosts=save.requested if save is not None else 0,
        throttled_hosts=save.throttled if save is not None else 0,
        local_mismatched_luns=save.local_mismatched if save is not None else 0,
    )


def _last_full(state: InventoryStorageSyncState | None) -> dict[str, datetime]:
    raw = (state.paths_full_read_at if state is not None else None) or {}
    result: dict[str, datetime] = {}
    for moid, text in raw.items():
        try:
            result[str(moid)] = as_utc(datetime.fromisoformat(str(text)))
        except ValueError:
            continue
    return result


async def persist_storage_paths(
    session: AsyncSession,
    vcenter_id: UUID,
    read: StoragePathRead,
    *,
    retries: dict[str, HostRetry] | None = None,
    plan: LightPlan | None = None,
    memory: LightMemory | None = None,
) -> PathSave:
    """読めたホストの値と、消えたホストの掃除を保存し、成功を ``paths_*`` の列に記録する。

    vCenter ごとのロックの内側で、ほかの保存とは別の ``session_scope`` で呼ぶ。``retries`` を渡すと、
    読めなかったホストの記録（``_retries`` の vCenter の分）を新しくする。
    """
    state = await session.get(InventoryStorageSyncState, vcenter_id)
    if state is None:
        state = InventoryStorageSyncState(vcenter_id=vcenter_id)
        session.add(state)
    reset = (
        state.paths_instance_uuid is not None
        and state.paths_instance_uuid != read.instance_uuid
    )
    table = InventoryEntityState.__table__
    keys = list(STORAGE_PATH_RULES)
    stored: set[str] = set()
    if not reset:
        stored = set(
            await session.scalars(
                select(distinct(table.c.moid)).where(
                    table.c.vcenter_id == vcenter_id, table.c.key.in_(keys)
                )
            )
        )
    if not read.hosts and stored:
        # ホストが 0 台の応答を成功にすると、すべてのホストの行が消える。
        raise EntityStateReadMissing
    vanished = stored - set(read.hosts)

    entities: dict[str, ObservedEntity] = {}
    zero: set[str] = set()
    carried: set[str] = set()
    for moid, full in read.full.items():
        if full.values is not None:
            entities[moid] = ObservedEntity(
                "HostSystem", read.hosts[moid].name if moid in read.hosts else None, full.values.values
            )
        elif full.reason == "empty" and moid not in stored:
            # 前の行が無いホストの LUN 0 件は、0 件として記録する（毎回読み直さない）。
            zero.add(moid)
        else:
            carried.add(moid)
    light = {} if reset else await _light_entities(session, vcenter_id, read, stored, memory)
    # (c) で full も読めたホストは、light の観測を先に保存してから full を当てる（light が見た障害が、
    # 同じ回の full の回復で消えないように。同じ状態ならハッシュが同じで変化の行は 1 つ）。
    both = set(light) & set(entities)
    if both:
        await apply_entity_states(
            session,
            vcenter_id,
            EntityStateObservation(
                read.instance_uuid,
                read.started_at,
                read.light_observed_at or read.observed_at,
                {moid: light[moid] for moid in both},
                [],
            ),
            STORAGE_PATH_RULES,
            reset=False,
            moids=both,
        )
    observation = EntityStateObservation(
        read.instance_uuid, read.started_at, read.observed_at, {**light, **entities}, []
    )
    result = await apply_entity_states(
        session,
        vcenter_id,
        observation,
        STORAGE_PATH_RULES,
        reset=reset,
        moids=set(entities) | set(light) | vanished,
    )

    started_at = as_utc(read.started_at)
    last_full = {} if reset else _last_full(state)
    saved = set(entities) | zero
    last_full.update(dict.fromkeys(saved, started_at))
    if retries is not None:
        if reset:
            # 前の vCenter の記録は、同じ moid の別のホストのものになり得る。
            retries.clear()
        for moid in list(retries):
            # 読めた・一覧から消えた・読めない状態（切断・メンテナンスモード）のホストは外す。
            # 読めない状態のホストは、戻った次の回に初めてのホストとして読む（PR #640 の指摘）。
            if moid in saved or moid not in read.hosts or not read.hosts[moid].readable:
                del retries[moid]
        for moid in read.failed_hosts | carried:
            before = retries.get(moid)
            retries[moid] = HostRetry(before.count + 1 if before is not None else 1, started_at)
    # 消えたホストと、読めない状態のホスト（戻ったらすぐ読む）を外す。
    state.paths_full_read_at = {
        moid: at.isoformat()
        for moid, at in sorted(last_full.items())
        if moid in read.hosts and read.hosts[moid].readable
    }

    warnings: list[str] = []
    compared, changed = result.compared[STORAGE_PATH_KEY], result.changed[STORAGE_PATH_KEY]
    if compared >= _WARNING_MIN_COMPARED and changed * 2 >= compared:
        warnings.append(
            f"ストレージのパスの状態が、比べた {compared} 本のパスのうち {changed} 本で変わりました。"
        )
    compared, changed = result.compared[STORAGE_LUN_KEY], result.changed[STORAGE_LUN_KEY]
    if compared >= _WARNING_MIN_COMPARED and changed * 2 >= compared:
        warnings.append(f"LUN の状態が、比べた {compared} 個の LUN のうち {changed} 個で変わりました。")
    unknown_local = {
        moid: full.values.unknown_local for moid, full in read.full.items() if full.values is not None
    }
    local_mismatched = await _local_mismatches(session, vcenter_id, entities, unknown_local)
    if local_mismatched:
        warnings.append(
            f"共有かローカルかの判定が、データストアの対応と食い違う LUN が、ホストごとに数えて {local_mismatched} 個"
            "あります（ホストは localDisk、データストアは local で判定。localDisk が分からない LUN は数えません。"
            "デバイスからデータストアを引く照会で、この LUN は結びつきません）。"
        )
    if carried:
        warnings.append(
            f"LUN とパスの情報が返らなかったホストが {len(carried)} 台あり、前回の値を引き継ぎました"
            "（間隔を延ばして読み直します）。"
        )
    if read.light_failed:
        warnings.append(
            f"light の読み取りに失敗したホストが {len(read.light_failed)} 台ありました"
            "（full の時期と読み直しには影響させず、次の回の light の後ろに回します）。"
        )
    if read.light_skipped:
        warnings.append(
            f"light を読まなかったホストが {len(read.light_skipped)} 台あり（打ち切り・時間の上限）、"
            "次の回に先に読みます。"
        )
    suppressed = plan.suppressed if plan is not None and not reset else set()
    # 名前の食い違いで full を頼んだホストは、見送った台数に数えない。
    throttled = (plan.throttled - plan.requested) & set(read.light) if plan is not None and not reset else set()
    if throttled:
        warnings.append(
            f"light で状態が変わったが、最短の間隔の内に {CHANGE_FULLS_PER_WINDOW} 回頼んでいたため"
            f" full を見送ったホストが {len(throttled)} 台あります"
            "（変化は記録しました。間隔が明けたら full を 1 回読みます。要求の上限で、さらに後の回になることがあります）。"
        )
    if suppressed:
        warnings.append(
            f"light とパスの名前の一覧が full のあとも食い違うホストが {len(suppressed)} 台あり、"
            "full の間隔で読み直します（両方にあるパスの状態だけを light で記録します）。"
        )
    if memory is not None:
        _remember(memory, read, saved, None if reset else plan, reset=reset, started_at=started_at)
        if memory.requests:
            warnings.append(
                f"light で頼んだ full のうち、まだ読んでいないホストが {len(memory.requests)} 台あります"
                f"（要求で読む full は 1 回に {REQUESTED_FULLS_PER_RUN} 台までで、残りは次の回に回します）。"
            )
    if read.failed:
        warnings.append(f"full の読み取りに失敗したホストが {read.failed} 台ありました。")
    if retries:
        warnings.append(f"full を読めていないホストが {len(retries)} 台あり、間隔を延ばして読み直します。")
    unread = len(read.due) - len(read.full) - read.failed
    if not read.complete and unread > 0:
        reason = f"（{read.error}）" if read.error else "（時間の上限）"
        warnings.append(f"full を読めなかったホストが {unread} 台あり、次の回に回しました{reason}。")

    success_at = as_utc(read.observed_at)
    if state.paths_last_success_at is not None:
        success_at = max(success_at, as_utc(state.paths_last_success_at))
    if reset or state.paths_first_success_at is None:
        state.paths_first_success_at = success_at
    state.paths_instance_uuid = read.instance_uuid
    # 最後に成功した回の読み始め。ホストごとの新しさは paths_full_read_at で見る。
    state.paths_last_started_at = started_at
    state.paths_last_success_at = success_at
    state.paths_object_count = await session.scalar(
        select(func.count()).where(table.c.vcenter_id == vcenter_id, table.c.key == STORAGE_PATH_KEY)
    )
    if warnings:
        state.paths_last_warning = " ".join(warnings)
        state.paths_last_warning_at = success_at
    changed_hosts = plan.changed & set(light) if plan is not None else set()
    return PathSave(
        frozenset(saved),
        frozenset(carried),
        len(retries) if retries is not None else 0,
        light_changed=len(changed_hosts),
        mismatched=len(suppressed),
        requested=len(memory.requests) if memory is not None else 0,
        throttled=len(throttled),
        local_mismatched=local_mismatched,
    )


async def _local_mismatches(
    session: AsyncSession,
    vcenter_id: UUID,
    entities: Mapping[str, ObservedEntity],
    unknown_local: Mapping[str, frozenset[str]],
) -> int:
    """この回に full で読んだ LUN のうち、共有かローカルかの判定がデータストアの対応と食い違う数（PR E3）。

    要素は ``device_element`` の規則で、ホスト側は ``localDisk``、データストア側（PR C）は ``local``
    で修飾を決める。``naa.``・``eui.`` の LUN を、ホストが修飾つき（ローカル）にしたのにデータストアの
    開いた対応が修飾なし（共有）のもの、またはその逆（データストアが同じホストで修飾）を数える。
    それ以外の接頭辞は常に修飾するので数えない。``localDisk`` が None（分からない）の LUN は数えない
    （データストアの ``local`` は要素にしか残らないので、そちらが None のときは区別できない）。
    数える単位はホストごとの LUN（同じ LUN を 2 台が食い違えて見たら 2）。件数だけを返す（デバイス ID は
    ログ・警告に出さない）。
    """
    candidates: dict[str, int] = {}
    for moid, entity in entities.items():
        unknown = unknown_local.get(moid, frozenset())
        for key, element in entity.values:
            if key != STORAGE_LUN_KEY or element in unknown:
                continue
            _, slash, device = element.partition("/")
            if slash:
                # データストアは naa・eui 以外を修飾なしにしないので、修飾なしの行が当たるのは naa・eui だけ。
                candidate = _fit_element(device)
            elif element.startswith(SHARED_DEVICE_PREFIXES):
                candidate = _fit_element(f"{moid}/{element}")
            else:
                continue
            candidates[candidate] = candidates.get(candidate, 0) + 1
    devices = InventoryDatastoreDevice
    found: set[str] = set()
    for chunk in batched(sorted(candidates), 500):
        found.update(
            await session.scalars(
                select(distinct(devices.device_element)).where(
                    devices.vcenter_id == vcenter_id,
                    devices.device_element.in_(chunk),
                    devices.valid_to.is_(None),
                )
            )
        )
    return sum(candidates[element] for element in found)


async def _light_entities(
    session: AsyncSession,
    vcenter_id: UUID,
    read: StoragePathRead,
    stored: set[str],
    memory: LightMemory | None,
) -> dict[str, ObservedEntity]:
    """light の観測。名前が保存済みにあるパスの状態だけを渡し、``lun``・``adapter`` は今の値を写す。

    行の無いホストは除く。``storage.lun`` は持ち越し、light に無いパス（``keep_unseen``）と、light だけに
    ある名前（行を作らない）は渡さない。同じ回の (c) で full も読めたホストは、呼び出し元が先に保存する。
    """
    moids = sorted(
        moid for moid in read.light if moid in stored and moid in read.hosts and read.hosts[moid].readable
    )
    table = InventoryEntityState.__table__
    olds: dict[str, dict[str, dict]] = {}
    for start in range(0, len(moids), 500):
        rows = await session.execute(
            select(table.c.moid, table.c.element, table.c.value).where(
                table.c.vcenter_id == vcenter_id,
                table.c.key == STORAGE_PATH_KEY,
                table.c.moid.in_(moids[start : start + 500]),
            )
        )
        for moid, element, value in rows:
            value = value if isinstance(value, dict) else {}
            olds.setdefault(moid, {})[str(value.get("element") or element)] = value
    ignored = memory.ignored if memory is not None else {}
    entities: dict[str, ObservedEntity] = {}
    for moid in moids:
        saved, skip = olds.get(moid, {}), ignored.get(moid, frozenset())
        values = {
            (STORAGE_PATH_KEY, name): {"state": state, "lun": saved[name].get("lun"), "adapter": saved[name].get("adapter")}
            for name, state in read.light[moid].states.items()
            if name in saved and name not in skip
        }
        if values:
            entities[moid] = ObservedEntity(
                "HostSystem",
                read.hosts[moid].name,
                values,
                carry_over={STORAGE_LUN_KEY},
                keep_unseen={STORAGE_PATH_KEY},
            )
    return entities


def _remember(
    memory: LightMemory,
    read: StoragePathRead,
    saved: set[str],
    plan: LightPlan | None,
    *,
    reset: bool,
    started_at: datetime,
) -> None:
    """light の記録を、この回の結果で新しくする（消えた・読めないホストと、入れ替わりの前の分は外す）。

    どの記録もホストごとに 1 つ（回数は持たない）なので、ホストの数で頭打ちになる。
    """
    if reset:
        memory.forget(memory.known())
    memory.forget({m for m in memory.known() if m not in read.hosts or not read.hosts[m].readable})
    for moid in read.light:
        memory.light_failed_at.pop(moid, None)
        memory.light_read_at[moid] = started_at
    for moid in saved:
        # full でもパスの状態を読んだので、light の順では新しく読めたホストとして扱う。
        memory.light_read_at[moid] = started_at
    for moid in read.light_failed:
        if moid in read.hosts and read.hosts[moid].readable:
            memory.light_failed_at[moid] = started_at
    for moid, full in read.full.items():
        if full.values is not None:
            memory.ignored[moid] = full.values.ignored_paths
    if plan is not None:
        for moid in plan.requested - saved:
            if moid in read.hosts and read.hosts[moid].readable:
                memory.requests.setdefault(moid, started_at)
        for moid in plan.changed & plan.requested:
            if moid in read.hosts and read.hosts[moid].readable:
                _note_change_request(memory, moid, started_at)
        # 窓の中で見送ったホストは、窓が明けた最初の回に 1 回 full を読む（すでに要求が残っていれば要らない）。
        for moid in plan.throttled - plan.requested:
            if moid in read.hosts and read.hosts[moid].readable and moid not in memory.requests:
                memory.deferred.setdefault(moid, started_at)
        for moid in read.light:
            if moid not in plan.mismatched:
                memory.after_full.pop(moid, None)
                memory.mismatch.pop(moid, None)
        for moid, digest in plan.mismatched.items():
            if moid not in plan.suppressed:
                memory.mismatch[moid] = digest
    # 要求した full を読めたら（この回でも、後の回の E2a の並びでも）、食い違いの要約を after_full に移す。
    for moid in saved:
        memory.requests.pop(moid, None)
        if moid in memory.mismatch:
            memory.after_full[moid] = memory.mismatch.pop(moid)
        if memory.deferred.pop(moid, None) is not None:
            # 見送った変化の full も、窓の回数に数える（ばたつきが続いても窓に 2 回まで）。
            _note_change_request(memory, moid, started_at)


def _note_change_request(memory: LightMemory, moid: str, at: datetime) -> None:
    """状態の変化で頼んだ full の時刻を、新しい ``CHANGE_FULLS_PER_WINDOW`` 個だけ残す（増え続けない）。"""
    memory.change_requested_at[moid] = (*memory.change_requested_at.get(moid, ()), at)[-CHANGE_FULLS_PER_WINDOW:]


async def record_storage_paths_failure(settings: Settings, vcenter_id: UUID, exc: Exception) -> str:
    """失敗を ``paths_*`` の列だけに残す。文言は例外の型の名前と定型句だけ。"""
    return await storage_jobs.record_failure(
        settings, vcenter_id, exc, prefix="paths", label="storage paths"
    )


@dataclass(slots=True)
class _Schedule:
    instance: str | None
    last_full: dict[str, datetime]
    # 保存済みの storage.path（moid → 要素 → value_hash）。light と比べる。
    stored: dict[str, dict[str, str]]
    # 最後の full の後に PDL・APD のイベントが届いたホスト → 最後のイベントの時刻。
    event_hosts: dict[str, datetime]
    # 再起動の直後の回だけ: 最後の full より後に storage.path の変化を記録したホスト → 最後の変化の時刻。
    unread_changes: dict[str, datetime]


async def _load_schedule(
    settings: Settings, vcenter_id: UUID, *, since: datetime, until: datetime, restarted: bool = False
) -> _Schedule:
    async with session_scope(settings=settings) as session:
        state = await session.get(InventoryStorageSyncState, vcenter_id)
        last_full = _last_full(state)
        table = InventoryEntityState.__table__
        stored: dict[str, dict[str, str]] = {}
        rows = await session.execute(
            select(table.c.moid, table.c.element, table.c.value_hash).where(
                table.c.vcenter_id == vcenter_id, table.c.key == STORAGE_PATH_KEY
            )
        )
        for moid, element, digest in rows:
            stored.setdefault(moid, {})[element] = digest
        return _Schedule(
            state.paths_instance_uuid if state is not None else None,
            last_full,
            stored,
            await _event_hosts(session, vcenter_id, last_full, since=since, until=until),
            await _unread_changes(session, vcenter_id, last_full, since=since, gap=_read_timeout(settings))
            if restarted and last_full
            else {},
        )


async def _unread_changes(
    session: AsyncSession,
    vcenter_id: UUID,
    last_full: Mapping[str, datetime],
    *,
    since: datetime,
    gap: float,
) -> dict[str, datetime]:
    """再起動の直後の回: light で記録した変化のあとに full を読めていないホスト（PR E3 のレビュー）。

    プロセスの中の記録（持ち越しの要求・見送り）は再起動で消えるので、保存済みの変化の行から作り直す。
    ``since`` 以降の ``storage.path`` の変化の最後の時刻が、最後の full の読み始め（``paths_full_read_at``）
    より ``gap``（読み取りの時間の上限）を超えて後のホストを返す。同じ回の (c) で full を読んだホストは、
    変化の時刻が full の読み始めより後でも、差が読み取りの時間の上限の内なので返さない。
    """
    changes = InventoryEntityStateChange
    rows = await session.execute(
        select(changes.moid, func.max(changes.observed_at))
        .where(
            changes.vcenter_id == vcenter_id,
            changes.key == STORAGE_PATH_KEY,
            changes.observed_at >= since,
        )
        .group_by(changes.moid)
    )
    slack = timedelta(seconds=gap)
    return {
        str(moid): as_utc(observed)
        for moid, observed in rows
        if moid in last_full and observed is not None and as_utc(observed) > last_full[moid] + slack
    }


async def _event_hosts(
    session: AsyncSession,
    vcenter_id: UUID,
    last_full: Mapping[str, datetime],
    *,
    since: datetime,
    until: datetime,
) -> dict[str, datetime]:
    """``since``〜``until`` の PDL・APD のイベントのうち、そのホストの最後の full より後のものがあるホストと、
    その最後のイベントの時刻。

    イベントの収集には手を入れず、保存済みのイベントの表を読む（障害パターンと同じ役割でホストを引く）。
    出来事の時刻は vCenter・ESXi の時計なので、時計がずれていると、ずれの分だけ full を続けて要求する。
    ``until`` より先の時刻（時計が進んでいる）のイベントは数えない（毎回 full になるのを防ぐ）。
    絞り込みは集計の前に行い、未来の行が正しい行を隠さないようにする。
    """
    rows = await session.execute(
        select(EventEntity.entity_moid, func.max(EventRecord.occurred_at))
        .join(EventRecord, EventRecord.id == EventEntity.event_id)
        .where(
            EventRecord.vcenter_id == vcenter_id,
            EventRecord.event_type.in_(sorted(STORAGE_EVENT_TYPES)),
            EventRecord.occurred_at >= since,
            EventRecord.occurred_at <= until,
            EventEntity.role.in_(sorted(_EVENT_HOST_ROLES)),
            EventEntity.entity_type == "HostSystem",
        )
        .group_by(EventEntity.entity_moid)
    )
    return {
        str(moid): as_utc(occurred)
        for moid, occurred in rows
        if moid in last_full and occurred is not None and as_utc(occurred) > last_full[moid]
    }


async def sync_storage_paths_once(
    settings: Settings, vcenter: VCenter, *, now: datetime | None = None
) -> StoragePathResult:
    """1 つの vCenter の、時期が来たホストの full を読み、保存する。失敗は ``paths_*`` に記録する。

    実機での確かめにも使う（返すのは件数・分布・例外の型の名前だけ）。``storage_paths_enabled`` は
    見ない（呼んだら読む）。
    """
    read: StoragePathRead | None = None
    at = as_utc(now) if now is not None else utcnow()
    # プロセスの中の記録は、この回の写しを変え、保存が通ってから写し戻す（PR #645 の指摘）。時期の読み込み・
    # 読み取り・保存のどこで失敗しても、DB が巻き戻ったのに記録だけが進む（要求を読んだことにする・窓の回数が
    # 進む・再起動のあとの起こし直しが済んだことになる）ことがない。
    retries = dict(_retries.get(vcenter.id, {}))
    # プロセスの中の記録が無い（再起動の直後・有効にし直した）回は、保存済みの変化の行から要求を作り直す。
    # 記録は保存が通った回にだけ作るので、失敗した回の次も作り直す。
    restarted = vcenter.id not in _light_memory
    memory = _light_memory[vcenter.id].copy() if not restarted else LightMemory()
    planned: dict[str, LightPlan] = {}
    event_hosts: dict[str, datetime] = {}
    try:
        full_interval = timedelta(seconds=settings.storage_paths_full_interval_seconds)
        interval = timedelta(seconds=settings.storage_paths_interval_seconds)
        schedule = await _load_schedule(
            settings, vcenter.id, since=at - full_interval, until=at + interval / 2, restarted=restarted
        )
        instance, last_full = schedule.instance, schedule.last_full
        event_hosts = schedule.event_hosts
        known_retries = dict(retries)
        for moid, changed_at in schedule.unread_changes.items():
            memory.requests.setdefault(moid, changed_at)
        # 読み取りのスレッドには写しを渡す（保存の側だけが記録を変える）。
        known_requests = dict(memory.requests)
        known_after_full, known_ignored = dict(memory.after_full), dict(memory.ignored)
        known_light_failed = dict(memory.light_failed_at)
        known_light_read = dict(memory.light_read_at)
        known_change_requested = dict(memory.change_requested_at)
        known_deferred = dict(memory.deferred)
        change_gap = change_full_interval(settings)
        # この回の (a) で要求として読むホストの台数（(c) の台数と合わせて上限までにする）。
        requested_in_due = [0]

        def requests_in_window(moid: str) -> int:
            # 判定にはジョブの間隔の半分の余裕を持たせる（記録は読み始めの時刻で、ジョブの時刻より遅れる）。
            return sum(at + interval / 2 < t + change_gap for t in known_change_requested.get(moid, ()))

        def same_vcenter(instance_uuid: str) -> bool:
            return instance is None or instance == instance_uuid

        def select_light(instance_uuid: str, hosts: Mapping[str, PathHost]) -> list[str]:
            """full を読んだことのある、読めるホスト（同じ vCenter のときだけ）。

            最後に light か full でパスの状態を読めた時刻の古い順（まだ light を読んでいないホスト・
            打ち切りや上限で読まなかったホストが先）。light に失敗したホストは後ろに、最後に失敗した
            時刻の古い順。1 回に読み切れなくても、回を重ねれば全ホストを順に読む。
            """
            if not same_vcenter(instance_uuid):
                return []
            return sorted(
                (moid for moid, host in hosts.items() if host.readable and moid in last_full),
                key=lambda moid: (
                    moid in known_light_failed,
                    known_light_failed.get(moid) or known_light_read.get(moid) or _NEVER,
                    moid,
                ),
            )

        def plan(light: Mapping[str, LightStates]) -> LightPlan:
            result = plan_light(light, schedule.stored, ignored=known_ignored, after_full=known_after_full)
            # 窓の中で状態の変化の full をすでに 2 回頼んだホストは頼まない（変化の行は記録する）。
            result.throttled = {
                moid for moid in result.changed if requests_in_window(moid) >= CHANGE_FULLS_PER_WINDOW
            }
            planned["plan"] = result
            return result

        def select_requested(
            instance_uuid: str, hosts: Mapping[str, PathHost], light: Mapping[str, LightStates]
        ) -> list[str]:
            """この回の light が頼んだ full（読めるホストで、読み直しの間隔の中にいないもの。moid の順）。

            (a) で読む要求と合わせて ``REQUESTED_FULLS_PER_RUN`` 台まで。残りは保存の側が持ち越す。
            """
            if not same_vcenter(instance_uuid) or not light:
                return []
            wanted = sorted(
                moid
                for moid in plan(light).requested
                if moid in hosts and hosts[moid].readable and moid not in known_retries
            )
            return wanted[: max(0, REQUESTED_FULLS_PER_RUN - requested_in_due[0])]

        def select_due(instance_uuid: str, hosts: Mapping[str, PathHost]) -> list[str]:
            """E2a の並び。前の回から持ち越した要求・PDL・APD のイベント・窓が明けた見送りは、light の前に読む。

            要求で読むホストは ``REQUESTED_FULLS_PER_RUN`` 台まで（要求の古い順。残りは次の回）。
            """
            same = same_vcenter(instance_uuid)
            requested: dict[str, datetime] = {}
            urgent: dict[str, datetime] = {}
            if same:
                requested = dict(known_requests)
                # イベントの時刻は vCenter・ESXi の時計なので、この回の時刻で頭打ちにする。
                urgent = {moid: min(occurred, at) for moid, occurred in event_hosts.items()}
                for moid, deferred_at in known_deferred.items():
                    if requests_in_window(moid) < CHANGE_FULLS_PER_WINDOW:
                        # 上限で待つあいだに再び変わって要求の時刻が新しくなっても、古いほうで並べる。
                        requested[moid] = min(requested.get(moid, deferred_at), deferred_at)
            def order(asked: Mapping[str, datetime], first: Mapping[str, datetime]) -> list[str]:
                return select_due_hosts(
                    hosts,
                    last_full if same else {},
                    now=at,
                    full_interval=full_interval,
                    interval=interval,
                    retries=known_retries if same else {},
                    requested=asked,
                    requested_limit=REQUESTED_FULLS_PER_RUN,
                    urgent=first,
                )

            due = order(requested, urgent)
            # 要求が無いときの並びとの差が、要求として読む台数（初めて・期限の来たホストは数えない）。
            requested_in_due[0] = len(due) - len(order({}, {}))
            return due

        if settings.mock_mode:
            read = mock_storage_paths(at, vcenter_name=vcenter.name, select_due=select_due)
        else:
            progress = ReadProgress()
            try:
                read = await storage_jobs.read_in_thread(
                    _reads,
                    closed=_reads_closed,
                    vcenter_id=vcenter.id,
                    timeout=_read_timeout(settings),
                    name=f"storage-paths-{vcenter.id}",
                    read=lambda deadline: read_vcenter_paths(
                        vcenter,
                        settings,
                        deadline=deadline,
                        select_due=select_due,
                        progress=progress,
                        select_light=select_light,
                        select_requested=select_requested,
                    ),
                )
            except InventoryReadTimeout:
                # ホストの一覧を読めていれば、読めた分を保存する（返らなかった 1 台は失敗に数える）。
                taken = progress.take()
                if taken is None:
                    raise
                read = taken
            if "plan" not in planned and read.light and same_vcenter(read.instance_uuid):
                # light の途中で時間切れになった回も、読めた light の変化で full の要求を持ち越す。
                plan(read.light)
        observed = read
        save = await storage_jobs.save_under_lock(
            settings,
            vcenter.id,
            lambda session: persist_storage_paths(
                session, vcenter.id, observed, retries=retries, plan=planned.get("plan"), memory=memory
            ),
        )
        # 保存（commit まで）が通ったので、写しを記録に戻す。
        _retries.setdefault(vcenter.id, {}).clear()
        _retries[vcenter.id].update(retries)
        _light_memory.setdefault(vcenter.id, LightMemory()).take(memory)
    except Exception as exc:
        error = await record_storage_paths_failure(settings, vcenter.id, exc)
        if read is None:
            return StoragePathResult(error=error)
        return _counts(read, None, error, event_hosts=len(event_hosts))
    result = _counts(read, save, event_hosts=len(event_hosts))
    logger.info(
        "storage paths sync vcenter_id=%s hosts=%d due=%d read=%d carried=%d failed=%d retrying=%d "
        "luns=%d paths=%d complete=%s light=%d light_failed=%d light_skipped=%d light_changed=%d mismatched=%d "
        "event_hosts=%d requested=%d throttled=%d",
        vcenter.id,
        result.hosts,
        result.due_hosts,
        result.read_hosts,
        result.carried_hosts,
        result.failed_hosts,
        result.retrying_hosts,
        result.luns,
        result.paths,
        result.complete,
        result.light_hosts,
        result.light_failed_hosts,
        result.light_skipped_hosts,
        result.light_changed_hosts,
        result.mismatched_hosts,
        result.event_hosts,
        result.requested_hosts,
        result.throttled_hosts,
    )
    return result


async def sync_storage_paths(settings: Settings) -> None:
    """有効な vCenter を順に読み、失敗したときも次の vCenter へ進む（スケジューラのジョブ）。"""
    if not (settings.inventory_sync_enabled and settings.storage_paths_enabled):
        return
    try:
        vcenters = await storage_jobs.enabled_vcenters(settings)
        # 削除・無効にした vCenter の記録（再試行と light）を外す（辞書が増え続けない）。
        alive = {vcenter.id for vcenter in vcenters}
        for table in (_retries, _light_memory):
            for vcenter_id in [key for key in table if key not in alive]:
                del table[vcenter_id]
        for vcenter in vcenters:
            await sync_storage_paths_once(settings, vcenter)
    except Exception as exc:
        # トレースバックは出さない（例外の本文に名前が入り得るため。型の名前と定型句だけ）。
        logger.warning("storage paths sync job failed: %s", inventory._failure_text(exc))
