from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from vcenter_event_assistant_plugin_api import (
    CollectionBatch,
    MetricSampleInput,
)
from vcenter_event_assistant_plugin_api.testing import StubCollector, stub_manifest

from vcenter_event_assistant.collectors import vm_perf
from vcenter_event_assistant.db.models import (
    CollectorRunState,
    IngestionState,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import (
    CollectorRegistration,
    CollectorRegistry,
    _legacy_interval,
    build_collector_registry,
    set_collector_registry,
    start_collector_registry,
)
from vcenter_event_assistant.plugins.runtime import run_collector_for_vcenter
from vcenter_event_assistant.settings import Settings


class SampleCollector(StubCollector):
    """メトリクス 1 件と `cursor-1` を返すコレクタ。

    中身は `plugin_api.testing.StubCollector` である（同じ偽コレクタがテスト間で
    ずれないように、plugin-api 側に 1 つだけ置いてある）。
    """

    manifest = stub_manifest(
        display_name="Temperature",
        version="2.1.0",
        description="ホストの温度を集めるサンプル。",
    )


def test_registry_contains_six_builtin_collectors(
    no_external_collectors: None,
) -> None:
    registry = build_collector_registry(Settings())
    assert {item.plugin_id for item in registry.enabled()} == {
        "builtin.vcenter.events",
        "builtin.vcenter.tasks",
        "builtin.vcenter.host_quickstats",
        "builtin.vcenter.host_performance",
        "builtin.vcenter.datastore_capacity",
        "builtin.vcenter.host_top_vms",
    }
    assert {definition.key for _, definition in registry.metric_catalog()} >= {
        "host.cpu.usage_pct",
        "datastore.space.used_bytes",
    }
    top_vm_metrics = {
        definition.key: (definition.entity_type, definition.series_mode, definition.category)
        for plugin_id, definition in registry.metric_catalog()
        if plugin_id == "builtin.vcenter.host_top_vms"
    }
    assert top_vm_metrics == {
        "host.cpu.ready_pct": ("HostSystem", "entity", "cpu"),
        "host.mem.state": ("HostSystem", "entity", "memory"),
        "host.disk.max_latency_ms": ("HostSystem", "entity", "disk"),
        "vm.cpu.ready_pct": ("VirtualMachine", "entity", "cpu"),
        "vm.cpu.costop_pct": ("VirtualMachine", "entity", "cpu"),
        "vm.mem.balloon_bytes": ("VirtualMachine", "entity", "memory"),
        "vm.mem.swapped_bytes": ("VirtualMachine", "entity", "memory"),
        "vm.disk.latency_ms": ("VirtualMachine", "entity", "disk"),
        "datastore.latency.read_ms": ("Datastore", "entity", "storage"),
        "datastore.latency.write_ms": ("Datastore", "entity", "storage"),
    }
    assert next(
        definition.unit for _, definition in registry.metric_catalog()
        if definition.key == "host.mem.state"
    ) == ""


@pytest.mark.parametrize(
    ("plugin_id", "expected"),
    [
        ("builtin.vcenter.events", 45),
        ("builtin.vcenter.tasks", 45),
        ("builtin.vcenter.host_quickstats", 180),
        ("builtin.vcenter.host_performance", 180),
        ("builtin.vcenter.datastore_capacity", 180),
        ("builtin.vcenter.host_top_vms", 180),
        ("builtin.vcenter.future", 90),
        ("example.host.temperature", 90),
    ],
)
def test_legacy_interval_only_overrides_known_collectors(plugin_id, expected):
    settings = Settings(
        event_poll_interval_seconds=45, perf_sample_interval_seconds=180
    )
    plugin = StubCollector(stub_manifest(id=plugin_id, default_interval_seconds=90))

    assert _legacy_interval(settings, plugin_id, plugin) == expected


def test_registry_toml_can_disable_builtin_and_reports_missing_plugin(
    tmp_path, no_external_collectors: None
) -> None:
    config = tmp_path / "collectors.toml"
    config.write_text(
        '[collectors."builtin.vcenter.host_performance"]\nenabled = false\n'
        '[collectors."missing.plugin"]\nenabled = true\n',
        encoding="utf-8",
    )
    registry = build_collector_registry(Settings(collector_config_file=str(config)))
    assert registry.get("builtin.vcenter.host_performance").status == "disabled"
    assert registry.get("missing.plugin").status == "failed"


@pytest.mark.parametrize(("value", "expected"), [("false", False), ("true", True)], ids=["off", "on"])
def test_the_vm_metrics_switch_is_read_from_the_environment_as_text(
    monkeypatch: pytest.MonkeyPatch, no_external_collectors: None, value: str, expected: bool
) -> None:
    monkeypatch.setenv("VEA_COLLECTOR__BUILTIN_VCENTER_HOST_TOP_VMS__VM_METRICS_ENABLED", value)
    config = build_collector_registry(Settings()).get("builtin.vcenter.host_top_vms").config
    assert config.values["vm_metrics_enabled"] == value
    assert vm_perf.vm_metrics_enabled(config.values) is expected


def test_collector_environment_overrides_toml(
    tmp_path, monkeypatch: pytest.MonkeyPatch, no_external_collectors: None
) -> None:
    config = tmp_path / "collectors.toml"
    config.write_text(
        '[collectors."builtin.vcenter.events"]\nenabled = false\ninterval_seconds = 99\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("VEA_COLLECTOR__BUILTIN_VCENTER_EVENTS__ENABLED", "true")
    monkeypatch.setenv("VEA_COLLECTOR__BUILTIN_VCENTER_EVENTS__INTERVAL_SECONDS", "45")
    registration = build_collector_registry(
        Settings(collector_config_file=str(config))
    ).get("builtin.vcenter.events")
    assert registration.status == "enabled"
    assert registration.config.interval_seconds == 45


@pytest.mark.asyncio
async def test_start_failure_is_isolated() -> None:
    plugin = SampleCollector()

    async def fail() -> None:
        raise RuntimeError("broken")

    plugin.start = fail  # type: ignore[method-assign]
    registration = CollectorRegistration(
        plugin.manifest.id, plugin, "test", CollectorConfig(True, 300), "enabled"
    )
    started = await start_collector_registry(
        CollectorRegistry({plugin.manifest.id: registration})
    )
    assert started.get(plugin.manifest.id).status == "failed"
    assert "start failed" in started.get(plugin.manifest.id).error


@pytest.mark.asyncio
async def test_runtime_persists_declared_metric_cursor_and_state() -> None:
    plugin = SampleCollector()
    registration = CollectorRegistration(
        plugin.manifest.id, plugin, "test", CollectorConfig(True, 300), "enabled"
    )
    async with session_scope() as session:
        vcenter = VCenter(
            id=uuid.uuid4(),
            name="plugin-vc",
            host="vc.example",
            username="u",
            password="p",
        )
        session.add(vcenter)
        await session.flush()
        vcenter_id = vcenter.id

    result = await run_collector_for_vcenter(
        Settings(mock_mode=True), registration, vcenter_id
    )
    assert result.status == "ok"
    assert result.metrics_inserted == 1
    async with session_scope() as session:
        sample = (await session.execute(select(MetricSample))).scalar_one()
        state = (await session.execute(select(CollectorRunState))).scalar_one()
        cursor = (await session.execute(select(IngestionState))).scalar_one()
    assert sample.collector_id == "example.temperature"
    assert state.status == "ok"
    assert cursor.cursor_value == "cursor-1"


@pytest.mark.asyncio
async def test_collector_status_and_metric_catalog_api(client) -> None:
    plugin = SampleCollector()
    registration = CollectorRegistration(
        plugin.manifest.id,
        plugin,
        "test",
        CollectorConfig(True, 300, 45.0, {"private_token": "do-not-leak"}),
        "enabled",
    )
    missing = CollectorRegistration(
        "aaa.missing",
        None,
        "configuration",
        None,
        "failed",
        "configured plugin is not installed",
    )
    disabled_plugin = SampleCollector(
        stub_manifest(
            id="zzz.disabled",
            display_name="Disabled collector",
            version="1.0.0",
            data_kinds=frozenset({"event"}),
            metric_definitions=(),
        )
    )
    disabled = CollectorRegistration(
        disabled_plugin.manifest.id,
        disabled_plugin,
        "test",
        CollectorConfig(False, 600),
        "disabled",
    )
    now = datetime.now(timezone.utc)
    async with session_scope() as session:
        beta = VCenter(
            id=uuid.uuid4(),
            name="Beta vCenter",
            host="beta.example",
            username="u",
            password="p",
        )
        alpha = VCenter(
            id=uuid.uuid4(),
            name="Alpha vCenter",
            host="alpha.example",
            username="u",
            password="p",
        )
        session.add_all([beta, alpha])
        await session.flush()
        session.add_all(
            [
                CollectorRunState(
                    vcenter_id=beta.id,
                    collector_id=plugin.manifest.id,
                    collector_version=plugin.manifest.version,
                    status="failed",
                    last_started_at=now,
                    last_failure_at=now,
                    error_message="RuntimeError: collector execution failed",
                ),
                CollectorRunState(
                    vcenter_id=alpha.id,
                    collector_id=plugin.manifest.id,
                    collector_version=plugin.manifest.version,
                    status="ok",
                    last_started_at=now,
                    last_success_at=now,
                    events_inserted=2,
                    metrics_inserted=3,
                ),
            ]
        )
    set_collector_registry(
        CollectorRegistry(
            {
                plugin.manifest.id: registration,
                missing.plugin_id: missing,
                disabled.plugin_id: disabled,
            },
            generation=7,
        )
    )
    try:
        catalog = await client.get("/api/metrics/catalog")
        status = await client.get("/api/plugins/collectors")
    finally:
        set_collector_registry(None)
    assert catalog.json()["metrics"][0]["key"] == "example.host.temperature_c"
    payload = status.json()
    assert payload["generation"] == 7
    assert [item["id"] for item in payload["collectors"]] == [
        "aaa.missing",
        "example.temperature",
        "zzz.disabled",
    ]
    assert payload["collectors"][0] == {
        "configuration_available": False,
        "id": "aaa.missing",
        "display_name": None,
        "description": None,
        "source": "configuration",
        "status": "failed",
        "error": "configured plugin is not installed",
        "version": None,
        "api_version": None,
        "data_kinds": [],
        "interval_seconds": None,
        "timeout_seconds": None,
        "env_locked_fields": [],
        "runs": [],
    }
    assert payload["management_enabled"] is False
    assert payload["reload_required"] is False
    collector = payload["collectors"][1]
    assert collector["display_name"] == "Temperature"
    assert collector["description"] == "ホストの温度を集めるサンプル。"
    assert collector["data_kinds"] == ["metric"]
    assert collector["interval_seconds"] == 300
    assert collector["timeout_seconds"] == 45.0
    assert [run["vcenter_name"] for run in collector["runs"]] == [
        "Alpha vCenter",
        "Beta vCenter",
    ]
    assert collector["runs"][0]["last_success_at"].endswith("Z")
    assert collector["runs"][0]["events_inserted"] == 2
    assert collector["runs"][0]["metrics_inserted"] == 3
    assert payload["collectors"][2]["status"] == "disabled"
    assert payload["collectors"][2]["data_kinds"] == ["event"]
    assert "do-not-leak" not in status.text


class _NaiveTimestampCollector(SampleCollector):
    """検証に落ちるバッチを返すコレクタ。naive な datetime は最も多い取り違え。"""

    async def collect(self, context) -> CollectionBatch:
        return CollectionBatch(
            metrics=(
                MetricSampleInput(
                    datetime(2026, 1, 1),  # tzinfo なし
                    "HostSystem",
                    "host-1",
                    "esxi-1",
                    "example.host.temperature_c",
                    42.5,
                ),
            )
        )


class _UndeclaredKeyCollector(SampleCollector):
    async def collect(self, context) -> CollectionBatch:
        return CollectionBatch(
            metrics=(
                MetricSampleInput(
                    datetime.now(timezone.utc),
                    "HostSystem",
                    "host-1",
                    "esxi-1",
                    "example.host.humidity_pct",  # manifest に無い
                    42.5,
                ),
            )
        )


async def _run_one(plugin) -> object:
    registration = CollectorRegistration(
        plugin.manifest.id, plugin, "test", CollectorConfig(True, 300), "enabled"
    )
    async with session_scope() as session:
        vcenter = VCenter(
            id=uuid.uuid4(),
            name="validation-vc",
            host="vc.example",
            username="u",
            password="p",
        )
        session.add(vcenter)
        await session.flush()
        vcenter_id = vcenter.id
    return await run_collector_for_vcenter(
        Settings(mock_mode=True), registration, vcenter_id
    )


@pytest.mark.asyncio
async def test_validation_failure_names_the_rule_that_was_violated() -> None:
    """従来は `ValueError: collector execution failed` で、理由が分からなかった。"""
    result = await _run_one(_NaiveTimestampCollector())

    assert result.status == "failed"
    assert result.error == (
        "BatchValidationError: metric sampled_at must be timezone-aware"
    )
    async with session_scope() as session:
        state = (await session.execute(select(CollectorRunState))).scalar_one()
    assert state.error_message == result.error


@pytest.mark.asyncio
async def test_undeclared_metric_key_is_named_in_the_error() -> None:
    result = await _run_one(_UndeclaredKeyCollector())

    assert result.status == "failed"
    assert result.error == (
        "BatchValidationError: undeclared metric key: example.host.humidity_pct"
    )


@pytest.mark.asyncio
async def test_a_rejected_batch_still_persists_nothing() -> None:
    """拒否はバッチ丸ごとに及ぶ。部分保存もカーソル前進も起こらないこと。"""
    await _run_one(_NaiveTimestampCollector())

    async with session_scope() as session:
        assert (await session.execute(select(MetricSample))).scalars().all() == []
        assert (await session.execute(select(IngestionState))).scalars().all() == []


def test_manifest_survives_the_worker_round_trip() -> None:
    """ワーカーはマニフェストを JSON で返す。説明が落ちると画面から消える。"""
    from vcenter_event_assistant.plugins.wire import manifest_from_json, manifest_to_json

    manifest = stub_manifest(description="ホストの温度を集めるサンプル。")

    assert manifest_from_json(manifest_to_json(manifest)) == manifest


def test_a_manifest_without_a_description_is_still_accepted() -> None:
    """説明を知らない版のワーカーからの応答でも壊れないこと。"""
    from vcenter_event_assistant.plugins.wire import manifest_from_json, manifest_to_json

    raw = manifest_to_json(stub_manifest())
    del raw["description"]

    assert manifest_from_json(raw).description == ""
