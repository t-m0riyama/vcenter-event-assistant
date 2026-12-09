"""LUN とパスの full の読み取り（Issue #562 の PR E2a、計画書 2.5）。

1. HostSystem の ``name``・``runtime.connectionState``・``runtime.inMaintenanceMode`` を、1 つの
   ContainerView の要求で読む（消えたホストの行の掃除と、full を読むホストの選択に使う）。
2. 呼び出し元（``select_due``）が選んだホストだけを、``read_host_pages(..., page_size=1)`` の 1 回の
   呼び出しで 1 台ずつ読む（続けて 3 台失敗したら打ち切る規則が効くように、1 回の呼び出しに渡す）。
   ページごとに値の形に直し、pyVmomi の値を持ち続けない。

ここでは値の形に直すだけで、保存の規則（持ち越し・掃除）は ``services/storage_paths.py`` が決める。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pyVmomi import vim

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.entity_state import _fault_name, read_host_pages
from vcenter_event_assistant.collectors.inventory_config import PropertyRow, read_overview
from vcenter_event_assistant.collectors.storage_path_values import (
    HostPathValues,
    host_values,
    path_name_shape,
)
from vcenter_event_assistant.collectors.storage_paths import HOST_FULL_PATHS, read_luns

PATH_HOST_PATHS: tuple[str, ...] = ("name", "runtime.connectionState", "runtime.inMaintenanceMode")
_SCSI_LUN, _MULTIPATH, _HBA = HOST_FULL_PATHS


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

    # ok = 値を作った、missing = パスが missingSet に入った（権限の欠けなど）、
    # empty = LUN が 1 つも返らなかった（pyVmomi は空の配列を返さないことがあり、応答の欠けと区別できない）。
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
    # 上限の時間か、続けての失敗で打ち切らず、選んだホストを最後まで試したか。
    complete: bool = True
    # 続けての失敗で打ち切ったときの例外の型の名前。
    error: str | None = None
    # 実機の確かめ用の分布（パスの名前の形と状態。名前そのものは持たない）。
    shapes: Counter[str] = field(default_factory=Counter)
    states: Counter[str] = field(default_factory=Counter)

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


def _full(row: PropertyRow, read: StoragePathRead) -> HostFull:
    if row.missing & {_SCSI_LUN, _MULTIPATH}:
        return HostFull("missing")
    luns = read_luns(row.get(_SCSI_LUN), row.get(_MULTIPATH))
    if not luns:
        return HostFull("empty")
    moid = str(row.ref._moId)
    for lun in luns:
        for path in lun.paths:
            read.shapes[path_name_shape(path.name)] += 1
            read.states[path.state if isinstance(path.state, str) else "none"] += 1
    return HostFull("ok", host_values(moid, luns))


def read_storage_paths(
    content: Any,
    *,
    select_due: Callable[[str, Mapping[str, PathHost]], list[str]],
    deadline: float,
    full_deadline: float,
    timeout_error: type[TimeoutError],
) -> StoragePathRead:
    """ホストの一覧を読み、``select_due`` が選んだホストの full を 1 台ずつ読む。

    ``full_deadline`` を過ぎたら、次のホストの要求を始めない（実行中の 1 台は ``deadline`` の
    内で終わるように、呼び出し元が余裕を取る）。続けての失敗で打ち切り、1 台も読めていなければ
    その例外を送出する。
    """
    instance_uuid = str(content.about.instanceUuid)
    rows, started_at = read_overview(
        content, {vim.HostSystem: PATH_HOST_PATHS}, deadline=deadline, timeout_error=timeout_error
    )
    read = StoragePathRead(instance_uuid, started_at, started_at)
    read.hosts = {str(row.ref._moId): _host(row) for row in rows}
    read.due = list(select_due(instance_uuid, read.hosts))

    def on_page(page: list[PropertyRow]) -> None:
        for row in page:
            read.full[str(row.ref._moId)] = _full(row, read)

    pages = read_host_pages(
        content,
        read.due,
        HOST_FULL_PATHS,
        deadline=min(deadline, full_deadline),
        on_page=on_page,
        page_size=1,
    )
    read.failed_hosts = set(pages.failed)
    read.complete = pages.complete
    if pages.error is not None:
        if not read.full:
            raise pages.error
        read.error = _fault_name(pages.error)
    read.observed_at = utcnow()
    return read
