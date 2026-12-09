"""データストアと LUN の対応と NFS の接続先の保存を試験する（Issue #562 の PR C）。

規則の正本は ``docs/plans/2026-12-08-storage-paths.md`` の 2.3・2.9 と 5 章の C である。
対応は独自の表 ``inventory_datastore_devices``（履歴つき）に、NFS の接続先は状態の表にキー
``storage.nfs`` で書く。収集の状態は ``inventory_storage_sync_states`` の ``mapping_*`` の列に書く。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.dialects.postgresql import asyncpg
from sqlalchemy.engine import Engine

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.storage_mapping import (
    MappingDatastore,
    StorageMappingRead,
)
from vcenter_event_assistant.db.models import (
    InventoryDatastoreDevice,
    InventoryEntityState,
    InventoryEntityStateChange,
    InventoryRelation,
    InventoryStorageSyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.entity_state import ENTITY_STATE_RULES
from vcenter_event_assistant.services.storage_mapping import (
    STORAGE_NFS_KEY,
    STORAGE_NFS_RULES,
    mapping_summary,
    persist_storage_mapping,
)
from vcenter_event_assistant.services.storage_mounts import STORAGE_MOUNT_RULES

T0 = datetime(2026, 12, 9, tzinfo=timezone.utc)
T1 = T0 + timedelta(hours=1)
T2 = T1 + timedelta(hours=1)
T3 = T2 + timedelta(hours=1)
NFS = "storage.nfs"


async def add_center(name="test"):
    async with session_scope() as session:
        center = VCenter(name=name, host="vc.example", username="test", password="test")
        session.add(center)
    return center


def vmfs(*devices, accessible=True, readable=True, present=True, name="ds-vmfs"):
    return MappingDatastore(
        name=name,
        datastore_type="VMFS",
        accessible=accessible,
        readable=readable,
        kind="vmfs" if readable else "unknown",
        vmfs_present=present,
        devices={d: d.split("/")[-1].upper() for d in devices} if present else {},
    )


def nfs(remote="nas.example", *, nas=True, readable=True, name="ds-nfs"):
    value = {
        "type": "NFS",
        "security_type": None,
        "protocol_endpoint": False,
        "remote_host": remote,
        "remote_path": "/export/a",
        "remote_host_names": None,
        "remote_host_names_count": 0,
        "server_key": remote.lower(),
    }
    return MappingDatastore(
        name=name,
        datastore_type="NFS",
        accessible=True,
        readable=readable,
        kind="nas" if readable else "unknown",
        nfs=value if nas and readable else None,
    )


def read(start, datastores, *, instance="instance"):
    return StorageMappingRead(
        instance_uuid=instance,
        started_at=start,
        observed_at=start + timedelta(seconds=1),
        datastores=datastores,
        forms=Counter(),
    )


def base(start, **kwargs):
    return read(
        start,
        {
            "datastore-1": vmfs("naa.600a", "host-1/t10.local"),
            "datastore-2": nfs(),
        },
        **kwargs,
    )


async def save(center, observation):
    async with session_scope() as session:
        await persist_storage_mapping(session, center.id, observation)


async def stored(center):
    async with session_scope() as session:
        devices = list(
            await session.scalars(
                select(InventoryDatastoreDevice)
                .where(InventoryDatastoreDevice.vcenter_id == center.id)
                .order_by(InventoryDatastoreDevice.id)
            )
        )
        states = {
            (r.moid, r.key, r.element): r
            for r in await session.scalars(
                select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)
            )
        }
        changes = list(
            await session.scalars(
                select(InventoryEntityStateChange).where(InventoryEntityStateChange.vcenter_id == center.id)
            )
        )
        status = await session.get(InventoryStorageSyncState, center.id)
        return devices, states, changes, status


def is_mapping_update(statement: str) -> bool:
    """方言によらず、対応の表への UPDATE の文か（表の名前は引用符つきでも当たる）。"""
    head = statement.lstrip().upper()
    return head.startswith("UPDATE ") and "INVENTORY_DATASTORE_DEVICES" in head.split(" SET ", 1)[0]


@pytest.mark.parametrize("dialect", [sqlite.dialect(), postgresql.dialect(), asyncpg.dialect()])
def test_update_statements_compile_and_are_counted_on_each_dialect(dialect):
    # PostgreSQL では流せない環境でも、方言ごとに出る SQL の文字列に数える条件が当たることと、
    # 時計が戻ったときの CASE の UPDATE が組み立てられることを確かめる。
    from vcenter_event_assistant.services.storage_mapping import _close_time

    devices = InventoryDatastoreDevice.__table__
    statements = [
        update(devices).where(devices.c.id.in_([1, 2])).values(valid_to=_close_time(T0)),
        update(devices).where(devices.c.id.in_([1])).values(observed_at=T0, datastore_name="ds"),
    ]
    for statement in statements:
        text = str(statement.compile(dialect=dialect, compile_kwargs={"render_postcompile": True}))
        assert is_mapping_update(text), text
    closing = str(statements[0].compile(dialect=dialect))
    assert "CASE WHEN" in closing and "valid_from >" in closing
    assert not is_mapping_update("INSERT INTO inventory_datastore_devices (id) VALUES (1)")
    assert not is_mapping_update('UPDATE inventory_storage_sync_states SET mapping_last_error=NULL')
    assert is_mapping_update('\n  update "inventory_datastore_devices" set valid_to=now()')


def opened(devices):
    return {(d.datastore_moid, d.device_element) for d in devices if d.valid_to is None}


def closed(devices):
    return {(d.datastore_moid, d.device_element) for d in devices if d.valid_to is not None}


def test_rules_match_the_plan():
    assert STORAGE_NFS_KEY == NFS and set(STORAGE_NFS_RULES) == {NFS}
    rule = STORAGE_NFS_RULES[NFS]
    assert not rule.elements and rule.history
    assert rule.entity_types == frozenset({"Datastore"})
    assert rule.max_value_bytes == 4096 and rule.summarize is not None
    # ほかのジョブの規則には入れない（計画書 7 章の 11）。
    assert NFS not in ENTITY_STATE_RULES and NFS not in STORAGE_MOUNT_RULES


def test_long_remote_path_is_summarized_without_the_path():
    rule = STORAGE_NFS_RULES[NFS]
    summary = rule.summarize({**nfs().nfs, "remote_path": "/" + "p" * 5000})
    assert "remote_path" not in summary and summary["remote_path_omitted"] is True
    assert summary["remote_host"] == "nas.example" and summary["server_key"] == "nas.example"
    assert "remote_host_names" not in summary


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_first_read_opens_rows_and_records_nfs(incident_db):
    center = await add_center()
    await save(center, base(T0))
    devices, states, changes, status = await stored(center)
    assert opened(devices) == {("datastore-1", "naa.600a"), ("datastore-1", "host-1/t10.local")}
    row = next(d for d in devices if d.device_element == "naa.600a")
    assert row.disk_name == "NAA.600A" and row.datastore_name == "ds-vmfs"
    assert as_utc(row.valid_from) == T0 and as_utc(row.observed_at) == T0
    (nfs_row,) = states.values()
    assert (nfs_row.moid, nfs_row.key, nfs_row.element) == ("datastore-2", NFS, "")
    assert nfs_row.entity_type == "Datastore" and nfs_row.entity_name == "ds-nfs"
    assert nfs_row.value["remote_host"] == "nas.example"
    assert as_utc(nfs_row.verified_at) == T0
    assert changes == []
    assert status.mapping_instance_uuid == "instance"
    assert as_utc(status.mapping_last_started_at) == T0
    assert as_utc(status.mapping_first_success_at) == T0 + timedelta(seconds=1)
    assert status.mapping_object_count == 2
    assert status.mapping_last_warning is None
    # 関係の表には書かない。
    async with session_scope() as session:
        assert list(await session.scalars(select(InventoryRelation))) == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_only_missing_mappings_are_closed(incident_db):
    center = await add_center()
    await save(center, base(T0))
    await save(center, read(T1, {"datastore-1": vmfs("naa.600a", "naa.700b"), "datastore-2": nfs()}))
    devices, _, _, status = await stored(center)
    assert opened(devices) == {("datastore-1", "naa.600a"), ("datastore-1", "naa.700b")}
    assert closed(devices) == {("datastore-1", "host-1/t10.local")}
    gone = next(d for d in devices if d.valid_to is not None)
    assert as_utc(gone.valid_to) == T1
    kept = next(d for d in devices if d.device_element == "naa.600a")
    # 続けて見えた行は開いたまま（valid_from は動かさず、observed_at を進める）。
    assert as_utc(kept.valid_from) == T0 and as_utc(kept.observed_at) == T1
    assert status.mapping_object_count == 2


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_updates_are_split_into_chunks(incident_db, monkeypatch):
    # 多くの行を閉じる・進めるときも、1 回の UPDATE のバインド変数を上限の内に収める。
    from vcenter_event_assistant.services import storage_mapping

    updates = []

    def count(conn, cursor, statement, parameters, context, executemany):
        if is_mapping_update(statement):
            updates.append(statement)

    # PostgreSQL のフィクスチャはセッションのファクトリだけを自分のエンジンに差し替え、get_engine() は
    # 既定の SQLite のエンジンのまま残る。どのエンジンでも数えるよう、Engine の型に聞き手を付ける。
    event.listen(Engine, "before_cursor_execute", count)
    try:
        center = await add_center()
        await save(center, read(T0, {"datastore-1": vmfs("naa.1", "naa.2", "naa.3", "naa.4")}))
        assert updates == []
        # 既定（500 件ずつ）では、閉じる 1 回と進める 1 回。
        await save(center, read(T1, {"datastore-1": vmfs("naa.1", "naa.2", "naa.3")}))
        assert len(updates) == 2
        updates.clear()
        # 1 件ずつに分けると、閉じる 1 件と進める 2 件で 3 回。
        monkeypatch.setattr(storage_mapping, "_ID_CHUNK", 1)
        await save(center, read(T2, {"datastore-1": vmfs("naa.1", "naa.2")}))
        assert len(updates) == 3
    finally:
        event.remove(Engine, "before_cursor_execute", count)
    devices, _, _, status = await stored(center)
    assert opened(devices) == {("datastore-1", "naa.1"), ("datastore-1", "naa.2")}
    assert closed(devices) == {("datastore-1", "naa.3"), ("datastore-1", "naa.4")}
    assert all(as_utc(d.observed_at) == T2 for d in devices if d.valid_to is None)
    assert status.mapping_object_count == 2


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_clock_going_back_does_not_break_the_period_check(incident_db):
    # 時計が戻っても、閉じた時刻は開いた時刻より前にしない（CHECK で保存が失敗し続けないように）。
    center = await add_center()
    await save(center, base(T1))
    await save(center, read(T0, {"datastore-1": vmfs("naa.600a"), "datastore-2": nfs()}))
    devices, _, _, status = await stored(center)
    (gone,) = [d for d in devices if d.valid_to is not None]
    assert as_utc(gone.valid_to) == as_utc(gone.valid_from) == T1
    assert opened(devices) == {("datastore-1", "naa.600a")}
    assert status.mapping_object_count == 1


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_clock_going_back_with_a_new_instance(incident_db):
    center = await add_center()
    await save(center, base(T1))
    await save(center, base(T0, instance="other"))
    devices, _, _, _ = await stored(center)
    assert len(devices) == 4
    assert all(as_utc(d.valid_to) == T1 for d in devices if d.valid_to is not None)
    assert len(opened(devices)) == 2


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_open_rows_follow_a_datastore_rename(incident_db):
    center = await add_center()
    await save(center, base(T0))
    renamed = read(
        T1,
        {
            "datastore-1": vmfs("naa.600a", "host-1/t10.local", name="ds-renamed"),
            "datastore-2": nfs(),
        },
    )
    await save(center, renamed)
    devices, _, _, _ = await stored(center)
    assert len(devices) == 2
    assert {d.datastore_name for d in devices} == {"ds-renamed"}
    assert all(as_utc(d.observed_at) == T1 and as_utc(d.valid_from) == T0 for d in devices)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_incomplete_datastore_is_carried_over(incident_db):
    # Datastore.host が空で、修飾の要る要素を作れなかった VMFS は、届いていても閉じない。
    center = await add_center()
    await save(center, base(T0))
    partial = vmfs("naa.600a")
    partial.incomplete = True
    await save(center, read(T1, {"datastore-1": partial, "datastore-2": nfs()}))
    devices, _, _, status = await stored(center)
    assert closed(devices) == set()
    assert opened(devices) == {("datastore-1", "naa.600a"), ("datastore-1", "host-1/t10.local")}
    assert "前回の対応を引き継ぎました" in status.mapping_last_warning


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_vanished_datastore_closes_its_rows_and_drops_nfs(incident_db):
    center = await add_center()
    await save(center, base(T0))
    await save(
        center,
        read(T1, {"datastore-1": vmfs("naa.600a", "host-1/t10.local"), "datastore-3": vmfs("naa.900c")}),
    )
    devices, states, _, _ = await stored(center)
    assert opened(devices) == {
        ("datastore-1", "naa.600a"),
        ("datastore-1", "host-1/t10.local"),
        ("datastore-3", "naa.900c"),
    }
    # NFS のデータストアが消えたら storage.nfs の行も消える（今の保存の規則のとおり）。
    assert states == {}


@pytest.mark.parametrize(
    "unread",
    [
        vmfs(readable=False),
        vmfs("naa.600a", accessible=False),
        vmfs(present=False),
    ],
    ids=["missing-set", "inaccessible", "no-vmfs"],
)
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_unreadable_datastores_are_carried_over(incident_db, unread):
    center = await add_center()
    await save(center, base(T0))
    await save(center, read(T1, {"datastore-1": unread, "datastore-2": nfs(), "datastore-3": vmfs("naa.900c")}))
    devices, _, _, status = await stored(center)
    # APD・PDL の最中に対応を閉じない（計画書 2.3）。
    assert ("datastore-1", "host-1/t10.local") in opened(devices)
    assert ("datastore-1", "naa.600a") in opened(devices)
    assert closed(devices) == set()
    assert "前回の対応を引き継ぎました" in status.mapping_last_warning


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_nfs_without_nas_or_unreadable_is_carried_over(incident_db):
    center = await add_center()
    await save(center, base(T0))
    await save(center, read(T1, {"datastore-1": vmfs("naa.600a", "host-1/t10.local"), "datastore-2": nfs(nas=False)}))
    _, states, changes, _ = await stored(center)
    assert as_utc(states["datastore-2", NFS, ""].verified_at) == T0
    await save(center, read(T2, {"datastore-1": vmfs("naa.600a", "host-1/t10.local"), "datastore-2": nfs(readable=False)}))
    _, states, changes, _ = await stored(center)
    assert as_utc(states["datastore-2", NFS, ""].verified_at) == T0
    assert changes == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_nfs_endpoint_change_writes_a_change_row(incident_db):
    center = await add_center()
    await save(center, base(T0))
    await save(center, read(T1, {"datastore-1": vmfs("naa.600a", "host-1/t10.local"), "datastore-2": nfs("nas2.example")}))
    _, states, changes, _ = await stored(center)
    (change,) = changes
    assert (change.moid, change.key, change.kind) == ("datastore-2", NFS, "change")
    assert states["datastore-2", NFS, ""].value["server_key"] == "nas2.example"


@pytest.mark.parametrize(
    "empty",
    [{}, {"datastore-2": nfs()}],
    ids=["no-datastores", "no-vmfs"],
)
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_empty_response_is_held_once_then_closed(incident_db, empty):
    # 前回の対応があるのにデータストアや VMFS が 0 件で返った回は、1 回は持ち越し、2 回続いたら閉じる。
    center = await add_center()
    await save(center, base(T0))
    await save(center, read(T1, dict(empty)))
    devices, states, _, status = await stored(center)
    assert len(opened(devices)) == 2 and closed(devices) == set()
    assert ("datastore-2", NFS, "") in states
    assert status.mapping_empty_held is True
    assert "0 件" in status.mapping_last_warning
    assert status.mapping_last_error is None
    assert status.mapping_object_count == 2

    await save(center, read(T2, dict(empty)))
    devices, _, _, status = await stored(center)
    assert opened(devices) == set() and len(closed(devices)) == 2
    assert status.mapping_empty_held is False
    assert status.mapping_object_count == 0


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_empty_hold_is_cleared_by_a_normal_read(incident_db):
    center = await add_center()
    await save(center, base(T0))
    await save(center, read(T1, {}))
    await save(center, base(T2))
    _, _, _, status = await stored(center)
    assert status.mapping_empty_held is False
    await save(center, read(T3, {}))
    devices, _, _, status = await stored(center)
    assert len(opened(devices)) == 2 and status.mapping_empty_held is True


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_empty_vcenter_without_mappings_is_not_held(incident_db):
    center = await add_center()
    await save(center, read(T0, {}))
    _, _, _, status = await stored(center)
    assert status.mapping_empty_held is False and status.mapping_last_warning is None


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_new_instance_closes_everything_and_starts_over(incident_db):
    center = await add_center()
    await save(center, base(T0))
    await save(center, read(T1, {"datastore-1": vmfs("naa.600a"), "datastore-2": nfs("nas2.example")}, instance="other"))
    devices, states, changes, status = await stored(center)
    # すべて閉じてから、同じ対応も新しく開き直す。
    assert closed(devices) == {("datastore-1", "naa.600a"), ("datastore-1", "host-1/t10.local")}
    assert opened(devices) == {("datastore-1", "naa.600a")}
    assert len(devices) == 3
    # 入れ替わった vCenter とは比べない（変化の行を書かない）。
    assert changes == []
    assert states["datastore-2", NFS, ""].value["server_key"] == "nas2.example"
    assert status.mapping_instance_uuid == "other"
    assert as_utc(status.mapping_first_success_at) == T1 + timedelta(seconds=1)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_mapping_does_not_touch_other_jobs_rows(incident_db):
    from vcenter_event_assistant.collectors.storage_mounts import (
        MountDatastore,
        MountHost,
        StorageMountRead,
    )
    from vcenter_event_assistant.collectors.storage_paths import MountReading
    from vcenter_event_assistant.services.storage_mounts import persist_storage_mounts

    reading = MountReading("host-1", True, True, True, None, "readWrite", None, False, None, None)
    mounts = StorageMountRead(
        "instance",
        T0,
        T0,
        hosts={"host-1": MountHost("esx", "connected")},
        datastores={"datastore-1": MountDatastore("VMFS", True, True, [reading])},
    )
    center = await add_center()
    async with session_scope() as session:
        await persist_storage_mounts(session, center.id, mounts)
    await save(center, base(T0))
    await save(center, read(T1, {"datastore-1": vmfs("naa.600a")}, instance="other"))
    _, states, _, status = await stored(center)
    assert len([k for k in states if k[1] == "storage.mount"]) == 1
    # E1 の収集の状態の列は変えない。
    assert status.mount_instance_uuid == "instance"


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_summary_counts_without_names(incident_db):
    center = await add_center()
    await save(center, base(T0))
    await save(center, read(T1, {"datastore-1": vmfs("naa.600a"), "datastore-2": nfs()}))
    async with session_scope() as session:
        summary = await mapping_summary(session, center.id)
    assert summary == {
        "open_rows": 1,
        "closed_rows": 1,
        "shared": 1,
        "host_qualified": 0,
        "datastores": 1,
        "nfs_rows": 1,
        "nfs_value_keys": [
            "protocol_endpoint",
            "remote_host",
            "remote_host_names",
            "remote_host_names_count",
            "remote_path",
            "security_type",
            "server_key",
            "type",
        ],
    }
    assert "nas.example" not in repr(summary) and "naa." not in repr(summary)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_deleting_the_vcenter_removes_mappings(incident_db):
    center = await add_center()
    await save(center, base(T0))
    async with session_scope() as session:
        await session.delete(await session.get(VCenter, center.id))
    devices, states, _, status = await stored(center)
    assert devices == [] and states == {} and status is None


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_closed_mappings_are_purged_after_the_retention(incident_db):
    from vcenter_event_assistant.services.inventory import purge_old_inventory
    from vcenter_event_assistant.settings_binding import require_settings

    center = await add_center()
    old = datetime.now(timezone.utc) - timedelta(days=40)
    await save(center, base(old))
    await save(center, read(old + timedelta(hours=1), {"datastore-1": vmfs("naa.600a"), "datastore-2": nfs()}))
    await save(center, read(datetime.now(timezone.utc) - timedelta(days=1), {"datastore-1": vmfs("naa.700b"), "datastore-2": nfs()}))
    async with session_scope() as session:
        await purge_old_inventory(session, settings=require_settings())
    devices, _, _, _ = await stored(center)
    # 30 日より前に閉じた行だけを消し、最近閉じた行と開いた行は残す。
    assert {d.device_element for d in devices} == {"naa.600a", "naa.700b"}
    assert opened(devices) == {("datastore-1", "naa.700b")}
