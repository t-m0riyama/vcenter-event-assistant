"""画面を開いている間の新しいアラートの知らせ（Issue #556）。

``GET /api/dashboard/attention`` に任意の基準（``fired_after_id``・``red_alarms_after``）を渡すと、
それより後に発火したアラート（通知履歴の発火の行）と、新しく見えた重大アラームを返す。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from vcenter_event_assistant.db.models import AlertHistory, AlertRule, VCenter, VCenterAlarmInterval
from vcenter_event_assistant.db.session import session_scope

BASE = datetime(2026, 12, 10, 1, 0, tzinfo=timezone.utc)


async def _rule(name: str = "cpu-high", rule_type: str = "event_score") -> int:
    async with session_scope() as session:
        rule = AlertRule(name=name, rule_type=rule_type, is_enabled=True, alert_level="critical")
        session.add(rule)
        await session.flush()
        return rule.id


async def _history(
    rule_id: int, state: str, minutes: int, context_key: str = "ctx", notify_reason: str | None = None,
) -> int:
    async with session_scope() as session:
        row = AlertHistory(
            rule_id=rule_id, alert_level="critical", state=state, context_key=context_key,
            occurred_at=BASE + timedelta(minutes=minutes), notified_at=BASE + timedelta(minutes=minutes),
            channel="none", success=None, delivery_status="skipped", notify_reason=notify_reason,
        )
        session.add(row)
        await session.flush()
        return row.id


async def _vcenter() -> uuid.UUID:
    vid = uuid.uuid4()
    async with session_scope() as session:
        session.add(VCenter(id=vid, name="vc-1", host="h", port=443, username="u", password="p"))
    return vid


async def _interval(
    vid: uuid.UUID, seen: datetime, *, severity: str = "red", ended: bool = False, name: str = "Host CPU usage"
) -> uuid.UUID:
    row_id = uuid.uuid4()
    async with session_scope() as session:
        session.add(VCenterAlarmInterval(
            id=row_id, vcenter_id=vid, instance_uuid="inst", alarm_key=f"k-{row_id}", alarm_moid="alarm-1",
            alarm_name=name, entity_moid="host-1", entity_type="HostSystem", entity_name="esx-01",
            triggered_at=seen - timedelta(seconds=30), last_triggered_at=seen - timedelta(seconds=30),
            first_seen_at=seen, last_seen_at=seen, ended_at=seen if ended else None,
            end_reason="cleared" if ended else None, gap_count=0,
            max_severity=severity, last_severity=severity, acknowledged=False,
        ))
    return row_id


@pytest.mark.asyncio
async def test_attention_without_cursor_returns_only_latest_markers(client: AsyncClient) -> None:
    """基準を渡さないときは、最新の発火の id と最新のアラームの時刻だけを返し、一覧は返さない。"""
    rule_id = await _rule()
    first = await _history(rule_id, "firing", 0)
    await _history(rule_id, "resolved", 1)
    vid = await _vcenter()
    await _interval(vid, BASE + timedelta(minutes=2), severity="yellow")

    body = (await client.get("/api/dashboard/attention")).json()
    assert body["latest_fired_history_id"] == first
    assert datetime.fromisoformat(body["latest_alarm_seen_at"]) == BASE + timedelta(minutes=2)
    assert body["new_fired"] is None
    assert body["new_red_alarms"] is None


@pytest.mark.asyncio
async def test_attention_without_rows_returns_null_markers(client: AsyncClient) -> None:
    body = (await client.get("/api/dashboard/attention")).json()
    assert body["latest_fired_history_id"] is None
    assert body["latest_alarm_seen_at"] is None


@pytest.mark.asyncio
async def test_new_fired_counts_only_firing_rows_after_cursor(client: AsyncClient) -> None:
    """基準の id より後の、発火の行だけを新しい順に返す。回復の行と基準以前の行は含めない。"""
    rule_id = await _rule("datastore-full")
    old = await _history(rule_id, "firing", 0, "ctx-old")
    await _history(rule_id, "resolved", 1, "ctx-old")
    a = await _history(rule_id, "firing", 2, "ctx-a")
    b = await _history(rule_id, "firing", 3, "ctx-b")

    resp = await client.get(f"/api/dashboard/attention?fired_after_id={old}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["latest_fired_history_id"] == b
    fired = body["new_fired"]
    assert fired["total"] == 2
    assert [item["id"] for item in fired["items"]] == [b, a]
    first = fired["items"][0]
    assert first["rule_name"] == "datastore-full"
    assert first["alert_level"] == "critical"
    assert first["context_key"] == "ctx-b"
    assert datetime.fromisoformat(first["occurred_at"]) == BASE + timedelta(minutes=3)

    body = (await client.get(f"/api/dashboard/attention?fired_after_id={b}")).json()
    assert body["new_fired"] == {"total": 0, "items": []}


@pytest.mark.asyncio
async def test_new_fired_items_are_limited_but_total_counts_all(client: AsyncClient) -> None:
    rule_id = await _rule()
    ids = [await _history(rule_id, "firing", i, f"ctx-{i}") for i in range(25)]

    fired = (await client.get("/api/dashboard/attention?fired_after_id=0")).json()["new_fired"]
    assert fired["total"] == 25
    assert len(fired["items"]) == 20
    assert fired["items"][0]["id"] == ids[-1]


@pytest.mark.asyncio
async def test_new_fired_items_are_newest_by_time_even_if_id_order_differs(client: AsyncClient) -> None:
    """id の順と発火の時刻の順が入れ替わっていても（配信の順で行を作るため）、行は発火の時刻の新しい 20 件
    （Codex の指摘）。区分ごとに先頭を切る前に、最後と同じ ``(occurred_at, id)`` の順で並べる。"""
    rule_id = await _rule()
    newest = await _history(rule_id, "firing", 100, "ctx-newest")  # 最初に入ったが、発火の時刻は最も新しい
    later = [await _history(rule_id, "firing", i, f"ctx-{i}") for i in range(1, 22)]

    fired = (await client.get("/api/dashboard/attention?fired_after_id=0")).json()["new_fired"]
    assert fired["total"] == 22
    ids = [item["id"] for item in fired["items"]]
    assert ids == [newest, *reversed(later)][:20]


@pytest.mark.asyncio
async def test_new_fired_time_part_is_newest_by_time_and_id(client: AsyncClient) -> None:
    """時刻の側（id は基準以下で、時刻が基準より後）でも、同じ時刻の行は id の大きい順で先頭の 20 件を選ぶ。"""
    rule_id = await _rule()
    same_time = [await _history(rule_id, "firing", 5, f"ctx-{i}") for i in range(22)]
    cursor = same_time[-1]

    fired = (
        await client.get(
            "/api/dashboard/attention",
            params={"fired_after_id": cursor, "fired_after_at": (BASE + timedelta(minutes=1)).isoformat()},
        )
    ).json()["new_fired"]
    assert fired["total"] == 22
    assert [item["id"] for item in fired["items"]] == list(reversed(same_time))[:20]


@pytest.mark.parametrize("reason", ["cooldown", "webhook_only", "rate_limit"])
async def test_new_fired_after_the_id_skips_what_is_not_news(client: AsyncClient, reason: str) -> None:
    """再通知の間隔の中の発火と、Webhook にだけ伝えた発火は、後ろに普通の発火があっても数えない。上限で送らなかった発火は数える（Issue #576）。"""
    rule_id = await _rule()
    old = await _history(rule_id, "firing", 0, "ctx-old")
    unsent = await _history(rule_id, "firing", 1, "ctx-unsent", reason)
    normal = await _history(rule_id, "firing", 2, "ctx-normal")
    fired = (await client.get("/api/dashboard/attention", params={"fired_after_id": old})).json()["new_fired"]
    expected = [normal, unsent] if reason == "rate_limit" else [normal]
    assert (fired["total"], [item["id"] for item in fired["items"]]) == (len(expected), expected)


