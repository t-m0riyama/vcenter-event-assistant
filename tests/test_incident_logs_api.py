"""インシデントへのログの紐付け（Issue #548）: 写し、権限、解除、元の行と削除の扱い。"""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from vcenter_event_assistant.db.models import IncidentEntry, IncidentLog, LogRecord, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.ingestion import purge_old_logs
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.asyncio
ROOT = "/api/incidents"
AT = datetime(2026, 12, 8, 1, 2, 3, 123456, tzinfo=timezone.utc)


def timed(id, at=AT):
    return {"id": id, "occurred_at": at.isoformat()}


async def seed_logs(count=3, *, effective_at=AT):
    async with session_scope() as session:
        vc = VCenter(name="調査先", host="vc.example", username="u", password="p")
        session.add(vc)
        await session.flush()
        rows = [
            LogRecord(
                vcenter_id=vc.id, collector_id="vcenter_ssh_logs", source_id=f"esx-{index}",
                host=f"esx-{index}.example", log_kind="vmkernel", file_generation="gen-1", byte_offset=index * 100,
                occurred_at=None if index == 1 else AT - timedelta(seconds=1), collected_at=AT + timedelta(seconds=5),
                effective_at=effective_at, severity="error" if index else None,
                message=("本" * 2100) if index == 0 else f"短い本文 {index}",
            )
            for index in range(count)
        ]
        session.add_all(rows)
        await session.flush()
        return vc.id, [row.id for row in rows]


