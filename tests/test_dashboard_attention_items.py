"""概要の「対処が必要なもの」の API（Issue #542）。

発火中のアラートと、直近 24 時間に検知した障害パターンの件数と先頭の行を返す。
"""

from __future__ import annotations

import asyncio
import itertools
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from vcenter_event_assistant.db.models import (
    AlertRule,
    AlertState,
    EventEntity,
    EventRecord,
    InventoryObject,
    InventoryRelation,
    InventorySyncRun,
    InventorySyncState,
    MetricSample,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    event_pattern_context_key,
    metric_context_key,
)
from vcenter_event_assistant.services.dashboard_attention import reset_detected_patterns_cache
from vcenter_event_assistant.services.event_patterns.query import PatternQueryResult

LOST = "vim.event.HostConnectionLostEvent"
APD = "esx.problem.storage.apd.start"
TIMEOUT = "esx.problem.storage.apd.timeout"
_KEYS = itertools.count(1)


async def _vc(name: str = "vc") -> uuid.UUID:
    async with session_scope() as session:
        vc = VCenter(name=name, host="h", port=443, username="u", password="p")
        session.add(vc)
        await session.flush()
        return vc.id


def _host(moid: str = "host-1", name: str = "esxi-1") -> dict:
    return dict(
        entity_moid=moid, role="host", entity_type="HostSystem", entity_name=name, position=0, is_primary=False
    )


async def _seed(vid: uuid.UUID, specs: list[tuple[datetime, str, dict]]) -> None:
    async with session_scope() as session:
        for at, event_type, entity in specs:
            session.add(
                EventRecord(
                    vcenter_id=vid,
                    occurred_at=at,
                    event_type=event_type,
                    vmware_key=next(_KEYS),
                    message="",
                    entities=[EventEntity(vcenter_id=vid, **entity)],
                )
            )


async def _rule(name: str, *, rule_type: str = "event_score", level: str = "warning", enabled: bool = True) -> int:
    async with session_scope() as session:
        rule = AlertRule(name=name, rule_type=rule_type, alert_level=level, is_enabled=enabled, config={})
        session.add(rule)
        await session.flush()
        return rule.id


async def _state(rule_id: int, key: str, fired_at: datetime, state: str = "firing") -> None:
    async with session_scope() as session:
        session.add(AlertState(rule_id=rule_id, state=state, context_key=key, fired_at=fired_at))


# --- 発火中のアラート ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_firing_alerts_count_matches_attention_and_sorts_by_level_then_time(client: AsyncClient) -> None:
    now = datetime.now(timezone.utc)
    warning = await _rule("warn-rule", level="warning")
    critical = await _rule("crit-rule", level="critical")
    error = await _rule("err-rule", level="error")
    disabled = await _rule("off-rule", level="critical", enabled=False)
    await _state(warning, "TypeA", now - timedelta(minutes=1))
    await _state(warning, "TypeB", now - timedelta(minutes=2))
    await _state(critical, "TypeC", now - timedelta(hours=3))
    await _state(error, "TypeD", now - timedelta(minutes=5))
    await _state(error, "TypeE", now - timedelta(minutes=6), state="resolved")
    await _state(disabled, "TypeF", now)

    body = (await client.get("/api/dashboard/firing-alerts")).json()
    attention = (await client.get("/api/dashboard/attention")).json()

    assert body["total"] == attention["firing_alerts"] == 4
    assert body["enabled_rule_count"] == 3
    # 重大度の高い順、同じ重大度では新しい順。先頭の 3 行だけを返す
    assert [(row["rule_name"], row["context_key"]) for row in body["items"]] == [
        ("crit-rule", "TypeC"),
        ("err-rule", "TypeD"),
        ("warn-rule", "TypeA"),
    ]
    first = body["items"][0]
    assert first["alert_level"] == "critical"
    assert first["rule_type"] == "event_score"
    assert first["fired_at"].endswith("Z")
    # event_score のアラートは vCenter にまたがるので、対象は無い
    assert first["vcenter_id"] is None and first["entity_moid"] is None and first["entity_name"] is None


