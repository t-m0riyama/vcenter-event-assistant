"""LUN とパスの full の読み取り（Issue #562 の PR E2a、計画書 2.5）。

1. HostSystem の ``name``・``runtime.connectionState``・``runtime.inMaintenanceMode`` を、1 つの
   ContainerView の要求で読む（消えたホストの行の掃除と、full を読むホストの選択に使う）。
2. 呼び出し元（``select_due``）が選んだホストだけを、``read_host_pages(..., page_size=1)`` の 1 回の
   呼び出しで 1 台ずつ読む（続けて 3 台失敗したら打ち切る規則が効くように、1 回の呼び出しに渡す）。
   ページごとに値の形に直し、pyVmomi の値を持ち続けない。要求するのは ``scsiLun`` と
   ``multipathInfo`` だけ（``hostBusAdapter`` は E2a で使わないので受け取らない）。
   PR E2b: full の前に、``select_light`` が選んだホストの light（``config.multipathState``）を
   20 台ずつ（``SENSOR_PAGE_SIZE``）読み、その結果を ``select_due`` に渡す（状態の変化・名前の
   食い違いで full を要求するため）。light の失敗・打ち切りは送出せず、full へ進む。
3. 途中の結果は ``ReadProgress`` に置く。呼び出し元が時間切れで待つのをやめたら、その時点の結果を
   取り（返らなかった要求のホストは失敗に数える）、それ以降のページは足さない。

ここでは値の形に直すだけで、保存の規則（持ち越し・掃除）は ``services/storage_paths.py`` が決める。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from threading import Lock
from time import monotonic
from typing import Any, Literal

from pyVmomi import vim

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.entity_state import SENSOR_PAGE_SIZE, _fault_name, read_host_pages
from vcenter_event_assistant.collectors.inventory_config import PropertyRow, read_overview
from vcenter_event_assistant.collectors.storage_path_values import (
    HostPathValues,
    LightStates,
    host_values,
    light_states,
)
from vcenter_event_assistant.collectors.storage_paths import HOST_FULL_PATHS, HOST_LIGHT_PATHS, read_luns

PATH_HOST_PATHS: tuple[str, ...] = ("name", "runtime.connectionState", "runtime.inMaintenanceMode")
# full で要求する項目（HOST_FULL_PATHS から hostBusAdapter を除く。道具は 3 つとも読む）。
PATH_FULL_PATHS: tuple[str, ...] = HOST_FULL_PATHS[:2]
_SCSI_LUN, _MULTIPATH = PATH_FULL_PATHS
(_LIGHT,) = HOST_LIGHT_PATHS


@dataclass(frozen=True, slots=True)
class PathHost:
    name: str | None
    # 読めなかったら None。
    connection: str | None
    maintenance: bool | None

    @property
    def readable(self) -> bool:
        """full を読んでよいホストか（接続中で、メンテナンスモードでないと分かっている）。"""
        return self.connection == "connected" and self.maintenance is False


@dataclass(slots=True)
class HostFull:
    """1 台の full の結果。``values`` が None のホストは、保存の側で持ち越す。"""

    # ok = 値を作った、missing = パスが missingSet に入った（権限の欠けなど）か、scsiLun があるのに
    # multipathInfo が返らなかった、empty = LUN が 1 つも返らなかった（pyVmomi は空の配列を返さない
    # ことがあり、応答の欠けと区別できない。前の行が無ければ保存の側で 0 件として扱う）。
    reason: Literal["ok", "missing", "empty"]
    values: HostPathValues | None = None


@dataclass(slots=True)
class StoragePathRead:
    instance_uuid: str
    # ホストの一覧の読み始めの時刻（verified_at と paths_full_read_at に使う）と、読み終えた時刻。
    started_at: datetime
    observed_at: datetime
    hosts: dict[str, PathHost] = field(default_factory=dict)
    due: list[str] = field(default_factory=list)
    full: dict[str, HostFull] = field(default_factory=dict)
    failed_hosts: set[str] = field(default_factory=set)
    # light の結果と、light を読めなかったホスト（要求の失敗・missingSet。PR E2b）。
    light: dict[str, LightStates] = field(default_factory=dict)
    light_failed: set[str] = field(default_factory=set)
    # 上限の時間か、続けての失敗で打ち切らず、選んだホストを最後まで試したか。
    complete: bool = True
    # 続けての失敗で打ち切ったときの例外の型の名前（ホストの一覧を読めていれば送出しない）。
    error: str | None = None

    @property
    def failed(self) -> int:
        return len(self.failed_hosts)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _host(row: PropertyRow) -> PathHost:
    maintenance = row.get("runtime.inMaintenanceMode")
    return PathHost(
        name=_text(row.get("name")),
        connection=_text(row.get("runtime.connectionState")),
        maintenance=maintenance if isinstance(maintenance, bool) else None,
    )


class ReadProgress:
    """読み取りのスレッドと、時間切れで待つのをやめた呼び出し元が共有する途中の結果。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._read: StoragePathRead | None = None
        self._requesting: list[str] = []
        # 失敗したホスト（起きた時点で載せる。時間切れの後も再試行の記録に入れるため）。
        self._failed: set[str] = set()
        self._closed = False

    def start(self, read: StoragePathRead) -> None:
        """ホストの一覧と読むホストが決まった結果を置く（これより前に待つのをやめたら None を取る）。"""
        with self._lock:
            if not self._closed:
                self._read = read

    def requesting(self, moids: list[str]) -> None:
        with self._lock:
            self._requesting = list(moids)

    def add_light(self, row: PropertyRow) -> None:
        with self._lock:
            if self._closed or self._read is None:
                return
            moid = str(row.ref._moId)
            if _LIGHT in row.missing:
                self._read.light_failed.add(moid)
            else:
                self._read.light[moid] = light_states(row.get(_LIGHT))

    def light_failed(self, moid: str) -> None:
        with self._lock:
            if not self._closed and self._read is not None:
                self._read.light_failed.add(moid)

    def unread_light(self, hosts: list[str]) -> list[str]:
        with self._lock:
            if self._read is None:
                return []
            done = self._read.light.keys() | self._read.light_failed
            return [moid for moid in hosts if moid not in done]

    def light(self) -> dict[str, LightStates]:
        with self._lock:
            return dict(self._read.light) if self._read is not None else {}

    def set_due(self, due: list[str]) -> None:
        with self._lock:
            if self._read is not None:
                self._read.due = list(due)

    def failed(self, moid: str) -> None:
        with self._lock:
            if not self._closed:
                self._failed.add(moid)

    def add(self, moid: str, full: HostFull) -> None:
        with self._lock:
            if not self._closed and self._read is not None:
                self._read.full[moid] = full

    def take(self) -> StoragePathRead | None:
        """待つのをやめた時点の結果。返らなかった要求のホストを失敗に数え、以後の追加を受けない。"""
        with self._lock:
            self._closed = True
            if self._read is None:
                return None
            read = self._read
            pending = {moid for moid in self._requesting if moid not in read.full}
            return replace(
                read,
                hosts=dict(read.hosts),
                due=list(read.due),
                full=dict(read.full),
                light=dict(read.light),
                light_failed=set(read.light_failed),
                failed_hosts=set(read.failed_hosts) | self._failed | pending,
                complete=False,
                observed_at=utcnow(),
            )


