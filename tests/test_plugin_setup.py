"""Managed onboarding must not expose secrets, apply drafts, or advance cursors early."""

from dataclasses import replace
from uuid import UUID

import asyncssh
import pytest
from sqlalchemy import select, text

from vcenter_event_assistant_plugin_api import (
    CollectorManifest,
    SetupAction,
    SetupCheck,
    SetupResult,
    CollectionBatch,
)
from vcenter_event_assistant.db.models import CollectorPluginSetting, SSHCredential
from vcenter_event_assistant.api.routes import plugin_setup
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import (
    CollectorRegistry,
    CollectorRegistration,
    get_collector_registry,
    set_collector_registry,
)
from vcenter_event_assistant.plugins.request_files import materialize_request_files, replace_ssh_paths
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings
from vcenter_event_assistant.services.ssh_management import materialize_ssh

SCHEMA = {
    "type": "object",
    "required": ["targets"],
    "additionalProperties": False,
    "properties": {
        "targets": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "x-vea-ssh-connection": "ssh_connection_id",
                "required": ["vcenter_id", "ssh_connection_id"],
                "properties": {
                    "vcenter_id": {"type": "string", "x-vea-widget": "vcenter"},
                    "ssh_connection_id": {
                        "type": "string",
                        "x-vea-widget": "ssh-connection",
                    },
                },
            },
        }
    },
}


class ExamplePlugin:
    manifest = CollectorManifest(
        "example.setup",
        "Example setup",
        "1.0",
        configuration_schema=SCHEMA,
        setup_actions=(SetupAction("test", "接続テスト", True),),
    )
    fail_start = False

    async def start(self):
        if self.fail_start:
            raise RuntimeError("start fails")

    async def stop(self):
        pass

    async def collect(self, context):
        return CollectionBatch()

    async def setup(self, context, action):
        from pathlib import Path

        assert action == "test"
        assert context.previous_cursor is None
        target = context.config["targets"][0]
        assert Path(target["private_key_file"]).is_file()
        return SetupResult(
            (SetupCheck("example", "設定とSSH参照", True),), samples=({"value": 42},)
        )


@pytest.fixture
async def setup_enabled(monkeypatch):
    monkeypatch.setenv("VEA_PLUGIN_MANAGEMENT_ENABLED", "true")
    monkeypatch.setenv("VEA_SECRET_KEY", "setup-test-encryption-key")
    get_settings.cache_clear()
    bind_settings(get_settings())
    plugin = ExamplePlugin()
    registration = CollectorRegistration(
        plugin.manifest.id, plugin, "example", CollectorConfig(False, 60), "disabled"
    )
    set_collector_registry(CollectorRegistry({plugin.manifest.id: registration}))

    def build(settings, *, generation, db_overrides):
        cfg = db_overrides[plugin.manifest.id]
        r = replace(
            registration,
            status="enabled",
            config=CollectorConfig(True, 60, values=cfg["config_values"]),
        )
        return CollectorRegistry({r.plugin_id: r}, generation=generation)

    monkeypatch.setattr(
        "vcenter_event_assistant.api.routes.plugin_setup.build_collector_registry",
        build,
    )
    yield plugin
    set_collector_registry(None)


async def prepare(client, monkeypatch):
    vc = await client.post(
        "/api/vcenters",
        json={"name": "vc", "host": "vc.example.net", "username": "u", "password": "p"},
    )
    assert vc.status_code == 201
    key = await client.post("/api/plugins/ssh/credentials", json={"name": "test key"})
    assert key.status_code == 200
    assert "private_key" not in key.json()
    connection = await client.post(
        "/api/plugins/ssh/connections",
        json={
            "name": "esxi",
            "host": "esxi.example.net",
            "port": 22,
            "username": "reader",
            "credential_id": key.json()["id"],
        },
    )
    assert connection.status_code == 200
    c = connection.json()
    host_key = asyncssh.generate_private_key("ssh-ed25519")

    async def resolve(host, port):
        return "192.0.2.10"

    async def probe(*args, **kwargs):
        # 名前ではなく、解決して検証した IP に接続する（監査 M-3、Issue #237）。
        assert args[0] == "192.0.2.10"
        assert kwargs == {"config": None}
        return host_key

    monkeypatch.setattr(
        "vcenter_event_assistant.api.routes.ssh_setup.resolve_ssh_address", resolve
    )
    monkeypatch.setattr(asyncssh, "get_server_host_key", probe)
    return vc.json()["id"], key.json(), c


