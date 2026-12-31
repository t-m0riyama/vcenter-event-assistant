"""実機 probe 向けの読み取り専用 DB と vCenter 接続。"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any

from pyVmomi.VmomiJSONEncoder import VmomiJSONEncoder
from pyVmomi.VmomiSupport import ManagedObject
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.collectors.connection import RequestDeadline, connect_vcenter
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


class _PropertyEncoder(VmomiJSONEncoder):
    def default(self, obj):
        if isinstance(obj, ManagedObject):
            # サイズの測定中に参照先の属性を追加で取りに行かない。
            return str(obj)
        return super().default(obj)


def json_size(value: Any) -> int:
    # SOAP の通信量ではなく、読んだ値を JSON にした大きさ（目安）。
    return len(
        json.dumps(
            value, cls=_PropertyEncoder, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    )


def distribution(values: Iterable[int]) -> str:
    ordered = sorted(values)
    if not ordered:
        return "min=0 median=0 max=0 total=0"
    return (
        f"min={ordered[0]} median={ordered[len(ordered) // 2]} max={ordered[-1]}"
        f" total={sum(ordered)}"
    )


@dataclass(frozen=True, slots=True)
class LimitedRead[T]:
    """1 回の読み取り。失敗は例外の型の名前だけを持つ（fault の中身には名前や moid が入る）。"""

    value: T | None
    error: str | None
    seconds: float
    limit: float

    @property
    def status(self) -> str:
        return self.error or "ok"

    @property
    def timing(self) -> str:
        return f"seconds={self.seconds:.3f} limit_seconds={self.limit:.1f}"


def limited_read[T](content: Any, seconds: float, read: Callable[[float], T]) -> LimitedRead[T]:
    """同期の最後の読み取りと同じく、接続を開き直して ``read(締め切り)`` を呼び、``seconds`` 秒で切る。"""
    started = monotonic()
    value, error = None, None
    try:
        with RequestDeadline(content.propertyCollector._stub, seconds):
            value = read(started + seconds)
    except Exception as exc:
        error = type(exc).__name__
    return LimitedRead(value, error, monotonic() - started, seconds)


def session_key(content: Any, seconds: float) -> LimitedRead[str | None]:
    """今のログインのキー。比べるためだけに使い、表示しない。"""

    def read(_deadline: float) -> str | None:
        session = content.sessionManager.currentSession
        return None if session is None else session.key

    return limited_read(content, seconds, read)


def session_status(before: LimitedRead[str | None], after: LimitedRead[str | None]) -> str:
    """接続を開き直す前と後で、同じログインが続いているか。"""
    if before.error or after.error:
        return f"unknown before={before.status} after={after.status}"
    if before.value is None:
        return "unknown before=none"
    if after.value is None:
        return "lost"
    return "kept" if before.value == after.value else "changed"
