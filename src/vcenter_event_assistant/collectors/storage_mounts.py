"""ホストごとのマウントの状態を読む（Issue #562 の PR E1、計画書 2.9）。

Datastore の ``summary.type``・``summary.accessible``・``host`` と、HostSystem の ``name``・
``runtime.connectionState`` を、1 つの ContainerView の要求で読む（ホストごとの呼び出しにしない）。
応答はマウントの数に比例する。読み方と値の形は ``collectors/storage_paths.py`` で道具と共有する。

ここでは pyVmomi の値を持たない形に直すだけで、保存の規則（持ち越し・消え方）は
``services/storage_mounts.py`` が決める。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pyVmomi import vim

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.inventory_config import PropertyRow, read_overview
from vcenter_event_assistant.collectors.storage_paths import (
    MOUNT_DATASTORE_PATHS,
    MOUNT_HOST_PATHS,
    MountReading,
    read_mounts,
)

STORAGE_MOUNT_PATHS: dict[Any, tuple[str, ...]] = {
    vim.HostSystem: MOUNT_HOST_PATHS,
    vim.Datastore: MOUNT_DATASTORE_PATHS,
}
_CONNECTION = "runtime.connectionState"


@dataclass(frozen=True, slots=True)
class MountHost:
    name: str | None
    # 読めなかったら None（保存の側で持ち越す）。
    connection: str | None


@dataclass(slots=True)
class MountDatastore:
    datastore_type: str | None
    # summary.accessible（値には入れない。件数をログに出すだけ）。
    accessible: bool | None
    # 3 つのパスのどれかが missingSet に入ったら偽。保存の側が、このデータストアの要素を持ち越す。
    readable: bool
    mounts: list[MountReading] = field(default_factory=list)


@dataclass(slots=True)
class StorageMountRead:
    instance_uuid: str
    # 読み始めの時刻（verified_at に使う）と、読み終えた時刻。
    started_at: datetime
    observed_at: datetime
    hosts: dict[str, MountHost] = field(default_factory=dict)
    datastores: dict[str, MountDatastore] = field(default_factory=dict)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def normalize_storage_mounts(
    rows: Iterable[PropertyRow],
    *,
    instance_uuid: str,
    started_at: datetime,
    observed_at: datetime,
) -> StorageMountRead:
    """ContainerView の行を、ホストとデータストアの形に直す。

    propSet に ``host`` が無い（missingSet でもない）データストアは、マウントが 0 件として扱う
    （pyVmomi は空の配列を返さないことがある。実機では確かめていない）。
    """
    read = StorageMountRead(instance_uuid, started_at, observed_at)
    for row in rows:
        moid = str(row.ref._moId)
        kind = row.ref._wsdlName
        if kind == "HostSystem":
            read.hosts[moid] = MountHost(
                name=_text(row.get("name")),
                connection=_text(row.get(_CONNECTION)),
            )
        elif kind == "Datastore":
            readable = not (row.missing & set(MOUNT_DATASTORE_PATHS))
            accessible = row.get("summary.accessible")
            read.datastores[moid] = MountDatastore(
                datastore_type=_text(row.get("summary.type")),
                accessible=accessible if isinstance(accessible, bool) else None,
                readable=readable,
                mounts=read_mounts(row.get("host")) if readable else [],
            )
    return read


def read_storage_mounts(
    content: Any, *, deadline: float, timeout_error: type[TimeoutError]
) -> StorageMountRead:
    """1 つの要求でホストとデータストアを読む。ページの間で ``deadline`` を過ぎたら打ち切る。"""
    instance_uuid = str(content.about.instanceUuid)
    rows, started_at = read_overview(
        content, STORAGE_MOUNT_PATHS, deadline=deadline, timeout_error=timeout_error
    )
    return normalize_storage_mounts(
        rows, instance_uuid=instance_uuid, started_at=started_at, observed_at=utcnow()
    )
