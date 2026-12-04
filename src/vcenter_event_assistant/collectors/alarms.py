"""Read the current vCenter alarm snapshot (blocking)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from collections.abc import Callable
from contextlib import redirect_stdout, suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from pyVmomi import vim, vmodl

from vcenter_event_assistant.collectors.connection import connect_vcenter, disconnect
from vcenter_event_assistant.collectors.property_specs import property_spec
from vcenter_event_assistant.collectors.tasks import _operation, _reason_label
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.settings import Settings
from vcenter_event_assistant.settings_binding import bind_settings
from vcenter_event_assistant_plugin_api.timeutils import ensure_aware


class AlarmSnapshotError(RuntimeError):
    """The current alarm snapshot could not be read reliably."""

    instance_uuid: str | None = None


@dataclass(frozen=True)
class AlarmObservation:
    instance_uuid: str
    items: list[dict[str, Any]]


@dataclass(frozen=True)
class TaskObservation:
    """実行中・待ち行列のタスクの一覧。上限を超えた分は dropped_count に数える。"""

    instance_uuid: str
    items: list[dict[str, Any]]
    truncated: bool = False
    dropped_count: int = 0


@dataclass(frozen=True)
class CollectionResult:
    """1 回の取得の結果。アラームとタスクは別々に成功・失敗を持つ。

    読まなかったもの（設定で無効）は、結果もエラーも None になる。
    """

    alarms: AlarmObservation | None = None
    alarms_error: AlarmSnapshotError | None = None
    tasks: TaskObservation | None = None
    tasks_error: AlarmSnapshotError | None = None


MAX_RUNNING_TASKS = 500
_RESPONSE_LINE_LIMIT = 32 * 1024 * 1024
# 子プロセスの期限（呼び出し側の timeout）から、タスクの読み取りの期限までの余裕。
_TASK_DEADLINE_MARGIN = 5.0


def _retrieve(
    collector: Any,
    spec: Any,
    deadline: float | None = None,
    *,
    empty_ok: bool = False,
) -> list[Any]:
    """``deadline`` は time.monotonic() の値。ページを送る前に超えていたら失敗にする。

    vCenter は、該当するオブジェクトが 1 つも無いと最初の応答に None を返す。``empty_ok`` が
    真のときはこれを 0 件として扱う（実行中のタスクが無いとき）。アラームの読み取りでは、
    rootFolder が必ず返るはずなので、None は失敗のままにする。
    """
    pc = vmodl.query.PropertyCollector
    token = None
    rows: list[Any] = []
    try:
        page = collector.RetrievePropertiesEx(
            specSet=[spec], options=pc.RetrieveOptions(maxObjects=1000)
        )
        if page is None:
            if empty_ok:
                return rows
            raise AlarmSnapshotError("Alarm property response is missing")
        while True:
            token = page.token
            rows.extend(page.objects or [])
            if not token:
                return rows
            if deadline is not None and time.monotonic() > deadline:
                raise AlarmSnapshotError("Property collection deadline exceeded")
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
    vm1, vm2 = SCREENSHOT_VMS[:2]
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


def _utc_iso(value: Any) -> str | None:
    if not isinstance(value, datetime):
        return None
    return ensure_aware(value).astimezone(timezone.utc).isoformat()


def _task_item(info: Any) -> dict[str, Any] | None:
    """queued か running のタスクだけを項目にする。それ以外（完了など）は None。"""
    key = getattr(info, "key", None)
    state = str(getattr(info, "state", None))
    if not isinstance(key, str) or not key or state not in ("queued", "running"):
        return None
    entity = getattr(info, "entity", None)
    reason = getattr(info, "reason", None)
    progress = getattr(info, "progress", None)
    user = getattr(reason, "userName", None) if isinstance(
        reason, vim.TaskReasonUser
    ) else None
    cancelable = getattr(info, "cancelable", None)
    return dict(
        task_key=key,
        operation=_operation(info),
        state=state,
        entity_moid=getattr(entity, "_moId", None),
        entity_type=getattr(entity, "_wsdlName", None),
        entity_name=getattr(info, "entityName", None) or None,
        queued_at=_utc_iso(getattr(info, "queueTime", None)),
        started_at=_utc_iso(getattr(info, "startTime", None)),
        progress=progress if isinstance(progress, int) else None,
        cancelable=cancelable if isinstance(cancelable, bool) else None,
        reason=_reason_label(reason),
        user_name=user if isinstance(user, str) and user else None,
        parent_task_key=getattr(info, "parentTaskKey", None) or None,
        root_task_key=getattr(info, "rootTaskKey", None) or None,
    )


def _start_order(item: dict[str, Any]) -> tuple[bool, str, str]:
    """開始（待ち行列は待ち始め）の古い順。時刻が無いものは最後。"""
    at = item["started_at"] if item["state"] == "running" else item["queued_at"]
    moment = datetime.fromisoformat(at).timestamp() if at else 0.0
    return (at is None, f"{moment:020.6f}", item["task_key"])


def read_running_tasks(content: Any, deadline: float | None = None) -> TaskObservation:
    """``taskManager.recentTask`` の info を 1 回の RetrievePropertiesEx で読み、queued・running を残す。

    taskManager から recentTask をたどる 1 回の要求にして、一覧を読んでから info を読むまでの競合を
    無くす。それでも消えたタスクで ManagedObjectNotFound になったら、1 回だけやり直す。
    """
    uuid = getattr(getattr(content, "about", None), "instanceUuid", None)
    if not isinstance(uuid, str) or not uuid:
        raise AlarmSnapshotError("Task snapshot identity is missing")
    manager = getattr(content, "taskManager", None)
    if manager is None:
        raise AlarmSnapshotError("Task manager is missing")
    pc = vmodl.query.PropertyCollector
    rows = None
    for attempt in range(2):
        if deadline is not None and time.monotonic() > deadline:
            raise AlarmSnapshotError("Task collection deadline exceeded")
        spec = pc.FilterSpec(
            objectSet=[
                pc.ObjectSpec(
                    obj=manager,
                    skip=True,
                    selectSet=[
                        pc.TraversalSpec(
                            type=vim.TaskManager, path="recentTask", skip=False
                        )
                    ],
                )
            ],
            propSet=[property_spec(vim.Task, ["info"])],
        )
        try:
            rows = _retrieve(content.propertyCollector, spec, deadline, empty_ok=True)
            break
        except vmodl.fault.ManagedObjectNotFound:
            if attempt == 1:
                raise
    assert rows is not None
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        # 読む間に消えたタスクは、missingSet に ManagedObjectNotFound で入る。それ以外の理由
        # （権限不足など）で info が読めなかったときは、黙って捨てると不完全な一覧を成功として
        # 保存してしまうので、取得の失敗にして前回の結果を残す。
        for missing in row.missingSet or []:
            if missing.path == "info" and not isinstance(
                missing.fault, vmodl.fault.ManagedObjectNotFound
            ):
                raise AlarmSnapshotError("Task info is unavailable")
        for prop in row.propSet or []:
            if prop.name == "info" and (item := _task_item(prop.val)) is not None:
                found[item["task_key"]] = item
    items = sorted(found.values(), key=_start_order)
    dropped = max(0, len(items) - MAX_RUNNING_TASKS)
    return TaskObservation(
        uuid, items[:MAX_RUNNING_TASKS], truncated=dropped > 0, dropped_count=dropped
    )


def mock_running_tasks(now: datetime) -> list[dict[str, Any]]:
    """モックの実行中のタスク（実行中 2 件のうち 1 件は長時間、待ち行列 1 件）。時刻は引数で決まる。"""
    from vcenter_event_assistant.mocks.mock_inventory import (
        SCREENSHOT_HOSTS,
        SCREENSHOT_VMS,
    )

    def at(minutes: float) -> str:
        return (now - timedelta(minutes=minutes)).astimezone(timezone.utc).isoformat()

    def item(key, operation, state, entity, entity_type, queued, started, progress, user):
        return dict(
            task_key=key,
            operation=operation,
            state=state,
            entity_moid=entity[0],
            entity_type=entity_type,
            entity_name=entity[1],
            queued_at=queued,
            started_at=started,
            progress=progress,
            cancelable=True,
            reason="user" if user else "system",
            user_name=user,
            parent_task_key=None,
            root_task_key=None,
        )

    return [
        item(
            "task-9001", "VirtualMachine.clone", "running", SCREENSHOT_VMS[0],
            "VirtualMachine", at(46), at(45), 62, "administrator@vsphere.local",
        ),
        item(
            "task-9002", "VirtualMachine.migrate", "running", SCREENSHOT_VMS[1],
            "VirtualMachine", at(4), at(3), 35, "administrator@vsphere.local",
        ),
        item(
            "task-9003", "HostSystem.enterMaintenanceMode", "queued", SCREENSHOT_HOSTS[0],
            "HostSystem", at(1), None, None, None,
        ),
    ]


def _connect(vcenter: VCenter, settings: Settings) -> Any:
    return connect_vcenter(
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


def _safe_error(exc: Exception, instance_uuid: str | None, generic: str) -> dict[str, Any]:
    message = str(exc) if isinstance(exc, AlarmSnapshotError) else generic
    return {"error": message, "instance_uuid": instance_uuid}


def collect_vcenter(
    vcenter: VCenter,
    settings: Settings,
    *,
    read_alarms: bool,
    read_tasks: bool,
    task_deadline: float | None,
    emit: Callable[[dict[str, Any]], None],
) -> None:
    """同じ接続で、アラームを先に、次にタスクを読み、結果を 1 行ずつ emit する。

    emit は 1 回目がアラーム、2 回目がタスク（読まなかったものは None）。片方の失敗はもう片方に
    影響しない。task_deadline は time.monotonic() の値で、超えたらタスクだけ失敗にする。

    親は最後の行を読んだら子を待ち、残っていれば kill する。kill されると disconnect が走らず
    vCenter のセッションが残るので、**最後の行を書く前に**必ず disconnect する。タスクを読む
    ときは、アラームの行を emit してからタスクを読み、disconnect してタスクの行を emit する。
    """
    si = None
    instance_uuid = None
    content = None

    def disconnect_once() -> None:
        nonlocal si
        if si is not None:
            with suppress(Exception):
                disconnect(si)
            si = None

    def alarm_message() -> dict[str, Any]:
        if not read_alarms:
            return {"alarms": None}
        try:
            if content is None:
                raise AlarmSnapshotError("Unable to read vCenter alarm snapshot")
            return {"alarms": asdict(_read(content))}
        except Exception as exc:
            return {
                "alarms": _safe_error(
                    exc, instance_uuid, "Unable to read vCenter alarm snapshot"
                )
            }

    def task_message() -> dict[str, Any]:
        if not read_tasks:
            return {"tasks": None}
        try:
            if content is None:
                raise AlarmSnapshotError("Unable to read vCenter running tasks")
            return {"tasks": asdict(read_running_tasks(content, task_deadline))}
        except Exception as exc:
            return {
                "tasks": _safe_error(
                    exc, instance_uuid, "Unable to read vCenter running tasks"
                )
            }

    try:
        try:
            si = _connect(vcenter, settings)
            content = si.RetrieveContent()
            instance_uuid = (
                getattr(getattr(content, "about", None), "instanceUuid", None) or None
            )
        except Exception:
            pass
        if read_tasks:
            emit(alarm_message())
            tasks = task_message()
            disconnect_once()
            emit(tasks)
        else:
            alarms = alarm_message()
            disconnect_once()
            emit(alarms)
            emit({"tasks": None})
    finally:
        disconnect_once()


def _part(message: Any, key: str) -> tuple[dict[str, Any] | None, AlarmSnapshotError | None]:
    if not isinstance(message, dict):
        raise ValueError("response is not an object")
    value = message.get(key)
    if value is None:
        return None, None
    if not isinstance(value, dict):
        raise ValueError("response part is not an object")
    if "error" in value:
        exc = AlarmSnapshotError(str(value["error"]))
        exc.instance_uuid = value.get("instance_uuid")
        return None, exc
    return value, None


async def read_alarms_with_deadline(
    vcenter: VCenter,
    settings: Settings,
    *,
    timeout: float,
    read_alarms: bool = True,
    read_tasks: bool = False,
) -> CollectionResult:
    """子プロセスで読む。読めたアラームは、タスクが遅れても捨てない。

    1 行目がアラーム、2 行目がタスクの結果である。期限までにアラーム（または、アラームを読まない
    ときの 1 行目）が届かなければ TimeoutError。1 行目だけ届いて期限が来たときは、タスクを失敗として返す。
    最後の行を読んだら、残り時間の範囲で子の終了（disconnect を含む後始末）を待ってから、残っていれば kill する。
    """
    if settings.mock_mode:
        now = datetime.now(timezone.utc)
        return CollectionResult(
            alarms=AlarmObservation("mock-vcenter", mock_alarm_items(now))
            if read_alarms
            else None,
            tasks=TaskObservation("mock-vcenter", mock_running_tasks(now))
            if read_tasks
            else None,
        )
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
            "read_alarms": read_alarms,
            "read_tasks": read_tasks,
            # 子の起動（import）の時間も含めて数えるため、壁時計の時刻で渡す。
            "task_deadline_at": time.time() + max(1.0, timeout - _TASK_DEADLINE_MARGIN),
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
        # 結果は 1 行の JSON。既定の 64 KiB では、500 件のタスクや多数のアラームで readline が失敗する。
        limit=_RESPONSE_LINE_LIMIT,
        # 端末の Ctrl+C（前面のプロセスグループへの SIGINT）を子に直接届けない。届くと子が
        # トレースバックを出して落ちる。子は親が止め（finally）、親が先に終わっても自分の
        # 見張り（_worker_main）で終わる。
        start_new_session=True,
    )
    assert child.stdin is not None and child.stdout is not None

    async def next_line() -> bytes:
        return await asyncio.wait_for(
            child.stdout.readline(), timeout=max(0.0, deadline - loop.time())
        )

    try:
        with suppress(BrokenPipeError, ConnectionResetError):
            child.stdin.write(payload)
            await child.stdin.drain()
        with suppress(Exception):
            child.stdin.close()
        try:
            first = await next_line()
            if not first:
                raise AlarmSnapshotError("Alarm collection process exited")
            alarms, alarms_error = _part(json.loads(first), "alarms")
            alarm_result = AlarmObservation(**alarms) if alarms is not None else None
        except AlarmSnapshotError:
            raise
        except (ValueError, TypeError) as exc:
            # 壊れた JSON、1 行の上限超え、項目の欠けは、安全な型付きの失敗にする。
            raise AlarmSnapshotError("Alarm collection response is malformed") from exc
        tasks = tasks_result = tasks_error = None
        if read_tasks:
            try:
                second = await next_line()
                if not second:
                    raise AlarmSnapshotError("Running task collection process exited")
                tasks, tasks_error = _part(json.loads(second), "tasks")
                tasks_result = TaskObservation(**tasks) if tasks is not None else None
            except TimeoutError:
                tasks_error = AlarmSnapshotError("Running task collection timed out")
            except AlarmSnapshotError as exc:
                tasks_error = exc
            except (ValueError, KeyError, TypeError):
                tasks_error = AlarmSnapshotError("Running task response is malformed")
        # 子は最後の行を書く前に disconnect している。終わるのを待ってから kill する。
        with suppress(TimeoutError):
            await asyncio.wait_for(
                child.wait(), timeout=max(0.0, deadline - loop.time())
            )
        return CollectionResult(
            alarms=alarm_result,
            alarms_error=alarms_error,
            tasks=tasks_result,
            tasks_error=tasks_error,
        )
    finally:
        if child.returncode is None:
            with suppress(ProcessLookupError):
                child.kill()
        await child.wait()


def _worker_main() -> None:
    # Also bound the lifetime if the parent is abruptly terminated before it can reap us.
    watchdog = threading.Timer(35, os._exit, args=(1,))
    watchdog.daemon = True
    watchdog.start()
    out = sys.stdout

    def emit(message: dict[str, Any]) -> None:
        out.write(json.dumps(message) + "\n")
        out.flush()

    try:
        request = json.load(sys.stdin.buffer)
        with redirect_stdout(sys.stderr):
            settings = Settings.model_construct(**request["settings"])
            bind_settings(settings)
            # 期限は親が決めた壁時計の時刻。monotonic に直して、親の起動から数える。
            task_deadline = time.monotonic() + (
                request.get("task_deadline_at", time.time() + 25.0) - time.time()
            )
            collect_vcenter(
                VCenter(**request["vcenter"]),
                settings,
                read_alarms=request.get("read_alarms", True),
                read_tasks=request.get("read_tasks", False),
                task_deadline=task_deadline,
                emit=emit,
            )
    finally:
        watchdog.cancel()


if __name__ == "__main__":
    _worker_main()