async def approve(client, c):
    root = "/api/plugins/ssh/connections/" + c["id"]
    probe = await client.post(root + "/host-key")
    assert probe.status_code == 200
    p = probe.json()
    response = await client.post(
        root + "/approve",
        json={"fingerprint": p["candidate_fingerprint"], "revision": p["revision"]},
    )
    assert response.status_code == 200
    return response.json()


async def draft(client, vc_id, c):
    body = {"targets": [{"vcenter_id": vc_id, "ssh_connection_id": c["id"]}]}
    response = await client.put(
        "/api/plugins/collectors/example.setup/draft", json={"config_values": body}
    )
    assert response.status_code == 200
    return response.json()


async def test_management_gate(client):
    for path in [
        "/api/plugins/ssh/credentials",
        "/api/plugins/ssh/connections",
        "/api/plugins/collectors/example.setup/configuration",
    ]:
        assert (await client.get(path)).status_code == 404


async def test_key_requires_encryption_and_rejects_invalid_key(
    client, setup_enabled, monkeypatch
):
    monkeypatch.delenv("VEA_SECRET_KEY")
    get_settings.cache_clear()
    bind_settings(get_settings())
    response = await client.post("/api/plugins/ssh/credentials", json={"name": "key"})
    assert response.status_code == 422
    monkeypatch.setenv("VEA_SECRET_KEY", "setup-test-encryption-key")
    get_settings.cache_clear()
    bind_settings(get_settings())
    response = await client.post(
        "/api/plugins/ssh/credentials",
        json={"name": "key", "private_key": "SECRET-invalid-key"},
    )
    assert response.status_code == 422
    assert "SECRET-invalid-key" not in response.text
    # FastAPI's default validation response echoes input for an invalid type.
    response = await client.post(
        "/api/plugins/ssh/credentials",
        json={"name": "key", "private_key": ["SECRET-invalid-key"]},
    )
    assert response.status_code == 422
    assert "SECRET-invalid-key" not in response.text


async def test_key_encrypted_no_private_response_and_delete_in_use(
    client, setup_enabled, monkeypatch
):
    vc, key, c = await prepare(client, monkeypatch)
    assert "private" not in (await client.get("/api/plugins/ssh/credentials")).text
    async with session_scope(settings=get_settings()) as session:
        stored = await session.scalar(text("SELECT private_key FROM ssh_credentials"))
        assert stored.startswith("enc:") and "PRIVATE KEY" not in stored
        decrypted = await session.scalar(select(SSHCredential.private_key))
        assert "PRIVATE KEY" in decrypted
        parsed = asyncssh.import_private_key(decrypted)
        assert parsed.get_algorithm() == "ssh-rsa"
    assert (
        await client.delete("/api/plugins/ssh/credentials/" + key["id"])
    ).status_code == 409


async def test_host_key_revision_approval_and_reapproval(
    client, setup_enabled, monkeypatch
):
    vc, key, c = await prepare(client, monkeypatch)
    root = "/api/plugins/ssh/connections/" + c["id"]
    first = (await client.post(root + "/host-key")).json()
    assert not first["approved"]
    await client.post(root + "/host-key")
    assert (
        await client.post(
            root + "/approve",
            json={
                "fingerprint": first["candidate_fingerprint"],
                "revision": first["revision"],
            },
        )
    ).status_code == 409
    await approve(client, c)
    changed = await client.put(
        root,
        json={
            "name": "esxi",
            "host": "other.example.net",
            "username": "reader",
            "credential_id": key["id"],
        },
    )
    assert changed.status_code == 200 and not changed.json()["approved"]


