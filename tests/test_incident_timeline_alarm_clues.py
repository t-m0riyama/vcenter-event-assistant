"""POST /api/incident-timeline/alarm-clues のテスト。

アラーム区間の対象（vCenter と moid）と発生の前後（1 時間前〜30 分後）に絞って、最初の兆候・新しい種別・
構成変更を返す。本体の集計（/view）とは別の利用者キーで枠を数える。
"""

from __future__ import annotations

import itertools
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import event as sql_event

from vcenter_event_assistant.db.models import EventRecord, LogRecord, MetricSample, VCenter, VCenterAlarmInterval
from vcenter_event_assistant.db.session import get_engine, session_scope
from vcenter_event_assistant.services import incident_timeline_view as view_module
from vcenter_event_assistant.services.chat.aggregation_limiter import aggregation_slot
from vcenter_event_assistant.services.incident_timeline_view import ALARM_CLUES_LIMIT_MESSAGE, alarm_clues_window
from vcenter_event_assistant.settings_binding import require_settings

URL = "/api/incident-timeline/alarm-clues"
VIEW_URL = "/api/incident-timeline/view"
# 発生時刻。窓は 09:00〜10:30。
TRIGGERED = datetime(2026, 3, 22, 10, 0, 0, tzinfo=timezone.utc)
_keys = itertools.count(1)


def _at(minutes: float) -> datetime:
    """発生からの相対の時刻（負は発生より前）。"""
    return TRIGGERED + timedelta(minutes=minutes)


async def _vcenter(name: str = "vc-1") -> uuid.UUID:
    vid = uuid.uuid4()
    async with session_scope() as session:
        session.add(VCenter(id=vid, name=name, host="h", port=443, username="u", password="p"))
    return vid


async def _interval(vid: uuid.UUID, *, moid: str = "host-1", triggered: datetime = TRIGGERED) -> uuid.UUID:
    row_id = uuid.uuid4()
    async with session_scope() as session:
        session.add(VCenterAlarmInterval(
            id=row_id, vcenter_id=vid, instance_uuid="inst", alarm_key=f"k-{row_id}", alarm_moid="alarm-1",
            alarm_name="Host CPU usage", entity_moid=moid, entity_type="HostSystem", entity_name="esx-01",
            triggered_at=triggered, last_triggered_at=triggered, first_seen_at=triggered,
            last_seen_at=triggered + timedelta(minutes=10), ended_at=None, end_reason=None, gap_count=0,
            max_severity="red", last_severity="red", acknowledged=False,
        ))
    return row_id


async def _event(
    vid: uuid.UUID, minutes: float, event_type: str, *, moid: str | None = "host-1", score: int = 70,
    entity_name: str | None = None,
) -> None:
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=vid, occurred_at=_at(minutes), event_type=event_type, message=f"{event_type} message",
            entity_name=entity_name or ("esx-01" if moid == "host-1" else moid), entity_type="HostSystem",
            entity_moid=moid, notable_score=score, vmware_key=next(_keys),
        ))


async def _log(vid: uuid.UUID, minutes: float, message: str, *, host: str = "esx-01") -> None:
    async with session_scope() as session:
        session.add(LogRecord(
            vcenter_id=vid, collector_id="test.logs", source_id="src-1", host=host, log_kind="vmkernel",
            file_generation="g1", byte_offset=next(_keys), occurred_at=None,
            collected_at=_at(minutes), effective_at=_at(minutes), severity="critical", message=message,
        ))


async def _cpu(vid: uuid.UUID, minutes: float, value: float) -> None:
    async with session_scope() as session:
        session.add(MetricSample(
            vcenter_id=vid, sampled_at=_at(minutes), entity_type="HostSystem", entity_moid="host-1",
            entity_name="esx-01", metric_key="host.cpu.usage_pct", value=value,
        ))


async def _post(client: AsyncClient, interval_id: uuid.UUID, **extra: object) -> dict:
    r = await client.post(URL, json={"alarm_interval_id": str(interval_id), **extra})
    assert r.status_code == 200, r.text
    return r.json()


