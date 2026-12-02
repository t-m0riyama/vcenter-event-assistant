"""実機 probe 向けの読み取り専用 DB と vCenter 接続。"""

from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.collectors.connection import connect_vcenter
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings import Settings


def _read_only_settings(settings: Settings) -> Settings:
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite":
        return settings
    database = url.database or ":memory:"
    if database == ":memory:" or url.query.get("mode") == "memory":
        raise ValueError("SQLite のファイルが必要です。")
    # 通常のファイル名と、すでに file: URI の接続先に対応する。
    uri = (
        database
        if url.query.get("uri") == "true" and database.startswith("file:")
        else Path(database).resolve().as_uri()
    )
    url = url.set(database=uri).update_query_dict({"mode": "ro", "uri": "true"})
    return settings.model_copy(
        update={"database_url": url.render_as_string(hide_password=False)}
    )


async def _find_vcenter(name: str, settings: Settings) -> VCenter | None:
    engine = create_async_engine(_read_only_settings(settings).database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            if session.get_bind().dialect.name == "postgresql":
                await session.execute(text("SET TRANSACTION READ ONLY"))
            return await session.scalar(select(VCenter).where(VCenter.name == name))
    finally:
        await engine.dispose()


def connect(center: VCenter, settings: Settings):
    return connect_vcenter(
        host=center.host,
        protocol=center.protocol,
        port=center.port,
        username=center.username,
        password=center.password,
        verify_ssl=center.verify_ssl,
        proxy_url=settings.vcenter_http_proxy,
        ca_bundle_path=settings.vcenter_ca_bundle,
        http_connection_timeout=settings.inventory_sync_timeout_seconds,
    )
