"""init_db の Alembic 一本化（2-1a / 2-1b）。"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from vcenter_event_assistant.db.alembic_runner import (
    LegacySchemaStampError,
    get_alembic_head,
    get_applied_alembic_revision,
)
from vcenter_event_assistant.db.session import init_db, reset_db
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

pytestmark = pytest.mark.real_db_init


async def _alert_states_column_names(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        result = await conn.execute(text("PRAGMA table_info(alert_states)"))
        return [row[1] for row in result.fetchall()]


@pytest.mark.asyncio
async def test_init_db_sets_alembic_head_on_fresh_db() -> None:
    """空 DB では ``upgrade head`` で全テーブルと ``alembic_version`` が作られる。"""
    await reset_db()
    await init_db()

    from vcenter_event_assistant.db.session import get_engine

    engine = get_engine()
    revision = await get_applied_alembic_revision(engine)
    assert revision == get_alembic_head()

    async with engine.connect() as conn:

        def sync_check(sync_conn) -> bool:
            insp = inspect(sync_conn)
            return insp.has_table("vcenters") and insp.has_table("incident_timeline_manual_snapshots")

        assert await conn.run_sync(sync_check)


@pytest.mark.asyncio
async def test_init_db_adds_alert_states_last_notified_at_on_legacy_schema(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``last_notified_at`` 列が無い旧 ``alert_states`` に対し ``init_db`` で列が追加される。"""
    db_path = tmp_path / "legacy.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    get_settings.cache_clear()
    bind_settings(get_settings())

    await reset_db()
    await init_db()

    from vcenter_event_assistant.db.session import get_engine

    engine = get_engine()
    cols = await _alert_states_column_names(engine)
    assert "last_notified_at" in cols
    assert await get_applied_alembic_revision(engine) == get_alembic_head()

    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE alert_states_legacy AS "
                "SELECT id, rule_id, state, context_key, fired_at, resolved_at FROM alert_states"
            )
        )
        await conn.execute(text("DROP TABLE alert_states"))
        await conn.execute(
            text(
                "CREATE TABLE alert_states ("
                "id INTEGER PRIMARY KEY, rule_id INTEGER NOT NULL, state VARCHAR(32) NOT NULL, "
                "context_key VARCHAR(512) NOT NULL, fired_at DATETIME NOT NULL, "
                "resolved_at DATETIME)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO alert_states "
                "(id, rule_id, state, context_key, fired_at, resolved_at) "
                "SELECT id, rule_id, state, context_key, fired_at, resolved_at FROM alert_states_legacy"
            )
        )
        await conn.execute(text("DROP TABLE alert_states_legacy"))
        await conn.execute(text("DELETE FROM alembic_version"))

    cols_before = await _alert_states_column_names(engine)
    assert "last_notified_at" not in cols_before

    await init_db()

    cols_after = await _alert_states_column_names(engine)
    assert "last_notified_at" in cols_after
    assert await get_applied_alembic_revision(engine) == get_alembic_head()

    await reset_db()


@pytest.mark.asyncio
async def test_init_db_aborts_on_ambiguous_legacy_schema(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """列 fingerprint が曖昧な旧 DB では起動 abort する。"""
    db_path = tmp_path / "ambiguous.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    get_settings.cache_clear()
    bind_settings(get_settings())

    await reset_db()
    await init_db()

    from vcenter_event_assistant.db.session import get_engine

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM alembic_version"))
        await conn.execute(text("ALTER TABLE events RENAME TO events_legacy"))
        await conn.execute(
            text(
                "CREATE TABLE events ("
                "id INTEGER PRIMARY KEY, vcenter_id BLOB NOT NULL, occurred_at DATETIME NOT NULL, "
                "event_type VARCHAR(512) NOT NULL, message TEXT NOT NULL, severity VARCHAR(64), "
                "user_name VARCHAR(512), entity_name VARCHAR(1024), entity_type VARCHAR(256), "
                "vmware_key INTEGER NOT NULL, chain_id INTEGER, notable_score INTEGER NOT NULL, "
                "notable_tags JSON)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO events ("
                "id, vcenter_id, occurred_at, event_type, message, severity, user_name, "
                "entity_name, entity_type, vmware_key, chain_id, notable_score, notable_tags"
                ") SELECT "
                "id, vcenter_id, occurred_at, event_type, message, severity, user_name, "
                "entity_name, entity_type, vmware_key, chain_id, notable_score, notable_tags "
                "FROM events_legacy"
            )
        )
        await conn.execute(text("DROP TABLE events_legacy"))
        await conn.execute(
            text(
                "CREATE TABLE alert_states_legacy AS "
                "SELECT id, rule_id, state, context_key, fired_at, resolved_at FROM alert_states"
            )
        )
        await conn.execute(text("DROP TABLE alert_states"))
        await conn.execute(
            text(
                "CREATE TABLE alert_states ("
                "id INTEGER PRIMARY KEY, rule_id INTEGER NOT NULL, state VARCHAR(32) NOT NULL, "
                "context_key VARCHAR(512) NOT NULL, fired_at DATETIME NOT NULL, "
                "resolved_at DATETIME)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO alert_states "
                "(id, rule_id, state, context_key, fired_at, resolved_at) "
                "SELECT id, rule_id, state, context_key, fired_at, resolved_at FROM alert_states_legacy"
            )
        )
        await conn.execute(text("DROP TABLE alert_states_legacy"))

    await reset_db()
    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    bind_settings(get_settings())

    with pytest.raises(LegacySchemaStampError):
        await init_db()


@pytest.mark.asyncio
async def test_alert_history_occurred_at_is_backfilled_from_notified_at(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``occurred_at`` 追加前の行は ``notified_at`` で埋まり、列は NOT NULL でインデックスが付く。

    alert_notification_outbox は alert_history を ON DELETE CASCADE で参照するので、SQLite で表を
    作り直すと配信待ちの通知が消える。upgrade・downgrade のどちらでも残ることを確かめる。
    """
    from alembic import command

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.session import get_engine

    db_path = tmp_path / "occurred.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    get_settings.cache_clear()
    bind_settings(get_settings())
    await reset_db()
    await init_db()
    engine = get_engine()
    cfg = alembic_config()

    async with engine.begin() as conn:
        await conn.run_sync(
            lambda c: _run_with_connection(c, cfg, lambda cc: command.downgrade(cc, "c0d1e2f3a4b5"))
        )
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO alert_rules (id, name, rule_type, is_enabled, alert_level, config, created_at) "
                "VALUES (1, 'r', 'event_score', 1, 'warning', '{}', '2026-03-22 00:00:00')"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO alert_history (id, rule_id, alert_level, state, context_key, notified_at, "
                "channel, delivery_status) VALUES "
                "(1, 1, 'warning', 'firing', 'X', '2026-03-22 01:02:03.000000', 'none', 'skipped')"
            )
        )
        # 配信待ちの通知。alert_history を作り直すと ON DELETE CASCADE で消えるおそれがある
        await conn.execute(
            text(
                "INSERT INTO alert_notification_outbox (history_id, subject, body, from_address, "
                "to_address, message_id, notification, created_at, expires_at, next_attempt_at) VALUES "
                "(1, 's', 'b', 'f@example.com', 't@example.com', '<m@x>', '{}', "
                "'2026-03-22 01:02:03', '2026-03-23 01:02:03', '2026-03-22 01:02:03')"
            )
        )
    await init_db()

    async with engine.connect() as conn:
        occurred = (await conn.execute(text("SELECT occurred_at FROM alert_history WHERE id = 1"))).scalar_one()

        def sync_inspect(sync_conn):
            insp = inspect(sync_conn)
            cols = {c["name"]: c for c in insp.get_columns("alert_history")}
            idx = {i["name"]: i["column_names"] for i in insp.get_indexes("alert_history")}
            return cols, idx

        cols, idx = await conn.run_sync(sync_inspect)
    assert str(occurred).startswith("2026-03-22 01:02:03")
    # 最新の版では、送信待ちは配送の表の下にある（Issue #576 の PR E1a）。
    async with engine.connect() as conn:
        pending = (await conn.execute(text("SELECT count(*) FROM alert_delivery_outbox"))).scalar_one()
    assert pending == 1
    assert cols["occurred_at"]["nullable"] is False
    assert idx["ix_alert_history_occurred_at"] == ["occurred_at"]
    assert idx["ix_alert_history_notified_at"] == ["notified_at"]
    assert await get_applied_alembic_revision(engine) == get_alembic_head()

    # downgrade でも表を作り直さない（配信待ちの通知が残り、列だけが消える）
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda c: _run_with_connection(c, cfg, lambda cc: command.downgrade(cc, "c0d1e2f3a4b5"))
        )
    async with engine.connect() as conn:
        pending = (await conn.execute(text("SELECT count(*) FROM alert_notification_outbox"))).scalar_one()
        cols_after = await conn.run_sync(
            lambda c: {col["name"] for col in inspect(c).get_columns("alert_history")}
        )
    assert pending == 1
    assert "occurred_at" not in cols_after
    await reset_db()


@pytest.mark.asyncio
async def test_snapshot_result_columns_are_added_without_rebuilding_the_table(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``view_request_payload`` / ``result_payload`` は NULL 可の列として足され、既存の行はそのまま残る。"""
    from alembic import command

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.session import get_engine

    db_path = tmp_path / "snapshot_result.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    get_settings.cache_clear()
    bind_settings(get_settings())
    await reset_db()
    await init_db()
    engine = get_engine()
    cfg = alembic_config()

    async with engine.begin() as conn:
        await conn.run_sync(
            lambda c: _run_with_connection(c, cfg, lambda cc: command.downgrade(cc, "f3a4b5c6d7e8"))
        )
    async with engine.connect() as conn:
        cols_before = await conn.run_sync(
            lambda c: {col["name"] for col in inspect(c).get_columns("incident_timeline_manual_snapshots")}
        )
    assert "result_payload" not in cols_before
    assert "view_request_payload" not in cols_before

    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO incident_timeline_manual_snapshots "
                "(id, from_time, to_time, timestamp_utc, operator_note, build_request_payload, "
                "snapshot_kind, created_at) VALUES "
                "('00000000000000000000000000000001', '2026-03-22 00:00:00', '2026-03-22 01:00:00', "
                "'2026-03-22 02:00:00', 'old', '{}', 'manual', '2026-03-22 02:00:00')"
            )
        )
    await init_db()

    async with engine.connect() as conn:
        cols = await conn.run_sync(
            lambda c: {col["name"]: col for col in inspect(c).get_columns("incident_timeline_manual_snapshots")}
        )
        row = (
            await conn.execute(
                text("SELECT operator_note, result_payload, view_request_payload FROM incident_timeline_manual_snapshots")
            )
        ).one()
    assert cols["result_payload"]["nullable"] is True
    assert cols["view_request_payload"]["nullable"] is True
    assert tuple(row) == ("old", None, None)
    assert await get_applied_alembic_revision(engine) == get_alembic_head()
    await reset_db()


@pytest.mark.asyncio
async def test_event_pattern_index_migration_with_existing_index(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """複合索引を持つ DB にも移行を適用でき、戻すときは複合索引だけを消す。"""
    from alembic import command

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.session import get_engine

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'event_pattern.db'}")
    get_settings.cache_clear()
    bind_settings(get_settings())
    await reset_db()
    await init_db()
    cfg = alembic_config()
    index = "ix_events_event_type_occurred_at"
    async with get_engine().begin() as conn:
        await conn.run_sync(
            lambda c: _run_with_connection(c, cfg, lambda cc: command.downgrade(cc, "e8f9a0b1c2d3"))
        )
        indexes = await conn.run_sync(lambda c: {i["name"] for i in inspect(c).get_indexes("events")})
        assert index not in indexes
        assert "ix_events_event_type" in indexes
        await conn.execute(text(f"CREATE INDEX {index} ON events (event_type, occurred_at)"))
    await init_db()
    assert await get_applied_alembic_revision(get_engine()) == get_alembic_head()
    await reset_db()


