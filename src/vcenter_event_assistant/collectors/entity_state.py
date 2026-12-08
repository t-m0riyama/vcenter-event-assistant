"""VM とホストの現在の状態を読むパス（Issue #564）。

計画書 ``docs/plans/2026-12-08-entity-state.md`` の 3.2 の一覧である。実機の確かめの道具
（``scripts/probe_entity_state.py``）と、後の状態の読み取りが同じ一覧を使う。値は
``read_overview`` などに渡し、PropertySpec は ``property_specs.property_spec`` で作る
（``pathSet`` を list にするため）。
"""

from __future__ import annotations

from typing import Any

from pyVmomi import vim

VM_STATE_PATHS: tuple[str, ...] = (
    "name",
    "summary.config.template",
    "runtime.connectionState",
    "runtime.powerState",
    "guest.toolsRunningStatus",
    "guest.toolsVersionStatus2",
    "guestHeartbeatStatus",
    "snapshot",
)
HOST_STATE_PATHS: tuple[str, ...] = (
    "name",
    "runtime.connectionState",
    "runtime.bootTime",
    "runtime.inMaintenanceMode",
)
ENTITY_STATE_PATHS: dict[Any, tuple[str, ...]] = {
    vim.VirtualMachine: VM_STATE_PATHS,
    vim.HostSystem: HOST_STATE_PATHS,
}


class EntityStateReadTimeout(TimeoutError):
    """状態の読み取りが、締め切りの取り分を使い切った。"""
