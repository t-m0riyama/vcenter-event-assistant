"""GET /api/metrics/baseline（グラフの平常の帯）。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from vcenter_event_assistant.api.deps import get_app_settings
from vcenter_event_assistant.db.models import HourlyMetricStat, MetricSeries, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.main import create_app
from vcenter_event_assistant.settings import get_settings

# 2026-11-24（火）10:00 UTC。表示のタイムゾーンは UTC にそろえる。
HOUR = datetime(2026, 11, 24, 10, tzinfo=timezone.utc)
FROM = "2026-11-24T10:00:00Z"
TO = "2026-11-24T11:00:00Z"
CPU = "host.cpu.usage_pct"


def _settings(**overrides):
    return get_settings().model_copy(
        update={"digest_display_timezone": "UTC", "baseline_enabled": True, "baseline_weeks": 4, **overrides}
    )


@pytest.fixture
def make_client(open_client):
    """``settings`` を差し替えたクライアントを開く。"""

    def _make(**overrides):
        app = create_app()
        settings = _settings(**overrides)
        app.dependency_overrides[get_app_settings] = lambda: settings
        return open_client("viewer", app=app)

    return _make


async def _vcenter() -> uuid.UUID:
    async with session_scope() as session:
        row = VCenter(name="vc-b", host="vc.example", username="u", password="p")
        session.add(row)
        await session.flush()
        return row.id


async def _series(vcenter_id: uuid.UUID, metric_key: str = CPU, moid: str = "host-1") -> int:
    async with session_scope() as session:
        row = MetricSeries(
            vcenter_id=vcenter_id,
            entity_moid=moid,
            metric_key=metric_key,
            entity_type="HostSystem",
            entity_name="esx01",
            name_hour=HOUR,
        )
        session.add(row)
        await session.flush()
        return row.id


async def _stats(series_id: int, weeks_ago: int, *, total: float, count: int, vmax: float) -> None:
    async with session_scope() as session:
        session.add(
            HourlyMetricStat(
                series_id=series_id,
                hour_start=HOUR - timedelta(weeks=weeks_ago),
                sample_count=count,
                value_sum=total,
                value_min=0.0,
                value_max=vmax,
            )
        )


def _params(vcenter_id: uuid.UUID, metric_key: str = CPU, **extra: str) -> dict[str, str]:
    return {
        "vcenter_id": str(vcenter_id),
        "entity_moid": "host-1",
        "metric_key": metric_key,
        "from": FROM,
        "to": TO,
        **extra,
    }


@pytest.mark.asyncio
async def test_required_params_missing_is_422(make_client) -> None:
    async with make_client() as client:
        assert (await client.get("/api/metrics/baseline")).status_code == 422
        vid = await _vcenter()
        params = _params(vid)
        del params["metric_key"]
        assert (await client.get("/api/metrics/baseline", params=params)).status_code == 422


@pytest.mark.asyncio
async def test_invalid_range_is_400(make_client) -> None:
    vid = await _vcenter()
    async with make_client() as client:
        same = await client.get("/api/metrics/baseline", params=_params(vid, **{"to": FROM}))
        assert same.status_code == 400
        reversed_ = await client.get("/api/metrics/baseline", params=_params(vid, **{"from": TO, "to": FROM}))
        assert reversed_.status_code == 400
        too_long = await client.get(
            "/api/metrics/baseline", params=_params(vid, **{"to": "2026-12-26T10:00:01Z"})
        )
        assert too_long.status_code == 400
        ok = await client.get("/api/metrics/baseline", params=_params(vid, **{"to": "2026-12-25T10:00:00Z"}))
        assert ok.status_code == 200


@pytest.mark.asyncio
async def test_unknown_series_returns_empty_points(make_client) -> None:
    vid = await _vcenter()
    async with make_client() as client:
        resp = await client.get("/api/metrics/baseline", params=_params(vid))
    assert resp.status_code == 200
    assert resp.json() == {"enabled": True, "weeks": 4, "points": []}


@pytest.mark.asyncio
async def test_band_from_past_weeks_uses_mean(make_client) -> None:
    vid = await _vcenter()
    sid = await _series(vid)
    # 平均は 10、20、60。4 週前は使えない（行なし）。
    await _stats(sid, 1, total=100.0, count=10, vmax=99.0)
    await _stats(sid, 2, total=40.0, count=2, vmax=99.0)
    await _stats(sid, 3, total=180.0, count=3, vmax=99.0)
    async with make_client() as client:
        resp = await client.get("/api/metrics/baseline", params=_params(vid))
    assert resp.status_code == 200
    body = resp.json()
    assert body["enabled"] is True
    assert len(body["points"]) == 1
    point = body["points"][0]
    assert point["hour_start"].startswith("2026-11-24T10:00:00")
    assert (point["low"], point["median"], point["high"], point["weeks"]) == (10.0, 20.0, 60.0, 3)


@pytest.mark.asyncio
async def test_total_metric_uses_max(make_client) -> None:
    vid = await _vcenter()
    key = "host.cpu.ready_total"
    sid = await _series(vid, key)
    await _stats(sid, 1, total=1.0, count=1, vmax=5.0)
    await _stats(sid, 2, total=1.0, count=1, vmax=9.0)
    async with make_client() as client:
        resp = await client.get("/api/metrics/baseline", params=_params(vid, key))
    point = resp.json()["points"][0]
    assert (point["low"], point["median"], point["high"], point["weeks"]) == (5.0, 7.0, 9.0, 2)


@pytest.mark.asyncio
async def test_hours_with_one_past_week_are_omitted(make_client) -> None:
    vid = await _vcenter()
    sid = await _series(vid)
    await _stats(sid, 1, total=10.0, count=1, vmax=10.0)
    async with make_client() as client:
        resp = await client.get("/api/metrics/baseline", params=_params(vid))
    assert resp.status_code == 200
    assert resp.json()["points"] == []


@pytest.mark.asyncio
async def test_disabled_baseline(make_client) -> None:
    vid = await _vcenter()
    sid = await _series(vid)
    await _stats(sid, 1, total=10.0, count=1, vmax=10.0)
    await _stats(sid, 2, total=10.0, count=1, vmax=10.0)
    async with make_client(baseline_enabled=False) as client:
        resp = await client.get("/api/metrics/baseline", params=_params(vid))
    assert resp.status_code == 200
    assert resp.json() == {"enabled": False, "weeks": 4, "points": []}


@pytest.mark.asyncio
async def test_metric_not_aggregated_says_so(make_client) -> None:
    """集計の対象外の指標は ``aggregated: false`` を返す（Issue #553 の PR E、計画書 6.4）。

    集計の対象の指標の応答は、項目を足す前と同じ形にする（``aggregated`` を出さない。無ければ真とみなす）。
    """
    vid = await _vcenter()
    await _series(vid, "vm.cpu.ready_pct")
    async with make_client() as client:
        not_aggregated = await client.get("/api/metrics/baseline", params=_params(vid, "vm.cpu.ready_pct"))
        aggregated = await client.get("/api/metrics/baseline", params=_params(vid, CPU))
    assert not_aggregated.status_code == 200
    assert not_aggregated.json() == {"enabled": True, "weeks": 4, "points": [], "aggregated": False}
    assert aggregated.json() == {"enabled": True, "weeks": 4, "points": []}


@pytest.mark.asyncio
async def test_metric_not_aggregated_follows_the_setting(make_client) -> None:
    """判定は ``BASELINE_METRIC_KEYS`` に従う（完全一致と、末尾 * の前方一致）。集計が無効でも対象外は伝える。"""
    vid = await _vcenter()
    async with make_client(baseline_metric_keys="vm.cpu.ready_pct, datastore.*") as client:
        vm = await client.get("/api/metrics/baseline", params=_params(vid, "vm.cpu.ready_pct"))
        ds = await client.get("/api/metrics/baseline", params=_params(vid, "datastore.space.used_pct"))
        host = await client.get("/api/metrics/baseline", params=_params(vid, CPU))
    assert "aggregated" not in vm.json()
    assert "aggregated" not in ds.json()
    assert host.json()["aggregated"] is False


@pytest.mark.asyncio
async def test_metric_not_aggregated_keeps_the_band_left_from_before(make_client) -> None:
    """集計の対象から外した指標でも、外す前の集計が残っていれば、帯は今までどおり返す。

    ``aggregated`` は判定を足すだけで、グラフのタブの帯（点の計算）は変えない（Issue #553 の PR E）。
    """
    vid = await _vcenter()
    sid = await _series(vid)
    await _stats(sid, 1, total=100.0, count=10, vmax=99.0)
    await _stats(sid, 2, total=40.0, count=2, vmax=99.0)
    async with make_client(baseline_metric_keys="vm.*") as client:
        body = (await client.get("/api/metrics/baseline", params=_params(vid))).json()
    assert body["aggregated"] is False
    assert [(p["low"], p["median"], p["high"], p["weeks"]) for p in body["points"]] == [(10.0, 15.0, 20.0, 2)]


@pytest.mark.asyncio
async def test_metric_not_aggregated_while_disabled(make_client) -> None:
    vid = await _vcenter()
    async with make_client(baseline_enabled=False) as client:
        disabled = await client.get("/api/metrics/baseline", params=_params(vid, "vm.cpu.ready_pct"))
    assert disabled.json() == {"enabled": False, "weeks": 4, "points": [], "aggregated": False}