async def link_count(incident_id: str) -> int:
    async with session_scope() as session:
        return await session.scalar(
            select(func.count()).select_from(IncidentLog).where(IncidentLog.incident_id == UUID(incident_id))
        ) or 0


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_incident_log_links_copy_summary_and_outlive_source(incident_db, open_client):
    vcenter_id, logs = await seed_logs()
    async with open_client() as client:
        created = await client.post(ROOT, json={"title": "ログ", "logs": [timed(logs[0])]})
        assert created.status_code == 201
        data = created.json()
        assert [item["result"] for item in data["link_results"]["logs"]] == ["added"]
        incident = data["incident"]
        path = f"{ROOT}/{incident['id']}"
        [log] = incident["logs"]
        assert log == {
            "id": log["id"], "incident_id": incident["id"], "log_id": logs[0], "vcenter_id": str(vcenter_id),
            "vcenter_name": "調査先", "collector_id": "vcenter_ssh_logs", "source_id": "esx-0", "log_kind": "vmkernel",
            "file_generation": "gen-1", "byte_offset": 0, "host": "esx-0.example", "severity": None,
            "occurred_at": "2026-12-08T01:02:02.123456Z", "collected_at": "2026-12-08T01:02:08.123456Z",
            "effective_at": "2026-12-08T01:02:03.123456Z", "message": "本" * 2000, "message_truncated": True,
            "added_by": "test-admin", "added_at": log["added_at"], "source_exists": True,
        }
        assert incident["entries"][-1]["body"] == "ログ 1 件を追加しました。"

        linked = await client.post(f"{path}/logs", json={"items": [
            timed(logs[0]),
            timed(logs[1], AT - timedelta(microseconds=1)),
            {"id": logs[2], "occurred_from": AT.isoformat(), "occurred_to": AT.isoformat()},
            {"id": logs[1], "occurred_at": AT.isoformat()},
            timed(999999),
            timed(2 ** 63),
        ]})
        assert linked.status_code == 200
        body = linked.json()
        assert body["added"] == 1
        assert body["results"] == [
            {"id": logs[0], "result": "already_linked", "link_id": log["id"]},
            {"id": logs[1], "result": "not_found"},
            {"id": logs[2], "result": "added", "link_id": body["results"][2]["link_id"]},
            {"id": 999999, "result": "not_found"},
            {"id": 2 ** 63, "result": "not_found"},
        ]
        detail = (await client.get(path)).json()
        assert [row["log_id"] for row in detail["logs"]] == [logs[0], logs[2]]
        short = detail["logs"][1]
        assert short["message"] == "短い本文 2" and short["message_truncated"] is False
        assert detail["entries"][-1]["body"] == "ログ 1 件を追加しました。1 件は紐付け済みでした。3 件は見つかりませんでした。"
        page = (await client.get(ROOT)).json()
        assert [page["items"][0][f"{kind}_count"] for kind in ("event", "alert", "snapshot", "log")] == [0, 0, 0, 2]

        # 保持期間の削除で元の行が消え、SQLite で同じ ID が別の行に使われても、写しは残り、元の行は無いと分かる。
        async with session_scope() as session:
            await session.execute(update(LogRecord).values(effective_at=AT - timedelta(days=400)))
            assert await purge_old_logs(session, settings=get_settings()) == 3
            session.add(LogRecord(
                id=logs[0], vcenter_id=vcenter_id, collector_id="vcenter_ssh_logs", source_id="other", host="x",
                log_kind="vmkernel", file_generation="gen-2", byte_offset=0, collected_at=AT, effective_at=AT,
                message="別の行",
            ))
        after = (await client.get(path)).json()
        assert after["logs"] == [{**row, "source_exists": False} for row in detail["logs"]]
        again = await client.post(f"{path}/logs", json={"items": [timed(logs[0])]})
        assert again.json()["results"][0]["result"] == "added"


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_incident_log_link_round_trips_list_timestamp(incident_db, open_client):
    _, logs = await seed_logs(1)
    async with open_client() as client:
        listed = (await client.get("/api/logs")).json()["items"][0]
        assert listed["effective_at"] == "2026-12-08T01:02:03.123456Z"
        created = (await client.post(ROOT, json={"title": "往復"})).json()["incident"]
        response = await client.post(f"{ROOT}/{created['id']}/logs", json={
            "items": [{"id": listed["id"], "occurred_at": listed["effective_at"]}],
        })
        [result] = response.json()["results"]
        assert result == {"id": logs[0], "result": "added", "link_id": result["link_id"]}


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_incident_log_message_limit_and_deleted_vcenter(incident_db, open_client):
    vcenter_id, logs = await seed_logs(2)
    async with session_scope() as session:
        await session.execute(update(LogRecord).where(LogRecord.id == logs[0]).values(message="字" * 2000))
        await session.execute(update(LogRecord).where(LogRecord.id == logs[1]).values(message="字" * 2001))
    async with open_client() as client:
        created = (await client.post(ROOT, json={"title": "境界", "logs": [timed(logs[0])]})).json()["incident"]
        path = f"{ROOT}/{created['id']}"
        added = await client.post(f"{path}/logs", json={"items": [timed(logs[1])]})
        assert added.json()["added"] == 1
        exact, over = (await client.get(path)).json()["logs"]
        assert (len(exact["message"]), exact["message_truncated"]) == (2000, False)
        assert (len(over["message"]), over["message_truncated"]) == (2000, True)
        assert (await client.delete(f"{path}/logs/{over['id']}")).status_code == 204

        # vCenter を消すとログの行も消える（CASCADE）。写しは残り、新しい紐付けは not_found になる。
        assert (await client.delete(f"/api/vcenters/{vcenter_id}")).status_code == 204
        relinked = await client.post(f"{path}/logs", json={"items": [timed(logs[1])]})
        assert relinked.json() == {"added": 0, "results": [{"id": logs[1], "result": "not_found"}]}
        [kept] = (await client.get(path)).json()["logs"]
        assert kept == {**exact, "source_exists": False}