@pytest.mark.asyncio
async def test_firing_alerts_resolve_targets_like_alert_history(client: AsyncClient) -> None:
    now = datetime.now(timezone.utc)
    vid = await _vc("vc-alert")
    await _seed(vid, [(now - timedelta(minutes=10), LOST, _host("host-9", "esxi-nine"))])
    async with session_scope() as session:
        session.add(
            MetricSample(
                vcenter_id=vid,
                sampled_at=now - timedelta(minutes=5),
                entity_type="HostSystem",
                entity_moid="host-7",
                entity_name="esxi-seven",
                metric_key="host.cpu.usage_pct",
                value=99.0,
            )
        )
    pattern_rule = await _rule("pattern-rule", rule_type="event_pattern", level="error")
    metric_rule = await _rule("metric-rule", rule_type="metric_threshold", level="error")
    async with session_scope() as session:
        rule = await session.get(AlertRule, metric_rule)
        assert rule is not None
        rule.config = {"metric_key": "host.cpu.usage_pct"}
    await _state(pattern_rule, event_pattern_context_key(vid, "host-9", "host-conn-flapping"), now - timedelta(minutes=2))
    await _state(metric_rule, metric_context_key(vid, "host-7"), now - timedelta(minutes=3))

    items = (await client.get("/api/dashboard/firing-alerts")).json()["items"]
    assert [(row["vcenter_id"], row["entity_moid"], row["entity_name"]) for row in items] == [
        (str(vid), "host-9", "esxi-nine"),
        (str(vid), "host-7", "esxi-seven"),
    ]
    assert {row["vcenter_name"] for row in items} == {"vc-alert"}


@pytest.mark.asyncio
async def test_firing_alerts_empty_reports_rule_count(client: AsyncClient) -> None:
    body = (await client.get("/api/dashboard/firing-alerts")).json()
    assert body == {"total": 0, "enabled_rule_count": 0, "items": []}


# --- 障害パターン --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_detected_patterns_last_24h_sorted_by_level_then_time(client: AsyncClient) -> None:
    now = datetime.now(timezone.utc)
    vid = await _vc("vc-pattern")
    # 2 時間前: ホストの切断の繰り返し（エラー）。1 時間前: APD のタイムアウト（クリティカル）
    two_hours = now - timedelta(hours=2)
    await _seed(vid, [(two_hours + timedelta(minutes=m), LOST, _host()) for m in (0, 10, 20)])
    one_hour = now - timedelta(hours=1)
    await _seed(vid, [(one_hour, APD, _host("host-2", "esxi-2")), (one_hour + timedelta(minutes=5), TIMEOUT, _host("host-2", "esxi-2"))])
    # 30 時間前の検知は直近 24 時間の外
    old = now - timedelta(hours=30)
    await _seed(vid, [(old + timedelta(minutes=m), LOST, _host("host-3", "esxi-3")) for m in (0, 10, 20)])

    body = (await client.get("/api/dashboard/detected-patterns")).json()
    assert body["total"] == body["rows_total"] == 2
    assert body["omitted_patterns"] == []
    assert body["pattern_count"] >= 8
    assert [(row["pattern_id"], row["level"], row["entity_moid"]) for row in body["items"]] == [
        ("apd-timeout", "critical", "host-2"),
        ("host-conn-flapping", "error", "host-1"),
    ]
    first = body["items"][0]
    assert first["title"] == "APD のタイムアウト"
    assert first["vcenter_id"] == str(vid) and first["vcenter_name"] == "vc-pattern"
    assert first["entity_name"] == "esxi-2"
    assert first["event_count"] == 2
    assert datetime.fromisoformat(first["first_utc"]) == one_hour
    assert datetime.fromisoformat(first["last_utc"]) == one_hour + timedelta(minutes=5)
    assert body["evaluated_at"].endswith("Z")


@pytest.mark.asyncio
async def test_detected_patterns_returns_at_most_three_rows(client: AsyncClient) -> None:
    now = datetime.now(timezone.utc)
    vid = await _vc()
    for i in range(5):
        base = now - timedelta(hours=i + 1)
        await _seed(vid, [(base + timedelta(minutes=m), LOST, _host(f"host-{i}", f"esxi-{i}")) for m in (0, 10, 20)])
    body = (await client.get("/api/dashboard/detected-patterns")).json()
    assert body["total"] == 5
    assert [row["entity_moid"] for row in body["items"]] == ["host-0", "host-1", "host-2"]


