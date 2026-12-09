"""ホストごとのマウントの状態の保存を試験する（Issue #562 の PR E1）。

規則の正本は ``docs/plans/2026-12-08-storage-paths.md`` の 2.9 と 5 章の E1 である。
保存は ``apply_entity_states`` に ``storage.mount`` の規則だけを渡す。収集の状態は
``inventory_storage_sync_states`` の ``mount_*`` の列に書く。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.collectors.storage_mounts import (
    MountDatastore,
    MountHost,
    StorageMountRead,
)
from vcenter_event_assistant.collectors.storage_paths import MountReading
from vcenter_event_assistant.db.models import (
    InventoryEntityState,
    InventoryEntityStateChange,
    InventoryStorageSyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.entity_state import (
    ENTITY_STATE_RULES,
    EntityStateObservation,
    ObservedEntity,
    persist_entity_states,
)
from vcenter_event_assistant.services.storage_mounts import (
    STORAGE_MOUNT_KEY,
    STORAGE_MOUNT_RULES,
    persist_storage_mounts,
)

T0 = datetime(2026, 12, 9, tzinfo=timezone.utc)
T1 = T0 + timedelta(minutes=5)
T2 = T1 + timedelta(minutes=5)
KEY = "storage.mount"


async def add_center(name="test"):
    async with session_scope() as session:
        center = VCenter(name=name, host="vc.example", username="test", password="test")
        session.add(center)
    return center


def reading(host, *, accessible=True, reason=None, vmknic_active=False, mounted=True, info=True):
    return MountReading(
        host=host,
        info=info,
        mounted=mounted if info else None,
        accessible=accessible if info else None,
        inaccessible_reason=reason,
        access_mode="readWrite" if info else None,
        mount_failed_reason=None,
        vmknic_name=info,
        vmknic_active=vmknic_active if info else None,
        tcp_connections=1 if info else None,
    )


def datastore(kind, *mounts, readable=True, accessible=True):
    return MountDatastore(datastore_type=kind, accessible=accessible, readable=readable, mounts=list(mounts))


def read(start, datastores, *, hosts=None, instance="instance"):
    if hosts is None:
        hosts = {"host-1": "connected", "host-2": "connected"}
    return StorageMountRead(
        instance_uuid=instance,
        started_at=start,
        observed_at=start + timedelta(seconds=1),
        hosts={moid: MountHost(name=f"esx-{moid}", connection=state) for moid, state in hosts.items()},
        datastores=datastores,
    )


def both(start, *, nfs_host2=None, **kwargs):
    return read(
        start,
        {
            "datastore-1": datastore("VMFS", reading("host-1"), reading("host-2")),
            "datastore-2": datastore("NFS", reading("host-1"), nfs_host2 or reading("host-2")),
        },
        **kwargs,
    )


async def save(center, observation):
    async with session_scope() as session:
        await persist_storage_mounts(session, center.id, observation)


async def stored(center):
    async with session_scope() as session:
        rows = await session.scalars(
            select(InventoryEntityState).where(InventoryEntityState.vcenter_id == center.id)
        )
        changes = await session.scalars(
            select(InventoryEntityStateChange)
            .where(InventoryEntityStateChange.vcenter_id == center.id)
            .order_by(InventoryEntityStateChange.id)
        )
        status = await session.get(InventoryStorageSyncState, center.id)
        return (
            {(row.moid, row.key, row.element): row for row in rows},
            list(changes),
            status,
        )


def test_rules_match_the_plan():
    assert STORAGE_MOUNT_KEY == KEY
    assert set(STORAGE_MOUNT_RULES) == {KEY}
    rule = STORAGE_MOUNT_RULES[KEY]
    assert rule.elements and rule.history and rule.refresh_value
    assert rule.entity_types == frozenset({"HostSystem"})
    assert rule.hash_fields == (
        "datastore_type",
        "mounted",
        "accessible",
        "inaccessible_reason",
        "access_mode",
        "mount_failed_reason",
    )
    assert rule.max_value_bytes == 1024 and rule.summarize is None
    # VM とホストのジョブ（600 秒の同期）の規則には入れない（計画書 7 章の 11）。
    assert KEY not in ENTITY_STATE_RULES


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_first_read_creates_one_row_per_host_and_datastore(incident_db):
    center = await add_center()
    await save(center, both(T0))
    rows, changes, status = await stored(center)
    assert set(rows) == {
        (host, KEY, ds) for host in ("host-1", "host-2") for ds in ("datastore-1", "datastore-2")
    }
    assert changes == []
    row = rows["host-2", KEY, "datastore-2"]
    assert row.entity_type == "HostSystem" and row.entity_name == "esx-host-2"
    assert row.value == {
        "datastore_type": "NFS",
        "mounted": True,
        "accessible": True,
        "inaccessible_reason": None,
        "access_mode": "readWrite",
        "mount_failed_reason": None,
        "vmknic_active": False,
    }
    assert rows["host-1", KEY, "datastore-1"].value["datastore_type"] == "VMFS"
    # verified_at は読み始めの時刻。
    assert all(as_utc(r.verified_at) == T0 for r in rows.values())
    assert status.mount_instance_uuid == "instance"
    assert as_utc(status.mount_last_started_at) == T0
    assert as_utc(status.mount_last_success_at) == T0 + timedelta(seconds=1)
    assert as_utc(status.mount_first_success_at) == T0 + timedelta(seconds=1)
    assert status.mount_object_count == 4
    assert status.mount_last_warning is None


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_only_compared_fields_write_change_rows(incident_db):
    center = await add_center()
    await save(center, both(T0))
    # vmknic_active だけが変わった: 変化の行は書かず、今の値は新しくなる（refresh_value）。
    await save(center, both(T1, nfs_host2=reading("host-2", vmknic_active=True)))
    rows, changes, _ = await stored(center)
    assert changes == []
    assert rows["host-2", KEY, "datastore-2"].value["vmknic_active"] is True
    assert as_utc(rows["host-2", KEY, "datastore-2"].verified_at) == T1

    # accessible と inaccessible_reason が変わった: 1 件の変化の行。
    await save(
        center,
        both(T2, nfs_host2=reading("host-2", accessible=False, reason="AllPathsDown_Start", vmknic_active=True)),
    )
    rows, changes, _ = await stored(center)
    (change,) = changes
    assert (change.moid, change.key, change.element, change.kind) == ("host-2", KEY, "datastore-2", "change")
    assert '"accessible":true' in change.old_value and '"accessible":false' in change.new_value
    assert '"inaccessible_reason":"AllPathsDown_Start"' in change.new_value
    assert as_utc(change.changed_after) == T1
    assert rows["host-2", KEY, "datastore-2"].value["inaccessible_reason"] == "AllPathsDown_Start"


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_disappearing_mount_writes_a_removed_row(incident_db):
    center = await add_center()
    await save(center, both(T0))
    # データストア 2 を host-2 から外した。
    await save(
        center,
        read(
            T1,
            {
                "datastore-1": datastore("VMFS", reading("host-1"), reading("host-2")),
                "datastore-2": datastore("NFS", reading("host-1")),
            },
        ),
    )
    rows, changes, _ = await stored(center)
    assert ("host-2", KEY, "datastore-2") not in rows
    (change,) = changes
    assert (change.moid, change.element, change.kind) == ("host-2", "datastore-2", "removed")
    assert change.new_value is None and '"datastore_type":"NFS"' in change.old_value


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_unreadable_datastore_is_carried_over_without_changes(incident_db):
    center = await add_center()
    await save(center, both(T0))
    # データストア 2 は読めなかった（missingSet）。データストア 1 は host-2 で届かなくなった。
    await save(
        center,
        read(
            T1,
            {
                "datastore-1": datastore("VMFS", reading("host-1"), reading("host-2", accessible=False)),
                "datastore-2": datastore(None, readable=False),
            },
        ),
    )
    rows, changes, status = await stored(center)
    # 読めなかったデータストアの要素は、値も verified_at も前のまま（閉じない、消さない）。
    for host in ("host-1", "host-2"):
        row = rows[host, KEY, "datastore-2"]
        assert as_utc(row.verified_at) == T0
        assert row.value["datastore_type"] == "NFS"
    # 同じホストのほかの要素は記録する（ホストのキーごと持ち越さない）。
    assert as_utc(rows["host-1", KEY, "datastore-1"].verified_at) == T1
    assert [(c.moid, c.element, c.kind) for c in changes] == [("host-2", "datastore-1", "change")]
    assert "読めなかったデータストアが 1 件" in status.mount_last_warning


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_mount_without_mount_info_is_carried_over(incident_db):
    center = await add_center()
    await save(center, both(T0))
    await save(center, both(T1, nfs_host2=reading("host-2", info=False)))
    rows, changes, _ = await stored(center)
    assert changes == []
    assert as_utc(rows["host-2", KEY, "datastore-2"].verified_at) == T0
    assert rows["host-2", KEY, "datastore-2"].value["mounted"] is True


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_disconnected_host_is_carried_over(incident_db):
    center = await add_center()
    await save(center, both(T0))
    # 切断中のホストは、vCenter の見え方が古いかもしれないので、値を変えない（計画書 2.9）。
    await save(
        center,
        read(
            T1,
            {"datastore-1": datastore("VMFS", reading("host-1"), reading("host-2", accessible=False))},
            hosts={"host-1": "connected", "host-2": "notResponding"},
        ),
    )
    rows, changes, _ = await stored(center)
    assert [(c.moid, c.element, c.kind) for c in changes] == [("host-1", "datastore-2", "removed")]
    for ds in ("datastore-1", "datastore-2"):
        assert as_utc(rows["host-2", KEY, ds].verified_at) == T0
        assert rows["host-2", KEY, ds].value["accessible"] is True
    # 接続の状態を読めなかったホストも持ち越す。
    await save(center, both(T2, hosts={"host-1": "connected", "host-2": None}))
    rows, _, _ = await stored(center)
    assert as_utc(rows["host-2", KEY, "datastore-1"].verified_at) == T0


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_host_missing_from_vcenter_loses_its_rows(incident_db):
    # vCenter から消えたホストは、今の保存の規則のとおり行を消すだけにする（変化の行は書かない）。
    center = await add_center()
    await save(center, both(T0))
    await save(
        center,
        read(T1, {"datastore-1": datastore("VMFS", reading("host-1"))}, hosts={"host-1": "connected"}),
    )
    rows, changes, _ = await stored(center)
    assert {k for k in rows if k[0] == "host-2"} == set()
    assert [(c.moid, c.element, c.kind) for c in changes] == [("host-1", "datastore-2", "removed")]


def host_states(start, instance="instance"):
    return EntityStateObservation(
        instance,
        start,
        start + timedelta(seconds=1),
        {
            "host-1": ObservedEntity(
                "HostSystem",
                "esx-host-1",
                {
                    ("host.boot", ""): {"boot_time": "2026-12-01T03:00:00Z"},
                    ("host.maintenance", ""): {"in_maintenance": False},
                    ("host.connection", ""): {"connection_state": "connected"},
                    ("host.overall_status", ""): {"status": "green"},
                },
                carry_over={
                    "host.sensors",
                    "host.time",
                    "host.ntp",
                    "host.certificate",
                },
            )
        },
        [],
    )


async def save_states(center, observation):
    async with session_scope() as session:
        await persist_entity_states(session, center.id, observation)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_the_two_jobs_do_not_delete_each_others_keys(incident_db):
    center = await add_center()
    await save_states(center, host_states(T0))
    await save(center, both(T0))
    rows, _, _ = await stored(center)
    host_keys = {k for k in rows if k[1] != KEY}
    mount_keys = {k for k in rows if k[1] == KEY}
    assert host_keys and len(mount_keys) == 4

    # 600 秒の同期は storage.mount を消さない（host-2 が同期の観測に無くても）。
    await save_states(center, host_states(T1))
    rows, changes, _ = await stored(center)
    assert {k for k in rows if k[1] == KEY} == mount_keys
    assert changes == []

    # マウントのジョブは VM とホストのキーを消さない（マウントの無いホストも含めて）。
    await save(
        center,
        read(T2, {"datastore-1": datastore("VMFS", reading("host-2"))}, hosts={"host-2": "connected"}),
    )
    rows, changes, _ = await stored(center)
    assert {k for k in rows if k[1] != KEY} == host_keys
    assert {k for k in rows if k[1] == KEY} == {("host-2", KEY, "datastore-1")}
    assert {c.key for c in changes} == {KEY}


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_new_instance_resets_only_the_mount_key(incident_db):
    center = await add_center()
    await save_states(center, host_states(T0))
    await save(center, both(T0))
    before, _, _ = await stored(center)
    host_keys = {k: r.verified_at for k, r in before.items() if k[1] != KEY}

    await save(center, both(T1, nfs_host2=reading("host-2", accessible=False), instance="other"))
    rows, changes, status = await stored(center)
    # 入れ替わった vCenter とは比べない（変化の行を書かない）。
    assert changes == []
    assert {k: r.verified_at for k, r in rows.items() if k[1] != KEY} == host_keys
    assert len([k for k in rows if k[1] == KEY]) == 4
    assert status.mount_instance_uuid == "other"
    assert as_utc(status.mount_first_success_at) == T1 + timedelta(seconds=1)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_mount_status_lives_in_its_own_table(incident_db):
    from vcenter_event_assistant.db.models import InventorySyncState

    center = await add_center()
    await save(center, both(T0))
    async with session_scope() as session:
        # 600 秒の同期の収集の状態には書かない。
        assert await session.get(InventorySyncState, center.id) is None
    # vCenter を消すと、収集の状態も消える（外部キーの CASCADE）。
    async with session_scope() as session:
        await session.delete(await session.get(VCenter, center.id))
    async with session_scope() as session:
        assert await session.get(InventoryStorageSyncState, center.id) is None


T3 = T2 + timedelta(minutes=5)


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_empty_datastore_response_is_held_once_then_recorded(incident_db):
    # ホストは返ったのにデータストアが 0 件（権限の欠け・応答の欠け）。1 回目は持ち越し、2 回続いたら記録する。
    center = await add_center()
    await save(center, both(T0))
    await save(center, read(T1, {}))
    rows, changes, status = await stored(center)
    assert len([k for k in rows if k[1] == KEY]) == 4
    assert all(as_utc(r.verified_at) == T0 for r in rows.values())
    assert changes == []
    assert status.mount_last_error is None
    assert "データストアが 0 件" in status.mount_last_warning
    assert status.mount_empty_held is True

    await save(center, read(T2, {}))
    rows, changes, status = await stored(center)
    assert [k for k in rows if k[1] == KEY] == []
    assert sorted((c.moid, c.element, c.kind) for c in changes) == [
        (host, ds, "removed") for host in ("host-1", "host-2") for ds in ("datastore-1", "datastore-2")
    ]
    assert status.mount_empty_held is False


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_empty_hold_is_cleared_by_a_normal_read(incident_db):
    center = await add_center()
    await save(center, both(T0))
    await save(center, read(T1, {}))
    await save(center, both(T2))
    _, _, status = await stored(center)
    assert status.mount_empty_held is False
    # 間に通常の回を挟んだら、次の 0 件はまた 1 回目として持ち越す。
    await save(center, read(T3, {}))
    rows, changes, status = await stored(center)
    assert len([k for k in rows if k[1] == KEY]) == 4
    assert changes == []
    assert status.mount_empty_held is True


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_empty_vcenter_without_rows_is_not_held(incident_db):
    center = await add_center()
    await save(center, read(T0, {}))
    _, _, status = await stored(center)
    assert status.mount_empty_held is False
    assert status.mount_last_warning is None


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_host_in_mounts_but_missing_from_hosts_is_carried_over(incident_db):
    # マウントの一覧には出るのにホストの応答に無い（応答の不整合）。前回の行は黙って消さず持ち越す。
    center = await add_center()
    await save(center, both(T0))
    await save(center, both(T1, nfs_host2=reading("host-2", accessible=False), hosts={"host-1": "connected"}))
    rows, changes, status = await stored(center)
    for ds in ("datastore-1", "datastore-2"):
        assert as_utc(rows["host-2", KEY, ds].verified_at) == T0
        assert rows["host-2", KEY, ds].value["accessible"] is True
        assert rows["host-2", KEY, ds].entity_name == "esx-host-2"
    assert changes == []
    assert "ホストの応答に無いホストが 1 台" in status.mount_last_warning


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_too_many_mounts_warns_and_still_records(incident_db, monkeypatch):
    from vcenter_event_assistant.services import storage_mounts

    monkeypatch.setattr(storage_mounts, "MOUNT_WARN_COUNT", 3)
    center = await add_center()
    await save(center, both(T0))
    rows, _, status = await stored(center)
    assert len([k for k in rows if k[1] == KEY]) == 4
    assert "マウントが 4 件" in status.mount_last_warning
    assert "3 件" in status.mount_last_warning


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_state_job_reset_keeps_mount_rows(incident_db):
    # 600 秒の同期の再設定（instance_uuid の変化）は storage.mount の行を消さない。
    center = await add_center()
    await save_states(center, host_states(T0))
    await save(center, both(T0))
    before, _, _ = await stored(center)
    mounts = {k: as_utc(r.verified_at) for k, r in before.items() if k[1] == KEY}
    await save_states(center, host_states(T1, instance="other"))
    rows, changes, _ = await stored(center)
    assert {k: as_utc(r.verified_at) for k, r in rows.items() if k[1] == KEY} == mounts
    assert changes == []


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_deleting_the_vcenter_removes_mount_rows(incident_db):
    center = await add_center()
    await save(center, both(T0))
    await save(center, both(T1, nfs_host2=reading("host-2", accessible=False)))
    async with session_scope() as session:
        await session.delete(await session.get(VCenter, center.id))
    rows, changes, status = await stored(center)
    assert rows == {} and changes == [] and status is None