async def test_draft_testing_and_atomic_apply(client, setup_enabled, monkeypatch):
    vc, key, c = await prepare(client, monkeypatch)
    d = await draft(client, vc, c)
    base = "/api/plugins/collectors/example.setup/draft"
    assert get_collector_registry().get("example.setup").status == "disabled"
    assert (
        await client.post(base + "/actions/test", json={"revision": d["revision"]})
    ).status_code == 422
    await approve(client, c)
    assert (
        await client.post(base + "/apply", json={"revision": d["revision"]})
    ).status_code == 422
    result = await client.post(base + "/actions/test", json={"revision": d["revision"]})
    assert result.status_code == 200 and result.json()["ok"]
    assert result.json()["samples"] == [{"value": 42}]
    previous = get_collector_registry()
    with monkeypatch.context() as patch:
        build = plugin_setup.build_collector_registry

        def discovery_failed(*args, **kwargs):
            candidate = build(*args, **kwargs)
            registrations = dict(candidate.registrations)
            registrations["discovery"] = CollectorRegistration(
                "discovery", None, "discovery", None, "failed", "service unavailable",
            )
            return CollectorRegistry(registrations, generation=candidate.generation)

        patch.setenv("VEA_PLUGIN_SERVICE_SOCKET_DIR", "/sockets")
        patch.setattr(
            "vcenter_event_assistant.api.routes.plugin_setup.build_collector_registry",
            discovery_failed,
        )
        get_settings.cache_clear()
        assert (
            await client.post(base + "/apply", json={"revision": d["revision"]})
        ).status_code == 503
        assert get_collector_registry() is previous
    get_settings.cache_clear()
    assert (
        await client.post(base + "/apply", json={"revision": d["revision"]})
    ).status_code == 200
    assert get_collector_registry().get("example.setup").status == "enabled"
    async with session_scope(settings=get_settings()) as session:
        applied = await session.get(CollectorPluginSetting, "example.setup")
        assert applied.configuration_managed and applied.enabled
        assert "private_key_file" not in json_dumps(applied.config_values)
    croot = "/api/plugins/ssh/connections/" + c["id"]
    edit = await client.put(
        croot,
        json={
            "name": "different",
            "host": "other.example.net",
            "username": "reader",
            "credential_id": key["id"],
        },
    )
    assert edit.status_code == 409
    new = await client.put(
        "/api/plugins/collectors/example.setup/draft",
        json={"config_values": {"targets": []}, "revision": d["revision"]},
    )
    assert new.json()["tests"] == {}
    assert get_collector_registry().get("example.setup").config.values["targets"]
    # Restart reads only applied settings, even after an unfinished draft changes.
    from vcenter_event_assistant.services.plugin_settings import load_collector_db_overrides

    async with session_scope(settings=get_settings()) as session:
        restored = (await load_collector_db_overrides(session))["example.setup"]
        assert restored["replace_config"] and restored["config_values"]["targets"]


def json_dumps(value):
    import json

    return json.dumps(value)


async def test_test_invalidated_by_reference_revision(
    client, setup_enabled, monkeypatch
):
    vc, key, c = await prepare(client, monkeypatch)
    c = await approve(client, c)
    d = await draft(client, vc, c)
    base = "/api/plugins/collectors/example.setup/draft"
    await client.post(base + "/actions/test", json={"revision": d["revision"]})
    await client.post("/api/plugins/ssh/connections/" + c["id"] + "/host-key")
    assert (
        await client.post(base + "/apply", json={"revision": d["revision"]})
    ).status_code == 422


async def test_failed_candidate_keeps_database_and_active_registry(
    client, setup_enabled, monkeypatch
):
    vc, key, c = await prepare(client, monkeypatch)
    await approve(client, c)
    d = await draft(client, vc, c)
    base = "/api/plugins/collectors/example.setup/draft"
    await client.post(base + "/actions/test", json={"revision": d["revision"]})
    setup_enabled.fail_start = True
    assert (
        await client.post(base + "/apply", json={"revision": d["revision"]})
    ).status_code == 422
    assert get_collector_registry().get("example.setup").status == "disabled"
    async with session_scope(settings=get_settings()) as session:
        assert await session.get(CollectorPluginSetting, "example.setup") is None