async def test_incident_log_roles_and_unlink(client, viewer_client, operator_client, anon_client):
    _, logs = await seed_logs(2)
    incident = (await client.post(ROOT, json={"title": "権限"})).json()["incident"]
    path = f"{ROOT}/{incident['id']}"
    assert (await anon_client.post(f"{path}/logs", json={"items": [timed(logs[0])]})).status_code == 401
    assert (await anon_client.get(path)).status_code == 401
    assert (await viewer_client.post(f"{path}/logs", json={"items": [timed(logs[0])]})).status_code == 403
    added = await operator_client.post(f"{path}/logs", json={"items": [timed(logs[0])]})
    assert added.status_code == 200
    link_id = added.json()["results"][0]["link_id"]
    viewed = (await viewer_client.get(path)).json()
    assert [row["id"] for row in viewed["logs"]] == [link_id]

    missing = "00000000-0000-0000-0000-000000000000"
    assert (await operator_client.post(f"{ROOT}/{missing}/logs", json={"items": [timed(logs[0])]})).status_code == 404
    assert (await operator_client.post(f"{ROOT}/bad-id/logs", json={"items": [timed(logs[0])]})).status_code == 404
    another = (await client.post(ROOT, json={"title": "別件"})).json()["incident"]
    assert (await viewer_client.delete(f"{path}/logs/{link_id}")).status_code == 403
    assert (await anon_client.delete(f"{path}/logs/{link_id}")).status_code == 401
    assert (await operator_client.delete(f"{ROOT}/{another['id']}/logs/{link_id}")).status_code == 404
    assert (await operator_client.delete(f"{path}/logs/{2 ** 63}")).status_code == 404
    assert (await operator_client.delete(f"{path}/logs/{link_id}")).status_code == 204
    assert (await operator_client.delete(f"{path}/logs/{link_id}")).status_code == 404
    detail = (await viewer_client.get(path)).json()
    assert detail["logs"] == []
    assert detail["entries"][-1]["body"] == "ログ 1 件の紐付けを外しました。"
    assert detail["revision"] == incident["revision"]

    # 解決済みのインシデントにも、イベントと同じく紐付けられる。
    resolved = await operator_client.patch(path, json={"revision": incident["revision"], "status": "resolved"})
    assert resolved.status_code == 200
    relinked = await operator_client.post(f"{path}/logs", json={"items": [timed(logs[1])]})
    assert relinked.json()["added"] == 1


async def test_incident_log_requests_are_validated(client):
    _, logs = await seed_logs(1)
    created = (await client.post(ROOT, json={"title": "入力検証"})).json()["incident"]
    path = f"{ROOT}/{created['id']}/logs"
    for body in (
        {"items": [{"id": logs[0]}]},
        {"items": [timed(logs[0])] * 101},
        {"items": [{**timed(logs[0]), "message": "偽の写し"}]},
        {"items": [], "log": "余分"},
    ):
        response = await client.post(path, json=body)
        assert response.status_code == 422, (body, response.text)
    assert (await client.post(ROOT, json={"title": "多すぎる", "logs": [timed(logs[0])] * 101})).status_code == 422
    assert (await client.get(f"{ROOT}/{created['id']}")).json() == created


async def test_incident_log_link_limit(client, monkeypatch):
    from vcenter_event_assistant.services import incidents

    monkeypatch.setitem(incidents.LINK_LIMITS, IncidentLog, 2)
    _, logs = await seed_logs(3)
    created = (await client.post(ROOT, json={"title": "上限"})).json()["incident"]
    response = await client.post(f"{ROOT}/{created['id']}/logs", json={"items": [timed(i) for i in logs]})
    assert [item["result"] for item in response.json()["results"]] == ["added", "added", "limit_exceeded"]
    again = await client.post(f"{ROOT}/{created['id']}/logs", json={"items": [timed(logs[0]), timed(logs[2])]})
    assert [item["result"] for item in again.json()["results"]] == ["already_linked", "limit_exceeded"]


@pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
async def test_incident_log_copies_are_deleted_with_incident(incident_db, open_client):
    from vcenter_event_assistant.jobs.scheduler import purge_retention

    _, logs = await seed_logs(1)
    async with open_client() as client:
        deleted = (await client.post(ROOT, json={"title": "削除", "logs": [timed(logs[0])]})).json()["incident"]
        expired = (await client.post(ROOT, json={
            "title": "期限切れ", "status": "resolved", "logs": [timed(logs[0])],
        })).json()["incident"]
        kept = (await client.post(ROOT, json={"title": "残す", "logs": [timed(logs[0])]})).json()["incident"]
        assert [await link_count(row["id"]) for row in (deleted, expired, kept)] == [1, 1, 1]

        assert (await client.delete(f"{ROOT}/{deleted['id']}")).status_code == 204
        assert await link_count(deleted["id"]) == 0
        async with session_scope() as session:
            from vcenter_event_assistant.db.models import Incident

            await session.execute(update(Incident).where(Incident.id == UUID(expired["id"])).values(
                resolved_at=datetime.now(timezone.utc) - timedelta(days=91),
            ))
        await purge_retention(get_settings().model_copy(update={"incident_retention_days": 90}))
        assert await link_count(expired["id"]) == 0
        assert await link_count(kept["id"]) == 1
        async with session_scope() as session:
            assert await session.scalar(select(func.count()).select_from(IncidentEntry).where(
                IncidentEntry.incident_id == UUID(expired["id"]),
            )) == 0
