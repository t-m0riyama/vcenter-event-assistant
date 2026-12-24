"""対象を列に持つアラート（Issue #576 の PR B1b）を読む側。

ここでは行を直接作り（評価が作った行は ``test_event_score_by_entity_flow.py``）、通知履歴・概要・
新着・対象の詳細・タイムライン・発火時の材料・インシデントの写しが列から読むことと、NULL の行の読み方が変わらないことを
確かめる。
"""

from __future__ import annotations

import itertools
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from vcenter_event_assistant.db.models import (
    AlertEvidenceCapture,
    AlertHistory,
    AlertRule,
    AlertState,
    IncidentTimelineManualSnapshot,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alert_evidence import EvidenceSubject, evidence_subject
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    PendingAlertNotification,
    entity_condition_context_key,
)
from vcenter_event_assistant.services.alerting.notification_outbox import enqueue_notification
from vcenter_event_assistant.services.incident_timeline_snapshot import AlertEvidenceTarget, alert_evidence_target
from vcenter_event_assistant.settings import get_settings

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
WINDOW = {"from": "2026-12-01T09:30:00Z", "to": "2026-12-01T10:30:00Z", "sources": ["alert"]}
EVENT = "vim.event.HostConnectionLostEvent"
NEW_KEYS = {"target_label", "condition", "stage"}
# まだ受け付けていない種類（③④）。行は DB に直接作る。
STATE = "entity_state"
_COUNT = itertools.count(1)


async def _vcenter(name: str) -> uuid.UUID:
    async with session_scope() as session:
        vc = VCenter(name=name, host="h", port=443, username="u", password="p")
        session.add(vc)
        await session.flush()
        return vc.id


async def _row(rule_type: str, key: str, *, label: str | None = None, **target: object) -> int:
    """通知履歴の行と、発火中の状態の行を同じ値で作る。``target`` は対象の列。"""
    n = next(_COUNT)
    async with session_scope() as session:
        rule = AlertRule(name=f"rule-{n}", rule_type=rule_type, alert_level="error", config={})
        session.add(rule)
        await session.flush()
        common = dict(rule_id=rule.id, context_key=key, state="firing", resource_label=label, **target)
        row = AlertHistory(
            **common, alert_level="error", occurred_at=T0, notified_at=T0, channel="none", success=None,
        )
        session.add_all([row, AlertState(**common, fired_at=T0)])
        await session.flush()
        return row.id


async def _column_row(
    vid: uuid.UUID, moid: str | None, condition: str, *, rule_type: str = "event_score", name: str | None = None,
    label: str | None = None, stage: str | None = None,
) -> int:
    return await _row(
        rule_type, entity_condition_context_key(vid, moid, condition), label=label,
        vcenter_id=vid, entity_moid=moid, entity_name=name, condition=condition, stage=stage,
    )


async def _history(client: AsyncClient) -> dict[int, dict]:
    resp = await client.get("/api/alerts/history")
    assert resp.status_code == 200, resp.text
    return {item["id"]: item for item in resp.json()["items"]}


async def _timeline(client: AsyncClient, **extra: str) -> dict[int, dict]:
    resp = await client.post("/api/incident-timeline/view", json={**WINDOW, **extra})
    assert resp.status_code == 200, resp.text
    return {item["ref"]["alert_history_id"]: item for item in resp.json()["items"]}


# --- 通知履歴・概要・新着 -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_history_reads_the_target_from_the_columns(client: AsyncClient) -> None:
    vid = await _vcenter("vc01")
    named = await _column_row(vid, "vm:42", EVENT, name="web01", label="web01（vc01）")
    nameless = await _column_row(vid, None, "vcenter_certificate", rule_type=STATE, label="vc01 の証明書", stage="near")
    hashed = await _column_row(vid, "host-1", "E" * 512, name="esx01")
    plain = await _row("event_score", EVENT)

    items = await _history(client)
    row = items[named]
    assert (row["vcenter_id"], row["entity_moid"], row["entity_name"]) == (str(vid), "vm:42", "web01")
    assert (row["target_label"], row["condition"]) == ("web01（vc01）", EVENT)
    assert (row["scope_kind"], row["scope_name"], "stage" in row) == (None, None, False)
    row = items[nameless]
    assert (row["vcenter_id"], row["entity_moid"], row["entity_name"]) == (str(vid), None, None)
    assert (row["target_label"], row["condition"], row["stage"]) == ("vc01 の証明書", "vcenter_certificate", "near")
    # 鍵がハッシュになっていても（元に戻せない）対象が出る
    assert ":%h" in items[hashed]["context_key"]
    assert (items[hashed]["entity_moid"], items[hashed]["entity_name"]) == ("host-1", "esx01")
    # 対象を列に持たない行は、値もキーの並びも今までと同じ
    assert (items[plain]["vcenter_id"], items[plain]["entity_moid"], items[plain]["entity_name"]) == (None, None, None)
    assert not NEW_KEYS & set(items[plain])


