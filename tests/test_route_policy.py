"""全 API route が最低ロールを宣言していることと、その対応表のスナップショット。

route を追加・変更したらこの表も更新すること（意図しない無認可 route を防ぐ）。
"""

from __future__ import annotations

import re
import uuid

import pytest
from fastapi.routing import APIRoute

from vcenter_event_assistant.api.auth_deps import MIN_ROLE_ATTR, get_current_principal
from vcenter_event_assistant.auth.roles import Role
from vcenter_event_assistant.main import create_app
from vcenter_event_assistant.plugins.registry import (
    build_collector_registry,
    set_collector_registry,
)
from vcenter_event_assistant.settings import Settings, get_settings

PUBLIC = "public"
AUTHENTICATED = "authenticated"
VIEWER, OPERATOR, ADMIN = Role.VIEWER.value, Role.OPERATOR.value, Role.ADMIN.value

EXPECTED: dict[tuple[str, str], str] = {
    # auth（保護対象 router の外）
    ("GET", "/api/auth/realms"): PUBLIC,
    ("POST", "/api/auth/login"): PUBLIC,
    ("POST", "/api/auth/logout"): PUBLIC,
    ("GET", "/api/auth/me"): AUTHENTICATED,
    ("POST", "/api/auth/me/password"): AUTHENTICATED,
    ("GET", "/api/auth/users"): ADMIN,
    ("POST", "/api/auth/users"): ADMIN,
    ("PATCH", "/api/auth/users/{user_id}"): ADMIN,
    ("DELETE", "/api/auth/users/{user_id}"): ADMIN,
    ("POST", "/api/auth/users/{user_id}/password"): ADMIN,
    ("POST", "/api/auth/users/{user_id}/sessions/revoke"): ADMIN,
    ("POST", "/api/auth/users/{user_id}/unlock"): ADMIN,
    ("GET", "/api/auth/directories"): ADMIN,
    ("POST", "/api/auth/directories"): ADMIN,
    ("GET", "/api/auth/directories/policy"): ADMIN,
    ("PATCH", "/api/auth/directories/{directory_id}"): ADMIN,
    ("DELETE", "/api/auth/directories/{directory_id}"): ADMIN,
    ("POST", "/api/auth/directories/test"): ADMIN,
    ("POST", "/api/auth/directories/{directory_id}/test"): ADMIN,
    # config / ルール類
    ("GET", "/api/config"): VIEWER,
    ("GET", "/api/event-patterns"): VIEWER,
    ("GET", "/api/event-patterns/history"): VIEWER,
    ("GET", "/api/event-patterns/procedures"): VIEWER,
    ("GET", "/api/event-score-rules"): VIEWER,
    ("POST", "/api/event-score-rules"): ADMIN,
    ("POST", "/api/event-score-rules/import"): ADMIN,
    ("PATCH", "/api/event-score-rules/{rule_id}"): ADMIN,
    ("DELETE", "/api/event-score-rules/{rule_id}"): ADMIN,
    ("GET", "/api/event-type-guides"): VIEWER,
    ("POST", "/api/event-type-guides"): ADMIN,
    ("POST", "/api/event-type-guides/import"): ADMIN,
    ("PATCH", "/api/event-type-guides/{guide_id}"): ADMIN,
    ("DELETE", "/api/event-type-guides/{guide_id}"): ADMIN,
    # vCenter
    ("GET", "/api/vcenters"): VIEWER,
    ("POST", "/api/vcenters"): ADMIN,
    ("GET", "/api/vcenters/{vcenter_id}"): VIEWER,
    ("PATCH", "/api/vcenters/{vcenter_id}"): ADMIN,
    ("DELETE", "/api/vcenters/{vcenter_id}"): ADMIN,
    ("GET", "/api/vcenters/{vcenter_id}/test"): OPERATOR,
    # 参照系
    ("GET", "/api/events/event-types"): VIEWER,
    ("GET", "/api/events/rate-series"): VIEWER,
    ("GET", "/api/events"): VIEWER,
    ("GET", "/api/events/{event_id}"): VIEWER,
    ("PATCH", "/api/events/{event_id}"): OPERATOR,
    ("GET", "/api/logs"): VIEWER,
    ("GET", "/api/logs/patterns"): VIEWER,
    ("GET", "/api/logs/export.csv"): VIEWER,
    ("GET", "/api/metrics/baseline"): VIEWER,
    ("GET", "/api/metrics/catalog"): VIEWER,
    ("GET", "/api/metrics/keys"): VIEWER,
    ("GET", "/api/metrics"): VIEWER,
    ("GET", "/api/inventory/impact"): VIEWER,
    ("GET", "/api/entities/summary"): VIEWER,
    ("GET", "/api/entities/alerts"): VIEWER,
    ("GET", "/api/entities/incidents"): VIEWER,
    ("GET", "/api/search"): VIEWER,
    ("GET", "/api/inventory/top-vms"): VIEWER,
    ("GET", "/api/inventory/config-diffs"): VIEWER,
    ("GET", "/api/inventory/entity-states"): VIEWER,
    ("GET", "/api/inventory/entity-state-changes"): VIEWER,
    ("GET", "/api/inventory/attention/vms"): VIEWER,
    ("GET", "/api/inventory/attention/hosts"): VIEWER,
    ("GET", "/api/inventory/attention/expirations"): VIEWER,
    ("GET", "/api/inventory/status"): VIEWER,
    ("GET", "/api/inventory/storage/device-lookup"): VIEWER,
    ("GET", "/api/inventory/storage/mounts"): VIEWER,
    ("GET", "/api/inventory/storage/paths"): VIEWER,
    ("GET", "/api/alarms/summary"): VIEWER,
    ("GET", "/api/alarms/active"): VIEWER,
    ("GET", "/api/alarms/history"): VIEWER,
    ("GET", "/api/tasks/running/summary"): VIEWER,
    ("GET", "/api/tasks/running"): VIEWER,
    ("GET", "/api/dashboard/attention"): VIEWER,
    ("GET", "/api/dashboard/summary"): VIEWER,
    ("GET", "/api/dashboard/firing-alerts"): VIEWER,
    ("GET", "/api/dashboard/detected-patterns"): VIEWER,
    ("GET", "/api/digests"): VIEWER,
    ("GET", "/api/digests/{digest_id}"): VIEWER,
    ("POST", "/api/digests/run"): OPERATOR,
    ("POST", "/api/chat"): OPERATOR,
    ("POST", "/api/chat/preview"): OPERATOR,
    ("POST", "/api/incident-timeline/view"): VIEWER,
    ("POST", "/api/incident-timeline/export"): VIEWER,
    ("POST", "/api/incident-timeline/alarm-clues"): VIEWER,
    ("POST", "/api/incident-timeline/snapshots/manual"): OPERATOR,
    ("GET", "/api/incident-timeline/snapshots/manual"): VIEWER,
    ("GET", "/api/incident-timeline/snapshots/manual/{snapshot_id}"): VIEWER,
    ("GET", "/api/incident-timeline/snapshots/manual/{snapshot_id}/evidence"): VIEWER,
    ("GET", "/api/incident-timeline/snapshots/manual/{id}/export"): VIEWER,
    # インシデント
    ("GET", "/api/incidents"): VIEWER,
    ("GET", "/api/incidents/{id}"): VIEWER,
    ("GET", "/api/incidents/{id}/procedures"): VIEWER,
    ("GET", "/api/incidents/{id}/diagnostic-runs/{run_id}"): VIEWER,
    ("POST", "/api/incidents"): OPERATOR,
    ("PATCH", "/api/incidents/{id}"): OPERATOR,
    ("DELETE", "/api/incidents/{id}"): ADMIN,
    ("POST", "/api/incidents/{id}/entries"): OPERATOR,
    ("DELETE", "/api/incidents/{id}/entries/{entry_id}"): ADMIN,
    ("POST", "/api/incidents/{id}/events"): OPERATOR,
    ("DELETE", "/api/incidents/{id}/events/{link_id}"): OPERATOR,
    ("POST", "/api/incidents/{id}/alerts"): OPERATOR,
    ("DELETE", "/api/incidents/{id}/alerts/{link_id}"): OPERATOR,
    ("POST", "/api/incidents/{id}/snapshots"): OPERATOR,
    ("DELETE", "/api/incidents/{id}/snapshots/{link_id}"): OPERATOR,
    ("POST", "/api/incidents/{id}/logs"): OPERATOR,
    ("DELETE", "/api/incidents/{id}/logs/{link_id}"): OPERATOR,
    ("GET", "/api/incidents/{id}/export"): VIEWER,
    ("GET", "/api/incidents/{id}/llm-texts"): VIEWER,
    ("GET", "/api/incidents/{id}/llm-texts/{text_id}"): VIEWER,
    ("DELETE", "/api/incidents/{id}/llm-texts/{text_id}"): ADMIN,
    ("GET", "/api/incident-llm-texts"): OPERATOR,
    ("POST", "/api/incidents/{id}/llm-texts/preview"): OPERATOR,
    ("POST", "/api/incidents/{id}/llm-texts"): OPERATOR,
    # アラート
    ("GET", "/api/alerts/rules"): VIEWER,
    ("GET", "/api/alerts/webhooks"): VIEWER,
    ("POST", "/api/alerts/rules"): ADMIN,
    ("PATCH", "/api/alerts/rules/{rule_id}"): ADMIN,
    ("DELETE", "/api/alerts/rules/{rule_id}"): ADMIN,
    ("POST", "/api/alerts/rules/import"): ADMIN,
    ("GET", "/api/alerts/history"): VIEWER,
    ("POST", "/api/alerts/states/resolve"): OPERATOR,
    ("POST", "/api/alerts/history/bulk-delete"): ADMIN,
    ("DELETE", "/api/alerts/history/{history_id}"): ADMIN,
    ("POST", "/api/ingest/run"): OPERATOR,
    # プラグイン
    ("GET", "/api/plugins/collectors"): VIEWER,
    ("GET", "/api/plugins/collectors/runs"): VIEWER,
    ("GET", "/api/plugins/collectors/event-spans"): VIEWER,
    ("PATCH", "/api/plugins/collectors/{plugin_id}"): ADMIN,
    ("POST", "/api/plugins/collectors/reload"): ADMIN,
    ("GET", "/api/plugins/installed"): ADMIN,
    ("POST", "/api/plugins/installed"): ADMIN,
    ("POST", "/api/plugins/installed/upload"): ADMIN,
    ("DELETE", "/api/plugins/installed/{distribution}"): ADMIN,
    ("GET", "/api/plugins/collectors/{plugin_id}/configuration"): ADMIN,
    ("PUT", "/api/plugins/collectors/{plugin_id}/draft"): ADMIN,
    ("POST", "/api/plugins/collectors/{plugin_id}/draft/import"): ADMIN,
    ("POST", "/api/plugins/collectors/{plugin_id}/draft/validate"): ADMIN,
    ("POST", "/api/plugins/collectors/{plugin_id}/draft/actions/{action}"): ADMIN,
    ("POST", "/api/plugins/collectors/{plugin_id}/draft/apply"): ADMIN,
    ("GET", "/api/plugins/ssh/credentials"): ADMIN,
    ("POST", "/api/plugins/ssh/credentials"): ADMIN,
    ("GET", "/api/plugins/ssh/credentials/{identifier}/public-key"): ADMIN,
    ("DELETE", "/api/plugins/ssh/credentials/{identifier}"): ADMIN,
    ("GET", "/api/plugins/ssh/connections"): ADMIN,
    ("POST", "/api/plugins/ssh/connections"): ADMIN,
    ("PUT", "/api/plugins/ssh/connections/{identifier}"): ADMIN,
    ("POST", "/api/plugins/ssh/connections/{identifier}/host-key"): ADMIN,
    ("POST", "/api/plugins/ssh/connections/{identifier}/approve"): ADMIN,
    ("GET", "/api/plugins/vcenters/{identifier}/hosts"): ADMIN,
    # ログのホストの対応
    ("GET", "/api/log-hosts"): ADMIN,
    ("PUT", "/api/log-hosts/links"): ADMIN,
    ("DELETE", "/api/log-hosts/links/{identifier}"): ADMIN,
    # 診断の設定と実行
    ("GET", "/api/diagnostics/ssh/credentials"): ADMIN,
    ("POST", "/api/diagnostics/ssh/credentials"): ADMIN,
    ("GET", "/api/diagnostics/ssh/credentials/{identifier}/public-key"): ADMIN,
    ("DELETE", "/api/diagnostics/ssh/credentials/{identifier}"): ADMIN,
    ("GET", "/api/diagnostics/ssh/connections"): ADMIN,
    ("POST", "/api/diagnostics/ssh/connections"): ADMIN,
    ("PUT", "/api/diagnostics/ssh/connections/{identifier}"): ADMIN,
    ("POST", "/api/diagnostics/ssh/connections/{identifier}/host-key"): ADMIN,
    ("POST", "/api/diagnostics/ssh/connections/{identifier}/approve"): ADMIN,
    ("GET", "/api/diagnostics/vcenters/{identifier}/hosts"): ADMIN,
    ("GET", "/api/diagnostics/commands"): ADMIN,
    ("POST", "/api/diagnostics/commands"): ADMIN,
    ("PUT", "/api/diagnostics/commands/{identifier}"): ADMIN,
    ("DELETE", "/api/diagnostics/commands/{identifier}"): ADMIN,
    ("GET", "/api/diagnostics/targets"): ADMIN,
    ("POST", "/api/diagnostics/targets"): ADMIN,
    ("PUT", "/api/diagnostics/targets/{identifier}"): ADMIN,
    ("DELETE", "/api/diagnostics/targets/{identifier}"): ADMIN,
    ("POST", "/api/diagnostics/incidents/{id}/runs/preview"): ADMIN,
    ("POST", "/api/diagnostics/incidents/{id}/runs"): ADMIN,
}


