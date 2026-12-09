"""POST /api/incident-timeline/alarm-clues のテスト。

アラーム区間の対象（vCenter と moid）と発生の前後（1 時間前〜30 分後）に絞って、最初の兆候・新しい種別・
構成変更を返す。本体の集計（/view）とは別の利用者キーで枠を数える。
"""

from __future__ import annotations

import itertools
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import event as sql_event
from sqlalchemy import text

from vcenter_event_assistant.db.models import (
    EventEntity,
    EventRecord,
    LogRecord,
    MetricSample,
    VCenter,
    VCenterAlarmInterval,
)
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


async def _interval(
    vid: uuid.UUID, *, moid: str = "host-1", triggered: datetime = TRIGGERED, entity_type: str = "HostSystem",
    entity_name: str = "esx-01",
) -> uuid.UUID:
    row_id = uuid.uuid4()
    async with session_scope() as session:
        session.add(VCenterAlarmInterval(
            id=row_id, vcenter_id=vid, instance_uuid="inst", alarm_key=f"k-{row_id}", alarm_moid="alarm-1",
            alarm_name="Host CPU usage", entity_moid=moid, entity_type=entity_type, entity_name=entity_name,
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


# --- 配下の対象（Issue #573 の PR E） -------------------------------------------------------------


async def _member_event(
    vid: uuid.UUID, minutes: float, event_type: str, *, moid: str | None, entity_type: str | None = "HostSystem",
    role: str = "computeResource", parent: str = "domain-c1", score: int = 70,
) -> None:
    """配下の対象のイベント。子の表に、所属（``role``）として ``parent`` を持つ。"""
    entities = [EventEntity(
        vcenter_id=vid, role=role, entity_type=None, entity_moid=parent, entity_name=parent, position=0,
        is_primary=False,
    )]
    if moid is not None:
        kind = "host" if entity_type in ("HostSystem", None) else "vm"
        entities.append(EventEntity(
            vcenter_id=vid, role=kind, entity_type=entity_type, entity_moid=moid, entity_name=moid, position=0,
            is_primary=True,
        ))
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=vid, occurred_at=_at(minutes), event_type=event_type, message=f"{event_type} message",
            entity_name=moid, entity_type=entity_type, entity_moid=moid, notable_score=score, vmware_key=next(_keys),
            entities=entities,
        ))


async def _cluster_interval(vid: uuid.UUID) -> uuid.UUID:
    return await _interval(vid, moid="domain-c1", entity_type="ClusterComputeResource", entity_name="cl01")