async def test_secret_file_cleanup_on_error_and_mode(
    client, setup_enabled, monkeypatch
):
    from pathlib import Path
    import stat

    vc, key, c = await prepare(client, monkeypatch)
    await approve(client, c)
    d = await draft(client, vc, c)
    file_path = None
    with pytest.raises(RuntimeError):
        async with materialize_ssh(
            get_settings(), d["config_values"], SCHEMA, UUID(vc)
        ) as resolved:
            file_path = Path(resolved["targets"][0]["private_key_file"])
            assert stat.S_IMODE(file_path.stat().st_mode) == 0o400
            assert file_path.read_text().startswith("-----BEGIN OPENSSH PRIVATE KEY")
            raise RuntimeError("test failure")
    assert not file_path.exists()

    worker_files = {}
    async with materialize_ssh(
        get_settings(), d["config_values"], SCHEMA, UUID(vc), worker_files=worker_files,
    ) as resolved:
        target = resolved["targets"][0]
        assert not Path(target["private_key_file"]).exists()
        assert not Path(target["known_hosts_file"]).exists()
        with materialize_request_files(worker_files) as paths:
            worker_target = replace_ssh_paths(resolved, paths)["targets"][0]
            worker_key = Path(worker_target["private_key_file"])
            assert stat.S_IMODE(worker_key.stat().st_mode) == 0o400
            assert worker_key.read_text().startswith("-----BEGIN OPENSSH PRIVATE KEY")
            assert "ssh-" in Path(worker_target["known_hosts_file"]).read_text()
        assert not worker_key.exists()


def test_unsupported_definition_does_not_break_manifest():
    from vcenter_event_assistant.services.plugin_configuration import schema_error

    assert schema_error(
        {"type": "object", "properties": {"a": {"$ref": "https://example.net/schema"}}}
    )
    assert schema_error({"type": "object", "additionalProperties": {"type": "string"}})


async def test_database_failure_keeps_existing_configuration(
    client, setup_enabled, monkeypatch
):
    from sqlalchemy.ext.asyncio import AsyncSession

    vc, key, c = await prepare(client, monkeypatch)
    await approve(client, c)
    d = await draft(client, vc, c)
    base = "/api/plugins/collectors/example.setup/draft"
    await client.post(base + "/actions/test", json={"revision": d["revision"]})
    original = AsyncSession.commit

    async def fail_commit(self):
        if any(isinstance(row, CollectorPluginSetting) for row in self.new):
            raise RuntimeError("DB unavailable")
        await original(self)

    monkeypatch.setattr(AsyncSession, "commit", fail_commit)
    assert (
        await client.post(base + "/apply", json={"revision": d["revision"]})
    ).status_code == 500
    assert get_collector_registry().get("example.setup").status == "disabled"
    async with session_scope(settings=get_settings()) as session:
        assert await session.get(CollectorPluginSetting, "example.setup") is None


async def test_empty_draft_replaces_toml_instead_of_restoring_old_fields(setup_enabled):
    from vcenter_event_assistant.plugins.config import (
        apply_collector_database_overrides,
    )

    assert (
        apply_collector_database_overrides(
            {"config": {"old": "old"}}, {"replace_config": True, "config_values": {}}
        )["config"]
        == {}
    )


async def test_ssh_ip_validation_accepts_appliance_networks_but_not_metadata():
    from fastapi import HTTPException
    from vcenter_event_assistant.api.routes.ssh_setup import validate_host

    assert validate_host("192.168.10.20", get_settings()) == "192.168.10.20"
    for host in ["127.0.0.1", "169.254.169.254", "::1", "0.0.0.0", "::ffff:127.0.0.1", "fd00:ec2::254"]:
        with pytest.raises(HTTPException):
            validate_host(host, get_settings())


async def test_probe_rejects_a_name_that_resolves_to_loopback(client, setup_enabled, monkeypatch):
    # 監査 M-3（Issue #237）。登録時は名前を解決しないので、接続の直前に解決して検証する。
    import socket

    from vcenter_event_assistant_plugin_api import network

    vc, key, c = await prepare(client, monkeypatch)
    # prepare が差し替えた名前解決を本物に戻し、その下の getaddrinfo だけを差し替える。
    monkeypatch.setattr(
        "vcenter_event_assistant.api.routes.ssh_setup.resolve_ssh_address",
        network.resolve_ssh_address,
    )
    probed = []

    async def getaddrinfo(host, port):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    async def probe(*args, **kwargs):
        probed.append(args)

    monkeypatch.setattr(network, "_getaddrinfo", getaddrinfo)
    monkeypatch.setattr(asyncssh, "get_server_host_key", probe)
    response = await client.post("/api/plugins/ssh/connections/" + c["id"] + "/host-key")
    assert response.status_code == 422
    assert probed == []