async def _owner_key(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> str:
    """テストのクライアントの利用者キー。/view を 1 回呼び、枠に渡った値を記録する。"""
    owners: list[str] = []
    original = view_module.aggregation_slot

    def spy(owner: str, **kwargs: int):
        owners.append(owner)
        return original(owner, **kwargs)

    monkeypatch.setattr(view_module, "aggregation_slot", spy)
    r = await client.post(VIEW_URL, json={"from": "2026-03-22T09:00:00Z", "to": "2026-03-22T10:30:00Z"})
    assert r.status_code == 200, r.text
    monkeypatch.setattr(view_module, "aggregation_slot", original)
    return owners[0]


@pytest.fixture(autouse=True)
def _fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    # 窓の終わりを「いま」で切らないよう、いまを発生の 2 時間後に固定する
    monkeypatch.setattr(view_module, "utcnow", lambda: TRIGGERED + timedelta(hours=2))


# --- 窓 ------------------------------------------------------------------------------------


def test_window_is_one_hour_before_to_thirty_minutes_after() -> None:
    assert alarm_clues_window(TRIGGERED, TRIGGERED + timedelta(hours=2)) == (_at(-60), _at(30))


def test_window_stops_at_now_and_is_truncated_to_seconds() -> None:
    triggered = TRIGGERED + timedelta(microseconds=500_000)
    now = TRIGGERED + timedelta(minutes=10, seconds=5, microseconds=900_000)
    assert alarm_clues_window(triggered, now) == (_at(-60), _at(10) + timedelta(seconds=5))


def test_window_is_never_empty_when_the_trigger_is_ahead_of_now() -> None:
    # 時計のずれで発生がいまより 1 時間以上先でも、窓は発生の 30 分後まで取る
    assert alarm_clues_window(TRIGGERED, _at(-120)) == (_at(-60), _at(30))


# --- 中身 ----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_the_target_and_the_window_of_the_alarm(client: AsyncClient) -> None:
    vid = await _vcenter()
    interval_id = await _interval(vid)
    data = await _post(client, interval_id)
    assert data["alarm_interval_id"] == str(interval_id)
    assert data["vcenter_id"] == str(vid)
    assert (data["alarm_name"], data["entity_moid"], data["entity_name"], data["entity_type"]) == (
        "Host CPU usage", "host-1", "esx-01", "HostSystem",
    )
    assert datetime.fromisoformat(data["from_utc"]) == _at(-60)
    assert datetime.fromisoformat(data["to_utc"]) == _at(30)
    assert datetime.fromisoformat(data["anchor_utc"]) == TRIGGERED


@pytest.mark.asyncio
async def test_first_signal_is_limited_to_the_alarm_target_and_window(client: AsyncClient) -> None:
    vid = await _vcenter()
    other_vid = await _vcenter("vc-2")
    interval_id = await _interval(vid)
    await _event(vid, -90, "BeforeWindow")  # 窓の前
    await _event(vid, -50, "OtherHost", moid="host-2")  # 別の対象
    await _event(other_vid, -45, "OtherVCenter")  # 別の vCenter の同じ moid
    await _event(vid, -20, "TheSignal")
    await _event(vid, 40, "AfterWindow")  # 窓の後
    data = await _post(client, interval_id)
    signal = data["first_signal"]
    assert "TheSignal" in signal["title"]
    assert signal["ref"]["entity_moid"] == "host-1"
    # 本文は後から引いて入れる
    assert signal["detail"] == "TheSignal message"


@pytest.mark.asyncio
async def test_logs_and_events_without_moid_are_matched_by_the_target_name(client: AsyncClient) -> None:
    vid = await _vcenter()
    interval_id = await _interval(vid)
    await _log(vid, -40, "vmkernel: lost access to volume")
    await _log(vid, -50, "other host", host="esx-02")  # 別のホストのログ
    data = await _post(client, interval_id)
    assert data["first_signal"]["kind"] == "log"
    assert data["first_signal"]["detail"] == "vmkernel: lost access to volume"

    # moid の無いイベントも、対象名の完全一致で拾う
    no_moid_vid = await _vcenter("vc-3")
    no_moid_interval = await _interval(no_moid_vid)
    await _event(no_moid_vid, -30, "NoMoid", moid=None, entity_name="esx-01")
    await _event(no_moid_vid, -35, "NoMoidOtherName", moid=None, entity_name="esx-01-old")
    assert "NoMoid" in (await _post(client, no_moid_interval))["first_signal"]["title"]
    assert "NoMoidOtherName" not in (await _post(client, no_moid_interval))["first_signal"]["title"]


@pytest.mark.asyncio
async def test_min_score_and_metric_thresholds_come_from_the_request(client: AsyncClient) -> None:
    vid = await _vcenter()
    interval_id = await _interval(vid)
    await _event(vid, -30, "LowScore", score=45)
    assert "LowScore" in (await _post(client, interval_id))["first_signal"]["title"]
    assert (await _post(client, interval_id, min_score=50))["first_signal"] is None

    metric_vid = await _vcenter("vc-metric")
    metric_interval = await _interval(metric_vid)
    for minute in (-20, -19, -18):
        await _cpu(metric_vid, minute, 85.0)
    signal = (await _post(client, metric_interval, sources=["metric"]))["first_signal"]
    assert signal is not None and signal["kind"] == "metric"
    assert (await _post(client, metric_interval, sources=["metric"], metric_threshold_cpu_pct=90))["first_signal"] is None


@pytest.mark.asyncio
async def test_new_event_types_compare_with_the_period_just_before_the_window(client: AsyncClient) -> None:
    vid = await _vcenter()
    interval_id = await _interval(vid)
    await _event(vid, -100, "Seen", score=10)  # 直前の 90 分（08:30〜09:00）にあった種別
    await _event(vid, -30, "Seen", score=10)
    await _event(vid, -10, "Fresh", score=10)
    data = await _post(client, interval_id)
    assert [t["event_type"] for t in data["new_event_types"]] == ["Fresh"]


@pytest.mark.asyncio
async def test_config_changes_run_from_the_window_start_to_the_trigger(client: AsyncClient) -> None:
    vid = await _vcenter()
    interval_id = await _interval(vid)
    await _event(vid, -30, "vim.event.HostConnectionLostEvent")
    await _event(vid, -15, "vim.event.EnteredMaintenanceModeEvent", score=30)
    await _event(vid, 0, "vim.event.ExitMaintenanceModeEvent", score=30)  # 発生と同じ時刻は含める
    await _event(vid, 10, "vim.event.EnteredMaintenanceModeEvent", score=30)  # 発生の後は含めない
    await _event(vid, -20, "vim.event.EnteredMaintenanceModeEvent", moid="host-2", score=30)  # 別の対象
    data = await _post(client, interval_id)
    assert data["config_changes_total"] == 2
    assert sum(data["config_change_counts"].values()) == 2
    assert data["config_changes"] is not None and len(data["config_changes"]) >= 1
    assert data["config_changes_truncated"] is False


@pytest.mark.asyncio
async def test_config_changes_are_none_without_events(client: AsyncClient) -> None:
    vid = await _vcenter()
    interval_id = await _interval(vid)
    await _event(vid, -15, "vim.event.EnteredMaintenanceModeEvent", score=30)
    data = await _post(client, interval_id, sources=["alert", "log"])
    assert data["config_changes"] is None
    assert data["config_changes_total"] == 0


@pytest.mark.asyncio
async def test_does_not_run_the_heavy_highlights(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("heavy highlight must not run for alarm clues")

    monkeypatch.setattr(view_module, "collect_baseline_comparison", boom)
    monkeypatch.setattr(view_module, "collect_new_log_patterns", boom)
    monkeypatch.setattr(view_module, "_collect_detected_patterns", boom)
    vid = await _vcenter()
    interval_id = await _interval(vid)
    await _event(vid, -20, "TheSignal")
    data = await _post(client, interval_id)
    assert data["first_signal"] is not None
    # 同じ差し替えで /view は落ちる（差し替えが効いていることの確かめ）
    with pytest.raises(AssertionError):
        await client.post(VIEW_URL, json={"from": "2026-03-22T09:00:00Z", "to": "2026-03-22T10:30:00Z"})


@pytest.mark.asyncio
async def test_does_not_run_the_overview_group_by(client: AsyncClient) -> None:
    """件数の推移は返さないので、イベントとログの時間帯ごとの GROUP BY（条件に合う全行を読む）を走らせない。"""
    vid = await _vcenter()
    interval_id = await _interval(vid)
    await _event(vid, -20, "TheSignal")
    await _log(vid, -10, "vmkernel: lost access to volume")
    engine = get_engine().sync_engine
    executed: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        executed.append(statement)

    def overview_queries() -> list[str]:
        return [sql for sql in executed if "GROUP BY" in sql and "bidx" in sql]

    sql_event.listen(engine, "before_cursor_execute", record)
    try:
        data = await _post(client, interval_id)
        assert data["first_signal"] is not None
        assert overview_queries() == []
        # 同じ範囲の /view では俯瞰の GROUP BY が走る（確かめ方が効いていることの確かめ）
        r = await client.post(VIEW_URL, json={"from": "2026-03-22T09:00:00Z", "to": "2026-03-22T10:30:00Z"})
        assert r.status_code == 200
        assert len(overview_queries()) == 2
    finally:
        sql_event.remove(engine, "before_cursor_execute", record)


# --- 誤り・上限 --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unknown_interval_is_404(client: AsyncClient) -> None:
    r = await client.post(URL, json={"alarm_interval_id": str(uuid.uuid4())})
    assert r.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"alarm_interval_id": "not-a-uuid"},
        {"alarm_interval_id": str(uuid.uuid4()), "from": "2026-03-22T00:00:00Z"},
        {"alarm_interval_id": str(uuid.uuid4()), "sources": []},
        {"alarm_interval_id": str(uuid.uuid4()), "min_score": 101},
    ],
)
async def test_invalid_request_is_422(client: AsyncClient, body: dict) -> None:
    assert (await client.post(URL, json=body)).status_code == 422