def test_related_entity_index_predicate_matches_the_model() -> None:
    """部分索引の移行の条件が、モデルと問い合わせの条件と同じ文字列である（違うと SQLite は索引を選ばない）。"""
    import importlib.util
    from pathlib import Path

    from vcenter_event_assistant.db.models import RELATED_ENTITY_ROLE_PREDICATE

    path = Path(__file__).resolve().parents[1] / "alembic/versions/c572e1a7d0b4_add_event_entities_related_moid_index.py"
    spec = importlib.util.spec_from_file_location("related_moid_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module._PREDICATE == RELATED_ENTITY_ROLE_PREDICATE == "role NOT IN ('computeResource', 'datacenter')"


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_event_entities_migration_round_trip(tmp_path, backend) -> None:
    """対象を保存する移行は既存イベントを残し、元に戻して再適用できる。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'event_entities.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    vcenter_id = uuid4()

    def check_old_schema(sync_conn) -> None:
        inspector = inspect(sync_conn)
        assert not inspector.has_table("event_entities")
        assert "entity_moid" not in {c["name"] for c in inspector.get_columns("events")}
        assert "ix_events_vcenter_id_entity_moid" not in {
            i["name"] for i in inspector.get_indexes("events")
        }
        assert "ix_events_event_type_occurred_at" not in {
            i["name"] for i in inspector.get_indexes("events")
        }

    def check_new_schema(sync_conn) -> None:
        inspector = inspect(sync_conn)
        columns = {c["name"]: c for c in inspector.get_columns("events")}
        assert columns["entity_moid"]["nullable"] is True
        assert columns["entity_moid"]["type"].length == 256
        indexes = {i["name"]: i["column_names"] for i in inspector.get_indexes("events")}
        assert indexes["ix_events_vcenter_id_entity_moid"] == ["vcenter_id", "entity_moid"]
        assert indexes["ix_events_event_type_occurred_at"] == ["event_type", "occurred_at"]
        indexes = {
            i["name"]: i["column_names"] for i in inspector.get_indexes("event_entities")
            if not i.get("duplicates_constraint")
        }
        assert indexes == {
            "ix_event_entities_vcenter_id_entity_moid": ["vcenter_id", "entity_moid"],
            # 移行 c572e1a7d0b4（Issue #572）の、所属の役割を除いた部分索引
            "ix_event_entities_related_moid": ["vcenter_id", "entity_moid", "event_id"],
        }
        keys = inspector.get_foreign_keys("event_entities")
        assert len(keys) == 1 and keys[0]["referred_table"] == "events"
        assert keys[0]["options"]["ondelete"] == "CASCADE"
        constraints = inspector.get_unique_constraints("event_entities")
        assert {c["name"]: c["column_names"] for c in constraints} == {
            "uq_event_entities_event_id_role_position": ["event_id", "role", "position"]
        }

    def upgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.upgrade(cc, "head"))

    def downgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.downgrade(cc, "d7e8f9a0b1c2"))
        check_old_schema(sync_conn)

    try:
        async with engine.connect() as conn:
            async with conn.begin() as transaction:
                if backend == "postgres":
                    # CI 内の他のテストと DB を共有するため、この試験用のスキーマを使う。
                    schema = f"event_entities_{vcenter_id.hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema}"))

                await conn.run_sync(upgrade)
                await conn.run_sync(downgrade)
                await conn.execute(
                    text("""INSERT INTO vcenters
                        (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                        VALUES (:id, 'legacy', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)""")
                    .bindparams(bindparam("id", type_=Uuid())),
                    {"id": vcenter_id},
                )
                await conn.execute(
                    text("""INSERT INTO events
                        (vcenter_id, collector_id, occurred_at, event_type, message, vmware_key, notable_score)
                        VALUES (:id, 'builtin.vcenter.events', CURRENT_TIMESTAMP, 'legacy', 'old', 11, 0)""")
                    .bindparams(bindparam("id", type_=Uuid())),
                    {"id": vcenter_id},
                )

                for _ in range(2):
                    await conn.run_sync(upgrade)
                    await conn.run_sync(check_new_schema)
                    rows = await conn.execute(text("SELECT message, entity_moid FROM events"))
                    assert rows.all() == [("old", None)]
                    assert await conn.scalar(text("SELECT count(*) FROM event_entities")) == 0
                    assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                    await conn.run_sync(downgrade)

                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_event_arguments_migration_round_trip(tmp_path, backend) -> None:
    """引数と fault の列は、既存の行と対象の子表を残したまま足し、戻して再適用できる（Issue #570）。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'event_arguments.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    vcenter_id = uuid4()
    added = {"arguments", "arguments_truncated", "fault_type"}

    def columns(sync_conn) -> dict:
        return {c["name"]: c for c in inspect(sync_conn).get_columns("events")}

    def upgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.upgrade(cc, "head"))

    def downgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.downgrade(cc, "5b6c7d8e9f0a"))
        assert not added & set(columns(sync_conn))

    try:
        async with engine.connect() as conn:
            if backend == "sqlite":
                # 起動時の移行と同じく外部キーを有効にし、表を作り直していないこと（子表が残ること）を確かめる。
                await conn.execute(text("PRAGMA foreign_keys=ON"))
                await conn.commit()
            async with conn.begin() as transaction:
                if backend == "postgres":
                    schema = f"event_arguments_{vcenter_id.hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema}"))

                await conn.run_sync(upgrade)
                await conn.run_sync(downgrade)
                await conn.execute(
                    text("""INSERT INTO vcenters
                        (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                        VALUES (:id, 'legacy', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)""")
                    .bindparams(bindparam("id", type_=Uuid())),
                    {"id": vcenter_id},
                )
                await conn.execute(
                    text("""INSERT INTO events
                        (vcenter_id, collector_id, occurred_at, event_type, message, vmware_key, notable_score)
                        VALUES (:id, 'builtin.vcenter.events', CURRENT_TIMESTAMP, 'legacy', 'old', 11, 0)""")
                    .bindparams(bindparam("id", type_=Uuid())),
                    {"id": vcenter_id},
                )
                await conn.execute(text(
                    "INSERT INTO event_entities (event_id, vcenter_id, role, position, is_primary) "
                    "SELECT id, vcenter_id, 'host', 0, true FROM events"
                ))

                for _ in range(2):
                    await conn.run_sync(upgrade)
                    found = await conn.run_sync(columns)
                    assert all(found[name]["nullable"] for name in added)
                    assert found["fault_type"]["type"].length == 256
                    rows = await conn.execute(
                        text("SELECT message, arguments, arguments_truncated, fault_type FROM events")
                    )
                    assert rows.all() == [("old", None, None, None)]
                    assert await conn.scalar(text("SELECT count(*) FROM event_entities")) == 1
                    assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                    await conn.run_sync(downgrade)
                    assert await conn.scalar(text("SELECT count(*) FROM event_entities")) == 1

                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_vcenter_alarm_intervals_migration_round_trip(tmp_path, backend) -> None:
    """アラームの区間の表は、戻して再適用でき、開いている区間の部分一意索引を持つ。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'alarm_intervals.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)

    def upgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.upgrade(cc, "head"))

    def downgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.downgrade(cc, "06b7c8d9e0f1"))
        assert not inspect(sync_conn).has_table("vcenter_alarm_intervals")
        assert inspect(sync_conn).has_table("vcenter_alarm_snapshots")

    def check(sync_conn) -> None:
        inspector = inspect(sync_conn)
        columns = {c["name"]: c for c in inspector.get_columns("vcenter_alarm_intervals")}
        assert set(columns) == {
            "id", "vcenter_id", "instance_uuid", "alarm_key", "alarm_moid", "alarm_name",
            "entity_moid", "entity_type", "entity_name", "triggered_at", "last_triggered_at",
            "first_seen_at", "last_seen_at", "ended_at", "end_reason", "gap_count",
            "max_severity", "last_severity", "acknowledged",
        }
        assert columns["ended_at"]["nullable"] is True
        assert columns["triggered_at"]["nullable"] is False
        indexes = {i["name"]: i for i in inspector.get_indexes("vcenter_alarm_intervals")}
        assert indexes["uq_vcenter_alarm_intervals_open"]["unique"]
        assert indexes["uq_vcenter_alarm_intervals_open"]["column_names"] == [
            "vcenter_id", "instance_uuid", "alarm_key",
        ]
        assert indexes["ix_vcenter_alarm_intervals_reopen"]["column_names"] == [
            "vcenter_id", "instance_uuid", "alarm_key", "ended_at",
        ]
        assert indexes["ix_vcenter_alarm_intervals_last_seen_at"]["column_names"] == ["last_seen_at"]
        assert set(indexes) == {
            "uq_vcenter_alarm_intervals_open",
            "ix_vcenter_alarm_intervals_reopen",
            "ix_vcenter_alarm_intervals_triggered",
            "ix_vcenter_alarm_intervals_last_seen",
            "ix_vcenter_alarm_intervals_last_seen_at",
            "ix_vcenter_alarm_intervals_ended",
            "ix_vcenter_alarm_intervals_entity",
        }
        keys = inspector.get_foreign_keys("vcenter_alarm_intervals")
        assert len(keys) == 1 and keys[0]["referred_table"] == "vcenters"
        assert keys[0]["options"]["ondelete"] == "CASCADE"

    vcenter_id = uuid4()

    async def check_open_unique(conn) -> None:
        """部分一意索引は、開いた行だけを同じ鍵で 1 件に制限する。"""
        from datetime import datetime, timezone

        from sqlalchemy import DateTime, Uuid, bindparam
        from sqlalchemy.exc import IntegrityError

        await conn.execute(
            text("""INSERT INTO vcenters
                (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                VALUES (:id, 'iv', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)""")
            .bindparams(bindparam("id", type_=Uuid())),
            {"id": vcenter_id},
        )

        async def insert(ended: bool) -> None:
            await conn.execute(
                text("""INSERT INTO vcenter_alarm_intervals
                    (id, vcenter_id, instance_uuid, alarm_key, alarm_moid, alarm_name, entity_moid,
                     entity_type, entity_name, triggered_at, last_triggered_at, first_seen_at,
                     last_seen_at, ended_at, gap_count, max_severity, last_severity)
                    VALUES (:id, :vc, 'i', 'k', 'a', '', 'm', 'VirtualMachine', '',
                     CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP,
                     :ended, 0, 'red', 'red')""").bindparams(
                    bindparam("id", type_=Uuid()),
                    bindparam("vc", type_=Uuid()),
                    bindparam("ended", type_=DateTime(timezone=True)),
                ),
                {"id": uuid4(), "vc": vcenter_id, "ended": datetime(2026, 1, 1, tzinfo=timezone.utc) if ended else None},
            )

        await insert(ended=True)
        await insert(ended=False)
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await insert(ended=False)
        assert await conn.scalar(text("SELECT count(*) FROM vcenter_alarm_intervals")) == 2
        await insert(ended=True)
        await conn.execute(text("DELETE FROM vcenter_alarm_intervals"))
        await conn.execute(text("DELETE FROM vcenters"))

    try:
        async with engine.connect() as conn:
            async with conn.begin() as transaction:
                if backend == "postgres":
                    schema = f"alarm_intervals_{uuid4().hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
                for _ in range(2):
                    await conn.run_sync(upgrade)
                    await conn.run_sync(check)
                    await check_open_unique(conn)
                    assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                    await conn.run_sync(downgrade)
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_disk_usage_metric_key_is_renamed_in_samples_rules_and_snapshots(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``host.disk.usage_pct`` は ``host.disk.usage_kbps`` に付け替わり、downgrade で元に戻る（Issue #316）。"""
    import json
    import uuid
    from datetime import datetime, timezone

    from alembic import command
    from sqlalchemy import select

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import (
        AlertRule,
        IncidentTimelineManualSnapshot,
        MetricSample,
        VCenter,
    )
    from vcenter_event_assistant.db.session import get_engine, session_scope

    old_key = "host.disk.usage_pct"
    new_key = "host.disk.usage_kbps"
    previous_revision = "a4b5c6d7e8f9"

    db_path = tmp_path / "rename_disk_usage.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    get_settings.cache_clear()
    bind_settings(get_settings())
    await reset_db()
    await init_db()
    engine = get_engine()
    cfg = alembic_config()

    async def downgrade() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda c: _run_with_connection(c, cfg, lambda cc: command.downgrade(cc, previous_revision))
            )

    async def read_state() -> tuple[list[tuple[str, str, float]], dict[str, dict], dict[str, dict | None]]:
        async with session_scope() as session:
            samples = [
                (row.entity_moid, row.metric_key, row.value)
                for row in (
                    await session.execute(select(MetricSample).order_by(MetricSample.entity_moid, MetricSample.metric_key))
                ).scalars()
            ]
            rules = dict((await session.execute(select(AlertRule.name, AlertRule.config))).all())
            snapshots = {
                row.operator_note: row.graph_context
                for row in (await session.execute(select(IncidentTimelineManualSnapshot))).scalars()
            }
        return samples, rules, snapshots

    await downgrade()

    t0 = datetime(2026, 3, 22, 0, 0, tzinfo=timezone.utc)
    vc_id = uuid.uuid4()

    def sample(moid: str, key: str, value: float) -> MetricSample:
        return MetricSample(
            vcenter_id=vc_id,
            sampled_at=t0,
            entity_type="HostSystem",
            entity_moid=moid,
            entity_name=moid,
            metric_key=key,
            value=value,
        )

    def snapshot(note: str, graph_context: dict | None) -> IncidentTimelineManualSnapshot:
        row = IncidentTimelineManualSnapshot(
            from_time=t0, to_time=t0, timestamp_utc=t0, operator_note=note, build_request_payload={}
        )
        if graph_context is not None:
            row.graph_context = graph_context
        return row

    async with session_scope() as session:
        session.add(VCenter(id=vc_id, name="vc", host="vc.example.local", username="u", password="p"))
        await session.flush()
        session.add_all(
            [
                sample("host-1", old_key, 1200.0),
                # 新しい名前の行がすでにある点（新しいコードが先に書いた場合）。古い行は一意制約でぶつかる。
                sample("host-2", old_key, 10.0),
                sample("host-2", new_key, 20.0),
                sample("host-3", "host.disk.read_kbps", 5.0),
                snapshot("disk", {"metric_key": old_key, "chart_event_type": "vim.event.X"}),
                snapshot("cpu", {"metric_key": "host.cpu.usage_pct"}),
                snapshot("none", None),
            ]
        )
        await session.execute(
            text(
                "INSERT INTO alert_rules (name, rule_type, is_enabled, alert_level, config, created_at) "
                "VALUES (:name, :rule_type, 1, 'warning', :config, CURRENT_TIMESTAMP)"
            ),
            [
                {"name": "disk", "rule_type": "metric_threshold", "config": json.dumps({"metric_key": old_key, "threshold": 5000})},
                {"name": "cpu", "rule_type": "metric_threshold", "config": json.dumps({"metric_key": "host.cpu.usage_pct", "threshold": 90})},
                {"name": "score", "rule_type": "event_score", "config": json.dumps({"threshold": 60})},
            ],
        )

    await init_db()
    assert await get_applied_alembic_revision(engine) == get_alembic_head()

    samples, rules, snapshots = await read_state()
    assert samples == [
        ("host-1", new_key, 1200.0),
        ("host-2", new_key, 20.0),
        ("host-3", "host.disk.read_kbps", 5.0),
    ]
    assert rules == {
        "disk": {"metric_key": new_key, "threshold": 5000},
        "cpu": {"metric_key": "host.cpu.usage_pct", "threshold": 90},
        "score": {"threshold": 60},
    }
    assert snapshots == {
        "disk": {"metric_key": new_key, "chart_event_type": "vim.event.X"},
        "cpu": {"metric_key": "host.cpu.usage_pct"},
        "none": None,
    }

    await downgrade()
    samples, rules, snapshots = await read_state()
    assert [key for _moid, key, _value in samples] == [old_key, old_key, "host.disk.read_kbps"]
    assert rules["disk"] == {"metric_key": old_key, "threshold": 5000}
    assert snapshots["disk"] == {"metric_key": old_key, "chart_event_type": "vim.event.X"}

    await init_db()
    await reset_db()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_inventory_migration_round_trip(tmp_path, backend) -> None:
    """既存の vCenter を残したまま移行でき、同じ関係を開き直せる。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import (
        _run_with_connection,
        alembic_config,
    )

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'inventory.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    vc = uuid4()
    tables = {
        "inventory_objects",
        "inventory_relations",
        "inventory_sync_runs",
        "inventory_sync_states",
    }

    def schema_tables(conn):
        return set(inspect(conn).get_table_names())

    def check_keys(conn):
        for table in tables:
            keys = inspect(conn).get_foreign_keys(table)
            assert len(keys) == 1 and keys[0]["referred_table"] == "vcenters"
            assert keys[0]["options"]["ondelete"] == "CASCADE"

    def upgrade(conn, revision):
        _run_with_connection(conn, cfg, lambda cc: command.upgrade(cc, revision))

    relation = text("""INSERT INTO inventory_relations
        (vcenter_id, kind, child_moid, parent_moid, valid_from, valid_to)
        VALUES (:id, 'vm_host', 'vm-1', 'host-1', CURRENT_TIMESTAMP, NULL)""").bindparams(
        bindparam("id", type_=Uuid())
    )

    try:
        async with engine.connect() as conn, conn.begin() as transaction:
            if backend == "postgres":
                schema = f"inventory_{vc.hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(upgrade, "f9a0b1c2d3e4")
            assert not tables & await conn.run_sync(schema_tables)
            await conn.execute(
                text("""INSERT INTO vcenters
                    (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                    VALUES (:id, 'legacy', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)""").bindparams(
                    bindparam("id", type_=Uuid())
                ),
                {"id": vc},
            )
            for _ in range(2):
                await conn.run_sync(upgrade, "head")
                assert tables <= await conn.run_sync(schema_tables)
                await conn.run_sync(check_keys)
                await conn.execute(relation, {"id": vc})
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(relation, {"id": vc})
                await conn.execute(
                    text("UPDATE inventory_relations SET valid_to = valid_from")
                )
                await conn.execute(relation, {"id": vc})
                assert (
                    await conn.scalar(text("SELECT count(*) FROM inventory_relations"))
                    == 2
                )
                await conn.run_sync(
                    lambda c: _run_with_connection(
                        c, cfg, lambda cc: command.downgrade(cc, "f9a0b1c2d3e4")
                    )
                )
                assert not tables & await conn.run_sync(schema_tables)
                assert await conn.scalar(text("SELECT name FROM vcenters")) == "legacy"
            await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_log_pattern_migration_round_trip(tmp_path, backend) -> None:
    """既存のログと出どころから版 1 を開始し、旧版へ戻してから再移行できる。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.services.log_patterns.masking import MASK_VERSION

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'patterns.db'}"
    engine = create_async_engine(url)
    cfg = alembic_config(settings=get_settings().model_copy(update={"database_url": url}))
    vc = uuid4()
    previous = "a0b1c2d3e4f5"

    def migrate(conn, operation, revision):
        _run_with_connection(conn, cfg, lambda cc: operation(cc, revision))

    try:
        async with engine.connect() as conn, conn.begin() as transaction:
            if backend == "postgres":
                schema = f"log_pattern_migration_{vc.hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, previous)
            await conn.execute(
                text("""INSERT INTO vcenters
                    (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                    VALUES (:id, 'legacy', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)"""
                     ).bindparams(bindparam("id", type_=Uuid())), {"id": vc},
            )
            await conn.execute(
                text("""INSERT INTO log_records
                    (vcenter_id, collector_id, source_id, host, log_kind, file_generation, byte_offset,
                     collected_at, effective_at, message)
                    VALUES (:id, 'old', :source, 'host', :kind, 'gen', :offset,
                            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'legacy')"""
                     ).bindparams(bindparam("id", type_=Uuid())),
                [{"id": vc, "source": source, "kind": kind, "offset": i}
                 for i, (source, kind) in enumerate([("esx1", " Hostd "), ("esx1", "hostd"), ("esx2", " ÄHOSTD\t ")])],
            )
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                if backend == "sqlite":
                    index_names = set((await conn.execute(text(
                        "SELECT name FROM pragma_index_list('log_records')"
                    ))).scalars())
                    assert {
                        "ix_log_records_severity_norm_effective",
                        "ix_log_records_vcenter_severity_norm_effective",
                    } <= index_names
                    index_columns = [(await conn.execute(text(
                        "SELECT name FROM pragma_index_info('ix_log_vcenter_pattern_effective') ORDER BY seqno"
                    ))).scalars().all()]
                else:
                    indexes = await conn.run_sync(lambda c: inspect(c).get_indexes("log_records"))
                    index_columns = [index["column_names"] for index in indexes]
                assert ["vcenter_id", "pattern_key", "effective_at"] in index_columns
                unique = await conn.run_sync(lambda c: inspect(c).get_unique_constraints("log_records"))
                assert next(item["column_names"] for item in unique if item["name"] == "uq_log_source_position") == [
                    "vcenter_id", "collector_id", "source_id", "log_kind", "file_generation", "byte_offset",
                ]
                fks = await conn.run_sync(lambda c: inspect(c).get_foreign_keys("log_records"))
                assert any(
                    fk["constrained_columns"] == ["vcenter_id"]
                    and fk["referred_table"] == "vcenters"
                    and fk["referred_columns"] == ["id"]
                    and fk["options"].get("ondelete") == "CASCADE"
                    for fk in fks
                )
                baselines = (await conn.execute(text(
                    "SELECT source_id, log_kind, pattern_version, started_at FROM log_pattern_baselines ORDER BY source_id"
                ))).all()
                assert [row[:3] for row in baselines] == [("esx1", "hostd", MASK_VERSION), ("esx2", "Ähostd\t", MASK_VERSION)]
                assert baselines[0].started_at == baselines[1].started_at is not None
                state = (await conn.execute(text(
                    "SELECT pattern_version, upper_id, last_id, pending_upper_id, pending_recorded_at, completed_at FROM log_pattern_backfill_state"
                ))).one()
                assert tuple(state) == (MASK_VERSION, None, 0, None, None, None)
                assert await conn.scalar(text("SELECT count(*) FROM log_patterns")) == 0
                assert await conn.scalar(text(
                    "SELECT count(*) FROM log_records WHERE pattern_key IS NULL AND pattern_version IS NULL"
                )) == 3
                if backend == "sqlite":
                    assert "AUTOINCREMENT" not in await conn.scalar(text(
                        "SELECT sql FROM sqlite_master WHERE name = 'log_records'"
                    ))
                await conn.execute(text("UPDATE log_pattern_backfill_state SET pending_upper_id = 3"))
                await conn.run_sync(migrate, command.stamp, previous)
                await conn.run_sync(migrate, command.upgrade, "head")
                assert await conn.scalar(text("SELECT pending_upper_id FROM log_pattern_backfill_state")) == 3
                assert (await conn.execute(text(
                    "SELECT started_at FROM log_pattern_baselines ORDER BY source_id"
                ))).scalars().all() == [row.started_at for row in baselines]
                await conn.run_sync(migrate, command.downgrade, previous)
                assert await conn.scalar(text("SELECT count(*) FROM log_records")) == 3
                assert not any(name.startswith("log_pattern") for name in
                               await conn.run_sync(lambda c: inspect(c).get_table_names()))
            await transaction.rollback()
    finally:
        await engine.dispose()