def _full(row: PropertyRow) -> HostFull:
    if row.missing & {_SCSI_LUN, _MULTIPATH}:
        return HostFull("missing")
    if row.get(_MULTIPATH) is None and row.get(_SCSI_LUN):
        # パスの一覧が無いまま値を作ると、すべてのパスが removed になる。
        return HostFull("missing")
    luns = read_luns(row.get(_SCSI_LUN), row.get(_MULTIPATH))
    if not luns:
        return HostFull("empty")
    return HostFull("ok", host_values(str(row.ref._moId), luns))


def read_storage_paths(
    content: Any,
    *,
    select_due: Callable[[str, Mapping[str, PathHost], Mapping[str, LightStates]], list[str]],
    deadline: float,
    full_deadline: float,
    timeout_error: type[TimeoutError],
    progress: ReadProgress | None = None,
    select_light: Callable[[str, Mapping[str, PathHost]], list[str]] | None = None,
) -> StoragePathRead:
    """ホストの一覧を読み、``select_due`` が選んだホストの full を 1 台ずつ読む。

    ``full_deadline`` を過ぎたら、次のホストの要求を始めない（実行中の 1 台は ``deadline`` の
    内で終わるように、呼び出し元が余裕を取る）。続けての失敗で打ち切っても、ホストの一覧を
    読めていれば送出せず、``error`` に型の名前を残す（消えたホストの掃除と時期の記録に一覧を使う）。
    """
    progress = progress or ReadProgress()
    instance_uuid = str(content.about.instanceUuid)
    rows, started_at = read_overview(
        content, {vim.HostSystem: PATH_HOST_PATHS}, deadline=deadline, timeout_error=timeout_error
    )
    read = StoragePathRead(instance_uuid, started_at, started_at)
    read.hosts = {str(row.ref._moId): _host(row) for row in rows}
    progress.start(read)
    light_hosts = list(select_light(instance_uuid, read.hosts)) if select_light is not None else []
    if light_hosts:

        def on_light(page: list[PropertyRow]) -> None:
            for row in page:
                progress.add_light(row)

        # 失敗・打ち切り・時間の上限でも送出せず、full へ進む（読めなかったホストは light_failed）。
        # light は、full の上限までの残りの半分までだけ要求を始める（遅い light が、時期の来た
        # ホストの full の時間を食い尽くさない）。
        limit = min(deadline, full_deadline)
        now = monotonic()
        read_host_pages(
            content,
            light_hosts,
            HOST_LIGHT_PATHS,
            deadline=now + max(0.0, limit - now) / 2,
            on_page=on_light,
            page_size=SENSOR_PAGE_SIZE,
            on_failure=progress.light_failed,
        )
        # 打ち切り・時間の上限で要求しなかったホストも、light を読めなかったホストに数える。
        for moid in progress.unread_light(light_hosts):
            progress.light_failed(moid)
    progress.set_due(list(select_due(instance_uuid, read.hosts, progress.light())))

    def on_page(page: list[PropertyRow]) -> None:
        for row in page:
            progress.add(str(row.ref._moId), _full(row))

    pages = read_host_pages(
        content,
        read.due,
        PATH_FULL_PATHS,
        deadline=min(deadline, full_deadline),
        on_page=on_page,
        page_size=1,
        on_request=progress.requesting,
        on_failure=progress.failed,
    )
    read.failed_hosts = set(pages.failed)
    read.complete = pages.complete
    if pages.error is not None:
        read.error = _fault_name(pages.error)
    read.observed_at = utcnow()
    return read
