"""開発用のデータに、障害パターンのまとまり（Issue #573）を見せる PDL のイベントを足す。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.db.models import EventEntity, EventRecord
from vcenter_event_assistant.rules.notable import final_notable_score

PDL_EVENT_TYPE = "esx.problem.scsi.device.state.permanentloss"
# 共有の LUN（naa.）。どのホストでも同じ ID なので、1 つのまとまりになる。
SHARED_DEMO_DEVICE = "naa.6000d31000mock000000000000000001"
# ローカルのデバイス（mpx.）。ホストをまたいで同じ名前になりうるので、まとめない。
LOCAL_DEMO_DEVICE = "mpx.vmhba0:C0:T0:L0"


def add_pdl_demo_events(
    session: AsyncSession,
    vcenter_id: uuid.UUID,
    *,
    at: datetime,
    shared_hosts: Sequence[tuple[str, str]],
    local_hosts: Sequence[tuple[str, str]],
    first_key: int,
) -> None:
    """``shared_hosts`` に同じ naa のデバイスの PDL を、``local_hosts`` に mpx. のデバイスの PDL を足す。

    ホストは ``(moid, 名前)``。ホストごとに 20 秒ずつずらす（PDL の時間幅 5 分に収まる）。
    """
    specs = [(host, SHARED_DEMO_DEVICE) for host in shared_hosts]
    specs += [(host, LOCAL_DEMO_DEVICE) for host in local_hosts]
    for i, ((moid, name), device) in enumerate(specs):
        message = f"Device {device} has been removed or is permanently inaccessible."
        session.add(EventRecord(
            vcenter_id=vcenter_id,
            occurred_at=at + timedelta(seconds=20 * i),
            event_type=PDL_EVENT_TYPE,
            message=message,
            severity="error",
            entity_name=name,
            entity_type="HostSystem",
            entity_moid=moid,
            entities=[EventEntity(
                vcenter_id=vcenter_id, role="host", position=0, is_primary=True,
                entity_name=name, entity_type="HostSystem", entity_moid=moid,
            )],
            vmware_key=first_key + i,
            notable_score=final_notable_score(event_type=PDL_EVENT_TYPE, severity="error", message=message),
        ))