async def test_log_pattern_sqlite_migration_preserves_orphans(tmp_path, monkeypatch):
    """外部キーが有効でも、過去の孤児ログを残して移行と埋め戻しができる。"""
    from datetime import datetime, timedelta, timezone

    from alembic import command
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from vcenter_event_assistant.db import session as db
    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.services.log_patterns import backfill

    url = f"sqlite+aiosqlite:///{tmp_path / 'orphans.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    engine = create_async_engine(url)
    cfg = alembic_config(settings=settings)

    def migrate(conn, operation, revision):
        _run_with_connection(conn, cfg, lambda cc: operation(cc, revision))

    try:
        async with engine.connect() as conn:
            await conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            await conn.run_sync(migrate, command.upgrade, "a0b1c2d3e4f5")
            await conn.execute(text("""
                INSERT INTO vcenters
                    (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                VALUES ('00000000000000000000000000000001', 'vc', 'vc.example',
                        'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)
            """))
            await conn.execute(text("""
                INSERT INTO log_records
                    (vcenter_id, collector_id, source_id, host, log_kind, file_generation, byte_offset,
                     collected_at, effective_at, message)
                VALUES (:vc, 'old', :source, 'host', 'hostd', 'gen', 0,
                        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'old log')
            """), [
                {"vc": "00000000000000000000000000000001", "source": "valid"},
                {"vc": "00000000000000000000000000000002", "source": "orphan"},
            ])
            await conn.commit()
            await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            assert await conn.scalar(text("PRAGMA foreign_keys")) == 1
            await conn.run_sync(migrate, command.upgrade, "head")
            assert await conn.scalar(text("SELECT count(*) FROM log_records")) == 2
            assert await conn.scalar(text("SELECT source_id FROM log_pattern_baselines")) == "valid"
            await conn.commit()

        monkeypatch.setattr(db, "_session_factory", async_sessionmaker(engine, expire_on_commit=False))
        now = datetime.now(timezone.utc)
        monkeypatch.setattr(backfill, "utcnow", lambda: now)
        await backfill.log_pattern_backfill(settings)
        now += timedelta(seconds=270)
        await backfill.log_pattern_backfill(settings)
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT last_id FROM log_pattern_backfill_state")) == 2
            assert await conn.scalar(text("SELECT completed_at FROM log_pattern_backfill_state")) is not None
            assert await conn.scalar(text("SELECT count(*) FROM log_patterns")) == 1
            assert await conn.scalar(text("SELECT source_id FROM log_records WHERE pattern_key IS NULL")) == "orphan"
            await conn.run_sync(migrate, command.downgrade, "a0b1c2d3e4f5")
            assert await conn.scalar(text("SELECT count(*) FROM log_records")) == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_incident_migration_round_trip(tmp_path, backend) -> None:
    """直前の版から 5 表を作り、ダウングレード後に再移行できる。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import Incident

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'incident.db'}"
    engine = create_async_engine(url)
    cfg = alembic_config(settings=get_settings().model_copy(update={"database_url": url}))
    previous = "b1c2d3e4f5a6"
    tables = {"incidents", "incident_entries", "incident_events", "incident_alerts", "incident_snapshots"}

    def migrate(conn, operation, revision):
        _run_with_connection(conn, cfg, lambda cc: operation(cc, revision))

    try:
        async with engine.connect() as conn, conn.begin() as transaction:
            if backend == "postgres":
                schema = f"incident_migration_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, previous)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")

                def schema_info(connection):
                    inspector = inspect(connection)
                    assert tables <= set(inspector.get_table_names())
                    assert len(inspector.get_check_constraints("incidents")) == 2
                    assert {tuple(i["column_names"]) for i in inspector.get_indexes("incidents")} == {
                        ("status", "updated_at"), ("resolved_at",),
                    }
                    unique_columns = {
                        "incident_events": ("incident_id", "vcenter_id", "collector_id", "vmware_key"),
                        "incident_alerts": ("incident_id", "alert_history_id", "occurred_at"),
                        "incident_snapshots": ("incident_id", "snapshot_id"),
                    }
                    for table in tables - {"incidents"}:
                        indexes = {tuple(i["column_names"]) for i in inspector.get_indexes(table)}
                        assert ("incident_id",) in indexes
                        if table == "incident_snapshots":
                            assert ("snapshot_id",) in indexes
                        if table in unique_columns:
                            assert unique_columns[table] in {
                                tuple(u["column_names"]) for u in inspector.get_unique_constraints(table)
                            }
                        fks = inspector.get_foreign_keys(table)
                        assert {fk["referred_table"] for fk in fks} == (
                            {"incidents", "incident_timeline_manual_snapshots"}
                            if table == "incident_snapshots" else {"incidents"}
                        )
                        assert all(fk["options"]["ondelete"] == "CASCADE" for fk in fks)

                await conn.run_sync(schema_info)
                if backend == "sqlite":
                    ddl = await conn.scalars(text("SELECT sql FROM sqlite_master WHERE name IN "
                                                  "('incident_entries','incident_events','incident_alerts','incident_snapshots')"))
                    assert all("AUTOINCREMENT" in sql for sql in ddl)
                now = datetime.now(timezone.utc)
                await conn.execute(Incident.__table__.insert().values(
                    title="再実行で残す", status="open", summary="", created_by="tester", updated_by="tester",
                    created_at=now, updated_at=now,
                ))
                await conn.run_sync(migrate, command.stamp, previous)
                await conn.run_sync(migrate, command.upgrade, "head")
                assert await conn.scalar(text("SELECT title FROM incidents")) == "再実行で残す"
                await conn.run_sync(migrate, command.downgrade, previous)
                assert not tables & await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
            await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_diagnostic_migration_preserves_ssh_rows_and_adds_constraints(tmp_path, backend):
    """外部キーの検証を有効にしたまま、既存の鍵と接続先を移行する。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import (
        DiagnosticTarget,
        Incident,
        IncidentDiagnosticRun,
        SSHConnection,
        SSHCredential,
        VCenter,
    )

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'diagnostic.db'}"
    engine = create_async_engine(url)
    cfg = alembic_config(settings=get_settings().model_copy(update={"database_url": url}))
    previous = "c2d3e4f5a6b7"
    revision = "d3e4f5a6b7c8"
    key_id, conn_id = uuid4(), uuid4()

    def migrate(conn, operation, target):
        _run_with_connection(conn, cfg, lambda cc: operation(cc, target))

    try:
        async with engine.connect() as conn:
            if backend == "sqlite":
                await conn.execute(text("PRAGMA foreign_keys=ON"))
                assert await conn.scalar(text("PRAGMA foreign_keys")) == 1
                await conn.commit()

            async with conn.begin() as transaction:
                if backend == "postgres":
                    schema = f"diagnostic_migration_{uuid4().hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema}"))

                await conn.run_sync(migrate, command.upgrade, previous)
                await conn.execute(
                    text("INSERT INTO ssh_credentials (id, name, private_key, public_key) "
                         "VALUES (:id, 'key', 'stored-private', 'stored-public')")
                    .bindparams(bindparam("id", type_=Uuid)),
                    {"id": key_id},
                )
                await conn.execute(
                    text("INSERT INTO ssh_connections (id, name, host, port, username, credential_id, approved_key, revision) "
                         "VALUES (:id, 'connection', 'esxi.example.net', 22, 'reader', :key, 'approved', 7)")
                    .bindparams(bindparam("id", type_=Uuid), bindparam("key", type_=Uuid)),
                    {"id": conn_id, "key": key_id},
                )
                await conn.run_sync(migrate, command.upgrade, revision)

                assert (await conn.execute(text("SELECT name, private_key, public_key, purpose FROM ssh_credentials"))).one() == (
                    "key", "stored-private", "stored-public", "logs",
                )
                assert (await conn.execute(text(
                    "SELECT c.name, c.approved_key, c.revision, c.purpose, k.name "
                    "FROM ssh_connections c JOIN ssh_credentials k ON k.id = c.credential_id"
                ))).one() == ("connection", "approved", 7, "logs", "key")
                for table in ("ssh_credentials", "ssh_connections"):
                    if backend == "postgres":
                        assert await conn.scalar(text(
                            "SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:table) AND conname = :name"
                        ), {"table": table, "name": f"ck_{table}_purpose"}) == f"ck_{table}_purpose"
                invalid_credentials = SSHCredential.__table__.insert().values(
                    name="invalid-key", purpose="bogus", private_key="test", public_key="test",
                )
                invalid_connection = SSHConnection.__table__.insert().values(
                    name="invalid-connection", purpose="bogus", host="esxi.example.net",
                    username="reader", credential_id=key_id,
                )
                for statement, constraint in [
                    (invalid_credentials, "ck_ssh_credentials_purpose"),
                    (invalid_connection, "ck_ssh_connections_purpose"),
                ]:
                    with pytest.raises(IntegrityError, match=constraint):
                        async with conn.begin_nested():
                            await conn.execute(statement)

                def check_tables(sync_conn):
                    inspector = inspect(sync_conn)
                    assert {"diagnostic_targets", "diagnostic_commands"} <= set(inspector.get_table_names())
                    assert {c["name"] for c in inspector.get_check_constraints("diagnostic_targets")} == {
                        "ck_diagnostic_targets_product", "ck_diagnostic_targets_host_moid",
                    }
                    assert any(
                        c["column_names"] == ["vcenter_id", "host_moid"]
                        for c in inspector.get_unique_constraints("diagnostic_targets")
                    )
                    index = next(i for i in inspector.get_indexes("diagnostic_targets")
                                 if i["name"] == "uq_diagnostic_targets_vcenter")
                    assert index["unique"] and index["column_names"] == ["vcenter_id"]
                    predicate = str(index["dialect_options"][f"{sync_conn.dialect.name}_where"])
                    assert "product" in predicate and "'vcenter'" in predicate

                await conn.run_sync(check_tables)
                diagnostic_key_id, diagnostic_conn_id = uuid4(), uuid4()
                await conn.execute(
                    text("INSERT INTO ssh_credentials (id, name, private_key, public_key, purpose) "
                         "VALUES (:id, 'diagnostic-key', 'new-private', 'new-public', 'diagnostics')")
                    .bindparams(bindparam("id", type_=Uuid)),
                    {"id": diagnostic_key_id},
                )
                await conn.execute(
                    text("INSERT INTO ssh_connections (id, name, host, port, username, credential_id, revision, purpose) "
                         "VALUES (:id, 'diagnostic-connection', 'esxi.example.net', 22, 'admin', :key, 1, 'diagnostics')")
                    .bindparams(bindparam("id", type_=Uuid), bindparam("key", type_=Uuid)),
                    {"id": diagnostic_conn_id, "key": diagnostic_key_id},
                )
                vcenter_id = uuid4()
                await conn.execute(VCenter.__table__.insert().values(
                    id=vcenter_id, name="vc", host="vc.example.net", username="tester", password="test",
                ))
                now = datetime.now(timezone.utc)
                target = DiagnosticTarget.__table__.insert().values(
                    vcenter_id=vcenter_id, ssh_connection_id=diagnostic_conn_id,
                    host_name="host", created_by="tester", updated_by="tester",
                    created_at=now, updated_at=now,
                )
                await conn.execute(target.values(product="esxi", host_moid="host-1"))
                await conn.execute(target.values(product="vcenter", host_moid=None))
                for product, moid in [
                    ("esxi", None), ("vcenter", "host-2"), ("bogus", "host-2"),
                    ("esxi", "host-1"), ("vcenter", None),
                ]:
                    with pytest.raises(IntegrityError):
                        async with conn.begin_nested():
                            await conn.execute(target.values(product=product, host_moid=moid))
                # 診断結果への移行と、インシデントを消したときの CASCADE を確かめる。
                incident_id = uuid4()
                await conn.execute(Incident.__table__.insert().values(
                    id=incident_id, title="diagnosis", status="open", summary="",
                    created_at=now, updated_at=now, created_by="tester", updated_by="tester",
                ))
                await conn.run_sync(migrate, command.upgrade, "e4f5a6b7c8d9")
                run_table = IncidentDiagnosticRun.__table__
                run = run_table.insert().values(
                    incident_id=incident_id, command_kind="builtin", command_ref="esxi.hostname",
                    command_title="ホスト名", command_line="esxcli system hostname get",
                    executed=True, params={}, product="esxi", host_name="host",
                    ssh_host="esxi.example.net", ssh_port=22, ssh_username="reader",
                    status="succeeded", exit_status=0, stdout="host", stderr="",
                    stdout_truncated=False, stderr_truncated=False, elapsed_ms=1,
                    started_at=now, finished_at=now, run_by="tester",
                )
                first = await conn.scalar(run.returning(run_table.c.id))
                assert await conn.scalar(text("SELECT stdout FROM incident_diagnostic_runs")) == "host"
                await conn.execute(run_table.delete())
                second = await conn.scalar(run.returning(run_table.c.id))
                assert second > first
                await conn.execute(Incident.__table__.delete().where(Incident.id == incident_id))
                assert await conn.scalar(text("SELECT count(*) FROM incident_diagnostic_runs")) == 0
                await conn.run_sync(migrate, command.downgrade, revision)
                assert not await conn.run_sync(lambda sync_conn: inspect(sync_conn).has_table(run_table.name))
                await conn.run_sync(migrate, command.downgrade, previous)
                assert (await conn.scalars(text("SELECT name FROM ssh_credentials"))).all() == ["key"]
                assert (await conn.scalars(text("SELECT revision FROM ssh_connections"))).all() == [7]
                await conn.run_sync(migrate, command.upgrade, revision)
                assert await conn.scalar(text("SELECT purpose FROM ssh_connections")) == "logs"
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_inventory_config_diff_migration_round_trip(tmp_path, backend) -> None:
    """差分の表を足し、構成の列だけを外して元の関係の状態に戻せる。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'inventory_config.db'}"
    cfg = alembic_config(settings=get_settings().model_copy(update={"database_url": url}))
    engine = create_async_engine(url)
    before = "e4f5a6b7c8d9"
    vc = uuid4()
    table_states = "inventory_config_states"
    table_diffs = "inventory_config_diffs"
    config_columns = {
        "config_instance_uuid", "config_first_success_at", "config_last_started_at",
        "config_last_success_at", "config_last_failure_at", "config_last_error",
        "config_last_warning", "config_last_warning_at", "config_object_count",
        "config_deferred_count",
    }

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, has_config):
        inspector = inspect(conn)
        sync_columns = {
            c["name"]: c for c in inspector.get_columns("inventory_sync_states")
        }
        if not has_config:
            assert not inspector.has_table(table_states)
            assert not inspector.has_table(table_diffs)
            assert not config_columns & sync_columns.keys()
            return

        # config_dvs_* は後の移行（b567d1b2c3d4）で足す。
        assert {
            name for name in sync_columns if name.startswith("config_") and not name.startswith("config_dvs_")
        } == config_columns
        assert all(sync_columns[name]["nullable"] for name in config_columns)
        shared = {"id", "vcenter_id", "moid", "category", "entity_type", "entity_name"}
        states = {c["name"]: c for c in inspector.get_columns(table_states)}
        diffs = {c["name"]: c for c in inspector.get_columns(table_diffs)}
        assert states.keys() == shared | {"format", "value", "value_hash", "change_version", "verified_at"}
        assert diffs.keys() == shared | {
            "element", "element_label", "attribute", "old_value", "new_value",
            "truncated", "changed_after", "observed_at",
        }
        assert {name for name, c in states.items() if c["nullable"]} == {"change_version"}
        assert {name for name, c in diffs.items() if c["nullable"]} == {
            "element", "element_label", "attribute", "old_value", "new_value",
        }
        for table in (table_states, table_diffs):
            key, = inspector.get_foreign_keys(table)
            assert key["referred_table"] == "vcenters"
            assert key["options"]["ondelete"] == "CASCADE"
        unique, = inspector.get_unique_constraints(table_states)
        assert unique["column_names"] == ["vcenter_id", "moid", "category"]
        assert {tuple(i["column_names"]) for i in inspector.get_indexes(table_diffs)} == {
            ("vcenter_id", "moid", "observed_at"), ("observed_at",),
        }

    def statement(sql):
        return text(sql).bindparams(bindparam("id", type_=Uuid()))

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"inventory_config_{vc.hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, has_config=False)
            await conn.execute(statement("""
                INSERT INTO vcenters
                    (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                VALUES (:id, 'existing', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)
            """), {"id": vc})
            await conn.execute(statement("""
                INSERT INTO inventory_sync_states (vcenter_id, instance_uuid) VALUES (:id, 'keep')
            """), {"id": vc})

            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, has_config=True)
                assert tuple((await conn.execute(text("""
                    SELECT instance_uuid, config_instance_uuid FROM inventory_sync_states
                """))).one()) == ("keep", None)
                await conn.execute(statement("""
                    INSERT INTO inventory_config_states
                        (vcenter_id, moid, category, entity_type, entity_name, format, value, value_hash, verified_at)
                    VALUES (:id, 'vm-1', 'vm_config', 'VirtualMachine', 'vm', 1, '{}', 'hash', CURRENT_TIMESTAMP)
                """), {"id": vc})
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(statement("""
                            INSERT INTO inventory_config_diffs
                                (vcenter_id, moid, category, entity_type, entity_name, truncated, changed_after, observed_at)
                            VALUES (:id, 'vm-1', 'vm_config', 'VirtualMachine', 'vm', false,
                                    CURRENT_TIMESTAMP, '2000-01-01 00:00:00')
                        """), {"id": vc})
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, has_config=False)
                assert await conn.scalar(text("SELECT instance_uuid FROM inventory_sync_states")) == "keep"
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_inventory_entity_state_migration_round_trip(tmp_path, backend) -> None:
    """状態の表を足し、状態の列だけを外して元の収集の状態に戻せる（Issue #564）。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam, event
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'entity_state.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            # SQLite は既定で外部キーを守らない。CASCADE を確かめるため、接続のたびに有効にする。
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    before = "c572e1a7d0b4"
    vc = uuid4()
    states = "inventory_entity_states"
    changes = "inventory_entity_state_changes"
    state_columns = {
        "state_instance_uuid", "state_first_success_at", "state_last_started_at",
        "state_last_success_at", "state_last_failure_at", "state_last_error",
        "state_last_warning", "state_last_warning_at", "state_object_count",
    }

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, has_state):
        inspector = inspect(conn)
        sync_columns = {c["name"]: c for c in inspector.get_columns("inventory_sync_states")}
        if not has_state:
            assert not inspector.has_table(states)
            assert not inspector.has_table(changes)
            assert not state_columns & sync_columns.keys()
            assert "config_instance_uuid" in sync_columns
            return

        # state_pnic_* は後の移行（a567c1b2c3d4）で足す。
        assert {
            name for name in sync_columns if name.startswith("state_") and not name.startswith("state_pnic_")
        } == state_columns
        assert all(sync_columns[name]["nullable"] for name in state_columns)
        shared = {"id", "vcenter_id", "moid", "entity_type", "entity_name", "key", "element"}
        state_cols = {c["name"]: c for c in inspector.get_columns(states)}
        change_cols = {c["name"]: c for c in inspector.get_columns(changes)}
        assert state_cols.keys() == shared | {
            "format", "value", "value_hash", "truncated", "verified_at",
        }
        assert change_cols.keys() == shared | {
            "kind", "old_value", "new_value", "truncated", "occurred_at",
            "changed_after", "observed_at",
        }
        assert {name for name, c in state_cols.items() if c["nullable"]} == set()
        assert {name for name, c in change_cols.items() if c["nullable"]} == {
            "old_value", "new_value", "occurred_at",
        }
        assert state_cols["element"]["type"].length == 512
        assert state_cols["key"]["type"].length == 64
        assert change_cols["kind"]["type"].length == 32
        for table in (states, changes):
            key, = inspector.get_foreign_keys(table)
            assert key["referred_table"] == "vcenters"
            assert key["options"]["ondelete"] == "CASCADE"
        unique, = inspector.get_unique_constraints(states)
        assert unique["name"] == "uq_inventory_entity_states_entity"
        assert unique["column_names"] == ["vcenter_id", "moid", "key", "element"]
        assert {
            i["name"]: tuple(i["column_names"]) for i in inspector.get_indexes(changes)
        } == {
            "ix_inventory_entity_state_changes_entity": ("vcenter_id", "moid", "observed_at"),
            "ix_inventory_entity_state_changes_observed": ("observed_at",),
            # 要素で引く索引（Issue #562 の PR F1a。マイグレーション g562a1b2c3d4）。
            "ix_inventory_entity_state_changes_key_element": ("vcenter_id", "key", "element", "observed_at"),
        }

    def statement(sql):
        return text(sql).bindparams(bindparam("id", type_=Uuid()))

    insert_state = """
        INSERT INTO inventory_entity_states
            (vcenter_id, moid, entity_type, entity_name, key, element, format, value,
             value_hash, truncated, verified_at)
        VALUES (:id, 'vm-1', 'VirtualMachine', 'vm', 'vm.power', '', 1, '{}', 'hash', false,
                CURRENT_TIMESTAMP)
    """
    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"entity_state_{vc.hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, has_state=False)
            await conn.execute(statement("""
                INSERT INTO vcenters
                    (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                VALUES (:id, 'existing', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)
            """), {"id": vc})
            await conn.execute(statement("""
                INSERT INTO inventory_sync_states (vcenter_id, instance_uuid, config_instance_uuid)
                VALUES (:id, 'keep', 'config')
            """), {"id": vc})

            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, has_state=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                assert tuple((await conn.execute(text("""
                    SELECT instance_uuid, config_instance_uuid, state_instance_uuid
                    FROM inventory_sync_states
                """))).one()) == ("keep", "config", None)
                await conn.execute(statement(insert_state), {"id": vc})
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(statement(insert_state), {"id": vc})
                await conn.execute(statement("""
                    INSERT INTO inventory_entity_state_changes
                        (vcenter_id, moid, entity_type, entity_name, key, element, kind, truncated,
                         changed_after, observed_at)
                    VALUES (:id, 'vm-1', 'VirtualMachine', 'vm', 'vm.power', '', 'change', false,
                            '2000-01-01 00:00:00', CURRENT_TIMESTAMP)
                """), {"id": vc})
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(statement("""
                            INSERT INTO inventory_entity_state_changes
                                (vcenter_id, moid, entity_type, entity_name, key, element, kind,
                                 truncated, changed_after, observed_at)
                            VALUES (:id, 'vm-1', 'VirtualMachine', 'vm', 'vm.power', '', 'change',
                                    false, CURRENT_TIMESTAMP, '2000-01-01 00:00:00')
                        """), {"id": vc})
                # vCenter を消すと、状態の行も変化の行も消える（CASCADE）。
                async with conn.begin_nested() as nested:
                    await conn.execute(statement("DELETE FROM vcenters WHERE id = :id"), {"id": vc})
                    assert await conn.scalar(text(f"SELECT count(*) FROM {states}")) == 0
                    assert await conn.scalar(text(f"SELECT count(*) FROM {changes}")) == 0
                    await nested.rollback()
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, has_state=False)
                assert tuple((await conn.execute(text("""
                    SELECT instance_uuid, config_instance_uuid FROM inventory_sync_states
                """))).one()) == ("keep", "config")
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_vcenter_alarm_task_snapshots_migration_round_trip(tmp_path, backend) -> None:
    """実行中のタスクの表は、戻して再適用でき、vCenter の削除で行も消える。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'task_snapshots.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":
        from sqlalchemy import event

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            # SQLite は既定で外部キーを守らない。CASCADE を確かめるため、接続のたびに有効にする。
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    def upgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.upgrade(cc, "head"))

    def downgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.downgrade(cc, "28d9e0f1a2b3"))
        assert not inspect(sync_conn).has_table("vcenter_task_snapshots")
        assert inspect(sync_conn).has_table("vcenter_alarm_intervals")

    def check(sync_conn) -> None:
        inspector = inspect(sync_conn)
        columns = {c["name"]: c for c in inspector.get_columns("vcenter_task_snapshots")}
        assert set(columns) == {
            "vcenter_id", "instance_uuid", "last_success_at", "last_failure_at",
            "snapshot_id", "items", "truncated", "dropped_count",
        }
        assert columns["items"]["nullable"] is False
        assert inspector.get_pk_constraint("vcenter_task_snapshots")["constrained_columns"] == [
            "vcenter_id"
        ]
        keys = inspector.get_foreign_keys("vcenter_task_snapshots")
        assert len(keys) == 1 and keys[0]["referred_table"] == "vcenters"
        assert keys[0]["options"]["ondelete"] == "CASCADE"

    vcenter_id = uuid4()

    async def check_cascade(conn) -> None:
        await conn.execute(
            text("""INSERT INTO vcenters
                (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                VALUES (:id, 'ts', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)""")
            .bindparams(bindparam("id", type_=Uuid())),
            {"id": vcenter_id},
        )
        await conn.execute(
            text("""INSERT INTO vcenter_task_snapshots (vcenter_id, items, truncated, dropped_count)
                VALUES (:id, '[]', false, 0)""").bindparams(bindparam("id", type_=Uuid())),
            {"id": vcenter_id},
        )
        await conn.execute(
            text("DELETE FROM vcenters WHERE id = :id").bindparams(bindparam("id", type_=Uuid())),
            {"id": vcenter_id},
        )
        assert await conn.scalar(text("SELECT count(*) FROM vcenter_task_snapshots")) == 0

    try:
        async with engine.connect() as conn:
            async with conn.begin() as transaction:
                if backend == "postgres":
                    schema = f"task_snapshots_{uuid4().hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
                for _ in range(2):
                    await conn.run_sync(upgrade)
                    await conn.run_sync(check)
                    await check_cascade(conn)
                    assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                    await conn.run_sync(downgrade)
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_collector_runs_migration_round_trip(tmp_path, backend) -> None:
    """実行の履歴の表（Issue #571）は、名前の付いた制約と索引を持ち、戻して再適用でき、vCenter の削除で行も消える。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'collector_runs.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":
        from sqlalchemy import event

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    def upgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.upgrade(cc, "7d8e9f0a1b2c"))

    def downgrade(sync_conn) -> None:
        _run_with_connection(sync_conn, cfg, lambda cc: command.downgrade(cc, "6c7d8e9f0a1b"))
        assert not inspect(sync_conn).has_table("collector_runs")
        assert inspect(sync_conn).has_table("collector_run_states")

    def check(sync_conn) -> None:
        inspector = inspect(sync_conn)
        columns = {c["name"]: c for c in inspector.get_columns("collector_runs")}
        assert set(columns) == {
            "id", "vcenter_id", "collector_id", "collector_version", "started_at", "finished_at", "status",
            "events_inserted", "metrics_inserted", "logs_inserted", "truncated", "error_type", "error_message",
        }
        assert [name for name, c in columns.items() if c["nullable"]] == ["error_type", "error_message"]
        pk = inspector.get_pk_constraint("collector_runs")
        assert pk["constrained_columns"] == ["id"]
        if backend == "postgres":
            # SQLite は主キーの制約の名前を読み返せない。
            assert pk["name"] == "pk_collector_runs"
        [key] = inspector.get_foreign_keys("collector_runs")
        assert (key["name"], key["referred_table"], key["options"]["ondelete"]) == (
            "fk_collector_runs_vcenter_id", "vcenters", "CASCADE",
        )
        assert {c["name"] for c in inspector.get_check_constraints("collector_runs")} == {"ck_collector_runs_status"}
        assert {i["name"]: i["column_names"] for i in inspector.get_indexes("collector_runs")} == {
            "ix_collector_runs_vcenter_collector_started": ["vcenter_id", "collector_id", "started_at"],
            "ix_collector_runs_started_at": ["started_at"],
        }

    vcenter_id = uuid4()
    insert_run = text(
        """INSERT INTO collector_runs
            (vcenter_id, collector_id, collector_version, started_at, finished_at, status,
             events_inserted, metrics_inserted, logs_inserted, truncated)
            VALUES (:id, 'builtin.vcenter.events', '1', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, :status,
             0, 0, 0, false)"""
    ).bindparams(bindparam("id", type_=Uuid()))

    async def check_rows(conn) -> None:
        await conn.execute(
            text("""INSERT INTO vcenters
                (id, name, host, protocol, port, username, password, verify_ssl, is_enabled, created_at)
                VALUES (:id, 'runs', 'vc.example', 'https', 443, 'u', 'p', true, true, CURRENT_TIMESTAMP)""")
            .bindparams(bindparam("id", type_=Uuid())),
            {"id": vcenter_id},
        )
        await conn.execute(insert_run, {"id": vcenter_id, "status": "ok"})
        nested = await conn.begin_nested()
        with pytest.raises(IntegrityError):
            await conn.execute(insert_run, {"id": vcenter_id, "status": "running"})
        await nested.rollback()
        await conn.execute(
            text("DELETE FROM vcenters WHERE id = :id").bindparams(bindparam("id", type_=Uuid())),
            {"id": vcenter_id},
        )
        assert await conn.scalar(text("SELECT count(*) FROM collector_runs")) == 0

    try:
        async with engine.connect() as conn:
            async with conn.begin() as transaction:
                if backend == "postgres":
                    schema = f"collector_runs_{uuid4().hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
                for _ in range(2):
                    await conn.run_sync(upgrade)
                    await conn.run_sync(check)
                    await check_rows(conn)
                    await conn.run_sync(downgrade)
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_incident_log_migration_round_trip(tmp_path, backend) -> None:
    """紐付けたログの写しの表を足し、元の行には外部キーを張らない（Issue #548）。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import event
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import Incident, IncidentLog

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'incident_logs.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            # SQLite は既定で外部キーを守らない。CASCADE を確かめるため、接続のたびに有効にする。
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    before = "a564e1b2c3d4"
    table = "incident_logs"
    natural_key = [
        "incident_id", "vcenter_id", "collector_id", "source_id", "log_kind", "file_generation", "byte_offset",
    ]
    logs = IncidentLog.__table__
    incidents = Incident.__table__

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, has_table):
        inspector = inspect(conn)
        if not has_table:
            assert not inspector.has_table(table)
            assert inspector.has_table("incident_events")
            return
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        assert columns.keys() == {
            "id", "incident_id", "log_id", "vcenter_id", "vcenter_name", "collector_id", "source_id", "log_kind",
            "file_generation", "byte_offset", "host", "severity", "occurred_at", "collected_at", "effective_at",
            "message", "message_truncated", "added_by", "added_at",
        }
        assert {name for name, c in columns.items() if c["nullable"]} == {"severity", "occurred_at"}
        key, = inspector.get_foreign_keys(table)
        assert key["referred_table"] == "incidents"
        assert key["options"]["ondelete"] == "CASCADE"
        unique, = inspector.get_unique_constraints(table)
        assert unique["name"] == "uq_incident_logs_source"
        assert unique["column_names"] == natural_key
        # PostgreSQL は一意制約の索引も返す（duplicates_constraint）。制約は上で確かめた。
        assert {
            i["name"]: tuple(i["column_names"])
            for i in inspector.get_indexes(table) if not i.get("duplicates_constraint")
        } == {"ix_incident_logs_incident_id": ("incident_id",)}

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"incident_logs_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, has_table=False)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, has_table=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                if backend == "sqlite":
                    ddl = await conn.scalar(text("SELECT sql FROM sqlite_master WHERE name = 'incident_logs'"))
                    assert "AUTOINCREMENT" in ddl
                now = datetime.now(timezone.utc)
                incident_id = uuid4()
                await conn.execute(incidents.insert().values(
                    id=incident_id, title="ログ", status="open", summary="", created_by="t", updated_by="t",
                    created_at=now, updated_at=now, revision=uuid4(),
                ))
                row = {
                    "incident_id": incident_id, "log_id": 999, "vcenter_id": uuid4(), "vcenter_name": "vc",
                    "collector_id": "c", "source_id": "s", "log_kind": "k", "file_generation": "g",
                    "byte_offset": 2 ** 40, "host": "h", "collected_at": now, "effective_at": now, "message": "m",
                    "message_truncated": False, "added_by": "t", "added_at": now,
                }
                # 元のログの行も vCenter の行も無いまま入れられる（外部キーを張らない）。
                await conn.execute(logs.insert().values(**row))
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(logs.insert().values(**{**row, "log_id": 1000}))
                await conn.execute(incidents.delete().where(incidents.c.id == incident_id))
                assert await conn.scalar(text("SELECT count(*) FROM incident_logs")) == 0
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, has_table=False)
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_storage_sync_state_migration_round_trip(tmp_path, backend) -> None:
    """マウントの状態のジョブの収集の状態の表を足す（Issue #562 の PR E1）。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import InventoryStorageSyncState, VCenter

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'storage_sync.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            # SQLite は既定で外部キーを守らない。CASCADE を確かめるため、接続のたびに有効にする。
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    before = "d548a1b2c3d4"
    table = "inventory_storage_sync_states"
    states = InventoryStorageSyncState.__table__
    vcenters = VCenter.__table__

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, has_table):
        inspector = inspect(conn)
        if not has_table:
            assert not inspector.has_table(table)
            return
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        assert columns.keys() == {
            "vcenter_id", "mount_instance_uuid", "mount_first_success_at", "mount_last_started_at",
            "mount_last_success_at", "mount_last_failure_at", "mount_last_error", "mount_last_warning",
            "mount_last_warning_at", "mount_object_count", "mount_empty_held",
            # 対応のジョブの列（PR C、次の移行 f562a1b2c3d4）。
            *MAPPING_STATE_COLUMNS,
            # LUN とパスのジョブの列（PR E2a、移行 h562a1b2c3d4）。
            *PATHS_STATE_COLUMNS,
        }
        assert {name for name, c in columns.items() if not c["nullable"]} == {
            "vcenter_id", "mount_empty_held", "mapping_empty_held",
        }
        key, = inspector.get_foreign_keys(table)
        assert key["referred_table"] == "vcenters"
        assert key["options"]["ondelete"] == "CASCADE"
        assert inspector.get_pk_constraint(table)["constrained_columns"] == ["vcenter_id"]

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"storage_sync_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, has_table=False)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, has_table=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                vc = uuid4()
                await conn.execute(vcenters.insert().values(
                    id=vc, name=f"vc-{vc.hex}", host="vc.example", port=443, username="u", password="p",
                    is_enabled=True,
                ))
                await conn.execute(states.insert().values(
                    vcenter_id=vc, mount_instance_uuid="i", mount_last_success_at=datetime.now(timezone.utc),
                ))
                await conn.execute(vcenters.delete().where(vcenters.c.id == vc))
                assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, has_table=False)
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize(("prefix", "before", "after"), [
    pytest.param("state_pnic_", "a569b1c2d3e4", "a567c1b2c3d4", id="pnic"),
    pytest.param("config_dvs_", "a567c1b2c3d4", "b567d1b2c3d4", id="dvs"),
])
async def test_tail_result_columns_migration_keeps_existing_rows(tmp_path, backend, prefix, before, after) -> None:
    """最後の読み取りの成否の列を足す（Issue #567 の PR C1a・D1b）。上げても戻しても、ほかの行は変わらない。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import Uuid, bindparam
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import VCenter

    url = f"sqlite+aiosqlite:///{tmp_path / 'tail.db'}"
    if backend == "postgres" and not (url := os.environ.get("VEA_TEST_POSTGRES_URL", "")):
        pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    cfg = alembic_config(settings=get_settings().model_copy(update={"database_url": url}))
    engine = create_async_engine(url)
    vc = uuid4()

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def result_columns(conn):
        columns = {c["name"]: c for c in inspect(conn).get_columns("inventory_sync_states")}
        assert all(c["nullable"] for name, c in columns.items() if name != "vcenter_id")
        return {name.removeprefix(prefix) for name in columns if name.startswith(prefix)}

    async def survivors(conn):
        return (
            (await conn.execute(text("SELECT object_count, state_last_error FROM inventory_sync_states"))).all(),
            (await conn.execute(text("SELECT moid, key, element FROM inventory_entity_states"))).all(),
        )

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"{prefix}{vc.hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.execute(VCenter.__table__.insert().values(
                id=vc, name="vc", host="vc.example", port=443, username="u", password="p", is_enabled=True))
            with_id = bindparam("id", vc, type_=Uuid())
            await conn.execute(text(
                "INSERT INTO inventory_sync_states (vcenter_id, object_count, state_last_error) VALUES (:id, 7, 'old')"
            ).bindparams(with_id))
            await conn.execute(text(
                "INSERT INTO inventory_entity_states (vcenter_id, moid, entity_type, entity_name, key, element,"
                " format, value, value_hash, truncated, verified_at) VALUES (:id, 'host-1', 'HostSystem', 'esx',"
                " 'host.pnic', 'vmnic0', 1, '{}', 'hash', false, CURRENT_TIMESTAMP)"
            ).bindparams(with_id))
            kept = ([(7, "old")], [("host-1", "host.pnic", "vmnic0")])
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, after)
                assert await conn.run_sync(result_columns) == {
                    "instance_uuid", "first_success_at", "last_started_at", "last_success_at", "last_failure_at",
                    "last_error", "last_warning", "last_warning_at", "object_count",
                } | ({"empty_held"} if prefix == "config_dvs_" else set())
                assert await survivors(conn) == kept
                # もう一度上げた後は、列が空に戻る。
                assert await conn.scalar(text(f"SELECT {prefix}instance_uuid FROM inventory_sync_states")) is None
                await conn.execute(text(f"UPDATE inventory_sync_states SET {prefix}instance_uuid = 'vc-1'"))
                await conn.run_sync(migrate, command.downgrade, before)
                assert await conn.run_sync(result_columns) == set() and await survivors(conn) == kept
            await tx.rollback()
    finally:
        await engine.dispose()


MAPPING_STATE_COLUMNS = (
    "mapping_instance_uuid", "mapping_first_success_at", "mapping_last_started_at", "mapping_last_success_at",
    "mapping_last_failure_at", "mapping_last_error", "mapping_last_warning", "mapping_last_warning_at",
    "mapping_object_count", "mapping_empty_held",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_datastore_devices_migration_round_trip(tmp_path, backend) -> None:
    """データストアと LUN の対応の表と mapping_* の列を足す（Issue #562 の PR C）。"""
    import os
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import event
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import InventoryDatastoreDevice, VCenter

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'datastore_devices.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    before = "e562a1b2c3d4"
    table = "inventory_datastore_devices"
    devices = InventoryDatastoreDevice.__table__
    vcenters = VCenter.__table__
    now = datetime.now(timezone.utc)

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, upgraded):
        inspector = inspect(conn)
        state_columns = {c["name"] for c in inspector.get_columns("inventory_storage_sync_states")}
        if not upgraded:
            assert not inspector.has_table(table)
            assert not state_columns & set(MAPPING_STATE_COLUMNS)
            assert "mount_empty_held" in state_columns
            return
        assert set(MAPPING_STATE_COLUMNS) <= state_columns
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        assert columns.keys() == {
            "id", "vcenter_id", "datastore_moid", "datastore_name", "device_element", "disk_name",
            "valid_from", "valid_to", "observed_at",
        }
        assert {name for name, c in columns.items() if c["nullable"]} == {"datastore_name", "valid_to"}
        key, = inspector.get_foreign_keys(table)
        assert key["referred_table"] == "vcenters" and key["options"]["ondelete"] == "CASCADE"
        indexes = {i["name"]: i for i in inspector.get_indexes(table)}
        assert set(indexes) >= {
            "uq_inventory_datastore_devices_open",
            "ix_inventory_datastore_devices_device",
            "ix_inventory_datastore_devices_valid_to",
        }
        assert indexes["uq_inventory_datastore_devices_open"]["unique"]

    def row(vc, **values):
        return {
            "vcenter_id": vc, "datastore_moid": "datastore-1", "datastore_name": None,
            "device_element": "naa.1", "disk_name": "naa.1", "valid_from": now, "valid_to": None,
            "observed_at": now, **values,
        }

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"datastore_devices_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, upgraded=False)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, upgraded=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                vc = uuid4()
                await conn.execute(vcenters.insert().values(
                    id=vc, name=f"vc-{vc.hex}", host="vc.example", port=443, username="u", password="p",
                    is_enabled=True,
                ))
                await conn.execute(devices.insert().values(**row(vc)))
                # 開いた行は (vCenter, データストア, 要素) で 1 つだけ。閉じた行は重ねてよい。
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(devices.insert().values(**row(vc)))
                await conn.execute(devices.insert().values(**row(vc, valid_to=now)))
                # 閉じた時刻は開いた時刻より前にしない。
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(devices.insert().values(**row(vc, valid_to=now - timedelta(1))))
                await conn.execute(vcenters.delete().where(vcenters.c.id == vc))
                assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, upgraded=False)
            await tx.rollback()
    finally:
        await engine.dispose()