@pytest.mark.asyncio
async def test_columns_win_over_a_key_that_looks_like_another_target(client: AsyncClient) -> None:
    """列に値があれば、鍵を分解できる種類でも列から読む。"""
    vid = await _vcenter("vc01")
    metric = await _row("metric_threshold", f"{vid}:host-9", vcenter_id=vid, entity_moid="host-1", entity_name="esx01")
    pattern = await _row("event_pattern", f"{vid}:@cluster/domain-c1:apd", vcenter_id=vid, entity_moid="host-2")
    items = await _history(client)
    assert (items[metric]["entity_moid"], items[metric]["entity_name"]) == ("host-1", "esx01")
    assert (items[pattern]["entity_moid"], items[pattern]["scope_kind"]) == ("host-2", None)
    rows = await _timeline(client, vcenter_id=str(vid))
    assert {i: rows[i]["ref"]["entity_moid"] for i in rows} == {metric: "host-1", pattern: "host-2"}


@pytest.mark.asyncio
async def test_dashboard_rows_read_the_target_from_the_columns(client: AsyncClient) -> None:
    vid = await _vcenter("vc01")
    await _column_row(vid, "host-1", EVENT, name="esx01", label="esx01（vc01）")
    await _column_row(vid, None, "vcenter_certificate", rule_type=STATE, label="vc01 の証明書", stage="near")
    await _row("event_score", EVENT)

    firing = (await client.get("/api/dashboard/firing-alerts")).json()
    assert firing["total"] == 3
    named, nameless, plain = firing["items"]
    assert (named["vcenter_id"], named["vcenter_name"]) == (str(vid), "vc01")
    assert (named["entity_moid"], named["entity_name"], named["condition"]) == ("host-1", "esx01", EVENT)
    assert (nameless["entity_moid"], nameless["entity_name"]) == (None, None)
    assert (nameless["target_label"], nameless["stage"]) == ("vc01 の証明書", "near")
    assert plain["vcenter_id"] is None and not NEW_KEYS & set(plain)

    attention = (await client.get("/api/dashboard/attention", params={"fired_after_id": 0})).json()
    fired = {row["rule_name"]: row for row in attention["new_fired"]["items"]}
    assert (fired[named["rule_name"]]["entity_name"], fired[named["rule_name"]]["vcenter_id"]) == ("esx01", str(vid))
    assert fired[nameless["rule_name"]]["target_label"] == "vc01 の証明書"
    assert fired[nameless["rule_name"]]["condition"] == "vcenter_certificate"
    assert not NEW_KEYS & set(fired[plain["rule_name"]])


# --- 対象の詳細 ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_entity_alerts_match_the_columns_exactly(client: AsyncClient) -> None:
    one, two = await _vcenter("vc01"), await _vcenter("vc02")
    await _column_row(one, "x", EVENT, name="same")
    await _column_row(one, "x", "time_skew", rule_type=STATE)
    await _column_row(one, "x:y", "colon")
    await _column_row(one, None, "no-moid")
    await _column_row(two, "x", "other-vc", name="same")
    await _row("metric_threshold", f"{one}:x")
    # 種別だけの鍵が、たまたま moid と同じ値でも当てない
    await _row("event_score", "x")
    # 鍵は x に見えても、列は別の対象
    await _row("metric_threshold", f"{one}:x", vcenter_id=one, entity_moid="z", condition="moved")

    async def alerts(vid: uuid.UUID, moid: str) -> dict:
        resp = await client.get("/api/entities/alerts", params={"vcenter_id": str(vid), "entity_moid": moid})
        assert resp.status_code == 200, resp.text
        return resp.json()

    body = await alerts(one, "x")
    assert [item.get("condition") for item in body["items"]] == [EVENT, "time_skew", None]
    # 指標のルール 2 つと、状態のアラートのルール 1 つ（PR C1b から数える）。種別ごとの event_score は数えない
    assert body["enabled_rule_count"] == 3
    assert [item["condition"] for item in (await alerts(one, "x:y"))["items"]] == ["colon"]
    assert [item["condition"] for item in (await alerts(two, "x"))["items"]] == ["other-vc"]


