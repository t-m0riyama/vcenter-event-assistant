"""ORM models."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
    select,
    text,
)
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from vcenter_event_assistant.db.base import Base
from vcenter_event_assistant.db.encrypted_string import EncryptedString
from vcenter_event_assistant.db.utc_datetime import UtcAwareDateTime


class VCenter(Base):
    __tablename__ = "vcenters"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    host: Mapped[str] = mapped_column(String(512))
    protocol: Mapped[str] = mapped_column(String(16), default="https")
    port: Mapped[int] = mapped_column(Integer, default=443)
    username: Mapped[str] = mapped_column(String(512))
    password: Mapped[str] = mapped_column(EncryptedString(2048))
    verify_ssl: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    events: Mapped[list["EventRecord"]] = relationship(
        back_populates="vcenter",
        passive_deletes=True,
    )
    metric_samples: Mapped[list["MetricSample"]] = relationship(
        back_populates="vcenter",
        passive_deletes=True,
    )
    ingestion_states: Mapped[list["IngestionState"]] = relationship(
        back_populates="vcenter",
        passive_deletes=True,
    )


class VCenterAlarmSnapshot(Base):
    __tablename__ = "vcenter_alarm_snapshots"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    generation: Mapped[int] = mapped_column(Integer, default=0)
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    instance_uuid: Mapped[str | None] = mapped_column(String(256))
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    items: Mapped[list[dict]] = mapped_column(JSON, default=list)


class VCenterAlarmInterval(Base):
    """発生中のアラーム 1 件が続いた区間。開いている区間は alarm_key ごとに 1 つまで。"""

    __tablename__ = "vcenter_alarm_intervals"
    __table_args__ = (
        Index(
            "uq_vcenter_alarm_intervals_open",
            "vcenter_id",
            "instance_uuid",
            "alarm_key",
            unique=True,
            sqlite_where=text("ended_at IS NULL"),
            postgresql_where=text("ended_at IS NULL"),
        ),
        Index(
            "ix_vcenter_alarm_intervals_reopen",
            "vcenter_id",
            "instance_uuid",
            "alarm_key",
            "ended_at",
        ),
        Index("ix_vcenter_alarm_intervals_triggered", "vcenter_id", "triggered_at"),
        Index("ix_vcenter_alarm_intervals_last_seen", "vcenter_id", "last_seen_at"),
        # vCenter を指定しない履歴（既定の表示）で、期間の重なりを引く。
        Index("ix_vcenter_alarm_intervals_last_seen_at", "last_seen_at"),
        Index("ix_vcenter_alarm_intervals_ended", "vcenter_id", "ended_at"),
        Index("ix_vcenter_alarm_intervals_entity", "vcenter_id", "entity_moid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE")
    )
    instance_uuid: Mapped[str] = mapped_column(String(256))
    alarm_key: Mapped[str] = mapped_column(String(256))
    alarm_moid: Mapped[str] = mapped_column(String(256))
    alarm_name: Mapped[str] = mapped_column(String(1024), default="")
    entity_moid: Mapped[str] = mapped_column(String(256))
    entity_type: Mapped[str] = mapped_column(String(256))
    entity_name: Mapped[str] = mapped_column(String(1024), default="")
    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(String(16))
    gap_count: Mapped[int] = mapped_column(Integer, default=0)
    max_severity: Mapped[str] = mapped_column(String(16))
    last_severity: Mapped[str] = mapped_column(String(16))
    acknowledged: Mapped[bool | None] = mapped_column(Boolean)


class VCenterTaskSnapshot(Base):
    """vCenter ごとの、実行中・待ち行列のタスクの最新の一覧。"""

    __tablename__ = "vcenter_task_snapshots"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    instance_uuid: Mapped[str | None] = mapped_column(String(256))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    items: Mapped[list[dict]] = mapped_column(JSON, default=list)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    dropped_count: Mapped[int] = mapped_column(Integer, default=0)


class InventoryObject(Base):
    __tablename__ = "inventory_objects"
    __table_args__ = (
        UniqueConstraint(
            "vcenter_id", "moid", name="uq_inventory_objects_vcenter_moid"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE")
    )
    moid: Mapped[str] = mapped_column(String(256))
    entity_type: Mapped[str] = mapped_column(String(256))
    name: Mapped[str] = mapped_column(String(1024))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InventoryRelation(Base):
    __tablename__ = "inventory_relations"
    __table_args__ = (
        CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from",
            name="ck_inventory_relations_valid_period",
        ),
        Index(
            "ix_inventory_relations_parent",
            "vcenter_id",
            "parent_moid",
            "kind",
            "valid_from",
        ),
        Index(
            "ix_inventory_relations_child",
            "vcenter_id",
            "child_moid",
            "kind",
            "valid_from",
        ),
        Index(
            "uq_inventory_relations_open",
            "vcenter_id",
            "kind",
            "child_moid",
            "parent_moid",
            unique=True,
            sqlite_where=text("valid_to IS NULL"),
            postgresql_where=text("valid_to IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(32))
    child_moid: Mapped[str] = mapped_column(String(256))
    parent_moid: Mapped[str] = mapped_column(String(256))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InventorySyncRun(Base):
    __tablename__ = "inventory_sync_runs"
    __table_args__ = (
        Index("ix_inventory_sync_runs_observed", "vcenter_id", "observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE")
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InventorySyncState(Base):
    __tablename__ = "inventory_sync_states"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    instance_uuid: Mapped[str | None] = mapped_column(String(256))
    first_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_warning: Mapped[str | None] = mapped_column(Text)
    last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    object_count: Mapped[int | None] = mapped_column(Integer)
    relation_count: Mapped[int | None] = mapped_column(Integer)

    config_instance_uuid: Mapped[str | None] = mapped_column(String(256))
    config_first_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_last_error: Mapped[str | None] = mapped_column(Text)
    config_last_warning: Mapped[str | None] = mapped_column(Text)
    config_last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_object_count: Mapped[int | None] = mapped_column(Integer)
    config_deferred_count: Mapped[int | None] = mapped_column(Integer)

    # VM とホストの状態のジョブ専用（Issue #564）。ほかの状態のジョブは自分の表を持つ。
    state_instance_uuid: Mapped[str | None] = mapped_column(String(256))
    state_first_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_last_error: Mapped[str | None] = mapped_column(Text)
    state_last_warning: Mapped[str | None] = mapped_column(Text)
    state_last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_object_count: Mapped[int | None] = mapped_column(Integer)

    # 物理 NIC のリンク（host.pnic、Issue #567）。基本の状態とは別に読んで保存するので、成否も別に持つ。
    # 書くのは PR C1b から（それまでは空のまま）。
    state_pnic_instance_uuid: Mapped[str | None] = mapped_column(String(256))
    state_pnic_first_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_pnic_last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_pnic_last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_pnic_last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_pnic_last_error: Mapped[str | None] = mapped_column(Text)
    state_pnic_last_warning: Mapped[str | None] = mapped_column(Text)
    state_pnic_last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_pnic_object_count: Mapped[int | None] = mapped_column(Integer)

    # 分散スイッチの構成（Issue #567）。ホスト・クラスタ・VM の構成とは別に読んで保存するので、成否も別に持つ。
    config_dvs_instance_uuid: Mapped[str | None] = mapped_column(String(256))
    config_dvs_first_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_dvs_last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_dvs_last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_dvs_last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_dvs_last_error: Mapped[str | None] = mapped_column(Text)
    config_dvs_last_warning: Mapped[str | None] = mapped_column(Text)
    config_dvs_last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_dvs_object_count: Mapped[int | None] = mapped_column(Integer)
    # 前回あったのに 1 つも返らず、行を残した種類（カンマ区切り）。次の回も返らなければ消す。
    config_dvs_empty_held: Mapped[str | None] = mapped_column(String(64))


class InventoryStorageSyncState(Base):
    """ストレージの状態のジョブの収集の状態（Issue #562）。

    ``mount_*`` はホストごとのマウントの状態のジョブ（PR E1、``storage.mount``）。時刻の意味は
    ``InventorySyncState`` の ``state_*`` と同じで、``mount_last_started_at`` は最後に成功した観測の
    読み始め（持ち越しの判定に使う）。後続の PR C・E2 は、同じ表に自分の列を足す（計画書 2.3・2.5）。
    """

    __tablename__ = "inventory_storage_sync_states"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    mount_instance_uuid: Mapped[str | None] = mapped_column(String(256))
    mount_first_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mount_last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mount_last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mount_last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mount_last_error: Mapped[str | None] = mapped_column(Text)
    mount_last_warning: Mapped[str | None] = mapped_column(Text)
    mount_last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mount_object_count: Mapped[int | None] = mapped_column(Integer)
    # ホストは返ったのにデータストアが 0 件の応答を、前回の行を残して 1 回持ち越した印
    # （``ZERO_GUARDED_KEYS`` の ``held`` と同じ考え方。2 回続いたら記録する）。
    mount_empty_held: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # データストアと LUN の対応・NFS の接続先のジョブ（PR C、表 inventory_datastore_devices と
    # storage.nfs）。時刻の意味は mount_* と同じ。instance_uuid は E1・E2 と共有しない。
    mapping_instance_uuid: Mapped[str | None] = mapped_column(String(256))
    mapping_first_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mapping_last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mapping_last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mapping_last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mapping_last_error: Mapped[str | None] = mapped_column(Text)
    mapping_last_warning: Mapped[str | None] = mapped_column(Text)
    mapping_last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 開いている対応の行の数。
    mapping_object_count: Mapped[int | None] = mapped_column(Integer)
    # データストアか VMFS が 0 件の応答を、前回の対応を残して 1 回持ち越した印（mount_empty_held と同じ）。
    mapping_empty_held: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # LUN とパスのジョブ（PR E2a、storage.path と storage.lun）。時刻の意味は mount_* と同じで、
    # paths_last_started_at は最後に成功した回の読み始め。full はホストを数台ずつ読むので、
    # ホストごとの新しさは paths_full_read_at（{host_moid: ISO 8601}）で見る。
    paths_instance_uuid: Mapped[str | None] = mapped_column(String(256))
    paths_first_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paths_last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paths_last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paths_last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paths_last_error: Mapped[str | None] = mapped_column(Text)
    paths_last_warning: Mapped[str | None] = mapped_column(Text)
    paths_last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 今の storage.path の行の数。
    paths_object_count: Mapped[int | None] = mapped_column(Integer)
    paths_full_read_at: Mapped[dict | None] = mapped_column(JSON)


class InventoryDatastoreDevice(Base):
    """データストアと VMFS のエクステントのデバイスの対応（Issue #562 の PR C、計画書 2.3）。

    関係の表（``inventory_relations``）は 600 秒の同期が閉じるので使わない。開いた行（``valid_to``
    が NULL）は観測に無くなったときだけ閉じる。``device_element`` は ``device_element`` の規則の要素。
    """

    __tablename__ = "inventory_datastore_devices"
    __table_args__ = (
        CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from",
            name="ck_inventory_datastore_devices_valid_period",
        ),
        Index(
            "uq_inventory_datastore_devices_open",
            "vcenter_id",
            "datastore_moid",
            "device_element",
            unique=True,
            sqlite_where=text("valid_to IS NULL"),
            postgresql_where=text("valid_to IS NULL"),
        ),
        # PR D の照会（デバイスから、その時点のデータストア）。
        Index(
            "ix_inventory_datastore_devices_device",
            "vcenter_id",
            "device_element",
            "valid_from",
        ),
        # 保持期間を過ぎた閉じた行の削除。
        Index("ix_inventory_datastore_devices_valid_to", "valid_to"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"))
    datastore_moid: Mapped[str] = mapped_column(String(256))
    datastore_name: Mapped[str | None] = mapped_column(String(1024))
    device_element: Mapped[str] = mapped_column(String(512))
    # 読んだ diskName の生の値（1,024 文字で切る）。
    disk_name: Mapped[str] = mapped_column(String(1024))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 最後にこの対応を観測した読み取りの読み始め。
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InventoryConfigState(Base):
    __tablename__ = "inventory_config_states"
    __table_args__ = (
        UniqueConstraint("vcenter_id", "moid", "category", name="uq_inventory_config_states_entity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"))
    moid: Mapped[str] = mapped_column(String(256))
    category: Mapped[str] = mapped_column(String(32))
    entity_type: Mapped[str] = mapped_column(String(256))
    entity_name: Mapped[str] = mapped_column(String(1024))
    format: Mapped[int] = mapped_column(Integer)
    value: Mapped[dict] = mapped_column(JSON)
    value_hash: Mapped[str] = mapped_column(String(64))
    change_version: Mapped[str | None] = mapped_column(String(256))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InventoryConfigDiff(Base):
    __tablename__ = "inventory_config_diffs"
    __table_args__ = (
        CheckConstraint("changed_after <= observed_at", name="ck_inventory_config_diffs_period"),
        Index("ix_inventory_config_diffs_entity", "vcenter_id", "moid", "observed_at"),
        Index("ix_inventory_config_diffs_observed", "observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"))
    moid: Mapped[str] = mapped_column(String(256))
    category: Mapped[str] = mapped_column(String(32))
    entity_type: Mapped[str] = mapped_column(String(256))
    entity_name: Mapped[str] = mapped_column(String(1024))
    element: Mapped[str | None] = mapped_column(String(1024))
    element_label: Mapped[str | None] = mapped_column(String(1024))
    attribute: Mapped[str | None] = mapped_column(String(64))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    truncated: Mapped[bool] = mapped_column(Boolean)
    changed_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InventoryEntityState(Base):
    """対象・キー・要素ごとの今の状態（Issue #564）。要素の無いキーは element が空文字。"""

    __tablename__ = "inventory_entity_states"
    __table_args__ = (
        UniqueConstraint(
            "vcenter_id", "moid", "key", "element", name="uq_inventory_entity_states_entity"
        ),
        # キーと要素で引く（データストアのマウントを引く、届かないマウントのホストを探す。Issue #562 の PR F1a）。
        Index("ix_inventory_entity_states_key_element", "vcenter_id", "key", "element"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"))
    moid: Mapped[str] = mapped_column(String(256))
    entity_type: Mapped[str] = mapped_column(String(256))
    entity_name: Mapped[str] = mapped_column(String(1024))
    key: Mapped[str] = mapped_column(String(64))
    element: Mapped[str] = mapped_column(String(512), default="")
    format: Mapped[int] = mapped_column(Integer)
    value: Mapped[dict] = mapped_column(JSON)
    value_hash: Mapped[str] = mapped_column(String(64))
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InventoryEntityStateChange(Base):
    """状態の変化（Issue #564）。kind は change・reboot・removed・summary。"""

    __tablename__ = "inventory_entity_state_changes"
    __table_args__ = (
        CheckConstraint(
            "changed_after <= observed_at", name="ck_inventory_entity_state_changes_period"
        ),
        Index("ix_inventory_entity_state_changes_entity", "vcenter_id", "moid", "observed_at"),
        Index("ix_inventory_entity_state_changes_observed", "observed_at"),
        # データストアのマウントの変化を引く（Issue #562 の PR F1a）。
        Index(
            "ix_inventory_entity_state_changes_key_element",
            "vcenter_id",
            "key",
            "element",
            "observed_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"))
    moid: Mapped[str] = mapped_column(String(256))
    entity_type: Mapped[str] = mapped_column(String(256))
    entity_name: Mapped[str] = mapped_column(String(1024))
    key: Mapped[str] = mapped_column(String(64))
    element: Mapped[str] = mapped_column(String(512), default="")
    kind: Mapped[str] = mapped_column(String(32))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    truncated: Mapped[bool] = mapped_column(Boolean)
    # ホストの時計の時刻（再起動の時刻）。changed_after・observed_at はアプリの時計。
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    changed_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EventRecord(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("vcenter_id", "collector_id", "vmware_key", name="uq_event_collector_vmware_key"),
        Index("ix_events_vcenter_id_occurred_at", "vcenter_id", "occurred_at"),
        Index("ix_events_event_type_occurred_at", "event_type", "occurred_at"),
        Index("ix_events_vcenter_id_entity_moid", "vcenter_id", "entity_moid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    collector_id: Mapped[str] = mapped_column(String(64), default="builtin.vcenter.events", index=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    event_type: Mapped[str] = mapped_column(String(512), index=True)
    message: Mapped[str] = mapped_column(Text, default="")
    severity: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    user_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    entity_name: Mapped[str | None] = mapped_column(String(1024), nullable=True, index=True)
    entity_type: Mapped[str | None] = mapped_column(String(256), nullable=True)
    entity_moid: Mapped[str | None] = mapped_column(String(256), nullable=True)
    vmware_key: Mapped[int] = mapped_column(Integer, index=True)
    chain_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notable_score: Mapped[int] = mapped_column(Integer, default=0, index=True)
    notable_tags: Mapped[list | None] = mapped_column(JSON, nullable=True)
    user_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    # EventEx の引数（キーと値の組）。上限は plugin-api の limits.MAX_EVENT_ARGUMENTS など。
    # 引数の無いイベントと、この列より前に取り込んだ行は NULL。
    arguments: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 上限で引数を切った・捨てたら True。引数が無ければ NULL。
    arguments_truncated: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    fault_type: Mapped[str | None] = mapped_column(String(256), nullable=True)

    vcenter: Mapped["VCenter"] = relationship(back_populates="events")

    entities: Mapped[list["EventEntity"]] = relationship(
        back_populates="event",
        passive_deletes="all",
    )


# タイムラインを moid で絞るとき、関連する対象として数えない子表の役割（Issue #572）。vCenter の基底の Event は、
# ホストと VM のほぼすべてのイベントに、所属するクラスタ（computeResource）とデータセンター（datacenter）を付ける
# （plugin-api の vmware.event_entities）。これを数えると、クラスタやデータセンターで絞った結果が vCenter 全体の
# イベントになり、一覧の上限も超える。所属は出来事の当事者ではないので除く。parent・newParent・resourcePool など、
# 移動や作成のイベントで当事者として付く役割は残す。外部のプラグインが独自に入れる役割も残す（除くのはここに
# 挙げた名前だけ）。主な対象がクラスタのイベントは、events の主な対象の列で一致する。
MEMBERSHIP_ENTITY_ROLES = frozenset({"computeResource", "datacenter"})
# 部分索引 ix_event_entities_related_moid の条件。問い合わせにも同じ文字列を使う。SQLite はバインド変数の条件から
# 部分索引を選べないので、固定の定数を SQL の文字列にする（値はこの定数だけで、利用者の入力は入らない）。
# 変えるときは索引を作り直す移行を足す。
RELATED_ENTITY_ROLE_PREDICATE = "role NOT IN ({})".format(
    ", ".join(f"'{role}'" for role in sorted(MEMBERSHIP_ENTITY_ROLES))
)


class EventEntity(Base):
    __tablename__ = "event_entities"
    __table_args__ = (
        UniqueConstraint("event_id", "role", "position", name="uq_event_entities_event_id_role_position"),
        Index("ix_event_entities_vcenter_id_entity_moid", "vcenter_id", "entity_moid"),
        # 関連する対象の照合用。所属の行（vCenter のほぼ全イベントに付く）を含めず、event_id まで索引で読む
        Index(
            "ix_event_entities_related_moid",
            "vcenter_id",
            "entity_moid",
            "event_id",
            sqlite_where=text(RELATED_ENTITY_ROLE_PREDICATE),
            postgresql_where=text(RELATED_ENTITY_ROLE_PREDICATE),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True))
    role: Mapped[str] = mapped_column(String(64))
    position: Mapped[int] = mapped_column(Integer)
    is_primary: Mapped[bool] = mapped_column(Boolean)
    entity_type: Mapped[str | None] = mapped_column(String(256))
    entity_moid: Mapped[str | None] = mapped_column(String(256))
    entity_name: Mapped[str | None] = mapped_column(String(1024))

    event: Mapped["EventRecord"] = relationship(back_populates="entities")


class LogRecord(Base):
    __tablename__ = "log_records"
    __table_args__ = (
        UniqueConstraint("vcenter_id", "collector_id", "source_id", "log_kind", "file_generation", "byte_offset", name="uq_log_source_position"),
        Index("ix_log_vcenter_effective_time", "vcenter_id", "effective_at", "id"),
        Index("ix_log_effective_time_id", "effective_at", "id"),
        Index("ix_log_vcenter_pattern_effective", "vcenter_id", "pattern_key", "effective_at"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"))
    collector_id: Mapped[str] = mapped_column(String(64))
    source_id: Mapped[str] = mapped_column(String(128), index=True)
    host: Mapped[str] = mapped_column(String(512))
    log_kind: Mapped[str] = mapped_column(String(64), index=True)
    file_generation: Mapped[str] = mapped_column(String(128))
    byte_offset: Mapped[int] = mapped_column(BigInteger)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    severity: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    pattern_key: Mapped[str | None] = mapped_column(String(32))
    pattern_version: Mapped[int | None] = mapped_column(SmallInteger)


class LogPattern(Base):
    __tablename__ = "log_patterns"
    __table_args__ = (
        UniqueConstraint("vcenter_id", "pattern_key", name="uq_log_patterns_vcenter_key"),
        Index("ix_log_patterns_vcenter_first", "vcenter_id", "first_seen_at"),
        Index("ix_log_patterns_vcenter_warning_first", "vcenter_id", "warning_first_seen_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"))
    log_kind: Mapped[str] = mapped_column(String(64))
    pattern_key: Mapped[str] = mapped_column(String(32))
    pattern_version: Mapped[int] = mapped_column(SmallInteger)
    template: Mapped[str] = mapped_column(String(500))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_count: Mapped[int] = mapped_column(BigInteger)
    max_severity_rank: Mapped[int] = mapped_column(Integer)
    warning_first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    warning_first_source_id: Mapped[str | None] = mapped_column(String(128))


class LogPatternBaseline(Base):
    __tablename__ = "log_pattern_baselines"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    source_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    log_kind: Mapped[str] = mapped_column(String(64), primary_key=True)
    pattern_version: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LogPatternBackfillState(Base):
    __tablename__ = "log_pattern_backfill_state"

    pattern_version: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    upper_id: Mapped[int | None] = mapped_column(BigInteger)
    last_id: Mapped[int] = mapped_column(BigInteger)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pending_upper_id: Mapped[int | None] = mapped_column(BigInteger)
    pending_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# タイムライン表示（incident_timeline_view._collect_logs）の、error 以上のログを期間で絞る問い合わせ用。
# 重大度は大文字小文字・前後の空白を無視して比べるので、問い合わせと同じ式（lower(trim(severity))）で
# 索引にする（SQLite は式が一致しないと使わない）。大半を占める info / warning の行を読まずに済む。
Index(
    "ix_log_records_severity_norm_effective",
    func.lower(func.trim(LogRecord.severity)),
    LogRecord.effective_at,
)
# 同じ問い合わせで vCenter を指定したとき用。SQLite は指定ありだと ix_log_vcenter_effective_time
# （vcenter_id, effective_at）を選び、期間内の全ログ（大半は info / warning）を読むので、vCenter を先頭にした
# 同じ式の索引を足す。
Index(
    "ix_log_records_vcenter_severity_norm_effective",
    LogRecord.vcenter_id,
    func.lower(func.trim(LogRecord.severity)),
    LogRecord.effective_at,
)


class EventScoreRule(Base):
    """Per-event-type additive adjustment to ``score_event`` base score (stored in ``events.notable_score``)."""

    __tablename__ = "event_score_rules"
    __table_args__ = (UniqueConstraint("event_type", name="uq_event_score_rules_event_type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(512), nullable=False)
    score_delta: Mapped[int] = mapped_column(Integer, nullable=False)


class EventTypeGuide(Base):
    """イベント種別ごとの一般的な説明・原因・対処（運用者が登録）。"""

    __tablename__ = "event_type_guides"
    __table_args__ = (UniqueConstraint("event_type", name="uq_event_type_guides_event_type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(512), nullable=False)
    general_meaning: Mapped[str | None] = mapped_column(Text, nullable=True)
    typical_causes: Mapped[str | None] = mapped_column(Text, nullable=True)
    remediation: Mapped[str | None] = mapped_column(Text, nullable=True)
    action_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class MetricSample(Base):
    __tablename__ = "metric_samples"
    __table_args__ = (
        UniqueConstraint(
            "vcenter_id",
            "sampled_at",
            "entity_moid",
            "metric_key",
            name="uq_metric_sample_point",
        ),
        Index(
            "ix_metric_samples_vcenter_entity_metric_sampled",
            "vcenter_id",
            "entity_moid",
            "metric_key",
            "sampled_at",
        ),
        # タイムライン表示（incident_timeline_view._collect_metrics）が、期間内の閾値以上のサンプルを
        # vCenter・指標ごとの範囲走査で探すため。value まで含めて、閾値未満の行では表を引かない。
        # entity_moid・entity_name も含めて、閾値以上のサンプルの数え上げと、対象（名前か moid）に当たる系列の
        # 探索を表を引かずに済ませる（含めないと、超過が多いとき対象で絞った数え上げだけで 5 秒かかった）。
        # SQLite だけに作る。PostgreSQL は計測でこの索引を選ばず（期間が短いと sampled_at、長いと metric_key の
        # 索引を使う）、書き込みの費用だけが増えるため。
        Index(
            "ix_metric_samples_vcenter_metric_sampled_value",
            "vcenter_id",
            "metric_key",
            "sampled_at",
            "value",
            "entity_moid",
            "entity_name",
        ).ddl_if(dialect="sqlite"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    collector_id: Mapped[str] = mapped_column(String(64), default="builtin.vcenter.host_quickstats", index=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"))
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    entity_type: Mapped[str] = mapped_column(String(128), index=True)
    entity_moid: Mapped[str] = mapped_column(String(256), index=True)
    entity_name: Mapped[str] = mapped_column(String(1024), default="")
    metric_key: Mapped[str] = mapped_column(String(256), index=True)
    value: Mapped[float] = mapped_column(Float)

    vcenter: Mapped["VCenter"] = relationship(back_populates="metric_samples")


class IngestionState(Base):
    __tablename__ = "ingestion_state"
    __table_args__ = (UniqueConstraint("vcenter_id", "kind", name="uq_ingestion_vcenter_kind"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(64), index=True)
    cursor_value: Mapped[str | None] = mapped_column(Text, nullable=True)

    vcenter: Mapped["VCenter"] = relationship(back_populates="ingestion_states")


# 平常時との比較（docs/plans/2026-12-02-baseline-comparison.md）。
# hour_start は DIGEST_DISPLAY_TIMEZONE の正時を UTC で表した時刻（時間帯の始まり）。


class MetricSeries(Base):
    """集計するメトリクスの系列。生データが消えた後も名前を出せるように、対象の名前を持つ。"""

    __tablename__ = "metric_series"
    __table_args__ = (
        UniqueConstraint("vcenter_id", "entity_moid", "metric_key", name="uq_metric_series_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE")
    )
    entity_moid: Mapped[str] = mapped_column(String(256))
    metric_key: Mapped[str] = mapped_column(String(256))
    entity_type: Mapped[str] = mapped_column(String(128))
    entity_name: Mapped[str] = mapped_column(String(1024), default="")
    # entity_name を取った時間帯。遅れて届いた古い時間帯の名前で、新しい名前を上書きしないため。
    name_hour: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class HourlyMetricStat(Base):
    """系列ごと・時間帯ごとのメトリクスの集計。"""

    __tablename__ = "hourly_metric_stats"
    __table_args__ = (Index("ix_hourly_metric_stats_hour", "hour_start"),)

    series_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("metric_series.id", ondelete="CASCADE"), primary_key=True
    )
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    sample_count: Mapped[int] = mapped_column(Integer)
    value_sum: Mapped[float] = mapped_column(Float)
    value_min: Mapped[float] = mapped_column(Float)
    value_max: Mapped[float] = mapped_column(Float)


class HourlyEventCount(Base):
    """vCenter ごと・時間帯ごと・イベント種別ごとの件数。0 件の種別は行を持たない。"""

    __tablename__ = "hourly_event_counts"
    __table_args__ = (Index("ix_hourly_event_counts_hour", "hour_start"),)

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(512), primary_key=True)
    event_count: Mapped[int] = mapped_column(Integer)


class HourlyLogCount(Base):
    """vCenter ごと・時間帯ごと・ホストごとのログの件数。行があることは、そのホストのログが届いていたことを示す。"""

    __tablename__ = "hourly_log_counts"
    __table_args__ = (Index("ix_hourly_log_counts_hour", "hour_start"),)

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    host: Mapped[str] = mapped_column(String(512), primary_key=True)
    log_count: Mapped[int] = mapped_column(Integer)
    warning_count: Mapped[int] = mapped_column(Integer)
    error_count: Mapped[int] = mapped_column(Integer)


class HourlyCoverage(Base):
    """その時間帯に、vCenter からイベントかメトリクスを 1 件以上集めたこと（イベントの 0 件と未収集を分ける）。"""

    __tablename__ = "hourly_coverage"
    __table_args__ = (Index("ix_hourly_coverage_hour", "hour_start"),)

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)


class EventCollectionSpan(Base):
    """イベントのコレクタが取りこぼさずに取った、続いた時刻の範囲 ``[span_start, span_end)``（Issue #443）。

    取り込みのたびに最新の行を延ばし、途切れたら新しい行を入れる。古い行は履歴として残し、
    集計のジョブはそこから時間帯ごとの記録（``hourly_event_coverage``）を作る。

    ``span_end`` はアプリの今の時刻で丸めた終わり、``claimed_end`` はコレクタが主張した丸める前の
    終わりである。vCenter の時計が進んでいると、次の回の始まりがアプリの今の時刻より後になるので、
    続いているかは ``claimed_end`` で判定する。
    """

    __tablename__ = "event_collection_spans"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    collector_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    span_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    span_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claimed_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class HourlyEventCoverage(Base):
    """コレクタがその時間帯のイベントを取っていたこと。``complete`` は時間帯を丸ごと取りきったか。"""

    __tablename__ = "hourly_event_coverage"
    __table_args__ = (Index("ix_hourly_event_coverage_hour", "hour_start"),)

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    collector_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    complete: Mapped[bool] = mapped_column(Boolean)


class BaselineDirtyHour(Base):
    """数え直しが要る時間帯の印。生データと同じトランザクションで付け、version は付けるたびに進める。"""

    __tablename__ = "baseline_dirty_hours"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True
    )
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, default=1)
    marked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BaselineRollupState(Base):
    """集計の状態（1 行だけ）。集計に使ったタイムゾーンを覚え、区切りがずれる変更に気づく。"""

    __tablename__ = "baseline_rollup_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    timezone: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CollectorRunState(Base):
    """Latest execution state for one collector and vCenter."""

    __tablename__ = "collector_run_states"
    __table_args__ = (
        UniqueConstraint("vcenter_id", "collector_id", name="uq_collector_run_vcenter_plugin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("vcenters.id", ondelete="CASCADE"))
    collector_id: Mapped[str] = mapped_column(String(64), index=True)
    collector_version: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16), index=True)
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    events_inserted: Mapped[int] = mapped_column(Integer, default=0)
    metrics_inserted: Mapped[int] = mapped_column(Integer, default=0)
    logs_inserted: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class CollectorRun(Base):
    """収集の実行 1 回ごとの履歴（Issue #571）。

    ``collector_run_states`` は収集処理と vCenter の組ごとに最新の 1 件だけを持ち、上書きする。
    この表は実行のたびに 1 行を足し、``collector_run_retention_days`` を過ぎた行を定期の削除で消す。
    開始と終了はアプリの時計で記録する。``error_message`` は ``collector_run_states`` と同じく
    秘密の値を含まない要約（``plugins.runtime._safe_error``）で、``error_type`` は例外の型の名前
    （外部プラグインではプラグイン側の型の名前）。``truncated`` は、件数の上限などで取得を途中で切り、
    情報源に読み残しがあった回に立つ（``CollectionBatch.truncated``）。上限で対象を絞り、残りを次の回にも
    読まない場合も含む（``builtin.vcenter.host_top_vms``）。
    """

    __tablename__ = "collector_runs"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_collector_runs"),
        CheckConstraint("status IN ('ok', 'failed')", name="ck_collector_runs_status"),
        Index("ix_collector_runs_vcenter_collector_started", "vcenter_id", "collector_id", "started_at"),
        Index("ix_collector_runs_started_at", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("vcenters.id", ondelete="CASCADE", name="fk_collector_runs_vcenter_id"),
    )
    collector_id: Mapped[str] = mapped_column(String(64))
    collector_version: Mapped[str] = mapped_column(String(64), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16))
    events_inserted: Mapped[int] = mapped_column(Integer, default=0)
    metrics_inserted: Mapped[int] = mapped_column(Integer, default=0)
    logs_inserted: Mapped[int] = mapped_column(Integer, default=0)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    error_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class CollectorPluginSetting(Base):
    """Operator-managed collector configuration edited through the API.

    NULL は「未設定」を意味し、下位の設定ソース（TOML → manifest 既定値）へ委譲する。
    環境変数は常にこの層より優先される。
    """

    __tablename__ = "collector_plugin_settings"

    plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timeout_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    config_values: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    configuration_managed: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class InstalledPlugin(Base):
    """Record of one dynamically installed plugin distribution."""

    __tablename__ = "installed_plugins"
    __table_args__ = (
        UniqueConstraint("distribution", name="uq_installed_plugin_distribution"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    distribution: Mapped[str] = mapped_column(String(255), index=True)
    version: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(16))
    origin: Mapped[str] = mapped_column(String(1024), default="")
    install_path: Mapped[str] = mapped_column(String(1024), default="")
    status: Mapped[str] = mapped_column(String(16), index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    installed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )


class DigestRecord(Base):
    """バッチ生成した Markdown ダイジェスト（期間・種別ごとに 1 行）。同一期間の再実行は別行として蓄積可能。"""

    __tablename__ = "digest_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    kind: Mapped[str] = mapped_column(String(64), index=True)
    body_markdown: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # UTC で保存（ローカル now だと SQLite 等で tz 欠落時に naive が UTC 扱いされ、表示が 9h ずれる）。
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

class EventTypeResearch(Base):
    """event_type 単位の WEB 調査結果キャッシュ（原因・対処情報の要約と出典）。

    status: ok（要約または出典あり）/ no_result（有用な情報なし）/ error（検索失敗）。
    origin: auto（事前調査ジョブ）/ chat（ユーザー起点の同期調査）。
    """

    __tablename__ = "event_type_research"
    __table_args__ = (UniqueConstraint("event_type", name="uq_event_type_research_event_type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    query: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources: Mapped[list | None] = mapped_column(JSON, nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(256), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin: Mapped[str] = mapped_column(String(16), default="auto")
    searched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )


class AlertRule(Base):
    """アラートルール定義。"""

    __tablename__ = "alert_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    rule_type: Mapped[str] = mapped_column(String(64), index=True)  # API の AlertRuleType
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # critical / error / warning（運用上の重大度）
    alert_level: Mapped[str] = mapped_column(String(32), nullable=False, default="warning", index=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    # 通知先（``email`` と ``webhook:名前``）。NULL はメールだけ、[] は「送らない」（Issue #576 の計画書 2.5）。
    # 評価は ``notify_rules.rule_targets()`` で読む。
    notify_targets: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    revision: Mapped[uuid.UUID] = mapped_column(Uuid(), default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    states: Mapped[list["AlertState"]] = relationship(back_populates="rule", cascade="all, delete-orphan")
    event_pattern_units: Mapped[list["AlertEventPatternUnit"]] = relationship(cascade="all, delete-orphan")
    history: Mapped[list["AlertHistory"]] = relationship(back_populates="rule", cascade="all, delete-orphan")


class AlertState(Base):
    """現在のアラート発火状態。"""

    __tablename__ = "alert_states"
    __table_args__ = (
        UniqueConstraint("rule_id", "context_key", name="uq_alert_states_rule_id_context_key"),
        Index("ix_alert_states_vcenter_id_entity_moid", "vcenter_id", "entity_moid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(Integer, ForeignKey("alert_rules.id", ondelete="CASCADE"))
    state: Mapped[str] = mapped_column(String(32), index=True)  # firing / resolved / stale / pending（状態のアラートの 1 回目の観測）
    context_key: Mapped[str] = mapped_column(String(512), index=True)
    fired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 障害パターンのルールで ``grouping: shared`` のとき、まとまりの鍵の行に写した今のメンバーの表記（台数つき）。
    # 概要の発火中の行が出す。ホストの鍵とほかの種別は NULL（Issue #573 の PR F2）。
    resource_label: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 対象と条件（Issue #576 の計画書 2.2）。NULL は対象を列に持たない種類の行で、``context_key`` から読む。
    # vCenter を消しても行と履歴の対象が残るよう、外部キーは付けない。
    vcenter_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    entity_moid: Mapped[str | None] = mapped_column(String(256), nullable=True)
    entity_name: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # イベントの種別か、状態の条件の ID。
    condition: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 期限の「近い・切れた」、センサーの「黄・赤」。
    stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 最後に判定できた時刻と、逆の判定が初めて出た観測の時刻。
    last_judged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    candidate_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 発火を知らせて、まだ回復を知らせていない通知先の名前（同 2.6）。NULL は「分からない」、[] は「どこにも開いて
    # いない」。None を代入しても JSON の null にせず、SQL の NULL にする。移行 a576e3a4b5c6 の後は、どの行も値を持つ。
    open_targets: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # 行の版。評価と手動の解消は、行を変えるたびに 1 増やす（同 2.6）。
    notify_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 通知の受け側が、同じアラートの発火と回復を対応付ける ID（同 2.6）。最初に配送を登録したときに 1 回だけ入れる。
    alert_uid: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)

    rule: Mapped["AlertRule"] = relationship(back_populates="states")


class EventPatternDetectionRecord(Base):
    """障害パターンの検知かまとまりの、始まりから終わりまでの 1 回分（Issue #574）。

    規則の正本は ``docs/plans/2026-12-10-detection-history-and-evidence.md`` の 3 章。書くのは
    ``services/event_patterns/history.py`` だけ。``samples`` にイベントの本文は入れない。
    """

    __tablename__ = "event_pattern_detection_records"
    __table_args__ = (
        UniqueConstraint(
            "vcenter_id", "pattern_id", "unit_kind", "subject_key", "device_key", "first_utc",
            name="uq_event_pattern_detection_records_key_first",
        ),
        Index("ix_event_pattern_detection_records_subject", "vcenter_id", "subject_key", "last_utc"),
        Index("ix_event_pattern_detection_records_pattern", "pattern_id", "last_utc"),
        Index("ix_event_pattern_detection_records_last_utc", "last_utc"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"))
    pattern_id: Mapped[str] = mapped_column(String(64))
    # entity（検知の単位）・cluster・device（まとまり）。
    unit_kind: Mapped[str] = mapped_column(String(16))
    subject_key: Mapped[str] = mapped_column(String(256))
    # 一意の制約に NULL を入れないよう、デバイスの無い行は ''。
    device_key: Mapped[str] = mapped_column(String(256), default="", server_default="")
    entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name_snapshot: Mapped[str | None] = mapped_column(String(512), nullable=True)
    first_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    event_count: Mapped[int] = mapped_column(Integer)
    max_event_id: Mapped[int] = mapped_column(Integer)
    samples: Mapped[list[dict]] = mapped_column(JSON)
    # まとまりだけ。数えるための moid の全部（上限つき）と、表示の見本（名前つき）。
    member_moids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    member_overflow: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    members: Mapped[list[dict] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EventPatternRecordCursor(Base):
    """vCenter ごとの、記録のジョブが処理し終えた ``events.id`` の最大と、記録の始まり（Issue #574）。

    ``recorded_since`` は、それより後に終わった検知をすべて記録したと言える確かな下限（最初の回と、イベントの
    保持期間の穴の回の、窓の始まり）。読む側は窓を引かない（PR #668）。パターンごとの理由（後から足した・条件を
    変えた・行数の上限で省いた）は ``EventPatternStart.started_at`` に持ち、読む側は遅いほうを使う。
    """

    __tablename__ = "event_pattern_record_cursors"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True)
    last_event_id: Mapped[int] = mapped_column(Integer)
    recorded_since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EventPatternStart(Base):
    """障害パターンの定義の始まり。vCenter とパターンごと（Issue #575 の PR B2）。

    読み書きは ``services/event_patterns/starts.py`` だけが行う。規則の正本は
    ``docs/plans/2027-01-02-event-pattern-extension.md`` の 2.4。
    """

    __tablename__ = "event_pattern_starts"

    vcenter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vcenters.id", ondelete="CASCADE"), primary_key=True)
    pattern_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # 判定に関わる欄のハッシュ。移行で入れた行は空で、「今の定義と同じ」と読む。
    definition_hash: Mapped[str] = mapped_column(String(64), default="", server_default="")
    # この定義を、この条件で使い始めた時刻。
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # これより後に終わった検知はすべて記録した、と言える時刻。空は「まだ記録していない」。
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AlertEventPatternUnit(Base):
    """``grouping: shared`` の障害パターンのルールの、（ルール, パターン, ホスト）ごとの通知の状態。

    ``host`` のルールの ``alert_states`` のホストの鍵の行と同じ列・同じ判定で、いつ通知するかを決める。
    ``alert_states`` の行は、ここから写す（``services/alerting/alert_eval_event_pattern.py``、Issue #573 の PR F2）。
    """

    __tablename__ = "alert_event_pattern_units"
    __table_args__ = (
        UniqueConstraint("rule_id", "context_key", name="uq_alert_event_pattern_units_rule_id_context_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(Integer, ForeignKey("alert_rules.id", ondelete="CASCADE"))
    # ホストの鍵 ``{vcenter_id}:{ホストの moid}:{パターン}``。
    context_key: Mapped[str] = mapped_column(String(512))
    # 最後の評価で、この単位を写した ``alert_states`` の鍵（まとまりの鍵かホストの鍵）。手動の解消が引く。
    group_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    state: Mapped[str] = mapped_column(String(32))  # firing / resolved
    fired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AlertHistory(Base):
    """通知履歴。"""

    __tablename__ = "alert_history"
    __table_args__ = (
        Index("ix_alert_history_vcenter_id_entity_moid", "vcenter_id", "entity_moid"),
        Index("ix_alert_history_rule_id_registered_at", "rule_id", "registered_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(Integer, ForeignKey("alert_rules.id", ondelete="CASCADE"))
    # 通知送信時点のレベル（ルール変更後も履歴上の重大度を保つ）
    alert_level: Mapped[str] = mapped_column(String(32), nullable=False, default="warning", index=True)
    state: Mapped[str] = mapped_column(String(32), index=True)
    context_key: Mapped[str] = mapped_column(String(512), index=True)
    # 共通の対象の鍵（``@cluster/…``・``@device/…``）の通知を登録したときの表記（「クラスタ cl01（ホスト 16 台）」）と、
    # 対象を列に持つ通知の表記。ホストの鍵とほかの種別の通知、列を足す前の行は NULL（Issue #573 の PR F2）。
    resource_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 通知履歴の一覧（降順）と保持期間の削除がこの列の順序・範囲で引く。タイムラインは occurred_at を使う。
    notified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
    # その状態への遷移が起きた時刻（後から変わらない）。notified_at は配信を試すたびに更新されるため、
    # 出来事の時刻にはこちらを使う。未指定なら notified_at（それも無ければ現在時刻）を入れる。
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
        default=lambda ctx: (
            ctx.get_current_parameters().get("notified_at") or datetime.now(timezone.utc)
        ),
    )
    # email / mock / none。webhook もある。配送が 2 つ以上なら multiple（計画書 2.5「履歴のまとめ」）。
    channel: Mapped[str] = mapped_column(String(64))
    success: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    delivery_status: Mapped[str] = mapped_column(
        String(16), nullable=False,
        default=lambda ctx: ("skipped" if ctx.get_current_parameters().get("success") is None
                             else "succeeded" if ctx.get_current_parameters()["success"] else "failed"),
    )
    attempt_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # 登録したときの対象と条件（``AlertState`` の同じ名前の列の写し。Issue #576 の計画書 2.2）。
    vcenter_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    entity_moid: Mapped[str | None] = mapped_column(String(256), nullable=True)
    entity_name: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    condition: Mapped[str | None] = mapped_column(String(512), nullable=True)
    stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 登録した時刻（後から変わらない）。notified_at は再送で進み、occurred_at はイベントの時刻になりうるので、
    # 通知の上限の窓にはこちらを使う（同 2.6）。列を足す前の行は NULL。
    registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 知らせなかった理由など。NULL は普通の通知（同 2.6）。
    notify_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # スナップショットと発火時の材料を作る番を取った時刻。NULL から変えた処理だけが作る（同 2.5）。取った後に止まると
    # 作られない。作らない状態（回復など）の履歴でも、最初の試行で入る。
    snapshot_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    rule: Mapped["AlertRule"] = relationship(back_populates="history")


class AlertDelivery(Base):
    """1 件の通知（履歴の行）を、1 つの通知先へ送る配送（Issue #576 の計画書 2.5）。結果が決まった後も残る。

    知らせなかった履歴（``webhook_only`` のほかの ``notify_reason`` と、通知先が空のルール）と、表を作る前に終わった履歴には
    無い。
    """

    __tablename__ = "alert_deliveries"
    __table_args__ = (
        UniqueConstraint("history_id", "channel", "destination", name="uq_alert_deliveries_history_destination"),
        # 消した行の ID を使い回さない。送信の間に履歴が消えたとき、結果を後の配送に書かないため。
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    history_id: Mapped[int] = mapped_column(Integer, ForeignKey("alert_history.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(16))  # email / webhook（モックは is_mock で表す）
    # 登録したときのモード。後でモードを切っても、ログに書くだけにする。
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # 通知先の名前（メールは email）。宛先や URL は入れない。
    destination: Mapped[str] = mapped_column(String(64))
    # 登録したときの ``AlertState`` の ``alert_uid`` と ``notify_seq``。NULL は、表を作る前に登録した配送か、状態の行が無い。
    alert_uid: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16))  # pending / retrying / succeeded / failed / skipped
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class AlertNotificationOutbox(Base):
    """One durable intent per unfinished delivery; contains no SMTP credentials."""

    __tablename__ = "alert_delivery_outbox"
    __table_args__ = (Index("ix_alert_delivery_outbox_due", "next_attempt_at", "created_at"),)

    delivery_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("alert_deliveries.id", ondelete="CASCADE"), primary_key=True, autoincrement=False,
    )
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    # メールだけの列。
    from_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    to_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    notification: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # 配送の行から引く、読むだけの値（列ではない）。使えるのは、読み込んだ行をそのまま読むときだけ。行を変えて flush
    # すると期限切れになり、非同期のセッションでは次に読んだときに MissingGreenlet になる。変える処理では
    # ``AlertDelivery.history_id`` を使う。
    history_id: Mapped[int] = column_property(
        select(AlertDelivery.history_id).where(AlertDelivery.id == delivery_id).scalar_subquery()
    )


class IncidentTimelineManualSnapshot(Base):
    """手動保存したインシデントタイムラインスナップショット。"""

    __tablename__ = "incident_timeline_manual_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    from_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    to_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    timestamp_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    operator_note: Mapped[str] = mapped_column(Text, nullable=False)
    build_request_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    snapshot_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="manual", index=True)
    trigger_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    trigger_evidence: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    graph_context: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    # 保存時の POST /api/incident-timeline/view のリクエストと結果。NULL は条件だけの旧スナップショット。
    # None を明示して代入すると JSON の null になるので、無いときは属性を設定しない。
    view_request_payload: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    result_payload: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )


class Incident(Base):
    """障害ごとの対応状況と要約。"""

    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'monitoring', 'resolved')", name="ck_incidents_status"),
        CheckConstraint("(status = 'resolved') = (resolved_at IS NOT NULL)", name="ck_incidents_resolved_at"),
        Index("ix_incidents_status_updated_at", "status", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(16))
    level: Mapped[str | None] = mapped_column(String(16))
    assignee: Mapped[str | None] = mapped_column(String(256))
    summary: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    created_by: Mapped[str] = mapped_column(String(256))
    updated_by: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revision: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)


class IncidentEntry(Base):
    """インシデントのメモと操作の記録。"""

    __tablename__ = "incident_entries"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    body: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[str | None] = mapped_column(String(256))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IncidentDiagnosticRun(Base):
    """実行時点のコマンド、接続先と結果の写し。"""

    __tablename__ = "incident_diagnostic_runs"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    command_kind: Mapped[str] = mapped_column(String(16))
    command_ref: Mapped[str] = mapped_column(String(100))
    command_title: Mapped[str] = mapped_column(String(100))
    command_line: Mapped[str] = mapped_column(Text)
    executed: Mapped[bool | None] = mapped_column(Boolean)
    params: Mapped[dict[str, str]] = mapped_column(JSON)
    target_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    product: Mapped[str] = mapped_column(String(16))
    host_name: Mapped[str] = mapped_column(String(512))
    ssh_host: Mapped[str] = mapped_column(String(512))
    ssh_port: Mapped[int] = mapped_column(Integer)
    ssh_username: Mapped[str] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(16))
    exit_status: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(32))
    stdout: Mapped[str] = mapped_column(Text)
    stderr: Mapped[str] = mapped_column(Text)
    stdout_truncated: Mapped[bool] = mapped_column(Boolean)
    stderr_truncated: Mapped[bool] = mapped_column(Boolean)
    elapsed_ms: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    run_by: Mapped[str] = mapped_column(String(256))


class IncidentEvent(Base):
    """紐付け時点のイベントの写し。"""

    __tablename__ = "incident_events"
    __table_args__ = (
        UniqueConstraint("incident_id", "vcenter_id", "collector_id", "vmware_key", name="uq_incident_events_source"),
        # 対象の詳細画面の逆引き（Issue #553）。
        Index("ix_incident_events_entity", "vcenter_id", "entity_moid"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    event_id: Mapped[int] = mapped_column(Integer)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    collector_id: Mapped[str] = mapped_column(String(64))
    vmware_key: Mapped[int] = mapped_column(Integer)
    vcenter_name: Mapped[str] = mapped_column(String(255))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    event_type: Mapped[str] = mapped_column(String(512))
    severity: Mapped[str | None] = mapped_column(String(64))
    notable_score: Mapped[int] = mapped_column(Integer)
    entity_type: Mapped[str | None] = mapped_column(String(256))
    entity_name: Mapped[str | None] = mapped_column(String(1024))
    entity_moid: Mapped[str | None] = mapped_column(String(256))
    user_name: Mapped[str | None] = mapped_column(String(512))
    message: Mapped[str] = mapped_column(Text)
    user_comment: Mapped[str | None] = mapped_column(Text)
    added_by: Mapped[str] = mapped_column(String(256))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IncidentAlert(Base):
    """紐付け時点の通知履歴の写し。"""

    __tablename__ = "incident_alerts"
    __table_args__ = (
        UniqueConstraint("incident_id", "alert_history_id", "occurred_at", name="uq_incident_alerts_source"),
        # 対象の詳細画面の逆引き（Issue #553）。vcenter_id が NULL の行は等号で一致しない。
        Index("ix_incident_alerts_entity", "vcenter_id", "entity_moid"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    alert_history_id: Mapped[int] = mapped_column(Integer)
    rule_id: Mapped[int] = mapped_column(Integer)
    rule_name: Mapped[str | None] = mapped_column(String(255))
    rule_type: Mapped[str] = mapped_column(String(64))
    alert_level: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(32))
    context_key: Mapped[str] = mapped_column(String(512))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    vcenter_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    vcenter_name: Mapped[str | None] = mapped_column(String(255))
    entity_moid: Mapped[str | None] = mapped_column(String(256))
    entity_name: Mapped[str | None] = mapped_column(String(1024))
    # 対象を列に持つ通知（Issue #576）の、イベントの種別か条件の ID と、段。ほかの種類と、列を足す前の写しは NULL。
    condition: Mapped[str | None] = mapped_column(String(512))
    stage: Mapped[str | None] = mapped_column(String(32))
    added_by: Mapped[str] = mapped_column(String(256))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IncidentLog(Base):
    """紐付け時点のログの写し（Issue #548）。

    元の ``log_records`` の行は保持期間（既定 7 日）で消えるので、外部キーを張らずに要点を写す。
    重複は元の行の自然キー（``uq_log_source_position`` の列）で判定する。``log_records`` は
    ``sqlite_autoincrement`` ではなく、SQLite では ID が再び使われることがあるため。
    """

    __tablename__ = "incident_logs"
    __table_args__ = (
        UniqueConstraint(
            "incident_id", "vcenter_id", "collector_id", "source_id", "log_kind", "file_generation", "byte_offset",
            name="uq_incident_logs_source",
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    log_id: Mapped[int] = mapped_column(Integer)
    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    vcenter_name: Mapped[str] = mapped_column(String(255))
    collector_id: Mapped[str] = mapped_column(String(64))
    source_id: Mapped[str] = mapped_column(String(128))
    log_kind: Mapped[str] = mapped_column(String(64))
    file_generation: Mapped[str] = mapped_column(String(128))
    byte_offset: Mapped[int] = mapped_column(BigInteger)
    host: Mapped[str] = mapped_column(String(512))
    severity: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    message: Mapped[str] = mapped_column(Text)
    message_truncated: Mapped[bool] = mapped_column(Boolean)
    added_by: Mapped[str] = mapped_column(String(256))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IncidentSnapshot(Base):
    """インシデントと保存済みスナップショットの紐付け。"""

    __tablename__ = "incident_snapshots"
    __table_args__ = (
        UniqueConstraint("incident_id", "snapshot_id", name="uq_incident_snapshots_source"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incident_timeline_manual_snapshots.id", ondelete="CASCADE"), index=True,
    )
    added_by: Mapped[str] = mapped_column(String(256))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


#: LLM が書く文の種類と、対象の範囲（Issue #555。計画書 5.1）。2 つの表の時刻の列は ``UtcAwareDateTime``
#: で UTC にそろえて保存する（SQLite で、UTC 以外の tz の値が文字列の比べ方でずれないように）。
INCIDENT_LLM_KINDS = ("investigation_summary", "incident_summary_draft", "report_draft")
INCIDENT_LLM_TARGET_SCOPES = ("all", "linked")
# 必須の JSON の列。既定の JSON 型は None を JSON の null として保存し、NOT NULL を素通りするため、
# None を SQL の NULL にして NOT NULL で止める。
_REQUIRED_JSON = JSON(none_as_null=True)


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class IncidentLlmText(Base):
    """インシデントに紐付けて生成した LLM の文。1 回の生成につき 1 行で、上書きしない（Issue #555）。

    インシデントを消すと（admin の削除、``INCIDENT_RETENTION_DAYS`` による削除）、外部キーの連鎖で消える。
    ``sqlite_autoincrement`` で、消した文の ID を別の文に使い回さない。
    """

    __tablename__ = "incident_llm_texts"
    __table_args__ = (
        CheckConstraint(_in_list("kind", INCIDENT_LLM_KINDS), name="ck_incident_llm_texts_kind"),
        CheckConstraint(_in_list("target_scope", INCIDENT_LLM_TARGET_SCOPES), name="ck_incident_llm_texts_target_scope"),
        # 先頭の列が incident_id なので、外部キーの連鎖の削除にも使える（incident_id だけの索引は作らない）。
        Index("ix_incident_llm_texts_incident_id_generated_at", "incident_id", "generated_at"),
        # チャットのタブの一覧（PR C2）を (generated_at, id) の新しい順でページ送りする。
        Index("ix_incident_llm_texts_generated_at_id", "generated_at", "id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))
    target_scope: Mapped[str] = mapped_column(String(16))
    body: Mapped[dict[str, object]] = mapped_column(_REQUIRED_JSON)
    period_from: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    period_to: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    evidence: Mapped[list[dict[str, object]]] = mapped_column(_REQUIRED_JSON)
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(256))
    input_sha256: Mapped[str] = mapped_column(String(64))
    input_summary: Mapped[dict[str, object]] = mapped_column(_REQUIRED_JSON)
    estimated_input_tokens: Mapped[int] = mapped_column(Integer)
    output_chars: Mapped[int] = mapped_column(Integer)
    generated_by: Mapped[str] = mapped_column(String(256))
    generated_at: Mapped[datetime] = mapped_column(UtcAwareDateTime())


class IncidentLlmPreview(Base):
    """LLM に送る前のプレビューの一時保存。利用者とインシデントの組ごとに最大 1 行（Issue #555。計画書 5.1.1）。

    ``reverse_map`` にはトークンの原文が入る。生成で消費するか、``expires_at`` を過ぎたら
    ``purge_llm_previews`` のジョブ（60 秒ごと）か、要求のたびの削除で行を消す。消した原文は、SQLite のファイルの
    空き領域と移行の前のバックアップには残りうる（PostgreSQL では VACUUM まで）。``input_summary`` は、プレビューで
    作った欄の区分ごとの件数で、生成のときに ``incident_llm_texts`` へそのまま写す。
    """

    __tablename__ = "incident_llm_previews"
    __table_args__ = (
        UniqueConstraint("owner_key", "incident_id", name="uq_incident_llm_previews_owner_incident"),
        CheckConstraint(_in_list("kind", INCIDENT_LLM_KINDS), name="ck_incident_llm_previews_kind"),
        CheckConstraint(
            _in_list("target_scope", INCIDENT_LLM_TARGET_SCOPES), name="ck_incident_llm_previews_target_scope",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    # ``principal_owner_key`` の値（``user:<id>`` か ``<認証元>:<名前>``）。
    owner_key: Mapped[str] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(32))
    target_scope: Mapped[str] = mapped_column(String(16))
    period_from: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    period_to: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    payload: Mapped[dict[str, object]] = mapped_column(_REQUIRED_JSON)
    reverse_map: Mapped[dict[str, str]] = mapped_column(_REQUIRED_JSON)
    refs: Mapped[dict[str, object]] = mapped_column(_REQUIRED_JSON)
    input_sha256: Mapped[str] = mapped_column(String(64))
    input_summary: Mapped[dict[str, object]] = mapped_column(_REQUIRED_JSON)
    estimated_input_tokens: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    expires_at: Mapped[datetime] = mapped_column(UtcAwareDateTime(), index=True)


#: 発火時の材料の収集の状態（Issue #577。計画書 4.3）。
ALERT_EVIDENCE_CAPTURE_STATUSES = ("pending", "partial", "complete", "failed", "skipped")


class AlertEvidenceCapture(Base):
    """アラートの発火の時点の材料と、その収集の状態（Issue #577。計画書 4.3）。自動のスナップショット 1 行に最大 1 行。

    発火の経路は材料の空の行（``pending``、上限を超えたら ``skipped``）だけを作り、材料は別のジョブが集める。
    スナップショットが消えると CASCADE で消える。通知履歴が消えても行は残り、``alert_history_id`` が NULL になる。
    ``rule_id``・``context_key`` は上限の数え方（4.5）のためで、ルールを消しても行は残すので外部キーを付けない。
    ORM の関係（relationship）は付けない（消すときの NULL と CASCADE は DB の外部キーに任せる）。
    時刻の列は ``UtcAwareDateTime``: 上限は ``created_at`` を 24 時間の窓で比べ、SQLite では文字列として比べるため、
    UTC にそろえて保存しないと時差の分だけずれる。``evidence_payload`` は ``none_as_null`` で、None は SQL の NULL。
    """

    __tablename__ = "alert_evidence_captures"
    __table_args__ = (
        UniqueConstraint("snapshot_id", name="uq_alert_evidence_captures_snapshot_id"),
        CheckConstraint(
            _in_list("capture_status", ALERT_EVIDENCE_CAPTURE_STATUSES), name="ck_alert_evidence_captures_status",
        ),
        Index("ix_alert_evidence_captures_alert_history_id", "alert_history_id"),
        Index("ix_alert_evidence_captures_rule_key_created", "rule_id", "context_key", "created_at"),
        Index("ix_alert_evidence_captures_status_due", "capture_status", "capture_due_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incident_timeline_manual_snapshots.id", ondelete="CASCADE"),
    )
    alert_history_id: Mapped[int | None] = mapped_column(ForeignKey("alert_history.id", ondelete="SET NULL"))
    rule_id: Mapped[int] = mapped_column(Integer)
    context_key: Mapped[str] = mapped_column(String(512))
    capture_status: Mapped[str] = mapped_column(String(16))
    fired_at: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    capture_due_at: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    deadline_at: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    capture_attempts: Mapped[int] = mapped_column(Integer, default=0)
    capture_error: Mapped[str | None] = mapped_column(String(500))
    evidence_payload: Mapped[dict[str, object] | None] = mapped_column(_REQUIRED_JSON)
    created_at: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    updated_at: Mapped[datetime] = mapped_column(UtcAwareDateTime())
    # 2 段目（タイムライン）が求めた期間（PR E1b、移行 a577e1b2c3d4）。集めた期間はスナップショットの期間の欄にあり、
    # 行数の上限で狭めたかは、この期間との食い違いで決まる。2 段目に進んでいない行は NULL。
    requested_from: Mapped[datetime | None] = mapped_column(UtcAwareDateTime(), nullable=True)
    requested_to: Mapped[datetime | None] = mapped_column(UtcAwareDateTime(), nullable=True)
    # 行を作った時点のルールの種類と作成の時刻（移行 a577f1b2c3d4）。SQLite の ``alert_rules`` は
    # ``sqlite_autoincrement`` ではなく、消したルールの ID を新しいルールが使い回すことがある。ジョブは種類をここから
    # 読み（ルールの表を引かない）、上限は ``rule_id`` とこの時刻の組で数える（消したルールの行を数えない）。
    # 移行の前に消えたルールの行は NULL。
    rule_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rule_created_at: Mapped[datetime | None] = mapped_column(UtcAwareDateTime(), nullable=True)


class PluginConfigurationDraft(Base):
    __tablename__ = "plugin_configuration_drafts"
    plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    config_values: Mapped[dict] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    tests: Mapped[dict] = mapped_column(JSON, default=dict)


class SSHCredential(Base):
    __tablename__ = "ssh_credentials"
    purpose: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint("purpose IN ('logs', 'diagnostics')", name="ck_ssh_credentials_purpose"),
        default="logs",
        server_default="logs",
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255))
    private_key: Mapped[str] = mapped_column(EncryptedString(65536))
    public_key: Mapped[str] = mapped_column(Text)


class SSHConnection(Base):
    __tablename__ = "ssh_connections"
    purpose: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint("purpose IN ('logs', 'diagnostics')", name="ck_ssh_connections_purpose"),
        default="logs",
        server_default="logs",
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255))
    host: Mapped[str] = mapped_column(String(512))
    port: Mapped[int] = mapped_column(Integer, default=22)
    username: Mapped[str] = mapped_column(String(512))
    credential_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("ssh_credentials.id"))
    candidate_key: Mapped[str | None] = mapped_column(Text)
    approved_key: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=1)


class DiagnosticSetting:
    """管理者が変える設定（診断と、ログのホストの対応）の変更者、変更時刻、リビジョン。"""

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_by: Mapped[str] = mapped_column(String(256))
    updated_by: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revision: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)


class DiagnosticTarget(DiagnosticSetting, Base):
    """vCenter または ESXi と診断用 SSH 接続先の紐付け。"""

    __tablename__ = "diagnostic_targets"
    __table_args__ = (
        CheckConstraint("product IN ('esxi', 'vcenter')", name="ck_diagnostic_targets_product"),
        CheckConstraint("(product = 'vcenter') = (host_moid IS NULL)", name="ck_diagnostic_targets_host_moid"),
        UniqueConstraint("vcenter_id", "host_moid", name="uq_diagnostic_targets_host"),
        Index(
            "uq_diagnostic_targets_vcenter",
            "vcenter_id",
            unique=True,
            sqlite_where=text("product = 'vcenter'"),
            postgresql_where=text("product = 'vcenter'"),
        ),
    )

    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("vcenters.id", ondelete="CASCADE"))
    product: Mapped[str] = mapped_column(String(16))
    host_moid: Mapped[str | None] = mapped_column(String(256))
    host_name: Mapped[str] = mapped_column(String(512))
    ssh_connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("ssh_connections.id", ondelete="RESTRICT")
    )


class DiagnosticCommand(DiagnosticSetting, Base):
    """管理者が登録した診断コマンドの雛形。"""

    __tablename__ = "diagnostic_commands"
    __table_args__ = (
        CheckConstraint("product IN ('esxi', 'vcenter')", name="ck_diagnostic_commands_product"),
    )

    product: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(1000))
    template: Mapped[str] = mapped_column(String(1000))
    param_definitions: Mapped[list[dict[str, str]]] = mapped_column(JSON)


class LogHostLink(DiagnosticSetting, Base):
    """ログのホストの表記（``log_records.host``）を、インベントリのホストの moid に結ぶ対応（Issue #569）。

    接続先の ID ではなく表記に結ぶ。接続先は ID を変えずにホストを書き換えられるため。
    """

    __tablename__ = "log_host_links"
    __table_args__ = (UniqueConstraint("vcenter_id", "host_key", name="uq_log_host_links_host"),)

    vcenter_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("vcenters.id", ondelete="CASCADE"))
    host: Mapped[str] = mapped_column(String(512))
    # ``host`` を小文字にしただけの値。一意の判定と照合に使う。
    host_key: Mapped[str] = mapped_column(String(512))
    host_moid: Mapped[str] = mapped_column(String(256))
    # 次の 2 つは、確定したときのインベントリの値。``instance_uuid`` が無い（空文字を含む）なら NULL。
    host_name: Mapped[str] = mapped_column(String(1024))
    vcenter_instance_uuid: Mapped[str | None] = mapped_column(String(256))


class User(Base):
    """ログインユーザー（ローカル / ディレクトリ由来の両方）。"""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("realm_key", "subject", name="uq_users_realm_subject"),
        CheckConstraint("role IN ('admin', 'operator', 'viewer')", name="ck_users_role"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # ``local`` またはディレクトリ由来の ``dir:<uuid>``。NULL を使わないことで一意制約を効かせる。
    realm_key: Mapped[str] = mapped_column(String(64), default="local")
    # 認証元での不変 ID（ローカルは小文字化したユーザー名、AD は objectGUID など）。
    subject: Mapped[str] = mapped_column(String(512))
    username: Mapped[str] = mapped_column(String(256))
    display_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    directory_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(512), nullable=True)
    role: Mapped[str] = mapped_column(String(16), default="viewer")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    authorization_generation: Mapped[int] = mapped_column(Integer, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    sessions: Mapped[list["AuthSession"]] = relationship(
        back_populates="user",
        passive_deletes=True,
    )


class AuthSession(Base):
    """ブラウザのログインセッション。トークンそのものは保存せず SHA-256 だけを持つ。"""

    __tablename__ = "auth_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # 認証に使ったパスワードの世代（User.password_changed_at）。変更後は一致しなくなり無効になる。
    credential_marker: Mapped[str | None] = mapped_column(String(64), nullable=True)
    authorization_generation: Mapped[int] = mapped_column(Integer, server_default="0")

    user: Mapped["User"] = relationship(back_populates="sessions")


class DirectoryConfig(Base):
    """認証先の AD / LDAP ディレクトリ。管理画面（``/api/auth/directories``）から編集する。"""

    __tablename__ = "directory_configs"
    __table_args__ = (
        CheckConstraint("kind IN ('ad', 'ldap')", name="ck_directory_configs_kind"),
        CheckConstraint(
            "transport_security IN ('ldaps', 'starttls', 'none')",
            name="ck_directory_configs_transport",
        ),
        CheckConstraint(
            "group_mode IN ('ad_nested', 'member_of', 'group_search')",
            name="ck_directory_configs_group_mode",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    kind: Mapped[str] = mapped_column(String(8))
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 接続
    server_uris: Mapped[list[str]] = mapped_column(JSON, default=list)
    transport_security: Mapped[str] = mapped_column(String(8), default="ldaps")
    # LDAPS / StartTLS でサーバ証明書（とホスト名）を検証するか
    tls_verify: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ca_cert_pem: Mapped[str | None] = mapped_column(Text, nullable=True)
    bind_dn: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    bind_password: Mapped[str | None] = mapped_column(EncryptedString(2048), nullable=True)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    # ユーザー検索
    user_search_base: Mapped[str] = mapped_column(String(1024))
    # LDAP のみ。``{username}`` をエスケープしたユーザー名に置き換える（未指定なら ``(<username_attribute>={username})``）
    user_search_filter: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    username_attribute: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # LDAP のみ。ユーザーの ID（``users.subject``）に使う、変わらない属性（未設定なら entryUUID）。
    # DN は改名・移動で変わるので ID にしない。ユーザーがいる間は変えられない（全員の ID が変わるため）
    unique_id_attribute: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # AD のみ。ドメインを付けずに入力されたユーザー名を UPN として探すときの接尾辞（例: example.com）
    ad_upn_suffix: Mapped[str | None] = mapped_column(String(256), nullable=True)
    display_name_attribute: Mapped[str | None] = mapped_column(String(128), nullable=True)
    email_attribute: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # グループの所属
    group_mode: Mapped[str] = mapped_column(String(16), default="member_of")
    group_search_base: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    group_search_filter: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # group_search のとき、グループ側でメンバーを表す属性（member / uniqueMember / memberUid）
    group_member_attribute: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # その属性の値がユーザーの DN（``dn``）かユーザー名（``username``）か
    group_member_value: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    mappings: Mapped[list["DirectoryGroupRoleMapping"]] = relationship(
        back_populates="directory",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="DirectoryGroupRoleMapping.group_dn",
    )


class DirectoryGroupRoleMapping(Base):
    """ディレクトリのグループ DN とロールの対応。ログインのたびに評価し、最も強いロールを使う。"""

    __tablename__ = "directory_group_role_mappings"
    __table_args__ = (
        UniqueConstraint(
            "directory_id", "group_dn_normalized", name="uq_directory_group_role_mappings_group"
        ),
        CheckConstraint(
            "role IN ('admin', 'operator', 'viewer')", name="ck_directory_group_role_mappings_role"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    directory_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("directory_configs.id", ondelete="CASCADE"), index=True,
    )
    group_dn: Mapped[str] = mapped_column(String(1024))
    # 照合用（属性名・値の大文字小文字と空白の違いをならした DN）
    group_dn_normalized: Mapped[str] = mapped_column(String(1024))
    role: Mapped[str] = mapped_column(String(16))

    directory: Mapped["DirectoryConfig"] = relationship(back_populates="mappings")