@pytest.mark.asyncio
async def test_detected_patterns_are_cached_briefly(client: AsyncClient) -> None:
    """概要の自動更新のたびに全 vCenter で判定しない。短い間は同じ判定の結果を返す。"""
    now = datetime.now(timezone.utc)
    vid = await _vc()
    first = (await client.get("/api/dashboard/detected-patterns")).json()
    assert first["total"] == 0
    await _seed(vid, [(now - timedelta(minutes=m), LOST, _host()) for m in (30, 20, 10)])
    cached = (await client.get("/api/dashboard/detected-patterns")).json()
    assert cached["total"] == 0
    assert cached["evaluated_at"] == first["evaluated_at"]
    reset_detected_patterns_cache()
    fresh = (await client.get("/api/dashboard/detected-patterns")).json()
    assert fresh["total"] == 1


@pytest.mark.asyncio
async def test_detected_patterns_concurrent_misses_run_detection_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """使い回しが切れた瞬間に要求が重なっても、判定は 1 回にまとめ、待っていた要求は同じ結果を返す。"""
    from vcenter_event_assistant.services import dashboard_attention

    calls = 0
    release = asyncio.Event()

    async def slow_query(*_args: object, **_kwargs: object) -> PatternQueryResult:
        nonlocal calls
        calls += 1
        await release.wait()
        return PatternQueryResult([], [], [])

    monkeypatch.setattr(dashboard_attention, "query_event_patterns", slow_query)
    tasks = [asyncio.create_task(dashboard_attention.detected_patterns_last_24h(None)) for _ in range(3)]  # type: ignore[arg-type]
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(*tasks)
    assert calls == 1
    assert results[0] is results[1] is results[2]


@pytest.mark.asyncio
async def test_detected_patterns_failure_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """判定が例外になったら覚えず、次の要求で判定し直す。"""
    from vcenter_event_assistant.services import dashboard_attention

    calls = 0

    async def flaky_query(*_args: object, **_kwargs: object) -> PatternQueryResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("db down")
        return PatternQueryResult([], [], [])

    monkeypatch.setattr(dashboard_attention, "query_event_patterns", flaky_query)
    with pytest.raises(RuntimeError):
        await dashboard_attention.detected_patterns_last_24h(None)  # type: ignore[arg-type]
    result = await dashboard_attention.detected_patterns_last_24h(None)  # type: ignore[arg-type]
    assert calls == 2
    assert result.detections == []


PDL = "esx.problem.scsi.device.state.permanentloss"


async def _seed_pdl(vid: uuid.UUID, at: datetime, host: dict, device: str) -> None:
    async with session_scope() as session:
        session.add(EventRecord(
            vcenter_id=vid, occurred_at=at, event_type=PDL, vmware_key=next(_KEYS),
            message=f"Device {device} has been removed or is permanently inaccessible.",
            entities=[EventEntity(vcenter_id=vid, **host)],
        ))


@pytest.mark.asyncio
async def test_detected_patterns_count_a_group_as_one_row(client: AsyncClient) -> None:
    """同じデバイスの PDL を 2 台で検知すると、概要の行では 1 件と数える（Issue #573 の PR D）。"""
    now = datetime.now(timezone.utc)
    vid = await _vc("vc-group")
    pdl_at = now - timedelta(hours=1)
    await _seed_pdl(vid, pdl_at, _host("host-1", "esxi-1"), "naa.600A01")
    await _seed_pdl(vid, pdl_at + timedelta(minutes=1), _host("host-2", "esxi-2"), "naa.600a01")
    flap = now - timedelta(hours=2)
    await _seed(vid, [(flap + timedelta(minutes=m), LOST, _host("host-3", "esxi-3")) for m in (0, 10, 20)])
    for i in range(3):
        base = now - timedelta(hours=3 + i)
        await _seed(vid, [(base + timedelta(minutes=m), LOST, _host(f"host-{9 + i}", f"esxi-{9 + i}")) for m in (0, 10, 20)])

    body = (await client.get("/api/dashboard/detected-patterns")).json()
    # total はホストごとの検知の数のまま。rows_total はまとまりを 1 件と数える。
    assert (body["total"], body["rows_total"]) == (6, 5)
    group, flapping, _ = body["items"]
    assert group["pattern_id"] == "pdl"
    assert group["group"] == {
        "scope_kind": "device", "scope_moid": None, "scope_name": None, "device_id": "naa.600a01",
        "host_count": 2, "first_utc": group["group"]["first_utc"], "last_utc": group["group"]["last_utc"],
        "event_count": 2,
    }
    assert datetime.fromisoformat(group["group"]["first_utc"]) == pdl_at
    assert datetime.fromisoformat(group["group"]["last_utc"]) == pdl_at + timedelta(minutes=1)
    # 表示のデバイス ID と、古い画面のための検知の項目は、代表のメンバー（新しい方の host-2）の値。
    assert (group["entity_moid"], group["device_id"]) == ("host-2", "naa.600a01")
    assert (flapping["pattern_id"], flapping["entity_moid"], flapping["group"]) == ("host-conn-flapping", "host-3", None)