def _restrict_ports(monkeypatch, value):
    monkeypatch.setenv("VEA_SSH_ALLOWED_PORTS", value)
    get_settings.cache_clear()
    bind_settings(get_settings())


async def test_allowed_ports_apply_to_registration_probe_and_worker(
    client, setup_enabled, monkeypatch
):
    vc, key, c = await prepare(client, monkeypatch)
    await approve(client, c)
    d = await draft(client, vc, c)
    _restrict_ports(monkeypatch, "2222")
    body = {"name": "esxi", "host": "esxi.example.net", "username": "reader", "credential_id": key["id"]}
    created = await client.post("/api/plugins/ssh/connections", json={**body, "port": 22})
    assert created.status_code == 422
    assert (await client.post("/api/plugins/ssh/connections", json={**body, "port": 2222})).status_code == 200
    # 設定を後から絞ったとき、登録済みの接続先にも効く。
    assert (await client.post("/api/plugins/ssh/connections/" + c["id"] + "/host-key")).status_code == 422
    with pytest.raises(ValueError):
        async with materialize_ssh(get_settings(), d["config_values"], SCHEMA, UUID(vc)):
            pass
    _restrict_ports(monkeypatch, "")
    async with materialize_ssh(get_settings(), d["config_values"], SCHEMA, UUID(vc)):
        pass


async def test_uploaded_key_public_download_and_unused_delete(client, setup_enabled):
    key = asyncssh.generate_private_key("ssh-ed25519")
    private = key.export_private_key().decode()
    response = await client.post(
        "/api/plugins/ssh/credentials",
        json={"name": "uploaded", "private_key": private},
    )
    assert response.status_code == 200 and private not in response.text
    identifier = response.json()["id"]
    public = await client.get(
        "/api/plugins/ssh/credentials/" + identifier + "/public-key"
    )
    assert public.json()["public_key"] == key.export_public_key().decode()
    assert (
        await client.delete("/api/plugins/ssh/credentials/" + identifier)
    ).status_code == 200
    assert (
        await client.get("/api/plugins/ssh/credentials/" + identifier + "/public-key")
    ).status_code == 404


async def test_schema_validation_and_stale_draft_revision(client, setup_enabled):
    base = "/api/plugins/collectors/example.setup/draft"
    saved = await client.put(base, json={"config_values": {"targets": []}})
    assert (await client.post(base + "/validate")).status_code == 422
    changed = await client.put(
        base, json={"config_values": {}, "revision": saved.json()["revision"]}
    )
    assert changed.status_code == 200
    assert (
        await client.put(
            base, json={"config_values": {}, "revision": saved.json()["revision"]}
        )
    ).status_code == 409


@pytest.mark.parametrize("connection_value", [None, ""])
async def test_setup_rejects_unselected_ssh_connection_before_worker(
    client, setup_enabled, monkeypatch, connection_value
):
    vc, key, c = await prepare(client, monkeypatch)
    values = {"targets": [{"vcenter_id": vc}]}
    if connection_value is not None:
        values["targets"][0]["ssh_connection_id"] = connection_value
    base = "/api/plugins/collectors/example.setup/draft"
    d = (await client.put(base, json={"config_values": values})).json()
    response = await client.post(base + "/actions/test", json={"revision": d["revision"]})
    assert response.status_code == 422
    assert "SSH接続先を選択" in response.json()["detail"]
    assert (await client.post(base + "/validate")).status_code == 422
    async with session_scope(settings=get_settings()) as session:
        assert await session.get(CollectorPluginSetting, "example.setup") is None


