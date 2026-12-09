"""LUN とパスの light の読み取り（Issue #562 の PR E2b、計画書 2.5）。

- light はホストの ``config.multipathState`` だけを読む。パスの名前と状態の組だけを含む。
- ``compare_path_names`` は、案 C の前提（light のパスの名前の集合が full と一致する。計画書 8.3 の
  S1）を実機で確かめるために、1 台のホストの light と full を読み、件数と名前の形（接頭辞）の
  分布だけを返す。パスの名前・デバイス ID・ホスト名・moid は返さない。vCenter にも DB にも書かない。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from pyVmomi import vim

from vcenter_event_assistant.collectors.entity_state import _fault_name, read_host_pages
from vcenter_event_assistant.collectors.inventory_config import PropertyRow, read_overview
from vcenter_event_assistant.collectors.storage_path_reads import (
    PATH_FULL_PATHS,
    PATH_HOST_PATHS,
    _host,
)
from vcenter_event_assistant.collectors.storage_path_values import path_name_shape
from vcenter_event_assistant.collectors.storage_paths import HOST_LIGHT_PATHS, mount_text, read_luns

(_LIGHT,) = HOST_LIGHT_PATHS
_SCSI_LUN, _MULTIPATH = PATH_FULL_PATHS


@dataclass(slots=True)
class LightStates:
    """1 台のホストの light の結果（パスの名前 → 状態）。"""

    states: dict[str, str | None] = field(default_factory=dict)
    # 名前の無いパスと、同じ名前の 2 本目以降（最初の 1 つを残す）。
    unnamed: int = 0
    duplicate: int = 0


def light_states(value: Any) -> LightStates:
    """``HostMultipathStateInfo`` を、パスの名前と状態の組にする（状態は full と同じく 64 文字まで）。"""
    result = LightStates()
    for path in getattr(value, "path", None) or ():
        name = getattr(path, "name", None)
        if not isinstance(name, str) or not name:
            result.unnamed += 1
            continue
        if name in result.states:
            result.duplicate += 1
            continue
        result.states[name] = mount_text(getattr(path, "pathState", None))
    return result


@dataclass(slots=True)
class PathNameComparison:
    """1 台のホストの light と full のパスの名前の集合の比べ（件数と名前の形だけ）。"""

    hosts: int = 0
    readable_hosts: int = 0
    # ok・missing（missingSet）・not_returned（応答に無い）・failed（要求の失敗）・not_read（読むホストが無い）。
    light: str = "not_read"
    full: str = "not_read"
    light_paths: int = 0
    full_paths: int = 0
    matched: int = 0
    light_only: int = 0
    full_only: int = 0
    # 一致した名前のうち、light と full で状態が違う数（2 つの要求の間の変化でも起きる）。
    state_differs: int = 0
    # full の側で、disk でない LUN（E2a は記録しない）のパスの数。
    full_non_disk_paths: int = 0
    light_unnamed: int = 0
    light_duplicate: int = 0
    light_shapes: dict[str, int] = field(default_factory=dict)
    full_shapes: dict[str, int] = field(default_factory=dict)
    # 失敗した要求の例外の型の名前。
    error: str | None = None


def _shapes(names: Iterable[str]) -> dict[str, int]:
    return dict(Counter(path_name_shape(name) for name in names))


def _read_one(
    content: Any, moid: str, paths: tuple[str, ...], deadline: float
) -> tuple[str, PropertyRow | None, str | None]:
    rows: list[PropertyRow] = []
    pages = read_host_pages(content, [moid], paths, deadline=deadline, on_page=rows.extend, page_size=1)
    if pages.failed:
        return "failed", None, _fault_name(next(iter(pages.failed.values())))
    row = next((r for r in rows if str(r.ref._moId) == moid), None)
    if row is None:
        return "not_returned", None, None
    if row.missing & set(paths):
        return "missing", None, None
    return "ok", row, None


def compare_path_names(
    content: Any,
    *,
    deadline: float,
    timeout_error: type[TimeoutError],
    host_moid: str | None = None,
) -> PathNameComparison:
    """1 台のホスト（省くと、読めるホストのうち moid の順で最初の 1 台）の light と full を読み比べる。"""
    rows, _ = read_overview(
        content, {vim.HostSystem: PATH_HOST_PATHS}, deadline=deadline, timeout_error=timeout_error
    )
    hosts = {str(row.ref._moId): _host(row) for row in rows}
    result = PathNameComparison(hosts=len(hosts), readable_hosts=sum(h.readable for h in hosts.values()))
    readable = sorted(moid for moid, h in hosts.items() if h.readable)
    moid = host_moid if host_moid is not None else (readable[0] if readable else None)
    if moid is None:
        return result

    result.light, row, error = _read_one(content, moid, HOST_LIGHT_PATHS, deadline)
    light = light_states(row.get(_LIGHT)) if row is not None else LightStates()
    result.light_unnamed, result.light_duplicate = light.unnamed, light.duplicate
    result.full, row, full_error = _read_one(content, moid, PATH_FULL_PATHS, deadline)
    result.error = error or full_error
    full: dict[str, str | None] = {}
    if row is not None:
        for lun in read_luns(row.get(_SCSI_LUN), row.get(_MULTIPATH)):
            for path in lun.paths:
                if path.name and path.name not in full:
                    full[path.name] = mount_text(path.state)
                    result.full_non_disk_paths += lun.lun_type not in (None, "disk")

    result.light_paths, result.full_paths = len(light.states), len(full)
    both = light.states.keys() & full.keys()
    result.matched = len(both)
    result.light_only = len(light.states.keys() - full.keys())
    result.full_only = len(full.keys() - light.states.keys())
    result.state_differs = sum(light.states[name] != full[name] for name in both)
    result.light_shapes = _shapes(light.states)
    result.full_shapes = _shapes(full)
    return result