@pytest.mark.parametrize("reason", ["cooldown", "webhook_only", "rate_limit"])
async def test_new_fired_after_the_time_skips_what_is_not_news(client: AsyncClient, reason: str) -> None:
    """id が基準以下で時刻が新しい行（時刻の側）でも同じ。"""
    rule_id = await _rule()
    unsent = await _history(rule_id, "firing", 5, "ctx-unsent", reason)
    normal = await _history(rule_id, "firing", 6, "ctx-normal")
    fired = (await client.get("/api/dashboard/attention", params={
        "fired_after_id": normal, "fired_after_at": (BASE + timedelta(minutes=1)).isoformat(),
    })).json()["new_fired"]
    expected = [normal, unsent] if reason == "rate_limit" else [normal]
    assert (fired["total"], [item["id"] for item in fired["items"]]) == (len(expected), expected)


async def test_marker_ignores_a_firing_told_only_to_webhooks(client: AsyncClient) -> None:
    """基準の id も進めない。画面の知らせ（``newAlertNotice.ts``）は、この id が行に無いと「行に出ない 1 件」と数える。"""
    rule_id = await _rule()
    normal = await _history(rule_id, "firing", 0, "ctx")
    await _history(rule_id, "firing", 1, "moved", "webhook_only")
    attention = (await client.get("/api/dashboard/attention", params={"fired_after_id": normal})).json()
    assert attention["latest_fired_history_id"] == normal and attention["new_fired"] == {"total": 0, "items": []}