def _declared_policy(route: APIRoute) -> str:
    roles = [
        getattr(dep.dependency, MIN_ROLE_ATTR)
        for dep in route.dependencies
        if hasattr(dep.dependency, MIN_ROLE_ATTR)
    ]
    if roles:
        return max(roles, key=lambda r: r.rank).value
    if any(dep.call is get_current_principal for dep in route.dependant.dependencies):
        return AUTHENTICATED
    return PUBLIC


def _api_routes() -> dict[tuple[str, str], str]:
    found: dict[tuple[str, str], str] = {}
    for route in create_app().routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api"):
            continue
        for method in route.methods:
            found[(method, route.path)] = _declared_policy(route)
    return found


def test_route_policy_matches_snapshot() -> None:
    assert _api_routes() == EXPECTED


def test_protected_router_requires_login_for_every_route() -> None:
    for route in create_app().routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api"):
            continue
        if route.path.startswith("/api/auth"):
            continue
        calls = [dep.dependency for dep in route.dependencies]
        assert get_current_principal in calls, route.path


# ---- 実リクエストでの強制確認 -------------------------------------------------

_ROLE_ORDER = [VIEWER, OPERATOR, ADMIN]
_UUID_PARAMS = {"vcenter_id", "identifier", "user_id"}
_TEXT_PARAMS = {"plugin_id", "distribution", "action"}
# 必要ロールでの実行は副作用（取り込み・LLM 呼び出し・プラグイン再読込）が大きいので省く
_SKIP_SUFFICIENT = {
    ("POST", "/api/ingest/run"),
    ("POST", "/api/digests/run"),
    ("POST", "/api/plugins/collectors/reload"),
}