@pytest.mark.asyncio
async def test_host_alarm_has_no_member_fields(client: AsyncClient) -> None:
    """ホストのアラームは今のまま。配下の項目は空で、新しい種別に配下の件数を付けない。"""
    vid = await _vcenter()
    interval_id = await _interval(vid)
    await _event(vid, -10, "Fresh")
    data = await _post(client, interval_id)
    assert (data["member_scope"], data["member_entity_types"], data["member_first_signal"]) == (None, None, None)
    assert (data["member_events_truncated"], data["member_events_total"], data["member_omitted_reason"]) == (False, None, None)
    assert [t["member_count"] for t in data["new_event_types"]] == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_cluster_alarm_includes_member_events_apart_from_the_first_signal(client: AsyncClient) -> None:
    """配下のホストのイベントは、配下の最初の兆候と新しい種別に入る。最初の兆候はアラームの対象だけで決める。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    await _event(vid, -20, "ClusterOwn", moid="domain-c1", entity_name="cl01")
    await _member_event(vid, -40, "esx.problem.storage.apd.start", moid="host-1")
    await _member_event(vid, -30, "esx.problem.storage.apd.start", moid="host-2")
    await _member_event(vid, -25, "VmFailoverFailed", moid="vm-1", entity_type="VirtualMachine")
    data = await _post(client, interval_id)
    assert (data["member_scope"], data["member_entity_types"]) == ("cluster", "hosts_and_vms")
    assert data["first_signal"]["title"] == "ClusterOwn"
    assert data["first_signal"]["entity_match"] == "primary"
    member = data["member_first_signal"]
    assert (member["title"], member["entity_match"]) == ("esx.problem.storage.apd.start", "member")
    assert member["detail"] == "esx.problem.storage.apd.start message"
    counts = {t["event_type"]: (t["count"], t["member_count"]) for t in data["new_event_types"]}
    assert counts == {"ClusterOwn": (1, 0), "esx.problem.storage.apd.start": (2, 2), "VmFailoverFailed": (1, 1)}
    assert (data["member_events_truncated"], data["member_events_total"]) == (False, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_an_event_of_the_target_and_a_member_is_counted_once_as_primary(client: AsyncClient) -> None:
    """主な対象がクラスタのイベントにも所属が付く。配下には重ねず、primary として 1 件に数える。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=vid, occurred_at=_at(-20), event_type="ClusterOwn", message="m", entity_name="cl01",
            entity_type="ClusterComputeResource", entity_moid="domain-c1", notable_score=70, vmware_key=next(_keys),
            entities=[EventEntity(
                vcenter_id=vid, role="computeResource", entity_type="ClusterComputeResource", entity_moid="domain-c1",
                entity_name="cl01", position=0, is_primary=False,
            )],
        ))
    data = await _post(client, interval_id)
    assert data["first_signal"]["entity_match"] == "primary"
    assert data["member_first_signal"] is None
    assert [(t["event_type"], t["count"], t["member_count"]) for t in data["new_event_types"]] == [("ClusterOwn", 1, 0)]
    assert data["member_events_total"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_datacenter_alarm_includes_hosts_only_and_event_ex_without_a_type(client: AsyncClient) -> None:
    """データセンターはホストだけ。種別が NULL で moid が host- の EventEx も入れる。VM は入れない。"""
    vid = await _vcenter()
    interval_id = await _interval(vid, moid="datacenter-1", entity_type="Datacenter", entity_name="dc01")
    await _member_event(vid, -40, "VmPoweredOff", moid="vm-1", entity_type="VirtualMachine", role="datacenter", parent="datacenter-1")
    await _member_event(vid, -30, "esx.problem.net.lost", moid="host-9", entity_type=None, role="datacenter", parent="datacenter-1")
    data = await _post(client, interval_id)
    assert (data["member_scope"], data["member_entity_types"]) == ("datacenter", "hosts")
    assert data["member_first_signal"]["title"] == "esx.problem.net.lost"
    assert [(t["event_type"], t["member_count"]) for t in data["new_event_types"]] == [("esx.problem.net.lost", 1)]


@pytest.mark.asyncio
async def test_folder_alarm_does_not_include_members(client: AsyncClient) -> None:
    vid = await _vcenter()
    interval_id = await _interval(vid, moid="group-v1", entity_type="Folder", entity_name="vms")
    await _member_event(vid, -30, "VmPoweredOff", moid="vm-1", entity_type="VirtualMachine", parent="group-v1", role="parent")
    data = await _post(client, interval_id)
    assert (data["member_scope"], data["member_first_signal"]) == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_member_events_follow_the_window_vcenter_and_min_score(client: AsyncClient) -> None:
    """窓の外・別の vCenter の同じ moid・min_score より低い配下のイベントは入らない。"""
    vid = await _vcenter()
    other_vid = await _vcenter("vc-2")
    interval_id = await _cluster_interval(vid)
    await _member_event(vid, -90, "BeforeWindow", moid="host-1")
    await _member_event(vid, 40, "AfterWindow", moid="host-1")
    await _member_event(other_vid, -30, "OtherVCenter", moid="host-1")
    await _member_event(vid, -30, "LowScore", moid="host-1", score=5)
    await _member_event(vid, -20, "Kept", moid="host-1")
    data = await _post(client, interval_id, min_score=40)
    assert data["member_first_signal"]["title"] == "Kept"
    assert [t["event_type"] for t in data["new_event_types"]] == ["Kept"]
    assert data["member_events_total"] == 1


@pytest.mark.asyncio
async def test_member_types_seen_just_before_the_window_are_not_new(client: AsyncClient) -> None:
    """比べる先（直前の同じ長さの期間）にも配下を含める。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    await _member_event(vid, -100, "Seen", moid="host-2", score=10)
    await _member_event(vid, -30, "Seen", moid="host-1")
    await _member_event(vid, -20, "Fresh", moid="host-1")
    data = await _post(client, interval_id)
    assert [t["event_type"] for t in data["new_event_types"]] == ["Fresh"]


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_member_events_are_cut_at_the_limit_by_score_then_time(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    monkeypatch.setattr(require_settings(), "alarm_clues_member_event_limit", 2)
    await _member_event(vid, -50, "Low", moid="host-1", score=50)
    await _member_event(vid, -40, "HighLater", moid="host-2", score=90)
    await _member_event(vid, -45, "HighEarlier", moid="host-3", score=90)
    data = await _post(client, interval_id)
    assert (data["member_events_truncated"], data["member_events_total"]) == (True, 3)
    # 残すのはスコアの高い 2 件。最初の兆候は残した中で最も早いもの。
    assert data["member_first_signal"]["title"] == "HighEarlier"
    assert sorted(t["event_type"] for t in data["new_event_types"]) == ["HighEarlier", "HighLater"]


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_members_are_skipped_when_the_window_has_too_many_events(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    monkeypatch.setattr(view_module, "ALARM_CLUES_MEMBER_SCAN_LIMIT", 2)
    for minute in (-40, -30, -20):
        await _member_event(vid, minute, f"E{minute}", moid="host-1")
    data = await _post(client, interval_id)
    assert data["member_scope"] == "cluster"
    assert (data["member_omitted_reason"], data["member_events_truncated"]) == ("too_many_events", True)
    assert (data["member_first_signal"], data["member_events_total"]) == (None, None)
    assert data["new_event_types"] == []


@pytest.mark.asyncio
async def test_member_config_changes_join_the_config_change_cards(client: AsyncClient) -> None:
    """配下のホストの構成変更（スコアの低いものを含む）も、発生までの構成変更のカードに入る。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    await _member_event(vid, -15, "vim.event.EnteredMaintenanceModeEvent", moid="host-1", score=30)
    await _member_event(vid, 10, "vim.event.ExitMaintenanceModeEvent", moid="host-1", score=30)  # 発生の後
    data = await _post(client, interval_id)
    assert data["config_changes_total"] == 1
    assert [c["entity_moid"] for c in data["config_changes"]] == ["host-1"]


@pytest.mark.asyncio
async def test_member_events_do_not_count_toward_the_422_limit(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """422 はアラームの対象のイベントだけで判定する。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    for minute in (-40, -30, -20):
        await _member_event(vid, minute, f"E{minute}", moid="host-1")
    monkeypatch.setattr(require_settings(), "context_aggregation_max_rows", 2)
    data = await _post(client, interval_id)
    assert data["member_events_total"] == 3


@pytest.mark.asyncio
async def test_member_config_changes_survive_the_member_limit(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """配下の一覧を上限で切っても、min_score 以上の配下の構成変更はカードから落ちない。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    monkeypatch.setattr(require_settings(), "alarm_clues_member_event_limit", 1)
    await _member_event(vid, -30, "HighScore", moid="host-1", score=90)
    await _member_event(vid, -15, "vim.event.EnteredMaintenanceModeEvent", moid="host-2", score=50)
    data = await _post(client, interval_id, min_score=40)
    assert data["member_events_truncated"] is True
    assert data["config_changes_total"] == 1
    assert [c["entity_moid"] for c in data["config_changes"]] == ["host-2"]


@pytest.mark.asyncio
async def test_member_config_changes_are_cut_apart_from_the_target(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """配下の構成変更を上限で切っても、アラームの対象そのものの古い構成変更は落とさない（計画書 5.3）。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    monkeypatch.setattr(view_module, "CONFIG_CHANGE_MAX_ROWS", 1)
    await _event(vid, -50, "vim.event.EnteredMaintenanceModeEvent", moid="domain-c1", entity_name="cl01", score=30)
    await _member_event(vid, -20, "vim.event.EnteredMaintenanceModeEvent", moid="host-1", score=30)
    await _member_event(vid, -10, "vim.event.ExitMaintenanceModeEvent", moid="host-2", score=30)
    data = await _post(client, interval_id)
    assert sorted(c["entity_moid"] for c in data["config_changes"]) == ["domain-c1", "host-2"]
    assert (data["config_changes_truncated"], data["member_config_changes_truncated"]) == (False, True)


@pytest.mark.asyncio
async def test_target_config_cutoff_does_not_drop_member_config_changes(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """アラームの対象の構成変更を上限で切っても、切れていない配下の古い構成変更は落とさない（PR #635 の Codex の指摘）。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    monkeypatch.setattr(view_module, "CONFIG_CHANGE_MAX_ROWS", 1)
    await _event(vid, -50, "vim.event.EnteredMaintenanceModeEvent", moid="domain-c1", entity_name="cl01", score=30)
    await _event(vid, -10, "vim.event.ExitMaintenanceModeEvent", moid="domain-c1", entity_name="cl01", score=30)
    await _member_event(vid, -40, "vim.event.EnteredMaintenanceModeEvent", moid="host-1", score=30)
    data = await _post(client, interval_id, min_score=40)
    assert sorted(c["entity_moid"] for c in data["config_changes"]) == ["domain-c1", "host-1"]
    assert data["config_changes_total"] == 2
    assert (data["config_changes_truncated"], data["member_config_changes_truncated"]) == (True, False)


@pytest.mark.asyncio
async def test_member_config_cutoff_is_the_oldest_kept_row(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """配下の構成変更の打ち切りの時刻は、残した行のいちばん古いもの。補った行だけからは決めない（PR #635 の Codex の指摘）。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    monkeypatch.setattr(view_module, "CONFIG_CHANGE_MAX_ROWS", 2)
    await _member_event(vid, -10, "vim.event.EnteredMaintenanceModeEvent", moid="host-1", score=30)
    await _member_event(vid, -20, "vim.event.EnteredMaintenanceModeEvent", moid="host-2", score=50)
    await _member_event(vid, -30, "vim.event.EnteredMaintenanceModeEvent", moid="host-3", score=50)
    await _member_event(vid, -40, "vim.event.EnteredMaintenanceModeEvent", moid="host-4", score=50)
    data = await _post(client, interval_id, min_score=40)
    assert sorted(c["entity_moid"] for c in data["config_changes"]) == ["host-1", "host-2"]
    assert data["member_config_changes_truncated"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_events_matched_as_the_target_are_not_counted_again_as_members(client: AsyncClient) -> None:
    """関連する対象として拾ったイベントと、moid が無く名前で拾ったイベントは、配下に重ねない。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=vid, occurred_at=_at(-30), event_type="RelatedOne", message="m", entity_name="esx-01",
            entity_type="HostSystem", entity_moid="host-1", notable_score=70, vmware_key=next(_keys),
            entities=[
                EventEntity(vcenter_id=vid, role="computeResource", entity_type=None, entity_moid="domain-c1",
                            entity_name="cl01", position=0, is_primary=False),
                EventEntity(vcenter_id=vid, role="newParent", entity_type=None, entity_moid="domain-c1",
                            entity_name="cl01", position=0, is_primary=False),
            ],
        ))
        session.add(EventRecord(
            vcenter_id=vid, occurred_at=_at(-20), event_type="NamedOne", message="m", entity_name="cl01",
            entity_type="HostSystem", entity_moid=None, notable_score=70, vmware_key=next(_keys),
            entities=[EventEntity(vcenter_id=vid, role="computeResource", entity_type=None, entity_moid="domain-c1",
                                  entity_name="cl01", position=0, is_primary=False)],
        ))
    data = await _post(client, interval_id)
    assert data["first_signal"]["title"] == "RelatedOne"
    assert data["first_signal"]["entity_match"] == "related"
    assert data["member_first_signal"] is None
    counts = {t["event_type"]: (t["count"], t["member_count"]) for t in data["new_event_types"]}
    assert counts == {"RelatedOne": (1, 0), "NamedOne": (1, 0)}


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_cluster_members_are_hosts_and_vms_only(client: AsyncClient) -> None:
    """所属の役割を持つほかの種類（リソースプールなど）は入れない。種別が NULL なら moid の接頭辞で決める。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    await _member_event(vid, -40, "ResourcePoolEvent", moid="resgroup-1", entity_type="ResourcePool")
    await _member_event(vid, -30, "VmEventEx", moid="vm-7", entity_type=None)
    await _member_event(vid, -25, "HostEventEx", moid="host-7", entity_type=None)
    data = await _post(client, interval_id)
    assert sorted(t["event_type"] for t in data["new_event_types"]) == ["HostEventEx", "VmEventEx"]
    assert data["member_events_total"] == 2


@pytest.mark.asyncio
async def test_members_are_skipped_when_the_previous_period_has_too_many_events(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """比べる先（直前の同じ長さの期間）が多すぎるときも、配下を含めない。"""
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    monkeypatch.setattr(view_module, "ALARM_CLUES_MEMBER_SCAN_LIMIT", 2)
    for minute in (-150, -140, -130):
        await _event(vid, minute, f"Prev{minute}", moid="host-9")
    await _member_event(vid, -20, "Kept", moid="host-1")
    data = await _post(client, interval_id)
    assert data["member_omitted_reason"] == "too_many_events"


@pytest.mark.asyncio
@pytest.mark.parametrize("incident_db", ["postgres"], indirect=True)
async def test_member_query_probes_entities_per_event_on_postgres(
    client: AsyncClient, capsys: pytest.CaptureFixture[str],
) -> None:
    """窓の外に同じクラスタの所属の行が多くても結果は正しく、子の表は窓の中のイベントごとの SubPlan で引く。

    PostgreSQL が EXISTS を Hash Semi Join にすると、子の表でそのクラスタの所属の行を保持期間の全体ぶん読む。
    相関のスカラー副問い合わせ（``LIMIT 1``）は結合に引き上げられないので、計画の形は統計に左右されない。
    子の表の索引の選び方は統計に左右されるので、固定せずに計画を CI のログに出す。
    """
    vid = await _vcenter()
    interval_id = await _cluster_interval(vid)
    async with session_scope() as session:
        for i in range(3000):
            session.add(EventRecord(
                vcenter_id=vid, occurred_at=_at(-24 * 60 - i), event_type="Old", message="m", entity_name=f"esx-{i}",
                entity_type="HostSystem", entity_moid=f"host-{i % 50}", notable_score=70, vmware_key=next(_keys),
                entities=[EventEntity(vcenter_id=vid, role="computeResource", entity_type=None, entity_moid="domain-c1",
                                      entity_name="cl01", position=0, is_primary=False)],
            ))
    await _member_event(vid, -30, "Inside", moid="host-1")
    data = await _post(client, interval_id)
    assert data["member_events_total"] == 1
    assert [t["event_type"] for t in data["new_event_types"]] == ["Inside"]

    async with session_scope() as session:
        await session.execute(text("ANALYZE events"))
        await session.execute(text("ANALYZE event_entities"))
        member = view_module._MemberScope("cluster", "computeResource", "hosts_and_vms", vid, "domain-c1")
        for stmt in view_module.member_statements_for_explain(member, _at(-60), _at(30), min_score=0, limit=2000, types=["Old", "Inside"],
        ):
            plan = await _explain(session, stmt)
            with capsys.disabled():
                print("\nmember query plan:", json.dumps(plan, ensure_ascii=False))
            probes = list(_nodes_on(plan[0]["Plan"], "event_entities"))
            assert probes, plan
            for ancestors in probes:
                assert any(node.get("Parent Relationship") == "SubPlan" for node in ancestors), plan
                assert not any(node["Node Type"] in ("Hash Join", "Merge Join", "Hash") for node in ancestors), plan


async def _explain(session: Any, stmt: Any) -> Any:
    # IN の一覧を展開するため、テストの値を SQL に埋め込む（値はこのテストで作ったものだけ）
    sql = str(stmt.compile(dialect=session.get_bind().dialect, compile_kwargs={"literal_binds": True}))
    conn = await session.connection()
    plan = (await conn.exec_driver_sql("EXPLAIN (FORMAT JSON) " + sql)).scalar_one()
    return json.loads(plan) if isinstance(plan, str) else plan


def _nodes_on(node: dict[str, Any], relation: str, ancestors: tuple[dict[str, Any], ...] = ()) -> Any:
    """``relation`` を読む節ごとに、根からその節までの節の並び。"""
    path = (*ancestors, node)
    if node.get("Relation Name") == relation:
        yield path
    for child in node.get("Plans", []):
        yield from _nodes_on(child, relation, path)