# --- タイムライン ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_timeline_filters_by_the_columns(client: AsyncClient) -> None:
    one, two = await _vcenter("vc01"), await _vcenter("vc02")
    mine = await _column_row(one, "host-1", EVENT, name="esx01")
    state = await _column_row(one, "host-1", "time_skew", rule_type=STATE, name="esx01")
    nameless = await _column_row(one, None, "vcenter_certificate", rule_type=STATE, label="vc01 の証明書")
    hashed = await _column_row(one, "host-2", "E" * 512, name="esx02")
    other = await _column_row(two, "host-1", EVENT, name="esx01")
    plain = await _row("event_score", EVENT)

    assert set(await _timeline(client)) == {mine, state, nameless, hashed, other, plain}
    # 別の vCenter の行は外れ、vCenter にまたがる種別だけの event_score は残る
    assert set(await _timeline(client, vcenter_id=str(one))) == {mine, state, nameless, hashed, plain}
    assert set(await _timeline(client, vcenter_id=str(two))) == {other, plain}
    assert set(await _timeline(client, vcenter_id=str(one), entity_moid="host-1")) == {mine, state}
    assert set(await _timeline(client, vcenter_id=str(one), entity_moid="host-2")) == {hashed}
    assert set(await _timeline(client, entity="ESX0")) == {mine, state, hashed, other}


@pytest.mark.asyncio
async def test_timeline_rows_describe_the_target_without_the_key(client: AsyncClient) -> None:
    vid = await _vcenter("vc01")
    event = await _column_row(vid, "host-1", EVENT, name="esx01", label="esx01（vc01）")
    state = await _column_row(vid, "host-2", "time_skew", rule_type=STATE)
    nameless = await _column_row(vid, None, "vcenter_certificate", rule_type=STATE, label="vc01 の証明書")
    plain = await _row("event_score", EVENT)

    rows = await _timeline(client)
    assert rows[event]["detail"] == f"イベント種別: {EVENT} / 対象: esx01 (host-1)"
    assert (rows[event]["vcenter_id"], rows[event]["vcenter_name"]) == (str(vid), "vc01")
    assert (rows[event]["entity_name"], rows[event]["ref"]["entity_moid"]) == ("esx01", "host-1")
    assert rows[event]["ref"]["event_type"] == EVENT
    assert rows[state]["detail"] == "条件: time_skew / 対象: host-2"
    assert rows[nameless]["detail"] == "条件: vcenter_certificate / 対象: vc01 の証明書"
    assert (rows[nameless]["entity_name"], rows[nameless]["ref"]["entity_moid"]) == (None, None)
    # ref.event_type は LLM の材料にそのまま渡る。条件の ID や鍵（UUID と moid が入る）を入れない
    assert rows[state]["ref"]["event_type"] is None and rows[nameless]["ref"]["event_type"] is None
    assert not any(f"{vid}:" in str(rows[i]) for i in (event, state, nameless))
    assert rows[plain]["detail"] == f"イベント種別: {EVENT}"
    assert (rows[plain]["vcenter_id"], rows[plain]["ref"]["event_type"]) == (None, EVENT)


@pytest.mark.asyncio
async def test_history_link_opens_a_timeline_with_the_row(client: AsyncClient) -> None:
    """通知履歴の「タイムラインで見る」と同じ条件で開くと、その行が出る。"""
    vid = await _vcenter("vc01")
    await _column_row(vid, "host-1", EVENT, name="esx01", label="esx01（vc01）")
    await _column_row(vid, "host-2", EVENT)
    await _column_row(vid, None, "vcenter_certificate", rule_type=STATE, label="vc01 の証明書")
    for row_id, row in (await _history(client)).items():
        link = {"vcenter_id": row["vcenter_id"], "entity": row["entity_name"], "entity_moid": row["entity_moid"]}
        assert row_id in await _timeline(client, **{k: v for k, v in link.items() if v})


@pytest.mark.asyncio
async def test_timeline_gives_hosts_the_host_type(client: AsyncClient) -> None:
    """LLM の材料で、同じホストがほかの行と同じ区分のトークンになる。種類の分からない行と今の種類の行は null のまま。"""
    vid = await _vcenter("vc01")
    host = await _column_row(vid, "host-1", EVENT, name="esx01")
    vm = await _column_row(vid, "vm-1", EVENT, name="web01")
    nameless = await _column_row(vid, None, "vcenter_certificate", rule_type=STATE)
    metric = await _row("metric_threshold", f"{vid}:host-1")
    plain = await _row("event_score", EVENT)
    rows = await _timeline(client)
    assert {i: rows[i]["entity_type"] for i in rows} == {
        host: "HostSystem", vm: None, nameless: None, metric: None, plain: None,
    }