def _concrete(path: str) -> str:
    def fill(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in _UUID_PARAMS:
            return str(uuid.uuid4())
        if name in _TEXT_PARAMS:
            return "no-such-thing"
        return "999999"

    return re.sub(r"\{([^}]+)\}", fill, path)


async def _call(client, method: str, path: str):
    kwargs = {} if method in ("GET", "DELETE") else {"json": {}}
    return await client.request(method, _concrete(path), **kwargs)


_PROTECTED = sorted((k, v) for k, v in EXPECTED.items() if v != PUBLIC)


@pytest.fixture
def _plugin_management_enabled(monkeypatch: pytest.MonkeyPatch, no_external_collectors):
    # 無効時は存在を伏せる 404 になり、ロール判定を確認できないため有効にする
    monkeypatch.setenv("VEA_PLUGIN_MANAGEMENT_ENABLED", "1")
    monkeypatch.setenv("VEA_DIAGNOSTICS_ENABLED", "1")
    get_settings.cache_clear()
    # lifespan を走らせないので、コレクタのレジストリを自前で用意する
    set_collector_registry(build_collector_registry(Settings()))
    yield
    set_collector_registry(None)


@pytest.mark.usefixtures("_plugin_management_enabled")
@pytest.mark.parametrize(("key", "required"), _PROTECTED, ids=lambda x: str(x))
async def test_route_enforces_role(open_client, key: tuple[str, str], required: str) -> None:
    method, path = key
    app = create_app()
    async with open_client(None, app=app) as anon:
        assert (await _call(anon, method, path)).status_code == 401

    if required == AUTHENTICATED:
        return

    for lower in _ROLE_ORDER[: _ROLE_ORDER.index(required)]:
        async with open_client(lower, app=app, username=f"u-{lower}") as c:
            resp = await _call(c, method, path)
            assert resp.status_code == 403, (lower, resp.text)

    if key in _SKIP_SUFFICIENT:
        return
    async with open_client(required, app=app, username=f"u-{required}") as c:
        resp = await _call(c, method, path)
        assert resp.status_code not in (401, 403), resp.text


_MANAGEMENT_GATED = sorted(
    k
    for k in EXPECTED
    if k[1].startswith("/api/plugins/")
    # 参照系（一覧・実行の履歴・取りきった範囲）は、プラグインの管理が無効でも使える。
    and k not in {
        ("GET", "/api/plugins/collectors"),
        ("GET", "/api/plugins/collectors/runs"),
        ("GET", "/api/plugins/collectors/event-spans"),
    }
)


@pytest.mark.parametrize("key", _MANAGEMENT_GATED, ids=lambda x: str(x))
@pytest.mark.parametrize("role", [None, VIEWER, ADMIN])
async def test_disabled_plugin_management_is_hidden_before_auth(
    open_client, key: tuple[str, str], role: str | None
) -> None:
    """管理が無効なら、未ログインでもロール不足でも 401/403 ではなく 404 を返す（存在を伏せる）。"""
    method, path = key
    async with open_client(role, username=f"hidden-{role}") as c:
        resp = await _call(c, method, path)
    assert resp.status_code == 404, resp.text


@pytest.mark.parametrize("key", sorted(k for k in EXPECTED if k[1].startswith("/api/diagnostics/")))
async def test_disabled_diagnostic_routes_are_hidden_before_auth(anon_client, key):
    assert (await _call(anon_client, *key)).status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/diagnostics/ssh/credentials"),
        ("POST", "/api/diagnostics/commands"),
        ("POST", "/api/plugins/ssh/credentials"),
        ("PATCH", "/api/plugins/collectors/{plugin_id}"),
        ("POST", "/api/plugins/installed"),
    ],
)
async def test_disabled_diagnostic_and_plugin_routes_hide_malformed_json(anon_client, method, path):
    response = await anon_client.request(
        method, _concrete(path), content="{", headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 404


@pytest.mark.usefixtures("_plugin_management_enabled")
@pytest.mark.parametrize("prefix", ["/api/diagnostics", "/api/plugins"])
@pytest.mark.parametrize("malformed", [False, True])
async def test_enabled_diagnostic_and_plugin_ssh_validation_hides_private_key(client, prefix, malformed):
    marker = "PRIVATE-INPUT-MARKER"
    content = '{"private_key": "' + marker + '"' + ("" if malformed else "}")
    response = await client.post(
        f"{prefix}/ssh/credentials", content=content, headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "入力の形式を確認してください。"}
    assert marker not in response.text
