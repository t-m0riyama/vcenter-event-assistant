"""ログのホストの表記と、インベントリのホストの moid の対応を、付ける・消す API（Issue #569 の PR B1a）。"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update

from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    Base,
    InventoryObject,
    InventorySyncState,
    LogHostLink,
    SSHConnection,
    SSHCredential,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import (
    CollectorRegistration,
    CollectorRegistry,
    set_collector_registry,
)
from vcenter_event_assistant.services import log_host_links
from vcenter_event_assistant.settings import get_settings
from vea_remote_log_collector import RemoteLogCollector

LINKS = "/api/log-hosts/links"
BOTH_DATABASES = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)


def use_config(values: object, *, status: str = "enabled") -> None:
    """ログのプラグインの適用済みの設定を差し替える。"""
    plugin = RemoteLogCollector()
    plugin_id = plugin.manifest.id
    set_collector_registry(CollectorRegistry({
        plugin_id: CollectorRegistration(
            plugin_id, plugin, "example", CollectorConfig(status == "enabled", 60, values=values), status,
        ),
        # 入っていないプラグインの設定は、プラグインも設定も持たない。
        "missing": CollectorRegistration("missing", None, "configuration", None, "failed", "not installed"),
    }))


def use_sources(*sources: dict[str, object], status: str = "enabled") -> None:
    use_config({"sources": list(sources)}, status=status)


@pytest.fixture(autouse=True)
def registry():
    set_collector_registry(CollectorRegistry({}))
    yield
    set_collector_registry(None)


async def add_vcenter(name: str = "vc-1", *, instance_uuid: str | None = "uuid-1", synced: bool = True) -> str:
    """ESXi 2 台・VM 1 台・消えた ESXi 1 台が見えている vCenter。"""
    async with session_scope() as session:
        vcenter = VCenter(name=name, host=f"{name}.example.net", username="u", password="p")
        session.add(vcenter)
        await session.flush()
        session.add(InventorySyncState(
            vcenter_id=vcenter.id, instance_uuid=instance_uuid,
            last_success_at=NOW if synced else None, last_failure_at=None if synced else NOW,
        ))
        if synced:
            for moid, kind, host, removed_at in (
                (f"host-{name}", "HostSystem", "esxi-1.example.net", None),
                ("host-other", "HostSystem", "esxi-2.example.net", None),
                ("vm-1", "VirtualMachine", "app-1", None),
                ("host-gone", "HostSystem", "esxi-9.example.net", NOW),
            ):
                session.add(InventoryObject(
                    vcenter_id=vcenter.id, moid=moid, entity_type=kind, name=host, first_seen_at=NOW,
                    removed_at=removed_at,
                ))
        return str(vcenter.id)


async def add_connection(host: str, port: int, *, purpose: str = "logs") -> str:
    async with session_scope() as session:
        credential = SSHCredential(name="鍵", private_key="private", public_key="public", purpose=purpose)
        session.add(credential)
        await session.flush()
        connection = SSHConnection(
            name=host, host=host, port=port, username="u", credential_id=credential.id, purpose=purpose,
        )
        session.add(connection)
        await session.flush()
        return str(connection.id)


async def stored_links() -> list[LogHostLink]:
    async with session_scope() as session:
        return list(await session.scalars(select(LogHostLink)))


def link_body(vcenter_id: str, **values: object) -> dict[str, object]:
    return {"vcenter_id": vcenter_id, "host": "192.0.2.11", "host_moid": "host-vc-1", **values}


def error_code(response) -> tuple[int, str | None]:
    return response.status_code, response.headers.get("X-VEA-Error-Code")


@pytest.mark.parametrize("role", ["viewer", "operator"])
async def test_only_admin_can_change_links(open_client, role):
    async with open_client(role) as client:
        assert (await client.put(LINKS, json=link_body(str(uuid4())))).status_code == 403
        assert (await client.delete(f"{LINKS}/{uuid4()}", params={"revision": str(uuid4())})).status_code == 403


@BOTH_DATABASES
async def test_create_relink_and_delete_with_audit(incident_db, client, caplog):
    """プラグイン管理が無効（既定）でも使える。変更は確定してから監査に残る。"""
    assert get_settings().plugin_management_enabled is False
    caplog.set_level(logging.INFO, logger="vcenter_event_assistant.audit")
    vcenter_id = await add_vcenter()

    response = await client.put(LINKS, json=link_body(vcenter_id, host="ESXi-A.example.net"))
    assert response.status_code == 201, response.text
    created = response.json()
    assert {key: created[key] for key in ("vcenter_id", "host", "host_moid", "host_name")} == {
        "vcenter_id": vcenter_id, "host": "ESXi-A.example.net", "host_moid": "host-vc-1",
        "host_name": "esxi-1.example.net",
    }
    assert created["created_by"] == created["updated_by"] == "test-admin"
    [row] = await stored_links()
    assert (row.host_key, row.vcenter_instance_uuid) == ("esxi-a.example.net", "uuid-1")

    response = await client.put(LINKS, json=link_body(
        vcenter_id, host="esxi-a.example.net", host_moid="host-other", revision=created["revision"],
    ))
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["id"] == created["id"] and updated["revision"] != created["revision"]
    assert (updated["host_moid"], updated["host_name"]) == ("host-other", "esxi-2.example.net")
    assert updated["created_at"] == created["created_at"]

    response = await client.delete(f"{LINKS}/{created['id']}", params={"revision": updated["revision"]})
    assert response.status_code == 204
    assert await stored_links() == []
    events = [record.getMessage() for record in caplog.records if "log_host_link" in record.getMessage()]
    assert [message.split()[1] for message in events] == [
        "event=log_host_link.created", "event=log_host_link.updated", "event=log_host_link.deleted",
    ]
    assert all("username=test-admin" in message and f"link_id={created['id']}" in message for message in events)
    assert "host_moid=host-vc-1" in events[0] and "host_moid=host-other" in events[1]


async def test_audit_is_not_written_when_the_commit_fails(client, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="vcenter_event_assistant.audit")
    vcenter_id = await add_vcenter()

    async def fail(self):
        raise RuntimeError("commit failed")

    monkeypatch.setattr("sqlalchemy.ext.asyncio.AsyncSession.commit", fail)
    with pytest.raises(RuntimeError, match="commit failed"):
        await client.put(LINKS, json=link_body(vcenter_id))
    assert "log_host_link" not in caplog.text


@BOTH_DATABASES
@pytest.mark.parametrize("moid", ["host-vc-2", "vm-1", "host-gone", "host-unknown"])
async def test_moid_must_be_a_present_host_of_the_same_vcenter(incident_db, client, moid):
    vcenter_id = await add_vcenter()
    await add_vcenter("vc-2")
    response = await client.put(LINKS, json=link_body(vcenter_id, host_moid=moid))
    assert error_code(response) == (422, "log_host_not_found")
    assert await stored_links() == []


async def test_inventory_must_have_synced_once(client):
    """失敗だけを記録した状態の行があっても、同期したことにはならない。"""
    failed = await add_vcenter(synced=False)
    never = await add_vcenter("vc-2", synced=False)
    async with session_scope() as session:
        await session.execute(delete(InventorySyncState).where(InventorySyncState.vcenter_id == UUID(never)))
    for vcenter_id in (failed, never):
        response = await client.put(LINKS, json=link_body(vcenter_id))
        assert error_code(response) == (422, "log_host_inventory_not_synced")
        assert "同期" in response.json()["detail"]


async def test_unknown_vcenter_is_404(client):
    assert error_code(await client.put(LINKS, json=link_body(str(uuid4())))) == (404, "vcenter_not_found")


@BOTH_DATABASES
async def test_same_notation_is_one_link_per_vcenter(incident_db, client):
    """大文字と小文字だけ違う表記は同じ対応。別の vCenter と、1 つの moid への別の表記は、別の対応。"""
    first, second = await add_vcenter(), await add_vcenter("vc-2")
    assert (await client.put(LINKS, json=link_body(first, host="ESXI-A"))).status_code == 201
    duplicate = await client.put(LINKS, json=link_body(first, host="esxi-a", host_moid="host-other"))
    assert error_code(duplicate) == (409, "log_host_link_exists")
    assert (await client.put(LINKS, json=link_body(second, host="esxi-a", host_moid="host-vc-2"))).status_code == 201
    # 末尾のドットはそろえない。
    assert (await client.put(LINKS, json=link_body(first, host="esxi-a."))).status_code == 201
    assert sorted((row.host, row.host_moid) for row in await stored_links()) == [
        ("ESXI-A", "host-vc-1"), ("esxi-a", "host-vc-2"), ("esxi-a.", "host-vc-1"),
    ]


@BOTH_DATABASES
async def test_stale_revision_and_missing_link(incident_db, client):
    vcenter_id = await add_vcenter()
    link = (await client.put(LINKS, json=link_body(vcenter_id))).json()
    path = f"{LINKS}/{link['id']}"
    stale = str(uuid4())
    assert error_code(await client.put(LINKS, json=link_body(vcenter_id, revision=stale))) == (
        409, "log_host_link_stale",
    )
    assert error_code(await client.delete(path, params={"revision": stale})) == (409, "log_host_link_stale")
    assert (await client.delete(path)).status_code == 422
    assert len(await stored_links()) == 1
    assert (await client.delete(path, params={"revision": link["revision"]})).status_code == 204
    assert error_code(await client.delete(path, params={"revision": link["revision"]})) == (
        404, "log_host_link_not_found",
    )
    # 消された対応を、古い revision で作り直さない。
    assert error_code(await client.put(LINKS, json=link_body(vcenter_id, revision=link["revision"]))) == (
        404, "log_host_link_not_found",
    )
    assert await stored_links() == []


@BOTH_DATABASES
async def test_revision_of_another_vcenter_does_not_relink(incident_db, client):
    """同じ表記の対応が 2 つの vCenter にあるとき、片方の revision で、もう片方の要求がその行を書き換えない。"""
    first, second = await add_vcenter(), await add_vcenter("vc-2")
    link = (await client.put(LINKS, json=link_body(first))).json()
    assert (await client.put(LINKS, json=link_body(second, host_moid="host-vc-2"))).status_code == 201
    before = sorted((str(row.vcenter_id), row.host_moid, str(row.revision)) for row in await stored_links())
    response = await client.put(LINKS, json=link_body(second, host_moid="host-other", revision=link["revision"]))
    assert error_code(response) == (409, "log_host_link_stale")
    assert sorted((str(row.vcenter_id), row.host_moid, str(row.revision)) for row in await stored_links()) == before


async def test_confirming_the_same_moid_again_refreshes_the_name_and_instance(client):
    """vCenter の作り直しの後に同じ moid を確定し直すと、名前と instance_uuid が今の値になる。"""
    vcenter_id = await add_vcenter()
    link = (await client.put(LINKS, json=link_body(vcenter_id))).json()
    async with session_scope() as session:
        await session.execute(update(InventorySyncState).values(instance_uuid="uuid-2"))
        await session.execute(
            update(InventoryObject).where(InventoryObject.moid == "host-vc-1").values(name="renamed.example.net")
        )
    response = await client.put(LINKS, json=link_body(vcenter_id, revision=link["revision"]))
    assert response.status_code == 200
    assert response.json()["revision"] != link["revision"]
    [row] = await stored_links()
    assert (row.host_name, row.vcenter_instance_uuid) == ("renamed.example.net", "uuid-2")


@pytest.mark.parametrize("instance_uuid", ["", None], ids=["empty", "null"])
async def test_missing_instance_uuid_is_stored_as_null(client, instance_uuid):
    vcenter_id = await add_vcenter(instance_uuid=instance_uuid)
    assert (await client.put(LINKS, json=link_body(vcenter_id))).status_code == 201
    [row] = await stored_links()
    assert row.vcenter_instance_uuid is None


@BOTH_DATABASES
async def test_deleting_the_vcenter_deletes_its_links(incident_db, client):
    first, second = await add_vcenter(), await add_vcenter("vc-2")
    await client.put(LINKS, json=link_body(first))
    await client.put(LINKS, json=link_body(second, host_moid="host-vc-2"))
    assert (await client.delete(f"/api/vcenters/{first}")).is_success
    assert [str(row.vcenter_id) for row in await stored_links()] == [second]


@pytest.mark.parametrize("values", [
    {"host": ""}, {"host": "a" * 513}, {"host": "esxi\x00"},
    # 小文字にすると 2 文字になり、host_key の列に入らない。
    {"host": "\u0130" * 300},
    {"host_moid": ""}, {"host_moid": "h" * 257}, {"host_moid": "host\x00"}, {"unknown": 1},
], ids=["empty-host", "long-host", "nul-host", "host-grows-in-lower-case", "empty-moid", "long-moid", "nul-moid", "extra"])
async def test_invalid_body_is_422(client, values):
    vcenter_id = await add_vcenter()
    assert (await client.put(LINKS, json=link_body(vcenter_id, **values))).status_code == 422
    assert await stored_links() == []


@BOTH_DATABASES
@pytest.mark.parametrize("status", ["enabled", "disabled"])
async def test_same_notation_on_two_ports_is_rejected(incident_db, client, status):
    """登録した SSH の接続先と、TOML に直に書いた接続先を合わせて数える。無効にした収集の設定も数える。"""
    vcenter_id = await add_vcenter()
    source = {"id": "a", "vcenter_id": vcenter_id, "product": "esxi"}
    managed = {**source, "ssh_connection_id": await add_connection("NAT.example.net", 2201)}
    body = link_body(vcenter_id, host="nat.example.net")

    use_sources(managed, {**source, "host": "nat.example.net", "port": 2202}, status=status)
    assert error_code(await client.put(LINKS, json=body)) == (422, "log_host_ambiguous")
    assert await stored_links() == []

    # 同じポートの重なりは、同じホストなので付けられる。
    use_sources(managed, {**source, "host": "nat.example.net", "port": 2201}, status=status)
    assert (await client.put(LINKS, json=body)).status_code == 201


async def test_ports_are_compared_within_the_vcenter(client):
    """ポートを省いた接続先は 22。別の vCenter の接続先は数えない。"""
    first, second = await add_vcenter(), await add_vcenter("vc-2")
    source = {"id": "a", "vcenter_id": first, "product": "esxi", "host": "192.0.2.11"}
    use_sources(source, {**source, "port": 22}, {**source, "vcenter_id": second, "port": 2222})
    link = await client.put(LINKS, json=link_body(first))
    assert link.status_code == 201
    # 付けた後に 2 つになったら、付け替えもできない。
    use_sources(source, {**source, "port": 2222})
    response = await client.put(LINKS, json=link_body(first, revision=link.json()["revision"]))
    assert error_code(response) == (422, "log_host_ambiguous")


async def test_registered_connection_wins_over_the_written_address(client):
    """登録した接続先を選んだ項目では、直に書いたホストとポートを使わない（収集と同じ）。"""
    vcenter_id = await add_vcenter()
    source = {"id": "a", "vcenter_id": vcenter_id, "product": "esxi"}
    managed = {
        **source, "ssh_connection_id": await add_connection("192.0.2.11", 2201), "host": "192.0.2.12", "port": 22,
    }
    use_sources(managed, {**source, "host": "192.0.2.11", "port": 22}, {**source, "host": "192.0.2.12", "port": 2202})
    registered = await client.put(LINKS, json=link_body(vcenter_id, host="192.0.2.11"))
    assert error_code(registered) == (422, "log_host_ambiguous")
    assert (await client.put(LINKS, json=link_body(vcenter_id, host="192.0.2.12"))).status_code == 201


async def test_diagnostic_connection_is_not_a_log_source(client):
    vcenter_id = await add_vcenter()
    source = {"id": "a", "vcenter_id": vcenter_id, "product": "esxi"}
    diagnostic = await add_connection("192.0.2.11", 2201, purpose="diagnostics")
    use_sources({**source, "ssh_connection_id": diagnostic}, {**source, "host": "192.0.2.11"})
    assert (await client.put(LINKS, json=link_body(vcenter_id))).status_code == 201


async def test_source_without_a_vcenter_counts_for_every_vcenter(client):
    first, second = await add_vcenter(), await add_vcenter("vc-2")
    source = {"id": "a", "product": "esxi", "host": "192.0.2.11"}
    use_sources({**source, "port": 2201}, *({**source, "vcenter_id": vcenter_id} for vcenter_id in (first, second)))
    for vcenter_id, moid in ((first, "host-vc-1"), (second, "host-vc-2")):
        response = await client.put(LINKS, json=link_body(vcenter_id, host_moid=moid))
        assert error_code(response) == (422, "log_host_ambiguous")


@pytest.mark.parametrize("field", [["ssh_connection_id"], {"name": "ssh_connection_id"}, True, 1],
                         ids=["list", "object", "true", "number"])
async def test_ssh_marker_that_is_not_a_field_name_is_ignored(client, field):
    """外部のプラグインの書式の誤りで、ほかの接続先の対応まで付けられなくしない。"""
    schema = {
        "type": "object", "x-vea-ssh-connection": field,
        "properties": {"vcenter_id": {"type": "string", "x-vea-widget": "vcenter"}},
    }
    vcenter_id = await add_vcenter()
    # 項目とみなすと、vCenter のログの接続先に見えて 422 になる値。
    values = {"vcenter_id": vcenter_id, "host": "192.0.2.11", "product": "vcenter"}
    plugin = SimpleNamespace(manifest=SimpleNamespace(configuration_schema=schema))
    set_collector_registry(CollectorRegistry({
        "example": CollectorRegistration("example", plugin, "example", CollectorConfig(True, 60, values=values), "enabled"),
    }))
    assert (await client.put(LINKS, json=link_body(vcenter_id))).status_code == 201


async def test_vcenter_log_host_cannot_be_linked(client):
    """vCenter（vpxd）のログには対応を付けない。登録のホストか、製品が vcenter の接続先で見分ける。"""
    vcenter_id = await add_vcenter()
    registered = await client.put(LINKS, json=link_body(vcenter_id, host="VC-1.example.net"))
    assert error_code(registered) == (422, "log_host_is_vcenter")
    use_sources({"id": "a", "vcenter_id": vcenter_id, "product": "vcenter", "host": "192.0.2.11"})
    assert error_code(await client.put(LINKS, json=link_body(vcenter_id))) == (422, "log_host_is_vcenter")


@pytest.mark.parametrize("values", [
    {}, {"sources": None}, {"sources": "text"}, {"sources": [None, 1, {}]},
    {"sources": [{"vcenter_id": "not-a-uuid", "host": "192.0.2.11", "port": 1}]},
    {"sources": [{"host": "192.0.2.11", "port": "text"}, {"host": "192.0.2.11", "port": None}]},
    {"sources": [{"host": None}, {"ssh_connection_id": "not-a-uuid"}, {"ssh_connection_id": str(uuid4())}]},
], ids=["empty", "null", "text", "not-objects", "bad-vcenter", "bad-port", "bad-connection"])
async def test_broken_disabled_config_does_not_fail_the_request(client, values):
    """無効・失敗の設定は検証されていない。集められない接続先は、無いものとして扱う。"""
    vcenter_id = await add_vcenter()
    use_config(values, status="disabled")
    assert (await client.put(LINKS, json=link_body(vcenter_id))).status_code == 201


@pytest.fixture
async def race_db(request, tmp_path, monkeypatch):
    """同時の書き込みを試す DB。メモリの SQLite は 1 つの接続を共有し、要求ごとに分かれないので、ファイルを使う。"""
    if request.param == "postgres":
        request.getfixturevalue("incident_db")
        yield
        return
    engine = db._sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.db'}")
    monkeypatch.setattr(db, "_session_factory", db.async_sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(db, "_isolated_memory_engine", None)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("race_db", "incident_db"), [("sqlite", "sqlite"), ("postgres", "postgres")], indirect=True,
    ids=["sqlite-file", "postgres"],
)
@pytest.mark.parametrize("relink", [False, True], ids=["create", "relink"])
async def test_only_one_of_two_simultaneous_writes_succeeds(incident_db, race_db, open_client, monkeypatch, relink):
    vcenter_id = await add_vcenter()
    async with open_client() as client:
        revision = {}
        if relink:
            revision = {"revision": (await client.put(LINKS, json=link_body(vcenter_id))).json()["revision"]}
        # 2 つの要求が検証を終えてから、そろって書き込む。
        barrier = asyncio.Barrier(2)
        find_host = log_host_links.find_host

        async def wait_for_both(*args):
            found = await find_host(*args)
            async with asyncio.timeout(30):
                await barrier.wait()
            return found

        monkeypatch.setattr(log_host_links, "find_host", wait_for_both)
        responses = await asyncio.gather(*[
            client.put(LINKS, json=link_body(vcenter_id, host_moid=moid, **revision))
            for moid in ("host-vc-1", "host-other")
        ])
    assert sorted(response.status_code for response in responses) == [200 if relink else 201, 409]
    winner, loser = sorted(responses, key=lambda response: response.status_code)
    assert loser.headers["X-VEA-Error-Code"] == ("log_host_link_stale" if relink else "log_host_link_exists")
    [row] = await stored_links()
    assert (row.host_moid, str(row.revision)) == (winner.json()["host_moid"], winner.json()["revision"])


@BOTH_DATABASES
async def test_vcenter_deleted_before_the_insert_is_404(incident_db, client, monkeypatch):
    vcenter_id = await add_vcenter()

    async def found_then_deleted(session, *_args):
        await session.execute(delete(VCenter).where(VCenter.id == UUID(vcenter_id)))
        return SimpleNamespace(name="esxi-1.example.net", instance_uuid="uuid-1")

    monkeypatch.setattr(log_host_links, "find_host", found_then_deleted)
    assert error_code(await client.put(LINKS, json=link_body(vcenter_id))) == (404, "vcenter_not_found")
    assert await stored_links() == []
