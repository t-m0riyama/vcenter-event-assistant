"""データストアと LUN の対応と、NFS の接続先を読む（Issue #562 の PR C、計画書 2.3・2.9）。

Datastore の ``name``・``summary.type``・``summary.accessible``・``info``・``host`` を、Datastore だけの
ContainerView の 1 つの要求で読む（関係の収集とは別の要求）。パスは道具（PR B）と共有する
``DATASTORE_PATHS`` で、派生型を経由するパス（``info.vmfs.extent`` など）は使わない。

- VMFS（``VmfsDatastoreInfo``）は、エクステントの ``diskName`` と ``vmfs.local`` を ``device_element``
  （計画書 2.2）で要素にする。修飾が要る要素は、マウントしているホストごとに作る。
- NFS（``NasDatastoreInfo``）は LUN を持たないので対応にせず、``info.nas`` から ``storage.nfs`` の値を作る。
  接続先（リモートのホストとパス）はそのまま持つ（8.3 の N3）。``userName`` は持たない。
- ここでは pyVmomi の値を持たない形に直すだけで、保存の規則（持ち越し・閉じ方）は
  ``services/storage_mapping.py`` が決める。
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pyVmomi import vim

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.config_values import Value
from vcenter_event_assistant.collectors.inventory_config import PropertyRow, read_overview
from vcenter_event_assistant.collectors.storage_paths import (
    DATASTORE_PATHS,
    device_element,
    device_prefix,
    nfs_server_key,
    read_mounts,
)

STORAGE_MAPPING_PATHS: dict[Any, tuple[str, ...]] = {vim.Datastore: DATASTORE_PATHS}
# 表の列の長さ（計画書 2.3）。要素は Issue #564 の要素の列と同じ 512 文字まで。
MAX_ELEMENT = 512
MAX_DISK_NAME = 1024
MAX_DATASTORE_NAME = 1024
# storage.nfs の値の文字列の上限。ホスト名は 253 文字までなので 255 で切る。パスは値の上限（4 KB）で
# 要約に回すので、ここでは制御文字を除くだけにする（長さは保存の規則の要約が扱う）。
MAX_NFS_HOST = 255
MAX_NFS_TEXT = 64
MAX_NFS_NAMES = 16

_CONTROL = re.compile("[\x00-\x1f\x7f]")
_PARTITION = re.compile(r"(.+):(\d+)")


@dataclass(slots=True)
class MappingDatastore:
    name: str | None
    datastore_type: str | None
    accessible: bool | None
    # 5 つのパスのどれかが missingSet に入ったら偽。保存の側が、このデータストアを持ち越す。
    readable: bool
    # vmfs・nas・other。info を読めなければ unknown。
    kind: str
    # VMFS で info.vmfs があるか（無ければ持ち越す。届かないときに欠けるかは未確認）。
    vmfs_present: bool = False
    # 要素 → 読んだ diskName（1,024 文字で切ったもの）。
    devices: dict[str, str] = field(default_factory=dict)
    # storage.nfs の値。NFS で info.nas が無ければ None。
    nfs: dict[str, Value] | None = None
    # 修飾の要る要素を、マウントしているホストが無い（moid の無いマウントを含む）ために作れなかった。
    # 保存の側は、このデータストアの対応を閉じずに持ち越す。
    incomplete: bool = False


@dataclass(slots=True)
class StorageMappingRead:
    instance_uuid: str
    # 読み始めの時刻（verified_at と、対応の valid_from・valid_to に使う）と、読み終えた時刻。
    started_at: datetime
    observed_at: datetime
    datastores: dict[str, MappingDatastore] = field(default_factory=dict)
    # diskName の形の件数（partition・other・empty・no_host）。警告に件数だけを出す。
    forms: Counter[str] = field(default_factory=Counter)


def _clean(value: Any, limit: int | None) -> str | None:
    if not isinstance(value, str):
        return None
    text = _CONTROL.sub("", value)
    return text if limit is None else text[:limit]


def disk_device(disk_name: Any) -> tuple[str | None, str]:
    """エクステントの ``diskName`` からデバイス ID と形を取る（計画書 2.3）。

    形は exact（そのまま）・partition（末尾の ``:番号`` を除いた）・other（既知の接頭辞でない。
    そのまま使い、ホストで修飾される）・empty（空。対応にしない）。検証用の実機では diskName と
    canonicalName は同じ形だった（1.5）。区画の番号の付いた形は確かめていない。
    """
    if not isinstance(disk_name, str) or not disk_name:
        return None, "empty"
    if device_prefix(disk_name) is None:
        return disk_name, "other"
    match = _PARTITION.fullmatch(disk_name)
    # 末尾の「:数字」だけを外す（mpx.vmhba0:C0:T0:L0 の L0 は外れない）。PR D の照会でも同じ規則で外す。
    if match is not None and device_prefix(match.group(1)) is not None:
        return match.group(1), "partition"
    return disk_name, "exact"


def _fit_element(element: str) -> str:
    # 512 文字を超える要素は SHA-256 の先頭 32 文字にする（Issue #564 の計画の 3.5 と同じ規則）。
    if len(element) <= MAX_ELEMENT:
        return element
    return hashlib.sha256(element.encode("utf-8")).hexdigest()[:32]


def nfs_value(nas: Any) -> dict[str, Value]:
    """``storage.nfs`` の値（計画書 2.9・8.3 の N3）。接続先はそのまま、``userName`` は入れない。"""
    names = [n for n in (getattr(nas, "remoteHostNames", None) or ()) if isinstance(n, str) and n]
    protocol_endpoint = getattr(nas, "protocolEndpoint", None)
    kept = [_clean(n, MAX_NFS_HOST) or "" for n in names[:MAX_NFS_NAMES]]
    return {
        "type": _clean(getattr(nas, "type", None), MAX_NFS_TEXT),
        "security_type": _clean(getattr(nas, "securityType", None), MAX_NFS_TEXT),
        "protocol_endpoint": protocol_endpoint if isinstance(protocol_endpoint, bool) else None,
        "remote_host": _clean(getattr(nas, "remoteHost", None), MAX_NFS_HOST),
        "remote_path": _clean(getattr(nas, "remotePath", None), None),
        "remote_host_names": list(kept) if kept else None,
        "remote_host_names_count": len(names),
        "server_key": _clean(nfs_server_key(nas), None),
    }


def _kind(row: PropertyRow) -> str:
    if "info" in row.missing or "info" not in row.props:
        return "unknown"
    info = row.props["info"]
    if isinstance(info, vim.host.VmfsDatastoreInfo):
        return "vmfs"
    if isinstance(info, vim.host.NasDatastoreInfo):
        return "nas"
    return "other"


def _devices(row: PropertyRow, forms: Counter[str], datastore: MappingDatastore) -> None:
    volume = getattr(row.props["info"], "vmfs", None)
    if volume is None:
        return
    datastore.vmfs_present = True
    local = getattr(volume, "local", None)
    local = local if isinstance(local, bool) else None
    mounts = read_mounts(row.get("host"))
    hosts = sorted({m.host for m in mounts if m.host})
    # moid の無いマウント（応答の欠け）は、そのホストの要素を作れない。
    unnamed = sum(not m.host for m in mounts)
    devices = datastore.devices
    for extent in getattr(volume, "extent", None) or ():
        disk_name = getattr(extent, "diskName", None)
        device_id, form = disk_device(disk_name)
        if form != "exact":
            forms[form] += 1
        if device_id is None:
            continue
        stored = str(disk_name)[:MAX_DISK_NAME]
        shared = device_element(device_id, host_moid="", local=local)
        if not shared.startswith("/"):
            devices[_fit_element(shared)] = stored
            continue
        if not hosts or unnamed:
            forms["no_host"] += 1
            datastore.incomplete = True
        for host in hosts:
            devices[_fit_element(device_element(device_id, host_moid=host, local=local))] = stored


def normalize_storage_mapping(
    rows: Iterable[PropertyRow],
    *,
    instance_uuid: str,
    started_at: datetime,
    observed_at: datetime,
) -> StorageMappingRead:
    """ContainerView の行を、データストアごとの対応と NFS の値に直す。"""
    read = StorageMappingRead(instance_uuid, started_at, observed_at)
    for row in rows:
        if row.ref._wsdlName != "Datastore":
            continue
        moid = str(row.ref._moId)
        accessible = row.get("summary.accessible")
        datastore = MappingDatastore(
            name=_clean(row.get("name"), MAX_DATASTORE_NAME),
            datastore_type=_clean(row.get("summary.type"), MAX_NFS_TEXT),
            accessible=accessible if isinstance(accessible, bool) else None,
            readable=not (row.missing & set(DATASTORE_PATHS)),
            kind=_kind(row),
        )
        if datastore.readable and datastore.kind == "vmfs":
            _devices(row, read.forms, datastore)
        elif datastore.readable and datastore.kind == "nas":
            nas = getattr(row.props["info"], "nas", None)
            datastore.nfs = nfs_value(nas) if nas is not None else None
        read.datastores[moid] = datastore
    return read


def read_storage_mapping(
    content: Any, *, deadline: float, timeout_error: type[TimeoutError]
) -> StorageMappingRead:
    """1 つの要求でデータストアを読む。ページの間で ``deadline`` を過ぎたら打ち切る。"""
    instance_uuid = str(content.about.instanceUuid)
    rows, started_at = read_overview(
        content, STORAGE_MAPPING_PATHS, deadline=deadline, timeout_error=timeout_error
    )
    return normalize_storage_mapping(
        rows, instance_uuid=instance_uuid, started_at=started_at, observed_at=utcnow()
    )