@pytest.mark.asyncio
async def test_new_fired_row_committed_after_marker_is_counted_once(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """基準（最新の id と時刻）を読んだ後・行を読む前に確定した発火は、次の問い合わせに回す（Codex の指摘）。
    同じ応答で行に含めると、返す基準がその行より前になり、次の問い合わせでもう一度数える。"""
    from vcenter_event_assistant.api.routes import dashboard as route

    rule_id = await _rule()
    await _history(rule_id, "firing", 0, "ctx-0")
    body = (await client.get("/api/dashboard/attention")).json()
    original = route.latest_fired_occurred_at
    raced: list[int] = []

    async def marker_then_commit(session):  # type: ignore[no-untyped-def]
        value = await original(session)
        if not raced:
            raced.append(await _history(rule_id, "firing", 1, "ctx-race"))
        return value

    monkeypatch.setattr(route, "latest_fired_occurred_at", marker_then_commit)
    totals: list[int] = []
    seen: list[int] = []
    for _ in range(2):
        body = (
            await client.get(
                "/api/dashboard/attention",
                params={"fired_after_id": body["latest_fired_history_id"], "fired_after_at": body["latest_fired_occurred_at"]},
            )
        ).json()
        totals.append(body["new_fired"]["total"])
        seen += [item["id"] for item in body["new_fired"]["items"]]
    assert seen == raced
    assert sum(totals) == 1


@pytest.mark.asyncio
async def test_new_red_alarm_seen_after_marker_is_counted_once(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重大アラームの側も、基準（``latest_alarm_seen_at``）を読んだ後に見えた区間は、次の問い合わせに回す。"""
    from vcenter_event_assistant.api.routes import dashboard as route

    vid = await _vcenter()
    await _interval(vid, BASE)
    original = route.latest_alarm_seen_at
    raced: list[uuid.UUID] = []

    async def marker_then_commit(session, after=None):  # type: ignore[no-untyped-def]
        value = await original(session, after)
        if not raced:
            raced.append(await _interval(vid, BASE + timedelta(minutes=1)))
        return value

    monkeypatch.setattr(route, "latest_alarm_seen_at", marker_then_commit)
    cursor = BASE.isoformat()
    totals: list[int] = []
    marks: list[str] = []
    for _ in range(2):
        body = (await client.get("/api/dashboard/attention", params={"red_alarms_after": cursor})).json()
        totals.append(body["new_red_alarms"]["total"])
        marks += [m["id"] for m in body["new_red_alarms"]["marks"]]
        assert len(body["new_red_alarms"]["items"]) == totals[-1]
        cursor = body["latest_alarm_seen_at"]
    assert marks == [str(r) for r in raced]
    assert sum(totals) == 1


@pytest.mark.asyncio
async def test_new_red_alarms_after_cursor_are_open_red_intervals_only(client: AsyncClient) -> None:
    """基準の時刻より後に初めて見えた、開いている重大のアラームだけを返す。"""
    vid = await _vcenter()
    await _interval(vid, BASE)  # 基準ちょうどは含めない
    await _interval(vid, BASE + timedelta(minutes=1), severity="yellow")
    await _interval(vid, BASE + timedelta(minutes=2), ended=True)
    new = await _interval(vid, BASE + timedelta(minutes=3), name="Host connection lost")

    resp = await client.get(
        "/api/dashboard/attention", params={"red_alarms_after": BASE.isoformat()}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert datetime.fromisoformat(body["latest_alarm_seen_at"]) == BASE + timedelta(minutes=3)
    alarms = body["new_red_alarms"]
    assert alarms["total"] == 1
    item = alarms["items"][0]
    assert item["id"] == str(new)
    assert item["vcenter_id"] == str(vid)
    assert item["alarm_name"] == "Host connection lost"
    assert item["entity_name"] == "esx-01"
    assert item["entity_moid"] == "host-1"
    assert datetime.fromisoformat(item["first_seen_at"]) == BASE + timedelta(minutes=3)
    assert body["new_fired"] is None


@pytest.mark.asyncio
async def test_alarm_marker_with_cursor_does_not_go_before_cursor(client: AsyncClient) -> None:
    """基準を渡したとき、それより新しい区間が無ければ、最新のアラームの時刻は基準そのものを返す。

    全件の最大を読まず、基準より後に見えた区間だけから最大を取るため（指摘 4）。
    """
    vid = await _vcenter()
    await _interval(vid, BASE)
    after = BASE + timedelta(minutes=1)

    body = (await client.get("/api/dashboard/attention", params={"red_alarms_after": after.isoformat()})).json()
    marker = datetime.fromisoformat(body["latest_alarm_seen_at"])
    assert marker.tzinfo is not None
    assert marker == after
    assert body["new_red_alarms"] == {"total": 0, "items": [], "marks": []}

    newer = BASE + timedelta(minutes=3)
    await _interval(vid, newer)
    body = (await client.get("/api/dashboard/attention", params={"red_alarms_after": after.isoformat()})).json()
    assert datetime.fromisoformat(body["latest_alarm_seen_at"]) == newer


@pytest.mark.asyncio
async def test_alarm_marker_with_cursor_uses_last_seen_index(client: AsyncClient) -> None:
    """基準を渡したときの最新のアラームの時刻と、新しい区間の件数・行・``marks`` は、``last_seen_at`` の索引の範囲で
    引く（全タブから 60 秒ごとに呼ばれる。基準で上から区切っても表を全件読まない）。"""
    from sqlalchemy import event

    vid = await _vcenter()
    await _interval(vid, BASE)
    async with session_scope() as session:
        engine = session.get_bind()
    if engine.dialect.name != "sqlite":
        pytest.skip("EXPLAIN QUERY PLAN は SQLite だけで確かめる")
    captured: list[tuple[str, object]] = []

    def record(_conn, _cursor, statement, parameters, *_args):  # type: ignore[no-untyped-def]
        if "FROM vcenter_alarm_intervals" in statement:
            captured.append((statement, parameters))

    sync_engine = engine.sync_engine if hasattr(engine, "sync_engine") else engine
    event.listen(sync_engine, "before_cursor_execute", record)
    try:
        resp = await client.get("/api/dashboard/attention", params={"red_alarms_after": BASE.isoformat()})
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)
    assert resp.status_code == 200
    assert captured, "最新のアラームの時刻の問い合わせが見つからない"
    async with session_scope() as session:
        connection = await session.connection()
        for statement, parameters in captured:
            plan = (await connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)).fetchall()
            details = " ".join(str(row[-1]) for row in plan)
            assert "ix_vcenter_alarm_intervals_last_seen_at (last_seen_at>?)" in details, details
            assert "SCAN vcenter_alarm_intervals" not in details, details
    assert len(captured) == 4, [statement for statement, _ in captured]  # 最新の時刻・件数・行・marks


@pytest.mark.asyncio
async def test_red_alarms_bound_is_exclusive_so_clients_can_look_back(client: AsyncClient) -> None:
    """基準ちょうどの区間は含めない。後から確定した、基準より前の時刻の区間（指摘 7）は、
    画面が基準を少し遡らせて問い合わせれば受け取れる（重複は画面が区間の id で除く）。"""
    vid = await _vcenter()
    shown = await _interval(vid, BASE + timedelta(minutes=2))
    late = await _interval(vid, BASE + timedelta(minutes=1), name="Late commit")

    cursor = BASE + timedelta(minutes=2)
    body = (await client.get("/api/dashboard/attention", params={"red_alarms_after": cursor.isoformat()})).json()
    assert body["new_red_alarms"] == {"total": 0, "items": [], "marks": []}

    back = cursor - timedelta(minutes=5)
    body = (await client.get("/api/dashboard/attention", params={"red_alarms_after": back.isoformat()})).json()
    alarms = body["new_red_alarms"]
    assert alarms["total"] == 2
    assert [item["id"] for item in alarms["items"]] == [str(shown), str(late)]
    assert datetime.fromisoformat(body["latest_alarm_seen_at"]) == cursor


@pytest.mark.asyncio
async def test_new_fired_after_latest_row_deleted_and_id_reused(client: AsyncClient) -> None:
    """通知履歴の最新の行を消した後の発火（Codex の指摘）。SQLite は消した最大の id を使い回すので、
    id だけの基準では新しい発火が基準と同じ id になり、数えない。基準の発火の時刻を併せて渡せば数える。"""
    rule_id = await _rule()
    await _history(rule_id, "firing", 0, "ctx-0")
    latest = await _history(rule_id, "firing", 1, "ctx-1")
    marker = (await client.get("/api/dashboard/attention")).json()
    assert marker["latest_fired_history_id"] == latest

    assert (await client.delete(f"/api/alerts/history/{latest}")).status_code == 204
    reused = await _history(rule_id, "firing", 2, "ctx-2")
    async with session_scope() as session:
        dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        assert reused == latest  # 使い回しを再現できている
        # id だけの基準（前の形）では数えない
        body = (await client.get("/api/dashboard/attention", params={"fired_after_id": latest})).json()
        assert body["new_fired"] == {"total": 0, "items": []}

    cursor_at = marker["latest_fired_occurred_at"]
    assert datetime.fromisoformat(cursor_at) == BASE + timedelta(minutes=1)

    body = (await client.get(
        "/api/dashboard/attention", params={"fired_after_id": latest, "fired_after_at": cursor_at}
    )).json()
    assert body["new_fired"]["total"] == 1
    assert [item["context_key"] for item in body["new_fired"]["items"]] == ["ctx-2"]
    assert datetime.fromisoformat(body["latest_fired_occurred_at"]) == BASE + timedelta(minutes=2)

    # 見た後（基準を進めた後）は数えない
    body = (await client.get(
        "/api/dashboard/attention",
        params={"fired_after_id": body["latest_fired_history_id"], "fired_after_at": body["latest_fired_occurred_at"]},
    )).json()
    assert body["new_fired"] == {"total": 0, "items": []}


@pytest.mark.asyncio
async def test_new_fired_time_cursor_does_not_count_old_rows_twice(client: AsyncClient) -> None:
    """発火の時刻の順と id の順が入れ替わっていても（配信の順で行を作るため）、基準の時刻は最大の時刻なので、
    基準以前の行を新しいと数えない。配信のやり直しで進む ``notified_at`` は見ない。"""
    rule_id = await _rule()
    late_time = await _history(rule_id, "firing", 5, "ctx-late-time")
    early_time = await _history(rule_id, "firing", 3, "ctx-early-time")
    assert early_time > late_time
    marker = (await client.get("/api/dashboard/attention")).json()
    assert datetime.fromisoformat(marker["latest_fired_occurred_at"]) == BASE + timedelta(minutes=5)

    async with session_scope() as session:
        row = await session.get(AlertHistory, late_time)
        assert row is not None
        row.notified_at = BASE + timedelta(hours=1)  # 配信のやり直し
    body = (await client.get(
        "/api/dashboard/attention",
        params={"fired_after_id": early_time, "fired_after_at": marker["latest_fired_occurred_at"]},
    )).json()
    assert body["new_fired"] == {"total": 0, "items": []}

    new = await _history(rule_id, "firing", 4, "ctx-new")  # 時刻は基準より前でも、id が新しい
    body = (await client.get(
        "/api/dashboard/attention",
        params={"fired_after_id": early_time, "fired_after_at": marker["latest_fired_occurred_at"]},
    )).json()
    assert body["new_fired"]["total"] == 1
    assert [item["id"] for item in body["new_fired"]["items"]] == [new]


@pytest.mark.asyncio
async def test_new_fired_with_time_cursor_uses_indexes(client: AsyncClient) -> None:
    """id と時刻の組の基準でも、基準より後の範囲だけを索引で引く（全タブから 60 秒ごとに呼ばれる）。

    - id の側: 状態の索引の中の ``rowid>?`` の範囲。行を時刻の順に選ぶため、その範囲（基準より後の新しい行だけ）を
      一時の木で並べ替える
    - 時刻の側: ``occurred_at`` の索引の範囲（状態の索引で基準以前の発火の行を全部たどらない）。索引の順
      （``occurred_at``・rowid）がそのまま ``(occurred_at, id)`` の順なので並べ替えない
    - 最大の時刻: 索引の端だけ（並べ替えの一時の木を作らない）
    """
    from sqlalchemy import event

    rule_id = await _rule()
    await _history(rule_id, "firing", 0)
    async with session_scope() as session:
        engine = session.get_bind()
    if engine.dialect.name != "sqlite":
        pytest.skip("EXPLAIN QUERY PLAN は SQLite だけで確かめる")
    captured: list[tuple[str, object]] = []

    def record(_conn, _cursor, statement, parameters, *_args):  # type: ignore[no-untyped-def]
        if "FROM alert_history" in statement:
            captured.append((statement, parameters))

    sync_engine = engine.sync_engine if hasattr(engine, "sync_engine") else engine
    event.listen(sync_engine, "before_cursor_execute", record)
    try:
        resp = await client.get(
            "/api/dashboard/attention", params={"fired_after_id": 1, "fired_after_at": BASE.isoformat()}
        )
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)
    assert resp.status_code == 200
    assert captured, "通知履歴の問い合わせが見つからない"
    async with session_scope() as session:
        connection = await session.connection()
        for statement, parameters in captured:
            plan = (await connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)).fetchall()
            details = " ".join(str(row[-1]) for row in plan)
            assert "SCAN alert_history" not in details, details
            is_id_part_rows = "alert_history.id >" in statement and "count(" not in statement
            assert "TEMP B-TREE" not in details or is_id_part_rows, details
            if "alert_history.occurred_at >" in statement:
                assert "ix_alert_history_occurred_at (occurred_at>? AND occurred_at<?)" in details, details
            elif "alert_history.id >" in statement:
                # 基準より後で、同じ応答で返す基準以下の範囲
                assert "ix_alert_history_state (state=? AND rowid>? AND rowid<?)" in details, details
            elif "max(alert_history.occurred_at)" in statement:
                assert "ix_alert_history_occurred_at" in details, details


@pytest.mark.asyncio
async def test_new_red_alarms_marks_list_every_interval_up_to_limit(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """行（``items``）は 20 件までだが、区間の id と初めて見た時刻（``marks``）は上限まで全部返す。
    画面は、遡った幅の中で見た区間を id で除くのに使う（行に入らなかった区間を数え続けないため）。"""
    from vcenter_event_assistant.services import dashboard_attention

    vid = await _vcenter()
    ids = [await _interval(vid, BASE + timedelta(seconds=i + 1)) for i in range(25)]
    body = (await client.get("/api/dashboard/attention", params={"red_alarms_after": BASE.isoformat()})).json()
    alarms = body["new_red_alarms"]
    assert alarms["total"] == 25
    assert len(alarms["items"]) == 20
    assert [mark["id"] for mark in alarms["marks"]] == [str(i) for i in reversed(ids)]
    assert datetime.fromisoformat(alarms["marks"][0]["first_seen_at"]) == BASE + timedelta(seconds=25)

    monkeypatch.setattr(dashboard_attention, "NEW_ALARM_MARKS_LIMIT", 3)
    body = (await client.get("/api/dashboard/attention", params={"red_alarms_after": BASE.isoformat()})).json()
    assert body["new_red_alarms"]["total"] == 25
    assert [mark["id"] for mark in body["new_red_alarms"]["marks"]] == [str(i) for i in reversed(ids[-3:])]


@pytest.mark.asyncio
async def test_attention_rejects_negative_cursor(client: AsyncClient) -> None:
    resp = await client.get("/api/dashboard/attention?fired_after_id=-1")
    assert resp.status_code == 422
