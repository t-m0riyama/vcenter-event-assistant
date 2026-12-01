"""vCenter の triggeredAlarmState を読み取り専用で一定間隔に記録し、変化の瞬間だけを抜き出す。

前提:
- 本体のチェックアウト（.env と DB があるところ）を作業ディレクトリにして動かす。
- vCenter にもアプリの DB にも書き込まない（DB は読み取り専用で開く）。
- 本体の収集（alarms.py の _read）は gray と green を捨てるが、この記録は捨てずに全部残す。
- 名前は書かず moid だけを書く。
- 注意: 接続時の版の確認（SmartConnect）にはソケットのタイムアウトが効かず、止まり続けることがある。
  その間は記録の行も増えない。長い無記録に気づいたらプロセスを確かめる。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from typing import Any

from pyVmomi import vim, vmodl
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.connection import connect_vcenter, disconnect
from vcenter_event_assistant.collectors.property_specs import property_spec
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings import Settings, get_settings
from vcenter_event_assistant.settings_binding import bind_settings


class AlarmReadError(Exception):
    pass


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _retrieve(collector: Any, spec: Any) -> list[Any]:
    options = vmodl.query.PropertyCollector.RetrieveOptions(maxObjects=1000)
    token = None
    rows: list[Any] = []
    try:
        page = collector.RetrievePropertiesEx(specSet=[spec], options=options)
        if page is None:
            raise AlarmReadError("response is missing")
        while True:
            token = page.token
            rows.extend(page.objects or [])
            if not token:
                return rows
            page = collector.ContinueRetrievePropertiesEx(token)
            if page is None:
                raise AlarmReadError("page is missing")
    except BaseException:
        if token:
            with suppress(Exception):
                collector.CancelRetrievePropertiesEx(token)
        raise


def read_states(content: Any) -> tuple[list[dict], int]:
    """ルートフォルダの triggeredAlarmState を moid だけの辞書にして key 順に返す。

    本体の alarms.py の _read と同じく、ルートの行がちょうど 1 つ・missingSet に無い・
    該当の値がちょうど 1 つで配列、でなければ例外にする。同じ key は最初の 1 件を残す。
    戻り値は (状態の一覧, 重複した key の数)。
    """
    root = content.rootFolder
    collector = vmodl.query.PropertyCollector
    spec = collector.FilterSpec(
        objectSet=[collector.ObjectSpec(obj=root)],
        propSet=[property_spec(vim.Folder, ["triggeredAlarmState"])],
    )
    rows = _retrieve(content.propertyCollector, spec)
    target = [
        row
        for row in rows
        if getattr(row.obj, "_moId", None) == getattr(root, "_moId", 0)
    ]
    if len(target) != 1:
        raise AlarmReadError("root row is missing or duplicated")
    row = target[0]
    if any(entry.path == "triggeredAlarmState" for entry in (row.missingSet or [])):
        raise AlarmReadError("property is unavailable")
    props = [
        prop.val for prop in (row.propSet or []) if prop.name == "triggeredAlarmState"
    ]
    if len(props) != 1 or not isinstance(props[0], (list, tuple)):
        raise AlarmReadError("property is missing or malformed")
    states: dict[str, dict] = {}
    dups = 0
    for state in props[0]:
        if state.key in states:
            dups += 1
            continue
        states[state.key] = {
            "key": state.key,
            "alarm": state.alarm._moId,
            "entity": state.entity._moId,
            "status": str(state.overallStatus),
            "time": _iso(state.time),
            "acknowledged": state.acknowledged,
            "acknowledged_time": _iso(state.acknowledgedTime),
        }
    return [states[key] for key in sorted(states)], dups


def _read_only_settings(settings: Settings) -> Settings:
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite":
        return settings
    database = url.database or ":memory:"
    if database == ":memory:" or url.query.get("mode") == "memory":
        raise ValueError("SQLite のファイルが必要です。")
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


def _connect(center: VCenter, settings: Settings):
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


def _write(out, record: dict) -> None:
    out.write(json.dumps(record, ensure_ascii=False) + "\n")
    out.flush()


def _record(
    center: VCenter,
    settings: Settings,
    out_path: str,
    interval: int,
    duration: int,
) -> None:
    si = None
    started = False
    start = monotonic()
    deadline = start + duration
    polls = 0
    try:
        with open(out_path, "a", encoding="utf-8") as out:
            while monotonic() < deadline:
                at = utcnow().isoformat()
                try:
                    if si is None:
                        si = _connect(center, settings)
                    content = si.RetrieveContent()
                    uuid = content.about.instanceUuid
                    if not started:
                        _write(
                            out,
                            {
                                "at": at,
                                "start": {"instance_uuid": uuid, "interval": interval},
                            },
                        )
                        started = True
                    states, dups = read_states(content)
                    record = {
                        "at": at,
                        "instance_uuid": uuid,
                        "dup_keys": dups,
                        "states": states,
                    }
                except Exception as exc:  # 次の回につなぎ直す。
                    record = {"at": at, "error": type(exc).__name__}
                    if si is not None:
                        with suppress(Exception):
                            disconnect(si)
                        si = None
                _write(out, record)
                polls += 1
                now = monotonic()
                if now >= deadline:
                    break
                next_at = start + polls * interval
                sleep(max(0, min(next_at, deadline) - now))
    finally:
        if si is not None:
            with suppress(Exception):
                disconnect(si)


def _parse(line: str) -> dict | None:
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    if not isinstance(rec, dict) or not isinstance(rec.get("at"), str):
        return None
    if "error" in rec or isinstance(rec.get("start"), dict):
        return rec
    states = rec.get("states")
    if isinstance(states, list) and all(
        isinstance(state, dict) and "key" in state for state in states
    ):
        return rec
    return None


_COMPARED = ("status", "time", "acknowledged", "acknowledged_time", "alarm", "entity")


def summarize(lines) -> list[str]:
    """INITIAL / APPEAR / DISAPPEAR / CHANGE / RUN / RESET / ERROR の行と、最後の件数を返す。"""
    result: list[str] = []
    previous: dict[str, dict] | None = None
    last_uuid = None
    polls = errors = bad = 0
    for line in lines:
        if not line.strip():
            continue
        rec = _parse(line)
        if rec is None:
            bad += 1
            continue
        at = rec["at"]
        if "error" in rec:
            errors += 1
            result.append(f"{at} ERROR {rec['error']}")
            continue
        if "start" in rec:
            info = rec["start"]
            result.append(
                f"{at} RUN       interval={info.get('interval')}"
                f" instance_uuid={info.get('instance_uuid')}"
            )
            previous = None
            continue
        polls += 1
        uuid = rec.get("instance_uuid")
        if last_uuid is not None and uuid != last_uuid:
            result.append(f"{at} RESET     instance_uuid {last_uuid} -> {uuid}")
            previous = None
        last_uuid = uuid
        current = {state["key"]: state for state in rec["states"]}
        initial = previous is None
        old = previous or {}
        for key in sorted(old.keys() | current.keys()):
            a, b = old.get(key), current.get(key)
            if a is None:
                label = "INITIAL  " if initial else "APPEAR   "
                result.append(
                    f"{at} {label} {key} {b.get('status')} time={b.get('time')}"
                )
            elif b is None:
                result.append(
                    f"{at} DISAPPEAR {key} (was {a.get('status')} time={a.get('time')})"
                )
            elif any(a.get(f) != b.get(f) for f in _COMPARED):
                text_ = (
                    f"{at} CHANGE    {key} {a.get('status')}->{b.get('status')} "
                    f"time {a.get('time')} -> {b.get('time')} "
                    f"ack {a.get('acknowledged')}->{b.get('acknowledged')}"
                )
                for field in ("acknowledged_time", "alarm", "entity"):
                    if a.get(field) != b.get(field):
                        text_ += f" {field} {a.get(field)} -> {b.get(field)}"
                result.append(text_)
        previous = current
    result.append(f"polls={polls} errors={errors} bad_lines={bad}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    record = sub.add_parser("record", help="triggeredAlarmState を一定間隔で追記する")
    record.add_argument("vcenter_name", help="登録済みの vCenter の名前")
    record.add_argument("out", help="追記する JSON Lines のファイル")
    record.add_argument(
        "--interval-seconds", type=int, default=60, help="読み取りの間隔（既定 60 秒）"
    )
    record.add_argument(
        "--duration-seconds",
        type=int,
        default=3600,
        help="記録する長さ（既定 3600 秒）",
    )
    summary = sub.add_parser(
        "summarize", help="状態・時刻・確認済みの変化だけを抜き出す"
    )
    summary.add_argument("input", help="record が書いた JSON Lines のファイル")
    args = parser.parse_args(argv)

    if args.command == "summarize":
        try:
            with open(args.input, encoding="utf-8", errors="replace") as handle:
                lines = summarize(handle)
        except Exception as exc:
            print(type(exc).__name__, file=sys.stderr)
            return 1
        print("\n".join(lines))
        return 0

    if args.interval_seconds < 1:
        parser.error("--interval-seconds は 1 以上にしてください。")
    if args.duration_seconds < 1:
        parser.error("--duration-seconds は 1 以上にしてください。")
    try:
        settings = get_settings()
        bind_settings(settings)
        center = asyncio.run(_find_vcenter(args.vcenter_name, settings))
        if center is None:
            print("登録済みの vCenter が見つかりません。", file=sys.stderr)
            return 1
        _record(
            center, settings, args.out, args.interval_seconds, args.duration_seconds
        )
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