PATHS_STATE_COLUMNS = (
    "paths_instance_uuid", "paths_first_success_at", "paths_last_started_at", "paths_last_success_at",
    "paths_last_failure_at", "paths_last_error", "paths_last_warning", "paths_last_warning_at",
    "paths_object_count", "paths_full_read_at",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_storage_paths_state_migration_round_trip(tmp_path, backend) -> None:
    """収集の状態の表に、LUN とパスのジョブの paths_* の列を足す（Issue #562 の PR E2a）。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import InventoryStorageSyncState, VCenter

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'storage_paths_state.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    before = "g562a1b2c3d4"
    table = "inventory_storage_sync_states"
    states = InventoryStorageSyncState.__table__
    vcenters = VCenter.__table__

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, upgraded):
        columns = {c["name"]: c for c in inspect(conn).get_columns(table)}
        assert "mapping_empty_held" in columns
        if not upgraded:
            assert not columns.keys() & set(PATHS_STATE_COLUMNS)
            return
        assert set(PATHS_STATE_COLUMNS) <= columns.keys()
        assert all(columns[name]["nullable"] for name in PATHS_STATE_COLUMNS)

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"storage_paths_state_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            vc = uuid4()
            await conn.execute(vcenters.insert().values(
                id=vc, name=f"vc-{vc.hex}", host="vc.example", port=443, username="u", password="p",
                is_enabled=True,
            ))
            # 移行の前の行（マウントの記録だけ）が、移行の後も残る。
            await conn.execute(text(
                f"INSERT INTO {table} (vcenter_id, mount_instance_uuid, mount_empty_held, mapping_empty_held) "
                "VALUES (:vc, 'i', false, false)"
            ), {"vc": vc if backend == "postgres" else vc.hex})
            await conn.run_sync(check_schema, upgraded=False)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, upgraded=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                now = datetime.now(timezone.utc)
                await conn.execute(states.update().where(states.c.vcenter_id == vc).values(
                    paths_instance_uuid="i", paths_last_success_at=now,
                    paths_full_read_at={"host-1": now.isoformat()},
                ))
                row = (await conn.execute(select(states).where(states.c.vcenter_id == vc))).mappings().one()
                assert row["mount_instance_uuid"] == "i"
                assert row["paths_full_read_at"] == {"host-1": now.isoformat()}
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, upgraded=False)
                assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 1
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_entity_state_element_indexes_migration_round_trip(tmp_path, backend) -> None:
    """状態の表と変化の表に、キーと要素で引く索引を足す（Issue #562 の PR F1a）。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'element_indexes.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    before = "f562a1b2c3d4"
    expected = {
        "inventory_entity_states": ("ix_inventory_entity_states_key_element", ["vcenter_id", "key", "element"]),
        "inventory_entity_state_changes": (
            "ix_inventory_entity_state_changes_key_element",
            ["vcenter_id", "key", "element", "observed_at"],
        ),
    }

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, upgraded):
        inspector = inspect(conn)
        for table, (name, columns) in expected.items():
            indexes = {index["name"]: index for index in inspector.get_indexes(table)}
            if not upgraded:
                assert name not in indexes
                continue
            assert indexes[name]["column_names"] == columns
            assert not indexes[name]["unique"]

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"element_indexes_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, upgraded=False)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, upgraded=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, upgraded=False)
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_incident_entity_index_migration_round_trip(tmp_path, backend) -> None:
    """写しの表に (vcenter_id, entity_moid) の索引を足す（Issue #553 の PR F）。索引が既にあっても通り、戻すと消える。"""
    import os
    from uuid import uuid4

    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'incident_entity_index.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    before = "h562a1b2c3d4"
    expected = {
        "incident_events": ("ix_incident_events_entity", ["vcenter_id", "entity_moid"]),
        "incident_alerts": ("ix_incident_alerts_entity", ["vcenter_id", "entity_moid"]),
    }

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, upgraded):
        inspector = inspect(conn)
        for table, (name, columns) in expected.items():
            indexes = {i["name"]: i["column_names"] for i in inspector.get_indexes(table)}
            if upgraded:
                assert indexes.get(name) == columns, (table, indexes)
            else:
                assert name not in indexes, (table, indexes)

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"incident_entity_index_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, upgraded=False)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, upgraded=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, upgraded=False)
            # 片方の索引が既にある DB（手で作った、途中で止まった）でも上げられる
            await conn.execute(text(
                "CREATE INDEX ix_incident_events_entity ON incident_events (vcenter_id, entity_moid)"
            ))
            await conn.run_sync(migrate, command.upgrade, "head")
            await conn.run_sync(check_schema, upgraded=True)
            await tx.rollback()
    finally:
        await engine.dispose()