async def test_remote_log_schema_resolves_connection_into_worker_context(
    client, setup_enabled, monkeypatch
):
    from pathlib import Path
    from vea_remote_log_collector import RemoteLogCollector
    from vcenter_event_assistant.plugins.wire import context_to_json
    from vcenter_event_assistant.services.plugin_configuration import validate_values

    schema = RemoteLogCollector.manifest.configuration_schema
    setup_enabled.manifest = replace(setup_enabled.manifest, configuration_schema=schema)
    vc, key, c = await prepare(client, monkeypatch)
    await approve(client, c)
    source = {
        "id": "source-1", "vcenter_id": vc, "product": "esxi",
        "inventory_host": c["host"], "ssh_connection_id": c["id"],
    }
    with pytest.raises(ValueError):
        validate_values({"sources": [{**source, "ssh_connection_id": ""}]}, schema)

    paths = []

    async def inspect_setup(context, action):
        # Inspect exactly the payload used by the remote worker transport.
        resolved = context_to_json(context)["config"]["sources"][0]
        assert resolved["host"] == c["host"]
        assert resolved["port"] == c["port"]
        assert resolved["username"] == c["username"]
        for field in ("private_key_file", "known_hosts_file"):
            path = Path(resolved[field])
            assert path.is_file()
            paths.append(path)
        return SetupResult((SetupCheck("ssh", "SSH接続情報", True),))

    monkeypatch.setattr(setup_enabled, "setup", inspect_setup)
    base = "/api/plugins/collectors/example.setup/draft"
    d = (await client.put(base, json={"config_values": {"sources": [source]}})).json()
    result = await client.post(base + "/actions/test", json={"revision": d["revision"]})
    assert result.status_code == 200 and result.json()["ok"]
    assert paths and all(not path.exists() for path in paths)
    saved = (await client.get("/api/plugins/collectors/example.setup/configuration")).json()
    assert saved["draft"]["config_values"] == {"sources": [source]}


async def test_optional_log_kinds_pass_draft_test_preview_and_apply(client, setup_enabled, monkeypatch):
    """vobd と fdm を選んだ設定が、書式の検証・下書き・接続テスト・試し読み・適用を通る（Issue #569）。"""
    from contextlib import asynccontextmanager
    import vea_remote_log_collector as remote_logs
    from vcenter_event_assistant.services.plugin_configuration import schema_error, validate_values

    collector = remote_logs.RemoteLogCollector()
    schema = collector.manifest.configuration_schema
    assert schema_error(schema) is None
    setup_enabled.manifest = replace(
        setup_enabled.manifest, configuration_schema=schema, setup_actions=collector.manifest.setup_actions,
    )
    monkeypatch.setattr(setup_enabled, "setup", collector.setup)
    log = b"2026-12-01T01:00:00Z In(166) line\n"

    class Reader:
        async def command(self, script):
            # fdm.log だけが無いホスト。
            return b"" if "fdm.log" in script else str(len(log)).encode()

        async def read(self, path, offset, length):
            return log[offset:offset + length]

    @asynccontextmanager
    async def open_reader(source):
        yield Reader()

    monkeypatch.setattr(remote_logs, "open_reader", open_reader)
    vc, _, c = await prepare(client, monkeypatch)
    await approve(client, c)
    source = {
        "id": "source-1", "vcenter_id": vc, "product": "esxi", "inventory_host": c["host"],
        "ssh_connection_id": c["id"], "collect_vobd": True, "collect_fdm": True,
    }
    with pytest.raises(ValueError, match="collect_fdm"):
        validate_values({"sources": [{**source, "collect_fdm": "false"}]}, schema)
    base = "/api/plugins/collectors/example.setup/draft"
    d = (await client.put(base, json={"config_values": {"sources": [source]}})).json()
    assert (await client.post(base + "/validate")).status_code == 200
    tested = (await client.post(base + "/actions/test_connection", json={"revision": d["revision"]})).json()
    assert tested["ok"], tested
    assert [warning for warning in tested["warnings"] if "fdm.log がありません" in warning]
    preview = (await client.post(base + "/actions/preview", json={"revision": d["revision"]})).json()
    assert [sample["log_kind"] for sample in preview["samples"]] == ["vmkernel", "hostd", "vpxa", "vobd"]
    applied = await client.post(base + "/apply", json={"revision": d["revision"]})
    assert applied.status_code == 200, applied.text
    assert get_collector_registry().get("example.setup").config.values["sources"] == [source]


