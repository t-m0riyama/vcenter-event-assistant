"""ログのホストの表記と、インベントリのホストの moid の対応（Issue #569）。

決まりは ``docs/plans/2026-12-29-log-kinds-and-host-moid.md`` の 2.3。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from sqlite3 import SQLITE_CONSTRAINT_FOREIGNKEY, SQLITE_CONSTRAINT_UNIQUE
from uuid import UUID, uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.constraints import is_constraint
from vcenter_event_assistant.db.models import (
    InventoryObject,
    InventorySyncState,
    LogHostLink,
    SSHConnection,
    VCenter,
)
from vcenter_event_assistant.plugins.registry import get_collector_registry

_DEFAULT_SSH_PORT = 22


class LogHostLinkError(Exception):
    """対応を変えられない理由。``code`` は応答の ``X-VEA-Error-Code``。"""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class LogSource:
    """適用済みの収集の設定にある、SSH の接続先の 1 件。``vcenter_id`` が None なら、すべての vCenter で集める。"""

    vcenter_id: UUID | None
    host: str
    port: int
    product: str | None


@dataclass(frozen=True, slots=True)
class InventoryHost:
    name: str
    instance_uuid: str | None


def host_key(host: str) -> str:
    """一意の判定と照合に使う値。末尾のドットや IP の書き方はそろえない。"""
    return host.lower()


def _properties(schema: Mapping) -> Iterator[tuple[str, Mapping]]:
    """書式の項目。外部のプラグインの書式は検査の前のことがあるので、辞書でないものは飛ばす。"""
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        yield from ((name, child) for name, child in properties.items() if isinstance(child, Mapping))


def _source_items(value: object, schema: object) -> Iterator[tuple[Mapping, Mapping]]:
    """書式で SSH の接続先と宣言された項目を、値と書式の組で返す。値は検証の前のことがある。"""
    if not isinstance(schema, Mapping):
        return
    if isinstance(value, Mapping):
        # 値は項目の名前。外部のプラグインの書式は検査の前のことがあるので、文字列でなければ宣言とみなさない。
        field = schema.get("x-vea-ssh-connection")
        if field and isinstance(field, str):
            yield value, schema
        for name, child in _properties(schema):
            if name in value:
                yield from _source_items(value[name], child)
    elif isinstance(value, list):
        for item in value:
            yield from _source_items(item, schema.get("items"))


def _uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _configured_items() -> Iterator[tuple[Mapping, Mapping]]:
    # 過去のログが残っているので、無効にした収集の設定も数える。
    for registration in get_collector_registry().registrations.values():
        if registration.plugin is not None and registration.config is not None:
            yield from _source_items(registration.config.values, registration.plugin.manifest.configuration_schema)


async def configured_log_sources(session: AsyncSession) -> list[LogSource]:
    """適用済みの設定の接続先。登録した SSH の接続先と、TOML に直に書いた接続先の両方を読む。

    無効・失敗の設定は検証されていないことがある。値が壊れていて集められない接続先は、無いものとして扱う。
    """
    items = [(value, schema, value.get(schema["x-vea-ssh-connection"])) for value, schema in _configured_items()]
    identifiers = {identifier for *_, reference in items if reference and (identifier := _uuid(reference))}
    rows = await session.execute(
        select(SSHConnection.id, SSHConnection.host, SSHConnection.port).where(
            SSHConnection.id.in_(identifiers), SSHConnection.purpose == "logs",
        )
    )
    connections = {identifier: (host, port) for identifier, host, port in rows}

    sources = []
    for value, schema, reference in items:
        field = next((name for name, child in _properties(schema) if child.get("x-vea-widget") == "vcenter"), None)
        raw_vcenter = value.get(field) if field else None
        vcenter_id = _uuid(raw_vcenter) if raw_vcenter else None
        if raw_vcenter and vcenter_id is None:
            continue
        # 登録した接続先があれば、収集と同じく、設定に直に書いたホストより優先する（``materialize_ssh``）。
        if reference:
            address = connections.get(_uuid(reference))
        else:
            address = (value.get("host"), value.get("port", _DEFAULT_SSH_PORT))
        if address is None or not address[0]:
            continue
        try:
            port = int(address[1])
        except (TypeError, ValueError, OverflowError):
            continue
        product = value.get("product")
        sources.append(LogSource(vcenter_id, str(address[0]), port, str(product) if product else None))
    return sources


async def _check_notation(session: AsyncSession, vcenter_id: UUID, key: str) -> None:
    """その表記のログが、1 台の ESXi のものだと言えるかを確かめる。"""
    vcenter_host = await session.scalar(select(VCenter.host).where(VCenter.id == vcenter_id))
    if vcenter_host is None:
        raise _vcenter_not_found()
    sources = [
        source for source in await configured_log_sources(session)
        if source.vcenter_id in (None, vcenter_id) and host_key(source.host) == key
    ]
    if len({source.port for source in sources}) > 1:
        raise LogHostLinkError(
            422, "log_host_ambiguous",
            "同じホストの表記で、ポートの違う接続先が 2 つ以上あります。どちらのログかを見分けられないため、対応を付けられません。",
        )
    if host_key(vcenter_host) == key or any(source.product == "vcenter" for source in sources):
        raise LogHostLinkError(422, "log_host_is_vcenter", "vCenter のログには、ホストの対応を付けられません。")


async def find_host(session: AsyncSession, vcenter_id: UUID, moid: str) -> InventoryHost:
    """今見えているホストの名前と、vCenter の ``instance_uuid``。

    1 つの文で読む。分けて読むと、間に vCenter の入れ替わりが記録されたとき、前の moid と新しい ``instance_uuid`` を
    組にしてしまう。
    """
    row = (
        await session.execute(
            select(InventoryObject.name, InventorySyncState.instance_uuid)
            .join(InventorySyncState, InventorySyncState.vcenter_id == InventoryObject.vcenter_id)
            .where(
                InventoryObject.vcenter_id == vcenter_id,
                InventoryObject.moid == moid,
                InventoryObject.entity_type == "HostSystem",
                InventoryObject.removed_at.is_(None),
                InventorySyncState.last_success_at.is_not(None),
            )
        )
    ).one_or_none()
    if row is not None:
        return InventoryHost(row.name, row.instance_uuid or None)
    if await session.scalar(
        select(InventorySyncState.last_success_at).where(InventorySyncState.vcenter_id == vcenter_id)
    ) is None:
        raise LogHostLinkError(
            422, "log_host_inventory_not_synced",
            "この vCenter のインベントリがまだ同期されていません。同期が終わってから、もう一度選んでください。",
        )
    raise LogHostLinkError(
        422, "log_host_not_found", "選んだ ESXi ホストが、この vCenter のインベントリに見つかりません。",
    )


async def save_link(
    session: AsyncSession, *, vcenter_id: UUID, host: str, host_moid: str, revision: UUID | None, actor: str,
) -> LogHostLink:
    """対応を作る（``revision`` が None）か、付け替える。確定は呼び出し元が行う。

    同じ moid への付け替えでも、名前と ``instance_uuid`` を今の値にする（vCenter の作り直しの後の確定し直し）。
    """
    key = host_key(host)
    await _check_notation(session, vcenter_id, key)
    found = await find_host(session, vcenter_id, host_moid)
    now = utcnow()
    values = {
        "host": host, "host_moid": host_moid, "host_name": found.name,
        "vcenter_instance_uuid": found.instance_uuid, "updated_by": actor, "updated_at": now,
    }
    if revision is None:
        return await _insert(
            session, LogHostLink(vcenter_id=vcenter_id, host_key=key, created_by=actor, created_at=now, **values),
        )
    same_host = (LogHostLink.vcenter_id == vcenter_id, LogHostLink.host_key == key)
    # revision の照合と書き込みを 1 つの文にして、同時に届いた変更を見分ける。
    link = await session.scalar(
        update(LogHostLink).where(*same_host, LogHostLink.revision == revision)
        .values(**values, revision=uuid4()).returning(LogHostLink)
    )
    if link is None:
        raise await _not_written(session, *same_host)
    return link


async def _insert(session: AsyncSession, link: LogHostLink) -> LogHostLink:
    session.add(link)
    try:
        await session.flush()
    except IntegrityError as exc:
        if is_constraint(exc, "23505", SQLITE_CONSTRAINT_UNIQUE):
            raise LogHostLinkError(
                409, "log_host_link_exists", "このホストの表記には、対応がすでにあります。読み直してください。",
            ) from None
        if is_constraint(exc, "23503", SQLITE_CONSTRAINT_FOREIGNKEY):
            raise _vcenter_not_found() from None
        raise
    return link


async def delete_link(session: AsyncSession, identifier: UUID, revision: UUID) -> LogHostLink:
    """対応を消し、消した行を返す。確定は呼び出し元が行う。"""
    link = await session.scalar(
        delete(LogHostLink).where(LogHostLink.id == identifier, LogHostLink.revision == revision)
        .returning(LogHostLink)
    )
    if link is None:
        raise await _not_written(session, LogHostLink.id == identifier)
    return link


async def _not_written(session: AsyncSession, *conditions) -> LogHostLinkError:
    if await session.scalar(select(LogHostLink.id).where(*conditions)) is None:
        return LogHostLinkError(404, "log_host_link_not_found", "ログのホストの対応が見つかりません。")
    return LogHostLinkError(
        409, "log_host_link_stale", "ログのホストの対応が変更されました。読み直してください。",
    )


def _vcenter_not_found() -> LogHostLinkError:
    return LogHostLinkError(404, "vcenter_not_found", "vCenter が見つかりません。")