@pytest.mark.asyncio
async def test_too_many_rows_is_422(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    vid = await _vcenter()
    interval_id = await _interval(vid)
    for minute in (-30, -20, -10):
        await _event(vid, minute, f"E{minute}")
    monkeypatch.setattr(require_settings(), "context_aggregation_max_rows", 2)
    r = await client.post(URL, json={"alarm_interval_id": str(interval_id)})
    assert r.status_code == 422
    # 窓も対象も利用者が変えられないので、/view の対処（期間・vCenter）は案内しない
    assert r.json()["detail"] == ALARM_CLUES_LIMIT_MESSAGE


@pytest.mark.asyncio
async def test_uses_its_own_slot_so_the_main_view_and_the_clues_do_not_block_each_other(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = require_settings()
    monkeypatch.setattr(settings, "context_aggregation_concurrency", 2)
    monkeypatch.setattr(settings, "context_aggregation_concurrency_per_user", 1)
    vid = await _vcenter()
    interval_id = await _interval(vid)
    owner = await _owner_key(client, monkeypatch)
    view_body = {"from": "2026-03-22T09:00:00Z", "to": "2026-03-22T10:30:00Z"}
    # 本体の集計が枠を持っている間も、手掛かりは動く（本体は 503）
    with aggregation_slot(owner, global_limit=2, per_owner_limit=1):
        assert (await client.post(VIEW_URL, json=view_body)).status_code == 503
        assert (await client.post(URL, json={"alarm_interval_id": str(interval_id)})).status_code == 200
    # 手掛かりが枠を持っている間も、本体は動く。手掛かりの 2 本目は 503
    with aggregation_slot(f"{owner}:alarm-clues", global_limit=2, per_owner_limit=1):
        assert (await client.post(VIEW_URL, json=view_body)).status_code == 200
        r = await client.post(URL, json={"alarm_interval_id": str(interval_id)})
        assert r.status_code == 503
        assert r.headers.get("retry-after")


@pytest.mark.asyncio
async def test_clues_are_limited_to_one_per_user_even_if_the_setting_allows_more(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = require_settings()
    monkeypatch.setattr(settings, "context_aggregation_concurrency", 10)
    monkeypatch.setattr(settings, "context_aggregation_concurrency_per_user", 5)
    vid = await _vcenter()
    interval_id = await _interval(vid)
    owner = await _owner_key(client, monkeypatch)
    with aggregation_slot(f"{owner}:alarm-clues", global_limit=10, per_owner_limit=1):
        assert (await client.post(URL, json={"alarm_interval_id": str(interval_id)})).status_code == 503
