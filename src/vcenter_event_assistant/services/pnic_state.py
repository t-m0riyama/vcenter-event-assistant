"""物理 NIC のリンクの状態と速度（``host.pnic``）を保存する（Issue #567 の計画書 2.4）。

基本の状態（``persist_entity_states``）とは別のトランザクションで、自分の規則のキーだけを ``apply_entity_states``
に渡す。互いのキーの行には触れない。成否は ``inventory_sync_states`` の ``state_pnic_*`` の列に残す（失敗は
``services/inventory.py`` が書く）。
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import case
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.inventory import InventoryObservation
from vcenter_event_assistant.collectors.pnic_state import PnicRead
from vcenter_event_assistant.db.models import InventorySyncState
from vcenter_event_assistant.services.entity_state import (
    EntityStateObservation,
    ObservedEntity,
    StateKeyRule,
    apply_entity_states,
)

HOST_PNIC_KEY = "host.pnic"
# 比べるのは今のリンクだけ。設定の値と最大の速度は、変化の行を作らずに毎回新しくする。
HOST_PNIC_RULES = {
    HOST_PNIC_KEY: StateKeyRule(
        elements=True,
        entity_types=frozenset({"HostSystem"}),
        hash_fields=("link", "speed_mb", "duplex"),
        refresh_value=True,
    )
}


def host_pnic_column(name: str) -> Any:
    """``state_pnic_{name}`` を読む式。成功の回の列は、今つながっている vCenter の記録でなければ NULL にする。

    vCenter を作り直すと ``instance_uuid`` が先に変わり、② が次に読めるまで前の vCenter の行と列が残る。moid は
    同じになりうるので、別のホストの値を今の値として見せない。失敗の列は今の失敗なので、そのまま読む。
    """
    column = getattr(InventorySyncState, f"state_pnic_{name}")
    if name in ("last_failure_at", "last_error"):
        return column
    current = InventorySyncState.state_pnic_instance_uuid == InventorySyncState.instance_uuid
    return case((current, column)).label(column.key)


async def persist_host_pnics(
    session: AsyncSession, vcenter_id: UUID, observation: InventoryObservation, read: PnicRead
) -> None:
    """読めたホストの値を保存し、成功を記録する。vCenter ごとのロックの内側で呼ぶ。

    関係の観測にあるホストのうち、読めなかったもの（接続していないホストを含む）は前回の値のまま残す。
    関係の観測に無くなったホストの行は消す。
    """
    state = await session.get(InventorySyncState, vcenter_id)
    if state is None:
        state = InventorySyncState(vcenter_id=vcenter_id)
        session.add(state)
    # 列が空なのに行が残るのは、移行を戻してもう一度上げたとき。その間のことは分からないので、やり直す。
    reset = state.state_pnic_instance_uuid != observation.instance_uuid
    if not read.hosts:
        # 接続中のホストが 1 台も無く、要求を送っていない。読み始めの時刻だけを進め、行が前回の値のままだと
        # 分かるようにする。この vCenter の記録がまだ無ければ何も書かない（作り直した vCenter では、前の行と列が
        # 残るが、読む側が ``host_pnic_column`` で「まだ読めていない」とする）。
        if not reset:
            state.state_pnic_last_started_at = as_utc(read.started_at)
        return
    success_at = as_utc(read.observed_at)
    if state.state_pnic_last_success_at is not None:
        success_at = max(success_at, as_utc(state.state_pnic_last_success_at))
    entities = {
        moid: ObservedEntity(
            "HostSystem",
            host.name,
            {(HOST_PNIC_KEY, device): value for device, value in read.hosts.get(moid, {}).items()},
            carry_over=set() if moid in read.hosts else {HOST_PNIC_KEY},
        )
        for moid, host in observation.objects.items()
        if host.entity_type == "HostSystem"
    }
    result = await apply_entity_states(
        session,
        vcenter_id,
        EntityStateObservation(observation.instance_uuid, read.started_at, read.observed_at, entities),
        HOST_PNIC_RULES,
        reset=reset,
    )
    warnings = list(result.warnings)
    if read.unread:
        warnings.append(
            f"物理 NIC を読めなかったホストが {read.unread} 台あり、前回の値を引き継ぎました"
            f"（{'・'.join(read.reasons)}）。"
        )
    if warnings:
        state.state_pnic_last_warning = " ".join(warnings)
        state.state_pnic_last_warning_at = success_at
    if reset or state.state_pnic_first_success_at is None:
        state.state_pnic_first_success_at = success_at
    state.state_pnic_instance_uuid = observation.instance_uuid
    # この回に値を書いた物理 NIC の数（前回の値のままのホストの分は数えない）。
    state.state_pnic_object_count = sum(len(entity.values) for entity in entities.values())
    # 最後に成功した観測の読み始め。行の verified_at がこれより前なら、前回の値のままだと分かる。
    state.state_pnic_last_started_at = as_utc(read.started_at)
    state.state_pnic_last_success_at = success_at
