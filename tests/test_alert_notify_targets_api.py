"""ルールの通知先 ``notify_targets`` を API で受け付ける（Issue #576 の計画書 2.5「ルールごとの通知先」）。

配送まで通すのは ``services/alerting/test_deliver_per_target.py``。PostgreSQL の側は ``incident_db`` が ``VEA_TEST_POSTGRES_URL`` を読み、無ければ skip。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from vcenter_event_assistant.api.deps import get_app_settings
from vcenter_event_assistant.db.models import AlertDelivery, AlertRule, AlertState, EventRecord, VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.main import create_app
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.settings import get_settings

pytestmark = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)

RULE = {"name": "r", "rule_type": "event_score", "alert_level": "warning", "config": {"threshold": 60}}
TARGETS = ["email", "webhook:ops"]


@pytest.fixture
def configured():
    return get_settings().model_copy(update={
        "alert_webhooks": SecretStr(json.dumps([{"name": "ops", "url": "https://hooks.example.com/TOKEN"}])),
    })


@pytest.fixture
async def client(incident_db, open_client, configured):
    app = create_app()
    app.dependency_overrides[get_app_settings] = lambda: configured
    async with open_client("admin", app=app) as admin:
        yield admin


async def _create(client: AsyncClient, **extra) -> dict:
    response = await client.post("/api/alerts/rules", json=RULE | extra)
    assert response.status_code == 201, response.text
    return response.json()


async def _patch(client: AsyncClient, rule: dict, **body) -> dict:
    response = await client.patch(f"/api/alerts/rules/{rule['id']}", json={"revision": rule["revision"], **body})
    assert response.status_code == 200, response.text
    return response.json()


async def _import(client: AsyncClient, *rules: dict, **options) -> dict:
    response = await client.post("/api/alerts/rules/import", json={"rules": list(rules), **options})
    assert response.status_code == 200, response.text
    return response.json()


async def _saved(client: AsyncClient) -> dict[str, list[str] | None]:
    return {rule["name"]: rule["notify_targets"] for rule in (await client.get("/api/alerts/rules")).json()}


def _audit(caplog) -> list[str]:
    lines = [r.getMessage() for r in caplog.records if r.name == "vcenter_event_assistant.audit"]
    return [line.split("event=alert_rule.notify_targets ")[1] for line in lines if "notify_targets" in line]


async def test_omitted_keeps_null_resets_and_empty_is_kept(client: AsyncClient) -> None:
    rule = await _create(client)
    assert rule["notify_targets"] is None  # 今までと同じメールだけ
    async with session_scope() as session:
        assert await session.scalar(select(AlertRule.id).where(AlertRule.notify_targets.is_(None))) == rule["id"]
    rule = await _patch(client, rule, notify_targets=[*TARGETS, "email"])
    assert rule["notify_targets"] == TARGETS  # 同じ名前は 1 つにする
    # 欄を知らないクライアントの保存で消えない
    rule = await _patch(client, rule, name="r", is_enabled=False, config={"threshold": 70})
    assert rule["notify_targets"] == TARGETS
    rule = await _patch(client, rule, notify_targets=[])
    assert await _saved(client) == {"r": []}
    rule = await _patch(client, rule, notify_targets=None)
    assert await _saved(client) == {"r": None}
    async with session_scope() as session:  # JSON の null ではなく SQL の NULL
        assert await session.scalar(select(AlertRule.id).where(AlertRule.notify_targets.is_(None))) == rule["id"]
    assert (await _create(client, name="with", notify_targets=TARGETS))["notify_targets"] == TARGETS


@pytest.mark.parametrize("value", [
    "email", ["ops"], ["Email"], ["webhook:"], ["webhook:email"], ["webhook:a b"], ["webhook:https://x/TOKEN"],
    ["webhook:" + "a" * 65], [1], [None], {"email": True}, [f"webhook:n{i}" for i in range(21)],
])
async def test_malformed_targets_are_rejected_everywhere(client: AsyncClient, value) -> None:
    rule = await _create(client)
    body = {"revision": rule["revision"], "notify_targets": value}
    assert (await client.post("/api/alerts/rules", json=RULE | {"name": "x", "notify_targets": value})).status_code == 422
    assert (await client.patch(f"/api/alerts/rules/{rule['id']}", json=body)).status_code == 422
    imported = {"rules": [RULE | {"notify_targets": value}]}
    assert (await client.post("/api/alerts/rules/import", json=imported)).status_code == 422
    assert await _saved(client) == {"r": None}


async def test_error_text_the_screen_matches(client: AsyncClient) -> None:
    """画面の ``alertRulesImportErrors.ts`` が、この文の ``notify_targets`` で見分ける。"""
    imported = {"rules": [RULE | {"notify_targets": ["ops"]}]}
    (error,) = (await client.post("/api/alerts/rules/import", json=imported)).json()["detail"]
    assert error["msg"] == 'Value error, notify_targets must contain only "email" or "webhook:<name>"'


async def test_unknown_names_are_saved_and_reported_by_import(client: AsyncClient) -> None:
    gone = ["webhook:gone", "webhook:OPS", "webhook:ops"]  # 名前は大文字と小文字も区別する
    result = await _import(client, RULE | {"notify_targets": gone}, RULE | {"name": "s"})
    assert result["unknown_notify_targets"] == ["webhook:OPS", "webhook:gone"]
    assert await _saved(client) == {"r": gone, "s": None}
    # 設定から消えた名前を持つルールも、ほかの欄を変えられる
    rule = next(r for r in (await client.get("/api/alerts/rules")).json() if r["name"] == "r")
    assert (await _patch(client, rule, name="r2", notify_targets=gone))["notify_targets"] == gone
    assert (await _create(client, name="t", notify_targets=["webhook:gone"]))["notify_targets"] == ["webhook:gone"]


async def test_import_reports_only_the_names_it_saved(client: AsyncClient) -> None:
    """飛ばしたルールと、欄の無いルールに前から入っている名前は、ファイルに無いので知らせない。"""
    await _create(client, name="a", notify_targets=["webhook:gone"])
    result = await _import(
        client, RULE | {"name": "a", "notify_targets": ["webhook:other"]},
        RULE | {"name": "n", "notify_targets": ["webhook:new"]}, overwrite_existing=False,
    )
    assert result["unknown_notify_targets"] == ["webhook:new"]
    assert (await _import(client, RULE | {"name": "a"}))["unknown_notify_targets"] == []
    assert await _saved(client) == {"a": ["webhook:gone"], "n": ["webhook:new"]}


async def test_openapi_explains_the_targets(client: AsyncClient) -> None:
    schemas = create_app().openapi()["components"]["schemas"]
    for name in ("AlertRuleCreate", "AlertRuleUpdate", "AlertRuleRead"):
        description = schemas[name]["properties"]["notify_targets"]["description"]
        assert "まだ" not in description and "`email` を含まない一覧では、発火のメールは届かない" in description


@pytest.mark.parametrize("role", ["viewer", "admin"])
async def test_webhook_names_are_listed_without_secrets(incident_db, open_client, role) -> None:
    """ルールの一覧と同じ権限で読める。返すのは名前と形だけ。"""
    items = [
        {"name": "ops", "url": "https://hooks.example.com/TOKEN", "secret": "S-CANARY", "authorization": "Bearer A-CANARY"},
        {"name": "chat", "url": "https://hooks.example.com/TOKEN", "format": "slack"},
    ]
    app = create_app()
    settings = get_settings()
    app.dependency_overrides[get_app_settings] = lambda: settings
    async with open_client(role, app=app) as client:
        response = await client.get("/api/alerts/webhooks")
        assert (response.status_code, response.json()) == (200, [])
        settings = settings.model_copy(update={"alert_webhooks": SecretStr(json.dumps(items))})
        response = await client.get("/api/alerts/webhooks")
    assert (response.status_code, response.json()) == (
        200, [{"name": "ops", "format": "json"}, {"name": "chat", "format": "slack"}],
    )
    assert not [text for text in ("CANARY", "TOKEN", "hooks.example.com") if text in response.text]


async def test_import_keeps_omitted_resets_null_and_skips_existing(client: AsyncClient) -> None:
    for name in ("a", "b", "c"):
        await _create(client, name=name, notify_targets=TARGETS)
    result = await _import(
        client, RULE | {"name": "a", "config": {"threshold": 80}}, RULE | {"name": "b", "notify_targets": None},
        RULE | {"name": "c", "notify_targets": []}, RULE | {"name": "d", "notify_targets": ["webhook:ops"]},
    )
    assert result["unknown_notify_targets"] == []
    assert await _saved(client) == {"a": TARGETS, "b": None, "c": [], "d": ["webhook:ops"]}
    await _import(client, RULE | {"name": "a", "notify_targets": []}, overwrite_existing=False)
    assert (await _saved(client))["a"] == TARGETS


async def test_changes_are_audited_without_rule_names(client: AsyncClient, caplog) -> None:
    caplog.set_level("INFO", logger="vcenter_event_assistant.audit")
    plain = await _create(client, name="secret-name")
    plain = await _patch(client, plain, is_enabled=False)
    await _import(client, RULE | {"name": "secret-name"})
    assert _audit(caplog) == []
    rule = await _create(client, notify_targets=TARGETS)
    rule = await _patch(client, rule, notify_targets=[])
    rule = await _patch(client, rule, notify_targets=None)
    await _import(client, RULE | {"notify_targets": TARGETS}, RULE | {"name": "secret-name", "notify_targets": None})
    lines = _audit(caplog)
    assert [line.split("operation=")[1] for line in lines] == [
        f"create rule_id={rule['id']} targets=email,webhook:ops", f"update rule_id={rule['id']} targets=none",
        f"update rule_id={rule['id']} targets=default", "import changed=1",
    ]
    assert all("username=" in line and "secret-name" not in line for line in lines)


@pytest.mark.parametrize(("targets", "names"), [
    (None, ["email"]), ([], []), (["webhook:ops"], ["ops"]), (TARGETS, ["email", "ops"]),
])
async def test_saved_targets_decide_the_deliveries(client: AsyncClient, configured, targets, names) -> None:
    settings = configured.model_copy(update={"smtp_host": "smtp.test", "alert_email_to": "ops@example.com"})
    await _create(client, notify_targets=targets)
    now = datetime.now(timezone.utc)
    async with session_scope() as session:
        vcenter = VCenter(name="vc", host="vc", username="u", password="p")
        session.add(vcenter)
        await session.flush()
        session.add(EventRecord(
            vcenter_id=vcenter.id, vmware_key=1, occurred_at=now, event_type="x.y", message="m", notable_score=90,
        ))
    evaluator = AlertEvaluator(settings)
    assert (await evaluator.evaluate_all()).firings == 1
    async with session_scope() as session:
        state = (await session.scalars(select(AlertState))).one()
        assert (state.open_targets, state.notify_seq) == (names, 1)
        rule_id = state.rule_id
    (row,) = (await client.get("/api/alerts/history")).json()["items"]
    assert row["can_resolve"] is True and row.get("resolves_silently", False) is (names == [])
    await evaluator.resolve_event_alert_manually(rule_id, "x.y")
    async with session_scope() as session:
        deliveries = list(await session.scalars(select(AlertDelivery).order_by(AlertDelivery.id)))
        assert [(d.channel, d.destination, d.status, d.sequence) for d in deliveries] == [
            ("email" if name == "email" else "webhook", name, "pending", sequence) for sequence in (1, 2) for name in names
        ]
        assert all(isinstance(d.alert_uid, uuid.UUID) for d in deliveries) and len({d.alert_uid for d in deliveries}) <= 1
        assert (await session.scalars(select(AlertState))).one().open_targets == []