async def test_tests_of_another_plugin_version_are_not_returned(client, setup_enabled, monkeypatch):
    """プラグインの版が上がったら、値を変えていない下書きでも、テストからやり直せる（Issue #569）。"""
    vc, _, c = await prepare(client, monkeypatch)
    await approve(client, c)
    d = await draft(client, vc, c)
    base = "/api/plugins/collectors/example.setup"
    run = {"revision": d["revision"]}
    assert (await client.post(base + "/draft/actions/test", json=run)).json()["draft"]["tests"]["test"]["ok"]
    assert (await client.post(base + "/draft/apply", json=run)).status_code == 200

    setup_enabled.manifest = replace(setup_enabled.manifest, version="1.1")
    assert (await client.get(base + "/configuration")).json()["draft"]["tests"] == {}
    assert (await draft(client, vc, c)) == {**d, "tests": {}}
    # 無効にした収集を有効へ戻すときは、やり直す場所を文で案内する。
    refused = await client.patch(base, json={"enabled": True})
    assert refused.status_code == 422
    assert "「設定を始める」" in refused.json()["detail"]
    tested = (await client.post(base + "/draft/actions/test", json=run)).json()
    assert tested["draft"]["tests"]["test"]["ok"]
    assert (await client.post(base + "/draft/apply", json=run)).status_code == 200
    assert (await client.patch(base, json={"enabled": True})).status_code == 200


@pytest.mark.parametrize(("hosts", "omitted"), [(1, 0), (5, 10)], ids=["all-shown", "over-the-limit"])
async def test_preview_is_shared_between_vcenters(client, setup_enabled, monkeypatch, hosts, omitted):
    """vCenter ごとの見本を合わせて 20 件に切るときも、接続先と種類ごとに配る（Issue #569）。"""
    vc, _, c = await prepare(client, monkeypatch)
    await approve(client, c)
    second = await client.post(
        "/api/vcenters", json={"name": "vc-b", "host": "vc-b.example.net", "username": "u", "password": "p"},
    )

    async def preview(context, action):
        kinds = [(f"{context.target.name}-{n}", kind) for n in range(hosts) for kind in ("vmkernel", "vobd", "fdm")]
        rows = [{"host": h, "log_kind": k, "n": n} for h, k in kinds for n in range(18 if k == "vmkernel" else 1)]
        # プラグインは、自分の分を 20 件に収めて、どの種類も出す。
        rows = [row for row in rows if hosts == 1 or row["n"] == 0]
        return SetupResult((SetupCheck("a", "a", True),), samples=tuple(rows))

    monkeypatch.setattr(setup_enabled, "setup", preview)
    targets = [{"vcenter_id": i, "ssh_connection_id": c["id"]} for i in (vc, second.json()["id"])]
    base = "/api/plugins/collectors/example.setup/draft"
    d = (await client.put(base, json={"config_values": {"targets": targets}})).json()
    result = (await client.post(base + "/actions/test", json={"revision": d["revision"]})).json()
    shown = [(row["host"], row["log_kind"]) for row in result["samples"]]
    assert len(shown) == 20
    assert len(set(shown)) == hosts * 6 - omitted
    if omitted:
        [warning] = result["warnings"]
        assert warning.count(" / vc") == omitted
    else:
        assert not result["warnings"]
        assert shown.count(("vc-0", "vmkernel")) == shown.count(("vc-b-0", "vmkernel")) == 8
        assert shown == sorted(shown, key=shown.index)


async def test_legacy_external_ssh_files_do_not_require_managed_reference():
    from vcenter_event_assistant.services.plugin_configuration import validate_values
    from vea_remote_log_collector import RemoteLogCollector

    legacy = {"sources": [{
        "id": "legacy-source", "vcenter_id": "unused", "product": "esxi",
        "host": "esxi.example.net", "username": "reader",
        "private_key_file": "/mounted/key", "known_hosts_file": "/mounted/known_hosts",
    }]}
    async with materialize_ssh(
        get_settings(), legacy, RemoteLogCollector.manifest.configuration_schema
    ) as resolved:
        assert resolved == legacy
    with pytest.raises(ValueError, match="登録済みのSSH接続先"):
        async with materialize_ssh(
            get_settings(), legacy, RemoteLogCollector.manifest.configuration_schema, worker_files={},
        ):
            pytest.fail("isolated workers require a managed SSH connection")
    with pytest.raises(ValueError, match="登録済みのSSH接続先"):
        validate_values(legacy, RemoteLogCollector.manifest.configuration_schema, allow_legacy_ssh=False)