async def _inventory(vid: uuid.UUID, now: datetime, clusters: dict[str, str]) -> None:
    """同期の状態・観測・host_cluster の関係を 3 時間前から有効として保存する（タイムラインの B2 のテストと同じ形）。"""
    start = now - timedelta(hours=3)
    async with session_scope() as session:
        session.add(InventorySyncState(vcenter_id=vid, first_success_at=start))
        session.add_all(InventorySyncRun(vcenter_id=vid, observed_at=start + timedelta(minutes=10 * i)) for i in range(18))
        for moid in sorted(set(clusters.values())):
            session.add(InventoryObject(
                vcenter_id=vid, moid=moid, entity_type="ClusterComputeResource", name=f"cl-{moid}", first_seen_at=start,
            ))
        for host, cluster in clusters.items():
            session.add(InventoryRelation(
                vcenter_id=vid, kind="host_cluster", child_moid=host, parent_moid=cluster, valid_from=start,
            ))


@pytest.mark.asyncio
async def test_detected_patterns_name_a_cluster_group(client: AsyncClient) -> None:
    """同じクラスタの 3 台の切断の繰り返しは、名前つきのクラスタの 1 行になる（Issue #573 の PR D のレビュー）。"""
    now = datetime.now(timezone.utc)
    vid = await _vc("vc-cluster-group")
    await _inventory(vid, now, {f"host-{n}": "domain-c1" for n in (1, 2, 3)})
    flap = now - timedelta(hours=1)
    for n in (1, 2, 3):
        await _seed(vid, [(flap + timedelta(minutes=m), LOST, _host(f"host-{n}", f"esxi-{n}")) for m in (0, 5, 10)])

    body = (await client.get("/api/dashboard/detected-patterns")).json()
    assert (body["total"], body["rows_total"]) == (3, 1)
    [row] = body["items"]
    assert row["pattern_id"] == "host-conn-flapping"
    group = row["group"]
    assert (group["scope_kind"], group["scope_moid"], group["scope_name"], group["device_id"]) == (
        "cluster", "domain-c1", "cl-domain-c1", None,
    )
    assert (group["host_count"], group["event_count"]) == (3, 9)


@pytest.mark.asyncio
async def test_detected_patterns_survive_a_failed_relation_read(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """関係の読み取りが例外になっても概要は失敗させず、関係なしでまとめる（デバイスのまとまりだけ）。型の名前をログに残す。"""
    from vcenter_event_assistant.services.event_patterns import group_relations

    async def broken(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("relations down")

    monkeypatch.setattr(group_relations, "_read_clusters", broken)
    now = datetime.now(timezone.utc)
    vid = await _vc("vc-broken-relations")
    await _inventory(vid, now, {f"host-{n}": "domain-c1" for n in (1, 2)})
    await _seed_pdl(vid, now - timedelta(hours=1), _host("host-1", "esxi-1"), "naa.600a01")
    await _seed_pdl(vid, now - timedelta(hours=1, minutes=-1), _host("host-2", "esxi-2"), "naa.600a01")
    flap = now - timedelta(hours=2)
    for n in (1, 2):
        await _seed(vid, [(flap + timedelta(minutes=m), LOST, _host(f"host-{n}", f"esxi-{n}")) for m in (0, 5, 10)])

    with caplog.at_level("WARNING", logger="vcenter_event_assistant.services.event_patterns.group_relations"):
        response = await client.get("/api/dashboard/detected-patterns")
    assert response.status_code == 200
    body = response.json()
    # PDL はデバイスでまとまり、切断はクラスタが分からないので 2 台とも単独のまま。
    assert (body["total"], body["rows_total"]) == (4, 3)
    groups = [item["group"] for item in body["items"] if item["group"]]
    assert [g["scope_kind"] for g in groups] == ["device"]
    assert "RuntimeError" in caplog.text
    assert "relations down" not in caplog.text


# --- 権限 ----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/dashboard/firing-alerts", "/api/dashboard/detected-patterns"])
async def test_attention_items_are_viewer_read_only(
    viewer_client: AsyncClient, anon_client: AsyncClient, path: str
) -> None:
    assert (await viewer_client.get(path)).status_code == 200
    assert (await anon_client.get(path)).status_code == 401
