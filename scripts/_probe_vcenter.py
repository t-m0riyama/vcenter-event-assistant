"""実機 probe 向けの読み取り専用 DB と vCenter 接続。"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from typing import Any

from pyVmomi import vim
from pyVmomi.VmomiJSONEncoder import VmomiJSONEncoder
from pyVmomi.VmomiSupport import ManagedObject
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.collectors.connection import RequestDeadline, connect_vcenter
from vcenter_event_assistant.collectors.inventory_config import PropertyRow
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
    # 時間切れ・接続の失敗・ログインの切れ。続きの要求も同じ結果になるか、相手の負担になる。
    fatal: bool = False

    @property
    def status(self) -> str:
        return self.error or "ok"

    @property
    def timing(self) -> str:
        return f"seconds={self.seconds:.3f} limit_seconds={self.limit:.1f}"


def is_fatal(exc: Exception) -> bool:
    return isinstance(exc, (OSError, HTTPException, vim.fault.NotAuthenticated))


def timed_read[T](seconds: float, read: Callable[[float], T]) -> LimitedRead[T]:
    """``read(締め切り)`` の結果と時間。自分で ``RequestDeadline`` を使う本体の読み取りに使う（入れ子にできない）。"""
    started = monotonic()
    value, error, fatal = None, None, False
    try:
        value = read(started + seconds)
    except Exception as exc:
        error, fatal = type(exc).__name__, is_fatal(exc)
    return LimitedRead(value, error, monotonic() - started, seconds, fatal)


def limited_read[T](content: Any, seconds: float, read: Callable[[float], T]) -> LimitedRead[T]:
    """同期の最後の読み取りと同じく、接続を開き直して ``read(締め切り)`` を呼び、``seconds`` 秒で切る。"""

    def cut(deadline: float) -> T:
        with RequestDeadline(content.propertyCollector._stub, seconds):
            return read(deadline)

    return timed_read(seconds, cut)


def read_login(content: Any) -> tuple[str | None, str]:
    """今のログインのキー（比べるためだけに使い、表示しない）と、読めなかったときの型の名前。

    元の接続のまま読む。``limited_read`` は接続を閉じ直すので、最初の ``limited_read`` より前に呼ぶ。
    """
    try:
        session = content.sessionManager.currentSession
    except Exception as exc:
        return None, type(exc).__name__
    return (None, "none") if session is None else (session.key, "ok")


def session_line(
    content: Any, login: tuple[str | None, str], seconds: float, label: str = "8-7"
) -> str:
    """接続を開き直した後も、``login`` と同じログインが続いているか。``label`` は計画書の項目の番号。"""
    key, before = login
    after = limited_read(content, seconds, lambda _deadline: content.sessionManager.currentSession)
    if key is None:
        status = f"unknown before={before} after={after.status}"
    elif after.error is not None and after.error != vim.fault.NotAuthenticated.__name__:
        status = f"unknown after={after.error}"
    elif after.value is None:
        status = "lost"
    else:
        status = "kept" if after.value.key == key else "changed"
    return f"[{label}] session_after_reconnect={status}"


def emit(*lines: str) -> None:
    """途中で止めても残るよう、すぐに書き出す。"""
    for line in lines:
        print(line, flush=True)


def guarded(prefix: str, make: Callable[[], Iterable[str]]) -> list[str]:
    """集計の行を作る。欠けた値などで失敗したら、その集計だけを unknown にする。"""
    try:
        return [f"{prefix} {line}" for line in make()]
    except Exception as exc:
        return [f"{prefix} unknown {type(exc).__name__}"]


def counted(prefix: str, make: Callable[[], Iterable[str]]) -> list[str]:
    return guarded(prefix, lambda: [f"{key} count={n}" for key, n in sorted(Counter(make()).items())])


def version_line(content: Any, label: str = "3.4-8") -> str:
    """版だけを出す（ビルド番号・名前・instanceUuid は出さない）。"""
    found = (str(getattr(content.about, name, None)) for name in ("version", "apiVersion"))
    version, api = (text if re.fullmatch(r"\d+(\.\d+)*", text) else "unknown" for text in found)
    return f"[{label}] vcenter version={version} api_version={api}"


def keep_alive_wait(si: Any, seconds: int, sleep: Callable[[float], None], every: int = 60) -> None:
    """``seconds`` 秒待つ。途中で CurrentTime を呼び、セッションを保つ。"""
    remaining = seconds
    while remaining > 0:
        chunk = min(every, remaining)
        sleep(chunk)
        remaining -= chunk
        if remaining > 0:
            si.CurrentTime()


class RecordingCollector:
    """本体の読み取りに渡し、要求ごとの時間と、返った生の値を控える。要求の中身は変えない。"""

    def __init__(self, collector: Any) -> None:
        self._collector = collector
        self.rows: dict[str, PropertyRow] = {}
        # 要求ごとの、明示した対象の数（続きのページは 0）、秒数、例外の型の名前。
        self.requests: list[tuple[int, float, str | None]] = []
        # 値を返せなかった理由の型の名前。文と対象は持たない。
        self.faults: Counter[str] = Counter()

    def _call(self, targets: int, send: Callable[[], Any]) -> Any:
        started, error = monotonic(), None
        try:
            page = send()
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            self.requests.append((targets, monotonic() - started, error))
        for item in page.objects if page is not None else ():
            self.faults.update(type(prop.fault).__name__ for prop in item.missingSet)
            self.rows[item.obj._moId] = PropertyRow(
                item.obj,
                {prop.name: prop.val for prop in item.propSet},
                {prop.path for prop in item.missingSet},
            )
        return page

    def RetrievePropertiesEx(self, *, specSet: Any, options: Any) -> Any:
        return self._call(
            len(specSet[0].objectSet),
            lambda: self._collector.RetrievePropertiesEx(specSet=specSet, options=options),
        )

    def ContinueRetrievePropertiesEx(self, token: str) -> Any:
        return self._call(0, lambda: self._collector.ContinueRetrievePropertiesEx(token))

    def CancelRetrievePropertiesEx(self, token: str) -> Any:
        return self._collector.CancelRetrievePropertiesEx(token)


def recording(content: Any) -> tuple[Any, RecordingCollector]:
    """本体の読み取りに渡す接続の写しと、その要求を控えるもの。"""
    collector = RecordingCollector(content.propertyCollector)
    return SimpleNamespace(
        propertyCollector=collector, viewManager=content.viewManager, rootFolder=content.rootFolder
    ), collector


def fault_names(faults: Counter[str]) -> str:
    return ",".join(f"{name}:{n}" for name, n in sorted(faults.items())) or "-"