async def test_secret_files_removed_after_timeout(client, setup_enabled, monkeypatch):
    import asyncio
    from pathlib import Path

    vc, key, c = await prepare(client, monkeypatch)
    await approve(client, c)
    d = await draft(client, vc, c)
    path = None
    with pytest.raises(TimeoutError):
        async with materialize_ssh(
            get_settings(), d["config_values"], SCHEMA, UUID(vc)
        ) as resolved:
            path = Path(resolved["targets"][0]["private_key_file"])
            async with asyncio.timeout(0.01):
                await asyncio.Event().wait()
    assert path is not None and not path.exists()


def test_startup_cleans_abandoned_files_without_touching_other_processes(
    tmp_path, monkeypatch
):
    import os
    from vcenter_event_assistant.services.ssh_management import cleanup_stale_ssh_files

    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    current = tmp_path / f"vea-ssh-{os.getpid()}"
    abandoned = tmp_path / "vea-ssh-99999999"
    live = tmp_path / "vea-ssh-99999998"
    for path in (current, abandoned, live):
        path.mkdir()
        (path / "secret.key").write_text("test private material")

    def process_probe(pid, signal):
        if pid == 99999999:
            raise ProcessLookupError()

    monkeypatch.setattr(os, "kill", process_probe)
    cleanup_stale_ssh_files()
    assert not current.exists() and not abandoned.exists()
    assert (live / "secret.key").exists()


@pytest.mark.parametrize("purpose_mismatch", ["connection", "credential"])
async def test_diagnostic_ssh_rejected_by_collector_entry_points(
    client, setup_enabled, monkeypatch, purpose_mismatch, caplog,
):
    """用途の相違は承認済みの SSH 接続先でも、収集と設定の各入口で拒否する。"""
    from vcenter_event_assistant.db.models import PluginConfigurationDraft, SSHConnection
    from vcenter_event_assistant.plugins.runtime import run_collector_for_vcenter
    from vcenter_event_assistant.services.plugin_configuration import run_setup

    vc_id, key, connection = await prepare(client, monkeypatch)
    connection = await approve(client, connection)
    base = "/api/plugins/collectors/example.setup/draft"
    saved = await draft(client, vc_id, connection)
    revision = {"revision": saved["revision"]}
    config = saved["config_values"]

    # 同じログ収集設定で、先に接続テストと適用、有効化を通す。
    assert (await client.post(base + "/validate")).status_code == 200
    assert (await client.post(base + "/actions/test", json=revision)).json()["ok"]
    assert (await client.post(base + "/apply", json=revision)).status_code == 200
    collector = "/api/plugins/collectors/example.setup"
    assert (await client.patch(collector, json={"enabled": True})).status_code == 200
    current = get_collector_registry().get("example.setup")
    assert (await run_collector_for_vcenter(get_settings(), current, UUID(vc_id))).status == "ok"
    assert (await client.patch(collector, json={"enabled": False})).status_code == 200

    async with session_scope() as session:
        setting = await session.get(PluginConfigurationDraft, "example.setup")
        assert setting.tests["test"]["ok"]
        ssh = await session.get(SSHConnection, UUID(connection["id"]))
        if purpose_mismatch == "connection":
            ssh.purpose = "diagnostics"
        else:
            credential = await session.get(SSHCredential, UUID(key["id"]))
            credential.purpose = "diagnostics"

    for action, payload in (
        ("/validate", None), ("/actions/test", revision), ("/apply", revision),
    ):
        error = await client.post(base + action, json=payload)
        assert error.status_code == 422, error.text
        assert "SSH接続先" in error.text
    enabled = await client.patch(collector, json={"enabled": True})
    assert enabled.status_code == 422 and "SSH接続先" in enabled.text
    with pytest.raises(ValueError, match="SSH接続先"):
        await run_setup(get_settings(), current, config, "test")
    collected = await run_collector_for_vcenter(get_settings(), current, UUID(vc_id))
    assert collected.status == "failed" and "SSH接続先" in caplog.text