# --- インシデントの写し ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_incident_copy_takes_the_target_from_the_columns(client: AsyncClient) -> None:
    vid = await _vcenter("vc01")
    ids = [
        await _column_row(vid, "host-1", EVENT, name="esx01", label="esx01（vc01）"),
        await _column_row(vid, "host-2", EVENT, label="host-2（vc01）"),
        await _column_row(vid, None, "vcenter_certificate", rule_type=STATE, label="vc01 の証明書" + "x" * 2000),
        await _row("event_score", EVENT),
    ]
    resp = await client.post("/api/incidents", json={
        "title": "t", "alerts": [{"id": i, "occurred_at": "2026-12-01T10:00:00Z"} for i in ids],
    })
    assert resp.status_code == 201, resp.text
    copies = {a["alert_history_id"]: a for a in resp.json()["incident"]["alerts"]}
    got = [(copies[i]["vcenter_name"], copies[i]["entity_moid"], copies[i]["entity_name"]) for i in ids]
    assert got[0] == ("vc01", "host-1", "esx01")
    # moid があれば、名前の代わりに表記を写さない（タイムラインのリンクが名前としても使うため）
    assert got[1] == ("vc01", "host-2", None)
    assert got[2] == ("vc01", None, ("vc01 の証明書" + "x" * 2000)[:1024])
    assert got[3] == (None, None, None)


# --- 発火時の材料 -------------------------------------------------------------------------


@pytest.mark.parametrize("rule_type", ["event_score", "event_pattern", "metric_threshold", STATE])
@pytest.mark.parametrize(("moid", "expected"), [("host-1", "host-1"), (None, None), ("", None)])
def test_evidence_target_uses_the_columns(rule_type: str, moid: str | None, expected: str | None) -> None:
    vid = uuid.uuid4()
    assert alert_evidence_target(
        rule_type=rule_type, context_key=f"{uuid.uuid4()}:other:apd", rule_config={}, fired_at=T0,
        vcenter_id=vid, entity_moid=moid,
    ) == AlertEvidenceTarget(vid, expected)


@pytest.mark.parametrize("rule_type", ["event_score", STATE])
def test_evidence_subject_keeps_the_entity_of_the_saved_view(rule_type: str) -> None:
    vid = uuid.uuid4()
    assert evidence_subject(
        rule_type=rule_type, context_key="k", view_vcenter_id=vid, view_entity_moid="host-1",
    ) == EvidenceSubject(vid, "host-1", None)
    # 種類の分からない行は、今までどおり vCenter だけ
    assert evidence_subject(
        rule_type=None, context_key="k", view_vcenter_id=vid, view_entity_moid="host-1",
    ) == EvidenceSubject(vid, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("by_entity", [True, False])
async def test_firing_snapshot_is_narrowed_to_the_columns(client: AsyncClient, by_entity: bool) -> None:
    vid = await _vcenter("vc01")
    async with session_scope() as session:
        rule = AlertRule(name="r", rule_type="event_score", config={"capture_evidence": True})
        session.add(rule)
        await session.flush()
        rule_id = rule.id
    target = dict(vcenter_id=vid, entity_moid="host-1", entity_name="esx01", condition=EVENT) if by_entity else {}
    settings = get_settings().model_copy(update={"smtp_host": None, "alert_email_to": None, "mock_mode": False})
    async with session_scope() as session:
        await enqueue_notification(session, settings, PendingAlertNotification(
            rule_id=rule_id, rule_name="r", rule_type="event_score", alert_level="error", state="firing",
            context_key=entity_condition_context_key(vid, "host-1", EVENT) if by_entity else EVENT,
            fired_at=datetime.now(timezone.utc) - timedelta(minutes=1), resolved_at=None, extra_context={}, **target,
        ))
    async with session_scope() as session:
        snapshot = (await session.scalars(select(IncidentTimelineManualSnapshot))).one()
        capture = (await session.scalars(select(AlertEvidenceCapture))).one()
    view = snapshot.view_request_payload
    expected = (str(vid), "host-1") if by_entity else (None, None)
    assert (view["vcenter_id"], view["entity_moid"]) == expected
    assert capture.rule_type == "event_score"


async def test_history_returns_the_reason_only_when_not_sent(client: AsyncClient) -> None:
    """知らせなかった行だけに ``notify_reason`` を返す（Issue #576 の PR B2a）。普通の行の応答は変えない。"""
    async with session_scope() as session:
        rule = AlertRule(name="reason", rule_type="event_score", config={})
        session.add(rule)
        await session.flush()
        for key, reason in (("sent", None), ("limited", "rate_limit")):
            session.add(AlertHistory(rule_id=rule.id, state="firing", context_key=key, channel="none", notify_reason=reason))
    items = {row["context_key"]: row for row in (await client.get("/api/alerts/history")).json()["items"]}
    assert "notify_reason" not in items["sent"]
    assert items["limited"]["notify_reason"] == "rate_limit"
