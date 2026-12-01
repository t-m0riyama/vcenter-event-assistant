"""Read the current vCenter alarm snapshot (blocking)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from contextlib import redirect_stdout, suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from pyVmomi import vim, vmodl

from vcenter_event_assistant.collectors.connection import connect_vcenter, disconnect
from vcenter_event_assistant.collectors.property_specs import property_spec
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import bind_settings


class AlarmSnapshotError(RuntimeError):
    """The current alarm snapshot could not be read reliably."""

    instance_uuid: str | None = None


@dataclass(frozen=True)
class AlarmObservation:
    instance_uuid: str
    items: list[dict[str, Any]]


def _retrieve(collector: Any, spec: Any) -> list[Any]:
    pc = vmodl.query.PropertyCollector
    token = None
    rows: list[Any] = []
    try:
        page = collector.RetrievePropertiesEx(
            specSet=[spec], options=pc.RetrieveOptions(maxObjects=1000)
        )
        if page is None:
            raise AlarmSnapshotError("Alarm property response is missing")
        while True:
            token = page.token
            rows.extend(page.objects or [])
            if not token:
                return rows
            page = collector.ContinueRetrievePropertiesEx(token)
            if page is None:
                raise AlarmSnapshotError("Alarm property page is missing")
    except BaseException:
        if token:
            with suppress(Exception):
                collector.CancelRetrievePropertiesEx(token)
        raise


def _ref_id(ref: Any) -> str:
    moid = getattr(ref, "_moId", None)
    if not isinstance(moid, str) or not moid:
        raise AlarmSnapshotError("Alarm state has an invalid reference")
    return moid


def _names(collector: Any, refs: list[Any]) -> dict[tuple[str, str], str]:
    if not refs:
        return {}
    pc = vmodl.query.PropertyCollector
    unique = {(_ref_id(ref), ref._wsdlName): ref for ref in refs}
    spec = pc.FilterSpec(
        objectSet=[pc.ObjectSpec(obj=ref) for ref in unique.values()],
        propSet=[
            property_spec(vim.alarm.Alarm, ["info.name"]),
            property_spec(vim.ManagedEntity, ["name"]),
        ],
    )
    try:
        rows = _retrieve(collector, spec)
        names = {}
        for row in rows:
            key = (_ref_id(row.obj), row.obj._wsdlName)
            missing = {entry.path for entry in (row.missingSet or [])}
            for prop in row.propSet or []:
                if (
                    prop.name in ("name", "info.name")
                    and prop.name not in missing
                    and isinstance(prop.val, str)
                ):
                    names[key] = prop.val
        return names
    except Exception:
        return {}


def _read(content: Any) -> AlarmObservation:
    uuid = getattr(getattr(content, "about", None), "instanceUuid", None)
    root = getattr(content, "rootFolder", None)
    if not isinstance(uuid, str) or not uuid or root is None:
        raise AlarmSnapshotError("Alarm snapshot identity or root is missing")
    pc = vmodl.query.PropertyCollector
    collector = content.propertyCollector
    spec = pc.FilterSpec(
        objectSet=[pc.ObjectSpec(obj=root)],
        propSet=[property_spec(vim.Folder, ["triggeredAlarmState"])],
    )
    rows = _retrieve(collector, spec)
    target = [row for row in rows if getattr(row.obj, "_moId", None) == _ref_id(root)]
    if len(target) != 1:
        raise AlarmSnapshotError("Alarm snapshot root is missing or duplicated")
    row = target[0]
    if any(entry.path == "triggeredAlarmState" for entry in (row.missingSet or [])):
        raise AlarmSnapshotError("Alarm snapshot property is unavailable")
    props = [
        prop.val for prop in (row.propSet or []) if prop.name == "triggeredAlarmState"
    ]
    if len(props) != 1 or not isinstance(props[0], (list, tuple)):
        raise AlarmSnapshotError("Alarm snapshot property is missing or malformed")
    items = []
    refs: list[Any] = []
    seen = set()
    for state in props[0]:
        key = getattr(state, "key", None)
        status = getattr(state, "overallStatus", None)
        if not isinstance(key, str) or not key or status is None:
            raise AlarmSnapshotError("Alarm state is malformed")
        status = str(status).lower()
        if status not in ("red", "yellow"):
            continue
        alarm = getattr(state, "alarm", None)
        entity = getattr(state, "entity", None)
        alarm_id, entity_id = _ref_id(alarm), _ref_id(entity)
        entity_type = getattr(entity, "_wsdlName", None)
        alarm_type = getattr(alarm, "_wsdlName", None)
        timestamp = getattr(state, "time", None)
        acknowledged = getattr(state, "acknowledged", None)
        if (
            not entity_type
            or not alarm_type
            or not isinstance(timestamp, datetime)
            or (acknowledged is not None and type(acknowledged) is not bool)
        ):
            raise AlarmSnapshotError("Alarm state is malformed")
        if key in seen:
            continue
        seen.add(key)
        timestamp = (
            timestamp.replace(tzinfo=timezone.utc)
            if timestamp.tzinfo is None
            else timestamp.astimezone(timezone.utc)
        )
        items.append(
            dict(
                alarm_key=key,
                alarm_name=None,
                alarm_moid=alarm_id,
                entity_name=None,
                entity_moid=entity_id,
                entity_type=entity_type,
                severity=status,
                triggered_at=timestamp.isoformat(),
                acknowledged=acknowledged,
            )
        )
        refs.extend((alarm, entity))
    names = _names(collector, refs)
    for item in items:
        item["alarm_name"] = names.get((item["alarm_moid"], "Alarm"))
        item["entity_name"] = names.get((item["entity_moid"], item["entity_type"]))
    return AlarmObservation(uuid, items)


_MOCK_EPOCH = 1_767_225_600  # 2026-01-01T00:00:00Z。常に出ているアラームの発生時刻。


def _mock_item(
    key: str,
    alarm: tuple[str, str],
    entity: tuple[str, str, str],
    severity: str,
    at: int,
) -> dict[str, Any]:
    return dict(
        alarm_key=key,
        alarm_name=alarm[1],
        alarm_moid=alarm[0],
        entity_name=entity[1],
        entity_moid=entity[0],
        entity_type=entity[2],
        severity=severity,
        triggered_at=datetime.fromtimestamp(at, timezone.utc).isoformat(),
        acknowledged=False,
    )


def mock_alarm_items(now: datetime) -> list[dict[str, Any]]:
    """時刻から決まるモックのアラーム。引数の時刻だけで決まるので、テストで固定できる。"""
    # 子プロセスの起動を軽くするため、モックの定数は使うときに読む。
    from vcenter_event_assistant.mocks.mock_inventory import (
        SCREENSHOT_HOSTS,
        SCREENSHOT_VMS,
    )

    t = int(now.timestamp())
    host1, host2 = SCREENSHOT_HOSTS
    vm1, vm2, _ = SCREENSHOT_VMS
    items = [
        # 常に出ている重大・警告。
        _mock_item(
            "mock-1.host-1",
            ("alarm-mock-1", "Host connection and power state"),
            (*host1, "HostSystem"),
            "red",
            _MOCK_EPOCH,
        ),
        _mock_item(
            "mock-2.vm-1",
            ("alarm-mock-2", "Virtual machine CPU usage"),
            (*vm1, "VirtualMachine"),
            "yellow",
            _MOCK_EPOCH,
        ),
    ]
    # 10 分周期のうち前半の 5 分だけ出る。出るたびに state.time が変わる。
    if t % 600 < 300:
        items.append(
            _mock_item(
                "mock-3.vm-2",
                ("alarm-mock-3", "Virtual machine memory usage"),
                (*vm2, "VirtualMachine"),
                "yellow",
                t - t % 600,
            )
        )
    # 40 分周期のうち 30 分だけ出る。警告→重大→警告と変わり、変わるたびに state.time を書き換える。
    phase = t % 2400
    if phase < 1800:
        sub = phase // 600
        items.append(
            _mock_item(
                "mock-4.host-2",
                ("alarm-mock-4", "Host CPU usage"),
                (*host2, "HostSystem"),
                "red" if sub == 1 else "yellow",
                t - phase + sub * 600,
            )
        )
    return items


def read_vcenter_alarms(vcenter: VCenter, settings: Settings) -> AlarmObservation:
    """Collect an authoritative snapshot, or raise a safe typed error."""
    if settings.mock_mode:
        return AlarmObservation(
            "mock-vcenter", mock_alarm_items(datetime.now(timezone.utc))
        )
    si = None
    instance_uuid = None
    try:
        si = connect_vcenter(
            host=vcenter.host,
            protocol=vcenter.protocol,
            port=vcenter.port,
            username=vcenter.username,
            password=vcenter.password,
            verify_ssl=vcenter.verify_ssl,
            proxy_url=settings.vcenter_http_proxy,
            ca_bundle_path=settings.vcenter_ca_bundle,
            http_connection_timeout=30,
        )
        content = si.RetrieveContent()
        instance_uuid = (
            getattr(getattr(content, "about", None), "instanceUuid", None) or None
        )
        return _read(content)
    except AlarmSnapshotError as exc:
        exc.instance_uuid = instance_uuid
        raise
    except Exception:
        exc = AlarmSnapshotError("Unable to read vCenter alarm snapshot")
        exc.instance_uuid = instance_uuid
        raise exc from None
    finally:
        if si is not None:
            with suppress(Exception):
                disconnect(si)


async def read_alarms_with_deadline(
    vcenter: VCenter, settings: Settings, *, timeout: float
) -> AlarmObservation:
    if settings.mock_mode:
        return read_vcenter_alarms(vcenter, settings)
    # SmartConnect version discovery has no socket timeout. Keep credentials out of argv
    # and ensure even a blocked SDK call releases its slot before another child starts.
    config = settings.model_dump(
        include={
            "app_env",
            "vcenter_allowed_host_suffixes",
            "vcenter_http_proxy",
            "vcenter_ca_bundle",
        }
    )
    payload = json.dumps(
        {
            "settings": config,
            "vcenter": {
                "host": vcenter.host,
                "port": vcenter.port,
                "protocol": vcenter.protocol,
                "username": vcenter.username,
                "password": vcenter.password,
                "verify_ssl": vcenter.verify_ssl,
            },
        }
    ).encode()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "vcenter_event_assistant.collectors.alarms",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    exchange = asyncio.create_task(child.communicate(payload))
    try:
        response, _ = await asyncio.wait_for(
            asyncio.shield(exchange), timeout=max(0, deadline - loop.time())
        )
    finally:
        if child.returncode is None:
            with suppress(ProcessLookupError):
                child.kill()
        if not exchange.done():
            await exchange
        await child.wait()
    if child.returncode != 0:
        raise AlarmSnapshotError("Alarm collection process exited")
    message = json.loads(response)
    if "error" in message:
        exc = AlarmSnapshotError(message["error"])
        exc.instance_uuid = message["instance_uuid"]
        raise exc
    return AlarmObservation(**message)


def _worker_main() -> None:
    # Also bound the lifetime if the parent is abruptly terminated before it can reap us.
    watchdog = threading.Timer(35, os._exit, args=(1,))
    watchdog.daemon = True
    watchdog.start()
    try:
        request = json.load(sys.stdin.buffer)
        with redirect_stdout(sys.stderr):
            settings = Settings.model_construct(**request["settings"])
            bind_settings(settings)
            try:
                payload = asdict(
                    read_vcenter_alarms(VCenter(**request["vcenter"]), settings)
                )
            except AlarmSnapshotError as exc:
                payload = {"error": str(exc), "instance_uuid": exc.instance_uuid}
        json.dump(payload, sys.stdout)
    finally:
        watchdog.cancel()


if __name__ == "__main__":
    _worker_main()