def test_incident_entity_indexes_match_the_model() -> None:
    """モデルにも同じ索引を置く（新しい DB と移行した DB で同じ形にする）。"""
    from vcenter_event_assistant.db.models import IncidentAlert, IncidentEvent

    for model, name in ((IncidentEvent, "ix_incident_events_entity"), (IncidentAlert, "ix_incident_alerts_entity")):
        indexes = {index.name: [c.name for c in index.columns] for index in model.__table__.indexes}
        assert indexes.get(name) == ["vcenter_id", "entity_moid"], indexes


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_alert_event_pattern_units_migration_round_trip(tmp_path, backend) -> None:
    """単位の表と、通知の対象の表記の列を足す（Issue #573 の PR F2）。既存の行は NULL のまま。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import AlertEventPatternUnit, AlertHistory, AlertState

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'pattern_units.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    before = "g553a1b2c3d4"
    now = datetime(2026, 12, 9, 1, 2, 3, tzinfo=timezone.utc)

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def schema(conn) -> tuple[dict, dict, dict | None]:
        inspector = inspect(conn)
        units = (
            {c["name"]: c for c in inspector.get_columns("alert_event_pattern_units")}
            if inspector.has_table("alert_event_pattern_units") else None
        )
        return (
            {c["name"]: c for c in inspector.get_columns("alert_states")},
            {c["name"]: c for c in inspector.get_columns("alert_history")},
            units,
        )

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema_name = f"pattern_units_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema_name}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema_name}"))
            await conn.run_sync(migrate, command.upgrade, before)
            states, history, units = await conn.run_sync(schema)
            assert "resource_label" not in states and "resource_label" not in history and units is None
            await conn.execute(text(
                "INSERT INTO alert_rules (id, name, rule_type, is_enabled, config, created_at, alert_level, revision) "
                "VALUES (1, 'r', 'event_pattern', true, '{}', :now, 'error', :rev)"
            ), {"now": now, "rev": str(uuid4())})
            await conn.execute(text(
                "INSERT INTO alert_states (id, rule_id, state, context_key, fired_at) "
                "VALUES (1, 1, 'firing', 'vc:host-1:pdl', :now)"
            ), {"now": now})
            await conn.execute(text(
                "INSERT INTO alert_history (id, rule_id, alert_level, state, context_key, notified_at, occurred_at, "
                "channel, delivery_status, attempt_count) "
                "VALUES (1, 1, 'error', 'firing', 'vc:host-1:pdl', :now, :now, 'mock', 'pending', 0)"
            ), {"now": now})
            await conn.execute(text(
                "INSERT INTO alert_notification_outbox (history_id, subject, body, from_address, to_address, "
                "message_id, notification, created_at, expires_at, next_attempt_at) "
                "VALUES (1, 's', 'b', 'f', 't', 'm-1', '{}', :now, :now, :now)"
            ), {"now": now})
            state_table, history_table = AlertState.__table__, AlertHistory.__table__
            unit_table = AlertEventPatternUnit.__table__
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                states, history, units = await conn.run_sync(schema)
                assert states["resource_label"]["nullable"] and history["resource_label"]["nullable"]
                assert units is not None and set(units) == {
                    "id", "rule_id", "context_key", "group_key", "state", "fired_at", "resolved_at",
                    "last_notified_at",
                }
                assert units["group_key"]["nullable"] and not units["fired_at"]["nullable"]
                # 既存の行は NULL のまま（ホストの鍵の通知として読む）。
                assert (await conn.execute(select(state_table.c.resource_label))).scalar_one() is None
                assert (await conn.execute(select(history_table.c.resource_label))).scalar_one() is None
                label = "クラスタ cl-01（ホスト 2 台）"
                await conn.execute(state_table.update().values(resource_label=label))
                await conn.execute(history_table.update().values(resource_label=label))
                await conn.execute(unit_table.insert().values(
                    rule_id=1, context_key="vc:host-1:pdl", group_key="vc:@cluster/domain-c1:pdl", state="firing",
                    fired_at=now, last_notified_at=now,
                ))
                unit = (await conn.execute(select(unit_table))).one()
                assert (unit.state, unit.fired_at.replace(tzinfo=timezone.utc)) == ("firing", now)
                assert (await conn.execute(select(history_table.c.resource_label))).scalar_one() == label
                await conn.run_sync(migrate, command.downgrade, before)
                states, history, units = await conn.run_sync(schema)
                assert "resource_label" not in states and "resource_label" not in history and units is None
                # 列を消しても、通知履歴に紐付く配信待ちは消えない（表を作り直さない）。
                assert await conn.scalar(text("SELECT count(*) FROM alert_notification_outbox")) == 1
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_detection_records_migration_round_trip(tmp_path, backend) -> None:
    """検知の記録の表とカーソルの表を作る（Issue #574 の PR A）。vCenter を消すと両方の行が消える。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import EventPatternDetectionRecord, EventPatternRecordCursor, VCenter

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'detection_records.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    before = "a573a1b2c3d4"
    tables = ("event_pattern_detection_records", "event_pattern_record_cursors")
    now = datetime(2026, 12, 10, 1, 2, 3, tzinfo=timezone.utc)

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def schema(conn) -> dict[str, set[str]]:
        inspector = inspect(conn)
        return {t: {c["name"] for c in inspector.get_columns(t)} for t in tables if inspector.has_table(t)}

    try:
        async with engine.connect() as conn:
            if backend == "sqlite":
                await conn.execute(text("PRAGMA foreign_keys=ON"))
                await conn.commit()
            async with conn.begin() as tx:
                if backend == "postgres":
                    schema_name = f"detection_records_{uuid4().hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema_name}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema_name}"))
                await conn.run_sync(migrate, command.upgrade, before)
                assert await conn.run_sync(schema) == {}
                for _ in range(2):
                    await conn.run_sync(migrate, command.upgrade, "head")
                    assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                    columns = await conn.run_sync(schema)
                    assert columns[tables[0]] == {c.name for c in EventPatternDetectionRecord.__table__.columns}
                    assert columns[tables[1]] == {c.name for c in EventPatternRecordCursor.__table__.columns}
                    vc = uuid4()
                    await conn.execute(VCenter.__table__.insert().values(
                        id=vc, name=f"vc-{vc.hex}", host="h", port=443, username="u", password="p",
                        is_enabled=True,
                    ))
                    await conn.execute(text(
                        f"INSERT INTO {tables[0]} (vcenter_id, pattern_id, unit_kind, subject_key, first_utc, "
                        "last_utc, event_count, max_event_id, samples, created_at, updated_at) "
                        "VALUES (:vc, 'pdl', 'entity', 'host-1', :now, :now, 1, 1, '[]', :now, :now)"
                    ), {"vc": vc if backend == "postgres" else vc.hex, "now": now})
                    await conn.execute(EventPatternRecordCursor.__table__.insert().values(
                        vcenter_id=vc, last_event_id=1, recorded_since=now, updated_at=now,
                    ))
                    row = (await conn.execute(text(f"SELECT device_key, member_overflow FROM {tables[0]}"))).one()
                    assert (row[0], bool(row[1])) == ("", False)
                    await conn.execute(VCenter.__table__.delete().where(VCenter.__table__.c.id == vc))
                    for table in tables:
                        assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
                    await conn.run_sync(migrate, command.downgrade, before)
                    assert await conn.run_sync(schema) == {}
                await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_event_pattern_starts_migration_keeps_the_counts(tmp_path, backend) -> None:
    """記録のカーソルのある vCenter に、今の 8 種類の行が入り、過去の回数が変わらない（Issue #575 の PR B2）。"""
    import os
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import EventPatternDetectionRecord, EventPatternRecordCursor, VCenter
    from vcenter_event_assistant.services.event_patterns import history
    from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
    from vcenter_event_assistant.services.event_patterns.detection import PatternDetection
    from vcenter_event_assistant.services.event_patterns.starts import definition_hash, read_starts

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'pattern_starts.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    # 親を付け替えたら、ここも付け替える（マイグレーションの down_revision と同じ値）。
    before, revision = "b567d1b2c3d4", "a575b1c2d3e4"
    since = datetime(2026, 12, 10, 1, 2, 3, 456789, tzinfo=timezone.utc)
    now = since + timedelta(days=20)
    recorded, empty = uuid4(), uuid4()
    flapping = next(p for p in BUILTIN_PATTERNS if p.id == "host-conn-flapping")
    migrated = {
        "host-conn-flapping", "host-reconnect-failed", "apd-timeout", "apd-repeated", "nic-link-flapping",
        "ha-failover", "vmotion-failures", "pdl",
    }

    def migrate(conn, action, target):
        _run_with_connection(conn, cfg, lambda cc: action(cc, target))

    async def count(conn):
        current = PatternDetection(
            flapping, recorded, "host-1", "esx-1", "HostSystem", now - timedelta(minutes=5), now, (9,),
        )
        async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint") as session:
            [found] = await history.read_detection_history(session, [current], settings=settings, now=now)
        return found.status, found.count, found.recorded_since

    async def starts(conn):
        async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint") as session:
            rows = await read_starts(session, [recorded, empty])
        return {key: (row.definition_hash, row.effective_from, row.started_at) for key, row in rows.items()}

    try:
        async with engine.connect() as conn:
            if backend == "sqlite":
                await conn.execute(text("PRAGMA foreign_keys=ON"))
                await conn.commit()
            async with conn.begin() as tx:
                if backend == "postgres":
                    schema_name = f"pattern_starts_{uuid4().hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema_name}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema_name}"))
                await conn.run_sync(migrate, command.upgrade, before)
                for vc in (recorded, empty):
                    await conn.execute(VCenter.__table__.insert().values(
                        id=vc, name=f"vc-{vc.hex}", host="h", port=443, username="u", password="p", is_enabled=True,
                    ))
                await conn.execute(EventPatternRecordCursor.__table__.insert().values(
                    vcenter_id=recorded, last_event_id=5, recorded_since=since, updated_at=now,
                ))
                for day in (1, 2):
                    at = since + timedelta(days=day)
                    await conn.execute(EventPatternDetectionRecord.__table__.insert().values(
                        vcenter_id=recorded, pattern_id=flapping.id, unit_kind="entity", subject_key="host-1",
                        first_utc=at, last_utc=at, event_count=3, max_event_id=day, samples=[], created_at=at,
                        updated_at=at,
                    ))
                for _ in range(2):
                    await conn.run_sync(migrate, command.upgrade, revision)
                    assert await starts(conn) == {(recorded, pid): ("", since, since) for pid in migrated}
                    # 表ができた後で止まった移行をやり直しても、行がそろう。
                    await conn.execute(text("DELETE FROM event_pattern_starts WHERE pattern_id = 'pdl'"))
                    await conn.run_sync(migrate, command.stamp, before)
                    await conn.run_sync(migrate, command.upgrade, "head")
                    assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                    assert await starts(conn) == {(recorded, pid): ("", since, since) for pid in migrated}
                    assert await count(conn) == ("recorded", 2, since)
                    await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(migrate, command.upgrade, "head")
                # 最初の回は、時刻を変えずにハッシュを埋める。カーソルの無かった vCenter は、窓の始まりから数える。
                async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint") as session:
                    for vc in (recorded, empty):
                        assert await history.record_detections_for_vcenter(
                            session, vc, settings=settings.model_copy(update={"event_retention_days": 30}), now=now,
                        )
                    await session.commit()
                assert await count(conn) == ("recorded", 2, since)
                after = await starts(conn)
                window_from = now - timedelta(minutes=settings.detection_record_window_minutes)
                for pattern in BUILTIN_PATTERNS:
                    if pattern.id in migrated:
                        assert after[recorded, pattern.id] == (definition_hash(pattern), since, since)
                    assert after[empty, pattern.id] == (definition_hash(pattern), now, window_from)
                await conn.execute(VCenter.__table__.delete())
                assert await conn.scalar(text("SELECT count(*) FROM event_pattern_starts")) == 0
                await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_event_pattern_starts_downgrade_keeps_the_holes(tmp_path, backend) -> None:
    """戻すときは、一番遅いパターンの始まりまで vCenter の始まりを進め、読めなかった範囲を記録したことにしない。

    まだ記録していない行（空）がある vCenter は、戻した時刻まで進める。行が早い・無い vCenter は動かさない。
    """
    import os
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.auth.timeutil import as_utc
    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import EventPatternRecordCursor, EventPatternStart, VCenter

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'pattern_starts_down.db'}"
    cfg = alembic_config(settings=get_settings().model_copy(update={"database_url": url}))
    engine = create_async_engine(url)
    since = datetime(2026, 12, 10, 1, 2, 3, 456789, tzinfo=timezone.utc)
    later = since + timedelta(days=3)
    # vCenter の名前ごとの、パターンの始まり。
    cases = {
        "hole": {"pdl": later, "apd-timeout": since}, "not started": {"pdl": None, "apd-timeout": later},
        "earlier": {"pdl": since - timedelta(days=1)}, "no rows": {},
    }
    ids = {name: uuid4() for name in (*cases, "no cursor")}
    cursors = EventPatternRecordCursor.__table__

    def migrate(conn, action, target):
        _run_with_connection(conn, cfg, lambda cc: action(cc, target))

    async def found(conn):
        rows = dict((await conn.execute(select(cursors.c.vcenter_id, cursors.c.recorded_since))).tuples().all())
        return {name: as_utc(rows[vid]) for name, vid in ids.items() if vid in rows}

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema_name = f"pattern_starts_down_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema_name}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema_name}"))
            await conn.run_sync(migrate, command.upgrade, "a575b1c2d3e4")
            for name, vid in ids.items():
                await conn.execute(VCenter.__table__.insert().values(
                    id=vid, name=name, host="h", port=443, username="u", password="p", is_enabled=True,
                ))
                if name in cases:
                    await conn.execute(cursors.insert().values(
                        vcenter_id=vid, last_event_id=1, recorded_since=since, updated_at=later,
                    ))
                for pattern_id, started in cases.get(name, {"pdl": later}).items():
                    await conn.execute(EventPatternStart.__table__.insert().values(
                        vcenter_id=vid, pattern_id=pattern_id, definition_hash="x", effective_from=since,
                        started_at=started,
                    ))
            before = datetime.now(timezone.utc)
            await conn.run_sync(migrate, command.downgrade, "b567d1b2c3d4")
            after = await found(conn)
            assert before <= after.pop("not started") <= datetime.now(timezone.utc)
            assert after == {"hole": later, "earlier": since, "no rows": since}
            # 上げ直しても、穴は戻らない。
            await conn.run_sync(migrate, command.upgrade, "a575b1c2d3e4")
            starts = EventPatternStart.__table__
            rows = (await conn.execute(select(starts.c.started_at).where(starts.c.vcenter_id == ids["hole"]))).scalars()
            assert {as_utc(value) for value in rows} == {later}
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_incident_llm_tables_migration_round_trip(tmp_path, backend) -> None:
    """LLM の文とプレビューの一時保存の表を足す（Issue #555 の PR C1）。形はモデルから作って比べる。"""
    import os
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint, event
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import Incident, IncidentLlmPreview, IncidentLlmText

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'incident_llm.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    # 親を付け替えたら、ここも付け替える（マイグレーションの down_revision と同じ値）。
    before = "a574a1b2c3d4"
    models = (IncidentLlmText.__table__, IncidentLlmPreview.__table__)
    incidents = Incident.__table__

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, has_tables):
        inspector = inspect(conn)
        assert inspector.has_table("incidents")
        for model in models:
            if not has_tables:
                assert not inspector.has_table(model.name)
                continue
            columns = {c["name"]: c["nullable"] for c in inspector.get_columns(model.name)}
            assert columns == {c.name: c.nullable for c in model.columns}, model.name
            assert {
                i["name"]: tuple(i["column_names"])
                for i in inspector.get_indexes(model.name) if not i.get("duplicates_constraint")
            } == {i.name: tuple(c.name for c in i.columns) for i in model.indexes}, model.name
            assert {
                u["name"]: tuple(u["column_names"]) for u in inspector.get_unique_constraints(model.name)
            } == {
                c.name: tuple(col.name for col in c.columns)
                for c in model.constraints if isinstance(c, UniqueConstraint)
            }, model.name
            assert {
                k["referred_table"]: k["options"].get("ondelete") for k in inspector.get_foreign_keys(model.name)
            } == {
                c.referred_table.name: c.ondelete for c in model.constraints if isinstance(c, ForeignKeyConstraint)
            }, model.name
            assert {c["name"] for c in inspector.get_check_constraints(model.name)} == {
                c.name for c in model.constraints if isinstance(c, CheckConstraint)
            }, model.name

    now = datetime.now(timezone.utc)

    def text_row(incident_id):
        return {
            "incident_id": incident_id, "kind": "report_draft", "target_scope": "linked", "body": {},
            "period_from": now, "period_to": now, "evidence": [], "provider": "p", "model": "m",
            "input_sha256": "0" * 64, "input_summary": {}, "estimated_input_tokens": 1, "output_chars": 1,
            "generated_by": "t", "generated_at": now,
        }

    def preview_row(incident_id):
        return {
            "id": uuid4(), "incident_id": incident_id, "owner_key": "user:1", "kind": "investigation_summary",
            "target_scope": "all", "period_from": now, "period_to": now, "payload": {}, "reverse_map": {},
            "refs": {}, "input_sha256": "0" * 64, "input_summary": {}, "estimated_input_tokens": 1, "created_at": now,
            "expires_at": now + timedelta(minutes=15),
        }

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"incident_llm_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, has_tables=False)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, has_tables=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                if backend == "sqlite":
                    ddl = await conn.scalar(text("SELECT sql FROM sqlite_master WHERE name = 'incident_llm_texts'"))
                    assert "AUTOINCREMENT" in ddl
                incident_id = uuid4()
                await conn.execute(incidents.insert().values(
                    id=incident_id, title="LLM", status="open", summary="", created_by="t", updated_by="t",
                    created_at=now, updated_at=now, revision=uuid4(),
                ))
                await conn.execute(models[0].insert().values(**text_row(incident_id)))
                await conn.execute(models[1].insert().values(**preview_row(incident_id)))
                # 先に書き込みを流してから SAVEPOINT に入る（Issue #660）。
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(models[1].insert().values(**preview_row(incident_id)))
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(models[0].insert().values(**{**text_row(incident_id), "kind": "x"}))
                await conn.execute(incidents.delete().where(incidents.c.id == incident_id))
                for model in models:
                    assert await conn.scalar(text(f"SELECT count(*) FROM {model.name}")) == 0
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, has_tables=False)
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_alert_evidence_captures_migration_round_trip(tmp_path, backend) -> None:
    """発火時の材料の表を足す（Issue #577 の PR D）。既存の表は変えず、インシデントとスナップショットの紐付けは残る。

    通知履歴を消すと ``alert_history_id`` が NULL になり、スナップショットを消すと行が消える。
    """
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint, event
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import (
        AlertEvidenceCapture,
        AlertHistory,
        AlertRule,
        Incident,
        IncidentSnapshot,
        IncidentTimelineManualSnapshot,
    )

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'alert_evidence.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    # 親を付け替えたら、ここも付け替える（マイグレーションの down_revision と同じ値）。
    before = "a555c1b2c3d4"
    model = AlertEvidenceCapture.__table__
    snapshots = IncidentTimelineManualSnapshot.__table__
    links = IncidentSnapshot.__table__

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def check_schema(conn, *, has_table):
        inspector = inspect(conn)
        if not has_table:
            assert not inspector.has_table(model.name)
            return
        columns = {c["name"]: c["nullable"] for c in inspector.get_columns(model.name)}
        assert columns == {c.name: c.nullable for c in model.columns}
        assert {
            i["name"]: tuple(i["column_names"])
            for i in inspector.get_indexes(model.name) if not i.get("duplicates_constraint")
        } == {i.name: tuple(c.name for c in i.columns) for i in model.indexes}
        assert {
            u["name"]: tuple(u["column_names"]) for u in inspector.get_unique_constraints(model.name)
        } == {c.name: tuple(col.name for col in c.columns) for c in model.constraints if isinstance(c, UniqueConstraint)}
        assert {
            k["referred_table"]: k["options"].get("ondelete") for k in inspector.get_foreign_keys(model.name)
        } == {c.referred_table.name: c.ondelete for c in model.constraints if isinstance(c, ForeignKeyConstraint)}
        assert {c["name"] for c in inspector.get_check_constraints(model.name)} == {
            c.name for c in model.constraints if isinstance(c, CheckConstraint)
        }

    now = datetime(2026, 12, 11, 1, 2, 3, tzinfo=timezone.utc)

    async def add_snapshot(conn):
        snapshot_id = uuid4()
        await conn.execute(snapshots.insert().values(
            id=snapshot_id, from_time=now, to_time=now, timestamp_utc=now, operator_note="auto",
            build_request_payload={}, snapshot_kind="auto", created_at=now,
        ))
        return snapshot_id

    def capture_row(snapshot_id, history_id, **overrides):
        return {
            "id": uuid4(), "snapshot_id": snapshot_id, "alert_history_id": history_id, "rule_id": 1,
            "context_key": "k", "capture_status": "pending", "fired_at": now, "capture_due_at": now,
            "deadline_at": now, "capture_attempts": 0, "created_at": now, "updated_at": now, **overrides,
        }

    async def link_count(conn):
        return await conn.scalar(text("SELECT count(*) FROM incident_snapshots"))

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"alert_evidence_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, has_table=False)
            # 移行の前からある紐付けが、移行の前後で消えないこと（計画書 6 章）。
            incident_id = uuid4()
            await conn.execute(Incident.__table__.insert().values(
                id=incident_id, title="E", status="open", summary="", created_by="t", updated_by="t",
                created_at=now, updated_at=now, revision=uuid4(),
            ))
            linked = await add_snapshot(conn)
            await conn.execute(links.insert().values(
                incident_id=incident_id, snapshot_id=linked, added_by="t", added_at=now,
            ))
            assert await link_count(conn) == 1
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                await conn.run_sync(check_schema, has_table=True)
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                assert await link_count(conn) == 1
                rule_id = (await conn.execute(AlertRule.__table__.insert().values(
                    name=f"r-{uuid4().hex}", rule_type="event_score", config={}, alert_level="warning",
                    is_enabled=True, revision=uuid4(),
                ).returning(AlertRule.__table__.c.id))).scalar_one()
                history_id = (await conn.execute(AlertHistory.__table__.insert().values(
                    rule_id=rule_id, alert_level="warning", state="firing", context_key="k", notified_at=now,
                    occurred_at=now, channel="none", delivery_status="skipped", attempt_count=0,
                ).returning(AlertHistory.__table__.c.id))).scalar_one()
                kept = await add_snapshot(conn)
                await conn.execute(model.insert().values(**capture_row(kept, history_id)))
                gone = await add_snapshot(conn)
                await conn.execute(model.insert().values(**capture_row(gone, None)))
                # 先に書き込みを流してから SAVEPOINT に入る（Issue #660）。
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(model.insert().values(**capture_row(kept, None)))
                broken = await add_snapshot(conn)
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(model.insert().values(**capture_row(broken, None, capture_status="x")))
                await conn.execute(AlertHistory.__table__.delete().where(AlertHistory.__table__.c.id == history_id))
                remaining = (await conn.execute(
                    model.select().where(model.c.snapshot_id == kept)
                )).one()
                assert remaining.alert_history_id is None
                await conn.execute(snapshots.delete().where(snapshots.c.id == gone))
                assert await conn.scalar(text("SELECT count(*) FROM alert_evidence_captures")) == 1
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, has_table=False)
                assert await link_count(conn) == 1
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_alert_evidence_requested_window_migration_round_trip(tmp_path, backend) -> None:
    """材料の行に求めた期間の 2 列を足す（Issue #577 の PR E1b）。既存の行は残り、列は NULL から始まる。

    表は作り直さないので、索引もそのまま。戻すと 2 列だけが消え、行は残る。
    """
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import AlertEvidenceCapture, IncidentTimelineManualSnapshot

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'alert_evidence_window.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    # 親を付け替えたら、ここも付け替える（マイグレーションの down_revision と同じ値）。
    before = "a577d1b2c3d4"
    added = {"requested_from", "requested_to"}
    model = AlertEvidenceCapture.__table__
    snapshots = IncidentTimelineManualSnapshot.__table__
    now = datetime(2026, 12, 11, 1, 2, 3, tzinfo=timezone.utc)

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def columns(conn):
        return {c["name"]: c["nullable"] for c in inspect(conn).get_columns(model.name)}

    def indexes(conn):
        return {i["name"] for i in inspect(conn).get_indexes(model.name)}

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"alert_evidence_window_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            assert not added & set(await conn.run_sync(columns))
            before_indexes = await conn.run_sync(indexes)
            snapshot_id, capture_id = uuid4(), uuid4()
            await conn.execute(snapshots.insert().values(
                id=snapshot_id, from_time=now, to_time=now, timestamp_utc=now, operator_note="auto",
                build_request_payload={}, snapshot_kind="auto", created_at=now,
            ))
            # 前の版の列だけで入れる（移行の前からある行）。
            await conn.execute(model.insert().values(
                id=capture_id, snapshot_id=snapshot_id, rule_id=1, context_key="k", capture_status="partial",
                fired_at=now, capture_due_at=now, deadline_at=now, capture_attempts=0, created_at=now,
                updated_at=now,
            ))
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                got = await conn.run_sync(columns)
                assert got == {c.name: c.nullable for c in model.columns}
                assert {got[name] for name in added} == {True}
                assert await conn.run_sync(indexes) == before_indexes
                row = (await conn.execute(model.select().where(model.c.id == capture_id))).one()
                assert (row.requested_from, row.requested_to) == (None, None)
                await conn.execute(model.update().where(model.c.id == capture_id).values(
                    requested_from=now, requested_to=now,
                ))
                row = (await conn.execute(model.select().where(model.c.id == capture_id))).one()
                assert row.requested_from == now and row.requested_to == now
                await conn.run_sync(migrate, command.downgrade, before)
                assert not added & set(await conn.run_sync(columns))
                assert await conn.scalar(text("SELECT count(*) FROM alert_evidence_captures")) == 1
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_alert_evidence_rule_copy_migration_round_trip(tmp_path, backend) -> None:
    """材料の行に、作った時点のルールの種類と作成の時刻を写す（Issue #577 の PR E1c のレビュー）。

    既にある行は今のルールから埋め、ルールが消えた行は NULL のまま。表は作り直さないので、ルールの表と、ルールを
    ON DELETE CASCADE で参照する通知の状態の行は残る。埋めた時刻は、アプリが同じルールについて書く値と比べて等しい。
    """
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import event, func, select
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import (
        AlertEvidenceCapture,
        AlertRule,
        IncidentTimelineManualSnapshot,
    )

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'alert_evidence_rule_copy.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    # 親を付け替えたら、ここも付け替える（マイグレーションの down_revision と同じ値）。
    before = "a577e1b2c3d4"
    added = {"rule_type", "rule_created_at"}
    model = AlertEvidenceCapture.__table__
    rules = AlertRule.__table__
    snapshots = IncidentTimelineManualSnapshot.__table__
    now = datetime(2026, 12, 11, 1, 2, 3, tzinfo=timezone.utc)
    created = datetime(2026, 12, 1, 4, 5, 6, 789000, tzinfo=timezone.utc)

    def migrate(conn, action, revision):
        _run_with_connection(conn, cfg, lambda cc: action(cc, revision))

    def columns(conn):
        return {c["name"]: c["nullable"] for c in inspect(conn).get_columns(model.name)}

    def indexes(conn):
        return {i["name"] for i in inspect(conn).get_indexes(model.name)}

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"alert_evidence_rule_copy_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            assert not added & set(await conn.run_sync(columns))
            before_indexes = await conn.run_sync(indexes)
            await conn.execute(rules.insert().values(
                id=7, name="r", rule_type="event_pattern", is_enabled=True, alert_level="critical",
                config={"capture_evidence": True}, revision=uuid4(), created_at=created,
            ))
            # 今のモデルの既定値は、この版にまだ無い列（notify_seq）まで書くので、列を並べて入れる。
            await conn.execute(text(
                "INSERT INTO alert_states (rule_id, context_key, state, fired_at) VALUES (7, 'k', 'firing', :now)"
            ), {"now": now})
            ids = {}
            for rule_id in (7, 8):  # 8 は消えたルール
                snapshot_id = uuid4()
                await conn.execute(snapshots.insert().values(
                    id=snapshot_id, from_time=now, to_time=now, timestamp_utc=now, operator_note="auto",
                    build_request_payload={}, snapshot_kind="auto", created_at=now,
                ))
                ids[rule_id] = uuid4()
                await conn.execute(model.insert().values(
                    id=ids[rule_id], snapshot_id=snapshot_id, rule_id=rule_id, context_key="k",
                    capture_status="pending", fired_at=now, capture_due_at=now, deadline_at=now, capture_attempts=0,
                    created_at=now, updated_at=now,
                ))
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, "head")
                got = await conn.run_sync(columns)
                assert got == {c.name: c.nullable for c in model.columns}
                assert {got[name] for name in added} == {True}
                assert await conn.run_sync(indexes) == before_indexes
                kept = (await conn.execute(model.select().where(model.c.id == ids[7]))).one()
                assert kept.rule_type == "event_pattern"
                # アプリの上限の比べ方（UtcAwareDateTime の値で等しいか）で、埋めた時刻が一致する。
                assert await conn.scalar(
                    select(func.count()).select_from(model).where(model.c.rule_created_at == created)
                ) == 1
                gone = (await conn.execute(model.select().where(model.c.id == ids[8]))).one()
                assert (gone.rule_type, gone.rule_created_at) == (None, None)
                assert await conn.scalar(text("SELECT count(*) FROM alert_rules")) == 1
                assert await conn.scalar(text("SELECT count(*) FROM alert_states")) == 1
                await conn.run_sync(migrate, command.downgrade, before)
                assert not added & set(await conn.run_sync(columns))
                assert await conn.scalar(text("SELECT count(*) FROM alert_evidence_captures")) == 2
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_alert_target_columns_migration_round_trip(tmp_path, backend) -> None:
    """アラートの対象と通知の規則の列を足す（Issue #576 の PR B1a）。過去の行は埋めず、配信待ちは上げ下げで消えない。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import AlertHistory, AlertState

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'alert_targets.db'}"
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    engine = create_async_engine(url)
    before, revision = "a577f1b2c3d4", "a576b1c2d3e4"
    now = datetime(2026, 12, 24, 1, 2, 3, tzinfo=timezone.utc)
    shared = {"vcenter_id", "entity_moid", "entity_name", "condition", "stage"}
    added = {
        "alert_states": shared | {"last_judged_at", "candidate_since", "open_targets", "notify_seq"},
        "alert_history": shared | {"registered_at", "notify_reason"},
    }
    indexes = {
        "alert_states": {"ix_alert_states_vcenter_id_entity_moid": ["vcenter_id", "entity_moid"]},
        "alert_history": {
            "ix_alert_history_vcenter_id_entity_moid": ["vcenter_id", "entity_moid"],
            "ix_alert_history_rule_id_registered_at": ["rule_id", "registered_at"],
        },
    }
    models = {"alert_states": AlertState, "alert_history": AlertHistory}

    def migrate(conn, action, target):
        _run_with_connection(conn, cfg, lambda cc: action(cc, target))

    def schema(conn) -> dict[str, tuple[dict, dict, list]]:
        inspector = inspect(conn)
        return {
            table: (
                {c["name"]: c for c in inspector.get_columns(table)},
                {i["name"]: i["column_names"] for i in inspector.get_indexes(table)},
                [fk["constrained_columns"] for fk in inspector.get_foreign_keys(table)],
            )
            for table in added
        }

    async def counts(conn) -> list[int]:
        return [
            await conn.scalar(text(f"SELECT count(*) FROM {table}"))
            for table in ("alert_states", "alert_history", "alert_notification_outbox")
        ]

    try:
        async with engine.connect() as conn:
            if backend == "sqlite":
                # アプリの接続と同じく外部キーを効かせる（表を作り直すと CASCADE で配信待ちが消える）。
                await conn.execute(text("PRAGMA foreign_keys=ON"))
                await conn.commit()
            async with conn.begin() as tx:
                if backend == "postgres":
                    schema_name = f"alert_targets_{uuid4().hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema_name}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema_name}"))
                await conn.run_sync(migrate, command.upgrade, before)
                original = await conn.run_sync(schema)
                await conn.execute(text(
                    "INSERT INTO alert_rules (id, name, rule_type, is_enabled, config, created_at, alert_level, "
                    "revision) VALUES (1, 'r', 'metric_threshold', true, '{}', :now, 'error', :rev)"
                ), {"now": now, "rev": str(uuid4())})
                await conn.execute(text(
                    "INSERT INTO alert_states (id, rule_id, state, context_key, fired_at) "
                    "VALUES (1, 1, 'firing', 'vc:host-1', :now)"
                ), {"now": now})
                await conn.execute(text(
                    "INSERT INTO alert_history (id, rule_id, alert_level, state, context_key, notified_at, "
                    "occurred_at, channel, delivery_status, attempt_count) "
                    "VALUES (1, 1, 'error', 'firing', 'vc:host-1', :now, :now, 'email', 'pending', 0)"
                ), {"now": now})
                await conn.execute(text(
                    "INSERT INTO alert_notification_outbox (history_id, subject, body, from_address, to_address, "
                    "message_id, notification, created_at, expires_at, next_attempt_at) "
                    "VALUES (1, 's', 'b', 'f', 't', 'm-1', '{}', :now, :now, :now)"
                ), {"now": now})
                for _ in range(2):
                    await conn.run_sync(migrate, command.upgrade, revision)
                    # stamp のやり直しで再実行されても壊れない。
                    await conn.run_sync(migrate, command.stamp, before)
                    await conn.run_sync(migrate, command.upgrade, revision)
                    assert await counts(conn) == [1, 1, 1]
                    current = await conn.run_sync(schema)
                    for table, names in added.items():
                        columns, found, foreign_keys = current[table]
                        assert set(columns) - set(original[table][0]) == names
                        # alert_uid（PR E1a）と snapshot_claimed_at（PR E1b）は、後の版が足す。
                        later = {"alert_uid", "snapshot_claimed_at"}
                        assert set(columns) == {c.name for c in models[table].__table__.columns} - later
                        assert {n for n in names if not columns[n]["nullable"]} == names & {"notify_seq"}
                        assert found == original[table][1] | indexes[table]
                        assert foreign_keys == [["rule_id"]]
                        row = (await conn.execute(text(f"SELECT * FROM {table}"))).mappings().one()
                        assert {n: row[n] for n in names} == {n: 0 if n == "notify_seq" else None for n in names}
                    # 前の版の INSERT（新しい列を書かない）も通る。
                    await conn.execute(text(
                        "INSERT INTO alert_states (id, rule_id, state, context_key, fired_at) "
                        "VALUES (2, 1, 'firing', 'vc:host-2', :now)"
                    ), {"now": now})
                    await conn.execute(text("DELETE FROM alert_states WHERE id = 2"))
                    await conn.run_sync(migrate, command.downgrade, before)
                    assert await counts(conn) == [1, 1, 1]
                    restored = await conn.run_sync(schema)
                    assert {t: (set(c), i) for t, (c, i, _) in restored.items()} == {
                        t: (set(c), i) for t, (c, i, _) in original.items()
                    }
                await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_incident_alert_condition_migration_round_trip(tmp_path, backend) -> None:
    """インシデントの通知の写しに条件と段の列を足す（Issue #576 の PR B1c）。過去の写しは埋めず、上げ下げで消えない。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import IncidentAlert

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'incident_alerts.db'}"
    cfg = alembic_config(settings=get_settings().model_copy(update={"database_url": url}))
    engine = create_async_engine(url)
    before, revision = "a576b1c2d3e4", "a576c1d2e3f4"
    now = datetime(2026, 12, 24, 1, 2, 3, tzinfo=timezone.utc)
    incident_id = uuid4()

    def migrate(conn, action, target):
        _run_with_connection(conn, cfg, lambda cc: action(cc, target))

    def schema(conn) -> tuple[dict, dict, list, list]:
        inspector = inspect(conn)
        return (
            {c["name"]: c for c in inspector.get_columns("incident_alerts")},
            {i["name"]: i["column_names"] for i in inspector.get_indexes("incident_alerts")},
            [fk["constrained_columns"] for fk in inspector.get_foreign_keys("incident_alerts")],
            [u["name"] for u in inspector.get_unique_constraints("incident_alerts")],
        )

    async def rows(conn) -> list[dict]:
        found = await conn.execute(text("SELECT * FROM incident_alerts ORDER BY id"))
        return [dict(row) for row in found.mappings()]

    try:
        async with engine.connect() as conn:
            if backend == "sqlite":
                # アプリの接続と同じく外部キーを効かせる（親の表を作り直すと CASCADE で写しが消える）。
                await conn.execute(text("PRAGMA foreign_keys=ON"))
                await conn.commit()
            async with conn.begin() as tx:
                if backend == "postgres":
                    schema_name = f"incident_alerts_{uuid4().hex}"
                    await conn.execute(text(f"CREATE SCHEMA {schema_name}"))
                    await conn.execute(text(f"SET LOCAL search_path TO {schema_name}"))
                await conn.run_sync(migrate, command.upgrade, before)
                original = await conn.run_sync(schema)
                key = incident_id if backend == "postgres" else incident_id.hex
                await conn.execute(text(
                    "INSERT INTO incidents (id, title, status, summary, started_at, created_by, updated_by, "
                    "created_at, updated_at, revision) "
                    "VALUES (:id, 't', 'open', '', :now, 'a', 'a', :now, :now, :rev)"
                ), {"id": key, "now": now, "rev": uuid4() if backend == "postgres" else uuid4().hex})
                insert = text(
                    "INSERT INTO incident_alerts (incident_id, alert_history_id, rule_id, rule_type, alert_level, "
                    "state, context_key, occurred_at, added_by, added_at) "
                    "VALUES (:id, :source, 1, 'metric_threshold', 'error', 'firing', 'vc:host-1', :now, 'a', :now)"
                )
                await conn.execute(insert, {"id": key, "source": 1, "now": now})
                saved = await rows(conn)
                for _ in range(2):
                    await conn.run_sync(migrate, command.upgrade, revision)
                    # stamp のやり直しで再実行されても壊れない。
                    await conn.run_sync(migrate, command.stamp, before)
                    await conn.run_sync(migrate, command.upgrade, revision)
                    assert await rows(conn) == [saved[0] | {"condition": None, "stage": None}]
                    columns, *rest = await conn.run_sync(schema)
                    assert set(columns) - set(original[0]) == {"condition", "stage"}
                    assert set(columns) == {c.name for c in IncidentAlert.__table__.columns}
                    assert all(columns[n]["nullable"] for n in ("condition", "stage"))
                    assert [columns[n]["type"].length for n in ("condition", "stage")] == [512, 32]
                    assert rest == list(original[1:])
                    # 前の版の INSERT（新しい列を書かない）も通る。
                    await conn.execute(insert, {"id": key, "source": 2, "now": now})
                    await conn.execute(text("DELETE FROM incident_alerts WHERE alert_history_id = 2"))
                    # 値のある行も、列を消すだけで残る。
                    await conn.execute(text("UPDATE incident_alerts SET condition = 'c', stage = 's'"))
                    await conn.run_sync(migrate, command.downgrade, before)
                    assert await rows(conn) == saved
                    columns, *rest = await conn.run_sync(schema)
                    assert (set(columns), rest) == (set(original[0]), list(original[1:]))
                await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_log_host_links_migration_round_trip(tmp_path, backend) -> None:
    """ログのホストの表記と moid の対応の表を足す（Issue #569 の PR B1a）。"""
    import os
    from datetime import datetime, timezone
    from uuid import uuid4

    from alembic import command
    from sqlalchemy import String
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from vcenter_event_assistant.db.alembic_runner import _run_with_connection, alembic_config
    from vcenter_event_assistant.db.models import LogHostLink, VCenter
    from vcenter_event_assistant.db.session import _sqlite_engine

    if backend == "postgres":
        url = os.environ.get("VEA_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("VEA_TEST_POSTGRES_URL must point to a dedicated test DB")
        engine = create_async_engine(url)
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'log_host_links.db'}"
        engine = _sqlite_engine(url)
    settings = get_settings().model_copy(update={"database_url": url})
    cfg = alembic_config(settings=settings)
    before, revision = "a576e3a4b5c6", "a569b1c2d3e4"
    table = "log_host_links"
    links = LogHostLink.__table__
    vcenters = VCenter.__table__
    now = datetime.now(timezone.utc)

    def migrate(conn, action, target):
        _run_with_connection(conn, cfg, lambda cc: action(cc, target))

    def check_schema(conn, *, upgraded):
        inspector = inspect(conn)
        assert inspector.has_table(table) is upgraded
        if not upgraded:
            return
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        assert columns.keys() == {c.name for c in links.columns}
        assert {name for name, c in columns.items() if c["nullable"]} == {"vcenter_instance_uuid"}
        for column in links.columns:
            if isinstance(column.type, String):
                assert columns[column.name]["type"].length == column.type.length, column.name
        key, = inspector.get_foreign_keys(table)
        assert key["referred_table"] == "vcenters" and key["options"]["ondelete"] == "CASCADE"
        unique, = inspector.get_unique_constraints(table)
        assert (unique["name"], unique["column_names"]) == ("uq_log_host_links_host", ["vcenter_id", "host_key"])

    def row(vc, **values):
        return {
            "id": uuid4(), "vcenter_id": vc, "host": "ESXi-1", "host_key": "esxi-1", "host_moid": "host-1",
            "host_name": "esxi-1", "created_by": "admin", "updated_by": "admin", "created_at": now,
            "updated_at": now, "revision": uuid4(), **values,
        }

    try:
        async with engine.connect() as conn, conn.begin() as tx:
            if backend == "postgres":
                schema = f"log_host_links_{uuid4().hex}"
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(migrate, command.upgrade, before)
            await conn.run_sync(check_schema, upgraded=False)
            for _ in range(2):
                await conn.run_sync(migrate, command.upgrade, revision)
                await conn.run_sync(check_schema, upgraded=True)
                # 途中で止まった SQLite の移行を流し直しても落ちない。
                await conn.run_sync(migrate, command.stamp, before)
                await conn.run_sync(migrate, command.upgrade, "head")
                assert await get_applied_alembic_revision(conn) == get_alembic_head(settings=settings)
                vc = uuid4()
                await conn.execute(vcenters.insert().values(
                    id=vc, name=f"vc-{vc.hex}", host="vc.example", port=443, username="u", password="p",
                    is_enabled=True,
                ))
                await conn.execute(links.insert().values(**row(vc)))
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(links.insert().values(**row(vc, host="esxi-1")))
                await conn.execute(links.insert().values(**row(vc, host="192.0.2.1", host_key="192.0.2.1")))
                await conn.execute(vcenters.delete().where(vcenters.c.id == vc))
                assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
                await conn.run_sync(migrate, command.downgrade, before)
                await conn.run_sync(check_schema, upgraded=False)
            await tx.rollback()
    finally:
        await engine.dispose()
